import {test} from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync, writeFileSync} from 'node:fs';
import {randomUUID} from 'node:crypto';
import {pageBatch} from '../batch.js';

const url = 'https://channels.weixin.qq.com/platform/post/list?tab=post';
const auth = '/cgi-bin/mmfinderassistant-bin/auth/auth_data';
const list = '/micro/content/cgi-bin/mmfinderassistant-bin/post/post_list';
const uid = 'v2_example@finder';
const identity = {errCode: 0, data: {finderUser: {finderUsername: uid}, token: 'SECRET'}};
const post = {objectId: '18446744073709551615', desc: {description: '示例视频', mediaType: 4, media: [{thumbUrl: 'SECRET'}]},
  createTime: 1797000000, visibleType: 1, readCount: 205, likeCount: 7, favCount: 0, commentCount: 2, forwardAggregationCount: 3};
const response = {errCode: 0, data: {totalCount: 19, list: [post]}};
function setup() {
  const messages = [];
  const top = {location: new URL(url), postMessage: value => messages.push(structuredClone(value)), addEventListener() {}};
  function frame(window) {
    class XHR {open() {} send() {} addEventListener(_, cb) {this.done = cb;} }
    window.top = top;
    window.fetch = async (_, body) => ({ok: true, clone: () => ({text: async () => body})});
    vm.runInNewContext(readFileSync(new URL('../channels-observer.js', import.meta.url), 'utf8'), {window, URL, XMLHttpRequest: XHR});
    return {xhr(path, body) {
      const req = new XHR();
      req.open('POST', path);
      req.send();
      Object.assign(req, {responseType: 'json', response: body, status: 200});
      return () => req.done?.();
    }, async fetch(path, body) {await window.fetch(path, body); await new Promise(setImmediate);}};
  }
  return {top, parent: frame(top), child: frame({}), latest: () => messages.at(-1)};
}

test('Channels auth + micro-app fetch preserves uint64 and sends only projected data', async () => {
  const h = setup();
  h.parent.xhr(auth, identity)();
  await h.child.fetch(list + '?token=SECRET', JSON.stringify(response).replace('"' + post.objectId + '"', post.objectId));
  const data = h.latest();
  const payload = pageBatch({...data, list: data.latestList, batchId: randomUUID()});
  assert.equal(payload.platform, 'wechat_channels');
  assert.equal(payload.account_id, uid);
  assert.equal(payload.notes[0].note_id, post.objectId);
  assert.equal(payload.notes[0].metrics.views, 205);
  assert.equal(payload.notes[0].metrics.likes, 0);
  assert.equal(payload.notes[0].metrics.shares, 3);
  assert.equal(payload.notes[0].metrics.favorites, null);
  assert.equal(payload.notes[0].recommends, 7);
  assert.equal(payload.notes[0].visibility, 'unknown');
  assert.ok(!JSON.stringify([payload, data]).includes('SECRET'));
  if (process.env.CHANNELS_FIXTURE) writeFileSync(process.env.CHANNELS_FIXTURE, JSON.stringify(payload));
});
test('Channels rejects stale, failed, out-of-scope or unsafe lists and clears identity on switch', () => {
  const h = setup();
  h.parent.xhr(auth, identity)();
  const old = h.child.xhr(list, response);
  const latest = h.child.xhr(list, {data: {list: [2, 3, undefined].map((visibleType, i) =>
    ({...post, objectId: String(10 + i), visibleType})).concat({...post, objectId: Number(post.objectId)})}});
  latest();
  old();
  assert.deepEqual(h.latest().latestList.rows.map(r => r.visibility), Array(3).fill('owner_only'));
  h.parent.xhr(auth, {data: {finderUser: {finderUsername: 'changed@finder'}}})();
  assert.equal(h.latest().latestList, null);
  h.child.xhr(list, response)();
  h.child.xhr(list, {...response, errCode: 1})();
  assert.equal(h.latest().latestList, null);
  h.child.xhr('https://example.com' + list, response)();
  h.top.location.search = '?tab=draft';
  h.child.xhr(list, response)();
  assert.equal(h.latest().latestList, null);
});
test('Channels toolbar click validates tab, handles binding hint and verifies receipt', async () => {
  let click, accepted = false;
  const sent = [], messages = [];
  const h = setup();
  h.parent.xhr(auth, identity)();
  h.child.xhr(list, response)();
  const snapshot = {...h.latest(), list: h.latest().latestList, batchId: randomUUID()};
  const chrome = {action: {onClicked: {addListener: cb => click = cb}, setBadgeText() {}, setBadgeBackgroundColor() {}, setTitle() {}},
    tabs: {sendMessage: async (_, m) => m.type === 'READ_LOADED_NOTES' ? {accountSeen: true, listSeen: true, snapshot} : messages.push(m)}};
  const fetch = async (url, options) => {
    sent.push(url);
    assert.equal(options.headers['Idempotency-Key'], snapshot.batchId);
    return accepted ? {status: 201, ok: true, json: async () => ({status: 'accepted', batch_id: snapshot.batchId, accepted_count: 1})}
      : {status: 409, ok: false, json: async () => ({detail: '视频号账号未匹配'})};
  };
  vm.runInNewContext(readFileSync(new URL('../background.js', import.meta.url), 'utf8').replace(/^import .*;/, ''),
    {chrome, fetch, pageBatch, URL, AbortSignal});
  await click({url: url.replace('tab=post', 'tab=draft'), id: 1});
  assert.equal(sent.length, 0);
  await click({url, id: 1});
  assert.equal(messages.at(-1).registration.uid, uid);
  assert.equal(sent[0], 'https://124.221.86.114/api/v1/collectors/wechat_channels/note-batches');
  accepted = true;
  await click({url, id: 1});
  assert.equal(messages.at(-1).level, 'success');
});
