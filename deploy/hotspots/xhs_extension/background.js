import {uploadBatch} from './batch.js';

const HOST = 'https://124.221.86.114';
const PAGES = {
  'https://channels.weixin.qq.com': {platform: 'wechat_channels', path: '/platform/post/list'},
  'https://creator.xiaohongshu.com': {platform: 'xiaohongshu', path: '/statistics/data-analysis'},
  'https://creator.douyin.com': {platform: 'douyin', path: '/creator-micro/content/manage'},
};
const inFlight = new Set();

// Compare only the current workspace member's records. Never send their data to the creator page.
async function bindingHint(payload) {
  const fallback = '无法读取本人登记记录。请在工作台「账号管理」核对当前登录人和在用账号。';
  try {
    const response = await fetch(HOST + '/api/v1/desk/publishing-accounts?scope=mine', {
      credentials: 'include', redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) return fallback;
    const {items} = await response.json();
    if (!Array.isArray(items)) return fallback;
    const records = items.filter(row => row.platform === 'douyin').map(row => {
      let profile;
      try {
        const u = new URL(row.profile_url);
        if (['https://douyin.com', 'https://www.douyin.com', 'https://m.douyin.com'].includes(u.origin))
          profile = u.pathname.match(/^\/user\/([A-Za-z0-9_-]{1,200})\/?$/)?.[1];
      } catch { /* UID-only registration */ }
      const uid = row.platform_account === payload.account_id;
      return {active: row.active, uid, profile, match: profile ?
        profile === payload.account_id || profile === payload.account_profile_id : uid};
    });
    if (!records.length) return '当前工作台登录人名下未查到抖音账号。请确认登录人和账号归属，再登记。';
    const active = records.filter(r => r.active);
    const count = active.filter(r => r.match).length;
    if (count > 1) return '多条在用记录匹配同一抖音账号。请核对是否分别用主页和 UID 重复登记。';
    if (count === 1) return '登记信息已匹配，但服务端仍拒绝上传。请管理员核查该记录是否已绑定其他 UID，勿重复登记。';
    if (records.some(r => r.match)) return '匹配的抖音账号已停用。请核实后在「账号管理」恢复使用。';
    if (active.some(r => r.uid && r.profile)) return payload.account_profile_id
      ? '数字 UID 一致，但登记主页不同。工作台优先匹配主页，请核实后更正原记录的链接。'
      : '数字 UID 一致，当前未能核实登记的主页。请刷新作品管理页重试。';
    return '本人名下没有匹配的在用记录。请核对工作台登录人、是否填写了短链接或自定义抖音号。';
  } catch { return fallback; }
}

async function status(tabId, badge, color, title, level, notify = true, registration = null) {
  const message = {type: 'NOTE_UPLOAD_STATUS', text: title, level, registration};
  await Promise.allSettled([
    chrome.action.setBadgeText({tabId, text: badge}),
    chrome.action.setBadgeBackgroundColor({tabId, color}),
    chrome.action.setTitle({tabId, title: '作品数据采集 · ' + title}),
    ...(notify ? [chrome.tabs.sendMessage(tabId, message, {frameId: 0})] : []),
  ]);
}

chrome.action.onClicked.addListener(async tab => {
  if (tab.id == null || inFlight.has(tab.id)) return;
  inFlight.add(tab.id);
  try {
    const page = new URL(tab.url || 'about:blank');
    const target = PAGES[page.origin];
    if (!target || page.pathname.replace(/\/$/, '') !== target.path ||
        (target.platform === 'wechat_channels' && (page.searchParams.get('tab') || 'post') !== 'post')) {
      await status(tab.id, '页面', '#846717', '请在小红书数据分析页、抖音作品管理页或微信视频号作品列表点击', 'error', false);
      return;
    }
    await status(tab.id, '…', '#285a8b', '正在读取当前页的作品数据', 'pending');
    let data;
    try { data = await chrome.tabs.sendMessage(tab.id, {type: 'READ_LOADED_NOTES'}, {frameId: 0}); }
    catch {
      await status(tab.id, '刷新', '#846717', '请刷新创作者采集页面，等作品列表出现后再点', 'error', false);
      return;
    }
    if (target.platform === 'wechat_channels' && data?.reason) {
      const suffix = Number.isSafeInteger(data.authCode) ? '（' + data.authCode + '）' : '';
      const hints = {
        loading: '作品或账号正在加载，请稍后再点。',
        changed: '视频号标识不一致，已停止上传。请确认各标签页登录的是同一视频号，再重新打开作品页。',
        logout: '视频号登录信息已清除，请重新登录后打开作品页。',
        auth: '微信认证接口返回错误' + suffix + '，本次未上传。',
        http: '微信认证请求返回 HTTP 错误' + suffix + '，本次未上传。',
        expired: '视频号助手提示登录过期，请重新登录。',
        network: '认证请求中断，未能从当前页面核实账号和作品，本次未上传。',
        decode: '无法解析认证响应，且未能从当前页面核实账号和作品，本次未上传。',
        missing: '认证响应和页面都缺少视频号标识，本次未上传。请反馈此诊断码。',
        identifier: '当前视频号标识格式超出插件支持范围，本次未上传。请反馈此诊断码。',
        identity: '未识别当前视频号，请确认已登录并刷新作品管理页。',
        failed: '视频号列表请求失败，请检查页面是否提示登录过期或网络错误。',
        format: '已找到列表，但无法解析作品字段。请反馈此提示及插件版本。',
        multiple: '发现多个作品列表，请关闭其他列表或搜索结果后重试。',
        unseen: '未检测到列表响应或已展示的作品，请确认在作品页并切换一次页码。',
        timeout: '页面采集脚本未响应，请检查扩展的网站访问权限并重新打开作品页。',
        route: '请打开微信视频号助手的作品列表。',
      };
      const code = Object.hasOwn(hints, data.reason) ? data.reason : 'timeout';
      await status(tab.id, '检查', '#846717', hints[code] + ' [WX-' + code + ']', 'error');
      return;
    }
    if (!data?.listSeen || !data?.accountSeen) {
      const hint = data?.listSeen ? '已读到作品列表，尚未识别账号。请刷新创作者采集页面，再点一次。'
        : '尚未读到本页作品列表，请刷新当前页面，等作品列表出现后再点。';
      await status(tab.id, '刷新', '#846717', hint, 'error');
      return;
    }
    if ((data.snapshot?.platform || 'xiaohongshu') !== target.platform) throw new Error('采集平台与当前页面不匹配，请刷新页面');
    const payload = await uploadBatch(data.snapshot);
    await status(tab.id, '…', '#285a8b', `正在上传当前页 ${payload.notes.length} 条作品`, 'pending');
    const response = await fetch(HOST + `/api/v1/collectors/${target.platform}/note-batches`, {method: 'POST', credentials: 'include', redirect: 'error',
      signal: AbortSignal.timeout(20000), headers: {'Content-Type': 'application/json', 'Idempotency-Key': payload.batch_id},
      body: JSON.stringify(payload)});
    const result = await response.json().catch(() => null);
    if (response.status === 401) {
      await status(tab.id, '登录', '#846717', '请在同一 Chrome 登录热点工作台后再点', 'error');
      return;
    }
    if (target.platform !== 'xiaohongshu' && [404, 405].includes(response.status)) {
      await status(tab.id, '升级', '#846717', '工作台尚未启用' + (target.platform === 'douyin' ? '抖音' : '视频号') + '接收接口，请先部署配套后端更新', 'error');
      return;
    }
    const detail = typeof result?.detail === 'string' ? result.detail : '';
    if (target.platform === 'wechat_channels' && [403, 409].includes(response.status) && detail.includes('视频号账号')) {
      await status(tab.id, '核对', '#846717', detail, 'binding', true, {uid: payload.account_id});
      return;
    }
    const unmatched = response.status === 409 && detail.includes('请在本人名下登记抖音账号');
    const conflict = response.status === 403 && detail.includes('当前抖音账号与工作台登录人或登记主页不匹配');
    if (target.platform === 'douyin' && (unmatched || conflict)) {
      const diagnosis = conflict ? '已有绑定与工作台登录人或登记主页不符，请先核对账号归属。' : await bindingHint(payload);
      const profile = payload.account_profile_id;
      const registration = {
        uid: payload.account_id,
        profileUrl: typeof profile === 'string' && /^[A-Za-z0-9_-]{10,200}$/.test(profile)
          ? 'https://www.douyin.com/user/' + profile : null,
      };
      await status(tab.id, '核对', '#846717', '抖音账号未匹配，本次未入库。' + diagnosis,
        'binding', true, registration);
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
    const skipped = payload.warnings.find(message => message.startsWith('跳过'));
    await status(tab.id, String(result.accepted_count), skipped ? '#846717' : '#187050',
      `工作台已接收当前页 ${result.accepted_count} 条作品` + (skipped ? '\n' + skipped : ''), 'success');
  } catch (error) {
    const network = error instanceof TypeError || error.name === 'TimeoutError';
    await status(tab.id, network ? '网络' : '失败', '#9b3936',
      network ? '暂时无法连接热点工作台，请确认工作台可以打开，再点击上传。' : error.message || '上传失败，请重试。', 'error');
  } finally {
    inFlight.delete(tab.id);
  }
});
