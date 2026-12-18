import {test} from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync, writeFileSync} from 'node:fs';
import {randomUUID} from 'node:crypto';
import {pageBatch, uploadBatch} from '../batch.js';

const url = 'https://channels.weixin.qq.com/platform/post/list?tab=post';
const auth = '/cgi-bin/mmfinderassistant-bin/auth/auth_data';
const list = '/micro/content/cgi-bin/mmfinderassistant-bin/post/post_list';
const uid = 'v2_example@finder';
const identity = {errCode: 0, data: {finderUser: {finderUsername: uid}, token: 'SECRET'}};
const post = {objectId: '18446744073709551615', desc: {description: '示例视频', mediaType: 4, media: [{thumbUrl: 'SECRET'}]},
  createTime: 1797000000, visibleType: 1, readCount: 205, likeCount: 7, favCount: 0, commentCount: 2, forwardAggregationCount: 3};
const response = {errCode: 0, data: {totalCount: 19, list: [post]}};
function setup() {
  const messages = [], listeners = {};
  const top = {location: new URL(url), postMessage: value => messages.push(structuredClone(value)), addEventListener(name, fn) {listeners[name] = fn;}};
  function frame(window) {
    class XHR {open() {} send() {} addEventListener(_, cb) {this.done = cb;} }
    window.top = top;
    window.fetch = async (_, body) => ({ok: true, clone: () => ({text: async () => body})});
    vm.runInNewContext(readFileSync(new URL('../channels-observer.js', import.meta.url), 'utf8'), {window, URL, TextDecoder, XMLHttpRequest: XHR});
    return {xhr(path, body, responseType = 'json', status = 200) {
      const req = new XHR();
      req.open('POST', path);
      req.send();
      Object.assign(req, {responseType, response: body, status});
      if (responseType === 'text') req.responseText = body;
      return () => req.done?.();
    }, async fetch(path, body) {await window.fetch(path, body); await new Promise(setImmediate);}};
  }
  function read() {
    const readId = randomUUID();
    listeners.message({source: top, origin: top.location.origin, data: {type: 'MCN_NOTE_OBSERVATION_READ_V2', readId}});
    assert.equal(messages.at(-1).readId, readId);
    return messages.at(-1);
  }
  return {top, read, storage: (oldValue, newValue) => listeners.storage({key: 'finder_username', oldValue, newValue}), parent: frame(top), child: frame({}), latest: () => messages.at(-1)};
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
  assert.deepEqual(h.latest().latestList.rows.filter(r => r.id).map(r => r.visibility), Array(3).fill('owner_only'));
  assert.equal(h.latest().latestList.rows.at(-1).id, null);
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
    {chrome, fetch, uploadBatch, URL, AbortSignal});
  await click({url: url.replace('tab=post', 'tab=draft'), id: 1});
  assert.equal(sent.length, 0);
  await click({url, id: 1});
  assert.equal(messages.at(-1).registration.uid, uid);
  assert.equal(sent[0], 'https://124.221.86.114/api/v1/collectors/wechat_channels/note-batches');
  accepted = true;
  await click({url, id: 1});
  assert.equal(messages.at(-1).level, 'success');
});

test('Channels retains loaded rows when identity arrives late or the same account reauthenticates', () => {
  const h = setup();
  h.child.xhr(list, response)();
  h.parent.xhr(auth, identity)();
  const first = h.read();
  assert.equal(first.latestList.rows[0].id, post.objectId);
  const refresh = h.parent.xhr(auth, identity);
  assert.equal(h.read().reason, 'loading');
  refresh();
  assert.equal(h.read().latestList.sequence, first.latestList.sequence);
  h.parent.xhr(auth, {data: {finderUser: {finderUsername: 'other@finder'}}})();
  assert.equal(h.read().reason, 'changed');
  assert.equal(h.read().latestList, null);
});

test('Channels reads visible cached posts under Wujie only on demand, preserving batch sequence', () => {
  const h = setup();
  h.top._store = {userStore: {finder: {finderUsername: uid}}};
  const item = {getClientRects: () => [{}], __vue__: {post}};
  const hidden = {getClientRects: () => [], __vue__: {post: {...post, objectId: '1234'}}};
  const body = {querySelectorAll: () => [hidden, item]};
  const shadowRoot = {querySelectorAll: selector => selector === '.post-list-body' ? [body] : []};
  h.top.document = {querySelectorAll: selector => selector === 'wujie-app,iframe' ? [{shadowRoot}] : []};
  const first = h.read();
  assert.equal(first.accountId, uid);
  assert.deepEqual(first.latestList.rows.map(r => r.id), [post.objectId]);
  assert.equal(h.read().latestList.sequence, first.latestList.sequence);
  assert.ok(!JSON.stringify(first).includes('SECRET'));
  item.__vue__.post = {...post, objectId: '1235'};
  assert.notEqual(h.read().latestList.sequence, first.latestList.sequence);
  item.__vue__ = null;
  assert.equal(h.read().reason, 'format');
  assert.equal(h.read().latestList, null);
  h.top.document = null;
  assert.equal(h.read().reason, 'unseen');
});

