'use strict';

const enterpriseHub = (() => {
  const SVG_NS = 'http://www.w3.org/2000/svg';

  const PLATFORM_LABELS = {
    douyin: '抖音',
    xiaohongshu: '小红书',
    wechat_channels: '微信视频号',
    kuaishou: '快手',
  };

  const SPARK_METRIC_DEFS = {
    '抖音': [
      { key: 'm1', label: '播放量 (选填)', ph: '如 150w' },
      { key: 'm2', label: '点赞量', ph: '如 4.5w' },
      { key: 'm3', label: '完播/5s率 (估算选填)', ph: '外部号可留空' },
      { key: 'm4', label: '评论 + 转发', ph: '如 8,200' },
    ],
    '小红书': [
      { key: 'm1', label: '阅读/观看 (选填)', ph: '如 8.5w' },
      { key: 'm2', label: '点赞 + 收藏 (CES)', ph: '如 1.6w' },
      { key: 'm3', label: '封面CTR (自有号/估算)', ph: '外部号可留空' },
      { key: 'm4', label: '评论 + 分享', ph: '如 960' },
    ],
    '微信视频号': [
      { key: 'm1', label: '播放/阅读 (选填)', ph: '如 60w' },
      { key: 'm2', label: '好友/社群转发', ph: '如 2.4w' },
      { key: 'm3', label: '推荐 (红心) 数', ph: '如 1.8w' },
      { key: 'm4', label: '评论数', ph: '如 1,400' },
    ],
    '快手': [
      { key: 'm1', label: '播放量 (选填)', ph: '如 110w' },
      { key: 'm2', label: '点赞量', ph: '如 3.6w' },
      { key: 'm3', label: '封面CTR/完播 (选填)', ph: '外部号可留空' },
      { key: 'm4', label: '评论 + 收藏', ph: '如 3,100' },
    ],
  };

  let activeSection = null; // 'matrix' | 'sparks' | 'insights' | null

  // M1 Matrix state
  const mState = {
    reqId: 0,
    data: null,
    timeRange: '30d',
    startDate: '',
    endDate: '',
    org: 'all',
    simulateOrgMode: false,
    platform: 'all',
    contentType: 'all',
    accountId: null,
    activeTab: 'platform',
    acctSearch: '',
    acctStatusFilter: 'all',
    acctSortCol: 'views',
    acctSortAsc: false,
    contentSearch: '',
    contentSort: 'views',
    acctPickerOpen: false,
    acctPickerQuery: '',
    calOpen: false,
    mcnReqId: 0,
    mcnPageData: null,
    mcnLoading: false,
    mcnError: '',
    mcnCoverageFilter: 'all',
    mcnSearch: '',
    mcnSortBy: 'views',
    mcnSortDir: 'desc',
    mcnLimit: 50,
    mcnOffset: 0,
    mcnOrgOverride: null,
    mcnSubView: 'authors', // 'authors' | 'videos'
    mcnVidReqId: 0,
    mcnVidPageData: null,
    mcnVidLoading: false,
    mcnVidError: '',
    mcnVidSearch: '',
    mcnVidAuthorId: '',
    mcnVidAuthorName: '',
    mcnVidSortBy: 'views',
    mcnVidSortDir: 'desc',
    mcnVidLimit: 50,
    mcnVidOffset: 0,
  };

  // M2 Spark Studio state
  const sState = {
    reqId: 0,
    data: null,
    kind: 'all',
    platform: 'all',
    status: 'all',
    query: '',
    activeSparkId: null,
  };

  // M3 Platform Insights state
  const iState = {
    reqId: 0,
    data: null,
    period: '30d',
    org: 'all',
  };

  /* -------------------- Safe DOM & Formatting Helpers -------------------- */

  function h(tag, attrs = null, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === 'className') node.className = String(v);
        else if (k === 'dataset') {
          for (const [dk, dv] of Object.entries(v)) {
            if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
          }
        } else if (k === 'style' && typeof v === 'object') {
          Object.assign(node.style, v);
        } else if (k.startsWith('on') && typeof v === 'function') {
          node.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (k in node && ['value', 'checked', 'disabled', 'hidden', 'selected', 'readOnly', 'placeholder', 'type', 'name', 'rows', 'maxLength'].includes(k)) {
          node[k] = v;
        } else {
          node.setAttribute(k, v === true ? '' : String(v));
        }
      }
    }
    for (const child of children.flat()) {
      if (child === undefined || child === null || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function svg(tag, attrs = {}, ...children) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v !== undefined && v !== null) node.setAttribute(k, String(v));
    }
    for (const c of children.flat()) {
      if (c) node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }

  function fmtNum(n) {
    if (n === null || n === undefined || n === '-') return '-';
    const val = Number(n);
    if (!Number.isFinite(val)) return String(n);
    const abs = Math.abs(val);
    if (abs >= 1e8) return `${(val / 1e8).toFixed(2)}亿`;
    if (abs >= 1e4) return `${(val / 1e4).toFixed(1)}w`;
    return Math.round(val).toLocaleString('zh-CN');
  }

  function followerChange(account) {
    if (account.platform === 'kuaishou' && account.follower_snapshot_delta == null)
      return account.total_posts ? '作品 ' + fmtSigned(account.followers_gained) : '暂无对比';
    if (account.platform === 'wechat_channels' && account.follower_snapshot_delta == null && !account.followers_gained)
      return '暂无对比';
    return fmtSigned(account.net_fans);
  }

  function fmtSigned(n) {
    if (n === null || n === undefined) return '-';
    const val = Number(n);
    if (!Number.isFinite(val)) return '-';
    return `${val >= 0 ? '+' : ''}${fmtNum(val)}`;
  }

  function fmtPct(v, digits = 1) {
    if (v === null || v === undefined || v === '-') return '-';
    const val = Number(v);
    if (!Number.isFinite(val)) return String(v);
    return `${val.toFixed(digits)}%`;
  }

  function safeHttpUrl(raw) {
    const text = String(raw || '').trim();
    if (!/^https?:\/\//i.test(text)) return null;
    try {
      const parsed = new URL(text);
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
      return parsed.href;
    } catch {
      return null;
    }
  }

  function stripSensitiveUrlParams(raw) {
    const valid = safeHttpUrl(raw);
    if (!valid) return '';
    try {
      const parsed = new URL(valid);
      parsed.searchParams.delete('xsec_token');
      parsed.searchParams.delete('xsec_source');
      parsed.hash = '';
      return parsed.href;
    } catch {
      return '';
    }
  }

  function tipBadge(text) {
    if (!text) return null;
    return h('span', {
      className: 'eh-tip-q',
      dataset: { tip: text },
      onmouseenter: evt => showTip(evt.currentTarget, text),
      onmouseleave: hideTip,
    }, '?');
  }

  function showTip(anchor, text) {
    const box = $('eh-tooltip');
    if (!box || !text) return;
    box.textContent = text;
    box.hidden = false;
    const rect = anchor.getBoundingClientRect();
    const bw = box.offsetWidth || 240;
    const bh = box.offsetHeight || 56;
    let left = rect.left + rect.width / 2 - bw / 2;
    left = Math.max(10, Math.min(window.innerWidth - bw - 10, left));
    let top = rect.top - bh - 8;
    if (top < 10) top = rect.bottom + 8;
    box.style.left = `${Math.round(left)}px`;
    box.style.top = `${Math.round(top)}px`;
  }

  function hideTip() {
    const box = $('eh-tooltip');
    if (box) box.hidden = true;
  }

  function statusBadgeClass(st) {
    if (st === '高增长') return 'eh-badge st-growth';
    if (st === '断更预警') return 'eh-badge st-alert';
    if (st === '流量下滑') return 'eh-badge st-drop';
    if (st === '待同步') return 'eh-badge st-pending';
    return 'eh-badge st-stable';
  }

  /* -------------------- Shared Drawer & Modal -------------------- */

  function openDrawer({ title, subtitle = '', bodyNodes = [], footNodes = [] }) {
    hideTip();
    $('eh-drawer-title').textContent = title;
    $('eh-drawer-sub').textContent = subtitle;
    $('eh-drawer-sub').hidden = !subtitle;
    $('eh-drawer-body').replaceChildren(...bodyNodes);
    const foot = $('eh-drawer-foot');
    foot.replaceChildren(...footNodes);
    foot.hidden = footNodes.length === 0;
    $('eh-backdrop').hidden = false;
    $('eh-drawer').hidden = false;
  }

  function closeDrawer() {
    if ($('eh-drawer')) $('eh-drawer').hidden = true;
    if ($('eh-backdrop')) $('eh-backdrop').hidden = true;
    sState.activeSparkId = null;
  }

  function openModal({ title, subtitle = '', bodyNodes = [], footNodes = [] }) {
    hideTip();
    $('eh-modal-title').textContent = title;
    $('eh-modal-sub').textContent = subtitle;
    $('eh-modal-sub').hidden = !subtitle;
    $('eh-modal-body').replaceChildren(...bodyNodes);
    const foot = $('eh-modal-foot');
    foot.replaceChildren(...footNodes);
    foot.hidden = footNodes.length === 0;
    $('eh-modal-wrap').hidden = false;
  }

  function closeModal() {
    if ($('eh-modal-wrap')) $('eh-modal-wrap').hidden = true;
  }

  /* -------------------- Native SVG Chart Builders -------------------- */

  function renderBarLineSvg({ labels, bars, lines, barColor = '#3b82f6', lineColor = '#f97316', height = 210 }) {
    if (!labels || !labels.length) {
      return h('div', { className: 'eh-empty' }, '当前筛选范围暂无趋势数据');
    }
    const W = 540;
    const H = height;
    const padL = 46;
    const padR = 44;
    const padT = 18;
    const padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const maxBar = Math.max(1, ...bars.map(v => Number(v) || 0));
    const maxLine = Math.max(1, ...lines.map(v => Number(v) || 0));
    const n = labels.length;
    const step = plotW / n;
    const barW = Math.max(6, Math.min(34, step * 0.44));

    const gGrid = svg('g');
    for (let i = 0; i <= 3; i++) {
      const y = padT + (plotH * i) / 3;
      gGrid.append(svg('line', { x1: padL, y1: y, x2: W - padR, y2: y, stroke: '#f1f5f9', 'stroke-width': 1 }));
      const bVal = Math.round(maxBar * (1 - i / 3));
      const lVal = Math.round(maxLine * (1 - i / 3));
      gGrid.append(svg('text', { x: padL - 6, y: y + 4, 'text-anchor': 'end', fill: '#94a3b8', 'font-size': 10 }, fmtNum(bVal)));
      gGrid.append(svg('text', { x: W - padR + 6, y: y + 4, 'text-anchor': 'start', fill: '#fb923c', 'font-size': 10 }, fmtNum(lVal)));
    }

    const gBars = svg('g');
    const pts = [];
    const labelStride = Math.max(1, Math.ceil(n / 8));

    for (let i = 0; i < n; i++) {
      const cx = padL + step * i + step / 2;
      const bv = Number(bars[i]) || 0;
      const bh = Math.max(bv > 0 ? 2 : 0, (bv / maxBar) * plotH);
      gBars.append(svg('rect', {
        x: cx - barW / 2,
        y: padT + plotH - bh,
        width: barW,
        height: bh,
        rx: 4,
        fill: barColor,
        opacity: '0.88',
      }));

      const lv = Number(lines[i]) || 0;
      const ly = padT + plotH - (lv / maxLine) * plotH;
      pts.push([cx, ly]);

      if (i % labelStride === 0 || i === n - 1) {
        gGrid.append(svg('text', {
          x: cx,
          y: H - 8,
          'text-anchor': 'middle',
          fill: '#64748b',
          'font-size': 10.5,
        }, labels[i]));
      }
    }

    const gLine = svg('g');
    if (pts.length > 1) {
      gLine.append(svg('polyline', {
        fill: 'none',
        stroke: lineColor,
        'stroke-width': 2.2,
        'stroke-linecap': 'round',
        'stroke-linejoin': 'round',
        points: pts.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' '),
      }));
    }
    if (pts.length <= 31) {
      for (const [px, py] of pts) {
        gLine.append(svg('circle', { cx: px, cy: py, r: 3, fill: '#ffffff', stroke: lineColor, 'stroke-width': 2 }));
      }
    }

    return svg('svg', { viewBox: `0 0 ${W} ${H}`, width: '100%', height: String(H), role: 'img' }, gGrid, gBars, gLine);
  }

  function renderStackedFormatSvg(platRows) {
    if (!platRows || !platRows.length) {
      return h('div', { className: 'eh-empty' }, '暂无作品载体数据');
    }
    const W = 540;
    const H = 210;
    const padL = 44;
    const padR = 20;
    const padT = 18;
    const padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const maxTot = Math.max(1, ...platRows.map(p => (p.video_posts || 0) + (p.image_posts || 0)));
    const n = platRows.length;
    const step = plotW / n;
    const barW = Math.min(42, step * 0.45);

    const g = svg('g');
    for (let i = 0; i <= 3; i++) {
      const y = padT + (plotH * i) / 3;
      g.append(svg('line', { x1: padL, y1: y, x2: W - padR, y2: y, stroke: '#f1f5f9', 'stroke-width': 1 }));
      const val = Math.round(maxTot * (1 - i / 3));
      g.append(svg('text', { x: padL - 6, y: y + 4, 'text-anchor': 'end', fill: '#94a3b8', 'font-size': 10 }, String(val)));
    }

    platRows.forEach((p, idx) => {
      const cx = padL + step * idx + step / 2;
      const vH = ((p.video_posts || 0) / maxTot) * plotH;
      const iH = ((p.image_posts || 0) / maxTot) * plotH;
      const yVideo = padT + plotH - vH;
      const yImg = yVideo - iH;
      if (vH > 0) {
        g.append(svg('rect', { x: cx - barW / 2, y: yVideo, width: barW, height: Math.max(2, vH), rx: 3, fill: '#4f46e5' }));
      }
      if (iH > 0) {
        g.append(svg('rect', { x: cx - barW / 2, y: yImg, width: barW, height: Math.max(2, iH), rx: 3, fill: '#ec4899' }));
      }
      g.append(svg('text', { x: cx, y: H - 8, 'text-anchor': 'middle', fill: '#64748b', 'font-size': 11 }, p.platform_label));
    });

    return svg('svg', { viewBox: `0 0 ${W} ${H}`, width: '100%', height: String(H), role: 'img' }, g);
  }

  /* ============================================================================
   * MODULE 1: 矩阵数据看板 (#matrix-dashboard)
   * ========================================================================== */

  const funnel = createMatrixFunnel({
    h, svg, api, state: mState, query: buildMatrixQueryParams, reload: loadMatrixDashboard,
    openSpark: openCreateWorkSparkModal,
    showWork: openContentDetailDrawer, exportReport: openExportReportModal,
  });

  function buildMatrixQueryParams(includeAccount = true) {
    const p = new URLSearchParams();
    p.set('time_range', mState.timeRange);
    if (mState.timeRange === 'custom') {
      if (mState.startDate) p.set('start_date', mState.startDate);
      if (mState.endDate) p.set('end_date', mState.endDate);
    }
    if (mState.org && mState.org !== 'all') p.set('org', mState.org);
    if (mState.platform && mState.platform !== 'all') p.set('platform', mState.platform);
    if (mState.contentType && mState.contentType !== 'all') p.set('content_type', mState.contentType);
    if (includeAccount && mState.accountId) p.set('account_id', String(mState.accountId));
    return p;
  }

  async function loadMatrixDashboard(feedback = '') {
    const req = ++mState.reqId;
    funnel.invalidate();
    const statusEl = $('eh-matrix-status');
    if (statusEl) {
      statusEl.className = 'eh-status';
      statusEl.textContent = '正在同步矩阵看板数据…';
    }
    try {
      const qs = buildMatrixQueryParams(true);
      const data = await api(`/desk/matrix-dashboard?${qs}`);
      if (req !== mState.reqId) return;
      mState.data = data;
      if (!data.scope.is_hq) {
        mState.org = data.scope.effective_org;
        mState.simulateOrgMode = false;
      }
      renderMatrixDashboard(feedback);
      if (mState.activeTab === 'wechat_mcn') {
        void loadActiveWechatMcnView();
      }
    } catch (err) {
      if (req !== mState.reqId) return;
      if (mState.accountId && /找不到|不在当前/.test(err.message)) {
        mState.accountId = null;
        void loadMatrixDashboard();
        return;
      }
      if (statusEl) {
        statusEl.className = 'eh-status error';
        statusEl.textContent = err.message;
      }
    }
  }

  function renderMatrixDashboard(feedback = '') {
    const root = $('eh-matrix-root');
    if (!root || !mState.data) return;
    const { scope, macro, by_platform, by_account, by_content, single_account, wechat_mcn_coverage } = mState.data;

    const statusEl = $('eh-matrix-status');
    if (statusEl) {
      statusEl.className = 'eh-status';
      statusEl.textContent = feedback || `统计范围：${scope.scope_title} · ${scope.period_label}（共 ${scope.days} 天）`;
    }

    // Update header scope pill & HQ simulation controls
    const pillSlot = $('eh-matrix-scope-slot');
    if (pillSlot) {
      const nodes = [
        h('span', { className: mState.simulateOrgMode || !scope.is_hq ? 'eh-sub-pill indigo' : 'eh-sub-pill' },
          scope.is_hq && !mState.simulateOrgMode ? '🏢 总部全国大盘视角' : `📍 机构视角 · ${scope.effective_org === 'all' ? '全国' : scope.effective_org}`),
      ];
      if (scope.is_hq) {
        if (!mState.simulateOrgMode) {
          nodes.push(h('button', {
            type: 'button',
            className: 'eh-btn sm emerald',
            onclick: () => openWechatMcnImportModal(),
          }, '📡 同步视频号MCN名录'));
        }
        nodes.push(h('button', {
          type: 'button',
          className: 'eh-btn sm',
          onclick: () => {
            mState.simulateOrgMode = !mState.simulateOrgMode;
            if (mState.simulateOrgMode && mState.org === 'all') {
              const firstNonHq = (scope.organizations || []).find(o => o !== '总部' && (scope.org_account_counts?.[o] || 0) > 0) || '上海';
              mState.org = firstNonHq;
            } else if (!mState.simulateOrgMode) {
              mState.org = 'all';
            }
            mState.accountId = null;
            mState.mcnOffset = 0;
            mState.mcnOrgOverride = null;
            void loadMatrixDashboard();
          },
        }, mState.simulateOrgMode ? '切换回总部全盘' : '体验分省机构视角'));
      }
      pillSlot.replaceChildren(...nodes);
    }

    const filterCard = renderMatrixFilterBar(scope, by_account);

    if (single_account) {
      root.replaceChildren(filterCard, renderSingleAccountDiagnosis(single_account, scope));
      return;
    }

    if (mState.activeTab === 'funnel') {
      root.replaceChildren(filterCard, renderMatrixMainTabs(by_platform, by_account, by_content, scope, wechat_mcn_coverage));
      return;
    }
    const kpiSection = renderMatrixMacroKpis(scope, macro, by_account);
    const mcnBanner = (mState.platform === 'all' || mState.platform === 'wechat_channels')
      ? renderWechatMcnCoverageBanner(scope, wechat_mcn_coverage)
      : null;
    const tabsCard = renderMatrixMainTabs(by_platform, by_account, by_content, scope, wechat_mcn_coverage);
    root.replaceChildren(filterCard, kpiSection, ...(mcnBanner ? [mcnBanner] : []), tabsCard);
  }

  function renderMatrixFilterBar(scope, accounts) {
    const ranges = [
      ['1d', '昨日(1天)'],
      ['7d', '近 7 天'],
      ['30d', '近 30 天'],
      ['90d', '近 90 天'],
      ['last_week', '上周'], ['last_month', '上月'],
    ];

    const timeSeg = h('div', { className: 'eh-seg', role: 'group', 'aria-label': '统计时段' },
      ...ranges.map(([val, label]) => h('button', {
        type: 'button',
        'aria-pressed': String(mState.timeRange === val),
        onclick: () => {
          if (mState.timeRange === val) return;
          mState.timeRange = val;
          mState.calOpen = false;
          void loadMatrixDashboard();
        },
      }, label)),
    );

    // Custom date popover
    const customWrap = h('div', { className: 'eh-pop-wrap' });
    const customBtn = h('button', {
      type: 'button',
      className: `eh-btn sm${mState.timeRange === 'custom' ? ' primary' : ''}`,
      onclick: evt => {
        evt.stopPropagation();
        mState.calOpen = !mState.calOpen;
        mState.acctPickerOpen = false;
        renderMatrixDashboard();
      },
    }, mState.timeRange === 'custom' ? `📅 ${scope.start_day} ~ ${scope.end_day}` : '📅 自定义区间');
    customWrap.append(customBtn);

    if (mState.calOpen) {
      const sInput = h('input', { type: 'date', className: 'eh-input', value: mState.startDate || scope.start_day });
      const eInput = h('input', { type: 'date', className: 'eh-input', value: mState.endDate || scope.end_day });
      customWrap.append(h('div', { className: 'eh-popover', onclick: e => e.stopPropagation() },
        h('div', { style: { fontWeight: '700', fontSize: '12.5px', marginBottom: '8px' } }, '选择起止日期（最长 366 天）'),
        h('div', { className: 'eh-form-grid' },
          h('label', { className: 'eh-field' }, h('span', null, '开始日期'), sInput),
          h('label', { className: 'eh-field' }, h('span', null, '结束日期'), eInput),
        ),
        h('div', { style: { display: 'flex', justifyContent: 'flex-end', gap: '8px', marginTop: '10px' } },
          h('button', { type: 'button', className: 'eh-btn sm', onclick: () => { mState.calOpen = false; renderMatrixDashboard(); } }, '取消'),
          h('button', {
            type: 'button',
            className: 'eh-btn sm primary',
            onclick: () => {
              if (!sInput.value || !eInput.value) return;
              mState.startDate = sInput.value <= eInput.value ? sInput.value : eInput.value;
              mState.endDate = sInput.value <= eInput.value ? eInput.value : sInput.value;
              mState.timeRange = 'custom';
              mState.calOpen = false;
              void loadMatrixDashboard();
            },
          }, '应用区间'),
        ),
      ));
    }

    // Org control
    let orgControl;
    if (scope.is_hq && !mState.simulateOrgMode) {
      const orgCounts = scope.org_account_counts || {};
      const totalOrgAccs = Object.values(orgCounts).reduce((a, b) => a + b, 0);
      orgControl = h('select', {
        className: 'eh-select',
        'aria-label': '所属机构筛选',
        onchange: evt => {
          mState.org = evt.target.value;
          mState.accountId = null;
          mState.mcnOffset = 0;
          mState.mcnVidOffset = 0;
          mState.mcnVidAuthorId = '';
          mState.mcnVidAuthorName = '';
          mState.mcnOrgOverride = null;
          void loadMatrixDashboard();
        },
      },
        h('option', { value: 'all', selected: mState.org === 'all' }, `🏢 全部机构 (${totalOrgAccs}号)`),
        ...(scope.organizations || []).map(o => h('option', {
          value: o,
          selected: mState.org === o,
        }, `${o} (${orgCounts[o] || 0}号)`)),
      );
    } else if (scope.is_hq && mState.simulateOrgMode) {
      orgControl = h('select', {
        className: 'eh-select',
        'aria-label': '模拟分省机构',
        onchange: evt => {
          mState.org = evt.target.value;
          mState.accountId = null;
          mState.mcnOffset = 0;
          mState.mcnVidOffset = 0;
          mState.mcnVidAuthorId = '';
          mState.mcnVidAuthorName = '';
          mState.mcnOrgOverride = null;
          void loadMatrixDashboard();
        },
      }, ...(scope.organizations || []).filter(o => o !== '总部').map(o => h('option', {
        value: o,
        selected: mState.org === o,
      }, `🔒 模拟机构：${o}`)));
    } else {
      orgControl = h('span', { className: 'eh-sub-pill indigo' }, `🔒 所属机构：${scope.actor_org}`);
    }

    // Platform control
    const platSelect = h('select', {
      className: 'eh-select',
      'aria-label': '平台筛选',
      onchange: evt => {
        mState.platform = evt.target.value;
        mState.accountId = null;
        void loadMatrixDashboard();
      },
    },
      h('option', { value: 'all', selected: mState.platform === 'all' }, '🌐 全部平台 (4)'),
      ...Object.entries(PLATFORM_LABELS).map(([code, label]) => h('option', {
        value: code,
        selected: mState.platform === code,
      }, label)),
    );

    // Searchable Account Picker (supports 5,000+ accounts smoothly)
    const selectedAcc = mState.accountId ? accounts.find(a => a.id === mState.accountId) : null;
    const acctWrap = h('div', { className: 'eh-pop-wrap' });
    acctWrap.append(h('button', {
      type: 'button',
      className: `eh-btn sm${selectedAcc ? ' indigo' : ''}`,
      onclick: evt => {
        evt.stopPropagation();
        mState.acctPickerOpen = !mState.acctPickerOpen;
        mState.calOpen = false;
        renderMatrixDashboard();
      },
    }, selectedAcc ? `👤 ${selectedAcc.name} (${selectedAcc.platform_label})` : `🔍 检索单账号诊断 (${accounts.length}) ▾`));

    if (mState.acctPickerOpen) {
      const qLower = mState.acctPickerQuery.trim().toLowerCase();
      const matched = accounts.filter(a => !qLower || `${a.name} ${a.org} ${a.platform_label} ${a.owner_name}`.toLowerCase().includes(qLower)).slice(0, 80);
      const listContainer = h('div', { className: 'eh-acct-list' });

      const rebuildList = queryStr => {
        mState.acctPickerQuery = queryStr;
        const ql = queryStr.trim().toLowerCase();
        const filtered = accounts.filter(a => !ql || `${a.name} ${a.org} ${a.platform_label} ${a.owner_name}`.toLowerCase().includes(ql)).slice(0, 80);
        listContainer.replaceChildren(
          h('button', {
            type: 'button',
            className: `eh-acct-opt${!mState.accountId ? ' selected' : ''}`,
            onclick: () => {
              mState.accountId = null;
              mState.acctPickerOpen = false;
              void loadMatrixDashboard();
            },
          }, h('span', { style: { fontWeight: '700' } }, '📊 查看当前范围全部矩阵汇总'), h('span', null, `${accounts.length}号`)),
          ...filtered.map(a => h('button', {
            type: 'button',
            className: `eh-acct-opt${mState.accountId === a.id ? ' selected' : ''}`,
            onclick: () => {
              mState.accountId = a.id;
              mState.acctPickerOpen = false;
              void loadMatrixDashboard();
            },
          },
            h('span', null, `${a.name}`),
            h('span', { style: { fontSize: '11px', color: '#64748b' } }, `${a.org} · ${a.platform_label}`),
          )),
        );
      };
      rebuildList(mState.acctPickerQuery);

      const searchIn = h('input', {
        type: 'search',
        className: 'eh-input',
        style: { width: '100%' },
        placeholder: '输入账号名 / 机构 / 负责人检索…',
        value: mState.acctPickerQuery,
        oninput: evt => rebuildList(evt.target.value),
      });

      acctWrap.append(h('div', { className: 'eh-popover', style: { minWidth: '300px' }, onclick: e => e.stopPropagation() },
        searchIn,
        matched.length === 0 && qLower ? null : listContainer,
      ));
    }

    // Content-type segmented control
    const typeSeg = h('div', { className: 'eh-seg', role: 'group', 'aria-label': '内容载体' },
      ...[['all', '全部载体'], ['video', '🎬 视频'], ['image_text', '🖼️ 图文']].map(([val, label]) => h('button', {
        type: 'button',
        'aria-pressed': String(mState.contentType === val),
        onclick: () => {
          if (mState.contentType === val) return;
          mState.contentType = val;
          void loadMatrixDashboard();
        },
      }, label)),
    );

    const hasFilters = mState.platform !== 'all' || mState.contentType !== 'all' || mState.accountId || (scope.is_hq && !mState.simulateOrgMode && mState.org !== 'all');
    const resetBtn = hasFilters ? h('button', {
      type: 'button',
      className: 'eh-btn sm',
      onclick: () => {
        if (scope.is_hq && !mState.simulateOrgMode) mState.org = 'all';
        mState.platform = 'all';
        mState.contentType = 'all';
        mState.accountId = null;
        void loadMatrixDashboard();
      },
    }, '重置筛选 ×') : null;

    return h('div', { className: 'eh-filter-card' },
      h('div', { className: 'eh-filter-row' },
        h('div', { className: 'eh-filter-group' }, h('span', { className: 'eh-label' }, '统计周期'), timeSeg, customWrap),
        h('div', { className: 'eh-filter-group' }, h('span', { className: 'eh-label' }, '载体筛选'), typeSeg, resetBtn),
      ),
      h('div', { className: 'eh-filter-row' },
        h('div', { className: 'eh-filter-group' }, h('span', { className: 'eh-label' }, '维度下钻'), orgControl, platSelect, acctWrap),
      ),
    );
  }

  function renderMatrixMacroKpis(scope, macro, accounts) {
    const worksOnly = accounts.length > 0 && accounts.every(a =>
      a.platform === 'kuaishou' && a.follower_snapshot_delta == null);
    const noChannelComparison = accounts.length > 0 && accounts.every(a =>
      a.platform === 'wechat_channels' && a.follower_snapshot_delta == null && !a.followers_gained);
    const cards = [
      {
        title: '矩阵接入账号',
        val: `${macro.total_accounts}`,
        sub: `活跃 ${macro.active_accounts} · 预警 ${macro.alert_accounts} · 待同步 ${macro.stale_accounts}`,
        tip: '当前筛选机构与平台下的在用矩阵账号总数。超过 5 天未发作品标记为断更预警；超过 24 小时未同步提醒更新。',
        cls: '',
      },
      {
        title: '周期发布内容',
        val: fmtNum(macro.total_posts),
        sub: `🎬 视频 ${fmtNum(macro.video_posts)} · 🖼️ 图文 ${fmtNum(macro.image_posts)}`,
        tip: '统计周期内公开发布并已同步入库的视频与图文作品总数（本人专属私密笔记不对他人汇总）。',
        cls: '',
      },
      {
        title: '跨平台总流量',
        val: fmtNum(macro.views),
        sub: macro.impressions > 0 ? `已采集封面曝光 ${fmtNum(macro.impressions)}` : '抖音/快手/视频号播放 + 小红书观看',
        tip: '客观汇总各平台作品主流量（播放量 + 观看/阅读量）。因各平台起播计次标准不同，分平台明细请看下方 By 平台对标。',
        cls: 'accent-blue',
      },
      {
        title: '跨平台总互动',
        val: fmtNum(macro.interactions),
        sub: `综合互动率 ${macro.interaction_rate_pct !== null ? fmtPct(macro.interaction_rate_pct, 2) : '-'}`,
        tip: '周期内点赞 + 评论 + 收藏 + 转发 + 视频号推荐(红心)总和。',
        cls: 'accent-indigo',
      },
      {
        title: worksOnly ? '作品涨粉' : '周期净增粉丝',
        val: noChannelComparison ? '暂无对比' : fmtSigned(macro.net_fans),
        sub: worksOnly ? '尚无两天的粉丝总数可供对比' : macro.ctr_pct !== null ? `有曝光样本加权 CTR ${fmtPct(macro.ctr_pct, 1)}` : '优先采用粉丝快照差值，无快照汇总单篇涨粉',
        tip: '优先计算各账号在统计周期首尾登记的粉丝快照净增量；未登记快照的账号按已同步作品直接涨粉数汇总。',
        cls: 'accent-emerald',
      },
    ];

    return h('section', null,
      h('div', { className: 'eh-sec-head', style: { marginBottom: '10px' } },
        h('h2', { className: 'eh-sec-title' }, scope.scope_title),
      ),
      h('div', { className: 'eh-kpi-grid' },
        ...cards.map(c => h('div', { className: `eh-kpi-card ${c.cls}` },
          h('div', { className: 'eh-kpi-top' }, h('span', null, c.title), tipBadge(c.tip)),
          h('div', { className: 'eh-kpi-val eh-num' }, c.val),
          h('div', { className: 'eh-kpi-sub' }, c.sub),
        )),
      ),
    );
  }

  function renderWechatMcnCoverageBanner(scope, mcnCov) {
    if (!mcnCov || !mcnCov.has_mcn_data) {
      if (!scope.is_hq || mState.simulateOrgMode) return null;
      return h('div', { className: 'eh-mcn-banner' },
        h('div', { className: 'eh-mcn-head' },
          h('div', null,
            h('strong', { style: { fontSize: '14px', color: '#065f46' } }, '📡 视频号 MCN 机构大盘覆盖度尚未导入'),
            h('div', { style: { fontSize: '12px', color: '#475569', marginTop: '3px' } },
              '导入视频号机构管理平台「作者数据」官方导出表后，看板将自动对比计算全盘与各分支机构的平台服务覆盖率，并标记未覆盖潜力号。'),
          ),
          h('button', {
            type: 'button',
            className: 'eh-btn sm primary',
            onclick: () => openWechatMcnImportModal(),
          }, '📥 上传 MCN 作者表 (.csv)'),
        ),
      );
    }

    const rate = mcnCov.coverage_rate_pct ?? 0;
    const period = mcnCov.period;
    const vidSum = mcnCov.video_summary || {};
    const periodBadgeText = period
      ? `MCN 统计快照：${period.start_date} ~ ${period.end_date}（${period.label}）`
      : (mcnCov.coop_synced ? 'MCN 合作作者签约名册快照' : 'MCN 机构名册快照');
    const scopeLabel = scope.effective_org === 'all' ? '全国 MCN 在册视频号' : `${scope.effective_org}机构 MCN 在册视频号`;

    return h('section', { className: 'eh-mcn-banner', 'aria-label': '视频号 MCN 平台服务覆盖度' },
      h('div', { className: 'eh-mcn-head' },
        h('div', { style: { display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' } },
          h('strong', { style: { fontSize: '14.5px', color: '#0f172a' } }, `📡 微信视频号 · 平台服务覆盖进度（${scopeLabel}）`),
          h('span', { className: 'eh-sub-pill' }, periodBadgeText),
          mcnCov.authorized_content_count > 0
            ? h('span', { className: 'eh-sub-pill', title: '在合作管理后台已向机构授权内容管理（代发表）的作者数' },
              `代发表已授权 ${fmtNum(mcnCov.authorized_content_count)} 人`)
            : null,
          mcnCov.verified_count > 0
            ? h('span', { className: 'eh-sub-pill', title: '已识别为个人黄V或企业蓝V官方认证的合作作者数' },
              `官方认证 ${fmtNum(mcnCov.verified_count)} 人`)
            : null,
          mcnCov.outside_mcn_accounts_count > 0
            ? h('span', { className: 'eh-sub-pill indigo', title: '平台已登记在用但不在本次 MCN 机构名册内的自建视频号，不计入 MCN 覆盖率分子' },
              `平台另登记非MCN在册号 ${mcnCov.outside_mcn_accounts_count} 个`)
            : null,
        ),
        h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap' } },
          h('button', {
            type: 'button',
            className: 'eh-btn sm',
            onclick: () => {
              mState.activeTab = 'wechat_mcn';
              mState.mcnSubView = 'authors';
              mState.mcnCoverageFilter = 'uncovered_active';
              mState.mcnOffset = 0;
              renderMatrixDashboard();
              void loadWechatMcnAuthors();
            },
          }, `🔥 未覆盖活跃号 (${fmtNum(mcnCov.uncovered_active_count)})`),
          vidSum.has_video_data
            ? h('button', {
              type: 'button',
              className: 'eh-btn sm',
              onclick: () => {
                mState.activeTab = 'wechat_mcn';
                mState.mcnSubView = 'videos';
                mState.mcnVidOffset = 0;
                renderMatrixDashboard();
                void loadWechatMcnVideos();
              },
            }, `🎬 单篇视频明细 (${fmtNum(vidSum.video_count)})`)
            : null,
          h('button', {
            type: 'button',
            className: 'eh-btn sm indigo',
            onclick: () => {
              mState.activeTab = 'wechat_mcn';
              mState.mcnSubView = 'authors';
              mState.mcnCoverageFilter = 'all';
              mState.mcnOffset = 0;
              renderMatrixDashboard();
              void loadWechatMcnAuthors();
            },
          }, '查看覆盖名录 ↗'),
        ),
      ),
      h('div', { className: 'eh-mcn-bar-track', role: 'progressbar', 'aria-valuenow': String(rate), 'aria-valuemin': '0', 'aria-valuemax': '100' },
        h('div', { className: 'eh-mcn-bar-fill', style: { width: `${Math.min(100, Math.max(rate > 0 ? 1.5 : 0, rate))}%` } }),
      ),
      h('div', { className: 'eh-mcn-stats' },
        h('span', null, 'MCN 在册总底数 ', h('strong', { className: 'eh-num', style: { fontSize: '15px' } }, fmtNum(mcnCov.mcn_total)), ' 个'),
        h('span', { style: { color: '#059669' } }, '✅ 平台已覆盖服务 ', h('strong', { className: 'eh-num', style: { fontSize: '15px' } }, fmtNum(mcnCov.covered_count)), ` 个（覆盖率 ${fmtPct(mcnCov.coverage_rate_pct, 2)}）`),
        h('span', { style: { color: '#475569' } }, '⬜ 未覆盖 ', h('strong', { className: 'eh-num', style: { fontSize: '15px' } }, fmtNum(mcnCov.uncovered_count)), ' 个'),
        h('span', { style: { color: '#64748b', fontSize: '12px' } },
          `MCN 周期汇总播放 ${fmtNum(mcnCov.totals?.views || 0)} · 发表视频 ${fmtNum(mcnCov.totals?.published_videos || 0)} 条 · 总关注者 ${fmtNum(mcnCov.totals?.followers_count || 0)}`),
      ),
    );
  }

  function renderMatrixMainTabs(byPlatform, byAccount, byContent, scope, mcnCov = null) {
    const mcnTabLabel = mcnCov && mcnCov.has_mcn_data
      ? `📡 视频号 MCN 覆盖名录 (${mcnCov.covered_count}/${mcnCov.mcn_total})`
      : '📡 视频号 MCN 覆盖名录';
    const tabs = [
      ['platform', `🌐 By 平台 (${byPlatform.length})`],
      ['account', `👤 By 账号 (${byAccount.length})`],
      ['content', `🎬 By 内容 (${byContent.items.length})`],
      ['funnel', '数据漏斗'],
      ['wechat_mcn', mcnTabLabel],
    ];

    const header = h('div', { className: 'eh-tabs' },
      h('div', { className: 'eh-tab-list', role: 'tablist' },
        ...tabs.map(([id, label]) => h('button', {
          type: 'button',
          role: 'tab',
          className: `eh-tab-btn${mState.activeTab === id ? ' active' : ''}`,
          onclick: () => {
            funnel.invalidate();
            mState.activeTab = id;
            renderMatrixDashboard();
            if (id === 'wechat_mcn') {
              void loadActiveWechatMcnView();
            }
          },
        }, label)),
      ),
      h('span', { style: { fontSize: '12px', color: '#64748b' } },
        mState.activeTab === 'platform' ? '点击任意平台行可下钻该平台账号'
          : mState.activeTab === 'account' ? '点击列头可排序 · 点击账号进入单号深度诊断'
            : mState.activeTab === 'funnel' ? '按作品发布日期筛选 · 截至最近同步的累计数据'
            : mState.activeTab === 'wechat_mcn' ? '对照 MCN 在册全集标记已覆盖与未覆盖账号（不随上方单作品日历缩放）'
              : '点击任意作品或峰值卡可打开原生全维指标抽屉'),
    );

    let body;
    if (mState.activeTab === 'platform') body = renderByPlatformTab(byPlatform);
    else if (mState.activeTab === 'account') body = renderByAccountTab(byAccount, scope);
    else if (mState.activeTab === 'funnel') body = funnel.render();
    else if (mState.activeTab === 'wechat_mcn') body = renderWechatMcnCoverageTab(mcnCov, scope);
    else body = renderByContentTab(byContent);

    return h('div', { className: 'eh-card' }, header, h('div', { className: 'eh-card-pad' }, body));
  }

  function renderByPlatformTab(byPlatform) {
    const labels = byPlatform.map(p => p.platform_label);
    const views = byPlatform.map(p => p.views);
    const inters = byPlatform.map(p => p.interactions);

    return h('div', { style: { display: 'flex', flexDirection: 'column', gap: '14px' } },
      h('div', { className: 'eh-callout' },
        '💡 跨平台口径治理原则：抖音/快手重完播率，小红书重封面 CTR 与收藏(CES)，微信视频号重社交转发与推荐(红心)且无公域 CTR。不支持或未采集的专属指标统一标为 "-"，绝不强行跨平台平均。'),
      h('div', { className: 'eh-grid-2' },
        h('div', { className: 'eh-chart-box' },
          h('div', { className: 'eh-chart-head' },
            h('span', { className: 'eh-chart-title' }, '分平台总流量与互动量对比'),
            h('div', { className: 'eh-chart-legend' },
              h('span', null, h('i', { className: 'eh-dot', style: { background: '#3b82f6' } }), '流量(左轴)'),
              h('span', null, h('i', { className: 'eh-dot', style: { background: '#f97316' } }), '总互动(右轴)'),
            ),
          ),
          renderBarLineSvg({ labels, bars: views, lines: inters }),
        ),
        h('div', { className: 'eh-chart-box' },
          h('div', { className: 'eh-chart-head' },
            h('span', { className: 'eh-chart-title' }, '分平台发布内容载体结构'),
            h('div', { className: 'eh-chart-legend' },
              h('span', null, h('i', { className: 'eh-dot', style: { background: '#4f46e5' } }), '视频条数'),
              h('span', null, h('i', { className: 'eh-dot', style: { background: '#ec4899' } }), '图文篇数'),
            ),
          ),
          renderStackedFormatSvg(byPlatform),
        ),
      ),
      h('div', { className: 'eh-table-wrap' },
        h('table', { className: 'eh-table' },
          h('thead', null,
            h('tr', null,
              h('th', null, '平台'),
              h('th', { className: 'num' }, '接入账号'),
              h('th', { className: 'num' }, '发布(视频/图文)'),
              h('th', { className: 'num' }, '周期总流量'),
              h('th', { className: 'num' }, '总互动量'),
              h('th', { className: 'num' }, '平台内互动率'),
              h('th', { className: 'num' }, '视频完播均值'),
              h('th', { className: 'num' }, '加权封面 CTR'),
              h('th', { className: 'num', title: '按账号相加，同一人关注多个账号会分别计入' }, '当前粉丝合计'),
              h('th', { className: 'num' }, '周期净增粉'),
              h('th', null, '原生算法侧重说明'),
            ),
          ),
          h('tbody', null,
            ...byPlatform.map(p => h('tr', {
              className: 'clickable',
              onclick: () => {
                mState.platform = p.platform;
                mState.activeTab = 'account';
                void loadMatrixDashboard();
              },
            },
              h('td', null, h('span', { className: `eh-badge plat-${p.platform}` }, p.platform_label)),
              h('td', { className: 'num' },
                h('div', { style: { fontWeight: '700' } }, `${p.account_count}`),
                p.mcn_coverage && p.mcn_coverage.has_mcn_data
                  ? h('div', { style: { fontSize: '11px', color: '#059669', marginTop: '2px' } },
                    `MCN覆盖 ${p.mcn_coverage.covered_count}/${p.mcn_coverage.mcn_total} (${fmtPct(p.mcn_coverage.coverage_rate_pct, 1)})`)
                  : null,
              ),
              h('td', { className: 'num' }, `${p.total_posts} (${p.video_posts}视/${p.image_posts}图)`),
              h('td', { className: 'num', style: { fontWeight: '700' } }, fmtNum(p.views)),
              h('td', { className: 'num' }, fmtNum(p.interactions)),
              h('td', { className: 'num', style: { color: '#2563eb', fontWeight: '600' } }, fmtPct(p.interaction_rate_pct, 2)),
              h('td', { className: 'num' }, fmtPct(p.completion_rate_pct, 1)),
              h('td', { className: 'num' }, fmtPct(p.ctr_pct, 1)),
              h('td', { className: 'num' },
                h('strong', null, p.followers_count == null ? '—' : p.followers_count.toLocaleString('zh-CN')),
                h('div', { style: { fontSize: '11px', color: '#64748b' } }, `已记录 ${p.followers_known_accounts}/${p.account_count} 个账号`)),
              h('td', { className: 'num', style: { color: '#059669', fontWeight: '700' } },
                p.platform === 'kuaishou' && !p.followers_compared_accounts
                  ? (p.total_posts ? '作品 ' + fmtSigned(p.net_fans) : '暂无对比')
                  : p.platform === 'wechat_channels' && !p.followers_compared_accounts && !p.net_fans ? '暂无对比' : fmtSigned(p.net_fans)),
              h('td', { style: { fontSize: '11.5px', color: '#64748b' } }, p.note),
            )),
          ),
        ),
      ),
    );
  }

  let mcnSearchTimer = null;
  let mcnVidSearchTimer = null;

  function loadActiveWechatMcnView() {
    if (mState.mcnSubView === 'videos') {
      return loadWechatMcnVideos();
    }
    return loadWechatMcnAuthors();
  }

  function renderVerificationBadge(isVerified, verifType) {
    if (!isVerified) return null;
    if (verifType === 'enterprise') {
      return h('span', {
        style: {
          display: 'inline-block',
          marginLeft: '5px',
          padding: '0 6px',
          borderRadius: '999px',
          fontSize: '10.5px',
          fontWeight: '600',
          background: '#dbeafe',
          color: '#1d4ed8',
          verticalAlign: 'middle',
        },
        title: '企业/机构官方蓝V认证',
      }, '蓝V企业');
    }
    if (verifType === 'personal') {
      return h('span', {
        style: {
          display: 'inline-block',
          marginLeft: '5px',
          padding: '0 6px',
          borderRadius: '999px',
          fontSize: '10.5px',
          fontWeight: '600',
          background: '#fef3c7',
          color: '#b45309',
          verticalAlign: 'middle',
        },
        title: '个人官方黄V认证',
      }, '黄V个人');
    }
    return h('span', {
      style: {
        display: 'inline-block',
        marginLeft: '5px',
        padding: '0 6px',
        borderRadius: '999px',
        fontSize: '10.5px',
        fontWeight: '600',
        background: '#f1f5f9',
        color: '#334155',
        verticalAlign: 'middle',
      },
      title: '官方认证账号',
    }, '已认证');
  }

  async function loadWechatMcnAuthors() {
    const req = ++mState.mcnReqId;
    mState.mcnLoading = true;
    mState.mcnError = '';
    if (mState.activeTab === 'wechat_mcn' && mState.data) {
      renderMatrixDashboard();
    }
    try {
      const qs = new URLSearchParams({
        coverage: mState.mcnCoverageFilter,
        sort_by: mState.mcnSortBy,
        sort_dir: mState.mcnSortDir,
        limit: String(mState.mcnLimit),
        offset: String(mState.mcnOffset),
      });
      const effOrg = mState.mcnOrgOverride || (mState.org && mState.org !== 'all' ? mState.org : '');
      if (effOrg) qs.set('org', effOrg);
      if (mState.mcnSearch.trim()) qs.set('q', mState.mcnSearch.trim());
      const res = await api(`/desk/matrix-dashboard/wechat-mcn-authors?${qs}`);
      if (req !== mState.mcnReqId) return;
      mState.mcnPageData = res;
      mState.mcnLoading = false;
      if (mState.activeTab === 'wechat_mcn') renderMatrixDashboard();
    } catch (err) {
      if (req !== mState.mcnReqId) return;
      mState.mcnLoading = false;
      mState.mcnError = err.message || '加载视频号 MCN 作者名录失败';
      if (mState.activeTab === 'wechat_mcn') renderMatrixDashboard();
    }
  }

  async function loadWechatMcnVideos() {
    const req = ++mState.mcnVidReqId;
    mState.mcnVidLoading = true;
    mState.mcnVidError = '';
    if (mState.activeTab === 'wechat_mcn' && mState.data) {
      renderMatrixDashboard();
    }
    try {
      const qs = new URLSearchParams({
        sort_by: mState.mcnVidSortBy,
        sort_dir: mState.mcnVidSortDir,
        limit: String(mState.mcnVidLimit),
        offset: String(mState.mcnVidOffset),
      });
      const effOrg = mState.mcnOrgOverride || (mState.org && mState.org !== 'all' ? mState.org : '');
      if (effOrg) qs.set('org', effOrg);
      if (mState.mcnVidAuthorId) qs.set('author_id', mState.mcnVidAuthorId);
      if (mState.mcnVidSearch.trim()) qs.set('q', mState.mcnVidSearch.trim());
      const res = await api(`/desk/matrix-dashboard/wechat-mcn-videos?${qs}`);
      if (req !== mState.mcnVidReqId) return;
      mState.mcnVidPageData = res;
      mState.mcnVidLoading = false;
      if (mState.activeTab === 'wechat_mcn') renderMatrixDashboard();
    } catch (err) {
      if (req !== mState.mcnVidReqId) return;
      mState.mcnVidLoading = false;
      mState.mcnVidError = err.message || '加载视频号 MCN 单篇视频详情失败';
      if (mState.activeTab === 'wechat_mcn') renderMatrixDashboard();
    }
  }

  function renderWechatMcnCoverageTab(mcnCov, scope) {
    if (!mcnCov || !mcnCov.has_mcn_data) {
      return h('div', { className: 'eh-empty' },
        h('p', { style: { marginBottom: '12px' } }, '当前尚未同步视频号 MCN 机构数据表（合作作者名册 / 作者周期数据 / 单篇视频详情）。'),
        scope.is_hq && !mState.simulateOrgMode
          ? h('button', { type: 'button', className: 'eh-btn primary', onclick: () => openWechatMcnImportModal() }, '📥 上传视频号 MCN 表格 (.csv)')
          : h('p', { style: { fontSize: '12px', color: '#64748b' } }, '请等待总部管理员通过视频号MCN采集插件或看板导入最新数据。'),
      );
    }

    const vidSum = mcnCov.video_summary || {};
    const subViewBar = h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px' } },
      h('div', { className: 'eh-seg', role: 'group', 'aria-label': 'MCN 子视图切换' },
        h('button', {
          type: 'button',
          'aria-pressed': String(mState.mcnSubView === 'authors'),
          onclick: () => {
            if (mState.mcnSubView === 'authors') return;
            mState.mcnSubView = 'authors';
            renderMatrixDashboard();
            void loadWechatMcnAuthors();
          },
        }, `👥 签约与覆盖作者名录 (${fmtNum(mcnCov.mcn_total)})`),
        h('button', {
          type: 'button',
          'aria-pressed': String(mState.mcnSubView === 'videos'),
          onclick: () => {
            if (mState.mcnSubView === 'videos') return;
            mState.mcnSubView = 'videos';
            renderMatrixDashboard();
            void loadWechatMcnVideos();
          },
        }, `🎬 单篇视频详情明细 (${fmtNum(vidSum.video_count || 0)})`),
      ),
      scope.is_hq && !mState.simulateOrgMode
        ? h('button', { type: 'button', className: 'eh-btn sm primary', onclick: () => openWechatMcnImportModal() }, '📥 导入/更新 MCN 表格 (.csv)')
        : null,
    );

    // Org distribution chips for HQ
    let orgStrip = null;
    if (scope.is_hq && !mState.simulateOrgMode && (mcnCov.by_org || []).length > 1) {
      const curOrgKey = mState.mcnOrgOverride === '__unmapped__' ? '未标明机构' : (mState.org === 'all' ? 'all' : mState.org);
      orgStrip = h('div', { className: 'eh-mcn-org-grid' },
        h('button', {
          type: 'button',
          className: `eh-mcn-org-chip${curOrgKey === 'all' ? ' active' : ''}`,
          onclick: () => {
            mState.org = 'all';
            mState.mcnOrgOverride = null;
            mState.mcnOffset = 0;
            mState.mcnVidOffset = 0;
            void loadMatrixDashboard();
          },
        }, `全国 (${mcnCov.covered_count}/${mcnCov.mcn_total})`),
        ...(mcnCov.by_org || []).map(bo => h('button', {
          type: 'button',
          className: `eh-mcn-org-chip${curOrgKey === bo.org ? ' active' : ''}`,
          onclick: () => {
            if (bo.org === '未标明机构') {
              mState.org = 'all';
              mState.mcnOrgOverride = '__unmapped__';
              mState.mcnOffset = 0;
              mState.mcnVidOffset = 0;
              void loadActiveWechatMcnView();
            } else {
              mState.mcnOrgOverride = null;
              mState.org = bo.org;
              mState.mcnOffset = 0;
              mState.mcnVidOffset = 0;
              void loadMatrixDashboard();
            }
          },
        }, `${bo.org} `, h('span', { className: 'eh-num' }, `${bo.covered_count}/${bo.mcn_total}`))),
      );
    }

    if (mState.mcnSubView === 'videos') {
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: '12px' } },
        subViewBar,
        orgStrip,
        renderWechatMcnVideosSubView(vidSum),
      );
    }

    const filterButtons = [
      ['all', `全部在册 (${fmtNum(mcnCov.mcn_total)})`],
      ['covered', `✅ 已覆盖 (${fmtNum(mcnCov.covered_count)})`],
      ['uncovered', `⬜ 未覆盖 (${fmtNum(mcnCov.uncovered_count)})`],
      ['uncovered_active', `🔥 未覆盖活跃 (${fmtNum(mcnCov.uncovered_active_count)})`],
    ];
    if (mcnCov.coop_synced) {
      filterButtons.push(['content_authorized', `🔑 代发表已授权 (${fmtNum(mcnCov.authorized_content_count || 0)})`]);
      if ((mcnCov.verified_count || 0) > 0) {
        filterButtons.push(['verified', `🏅 官方认证 (${fmtNum(mcnCov.verified_count)})`]);
      }
      if ((mcnCov.expiring_30d_count || 0) > 0) {
        filterButtons.push(['expiring_30d', `⏳ 30天内到期 (${fmtNum(mcnCov.expiring_30d_count)})`]);
      }
    }

    const covSeg = h('div', { className: 'eh-seg', role: 'group', 'aria-label': '覆盖与签约筛选' },
      ...filterButtons.map(([val, label]) => h('button', {
        type: 'button',
        'aria-pressed': String(mState.mcnCoverageFilter === val),
        onclick: () => {
          if (mState.mcnCoverageFilter === val) return;
          mState.mcnCoverageFilter = val;
          mState.mcnOffset = 0;
          void loadWechatMcnAuthors();
        },
      }, label)),
    );

    const searchIn = h('input', {
      type: 'search',
      className: 'eh-input',
      style: { minWidth: '220px' },
      placeholder: '搜作者名称 / sph ID / 管理员 / 负责人…',
      value: mState.mcnSearch,
      oninput: evt => {
        mState.mcnSearch = evt.target.value;
        mState.mcnOffset = 0;
        if (mcnSearchTimer) clearTimeout(mcnSearchTimer);
        mcnSearchTimer = setTimeout(() => { void loadWechatMcnAuthors(); }, 260);
      },
    });

    const sortOptions = [
      ['views', '按周期播放量'],
      ['followers_count', '按关注者(总粉)'],
      ['published_videos', '按周期发表量'],
      ['followers_gained', '按新增关注'],
      ['interactions', '按周期总互动'],
      ['recommends', '按红心推荐'],
    ];
    if (mcnCov.coop_synced) {
      sortOptions.push(['coop_end_date', '按合作结束日期']);
    }

    const sortSel = h('select', {
      className: 'eh-select',
      'aria-label': '排序指标',
      onchange: evt => {
        mState.mcnSortBy = evt.target.value;
        mState.mcnSortDir = evt.target.value === 'coop_end_date' ? 'asc' : 'desc';
        mState.mcnOffset = 0;
        void loadWechatMcnAuthors();
      },
    },
      ...sortOptions.map(([v, l]) => h('option', { value: v, selected: mState.mcnSortBy === v }, l)),
    );

    const pageData = mState.mcnPageData;
    const items = pageData?.items || [];
    const total = pageData?.total ?? 0;
    const curPage = Math.floor(mState.mcnOffset / mState.mcnLimit) + 1;
    const totalPages = Math.max(1, Math.ceil(total / mState.mcnLimit));

    let tableNode;
    if (mState.mcnLoading && !pageData) {
      tableNode = h('div', { className: 'eh-empty' }, '正在加载视频号 MCN 作者名录…');
    } else if (mState.mcnError) {
      tableNode = h('div', { className: 'eh-callout', style: { color: '#b91c1c' } }, mState.mcnError);
    } else if (!items.length) {
      tableNode = h('div', { className: 'eh-empty' }, '当前筛选条件下没有匹配的 MCN 视频号作者');
    } else {
      tableNode = h('div', { className: 'eh-table-wrap' },
        h('table', { className: 'eh-table' },
          h('thead', null,
            h('tr', null,
              h('th', null, '视频号作者 / 唯一ID'),
              h('th', null, '平台覆盖状态'),
              h('th', null, '所属机构 / MCN管理员'),
              h('th', null, '合作有效期 / 管理授权'),
              h('th', { className: 'num' }, '关注者(总粉)'),
              h('th', { className: 'num' }, '新增关注'),
              h('th', { className: 'num' }, '周期发表量'),
              h('th', { className: 'num' }, '周期播放量'),
              h('th', { className: 'num' }, '推荐 / 点赞'),
              h('th', { className: 'num' }, '分享 / 评论'),
              h('th', null, '操作'),
            ),
          ),
          h('tbody', null,
            ...items.map(it => {
              const hasStat = it.has_stat_snapshot !== false;
              const coopNode = it.coop_start_date
                ? h('div', null,
                  h('div', { className: 'eh-num', style: { fontSize: '11.5px', color: '#334155' } },
                    `${it.coop_start_date} ~ ${it.coop_end_date || '-'}`),
                  h('div', { style: { display: 'flex', gap: '4px', flexWrap: 'wrap', marginTop: '3px' } },
                    h('span', {
                      style: {
                        fontSize: '10.5px',
                        padding: '1px 5px',
                        borderRadius: '4px',
                        background: it.content_mgmt_authorized ? '#dcfce7' : '#f1f5f9',
                        color: it.content_mgmt_authorized ? '#166534' : '#64748b',
                      },
                    }, it.content_mgmt_authorized ? '内容✓' : '内容未授'),
                    h('span', {
                      style: {
                        fontSize: '10.5px',
                        padding: '1px 5px',
                        borderRadius: '4px',
                        background: it.comment_mgmt_authorized ? '#dcfce7' : '#f1f5f9',
                        color: it.comment_mgmt_authorized ? '#166534' : '#64748b',
                      },
                    }, it.comment_mgmt_authorized ? '评论✓' : '评论未授'),
                  ),
                )
                : h('span', { style: { fontSize: '11.5px', color: '#94a3b8' } }, '待导合作表');

              return h('tr', null,
                h('td', null,
                  h('div', { style: { fontWeight: '700', color: '#0f172a' } },
                    it.author_name,
                    renderVerificationBadge(it.is_verified, it.verification_type),
                  ),
                  h('div', { className: 'eh-num', style: { fontSize: '11.5px', color: '#64748b' } }, it.author_id),
                ),
                h('td', null,
                  it.is_covered
                    ? h('div', null,
                      h('span', { className: 'eh-cov-pill covered' }, '✅ 平台已覆盖'),
                      h('div', { style: { fontSize: '11px', color: '#475569', marginTop: '3px' } },
                        `${it.publishing_account_name || it.author_name}${it.owner_name ? ` · ${it.owner_name}` : ''}`),
                    )
                    : h('div', null,
                      h('span', { className: 'eh-cov-pill uncovered' }, '⬜ 未覆盖'),
                      it.match_conflict
                        ? h('div', { style: { fontSize: '11px', color: '#d97706', marginTop: '3px' } }, it.match_conflict)
                        : null,
                    ),
                ),
                h('td', null,
                  h('div', { style: { fontWeight: '600' } },
                    it.effective_org,
                    it.org_mismatch
                      ? h('span', { style: { fontSize: '11px', color: '#d97706', marginLeft: '5px' }, title: `MCN管理员映射机构为「${it.mcn_mapped_org}」，平台账号登记机构为「${it.publishing_account_org}」` }, `(MCN:${it.mcn_mapped_org})`)
                      : null,
                  ),
                  h('div', { style: { fontSize: '11.5px', color: '#64748b' } }, it.manager_raw || '-'),
                ),
                h('td', null, coopNode),
                h('td', { className: 'num', style: { fontWeight: '600' } }, hasStat ? fmtNum(it.followers_count) : '-'),
                h('td', { className: 'num', style: { color: it.followers_gained > 0 ? '#059669' : '#64748b' } }, hasStat ? fmtSigned(it.followers_gained) : '-'),
                h('td', { className: 'num' }, hasStat ? fmtNum(it.published_videos) : '-'),
                h('td', { className: 'num', style: { fontWeight: '700', color: it.views > 0 ? '#0f172a' : '#94a3b8' } }, hasStat ? fmtNum(it.views) : '-'),
                h('td', { className: 'num' }, hasStat ? `${fmtNum(it.recommends)} / ${fmtNum(it.likes)}` : '-'),
                h('td', { className: 'num' }, hasStat ? `${fmtNum(it.shares)} / ${fmtNum(it.comments)}` : '-'),
                h('td', null,
                  h('div', { style: { display: 'flex', gap: '5px', flexWrap: 'wrap' } },
                    it.is_covered
                      ? h('button', {
                        type: 'button',
                        className: 'eh-btn sm',
                        onclick: () => {
                          mState.accountId = it.publishing_account_id;
                          void loadMatrixDashboard();
                        },
                      }, '账号诊断')
                      : h('button', {
                        type: 'button',
                        className: 'eh-btn sm emerald',
                        onclick: () => {
                          const prefill = {
                            platform: 'wechat_channels',
                            org: (scope.organizations || []).includes(it.effective_org) ? it.effective_org : scope.actor_org,
                            name: it.author_name,
                            platform_account: it.author_id,
                          };
                          if (hasStat) prefill.followers_count = it.followers_count;
                          openAddAccountModal(prefill);
                        },
                      }, '➕ 登记接入'),
                    vidSum.has_video_data
                      ? h('button', {
                        type: 'button',
                        className: 'eh-btn sm',
                        title: '查看该作者的单篇视频详情明细',
                        onclick: () => {
                          mState.mcnSubView = 'videos';
                          mState.mcnVidAuthorId = it.author_id;
                          mState.mcnVidAuthorName = it.author_name;
                          mState.mcnVidOffset = 0;
                          renderMatrixDashboard();
                          void loadWechatMcnVideos();
                        },
                      }, '看视频')
                      : null,
                  ),
                ),
              );
            }),
          ),
        ),
      );
    }

    const pager = total > mState.mcnLimit
      ? h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px', marginTop: '10px' } },
        h('span', { style: { fontSize: '12px', color: '#64748b' } },
          `共 ${fmtNum(total)} 位作者 · 当前第 ${curPage} / ${totalPages} 页（每页 ${mState.mcnLimit} 条）`),
        h('div', { style: { display: 'flex', gap: '8px' } },
          h('button', {
            type: 'button',
            className: 'eh-btn sm',
            disabled: mState.mcnOffset <= 0 || mState.mcnLoading,
            onclick: () => {
              mState.mcnOffset = Math.max(0, mState.mcnOffset - mState.mcnLimit);
              void loadWechatMcnAuthors();
            },
          }, '← 上一页'),
          h('button', {
            type: 'button',
            className: 'eh-btn sm',
            disabled: (mState.mcnOffset + mState.mcnLimit) >= total || mState.mcnLoading,
            onclick: () => {
              mState.mcnOffset += mState.mcnLimit;
              void loadWechatMcnAuthors();
            },
          }, '下一页 →'),
        ),
      )
      : h('div', { style: { fontSize: '12px', color: '#64748b', marginTop: '6px' } }, `共 ${fmtNum(total)} 位匹配作者`);

    return h('div', { style: { display: 'flex', flexDirection: 'column', gap: '12px' } },
      subViewBar,
      orgStrip,
      h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px' } },
        covSeg,
        h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' } },
          searchIn,
          sortSel,
        ),
      ),
      tableNode,
      pager,
    );
  }

  function renderWechatMcnVideosSubView(vidSum) {
    if (!vidSum || !vidSum.has_video_data) {
      return h('div', { className: 'eh-empty' },
        '尚未导入「单篇视频详情」导出表（视频号机构主播直播单篇视频数据.csv），可通过视频号MCN采集插件一键捕获双推或点击右上角导入。');
    }

    const vPeriod = vidSum.period;
    const summaryStrip = h('div', { className: 'eh-callout blue', style: { display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' } },
      h('span', null,
        `当前范围单篇视频共 `, h('strong', null, fmtNum(vidSum.video_count)), ` 条（涉及 `,
        h('strong', null, fmtNum(vidSum.distinct_authors)), ` 位发片作者） · 累计播放 `,
        h('strong', null, fmtNum(vidSum.views)), ` · 总分享 `,
        h('strong', null, fmtNum(vidSum.shares)), ` · 总点赞 `,
        h('strong', null, fmtNum(vidSum.likes))),
      vPeriod ? h('span', { style: { fontSize: '12px' } }, `统计周期：${vPeriod.start_date} ~ ${vPeriod.end_date}（${vPeriod.label}）`) : null,
    );

    const vidSearchIn = h('input', {
      type: 'search',
      className: 'eh-input',
      style: { minWidth: '240px' },
      placeholder: '搜视频描述 / #话题 / 作者昵称 / 视频ID…',
      value: mState.mcnVidSearch,
      oninput: evt => {
        mState.mcnVidSearch = evt.target.value;
        mState.mcnVidOffset = 0;
        if (mcnVidSearchTimer) clearTimeout(mcnVidSearchTimer);
        mcnVidSearchTimer = setTimeout(() => { void loadWechatMcnVideos(); }, 260);
      },
    });

    const vidSortSel = h('select', {
      className: 'eh-select',
      'aria-label': '单篇视频排序指标',
      onchange: evt => {
        mState.mcnVidSortBy = evt.target.value;
        mState.mcnVidOffset = 0;
        void loadWechatMcnVideos();
      },
    },
      ...[
        ['views', '按播放量排序'],
        ['shares', '按有效总分享排序'],
        ['likes', '按喜欢(点赞)排序'],
        ['recommends', '按红心推荐排序'],
        ['comments', '按评论量排序'],
        ['follows', '按带动关注量排序'],
        ['completion_rate_pct', '按完播率排序'],
        ['avg_play_duration_sec', '按平均播放时长排序'],
        ['publish_date', '按发布日期排序'],
      ].map(([v, l]) => h('option', { value: v, selected: mState.mcnVidSortBy === v }, l)),
    );

    const authorChip = mState.mcnVidAuthorId
      ? h('button', {
        type: 'button',
        className: 'eh-btn sm',
        onclick: () => {
          mState.mcnVidAuthorId = '';
          mState.mcnVidAuthorName = '';
          mState.mcnVidOffset = 0;
          void loadWechatMcnVideos();
        },
      }, `筛选作者：${mState.mcnVidAuthorName || mState.mcnVidAuthorId} ✕`)
      : null;

    const pageData = mState.mcnVidPageData;
    const items = pageData?.items || [];
    const total = pageData?.total ?? 0;
    const curPage = Math.floor(mState.mcnVidOffset / mState.mcnVidLimit) + 1;
    const totalPages = Math.max(1, Math.ceil(total / mState.mcnVidLimit));

    let tableNode;
    if (mState.mcnVidLoading && !pageData) {
      tableNode = h('div', { className: 'eh-empty' }, '正在加载单篇视频详情…');
    } else if (mState.mcnVidError) {
      tableNode = h('div', { className: 'eh-callout', style: { color: '#b91c1c' } }, mState.mcnVidError);
    } else if (!items.length) {
      tableNode = h('div', { className: 'eh-empty' }, '当前筛选条件下没有匹配的单篇视频记录');
    } else {
      tableNode = h('div', { className: 'eh-table-wrap' },
        h('table', { className: 'eh-table' },
          h('thead', null,
            h('tr', null,
              h('th', { style: { minWidth: '240px' } }, '视频描述 / 视频ID'),
              h('th', null, '作者 / 所属机构'),
              h('th', null, '发布日期'),
              h('th', { className: 'num' }, '完播率'),
              h('th', { className: 'num' }, '平均播放时长'),
              h('th', { className: 'num' }, '播放量'),
              h('th', { className: 'num' }, '推荐(♡) / 喜欢(👍)'),
              h('th', { className: 'num' }, '总分享(转发+铃声+封面)'),
              h('th', { className: 'num' }, '评论 / 关注'),
            ),
          ),
          h('tbody', null,
            ...items.map(v => {
              const descText = v.description ? (v.description.length > 96 ? v.description.slice(0, 96) + '…' : v.description) : '[无文字描述视频]';
              const shareBreakdown = `转发聊天和朋友圈: ${v.chat_timeline_shares} | 设为铃声: ${v.set_ringtone} | 设为状态: ${v.set_status} | 设为朋友圈封面: ${v.set_moments_cover}`;
              return h('tr', null,
                h('td', null,
                  h('div', {
                    style: { fontWeight: '600', color: v.description ? '#0f172a' : '#94a3b8', whiteSpace: 'pre-wrap', lineHeight: '1.35' },
                    title: v.description || '',
                  }, descText),
                  h('div', { className: 'eh-num', style: { fontSize: '11px', color: '#94a3b8', marginTop: '2px' } }, v.video_id),
                ),
                h('td', null,
                  h('div', { style: { fontWeight: '600' } },
                    v.author_name,
                    renderVerificationBadge(v.author_is_verified, v.author_verification_type),
                  ),
                  h('div', { style: { fontSize: '11.5px', color: '#64748b' } },
                    `${v.effective_org}${v.author_id ? ` · ${v.author_id}` : ''}`),
                ),
                h('td', { className: 'eh-num', style: { whiteSpace: 'nowrap' } }, v.publish_date),
                h('td', { className: 'num' }, v.completion_rate_pct !== null && v.completion_rate_pct !== undefined ? fmtPct(v.completion_rate_pct, 2) : '-'),
                h('td', { className: 'num' }, v.avg_play_duration_sec !== null && v.avg_play_duration_sec !== undefined ? `${Number(v.avg_play_duration_sec).toFixed(2)}秒` : '-'),
                h('td', { className: 'num', style: { fontWeight: '700' } }, fmtNum(v.views)),
                h('td', { className: 'num' }, `${fmtNum(v.recommends)} / ${fmtNum(v.likes)}`),
                h('td', { className: 'num', title: shareBreakdown }, fmtNum(v.shares)),
                h('td', { className: 'num' }, `${fmtNum(v.comments)} / ${fmtNum(v.follows)}`),
              );
            }),
          ),
        ),
      );
    }

    const pager = total > mState.mcnVidLimit
      ? h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px', marginTop: '10px' } },
        h('span', { style: { fontSize: '12px', color: '#64748b' } },
          `共 ${fmtNum(total)} 条单篇视频 · 当前第 ${curPage} / ${totalPages} 页（每页 ${mState.mcnVidLimit} 条）`),
        h('div', { style: { display: 'flex', gap: '8px' } },
          h('button', {
            type: 'button',
            className: 'eh-btn sm',
            disabled: mState.mcnVidOffset <= 0 || mState.mcnVidLoading,
            onclick: () => {
              mState.mcnVidOffset = Math.max(0, mState.mcnVidOffset - mState.mcnVidLimit);
              void loadWechatMcnVideos();
            },
          }, '← 上一页'),
          h('button', {
            type: 'button',
            className: 'eh-btn sm',
            disabled: (mState.mcnVidOffset + mState.mcnVidLimit) >= total || mState.mcnVidLoading,
            onclick: () => {
              mState.mcnVidOffset += mState.mcnVidLimit;
              void loadWechatMcnVideos();
            },
          }, '下一页 →'),
        ),
      )
      : h('div', { style: { fontSize: '12px', color: '#64748b', marginTop: '6px' } }, `共 ${fmtNum(total)} 条匹配单篇视频`);

    return h('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
      summaryStrip,
      h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px' } },
        h('div', { style: { display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' } }, vidSearchIn, authorChip),
        vidSortSel,
      ),
      tableNode,
      pager,
    );
  }

  function openWechatMcnImportModal() {
    const fileIn = h('input', { type: 'file', accept: '.csv', multiple: true, className: 'eh-input', style: { paddingTop: '5px' } });
    const rangeSel = h('select', { className: 'eh-select' },
      h('option', { value: '30d', selected: true }, '近30天数据（MCN后台默认常用）'),
      h('option', { value: '7d' }, '近7天数据'),
      h('option', { value: 'custom' }, '自定义统计区间'),
    );
    const startIn = h('input', { type: 'date', className: 'eh-input' });
    const endIn = h('input', { type: 'date', className: 'eh-input' });
    const customRow = h('div', { className: 'eh-form-grid', hidden: true },
      h('label', { className: 'eh-field' }, h('span', null, '统计开始日期 *'), startIn),
      h('label', { className: 'eh-field' }, h('span', null, '统计结束日期 *'), endIn),
    );
    rangeSel.addEventListener('change', () => {
      customRow.hidden = rangeSel.value !== 'custom';
    });

    const fullCheck = h('input', { type: 'checkbox', checked: true });
    const shrinkWrap = h('label', { className: 'eh-field', hidden: true, style: { flexDirection: 'row', alignItems: 'center', gap: '8px', color: '#b45309' } });
    const shrinkCheck = h('input', { type: 'checkbox' });
    shrinkWrap.append(shrinkCheck, h('span', null, '我已核实本次确为全量名册缩减（允许在册人数骤降超 50%）'));

    const msgEl = h('p', { className: 'eh-status' });

    const KIND_LABELS = {
      cooperation: ['视频合作作者名册', '人'],
      author: ['作者周期汇总数据', '人'],
      video_detail: ['单篇视频详情', '条视频'],
    };

    const submitBtn = h('button', {
      type: 'button',
      className: 'eh-btn primary',
      onclick: async () => {
        const files = Array.from(fileIn.files || []);
        if (!files.length) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = '请先选择从视频号机构管理平台导出的官方 CSV 文件（支持一次多选 3 张表）';
          return;
        }
        if (rangeSel.value === 'custom' && (!startIn.value || !endIn.value)) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = '自定义统计区间须填写开始日期与结束日期';
          return;
        }
        submitBtn.disabled = true;
        msgEl.className = 'eh-status';
        const importedDescs = [];
        let lastKind = 'author';
        try {
          for (const file of files) {
            msgEl.textContent = `正在解析并同步「${file.name}」…`;
            const qs = new URLSearchParams({
              filename: file.name,
              range_type: rangeSel.value,
              is_full_roster: String(fullCheck.checked),
              allow_roster_shrink: String(shrinkCheck.checked),
            });
            if (rangeSel.value === 'custom') {
              qs.set('start_date', startIn.value);
              qs.set('end_date', endIn.value);
            } else if (endIn.value) {
              qs.set('end_date', endIn.value);
            }
            const resp = await fetch(`/api/v1/desk/matrix-dashboard/wechat-mcn-import?${qs}`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/octet-stream' },
              body: file,
            });
            if (resp.status === 401) {
              unlock(false);
              throw new Error('登录已失效，请重新登录');
            }
            const resBody = await resp.json().catch(() => null);
            if (!resp.ok) {
              if (resp.status === 409 && /骤降超过 50%/.test(resBody?.detail || '')) {
                shrinkWrap.hidden = false;
              }
              throw new Error(`${file.name}：${resBody?.detail || `导入失败 (${resp.status})`}`);
            }
            const k = resBody.dataset_kind || 'author';
            lastKind = k;
            const [kLabel, kUnit] = KIND_LABELS[k] || ['MCN 数据', '条'];
            importedDescs.push(`${kLabel} ${resBody.accepted_count} ${kUnit}`);
          }
          closeModal();
          mState.activeTab = 'wechat_mcn';
          if (files.length === 1 && lastKind === 'video_detail') {
            mState.mcnSubView = 'videos';
            mState.mcnVidOffset = 0;
          } else {
            mState.mcnSubView = 'authors';
            mState.mcnOffset = 0;
          }
          await loadMatrixDashboard(`成功同步视频号 MCN 导表：${importedDescs.join('、')}`);
        } catch (err) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = err.message;
        } finally {
          submitBtn.disabled = false;
        }
      },
    }, '导入并刷新看板');

    openModal({
      title: '📡 同步视频号机构管理平台（MCN）三类官方表格',
      subtitle: '自动嗅探识别「视频合作作者数据.csv」「视频号机构作者视频数据.csv」「视频号机构主播直播单篇视频数据.csv」（推荐日常使用视频号MCN采集插件 v0.2.0 一键捕获以自动补齐作者黄V/蓝V认证状态）',
      bodyNodes: [
        h('div', { className: 'eh-callout blue' },
          '支持一次同时框选三张官方导出 CSV：系统自动融合签约有效期、内容/评论管理授权、27 分支机构归口与单篇视频完播/分享明细，不会将未覆盖作者混充进个人创作台。'),
        h('div', { className: 'eh-form-grid' },
          h('label', { className: 'eh-field' }, h('span', null, '官方导出 CSV 文件（可多选）*'), fileIn),
          h('label', { className: 'eh-field' }, h('span', null, '统计表所选周期（作者数据/单篇视频适用）*'), rangeSel),
        ),
        customRow,
        h('label', { className: 'eh-field', style: { flexDirection: 'row', alignItems: 'center', gap: '8px' } },
          fullCheck,
          h('span', null, '本次为全机构无搜索过滤、全指标勾选的完整导出'),
        ),
        shrinkWrap,
        msgEl,
      ],
      footNodes: [
        h('button', { type: 'button', className: 'eh-btn', onclick: closeModal }, '取消'),
        submitBtn,
      ],
    });
  }

  function renderByAccountTab(accounts, scope) {
    const q = mState.acctSearch.trim().toLowerCase();
    const filtered = accounts.filter(a => {
      if (mState.acctStatusFilter === 'alert' && !a.alert) return false;
      if (mState.acctStatusFilter === 'stale' && !a.sync_stale) return false;
      if (q && !`${a.name} ${a.org} ${a.platform_label} ${a.owner_name} ${a.positioning}`.toLowerCase().includes(q)) return false;
      return true;
    });

    const col = mState.acctSortCol;
    const dir = mState.acctSortAsc ? 1 : -1;
    filtered.sort((a, b) => {
      const av = a[col] ?? -1;
      const bv = b[col] ?? -1;
      if (av === bv) return b.views - a.views;
      return av > bv ? dir : -dir;
    });

    const sortTh = (field, label) => {
      const active = mState.acctSortCol === field;
      const arrow = active ? (mState.acctSortAsc ? ' ↑' : ' ↓') : ' ↕';
      return h('th', {
        className: 'num sortable',
        onclick: () => {
          if (mState.acctSortCol === field) mState.acctSortAsc = !mState.acctSortAsc;
          else {
            mState.acctSortCol = field;
            mState.acctSortAsc = false;
          }
          renderMatrixDashboard();
        },
      }, `${label}${arrow}`);
    };

    const toolbar = h('div', { className: 'eh-filter-row', style: { marginBottom: '12px' } },
      h('div', { className: 'eh-filter-group' },
        h('div', { className: 'eh-seg' },
          ...[['all', `全部 (${accounts.length})`], ['alert', `异常预警 (${accounts.filter(a => a.alert).length})`], ['stale', `逾24h未同步 (${accounts.filter(a => a.sync_stale).length})`]].map(([k, lbl]) => h('button', {
            type: 'button',
            'aria-pressed': String(mState.acctStatusFilter === k),
            onclick: () => { mState.acctStatusFilter = k; renderMatrixDashboard(); },
          }, lbl)),
        ),
      ),
      h('div', { className: 'eh-filter-group' },
        h('input', {
          type: 'search',
          className: 'eh-input',
          style: { minWidth: '220px' },
          placeholder: '搜索账号昵称 / 机构 / 负责人…',
          value: mState.acctSearch,
          oninput: evt => {
            mState.acctSearch = evt.target.value;
            renderMatrixDashboard();
          },
        }),
      ),
    );

    if (!filtered.length) {
      return h('div', null, toolbar, h('div', { className: 'eh-empty' }, '没有匹配的矩阵账号，可点击右上角「➕ 登记矩阵账号」新增'));
    }

    return h('div', null,
      toolbar,
      h('div', { className: 'eh-table-wrap' },
        h('table', { className: 'eh-table' },
          h('thead', null,
            h('tr', null,
              h('th', null, '账号名称 / 负责人'),
              h('th', null, '机构 / 平台'),
              h('th', null, '健康状态'),
              sortTh('followers_count', '当前粉丝'),
              sortTh('total_posts', '周期发布'),
              sortTh('views', '周期总流量'),
              sortTh('max_views', '单条最高'),
              sortTh('interactions', '总互动'),
              sortTh('interaction_rate_pct', '互动率'),
              sortTh('net_fans', '净增粉'),
              h('th', { className: 'num' }, '最近同步 & 操作'),
            ),
          ),
          h('tbody', null,
            ...filtered.map(a => h('tr', {
              className: `clickable${a.alert ? ' alert-row' : ''}`,
              onclick: () => {
                mState.accountId = a.id;
                void loadMatrixDashboard();
              },
            },
              h('td', null,
                h('div', { style: { fontWeight: '700', color: '#0f172a' } }, a.name),
                h('div', { style: { fontSize: '11px', color: '#64748b' } }, `负责人：${a.owner_name}`),
              ),
              h('td', null,
                h('div', { style: { display: 'flex', alignItems: 'center', gap: '5px', flexWrap: 'wrap' } },
                  h('span', { className: 'eh-badge st-stable' }, a.org),
                  h('span', { className: `eh-badge plat-${a.platform}` }, a.platform_label),
                ),
              ),
              h('td', null,
                h('span', { className: statusBadgeClass(a.status) },
                  a.status === '断更预警' && a.missed_days !== null ? `断更 ${a.missed_days}天` : a.status),
              ),
              h('td', { className: 'num' }, a.followers_count !== null ? fmtNum(a.followers_count) : '-'),
              h('td', { className: 'num' }, `${a.total_posts} (${a.video_posts}视/${a.image_posts}图)`),
              h('td', { className: 'num', style: { fontWeight: '700' } }, fmtNum(a.views)),
              h('td', { className: 'num' }, fmtNum(a.max_views)),
              h('td', { className: 'num' }, fmtNum(a.interactions)),
              h('td', { className: 'num', style: { color: '#2563eb' } }, fmtPct(a.interaction_rate_pct, 2)),
              h('td', { className: 'num', style: { color: '#059669', fontWeight: '700' } }, followerChange(a)),
              h('td', { className: 'num', onclick: e => e.stopPropagation() },
                h('div', { style: { display: 'inline-flex', alignItems: 'center', gap: '6px' } },
                  h('span', { style: { fontSize: '11px', color: a.sync_stale ? '#e11d48' : '#64748b' } }, a.last_sync_at ? a.last_sync_at.slice(5, 16) : '未同步'),
                  a.can_write ? h('button', {
                    type: 'button',
                    className: 'eh-btn sm',
                    title: '维护机构与当前粉丝数',
                    onclick: () => openEditAccountMetaModal(a, scope),
                  }, '⚙️') : null,
                  h('button', {
                    type: 'button',
                    className: 'eh-btn sm primary',
                    onclick: () => {
                      mState.accountId = a.id;
                      void loadMatrixDashboard();
                    },
                  }, '单号诊断 →'),
                ),
              ),
            )),
          ),
        ),
      ),
    );
  }

  function workTitlePreview(work) {
    return h('div', { className: 'eh-work-title', title: work.title }, work.title);
  }

  function renderPeakMiniCard(label, work, metricText) {
    if (!work) {
      return h('div', { className: 'eh-peak-item', style: { cursor: 'default', color: '#94a3b8', fontSize: '12px' } },
        `${label}：当前筛选下暂无样本`);
    }
    return h('div', {
      className: 'eh-peak-item',
      onclick: () => openContentDetailDrawer(work),
    },
      h('div', { style: { display: 'flex', justifyContent: 'space-between', gap: '8px', fontSize: '11px', color: '#64748b', marginBottom: '4px' } },
        h('span', { style: { fontWeight: '700', color: '#475569' } }, label),
        h('span', null, `${work.org} · ${work.account_name} (${work.platform_label})`),
      ),
      workTitlePreview(work),
      h('div', { style: { fontSize: '12px', fontWeight: '700', color: '#2563eb' } }, metricText),
    );
  }

  function renderByContentTab(byContent) {
    const q = mState.contentSearch.trim().toLowerCase();
    const items = (byContent.items || []).filter(w =>
      !q || `${w.title} ${w.account_name} ${w.org} ${w.platform_label}`.toLowerCase().includes(q),
    );

    items.sort((a, b) => {
      if (mState.contentSort === 'interactions') return b.interactions - a.interactions;
      if (mState.contentSort === 'followers_gained') return (b.followers_gained || 0) - (a.followers_gained || 0);
      if (mState.contentSort === 'date') return (Date.parse(b.published_at || '') || 0) - (Date.parse(a.published_at || '') || 0);
      return b.views - a.views;
    });

    const peaksGrid = h('div', { className: 'eh-grid-2', style: { marginBottom: '14px' } },
      h('div', { className: 'eh-peak-box video' },
        h('div', { style: { fontWeight: '700', fontSize: '13px', color: '#312e81', marginBottom: '8px' } },
          `🎬 视频类表现峰值（共 ${byContent.video_count} 条）`),
        h('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px' } },
          renderPeakMiniCard('🔥 流量最高视频', byContent.top_video_views,
            byContent.top_video_views ? `播放/观看 ${fmtNum(byContent.top_video_views.views)} · 互动 ${fmtNum(byContent.top_video_views.interactions)}` : ''),
          renderPeakMiniCard('💬 互动最高视频', byContent.top_video_interactions,
            byContent.top_video_interactions ? `总互动 ${fmtNum(byContent.top_video_interactions.interactions)} · 播放 ${fmtNum(byContent.top_video_interactions.views)}` : ''),
        ),
      ),
      h('div', { className: 'eh-peak-box image' },
        h('div', { style: { fontWeight: '700', fontSize: '13px', color: '#701a75', marginBottom: '8px' } },
          `🖼️ 图文类表现峰值（共 ${byContent.image_count} 篇）`),
        h('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px' } },
          renderPeakMiniCard('🔥 阅读/观看最高图文', byContent.top_image_views,
            byContent.top_image_views ? `观看/阅读 ${fmtNum(byContent.top_image_views.views)} · 互动 ${fmtNum(byContent.top_image_views.interactions)}` : ''),
          renderPeakMiniCard('❤️ 互动最高图文', byContent.top_image_interactions,
            byContent.top_image_interactions ? `总互动 ${fmtNum(byContent.top_image_interactions.interactions)} · 观看 ${fmtNum(byContent.top_image_interactions.views)}` : ''),
        ),
      ),
    );

    const toolbar = h('div', { className: 'eh-filter-row', style: { marginBottom: '10px' } },
      h('input', {
        type: 'search',
        className: 'eh-input',
        style: { minWidth: '240px' },
        placeholder: '搜索作品标题 / 发布账号 / 机构…',
        value: mState.contentSearch,
        oninput: evt => {
          mState.contentSearch = evt.target.value;
          renderMatrixDashboard();
        },
      }),
      h('select', {
        className: 'eh-select',
        onchange: evt => {
          mState.contentSort = evt.target.value;
          renderMatrixDashboard();
        },
      },
        h('option', { value: 'views', selected: mState.contentSort === 'views' }, '按流量降序'),
        h('option', { value: 'interactions', selected: mState.contentSort === 'interactions' }, '按总互动降序'),
        h('option', { value: 'followers_gained', selected: mState.contentSort === 'followers_gained' }, '按单篇涨粉降序'),
        h('option', { value: 'date', selected: mState.contentSort === 'date' }, '按发布时间最新'),
      ),
    );

    return h('div', null,
      peaksGrid,
      toolbar,
      items.length === 0
        ? h('div', { className: 'eh-empty' }, '当前周期与筛选下暂无已同步作品。可通过小红书插件同步或点击「📥 导入后台报表」上传。')
        : renderWorksTable(items, true),
    );
  }

  function renderWorksTable(items, showAccountCol = true) {
    return h('div', { className: 'eh-table-wrap' },
      h('table', { className: 'eh-table' },
        h('thead', null,
          h('tr', null,
            h('th', null, '作品标题'),
            h('th', null, '载体'),
            showAccountCol ? h('th', null, '发布账号 / 机构') : null,
            h('th', null, '发布日期'),
            h('th', { className: 'num' }, '播放/观看'),
            h('th', { className: 'num' }, '总互动 (赞/评/藏/转)'),
            h('th', { className: 'num' }, '原生质量指标'),
            h('th', { className: 'num' }, '直接涨粉'),
          ),
        ),
        h('tbody', null,
          ...items.map(w => {
            const qualityParts = [];
            if (w.ctr_pct !== null && w.ctr_pct !== undefined) qualityParts.push(`CTR ${fmtPct(w.ctr_pct, 1)}`);
            if (w.completion_rate_pct !== null && w.completion_rate_pct !== undefined) qualityParts.push(`完播 ${fmtPct(w.completion_rate_pct, 1)}`);
            if (w.recommends !== null && w.recommends !== undefined) qualityParts.push(`推荐 ${fmtNum(w.recommends)}`);
            return h('tr', {
              className: 'clickable',
              onclick: () => openContentDetailDrawer(w),
            },
              h('td', null,
                workTitlePreview(w),
                (w.choice_id || w.spark_id) ? h('span', { className: 'eh-badge st-growth', style: { marginTop: '3px' } },
                  w.spark_id ? '🔥 火种归因作品' : '📡 热点选题归因') : null,
              ),
              h('td', null, h('span', { className: `eh-badge ${w.content_type === 'video' ? 'type-video' : 'type-image'}` },
                w.content_type === 'video' ? '🎬 视频' : '🖼️ 图文')),
              showAccountCol ? h('td', null,
                h('div', { style: { fontWeight: '600' } }, w.account_name),
                h('div', { style: { fontSize: '11px', color: '#64748b' } }, `${w.org} · ${w.platform_label}`),
              ) : null,
              h('td', { className: 'eh-num', style: { color: '#64748b' } }, w.date_str),
              h('td', { className: 'num', style: { fontWeight: '700' } }, fmtNum(w.views)),
              h('td', { className: 'num' },
                h('div', { style: { fontWeight: '600' } }, fmtNum(w.interactions)),
                h('div', { style: { fontSize: '11px', color: '#64748b' } },
                  `${fmtNum(w.likes)}/${fmtNum(w.comments)}/${fmtNum(w.collects)}/${fmtNum(w.shares)}`),
              ),
              h('td', { className: 'num', style: { fontSize: '11.5px', color: '#4f46e5', fontWeight: '600' } },
                qualityParts.length ? qualityParts.join(' · ') : '-'),
              h('td', { className: 'num', style: { color: '#059669', fontWeight: '600' } }, fmtSigned(w.followers_gained)),
            );
          }),
        ),
      ),
    );
  }

  function renderSingleAccountDiagnosis(diag, scope) {
    const acc = diag.account;
    const topBar = h('div', { className: 'eh-filter-row' },
      h('button', {
        type: 'button',
        className: 'eh-btn',
        onclick: () => {
          mState.accountId = null;
          void loadMatrixDashboard();
        },
      }, mState.activeTab === 'funnel' ? '← 返回数据漏斗' : '← 返回矩阵大盘视图'),
      h('div', { className: 'eh-actions' },
        acc.can_write ? h('button', {
          type: 'button',
          className: 'eh-btn',
          onclick: () => openEditAccountMetaModal(acc, scope),
        }, '⚙️ 更新机构 / 当前粉丝数') : null,
        acc.can_write ? h('button', {
          type: 'button',
          className: 'eh-btn primary',
          onclick: () => openImportReportModal(acc.id),
        }, '📥 为该账号导入后台报表') : null,
      ),
    );

    if (mState.activeTab === 'funnel') {
      return h('div', { className: 'mf-diagnosis' }, topBar,
        h('div', { className: 'eh-card eh-card-pad' },
          h('div', { className: 'eh-filter-row' },
            h('h2', { className: 'eh-sec-title' }, acc.name, ' · ', acc.platform_label, ' · ', acc.org),
            h('button', { type: 'button', className: 'eh-btn sm', onclick: () => {
              mState.activeTab = 'account';
              funnel.invalidate();
              renderMatrixDashboard();
            } }, '查看原生账号诊断')),
          h('p', { className: 'mf-muted' }, diag.mechanism), funnel.render()));
    }
    const hero = h('div', { className: 'eh-diag-hero' },
      h('div', { style: { display: 'flex', alignItems: 'flex-start', gap: '14px', maxWidth: '560px' } },
        h('div', { className: 'eh-diag-avatar' }, (acc.name || '号').slice(0, 1)),
        h('div', null,
          h('div', { style: { display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' } },
            h('h2', { style: { margin: 0, fontSize: '20px', fontWeight: '800', color: '#ffffff' } }, acc.name),
            h('span', { className: 'eh-badge', style: { background: 'rgba(255,255,255,0.16)', color: '#ffffff' } }, `🏢 ${acc.org}`),
            h('span', { className: `eh-badge plat-${acc.platform}` }, acc.platform_label),
            h('span', { className: statusBadgeClass(acc.status) }, acc.status),
          ),
          h('p', { style: { margin: '6px 0 0', fontSize: '12.5px', color: '#cbd5e1', lineHeight: '1.5' } },
            acc.positioning || '暂未填写账号人设定位说明'),
          h('div', { style: { marginTop: '6px', fontSize: '11.5px', color: '#94a3b8' } },
            `负责人：${acc.owner_name} · 最近同步：${acc.last_sync_at || '尚未同步数据'}`),
        ),
      ),
      h('div', { className: 'eh-diag-stats' },
        h('div', null,
          h('div', { className: 'eh-diag-stat-lbl' }, '当前粉丝总数'),
          h('div', { className: 'eh-diag-stat-val eh-num' }, acc.followers_count !== null ? fmtNum(acc.followers_count) : '待登记'),
        ),
        h('div', null,
          h('div', { className: 'eh-diag-stat-lbl' }, '周期净增粉丝'),
          h('div', { className: 'eh-diag-stat-val eh-num', style: { color: '#34d399' } }, followerChange(acc)),
        ),
        h('div', null,
          h('div', { className: 'eh-diag-stat-lbl' }, '周期总流量'),
          h('div', { className: 'eh-diag-stat-val eh-num' }, fmtNum(acc.views)),
        ),
        h('div', null,
          h('div', { className: 'eh-diag-stat-lbl' }, '周期发布(视/图)'),
          h('div', { className: 'eh-diag-stat-val eh-num' }, `${acc.total_posts} (${acc.video_posts}/${acc.image_posts})`),
        ),
      ),
    );

    const focusCards = h('div', { className: 'eh-card eh-card-pad' },
      h('div', { className: 'eh-sec-head', style: { marginBottom: '8px' } },
        h('h3', { className: 'eh-sec-title' }, `${acc.platform_label} · 平台算法权重核心指标诊断`),
      ),
      h('div', { className: 'eh-callout blue', style: { marginBottom: '12px' } }, `📌 推荐机制提示：${diag.mechanism}`),
      h('div', { className: 'eh-kpi-grid' },
        ...(diag.focus_metrics || []).map(fm => h('div', { className: 'eh-kpi-card' },
          h('div', { className: 'eh-kpi-top' },
            h('span', null, fm.label),
            h('div', { style: { display: 'inline-flex', alignItems: 'center', gap: '4px' } },
              h('span', { className: 'eh-badge type-video' }, fm.weight),
              tipBadge(fm.tip),
            ),
          ),
          h('div', { className: 'eh-kpi-val eh-num' }, typeof fm.value === 'number' ? fmtNum(fm.value) : (fm.value ?? '-')),
          h('div', { className: 'eh-kpi-sub' }, fm.sub),
        )),
      ),
    );

    const trendAndPeaks = h('div', { className: 'eh-grid-2' },
      h('div', { className: 'eh-chart-box' },
        h('div', { className: 'eh-chart-head' },
          h('span', { className: 'eh-chart-title' }, `账号周期日流量与互动趋势（${scope.period_label}）`),
          h('div', { className: 'eh-chart-legend' },
            h('span', null, h('i', { className: 'eh-dot', style: { background: '#2563eb' } }), '日流量'),
            h('span', null, h('i', { className: 'eh-dot', style: { background: '#f97316' } }), '日互动'),
          ),
        ),
        renderBarLineSvg({
          labels: diag.trend?.dates || [],
          bars: diag.trend?.views || [],
          lines: diag.trend?.interactions || [],
          barColor: '#2563eb',
          lineColor: '#f97316',
        }),
      ),
      h('div', { className: 'eh-chart-box', style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
        h('div', { className: 'eh-chart-title' }, '该账号周期代表作峰值'),
        renderPeakMiniCard('🏆 周期流量最高作品', diag.peaks?.top_views,
          diag.peaks?.top_views ? `流量 ${fmtNum(diag.peaks.top_views.views)} · 总互动 ${fmtNum(diag.peaks.top_views.interactions)}` : ''),
        renderPeakMiniCard('🔥 周期互动最高作品', diag.peaks?.top_interactions,
          diag.peaks?.top_interactions ? `总互动 ${fmtNum(diag.peaks.top_interactions.interactions)} · 流量 ${fmtNum(diag.peaks.top_interactions.views)}` : ''),
      ),
    );

    const worksCard = h('div', { className: 'eh-card eh-card-pad' },
      h('div', { className: 'eh-sec-head', style: { marginBottom: '12px' } },
        h('h3', { className: 'eh-sec-title' }, `该账号周期发布作品明细（${(diag.contents || []).length} 篇）`),
      ),
      (diag.contents || []).length
        ? renderWorksTable(diag.contents, false)
        : h('div', { className: 'eh-empty' }, '该账号在当前时间窗口内暂无已同步作品，可切换至「近 90 天」或点击上方「导入后台报表」。'),
    );

    return h('div', { style: { display: 'flex', flexDirection: 'column', gap: '14px' } },
      topBar, hero, focusCards, trendAndPeaks, worksCard);
  }

  /* -------------------- M1 Drawers & Modals -------------------- */

  function openContentDetailDrawer(w) {
    const isVideo = w.content_type === 'video';
    const nativeItems = [
      ['播放 / 观看量', fmtNum(w.views)],
      ['封面曝光量', w.impressions !== null && w.impressions !== undefined ? fmtNum(w.impressions) : '-'],
      ['封面点击率 (CTR)', w.ctr_pct !== null && w.ctr_pct !== undefined ? fmtPct(w.ctr_pct, 2) : (w.platform === 'wechat_channels' ? '平台无此项' : '-')],
      ['点赞数', fmtNum(w.likes)],
      ['评论数', fmtNum(w.comments)],
      ['收藏数', fmtNum(w.collects)],
      ['转发 / 分享数', fmtNum(w.shares)],
      ['推荐 (视频号红心)', w.platform === 'wechat_channels' ? fmtNum(w.recommends) : '仅视频号支持'],
      ['视频整体完播率', isVideo ? fmtPct(w.completion_rate_pct, 1) : '图文不适用'],
      ['抖音 5秒完播率', isVideo && w.platform === 'douyin' ? fmtPct(w.five_sec_rate_pct, 1) : '-'],
      ['平均观看时长', w.avg_watch_sec !== null && w.avg_watch_sec !== undefined ? `${w.avg_watch_sec} 秒` : '-'],
      ['单篇直接涨粉', fmtSigned(w.followers_gained)],
    ];

    const bodyNodes = [
      h('div', { style: { display: 'flex', gap: '6px', flexWrap: 'wrap' } },
        h('span', { className: `eh-badge plat-${w.platform}` }, w.platform_label),
        h('span', { className: `eh-badge ${isVideo ? 'type-video' : 'type-image'}` }, isVideo ? '🎬 视频' : '🖼️ 图文'),
        h('span', { className: 'eh-badge st-stable' }, `🏢 ${w.org}`),
        h('span', { className: 'eh-badge st-stable' }, `来源：${w.supplemented ? '插件及报表补充' : w.source === 'report_import' ? '创作者后台报表导入' : '插件同步'}`),
      ),
      h('h3', { className: 'eh-work-title-full' }, w.title),
      h('div', { style: { fontSize: '12px', color: '#64748b' } }, `发布账号：${w.account_name} · 发布日期：${w.date_str}`),
      h('div', { className: 'eh-form-grid' },
        ...nativeItems.map(([k, val]) => h('div', { className: 'eh-spark-box' },
          h('div', { style: { fontSize: '11px', color: '#64748b' } }, k),
          h('div', { className: 'eh-num', style: { fontSize: '15px', fontWeight: '800', color: '#0f172a', marginTop: '2px' } }, val),
        )),
      ),
    ];

    const footNodes = [];
    const safeWorkUrl = safeHttpUrl(w.public_url);
    if (safeWorkUrl) {
      footNodes.push(h('a', {
        href: safeWorkUrl,
        target: '_blank',
        rel: 'noopener noreferrer',
        className: 'eh-btn primary',
        style: { textDecoration: 'none' },
      }, '查看原作品链接 ↗'));
    }
    if (!w.owner_only) {
      footNodes.push(h('button', {
        type: 'button',
        className: 'eh-btn orange',
        onclick: () => {
          closeDrawer();
          openCreateWorkSparkModal(w);
        },
      }, '🔥 送入火种工坊拆解'));
    }
    footNodes.push(h('button', { type: 'button', className: 'eh-btn', onclick: closeDrawer }, '关闭'));

    openDrawer({
      title: '单篇作品全维原生指标',
      subtitle: `${w.platform_label} · 原生字段精确展示（未采集项标 "-"）`,
      bodyNodes,
      footNodes,
    });
  }

  function openMetricSpecModal() {
    openModal({
      title: '📖 跨平台数据口径与同步接入说明',
      subtitle: '真实数据驱动 · 平台原生指标严格边界说明',
      bodyNodes: [
        h('div', { className: 'eh-callout blue' },
          '本工作台所有数据均来自团队真实同步（小红书 Chrome 采集插件 + 四大平台创作者后台原生报表导入），零硬编码假数。'),
        h('div', { className: 'eh-spark-box' },
          h('strong', null, '1. 四大平台数据接入方式'),
          h('p', { style: { margin: '6px 0 0' } },
            '• 小红书：支持 Chrome 扩展插件自动采集（曝光、观看、封面 CTR、点赞、评论、收藏、分享、直接涨粉），同时也支持导入后台作品表并自动按笔记 ID / 分钟级标题去重。\n' +
            '• 快手可在作品分析页筛选公开作品后点击插件，翻页后须再次点击。抖音、视频号和快手也可从创作者中心导出原生 `.xlsx / .csv` 作品报表，点击右上角「📥 导入后台报表」即可流式去重入库。'),
        ),
        h('div', { className: 'eh-spark-box' },
          h('strong', null, '2. 跨平台原生指标差异治理'),
          h('p', { style: { margin: '6px 0 0' } },
            '• 抖音：核心考核 5秒完播率、整体完播率、平均播放时长、评论与转发。\n' +
            '• 小红书：核心考核 封面点击率(CTR，按曝光加权计算) 与 收藏/评论(CES)。\n' +
            '• 微信视频号：核心考核 好友/社群转发 与 推荐(红心)，无公域封面点击率(标 "-")。\n' +
            '• 快手：双列发现页兼看 封面点击率(CTR) 与 视频完播率。'),
        ),
        h('div', { className: 'eh-spark-box' },
          h('strong', null, '3. 账号健康度自动预警规则'),
          h('p', { style: { margin: '6px 0 0' } },
            '• 断更预警：距离该账号最新一篇已同步作品发布超过 5 天。\n' +
            '• 流量下滑：已同步作品 ≥ 4 篇且最近连续 3 篇流量均低于该号历史均值的 50%。\n' +
            '• 隐私保护：插件标记为「仅账号本人可见」的私密测试笔记与鉴权 token 绝不会在团队大盘、简报导出或火种关联中泄露。'),
        ),
      ],
      footNodes: [h('button', { type: 'button', className: 'eh-btn primary', onclick: closeModal }, '已知悉')],
    });
  }

  function openAddAccountModal(prefill = null) {
    const pre = (prefill && !(prefill instanceof Event) && typeof prefill === 'object') ? prefill : null;
    const scope = mState.data?.scope || { is_hq: false, actor_org: '总部', organizations: ['总部'] };
    const orgs = scope.is_hq ? (scope.organizations || ['总部']) : [scope.actor_org || '总部'];
    const targetPlatform = pre?.platform || 'xiaohongshu';
    const targetOrg = pre?.org || (mState.org !== 'all' ? mState.org : scope.actor_org);

    const platSel = h('select', { className: 'eh-select', required: true },
      h('option', { value: 'xiaohongshu', selected: targetPlatform === 'xiaohongshu' }, '小红书'),
      h('option', { value: 'douyin', selected: targetPlatform === 'douyin' }, '抖音'),
      h('option', { value: 'wechat_channels', selected: targetPlatform === 'wechat_channels' }, '微信视频号'),
      h('option', { value: 'kuaishou', selected: targetPlatform === 'kuaishou' }, '快手'),
    );
    const orgSel = h('select', { className: 'eh-select', disabled: !scope.is_hq },
      ...orgs.map(o => h('option', { value: o, selected: o === targetOrg }, o)),
    );
    const nameIn = h('input', { type: 'text', className: 'eh-input', placeholder: '如：小柏养生日记', maxLength: 100, value: pre?.name || '' });
    const handleIn = h('input', { type: 'text', className: 'eh-input', placeholder: '平台号 ID（与主页链接二选一即可）', maxLength: 120, value: pre?.platform_account || '' });
    const urlIn = h('input', { type: 'url', className: 'eh-input', placeholder: 'https://... 可选填主页分享链接' });
    const folIn = h('input', {
      type: 'number',
      className: 'eh-input',
      placeholder: '选填，如 12500',
      min: 0,
      value: pre?.followers_count !== undefined && pre?.followers_count !== null ? String(pre.followers_count) : '',
    });
    const posIn = h('textarea', { className: 'eh-textarea', rows: 3, placeholder: '必填：目标人群、内容人设与切入方向（AI 热点分配也将据此拆解角度）' });
    const msgEl = h('p', { className: 'eh-status' });

    const saveBtn = h('button', {
      type: 'button',
      className: 'eh-btn primary',
      onclick: async () => {
        if (!nameIn.value.trim() || !posIn.value.trim()) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = '请填写账号名称与账号定位说明';
          return;
        }
        if (!handleIn.value.trim() && !urlIn.value.trim()) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = '平台账号标识和主页分享链接请至少填一项';
          return;
        }
        saveBtn.disabled = true;
        msgEl.className = 'eh-status';
        msgEl.textContent = '正在保存账号…';
        try {
          const payload = {
            platform: platSel.value,
            org: orgSel.value,
            name: nameIn.value.trim(),
            platform_account: handleIn.value.trim(),
            profile_url: urlIn.value.trim(),
            positioning: posIn.value.trim(),
            followers_count: folIn.value !== '' ? Number(folIn.value) : null,
            audience_ids: [],
            active: true,
          };
          const saved = await api('/desk/publishing-accounts', 'POST', payload);
          closeModal();
          await loadMatrixDashboard(`已成功登记账号「${saved.name}」（${saved.org} · ${PLATFORM_LABELS[saved.platform]}）`);
        } catch (err) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = err.message;
        } finally {
          saveBtn.disabled = false;
        }
      },
    }, '保存并接入看板');

    openModal({
      title: '➕ 登记矩阵发布账号',
      subtitle: `支持抖音、小红书、微信视频号、快手四平台及 ${(scope.organizations || []).length || 27} 个机构归属`,
      bodyNodes: [
        h('div', { className: 'eh-form-grid' },
          h('label', { className: 'eh-field' }, h('span', null, '发布平台 *'), platSel),
          h('label', { className: 'eh-field' }, h('span', null, '所属机构 *'), orgSel),
          h('label', { className: 'eh-field' }, h('span', null, '账号名称 *'), nameIn),
          h('label', { className: 'eh-field' }, h('span', null, '当前粉丝总数 (选填)'), folIn),
          h('label', { className: 'eh-field' }, h('span', null, '平台账号 ID'), handleIn),
          h('label', { className: 'eh-field' }, h('span', null, '主页分享链接'), urlIn),
        ),
        h('label', { className: 'eh-field' }, h('span', null, '账号人设与内容定位 *'), posIn),
        msgEl,
      ],
      footNodes: [
        h('button', { type: 'button', className: 'eh-btn', onclick: closeModal }, '取消'),
        saveBtn,
      ],
    });
  }

  function openEditAccountMetaModal(acc, scope) {
    const orgs = scope.is_hq ? (scope.organizations || ['总部']) : [acc.org];
    const orgSel = h('select', { className: 'eh-select', disabled: !scope.is_hq },
      ...orgs.map(o => h('option', { value: o, selected: o === acc.org }, o)),
    );
    const folIn = h('input', {
      type: 'number',
      className: 'eh-input',
      min: 0,
      value: acc.followers_count !== null && acc.followers_count !== undefined ? String(acc.followers_count) : '',
      placeholder: '输入最新粉丝总数（同时计入当日粉丝快照）',
    });
    const msgEl = h('p', { className: 'eh-status' });

    const saveBtn = h('button', {
      type: 'button',
      className: 'eh-btn primary',
      onclick: async () => {
        saveBtn.disabled = true;
        msgEl.className = 'eh-status';
        msgEl.textContent = '正在更新…';
        try {
          const payload = { org: orgSel.value };
          if (folIn.value.trim() !== '') payload.followers_count = Number(folIn.value);
          await api(`/desk/matrix-dashboard/accounts/${acc.id}/meta`, 'PATCH', payload);
          closeModal();
          await loadMatrixDashboard(`已更新「${acc.name}」机构与粉丝快照`);
        } catch (err) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = err.message;
        } finally {
          saveBtn.disabled = false;
        }
      },
    }, '保存修改');

    openModal({
      title: `⚙️ 维护账号信息 · ${acc.name}`,
      subtitle: `${acc.platform_label} · 登记每日粉丝快照后将自动精确核算周期净增粉`,
      bodyNodes: [
        h('div', { className: 'eh-form-grid' },
          h('label', { className: 'eh-field' }, h('span', null, '所属机构'), orgSel),
          h('label', { className: 'eh-field' }, h('span', null, '当前粉丝总数'), folIn),
        ),
        msgEl,
      ],
      footNodes: [
        h('button', { type: 'button', className: 'eh-btn', onclick: closeModal }, '取消'),
        saveBtn,
      ],
    });
  }

  function openImportReportModal(preselectedAccountId = null) {
    const writableAccounts = (mState.data?.by_account || []).filter(a => a.can_write);
    if (!writableAccounts.length) {
      openModal({
        title: '📥 导入创作者后台报表',
        subtitle: '当前暂无可写入账号',
        bodyNodes: [h('div', { className: 'eh-callout' }, '请先点击「➕ 登记矩阵账号」创建你负责的账号，随后即可导入报表。')],
        footNodes: [h('button', { type: 'button', className: 'eh-btn primary', onclick: closeModal }, '关闭')],
      });
      return;
    }

    const acctSel = h('select', { className: 'eh-select' },
      ...writableAccounts.map(a => h('option', {
        value: String(a.id),
        selected: preselectedAccountId ? a.id === preselectedAccountId : a.id === mState.accountId,
      }, `[${a.platform_label}] ${a.name}（${a.org}）`)),
    );
    const fileIn = h('input', { type: 'file', accept: '.csv,.tsv,.txt,.xlsx', className: 'eh-input', style: { paddingTop: '5px' } });
    const folIn = h('input', { type: 'number', className: 'eh-input', min: 0, placeholder: '选填：顺带登记今日粉丝总数' });
    const msgEl = h('p', { className: 'eh-status' });

    const uploadBtn = h('button', {
      type: 'button',
      className: 'eh-btn primary',
      onclick: async () => {
        const file = fileIn.files?.[0];
        if (!file) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = '请先选择从创作者后台导出的 .xlsx 或 .csv 报表文件';
          return;
        }
        uploadBtn.disabled = true;
        msgEl.className = 'eh-status';
        msgEl.textContent = `正在解析并流式导入「${file.name}」…`;
        try {
          const qs = new URLSearchParams({
            publishing_account_id: acctSel.value,
            filename: file.name,
          });
          if (folIn.value.trim() !== '') qs.set('followers_count', folIn.value.trim());
          const resp = await fetch(`/api/v1/desk/matrix-dashboard/import?${qs}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/octet-stream' },
            body: file,
          });
          if (resp.status === 401) {
            unlock(false);
            throw new Error('登录已失效，请重新登录');
          }
          const resBody = await resp.json().catch(() => null);
          if (!resp.ok) {
            throw new Error(resBody?.detail || `导入失败 (${resp.status})`);
          }
          closeModal();
          await loadMatrixDashboard(`成功导入「${resBody.account_name}」${resBody.imported_count} 条作品数据（跳过无效行 ${resBody.skipped_rows} 行）`);
        } catch (err) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = err.message;
        } finally {
          uploadBtn.disabled = false;
        }
      },
    }, '开始导入并更新看板');

    openModal({
      title: '📥 导入创作者中心原生作品报表',
      subtitle: '零插件过渡方案：支持抖音 / 视频号 / 快手 / 小红书导出的 .xlsx 与 .csv',
      bodyNodes: [
        h('div', { className: 'eh-callout blue' },
          '自动识别各平台原生表头（作品名称、发布时间、播放/阅读量、完播率、5s完播率、封面点击率、点赞/评论/收藏/分享/推荐、直接涨粉），重复上传同一时段报表自动幂等覆盖更新。'),
        h('label', { className: 'eh-field' }, h('span', null, '目标发布账号 *'), acctSel),
        h('div', { className: 'eh-form-grid' },
          h('label', { className: 'eh-field' }, h('span', null, '选择报表文件 (.xlsx / .csv) *'), fileIn),
          h('label', { className: 'eh-field' }, h('span', null, '同步当前粉丝总数 (选填)'), folIn),
        ),
        msgEl,
      ],
      footNodes: [
        h('button', { type: 'button', className: 'eh-btn', onclick: closeModal }, '取消'),
        uploadBtn,
      ],
    });
  }

  async function openExportReportModal() {
    const isFunnel = mState.activeTab === 'funnel';
    const selectedDims = new Set(['overview', 'org', 'platform', 'account', 'content']);
    const previewArea = h('textarea', { className: 'eh-textarea', rows: 12, readOnly: true, value: '正在生成经营数据简报…' });
    const msgEl = h('p', { className: 'eh-status' });
    let latestCsv = '';
    let latestMeta = null;

    const refreshPreview = async () => {
      const qs = buildMatrixQueryParams(isFunnel);
      if (isFunnel) funnel.applyExportFilter(qs);
      else qs.set('dims', [...selectedDims].join(','));
      previewArea.value = '正在按所选维度刷新简报…';
      try {
        const res = await api(`/desk/matrix-dashboard${isFunnel ? '/funnel' : ''}/export?${qs}`);
        latestMeta = res;
        latestCsv = res.csv_content || '';
        previewArea.value = res.briefing_text || '';
        msgEl.className = 'eh-status';
        msgEl.textContent = `涵盖 ${res.account_count} 个账号、${res.content_count} 篇作品（已自动过滤私密测试笔记并对 CSV 做防公式注入加固）`;
      } catch (err) {
        msgEl.className = 'eh-status error';
        msgEl.textContent = err.message;
      }
    };

    const dimLabels = [
      ['overview', '整体大盘汇总'],
      ['org', '分机构业绩排行'],
      ['platform', '分平台渠道表现'],
      ['account', 'TOP3标杆与异常预警'],
      ['content', '视频/图文爆款峰值'],
    ];

    const checksRow = h('div', { className: 'eh-chip-group' },
      ...dimLabels.map(([code, lbl]) => {
        const btn = h('button', {
          type: 'button',
          className: 'eh-chip selected indigo',
          onclick: () => {
            if (selectedDims.has(code)) {
              if (selectedDims.size === 1) return;
              selectedDims.delete(code);
              btn.classList.remove('selected', 'indigo');
            } else {
              selectedDims.add(code);
              btn.classList.add('selected', 'indigo');
            }
            void refreshPreview();
          },
        }, `✓ ${lbl}`);
        return btn;
      }),
    );

    const copyBtn = h('button', {
      type: 'button',
      className: 'eh-btn indigo',
      onclick: async () => {
        try {
          await navigator.clipboard.writeText(previewArea.value);
          msgEl.className = 'eh-status';
          msgEl.textContent = '✓ 已复制文字简报，可直接粘贴发送至企业微信、飞书或汇报邮件';
        } catch {
          previewArea.select();
          document.execCommand('copy');
          msgEl.textContent = '✓ 已复制简报内容';
        }
      },
    }, '📋 一键复制汇报简报');

    const csvBtn = h('button', {
      type: 'button',
      className: 'eh-btn primary',
      onclick: () => {
        if (!latestCsv) return;
        const blob = new Blob([latestCsv], { type: 'text/csv;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = h('a', {
          href: url,
          download: `AIMCN${isFunnel ? '数据漏斗' : '矩阵报表'}_${latestMeta?.scope_name || '汇总'}_${new Date().toISOString().slice(0, 10)}.csv`,
        });
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 2000);
      },
    }, '📊 下载 Excel 明细 (.csv)');

    openModal({
      title: isFunnel ? '导出漏斗经营简报与 CSV' : '📤 导出多维经营简报与 Excel 明细',
      subtitle: '同时满足领导群文字汇报与运营团队表格深度交叉分析',
      bodyNodes: [
        isFunnel ? h('div', { className: 'eh-status' }, '跟随当前筛选，CSV 包含汇总、机构、平台和账号明细。')
          : h('div', { className: 'eh-field' }, h('span', null, '点选纳入文字简报的汇报模块：'), checksRow),
        previewArea,
        msgEl,
      ],
      footNodes: [
        h('button', { type: 'button', className: 'eh-btn', onclick: closeModal }, '关闭'),
        copyBtn,
        csvBtn,
      ],
    });

    await refreshPreview();
  }

  /* ============================================================================
   * MODULE 2: 火种工坊 (#spark-studio)
   * ========================================================================== */

  async function loadSparkStudio(feedback = '') {
    const req = ++sState.reqId;
    const statusEl = $('eh-spark-status');
    if (statusEl) {
      statusEl.className = 'eh-status';
      statusEl.textContent = '正在加载火种工坊…';
    }
    try {
      const qs = new URLSearchParams({
        kind: sState.kind,
        platform: sState.platform,
        status: sState.status,
      });
      if (sState.query.trim()) qs.set('q', sState.query.trim());
      const data = await api(`/desk/sparks?${qs}`);
      if (req !== sState.reqId) return;
      sState.data = data;
      renderSparkStudio(feedback);
      if (sState.activeSparkId) {
        const refreshed = data.items.find(it => it.id === sState.activeSparkId);
        if (refreshed) openSparkDetailDrawer(refreshed);
      }
    } catch (err) {
      if (req !== sState.reqId) return;
      if (statusEl) {
        statusEl.className = 'eh-status error';
        statusEl.textContent = err.message;
      }
    }
  }

  function renderSparkStudio(feedback = '') {
    const root = $('eh-spark-root');
    if (!root || !sState.data) return;
    const { counts, items } = sState.data;

    const statusEl = $('eh-spark-status');
    if (statusEl) {
      statusEl.className = 'eh-status';
      statusEl.textContent = feedback || `团队共沉淀 ${counts.all || 0} 枚灵感火种（好作品拆解 ${counts.work || 0} · 原创好点子 ${counts.idea || 0}）`;
    }

    const hero = h('div', { className: 'eh-spark-hero' },
      h('div', { style: { maxWidth: '620px' } },
        h('div', { style: { display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '6px' } },
          h('span', { className: 'eh-sub-pill orange' }, '🔥 灵感共创与归因闭环'),
          h('span', { style: { fontSize: '12px', color: '#9a3412', fontWeight: '600' } }, 'GLM-4.7 一键智能拆解 · 1键转创作初稿 · 真实作品流量归因'),
        ),
        h('h2', { style: { margin: 0, fontSize: '19px', fontWeight: '800', color: '#431407' } }, '发现全网对标爆款，随时捕捉一闪而过的好点子'),
        h('p', { style: { margin: '5px 0 0', fontSize: '12.5px', color: '#7c2d12' } },
          '粘贴外部爆款分享口令或自有高表现作品即可提炼爆因；沉淀的点子可直接派发至「创作与复盘」生成初稿，并在发布后绑定真实流量验证。'),
      ),
      h('div', { className: 'eh-actions' },
        h('button', { type: 'button', className: 'eh-btn orange', onclick: () => openCreateWorkSparkModal() }, '🔥 拆解好作品'),
        h('button', { type: 'button', className: 'eh-btn dark', onclick: () => openCreateIdeaSparkModal() }, '💡 记录好点子'),
      ),
    );

    const filterBar = h('div', { className: 'eh-filter-card' },
      h('div', { className: 'eh-filter-row' },
        h('div', { className: 'eh-seg' },
          ...[['all', `全部火种 (${counts.all || 0})`], ['work', `🔥 好作品拆解 (${counts.work || 0})`], ['idea', `💡 原创好点子 (${counts.idea || 0})`]].map(([k, lbl]) => h('button', {
            type: 'button',
            'aria-pressed': String(sState.kind === k),
            onclick: () => { sState.kind = k; void loadSparkStudio(); },
          }, lbl)),
        ),
        h('div', { className: 'eh-filter-group' },
          h('select', {
            className: 'eh-select',
            onchange: evt => { sState.platform = evt.target.value; void loadSparkStudio(); },
          },
            h('option', { value: 'all', selected: sState.platform === 'all' }, '全部适用平台'),
            ...['抖音', '小红书', '微信视频号', '快手', '全平台通用'].map(p => h('option', { value: p, selected: sState.platform === p }, p)),
          ),
          h('select', {
            className: 'eh-select',
            onchange: evt => { sState.status = evt.target.value; void loadSparkStudio(); },
          },
            h('option', { value: 'all', selected: sState.status === 'all' }, '全部推进状态'),
            ...['待采用', '已排期拍摄', '已产出验证'].map(st => h('option', { value: st, selected: sState.status === st }, st)),
          ),
          h('input', {
            type: 'search',
            className: 'eh-input',
            placeholder: '搜索标题 / 标签 / 爆因…',
            value: sState.query,
            onchange: evt => { sState.query = evt.target.value; void loadSparkStudio(); },
          }),
        ),
      ),
    );

    const grid = items.length === 0
      ? h('div', { className: 'eh-card eh-empty' }, '当前筛选下还没有火种记录，点击上方「🔥 拆解好作品」或「💡 记录好点子」开启团队第一枚火种！')
      : h('div', { className: 'eh-spark-grid' }, ...items.map(renderSparkCard));

    root.replaceChildren(hero, filterBar, grid);
  }

  function renderSparkCard(item) {
    const isWork = item.kind === 'work';
    const stClass = item.status === '已产出验证' ? 'st-growth' : item.status === '已排期拍摄' ? 'st-pending' : 'st-stable';

    let bodySection;
    if (isWork) {
      const mList = Object.values(item.metrics || {}).filter(Boolean);
      bodySection = h('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px' } },
        mList.length ? h('div', { className: 'eh-chip-group' },
          ...mList.slice(0, 3).map(v => h('span', { className: 'eh-badge st-stable eh-num' }, v)),
        ) : null,
        h('div', { className: 'eh-spark-box' },
          item.strengths ? h('div', null, h('strong', { style: { color: '#059669' } }, '亮点：'), item.strengths.slice(0, 72)) : null,
          item.viral_reason ? h('div', { style: { marginTop: '3px' } }, h('strong', { style: { color: '#ea580c' } }, '爆因：'), item.viral_reason.slice(0, 72)) : null,
        ),
      );
    } else {
      const tags = [...(item.directions || []), ...(item.hooks || [])];
      bodySection = h('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px' } },
        tags.length ? h('div', { className: 'eh-chip-group' },
          ...tags.slice(0, 4).map(t => h('span', { className: 'eh-badge type-video' }, `#${t}`)),
        ) : null,
        h('div', { className: 'eh-spark-box' }, (item.description || '').slice(0, 110)),
      );
    }

    const linkedBanner = item.linked_work
      ? h('div', { className: 'eh-spark-attr' },
        `✅ 已验证产出：《${item.linked_work.title.slice(0, 18)}》 · 流量 ${fmtNum(item.linked_work.views)} · 涨粉 ${fmtSigned(item.linked_work.followers_gained)}`)
      : null;

    return h('article', {
      className: 'eh-spark-card',
      onclick: () => openSparkDetailDrawer(item),
    },
      h('div', { style: { display: 'flex', flexDirection: 'column', gap: '9px' } },
        h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' } },
          h('div', { style: { display: 'flex', gap: '5px', flexWrap: 'wrap' } },
            h('span', { className: `eh-badge ${isWork ? 'st-drop' : 'type-video'}` }, isWork ? '🔥 爆款拆解' : '💡 原创点子'),
            h('span', { className: 'eh-badge st-stable' }, `${item.platform} · ${item.format || item.content_type}`),
          ),
          h('span', { className: `eh-badge ${stClass}` }, item.status),
        ),
        h('h3', { className: 'eh-spark-title' }, item.title),
        bodySection,
        linkedBanner,
      ),
      h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', paddingTop: '8px', borderTop: '1px solid #f1f5f9', fontSize: '11.5px', color: '#64748b' } },
        h('span', null, `${item.author} (${item.author_org}) · 💬 ${item.comments?.length || 0}`),
        h('button', {
          type: 'button',
          className: `eh-btn sm${item.voted ? ' orange' : ''}`,
          onclick: async evt => {
            evt.stopPropagation();
            try {
              await api(`/desk/sparks/${item.id}/vote`, 'POST');
              await loadSparkStudio();
            } catch (err) {
              $('eh-spark-status').textContent = err.message;
            }
          },
        }, `🔥 ${item.votes}`),
      ),
    );
  }

  function openCreateWorkSparkModal(prefillWork = null) {
    const safePrefill = prefillWork && !prefillWork.owner_only ? prefillWork : null;
    const cleanPrefillUrl = safePrefill ? stripSensitiveUrlParams(safePrefill.public_url) : '';
    let curPlatform = safePrefill ? safePrefill.platform_label : '抖音';
    const rawIn = h('textarea', {
      className: 'eh-textarea',
      rows: 3,
      placeholder: '直接粘贴抖音 / 小红书 / 视频号 / 快手分享口令、链接或作品标题文案，点击右侧「⚡ AI 智能拆解」自动提取…',
      value: safePrefill ? (cleanPrefillUrl || safePrefill.title) : '',
    });
    const parseNotice = h('div', { className: 'eh-callout blue', hidden: true });

    const platSel = h('select', { className: 'eh-select' },
      ...['抖音', '小红书', '微信视频号', '快手'].map(p => h('option', { value: p, selected: p === curPlatform }, p)),
    );
    const typeSel = h('select', { className: 'eh-select' },
      h('option', { value: '视频', selected: !safePrefill || safePrefill.content_type === 'video' }, '视频'),
      h('option', { value: '图文', selected: safePrefill?.content_type === 'image_text' }, '图文'),
    );
    const titleIn = h('input', { type: 'text', className: 'eh-input', placeholder: '对标作品标题或核心主题 *', value: safePrefill?.title || '' });
    const urlIn = h('input', { type: 'url', className: 'eh-input', placeholder: 'https://... 原作品链接（选填）', value: cleanPrefillUrl });

    const metricInputs = {
      m1: h('input', { type: 'text', className: 'eh-input', value: safePrefill ? fmtNum(safePrefill.views) : '' }),
      m2: h('input', { type: 'text', className: 'eh-input', value: safePrefill ? fmtNum(safePrefill.likes + safePrefill.collects) : '' }),
      m3: h('input', { type: 'text', className: 'eh-input', value: safePrefill?.ctr_pct ? fmtPct(safePrefill.ctr_pct, 1) : (safePrefill?.completion_rate_pct ? fmtPct(safePrefill.completion_rate_pct, 1) : '') }),
      m4: h('input', { type: 'text', className: 'eh-input', value: safePrefill ? fmtNum(safePrefill.comments + safePrefill.shares) : '' }),
    };
    const metricsGrid = h('div', { className: 'eh-form-grid' });

    const syncMetricFields = () => {
      const defs = SPARK_METRIC_DEFS[platSel.value] || SPARK_METRIC_DEFS['抖音'];
      metricsGrid.replaceChildren(...defs.map(d => {
        metricInputs[d.key].placeholder = d.ph;
        return h('label', { className: 'eh-field' }, h('span', null, d.label), metricInputs[d.key]);
      }));
    };
    platSel.addEventListener('change', syncMetricFields);
    syncMetricFields();

    const strengthsIn = h('textarea', { className: 'eh-textarea', rows: 2, placeholder: '这支作品好在哪里？（如：前3秒反常识数字开场、封面大字对比强烈）' });
    const viralIn = h('textarea', { className: 'eh-textarea', rows: 2, placeholder: '为什么能火？（戳中了哪类人群的焦虑/痛点/社交转发欲？）' });
    const takeawayIn = h('textarea', { className: 'eh-textarea', rows: 2, placeholder: '我们团队账号怎么借鉴复用？（可迁移的句式、结构或选题切口）' });

    const tagOpts = sState.data?.tag_options || {};
    const makeQuickAppendChips = (items, targetTextarea) => h('div', { className: 'eh-chip-group', style: { marginBottom: '4px' } },
      ...(items || []).map(tag => h('button', {
        type: 'button',
        className: 'eh-chip',
        onclick: () => {
          const cur = targetTextarea.value.trim();
          if (!cur.includes(tag)) targetTextarea.value = cur ? `${cur}；${tag}` : tag;
        },
      }, `+ ${tag}`)),
    );

    const parseBtn = h('button', {
      type: 'button',
      className: 'eh-btn indigo',
      onclick: async () => {
        if (!rawIn.value.trim()) {
          parseNotice.hidden = false;
          parseNotice.textContent = '请先粘贴作品分享链接、口令或标题文案';
          return;
        }
        parseBtn.disabled = true;
        parseBtn.textContent = '⏳ GLM-4.7 拆解中…';
        try {
          const res = await api('/desk/sparks/parse', 'POST', {
            raw_text: rawIn.value.trim(),
            platform: platSel.value,
          });
          if (res.platform && ['抖音', '小红书', '微信视频号', '快手'].includes(res.platform)) {
            platSel.value = res.platform;
            syncMetricFields();
          }
          if (res.content_type) typeSel.value = res.content_type;
          if (res.title) titleIn.value = res.title;
          if (res.source_url) urlIn.value = res.source_url;
          for (const k of ['m1', 'm2', 'm3', 'm4']) {
            if (res.metrics?.[k]) metricInputs[k].value = res.metrics[k];
          }
          if (res.strengths) strengthsIn.value = res.strengths;
          if (res.viral_reason) viralIn.value = res.viral_reason;
          if (res.takeaway) takeawayIn.value = res.takeaway;
          parseNotice.hidden = false;
          parseNotice.textContent = `✨ ${res.notice}`;
        } catch (err) {
          parseNotice.hidden = false;
          parseNotice.textContent = err.message;
        } finally {
          parseBtn.disabled = false;
          parseBtn.textContent = '⚡ AI 智能解析';
        }
      },
    }, '⚡ AI 智能解析');

    const msgEl = h('p', { className: 'eh-status' });
    const saveBtn = h('button', {
      type: 'button',
      className: 'eh-btn orange',
      onclick: async () => {
        if (!titleIn.value.trim()) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = '请填写作品标题或核心主题';
          return;
        }
        if (!strengthsIn.value.trim() && !viralIn.value.trim()) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = '请至少填写一项亮点优势或火爆原因';
          return;
        }
        saveBtn.disabled = true;
        try {
          await api('/desk/sparks', 'POST', {
            kind: 'work',
            title: titleIn.value.trim(),
            platform: platSel.value,
            content_type: typeSel.value,
            format: typeSel.value,
            source_url: urlIn.value.trim(),
            metrics: {
              m1: metricInputs.m1.value.trim(),
              m2: metricInputs.m2.value.trim(),
              m3: metricInputs.m3.value.trim(),
              m4: metricInputs.m4.value.trim(),
            },
            strengths: strengthsIn.value.trim(),
            viral_reason: viralIn.value.trim(),
            takeaway: takeawayIn.value.trim(),
            linked_account_id: prefillWork && !prefillWork.owner_only ? prefillWork.account_id : null,
            linked_work_uid: prefillWork && !prefillWork.owner_only ? prefillWork.work_uid : null,
            status: prefillWork && !prefillWork.owner_only ? '已产出验证' : '待采用',
          });
          closeModal();
          if (location.hash !== '#spark-studio') location.hash = '#spark-studio';
          await loadSparkStudio('已将爆款拆解沉淀至火种工坊 🔥');
        } catch (err) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = err.message;
        } finally {
          saveBtn.disabled = false;
        }
      },
    }, '发布至火种工坊');

    openModal({
      title: '🔥 拆解全网/自有好作品',
      subtitle: '真实提取公开信息 + GLM-4.7 提炼爆款基因（绝不伪造外部私密后台 CTR/完播）',
      bodyNodes: [
        h('div', { className: 'eh-spark-box' },
          h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' } },
            h('strong', null, '一键粘贴分享口令 / 链接智能拆解'),
            parseBtn,
          ),
          rawIn,
        ),
        parseNotice,
        h('div', { className: 'eh-form-grid' },
          h('label', { className: 'eh-field' }, h('span', null, '来源平台'), platSel),
          h('label', { className: 'eh-field' }, h('span', null, '内容载体'), typeSel),
          h('label', { className: 'eh-field' }, h('span', null, '作品标题 / 主题 *'), titleIn),
          h('label', { className: 'eh-field' }, h('span', null, '原链接 (选填)'), urlIn),
        ),
        metricsGrid,
        h('div', { className: 'eh-field' },
          h('span', null, '亮点与优势拆解 *（可点选快捷标签）'),
          makeQuickAppendChips(tagOpts.strengths, strengthsIn),
          strengthsIn,
        ),
        h('div', { className: 'eh-field' },
          h('span', null, '火爆原因分析 *'),
          makeQuickAppendChips(tagOpts.virals, viralIn),
          viralIn,
        ),
        h('label', { className: 'eh-field' }, h('span', null, '团队可复用打法建议'), takeawayIn),
        msgEl,
      ],
      footNodes: [
        h('button', { type: 'button', className: 'eh-btn', onclick: closeModal }, '取消'),
        saveBtn,
      ],
    });
  }

  function openCreateIdeaSparkModal() {
    const tagOpts = sState.data?.tag_options || { formats: [], directions: [], hooks: [] };
    let chosenPlat = '小红书';
    let chosenFormat = tagOpts.formats?.[0] || '短视频';
    const selectedDirs = new Set();
    const selectedHooks = new Set();

    const titleIn = h('input', { type: 'text', className: 'eh-input', placeholder: '一句话概括你的好点子标题 *' });
    const descIn = h('textarea', { className: 'eh-textarea', rows: 4, placeholder: '展开写写前 3 秒钩子画面、核心反转或脚本大纲 *' });
    const msgEl = h('p', { className: 'eh-status' });

    const platChipsWrap = h('div', { className: 'eh-chip-group' });
    const renderPlatChips = () => {
      platChipsWrap.replaceChildren(...['抖音', '小红书', '微信视频号', '快手', '全平台通用'].map(p => h('button', {
        type: 'button',
        className: `eh-chip${chosenPlat === p ? ' selected' : ''}`,
        onclick: () => { chosenPlat = p; renderPlatChips(); },
      }, p)));
    };
    renderPlatChips();

    const buildSelectableTagGroup = (category, initialList, multiSelect, selectedSet, getSingle, setSingle) => {
      const list = [...(initialList || [])];
      const wrap = h('div', { className: 'eh-chip-group' });
      const draw = () => {
        wrap.replaceChildren(
          ...list.map(lbl => {
            const active = multiSelect ? selectedSet.has(lbl) : getSingle() === lbl;
            return h('button', {
              type: 'button',
              className: `eh-chip${active ? ' selected indigo' : ''}`,
              onclick: () => {
                if (multiSelect) {
                  if (selectedSet.has(lbl)) selectedSet.delete(lbl);
                  else selectedSet.add(lbl);
                } else {
                  setSingle(lbl);
                }
                draw();
              },
            }, lbl);
          }),
          h('button', {
            type: 'button',
            className: 'eh-chip',
            style: { borderStyle: 'dashed' },
            onclick: async () => {
              const custom = window.prompt('输入新增自定义标签（最多 24 字，保存后全团队可复用）：');
              if (!custom || !custom.trim()) return;
              const clean = custom.trim().slice(0, 24);
              try {
                await api('/desk/sparks/tags', 'POST', { category, tag: clean });
                if (!list.includes(clean)) list.push(clean);
                if (multiSelect) selectedSet.add(clean);
                else setSingle(clean);
                draw();
              } catch (err) {
                msgEl.className = 'eh-status error';
                msgEl.textContent = err.message;
              }
            },
          }, '+ 自定义标签'),
        );
      };
      draw();
      return wrap;
    };

    const formatWrap = buildSelectableTagGroup('formats', tagOpts.formats, false, null, () => chosenFormat, v => { chosenFormat = v; });
    const dirWrap = buildSelectableTagGroup('directions', tagOpts.directions, true, selectedDirs);
    const hookWrap = buildSelectableTagGroup('hooks', tagOpts.hooks, true, selectedHooks);

    const saveBtn = h('button', {
      type: 'button',
      className: 'eh-btn dark',
      onclick: async () => {
        if (!titleIn.value.trim() || !descIn.value.trim()) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = '请填写点子标题与核心构思描述';
          return;
        }
        saveBtn.disabled = true;
        try {
          const isImg = /图文|卡片|漫画/.test(chosenFormat);
          await api('/desk/sparks', 'POST', {
            kind: 'idea',
            title: titleIn.value.trim(),
            platform: chosenPlat,
            content_type: isImg ? '图文' : '视频',
            format: chosenFormat,
            directions: [...selectedDirs],
            hooks: [...selectedHooks],
            description: descIn.value.trim(),
          });
          closeModal();
          await loadSparkStudio('已将原创好点子收入火种工坊 💡');
        } catch (err) {
          msgEl.className = 'eh-status error';
          msgEl.textContent = err.message;
        } finally {
          saveBtn.disabled = false;
        }
      },
    }, '保存好点子');

    openModal({
      title: '💡 点选标签 · 快速记录原创好点子',
      subtitle: '支持沉淀团队共享自定义标签，入库后可一键流转创作台生成初稿',
      bodyNodes: [
        h('label', { className: 'eh-field' }, h('span', null, '点子标题 *'), titleIn),
        h('div', { className: 'eh-field' }, h('span', null, '1. 适用首发平台'), platChipsWrap),
        h('div', { className: 'eh-field' }, h('span', null, '2. 展现形式（可新增自定义）'), formatWrap),
        h('div', { className: 'eh-field' }, h('span', null, '3. 选题切入方向（可多选）'), dirWrap),
        h('div', { className: 'eh-field' }, h('span', null, '4. 预期爆点与情绪钩子（可多选）'), hookWrap),
        h('label', { className: 'eh-field' }, h('span', null, '5. 前3秒画面钩子与核心脚本构思 *'), descIn),
        msgEl,
      ],
      footNodes: [
        h('button', { type: 'button', className: 'eh-btn', onclick: closeModal }, '取消'),
        saveBtn,
      ],
    });
  }

  function openSparkDetailDrawer(item) {
    sState.activeSparkId = item.id;
    const isWork = item.kind === 'work';
    const candidateAccounts = sState.data?.candidate_accounts || [];
    const candidateWorks = sState.data?.candidate_works || [];
    const drawerMsg = h('p', { className: 'eh-status' });

    // Status pills
    const statusRow = h('div', { className: 'eh-chip-group' },
      ...['待采用', '已排期拍摄', '已产出验证'].map(st => h('button', {
        type: 'button',
        disabled: !item.can_edit,
        className: `eh-chip${item.status === st ? ' selected' : ''}`,
        onclick: async () => {
          if (item.status === st) return;
          try {
            await api(`/desk/sparks/${item.id}`, 'PUT', { status: st });
            await loadSparkStudio(`火种状态已更新为「${st}」`);
          } catch (err) {
            drawerMsg.className = 'eh-status error';
            drawerMsg.textContent = err.message;
          }
        },
      }, st)),
    );

    // Handoff to Creator Desk box
    const handoffAcctSel = h('select', { className: 'eh-select', style: { flex: '1' } },
      ...candidateAccounts.map(a => h('option', { value: String(a.id) }, `[${a.platform_label}] ${a.name} (${a.org})`)),
    );
    const handoffBox = candidateAccounts.length ? h('div', { className: 'eh-spark-box', style: { background: '#eef2ff', borderColor: '#c7d2fe' } },
      h('div', { style: { fontWeight: '700', color: '#312e81', marginBottom: '6px' } }, '🚀 一键流转至创作工作台建稿'),
      h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap' } },
        handoffAcctSel,
        h('button', {
          type: 'button',
          className: 'eh-btn indigo sm',
          onclick: async evt => {
            const btn = evt.currentTarget;
            btn.disabled = true;
            drawerMsg.className = 'eh-status';
            drawerMsg.textContent = '正在认领火种并生成创作初稿…';
            try {
              const res = await api(`/desk/sparks/${item.id}/handoff`, 'POST', {
                publishing_account_id: Number(handoffAcctSel.value),
                content_type: item.content_type === '图文' ? 'image_text' : 'video_monologue',
                kind: 'monologue',
              });
              closeDrawer();
              if (res.track && state.track !== res.track) {
                state.track = res.track;
                renderTrack();
              }
              location.hash = '#creator-desk';
              await editorialDesk.load();
              const card = res.choice_id ? $('desk-choices')?.querySelector(`[data-choice="${res.choice_id}"]`) : null;
              if (card) {
                for (const d of card.querySelectorAll('details')) d.open = true;
                card.scrollIntoView({ behavior: 'smooth', block: 'start' });
              }
            } catch (err) {
              drawerMsg.className = 'eh-status error';
              drawerMsg.textContent = err.message;
            } finally {
              btn.disabled = false;
            }
          },
        }, '生成初稿并跳转 →'),
      ),
    ) : null;

    // Work Attribution Binding box
    const workSel = h('select', { className: 'eh-select', style: { flex: '1', maxWidth: '100%' } },
      h('option', { value: '' }, item.linked_work ? `当前已绑定：《${item.linked_work.title.slice(0, 22)}》` : '选择已同步的矩阵作品进行效果归因…'),
      ...candidateWorks.map(w => h('option', {
        value: `${w.account_id}::${w.work_uid}`,
        selected: item.linked_account_id === w.account_id && item.linked_work_uid === w.work_uid,
      }, `[${w.platform_label}·${w.account_name}] ${w.title.slice(0, 22)} (流量 ${fmtNum(w.views)})`)),
    );
    const bindBox = item.can_edit && candidateWorks.length ? h('div', { className: 'eh-spark-box' },
      h('div', { style: { fontWeight: '700', marginBottom: '6px' } }, '🔗 关联已发布作品验证效果（打通归因漏斗）'),
      h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap' } },
        workSel,
        h('button', {
          type: 'button',
          className: 'eh-btn sm emerald',
          onclick: async () => {
            if (!workSel.value) return;
            const [aid, ...rest] = workSel.value.split('::');
            const wuid = rest.join('::');
            try {
              await api(`/desk/sparks/${item.id}`, 'PUT', {
                linked_account_id: Number(aid),
                linked_work_uid: wuid,
                status: '已产出验证',
              });
              await loadSparkStudio('已绑定真实作品归因数据 ✓');
            } catch (err) {
              drawerMsg.className = 'eh-status error';
              drawerMsg.textContent = err.message;
            }
          },
        }, '绑定归因'),
      ),
    ) : null;

    // Editable content container
    const editWrap = h('div', { hidden: true, className: 'eh-spark-box', style: { display: 'flex', flexDirection: 'column', gap: '8px' } });
    const eTitle = h('input', { type: 'text', className: 'eh-input', value: item.title });
    const eStrengths = h('textarea', { className: 'eh-textarea', rows: 2, value: item.strengths || '' });
    const eViral = h('textarea', { className: 'eh-textarea', rows: 2, value: item.viral_reason || '' });
    const eTakeaway = h('textarea', { className: 'eh-textarea', rows: 2, value: item.takeaway || '' });
    const eDesc = h('textarea', { className: 'eh-textarea', rows: 3, value: item.description || '' });

    editWrap.append(
      h('label', { className: 'eh-field' }, h('span', null, '标题'), eTitle),
      ...(isWork
        ? [
          h('label', { className: 'eh-field' }, h('span', null, '亮点优势'), eStrengths),
          h('label', { className: 'eh-field' }, h('span', null, '火爆原因'), eViral),
          h('label', { className: 'eh-field' }, h('span', null, '可复用建议'), eTakeaway),
        ]
        : [h('label', { className: 'eh-field' }, h('span', null, '点子构思与脚本钩子'), eDesc)]),
      h('div', { style: { display: 'flex', justifyContent: 'flex-end', gap: '6px' } },
        h('button', { type: 'button', className: 'eh-btn sm', onclick: () => { editWrap.hidden = true; } }, '取消'),
        h('button', {
          type: 'button',
          className: 'eh-btn sm primary',
          onclick: async () => {
            try {
              await api(`/desk/sparks/${item.id}`, 'PUT', {
                title: eTitle.value.trim(),
                strengths: eStrengths.value.trim(),
                viral_reason: eViral.value.trim(),
                takeaway: eTakeaway.value.trim(),
                description: eDesc.value.trim(),
              });
              await loadSparkStudio('已保存火种修改');
            } catch (err) {
              drawerMsg.className = 'eh-status error';
              drawerMsg.textContent = err.message;
            }
          },
        }, '保存修改'),
      ),
    );

    // Comments area
    const commentIn = h('input', { type: 'text', className: 'eh-input', style: { flex: '1' }, placeholder: '补充你的改编角度、拍摄建议或复盘反馈…' });
    const commentsSection = h('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px', paddingTop: '8px', borderTop: '1px solid #e2e8f0' } },
      h('strong', { style: { fontSize: '13px' } }, `💬 团队共创讨论 (${item.comments?.length || 0})`),
      ...(item.comments || []).map(c => h('div', { className: 'eh-spark-box' },
        h('div', { style: { display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: '#64748b', marginBottom: '3px' } },
          h('strong', { style: { color: '#334155' } }, `${c.author || ''} (${c.author_org || '总部'})`),
          h('span', null, (c.created_at || '').slice(5, 16).replace('T', ' ')),
        ),
        h('div', null, c.body),
      )),
      h('div', { style: { display: 'flex', gap: '8px' } },
        commentIn,
        h('button', {
          type: 'button',
          className: 'eh-btn sm dark',
          onclick: async () => {
            if (!commentIn.value.trim()) return;
            try {
              await api(`/desk/sparks/${item.id}/comments`, 'POST', { body: commentIn.value.trim() });
              commentIn.value = '';
              await loadSparkStudio();
            } catch (err) {
              drawerMsg.className = 'eh-status error';
              drawerMsg.textContent = err.message;
            }
          },
        }, '发送'),
      ),
    );

    const detailReadView = isWork
      ? h('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
        Object.values(item.metrics || {}).some(Boolean) ? h('div', { className: 'eh-chip-group' },
          ...Object.values(item.metrics).filter(Boolean).map(v => h('span', { className: 'eh-badge st-stable eh-num' }, v)),
        ) : null,
        item.strengths ? h('div', { className: 'eh-spark-box' }, h('strong', { style: { color: '#059669' } }, '✨ 作品亮点优势：\n'), item.strengths) : null,
        item.viral_reason ? h('div', { className: 'eh-spark-box' }, h('strong', { style: { color: '#ea580c' } }, '🔥 火爆原因拆解：\n'), item.viral_reason) : null,
        item.takeaway ? h('div', { className: 'eh-spark-box' }, h('strong', { style: { color: '#4f46e5' } }, '🎯 团队可借鉴打法：\n'), item.takeaway) : null,
      )
      : h('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
        h('div', { className: 'eh-chip-group' },
          ...(item.directions || []).map(d => h('span', { className: 'eh-badge type-video' }, `方向：${d}`)),
          ...(item.hooks || []).map(hk => h('span', { className: 'eh-badge st-drop' }, `爆点：${hk}`)),
        ),
        h('div', { className: 'eh-spark-box', style: { whiteSpace: 'pre-wrap' } }, item.description),
      );

    openDrawer({
      title: item.title,
      subtitle: `${isWork ? '🔥 爆款拆解' : '💡 原创好点子'} · ${item.platform} · 由 ${item.author} (${item.author_org}) 发起`,
      bodyNodes: [
        h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' } },
          statusRow,
          item.can_edit ? h('button', {
            type: 'button',
            className: 'eh-btn sm',
            onclick: () => { editWrap.hidden = !editWrap.hidden; },
          }, '✏️ 编辑内容') : null,
        ),
        editWrap,
        detailReadView,
        item.linked_work ? h('div', { className: 'eh-spark-attr' },
          `✅ 关联产出：《${item.linked_work.title}》（${item.linked_work.account_name}） · 真实流量 ${fmtNum(item.linked_work.views)} · 互动 ${fmtNum(item.linked_work.interactions)} · 涨粉 ${fmtSigned(item.linked_work.followers_gained)}`) : null,
        handoffBox,
        bindBox,
        drawerMsg,
        commentsSection,
      ],
      footNodes: [
        safeHttpUrl(item.source_url) ? h('a', {
          href: safeHttpUrl(item.source_url),
          target: '_blank',
          rel: 'noopener noreferrer',
          className: 'eh-btn',
          style: { textDecoration: 'none' },
        }, '打开原参考链接 ↗') : null,
        item.can_edit ? h('button', {
          type: 'button',
          className: 'eh-btn',
          style: { color: '#e11d48' },
          onclick: async () => {
            if (!window.confirm(`确认删除火种「${item.title}」吗？`)) return;
            await api(`/desk/sparks/${item.id}`, 'DELETE');
            closeDrawer();
            await loadSparkStudio('已删除该火种记录');
          },
        }, '删除') : null,
        h('button', { type: 'button', className: 'eh-btn primary', onclick: closeDrawer }, '完成'),
      ],
    });
  }

  /* ============================================================================
   * MODULE 3: 平台洞察 (#platform-insights)
   * ========================================================================== */

  async function loadPlatformInsights() {
    const req = ++iState.reqId;
    const statusEl = $('eh-insight-status');
    if (statusEl) {
      statusEl.className = 'eh-status';
      statusEl.textContent = '正在汇总工作台真实运行埋点与归因漏斗…';
    }
    try {
      const qs = new URLSearchParams({ period: iState.period });
      if (iState.org && iState.org !== 'all') qs.set('org', iState.org);
      const data = await api(`/desk/platform-insights?${qs}`);
      if (req !== iState.reqId) return;
      iState.data = data;
      renderPlatformInsights();
    } catch (err) {
      if (req !== iState.reqId) return;
      if (statusEl) {
        statusEl.className = 'eh-status error';
        statusEl.textContent = err.message;
      }
    }
  }

  function renderPlatformInsights() {
    const root = $('eh-insight-root');
    if (!root || !iState.data) return;
    const { scope, kpis, funnel, trend, features, org_penetration, top_reused, alerts, sla_badge } = iState.data;

    const statusEl = $('eh-insight-status');
    if (statusEl) {
      statusEl.className = 'eh-status';
      statusEl.textContent = `统计口径：${scope.period_label}（${scope.start_day} 至 ${scope.end_day}） · 100% 来源于工作台真实数据库活动日志与归因表`;
    }

    const hero = h('div', { className: 'eh-insight-hero' },
      h('div', null,
        h('div', { style: { display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '6px' } },
          h('span', { className: 'eh-badge st-growth' }, `● ${sla_badge}`),
          h('span', { style: { fontSize: '12px', color: '#a5b4fc' } }, '运营中台自身采纳率、AI 效能与内容归因监控'),
        ),
        h('h2', { style: { margin: 0, fontSize: '20px', fontWeight: '800', color: '#ffffff' } }, 'AIMCN 平台产品使用与全链路效能洞察'),
      ),
      h('div', { className: 'eh-actions' },
        h('div', { className: 'eh-seg' },
          ...[['1d', '昨日(1天)'], ['7d', '近 7 天'], ['30d', '近 30 天']].map(([p, lbl]) => h('button', {
            type: 'button',
            'aria-pressed': String(iState.period === p),
            onclick: () => {
              if (iState.period === p) return;
              iState.period = p;
              void loadPlatformInsights();
            },
          }, lbl)),
        ),
        h('button', { type: 'button', className: 'eh-btn sm', onclick: () => { void loadPlatformInsights(); } }, '刷新'),
      ),
    );

    const kpiCards = [
      {
        title: '活跃创作者 / 渗透率',
        val: `${kpis.active_creators} / ${kpis.total_members} 人`,
        sub: `团队活跃渗透率 ${fmtPct(kpis.penetration_pct, 1)}`,
        tip: '本周期内产生登录、选题采纳、火种共创、建稿或数据同步行为的独立成员数 ÷ 已开通工作台成员总数。',
        cls: 'accent-indigo',
      },
      {
        title: '核心模块总调用量',
        val: fmtNum(kpis.total_calls),
        sub: `活跃成员人均 ${kpis.avg_calls_per_user} 次交互`,
        tip: '周期内 AI 热点准入筛选、火种拆解共创、初稿生成、插件同步与跨平台报表导入导出的真实累计执行次数。',
        cls: 'accent-blue',
      },
      {
        title: '热点与火种采纳率',
        val: kpis.adoption_rate_pct !== null ? fmtPct(kpis.adoption_rate_pct, 1) : '-',
        sub: '衡量 AI 推荐选题与火种对运营的实际可用度',
        tip: '同批进入排期/火种库的候选选题中，被运营手动点击「采纳锁定」或进入「已排期/已建稿/已验证」的比例。',
        cls: 'accent-emerald',
      },
      {
        title: 'AI 引擎成功率 & 耗时',
        val: kpis.llm_success_pct !== null ? fmtPct(kpis.llm_success_pct, 1) : '在线就绪',
        sub: kpis.llm_avg_latency_sec !== null ? `GLM-4.7 平均响应 ${kpis.llm_avg_latency_sec}s` : '等待新周期首次大模型调用记录',
        tip: '实时采集大模型调用观测表 desk_llm_calls 的真实 HTTP 成功率与平均端到端响应秒数。',
        cls: '',
      },
      {
        title: '7日留存 & 创作破冰率',
        val: kpis.retention_7d_pct !== null ? fmtPct(kpis.retention_7d_pct, 1) : '积累中',
        sub: `已开通成员破冰率 ${kpis.icebreak_pct !== null ? fmtPct(kpis.icebreak_pct, 1) : '暂无成员'}`,
        tip: '7日留存：7~14天前活跃的成员在近7天继续活跃的比例；创作破冰率：已开通工作台的成员中已完成选题认领或作品数据同步的比例。',
        cls: '',
      },
    ];

    const funnelColors = {
      slate: '#475569',
      indigo: '#4f46e5',
      blue: '#2563eb',
      emerald: '#059669',
      orange: '#ea580c',
    };

    const middleGrid = h('div', { className: 'eh-grid-2' },
      h('div', { className: 'eh-chart-box' },
        h('div', { className: 'eh-chart-head' },
          h('span', { className: 'eh-chart-title' }, '每日平台交互调用与有效采纳走势'),
          h('div', { className: 'eh-chart-legend' },
            h('span', null, h('i', { className: 'eh-dot', style: { background: '#6366f1' } }), '功能交互/同步(左)'),
            h('span', null, h('i', { className: 'eh-dot', style: { background: '#10b981' } }), '有效采纳/落库(右)'),
          ),
        ),
        renderBarLineSvg({
          labels: trend.labels || [],
          bars: trend.calls || [],
          lines: trend.adoptions || [],
          barColor: '#6366f1',
          lineColor: '#10b981',
        }),
      ),
      h('div', { className: 'eh-chart-box', style: { display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: '12px' } },
        h('div', null,
          h('div', { className: 'eh-chart-head' },
            h('span', { className: 'eh-chart-title' }, '全链路选题 → 创作 → 爆款归因漏斗（同批单调口径）'),
            tipBadge('严格按本周期入库的热点排期项与火种样本同批追踪 L1≥L2≥L3≥L4≥L5，杜绝跨口径倒挂。'),
          ),
          h('div', { className: 'eh-funnel-list' },
            ...(funnel.steps || []).map(st => h('div', null,
              h('div', { style: { display: 'flex', justifyContent: 'space-between', fontSize: '12px' } },
                h('span', { style: { fontWeight: '600', color: '#334155' } }, st.step),
                h('span', { className: 'eh-num', style: { fontWeight: '700' } }, `${fmtNum(st.count)} (${fmtPct(st.pct, 1)})`),
              ),
              h('div', { className: 'eh-funnel-track' },
                h('div', {
                  className: 'eh-funnel-bar',
                  style: { width: `${Math.min(100, Math.max(st.count > 0 ? 3 : 0, st.pct))}%`, background: funnelColors[st.color] || '#2563eb' },
                }),
              ),
            )),
          ),
        ),
        h('div', { className: 'eh-callout indigo', style: { fontSize: '12px' } },
          `📊 补充全盘产出对照：本周期矩阵各平台共发布并同步作品 ${funnel.total_synced_works} 篇，其中高表现达标作品（单篇流量≥1,000 或互动≥50 或涨粉≥5 或封面CTR≥10%）共 ${funnel.benchmark_synced_works} 篇。`),
      ),
    );

    const featureCard = h('div', { className: 'eh-card eh-card-pad' },
      h('div', { className: 'eh-sec-head', style: { marginBottom: '12px' } },
        h('h3', { className: 'eh-sec-title' }, '工作台各功能模块真实使用与效能明细'),
      ),
      h('div', { className: 'eh-table-wrap' },
        h('table', { className: 'eh-table' },
          h('thead', null,
            h('tr', null,
              h('th', null, '功能模块名称'),
              h('th', { className: 'num' }, '周期调用/处理量'),
              h('th', { className: 'num' }, '触达成员数'),
              h('th', { className: 'num' }, '有效采纳/转化率'),
              h('th', { className: 'num' }, '平均响应耗时'),
              h('th', { className: 'num' }, '服务成功率'),
              h('th', null, '模块定位'),
            ),
          ),
          h('tbody', null,
            ...(features || []).map(f => h('tr', null,
              h('td', { style: { fontWeight: '700' } }, f.name),
              h('td', { className: 'num', style: { fontWeight: '700' } }, fmtNum(f.calls)),
              h('td', { className: 'num' }, `${f.users} 人`),
              h('td', { className: 'num', style: { color: '#059669', fontWeight: '700' } }, f.adopt_pct !== null ? fmtPct(f.adopt_pct, 1) : '-'),
              h('td', { className: 'num' }, f.latency_str),
              h('td', { className: 'num' }, f.success_str),
              h('td', null, h('span', { className: 'eh-badge type-video' }, f.status)),
            )),
          ),
        ),
      ),
    );

    const bottomGrid = h('div', { className: 'eh-grid-3' },
      h('div', { className: 'eh-chart-box' },
        h('div', { className: 'eh-chart-title', style: { marginBottom: '10px' } }, '🏢 各机构账号 24h 数据同步鲜活度'),
        (org_penetration || []).length === 0
          ? h('div', { className: 'eh-empty' }, '暂无机构账号记录')
          : h('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
            ...org_penetration.map(o => h('div', null,
              h('div', { style: { display: 'flex', justifyContent: 'space-between', fontSize: '12px' } },
                h('span', { style: { fontWeight: '600' } }, `${o.org} (${o.synced_accounts}/${o.total_accounts}号)`),
                h('span', { style: { fontWeight: '700', color: o.rate_pct >= 75 ? '#059669' : '#d97706' } }, `${o.rate_pct}% · ${o.tag}`),
              ),
              h('div', { className: 'eh-funnel-track' },
                h('div', {
                  className: 'eh-funnel-bar',
                  style: { width: `${Math.max(4, o.rate_pct)}%`, background: o.rate_pct >= 75 ? '#10b981' : '#f59e0b' },
                }),
              ),
            )),
          ),
      ),
      h('div', { className: 'eh-chart-box' },
        h('div', { className: 'eh-chart-title', style: { marginBottom: '10px' } }, '🔥 高赞灵感火种 & 多号命中热点 TOP 5'),
        (top_reused || []).length === 0
          ? h('div', { className: 'eh-empty' }, '暂无高复用热点或火种样本')
          : h('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px' } },
            ...top_reused.map((t, idx) => h('div', { className: 'eh-spark-box' },
              h('div', { style: { display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: '#64748b' } },
                h('span', { style: { fontWeight: '700', color: '#4f46e5' } }, `TOP ${idx + 1} · ${t.source}`),
                h('span', { className: 'eh-num', style: { fontWeight: '700', color: '#0f172a' } }, `${t.uses} ${t.unit} · ${t.badge}`),
              ),
              h('div', { style: { fontWeight: '600', marginTop: '3px', color: '#0f172a' } }, t.name),
            )),
          ),
      ),
      h('div', { className: 'eh-chart-box' },
        h('div', { className: 'eh-chart-title', style: { marginBottom: '10px' } }, '🩺 系统运行与数据同步实时健康巡检'),
        h('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px' } },
          ...(alerts || []).map(al => h('div', { className: `eh-alert-item ${al.level}` },
            h('div', { style: { fontWeight: '700', marginBottom: '2px' } }, al.title),
            h('div', null, al.desc),
          )),
        ),
      ),
    );

    root.replaceChildren(
      hero,
      h('div', { className: 'eh-kpi-grid' },
        ...kpiCards.map(c => h('div', { className: `eh-kpi-card ${c.cls}` },
          h('div', { className: 'eh-kpi-top' }, h('span', null, c.title), tipBadge(c.tip)),
          h('div', { className: 'eh-kpi-val eh-num' }, c.val),
          h('div', { className: 'eh-kpi-sub' }, c.sub),
        )),
      ),
      middleGrid,
      featureCard,
      bottomGrid,
    );
  }

  /* -------------------- Router Lifecycle & Global Bindings -------------------- */

  function bindEvents() {
    $('eh-matrix-spec-btn')?.addEventListener('click', openMetricSpecModal);
    $('eh-matrix-add-acct-btn')?.addEventListener('click', openAddAccountModal);
    $('eh-matrix-import-btn')?.addEventListener('click', () => openImportReportModal());
    $('eh-matrix-export-btn')?.addEventListener('click', () => { void openExportReportModal(); });
    $('eh-matrix-refresh-btn')?.addEventListener('click', () => { void loadMatrixDashboard(); });

    $('eh-spark-refresh-btn')?.addEventListener('click', () => { void loadSparkStudio(); });

    $('eh-backdrop')?.addEventListener('click', closeDrawer);
    $('eh-drawer-close')?.addEventListener('click', closeDrawer);
    $('eh-modal-close')?.addEventListener('click', closeModal);
    $('eh-modal-wrap')?.addEventListener('click', evt => {
      if (evt.target === $('eh-modal-wrap')) closeModal();
    });

    document.addEventListener('click', () => {
      if (mState.acctPickerOpen || mState.calOpen) {
        mState.acctPickerOpen = false;
        mState.calOpen = false;
        if (activeSection === 'matrix' && mState.data) renderMatrixDashboard();
      }
    });

    document.addEventListener('keydown', evt => {
      if (evt.key === 'Escape') {
        if ($('eh-modal-wrap') && !$('eh-modal-wrap').hidden) closeModal();
        else if ($('eh-drawer') && !$('eh-drawer').hidden) closeDrawer();
      }
    });
  }

  function syncView(signedIn) {
    const isMatrix = Boolean(signedIn && location.hash === '#matrix-dashboard');
    const isSparks = Boolean(signedIn && location.hash === '#spark-studio');
    const isInsights = Boolean(signedIn && location.hash === '#platform-insights');

    if ($('matrix-dashboard')) $('matrix-dashboard').hidden = !isMatrix;
    if ($('spark-studio')) $('spark-studio').hidden = !isSparks;
    if ($('platform-insights')) $('platform-insights').hidden = !isInsights;

    $('matrix-dashboard-link')?.setAttribute('aria-current', isMatrix ? 'page' : 'false');
    $('spark-studio-link')?.setAttribute('aria-current', isSparks ? 'page' : 'false');
    $('platform-insights-link')?.setAttribute('aria-current', isInsights ? 'page' : 'false');

    const next = isMatrix ? 'matrix' : isSparks ? 'sparks' : isInsights ? 'insights' : null;
    if (next !== activeSection) {
      activeSection = next;
      closeDrawer();
      closeModal();
      hideTip();
      if (isMatrix) {
        window.scrollTo(0, 0);
        void loadMatrixDashboard();
      } else if (isSparks) {
        window.scrollTo(0, 0);
        void loadSparkStudio();
      } else if (isInsights) {
        window.scrollTo(0, 0);
        void loadPlatformInsights();
      }
    }
    return next;
  }

  function reset() {
    funnel.reset();
    mState.reqId++;
    sState.reqId++;
    iState.reqId++;
    mState.data = null;
    mState.timeRange = '30d';
    mState.startDate = '';
    mState.endDate = '';
    mState.accountId = null;
    mState.org = 'all';
    mState.simulateOrgMode = false;
    mState.platform = 'all';
    mState.contentType = 'all';
    mState.activeTab = 'platform';
    mState.acctSearch = '';
    mState.acctStatusFilter = 'all';
    mState.contentSearch = '';
    mState.contentSort = 'views';
    mState.acctPickerOpen = false;
    mState.acctPickerQuery = '';
    mState.calOpen = false;
    mState.mcnReqId++;
    mState.mcnPageData = null;
    mState.mcnLoading = false;
    mState.mcnError = '';
    mState.mcnCoverageFilter = 'all';
    mState.mcnSearch = '';
    mState.mcnSortBy = 'views';
    mState.mcnSortDir = 'desc';
    mState.mcnOffset = 0;
    mState.mcnOrgOverride = null;
    sState.data = null;
    sState.kind = 'all';
    sState.platform = 'all';
    sState.status = 'all';
    sState.query = '';
    sState.activeSparkId = null;
    iState.data = null;
    iState.period = '30d';
    iState.org = 'all';
    activeSection = null;
    closeDrawer();
    closeModal();
    hideTip();
    $('eh-matrix-root')?.replaceChildren();
    $('eh-matrix-scope-slot')?.replaceChildren();
    $('eh-spark-root')?.replaceChildren();
    $('eh-insight-root')?.replaceChildren();
    if ($('eh-matrix-status')) $('eh-matrix-status').textContent = '';
    if ($('eh-spark-status')) $('eh-spark-status').textContent = '';
    if ($('eh-insight-status')) $('eh-insight-status').textContent = '';
  }

  bindEvents();
  return { syncView, reset };
})();
