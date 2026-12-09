import {pageBatch} from './batch.js';

const HOST = 'https://124.221.86.114';
const ENDPOINT = HOST + '/api/v1/collectors/xiaohongshu/note-batches';
const SITE = 'https://creator.xiaohongshu.com';
const inFlight = new Set();

async function status(tabId, badge, color, title, level, notify = true) {
  const message = {type: 'NOTE_UPLOAD_STATUS', text: title, level};
  await Promise.allSettled([
    chrome.action.setBadgeText({tabId, text: badge}),
    chrome.action.setBadgeBackgroundColor({tabId, color}),
    chrome.action.setTitle({tabId, title: '笔记数据采集 · ' + title}),
    ...(notify ? [chrome.tabs.sendMessage(tabId, message, {frameId: 0})] : []),
  ]);
}

chrome.action.onClicked.addListener(async tab => {
  if (tab.id == null || inFlight.has(tab.id)) return;
  inFlight.add(tab.id);
  try {
    const page = new URL(tab.url || 'about:blank');
    if (page.origin !== SITE || page.pathname.replace(/\/$/, '') !== '/statistics/data-analysis') {
      await status(tab.id, '页面', '#846717', '请在小红书创作者的数据分析页点击', 'error', false);
      return;
    }
    await status(tab.id, '…', '#285a8b', '正在读取当前页的笔记数据', 'pending');
    let data;
    try { data = await chrome.tabs.sendMessage(tab.id, {type: 'READ_LOADED_NOTES'}, {frameId: 0}); }
    catch {
      await status(tab.id, '刷新', '#846717', '请刷新创作者数据分析页，等笔记列表出现后再点', 'error', false);
      return;
    }
    if (!data?.listSeen || !data?.accountSeen) {
      const hint = data?.listSeen ? '已读到笔记列表，尚未识别账号。请刷新创作者数据分析页，再点一次。'
        : '尚未读到本页笔记列表，请刷新数据分析页，等笔记列表出现后再点。';
      await status(tab.id, '刷新', '#846717', hint, 'error');
      return;
    }
    const payload = pageBatch(data.snapshot);
    await status(tab.id, '…', '#285a8b', `正在上传当前页 ${payload.notes.length} 篇笔记`, 'pending');
    const response = await fetch(ENDPOINT, {method: 'POST', credentials: 'include', redirect: 'error',
      signal: AbortSignal.timeout(20000), headers: {'Content-Type': 'application/json', 'Idempotency-Key': payload.batch_id},
      body: JSON.stringify(payload)});
    const result = await response.json().catch(() => null);
    if (response.status === 401) {
      await status(tab.id, '登录', '#846717', '请在同一 Chrome 登录热点工作台后再点', 'error');
      return;
    }
    if (!response.ok) {
      await status(tab.id, response.status === 409 ? '核对' : '失败', '#9b3936',
        typeof result?.detail === 'string' ? result.detail : `工作台返回 HTTP ${response.status}`, 'error');
      return;
    }
    if (result?.status !== 'accepted' || result.batch_id !== payload.batch_id || result.accepted_count !== payload.notes.length) {
      throw new Error('工作台回执无法核对，请重试当前页');
    }
    await status(tab.id, String(result.accepted_count), '#187050', `工作台已接收当前页 ${result.accepted_count} 篇笔记`, 'success');
  } catch (error) {
    const network = error instanceof TypeError || error.name === 'TimeoutError';
    await status(tab.id, network ? '网络' : '失败', '#9b3936',
      network ? '暂时无法连接热点工作台，请确认工作台可以打开，再点击上传。' : error.message || '上传失败，请重试。', 'error');
  } finally {
    inFlight.delete(tab.id);
  }
});