test('Channels reports failures and never attributes a list to a conflicting logged-in account', () => {
  const h = setup();
  assert.equal(h.read().reason, 'identity');
  h.parent.xhr(auth, identity)();
  h.child.xhr(list, {errCode: 1})();
  assert.equal(h.read().reason, 'failed');
  h.child.xhr(list, response)();
  h.top._store = {userStore: {finder: {finderUsername: 'another@finder'}}};
  assert.equal(h.read().reason, 'changed');
  assert.equal(h.read().latestList, null);
});

test('Channels page bridge waits for the matching observation instead of returning a stale snapshot', () => {
  let onRead, message, requested, result;
  const location = new URL(url);
  const window = {addEventListener(_, cb) {message = cb;}, postMessage(m) {requested = m;}};
  const chrome = {runtime: {id: 'example', onMessage: {addListener(cb) {onRead = cb;}}}};
  vm.runInNewContext(readFileSync(new URL('../page.js', import.meta.url), 'utf8'),
    {window, location, chrome, crypto: {randomUUID}, setTimeout, clearTimeout});
  onRead({type: 'READ_LOADED_NOTES'}, {id: 'example'}, data => {result = data;});
  const emit = data => message({origin: location.origin, source: window,
    data: {type: 'MCN_NOTE_OBSERVATION_V2', accountId: uid, ...data}});
  emit({latestList: {sequence: 1}});
  assert.equal(result, undefined);
  emit({readId: requested.readId, reason: 'loading'});
  assert.equal(result.reason, 'loading');
  assert.equal(result.snapshot, undefined);
});

test('Channels first storage write preserves an in-flight auth and list; actual change clears both', () => {
  const h = setup();
  const finishAuth = h.parent.xhr(auth, identity);
  const finishList = h.child.xhr(list, response);
  h.storage(null, uid);
  finishAuth();
  finishList();
  const before = h.read();
  assert.equal(before.accountId, uid);
  assert.equal(before.latestList.rows[0].id, post.objectId);
  h.storage(null, uid);
  assert.equal(h.read().latestList.sequence, before.latestList.sequence);
  h.storage(uid, 'other@finder');
  assert.equal(h.read().reason, 'changed');
  assert.equal(h.read().latestList, null);
});

test('Channels partial auth needs live identity and refuses a conflicting page', () => {
  const h = setup();
  h.parent.xhr(auth, identity)();
  h.child.xhr(list, response)();
  h.parent.xhr(auth, {errCode: 0, data: {}})();
  assert.equal(h.read().reason, 'missing');
  h.top._store = {userStore: {finder: {finderUsername: uid}}};
  assert.equal(h.read().accountId, uid);
  assert.equal(h.read().latestList.rows[0].id, post.objectId);
  h.top._store.userStore.finder.finderUsername = 'other@finder';
  assert.equal(h.read().reason, 'changed');
  assert.equal(h.read().latestList, null);
});

test('Channels distinguishes rejected auth, unsupported identifier and logout from a real switch', () => {
  const h = setup();
  h.top._store = {userStore: {finderUsername: uid}};
  h.child.xhr(list, response)();
  h.parent.xhr(auth, {errCode: -1, data: identity.data})();
  assert.equal(h.read().reason, 'auth');
  assert.equal(h.read().latestList, null);
  h.parent.xhr(auth, {data: {finderUser: {finderUsername: 'bad id'}}})();
  assert.equal(h.read().reason, 'identifier');
  h.parent.xhr(auth, {data: {finder_user: {finder_username: uid}}})();
  h.child.xhr(list, response)();
  assert.equal(h.read().accountId, uid);
  h.storage(uid, null);
  assert.equal(h.read().reason, 'logout');
  assert.equal(h.read().latestList, null);
});

test('Channels checks first storage write against pending auth and never trusts storage alone', () => {
  const h = setup();
  h.storage(null, 'other@finder');
  h.child.xhr(list, response)();
  assert.equal(h.read().reason, 'identity');
  const finishAuth = h.parent.xhr(auth, identity);
  finishAuth();
  assert.equal(h.read().reason, 'changed');
  assert.equal(h.read().latestList, null);
  const concurrent = setup();
  const authenticate = concurrent.parent.xhr(auth, identity);
  const load = concurrent.child.xhr(list, response);
  concurrent.storage(null, 'other@finder');
  authenticate();
  load();
  assert.equal(concurrent.read().reason, 'changed');
  assert.equal(concurrent.read().latestList, null);
});

function showWorks(h) {
  h.top._store = {userStore: {finder: {finderUsername: uid}, isExpired: false}};
  const item = {getClientRects: () => [{}], __vue__: {post}};
  const body = {querySelectorAll: () => [item]};
  h.top.document = {querySelectorAll: selector => selector === '.post-list-body' ? [body] : []};
}

