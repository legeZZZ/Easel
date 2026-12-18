'use strict';

const hotspotBriefing = (() => {
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const statusBadges = {
    web_verified: '已核实近期报道',
    native_summary: '原榜自带导语',
    headline_only: '刚上榜 · 仅标题线索',
    screened_out: '原榜词条',
    safety_filtered: '原榜词条',
    degraded_retryable: '原榜线索',
  };
  const platformColors = {
    weibo: '#c95617',
    baidu: '#2f54bd',
    toutiao: '#b63130',
    douyin: '#233853',
    zhihu: '#1767b3',
    xiaohongshu: '#b02e58',
  };
  const fallbackSeriesColors = ['#006b73', '#a14d00', '#5f43a7', '#245aa1', '#a52c59'];
  const shortLabels = {
    weibo: '微博',
    baidu: '百度',
    toutiao: '头条',
    douyin: '抖音',
    zhihu: '知乎',
    xiaohongshu: '小红书',
  };

  let mode = 'curated';          // 'curated' | 'raw_top'
  let briefTrack = 'main';       // 'main' | 'health' | 'insurance' | 'ai'
  let activeKind = 'event';      // 'event' (时效热点事件) | 'evergreen' (常青科普话题)
  let activeTheme = '';          // '' = all AI dynamic categories within activeKind
  let activeOfficialId = 0;      // 0 = no official campaign filter
  const expandedClusters = new Set();
  const expandedSecondary = { event: false, evergreen: false };
  let payload = null;
  let cardByTopicId = new Map();
  let parentClusterByTopicId = new Map();
  let listReqSeq = 0;
  let lastTopicSelected = null;
  let activeDetailCard = null;
  let hoverSlot = null;
  let curatingInFlight = false;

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

  function cardKind(card) {
    return card?.content_kind === 'evergreen' ? 'evergreen' : 'event';
  }

  function isFocusCard(card) {
    return card?.is_focus !== false;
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
    parentClusterByTopicId = new Map();
    const compatMap = new Map();
    for (const item of items || []) {
      const pid = Number(item.topic_id);
      cardByTopicId.set(pid, item);
      parentClusterByTopicId.set(pid, item);
      compatMap.set(pid, item);
      for (const rel of item.related_items || []) {
        const rid = Number(rel.topic_id);
        cardByTopicId.set(rid, rel);
        parentClusterByTopicId.set(rid, item);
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

  function clusterMatchesQuery(cluster, q) {
    if (!q) return true;
    if (matchesQuery(cluster, q)) return true;
    return (cluster.related_items || []).some(r => matchesQuery(r, q));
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

  function renderKindAndThemeBars(query) {
    const items = payload?.items || [];
    let eventFocusCount = 0;
    let eventTotalCount = 0;
    let evergreenFocusCount = 0;
    let evergreenTotalCount = 0;
    for (const cl of items) {
      if (query && !clusterMatchesQuery(cl, query)) continue;
      if (cardKind(cl) === 'evergreen') {
        evergreenTotalCount += 1;
        if (isFocusCard(cl)) evergreenFocusCount += 1;
      } else {
        eventTotalCount += 1;
        if (isFocusCard(cl)) eventFocusCount += 1;
      }
    }

    const eventShownCount = (query || expandedSecondary.event || eventFocusCount === 0)
      ? eventTotalCount
      : eventFocusCount;
    const evergreenShownCount = (query || expandedSecondary.evergreen || evergreenFocusCount === 0)
      ? evergreenTotalCount
      : evergreenFocusCount;

    const kindWrap = $('briefing-kind-switch');
    if (kindWrap) {
      kindWrap.hidden = false;
      for (const btn of kindWrap.querySelectorAll('button[data-kind]')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.kind === activeKind));
      }
      if ($('kind-count-event')) $('kind-count-event').textContent = payload ? String(eventShownCount) : '';
      if ($('kind-count-evergreen')) $('kind-count-evergreen').textContent = payload ? String(evergreenShownCount) : '';
    }

    const bar = $('briefing-themes');
    if (!bar) return { eventCount: eventTotalCount, evergreenCount: evergreenTotalCount };

    const showSecondaryActive = Boolean(query) || Boolean(expandedSecondary[activeKind]);
    const allKindItems = items.filter(cl => cardKind(cl) === activeKind && (!query || clusterMatchesQuery(cl, query)));
    const focusKindItems = allKindItems.filter(isFocusCard);
    const kindItems = (showSecondaryActive || !focusKindItems.length) ? allKindItems : focusKindItems;
    const tagMap = new Map();
    for (const cl of kindItems) {
      const tg = cl.dynamic_tag || '热点速览';
      tagMap.set(tg, (tagMap.get(tg) || 0) + 1);
    }
    const themes = [...tagMap.entries()]
      .map(([theme_key, clusters]) => ({ theme_key, theme_label: theme_key, clusters }))
      .sort((a, b) => b.clusters - a.clusters || a.theme_key.localeCompare(b.theme_key, 'zh-CN'));

    if (!themes.length) {
      activeTheme = '';
      bar.hidden = true;
      bar.replaceChildren();
      return { eventCount: eventTotalCount, evergreenCount: evergreenTotalCount };
    }
    if (activeTheme && !themes.some(t => t.theme_key === activeTheme)) {
      activeTheme = '';
    }

    bar.hidden = false;
    const allBtn = el('button', undefined, 'briefing-theme-chip');
    allBtn.type = 'button';
    allBtn.setAttribute('aria-pressed', String(!activeTheme));
    allBtn.append(el('span', showSecondaryActive ? '全部分类' : '重点分类'), el('small', String(kindItems.length)));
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
    return { eventCount: eventTotalCount, evergreenCount: evergreenTotalCount };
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

  function buildSparklineNode(card) {
    const pts = card.sparkline || [];
    const totalSlots = Math.max(2, Number(payload?.trend_meta?.slots || 24));
    if (!pts.length) return null;

    const wrap = el('span', undefined, 'briefing-card-spark');
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 66 24');
    svg.setAttribute('aria-hidden', 'true');

    // Subtle baseline & top guide
    for (const gy of [3, 21]) {
      const gLine = document.createElementNS(SVG_NS, 'line');
      gLine.setAttribute('x1', '2');
      gLine.setAttribute('x2', '64');
      gLine.setAttribute('y1', String(gy));
      gLine.setAttribute('y2', String(gy));
      gLine.setAttribute('stroke', '#e3edf2');
      gLine.setAttribute('stroke-width', '1');
      svg.append(gLine);
    }

    const xOf = slot => 3 + (slot / Math.max(1, totalSlots - 1)) * 60;
    const yOf = rank => 3 + ((Math.min(30, Math.max(1, rank)) - 1) / 29) * 18;
    const strokeColor = card.in_board ? '#0d6b73' : '#71869b';

    // Split into contiguous segments (gap > 2 slots breaks line cleanly)
    const segments = [];
    let curSeg = [];
    for (const [sl, rnk] of pts) {
      if (curSeg.length && sl - curSeg[curSeg.length - 1][0] > 2) {
        segments.push(curSeg);
        curSeg = [];
      }
      curSeg.push([sl, rnk]);
    }
    if (curSeg.length) segments.push(curSeg);

    for (const seg of segments) {
      if (seg.length === 1) {
        const dot = document.createElementNS(SVG_NS, 'circle');
        dot.setAttribute('cx', xOf(seg[0][0]).toFixed(1));
        dot.setAttribute('cy', yOf(seg[0][1]).toFixed(1));
        dot.setAttribute('r', '2');
        dot.setAttribute('fill', strokeColor);
        svg.append(dot);
      } else {
        const poly = document.createElementNS(SVG_NS, 'polyline');
        poly.setAttribute('fill', 'none');
        poly.setAttribute('stroke', strokeColor);
        poly.setAttribute('stroke-width', '1.7');
        poly.setAttribute('stroke-linecap', 'round');
        poly.setAttribute('stroke-linejoin', 'round');
        poly.setAttribute(
          'points',
          seg.map(([sl, rnk]) => `${xOf(sl).toFixed(1)},${yOf(rnk).toFixed(1)}`).join(' ')
        );
        svg.append(poly);
      }
    }

    const lastPt = pts[pts.length - 1];
    const endDot = document.createElementNS(SVG_NS, 'circle');
    endDot.setAttribute('cx', xOf(lastPt[0]).toFixed(1));
    endDot.setAttribute('cy', yOf(lastPt[1]).toFixed(1));
    endDot.setAttribute('r', '2.4');
    endDot.setAttribute('fill', strokeColor);
    svg.append(endDot);

    const bestRank = Math.min(...pts.map(p => p[1]));
    wrap.append(svg, el('small', `最高#${bestRank}`));
    return wrap;
  }

  function buildTopicCardNode(card, displayRank, isRelatedSub = false) {
    const isSec = !isRelatedSub && !isFocusCard(card);
    const li = el('li', undefined, isSec ? 'is-secondary-row' : undefined);
    const sparkNode = buildSparklineNode(card);
    const cls = [
      'ranked-topic',
      isRelatedSub ? 'is-related-sub' : '',
      sparkNode ? 'has-spark' : '',
      isSec ? 'is-secondary-card' : '',
    ].filter(Boolean).join(' ');
    const btn = el('button', undefined, cls);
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

    if (!isRelatedSub) {
      if (Array.isArray(card.official_topics) && card.official_topics.length > 0) {
        const off0 = card.official_topics[0];
        topRow.append(el('span', `📢 官方扶持 ${off0.display_tag}`, 'tag-official-hit'));
      }
      if (card.is_curated_library) {
        topRow.append(el('span', '✓ 已入精选', 'tag-curated-picked'));
      }
    }

    for (const dirLbl of collectDirectionLabels(card)) {
      topRow.append(el('span', dirLbl, 'tag'));
    }

    const angles = card.grok_angles || [];
    if (angles.length > 0) {
      topRow.append(el('span', `${angles.length} 个切入点`, 'tag tag-angle'));
    }

    if (!isRelatedSub && Number(card.platform_count || 1) >= 2) {
      topRow.append(el('span', `跨 ${card.platform_count} 平台`, 'tag-resonance'));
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
      if (card.is_carryover) {
        const carryLabel = card.carryover_status === 'updated' ? '延续事件·新进展' : '跨天延续';
        const carryTag = el('span', carryLabel, 'tag-carryover');
        if (typeof card.event_age_hours === 'number') {
          carryTag.title = `该事件链最早进榜距今约 ${Math.round(card.event_age_hours)} 小时，已自动让位当日新发事件`;
        }
        topRow.append(carryTag);
      }
      if (isSec) {
        const secReason = !card.in_board ? '已下榜退潮' : '次要备选';
        topRow.append(el('span', secReason, 'tag-secondary-hint'));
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
    if (sparkNode) btn.append(sparkNode);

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

  function appendClusterWithRelated(cluster, query, rankCounter, domRows, visibleCards) {
    const related = cluster.related_items || [];
    const matchingRelated = query ? related.filter(r => matchesQuery(r, query)) : related;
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

  function renderOfficialStrip() {
    const strip = $('briefing-official-strip');
    if (!strip) return;
    const officials = payload?.active_official_topics || [];
    if (!officials.length || mode !== 'curated') {
      activeOfficialId = 0;
      strip.hidden = true;
      strip.replaceChildren();
      return;
    }
    if (activeOfficialId && !officials.some(o => Number(o.id) === Number(activeOfficialId))) {
      activeOfficialId = 0;
    }
    strip.hidden = false;
    const nodes = [el('span', '📢 平台官方扶持话题：', 'briefing-official-label')];
    for (const off of officials) {
      const chip = el('button', undefined, 'briefing-official-chip');
      chip.type = 'button';
      const pressed = Number(activeOfficialId) === Number(off.id);
      chip.setAttribute('aria-pressed', String(pressed));
      const hitTxt = off.hit_count > 0 ? `（撞中 ${off.hit_count}）` : '';
      chip.textContent = `${off.platform_label} ${off.display_tag}${hitTxt}`;
      if (off.boost_note) chip.title = off.boost_note;
      chip.addEventListener('click', () => {
        activeOfficialId = pressed ? 0 : Number(off.id);
        renderList({ preserveSelection: true });
      });
      nodes.push(chip);
    }
    const libLink = el('a', '精选话题库 →', 'briefing-official-link');
    libLink.href = '#curated-topics';
    nodes.push(libLink);
    strip.replaceChildren(...nodes);
  }

  function renderList({ preserveSelection = true, allowAutoOpenSecondary = true } = {}) {
    if (!isActiveView()) return;
    renderModeAndTrackControls();
    renderOfficialStrip();

    const query = ($('query')?.value || '').trim().toLowerCase();
    const items = payload?.items || [];

    // Safeguard: if active topic just drifted into secondary on an hourly refresh, keep secondary open so user never loses focus
    if (allowAutoOpenSecondary && preserveSelection && state.topic && !expandedSecondary[activeKind]) {
      const selParent = parentClusterByTopicId.get(Number(state.topic));
      if (selParent && cardKind(selParent) === activeKind && !isFocusCard(selParent)) {
        expandedSecondary[activeKind] = true;
      }
    }
    // Safeguard: if activeKind has 0 focus items but >0 secondary items, auto-open secondary
    const rawKindItems = items.filter(cl => cardKind(cl) === activeKind);
    if (rawKindItems.length > 0 && !rawKindItems.some(isFocusCard)) {
      expandedSecondary[activeKind] = true;
    }

    const { eventCount, evergreenCount } = renderKindAndThemeBars(query);

    const snapshot = currentSnapshot();
    const platforms = snapshot?.platforms || [];
    const platformObj = platforms.find(item => item.platform === state.platform);
    const modeTitle = trackTitleLabel();
    $('ranking-title').textContent = state.platform
      ? `${platformObj?.label || '单平台'} · ${modeTitle}`
      : modeTitle;

    const period = state.hours >= 72 ? `近 ${state.hours / 24} 天` : `近 ${state.hours} 小时`;
    const kindName = activeKind === 'evergreen' ? '常青科普话题' : '时效热点事件';

    const matchingFocus = [];
    const matchingSecondary = [];
    let focusFolded = 0;
    let totalFolded = 0;

    for (const cluster of items) {
      if (cardKind(cluster) !== activeKind) continue;
      if (activeTheme && cluster.dynamic_tag !== activeTheme) continue;
      if (activeOfficialId && !(cluster.official_topics || []).some(o => Number(o.id) === Number(activeOfficialId))) {
        continue;
      }
      const related = cluster.related_items || [];
      const primaryMatches = matchesQuery(cluster, query);
      const matchingRelated = query ? related.filter(r => matchesQuery(r, query)) : related;
      if (query && !primaryMatches && !matchingRelated.length) {
        continue;
      }
      totalFolded += related.length;
      if (isFocusCard(cluster)) {
        focusFolded += related.length;
        matchingFocus.push(cluster);
      } else {
        matchingSecondary.push(cluster);
      }
    }

    const domRows = [];
    const visibleCards = [];
    let rankCounter = 0;

    for (const cluster of matchingFocus) {
      rankCounter += 1;
      appendClusterWithRelated(cluster, query, rankCounter, domRows, visibleCards);
    }

    const secOpen = Boolean(query) || Boolean(expandedSecondary[activeKind]) || matchingFocus.length === 0;
    if (matchingSecondary.length > 0) {
      const divLi = el('li', undefined, 'briefing-secondary-row');
      if (query || matchingFocus.length === 0) {
        const bannerText = query
          ? `以下匹配到 ${matchingSecondary.length} 条次要 / 已退潮候选`
          : `当前分类共 ${matchingSecondary.length} 条次要 / 已退潮候选`;
        divLi.append(el('div', bannerText, 'briefing-secondary-banner'));
      } else {
        const secBtn = el('button', undefined, 'briefing-secondary-toggle');
        secBtn.type = 'button';
        secBtn.setAttribute('aria-expanded', String(secOpen));
        const scopeHint = activeTheme ? `「${activeTheme}」其余` : '其余';
        secBtn.append(
          el('span', secOpen
            ? `收起${scopeHint} ${matchingSecondary.length} 条次要 / 已退潮候选`
            : `查看${scopeHint} ${matchingSecondary.length} 条次要 / 已退潮候选（不漏长尾）`),
          el('span', secOpen ? '收起 ▴' : '展开 ▾')
        );
        secBtn.addEventListener('click', () => {
          const nextOpen = !expandedSecondary[activeKind];
          expandedSecondary[activeKind] = nextOpen;
          renderList({ preserveSelection: true, allowAutoOpenSecondary: nextOpen });
        });
        divLi.append(secBtn);
      }
      domRows.push(divLi);

      if (secOpen) {
        for (const cluster of matchingSecondary) {
          rankCounter += 1;
          appendClusterWithRelated(cluster, query, rankCounter, domRows, visibleCards);
        }
      }
    }

    const captionParts = [period];
    if (mode === 'curated' && !state.platform && matchingSecondary.length > 0 && !query) {
      captionParts.push(`重点精选 ${matchingFocus.length} 个${kindName}`);
      if (!secOpen) {
        captionParts.push(`另收起 ${matchingSecondary.length} 条次要/退潮候选`);
      } else {
        captionParts.push(`已展开 ${matchingSecondary.length} 条次要候选`);
      }
    } else {
      captionParts.push(`${matchingFocus.length + (secOpen ? matchingSecondary.length : 0)} 个${kindName}`);
    }
    const shownFolded = secOpen ? totalFolded : focusFolded;
    if (!query && !activeTheme && shownFolded > 0) {
      captionParts.push(`已折叠 ${shownFolded} 条同事件重复热搜`);
    }
    $('ranking-caption').textContent = payload ? captionParts.join(' · ') : period;

    if (!domRows.length) {
      const otherKind = activeKind === 'event' ? 'evergreen' : 'event';
      const otherCount = otherKind === 'event' ? eventCount : evergreenCount;
      const otherLabel = otherKind === 'event' ? '🔥 时效热点事件' : '🌿 常青科普话题';
      const emptyLi = el('li', undefined, 'empty');
      if (!payload) {
        emptyLi.textContent = '正在读取热点快照…';
      } else {
        emptyLi.append(el('div', query || activeTheme ? `当前分类下暂无匹配的${kindName}` : `当前时段暂无${kindName}`));
        if (otherCount > 0) {
          const swBtn = el('button', `切换到「${otherLabel}（${otherCount}）」查看 →`, 'quiet briefing-empty-switch');
          swBtn.type = 'button';
          swBtn.addEventListener('click', () => {
            activeKind = otherKind;
            activeTheme = '';
            renderList({ preserveSelection: false });
          });
          emptyLi.append(swBtn);
        }
      }
      $('ranking').replaceChildren(emptyLi);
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

  function seriesColor(plat, idx) {
    return platformColors[plat] || fallbackSeriesColors[idx % fallbackSeriesColors.length];
  }

  function slotLabel(slotIdx) {
    const meta = payload?.trend_meta;
    if (!meta || !meta.start_snap) return '';
    const ts = (Number(meta.start_snap) + slotIdx * Number(meta.step_sec || 3600)) * 1000;
    return formatted(new Date(ts).toISOString());
  }

  function drawInlineMiniChart() {
    const box = $('briefing-inline-trend');
    const canvas = $('briefing-mini-chart');
    if (!box || !canvas || !activeDetailCard) {
      if (box) box.hidden = true;
      return;
    }
    const series = activeDetailCard.mini_series || [];
    if (!series.length) {
      box.hidden = true;
      return;
    }
    box.hidden = false;

    const periodText = state.hours >= 72 ? `近 ${state.hours / 24} 天走势` : `近 ${state.hours}h 排名走势`;
    if ($('briefing-mini-window')) $('briefing-mini-window').textContent = periodText;

    const legendEl = $('briefing-mini-legend');
    if (legendEl) {
      legendEl.replaceChildren(...series.slice(0, 4).map((s, idx) => {
        const item = el('span');
        const dot = el('i');
        dot.style.background = seriesColor(s.platform, idx);
        const lastRank = s.points[s.points.length - 1]?.[1];
        const shortName = shortLabels[s.platform] || s.label.replace(/热搜|热榜/g, '') || s.platform;
        item.append(dot, el('span', `${shortName}${lastRank ? ` #${lastRank}` : ''}`));
        return item;
      }));
    }

    const rect = canvas.getBoundingClientRect();
    const width = rect.width || 218;
    const height = rect.height || 58;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.scale(ratio, ratio);
    ctx.clearRect(0, 0, width, height);

    const totalSlots = Math.max(2, Number(payload?.trend_meta?.slots || 24));
    const padL = 18;
    const padR = 6;
    const padT = 6;
    const padB = 7;
    const xOf = sl => padL + (sl / Math.max(1, totalSlots - 1)) * (width - padL - padR);
    const yOf = rnk => padT + ((Math.min(30, Math.max(1, rnk)) - 1) / 29) * (height - padT - padB);

    ctx.font = '10px system-ui, sans-serif';
    for (const rnk of [1, 15, 30]) {
      const y = yOf(rnk);
      ctx.strokeStyle = '#e3edf2';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
      ctx.fillStyle = '#6b8096';
      ctx.textAlign = 'right';
      ctx.fillText(String(rnk), padL - 3, y + 3);
    }

    if (hoverSlot !== null && hoverSlot >= 0 && hoverSlot < totalSlots) {
      const hx = xOf(hoverSlot);
      ctx.strokeStyle = '#9ec5ca';
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 2]);
      ctx.beginPath();
      ctx.moveTo(hx, padT - 2);
      ctx.lineTo(hx, height - padB + 2);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    series.slice(0, 4).forEach((s, idx) => {
      const color = seriesColor(s.platform, idx);
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      let prevSlot = null;
      for (const [sl, rnk] of s.points) {
        const px = xOf(sl);
        const py = yOf(rnk);
        if (prevSlot !== null && sl - prevSlot <= 2) {
          ctx.lineTo(px, py);
        } else {
          ctx.moveTo(px, py);
        }
        prevSlot = sl;
      }
      ctx.stroke();

      for (const [sl, rnk] of s.points) {
        const isLast = sl === s.points[s.points.length - 1][0];
        const isHovered = hoverSlot === sl;
        if (isLast || isHovered || s.points.length <= 4) {
          ctx.beginPath();
          ctx.arc(xOf(sl), yOf(rnk), isHovered ? 3.2 : 2.1, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    });

    const hoverEl = $('briefing-mini-hover');
    if (hoverEl) {
      if (hoverSlot !== null) {
        const hits = [];
        for (const s of series.slice(0, 4)) {
          const found = s.points.find(p => p[0] === hoverSlot);
          if (found) {
            const shortName = shortLabels[s.platform] || s.label.slice(0, 2);
            hits.push(`${shortName}#${found[1]}`);
          }
        }
        const tStr = slotLabel(hoverSlot).slice(-5);
        hoverEl.textContent = hits.length ? `${tStr} ${hits.join(' ')}` : `${tStr} 未上榜`;
      } else {
        hoverEl.textContent = '';
      }
    }
  }

  function ensureDetailExtraBadges() {
    const badgesWrap = $('briefing-detail-theme')?.parentElement;
    if (!badgesWrap) return {};
    let resBadge = $('briefing-detail-resonance');
    if (!resBadge) {
      resBadge = el('span', '', 'tag-resonance');
      resBadge.id = 'briefing-detail-resonance';
      resBadge.hidden = true;
      badgesWrap.append(resBadge);
    }
    let carryBadge = $('briefing-detail-carryover');
    if (!carryBadge) {
      carryBadge = el('span', '', 'tag-carryover');
      carryBadge.id = 'briefing-detail-carryover';
      carryBadge.hidden = true;
      badgesWrap.append(carryBadge);
    }
    let offBadge = $('briefing-detail-official');
    if (!offBadge) {
      offBadge = el('span', '', 'tag-official-hit');
      offBadge.id = 'briefing-detail-official';
      offBadge.hidden = true;
      badgesWrap.append(offBadge);
    }
    let curateBtn = $('briefing-curate-btn');
    if (!curateBtn) {
      curateBtn = el('button', '⭐ 选入精选库', 'briefing-curate-btn');
      curateBtn.type = 'button';
      curateBtn.id = 'briefing-curate-btn';
      curateBtn.hidden = true;
      curateBtn.addEventListener('click', () => {
        if (activeDetailCard) void toggleCurateFromCard(activeDetailCard, null, '');
      });
      badgesWrap.append(curateBtn);
    }
    return { resBadge, carryBadge, offBadge, curateBtn };
  }

  function clearDetailView() {
    state.topic = null;
    state.chart = null;
    state.trendRevision++;
    lastTopicSelected = null;
    activeDetailCard = null;
    hoverSlot = null;
    $('topic-title').textContent = '选择左侧列表中的热点事件';
    if ($('briefing-detail-theme')) $('briefing-detail-theme').hidden = true;
    if ($('briefing-detail-kind')) $('briefing-detail-kind').hidden = true;
    if ($('briefing-detail-resonance')) $('briefing-detail-resonance').hidden = true;
    if ($('briefing-detail-carryover')) $('briefing-detail-carryover').hidden = true;
    if ($('briefing-detail-official')) $('briefing-detail-official').hidden = true;
    if ($('briefing-curate-btn')) $('briefing-curate-btn').hidden = true;
    if ($('briefing-detail-meta')) $('briefing-detail-meta').hidden = true;
    if ($('briefing-inline-trend')) $('briefing-inline-trend').hidden = true;
    if ($('briefing-what-happened')) {
      $('briefing-what-happened').textContent = '点选左侧任意热点，即可查看核实后的新闻背景上下文与 Grok 健康/保险切入点。';
    }
    if ($('briefing-focus-block')) $('briefing-focus-block').hidden = true;
    if ($('briefing-variants-block')) $('briefing-variants-block').hidden = true;
    if ($('briefing-sources-list')) $('briefing-sources-list').replaceChildren();
    renderTopicAngles();
  }

  function renderDetailCard(card) {
    activeDetailCard = card;
    hoverSlot = null;
    $('topic-title').textContent = card.title;

    const themeBadge = $('briefing-detail-theme');
    if (themeBadge) {
      const tagText = card.dynamic_tag || card.theme_label || '热点速览';
      themeBadge.textContent = tagText;
      themeBadge.dataset.palette = tagPaletteIndex(tagText);
      themeBadge.hidden = false;
    }

    const kindBadge = $('briefing-detail-kind');
    if (kindBadge) {
      const ck = cardKind(card);
      kindBadge.dataset.kind = ck;
      kindBadge.textContent = ck === 'evergreen' ? '🌿 常青科普话题' : '🔥 时效热点事件';
      kindBadge.hidden = false;
    }

    const parent = parentClusterByTopicId.get(Number(card.topic_id)) || card;
    const { resBadge, carryBadge, offBadge, curateBtn } = ensureDetailExtraBadges();
    if (resBadge) {
      const pCount = Number(parent.platform_count || card.platform_count || 1);
      resBadge.textContent = `跨 ${pCount} 平台`;
      resBadge.hidden = pCount < 2;
    }
    if (carryBadge) {
      if (parent.is_carryover) {
        carryBadge.textContent = parent.carryover_status === 'updated' ? '延续事件·新进展' : '跨天延续';
        carryBadge.hidden = false;
      } else {
        carryBadge.hidden = true;
      }
    }
    if (offBadge) {
      const offs = parent.official_topics || [];
      if (offs.length > 0) {
        offBadge.textContent = `📢 撞中官方话题 ${offs.map(o => o.display_tag).join(' ')}`;
        offBadge.hidden = false;
      } else {
        offBadge.hidden = true;
      }
    }
    if (curateBtn) {
      const picked = Boolean(parent.is_curated_library);
      curateBtn.hidden = false;
      curateBtn.disabled = curatingInFlight;
      curateBtn.setAttribute('aria-pressed', String(picked));
      curateBtn.textContent = picked ? '✓ 已入精选库' : '⭐ 选入精选库';
      curateBtn.title = picked ? '已存入精选话题库（再次点击可移出）' : '一键选入精选话题库，同步至图文创作推荐';
    }

    const metaEl = $('briefing-detail-meta');
    if (metaEl) {
      const sigStr = (card.signals || []).slice(0, 4).map(s => `${s.label} #${s.rank}`).join(' · ');
      const parts = [];
      if (!card.in_board && card.last_seen_at) parts.push(`上次在榜 ${formatted(card.last_seen_at)}`);
      if (sigStr) parts.push(sigStr);
      if (typeof card.heat_score === 'number') parts.push(`热度 ${card.heat_score.toFixed(1)}`);
      metaEl.textContent = parts.join(' · ');
      metaEl.hidden = !parts.length;
    }

    window.requestAnimationFrame(() => drawInlineMiniChart());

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
    }

    const platforms = currentSnapshot()?.platforms || [];
    renderDetailCard(card);
    renderTopicSources(platforms);
    renderTopicAngles();
    void editorialDesk.syncOptions();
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
      // If switching to a track where activeKind has 0 items while the other tab has items, gently land on the non-empty tab
      if (!preserveSelection && (data.items || []).length > 0) {
        const hasInCurrent = data.items.some(it => cardKind(it) === activeKind);
        if (!hasInCurrent) {
          activeKind = activeKind === 'event' ? 'evergreen' : 'event';
        }
      }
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
        activeKind = 'event';
        activeTheme = '';
        expandedClusters.clear();
        expandedSecondary.event = false;
        expandedSecondary.evergreen = false;
        payload = null;
        void loadAndRender({ preserveSelection: false });
      });
    }

    const kindWrap = $('briefing-kind-switch');
    if (kindWrap) {
      kindWrap.addEventListener('click', event => {
        const nextKind = event.target.closest('button[data-kind]')?.dataset.kind;
        if (!nextKind || nextKind === activeKind) return;
        activeKind = nextKind;
        activeTheme = '';
        renderList({ preserveSelection: false });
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
        activeKind = 'event';
        activeTheme = '';
        expandedClusters.clear();
        expandedSecondary.event = false;
        expandedSecondary.evergreen = false;
        const legacyChanged = syncLegacyTrack(nextBt);
        payload = null;
        void loadAndRender({ preserveSelection: false });
        if (legacyChanged) {
          void editorialDesk.load();
          void matrixDesk.refresh();
        }
      });
    }

    const miniCanvas = $('briefing-mini-chart');
    if (miniCanvas) {
      miniCanvas.addEventListener('mousemove', event => {
        if (!activeDetailCard || !payload?.trend_meta) return;
        const rect = miniCanvas.getBoundingClientRect();
        const padL = 18;
        const padR = 6;
        const usable = Math.max(1, rect.width - padL - padR);
        const totalSlots = Math.max(2, Number(payload.trend_meta.slots || 24));
        const ratioX = Math.min(1, Math.max(0, (event.clientX - rect.left - padL) / usable));
        const nextSlot = Math.round(ratioX * (totalSlots - 1));
        if (nextSlot !== hoverSlot) {
          hoverSlot = nextSlot;
          drawInlineMiniChart();
        }
      });
      miniCanvas.addEventListener('mouseleave', () => {
        if (hoverSlot !== null) {
          hoverSlot = null;
          drawInlineMiniChart();
        }
      });
    }

    window.addEventListener('resize', () => {
      if (isActiveView() && activeDetailCard) {
        drawInlineMiniChart();
      }
    });
  }

  function getClusterForTopic(topicId) {
    const tid = Number(topicId || state.topic || 0);
    return parentClusterByTopicId.get(tid) || cardByTopicId.get(tid) || activeDetailCard || null;
  }

  function isAngleInCuratedLibrary(angleText, topicId) {
    const parent = getClusterForTopic(topicId);
    if (!parent || !parent.is_curated_library) return false;
    const pickedAngles = parent.curated_selected_angles || [];
    if (!pickedAngles.length) return false;
    return pickedAngles.includes(String(angleText || '').trim());
  }

  async function toggleCurateFromCard(cardOrNull, angleObj = null, optionId = '') {
    if (curatingInFlight) return;
    const targetCard = cardOrNull || activeDetailCard;
    if (!targetCard) return;
    const parent = parentClusterByTopicId.get(Number(targetCard.topic_id)) || targetCard;
    const memberIds = Array.isArray(parent.cluster_member_ids) && parent.cluster_member_ids.length
      ? parent.cluster_member_ids
      : [Number(parent.topic_id), ...((parent.related_items || []).map(r => Number(r.topic_id)))];
    const sigStr = (parent.signals || []).slice(0, 4).map(s => `${s.label} #${s.rank}`).join(' · ');
    const allAngles = (parent.grok_angles || []).slice(0, 5).map(a => ({
      angle: String(a.angle || ''),
      reason: String(a.reason || ''),
      direction: String(a.direction || ''),
      category: a.category || null,
      option_id: a.run_id ? `grok:${a.run_id}:${a.result_index}` : '',
    })).filter(a => a.angle);

    curatingInFlight = true;
    if ($('briefing-curate-btn')) $('briefing-curate-btn').disabled = true;
    try {
      const res = await api('/desk/curated-topics/toggle', 'POST', {
        topic_id: Number(parent.topic_id),
        member_topic_ids: memberIds,
        title: parent.title,
        content_kind: cardKind(parent),
        dynamic_tag: parent.dynamic_tag || parent.theme_label || '热点精选',
        what_happened: parent.what_happened || parent.one_liner || '',
        public_focus: parent.public_focus || '',
        angle: angleObj ? String(angleObj.angle || '') : '',
        angle_reason: angleObj ? String(angleObj.reason || '') : '',
        direction: angleObj ? String(angleObj.direction || '') : '',
        category: angleObj ? (angleObj.category || null) : null,
        option_id: optionId || '',
        all_angles: allAngles,
        platform_summary: sigStr,
        heat_score: Number(parent.heat_score || 0),
      });
      parent.is_curated_library = Boolean(res.selected);
      parent.curated_library_id = res.item?.id || null;
      parent.curated_selected_angles = (res.item?.selected_angles || []).map(a => a.angle).filter(Boolean);
      const stNode = $('selection-status');
      if (stNode) {
        stNode.textContent = res.selected
          ? '已选入「精选话题库」，团队可在精选话题库与图文创作页直接取用。'
          : '已从「精选话题库」移出。';
        stNode.hidden = false;
      }
      renderList({ preserveSelection: true, allowAutoOpenSecondary: false });
      renderTopicAngles();
    } catch (err) {
      showError(err);
    } finally {
      curatingInFlight = false;
      if ($('briefing-curate-btn')) $('briefing-curate-btn').disabled = false;
    }
  }

  function reset() {
    listReqSeq += 1;
    mode = 'curated';
    briefTrack = 'main';
    activeKind = 'event';
    activeTheme = '';
    activeOfficialId = 0;
    curatingInFlight = false;
    expandedClusters.clear();
    expandedSecondary.event = false;
    expandedSecondary.evergreen = false;
    payload = null;
    cardByTopicId.clear();
    parentClusterByTopicId.clear();
    lastTopicSelected = null;
    activeDetailCard = null;
    hoverSlot = null;
    if ($('tracks')) $('tracks').hidden = false;
    if ($('briefing-kind-switch')) $('briefing-kind-switch').hidden = false;
    if ($('topic-options')) $('topic-options').hidden = false;
    if ($('briefing-inline-trend')) $('briefing-inline-trend').hidden = true;
    if ($('briefing-official-strip')) {
      $('briefing-official-strip').hidden = true;
      $('briefing-official-strip').replaceChildren();
    }
    if ($('legacy-archive-trend')) $('legacy-archive-trend').hidden = true;
  }

  bindEvents();

  return {
    isActiveView,
    loadAndRender,
    renderList,
    reset,
    getClusterForTopic,
    isAngleInCuratedLibrary,
    toggleCurateFromAngle: (angleObj, optionId) => toggleCurateFromCard(activeDetailCard, angleObj, optionId),
  };
})();
