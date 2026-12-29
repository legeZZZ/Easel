'use strict';

// Shared by account details and the matrix dashboard. Keep the original title for search.
const titleSegments = typeof Intl.Segmenter === 'function'
  ? new Intl.Segmenter('zh-CN', {granularity: 'grapheme'}) : null;

function creatorWorkTitle(title, platform) {
  if (!title || !['wechat_channels','kuaishou'].includes(platform)) return title || '';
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
    if (key === 'completion_rate_pct') return number.format(value) + '%';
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

  async function loadOverview(active) {
    const ks = active.platform === 'kuaishou';
    $('profile-overview-title').textContent = ks ? '快手数据概览' : '抖音账号总览';
    const periods = $('dy-periods'), cards = $('dy-metrics'), history = $('dy-history');
    periods.replaceChildren();
    cards.replaceChildren();
    history.open = false;
    history.hidden = true;
    $('dy-overview').hidden = false;
    status('dy-status', '正在读取账号总览…');
    try {
      const {items} = await api(active.path + '/' + active.platform + '-overviews');
      if (active !== context) return;
      if (!items.length) return status('dy-status', ks ? '在快手首页选择「数据概览」，再点击插件。' : '在抖音创作者首页选择「账号总览」，再点击插件。');
      const keys = ['views','likes','net_fans','completion_pct','comments','shares'];
      const labels = ks ? ['总粉丝','播放量','点赞量','净增粉丝','完播率','评论量','分享量'] : ['粉丝指数','总粉丝','播放量','主页访问量','作品点赞','作品分享','作品评论','净增粉丝'];
      const names = ks ? {7:'近7天',30:'近30天',90:'近90天'} : {1:'昨日',7:'近7日',30:'近30日'};
      const range = r => ks ? names[r.period_days] : r.start_date === r.end_date ? r.end_date : r.start_date + ' 至 ' + r.end_date;
      const format = n => n == null ? '—' : typeof n === 'string' ? n : number.format(n);
      const yesterday = (r,k) => {
        const n = r.yesterday[k];
        return n == null ? '' : '昨日 ' + (typeof n === 'number' && n >= 0 ? '+' : '') + format(n);
      };
      const values = r => ks ? [format(r.followers_count ?? r.followers_display), ...keys.map(k =>
        format(r.metrics[k]) + (k === 'completion_pct' && r.metrics[k] != null ? '%' : ''))] : [r.fan_index,r.followers_count,r.metrics?.views,r.metrics?.profile_views,
        r.metrics?.likes,r.metrics?.shares,r.metrics?.comments,r.metrics?.net_fans].map(n=>n == null ? '—' : number.format(n));
      function show(days) {
        const r = items.find(x=>x.period_days === days);
        for (const b of periods.children) b.setAttribute('aria-pressed',String(+b.value === days));
        status('dy-status', range(r) + ' · 采集于 ' + time(r.captured_at) +
          (ks ? ' · 昨日数据单列，万、亿按快手原样展示。' :
            (r.metrics ? '' : ' · 该周期暂无数据') + ' · 粉丝指数反映传播力，实际粉丝人数以平台明确显示的总数为准。'));
        cards.replaceChildren();
        values(r).forEach((v,i)=>{
          const cell = el('div');
          cell.append(el('dt',labels[i]),el('dd',v));
          if (ks && i && yesterday(r,keys[i-1])) cell.append(el('small',yesterday(r,keys[i-1])));
          cards.append(cell);
        });
      }
      for (const days of Object.keys(names).map(Number)) {
        const b = el('button',names[days],'quiet');
        b.type = 'button';
        b.value = days;
        b.disabled = !items.some(x=>x.period_days === days);
        b.onclick = ()=>show(days);
        periods.append(b);
      }
      show(items[0].period_days);
      const body = table($('dy-table'),['统计周期','采集时间',...labels]);
      for (const r of items) {
        const row = el('tr');
        row.append(...[range(r),time(r.captured_at),...values(r).map((v,i)=>ks && i ? (v+' '+yesterday(r,keys[i-1])).trim() : v)].map(v=>el('td',v)));
        body.append(row);
      }
      history.hidden = false;
    } catch (err) {
      if (active === context) status('dy-status',err.message,true);
    }
  }

  async function loadCreatorWorks(active, offset = 0) {
    const next = $('douyin-more');
    next.disabled = true;
    status('douyin-summary', '正在读取同步作品…');
    try {
      const ks = active.platform === 'kuaishou';
      const endpoint = {wechat_channels:'/channels-works',douyin:'/douyin-works',kuaishou:'/kuaishou-works'};
      const data = await api(active.path + endpoint[active.platform] + '?offset=' + offset);
      if (context !== active) return;
      const labels = ks ? {...metrics, views:'播放', completion_rate_pct:'完播率',boost_views:'助推播放'} : {...metrics,recommends:'推荐'};
      const keys = ks ? ['views','completion_rate_pct','comments','likes','favorites','followers_gained','boost_views']
        : active.platform === 'wechat_channels' ? ['views', 'likes', 'recommends', 'comments', 'shares']
        : ['views', 'likes', 'comments', 'favorites', 'shares', 'average_view_seconds', 'cover_click_rate', 'danmaku'];
      if (!offset) active.works = table($('douyin-works'), ['作品', '发布时间', '同步时间', ...keys.map(k => labels[k])]);
      for (const item of data.items) {
        const row = el('tr');
        const name = el('td');
        name.append(creatorWorkTitle(item.title, active.platform) || item.note_id);
        if (item.owner_only) name.append(el('small', '仅自己可见'));
        row.append(name, el('td', time(item.published_at)), el('td', time(item.received_at)),
          ...keys.map(k => el('td', metricValue(k, item.metrics[k]))));
        active.works.append(row);
      }
      if (ks) {
        if (!offset && data.total) {
          const summary = $('kuaishou-summary');
          const captions = {views:'总播放',completion_rate_pct:'平均完播率',likes:'点赞',comments:'评论',favorites:'收藏',followers_gained:'作品涨粉'};
          for (const [key, caption] of Object.entries(captions)) {
            const cell = el('div');
            cell.append(el('dt',caption),el('dd',metricValue(key,data.summary[key])));
            summary.append(cell);
          }
          summary.hidden = false;
        }
        const fans = data.followers_count == null ? '粉丝总数暂无记录' : '当前粉丝 ' + number.format(data.followers_count);
        status('douyin-summary', fans + ' · ' + data.total + ' 条已同步公开作品 · 按发布时间排列，助推播放不重复计入总播放。' +
          (data.total ? '' : '请打开快手「作品分析」，筛选公开作品后点击插件。'));
      } else status('douyin-summary', data.total ? '共 ' + data.total + ' 条可见作品，按同步时间排列，不限发布日期。' : '暂无可见的同步作品。请核对工作台登录人和发布账号。');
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

  async function loadFans(active) {
    const periods = $('xhs-fans-periods'), metrics = $('xhs-fans-metrics');
    const portrait = $('xhs-fans-portrait'), history = $('xhs-fans-history');
    periods.replaceChildren();
    metrics.replaceChildren();
    portrait.replaceChildren();
    history.hidden = true;
    history.open = false;
    $('xhs-fans-list').replaceChildren();
    status('xhs-fans-status', '正在读取粉丝数据…');
    try {
      const {items} = await api(active.path + '/fans');
      if (context !== active) return;
      if (!items.length) {
        status('xhs-fans-status', '暂无记录。打开小红书创作服务平台的「粉丝数据」，选好近 7 日或近 30 日后点击采集插件。');
        return;
      }
      const signed = value => (value > 0 ? '+' : '') + number.format(value);
      const show = item => {
        for (const button of periods.children) button.setAttribute('aria-pressed', String(button.value === String(item.period_days)));
        status('xhs-fans-status', time(item.captured_at) + ' 采集 · 近 ' + item.period_days + ' 日，按账号统计');
        metrics.replaceChildren();
        for (const [name, value] of [['总粉丝', number.format(item.followers_count)], ['新增粉丝', number.format(item.gained)],
          ['流失粉丝', number.format(item.lost)], ['净增粉丝', signed(item.net)]]) {
          const cell = el('div');
          cell.append(el('dt', name), el('dd', value));
          metrics.append(cell);
        }
        portrait.replaceChildren();
        const sources = Object.entries(item.sources);
        if (sources.length) {
          const group = el('div', undefined, 'fans-distribution');
          group.append(el('h3', '粉丝来源'));
          for (const [name, share] of sources.sort((a, b) => b[1] - a[1])) {
            const row = el('div', undefined, 'fans-share');
            const rail = el('i'), bar = el('i');
            bar.style.width = share + '%';
            rail.append(bar);
            row.append(el('span', name), rail, el('span', share + '%'));
            group.append(row);
          }
          portrait.append(group);
        }
        for (const [name, values] of [['性别分布', Object.entries(item.gender).map(([label, share]) => label + ' ' + share + '%')],
          ['兴趣分布', item.interests]]) {
          if (!values.length) continue;
          const group = el('div');
          group.append(el('h3', name), el('p', values.join(' · ')));
          portrait.append(group);
        }
      };
      for (const days of [7, 30]) {
        const item = items.find(row => row.period_days === days);
        const button = el('button', '近 ' + days + ' 日', 'quiet');
        button.type = 'button';
        button.value = String(days);
        button.disabled = !item;
        if (item) button.onclick = () => show(item);
        else button.title = '请先在小红书粉丝数据页选择这个周期并上传';
        periods.append(button);
      }
      show(items[0]);
      const body = table($('xhs-fans-list'), ['采集时间', '统计周期', '总粉丝', '新增', '流失', '净增']);
      for (const item of items) {
        const row = el('tr');
        row.append(...[time(item.captured_at), '近 ' + item.period_days + ' 日', number.format(item.followers_count),
          number.format(item.gained), number.format(item.lost), signed(item.net)].map(value => el('td', value)));
        body.append(row);
      }
      history.hidden = false;
    } catch (error) {
      if (context === active) status('xhs-fans-status', error.message, true);
    }
  }

  function drawFollowers(container, points, start, days) {
    container.replaceChildren();
    if (points.length < 2) return;
    const counts = points.map(p => p.followers_count);
    const low = Math.min(...counts), high = Math.max(...counts);
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 800 116');
    svg.setAttribute('preserveAspectRatio', 'none');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', '关注者总数变化，具体数字见下方采集记录');
    function add(tag, props) {
      const element = document.createElementNS(svg.namespaceURI, tag);
      for (const [k, v] of Object.entries(props)) element.setAttribute(k, v);
      svg.append(element);
      return element;
    }
    for (const y of [10,58,106]) add('line', {x1:6, x2:794, y1:y, y2:y, stroke:'#dce7ef'});
    let last;
    for (const point of points) {
      const day = Date.parse(point.observed_day);
      const x = 6 + 788 * (day - start) / ((days-1) * 86400000);
      const y = high === low ? 58 : 106 - 96 * (point.followers_count-low)/(high-low);
      if (last) add('line', {x1:last.x, y1:last.y, x2:x, y2:y, stroke:'#007875', 'stroke-width':2.4,
        'vector-effect':'non-scaling-stroke', 'stroke-dasharray':day-last.day > 86400000 ? '4 5' : 'none'});
      const dot = add('circle', {cx:x, cy:y, r:days===90 ? 2.6 : 4, fill:'#007875'});
      const label = document.createElementNS(svg.namespaceURI, 'title');
      label.textContent = point.observed_day + ' · ' + number.format(point.followers_count);
      dot.append(label);
      last = {x,y,day};
    }
    const info = el('div', undefined, 'followers-axis');
    info.append(el('span', new Date(start).toISOString().slice(5,10)),
      el('span', '最低 ' + number.format(low) + ' · 最高 ' + number.format(high)), el('span', '今天'));
    container.append(svg, info);
  }

  async function loadChannelFollowers(active) {
    const buttons = $('channel-followers-range'), metrics = $('channel-followers-metrics');
    const chart = $('channel-followers-chart'), history = $('channel-followers-history');
    const list = $('channel-followers-list');
    for (const node of [buttons, metrics, chart, list]) node.replaceChildren();
    history.open = false;
    history.hidden = true;
    $('channel-followers').hidden = false;
    status('channel-followers-status', '正在读取关注者数据…');
    try {
      const {today, items} = await api(active.path + '/channels-followers');
      if (context !== active) return;
      if (!items.length) {
        status('channel-followers-status', '还没有采集记录。请打开视频号助手首页，等关注者人数显示后点击插件。');
        return;
      }
      const signed = value => value == null ? '暂无对比' : (value > 0 ? '+' : '') + number.format(value);
      const latest = items[0];
      function show(days) {
        const end = Date.parse(today), start = end - (days-1)*86400000;
        const rows = items.filter(r => Date.parse(r.observed_day) >= start && Date.parse(r.observed_day) <= end);
        for (const b of buttons.children) b.setAttribute('aria-pressed', String(+b.value === days));
        const delta = rows.length > 1 ? rows[0].followers_count - rows.at(-1).followers_count : null;
        status('channel-followers-status', '最近采集于 ' + time(latest.captured_at) +
          (rows.length > 1 ? ' · 净增按 ' + rows.at(-1).observed_day.slice(5) + ' 至 ' + rows[0].observed_day.slice(5) + ' 两次总数之差计算' : ' · 至少需要两天的记录才能计算周期净增'));
        metrics.replaceChildren();
        for (const [name, value] of [['最近关注者总数', number.format(latest.followers_count)],
          ['较上个记录日', signed(latest.change)], ['近 ' + days + ' 日净增', signed(delta)], ['有记录的天数', rows.length + ' 天']]) {
          const cell = el('div');
          cell.append(el('dt', name), el('dd', value));
          metrics.append(cell);
        }
        drawFollowers(chart, rows.slice().reverse(), start, days);
      }
      for (const days of [7,30,90]) {
        const b = el('button', '近 ' + days + ' 日', 'quiet');
        b.type = 'button';
        b.value = days;
        b.onclick = () => show(days);
        buttons.append(b);
      }
      show(7);
      const body = table(list, ['采集时间', '关注者总数', '较上个记录日']);
      for (const item of items) {
        const row = el('tr');
        row.append(el('td',time(item.captured_at)), el('td',number.format(item.followers_count)), el('td',signed(item.change)));
        body.append(row);
      }
      history.hidden = false;
    } catch (error) {
      if (context === active) status('channel-followers-status', error.message, true);
    }
  }

  async function loadDetail(active) {
    $('publishing-detail-refresh').disabled = true;
    $('publishing-detail-profile').hidden = true;
    $('xhs-account-data').hidden = true;
    $('douyin-account-data').hidden = true;
    $('dy-overview').hidden = true;
    $('channel-followers').hidden = true;
    $('kuaishou-summary').hidden = true;
    $('kuaishou-summary').replaceChildren();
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
      if (['douyin', 'wechat_channels', 'kuaishou'].includes(account.platform)) {
        active.platform = account.platform;
        $('douyin-account-data').querySelector('h2').textContent = platforms[account.platform] + '同步作品';
        status('publishing-detail-status', '');
        $('douyin-account-data').hidden = false;
        if (active.platform === 'wechat_channels') {
          await Promise.all([loadCreatorWorks(active), loadChannelFollowers(active)]);
          return;
        }
        return await Promise.all([loadCreatorWorks(active), loadOverview(active)]);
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
      const fans = loadFans(active);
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
        await Promise.all([notes, fans]);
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
