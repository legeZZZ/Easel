// Only observes two exact, page-initiated responses. No request headers or cookies.
(() => {
  const LIST = '/api/galaxy/creator/datacenter/note/analyze/list';
  const IDENTITY = '/api/galaxy/user/info';
  const FIELDS = ['id', 'title', 'cover_url', 'post_time', 'type', 'imp_count', 'read_count',
    'coverClickRate', 'like_count', 'comment_count', 'fav_count', 'increase_fans_count',
    'share_count', 'view_time_avg', 'danmaku_count'];
  let latestList = null, accountId = null, sequence = 0;
  function emit() {
    window.postMessage({type: 'MCN_NOTE_OBSERVATION_V2', accountId, latestList}, location.origin);
  }
  function accept(rawUrl, body) {
    try {
      const url = new URL(rawUrl, location.origin);
      if (url.origin !== 'https://creator.xiaohongshu.com') return;
      if (url.pathname === IDENTITY && body?.success === true && /^[a-f0-9]{24}$/.test(body.data?.userId)) {
        if (accountId && accountId !== body.data.userId) latestList = null;
        accountId = body.data.userId;
        emit();
      }
      if (url.pathname !== LIST) return;
      const rows = body?.data?.note_infos;
      const meta = Object.fromEntries(['post_begin_time', 'post_end_time', 'type', 'page_size', 'page_num']
        .map(key => [key, Number(url.searchParams.get(key))]));
      latestList = {sequence: ++sequence, captured_at: new Date().toISOString(), meta,
        success: body?.success === true && body?.data?.result?.success !== false && Array.isArray(rows),
        total: body?.data?.total,
        rows: Array.isArray(rows) && rows.length <= 100 ? rows.map(row => Object.fromEntries(
          FIELDS.map(key => [key, typeof row[key] === 'string' ? row[key].slice(0, 4096) :
            typeof row[key] === 'number' ? row[key] : null]))) : []};
      emit();
    } catch { /* An observer must never break the original page. */ }
  }
  function allowed(rawUrl) {
    try { const u = new URL(rawUrl, location.origin); return u.origin === location.origin &&
      (u.pathname === LIST || u.pathname === IDENTITY); } catch { return false; }
  }
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    const requestUrl = String(url);
    if (allowed(requestUrl)) this.addEventListener('load', () => {
      try {
        if (this.status !== 200) return;
        if (this.responseType === 'json') accept(requestUrl, this.response);
        else if ((!this.responseType || this.responseType === 'text') && this.responseText.length < 2_000_000)
          accept(requestUrl, JSON.parse(this.responseText));
      } catch { /* Ignore unrelated / malformed data. */ }
    }, {once: true});
    return open.call(this, method, url, ...rest);
  };
  const originalFetch = window.fetch;
  window.fetch = async function(...args) {
    const response = await originalFetch.apply(this, args);
    const input = args[0];
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input?.url;
    if (allowed(url) && response.ok) {
      response.clone().text().then(text => {
        if (text.length < 2_000_000) accept(url, JSON.parse(text));
      }).catch(() => {});
    }
    return response;
  };
  window.addEventListener('message', event => {
    if (event.source === window && event.origin === location.origin && event.data?.type === 'MCN_NOTE_OBSERVATION_READ_V2') emit();
  });
})();
