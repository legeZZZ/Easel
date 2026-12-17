(() => {
  const origin = 'https://channels.weixin.qq.com';
  const root = window.top;
  try { if (root.location.origin !== origin) return; } catch { return; }
  const key = Symbol.for('mcn.channels.observer.v1');
  // The content micro-app may use a same-origin frame. Keep one request order per tab.
  if (window === root && !root[key]) {
    let accountId = null, latestList = null, sequence = 0, generation = 0;
    const versions = {auth: 0, list: 0};
    function emit() {
      root.postMessage({type: 'MCN_NOTE_OBSERVATION_V2', platform: 'wechat_channels', accountId, latestList}, origin);
    }
    root.addEventListener('message', event => {
      if (event.source === root && event.origin === origin && event.data?.type === 'MCN_NOTE_OBSERVATION_READ_V2') emit();
    });
    // Logging out or switching finder in another tab invalidates in-flight lists.
    root.addEventListener('storage', event => {
      if (event.key === 'finder_username' || event.key === null) {
        generation++;
        accountId = latestList = null;
        emit();
      }
    });
    root[key] = kind => {
      const url = new URL(root.location.href);
      if (kind === 'list' && (!/^\/platform\/post\/list\/?$/.test(url.pathname) ||
          (url.searchParams.get('tab') || 'post') !== 'post')) return;
      const version = ++versions[kind];
      if (kind === 'auth') {
        generation++;
        accountId = null;
      }
      latestList = null;
      emit();
      const epoch = generation;
      return body => {
        if (versions[kind] !== version || epoch !== generation) return;
        const data = body?.data;
        if (!data || Number(body.errCode ?? body.errcode ?? 0) || Number(data.baseResp?.errcode ?? 0)) return;
        if (kind === 'auth') {
          const id = data.finderUser?.finderUsername;
          if (typeof id === 'string' && /^[\w.-][\w.@-]{0,119}$/.test(id)) accountId = id;
        } else if (Array.isArray(data.list)) {
          const rows = data.list.flatMap(post => {
            if (!post || post.isPreview === true || Number(post.isPreview) === 1 || Number(post.effectiveTime) > Date.now() / 1000) return [];
            const id = post.objectId;
            if (typeof id !== 'string' && !Number.isSafeInteger(id)) return [];
            return [{id: String(id), title: post.desc?.description, post_time: post.createTime,
              type: post.desc?.mediaType === 2 ? 1 : 2,
              visibility: Number(post.visibleType) === 1 ? 'unknown' : 'owner_only',
              read_count: post.readCount, like_count: post.favCount, recommend_count: post.likeCount,
              comment_count: post.commentCount, share_count: post.forwardAggregationCount}];
          });
          latestList = {success: true, sequence: ++sequence, captured_at: Date.now(), rows, total: data.totalCount};
        }
        emit();
      };
    };
  }

  function begin(input) {
    try {
      const url = new URL(input?.url || input, root.location.href);
      if (url.origin !== origin) return;
      const path = url.pathname.replace(/^\/micro\/content\//, '/').replace(/\/$/, '');
      if (path === '/cgi-bin/mmfinderassistant-bin/auth/auth_data') return root[key]?.('auth');
      if (path === '/cgi-bin/mmfinderassistant-bin/post/post_list') return root[key]?.('list');
    } catch { /* Ignore unrelated or inaccessible frames. */ }
  }
  function parse(text) {
    // Preserve unquoted uint64 object IDs before JSON.parse converts them to doubles.
    return JSON.parse(text.replace(/("objectId"\s*:\s*)(\d{16,30})(?=\s*[,}])/g, '$1"$2"'));
  }
  const original = window.fetch;
  window.fetch = function (...args) {
    const finish = begin(args[0]);
    const promise = original.apply(this, args);
    if (finish) promise.then(response => {
      if (response.ok) return response.clone().text().then(parse).then(finish);
    }).catch(() => {});
    return promise;
  };
  const requests = new WeakMap();
  const {open, send} = XMLHttpRequest.prototype;
  XMLHttpRequest.prototype.open = function (method, url, ...args) {
    requests.set(this, url);
    return open.call(this, method, url, ...args);
  };
  XMLHttpRequest.prototype.send = function (...args) {
    const finish = begin(requests.get(this));
    if (finish) this.addEventListener('loadend', () => {
      if (this.status !== 200) return;
      try { finish(this.responseType === 'json' ? this.response : parse(this.responseText)); }
      catch { /* Leave the snapshot empty on malformed responses. */ }
    }, {once: true});
    return send.apply(this, args);
  };
})();