test('Channels parses binary, blob, BOM-prefixed text and nested JSON responses', async () => {
  const json = JSON.stringify(identity);
  for (const [type, value] of [['arraybuffer', new TextEncoder().encode(json).buffer],
    ['blob', new Blob([json])], ['text', '\uFEFF' + json], ['text', JSON.stringify(json)]]) {
    const h = setup();
    h.parent.xhr(auth, value, type)();
    h.child.xhr(list, new TextEncoder().encode(JSON.stringify(response)).buffer, 'arraybuffer')();
    await new Promise(setImmediate);
    const result = h.read();
    assert.equal(result.accountId, uid, type);
    assert.equal(result.latestList.rows[0].id, post.objectId);
  }
});

test('Channels unreadable auth uses only currently visible works of an active finder', () => {
  for (const status of [0, 200]) {
    const h = setup();
    h.parent.xhr(auth, 'invalid', 'text', status)();
    h.child.xhr(list, {data: {list: [{...post, objectId: '1122'}]}})();
    assert.equal(h.read().reason, status ? 'decode' : 'network');
    showWorks(h);
    const result = h.read();
    assert.equal(result.reason, undefined);
    assert.equal(result.accountId, uid);
    assert.deepEqual(result.latestList.rows.map(x => x.id), [post.objectId]);
    assert.ok(!JSON.stringify(result).includes('SECRET'));
    h.top._store.userStore.isExpired = true;
    assert.equal(h.read().reason, 'expired');
    assert.equal(h.read().latestList, null);
  }
});

test('Channels child auth cannot replace page identity, explicit failures cannot use cached works', () => {
  const h = setup();
  showWorks(h);
  h.parent.xhr(auth, identity)();
  h.child.xhr(auth, {errCode: 42})();
  assert.equal(h.read().accountId, uid);
  for (const [status, body, reason, code] of [[403, null, 'http', 403],
    [200, {data: {baseResp: {errcode: -123}}, message: 'SECRET'}, 'auth', -123]]) {
    h.parent.xhr(auth, body, 'json', status)();
    const r = h.read();
    assert.equal(r.reason, reason);
    assert.equal(r.authCode, code);
    assert.equal(r.latestList, null);
    assert.ok(!JSON.stringify(r).includes('SECRET'));
    h.parent.xhr(auth, 'invalid', 'text')();
    assert.equal(h.read().reason, reason);
    h.parent.xhr(auth, identity)();
    assert.equal(h.read().reason, undefined);
  }
});

test('Channels opaque IDs map consistently across title and metric changes, exact decimal IDs stay intact', async () => {
  const h = setup();
  h.parent.xhr(auth, identity)();
  const external = 'export/ABcd_1234-deF+G==';
  const send = async posts => {
    h.child.xhr(list, {data: {list: posts}})();
    const observed = h.read();
    return uploadBatch({...observed, list: observed.latestList, batchId: randomUUID()});
  };
  const first = await send([{...post, objectId: external}, post]);
  const key = first.notes[0].note_id;
  assert.match(key, /^9\d{29}$/);
  assert.equal(first.notes[1].note_id, post.objectId);
  assert.deepEqual(first.completeness.missing_link_ids, [key, post.objectId]);
  assert.ok(!JSON.stringify(first).includes(external));
  const second = await send([{...post, objectId: external, readCount: 500, desc: {description: '更新'}},
    {...post, objectId: external + 'B'}, {...post, objectId: '-112233445566778899'}]);
  assert.equal(second.notes[0].note_id, key);
  assert.equal(new Set(second.notes.map(n => n.note_id)).size, 3);
  if (process.env.CHANNELS_MAPPED_FIXTURE) writeFileSync(process.env.CHANNELS_MAPPED_FIXTURE, JSON.stringify([first, second]));
});

test('Channels distinguishes malformed ID and time and reports skips without replacing dates with today', async () => {
  const h = setup();
  h.parent.xhr(auth, identity)();
  const send = async rows => {
    h.child.xhr(list, {data: {list: rows}})();
    const observed = h.read();
    return uploadBatch({...observed, list: observed.latestList, batchId: randomUUID()});
  };
  await assert.rejects(send([{...post, objectId: '0'}]), /WX-id/);
  await assert.rejects(send([{...post, createTime: 'unknown'}]), /WX-time/);
  const batch = await send([{object_id: '12', create_time: '1797000000000000', read_count: 50},
    {...post, objectId: '13', createTime: '2026-12-11 12:00:00'},
    {...post, objectId: Number(post.objectId)}, {...post, createTime: null}]);
  assert.equal(batch.notes.length, 2);
  assert.equal(batch.notes[0].metrics.views, 50);
  assert.equal(batch.notes[0].published_at, new Date(1797000000000).toISOString());
  assert.equal(batch.notes[1].published_at, '2026-12-11T04:00:00.000Z');
  assert.match(batch.warnings[0], /跳过 2 条作品（ID 异常 1，发布时间异常 1）/);
});
