'use strict';

const $ = (id) => document.getElementById(id);
const hourFormat = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const statusLabel = { fresh: '近期榜单', stale: '暂无当小时数据', error: '暂无当小时数据', pending: '待采集', missing: '未采集', off_board: '未进前 30' };
const leads = { health_insurance: '健康保险', healthy_living: '健康生活', healthy_sports: '健康运动', ai_content: 'AI 选题',
  child_insurance: '少儿保险', adult_insurance: '成人保险', claim_case: '理赔案例', policy_update: '新政解读' };
const tracks = { health: '健康', ai: 'AI', insurance: '健康保险职业人' };
const boardPlatforms = {
  weibo: '微博', baidu: '百度', douyin: '抖音', toutiao: '今日头条', zhihu: '知乎', xiaohongshu: '小红书',
};
const angleCategories = {
  health: [['healthy_living', '健康生活'], ['healthy_sports', '健康运动']],
  ai: ['AI科普', 'AI讲解', 'AI工具', 'AI产业', 'AI生活'].map(title => [title, title]).concat([['ai_content', '未细分 AI 切入点']]),
  insurance: ['少儿保险', '成人保险', '理赔案例', '新政解读'].map(title => [title, title]),
};
const requestedTrack = new URLSearchParams(location.search).get('track');
const initialTrack = Object.hasOwn(tracks, requestedTrack) ? requestedTrack : 'health';
const colors = ['#006b73', '#a14d00', '#5f43a7', '#245aa1', '#a52c59', '#3f7024'];
const state = { user: null, snapshots: [], snapshotId: null,
  track: initialTrack, platform: '', boardKinds: {recommendation: 'all', platform: 'all', unmatched: 'all'},
  unmatched: false, topic: null, hours: 24, chart: null, revision: 0, trendRevision: 0,
  spotlight: new Map(), pendingSpotlight: new Set(), archiveBoard: null, angleFilter: '', batchId: '',
  marks: {}, markRevision: 0, pendingSelection: null };

