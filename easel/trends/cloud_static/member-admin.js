'use strict';

const memberAdmin = (() => {
  const panel = $('member-admin');
  const days = $('login-report-days');
  const invite = $('invite-form');
  const create = invite.querySelector('[type="submit"]');
  const inviteUrl = $('member-invite-url');
  const inviteResult = $('invite-result');
  const recent = $('login-activity');
  const frequencies = {high: '高频', medium: '中频', low: '低频', none: '本期未登录'};
  const roles = {agent: '代理人', editor: '运营', admin: '管理员'};
  const states = {active: '已开通', pending: '待激活', invitation_expired: '邀请已过期'};
  const actions = {login: '登录', activate: '接受邀请并登录', logout: '退出'};
  const dateTime = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', year: 'numeric',
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
  let current = null;
  let reportRequest = 0;
  let activityRequest = 0;

  function status(id, text, error = false) {
    const message = $(id);
    message.textContent = text;
    message.classList.toggle('error', error);
  }

  function at(value) { return value ? dateTime.format(new Date(value)) : '—'; }

  function renderTable(container, headings, rows) {
    const grid = el('table');
    const header = grid.createTHead().insertRow();
    for (const heading of headings) {
      const cell = el('th', heading);
      cell.scope = 'col';
      header.append(cell);
    }
    const body = grid.createTBody();
    for (const cells of rows) body.insertRow().append(...cells);
    container.replaceChildren(grid);
  }

  function renderReport(data) {
    const counts = {high: 0, medium: 0, low: 0, none: 0};
    for (const item of data.items) counts[item.frequency]++;
    $('login-report-summary').replaceChildren(...Object.entries(counts).map(([key, count]) => {
      const tile = el('div', undefined, 'member-usage-tile');
      tile.append(el('dt', frequencies[key]), el('dd', `${count} 人`));
      return tile;
    }));
    renderTable($('login-report-table'),
      ['成员', '机构', '角色', '开通状态', '频率', '登录天数', '成功登录次数', '最近登录（北京时间）'],
      data.items.map(item => {
        const name = el('td');
        name.append(el('strong', item.display_name), el('small', item.username));
        const level = el('td');
        level.append(el('span', frequencies[item.frequency], `member-frequency frequency-${item.frequency}`));
        return [name, el('td', item.org || '总部'), el('td', roles[item.role]), el('td', states[item.status]), level,
          el('td', String(item.active_days)), el('td', String(item.login_count)), el('td', at(item.last_login_at))];
      }));
    const coverage = data.observed_days < data.days && data.first_record_day
      ? `有效记录自 ${data.first_record_day} 起。频率按已覆盖的 ${data.observed_days} 天计算。` : '';
    const frequencyGuide = data.high_days > data.medium_days
      ? `高频 ≥${data.high_days} 天，中频 ≥${data.medium_days} 天，其余有登录为低频。`
      : `高频 ≥${data.high_days} 天，其余有登录为低频。`;
    status('login-report-status', [
      `${data.start_day} 至 ${data.end_day}（北京时间，含今日）`,
      coverage,
      data.observed_days ? frequencyGuide : '暂无成功登录记录。',
      '同日多次登录记 1 个登录日，接受邀请后首次进入也计入。',
    ].filter(Boolean).join(' '));
  }

  async function loadReport() {
    const user = current;
    const request = ++reportRequest;
    status('login-report-status', '正在读取登录报表…');
    try {
      const data = await api(`/desk/login-report?days=${days.value}`);
      if (current === user && request === reportRequest) renderReport(data);
    } catch (error) {
      if (current === user && request === reportRequest) {
        $('login-report-summary').replaceChildren();
        $('login-report-table').replaceChildren();
        status('login-report-status', error.message, true);
      }
    }
  }

  async function loadActivity() {
    const user = current;
    const request = ++activityRequest;
    const container = $('login-activity-items');
    container.textContent = '正在读取登录记录…';
    try {
      const data = await api('/desk/activity');
      if (current !== user || request !== activityRequest) return;
      if (data.items.length) {
        renderTable(container, ['时间（北京时间）', '成员', '登录账号', '操作'], data.items.map(item =>
          [at(item.occurred_at), item.display_name, item.username, actions[item.action]].map(value => el('td', value))));
      } else container.textContent = '暂无登录记录。';
    } catch (error) {
      if (current === user && request === activityRequest) container.textContent = error.message;
    }
  }

  function syncView(visible) {
    panel.hidden = !visible;
    $('member-admin-link').setAttribute('aria-current', visible ? 'page' : 'false');
    const next = visible ? state.user : null;
    if ((current?.user || null) === next) return;
    current = next ? {user: next} : null;
    reportRequest++;
    activityRequest++;
    invite.reset();
    create.disabled = false;
    inviteResult.hidden = true;
    inviteUrl.value = '';
    recent.open = false;
    status('member-invite-status', '');
    for (const id of ['login-report-summary', 'login-report-table', 'login-activity-items']) $(id).replaceChildren();
    if (!visible) return;
    window.scrollTo(0, 0);
    $('member-admin-title').focus({preventScroll: true});
    void loadReport();
  }

  invite.addEventListener('submit', async event => {
    event.preventDefault();
    const user = current;
    if (!user || create.disabled) return;
    create.disabled = true;
    status('member-invite-status', '正在生成邀请…');
    try {
      const data = await api('/desk/invitations', 'POST', Object.fromEntries(new FormData(invite)));
      if (current !== user) return;
      const url = new URL('/', location.origin);
      url.hash = new URLSearchParams({invite: data.code}).toString();
      inviteUrl.value = url.href;
      inviteResult.hidden = false;
      invite.reset();
      status('member-invite-status', `已生成 ${data.username} 的邀请，${at(data.expires_at)} 到期。请私发给对应成员。`);
      void loadReport();
    } catch (error) {
      if (current === user) status('member-invite-status', error.message, true);
    } finally {
      if (current === user) create.disabled = false;
    }
  });

  inviteUrl.addEventListener('focus', () => inviteUrl.select());
  $('member-invite-copy').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(inviteUrl.value);
      status('member-invite-status', '已复制邀请链接。请私发给对应成员。');
    } catch {
      inviteUrl.focus();
      status('member-invite-status', '请复制已选中的邀请链接。');
    }
  });
  days.addEventListener('change', () => { if (current) void loadReport(); });
  $('login-report-refresh').addEventListener('click', () => {
    if (!current) return;
    void loadReport();
    if (recent.open) void loadActivity();
  });
  recent.addEventListener('toggle', () => { if (current && recent.open) void loadActivity(); });
  return {syncView};
})();
