'use strict';

function createMatrixFunnel({ h, svg, openSpark, api, state, query, reload, showWork, exportReport }) {
  const path = '/desk/matrix-dashboard/funnel';
  const stages = [
    ['impressions', '曝光', 'exposure_view'],
    ['views', '观看', 'view_interaction'],
    ['interactions', '共同互动', 'interaction_follow'],
    ['followers_gained', '作品涨粉'],
  ];
  const native = {
    completion_pct: ['完播率', '%'], five_sec_pct: ['5 秒完播率', '%'], avg_watch_sec: ['平均观看', ' 秒'],
    collects: ['收藏'], recommends: ['推荐'], likes: ['点赞'], share_pct: ['分享率', '%'],
    ctr_pct: ['封面点击率', '%'], collect_pct: ['收藏率', '%'],
  };
  const fmt = (v, unit = '') => v == null ? '—' : v.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + unit;
  const stamp = v => v ? new Date(v).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hour12: false,
  }) : '未同步';
  const button = (label, onclick, className = 'eh-btn sm', disabled = false) =>
    h('button', { type: 'button', className, onclick, disabled }, label);
  const sub = (...nodes) => h('span', { className: 'mf-muted' }, ...nodes);
  const heading = (title, ...actions) => h('div', { className: 'mf-heading' },
    h('h3', null, title), ...actions);
  let request = 0;
  let order = 'views';
  let asc = false;
  let pages = new Map();
  let trail = [];

  let exportFilter = null;
  function invalidate() { request++; exportFilter = null; }
  function applyExportFilter(params) {
    if (exportFilter && exportFilter.key === params.toString()) {
      params.set('stage', exportFilter.stage);
      params.set('dimension', exportFilter.dimension);
    }
  }
  function reset() {
    invalidate();
    order = 'views';
    asc = false;
    pages.clear();
    trail = [];
  }

  function drill(changes) {
    trail.push({ org: state.org, platform: state.platform, target: { ...changes } });
    Object.assign(state, changes);
    void reload();
  }

  function back() {
    const prev = trail.pop();
    if (prev) {
      state.org = prev.org;
      state.platform = prev.platform;
    } else if (state.platform !== 'all') state.platform = 'all';
    else state.org = 'all';
    void reload();
  }

  const pct = v => v == null ? '—' : `${v.toFixed(2)}%`;
  const pp = v => v == null ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(2)} pp`;
  const decay = s => s.note || pct(s.decay_pct);
  const dimLabels = { org: '机构', platform: '平台', account: '账号', content: '作品' };
  const isAlert = s => ['critical', 'warning'].includes(s?.status);
  const badge = (step, text) => h('span', { className: `mf-badge ${step.status}` }, text || step.status_label);
  function alertLabel(check) {
    if (!check) return sub('暂无作品');
    const s = check.steps[check.selected];
    return badge(s, check.priority ? `${s.label} · ${s.status_label}` : s.status_label);
  }

  function stageShape(row, i, max) {
    const [key, name] = stages[i];
    const value = row[key];
    const colors = [['#2746ae','#386ed3'], ['#1761b7','#1087b9'], ['#007c97','#07999b'], ['#007960','#079379']];
    const [start, end] = value == null ? ['#66758a','#7d899c'] : value < 0 ? ['#a83244','#c54849'] : colors[i];
    const width = 52 + 48 * Math.sqrt(Math.abs(value || 0) / max);
    const inset = (100 - width) / 2;
    const id = `mf-gradient-${i}`;
    const shape = svg('svg', { viewBox: '0 0 100 50', preserveAspectRatio: 'none', 'aria-hidden': 'true' },
      svg('defs', {}, svg('linearGradient', { id },
        svg('stop', { offset: '0%', 'stop-color': start }), svg('stop', { offset: '100%', 'stop-color': end }))),
      svg('polygon', { points: `${inset},0 ${100-inset},0 ${96-inset},50 ${inset+4},50`, fill: `url(#${id})` }));
    const data = row.coverage[key];
    return h('div', { className: 'mf-stage', title: `${name}有效 ${data.count} / ${row.posts} 篇 · 覆盖 ${pct(data.pct)}` },
      shape, h('div', null, h('span', null, name), h('strong', { title: fmt(value) }, fmt(value))));
  }

  function comparison(steps, select) {
    const rows = Object.values(steps).map(s => {
      const aux = s.stage === 'view_follow';
      return [
        h('button', { className: 'mf-link', type: 'button', 'data-step': s.stage, onclick: () => select(s.stage) },
          s.label, aux ? ' · 辅助' : ''),
        h('b', null, pct(s.value)), aux ? '—' : decay(s), pct(s.previous_pct), pct(s.peer_pct),
        h('span', { className: s.change_pp < 0 ? 'mf-down' : s.change_pp > 0 ? 'mf-up' : '' }, pp(s.change_pp)),
        badge(s), `${fmt(s.count)} 篇 · ${pct(s.coverage_pct)}`, `${fmt(s.numerator)} / ${fmt(s.denominator)}`,
      ];
    });
    return h('section', { className: 'mf-section' },
      heading('转化效率对比', sub('选择环节查看诊断 · pp 表示百分点')),
      table(['转化环节', '本期数量比', '衰减', '上期对照', '同类参考', '环比变化', '诊断', '配对覆盖', '下游量 / 上游量'], rows),
      h('details', { className: 'mf-notes' }, h('summary', null, '如何判定异常和优先级'),
        h('p', null, '各段独立配对。上期和同类参考按本期同平台、同载体的上游量加权。上期采用对应发布周期的累计表现，同类采用权限内有效账号的中位数，机构和账号对照剔除自身。'),
        h('p', null, '有效作品不足 5 篇、覆盖不足 50% 或没有正值对照时，暂停预警。同类需至少 3 个其他有效账号。比较环节按预警等级、相对降幅、同类差距依次排序。'),
        h('p', null, '相对上期下降至少 20% 且低于同类至少 15% 为重点优化。相对下降至少 10% 或低于同类至少 15% 为需要关注。未触发预警且相对提升至少 10% 为改善。')));
  }

  function diagnosis(row, scope, check, qs, token) {
    const { steps, selected, largest, priority } = check;
    let current = selected;
    let dimension = scope.account_id ? 'content' : scope.national ? 'org' : 'account';
    let serial = 0;
    const limit = 10;
    const panel = h('aside', { className: 'mf-insight' });
    const chart = h('div', { className: 'mf-chart' });
    const attribution = h('section', { className: 'mf-section mf-attribution' });
    const actions = h('section', { className: 'mf-section' });
    const samples = h('section', { className: 'mf-section' });
    const max = Math.max(1, ...stages.map(([key]) => Math.abs(row[key] || 0)));
    stages.forEach(([key, name, step], i) => {
      chart.append(stageShape(row, i, max));
      if (!step) return;
      const s = steps[step];
      chart.append(h('button', { type: 'button', className: 'mf-connector ' + s.status,
        'data-step': step, 'aria-label': `${s.label} · ${pct(s.value)} · 衰减 ${decay(s)}`, onclick: () => select(step) },
        h('span', { className: 'mf-connector-line' },
          h('span', null, '↓ ', i === 2 ? '数量比 ' : '转化 ', h('b', null, pct(s.value))),
          h('span', null, s.note ? '' : '衰减 ', h('b', null, decay(s))),
          isAlert(s) ? badge(s) : null),
        sub(`${fmt(s.numerator)} / ${fmt(s.denominator)} · ${s.count} 篇 · 覆盖 ${pct(s.coverage_pct)}`)));
    });
    const root = h('div', { className: 'mf-analysis' },
      h('div', { className: 'mf-hero' },
        h('section', { className: 'mf-diagram' },
          heading('逐层转化与衰减', sub(largest ? `衰减最大 · ${steps[largest].label}` : '暂无可比衰减')),
          chart, sub('宽度按数量平方根缩放，仅作示意。各段单独配对，互动与涨粉的数量比不代表用户转粉率。')),
        panel),
      comparison(steps, select), attribution, actions, samples);

    function select(stage) {
      current = stage;
      root.querySelectorAll('[data-step]').forEach(el => el.setAttribute('aria-pressed', String(el.dataset.step === current)));
      void load(0);
    }

    function updateInsight(s, result) {
      const sources = result?.leaders || [];
      const intro = priority === current ? '本期优先优化' : !priority && selected === current
        ? (Object.values(steps).every(t => t.status === 'insufficient') ? '暂不判定异常' : '可比环节未触发预警') : '环节诊断';
      const comparisonText = s.change_pct == null ? '暂无可比的上期正值'
        : s.change_pct === 0 ? '与上期持平' : `较上期相对${s.change_pct < 0 ? '下降' : '提升'} ${pct(Math.abs(s.change_pct))}`;
      const evidence = result?.advice[0];
      panel.className = `mf-insight ${s.status}`;
      panel.replaceChildren(
        h('div', { className: 'mf-heading' }, sub(intro), badge(s)),
        h('h3', null, s.label),
        h('div', { className: 'mf-primary-rate' }, h('strong', null, pct(s.value)),
          h('span', null, s.stage === 'view_follow' ? `千次观看涨粉 ${fmt(row.rates.followers_per_1000.value)}` :
            s.note || `衰减 ${pct(s.decay_pct)}`)),
        h('div', { className: 'mf-ref' },
          ...[['上期对照', pct(s.previous_pct)], ['同类参考', pct(s.peer_pct)], ['环比变化', pp(s.change_pp)]]
            .map(([label, value]) => h('div', null, sub(label), h('b', null, value)))),
        sub(`${comparisonText} · 配对 ${s.count} 篇`),
        h('div', { className: 'mf-source' },
          h('b', null, `主要影响来源 · ${dimLabels[dimension]}`),
          ...(sources.length ? sources.map(r => h('div', { className: 'mf-source-item' },
            h('span', { title: r.name }, r.name), h('b', null, pct(r.contribution_pct)))) :
            [sub(result ? '没有可比较的正缺口' : '正在计算缺口贡献…')])),
        h('div', { className: 'mf-action-preview' }, h('b', null, '优先建议'),
          h('div', null, evidence?.action || '正在核对可用样本…')),
        h('div', { className: 'eh-actions' },
          button('查看归因 ↓', () => attribution.scrollIntoView({ block: 'start' }), 'eh-btn sm indigo'),
          button('查看相关作品', () => samples.scrollIntoView({ block: 'start' }))));
    }

    function sourceLink(r) {
      if (r.work) return h('div', null, workLink(r.work), sub(r.work.account_name + ' · ' + r.work.platform_label));
      if (scope.account_id || (dimension === 'org' && !scope.national)
          || (dimension === 'platform' && scope.platform === r.key)) return r.name;
      return button(r.name + ' ›', () => {
        if (dimension === 'account') {
          state.accountId = r.key;
          void reload();
        } else drill({ [dimension]: r.key });
      }, 'mf-link');
    }

    function renderAttribution(s, result) {
      const switcher = h('div', { className: 'mf-toggle' }, ...Object.entries(dimLabels).map(([id, label]) =>
        h('button', { type: 'button', 'aria-pressed': String(id === dimension), onclick: () => {
          if (id === dimension) return;
          dimension = id;
          void load(0);
        } }, '按' + label)));
      const rows = result.items.map(r => [
        sourceLink(r), pct(r.value), pct(r.previous_pct), pct(r.peer_pct), pp(r.change_pp),
        r.reference ? r.reference + (r.matched_pct < 100 ? ' · 部分可比' : '') : '—',
        r.gap == null ? '—' : r.gap < 0 ? h('span', { className: 'mf-up' }, '超出 ' + fmt(-r.gap)) : fmt(r.gap),
        h('div', { className: 'mf-share' }, h('i', { style: { width: (r.contribution_pct || 0) + '%' } }),
          h('span', null, pct(r.contribution_pct)))]);
      const leaders = result.leaders.slice(0, 2);
      const finding = leaders.length ? `${leaders.map(r => r.name).join('、')}占估算正缺口的 ${pct(leaders.reduce((a, r) => a + r.contribution_pct, 0))}。` : '未发现可比正缺口。';
      const { total, offset } = result;
      const quantity = {exposure_view: '观看', view_interaction: '互动', interaction_follow: '涨粉', view_follow: '涨粉'}[s.stage];
      attribution.replaceChildren(...[heading(s.label + ' · 衰减归因', switcher),
        h('div', { className: 'mf-finding' }, h('b', null, quantity + '估算正缺口 ' + fmt(result.positive_gap)), finding),
        rows.length ? table([dimLabels[dimension], '本期比例', dimension === 'content' ? '账号上期' : '上期对照',
          '同类参考', '变化', '参考来源', '估算缺口', '缺口贡献'], rows) : sub('暂无可分析作品'),
        total > limit ? h('div', { className: 'mf-pages' },
          button('上一页', () => load(offset - limit), 'eh-btn sm', offset === 0),
          sub(`${offset / limit + 1} / ${Math.ceil(total / limit)}`),
          button('下一页', () => load(offset + limit), 'eh-btn sm', offset + limit >= total)) : null,
        result.improvements.length ? h('div', { className: 'mf-positive' }, '正向贡献 · ',
          result.improvements.map(r => `${r.name} 超出参考 ${fmt(-r.gap)}`).join('  /  ')) : null,
        sub('按本期上游量 × 参考比例减实际下游量估算。优先用上期同类表现，缺失时用同类账号。仅正缺口参与贡献分配，不能据此推算流失人数。')].filter(Boolean));
    }

    async function load(offset) {
      const seq = ++serial;
      exportFilter = { key: qs.toString(), stage: current, dimension };
      const s = steps[current];
      const params = new URLSearchParams(qs);
      Object.entries({ stage: current, dimension, offset, limit }).forEach(([k, v]) => params.set(k, v));
      const stale = () => seq !== serial || token !== request;
      updateInsight(s);
      attribution.setAttribute('aria-busy', 'true');
      if (actions.dataset.stage !== current) {
        attribution.replaceChildren(sub('正在加载归因…'));
        delete actions.dataset.stage;
        actions.replaceChildren();
        samples.replaceChildren();
      }
      try {
        const result = await api(`${path}/diagnosis?${params}`);
        if (stale()) return;
        updateInsight(s, result);
        renderAttribution(s, result);
        if (actions.dataset.stage === current) return;
        actions.dataset.stage = current;
        renderExamples(samples, result.examples);
        actions.replaceChildren(heading('建议与复测', sub('基于可见数据的假设，需通过对照实验验证')),
          h('div', { className: 'mf-tasks' }, ...result.advice.map((a, i) =>
            h('article', { className: 'mf-task' },
              h('b', null, `P${i + 1}  ·  ${a.evidence}`), sub(a.hypothesis),
              h('p', null, a.action), sub(`复测指标 · ${a.metric}`), sub(`复测周期 · ${a.period}`),
              button('查看对照作品 ↓', () => {
                if (a.group) {
                  const index = result.examples.findIndex(g => g.platform === a.group[0] && g.content_type === a.group[1]);
                  if (index >= 0) samples.querySelectorAll('.mf-toggle button')[index]?.click();
                }
                samples.scrollIntoView({ block: 'start' });
              }, 'mf-link')))));
      } catch (err) {
        if (stale()) return;
        panel.replaceChildren(heading('诊断暂时不可用'), sub(err.message), button('重试', () => load(offset)));
        attribution.replaceChildren();
      } finally {
        if (!stale()) attribution.removeAttribute('aria-busy');
      }
    }
    select(selected);
    return root;
  }

  function workLink(w) {
    return h('button', { type: 'button', className: 'mf-link eh-work-title', title: w.title,
      onclick: () => showWork(w) }, w.title);
  }

  function renderExamples(holder, examples) {
    const platformNames = { douyin: '抖音', wechat_channels: '视频号', xiaohongshu: '小红书', kuaishou: '快手' };
    const switcher = h('div', { className: 'mf-toggle' });
    const columns = h('div', { className: 'mf-examples' });
    function list(title, rows, metric) {
      return h('div', { className: 'mf-list' }, h('b', null, title),
        ...rows.map((r, i) => h('div', { className: 'mf-example' },
          sub(i + 1), h('div', null, workLink(r.work), sub(`${r.work.account_name} · ${pct(r.value)} · ${metric} ${fmt(metric === '缺口' ? r.gap : r.denominator)}`)),
          button('送入火种工坊', () => openSpark(r.work)))),
        !rows.length ? sub('暂无符合条件的作品') : null);
    }
    function display(index) {
      const group = examples[index];
      switcher.querySelectorAll('button').forEach((b, i) => b.setAttribute('aria-pressed', String(i === index)));
      columns.replaceChildren(list('问题作品 · 按估算缺口', group.problems, '缺口'),
        list(`标杆作品 · 上游量 ≥ ${fmt(group.median)}`, group.benchmarks, '上游量'));
    }
    examples.forEach((g, i) => switcher.append(button(
      platformNames[g.platform] + ' · ' + (g.content_type === 'video' ? '视频' : '图文'), () => display(i), 'mf-group')));
    if (examples.length) display(0);
    holder.replaceChildren(heading('同类作品对照', switcher), examples.length
      ? h('div', { className: 'mf-section' }, sub('每组最多显示 5 篇。问题作品按估算缺口排序，标杆按同组转化效率排序，同一作品可能同时入选。'), columns)
      : sub('暂无可配对的有效作品'));
  }

  function summary(row, scope, diagnostic, qs, token) {
    const cells = [
      ['登记账号', row.account_count, '已同步 ' + fmt(row.synced_pct, '%')],
      ['发布账号', row.published_accounts, '发布占比 ' + fmt(row.published_pct, '%')],
      ['发布作品', row.posts, '每发布账号 ' + fmt(row.posts_per_publisher, ' 篇')],
      ['总观看量', row.views, '篇均 ' + fmt(row.views_per_post)],
      ['作品涨粉', row.followers_gained, '千次观看涨粉 ' + fmt(row.rates.followers_per_1000.value)],
    ];
    const warnings = [];
    if (row.legacy_posts) warnings.push(`${row.legacy_posts} 篇来自旧报表，零值和发布日期待确认，请重新导入。`);
    if (scope.undated_posts) warnings.push(`另有 ${scope.undated_posts} 篇缺少发布日期，已排除。`);
    if (!row.posts) warnings.push('本期暂无可见作品，请调整筛选或同步作品报表。');
    return h('section', { className: 'mf-section' },
      h('div', { className: 'mf-kpis' }, ...cells.map(([label, value, caption, unit]) =>
        h('div', null, h('span', null, label), h('strong', null, fmt(value, unit)), sub(caption)))),
      warnings.length ? h('div', { className: 'eh-callout' }, warnings.join(' ')) : null,
      diagnosis(row, scope, diagnostic, qs, token),
      h('div', { className: 'mf-foot' },
        sub(`最近同步 ${stamp(row.last_sync_at)} · 超 24 小时未更新 ${row.stale_accounts} 个 · 从未同步 ${row.account_count - row.synced_accounts} 个`),
        sub(`账号快照净增粉 ${fmt(row.account_net_fans)}（${row.snapshot_accounts} 个账号有可比快照）`)),
      h('details', { className: 'mf-notes' }, h('summary', null, '指标口径与数据说明'),
        h('p', null, '抖音和视频号插件缺少曝光与涨粉时，可导入包含相同作品 ID 的创作者报表补全。快手请使用创作者报表。'),
        h('p', null, '按北京时间筛选发布作品，排除私密作品。各层展示可见作品累计量。每一段单独配对，不能将相邻比例直接连乘。互动到涨粉是数量比，无法推算真实互动用户转粉率。'),
        h('p', null, '观看曝光比 = 观看 ÷ 曝光。共同互动率 =（点赞 + 评论 + 分享）÷ 观看。千次观看涨粉 = 作品涨粉 ÷ 观看 × 1,000。各比率只使用分子、分母均有记录的作品，先求和再计算。'),
        h('p', null, '覆盖率为有效作品占比。— 表示缺少数据或分母为零。账号净增粉取期内首末两次日快照差，不按作品类型拆分。完播率和观看时长按有效视频取均值，封面点击率优先按曝光加权。')));
  }

  function platforms(rows) {
    return h('section', { className: 'mf-section' },
      heading('平台表现', sub('选择平台查看账号明细')),
      h('div', { className: 'mf-platforms' }, ...rows.map(p => {
        const sources = [];
        if (p.sources.some(v => v.endsWith('_plugin'))) sources.push('插件');
        if (p.sources.includes('report_import') || p.platform === 'kuaishou') sources.push('创作者报表');
        const pairs = [
          ['观看', fmt(p.views)], ['观看曝光比', pct(p.rates.view_exposure_pct.value)],
          ['共同互动率', pct(p.rates.interaction_pct.value)], ['涨粉互动数量比', pct(p.diagnosis?.steps.interaction_follow.value)],
          ['千次观看涨粉', fmt(p.rates.followers_per_1000.value)],
          ...Object.entries(p.native).map(([key, value]) => [native[key][0], fmt(value, native[key][1])]),
        ];
        if (p.platform === 'xiaohongshu') pairs.push(['曝光', fmt(p.impressions)], ['作品涨粉', fmt(p.followers_gained)]);
        return h('button', { type: 'button', className: 'mf-platform', disabled: !p.account_count,
          onclick: () => drill({ platform: p.platform }) },
          h('span', { className: 'mf-platform-head' }, h('b', { className: 'eh-badge plat-' + p.platform }, p.label),
            sub(`${p.published_accounts} / ${p.account_count} 号发布  ›`)),
          alertLabel(p.diagnosis),
          ...pairs.map(([k, v]) => h('span', { className: 'mf-pair' }, k, h('b', null, v))),
          sub((sources.join(' + ') || '本期无数据') + ' · ' + stamp(p.last_sync_at)));
      })));
  }

  function table(headers, rows) {
    return h('div', { className: 'mf-scroll', tabindex: '0' },
      h('table', { className: 'mf-table' },
        h('thead', null, h('tr', null, ...headers.map(v => h('th', { scope: 'col' }, v)))),
        h('tbody', null, ...rows.map(cells => h('tr', null, ...cells.map(v => h('td', null, v)))))));
  }

  function organizations(rows) {
    const holder = h('div');
    const columns = [
      ['views', '观看量'], ['contribution_pct', '全国贡献', '%'], ['posts', '作品数'],
      ['views_per_post', '篇均观看'], ['view_exposure_pct', '观看曝光比', '%'], ['interaction_pct', '共同互动率', '%'],
      ['interaction_follow', '涨粉互动数量比', '%'],
      ['followers_gained', '作品涨粉'], ['followers_per_1000', '千次观看涨粉'],
      ['account_count', '登记账号'], ['published_accounts', '发布账号'], ['published_pct', '发布占比', '%'],
      ['posts_per_publisher', '每发布账号作品数'], ['synced_pct', '同步率', '%'], ['stale_accounts', '超 24h'],
      ...stages.map(([key, label]) => [key + '_coverage', label + '覆盖', '%']),
    ];
    function value(r, key) {
      if (key === 'interaction_follow') return r.diagnosis?.steps.interaction_follow.value;
      if (key.endsWith('_coverage')) return r.coverage[key.slice(0, -9)].pct;
      return key in r.rates ? r.rates[key].value : r[key];
    }
    function draw() {
      const sorted = [...rows].sort((a, b) => {
        const x = value(a, order), y = value(b, order);
        if (x == null || y == null) return Number(x == null) - Number(y == null);
        return asc ? x - y : y - x;
      });
      const headers = columns.map(([key, label]) => button(label + (key === order ? (asc ? ' ↑' : ' ↓') : ''), () => {
        asc = key === order && !asc;
        order = key;
        draw();
      }, 'mf-sort'));
      const left = holder.firstChild?.scrollLeft || 0;
      holder.replaceChildren(table(['排名 / 机构', '诊断', ...headers], sorted.map((row, i) => [
        button(`${i+1}   ${row.org} ›`, () => drill({ org: row.org }), 'mf-link'), alertLabel(row.diagnosis),
        ...columns.map(([key, , unit]) => fmt(value(row, key), unit)),
      ])));
      holder.firstChild.scrollLeft = left;
    }
    draw();
    return h('section', { className: 'mf-section' }, heading('机构经营表现', sub('点击表头排序 · 选择机构下钻')), holder);
  }

  function details(qs, content, token) {
    const holder = h('section', { className: 'mf-section' });
    const dimension = content ? 'content' : 'account';
    const key = qs.toString();
    const limit = 25;
    let pageReq = 0;
    async function load(offset) {
      const req = ++pageReq;
      holder.replaceChildren(sub('加载明细中…'));
      try {
        const res = await api(`${path}/details?${qs}&dimension=${dimension}&offset=${offset}&limit=${limit}`);
        if (token !== request || req !== pageReq) return;
        if (offset && !res.items.length) return load(0);
        pages.set(key, offset);
        const headers = content ? ['作品', '发布日期', '曝光', '观看', '共同互动', '作品涨粉']
          : ['账号', '机构', '作品数', '观看', '篇均观看', '共同互动率', '千次观看涨粉', '最近同步'];
        const rows = res.items.map(r => content ? [
          workLink(r), r.date_str, fmt(r.impressions), fmt(r.views),
          fmt(r.interactions), fmt(r.followers_gained),
        ] : [
          button(r.name, () => { state.accountId = r.id; void reload(); }, 'mf-link'),
          r.org, r.posts, fmt(r.views), fmt(r.views_per_post), fmt(r.rates.interaction_pct.value, '%'),
          fmt(r.rates.followers_per_1000.value), stamp(r.last_sync_at),
        ]);
        holder.replaceChildren(heading((content ? '作品' : '账号') + '明细', sub(`共 ${res.total} 条 · 按观看量排序`)),
          rows.length ? table(headers, rows) : sub('当前条件下暂无明细'));
        if (res.total > limit) holder.append(h('div', { className: 'mf-pages' },
          button('上一页', () => load(offset - limit), 'eh-btn sm', offset === 0),
          sub(`${1 + offset / limit} / ${Math.ceil(res.total / limit)}`),
          button('下一页', () => load(offset + limit), 'eh-btn sm', offset + limit >= res.total)));
      } catch (err) {
        if (token === request && req === pageReq) holder.replaceChildren(sub(err.message), button('重试', () => load(offset)));
      }
    }
    void load(pages.get(key) || 0);
    return holder;
  }

  function render() {
    const qs = query(true);
    const token = ++request;
    const root = h('div', { className: 'mf-root eh-num', 'aria-live': 'polite' }, sub('正在汇总作品数据…'));
    async function load() {
      try {
        const { scope, overall, by_org, by_platform, diagnosis: diagnostic } = await api(`${path}?${qs}`);
        if (token !== request) return;
        const single = Boolean(scope.account_id);
        const selected = scope.platform !== 'all';
        const canBack = !single && (selected || (state.data.scope.is_hq && !state.simulateOrgMode && !scope.national));
        const prev = trail.at(-1);
        if (prev && ((prev.target.org || prev.org) !== scope.org ||
            (prev.target.platform || prev.platform) !== scope.platform)) trail = [];
        const title = single ? '单账号 · 内容转化漏斗' : [scope.org === 'all' ? '全国矩阵' : scope.org,
          selected ? by_platform[0].label : '四平台', '内容转化漏斗'].join(' · ');
        const nodes = [heading(title, h('div', { className: 'eh-actions' },
          canBack ? button('← 返回上一级', back) : null,
          button('导出经营报告', exportReport, 'eh-btn sm indigo'))),
          sub(`发布于 ${scope.start_day} 至 ${scope.end_day} · 对照 ${scope.previous_start || '—'} 至 ${scope.previous_end || '—'} · 北京时间，按发布日期统计；两期累计观察时长可能不同`),
          summary(overall, scope, diagnostic, qs, token)];
        if (!selected && !single) nodes.push(platforms(by_platform));
        if (scope.national && by_org.length) nodes.push(organizations(by_org));
        if (selected || single) {
          const p = by_platform.find(item => item.account_count);
          if (p) nodes.push(h('div', { className: 'mf-native' }, h('b', null, p.label),
            ...Object.entries(p.native).map(([k, v]) => sub(native[k][0] + ' ' + fmt(v, native[k][1]))),
            sub(p.platform === 'kuaishou' ? '创作者报表' : p.sources.map(v => v === 'report_import' ? '创作者报表' : '插件').join(' + '))));
          nodes.push(details(qs, single, token));
        }
        root.replaceChildren(...nodes);
      } catch (err) {
        if (token === request) root.replaceChildren(sub(err.message), button('重新加载', load));
      }
    }
    void load();
    return root;
  }
  return { render, invalidate, reset, applyExportFilter };
}