function el(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function formatted(value) { return value ? hourFormat.format(new Date(value)) : '暂无'; }

function currentSnapshot() { return state.snapshots.find(row => row.id === state.snapshotId); }

function currentFallback() {
  return currentSnapshot()?.platforms.find(platform => platform.platform === state.platform)?.last_success;
}

function displayedSnapshotId() {
  return currentArchiveBoard() ? currentFallback().snapshot_id : state.snapshotId;
}

function spotlightKey() {
  return `${state.track}:${state.snapshotId}:${state.platform}:${state.unmatched}:${state.hours}`;
}

function archiveBoardKey() {
  const fallback = currentFallback();
  return fallback && `${state.track}:${state.snapshotId}:${state.platform}:${fallback.snapshot_id}`;
}

function currentArchiveBoard() {
  const board = state.archiveBoard;
  return board && board.key === archiveBoardKey() ? board.topics : null;
}

function currentSpotlight() {
  return currentArchiveBoard() || state.spotlight.get(spotlightKey());
}

function boardKindScope() {
  if (state.unmatched) return 'unmatched';
  return state.platform ? 'platform' : 'recommendation';
}

function syncBriefingChromeForArchiveMode(isRawArchive) {
  const raw = Boolean(isRawArchive);
  if ($('briefing-kind-switch')) $('briefing-kind-switch').hidden = raw;
  if ($('briefing-themes') && raw) $('briefing-themes').hidden = true;
  if ($('briefing-context-card')) $('briefing-context-card').hidden = raw;
  if ($('topic-options')) $('topic-options').hidden = raw;
  if ($('briefing-inline-trend') && raw) $('briefing-inline-trend').hidden = true;
  if ($('legacy-archive-trend')) $('legacy-archive-trend').hidden = !raw;
  if (raw) {
    if ($('briefing-detail-theme')) $('briefing-detail-theme').hidden = true;
    if ($('briefing-detail-kind')) $('briefing-detail-kind').hidden = true;
    if ($('briefing-detail-resonance')) $('briefing-detail-resonance').hidden = true;
    if ($('briefing-detail-carryover')) $('briefing-detail-carryover').hidden = true;
    if ($('briefing-detail-review-btn')) $('briefing-detail-review-btn').hidden = true;
    if ($('briefing-detail-meta')) $('briefing-detail-meta').hidden = true;
  }
}

async function toggleArchiveBoard() {
  const fallback = currentFallback();
  if (!fallback) return;
  if (currentArchiveBoard()) {
    state.archiveBoard = null;
    syncBriefingChromeForArchiveMode(false);
    clearTrend();
    if (typeof hotspotBriefing !== 'undefined' && hotspotBriefing.isActiveView()) {
      syncSnapshotChrome();
      void hotspotBriefing.loadAndRender({ preserveSelection: false });
      return;
    }
    renderBoard();
    if (!currentSpotlight()) void loadSpotlight();
    return;
  }
  const key = archiveBoardKey();
  const user = state.user;
  const platform = state.platform;
  const start = new Date(fallback.snapshot_id * 1000).toISOString();
  const end = new Date((fallback.snapshot_id + 3600) * 1000).toISOString();
  const params = new URLSearchParams({start, end, platform});
  $('archive-toggle').disabled = true;
  try {
    const data = await api(`/hotspots?${params}`);
    if (key !== archiveBoardKey() || user !== state.user) return;
    const source = data.snapshots[0]?.platforms[0];
    const topics = new Map();
    for (const entry of source?.items || []) {
      if (topics.has(entry.topic_id)) continue;
      topics.set(entry.topic_id, {
        topic_id: entry.topic_id, title: entry.title, in_board: true, last_seen_at: start,
        directions: [], grok_directions: [], rising: [],
        signals: [{...entry, platform, label: source.label}],
      });
    }
    state.archiveBoard = {key, topics};
    syncBriefingChromeForArchiveMode(true);
    clearTrend();
    renderBoard();
  } catch (error) {
    if (key === archiveBoardKey() || !state.user) showError(error);
  } finally {
    $('archive-toggle').disabled = false;
  }
}

function renderTrack() {
  for (const button of $('tracks').querySelectorAll('button[data-track]')) {
    button.setAttribute('aria-pressed', String(button.dataset.track === state.track));
  }
  $('angle-filter').replaceChildren(
    new Option('全部方向', ''), new Option('有 Grok 切入点', 'matched'),
    ...angleCategories[state.track].map(([value, title]) => new Option(title, value)),
  );
  $('angle-filter').value = state.angleFilter;
  $('insurance-track-intro').hidden = state.track !== 'insurance';
}

function syncSnapshotChrome() {
  const snapshot = currentSnapshot();
  const platforms = snapshot?.platforms || [];
  $('last-check').textContent = snapshot
    ? `快照时段 ${formatted(snapshot.scheduled_at)} · 采集完成 ${formatted(snapshot.captured_at)}（北京时间）`
    : '等待首轮小时快照';
  renderPlatforms(platforms);
  const fallback = currentFallback();
  const rawBoard = currentArchiveBoard();
  $('archive-toggle').hidden = !fallback;
  $('archive-toggle').textContent = rawBoard ? '返回事件精选' : '查看归档原榜';
}

async function api(path, method = 'GET', data) {
  const options = {method, cache: 'no-store'};
  if (data !== undefined) {
    options.headers = {'Content-Type': 'application/json'};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(`/api/v1${path}`, options);
  if (response.status === 401) {
    unlock(false);
    throw new Error('登录已失效，请重新登录');
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const issue = Array.isArray(body?.detail) ? body.detail[0] : null;
    const detail = issue ? issue.msg?.replace(/^Value error, /, '') : body?.detail;
    const error = new Error(typeof detail === 'string' ? detail : `请求失败（${response.status}）`);
    error.field = issue?.loc?.at(-1);
    throw error;
  }
  return response.json();
}

function isRestrictedAgent(user = state.user) {
  return Boolean(user && user.role === 'agent' && !user.is_super_admin && !user.can_manage_members);
}

function unlock(visible) {
  const isAgent = Boolean(visible && isRestrictedAgent(state.user));
  const showFullNav = Boolean(visible && !isAgent);
  $('access').hidden = visible;
  $('radar-layout').hidden = !visible;
  $('workspace').hidden = !visible;
  $('logout').hidden = !visible;
  if ($('agent-studio-link')) $('agent-studio-link').hidden = !visible;
  if ($('matrix-dashboard-link')) $('matrix-dashboard-link').hidden = !showFullNav;
  if ($('spark-studio-link')) $('spark-studio-link').hidden = !showFullNav;
  if ($('platform-insights-link')) $('platform-insights-link').hidden = !showFullNav;
  $('accounts-overview-link').hidden = !showFullNav;
  $('hotspot-dispatch-link').hidden = !showFullNav;
  $('desk-link').hidden = !showFullNav;
  $('hotspot-link').hidden = !showFullNav;
  if ($('lingxi-menu')) $('lingxi-menu').hidden = !showFullNav;
  if ($('agent-more-tools')) {
    $('agent-more-tools').hidden = true;
    $('agent-more-tools').open = false;
  }
  $('member-admin-link').hidden = !visible || !state.user.can_manage_members;
  $('publishing-link').hidden = !visible;
  $('publishing-link').textContent = isAgent ? '我的账号' : '账号管理';
  $('account-name').textContent = visible ? state.user.display_name : '';
  if (!visible) {
    state.revision++;
    state.trendRevision++;
    state.user = null;
    state.topic = null;
    state.chart = null;
    state.snapshots = [];
    state.snapshotId = null;
    state.platform = '';
    state.unmatched = false;
    state.spotlight.clear();
    state.pendingSpotlight.clear();
    state.archiveBoard = null;
    syncBriefingChromeForArchiveMode(false);
    state.angleFilter = '';
    state.batchId = '';
    state.markRevision++;
    state.marks = {};
    state.pendingSelection = null;
    $('login').hidden = false;
    $('activate').hidden = true;
    $('activation-toggle').hidden = false;
    $('activation-toggle').textContent = '使用邀请激活';
    $('change-password').hidden = true;
    $('change-password').reset();
    $('password-saved').hidden = true;
    editorialDesk.resetTopic();
    $('desk-choices').replaceChildren();
    $('desk-cases').replaceChildren();
    $('review-notes').replaceChildren();
    $('review-notes-more').hidden = true;
    if (typeof hotspotBriefing !== 'undefined') hotspotBriefing.reset();
    if (typeof agentStudio !== 'undefined') agentStudio.reset();
    publishingDesk.reset();
    matrixDesk.reset();
    lingxiReport.reset();
    overviewBoards.reset();
    enterpriseHub.reset();
  } else {
    publishingDesk.syncView();
  }
}

function showError(error) {
  const target = $('workspace').hidden ? $('login-status') : $('workspace-status');
  target.textContent = error.message;
  target.hidden = false;
}

async function loadDashboard() {
  if (!state.user || state.user.must_change_password || isRestrictedAgent(state.user)) return;
  const revision = ++state.revision;
  $('refresh').disabled = true;
  $('workspace-status').hidden = true;
  try {
    const data = await api('/hotspots?include_fallback=true');
    if (revision !== state.revision) return;
    const previous = state.snapshots[0]?.id;
    state.snapshots = data.snapshots;
    if (state.snapshotId === previous || !state.snapshots.some(row => row.id === state.snapshotId)) {
      state.snapshotId = data.snapshots[0]?.id;
    }
    $('login-status').textContent = '';
    unlock(true);
    $('snapshot').replaceChildren(...data.snapshots.map(row => new Option(formatted(row.scheduled_at), row.id, false, row.id === state.snapshotId)));
    $('snapshot').disabled = !data.snapshots.length;
    if (typeof hotspotBriefing !== 'undefined' && hotspotBriefing.isActiveView()) {
      syncSnapshotChrome();
      const trendFold = $('trend-disclosure');
      if (state.topic && trendFold?.open) void loadTrend();
      await Promise.all([loadMarks(revision), loadStorage(revision), hotspotBriefing.loadAndRender({ preserveSelection: true })]);
    } else {
      const currentTopic = state.topic;
      renderBoard();
      if (currentTopic && currentTopic === state.topic) void loadTrend();
      await Promise.all([loadMarks(revision), loadStorage(revision), loadSpotlight(revision)]);
    }
  } catch (error) {
    if (revision === state.revision || !state.user) showError(error);
  } finally {
    $('refresh').disabled = false;
  }
}

function pickPlatform(platform) {
  if (state.platform === platform) return;
  state.platform = platform;
  state.archiveBoard = null;
  syncBriefingChromeForArchiveMode(false);
  if (typeof hotspotBriefing !== 'undefined' && hotspotBriefing.isActiveView()) {
    syncSnapshotChrome();
    void hotspotBriefing.loadAndRender({ preserveSelection: false });
    return;
  }
  clearTrend();
  renderBoard();
  if (!currentSpotlight()) void loadSpotlight();
}

function renderPlatforms(platforms) {
  const usable = platforms.filter(item => item.status === 'fresh');
  const focused = $('platforms').contains(document.activeElement) ? document.activeElement.dataset.platform : '';
  $('coverage').textContent = `${usable.length}/${Object.keys(boardPlatforms).length} 个平台有近期榜单`;
  $('all-platforms').setAttribute('aria-pressed', String(!state.platform));
  $('platforms').replaceChildren(...Object.entries(boardPlatforms).map(([id, label]) => {
    const platform = platforms.find(item => item.platform === id);
    const fresh = platform?.status === 'fresh';
    const dataAt = platform?.data_at || platform?.last_success?.data_at;
    const time = dataAt ? `${fresh ? '' : '最近 '}${formatted(dataAt)}` : '暂无榜单';
    const button = el('button', undefined, `platform platform-${id}`);
    button.type = 'button';
    button.dataset.platform = id;
    button.dataset.fresh = String(fresh);
    button.setAttribute('aria-pressed', String(state.platform === id));
    button.title = [label, platform?.provider, time].filter(Boolean).join(' · ');
    const heading = el('span', undefined, 'platform-name');
    const icon = el('span', label[0], 'platform-icon');
    icon.setAttribute('aria-hidden', 'true');
    heading.append(icon, el('span', label));
    button.append(heading, el('span', time, 'platform-time'));
    return button;
  }));
  if (focused) $('platforms').querySelector(`[data-platform="${focused}"]`)?.focus({preventScroll: true});
}

function angleLabel(angle) {
  return angle.category || leads[angle.direction] || tracks[state.track];
}

function topicTitleMatches(topic, query) {
  return !query || topic.title.toLowerCase().includes(query) ||
    topic.signals.some(source => source.title.toLowerCase().includes(query));
}

function matchingAngles(topic, query = '') {
  const titleMatches = topicTitleMatches(topic, query);
  return (topic.grok_angles || []).filter(angle => {
    if (state.batchId && state.batchId !== angle.run_id) return false;
    if (state.angleFilter && state.angleFilter !== 'matched' &&
        state.angleFilter !== (angle.category || angle.direction)) return false;
    return titleMatches || [angle.angle, angle.reason, angleLabel(angle)].some(value => value.toLowerCase().includes(query));
  });
}

function renderBatches(topics) {
  const batches = new Map();
  for (const topic of topics) {
    for (const angle of topic.grok_angles || []) batches.set(angle.run_id, angle);
  }
  const batchSelect = $('inference-run');
  const options = [...batches.values()].sort((a, b) => b.stored_at.localeCompare(a.stored_at))
    .map(angle => new Option(`${formatted(angle.stored_at)} · ${angle.model}`, angle.run_id));
  if (state.batchId && !batches.has(state.batchId)) {
    const label = batchSelect.selectedOptions[0]?.textContent || state.batchId;
    options.unshift(new Option(label, state.batchId));
  }
  batchSelect.replaceChildren(new Option('全部批次', ''), ...options);
  batchSelect.value = state.batchId;
}

function renderBoard() {
  const snapshot = currentSnapshot();
  const platforms = snapshot?.platforms || [];
  $('last-check').textContent = snapshot ? `快照时段 ${formatted(snapshot.scheduled_at)} · 采集完成 ${formatted(snapshot.captured_at)}（北京时间）` : '等待首轮小时快照';
  renderPlatforms(platforms);
  const fallback = currentFallback();
  const rawBoard = currentArchiveBoard();
  const unmatched = state.unmatched && !rawBoard;
  $('angle-filters').hidden = !!rawBoard;
  $('angle-filter').value = state.angleFilter;
  $('unmatched-toggle').setAttribute('aria-pressed', String(unmatched));
  $('archive-toggle').hidden = !fallback;
  $('archive-toggle').textContent = rawBoard ? '返回事件精选' : '查看归档原榜';
  const tags = currentSpotlight();
  const ranked = [...(tags?.values() || [])];
  renderBatches(ranked);
  const boardKind = state.boardKinds[boardKindScope()];
  const limitEvents = !rawBoard && boardKind === 'event' && state.hours <= 24;
  $('board-kind').hidden = !!rawBoard;
  for (const button of $('board-kind').querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.dataset.kind === boardKind));
    if (button.dataset.kind === 'event') button.textContent = state.hours <= 24 ? '事件热点 Top 30' : '事件热点';
  }
  const isEvent = topic => topic.topic_kind === 'event';
  const platform = platforms.find(item => item.platform === state.platform);
  if (!state.platform) {
    $('ranking-title').textContent = unmatched ? '跨平台热点 · 未匹配 Grok' : '跨平台热点';
  } else {
    const label = rawBoard ? '归档原榜' : unmatched ? '未匹配 Grok' : tracks[state.track] + '热点';
    $('ranking-title').textContent = `${platform?.label || '平台'} · ${label}`;
  }
  const platformTopics = state.platform
    ? ranked.flatMap(topic => topic.signals.filter(source => source.platform === state.platform)
      .map(signal => ({...topic, title: signal.title, signals: [signal]})))
      .sort((a, b) => Number(b.in_board) - Number(a.in_board) || b.heat_score - a.heat_score ||
        a.signals[0].rank - b.signals[0].rank || a.topic_id - b.topic_id)
    : ranked;
  const scoped = rawBoard || boardKind === 'all' ? platformTopics : boardKind === 'event'
    ? platformTopics.filter(isEvent)
    : platformTopics.filter(topic => !isEvent(topic));
  const query = $('query').value.trim().toLowerCase();
  const angleFilterOn = !rawBoard && (state.angleFilter || state.batchId);
  const filtered = scoped.flatMap(topic => {
    const angles = matchingAngles(topic, query);
    if ((angleFilterOn && !angles.length) || (!topicTitleMatches(topic, query) && !angles.length)) return [];
    return [{topic, angles}];
  });
  // Filter members first so a matching follow-up can lead the group.
  const groups = new Map();
  for (const row of filtered) {
    const key = row.topic.event_group_id ?? row.topic.topic_id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  const grouped = [...groups.values()];
  const visible = limitEvents ? grouped.slice(0, 30) : grouped;
  const historyCount = visible.filter(group => group.every(({topic}) => !topic.in_board)).length;
  const count = grouped.length < filtered.length ? `${filtered.length} 条话题 · 聚合为 ${grouped.length} 组`
    : query || angleFilterOn ? `${filtered.length} 个匹配热点` : rawBoard ? `${scoped.length} 个话题`
    : unmatched ? `${scoped.length} 个话题在${tracks[state.track]}赛道尚无 Grok 切入点`
    : `${scoped.length} 个${tracks[state.track]}候选`;
  const fallbackTime = fallback && (fallback.data_at || new Date(fallback.snapshot_id * 1000));
  const period = state.hours >= 72 ? `近 ${state.hours / 24} 天` : `近 ${state.hours} 小时`;
  const archivedLabel = fallback && `${rawBoard ? '沿用' : '最近归档'} ${formatted(fallbackTime)} 榜单`;
  $('ranking-caption').textContent = [archivedLabel, !rawBoard && period, tags && count,
    visible.length < grouped.length && `显示前 ${visible.length} 条`,
    historyCount && `${historyCount} 个已下榜`].filter(Boolean).join(' · ');
  $('ranking-caption').title = state.platform ? '' : '微博 1.4，百度和头条 1.3，知乎 0.75，其他平台 1.0。按上榜名次和近两小时变化计分。';
  function topicButton({topic, angles}, position) {
    const topicId = topic.topic_id;
    const button = el('button', undefined, 'ranked-topic');
    button.type = 'button';
    button.dataset.topic = String(topicId);
    button.setAttribute('aria-pressed', String(topicId === state.topic));
    const content = el('span');
    content.append(el('span', topic.title, 'rank-topic-title'));
    const sources = topic.signals.map(source => `${source.label} 第 ${source.rank} 名`).join(' · ');
    content.append(el('small', topic.in_board ? sources : `上次上榜 ${formatted(topic.last_seen_at)} · ${sources}`));
    const badges = el('span', undefined, 'topic-tags');
    const rising = fallback ? [] : topic.rising.filter(signal => !state.platform || signal.platform === state.platform);
    if (rising.length) {
      const trend = el('span', '持续上升', 'tag tag-rise');
      trend.title = rising.map(point => `${point.label} ${point.ranks.join(' → ')}`).join(' · ');
      badges.append(trend);
    }
    if (state.track === 'health') badges.append(...topic.directions.map(direction => el('span', leads[direction], 'tag')));
    if (state.track === 'insurance') {
      const labels = [...new Set(angles.map(angle => angle.category).filter(Boolean))];
      badges.append(...labels.map(label => el('span', label, 'tag')));
    }
    if (!rawBoard && boardKind === 'backup') {
      const kinds = {evergreen: '常青', event: '历史事件', review: '待判断'};
      badges.append(el('span', kinds[topic.topic_kind] || '待判断', 'tag'));
    }
    if (angles.length) badges.append(el('span', `${angles.length} 个 Grok 切入点`, 'tag tag-angle'));
    if (!state.platform) badges.append(el('span', `热度 ${topic.heat_score.toFixed(1)}`, 'tag'));
    if (badges.childElementCount) content.append(badges);
    if (angles.length) content.append(el('small', angles[0].angle, 'rank-angle-preview'));
    button.append(el('span', String(position), 'rank'), content);
    button.addEventListener('click', () => {
      if (state.topic !== topicId) chooseTopic(topic, platforms);
      if (window.matchMedia('(max-width: 790px)').matches) $('topic-title').scrollIntoView({block: 'start'});
    });
    return button;
  }
  const expanded = new Set([...$('ranking').querySelectorAll('details[open]')].map(node => node.dataset.group));
  $('ranking').replaceChildren(...visible.map((group, index) => {
    const [lead, ...others] = group;
    const item = el('li');
    const position = state.platform ? lead.topic.signals[0].rank : index + 1;
    item.append(topicButton(lead, position));
    if (others.length) {
      const details = el('details', undefined, 'event-topics');
      details.dataset.group = String(lead.topic.event_group_id ?? lead.topic.topic_id);
      details.open = expanded.has(details.dataset.group) || others.some(({topic}) => topic.topic_id === state.topic);
      const sources = new Set(group.flatMap(({topic}) => topic.signals.map(signal => signal.platform)));
      const summary = el('summary', `同一事件 · 另 ${others.length} 条话题 · 共 ${sources.size} 个平台`);
      details.append(summary, ...others.map(row => topicButton(row, '↳')));
      item.append(details);
    }
    return item;
  }));
  if (!filtered.length) {
    const empty = !tags && snapshot ? '正在读取热点…' : query || angleFilterOn ? '当前条件下没有匹配的热点或切入点'
      : unmatched ? '这份榜单没有未匹配的话题' : '这个时段暂无匹配热点';
    $('ranking').append(el('li', empty, 'empty'));
  }
  const members = visible.flat();
  if (tags && !members.some(({topic}) => topic.topic_id === state.topic)) {
    const first = members.find(({angles}) => angles.length) || members[0];
    chooseTopic(first?.topic, platforms);
  } else {
    renderTopicSources(platforms);
    renderTopicAngles();
    void editorialDesk.syncOptions();
  }
}

function chooseTopic(topic, platforms) {
  clearTrend();
  $('selection-status').hidden = true;
  if (topic) {
    state.topic = topic.topic_id;
    $('topic-title').textContent = topic.title;
    markSelection();
    void loadTrend();
  }
  renderTopicSources(platforms);
  renderTopicAngles();
  void editorialDesk.syncOptions();
}

async function loadSpotlight(revision = state.revision) {
  const snapshotId = state.snapshotId;
  const track = state.track;
  const unmatched = state.unmatched;
  const key = spotlightKey();
  if (!snapshotId || state.pendingSpotlight.has(key)) return;
  const user = state.user;
  state.pendingSpotlight.add(key);
  try {
    const params = new URLSearchParams({track, unmatched, hours: state.hours, include_angles: 'true'});
    if (state.platform) params.set('platform', state.platform);
    else params.set('group_events', 'true');
    const data = await api(`/spotlight/${snapshotId}?${params}`);
    if (state.user !== user) return;
    state.spotlight.set(key, new Map(data.topics.map(topic => [topic.topic_id, topic])));
    if (spotlightKey() === key) renderBoard();
  } catch (error) {
    if (revision === state.revision && spotlightKey() === key) {
      showError(error);
      if (!currentSpotlight()) $('ranking').replaceChildren(el('li', '暂时无法读取赛道热点', 'empty'));
    }
  } finally {
    state.pendingSpotlight.delete(key);
  }
}

function renderTopicSources(platforms) {
  const highlight = currentSpotlight()?.get(state.topic);
  const fallback = currentFallback();
  const archived = fallback || highlight?.in_board === false;
  const sources = archived ? (highlight?.signals || []).filter(signal => !fallback || signal.platform === state.platform)
    : platforms.flatMap(platform => {
    const item = platform.items.find(entry => entry.topic_id === state.topic && /^https?:\/\//.test(entry.url));
    return item ? [{ label: platform.label, url: item.url }] : [];
  });
  const links = sources.filter(source => /^https?:\/\//.test(source.url)).map(source => {
    const link = el('a', `${archived ? '上次原榜' : '原榜'} · ${source.label}`);
    link.href = source.url;
    link.target = '_blank';
    link.rel = 'noreferrer';
    return link;
  });
  $('topic-sources').replaceChildren(...links);
}

function markSelection() {
  for (const button of $('ranking').querySelectorAll('button[data-topic]')) {
    const selected = Number(button.dataset.topic) === state.topic;
    button.setAttribute('aria-pressed', String(selected));
    if (selected && button.closest('details')) button.closest('details').open = true;
  }
}

function clearTrend() {
  state.topic = null;
  state.chart = null;
  state.trendRevision++;
  $('topic-title').textContent = '选择榜单中的话题';
  $('trend-status').textContent = '';
  $('legend').replaceChildren();
  $('point-detail').hidden = true;
  const canvas = $('chart');
  if (canvas) {
    const ctx = canvas.getContext('2d');
    if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
  }
  drawChart();
}

async function loadTrend() {
  const requestedTopic = state.topic;
  if (!requestedTopic) return;
  const revision = ++state.trendRevision;
  try {
    const hour = 3600000;
    const snapshotId = currentArchiveBoard() ? displayedSnapshotId() : state.snapshotId;
    const end = (snapshotId ? snapshotId * 1000 : Math.floor(Date.now() / hour) * hour) + hour;
    const params = new URLSearchParams({
      start: new Date(end - state.hours * hour).toISOString(),
      end: new Date(end).toISOString(),
    });
    const data = await api(`/topics/${requestedTopic}/trajectory?${params}`);
    if (revision !== state.trendRevision || requestedTopic !== state.topic) return;
    state.chart = data;
    $('topic-title').textContent = data.title;
    const series = data.series.filter(item => item.points.some(point => point.rank !== null));
    $('legend').replaceChildren(...series.map((item, index) => {
      const legend = el('span', item.label);
      const dot = el('b');
      dot.style.background = colors[index % colors.length];
      legend.prepend(dot);
      return legend;
    }));
    $('trend-status').textContent = series.length ? '没有名次记录的时段留空。' : '该时间段暂无上榜记录';
    renderPoints(data.series);
    drawChart();
  } catch (error) {
    if (revision === state.trendRevision) $('trend-status').textContent = error.message;
  }
}

function renderPoints(series) {
  const table = el('table');
  const headings = el('tr');
  headings.append(el('th', '北京时间'), ...series.map(item => el('th', item.label)));
  const head = el('thead');
  head.append(headings);
  const body = el('tbody');
  const pointCount = series[0]?.points.length || 0;
  for (let index = pointCount - 1; index >= 0; index--) {
    const row = el('tr');
    row.append(el('td', formatted(series[0].points[index].scheduled_at)), ...series.map(item => {
      const point = item.points[index];
      return el('td', point.rank === null ? statusLabel[point.status] || point.status : String(point.rank));
    }));
    body.append(row);
  }
  table.append(head, body);
  $('points').replaceChildren(table);
  $('point-detail').hidden = !pointCount;
}

function drawChart() {
  const canvas = $('chart');
  const { width, height } = canvas.getBoundingClientRect();
  if (width < 70 || height < 60) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext('2d');
  ctx.scale(ratio, ratio);
  ctx.font = '12px system-ui';
  const chart = state.chart;
  const series = chart?.series.filter(item => item.points.some(point => point.rank !== null)) || [];
  const x = index => 31 + index / Math.max(1, (chart?.window_hours || 1) - 1) * (width - 57);
  const y = rank => 16 + (rank - 1) / 29 * (height - 43);
  for (const rank of [1, 10, 20, 30]) {
    ctx.strokeStyle = '#d9e5eb'; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(28, y(rank)); ctx.lineTo(width - 12, y(rank)); ctx.stroke();
    ctx.fillStyle = '#53677c'; ctx.textAlign = 'right'; ctx.fillText(String(rank), 24, y(rank) + 4);
  }
  const timeline = chart?.series[0]?.points || [];
  const labels = Math.min(timeline.length, width < 420 ? 3 : 5);
  for (let i = 0; i < labels; i++) {
    const index = Math.round(i * (timeline.length - 1) / Math.max(1, labels - 1));
    const label = formatted(timeline[index].scheduled_at);
    ctx.fillStyle = '#53677c';
    ctx.textAlign = i === 0 ? 'left' : i === labels - 1 ? 'right' : 'center';
    ctx.fillText(i === 0 || chart.window_hours > 24 ? label : label.slice(-5), x(index), height - 6);
  }
  series.forEach((item, index) => {
    const color = colors[index % colors.length];
    ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = 2;
    ctx.beginPath();
    let continuous = false;
    item.points.forEach((point, i) => {
      if (point.rank === null) { continuous = false; return; }
      if (continuous) ctx.lineTo(x(i), y(point.rank)); else ctx.moveTo(x(i), y(point.rank));
      continuous = true;
    });
    ctx.stroke();
    item.points.forEach((point, i) => {
      if (point.rank === null) return;
      ctx.beginPath(); ctx.arc(x(i), y(point.rank), chart.window_hours > 48 ? 2 : 3.5, 0, Math.PI * 2); ctx.fill();
    });
  });
}

async function loadMarks(revision) {
  const markRevision = state.markRevision;
  try {
    const personal = await api('/desk/marks');
    if (revision !== state.revision || markRevision !== state.markRevision || state.pendingSelection) return;
    state.marks = personal.marks;
    renderTopicAngles();
  } catch {
    // Keep the last known personal marks when a refresh fails.
  }
}

function evidenceLinks(evidence) {
  const block = el('div', undefined, 'evidence-links');
  for (const entry of evidence) {
    const label = `${entry.label || entry.platform} 第 ${entry.rank} 名`;
    if (!/^https?:\/\//.test(entry.url || '')) { block.append(el('span', label)); continue; }
    const link = el('a', label);
    link.href = entry.url;
    link.target = '_blank';
    link.rel = 'noreferrer';
    block.append(link);
  }
  return block;
}

function renderTopicAngles() {
  const topic = currentSpotlight()?.get(state.topic);
  const angles = topic ? matchingAngles(topic, $('query').value.trim().toLowerCase()) : [];
  $('topic-angle-count').textContent = angles.length ? `${angles.length} 个切入点` : '';
  const body = $('topic-angle-list');
  if (!angles.length) {
    const message = currentArchiveBoard() ? '返回赛道候选可查看 Grok 切入点。'
      : !topic ? '选择热点查看切入点。' : '这个热点暂无符合当前筛选的 Grok 切入点。';
    body.replaceChildren(el('p', message, 'topic-angle-empty'));
    return;
  }
  body.replaceChildren(...angles.map(result => {
    const card = el('article', undefined, 'angle-card');
    const optionId = `grok:${result.run_id}:${result.result_index}`;
    card.dataset.selected = String(Boolean(state.marks[optionId]));
    const heading = el('div', undefined, 'angle-head');
    heading.append(el('span', angleLabel(result), 'tag tag-angle'), el('small', `批次 ${formatted(result.stored_at)}${result.model ? ` · ${result.model}` : ''}`));
    if (result.selected) heading.append(el('span', '历史选取', 'tag'));
    if (result.from_related_title) heading.append(el('span', `同事件词条：${result.from_related_title.slice(0, 18)}`, 'tag'));
    const actions = editorialDesk.angleActions({...result, option_id: optionId}, {
      option_id: optionId, run_id: result.run_id, result_index: result.result_index,
    });
    const matrix = el('button', '归属矩阵', 'quiet select-angle');
    matrix.type = 'button';
    matrix.addEventListener('click', () => { void matrixDesk.openAssignment(result.run_id, result); });
    actions.append(matrix);
    card.append(heading, el('h3', result.angle), el('p', result.reason), evidenceLinks(result.evidence), actions);
    return card;
  }));
}

function capacity(bytes) {
  if (bytes == null) return '待积累';
  return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GiB` : `${(bytes / 1024 ** 2).toFixed(2)} MiB`;
}

async function loadStorage(revision) {
  try {
    const data = await api('/storage');
    if (revision !== state.revision) return;
    const metrics = [['数据库占用', capacity(data.database_bytes)], ['磁盘可用', capacity(data.disk_free_bytes)],
      ['已保存记录', data.entry_count.toLocaleString('zh-CN')], ['日增估算', capacity(data.estimated_daily_bytes)]];
    $('storage-stats').replaceChildren(...metrics.map(([label, value]) => {
      const metric = el('div'); metric.append(el('span', label), el('strong', value)); return metric;
    }));
    $('storage-estimate').textContent = `${data.snapshot_count} 份快照 · 按当前数据库占用和采集小时数估算${data.low_disk ? ' · 磁盘空间偏低' : ''}`;
    const table = el('table');
    const header = table.createTHead().insertRow();
    header.append(el('th', '快照时间'), el('th', '新增记录'));
    const body = table.createTBody();
    for (const item of data.recent_hours) body.insertRow().append(el('td', formatted(item.scheduled_at)), el('td', String(item.entries)));
    $('storage-hours').replaceChildren(table);
    $('storage-detail').hidden = !data.recent_hours.length;
  } catch (error) {
    if (revision === state.revision) $('storage-stats').replaceChildren(el('p', error.message, 'empty'));
  }
}

$('refresh').addEventListener('click', loadDashboard);
$('archive-toggle').addEventListener('click', () => { void toggleArchiveBoard(); });
$('all-platforms').addEventListener('click', () => pickPlatform(''));
$('platforms').addEventListener('click', event => {
  const platform = event.target.closest('button')?.dataset.platform;
  if (platform) pickPlatform(platform);
});
$('unmatched-toggle').addEventListener('click', () => {
  state.unmatched = !state.unmatched;
  state.angleFilter = '';
  state.batchId = '';
  clearTrend();
  renderBoard();
  if (!currentSpotlight()) void loadSpotlight();
});
function applyAngleFilters() {
  state.angleFilter = $('angle-filter').value;
  state.batchId = $('inference-run').value;
  if (state.unmatched && (state.angleFilter || state.batchId)) {
    state.unmatched = false;
    clearTrend();
  }
  renderBoard();
  if (!currentSpotlight()) void loadSpotlight();
}
$('angle-filter').addEventListener('change', applyAngleFilters);
$('inference-run').addEventListener('change', applyAngleFilters);
$('board-kind').addEventListener('click', event => {
  const kind = event.target.closest('button')?.dataset.kind;
  const scope = boardKindScope();
  if (!kind || state.boardKinds[scope] === kind) return;
  state.boardKinds[scope] = kind;
  clearTrend();
  renderBoard();
});
$('tracks').addEventListener('click', event => {
  const track = event.target.closest('button')?.dataset.track;
  if (!track || track === state.track) return;
  state.track = track;
  const url = new URL(location.href);
  url.searchParams.set('track', track);
  history.replaceState(null, '', url);
  state.platform = '';
  state.archiveBoard = null;
  syncBriefingChromeForArchiveMode(false);
  state.angleFilter = '';
  state.batchId = '';
  $('query').value = '';
  $('selection-status').hidden = true;
  clearTrend();
  renderTrack();
  renderBoard();
  void loadSpotlight();
  void editorialDesk.load();
  void matrixDesk.refresh();
});
$('snapshot').addEventListener('change', () => {
  state.snapshotId = Number($('snapshot').value);
  state.archiveBoard = null;
  syncBriefingChromeForArchiveMode(false);
  if (typeof hotspotBriefing !== 'undefined' && hotspotBriefing.isActiveView()) {
    syncSnapshotChrome();
    void hotspotBriefing.loadAndRender({ preserveSelection: false });
    return;
  }
  clearTrend();
  renderBoard();
  void loadSpotlight();
});
$('query').addEventListener('input', () => {
  if (typeof hotspotBriefing !== 'undefined' && hotspotBriefing.isActiveView()) {
    hotspotBriefing.renderList({ preserveSelection: true });
    return;
  }
  renderBoard();
});
$('range').addEventListener('click', event => {
  const hours = event.target.dataset.hours;
  if (!hours) return;
  state.hours = Number(hours);
  for (const choice of $('range').querySelectorAll('button')) choice.setAttribute('aria-pressed', String(choice.dataset.hours === hours));
  if (typeof hotspotBriefing !== 'undefined' && hotspotBriefing.isActiveView()) {
    void hotspotBriefing.loadAndRender({ preserveSelection: true });
    if ($('trend-disclosure')?.open) void loadTrend();
    return;
  }
  renderBoard();
  void loadSpotlight();
  void loadTrend();
});
new ResizeObserver(drawChart).observe($('chart'));
window.setInterval(() => { if (document.visibilityState === 'visible') void loadDashboard(); }, 60000);
renderTrack();
