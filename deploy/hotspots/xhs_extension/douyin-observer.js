// Passive, allowlisted response observation. Never reads cookies or issues API requests.
(() => {
  const ORIGIN = 'https://creator.douyin.com';
  const IDENTITIES = new Set(['/aweme/v1/creator/pc/user/info', '/aweme/v1/creator/user/info', '/web/api/media/user/info']);
  const LISTS = new Set(['/janus/douyin/creator/pc/work_list', '/janus/douyin/creator/pc/work_search',
    '/web/api/media/aweme/search/post']);
  const METRICS = '/web/api/creator/item/list';
  const id = value => typeof value === 'string' && /^[1-9]\d{0,29}$/.test(value) ? value :
    Number.isSafeInteger(value) && value > 0 ? String(value) : null;
  const profileId = value => typeof value === 'string' && /^[A-Za-z0-9_-]{10,200}$/.test(value) ? value : null;
  const scalar = value => typeof value === 'string' ? value.slice(0, 4096) :
    typeof value === 'number' && Number.isFinite(value) ? value : null;
  let accountId = null, accountProfileId = null, latestList = null, sequence = 0, generation = 0;
  let metricsPage = null, listAccountId = null, listProfileId = null;
  function emit() {
    window.postMessage({type: 'MCN_NOTE_OBSERVATION_V2', platform: 'douyin', accountId,
      accountProfileId: accountProfileId || (latestList && listAccountId === accountId ? listProfileId : null), latestList}, ORIGIN);
  }
  function urlOf(value) {
    try {
      const url = new URL(value, ORIGIN);
      const path = url.pathname.replace(/\/$/, '');
      return url.origin === ORIGIN && (IDENTITIES.has(path) || LISTS.has(path) || path === METRICS) ? {url, path} : null;
    } catch { return null; }
  }
  function begin(value) {
    const route = urlOf(value);
    if (!route) return null;
    if (!IDENTITIES.has(route.path)) {
      generation++;
      latestList = null;
      if (route.path !== '/web/api/media/aweme/search/post') metricsPage = null;
      emit();
    }
    return {...route, generation, accountId};
  }
  function accept(request, body) {
    if (!request) return;
    const {url, path} = request;
    if (IDENTITIES.has(path)) {
      const user = path === '/web/api/media/user/info' ? body?.user : body;
      const next = body?.status_code === 0 ? id(user?.uid) : null;
      if (!next) {
        accountId = null; accountProfileId = null; latestList = null; metricsPage = null; generation++; emit(); return;
      }
      if (accountId && accountId !== next) {
        latestList = null; metricsPage = null; generation++; accountProfileId = null;
      }
      if (latestList && listAccountId !== next) latestList = null;
      accountId = next;
      accountProfileId = profileId(user.sec_uid) || profileId(user.sec_user_id) || accountProfileId;
      emit(); return;
    }
    if (request.generation !== generation || (request.accountId && request.accountId !== accountId)) return;
    const requestedOwner = url.searchParams.get('user_id');
    if (requestedOwner && accountId && requestedOwner !== accountId) return;
    if (body?.status_code !== 0) return;
    if (path === METRICS) {
      if (Array.isArray(body.items) && body.items.length <= 100) {
        metricsPage = {accountId: accountId || id(requestedOwner), rows: new Map(body.items.map(item => [id(item.id), item.metrics]))};
      }
      return;
    }
    if (!Array.isArray(body.aweme_list) || body.aweme_list.length > 100) return;
    const authors = new Set(body.aweme_list.map(row => id(row.author?.uid)).filter(Boolean));
    const owner = accountId || id(requestedOwner) || (authors.size === 1 ? [...authors][0] : null);
    if (!owner || authors.size > 1 || (authors.size && !authors.has(owner))) return;
    // Only use profile IDs from authors whose exact UID matches the list owner.
    const profiles = new Set(body.aweme_list.filter(row => id(row.author?.uid) === owner)
      .map(row => profileId(row.author.sec_uid) || profileId(row.author.sec_user_id)).filter(Boolean));
    listProfileId = profiles.size === 1 ? [...profiles][0] : null;
    listAccountId = owner;
    const items = new Map((Array.isArray(body.items) ? body.items : []).slice(0, 100).map(item => [id(item.id), item.metrics]));
    const rows = body.aweme_list.map(row => {
      const noteId = id(row.aweme_id || row.item_id);
      const authorId = id(row.author?.uid);
      if (authorId && authorId !== owner) return null;
      const metrics = items.get(noteId) || (metricsPage?.accountId === owner && metricsPage.rows.get(noteId)) || row.metrics || {};
      return {
        id: noteId, title: scalar(row.desc), post_time: scalar(row.create_time),
        cover_url: scalar(row.video?.cover?.url_list?.[0] || row.images?.[0]?.url_list?.[0]),
        type: Array.isArray(row.images) && row.images.length ? 1 : 2,
        // Missing visibility is conservative: only the account owner may see it.
        visibility: row.status?.private_status === 0 ? 'unknown' : 'owner_only',
        imp_count: null, read_count: scalar(metrics.view_count), coverClickRate: scalar(metrics.cover_click_rate),
        like_count: scalar(metrics.like_count), comment_count: scalar(metrics.comment_count),
        fav_count: scalar(metrics.favorite_count), increase_fans_count: null,
        share_count: scalar(metrics.share_count), view_time_avg: scalar(metrics.avg_view_second), danmaku_count: scalar(metrics.danmaku_count),
      };
    });
    if (rows.some(row => row === null)) return;
    latestList = {sequence: ++sequence, captured_at: new Date().toISOString(), success: true,
      total: Number.isSafeInteger(body.total) ? body.total : null, meta: {page_num: 1}, rows};
    metricsPage = null;
    emit();
  }
  function parse(request, text) {
    try { if (text.length < 2_000_000) accept(request, JSON.parse(text)); } catch { /* Keep the page working. */ }
  }
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    const request = begin(String(url));
    if (request) this.addEventListener('load', () => {
      try {
        if (this.status !== 200) return;
        if (this.responseType === 'json') accept(request, this.response);
        else if (!this.responseType || this.responseType === 'text') parse(request, this.responseText);
      } catch { /* Ignore incompatible responses. */ }
    }, {once: true});
    return open.call(this, method, url, ...rest);
  };
  const originalFetch = window.fetch;
  window.fetch = async function(...args) {
    const input = args[0];
    const request = begin(typeof input === 'string' ? input : input instanceof URL ? input.href : input?.url);
    const response = await originalFetch.apply(this, args);
    if (request && response.ok) response.clone().text().then(text => parse(request, text)).catch(() => {});
    return response;
  };
  window.addEventListener('message', event => {
    if (event.source === window && event.origin === ORIGIN && event.data?.type === 'MCN_NOTE_OBSERVATION_READ_V2') emit();
  });
})();
