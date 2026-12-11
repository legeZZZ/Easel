'use strict';

const overviewBoards = (() => {
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const shortTimeFmt = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  });

  let acctDays = 7;
  let acctRequest = 0;
  let acctData = null;
  let activeView = null;

  let drawerDays = 7;
  let drawerSort = 'views';
  let drawerRequest = 0;
  let drawerNotesData = null;

  let dispatchDay = 'today';
  let schedFilter = 'all';
  let showExtraTracks = false;
  let filterHotspotId = null;
  let dispatchRequest = 0;
  let dispatchData = null;

  function renderDescNode(descText) {
    const raw = (descText || '').trim();
    if (!raw) return el('div', '', 'ob-muted');
    const parts = raw.split('｜').map(s => s.trim()).filter(Boolean);
    if (parts.length <= 1) {
      const d = el('div', raw, 'ob-muted');
      d.style.fontSize = '12px';
      d.style.marginTop = '3px';
      return d;
    }
    const box = el('div', undefined, 'ob-desc-lines');
    for (const p of parts) {
      box.append(el('div', p));
    }
    return box;
  }

  function svgEl(tag, attrs = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v !== undefined && v !== null) node.setAttribute(k, String(v));
    }
    return node;
  }

  function fmtNum(n) {
    if (n === null || n === undefined) return '—';
    return n >= 10000 ? `${(n / 10000).toFixed(1)}w` : Number(n).toLocaleString('zh-CN');
  }

  function fmtCtr(v) {
    if (v === null || v === undefined) return '—';
    return `${(Number(v) * 100).toFixed(1)}%`;
  }

  function fmtShortTime(isoStr) {
    if (!isoStr) return '—';
    try {
      return shortTimeFmt.format(new Date(isoStr));
    } catch {
      return isoStr;
    }
  }

  function median(arr) {
    const valid = arr.filter(v => v !== null && v !== undefined).map(Number).sort((a, b) => a - b);
    if (!valid.length) return 0;
    const mid = Math.floor(valid.length / 2);
    return valid.length % 2 ? valid[mid] : (valid[mid - 1] + valid[mid]) / 2;
  }

  function showTooltip(evt, dateTitle, mainLine, subLine = '') {
    const tt = $('ob-tooltip');
    tt.replaceChildren(
      el('div', dateTitle, 'ob-tt-d'),
      el('div', mainLine, 'ob-tt-m'),
      ...(subLine ? [el('div', subLine, 'ob-tt-s')] : []),
    );
    tt.style.left = `${evt.clientX}px`;
    tt.style.top = `${evt.clientY}px`;
    tt.classList.add('visible');
  }

  function hideTooltip() {
    $('ob-tooltip')?.classList.remove('visible');
  }

  function openDrawer(titleText, subText, barNode, bodyNodes, footNode = null) {
    hideTooltip();
    $('ob-drawer-title').textContent = titleText;
    $('ob-drawer-sub').textContent = subText;
    const barSlot = $('ob-drawer-bar-slot');
    barSlot.replaceChildren(...(barNode ? [barNode] : []));
    $('ob-drawer-body').replaceChildren(...bodyNodes);
    const footSlot = $('ob-drawer-foot-slot');
    footSlot.replaceChildren(...(footNode ? [footNode] : []));
    $('ob-backdrop').classList.add('open');
    $('ob-drawer').classList.add('open');
  }

  function closeDrawer() {
    drawerRequest++;
    $('ob-backdrop')?.classList.remove('open');
    $('ob-drawer')?.classList.remove('open');
  }

  function setStatus(id, msg, isError = false) {
    const node = $(id);
    if (!node) return;
    node.textContent = msg;
    node.classList.toggle('error', isError);
  }

  // ==================== VIEW 1: ACCOUNTS OVERVIEW (PARADIGM A) ====================
  async function loadAccounts() {
    const req = ++acctRequest;
    setStatus('ob-acct-status', '正在读取账号数据…');
    try {
      const data = await api(`/desk/accounts-overview?days=${acctDays}`);
      if (req !== acctRequest) return;
      acctData = data;
      setStatus('ob-acct-status', '');
      renderAccountsBoard();
    } catch (err) {
      if (req !== acctRequest) return;
      setStatus('ob-acct-status', err.message, true);
    }
  }

  function renderAccountsBoard() {
    if (!acctData) return;
    const { macro, items, dates, stale_account_count } = acctData;

    // Stale warning badge
    const staleChip = $('ob-acct-stale-chip');
    staleChip.hidden = !stale_account_count;
    staleChip.textContent = `${stale_account_count} 个账号超24h未同步`;

    // 10-column macro strip (including total account count)
    const macroCells = [
      ['账号数', String(macro.account_count), false],
      ['发帖', String(macro.posts), false],
      ['曝光', fmtNum(macro.impressions), false],
      ['观看', fmtNum(macro.views), false],
      ['均CTR', fmtCtr(macro.ctr), false],
      ['赞', fmtNum(macro.likes), false],
      ['评', fmtNum(macro.comments), false],
      ['藏', fmtNum(macro.favorites), false],
      ['转', fmtNum(macro.shares), false],
      ['涨粉', macro.followers_gained > 0 ? `+${fmtNum(macro.followers_gained)}` : '0', macro.followers_gained > 0],
    ];
    $('ob-acct-macro').replaceChildren(...macroCells.map(([k, v, isAcc]) => {
      const cell = el('div', undefined, 'ob-macro-cell');
      cell.append(el('div', k, 'ob-macro-k'), el('div', v, isAcc ? 'ob-macro-v accent' : 'ob-macro-v'));
      return cell;
    }));

    // Timeline header ticks
    $('ob-tl-range-label').textContent = `近 ${acctDays} 日`;
    const ticks = dates.length <= 7
      ? dates
      : [dates[0], dates[7], dates[14], dates[21], dates[dates.length - 1]].filter(Boolean);
    $('ob-tl-axis').replaceChildren(...ticks.map(t => el('span', t)));

    const tbody = $('ob-acct-tbody');
    if (!items.length) {
      const tr = el('tr');
      const td = el('td', undefined, 'ob-empty');
      td.colSpan = 11;
      td.append(document.createTextNode('暂无在用的小红书账号。可前往 '), (() => {
        const a = el('a', '账号管理');
        a.href = '#publishing-accounts';
        return a;
      })(), document.createTextNode(' 登记并使用采集扩展同步数据。'));
      tr.append(td);
      tbody.replaceChildren(tr);
      return;
    }

    const sortBy = $('ob-acct-sort').value;
    const sharedScale = $('ob-shared-scale').checked;

    const sorted = items.slice().sort((a, b) => {
      if (sortBy === 'sync') return (b.sync_stale ? 1 : 0) - (a.sync_stale ? 1 : 0);
      const va = a.totals[sortBy] ?? -1;
      const vb = b.totals[sortBy] ?? -1;
      return vb - va;
    });

    const maxImpTotal = Math.max(...sorted.map(r => r.totals.impressions || 0), 1);
    const maxViewsTotal = Math.max(...sorted.map(r => r.totals.views || 0), 1);
    const gMaxImp = Math.max(...sorted.flatMap(r => r.daily.impressions.filter(v => v !== null)), 1);
    const gMaxViews = Math.max(...sorted.flatMap(r => r.daily.views.filter(v => v !== null)), 1);

    tbody.replaceChildren(...sorted.map(row => {
      const t = row.totals;
      const impW = Math.round(((t.impressions || 0) / maxImpTotal) * 100);
      const viewW = Math.round(((t.views || 0) / maxViewsTotal) * 100);
      const maxI = sharedScale ? gMaxImp : Math.max(...row.daily.impressions.filter(v => v !== null), 1);
      const maxV = sharedScale ? gMaxViews : Math.max(...row.daily.views.filter(v => v !== null), 1);

      const tr = el('tr');
      tr.addEventListener('click', () => {
        drawerDays = acctDays;
        void openAccountNotesDrawer(row.account_id);
      });

      const tdAcct = el('td', undefined, 'ob-acct-col');
      const nameWrap = el('span', undefined, 'ob-acct-name');
      nameWrap.append(document.createTextNode(row.name));
      if (row.sync_stale) nameWrap.append(el('span', '未同步', 'ob-stale-tag'));
      tdAcct.append(nameWrap);

      const makeBarTd = (val, pct, cls) => {
        const td = el('td', undefined, 'num');
        const box = el('span', undefined, 'ob-bar-num');
        const fill = el('span', undefined, cls);
        fill.style.width = `${row.has_data ? pct : 0}%`;
        box.append(fill, el('span', row.has_data ? fmtNum(val) : '—', 'ob-bar-txt'));
        td.append(box);
        return td;
      };

      const ctrHigh = row.has_data && t.ctr !== null && t.ctr >= 0.09;
      const tdCtr = el('td', row.has_data ? fmtCtr(t.ctr) : '—', `num ${ctrHigh ? 'ob-accent' : (row.has_data ? 'ob-strong' : 'ob-muted')}`);
      const folText = !row.has_data ? '—' : (t.followers_gained > 0 ? `+${fmtNum(t.followers_gained)}` : '0');
      const tdFol = el('td', folText,
        `num ob-group-start ${row.has_data && t.followers_gained > 0 ? 'ob-accent' : 'ob-zero'}`);

      const tdTl = el('td', undefined, 'ob-tl-td');
      tdTl.append(buildTimelineSVG(row, dates, 286, 46, maxI, maxV));

      tr.append(
        tdAcct,
        el('td', row.has_data ? String(t.posts) : '—', row.has_data ? 'num ob-strong' : 'num ob-muted'),
        makeBarTd(t.impressions, impW, 'ob-bar-fill'),
        makeBarTd(t.views, viewW, 'ob-bar-fill views'),
        tdCtr,
        el('td', row.has_data ? fmtNum(t.likes) : '—', 'sub-num ob-group-start ob-muted'),
        el('td', row.has_data ? fmtNum(t.comments) : '—', 'sub-num ob-muted'),
        el('td', row.has_data ? fmtNum(t.favorites) : '—', 'sub-num ob-muted'),
        el('td', row.has_data ? fmtNum(t.shares) : '—', 'sub-num ob-muted'),
        tdFol,
        tdTl,
      );
      return tr;
    }));
  }

  function buildTimelineSVG(row, dates, W, H, maxImp, maxViews) {
    const n = dates.length;
    const padX = n <= 7 ? 12 : 4;
    const padTop = 6;
    const padBot = 12;
    const chartH = H - padTop - padBot;
    const stepX = n > 1 ? (W - padX * 2) / (n - 1) : 0;
    const xAt = i => padX + i * stepX;
    const yView = v => padTop + (1 - v / (maxViews * 1.1)) * chartH;
    const hImp = v => (v / (maxImp * 1.1)) * chartH;
    const barW = n <= 7 ? 13 : Math.max(3.5, stepX * 0.62);
    const d = row.daily;
    const activeViews = d.views.filter((v, idx) => v !== null && (v > 0 || (d.posts[idx] || 0) > 0));
    const medV = median(activeViews);

    const svg = svgEl('svg', {
      viewBox: `0 0 ${W} ${H}`,
      preserveAspectRatio: 'none',
      style: `width:100%;height:${H}px;display:block;overflow:visible;`,
    });

    if (!row.has_data) {
      svg.append(svgEl('line', {
        x1: padX, y1: H / 2, x2: W - padX, y2: H / 2,
        stroke: '#b5b2a8', 'stroke-width': 1.4, 'stroke-dasharray': '3 3',
      }));
      return svg;
    }

    let solidD = '';
    let dashedD = '';
    let lastIdx = -1;
    const overlayNodes = [];

    dates.forEach((dateLabel, i) => {
      const x = xAt(i);
      const imp = d.impressions[i];
      const v = d.views[i];
      const post = d.posts[i];

      if (post === null) {
        svg.append(svgEl('circle', { cx: x, cy: H - 4, r: n <= 7 ? 2.2 : 1.5, fill: '#fef7ec', stroke: '#b45309', 'stroke-width': 1 }));
      } else if (post > 0) {
        svg.append(svgEl('circle', { cx: x, cy: H - 4, r: n <= 7 ? 2.3 : 1.6, fill: '#18181b' }));
      } else if (n <= 7) {
        svg.append(svgEl('circle', { cx: x, cy: H - 4, r: 2, fill: '#ffffff', stroke: '#cfcbc0', 'stroke-width': 1.1 }));
      }

      if (v !== null && imp !== null) {
        if (imp > 0) {
          const bh = Math.max(1.5, hImp(imp));
          svg.append(svgEl('rect', {
            x: x - barW / 2, y: H - padBot - bh, width: barW, height: bh, rx: 1.5, fill: '#eae7de',
          }));
        }

        const y = yView(v);
        if (lastIdx === -1) solidD += `M ${x} ${y}`;
        else if (i === lastIdx + 1) solidD += ` L ${x} ${y}`;
        else {
          dashedD += ` M ${xAt(lastIdx)} ${yView(d.views[lastIdx])} L ${x} ${y}`;
          solidD += ` M ${x} ${y}`;
        }
        lastIdx = i;

        const isBoom = medV > 0 && v >= medV * 2 && (post || 0) > 0;
        if (isBoom) {
          overlayNodes.push(svgEl('circle', { cx: x, cy: y, r: n <= 7 ? 3.2 : 2.5, fill: '#c93232', stroke: '#ffffff', 'stroke-width': 1 }));
        } else if (n <= 7) {
          overlayNodes.push(svgEl('circle', { cx: x, cy: y, r: 1.9, fill: '#18181b' }));
        }

        const hit = svgEl('rect', {
          x: x - (stepX || W) / 2, y: 0, width: stepX || W, height: H, fill: 'transparent',
        });
        const mainLine = `发 ${post} · 曝 ${fmtNum(imp)} · 观 ${fmtNum(v)} · CTR ${fmtCtr(d.ctr[i])}`;
        const subLine = `赞${d.likes[i]} 评${d.comments[i]} 藏${d.favorites[i]} 转${d.shares[i]} · +${d.followers_gained[i]}粉`;
        hit.addEventListener('mouseenter', evt => showTooltip(evt, `${row.name} · ${dateLabel}`, mainLine, subLine));
        hit.addEventListener('mouseleave', hideTooltip);
        overlayNodes.push(hit);
      }
    });

    if (lastIdx !== -1 && lastIdx < n - 1) {
      const ly = yView(d.views[lastIdx]);
      dashedD += ` M ${xAt(lastIdx)} ${ly} L ${xAt(n - 1)} ${ly}`;
    }

    if (solidD) {
      svg.append(svgEl('path', {
        d: solidD, fill: 'none', stroke: '#18181b', 'stroke-width': n <= 7 ? 1.8 : 1.5,
        'stroke-linecap': 'round', 'stroke-linejoin': 'round',
      }));
    }
    if (dashedD) {
      svg.append(svgEl('path', {
        d: dashedD, fill: 'none', stroke: '#b5b2a8', 'stroke-width': 1.4, 'stroke-dasharray': '3 3',
      }));
    }
    svg.append(...overlayNodes);
    return svg;
  }

  async function openAccountNotesDrawer(accountId) {
    const req = ++drawerRequest;
    openDrawer('读取中…', '', null, [el('p', '正在加载账号笔记明细…', 'ob-empty')]);
    try {
      const data = await api(`/desk/accounts-overview/${accountId}/notes?days=${drawerDays}`);
      if (req !== drawerRequest) return;
      drawerNotesData = data;
      renderAccountNotesDrawer(accountId);
    } catch (err) {
      if (req !== drawerRequest) return;
      openDrawer('加载失败', '', null, [el('p', err.message, 'ob-status error')]);
    }
  }

  function renderAccountNotesDrawer(accountId) {
    if (!drawerNotesData) return;
    const { account, dates, items } = drawerNotesData;

    const bar = el('div', undefined, 'ob-drawer-bar');
    const seg = el('div', undefined, 'ob-seg');
    for (const d of [7, 30]) {
      const btn = el('button', `${d}日走势`);
      btn.type = 'button';
      btn.setAttribute('aria-pressed', String(drawerDays === d));
      btn.addEventListener('click', () => {
        if (drawerDays === d) return;
        drawerDays = d;
        void openAccountNotesDrawer(accountId);
      });
      seg.append(btn);
    }

    const sel = el('select', undefined, 'ob-select');
    for (const [val, label] of [
      ['views', '按观看降序'],
      ['ctr', '按CTR降序'],
      ['favorites', '按收藏降序'],
      ['followers_gained', '按涨粉降序'],
      ['time', '按发布时间'],
    ]) {
      sel.add(new Option(label, val, false, drawerSort === val));
    }
    sel.addEventListener('change', () => {
      drawerSort = sel.value;
      renderAccountNotesDrawer(accountId);
    });
    bar.append(seg, sel);

    const sorted = items.slice().sort((a, b) => {
      if (drawerSort === 'time') return (b.published_at || '').localeCompare(a.published_at || '');
      return (b.metrics[drawerSort] ?? -1) - (a.metrics[drawerSort] ?? -1);
    });

    const bodyNodes = sorted.length ? sorted.map(note => {
      const card = el('article', undefined, 'ob-note-item');
      const head = el('div', undefined, 'ob-note-head');
      const titleBox = el('div', note.title || note.note_id, 'ob-note-title');
      if (note.public_url && /^https:\/\//i.test(note.public_url)) {
        const link = el('a', ' 原文');
        link.href = note.public_url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.style.fontSize = '11.5px';
        link.style.fontWeight = '600';
        titleBox.append(link);
      }
      head.append(titleBox, el('div', fmtShortTime(note.published_at), 'ob-note-meta'));

      const m = note.metrics;
      const grid = el('div', undefined, 'ob-note-metrics');
      const fields = [
        ['曝光', fmtNum(m.impressions), false],
        ['观看', fmtNum(m.views), false],
        ['CTR', fmtCtr(m.ctr), m.ctr !== null && m.ctr >= 0.09],
        ['赞', fmtNum(m.likes), false],
        ['评', fmtNum(m.comments), false],
        ['藏', fmtNum(m.favorites), false],
        ['转', fmtNum(m.shares), false],
        ['涨粉', m.followers_gained > 0 ? `+${fmtNum(m.followers_gained)}` : (m.followers_gained === 0 ? '0' : '—'), m.followers_gained > 0],
      ];
      for (const [k, v, acc] of fields) {
        const cell = el('div');
        cell.append(el('span', k, 'ob-nm-k'), el('span', v, acc ? 'ob-nm-v accent' : 'ob-nm-v'));
        grid.append(cell);
      }
      card.append(head, grid);

      if (note.single_snapshot) {
        card.append(el('div', '单次快照（暂未积累多日走势）', 'ob-snap-box'));
      } else {
        const tWrap = el('div');
        const tHead = el('div', undefined, 'ob-trend-head');
        const ticks = dates.length <= 7
          ? [dates[0], dates[Math.floor(dates.length / 2)], dates[dates.length - 1]]
          : [dates[0], dates[14], dates[dates.length - 1]];
        tHead.append(el('span', `近 ${drawerDays} 日累计观看走势`), el('span', ticks.filter(Boolean).join(' — ')));
        tWrap.append(tHead, buildNoteTrendSVG(note.title || note.note_id, note.trend_views, dates, 480, 44));
        card.append(tWrap);
      }
      return card;
    }) : [el('p', '该账号暂无已同步的笔记记录。', 'ob-empty')];

    openDrawer(account.name, `共 ${items.length} 篇可见已同步笔记`, bar, bodyNodes);
  }

  function buildNoteTrendSVG(title, series, dates, W, H) {
    const n = dates.length;
    const valid = series.filter(v => v !== null);
    if (valid.length <= 1) return el('div', '单次快照（暂未积累多日走势）', 'ob-snap-box');
    const maxV = Math.max(...valid, 1) * 1.12;
    const padX = 6, padTop = 5, padBot = 5;
    const chartH = H - padTop - padBot;
    const stepX = (W - padX * 2) / (n - 1);
    const xAt = i => padX + i * stepX;
    const yAt = v => padTop + (1 - v / maxV) * chartH;

    const svg = svgEl('svg', {
      viewBox: `0 0 ${W} ${H}`,
      preserveAspectRatio: 'none',
      style: `width:100%;height:${H}px;display:block;overflow:visible;`,
    });
    svg.append(svgEl('line', { x1: 0, y1: H - padBot, x2: W, y2: H - padBot, stroke: '#ece9e0', 'stroke-width': 1 }));

    let pathD = '';
    let areaD = '';
    let firstIdx = -1;
    let lastIdx = -1;
    const peak = Math.max(...valid);
    const hits = [];

    series.forEach((v, i) => {
      if (v !== null) {
        const x = xAt(i), y = yAt(v);
        if (firstIdx === -1) {
          firstIdx = i;
          pathD += `M ${x} ${y}`;
          areaD += `M ${x} ${H - padBot} L ${x} ${y}`;
        } else {
          pathD += ` L ${x} ${y}`;
          areaD += ` L ${x} ${y}`;
        }
        lastIdx = i;
        if (n <= 7 || v === peak) {
          hits.push(svgEl('circle', { cx: x, cy: y, r: v === peak ? 2.7 : 1.8, fill: v === peak ? '#c93232' : '#18181b' }));
        }
        const hit = svgEl('rect', { x: x - stepX / 2, y: 0, width: stepX, height: H, fill: 'transparent' });
        hit.addEventListener('mouseenter', evt => showTooltip(evt, `${dates[i]} · ${title.slice(0, 16)}`, `观测观看：${fmtNum(v)}`));
        hit.addEventListener('mouseleave', hideTooltip);
        hits.push(hit);
      }
    });
    if (lastIdx !== -1) areaD += ` L ${xAt(lastIdx)} ${H - padBot} Z`;

    svg.append(
      svgEl('path', { d: areaD, fill: 'rgba(24,24,27,0.05)' }),
      svgEl('path', { d: pathD, fill: 'none', stroke: '#18181b', 'stroke-width': 1.6, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }),
      ...hits,
    );
    return svg;
  }

  // ==================== VIEW 2: HOTSPOT DISPATCH BOARD ====================
  async function loadDispatch(feedback = '') {
    const req = ++dispatchRequest;
    setStatus('ob-disp-status', feedback || '正在读取每日选题排期…');
    try {
      const data = await api(`/desk/dispatch?day=${dispatchDay}&include_extra=${showExtraTracks}`);
      if (req !== dispatchRequest) return;
      dispatchData = data;
      if (filterHotspotId && !(data.hot_pool || []).some(h => h.topic_id === filterHotspotId)) {
        filterHotspotId = null;
      }
      setStatus('ob-disp-status', feedback);
      renderDispatchBoard();
    } catch (err) {
      if (req !== dispatchRequest) return;
      setStatus('ob-disp-status', err.message, true);
    }
  }

  function renderDispatchBoard() {
    if (!dispatchData) return;
    const { hot_pool, evergreen_pool, accounts, can_manage_pool, ai_status, extra_account_count } = dispatchData;

    $('ob-ever-cnt').textContent = String(evergreen_pool.length);
    $('ob-ai-refresh-btn').hidden = !can_manage_pool;
    $('ob-pool-heading').textContent = `${dispatchDay === 'today' ? '今日' : '昨日'}实时热点池 (${hot_pool.length})`;
    $('ob-clear-hs-btn').hidden = !filterHotspotId;
    $('ob-sched-all-cnt').textContent = `全部账号 (${accounts.length})`;

    const extraLabel = $('ob-show-extra-label');
    if (extraLabel) {
      extraLabel.textContent = extra_account_count > 0
        ? `显示课外赛道 (AI · ${extra_account_count}号)`
        : '显示课外赛道 (AI)';
    }

    const aiBadge = $('ob-ai-badge');
    if (aiBadge) {
      if (ai_status && ai_status.enabled) {
        const modelTag = (ai_status.model || 'AI').toUpperCase();
        const timePart = ai_status.last_evaluated_at ? ` · ${fmtShortTime(ai_status.last_evaluated_at)}更新` : '';
        aiBadge.textContent = `${modelTag} 每小时滚动 · 24h准入 ${ai_status.eligible_24h || 0} 题${timePart}`;
        aiBadge.hidden = false;
      } else {
        aiBadge.hidden = true;
      }
    }

    // Layer 1: Hotspot strip
    const hsStrip = $('ob-hs-strip');
    if (!hot_pool.length) {
      hsStrip.replaceChildren(el('div', '当前暂无实时热点快照，可使用常青补位池排期。', 'ob-snap-box'));
      hsStrip.firstChild.style.gridColumn = '1 / -1';
    } else {
      hsStrip.replaceChildren(...hot_pool.map(hs => {
        const card = el('article', undefined, `ob-hs-card ${filterHotspotId === hs.topic_id ? 'filtered' : ''}`);
        card.addEventListener('click', () => {
          filterHotspotId = filterHotspotId === hs.topic_id ? null : hs.topic_id;
          renderDispatchBoard();
        });

        const top = el('div', undefined, 'ob-hs-top');
        top.append(el('span', hs.freshness, 'ob-hs-tag'));

        if (can_manage_pool && dispatchDay === 'today') {
          const ops = el('div', undefined, 'ob-hs-ops');
          const toEver = el('button', '转常青', 'ob-mini-btn');
          toEver.type = 'button';
          toEver.addEventListener('click', evt => {
            evt.stopPropagation();
            void changeTopicPool(hs.topic_id, 'evergreen');
          });
          const dismiss = el('button', '×', 'ob-mini-btn');
          dismiss.type = 'button';
          dismiss.title = '淘汰该热点';
          dismiss.addEventListener('click', evt => {
            evt.stopPropagation();
            void changeTopicPool(hs.topic_id, 'dismissed');
          });
          ops.append(toEver, dismiss);
          top.append(ops);
        }

        const foot = el('div', undefined, 'ob-hs-foot');
        const colBtn = el('button', `已配 ${hs.assigned_count} 号 · 查撞车`,
          `ob-collision-btn ${hs.assigned_count >= 3 ? 'crowded' : ''}`);
        colBtn.type = 'button';
        colBtn.addEventListener('click', evt => {
          evt.stopPropagation();
          openCollisionDrawer(hs);
        });
        foot.append(el('span', hs.source), colBtn);

        card.append(top, el('div', hs.title, 'ob-hs-title'), foot);
        return card;
      }));
    }

    // Layer 2: Account-centric rows
    const rowsBox = $('ob-sched-rows');
    if (!accounts.length) {
      rowsBox.replaceChildren(el('p', '暂无在用发布账号，请先在「账号管理」中登记账号。', 'ob-empty'));
      return;
    }

    const filteredAccounts = accounts.filter(acc => {
      const doneCnt = acc.picks.filter(p => p.state === 'confirmed' || p.state === 'drafted').length;
      if (schedFilter === 'pending') return doneCnt === 0;
      if (schedFilter === 'done') return doneCnt > 0;
      return true;
    });

    if (!filteredAccounts.length) {
      rowsBox.replaceChildren(el('p', '当前筛选条件下没有账号。', 'ob-empty'));
      return;
    }

    rowsBox.replaceChildren(...filteredAccounts.map(acc => {
      const row = el('div', undefined, 'ob-sched-row');
      const confirmedCnt = acc.picks.filter(p => p.state === 'confirmed' || p.state === 'drafted').length;
      const draftedCnt = acc.picks.filter(p => p.state === 'drafted').length;

      const acctCell = el('div', undefined, 'ob-sched-acct');
      acctCell.addEventListener('click', () => openAgentPushDrawer(acc));

      const pill = draftedCnt > 0
        ? el('span', `已建稿 ${draftedCnt}`, 'ob-state-pill drafted')
        : confirmedCnt > 0
        ? el('span', `已定 ${confirmedCnt} 题`, 'ob-state-pill done')
        : el('span', '待确认', 'ob-state-pill pending');

      const metaRow = el('div', undefined, 'ob-sched-meta');
      metaRow.append(pill, el('span', `Top ${acc.picks.length} 预览 →`));
      metaRow.lastChild.style.color = '#8a8880';

      const trackMap = { health: '健康', insurance: '保险', ai: 'AI课外' };
      const nameRow = el('div', acc.name, 'ob-sched-name');
      if (acc.track && trackMap[acc.track]) {
        nameRow.append(el('span', trackMap[acc.track], `ob-track-tag ${acc.track}`));
      }

      acctCell.append(
        nameRow,
        el('p', acc.positioning, 'ob-sched-pos'),
        metaRow,
      );

      const picksGrid = el('div', undefined, 'ob-sched-picks');
      if (!acc.picks.length && !acc.can_write) {
        picksGrid.append(el('div', '当前时段暂无高契合热点匹配该人设', 'ob-snap-box'));
      }
      for (const item of acc.picks) {
        const ang = item.angles[item.selected_idx] || item.angles[0] || { title: item.topic_title, desc: '' };
        const dimmed = filterHotspotId && item.topic_id !== filterHotspotId ? 'dimmed' : '';
        const card = el('article', undefined, `ob-pick-card state-${item.state} ${dimmed}`);
        card.addEventListener('click', () => openPickDrawer(acc, item));

        const top = el('div', undefined, 'ob-pick-top');
        top.append(
          el('span', item.pool === 'hot' ? '实时' : '常青补位', `ob-pick-src ${item.pool}`),
          el('span', `#${item.short_title}`, 'ob-pick-ref'),
        );

        const topBlock = el('div');
        topBlock.append(top, el('div', ang.title, 'ob-pick-angle'));
        topBlock.lastChild.style.marginTop = '4px';

        const foot = el('div', undefined, 'ob-pick-foot');
        foot.append(el('span', item.angles.length > 1 ? `+${item.angles.length - 1} 备选角` : '点卡片查看', 'ob-pick-more'));

        if (acc.can_write) {
          if (item.state === 'ai') {
            const btn = el('button', '✓ 采纳', 'ob-pick-btn');
            btn.type = 'button';
            btn.addEventListener('click', evt => {
              evt.stopPropagation();
              void updatePick(item.id, { state: 'confirmed' }, '已采纳 ✓');
            });
            foot.append(btn);
          } else if (item.state === 'confirmed') {
            const btn = el('button', '去建稿 →', 'ob-pick-btn go');
            btn.type = 'button';
            btn.addEventListener('click', evt => {
              evt.stopPropagation();
              void handoffToDraft(item);
            });
            foot.append(btn);
          } else {
            const btn = el('button', '● 已建稿', 'ob-pick-btn dark');
            btn.type = 'button';
            btn.addEventListener('click', evt => {
              evt.stopPropagation();
              void jumpToCreatorDesk(item.track, item.choice_id);
            });
            foot.append(btn);
          }
        }

        card.append(topBlock, foot);
        picksGrid.append(card);
      }

      if (acc.can_write && acc.picks.length < 3 && (hot_pool.length || evergreen_pool.length)) {
        const addBtn = el('button', '+ 从热点/常青池加题', 'ob-pick-add');
        addBtn.type = 'button';
        addBtn.addEventListener('click', () => openManualAddDrawer(acc));
        picksGrid.append(addBtn);
      }

      row.append(acctCell, picksGrid);
      return row;
    }));
  }

  async function changeTopicPool(topicId, pool) {
    try {
      await api(`/desk/dispatch/topics/${topicId}/pool`, 'PUT', { pool, day: dispatchDay });
      if (filterHotspotId === topicId) filterHotspotId = null;
      await loadDispatch(pool === 'dismissed' ? '已淘汰该热点并重算排期' : '已更新热点分类并同步排期');
    } catch (err) {
      setStatus('ob-disp-status', err.message, true);
    }
  }

  async function refreshDispatches() {
    const btn = $('ob-ai-refresh-btn');
    btn.disabled = true;
    setStatus('ob-disp-status', '正在按最新热点池刷新各账号 Top 3 推荐…');
    try {
      const res = await api('/desk/dispatch/refresh', 'POST', { day: dispatchDay, use_grok: true });
      await loadDispatch(`已刷新 ${res.refreshed} 条未锁定推荐`);
    } catch (err) {
      setStatus('ob-disp-status', err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  async function updatePick(itemId, payload, feedback) {
    try {
      await api(`/desk/dispatch/items/${itemId}`, 'PUT', payload);
      await loadDispatch(feedback);
    } catch (err) {
      setStatus('ob-disp-status', err.message, true);
    }
  }

  async function removePick(itemId) {
    try {
      await api(`/desk/dispatch/items/${itemId}`, 'DELETE');
      closeDrawer();
      await loadDispatch('已从该账号排期移出');
    } catch (err) {
      setStatus('ob-disp-status', err.message, true);
    }
  }

  async function jumpToCreatorDesk(targetTrack, choiceId = null) {
    closeDrawer();
    if (targetTrack && state.track !== targetTrack) {
      state.track = targetTrack;
      const url = new URL(location.href);
      url.searchParams.set('track', targetTrack);
      history.replaceState(null, '', url);
      state.platform = '';
      state.archiveBoard = null;
      state.angleFilter = '';
      state.batchId = '';
      if ($('query')) $('query').value = '';
      if ($('selection-status')) $('selection-status').hidden = true;
      clearTrend();
      renderTrack();
      renderBoard();
      void loadSpotlight();
      void matrixDesk.refresh();
    }
    if (location.hash === '#creator-desk') {
      publishingDesk.syncView();
    } else {
      location.hash = '#creator-desk';
    }
    await editorialDesk.load();
    const card = choiceId ? $('desk-choices')?.querySelector(`[data-choice="${choiceId}"]`) : null;
    if (card) {
      for (const detail of card.querySelectorAll('details')) detail.open = true;
      card.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } else {
      $('creator-desk')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  async function handoffToDraft(item) {
    setStatus('ob-disp-status', '正在认领选题并生成初稿…');
    try {
      const res = await api(`/desk/dispatch/items/${item.id}/draft`, 'POST', {
        content_type: 'image_text',
        kind: 'monologue',
      });
      await loadDispatch('已生成初稿');
      await jumpToCreatorDesk(res.track, res.choice_id);
    } catch (err) {
      setStatus('ob-disp-status', err.message, true);
    }
  }

  function openPickDrawer(acc, item) {
    const isDrafted = item.state === 'drafted';
    const body = [
      el('div', `适配依据：${item.reason}`, 'ob-info-box indigo'),
    ];
    if (isDrafted) {
      body.push(el('div', '该选题已认领并生成初稿，角度已锁定；请前往创作与复盘查看或编辑草稿。', 'ob-snap-box'));
    }
    const heading = el('div', `切入角度（共 ${item.angles.length} 个）`, 'ob-strong');
    heading.style.fontSize = '12px';
    body.push(heading);

    item.angles.forEach((ang, idx) => {
      const opt = el('div', undefined, `ob-angle-opt ${idx === item.selected_idx ? 'selected' : ''}`);
      if (isDrafted) opt.style.cursor = 'default';
      const t = el('div', `${idx === item.selected_idx ? '✓ ' : ''}${ang.title}`, 'ob-strong');
      t.style.fontSize = '13px';
      opt.append(t, renderDescNode(ang.desc || ''));
      if (acc.can_write && !isDrafted) {
        opt.addEventListener('click', async () => {
          await updatePick(item.id, { selected_idx: idx }, '已切换切入角度');
          const refreshedAcc = dispatchData?.accounts.find(a => a.id === acc.id);
          const refreshedItem = refreshedAcc?.picks.find(p => p.id === item.id);
          if (refreshedAcc && refreshedItem) openPickDrawer(refreshedAcc, refreshedItem);
        });
      }
      body.push(opt);
    });

    if (acc.can_write && !isDrafted) {
      const row = el('div', undefined, 'ob-custom-row');
      const inp = el('input');
      inp.type = 'text';
      inp.maxLength = 120;
      inp.placeholder = '自定义补充一个切入角度…';
      const addB = el('button', '添加', 'ob-btn');
      addB.type = 'button';
      addB.addEventListener('click', async () => {
        const val = inp.value.trim();
        if (!val) return;
        await updatePick(item.id, { custom_angle: val }, '已添加自定义角度');
        const refreshedAcc = dispatchData?.accounts.find(a => a.id === acc.id);
        const refreshedItem = refreshedAcc?.picks.find(p => p.id === item.id);
        if (refreshedAcc && refreshedItem) openPickDrawer(refreshedAcc, refreshedItem);
      });
      row.append(inp, addB);
      body.push(row);
    }

    let foot = null;
    if (acc.can_write) {
      foot = el('div', undefined, 'ob-drawer-foot');
      if (isDrafted) {
        const spacer = el('span', '已关联草稿', 'ob-muted');
        spacer.style.fontSize = '12px';
        const viewBtn = el('button', '去查看草稿 →', 'ob-btn ob-btn-primary');
        viewBtn.type = 'button';
        viewBtn.addEventListener('click', () => { void jumpToCreatorDesk(item.track, item.choice_id); });
        foot.append(spacer, viewBtn);
      } else {
        const rmBtn = el('button', '移出', 'ob-btn');
        rmBtn.type = 'button';
        rmBtn.style.color = '#c93232';
        rmBtn.addEventListener('click', () => { void removePick(item.id); });

        const right = el('div', undefined, 'ob-ctrl-group');
        const cfBtn = el('button', '✓ 采纳', 'ob-btn');
        cfBtn.type = 'button';
        cfBtn.addEventListener('click', async () => {
          await updatePick(item.id, { state: 'confirmed' }, '已采纳 ✓');
          closeDrawer();
        });
        const drBtn = el('button', '去建稿 →', 'ob-btn ob-btn-primary');
        drBtn.type = 'button';
        drBtn.addEventListener('click', () => { void handoffToDraft(item); });
        right.append(cfBtn, drBtn);
        foot.append(rmBtn, right);
      }
    }

    openDrawer(`${acc.name} × 选题角度`, item.topic_title, null, body, foot);
  }

  function openCollisionDrawer(hs) {
    if (!dispatchData) return;
    const matched = [];
    for (const acc of dispatchData.accounts) {
      const pick = acc.picks.find(p => p.topic_id === hs.topic_id);
      if (pick) matched.push({ acc, pick });
    }

    const info = el('div', undefined, 'ob-info-box');
    const h = el('div', hs.title, 'ob-strong');
    h.style.marginBottom = '4px';
    info.append(h, el('div', hs.summary));

    const label = el('div', `已分配 ${matched.length} 个账号（核对同题不同角）`, 'ob-strong');
    label.style.fontSize = '12px';

    const list = matched.length ? matched.map(({ acc, pick }) => {
      const ang = pick.angles[pick.selected_idx] || pick.angles[0] || { title: hs.title, desc: '' };
      const card = el('div', undefined, 'ob-note-item');
      card.style.cursor = 'pointer';
      card.addEventListener('click', () => openPickDrawer(acc, pick));
      const top = el('div', undefined, 'ob-note-head');
      top.append(el('strong', acc.name), el('span', pick.state === 'drafted' ? '● 已建稿' : pick.state === 'confirmed' ? '✓ 已采纳' : '待审', 'ob-note-meta'));
      card.append(top, el('div', ang.title, 'ob-strong'), renderDescNode(ang.desc || ''));
      return card;
    }) : [el('div', '暂未分配给任何账号', 'ob-snap-box')];

    let foot = null;
    if (dispatchData.can_manage_pool && dispatchDay === 'today') {
      foot = el('div', undefined, 'ob-drawer-foot');
      const mv = el('button', hs.pool === 'hot' ? '转常青池' : '提为实时', 'ob-btn');
      mv.type = 'button';
      mv.addEventListener('click', () => {
        closeDrawer();
        void changeTopicPool(hs.topic_id, hs.pool === 'hot' ? 'evergreen' : 'hot');
      });
      const ok = el('button', '关闭', 'ob-btn ob-btn-primary');
      ok.type = 'button';
      ok.addEventListener('click', closeDrawer);
      foot.append(mv, ok);
    }

    openDrawer('同题防撞车核对', `${hs.source} · ${hs.freshness}`, null, [info, label, ...list], foot);
  }

  function openManualAddDrawer(acc) {
    if (!dispatchData) return;
    const existingIds = new Set(acc.picks.map(p => p.topic_id));
    const candidates = [...dispatchData.hot_pool, ...dispatchData.evergreen_pool].filter(t => !existingIds.has(t.topic_id));

    const nodes = candidates.length ? candidates.map(hs => {
      const card = el('div', undefined, 'ob-note-item');
      card.style.cursor = 'pointer';
      card.addEventListener('click', async () => {
        try {
          await api('/desk/dispatch/items', 'POST', {
            day: dispatchDay,
            publishing_account_id: acc.id,
            topic_id: hs.topic_id,
          });
          closeDrawer();
          await loadDispatch(`已为「${acc.name}」加入选题`);
        } catch (err) {
          setStatus('ob-disp-status', err.message, true);
        }
      });
      const top = el('div', undefined, 'ob-note-head');
      top.append(el('span', hs.freshness, `ob-pick-src ${hs.pool}`), el('span', '+ 加入排期', 'ob-strong'));
      top.lastChild.style.fontSize = '12px';
      card.append(top, el('div', hs.title, 'ob-note-title'), el('div', hs.summary, 'ob-muted'));
      card.lastChild.style.fontSize = '12px';
      return card;
    }) : [el('div', '当前所有候选话题均已在该账号排期中', 'ob-snap-box')];

    openDrawer(`给「${acc.name}」补充选题`, acc.positioning, null, nodes);
  }

  function openEvergreenDrawer() {
    if (!dispatchData) return;
    const evers = dispatchData.evergreen_pool;
    const nodes = evers.length ? evers.map(hs => {
      const card = el('div', undefined, 'ob-note-item');
      const top = el('div', undefined, 'ob-note-head');
      top.append(el('span', hs.freshness, 'ob-pick-src evergreen'));
      if (dispatchData.can_manage_pool && dispatchDay === 'today') {
        const promote = el('button', '提为实时热点', 'ob-mini-btn');
        promote.type = 'button';
        promote.addEventListener('click', async () => {
          await changeTopicPool(hs.topic_id, 'hot');
          openEvergreenDrawer();
        });
        top.append(promote);
      }
      card.append(top, el('div', hs.title, 'ob-note-title'), el('div', hs.summary, 'ob-muted'));
      card.lastChild.style.fontSize = '12px';
      return card;
    }) : [el('div', '当前暂无常青补位话题', 'ob-snap-box')];

    openDrawer(`常青补位池 (${evers.length})`, '实时未命中时自动从这里给账号补位', null, nodes);
  }

  function openAgentPushDrawer(acc) {
    const phone = el('div', undefined, 'ob-phone');
    phone.append(el('div', undefined, 'ob-phone-bar'));
    const intro = el('div');
    intro.style.marginBottom = '12px';
    intro.append(
      el('div', `今日为你匹配 ${acc.picks.length} 个选题`, 'ob-strong'),
      el('div', '建议晚 20:00—21:00 热度高峰发布', 'ob-note-meta'),
    );
    phone.append(intro);

    if (!acc.picks.length) {
      phone.append(el('div', '今日暂无匹配选题', 'ob-snap-box'));
    } else {
      acc.picks.forEach((item, idx) => {
        const ang = item.angles[item.selected_idx] || item.angles[0] || { title: item.topic_title, desc: '' };
        const box = el('div', undefined, 'ob-phone-item');
        const top = el('div', undefined, 'ob-note-head');
        top.append(
          el('span', `#${idx + 1} · ${item.pool === 'hot' ? '实时热点' : '常青补位'}`, `ob-pick-src ${item.pool}`),
          el('span', `#${item.short_title}`, 'ob-note-meta'),
        );
        const title = el('div', ang.title, 'ob-note-title');
        const desc = el('div', ang.desc || '', 'ob-muted');
        desc.style.fontSize = '11.5px';
        desc.style.margin = '4px 0 9px';
        box.append(top, title, desc);

        if (acc.can_write) {
          const btn = el('button', item.state === 'drafted' ? '去查看已生成草稿 →' : '一键认领并生成初稿', 'ob-btn ob-btn-primary');
          btn.type = 'button';
          btn.style.width = '100%';
          btn.addEventListener('click', () => {
            if (item.state === 'drafted') void jumpToCreatorDesk(item.track, item.choice_id);
            else void handoffToDraft(item);
          });
          box.append(btn);
        }
        phone.append(box);
      });
    }

    openDrawer(`${acc.name} · 单号推送视图`, '与总控排期实时同步', null, [phone]);
  }

  // ==================== EVENT BINDINGS & LIFECYCLE ====================
  function bindEvents() {
    $('ob-range-seg')?.addEventListener('click', evt => {
      const btn = evt.target.closest('button[data-days]');
      if (!btn) return;
      const d = Number(btn.dataset.days);
      if (d === acctDays) return;
      acctDays = d;
      for (const b of $('ob-range-seg').querySelectorAll('button')) {
        b.setAttribute('aria-pressed', String(Number(b.dataset.days) === d));
      }
      void loadAccounts();
    });

    $('ob-shared-scale')?.addEventListener('change', renderAccountsBoard);
    $('ob-acct-sort')?.addEventListener('change', renderAccountsBoard);
    $('ob-acct-refresh')?.addEventListener('click', () => { void loadAccounts(); });

    $('ob-day-seg')?.addEventListener('click', evt => {
      const btn = evt.target.closest('button[data-day]');
      if (!btn || btn.dataset.day === dispatchDay) return;
      dispatchDay = btn.dataset.day;
      filterHotspotId = null;
      for (const b of $('ob-day-seg').querySelectorAll('button')) {
        b.setAttribute('aria-pressed', String(b.dataset.day === dispatchDay));
      }
      void loadDispatch();
    });

    $('ob-sched-seg')?.addEventListener('click', evt => {
      const btn = evt.target.closest('button[data-sf]');
      if (!btn || btn.dataset.sf === schedFilter) return;
      schedFilter = btn.dataset.sf;
      for (const b of $('ob-sched-seg').querySelectorAll('button')) {
        b.setAttribute('aria-pressed', String(b.dataset.sf === schedFilter));
      }
      renderDispatchBoard();
    });

    $('ob-show-extra')?.addEventListener('change', evt => {
      showExtraTracks = Boolean(evt.target.checked);
      filterHotspotId = null;
      void loadDispatch();
    });
    $('ob-clear-hs-btn')?.addEventListener('click', () => {
      filterHotspotId = null;
      renderDispatchBoard();
    });
    $('ob-ever-btn')?.addEventListener('click', openEvergreenDrawer);
    $('ob-ai-refresh-btn')?.addEventListener('click', () => { void refreshDispatches(); });
    $('ob-disp-refresh')?.addEventListener('click', () => { void loadDispatch(); });

    $('ob-backdrop')?.addEventListener('click', closeDrawer);
    $('ob-drawer-close')?.addEventListener('click', closeDrawer);
    document.addEventListener('keydown', evt => {
      if (evt.key === 'Escape' && $('ob-drawer')?.classList.contains('open')) closeDrawer();
    });
  }

  function syncView(signedIn) {
    const viewingAccounts = Boolean(signedIn && location.hash === '#accounts-overview');
    const viewingDispatch = Boolean(signedIn && location.hash === '#hotspot-dispatch');

    $('accounts-overview').hidden = !viewingAccounts;
    $('hotspot-dispatch').hidden = !viewingDispatch;
    $('accounts-overview-link').setAttribute('aria-current', viewingAccounts ? 'page' : 'false');
    $('hotspot-dispatch-link').setAttribute('aria-current', viewingDispatch ? 'page' : 'false');

    const nextView = viewingAccounts ? 'accounts' : viewingDispatch ? 'dispatch' : null;
    if (nextView !== activeView) {
      activeView = nextView;
      closeDrawer();
      hideTooltip();
      if (viewingAccounts) {
        window.scrollTo(0, 0);
        void loadAccounts();
      } else if (viewingDispatch) {
        window.scrollTo(0, 0);
        void loadDispatch();
      }
    }
    return nextView;
  }

  function reset() {
    acctRequest++;
    dispatchRequest++;
    drawerRequest++;
    acctData = null;
    dispatchData = null;
    drawerNotesData = null;
    activeView = null;
    showExtraTracks = false;
    if ($('ob-show-extra')) $('ob-show-extra').checked = false;
    filterHotspotId = null;
    closeDrawer();
    hideTooltip();
    $('ob-acct-macro')?.replaceChildren();
    $('ob-acct-tbody')?.replaceChildren();
    $('ob-hs-strip')?.replaceChildren();
    $('ob-sched-rows')?.replaceChildren();
    setStatus('ob-acct-status', '');
    setStatus('ob-disp-status', '');
  }

  bindEvents();
  return { syncView, reset };
})();
