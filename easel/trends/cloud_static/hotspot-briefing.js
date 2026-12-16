'use strict';

const hotspotBriefing = (() => {
  const statusBadges = {
    web_verified: '已核实近期报道',
    native_summary: '原榜自带导语',
    headline_only: '刚上榜 · 仅标题线索',
    screened_out: '原榜词条',
    safety_filtered: '原榜词条',
    degraded_retryable: '原榜线索',
  };

  let mode = 'curated';          // 'curated' (Grok/spotlight tracks) | 'raw_top' (raw cross-platform Top 30)
  let briefTrack = 'main';       // 'main' (health + insurance) | 'health' | 'insurance' | 'ai'
  let activeTheme = '';          // '' = all AI dynamic categories
  const expandedClusters = new Set();
  let payload = null;
  let cardByTopicId = new Map();
  let listReqSeq = 0;
  let lastTopicSelected = null;

  function tagPaletteIndex(tagText) {
    const str = String(tagText || '');
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return String((h >>> 0) % 8);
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
      $('insurance-track-intro').hidden = mode === 'raw_top' || nextBriefTrack !== 'insurance';
    }
    return changed;
  }

  function rebuildCardIndex(items) {
    cardByTopicId = new Map();
    const compatMap = new Map();
    for (const item of items || []) {
      const pid = Number(item.topic_id);
      cardByTopicId.set(pid, item);
      compatMap.set(pid, item);
      for (const rel of item.related_items || []) {
        const rid = Number(rel.topic_id);
        cardByTopicId.set(rid, rel);
        compatMap.set(rid, rel);
      }
    }
    state.spotlight.set(spotlightKey(), compatMap);
  }

  function matchesQuery(card, q) {
    if (!q) return true;
    const hay = [
      card.title,
      card.one_liner,
      card.what_happened,
      card.public_focus,
      card.dynamic_tag,
      ...(card.platform_headlines || []).map(h => h.title),
      ...(card.grok_angles || []).map(a => `${a.angle} ${a.reason} ${a.category || ''}`),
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
      trackWrap.hidden = mode === 'raw_top';
      for (const btn of trackWrap.querySelectorAll('button[data-brief-track]')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.briefTrack === briefTrack));
      }
    }
    if ($('insurance-track-intro')) {
      $('insurance-track-intro').hidden = mode === 'raw_top' || briefTrack !== 'insurance';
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
    if (activeTheme && !themes.some(t => t.theme_key === activeTheme)) {
      activeTheme = '';
    }
    bar.hidden = false;
    const totalClusters = payload?.total_clusters || 0;
    const allBtn = el('button', undefined, 'briefing-theme-chip');
    allBtn.type = 'button';
    allBtn.setAttribute('aria-pressed', String(!activeTheme));
    allBtn.append(el('span', '全部分类'), el('small', String(totalClusters)));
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
      btn.append(el('span', th.theme_label), el('small', String(th.clusters)));
      btn.addEventListener('click', () => {
        activeTheme = activeTheme === th.theme_key ? '' : th.theme_key;
        renderList({ preserveSelection: true });
      });
      chips.push(btn);
    }
    bar.replaceChildren(...chips);
  }

  function collectDirectionLabels(card) {
    const out = [];
    const seen = new Set();
    for (const ang of card.grok_angles || []) {
      const lbl = ang.category || leads[ang.direction];
      if (lbl && !seen.has(lbl)) {
        seen.add(lbl);
        out.push(lbl);
      }
    }
    for (const dir of card.directions || []) {
      const lbl = leads[dir];
      if (lbl && !seen.has(lbl)) {
        seen.add(lbl);
        out.push(lbl);
      }
    }
    return out.slice(0, 3);
  }

  function buildTopicCardNode(card, displayRank, isRelatedSub = false) {
    const li = el('li');
    const btn = el('button', undefined, isRelatedSub ? 'ranked-topic is-related-sub' : 'ranked-topic');
    btn.type = 'button';
    btn.dataset.topic = String(card.topic_id);
    const isSelected = Number(card.topic_id) === Number(state.topic);
    btn.setAttribute('aria-pressed', String(isSelected));

    const content = el('span');
    const topRow = el('span', undefined, 'briefing-item-top');
    const tagText = card.dynamic_tag || card.theme_label || '热点速览';
    const themeTag = el('span', tagText, 'tag-theme');
    themeTag.dataset.palette = tagPaletteIndex(tagText);
    topRow.append(themeTag);

    for (const dirLbl of collectDirectionLabels(card)) {
      topRow.append(el('span', dirLbl, 'tag'));
    }

    const angles = card.grok_angles || [];
    if (angles.length > 0) {
      topRow.append(el('span', `${angles.length} 个切入点`, 'tag tag-angle'));
    }

    if (card.rising && card.rising.length) {
      const rise = el('span', '持续上升', 'tag tag-rise');
      rise.title = card.rising.map(p => `${p.label} ${p.ranks.join(' → ')}`).join(' · ');
      topRow.append(rise);
    }
    if (!isRelatedSub) {
      const relCount = (card.related_items || []).length;
      if (relCount > 0) {
        topRow.append(el('span', `聚合同事件 ${relCount + 1} 条`, 'tag-merged'));
      }
    } else {
      topRow.append(el('span', '同事件衍生', 'tag-merged'));
    }
    content.append(topRow);

    content.append(el('span', card.title, 'briefing-item-title'));

    if (card.one_liner) {
      content.append(el('span', `背景：${card.one_liner}`, 'briefing-item-oneliner'));
    }

    if (angles.length > 0 && angles[0].angle) {
      content.append(el('span', `切入点：${angles[0].angle}`, 'briefing-item-angle-preview'));
    }

    const sourcesText = (card.signals || []).slice(0, 3).map(s => `${s.label} #${s.rank}`).join(' · ');
    const metaParts = [];
    if (!card.in_board && card.last_seen_at) {
      metaParts.push(`上次在榜 ${formatted(card.last_seen_at)}`);
    }
    if (sourcesText) metaParts.push(sourcesText);
    if (!state.platform && typeof card.heat_score === 'number') {
      metaParts.push(`热度 ${card.heat_score.toFixed(1)}`);
    }
    content.append(el('span', metaParts.join(' · '), 'briefing-item-meta'));

    btn.append(el('span', String(displayRank), 'rank'), content);
    btn.addEventListener('click', () => {
      selectCard(card);
      if (window.matchMedia('(max-width: 790px)').matches) {
        $('topic-title')?.scrollIntoView({ block: 'start' });
      }
    });
    li.append(btn);
    return li;
  }

  function trackTitleLabel() {
    if (mode === 'raw_top') return '全网原榜 Top 30';
    if (briefTrack === 'health') return '健康赛道热点';
    if (briefTrack === 'insurance') return '健康保险职业人热点';
    if (briefTrack === 'ai') return 'AI 赛道热点';
    return '健康 + 保险切入热点';
  }

  function renderList({ preserveSelection = true } = {}) {
    if (!isActiveView()) return;
    renderModeAndTrackControls();
    renderThemeBar();

    const snapshot = currentSnapshot();
    const platforms = snapshot?.platforms || [];
    const platformObj = platforms.find(item => item.platform === state.platform);
    const modeTitle = trackTitleLabel();
    $('ranking-title').textContent = state.platform
      ? `${platformObj?.label || '单平台'} · ${modeTitle}`
      : modeTitle;

    const query = ($('query')?.value || '').trim().toLowerCase();
    const items = payload?.items || [];
    const period = state.hours >= 72 ? `近 ${state.hours / 24} 天` : `近 ${state.hours} 小时`;

    const domRows = [];
    const visibleCards = [];
    let rankCounter = 0;

    for (const cluster of items) {
      if (activeTheme && cluster.dynamic_tag !== activeTheme) continue;
      const related = cluster.related_items || [];
      const primaryMatches = matchesQuery(cluster, query);
      const matchingRelated = query ? related.filter(r => matchesQuery(r, query)) : related;

      if (query && !primaryMatches && !matchingRelated.length) {
        continue;
      }

      rankCounter += 1;
      const dispRank = state.platform && cluster.signals[0] ? cluster.signals[0].rank : rankCounter;
      visibleCards.push(cluster);
      domRows.push(buildTopicCardNode(cluster, dispRank, false));

      if (related.length > 0) {
        const selectedInsideRelated = related.some(r => Number(r.topic_id) === Number(state.topic));
        const isExpanded = Boolean(query && matchingRelated.length) || selectedInsideRelated || expandedClusters.has(Number(cluster.topic_id));
        const subList = query ? matchingRelated : related;

        if (!query) {
          const foldLi = el('li', undefined, 'briefing-fold-row');
          const foldBtn = el('button', undefined, 'briefing-fold-toggle');
          foldBtn.type = 'button';
          foldBtn.setAttribute('aria-expanded', String(isExpanded));
          foldBtn.append(
            el('span', isExpanded
              ? `收起同事件其余 ${related.length} 条衍生热搜`
              : `同事件衍生 ${related.length} 条热搜：${related.slice(0, 2).map(r => r.title.slice(0, 14)).join(' / ')}${related.length > 2 ? '…' : ''}`),
            el('span', isExpanded ? '▴' : '展开 ▾')
          );
          foldBtn.addEventListener('click', () => {
            const cid = Number(cluster.topic_id);
            if (expandedClusters.has(cid)) expandedClusters.delete(cid);
            else expandedClusters.add(cid);
            renderList({ preserveSelection: true });
          });
          foldLi.append(foldBtn);
          domRows.push(foldLi);
        }

        if (isExpanded) {
          for (const subCard of subList) {
            visibleCards.push(subCard);
            const subDispRank = state.platform && subCard.signals[0] ? subCard.signals[0].rank : '↳';
            domRows.push(buildTopicCardNode(subCard, subDispRank, true));
          }
        }
      }
    }

    const captionParts = [period];
    if (payload) {
      if (query || activeTheme) {
        captionParts.push(`${visibleCards.length} 条匹配热点`);
      } else {
        captionParts.push(`${items.length} 个归类热点事件`);
        if (payload.related_folded_count > 0) {
          captionParts.push(`已归并折叠 ${payload.related_folded_count} 条同事件重复热搜`);
        }
      }
    }
    $('ranking-caption').textContent = captionParts.join(' · ');

    if (!domRows.length) {
      const msg = !payload ? '正在读取热点快照…'
        : query || activeTheme ? '当前筛选条件下没有匹配的热点'
        : '该时段暂无当前赛道匹配热点';
      $('ranking').replaceChildren(el('li', msg, 'empty'));
    } else {
      $('ranking').replaceChildren(...domRows);
    }

    const existingSelected = preserveSelection && state.topic
      ? visibleCards.find(c => Number(c.topic_id) === Number(state.topic)) || null
      : null;
    if (existingSelected) {
      selectCard(existingSelected);
    } else if (visibleCards.length > 0) {
      selectCard(visibleCards[0]);
    } else {
      clearDetailView();
    }
  }

  function clearCanvasBitmap() {
    const canvas = $('chart');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
  }

  function clearDetailView() {
    state.topic = null;
    state.chart = null;
    state.trendRevision++;
    lastTopicSelected = null;
    $('topic-title').textContent = '选择左侧列表中的热点事件';
    if ($('briefing-detail-theme')) $('briefing-detail-theme').hidden = true;
    if ($('briefing-what-happened')) {
      $('briefing-what-happened').textContent = '点选左侧任意热点，即可查看核实后的新闻背景上下文与 Grok 健康/保险切入点。';
    }
    if ($('briefing-focus-block')) $('briefing-focus-block').hidden = true;
    if ($('briefing-variants-block')) $('briefing-variants-block').hidden = true;
    if ($('briefing-sources-list')) $('briefing-sources-list').replaceChildren();
    renderTopicAngles();
    clearCanvasBitmap();
  }

  function renderDetailCard(card) {
    $('topic-title').textContent = card.title;
    const themeBadge = $('briefing-detail-theme');
    if (themeBadge) {
      const tagText = card.dynamic_tag || card.theme_label || '热点速览';
      themeBadge.textContent = tagText;
      themeBadge.dataset.palette = tagPaletteIndex(tagText);
      themeBadge.hidden = false;
    }

    const statusEl = $('briefing-source-status');
    if (statusEl) {
      const stKey = card.source_status || 'headline_only';
      statusEl.dataset.status = stKey;
      statusEl.textContent = statusBadges[stKey] || statusBadges.headline_only;
    }

    const whatEl = $('briefing-what-happened');
    if (whatEl) {
      whatEl.textContent = card.what_happened || card.one_liner || '请点击下方原榜链接查看详情。';
    }

    const focusBlock = $('briefing-focus-block');
    const focusText = $('briefing-public-focus');
    if (focusBlock && focusText) {
      if (card.public_focus) {
        focusText.textContent = card.public_focus;
        focusBlock.hidden = false;
      } else {
        focusBlock.hidden = true;
      }
    }

    const sourcesRow = $('briefing-sources-list');
    if (sourcesRow) {
      const pills = [];
      const seenUrls = new Set();
      for (const src of card.sources || []) {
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
      for (const sig of card.signals || []) {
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

    const variantsBlock = $('briefing-variants-block');
    const variantsList = $('briefing-variants-list');
    const variants = card.platform_headlines || [];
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
  }

  function selectCard(card) {
    if (!card) return;
    const isSameTopic = lastTopicSelected !== null && Number(lastTopicSelected) === Number(card.topic_id);
    state.topic = Number(card.topic_id);
    lastTopicSelected = Number(card.topic_id);

    for (const button of $('ranking').querySelectorAll('button[data-topic]')) {
      button.setAttribute('aria-pressed', String(Number(button.dataset.topic) === state.topic));
    }

    if (!isSameTopic) {
      $('selection-status').hidden = true;
      state.chart = null;
      state.trendRevision++;
      clearCanvasBitmap();
    }

    const platforms = currentSnapshot()?.platforms || [];
    renderDetailCard(card);
    renderTopicSources(platforms);
    renderTopicAngles();
    void editorialDesk.syncOptions();

    const trendFold = $('trend-disclosure');
    if (trendFold && trendFold.open && (!isSameTopic || !state.chart)) {
      void loadTrend();
    }
  }

  async function loadAndRender({ preserveSelection = true } = {}) {
    if (!isActiveView()) return;
    const snapshotId = state.snapshotId;
    if (!snapshotId) return;
    const seq = ++listReqSeq;
    const activeUser = state.user;

    renderModeAndTrackControls();
    if (!payload) {
      $('ranking').replaceChildren(el('li', '正在读取热点快照…', 'empty'));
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
      if ($('last-check')) {
        if (data.effective_snapshot_id && data.snapshot_id && data.effective_snapshot_id !== data.snapshot_id) {
          $('last-check').textContent = `当前展示 ${formatted(data.scheduled_at)} 已核实快照（最新整点热榜后台自动整理中）`;
        } else if (typeof syncSnapshotChrome === 'function') {
          syncSnapshotChrome();
        }
      }
      rebuildCardIndex(data.items || []);
      renderList({ preserveSelection });
    } catch (error) {
      if (seq === listReqSeq && state.user === activeUser) {
        showError(error);
        if (!payload) {
          $('ranking').replaceChildren(el('li', '暂时无法读取热点数据', 'empty'));
        }
      }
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
        expandedClusters.clear();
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
        expandedClusters.clear();
        const legacyChanged = syncLegacyTrack(nextBt);
        payload = null;
        void loadAndRender({ preserveSelection: false });
        if (legacyChanged) {
          void editorialDesk.load();
          void matrixDesk.refresh();
        }
      });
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
  }

  function reset() {
    listReqSeq += 1;
    mode = 'curated';
    briefTrack = 'main';
    activeTheme = '';
    expandedClusters.clear();
    payload = null;
    cardByTopicId.clear();
    lastTopicSelected = null;
    if ($('tracks')) $('tracks').hidden = false;
    if ($('topic-options')) $('topic-options').hidden = false;
    if ($('trend-disclosure')) $('trend-disclosure').open = false;
  }

  bindEvents();

  return {
    isActiveView,
    loadAndRender,
    renderList,
    reset,
  };
})();
