(() => {
  const origin = 'https://channels.weixin.qq.com';
  const root = window.top;
  try { if (root.location.origin !== origin) return; } catch { return; }
  const key = Symbol.for('mcn.channels.observer.v1');
  const validAccount = id => typeof id === 'string' && /^[\w.-][\w.@-]{0,119}$/.test(id);
  function onList() {
    const url = new URL(root.location.href);
    return /^\/platform\/post\/list\/?$/.test(url.pathname) && (url.searchParams.get('tab') || 'post') === 'post';
  }
  function project(posts) {
    return posts.flatMap(post => {
      if (!post || Number(post.isPreview ?? post.is_preview) === 1) return [];
      const effective = Number(post.effectiveTime ?? post.effective_time);
      if ((effective < 1e11 ? effective * 1000 : effective) > Date.now()) return [];
      const rawId = post.objectId ?? post.object_id;
      const id = typeof rawId === 'string' || Number.isSafeInteger(rawId) ? String(rawId) : null;
      return [{id, title: post.desc?.description, post_time: post.createTime ?? post.create_time,
        type: (post.desc?.mediaType ?? post.desc?.media_type) === 2 ? 1 : 2,
        visibility: Number(post.visibleType ?? post.visible_type) === 1 ? 'unknown' : 'owner_only',
        read_count: post.readCount ?? post.read_count, like_count: post.favCount ?? post.fav_count,
        recommend_count: post.likeCount ?? post.like_count, comment_count: post.commentCount ?? post.comment_count,
        share_count: post.forwardAggregationCount ?? post.forward_aggregation_count}];
    });
  }

  // The list micro-app may render from cache or in a separate JS realm.
  // Only read visible feed items, never drafts, hidden tabs or unrelated component data.
  function renderedPosts() {
    const lists = [];
    const seen = new Set();
    function inspect(scope) {
      if (!scope || seen.has(scope)) return;
      seen.add(scope);
      for (const list of scope.querySelectorAll('.post-list-body')) {
        const items = [...list.querySelectorAll('.post-feed-item')].filter(el => el.getClientRects().length);
        if (items.length) lists.push(items.map(el => el.__vue__?.post ?? el.__vue__?.$props?.post));
      }
      for (const host of scope.querySelectorAll('wujie-app,iframe')) {
        if (host.shadowRoot) inspect(host.shadowRoot);
        try {
          if (host.contentDocument && host.getClientRects().length) inspect(host.contentDocument);
        } catch { /* Cross-origin frames are outside the collector. */ }
      }
    }
    inspect(root.document);
    if (lists.length > 1) return {reason: 'multiple'};
    if (!lists.length) return {reason: 'unseen'};
    if (lists[0].some(post => !post)) return {reason: 'format'};
    return {rows: project(lists[0])};
  }

  if (window === root && !root[key]) {
    let accountId = null, latestList = null, sequence = 0, generation = 0;
    let authState = 'unseen', listState = 'unseen', previousId = null;
    let pendingStorageId = null;
    let authCode = null, blocked = null;
    const versions = {auth: 0, list: 0};
    function emit(readId, reason) {
      root.postMessage({type: 'MCN_NOTE_OBSERVATION_V2', platform: 'wechat_channels',
        accountId, latestList, readId, reason, authCode: reason === 'auth' || reason === 'http' ? authCode : null}, origin);
    }
    function pageIdentity() {
      const user = root._store?.userStore;
      return user?.finder?.finderUsername || user?.finderUsername;
    }
    function reset(reason, code = null) {
      authCode = code;
      blocked = reason;
      generation++;
      accountId = previousId = latestList = pendingStorageId = null;
      authState = listState = reason;
      emit();
    }
    function read(readId) {
      if (!onList()) return emit(readId, 'route');
      if (blocked && authState !== 'loading') return emit(readId, blocked);
      const user = root._store?.userStore;
      if (user?.isExpired === true) {
        reset('expired');
        return emit(readId, 'expired');
      }
      const needsPage = authState === 'decode' || authState === 'network';
      if (!needsPage && !['unseen', 'missing', 'ready'].includes(authState)) return emit(readId, authState);
      if (listState === 'loading') return emit(readId, 'loading');
      const currentId = pageIdentity();
      const knownId = accountId || previousId || pendingStorageId;
      if (needsPage && (!currentId || user?.isExpired !== false)) return emit(readId, authState);
      if (currentId && !validAccount(currentId)) return emit(readId, 'identifier');
      if (knownId && currentId && knownId !== currentId) {
        reset('changed');
        return emit(readId, 'changed');
      }
      // A partial auth reply may omit finderUser. Require the live page's identity
      // in that case; never authorize an upload from a cached username alone.
      if (authState === 'missing' && !currentId) return emit(readId, 'missing');
      if (!accountId && validAccount(currentId)) accountId = previousId = currentId;
      if (!accountId) return emit(readId, 'identity');
      pendingStorageId = null;
      if (!['unseen', 'format', 'ready', 'rendered'].includes(listState)) return emit(readId, listState);
      // Unreadable transport: only trust works visible under the live, non-expired account.
      if (needsPage || listState !== 'ready') {
        const {rows, reason} = renderedPosts();
        if (!rows) {
          latestList = null;
          if (needsPage && reason === 'unseen') return emit(readId, authState);
          return emit(readId, listState === 'format' ? 'format' : reason);
        }
        if (JSON.stringify(latestList?.rows) !== JSON.stringify(rows)) {
          latestList = {success: true, sequence: ++sequence, captured_at: Date.now(), rows, total: null};
        }
        listState = 'rendered';
      }
      emit(readId);
    }
    root.addEventListener('message', event => {
      if (event.source !== root || event.origin !== origin || event.data?.type !== 'MCN_NOTE_OBSERVATION_READ_V2') return;
      const id = event.data.readId;
      if (!id) return emit();
      try { read(id); } catch { emit(id, 'format'); }
    });
    root.addEventListener('storage', event => {
      if (event.key !== 'finder_username' && event.key !== null) return;
      if (event.storageArea && event.storageArea !== root.localStorage) return;
      if (!event.newValue) return reset('logout');
      // The first write in another tab is not evidence of an account switch.
      const knownId = accountId || previousId || pageIdentity();
      const expected = knownId || pendingStorageId || event.oldValue;
      if (expected && event.newValue !== expected) return reset('changed');
      if (!knownId) pendingStorageId = event.newValue;
    });
    root[key] = kind => {
      if (kind === 'list' && !onList()) return;
      const version = ++versions[kind];
      if (kind === 'auth') {
        previousId = accountId || previousId;
        authState = 'loading';
        accountId = null;
      } else {
        latestList = null;
        listState = 'loading';
      }
      emit();
      const epoch = generation;
      return (body, problem, status) => {
        if (versions[kind] !== version || epoch !== generation) return;
        const data = body?.data ?? body;
        const code = Number(body?.errCode ?? body?.errcode ?? body?.err_code ?? 0) ||
          Number(data?.baseResp?.errcode ?? data?.baseResp?.errCode ?? data?.base_resp?.errcode ?? 0);
        if (kind === 'auth') {
          if (problem === 'http') return reset('http', status);
          if (code) return reset('auth', code);
          if (problem || !body || typeof body !== 'object') {
            authState = problem || 'decode';
            emit();
            return;
          }
          const finder = data?.finderUser ?? data?.finder_user;
          const id = finder?.finderUsername ?? finder?.finder_username;
          if (id == null || id === '') {
            authState = 'missing';
          } else {
            if (!validAccount(id)) return reset('identifier');
            if (pendingStorageId && pendingStorageId !== id) return reset('changed');
            pendingStorageId = null;
            if (previousId && previousId !== id) reset('changed');
            if (blocked && listState === blocked && blocked !== 'changed') listState = 'unseen';
            blocked = authCode = null;
            accountId = previousId = id;
            authState = 'ready';
          }
        } else if (problem || code || !Array.isArray(data?.list)) {
          listState = code || problem === 'http' || problem === 'network' ? 'failed' : 'format';
        } else {
          latestList = {success: true, sequence: ++sequence, captured_at: Date.now(),
            rows: project(data.list), total: data.totalCount};
          listState = 'ready';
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
      // Sub-apps authenticate independently. Only the main page owns the selected finder.
      if (window === root && path === '/cgi-bin/mmfinderassistant-bin/auth/auth_data') return root[key]?.('auth');
      if (path === '/cgi-bin/mmfinderassistant-bin/post/post_list') return root[key]?.('list');
    } catch { /* Ignore unrelated or inaccessible frames. */ }
  }
  function parse(text) {
    // Preserve unquoted uint64 object IDs before JSON.parse converts them to doubles.
    return JSON.parse(text.trim().replace(/("(?:objectId|object_id)"\s*:\s*)(-?\d{16,30})(?=\s*[,}])/g, '$1"$2"'));
  }
  function consume(finish, raw) {
    let body = raw;
    try {
      if (typeof body === 'string') body = parse(body);
      if (typeof body === 'string') body = parse(body);
    } catch { return finish(null, 'decode'); }
    finish(body);
  }
  const original = window.fetch;
  window.fetch = function (...args) {
    const finish = begin(args[0]);
    const promise = original.apply(this, args);
    if (finish) promise.then(response => {
      if (!response.ok) return finish(null, response.status ? 'http' : 'network', response.status);
      return response.clone().text().then(text => consume(finish, text));
    }, () => finish(null, 'network')).catch(() => finish(null, 'decode'));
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
      if (!this.status) return finish(null, 'network');
      if (this.status < 200 || this.status >= 300) return finish(null, 'http', this.status);
      try {
        switch (this.responseType) {
          case 'arraybuffer': return consume(finish, new TextDecoder().decode(this.response));
          case 'blob': return this.response.text().then(text => consume(finish, text)).catch(() => finish(null, 'decode'));
          case 'json': return consume(finish, this.response);
          case '': case 'text': return consume(finish, this.responseText);
          default: return finish(null, 'decode');
        }
      } catch { finish(null, 'decode'); }
    }, {once: true});
    return send.apply(this, args);
  };
})();
