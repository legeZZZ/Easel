'use strict';

const matrixDesk = (() => {
  const roles = {lead: '主讲', support: '协同'};
  const knowledge = $('matrix-knowledge');
  const review = $('matrix-review');
  const dialog = $('matrix-dialog');
  const assignmentForm = $('matrix-assignment-form');
  const profileSelect = assignmentForm.elements.profile_id;
  const pillarSelect = assignmentForm.elements.pillar_id;
  const accountSelect = assignmentForm.elements.account_id;
  const modeSelect = assignmentForm.elements.mode;
  const ipSelect = assignmentForm.elements.ip;
  const contentSelect = assignmentForm.elements.content;
  const goalSelect = assignmentForm.elements.goal;
  const assignmentSubmit = assignmentForm.querySelector('button[type="submit"]');
  let editorOpen = false;
  let legacyOpen = false;
  let legacyEditorOpen = false;
  let planningEditor = 'ips';
  let context = null;
  let reviewRequest = 0;
  let reviewCursor = null;

  function field(label, control) {
    const wrapper = el('label', label);
    wrapper.append(control);
    return wrapper;
  }

  function input(name, value, length, required = false) {
    const entry = el('input');
    entry.name = name;
    entry.value = value || '';
    entry.maxLength = length;
    entry.required = required;
    return entry;
  }

  function options(select, items, selected = '') {
    select.replaceChildren(...items.map(([id, title]) => new Option(title, id, false, id === selected)));
    if (selected) select.value = selected;
  }

  function select(name, items, selected) {
    const entry = el('select');
    entry.name = name;
    options(entry, items, selected);
    return entry;
  }

  function submit(label) {
    const button = el('button', label, 'quiet');
    button.type = 'submit';
    return button;
  }

  function catalogTable(data) {
    const wrap = el('div', undefined, 'matrix-kb-scroll');
    const table = el('table', undefined, 'matrix-kb-table');
    const headings = table.createTHead().insertRow();
    for (const name of ['IP 类型与表达特征', ...data.pillars.map(item => item.name)]) headings.append(el('th', name));
    const rows = table.createTBody();
    for (const profile of data.profiles) {
      const row = rows.insertRow();
      const head = el('th');
      head.scope = 'row';
      head.append(el('strong', profile.name), el('small', profile.voice),
        el('small', [profile.stage, profile.platform].filter(Boolean).join(' · ')));
      row.append(head);
      for (const pillar of data.pillars) {
        const cell = profile.cells.find(item => item.pillar_id === pillar.id);
        const td = row.insertCell();
        if (!cell) continue;
        const item = el('div', cell.title, `matrix-cell matrix-cell-${cell.role}`);
        item.append(el('small', roles[cell.role]));
        td.append(item);
      }
    }
    wrap.append(table);
    return wrap;
  }

  function accountList(catalog) {
    const section = el('div', undefined, 'desk-stack');
    section.append(el('h3', '内容账号'));
    if (!catalog.accounts.length) {
      section.append(el('p', '暂无已配置的内容账号。可以先按 IP 类型和内容方向登记。'));
      return section;
    }
    const list = el('ul', undefined, 'desk-log');
    for (const account of catalog.accounts) {
      const profile = catalog.profiles.find(item => item.id === account.profile_id);
      list.append(el('li', [account.name, account.platform, profile?.name, account.handle,
        account.active ? '' : '已停用'].filter(Boolean).join(' · ')));
    }
    section.append(list);
    return section;
  }

  function saveHandler(snapshot, track) {
    return function handleSave(form, defaultText, update, selectedAfter) {
      form.append(submit(defaultText));
      const status = el('p');
      status.setAttribute('role', 'status');
      form.append(status);
      form.addEventListener('submit', async event => {
        event.preventDefault();
        const save = form.querySelector('button[type="submit"]');
        if (save.disabled) return;
        save.disabled = true;
        const user = state.user;
        try {
          const draft = structuredClone(snapshot.catalog);
          const id = update(draft, Object.fromEntries(new FormData(form)));
          const saved = await api(`/desk/matrix/catalog?track=${track}`, 'PUT',
            {revision: snapshot.revision, catalog: draft});
          if (state.track === track && state.user === user) {
            renderCatalog(saved, track);
            const choose = $(selectedAfter);
            if (choose && [...choose.options].some(option => option.value === id)) {
              choose.value = id;
              choose.dispatchEvent(new Event('change'));
              choose.focus({preventScroll: true});
            }
            const feedback = choose?.closest('form')?.querySelector('[role="status"]') || $('matrix-catalog-status');
            feedback.textContent = '配置已保存';
          }
        } catch (error) {
          status.textContent = error.message;
          status.className = 'error';
        } finally { save.disabled = false; }
      });
    };
  }

  function upsert(rows, item) {
    const index = rows.findIndex(row => row.id === item.id);
    if (index === -1) rows.push(item);
    else rows[index] = item;
  }

  function legacyEditor(snapshot, track) {
    const config = el('details');
    config.open = legacyEditorOpen;
    config.addEventListener('toggle', () => { legacyEditorOpen = config.open; });
    config.append(el('summary', '配置原有 IP、内容方向与账号'));
    const group = el('div', undefined, 'matrix-kb-edit');
    const catalog = snapshot.catalog;
    const handleSave = saveHandler(snapshot, track);

    const pillars = el('form', undefined, 'desk-stack');
    const pillarSelect = select('id', [['', '新增内容方向'], ...catalog.pillars.map(item => [item.id, item.name])]);
    pillarSelect.id = 'matrix-edit-pillar';
    const pillarName = input('name', '', 100, true);
    pillarSelect.addEventListener('change', () => {
      pillarName.value = catalog.pillars.find(item => item.id === pillarSelect.value)?.name || '';
    });
    pillars.append(field('内容方向', pillarSelect), field('方向名称', pillarName));
    handleSave(pillars, '保存内容方向', (draft, values) => {
      const entry = {id: values.id || crypto.randomUUID(), name: values.name};
      upsert(draft.pillars, entry);
      return entry.id;
    }, pillarSelect.id);

    const profiles = el('form', undefined, 'desk-stack');
    const profileChoice = select('id', [['', '新增 IP 类型'], ...catalog.profiles.map(item => [item.id, item.name])]);
    profileChoice.id = 'matrix-edit-profile';
    const profileFields = el('div', undefined, 'desk-stack');
    const displayProfile = () => {
      const current = catalog.profiles.find(item => item.id === profileChoice.value) || {};
      profileFields.replaceChildren(field('IP 名称', input('name', current.name, 100, true)),
        field('表达特征', input('voice', current.voice, 500)),
        field('主阵地', input('platform', current.platform, 80)),
        field('规划阶段', input('stage', current.stage, 40)));
      for (const pillar of catalog.pillars) {
        const cell = current.cells?.find(item => item.pillar_id === pillar.id);
        const row = el('div', undefined, 'matrix-cell-fields');
        row.append(field(pillar.name, input(`angle-${pillar.id}`, cell?.title, 100)),
          field('分工', select(`role-${pillar.id}`, [['lead', '主讲'], ['support', '协同']], cell?.role)));
        profileFields.append(row);
      }
    };
    profiles.append(field('IP 类型', profileChoice), profileFields);
    profileChoice.addEventListener('change', displayProfile);
    displayProfile();
    handleSave(profiles, '保存 IP 配置', (draft, values) => {
      const cells = draft.pillars.flatMap(pillar => {
        const title = values[`angle-${pillar.id}`].trim();
        return title ? [{pillar_id: pillar.id, title, role: values[`role-${pillar.id}`]}] : [];
      });
      const profile = {id: values.id || crypto.randomUUID(), name: values.name, voice: values.voice,
        platform: values.platform, stage: values.stage, cells};
      upsert(draft.profiles, profile);
      return profile.id;
    }, profileChoice.id);

    const accounts = el('form', undefined, 'desk-stack');
    const accountChoice = select('id', [['', '新增内容账号'], ...catalog.accounts.map(item => [item.id, item.name])]);
    accountChoice.id = 'matrix-edit-account';
    const accountFields = el('div', undefined, 'desk-stack');
    const displayAccount = () => {
      const current = catalog.accounts.find(item => item.id === accountChoice.value) || {};
      const belongs = select('profile_id', [['', '选择 IP 类型'], ...catalog.profiles.map(item => [item.id, item.name])],
        current.profile_id);
      belongs.required = true;
      accountFields.replaceChildren(field('账号名称', input('name', current.name, 100, true)),
        field('所属 IP', belongs), field('发布平台', input('platform', current.platform, 100, true)),
        field('平台账号标识', input('handle', current.handle, 160)),
        field('状态', select('active', [['true', '启用'], ['false', '停用']], String(current.active !== false))));
    };
    accounts.append(field('内容账号', accountChoice), accountFields);
    accountChoice.addEventListener('change', displayAccount);
    displayAccount();
    handleSave(accounts, '保存内容账号', (draft, values) => {
      const account = {...values, id: values.id || crypto.randomUUID(), active: values.active === 'true'};
      upsert(draft.accounts, account);
      return account.id;
    }, accountChoice.id);
    group.append(pillars, profiles, accounts);
    config.append(group);
    return config;
  }

  function planningTable(planning) {
    const wrap = el('div', undefined, 'matrix-kb-scroll');
    const table = el('table', undefined, 'matrix-planning-table');
    const header = table.createTHead().insertRow();
    for (const label of ['IP 大类', '内容特征', '经营目的']) {
      const column = el('th', label);
      column.scope = 'col';
      header.append(column);
    }
    const rows = table.createTBody();
    for (const content of planning.contents) {
      const paths = planning.paths.filter(path => path.content_id === content.id);
      const participating = planning.ips.filter(ip => paths.some(path => path.ip_id === ip.id));
      const goals = planning.goals.filter(goal => paths.some(path => path.goal_id === goal.id));
      const row = rows.insertRow();
      const ipCell = row.insertCell();
      for (const ip of participating) {
        const block = el('div', undefined, 'matrix-ip');
        block.append(el('strong', ip.name), el('small', [ip.identity, ip.positioning].filter(Boolean).join(' · ')));
        ipCell.append(block);
      }
      if (!participating.length) ipCell.append(el('small', '待关联 IP'));
      const feature = el('th', undefined, 'matrix-feature');
      feature.scope = 'row';
      feature.append(el('strong', content.name),
        el('small', [content.audience, content.topic, content.format].filter(Boolean).join(' · ')));
      if (content.description) feature.append(el('p', content.description));
      if (content.series) feature.append(el('small', `承接系列 · ${content.series}`));
      if (participating.length > 1) feature.append(el('span', '可共创', 'matrix-path-tag'));
      if (goals.length > 1) feature.append(el('span', '可分流', 'matrix-path-tag'));
      row.append(feature);
      const goalCell = row.insertCell();
      for (const goal of goals) {
        const group = el('details', undefined, 'matrix-goal');
        group.append(el('summary', `${goal.name} · ${goal.category}`));
        if (goal.description) group.append(el('small', goal.description));
        for (const path of paths.filter(item => item.goal_id === goal.id)) {
          const ip = participating.find(item => item.id === path.ip_id);
          const details = el('div', undefined, 'matrix-goal-path');
          details.append(el('strong', ip.name));
          if (path.approach) details.append(el('p', path.approach));
          if (path.next_step) details.append(el('small', `观众下一步 · ${path.next_step}`));
          group.append(details);
        }
        goalCell.append(group);
      }
      if (!goals.length) goalCell.append(el('small', '待关联经营目的'));
    }
    wrap.append(table);
    return wrap;
  }

  function editPlanning(snapshot, track) {
    const planning = snapshot.catalog.planning;
    const sections = {
      ips: ['IP 大类', [['name', 'IP 大类名称', 100, true], ['identity', '身份示例', 500],
        ['positioning', '长期定位与表达方式', 500]]],
      contents: ['内容特征', [['name', '内容组合名称', 100, true], ['audience', '目标人群', 100, true],
        ['topic', '主题', 100, true], ['format', '表达形式', 500], ['description', '内容说明', 500],
        ['series', '承接的系列', 500]]],
      goals: ['经营目的', [['name', '目的名称', 100, true], ['category', '类别（如传播、客户、团队）', 100, true],
        ['description', '预期结果', 500]]],
      paths: ['创作路径', [['ip_id', 'IP 大类', 'ips'], ['content_id', '内容特征', 'contents'],
        ['goal_id', '经营目的', 'goals'], ['approach', '具体讲法', 500], ['next_step', '观众下一步', 500]]],
    };
    const editor = el('details');
    editor.open = editorOpen;
    editor.addEventListener('toggle', () => { editorOpen = editor.open; });
    editor.append(el('summary', '录入与编辑三维矩阵'));
    const tabs = el('div', undefined, 'desk-actions matrix-editor-tabs');
    const pane = el('div', undefined, 'matrix-planning-editor');
    const handleSave = saveHandler(snapshot, track);
    const buttons = Object.entries(sections).map(([key, [label]]) => {
      const button = el('button', label, 'quiet');
      button.type = 'button';
      button.addEventListener('click', () => {
        planningEditor = key;
        render();
      });
      return [key, button];
    });

    function render() {
      const key = planningEditor;
      for (const [tab, button] of buttons) button.setAttribute('aria-pressed', String(tab === key));
      const [label, specs] = sections[key];
      const name = item => item.name || [
        planning.ips.find(ip => ip.id === item.ip_id)?.name,
        planning.contents.find(content => content.id === item.content_id)?.name,
        planning.goals.find(goal => goal.id === item.goal_id)?.name,
      ].join(' · ');
      const entries = planning[key];
      const choose = select('id', [['', `新增${label}`], ...entries.map(item => [item.id, name(item)])]);
      choose.id = 'matrix-edit-planning';
      const details = el('div', undefined, 'matrix-planning-form');
      const form = el('form', undefined, 'desk-stack');
      form.append(field(label, choose), details);
      const show = () => {
        const current = entries.find(item => item.id === choose.value) || {};
        details.replaceChildren(...specs.map(([attr, fieldLabel, spec, required]) => {
          if (typeof spec === 'number') return field(fieldLabel, input(attr, current[attr], spec, required));
          const list = [['', `选择${fieldLabel}`], ...planning[spec].map(item => [item.id, item.name])];
          const control = select(attr, list, current[attr]);
          control.required = true;
          return field(fieldLabel, control);
        }));
      };
      choose.addEventListener('change', show);
      show();
      handleSave(form, `保存${label}`, (draft, values) => {
        const entry = {...values, id: values.id || crypto.randomUUID()};
        upsert(draft.planning[key], entry);
        return entry.id;
      }, choose.id);
      pane.replaceChildren(form);
    }
    tabs.append(...buttons.map(([, button]) => button));
    editor.append(tabs, pane);
    render();
    return editor;
  }

  function renderCatalog(snapshot, track) {
    if (!state.user || state.track !== track) return;
    const data = snapshot.catalog;
    const status = el('p');
    status.id = 'matrix-catalog-status';
    status.setAttribute('role', 'status');
    const rows = [status];
    if (data.evergreen.length) {
      const evergreen = el('div', undefined, 'desk-stack');
      evergreen.append(el('h3', '五好生活'));
      const list = el('div', undefined, 'matrix-evergreen');
      for (const item of data.evergreen) {
        const card = el('div', undefined, 'desk-option');
        card.append(el('strong', item.name), el('p', item.description));
        list.append(card);
      }
      evergreen.append(list);
      rows.push(evergreen);
    }
    const canEditGlobalCatalog = state.user.role !== 'agent' &&
      ((state.user.org || '总部') === '总部' || Boolean(state.user.is_super_admin));
    if (canEditGlobalCatalog) rows.push(editPlanning(snapshot, track));
    if (data.planning.contents.length) rows.push(planningTable(data.planning));
    else rows.push(el('p', '当前赛道暂无三维创作路径。'));
    const legacy = el('details', undefined, 'matrix-legacy');
    legacy.open = legacyOpen;
    legacy.addEventListener('toggle', () => { legacyOpen = legacy.open; });
    legacy.append(el('summary', '原有 IP、账号与连载配置'));
    if (data.profiles.length) legacy.append(catalogTable(data));
    legacy.append(accountList(data));
    for (const series of data.series) {
      const group = el('article', undefined, 'desk-option desk-stack');
      const profile = data.profiles.find(item => item.id === series.profile_id);
      group.append(el('h3', series.name), el('p', profile?.name || ''));
      const examples = el('div', undefined, 'matrix-series');
      for (const [label, title] of [['常规连载', series.regular], ['热点插播', series.hotspot], ['回到连载', series.followup]]) {
        const card = el('div');
        card.append(el('strong', label), el('p', title));
        examples.append(card);
      }
      group.append(examples);
      legacy.append(group);
    }
    if (canEditGlobalCatalog) legacy.append(legacyEditor(snapshot, track));
    rows.push(legacy);
    $('matrix-content').replaceChildren(...rows);
  }

  async function loadCatalog() {
    if (!state.user || state.user.role === 'agent' || !knowledge.open) return;
    const user = state.user;
    const track = state.track;
    const pane = $('matrix-content');
    pane.replaceChildren(el('p', '正在读取矩阵…'));
    try {
      const data = await api(`/desk/matrix/catalog?track=${track}`);
      if (state.user === user) renderCatalog(data, track);
    } catch (error) {
      if (state.user === user && state.track === track) pane.replaceChildren(el('p', error.message, 'error'));
    }
  }

  function assignmentCard(row, reviewing) {
    const destination = row.destination;
    const item = el('article', undefined, 'desk-option desk-note');
    if (reviewing) item.append(el('h3', row.topic_title), el('p', row.angle));
    if (destination.path) {
      item.append(el('strong', [destination.ip.name, destination.content.name, destination.goal.name].join(' → ')));
      if (destination.path.approach) item.append(el('p', destination.path.approach));
      if (destination.path.next_step) item.append(el('p', `观众下一步 · ${destination.path.next_step}`));
    } else {
      item.append(el('p', [destination.profile_name, destination.pillar_name, destination.content_angle,
        roles[destination.role], destination.account?.name || '内容账号待定'].join(' · ')));
    }
    item.append(el('small', `登记人 ${row.registered_by} · ${formatted(row.registered_at)}`));
    return item;
  }

  async function loadAssignments(reviewing = false, more = false) {
    const active = context;
    const user = state.user;
    if (!user || user.role === 'agent' || (reviewing ? !review.open : !active)) return;
    const track = reviewing ? state.track : active.track;
    const request = reviewing ? ++reviewRequest : 0;
    const params = new URLSearchParams({track});
    if (!reviewing) {
      params.set('run_id', active.runId);
      params.set('result_index', active.index);
    }
    const cursor = reviewing ? reviewCursor : active.cursor;
    if (more && cursor) params.set('before', cursor);
    const list = $(reviewing ? 'matrix-review-list' : 'matrix-assignment-list');
    const button = $(reviewing ? 'matrix-review-more' : 'matrix-dialog-more');
    button.disabled = true;
    const current = () => state.user === user && (reviewing
      ? state.track === track && reviewRequest === request : context === active);
    try {
      const result = await api(`/desk/matrix/assignments?${params}`);
      if (!current()) return;
      if (reviewing) reviewCursor = result.next_before;
      else active.cursor = result.next_before;
      const cards = result.items.map(row => assignmentCard(row, reviewing));
      if (more) list.append(...cards);
      else list.replaceChildren(...(cards.length ? cards : [el('p', '暂无矩阵归属登记')]));
      button.hidden = !result.next_before;
    } catch (error) {
      if (current()) list.replaceChildren(el('p', error.message, 'error'));
    } finally {
      if (current()) button.disabled = false;
    }
  }

  function changeProfile() {
    if (!context?.catalog) return;
    const data = context.catalog;
    const profile = data.profiles.find(item => item.id === profileSelect.value);
    const cells = profile?.cells || [];
    const selectedPillar = pillarSelect.value;
    const selectedAccount = accountSelect.value;
    options(pillarSelect, [['', '请选择内容方向'], ...cells.map(cell => [cell.pillar_id,
      `${data.pillars.find(item => item.id === cell.pillar_id)?.name} · ${cell.title} · ${roles[cell.role]}`])]);
    options(accountSelect, [['', '暂不指定账号'], ...data.accounts
      .filter(item => item.active && item.profile_id === profile?.id)
      .map(item => [item.id, `${item.name} · ${item.platform}`])]);
    if (cells.some(cell => cell.pillar_id === selectedPillar)) pillarSelect.value = selectedPillar;
    if ([...accountSelect.options].some(item => item.value === selectedAccount)) accountSelect.value = selectedAccount;
    assignmentSubmit.disabled = Boolean(context.saving) || !pillarSelect.value;
    const preview = $('matrix-assignment-preview');
    preview.textContent = [profile?.stage, profile?.platform, profile?.voice].filter(Boolean).join(' · ');
  }

  function chosenPath() {
    return context?.catalog?.planning.paths.find(path => path.ip_id === ipSelect.value &&
      path.content_id === contentSelect.value && path.goal_id === goalSelect.value);
  }

  function changePlanning() {
    if (!context?.catalog) return;
    const data = context.catalog.planning;
    const possible = data.paths.filter(path => path.ip_id === ipSelect.value);
    const selectedContent = contentSelect.value;
    const selectedGoal = goalSelect.value;
    options(contentSelect, [['', '请选择内容特征'], ...data.contents
      .filter(item => possible.some(path => path.content_id === item.id))
      .map(item => [item.id, item.name])]);
    if ([...contentSelect.options].some(item => item.value === selectedContent)) contentSelect.value = selectedContent;
    options(goalSelect, [['', '请选择经营目的'], ...data.goals
      .filter(item => possible.some(path => path.content_id === contentSelect.value && path.goal_id === item.id))
      .map(item => [item.id, item.name])]);
    if ([...goalSelect.options].some(item => item.value === selectedGoal)) goalSelect.value = selectedGoal;
    const path = chosenPath();
    assignmentSubmit.disabled = Boolean(context.saving) || !path;
    const preview = $('matrix-assignment-preview');
    preview.replaceChildren();
    if (path?.approach) preview.append(el('span', `讲法 · ${path.approach}`));
    if (path?.next_step) preview.append(el('span', `观众下一步 · ${path.next_step}`));
  }

  function assignmentMode() {
    if (!context?.catalog) return;
    const planning = modeSelect.value === 'planning';
    const paths = context.catalog.planning.paths;
    const profiles = context.catalog.profiles.filter(item => item.cells.length);
    const planningFields = $('matrix-planning-fields');
    const legacyFields = $('matrix-legacy-fields');
    planningFields.hidden = planningFields.disabled = !planning || !paths.length;
    legacyFields.hidden = legacyFields.disabled = planning || !profiles.length;
    if (planning) changePlanning();
    else changeProfile();
  }

  async function openAssignment(runId, result) {
    const active = {runId, index: result.result_index, track: result.track || state.track, cursor: null, catalog: null};
    context = active;
    $('matrix-dialog-context').textContent = `${result.topic_title} · ${result.angle}`;
    $('matrix-assignment-status').textContent = '正在读取矩阵…';
    $('matrix-assignment-preview').textContent = '';
    $('matrix-assignment-list').replaceChildren();
    $('matrix-dialog-more').hidden = true;
    assignmentSubmit.disabled = true;
    for (const id of ['matrix-assignment-mode', 'matrix-planning-fields', 'matrix-legacy-fields']) $(id).hidden = true;
    for (const control of [profileSelect, pillarSelect, accountSelect, ipSelect, contentSelect, goalSelect]) {
      control.replaceChildren();
    }
    if (!dialog.open) dialog.showModal();
    void loadAssignments();
    try {
      const data = await api(`/desk/matrix/catalog?track=${active.track}`);
      if (context !== active) return;
      active.catalog = data.catalog;
      active.revision = data.revision;
      const profiles = data.catalog.profiles.filter(item => item.cells.length);
      options(profileSelect, [['', '请选择 IP 类型'], ...profiles.map(item => [item.id, item.name])]);
      const {ips, paths} = data.catalog.planning;
      options(ipSelect, [['', '请选择 IP 大类'], ...ips.filter(ip => paths.some(path => path.ip_id === ip.id))
        .map(item => [item.id, item.name])]);
      modeSelect.value = paths.length || !profiles.length ? 'planning' : 'legacy';
      $('matrix-assignment-mode').hidden = !paths.length || !profiles.length;
      assignmentMode();
      $('matrix-assignment-status').textContent = paths.length || profiles.length ? '' : '这个赛道暂无可登记的矩阵。';
    } catch (error) {
      if (context === active) $('matrix-assignment-status').textContent = error.message;
    }
  }

  assignmentForm.addEventListener('submit', async event => {
    event.preventDefault();
    const active = context;
    if (!active || active.saving || assignmentSubmit.disabled) return;
    const values = modeSelect.value === 'planning' ? {path_id: chosenPath().id, revision: active.revision}
      : {profile_id: profileSelect.value, pillar_id: pillarSelect.value, account_id: accountSelect.value || null};
    active.saving = true;
    assignmentSubmit.disabled = true;
    const status = $('matrix-assignment-status');
    try {
      await api(`/desk/matrix/assignments/${encodeURIComponent(active.runId)}/${active.index}`, 'POST', values);
      void loadAssignments(true);
      if (context !== active) return;
      status.textContent = '已登记矩阵归属';
      await loadAssignments();
    } catch (error) {
      if (context === active) status.textContent = error.message;
    } finally {
      active.saving = false;
      if (context === active) assignmentMode();
    }
  });

  function reset() {
    $('matrix-content').replaceChildren();
    $('matrix-review-list').replaceChildren();
    $('matrix-review-more').hidden = true;
    if (dialog.open) dialog.close();
    context = null;
    editorOpen = false;
    legacyOpen = false;
    legacyEditorOpen = false;
    planningEditor = 'ips';
  }

  knowledge.addEventListener('toggle', () => { void loadCatalog(); });
  review.addEventListener('toggle', () => { void loadAssignments(true); });
  $('matrix-review-more').addEventListener('click', () => { void loadAssignments(true, true); });
  $('matrix-dialog-more').addEventListener('click', () => { void loadAssignments(false, true); });
  $('matrix-dialog-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => { if (!dialog.open) context = null; });
  modeSelect.addEventListener('change', assignmentMode);
  for (const picker of [ipSelect, contentSelect, goalSelect]) picker.addEventListener('change', changePlanning);
  profileSelect.addEventListener('change', changeProfile);
  pillarSelect.addEventListener('change', () => {
    assignmentSubmit.disabled = Boolean(context?.saving) || !pillarSelect.value;
  });

  return {openAssignment, reset, refresh: () => Promise.all([loadCatalog(), loadAssignments(true)])};
})();
