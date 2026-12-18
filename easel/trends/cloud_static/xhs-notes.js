'use strict';

// Shared by account details and the matrix dashboard. Keep the original title for search.
const titleSegments = typeof Intl.Segmenter === 'function'
  ? new Intl.Segmenter('zh-CN', {granularity: 'grapheme'}) : null;

function creatorWorkTitle(title, platform) {
  if (!title || platform !== 'wechat_channels') return title || '';
  const chars = titleSegments
    ? Array.from(titleSegments.segment(title), part => part.segment) : Array.from(title);
  const label = el('span', chars.length > 20 ? chars.slice(0, 20).join('') + '…' : title);
  label.title = title;
  return label;
}

const xhsNotes = (() => {
  const panel = $('publishing-detail');
  const title = $('publishing-detail-title');
  const chart = $('xhs-trend-chart');
  const metricPicker = $('xhs-trend-metric');
  const more = $('xhs-notes-more');
  const metrics = {impressions: '曝光', views: '观看', cover_click_rate: '封面点击率',
    likes: '点赞', comments: '评论', favorites: '收藏', followers_gained: '涨粉',
    shares: '分享', average_view_seconds: '人均观看时长', danmaku: '弹幕'};
  const accountMetrics = Object.keys(metrics).filter(key => !['cover_click_rate', 'average_view_seconds'].includes(key));
  const platforms = {douyin: '抖音', xiaohongshu: '小红书', wechat_channels: '微信视频号', kuaishou: '快手'};
  const types = {image_text: '图文', video_monologue: '视频-口播', video_interview: '视频-访谈'};
  const promotion = {organic: '自然流量', paid: '有投流', unknown: '投流未记录'};
  const stamp = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', year: 'numeric',
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'});
  const percent = new Intl.NumberFormat('zh-CN', {style: 'percent', maximumFractionDigits: 2});
  const number = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 2});
  const compact = new Intl.NumberFormat('zh-CN', {notation: 'compact', maximumFractionDigits: 1});
  let context = null;

  function time(value) { return value ? stamp.format(new Date(value)) : '—'; }

  function metricValue(key, value) {
    if (value == null) return '—';
    if (key === 'cover_click_rate') return percent.format(value);
    return number.format(value) + (key === 'average_view_seconds' ? ' 秒' : '');
  }

  function status(id, message, error = false) {
    const node = $(id);
    node.classList.toggle('error', error);
    node.textContent = message;
  }

  function table(container, labels) {
    const grid = el('table');
    const header = grid.createTHead().insertRow();
    for (const label of labels) {
      const cell = el('th', label);
      cell.scope = 'col';
      header.append(cell);
    }
    container.replaceChildren(grid);
    return grid.createTBody();
  }

  function noteRow(note, active) {
    const row = el('tr');
    const work = el('td');
    const button = el('button', note.title || note.note_id, 'note-trend-button');
    button.type = 'button';
    button.addEventListener('click', () => { void showNote(active, note); });
    work.append(button);
    if (note.owner_only) work.append(el('small', '仅自己可见'));
    if (note.public_url) {
      const link = el('a', '原文');
      link.href = note.public_url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      work.append(link);
    }
    const attribution = el('td');
    const record = note.attribution;
    if (record) {
      attribution.append(el('strong', record.topic_title), el('small', record.angle),
        el('small', [types[record.content_type], promotion[record.promotion]].filter(Boolean).join(' · ')));
    } else {
      attribution.textContent = '待关联';
    }
    row.append(work, el('td', time(note.published_at)), el('td', time(note.received_at)),
      el('td', String(note.observation_count)), ...Object.keys(metrics).map(key => el('td', metricValue(key, note.metrics[key]))),
      attribution);
    return row;
  }

  async function loadNotes(active, offset = 0) {
    more.disabled = true;
    status('xhs-notes-status', '正在读取笔记…');
    try {
      const data = await api(`${active.path}/notes?offset=${offset}`);
      if (context !== active) return;
      active.noteBody.append(...data.items.map(note => noteRow(note, active)));
      active.offset = data.next_offset;
      more.hidden = active.offset == null;
      more.textContent = '加载更多笔记';
      status('xhs-notes-status', active.noteBody.rows.length ? '' : '暂无笔记数据。同步后可在这里查看。');
      $('xhs-notes-list').hidden = !active.noteBody.rows.length;
    } catch (error) {
      if (context !== active) return;
      more.textContent = '重试';
      more.hidden = false;
      status('xhs-notes-status', error.message, true);
    } finally {
      if (context === active) more.disabled = false;
    }
  }

  function accountSummary(summary) {
    const figures = [['已同步笔记', number.format(summary.note_count)], ['同步批次', number.format(summary.sync_count)],
      ['最近同步', time(summary.last_sync_at)]];
    $('xhs-account-summary').replaceChildren(...figures.map(([label, value]) => {
      const item = el('div', undefined, 'surface');
      item.append(el('dt', label), el('dd', value));
      return item;
    }));
  }

  function sameSample(previous, next) {
    return previous && next && next.sample_key && previous.sample_key === next.sample_key &&
      (!previous.captured_at || !next.captured_at || Date.parse(previous.captured_at) <= Date.parse(next.captured_at));
  }

  function renderTrend(active, preferred = metricPicker.value) {
    const note = active.note;
    const fields = note ? Object.keys(metrics) : accountMetrics;
    const metric = fields.includes(preferred) ? preferred : 'views';
    metricPicker.replaceChildren(...fields.map(key => new Option(metrics[key], key, false, key === metric)));
    $('xhs-trend-title').textContent = note ? '笔记趋势 · ' + note.title : '同步趋势';
    $('xhs-trend-subtitle').textContent = note ? '按云端接收时间排列，明细保留原始采集时间。'
      : '每个点汇总当次同步的可见笔记。笔记范围变化或原始采集时间倒序时，图线断开。';
    $('xhs-trend-reset').hidden = !note;
    const points = note ? active.notePoints : active.points;
    $('xhs-chart-wrap').hidden = !points?.some(item => item.metrics[metric] != null);
    $('xhs-sync-history').hidden = !points?.length;
    if (!points) return;
    const body = table($('xhs-sync-list'), ['同步时间（北京时间）', '采集时间（北京时间）',
      ...(note ? [] : ['笔记数']), metrics[metric], '较上次']);
    points.forEach((item, index) => {
      const previous = points[index - 1];
      const difference = sameSample(previous, item) && previous.metrics[metric] != null && item.metrics[metric] != null
        ? item.metrics[metric] - previous.metrics[metric] : null;
      body.insertRow().append(el('td', time(item.received_at)), el('td', time(item.captured_at)),
        ...(note ? [] : [el('td', String(item.note_count))]), el('td', metricValue(metric, item.metrics[metric])),
        el('td', difference > 0 ? '+' + metricValue(metric, difference) : metricValue(metric, difference)));
    });
    const samples = points.filter(item => item.metrics[metric] != null).length;
    status('xhs-trend-status', !points.length ? '暂无同步记录。' : !samples ? '已有同步记录，但当前指标暂无数值。'
      : samples === 1 ? '当前指标只有一个有效同步点。再次同步同一范围后可比较变化。' : '');
    renderChart();
  }

  function renderChart() {
    const active = context;
    const points = active?.note ? active.notePoints : active?.points;
    if (!points?.length || $('xhs-chart-wrap').hidden || panel.hidden) return;
    const metric = metricPicker.value;
    const {width, height} = chart.getBoundingClientRect();
    if (width < 100 || height < 100) return;
    const ratio = window.devicePixelRatio || 1;
    chart.width = Math.round(width * ratio);
    chart.height = Math.round(height * ratio);
    const ctx = chart.getContext('2d');
    ctx.scale(ratio, ratio);
    ctx.font = '12px system-ui';
    const left = 58, right = width - 22, bottom = height - 30, top = 18;
    const max = Math.max(...points.map(point => point.metrics[metric] ?? 0));
    const ceiling = max ? Math.ceil(max / 4 / (10 ** Math.floor(Math.log10(max / 4)))) *
      4 * 10 ** Math.floor(Math.log10(max / 4)) : metric === 'cover_click_rate' ? .01 : 4;
    const start = Date.parse(points[0].received_at);
    const end = Date.parse(points.at(-1).received_at);
    const x = (point, index) => start === end ? (points.length === 1 ? (left + right) / 2 :
      left + (right - left) * index / (points.length - 1)) :
      left + (right - left) * (Date.parse(point.received_at) - start) / (end - start);
    const y = value => bottom - (bottom - top) * value / ceiling;
    for (let tick = 0; tick <= 4; tick++) {
      const value = ceiling * tick / 4;
      const py = y(value);
      ctx.strokeStyle = '#dbe6ed';
      ctx.beginPath(); ctx.moveTo(left, py); ctx.lineTo(right, py); ctx.stroke();
      ctx.fillStyle = '#506176';
      ctx.textAlign = 'right';
      ctx.fillText(metric === 'cover_click_rate' ? percent.format(value) : compact.format(value), left - 7, py + 4);
    }
    ctx.strokeStyle = '#006b73';
    ctx.lineWidth = 2;
    for (const [index, item] of points.entries()) {
      const value = item.metrics[metric];
      if (value == null) continue;
      const previous = points[index - 1];
      if (sameSample(previous, item) && previous.metrics[metric] != null) {
        ctx.beginPath(); ctx.moveTo(x(previous, index - 1), y(previous.metrics[metric]));
        ctx.lineTo(x(item, index), y(value)); ctx.stroke();
      }
      ctx.fillStyle = '#006b73';
      ctx.beginPath(); ctx.arc(x(item, index), y(value), 4, 0, 2 * Math.PI); ctx.fill();
    }
    const labels = points.length === 1 ? [0] : [0, points.length - 1];
    ctx.fillStyle = '#506176';
    for (const index of labels) {
      const item = points[index];
      ctx.textAlign = points.length === 1 ? 'center' : index === 0 ? 'left' : 'right';
      ctx.fillText(formatted(item.received_at), x(item, index), height - 9);
    }
    chart.setAttribute('aria-label', `${metrics[metric]}按同步时间变化，共 ${points.length} 次同步，数值可在同步明细查看`);
  }

  async function showNote(active, note) {
    active.note = note;
    active.notePoints = null;
    renderTrend(active);
    status('xhs-trend-status', '正在读取笔记趋势…');
    $('xhs-account-trend').scrollIntoView({block: 'start'});
    $('xhs-trend-title').focus({preventScroll: true});
    try {
      const data = await api(`${active.path}/notes/${note.note_id}/observations?order=sync`);
      if (context !== active || active.note !== note) return;
      active.notePoints = data.items.reverse().map(item => ({...item, sample_key: note.note_id, metrics: item}));
      renderTrend(active);
    } catch (error) {
      if (context === active && active.note === note) status('xhs-trend-status', error.message, true);
    }
  }

  async function loadCreatorWorks(active, offset = 0) {
    const next = $('douyin-more');
    next.disabled = true;
    status('douyin-summary', '正在读取同步作品…');
    try {
      const data = await api(active.path + (active.platform === 'wechat_channels' ? '/channels-works' : '/douyin-works') + '?offset=' + offset);
      if (context !== active) return;
      const keys = active.platform === 'wechat_channels' ? ['views', 'likes', 'recommends', 'comments', 'shares']
        : ['views', 'likes', 'comments', 'favorites', 'shares', 'average_view_seconds', 'cover_click_rate', 'danmaku'];
      if (!offset) active.works = table($('douyin-works'), ['作品', '发布时间', '同步时间', ...keys.map(k => k === 'recommends' ? '推荐' : metrics[k])]);
      for (const item of data.items) {
        const row = el('tr');
        const name = el('td');
        name.append(creatorWorkTitle(item.title, active.platform) || item.note_id);
        if (item.owner_only) name.append(el('small', '仅自己可见'));
        row.append(name, el('td', time(item.published_at)), el('td', time(item.received_at)),
          ...keys.map(k => el('td', metricValue(k, item.metrics[k]))));
        active.works.append(row);
      }
      status('douyin-summary', data.total ? '共 ' + data.total + ' 条可见作品，按同步时间排列，不限发布日期。' : '暂无可见的同步作品。请核对工作台登录人和发布账号。');
      next.hidden = data.next_offset == null;
      next.textContent = '加载更多作品';
      next.onclick = () => void loadCreatorWorks(active, data.next_offset);
    } catch (error) {
      if (context !== active) return;
      status('douyin-summary', error.message, true);
      next.hidden = false;
      next.textContent = '重试';
      next.onclick = () => void loadCreatorWorks(active, offset);
    } finally {
      if (context === active) next.disabled = false;
    }
  }

  async function loadDetail(active) {
    $('publishing-detail-refresh').disabled = true;
    $('publishing-detail-profile').hidden = true;
    $('xhs-account-data').hidden = true;
    $('douyin-account-data').hidden = true;
    $('douyin-works').replaceChildren();
    $('douyin-more').hidden = true;
    status('publishing-detail-status', '正在读取账号…');
    try {
      const {account, audience_tree} = await api(active.path);
      if (context !== active) return;
      title.textContent = account.name;
      $('publishing-detail-meta').textContent = [platforms[account.platform], account.owner_name, account.platform_account,
        account.active ? '' : '已停用'].filter(Boolean).join(' · ');
      $('publishing-detail-positioning').textContent = account.positioning;
      const audience = audience_tree.flatMap(group => group.children).filter(item => account.audience_ids.includes(item.id));
      $('publishing-detail-audience').replaceChildren(...audience.map(item => el('li', item.label)));
      $('publishing-detail-audience').hidden = !audience.length;
      const profile = $('publishing-detail-link');
      profile.hidden = !account.profile_url;
      if (account.profile_url) profile.href = account.profile_url;
      else profile.removeAttribute('href');
      $('publishing-detail-profile').hidden = false;
      if (['douyin', 'wechat_channels'].includes(account.platform)) {
        active.platform = account.platform;
        $('douyin-account-data').querySelector('h2').textContent = platforms[account.platform] + '同步作品';
        status('publishing-detail-status', '');
        $('douyin-account-data').hidden = false;
        return await loadCreatorWorks(active);
      }
      status('publishing-detail-status', account.platform === 'xiaohongshu' ? '' : '该平台尚未接入作品同步。');
      if (account.platform !== 'xiaohongshu') return;
      $('xhs-account-summary').replaceChildren();
      active.noteBody = table($('xhs-notes-list'), ['笔记／查看趋势', '发布时间', '最近同步', '同步次数',
        ...Object.values(metrics), '选题归因']);
      $('xhs-notes-list').hidden = true;
      more.hidden = true;
      $('xhs-sync-history').open = false;
      $('xhs-account-data').hidden = false;
      renderTrend(active, 'views');
      status('xhs-trend-status', '正在读取同步记录…');
      const notes = loadNotes(active);
      try {
        const trend = await api(active.path + '/sync-trend');
        if (context !== active) return;
        active.points = trend.items.reverse();
        accountSummary(trend.summary);
        if (!active.note) renderTrend(active);
      } catch (error) {
        if (context === active && !active.note) status('xhs-trend-status', error.message, true);
      } finally {
        await notes;
      }
    } catch (error) {
      if (context === active) status('publishing-detail-status', error.message, true);
    } finally {
      if (context === active) $('publishing-detail-refresh').disabled = false;
    }
  }

  function syncView(id, reload = false) {
    panel.hidden = !id;
    if (!id) { context = null; return; }
    if (!reload && context?.id === id) return;
    const active = {id, path: `/desk/publishing-accounts/${id}`, offset: 0};
    context = active;
    title.textContent = '账号详情';
    $('publishing-detail-meta').textContent = '';
    if (!reload) {
      window.scrollTo(0, 0);
      title.focus({preventScroll: true});
    }
    void loadDetail(active);
  }

  more.addEventListener('click', () => { if (context?.offset != null) void loadNotes(context, context.offset); });
  $('publishing-detail-refresh').addEventListener('click', () => { if (context) syncView(context.id, true); });
  $('xhs-trend-reset').addEventListener('click', () => {
    context.note = null;
    context.notePoints = null;
    renderTrend(context);
    if (!context.points) status('xhs-trend-status', '暂无可展示的账号同步记录。');
  });
  metricPicker.addEventListener('change', () => { if (context) renderTrend(context); });
  new ResizeObserver(renderChart).observe(chart);
  return {syncView};
})();
