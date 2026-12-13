import {test} from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync, writeFileSync} from 'node:fs';
import {randomUUID} from 'node:crypto';
import {pageBatch} from '../batch.js';
const uid = '1234567890123456789', sec = 'MS4wLjABAAAAfixture123456';
const nid = '7654321098765432101';
const identity = {status_code: 0, uid, sec_uid: sec};
const row = {aweme_id: nid, desc: '合成测试作品', create_time: 1797000000, author: {uid},
  status: {private_status: 0}, video: {cover: {url_list: ['https://p3.douyinpic.com/test.jpg']}}};
const response = {status_code: 0, aweme_list: [row], items: [{id: nid, metrics: {view_count: '120', like_count: 0, favorite_count: 3, cover_click_rate: '12.5%', avg_view_second: '8.25'}}]};
const listPath = '/janus/douyin/creator/pc/work_list';
const identityPath = '/aweme/v1/creator/user/info/';
function harness() {
  const messages = [], listeners = [];
  let body;
  class XHR {open() {} addEventListener(_, cb) {this.load = cb;} }
  const window = {fetch: async () => ({ok: true, clone: () => ({text: async () => JSON.stringify(body)})}),
    postMessage: data => {messages.push(structuredClone(data));}, addEventListener: (_, cb) => listeners.push(cb)};
  vm.runInNewContext(readFileSync(new URL('../douyin-observer.js', import.meta.url), 'utf8'), {window, URL, XMLHttpRequest: XHR});
  return {messages, XHR, async fetch(path, value) {body = value; await window.fetch(path); await new Promise(setImmediate);},
    xhr(path, value) {const xhr = new XHR();xhr.open('GET', path);xhr.status = 200;xhr.responseType = 'json';xhr.response = value;xhr.load?.();return xhr;},
    latest() {return messages.at(-1);}};
}
function snapshot(observation) {return {...observation, list: observation.latestList, batchId: randomUUID()};}
test('Douyin fetch -> normalized payload, exact large IDs, zero and missing metrics', async () => {
  const h = harness(); await h.fetch(identityPath, identity); await h.fetch(listPath, response);
  const b = pageBatch(snapshot(h.latest()));
  assert.equal(b.platform, 'douyin'); assert.equal(b.account_id, uid); assert.equal(b.account_profile_id, sec);
  assert.equal(b.notes[0].note_id, nid); assert.equal(b.notes[0].metrics.views, 120);
  assert.equal(b.notes[0].metrics.likes, 0); assert.equal(b.notes[0].metrics.impressions, null);
  assert.equal(b.notes[0].metrics.cover_click_rate, .125); assert.equal(b.notes[0].metrics.average_view_seconds, 8.25);
  assert.equal(b.completeness.complete, false);
  if (process.env.DOUYIN_CONTRACT_FIXTURE) writeFileSync(process.env.DOUYIN_CONTRACT_FIXTURE, JSON.stringify(b));
});
test('XHR capture, private and unknown visibility stay owner-only', () => {
  const h = harness(); h.xhr(identityPath, identity);
  h.xhr(listPath, {...response, aweme_list: [{...row, status: {private_status: 1}}]});
  assert.deepEqual(pageBatch(snapshot(h.latest())).completeness.owner_only_ids, [nid]);
  h.xhr(listPath, {...response, aweme_list: [{...row, status: undefined}]});
  assert.equal(h.latest().latestList.rows[0].visibility, 'owner_only');
});
test('allowlist excludes other sites and unrelated response bodies', async () => {
  const h = harness(); await h.fetch('https://evil.test'+identityPath, identity); await h.fetch('/other', response);
  assert.equal(h.messages.length, 0);
});
test('account changes and errors invalidate old rows; wrong author is rejected', async () => {
  const h = harness(); await h.fetch(identityPath, identity); await h.fetch(listPath, response);
  await h.fetch(identityPath, {...identity, uid: '2234567890123456789'});
  assert.equal(h.latest().latestList, null);
  await h.fetch(listPath, response); assert.equal(h.latest().latestList, null);
  await h.fetch(identityPath, {status_code: 8}); assert.equal(h.latest().accountId, null);
});
test('sorted metric response joins detail response by exact ID', async () => {
  const h = harness(); await h.fetch(identityPath, identity);
  await h.fetch('/web/api/creator/item/list?user_id='+uid, {status_code: 0, items: response.items});
  await h.fetch('/web/api/media/aweme/search/post?user_id='+uid, {status_code: 0, aweme_list: [row]});
  assert.equal(h.latest().latestList.rows[0].read_count, '120');
});
test('new list request clears stale data; old out-of-order response is ignored', () => {
  const h = harness();h.xhr(identityPath, identity); h.xhr(listPath, response);
  const older = new h.XHR(); older.open('GET', listPath);
  assert.equal(h.latest().latestList, null);
  h.xhr(listPath, {...response, aweme_list: [{...row, desc: '最新'}]});
  older.status=200;older.responseType='json';older.response=response;older.load();
  assert.equal(h.latest().latestList.rows[0].title, '最新');
});
test('unsafe numeric IDs, bad timestamps and empty pages cannot be uploaded', async () => {
  const h = harness();await h.fetch(identityPath, identity);
  await h.fetch(listPath, {...response, aweme_list: [{...row, aweme_id: Number(nid)}]});
  assert.throws(() => pageBatch(snapshot(h.latest())), /有效 ID/);
  await h.fetch(listPath, {...response, aweme_list: []}); assert.throws(() => pageBatch(snapshot(h.latest())), /没有可上传/);
});
test('Xiaohongshu baseline payload remains compatible', () => {
  const b=pageBatch({accountId:'b'.repeat(24),batchId:randomUUID(),list:{success:true,captured_at:'2026-12-13T01:00:00Z',meta:{page_num:2},total:20,
    rows:[{id:'a'.repeat(24),title:'小红书回归',post_time:1797000000,type:1,read_count:0,coverClickRate:'12.5%',cover_url:'https://sns.xhscdn.com/a.jpg'}]}});
  assert.equal(b.platform,'xiaohongshu');assert.equal(b.notes[0].metrics.views,0);assert.equal(b.notes[0].metrics.cover_click_rate,.125);
  assert.equal(b.completeness.pages[0].page,2);assert.equal('account_profile_id' in b,false);
});
test('page bridge reuses batch ID until a new observation', () => {
  const listeners = [], runtime = [];const origin='https://creator.douyin.com';
  const window={addEventListener:(_,cb)=>listeners.push(cb),postMessage:()=>{}};
  vm.runInNewContext(readFileSync(new URL('../page.js',import.meta.url),'utf8'),{window,location:{origin},crypto:{randomUUID},setTimeout,clearTimeout,
    chrome:{runtime:{id:'test',onMessage:{addListener:cb=>runtime.push(cb)}}}});
  const message={accountId:uid,accountProfileId:sec,latestList:{sequence:1,rows:[]}};
  const emit=()=>listeners[0]({source:window,origin,data:{type:'MCN_NOTE_OBSERVATION_V2',...message}});
  const read=()=>{let result;runtime[0]({type:'READ_LOADED_NOTES'},{id:'test'},value=>result=value);emit();return result.snapshot;};
  emit();const first=read();assert.equal(read().batchId,first.batchId);message.latestList.sequence=2;assert.notEqual(read().batchId,first.batchId);
});
test('list arriving before identity cannot be attributed to another account', async () => {
  const h = harness(); await h.fetch(listPath, response); await h.fetch(identityPath, {...identity, uid:'999999'});
  assert.equal(h.latest().latestList,null);
  const good=harness();await good.fetch(listPath,response);await good.fetch(identityPath,identity);
  assert.equal(good.latest().latestList.rows[0].id,nid);
});
test('background selects platform endpoint, sends session and verifies receipts', async () => {
  let click;const statuses=[], requests=[];
  const data={accountSeen:true,listSeen:true,snapshot:{platform:'douyin',accountId:uid,accountProfileId:sec,batchId:randomUUID(),list:{success:true,captured_at:'2026-12-13T01:00:00Z',rows:[{id:nid,post_time:1797000000,read_count:1}]}}};
  let mode='success';
  const chrome={action:{onClicked:{addListener:cb=>click=cb},setBadgeText:async x=>statuses.push(x.text),setBadgeBackgroundColor:async()=>{},setTitle:async()=>{}},
    tabs:{sendMessage:async(_,m)=>m.type==='READ_LOADED_NOTES'?data:undefined}};
  const fetch=async(url,options)=>{requests.push({url,options});const payload=JSON.parse(options.body);return {ok:mode!=='missing',status:mode==='missing'?404:201,json:async()=>({status:'accepted',batch_id:payload.batch_id,accepted_count:mode==='mismatch'?2:1})};};
  vm.runInNewContext(readFileSync(new URL('../background.js',import.meta.url),'utf8').replace("import {pageBatch} from './batch.js';",''),{chrome,pageBatch,URL,fetch,AbortSignal,TypeError});
  const tab={id:7,url:'https://creator.douyin.com/creator-micro/content/manage'};
  await click(tab);assert.equal(requests[0].url,'https://124.221.86.114/api/v1/collectors/douyin/note-batches');
  assert.equal(requests[0].options.credentials,'include');assert.equal(requests[0].options.headers['Idempotency-Key'],data.snapshot.batchId);assert.equal(statuses.at(-1),'1');
  mode='missing';await click(tab);assert.equal(statuses.at(-1),'升级');
  mode='mismatch';await click(tab);assert.equal(statuses.at(-1),'失败');
  const count=requests.length;await click({id:7,url:'https://creator.douyin.com/other'});assert.equal(requests.length,count);
});
test('media user info can supply the profile sec_uid', async () => {
  const h=harness();await h.fetch('/web/api/media/user/info/',{status_code:0,user:{uid,sec_uid:sec}});
  assert.equal(h.latest().accountId,uid);assert.equal(h.latest().accountProfileId,sec);
});
