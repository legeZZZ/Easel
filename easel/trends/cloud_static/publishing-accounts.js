'use strict';

const publishingDesk = (() => {
  const endpoint = '/desk/publishing-accounts';
  const platformNames = {douyin: '抖音', xiaohongshu: '小红书', wechat_channels: '微信视频号', kuaishou: '快手'};
  const panel = $('publishing-accounts');
  const form = $('publishing-form');
  const list = $('publishing-list');
  const status = $('publishing-status');
  const formStatus = $('publishing-form-status');
  const scopeControls = $('publishing-scope');
  const filter = $('publishing-platform');
  const add = $('publishing-add');
  const submit = form.querySelector('button[type="submit"]');
  const saveWithoutLink = $('publishing-save-without-link');
  const audiencePicker = $('publishing-audience-tree');
  const audienceCount = $('publishing-audience-count');
  const audienceLimit = 12;
  let scope = 'team';
  let items = [];
  let audienceTree = [];
  let audienceLabels = new Map();
  const selectedAudiences = new Set();
  let editing = null;
  let opened = false;
  let lastHash = '';
  let listRequest = 0;
  let formVersion = 0;

  function updateScope() {
    $('publishing-list-title').textContent = scope === 'team' ? '团队账号' : '我的账号';
    for (const button of scopeControls.querySelectorAll('button')) {
      button.setAttribute('aria-pressed', String(button.dataset.scope === scope));
    }
  }

  function closeForm() {
    formVersion++;
    form.hidden = true;
    form.reset();
    selectedAudiences.clear();
    editing = null;
    submit.disabled = false;
    saveWithoutLink.hidden = true;
    formStatus.textContent = '';
  }

  function showAudienceCount() {
    audienceCount.textContent = selectedAudiences.size ? `已选 ${selectedAudiences.size} 项` : '';
  }

  function renderAudiencePicker() {
    audiencePicker.replaceChildren(...audienceTree.map(group => {
      const branch = el('details');
      branch.open = group.children.some(item => selectedAudiences.has(item.id));
      branch.append(el('summary', group.label));
      const leaves = el('div', undefined, 'publishing-audience-leaves');
      for (const item of group.children) {
        const checkbox = el('input');
        checkbox.type = 'checkbox';
        checkbox.dataset.audienceId = item.id;
        checkbox.checked = selectedAudiences.has(item.id);
        const label = el('label', undefined, 'publishing-check');
        label.append(checkbox, el('span', item.label));
        leaves.append(label);
      }
      branch.append(leaves);
      return branch;
    }));
    showAudienceCount();
  }

  function openForm(account = null) {
    if (!opened || submit.disabled) return;
    closeForm();
    editing = account;
    $('publishing-form-title').textContent = account ? '编辑账号资料' : '登记我的账号';
    form.elements.platform.value = account?.platform || filter.value;
    for (const field of ['name', 'platform_account', 'profile_url', 'positioning']) {
      form.elements[field].value = account?.[field] || '';
    }
    form.elements.active.checked = account?.active ?? true;
    for (const id of account?.audience_ids || []) selectedAudiences.add(id);
    renderAudiencePicker();
    form.hidden = false;
    form.scrollIntoView({block: 'nearest'});
    form.elements[account ? 'positioning' : 'platform'].focus({preventScroll: true});
  }

  function card(account) {
    const item = el('article', undefined, 'publishing-card');
    const meta = el('div', undefined, 'publishing-card-meta');
    meta.append(el('span', platformNames[account.platform], `publishing-platform-tag tag-${account.platform}`));
    if (!account.active) meta.append(el('span', '已停用', 'publishing-inactive'));
    const title = el('h3', account.name);
    const reference = [scope === 'team' ? account.owner_name : '', account.platform_account].filter(Boolean);
    const actions = el('div', undefined, 'publishing-card-actions');
    if (account.profile_url) {
      const link = el('a', '打开平台主页');
      link.href = account.profile_url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      actions.append(link);
    }
    const details = el('a', '账号详情', 'quiet publishing-detail-link');
    details.href = `#publishing-account/${account.id}`;
    details.setAttribute('aria-label', `账号详情 ${account.name}`);
    actions.append(details);
    if (account.owner_id === state.user.id) {
      const edit = el('button', '编辑', 'quiet');
      edit.type = 'button';
      edit.setAttribute('aria-label', `编辑 ${account.name}`);
      edit.addEventListener('click', () => openForm(account));
      actions.append(edit);
    }
    item.append(meta, title);
    if (reference.length) item.append(el('p', reference.join(' · '), 'publishing-card-ref'));
    item.append(el('p', account.positioning, 'publishing-positioning'));
    const audienceNames = (account.audience_ids || []).map(id => audienceLabels.get(id)).filter(Boolean);
    if (audienceNames.length) {
      const tags = el('ul', undefined, 'publishing-audience-tags');
      tags.setAttribute('aria-label', '目标人群');
      tags.append(...audienceNames.map(name => el('li', name)));
      item.append(tags);
    }
    if (actions.childElementCount) item.append(actions);
    return item;
  }

  function render(feedback = '') {
    const selection = items.filter(account => !filter.value || account.platform === filter.value);
    list.replaceChildren(...selection.map(card));
    if (!selection.length) {
      const empty = filter.value ? '这个平台暂无已登记账号。' :
        scope === 'team' ? '团队成员还没有登记发布账号。' : '你还没有登记发布账号。';
      list.append(el('p', empty, 'publishing-empty'));
    }
    status.className = '';
    status.textContent = feedback || (selection.length ? `${selection.length} 个账号` : '');
  }

  async function load(feedback = '') {
    const request = ++listRequest;
    status.className = '';
    status.textContent = '正在读取账号…';
    list.replaceChildren();
    filter.disabled = true;
    try {
      const response = await api(`${endpoint}?scope=${scope}`);
      if (request !== listRequest) return;
      items = response.items;
      audienceTree = response.audience_tree;
      audienceLabels = new Map(audienceTree.flatMap(group => group.children.map(item => [item.id, item.label])));
      if (!form.hidden && !audiencePicker.childElementCount) renderAudiencePicker();
      render(feedback);
      let pendingOpenNew = false;
      let pendingEditId = '';
      try {
        pendingOpenNew = sessionStorage.getItem('as_open_pub_form') === '1';
        pendingEditId = sessionStorage.getItem('as_edit_pub_id') || '';
        if (pendingOpenNew) sessionStorage.removeItem('as_open_pub_form');
        if (pendingEditId) sessionStorage.removeItem('as_edit_pub_id');
      } catch {}
      if (pendingEditId) {
        const targetAcc = items.find(a => String(a.id) === String(pendingEditId) && a.owner_id === state.user?.id);
        if (targetAcc) openForm(targetAcc);
      } else if (pendingOpenNew) {
        openForm();
      }
    } catch (error) {
      if (request !== listRequest) return;
      items = [];
      status.className = 'error';
      status.textContent = error.message;
      const retry = el('button', '重试', 'quiet');
      retry.type = 'button';
      retry.addEventListener('click', () => { void load(); });
      list.append(retry);
    } finally {
      if (request === listRequest) filter.disabled = false;
    }
  }

  let scopeInitializedForRole = false;

  function syncView() {
    const signedIn = state.user && !state.user.must_change_password;
    const isAgent = Boolean(
      signedIn && (typeof isRestrictedAgent === 'function'
        ? isRestrictedAgent(state.user)
        : (state.user.role === 'agent' && !state.user.can_manage_members))
    );
    if (isAgent) {
      const h = location.hash;
      const allowed = !h || h === '#' || h === '#agent-studio' || h === '#publishing-accounts' ||
        /^#publishing-account\/([1-9]\d{0,18})$/.test(h);
      if (!allowed) {
        history.replaceState(null, '', `${location.pathname}${location.search}#agent-studio`);
      }
      scope = 'mine';
    }
    const backLink = $('publishing-back-link');
    if (backLink) {
      backLink.href = isAgent ? '#agent-studio' : '#hotspot-workspace';
      backLink.textContent = isAgent ? '← 返回图文创作' : '← 返回热点走势';
    }
    if ($('publishing-title')) {
      $('publishing-title').textContent = isAgent ? '我的账号' : '账号管理';
    }
    if ($('publishing-detail-back-link')) {
      $('publishing-detail-back-link').textContent = isAgent ? '← 返回我的账号' : '← 返回账号管理';
    }
    scopeControls.hidden = isAgent;
    if ($('matrix-knowledge')) {
      $('matrix-knowledge').hidden = isAgent;
      if (isAgent) $('matrix-knowledge').open = false;
    }
    if (signedIn && !scopeInitializedForRole) {
      scopeInitializedForRole = true;
      if (isAgent) scope = 'mine';
    }
    const canViewAdmin = Boolean(signedIn && !isAgent);
    const viewing = Boolean(
      signedIn && (location.hash === '#publishing-accounts' || (canViewAdmin && location.hash === '#matrix-knowledge'))
    );
    const detail = signedIn && /^#publishing-account\/([1-9]\d{0,18})$/.exec(location.hash);
    const managingMembers = Boolean(canViewAdmin && state.user.can_manage_members && location.hash === '#member-admin');
    const viewingReport = lingxiReport.syncView(canViewAdmin);
    const viewingOverview = overviewBoards.syncView(canViewAdmin);
    const viewingEnterprise = enterpriseHub.syncView(canViewAdmin);
    const viewingCurated = typeof curatedTopicsHub !== 'undefined' ? curatedTopicsHub.syncView(canViewAdmin) : false;
    const viewingAgentStudio = typeof agentStudio !== 'undefined' ? agentStudio.syncView(signedIn) : false;
    const wasWorkspaceHidden = $('hotspot-workspace').hidden;
    panel.hidden = !viewing;
    $('hotspot-workspace').hidden = Boolean(
      viewing || detail || managingMembers || viewingReport || viewingOverview || viewingEnterprise || viewingCurated || viewingAgentStudio
    );
    const workspaceRevealed = wasWorkspaceHidden && !$('hotspot-workspace').hidden;
    const hashChanged = lastHash !== location.hash;
    lastHash = location.hash;
    $('workspace').setAttribute('aria-labelledby', managingMembers ? 'member-admin-title'
      : detail ? 'publishing-detail-title' : viewing ? 'publishing-title'
      : viewingAgentStudio ? 'agent-studio-title'
      : viewingCurated ? 'curated-topics-title'
      : viewingReport ? 'lingxi-report-title'
      : viewingOverview === 'accounts' ? 'accounts-overview-title'
      : viewingOverview === 'dispatch' ? 'hotspot-dispatch-title'
      : viewingEnterprise === 'matrix' ? 'matrix-dashboard-title'
      : viewingEnterprise === 'sparks' ? 'spark-studio-title'
      : viewingEnterprise === 'insights' ? 'platform-insights-title' : 'title');
    $('publishing-link').setAttribute('aria-current', viewing || detail ? 'page' : 'false');
    $('member-admin-link').setAttribute('aria-current', managingMembers ? 'page' : 'false');
    const viewingDesk = !$('hotspot-workspace').hidden && location.hash === '#creator-desk';
    $('desk-link').setAttribute('aria-current', viewingDesk ? 'location' : 'false');
    $('hotspot-link').setAttribute('aria-current', !$('hotspot-workspace').hidden && !viewingDesk ? 'page' : 'false');
    xhsNotes.syncView(detail ? detail[1] : null);
    memberAdmin.syncView(managingMembers);
    if (viewing && location.hash === '#matrix-knowledge') $('matrix-knowledge').open = true;
    if (!$('hotspot-workspace').hidden && (workspaceRevealed || hashChanged)) {
      if (location.hash === '#creator-desk') $('creator-desk').scrollIntoView();
      else if (location.hash === '#hotspot-workspace') window.scrollTo(0, 0);
    }
    if (viewing === opened) return;
    opened = viewing;
    if (opened) {
      try {
        if (sessionStorage.getItem('as_open_pub_form') === '1' || sessionStorage.getItem('as_edit_pub_id')) {
          scope = 'mine';
        }
      } catch {}
      updateScope();
      void load();
      $('publishing-title').focus({preventScroll: true});
      if (location.hash === '#matrix-knowledge') $('matrix-knowledge').scrollIntoView();
      else window.scrollTo(0, 0);
    } else {
      listRequest++;
      $('matrix-knowledge').open = false;
      closeForm();
      if (location.hash === '#creator-desk') $('creator-desk').scrollIntoView();
      if (location.hash === '#hotspot-workspace') window.scrollTo(0, 0);
    }
  }

  function reset() {
    listRequest++;
    items = [];
    scope = 'team';
    scopeInitializedForRole = false;
    audienceTree = [];
    audienceLabels.clear();
    filter.value = '';
    status.className = '';
    status.textContent = '';
    list.replaceChildren();
    syncView();
  }

  add.addEventListener('click', () => openForm());
  $('publishing-positioning-examples')?.addEventListener('click', event => {
    const chip = event.target.closest('button[data-example]');
    if (!chip) return;
    const exampleText = chip.dataset.example || '';
    const posField = form.elements.positioning;
    if (!posField || !exampleText) return;
    const currentVal = posField.value.trim();
    const isExistingExample = Array.from(
      $('publishing-positioning-examples').querySelectorAll('button[data-example]')
    ).some(b => b.dataset.example === currentVal);
    if (currentVal.length > 10 && !isExistingExample && currentVal !== exampleText) {
      if (!window.confirm('要用这条参考示例替换当前已填写的人设定位吗？')) return;
    }
    posField.value = exampleText;
    posField.focus();
    posField.setSelectionRange(exampleText.length, exampleText.length);
  });
  $('publishing-cancel').addEventListener('click', () => {
    closeForm();
    add.focus({preventScroll: true});
  });
  filter.addEventListener('change', () => render());
  audiencePicker.addEventListener('change', event => {
    const element = event.target;
    const id = element.dataset.audienceId;
    if (!id) return;
    if (element.checked && selectedAudiences.size >= audienceLimit) {
      element.checked = false;
      audienceCount.textContent = `最多选择 ${audienceLimit} 项目标人群`;
      return;
    }
    if (element.checked) selectedAudiences.add(id);
    else selectedAudiences.delete(id);
    showAudienceCount();
  });
  form.addEventListener('input', () => { saveWithoutLink.hidden = true; });
  saveWithoutLink.addEventListener('click', () => {
    const previous = form.elements.profile_url.value;
    form.elements.profile_url.value = '';
    form.requestSubmit();
    if (!submit.disabled) form.elements.profile_url.value = previous;
  });
  scopeControls.addEventListener('click', event => {
    if (typeof isRestrictedAgent === 'function' && isRestrictedAgent(state.user)) return;
    const selected = event.target.closest('button')?.dataset.scope;
    if (!selected || selected === scope) return;
    scope = selected;
    updateScope();
    void load();
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const values = Object.fromEntries(new FormData(form));
    values.active = form.elements.active.checked;
    values.audience_ids = [...selectedAudiences];
    if (editing) values.revision = editing.revision;
    const target = editing ? `${endpoint}/${editing.id}` : endpoint;
    const version = formVersion;
    formStatus.className = '';
    formStatus.textContent = '正在保存…';
    saveWithoutLink.hidden = true;
    submit.disabled = true;
    $('publishing-cancel').disabled = true;
    try {
      const saved = await api(target, editing ? 'PUT' : 'POST', values);
      if (version !== formVersion) return;
      closeForm();
      if (filter.value && filter.value !== saved.platform) filter.value = '';
      add.focus({preventScroll: true});
      await load(`已保存「${saved.name}」`);
    } catch (error) {
      if (version !== formVersion) return;
      formStatus.className = 'error';
      formStatus.textContent = error.message;
      saveWithoutLink.hidden = error.field !== 'profile_url' || !form.elements.platform_account.value.trim();
    } finally {
      $('publishing-cancel').disabled = false;
      if (version === formVersion) submit.disabled = false;
    }
  });

  window.addEventListener('hashchange', syncView);
  return {reset, syncView};
})();
