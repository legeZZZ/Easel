'use strict';

const hotspotBriefing = (() => {
  const STORAGE_ALWAYS_OPEN_KEY = 'hb_always_open_angles';
  const statusBadges = {
    web_verified: '已核实近期报道',
    native_summary: '原榜自带导语',
    headline_only: '刚上榜 · 仅标题线索',
    degraded_retryable: '基础热榜线索',
    pending: '待核实报道详情',
    loading: '正在核实最新报道…',
  };

  let mode = 'curated';          // 'curated' | 'raw_top'
  let briefTrack = 'main';       // 'main' | 'health' | 'insurance' | 'ai'
  let activeTheme = '';          // '' = all themes
  const expandedThemes = new Set();
  let payload = null;
  let clusterMap = new Map();    // any member_topic_id -> cluster
  let listReqSeq = 0;
  const enrichInflight = new Map(); // topic_id -> Promise
  let anglesOpen = false;
  let lastTopicForDraft = null;
  let lastSavedSparkKey = '';
  let savingSpark = false;

  function safeGetStorage(key) {
    try {
      return window.localStorage.getItem(key) || '';
    } catch {
      return '';
    }
  }

  function safeSetStorage(key, val) {
    try {
      window.localStorage.setItem(key, val);
    } catch {}
  }

  function alwaysOpenAngles() {
    return safeGetStorage(STORAGE_ALWAYS_OPEN_KEY) === '1';
  }

  function isActiveView() {
    return Boolean(
      state.user &&
      !state.user.must_change_password &&
      !isRestrictedAgent(state.user) &&
      !currentArchiveBoard()
    );
  }

  function syncLegacyTrack(nextBriefTrack) {
    const mapped = nextBriefTrack === 'insurance' ? 'insurance' : nextBriefTrack === 'ai' ? 'ai' : 'health';
    const changed = state.track !== mapped;
    state.track = mapped;
    if ($('insurance-track-intro')) {
      $('insurance-track-intro').hidden = nextBriefTrack !== 'insurance';
    }
    return changed;
  }

  function findCluster(topicId) {
    if (!topicId) return null;
    return clusterMap.get(Number(topicId)) || null;
  }

  function rebuildClusterMap(items) {
    clusterMap = new Map();
    const compatMap = new Map();
    for (const item of items || []) {
      for (const tid of item.member_topic_ids || [item.topic_id]) {
        clusterMap.set(Number(tid), item);
      }
      compatMap.set(Number(item.topic_id), item);
      for (const peer of item.folded_peers || []) {
        for (const tid of peer.member_topic_ids || [peer.topic_id]) {
          clusterMap.set(Number(tid), peer);
        }
        compatMap.set(Number(peer.topic_id), peer);
      }
    }
    state.spotlight.set(spotlightKey(), compatMap);
  }

  function matchesQuery(cluster, q) {
    if (!q) return true;
    const hay = [
      cluster.title,
      cluster.one_liner,
      cluster.what_happened,
      cluster.public_focus,
      cluster.theme_label,
      ...(cluster.platform_headlines || []).map(h => h.title),
      ...(cluster.multi_angles || []).map(a => `${a.role} ${a.title} ${a.rationale}`),
      ...(cluster.grok_angles || []).map(a => `${a.angle} ${a.reason}`),
    ].filter(Boolean).join(' ').toLowerCase();
    return hay.includes(q);
  }

  function renderModeAndTrackControls() {
    const modeWrap = $('briefing-mode-switch');
    if (modeWrap) {
      for (const btn of modeWrap.querySelectorAll('button[data-mode]')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.mode === mode));
      }
    }
    const trackWrap = $('tracks');
    if (trackWrap) {
      for (const btn of trackWrap.querySelectorAll('button[data-brief-track]')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.briefTrack === briefTrack));
      }
    }
  }

  function renderThemeBar() {
    const bar = $('briefing-themes');
    if (!bar) return;
    const themes = payload?.themes || [];
    if (!themes.length) {
      bar.hidden = true;
      bar.replaceChildren();
      return;
    }
    bar.hidden = false;
    const total = payload?.total_clusters || 0;
    const allBtn = el('button', undefined, 'briefing-theme-chip');
    allBtn.type = 'button';
    allBtn.setAttribute('aria-pressed', String(!activeTheme));
    allBtn.append(el('span', '全部题材'), el('small', String(total)));
    allBtn.addEventListener('click', () => {
      if (!activeTheme) return;
      activeTheme = '';
      renderList({ preserveSelection: true });
    });

    const chips = [allBtn];
    for (const th of themes) {
      const btn = el('button', undefined, 'briefing-theme-chip');
      btn.type = 'button';
      btn.setAttribute('aria-pressed', String(activeTheme === th.theme_key));
      const countText = mode === 'curated' && th.folded > 0
        ? `${th.visible}+${th.folded}`
        : String(th.total);
      btn.append(el('span', th.theme_label), el('small', countText));
      btn.addEventListener('click', () => {
        activeTheme = activeTheme === th.theme_key ? '' : th.theme_key;
        renderList({ preserveSelection: true });
      });
      chips.push(btn);
    }
    bar.replaceChildren(...chips);
  }

  function buildTopicCardNode(cluster, displayRank, isFoldedPeer = false) {
    const li = el('li');
    const btn = el('button', undefined, isFoldedPeer ? 'ranked-topic is-folded-peer' : 'ranked-topic');
    btn.type = 'button';
    btn.dataset.topic = String(cluster.topic_id);
    const isSelected = (cluster.member_topic_ids || [cluster.topic_id]).includes(Number(state.topic));
    btn.setAttribute('aria-pressed', String(isSelected));

    const content = el('span');
    const topRow = el('span', undefined, 'briefing-item-top');
    const themeTag = el('span', cluster.theme_label, 'tag-theme');
    themeTag.dataset.theme = cluster.theme_key;
    topRow.append(themeTag);

    if (cluster.rising && cluster.rising.length) {
      const rise = el('span', '持续上升', 'tag tag-rise');
      rise.title = cluster.rising.map(p => `${p.label} ${p.ranks.join(' → ')}`).join(' · ');
      topRow.append(rise);
    }
    if (cluster.merged_count > 1 || (cluster.platform_headlines && cluster.platform_headlines.length > 1)) {
      const platCount = new Set((cluster.platform_headlines || cluster.signals || []).map(s => s.platform)).size;
      const label = platCount > 1 ? `${platCount} 平台同事件` : `聚合 ${cluster.merged_count} 条热搜`;
      topRow.append(el('span', label, 'tag-merged'));
    }
    content.append(topRow);

    content.append(el('span', cluster.title, 'briefing-item-title'));

    const summaryLine = cluster.one_liner || '点击查看并核实该热搜新闻背景…';
    const oneLinerEl = el('span', summaryLine, cluster.one_liner ? 'briefing-item-oneliner' : 'briefing-item-oneliner is-muted');
    oneLinerEl.dataset.onelinerFor = String(cluster.topic_id);
    content.append(oneLinerEl);

    const sourcesText = (cluster.signals || []).slice(0, 3).map(s => `${s.label} #${s.rank}`).join(' · ');
    const metaParts = [];
    if (!cluster.in_board && cluster.last_seen_at) {
      metaParts.push(`上次在榜 ${formatted(cluster.last_seen_at)}`);
    }
    if (sourcesText) metaParts.push(sourcesText);
    if (!state.platform && typeof cluster.heat_score === 'number') {
      metaParts.push(`热度 ${cluster.heat_score.toFixed(1)}`);
    }
    content.append(el('span', metaParts.join(' · '), 'briefing-item-meta'));

    btn.append(el('span', String(displayRank), 'rank'), content);
    btn.addEventListener('click', () => {
      selectCluster(cluster, { userInitiated: true });
      if (window.matchMedia('(max-width: 790px)').matches) {
        $('topic-title')?.scrollIntoView({ block: 'start' });
      }
    });
    li.append(btn);
    return li;
  }

  function renderList({ preserveSelection = true } = {}) {
    if (!isActiveView()) return;
    renderModeAndTrackControls();
    renderThemeBar();

    const snapshot = currentSnapshot();
    const platforms = snapshot?.platforms || [];
    const platformObj = platforms.find(item => item.platform === state.platform);
    const modeTitle = mode === 'raw_top' ? '全网热榜 Top 30' : '今日可切入事件精选';
    $('ranking-title').textContent = state.platform
      ? `${platformObj?.label || '单平台'} · ${modeTitle}`
      : modeTitle;

    const query = ($('query')?.value || '').trim().toLowerCase();
    const items = payload?.items || [];

    // Flatten when searching or filtering a specific single theme so folded items appear directly
    const flattenFolded = Boolean(query || activeTheme || mode === 'raw_top');
    const period = state.hours >= 72 ? `近 ${state.hours / 24} 天` : `近 ${state.hours} 小时`;

    const domRows = [];
    const selectableClusters = [];
    let rankCounter = 0;

    for (const cluster of items) {
      if (activeTheme && cluster.theme_key !== activeTheme) continue;
      if (flattenFolded) {
        const candidates = [cluster, ...(cluster.folded_peers || [])];
        for (const cand of candidates) {
          if (!matchesQuery(cand, query)) continue;
          rankCounter += 1;
          selectableClusters.push(cand);
          domRows.push(buildTopicCardNode(cand, state.platform && cand.signals[0] ? cand.signals[0].rank : rankCounter, false));
        }
      } else {
        if (matchesQuery(cluster, query)) {
          rankCounter += 1;
          selectableClusters.push(cluster);
          domRows.push(buildTopicCardNode(cluster, state.platform && cluster.signals[0] ? cluster.signals[0].rank : rankCounter, false));
        }
        const peers = cluster.folded_peers || [];
        if (peers.length > 0) {
          const isExpanded = expandedThemes.has(cluster.theme_key);
          const foldLi = el('li', undefined, 'briefing-fold-row');
          const foldBtn = el('button', undefined, 'briefing-fold-toggle');
          foldBtn.type = 'button';
          foldBtn.setAttribute('aria-expanded', String(isExpanded));
          foldBtn.append(
            el('span', isExpanded
              ? `收起其余 ${peers.length} 条「${cluster.theme_label}」同类热点`
              : `同属「${cluster.theme_label}」还有 ${peers.length} 条热点（已折叠防刷屏）`),
            el('span', isExpanded ? '▴' : '展开 ▾')
          );
          foldBtn.addEventListener('click', () => {
            if (expandedThemes.has(cluster.theme_key)) expandedThemes.delete(cluster.theme_key);
            else expandedThemes.add(cluster.theme_key);
            renderList({ preserveSelection: true });
          });
          foldLi.append(foldBtn);
          domRows.push(foldLi);

          if (isExpanded) {
            for (const peer of peers) {
              rankCounter += 1;
              selectableClusters.push(peer);
              domRows.push(buildTopicCardNode(peer, state.platform && peer.signals[0] ? peer.signals[0].rank : rankCounter, true));
            }
          }
        }
      }
    }

    const captionParts = [period];
    if (payload) {
      if (query || activeTheme) {
        captionParts.push(`${selectableClusters.length} 个匹配事件`);
      } else {
        captionParts.push(`精选 ${items.length} 个代表事件`);
        if (payload.folded_count > 0 && mode === 'curated') {
          captionParts.push(`自动折叠 ${payload.folded_count} 条同类`);
        }
        if (payload.merged_duplicates_count > 0) {
          captionParts.push(`合并 ${payload.merged_duplicates_count} 条重复热搜`);
        }
      }
    }
    $('ranking-caption').textContent = captionParts.join(' · ');

    if (!domRows.length) {
      const msg = !payload ? '正在汇总去重热点与新闻背景…'
        : query || activeTheme ? '当前筛选下没有匹配的热点事件'
        : '该时段暂无符合条件的热点事件，可切换至「全网热榜 Top 30」查看全部';
      $('ranking').replaceChildren(el('li', msg, 'empty'));
    } else {
      $('ranking').replaceChildren(...domRows);
    }

    // Preserve active selection only if it remains visible in the current filtered selectableClusters
    const existingSelected = preserveSelection && state.topic
      ? selectableClusters.find(c => (c.member_topic_ids || [c.topic_id]).includes(Number(state.topic))) || null
      : null;
    if (existingSelected) {
      selectCluster(existingSelected, { userInitiated: false });
    } else if (selectableClusters.length > 0) {
      selectCluster(selectableClusters[0], { userInitiated: true });
    } else {
      clearDetailView();
    }
  }

  function clearDetailView() {
    state.topic = null;
    state.chart = null;
    state.trendRevision++;
    lastTopicForDraft = null;
    $('topic-title').textContent = '选择左侧列表中的热点事件';
    if ($('briefing-detail-theme')) $('briefing-detail-theme').hidden = true;
    if ($('briefing-refresh-btn')) $('briefing-refresh-btn').hidden = true;
    if ($('briefing-what-happened')) {
      $('briefing-what-happened').textContent = '点选左侧任意热点，即可查看 30 秒事件前因后果、网友关注槽点与多视角切入参考。';
    }
    if ($('briefing-focus-block')) $('briefing-focus-block').hidden = true;
    if ($('briefing-variants-block')) $('briefing-variants-block').hidden = true;
    if ($('briefing-sources-list')) $('briefing-sources-list').replaceChildren();
    if ($('briefing-multi-angles')) $('briefing-multi-angles').replaceChildren();
    clearCanvasBitmap();
  }

  function clearCanvasBitmap() {
    const canvas = $('chart');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
  }

  function updateAnglesVisibility(open) {
    anglesOpen = Boolean(open);
    const body = $('briefing-angles-body');
    const btn = $('briefing-reveal-angles');
    if (body) body.hidden = !anglesOpen;
    if (btn) {
      btn.setAttribute('aria-expanded', String(anglesOpen));
      btn.textContent = anglesOpen
        ? '🙈 收起参考切口（切回午会盲猜）'
        : '👀 大家先聊 30 秒怎么切 · 点击揭晓多视角参考切口 ▾';
    }
    if (anglesOpen && state.topic) {
      void editorialDesk.syncOptions();
    }
  }

  function renderDetailCard(cluster, { loading = false } = {}) {
    $('topic-title').textContent = cluster.title;
    const themeBadge = $('briefing-detail-theme');
    if (themeBadge) {
      themeBadge.textContent = cluster.theme_label;
      themeBadge.dataset.theme = cluster.theme_key;
      themeBadge.hidden = false;
    }
    const refreshBtn = $('briefing-refresh-btn');
    if (refreshBtn) {
      refreshBtn.hidden = false;
      refreshBtn.disabled = loading;
    }

    const statusEl = $('briefing-source-status');
    if (statusEl) {
      const stKey = loading ? 'loading' : (cluster.source_status || 'pending');
      statusEl.dataset.status = stKey;
      statusEl.textContent = statusBadges[stKey] || statusBadges.pending;
    }

    const whatEl = $('briefing-what-happened');
    if (whatEl) {
      if (cluster.what_happened) {
        whatEl.textContent = cluster.what_happened;
      } else if (loading) {
        whatEl.textContent = '正在实时检索权威报道并提炼事件前因后果，请稍候约 2~3 秒…';
      } else {
        whatEl.textContent = cluster.one_liner || '暂无详细导语，可点击右上角「刷新背景」或下方原榜链接查看。';
      }
    }

    const focusBlock = $('briefing-focus-block');
    const focusText = $('briefing-public-focus');
    if (focusBlock && focusText) {
      if (cluster.public_focus) {
        focusText.textContent = cluster.public_focus;
        focusBlock.hidden = false;
      } else {
        focusBlock.hidden = true;
      }
    }

    // Verified media & board links
    const sourcesRow = $('briefing-sources-list');
    if (sourcesRow) {
      const pills = [];
      const seenUrls = new Set();
      for (const src of cluster.sources || []) {
        const label = src.media || '报道来源';
        if (src.url && /^https?:\/\//i.test(src.url) && !seenUrls.has(src.url)) {
          seenUrls.add(src.url);
          const a = el('a', `🔗 ${label}`, 'briefing-source-pill');
          a.href = src.url;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          a.title = src.title || label;
          pills.push(a);
        } else {
          pills.push(el('span', label, 'briefing-source-pill'));
        }
      }
      for (const sig of cluster.signals || []) {
        if (sig.url && /^https?:\/\//i.test(sig.url) && !seenUrls.has(sig.url)) {
          seenUrls.add(sig.url);
          const a = el('a', `原榜 · ${sig.label} #${sig.rank}`, 'briefing-source-pill');
          a.href = sig.url;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          pills.push(a);
        }
      }
      if (pills.length) {
        sourcesRow.hidden = false;
        sourcesRow.replaceChildren(el('span', '信息出处：', 'src-caption'), ...pills);
      } else {
        sourcesRow.hidden = true;
        sourcesRow.replaceChildren();
      }
    }

    // Cross-platform headline comparison (great for huddle title intuition training)
    const variantsBlock = $('briefing-variants-block');
    const variantsList = $('briefing-variants-list');
    const variants = cluster.platform_headlines || [];
    if (variantsBlock && variantsList) {
      if (variants.length > 1) {
        variantsBlock.hidden = false;
        variantsList.replaceChildren(...variants.map(v => {
          const li = el('li');
          li.append(el('span', `${v.label} #${v.rank}`, 'briefing-variant-plat'));
          if (v.url && /^https?:\/\//i.test(v.url)) {
            const link = el('a', v.title);
            link.href = v.url;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            li.append(link);
          } else {
            li.append(el('span', v.title));
          }
          return li;
        }));
      } else {
        variantsBlock.hidden = true;
        variantsList.replaceChildren();
      }
    }

    // 3-perspective discussion angles
    const multiContainer = $('briefing-multi-angles');
    if (multiContainer) {
      const angles = cluster.multi_angles || [];
      multiContainer.replaceChildren(...angles.map(ang => {
        const card = el('article', undefined, 'briefing-role-card');
        card.append(
          el('span', ang.role || '切入视角', 'briefing-role-tag'),
          el('h4', ang.title || ''),
          el('p', ang.rationale || '')
        );
        const useBtn = el('button', '填入下方灵感框微调', 'quiet briefing-role-use');
        useBtn.type = 'button';
        useBtn.addEventListener('click', () => {
          const inp = $('briefing-spark-input');
          if (inp) {
            inp.value = ang.title || '';
            syncSparkButtonState();
            inp.focus();
          }
        });
        card.append(useBtn);
        return card;
      }));
    }
  }

  function selectCluster(cluster, { userInitiated = false } = {}) {
    if (!cluster) return;
    const prevPrimary = lastTopicForDraft;
    const isSameCluster = prevPrimary !== null && (cluster.member_topic_ids || [cluster.topic_id]).includes(Number(prevPrimary));
    state.topic = cluster.topic_id;
    lastTopicForDraft = cluster.topic_id;

    // Highlight active card in left list
    for (const button of $('ranking').querySelectorAll('button[data-topic]')) {
      const btnTid = Number(button.dataset.topic);
      const pressed = btnTid === cluster.topic_id;
      button.setAttribute('aria-pressed', String(pressed));
    }

    // Only reset blind-guess fold & spark input when user switches to a DIFFERENT event cluster!
    // (Protects draft input against 60s background dashboard polling!)
    if (!isSameCluster) {
      $('selection-status').hidden = true;
      state.chart = null;
      state.trendRevision++;
      clearCanvasBitmap();
      updateAnglesVisibility(alwaysOpenAngles());
      const inp = $('briefing-spark-input');
      if (inp) inp.value = '';
      const fb = $('briefing-spark-feedback');
      if (fb) {
        fb.hidden = true;
        fb.replaceChildren();
      }
      syncSparkButtonState();
    }

    const platforms = currentSnapshot()?.platforms || [];
    renderDetailCard(cluster, { loading: Boolean(cluster.needs_enrich) });
    renderTopicSources(platforms);
    renderTopicAngles();
    if (anglesOpen) {
      void editorialDesk.syncOptions();
    }

    // If trend chart disclosure is currently open, refresh trajectory immediately
    const trendFold = $('trend-disclosure');
    if (trendFold && trendFold.open && (!isSameCluster || !state.chart)) {
      void loadTrend();
    }

    // Trigger non-blocking background context enrichment if not yet cached
    if (cluster.needs_enrich) {
      void enrichClusterContext(cluster, { forceRefresh: false });
    }
  }

  async function enrichClusterContext(cluster, { forceRefresh = false } = {}) {
    const tid = Number(cluster.topic_id);
    if (!tid) return;
    if (!forceRefresh && enrichInflight.has(tid)) return enrichInflight.get(tid);

    const activeUser = state.user;
    if (Number(state.topic) === tid) {
      renderDetailCard(cluster, { loading: true });
    }

    const job = (async () => {
      try {
        const res = await api(`/desk/hotspot-briefing/${tid}/enrich`, 'POST', {
          snapshot_id: state.snapshotId || null,
          hours: state.hours || 24,
          force_refresh: Boolean(forceRefresh),
        });
        if (state.user !== activeUser) return;
        const target = findCluster(tid) || cluster;
        target.one_liner = res.one_liner || target.one_liner;
        target.what_happened = res.what_happened || target.what_happened;
        target.public_focus = res.public_focus || target.public_focus;
        if (Array.isArray(res.multi_angles) && res.multi_angles.length) {
          target.multi_angles = res.multi_angles;
        }
        if (Array.isArray(res.sources) && res.sources.length) {
          target.sources = res.sources;
        }
        target.source_status = res.source_status || 'headline_only';
        target.briefing_ready = Boolean(res.briefing_ready);
        target.needs_enrich = !target.briefing_ready;

        // Patch left list one-liner in place without jumping scroll position
        const lineNode = $('ranking')?.querySelector(`[data-oneliner-for="${target.topic_id}"]`);
        if (lineNode && target.one_liner) {
          lineNode.textContent = target.one_liner;
          lineNode.classList.remove('is-muted');
        }

        if ((target.member_topic_ids || [target.topic_id]).includes(Number(state.topic))) {
          renderDetailCard(target, { loading: false });
        }
      } catch (err) {
        if (state.user === activeUser && Number(state.topic) === tid) {
          cluster.needs_enrich = false;
          renderDetailCard(cluster, { loading: false });
          const statusEl = $('briefing-source-status');
          if (statusEl) statusEl.textContent = err.message || '暂未获取到更多报道';
        }
      } finally {
        enrichInflight.delete(tid);
      }
    })();

    enrichInflight.set(tid, job);
    return job;
  }

  async function loadAndRender({ preserveSelection = true } = {}) {
    if (!isActiveView()) return;
    const snapshotId = state.snapshotId;
    if (!snapshotId) return;
    const seq = ++listReqSeq;
    const activeUser = state.user;

    renderModeAndTrackControls();
    if (!payload) {
      $('ranking').replaceChildren(el('li', '正在聚合去重事件与新闻背景…', 'empty'));
    }

    try {
      const params = new URLSearchParams({
        snapshot_id: String(snapshotId),
        hours: String(state.hours || 24),
        mode,
        track: briefTrack,
      });
      if (state.platform) params.set('platform', state.platform);
      const data = await api(`/desk/hotspot-briefing?${params}`);
      if (seq !== listReqSeq || state.user !== activeUser || !isActiveView()) return;
      payload = data;
      rebuildClusterMap(data.items || []);
      renderList({ preserveSelection });
    } catch (error) {
      if (seq === listReqSeq && state.user === activeUser) {
        showError(error);
        if (!payload) {
          $('ranking').replaceChildren(el('li', '暂时无法读取热点速览数据', 'empty'));
        }
      }
    }
  }

  function pickSafeSparkUrl(cluster) {
    const candidates = [
      ...(cluster.sources || []).map(s => s.url),
      ...(cluster.signals || []).map(s => s.url),
    ];
    for (const raw of candidates) {
      if (typeof raw === 'string' && /^https?:\/\/[^/\s]+/i.test(raw) && raw.length <= 1200) {
        return raw;
      }
    }
    return '';
  }

  function currentSparkDedupeKey() {
    const val = ($('briefing-spark-input')?.value || '').trim();
    const plat = $('briefing-spark-platform')?.value || '小红书';
    const ctype = $('briefing-spark-type')?.value || '图文';
    return state.topic && val ? `${state.topic}::${plat}::${ctype}::${val}` : '';
  }

  function syncSparkButtonState() {
    const btn = $('briefing-spark-submit');
    const inp = $('briefing-spark-input');
    if (!btn || !inp) return;
    const val = inp.value.trim();
    const key = currentSparkDedupeKey();
    const alreadySaved = Boolean(key && key === lastSavedSparkKey);
    btn.disabled = savingSpark || !state.topic || !val || alreadySaved;
    btn.textContent = savingSpark ? '保存中…' : alreadySaved ? '已存入火种' : '存入火种工坊';
  }

  async function handleSparkSubmit(event) {
    event.preventDefault();
    if (savingSpark || !state.topic) return;
    const cluster = findCluster(state.topic);
    if (!cluster) return;
    const inp = $('briefing-spark-input');
    const platSel = $('briefing-spark-platform');
    const typeSel = $('briefing-spark-type');
    const fb = $('briefing-spark-feedback');
    const ideaTitle = (inp?.value || '').trim();
    if (!ideaTitle) return;

    const dedupeKey = currentSparkDedupeKey();
    if (dedupeKey && dedupeKey === lastSavedSparkKey) return;

    const sparkPlatform = platSel?.value || '小红书';
    const isImageText = (typeSel?.value || '图文') === '图文';
    const descLines = [`【关联热点】${cluster.title}（${cluster.theme_label}）`];
    if (cluster.what_happened) descLines.push(`【新闻背景】${cluster.what_happened}`);
    if (cluster.public_focus) descLines.push(`【网友关注焦点】${cluster.public_focus}`);

    savingSpark = true;
    syncSparkButtonState();
    if (fb) {
      fb.hidden = true;
      fb.className = 'briefing-spark-feedback';
      fb.replaceChildren();
    }

    const activeUser = state.user;
    try {
      await api('/desk/sparks', 'POST', {
        kind: 'idea',
        title: ideaTitle.slice(0, 240),
        platform: sparkPlatform,
        content_type: isImageText ? '图文' : '视频',
        format: isImageText ? '图文笔记' : '短视频',
        source_url: pickSafeSparkUrl(cluster),
        directions: ['热点借势'],
        hooks: [],
        description: descLines.join('\n').slice(0, 2800),
        takeaway: `午会热点切入灵感 · 源自热点《${cluster.title.slice(0, 48)}》`,
      });
      if (state.user !== activeUser) return;
      lastSavedSparkKey = dedupeKey;
      if (fb) {
        const orgLabel = state.user?.org || '总部';
        fb.className = 'briefing-spark-feedback is-ok';
        fb.append(el('span', `✅ 已存入火种工坊（${orgLabel}可见）`));
        const jump = el('a', '去火种工坊查看 →');
        jump.href = '#spark-studio';
        fb.append(jump);
        fb.hidden = false;
      }
    } catch (err) {
      if (state.user === activeUser && fb) {
        fb.className = 'briefing-spark-feedback error';
        fb.textContent = err.message || '保存失败，请重试';
        fb.hidden = false;
      }
    } finally {
      savingSpark = false;
      syncSparkButtonState();
    }
  }

  function bindEvents() {
    const modeWrap = $('briefing-mode-switch');
    if (modeWrap) {
      modeWrap.addEventListener('click', event => {
        const nextMode = event.target.closest('button[data-mode]')?.dataset.mode;
        if (!nextMode) return;
        const wasArchive = Boolean(currentArchiveBoard());
        if (nextMode === mode && !wasArchive) return;
        mode = nextMode;
        if (wasArchive) {
          state.archiveBoard = null;
          if (typeof syncBriefingChromeForArchiveMode === 'function') syncBriefingChromeForArchiveMode(false);
          if (typeof syncSnapshotChrome === 'function') syncSnapshotChrome();
        }
        activeTheme = '';
        expandedThemes.clear();
        payload = null;
        void loadAndRender({ preserveSelection: false });
      });
    }

    const trackWrap = $('tracks');
    if (trackWrap) {
      trackWrap.addEventListener('click', event => {
        const nextBt = event.target.closest('button[data-brief-track]')?.dataset.briefTrack;
        if (!nextBt) return;
        const wasArchive = Boolean(currentArchiveBoard());
        if (nextBt === briefTrack && !wasArchive) return;
        briefTrack = nextBt;
        if (wasArchive) {
          state.archiveBoard = null;
          if (typeof syncBriefingChromeForArchiveMode === 'function') syncBriefingChromeForArchiveMode(false);
          if (typeof syncSnapshotChrome === 'function') syncSnapshotChrome();
        }
        activeTheme = '';
        expandedThemes.clear();
        const legacyChanged = syncLegacyTrack(nextBt);
        payload = null;
        void loadAndRender({ preserveSelection: false });
        if (legacyChanged) {
          void editorialDesk.load();
          void matrixDesk.refresh();
        }
      });
    }

    const revealBtn = $('briefing-reveal-angles');
    if (revealBtn) {
      revealBtn.addEventListener('click', () => {
        updateAnglesVisibility(!anglesOpen);
      });
    }

    const alwaysChk = $('always-open-angles');
    if (alwaysChk) {
      alwaysChk.checked = alwaysOpenAngles();
      alwaysChk.addEventListener('change', () => {
        safeSetStorage(STORAGE_ALWAYS_OPEN_KEY, alwaysChk.checked ? '1' : '0');
        if (alwaysChk.checked && !anglesOpen) {
          updateAnglesVisibility(true);
        }
      });
    }

    const refreshContextBtn = $('briefing-refresh-btn');
    if (refreshContextBtn) {
      refreshContextBtn.addEventListener('click', () => {
        const cluster = findCluster(state.topic);
        if (cluster) {
          void enrichClusterContext(cluster, { forceRefresh: true });
        }
      });
    }

    const sparkForm = $('briefing-spark-form');
    if (sparkForm) {
      sparkForm.addEventListener('submit', handleSparkSubmit);
    }
    const sparkInput = $('briefing-spark-input');
    if (sparkInput) {
      sparkInput.addEventListener('input', syncSparkButtonState);
    }
    for (const selId of ['briefing-spark-platform', 'briefing-spark-type']) {
      const sel = $(selId);
      if (sel) sel.addEventListener('change', syncSparkButtonState);
    }

    const trendFold = $('trend-disclosure');
    if (trendFold) {
      trendFold.addEventListener('toggle', () => {
        if (!trendFold.open || !state.topic) return;
        if (!state.chart || Number(state.chart.topic_id) !== Number(state.topic)) {
          void loadTrend();
        } else {
          window.requestAnimationFrame(() => drawChart());
        }
      });
    }

    const legacyFold = $('legacy-options-disclosure');
    if (legacyFold) {
      legacyFold.addEventListener('toggle', () => {
        if (legacyFold.open && state.topic) {
          void editorialDesk.syncOptions();
        }
      });
    }
  }

  function reset() {
    listReqSeq += 1;
    mode = 'curated';
    briefTrack = 'main';
    activeTheme = '';
    expandedThemes.clear();
    payload = null;
    clusterMap.clear();
    enrichInflight.clear();
    anglesOpen = alwaysOpenAngles();
    lastTopicForDraft = null;
    lastSavedSparkKey = '';
    savingSpark = false;
    if ($('briefing-spark-input')) $('briefing-spark-input').value = '';
    if ($('briefing-spark-feedback')) {
      $('briefing-spark-feedback').hidden = true;
      $('briefing-spark-feedback').replaceChildren();
    }
    if ($('trend-disclosure')) $('trend-disclosure').open = false;
    updateAnglesVisibility(anglesOpen);
  }

  bindEvents();

  return {
    isActiveView,
    loadAndRender,
    renderList,
    areAnglesOpen: () => anglesOpen,
    reset,
  };
})();
