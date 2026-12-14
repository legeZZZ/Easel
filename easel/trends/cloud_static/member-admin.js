'use strict';

const memberAdmin = (() => {
  const panel = $('member-admin');
  const days = $('login-report-days');
  const modeControls = $('member-create-modes');
  const directForm = $('member-direct-form');
  const batchForm = $('member-batch-form');
  const inviteForm = $('invite-form');
  const inviteUrl = $('member-invite-url');
  const inviteResult = $('invite-result');
  const provisionResult = $('member-provision-result');
  const provisionCard = $('member-provision-card');
  const provisionCsvBtn = $('member-provision-csv');
  const editDialog = $('member-edit-dialog');
  const editForm = $('member-edit-form');
  const recent = $('login-activity');

  const frequencies = {high: '高频', medium: '中频', low: '低频', none: '本期未登录'};
  const roles = {agent: '普通账号', editor: '管理员账号', admin: '管理员账号'};
  const states = {
    active: '正常启用',
    pending: '待激活邀请',
    invitation_expired: '邀请已过期',
    disabled: '已停用',
  };
  const actions = {
    login: '登录',
    activate: '接受邀请并登录',
    logout: '退出',
    password_change: '修改个人密码',
    invite: '生成邀请链接',
    create_member: '创建初始化账号',
    reset_password: '重置初始密码',
    update_member: '修改角色或机构',
    disable_member: '停用账号',
    enable_member: '启用账号',
  };
  const dateTime = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  });
  const PW_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789';
  const HEX_ALPHABET = '0123456789abcdef';

  let current = null;
  let createMode = 'direct';
  let lastProvisionedBatch = [];
  let editingMember = null;
  let reportRequest = 0;
  let activityRequest = 0;

  function status(id, text, error = false) {
    const message = $(id);
    if (!message) return;
    message.textContent = text;
    message.classList.toggle('error', error);
  }

  function at(value) { return value ? dateTime.format(new Date(value)) : '—'; }

  function randomChars(alphabet, len) {
    const bytes = new Uint8Array(len);
    crypto.getRandomValues(bytes);
    let out = '';
    for (let i = 0; i < len; i++) {
      out += alphabet[bytes[i] % alphabet.length];
    }
    return out;
  }

  function randomPassword() {
    return `Aimcn-${randomChars(PW_ALPHABET, 8)}`;
  }

  function randomUsername() {
    return `ag-${randomChars(HEX_ALPHABET, 6)}`;
  }

  function roleLabel(item) {
    if (item.is_super_admin) return '超级管理员';
    return roles[item.role] || '普通账号';
  }

  function switchCreateMode(nextMode) {
    createMode = nextMode;
    if (modeControls) {
      for (const btn of modeControls.querySelectorAll('button[data-mode]')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.mode === createMode));
      }
    }
    if (directForm) directForm.hidden = createMode !== 'direct';
    if (batchForm) batchForm.hidden = createMode !== 'batch';
    if (inviteForm) inviteForm.hidden = createMode !== 'invite';
  }

  function formatProvisionWechatText(items, isReset = false) {
    const siteUrl = location.origin;
    if (items.length === 1) {
      const m = items[0];
      return [
        isReset ? '【AIMCN 运营工作台初始密码已重置】' : '【AIMCN 运营工作台账号已开通】',
        `登录网址：${siteUrl}`,
        `姓名：${m.display_name}（${m.org || '总部'} · ${roleLabel(m)}）`,
        `登录账号：${m.username}`,
        `初始密码：${m.initial_password}`,
        '首次登录后请按页面提示设置个人新密码（至少 8 位）。',
      ].join('\n');
    }
    const lines = [
      `【AIMCN 运营工作台批量开通清单（共 ${items.length} 人）】`,
      `登录网址：${siteUrl}`,
      '首次登录后请按页面提示设置个人新密码（至少 8 位）：',
      '----------------------------------------',
    ];
    items.forEach((m, idx) => {
      lines.push(
        `${idx + 1}. ${m.display_name}（${m.org || '总部'} · ${roleLabel(m)}）｜账号：${m.username}｜初始密码：${m.initial_password}`
      );
    });
    return lines.join('\n');
  }

  function sanitizeCsvCell(val) {
    const text = val == null ? '' : String(val);
    const trimmed = text.replace(/^[\s]+/, '');
    const safe = /^[=+\-@\t\r]/.test(trimmed) ? `'${text}` : text;
    return `"${safe.replace(/"/g, '""')}"`;
  }

  function downloadProvisionCsv(items) {
    if (!items.length) return;
    const siteUrl = location.origin;
    const headers = ['姓名', '登录账号', '初始密码', '账号角色', '所属机构', '登录网址'];
    const rows = [headers.map(sanitizeCsvCell).join(',')];
    for (const m of items) {
      rows.push([
        m.display_name,
        m.username,
        m.initial_password,
        roleLabel(m),
        m.org || '总部',
        siteUrl,
      ].map(sanitizeCsvCell).join(','));
    }
    const blob = new Blob(['\uFEFF' + rows.join('\r\n')], {type: 'text/csv;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const link = el('a');
    link.href = url;
    const stamp = new Date().toISOString().slice(0, 10);
    link.download = `工作台初始化账号清单-${stamp}.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  function showProvisionedResult(items, isReset = false) {
    lastProvisionedBatch = items;
    inviteResult.hidden = true;
    provisionCard.value = formatProvisionWechatText(items, isReset);
    provisionCard.rows = Math.min(14, Math.max(6, items.length + 5));
    provisionCsvBtn.hidden = items.length < 1;
    provisionResult.hidden = false;
    provisionResult.scrollIntoView({block: 'nearest'});
  }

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

  function openEditMemberDialog(item) {
    if (!editDialog || !editForm) return;
    editingMember = item;
    const isSelf = Number(item.id) === Number(state.user?.id);
    $('member-edit-subtitle').textContent = isSelf
      ? `登录账号：${item.username}（当前登录本人账号，不可取消本人超级管理员身份）`
      : `登录账号：${item.username}`;
    editForm.elements.display_name.value = item.display_name || '';
    editForm.elements.role.value = item.role === 'admin' ? 'admin' : 'agent';
    editForm.elements.org.value = item.org || '总部';
    editForm.elements.is_super_admin.checked = Boolean(item.is_super_admin);
    editForm.elements.is_super_admin.disabled = isSelf;
    editForm.elements.role.disabled = isSelf || Boolean(item.is_super_admin);
    status('member-edit-status', '');
    if (!editDialog.open) editDialog.showModal();
  }

  async function handleResetPassword(item, buttonEl) {
    if (!window.confirm(`确定为「${item.display_name}（${item.username}）」重置初始密码吗？\n重置后对方当前登录会话将立即下线，使用新初始密码登录后须重设个人密码。`)) {
      return;
    }
    const user = current;
    buttonEl.disabled = true;
    status('member-invite-status', `正在为 ${item.display_name} 重置初始密码…`);
    try {
      const res = await api(`/desk/members/${item.id}/reset-password`, 'POST', {});
      if (current !== user) return;
      showProvisionedResult([res], true);
      status('member-invite-status', `已重置 ${res.display_name}（${res.username}）的初始密码，请复制下方信息私发给对方。`);
      void loadReport();
      if (recent.open) void loadActivity();
    } catch (error) {
      if (current === user) status('member-invite-status', error.message, true);
    } finally {
      buttonEl.disabled = false;
    }
  }

  async function handleToggleDisabled(item, buttonEl) {
    const nextDisabled = !item.disabled;
    const verb = nextDisabled ? '停用' : '重新启用';
    if (nextDisabled && !window.confirm(`确定停用「${item.display_name}（${item.username}）」吗？\n停用后该账号将立即退出且无法登录工作台（历史数据保留）。`)) {
      return;
    }
    const user = current;
    buttonEl.disabled = true;
    status('login-report-status', `正在${verb} ${item.display_name}…`);
    try {
      await api(`/desk/members/${item.id}`, 'PATCH', {disabled: nextDisabled});
      if (current !== user) return;
      await loadReport();
      if (recent.open) void loadActivity();
    } catch (error) {
      if (current === user) status('login-report-status', error.message, true);
    } finally {
      buttonEl.disabled = false;
    }
  }

  function renderReport(data) {
    const counts = {high: 0, medium: 0, low: 0, none: 0};
    for (const item of data.items) {
      if (!item.disabled && Object.hasOwn(counts, item.frequency)) counts[item.frequency]++;
    }
    $('login-report-summary').replaceChildren(...Object.entries(counts).map(([key, count]) => {
      const tile = el('div', undefined, 'member-usage-tile');
      tile.append(el('dt', frequencies[key]), el('dd', `${count} 人`));
      return tile;
    }));
    renderTable(
      $('login-report-table'),
      ['成员', '机构', '角色', '账号状态', '活跃频率', '登录天数', '登录次数', '最近登录（北京时间）', '管理操作'],
      data.items.map(item => {
        const isSelf = Number(item.id) === Number(state.user?.id);
        const name = el('td');
        name.append(el('strong', isSelf ? `${item.display_name}（本人）` : item.display_name), el('small', item.username));

        const roleCell = el('td');
        const roleCls = item.is_super_admin ? 'role-super' : (item.role === 'admin' ? 'role-admin' : 'role-agent');
        roleCell.append(el('span', roleLabel(item), `member-role-badge ${roleCls}`));

        const stateCell = el('td');
        const stCls = item.disabled ? 'state-disabled' : (item.status === 'active' ? 'state-active' : 'state-pending');
        stateCell.append(el('span', states[item.status] || item.status, `member-state-badge ${stCls}`));
        if (!item.disabled && item.status === 'active' && item.must_change_password) {
          stateCell.append(el('span', '待改初始密码', 'member-state-badge state-setup'));
        }

        const level = el('td');
        level.append(el('span', frequencies[item.frequency] || item.frequency, `member-frequency frequency-${item.frequency}`));

        const opsCell = el('td');
        const ops = el('div', undefined, 'member-row-actions');
        if (item.id) {
          const editBtn = el('button', '改角色/机构', 'quiet');
          editBtn.type = 'button';
          editBtn.addEventListener('click', () => openEditMemberDialog(item));
          ops.append(editBtn);

          if (!isSelf) {
            const resetBtn = el('button', '重置密码', 'quiet');
            resetBtn.type = 'button';
            resetBtn.addEventListener('click', () => { void handleResetPassword(item, resetBtn); });
            ops.append(resetBtn);

            const toggleBtn = el('button', item.disabled ? '启用' : '停用', 'quiet');
            toggleBtn.type = 'button';
            toggleBtn.addEventListener('click', () => { void handleToggleDisabled(item, toggleBtn); });
            ops.append(toggleBtn);
          }
        }
        opsCell.append(ops);

        return [
          name,
          el('td', item.org || '总部'),
          roleCell,
          stateCell,
          level,
          el('td', String(item.active_days)),
          el('td', String(item.login_count)),
          el('td', at(item.last_login_at)),
          opsCell,
        ];
      }),
    );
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
    status('login-report-status', '正在读取成员与登录报表…');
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
    container.textContent = '正在读取操作与登录记录…';
    try {
      const data = await api('/desk/activity');
      if (current !== user || request !== activityRequest) return;
      if (data.items.length) {
        renderTable(container, ['时间（北京时间）', '操作人', '登录账号', '动作明细'], data.items.map(item => {
          const actionText = actions[item.action] || item.action;
          const detail = item.target_display_name || item.target_username
            ? `${actionText}（对象：${item.target_display_name || ''}${item.target_username ? ` / ${item.target_username}` : ''}）`
            : actionText;
          return [at(item.occurred_at), item.display_name, item.username, detail].map(value => el('td', value));
        }));
      } else {
        container.textContent = '暂无记录。';
      }
    } catch (error) {
      if (current === user && request === activityRequest) container.textContent = error.message;
    }
  }

  function resetDirectFormDefaults() {
    if (!directForm) return;
    directForm.reset();
    directForm.elements.initial_password.value = randomPassword();
  }

  function syncView(visible) {
    panel.hidden = !visible;
    $('member-admin-link').setAttribute('aria-current', visible ? 'page' : 'false');
    const next = visible ? state.user : null;
    if ((current?.user || null) === next) return;
    current = next ? {user: next} : null;
    reportRequest++;
    activityRequest++;
    lastProvisionedBatch = [];
    editingMember = null;
    if (editDialog?.open) editDialog.close();
    switchCreateMode('direct');
    resetDirectFormDefaults();
    if (batchForm) batchForm.reset();
    if (inviteForm) inviteForm.reset();
    inviteResult.hidden = true;
    inviteUrl.value = '';
    provisionResult.hidden = true;
    provisionCard.value = '';
    recent.open = false;
    status('member-invite-status', '');
    for (const id of ['login-report-summary', 'login-report-table', 'login-activity-items']) $(id).replaceChildren();
    if (!visible) return;
    window.scrollTo(0, 0);
    $('member-admin-title').focus({preventScroll: true});
    void loadReport();
  }

  modeControls?.addEventListener('click', event => {
    const mode = event.target.closest('button[data-mode]')?.dataset.mode;
    if (!mode || mode === createMode) return;
    switchCreateMode(mode);
    status('member-invite-status', '');
  });

  $('member-gen-username')?.addEventListener('click', () => {
    if (!directForm) return;
    directForm.elements.username.value = randomUsername();
    directForm.elements.username.focus();
  });

  $('member-gen-password')?.addEventListener('click', () => {
    if (!directForm) return;
    directForm.elements.initial_password.value = randomPassword();
    directForm.elements.initial_password.focus();
  });

  directForm?.addEventListener('submit', async event => {
    event.preventDefault();
    const user = current;
    const submitBtn = directForm.querySelector('[type="submit"]');
    if (!user || submitBtn.disabled) return;
    const raw = Object.fromEntries(new FormData(directForm));
    const payload = {
      display_name: (raw.display_name || '').trim(),
      username: (raw.username || '').trim().toLowerCase(),
      role: raw.role || 'agent',
      org: raw.org || '总部',
    };
    const pw = (raw.initial_password || '');
    if (pw.trim()) payload.initial_password = pw;
    submitBtn.disabled = true;
    status('member-invite-status', '正在创建初始化账号…');
    try {
      const created = await api('/desk/members', 'POST', payload);
      if (current !== user) return;
      showProvisionedResult([created], false);
      resetDirectFormDefaults();
      status('member-invite-status', `已创建 ${created.display_name}（${created.username} · ${roleLabel(created)}），请复制下方开通信息私发给成员。`);
      void loadReport();
      if (recent.open) void loadActivity();
    } catch (error) {
      if (current === user) status('member-invite-status', error.message, true);
    } finally {
      if (current === user) submitBtn.disabled = false;
    }
  });

  batchForm?.addEventListener('submit', async event => {
    event.preventDefault();
    const user = current;
    const submitBtn = batchForm.querySelector('[type="submit"]');
    if (!user || submitBtn.disabled) return;
    const raw = Object.fromEntries(new FormData(batchForm));
    const lines = String(raw.lines || '')
      .split(/\r?\n/)
      .map(line => line.trim())
      .filter(Boolean);
    if (!lines.length) {
      status('member-invite-status', '请至少填写 1 行成员姓名', true);
      return;
    }
    if (lines.length > 50) {
      status('member-invite-status', '单次批量创建最多支持 50 人，请分批提交', true);
      return;
    }
    const items = [];
    for (let idx = 0; idx < lines.length; idx++) {
      const parts = lines[idx].split(/[,，\t]+/).map(s => s.trim());
      if (parts.filter(Boolean).length > 2 || parts.length > 2 && parts.slice(2).some(Boolean)) {
        status('member-invite-status', `第 ${idx + 1} 行格式有误：每行最多填「姓名」或「姓名,登录账号」两列（初始密码由系统自动生成）`, true);
        return;
      }
      const displayName = parts[0] || '';
      const uname = (parts[1] || '').toLowerCase();
      if (!displayName) {
        status('member-invite-status', `第 ${idx + 1} 行缺少成员姓名`, true);
        return;
      }
      items.push({
        display_name: displayName,
        username: uname,
        role: raw.role || 'agent',
        org: raw.org || '总部',
      });
    }
    submitBtn.disabled = true;
    status('member-invite-status', `正在批量创建 ${items.length} 个初始化账号…`);
    try {
      const res = await api('/desk/members/batch', 'POST', {items});
      if (current !== user) return;
      showProvisionedResult(res.items || [], false);
      batchForm.elements.lines.value = '';
      status('member-invite-status', `已成功批量创建 ${res.count} 个账号，可一键复制全部信息或下载 CSV 清单。`);
      void loadReport();
      if (recent.open) void loadActivity();
    } catch (error) {
      if (current === user) status('member-invite-status', error.message, true);
    } finally {
      if (current === user) submitBtn.disabled = false;
    }
  });

  inviteForm?.addEventListener('submit', async event => {
    event.preventDefault();
    const user = current;
    const createBtn = inviteForm.querySelector('[type="submit"]');
    if (!user || createBtn.disabled) return;
    createBtn.disabled = true;
    status('member-invite-status', '正在生成邀请链接…');
    try {
      const data = await api('/desk/invitations', 'POST', Object.fromEntries(new FormData(inviteForm)));
      if (current !== user) return;
      const url = new URL('/', location.origin);
      url.hash = new URLSearchParams({invite: data.code}).toString();
      provisionResult.hidden = true;
      inviteUrl.value = url.href;
      inviteResult.hidden = false;
      inviteForm.reset();
      status('member-invite-status', `已生成 ${data.username} 的邀请链接，${at(data.expires_at)} 到期。请私发给对应成员。`);
      void loadReport();
      if (recent.open) void loadActivity();
    } catch (error) {
      if (current === user) status('member-invite-status', error.message, true);
    } finally {
      if (current === user) createBtn.disabled = false;
    }
  });

  editForm?.elements.is_super_admin?.addEventListener('change', () => {
    if (editForm.elements.is_super_admin.checked) {
      editForm.elements.role.value = 'admin';
      editForm.elements.role.disabled = true;
    } else if (editingMember && Number(editingMember.id) !== Number(state.user?.id)) {
      editForm.elements.role.disabled = false;
    }
  });

  $('member-edit-cancel')?.addEventListener('click', () => {
    if (editDialog?.open) editDialog.close();
  });

  editForm?.addEventListener('submit', async event => {
    event.preventDefault();
    if (!editingMember || !current) return;
    const submitBtn = editForm.querySelector('[type="submit"]');
    if (submitBtn.disabled) return;
    const isSelf = Number(editingMember.id) === Number(state.user?.id);
    const isSuper = isSelf ? true : Boolean(editForm.elements.is_super_admin.checked);
    const payload = {
      display_name: editForm.elements.display_name.value.trim(),
      org: editForm.elements.org.value,
      is_super_admin: isSuper,
      role: isSuper ? 'admin' : editForm.elements.role.value,
    };
    submitBtn.disabled = true;
    status('member-edit-status', '正在保存…');
    try {
      await api(`/desk/members/${editingMember.id}`, 'PATCH', payload);
      if (editDialog?.open) editDialog.close();
      if (isSelf && state.user) {
        state.user.display_name = payload.display_name;
        state.user.org = payload.org;
        $('account-name').textContent = payload.display_name;
      }
      await loadReport();
      if (recent.open) void loadActivity();
    } catch (error) {
      status('member-edit-status', error.message, true);
    } finally {
      submitBtn.disabled = false;
    }
  });

  provisionCard?.addEventListener('focus', () => provisionCard.select());
  $('member-provision-copy')?.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(provisionCard.value);
      status('member-invite-status', '已复制账号与初始密码开通信息，可直接粘贴发给成员。');
    } catch {
      provisionCard.focus();
      status('member-invite-status', '请复制已选中的开通信息。');
    }
  });
  provisionCsvBtn?.addEventListener('click', () => {
    downloadProvisionCsv(lastProvisionedBatch);
  });

  inviteUrl?.addEventListener('focus', () => inviteUrl.select());
  $('member-invite-copy')?.addEventListener('click', async () => {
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
