'use strict';

const editorialDesk = (() => {
  const roles = {agent: '普通账号', editor: '管理员', admin: '管理员'};
  const formats = {monologue: '口播稿', series: '系列视频素材'};
  const contentTypes = {image_text: '图文', video_monologue: '视频-口播', video_interview: '视频-访谈'};
  const accountPlatforms = {douyin: '抖音', xiaohongshu: '小红书', wechat_channels: '微信视频号', kuaishou: '快手'};
  const claimDialog = $('claim-dialog');
  const claimForm = $('claim-form');
  const claimAccount = claimForm.elements.publishing_account_id;
  const claimType = claimForm.elements.content_type;
  const claimSubmit = claimForm.querySelector('[type="submit"]');
  const promotions = {organic: '自然流量', paid: '有投流', unknown: '未记录投流'};
  const metrics = {views: '播放／阅读', likes: '点赞', comments: '评论', saves: '收藏', shares: '转发'};
  const wholeNumber = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 1});
  let choices = [];
  let team = [];
  let next = null;
  let revision = 0;
  let stableUser;
  let loadedTrack;
  let topicRequest = 0;
  let optionsContext = '';
  let presetOptions = [];
  let presetMessage = '';
  let topicClaims = new Map();
  let claimTarget;
  let savingClaim = false;
  let reviewCursor = null;
  let reviewRequest = 0;

  function button(label, action, className = 'quiet') {
    const result = el('button', label, className);
    result.type = 'button';
    result.addEventListener('click', action);
    return result;
  }

  function field(label, input) {
    const container = el('label', label);
    container.append(input);
    return container;
  }

  function input(name, type, value = '') {
    const field = el('input');
    field.type = type;
    field.name = name;
    field.value = value;
    return field;
  }

  function dropdown(name, available, chosen) {
    const control = el('select');
    control.name = name;
    control.replaceChildren(...Object.entries(available).map(([value, text]) =>
      new Option(text, value, false, value === String(chosen))));
    return control;
  }

  function textarea(name, value, rows, maxLength) {
    const t = el('textarea');
    t.name = name;
    t.rows = rows;
    t.value = value;
    t.maxLength = maxLength;
    t.required = true;
    return t;
  }

  function formAction(form, fn, success, refresh = true) {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const submit = form.querySelector('button[type="submit"]');
      if (submit.disabled) return;
      submit.disabled = true;
      try {
        const values = Object.fromEntries(new FormData(form));
        await fn(values);
        if (refresh) await load();
        $('desk-status').textContent = success;
      } catch (error) {
        let note = form.querySelector('.form-note');
        if (!note) {
          note = el('p', '', 'form-note error');
          note.setAttribute('role', 'status');
          form.append(note);
        }
        note.textContent = error.message;
      } finally {
        submit.disabled = false;
      }
    });
  }

  function submitButton(form, label) {
    const element = el('button', label, 'quiet');
    element.type = 'submit';
    form.append(element);
  }

  function exportDraft(title, body) {
    const link = el('a');
    const file = new Blob([body], {type: 'text/markdown;charset=utf-8'});
    const url = URL.createObjectURL(file);
    link.href = url;
    link.download = title.replace(/[\\/:*?"<>|]/g, ' ').slice(0, 65) + '.md';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  function claimLabel(claim) {
    return [accountPlatforms[claim.platform], claim.account_name, contentTypes[claim.content_type]].join(' · ');
  }

  function angleActions(option, source) {
    const actions = el('div', undefined, 'angle-actions');
    const claimed = topicClaims.get(option.option_id);
    const marked = Boolean(state.marks[option.option_id]);
    const claimButton = button(claimed ? '修改认领' : '认领', () => { void openClaim(option, source); }, 'primary');
    claimButton.dataset.claimOption = option.option_id;
    claimButton.disabled = Boolean(state.pendingSelection);
    actions.append(claimButton);
    if (claimed) {
      actions.append(el('span', '已认领 · ' + claimLabel(claimed), 'claim-summary'));
    } else {
      const mark = button(marked ? '已选' : '标记选取', () => { void select(source, !marked); });
      mark.disabled = Boolean(state.pendingSelection);
      mark.setAttribute('aria-pressed', String(marked));
      actions.append(mark);
    }
    return actions;
  }

  function renderOptions() {
    const snapshot_id = displayedSnapshotId();
    $('options-list').replaceChildren(...(presetOptions.length ? presetOptions.map(option => {
      const card = el('article', undefined, 'desk-option');
      const top = el('div', undefined, 'desk-actions');
      top.append(el('span', option.category || leads[option.direction], 'tag'), el('span', option.format, 'tag'));
      const source = {option_id: option.option_id, topic_id: option.topic_id, snapshot_id, track: state.track};
      card.append(top, el('h3', option.angle), el('p', option.question),
        el('p', `面向 ${option.audience} · ${option.reason}`), evidenceLinks(option.evidence), angleActions(option, source));
      return card;
    }) : [el('p', presetMessage, 'muted')]));
  }

  async function syncOptions() {
    const anglesBody = $('briefing-angles-body');
    if ($('topic-options').hidden || (anglesBody && anglesBody.hidden)) return;
    const user = state.user;
    const topic = state.topic;
    const snapshot_id = displayedSnapshotId();
    const track = state.track;
    const context = user && topic && snapshot_id ? `${user.id}:${topic}:${snapshot_id}:${track}` : '';
    if (context && optionsContext === context) return;
    optionsContext = context;
    const current = ++topicRequest;
    presetOptions = [];
    presetMessage = context ? '正在读取选题方向…' : '选择热点查看选题方向。';
    topicClaims = new Map();
    $('selection-status').hidden = true;
    renderOptions();
    renderTopicAngles();
    if (!context) return;
    const [presets, claims] = await Promise.allSettled([
      api(`/desk/topics/${topic}/options?${new URLSearchParams({snapshot_id, track, include_grok: 'false'})}`),
      api(`/desk/claims?${new URLSearchParams({topic_id: topic, track})}`),
    ]);
    if (current !== topicRequest || user !== state.user || topic !== state.topic || snapshot_id !== displayedSnapshotId() ||
        track !== state.track) return;
    if (presets.status === 'fulfilled') {
      presetOptions = presets.value.options;
      presetMessage = '这个热点暂无预设方向。';
    } else {
      presetMessage = presets.reason.message;
    }
    if (claims.status === 'fulfilled') {
      for (const claim of claims.value.items) topicClaims.set(claim.option_id, claim);
    } else {
      $('selection-status').textContent = claims.reason.message;
      $('selection-status').className = 'error';
      $('selection-status').hidden = false;
    }
    renderOptions();
    renderTopicAngles();
  }

  function showTopicTab(tab, focus = false) {
    if (!tab || !$('topic-tabs')) return;
    const options = tab.id === 'options-tab';
    for (const item of $('topic-tabs').querySelectorAll('button')) {
      item.setAttribute('aria-selected', String(item === tab));
      item.tabIndex = item === tab ? 0 : -1;
    }
    $('trend-panel').hidden = options;
    $('topic-options').hidden = !options;
    if (focus) tab.focus();
    if (options) void syncOptions();
    else drawChart();
  }

  function resetTopic() {
    optionsContext = '';
    topicRequest++;
    topicClaims.clear();
    presetOptions = [];
    $('selection-status').hidden = true;
    if (claimDialog.open) claimDialog.close();
    claimTarget = null;
    if ($('topic-tabs') && $('trend-tab')) {
      showTopicTab($('trend-tab'));
    }
  }

  async function openClaim(option, source) {
    const user = state.user;
    const target = {user, source, context: optionsContext};
    claimTarget = target;
    const claimed = topicClaims.get(option.option_id);
    $('claim-title').textContent = claimed ? '修改认领' : '认领选题';
    $('claim-angle').textContent = option.angle;
    $('claim-status').className = '';
    $('claim-status').textContent = '正在读取你的发布账号…';
    $('claim-manage-account').hidden = true;
    claimAccount.replaceChildren(new Option('请选择发布账号', ''));
    claimType.replaceChildren(new Option('请选择内容类型', ''), ...Object.entries(contentTypes).map(([value, label]) =>
      new Option(label, value, false, value === claimed?.content_type)));
    claimSubmit.disabled = true;
    claimDialog.showModal();
    try {
      const data = await api('/desk/publishing-accounts?scope=mine');
      if (claimTarget !== target || user !== state.user || !claimDialog.open) return;
      const accounts = data.items.filter(account => account.active);
      claimAccount.append(...accounts.map(account =>
        new Option(`${accountPlatforms[account.platform]} · ${account.name}`, account.id, false,
          account.id === claimed?.publishing_account_id)));
      $('claim-status').textContent = accounts.length ? '' : '你还没有正在使用的发布账号。';
      $('claim-manage-account').hidden = accounts.length > 0;
      claimSubmit.disabled = !accounts.length;
      if (accounts.length) claimAccount.focus();
    } catch (error) {
      if (claimTarget === target && user === state.user && claimDialog.open) {
        $('claim-status').className = 'error';
        $('claim-status').textContent = error.message;
      }
    }
  }

  claimForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (claimSubmit.disabled || savingClaim || !claimTarget) return;
    const {user, source, context} = claimTarget;
    const status = $('claim-status');
    savingClaim = true;
    state.markRevision++;
    state.pendingSelection = source.option_id;
    claimSubmit.disabled = true;
    $('claim-cancel').disabled = true;
    status.className = '';
    status.textContent = '正在保存认领…';
    try {
      const claim = await api('/desk/claims', 'PUT', {...source,
        publishing_account_id: Number(claimAccount.value), content_type: claimType.value});
      if (user !== state.user) return;
      state.marks[source.option_id] = claim.selected_at;
      if (context === optionsContext) {
        topicClaims.set(source.option_id, claim);
        $('selection-status').className = '';
        $('selection-status').textContent = '已保存认领 · ' + claimLabel(claim);
        $('selection-status').hidden = false;
      }
      claimDialog.close();
      void load();
    } catch (error) {
      if (user === state.user) {
        status.className = 'error';
        status.textContent = error.message;
      }
    } finally {
      savingClaim = false;
      $('claim-cancel').disabled = false;
      if (user === state.user) {
        state.pendingSelection = null;
        if (claimDialog.open) claimSubmit.disabled = false;
        renderOptions();
        renderTopicAngles();
        if (!claimDialog.open && context === optionsContext && !$('topic-options').hidden) {
          Array.from($('topic-options').querySelectorAll('[data-claim-option]'))
            .find(control => control.dataset.claimOption === source.option_id)?.focus();
        }
      }
    }
  });
  claimDialog.addEventListener('cancel', event => {
    if (savingClaim) event.preventDefault();
  });
  for (const id of ['claim-cancel', 'claim-manage-account']) {
    $(id).addEventListener('click', () => claimDialog.close());
  }

  async function select(data, selected) {
    if (state.pendingSelection) return;
    const user = state.user;
    state.pendingSelection = data.option_id;
    state.markRevision++;
    renderTopicAngles();
    $('selection-status').hidden = true;
    $('selection-status').className = '';
    try {
      const result = await api('/desk/choices', 'PUT', {...data, selected});
      if (user !== state.user) return;
      if (result.selected) state.marks[data.option_id] = result.selected_at;
      else delete state.marks[data.option_id];
      $('selection-status').textContent = result.selected ? '已保存到你的选题记录' : '已取消本次选取';
      $('desk-status').textContent = $('selection-status').textContent;
      await load();
    } catch (error) {
      if (user !== state.user) return;
      $('selection-status').className = 'error';
      $('selection-status').textContent = error.message;
      $('desk-status').textContent = error.message;
    } finally {
      if (user === state.user) {
        $('selection-status').hidden = false;
        state.pendingSelection = null;
        renderOptions();
        renderTopicAngles();
      }
    }
  }

  function noteCard(note, showContext) {
    const item = el('article', undefined, 'desk-option desk-note');
    if (showContext) {
      item.append(el('h3', note.topic_title), el('p', note.angle),
        el('small', `Grok 批次 ${note.run_id} · 切入点 ${note.result_index}`));
    }
    item.append(el('p', note.body, 'note-content'),
      el('small', `登记人 ${note.registered_by} · ${formatted(note.registered_at)}`));
    return item;
  }

  async function loadReviewNotes(append = false) {
    const user = state.user;
    if (!user || !$('note-review').open) return;
    const track = state.track;
    const request = ++reviewRequest;
    const params = new URLSearchParams({track});
    if (append && reviewCursor) params.set('before', reviewCursor);
    const list = $('review-notes');
    const more = $('review-notes-more');
    if (!append) list.replaceChildren(el('p', '正在读取备注…'));
    more.disabled = true;
    try {
      const data = await api(`/desk/notes?${params}`);
      if (request !== reviewRequest || user !== state.user || track !== state.track) return;
      reviewCursor = data.next_before;
      const items = data.items.map(note => noteCard(note, true));
      if (append) list.append(...items);
      else list.replaceChildren(...(items.length ? items : [el('p', '这个赛道暂无备注')]));
      more.hidden = !reviewCursor;
    } catch (error) {
      if (request === reviewRequest && user === state.user) list.replaceChildren(el('p', error.message, 'error'));
    } finally {
      if (request === reviewRequest) more.disabled = false;
    }
  }

  $('note-review').addEventListener('toggle', () => { void loadReviewNotes(); });
  $('review-notes-more').addEventListener('click', () => { void loadReviewNotes(true); });

  function showCase(c) {
    const item = el('article', undefined, 'desk-option');
    item.append(el('h3', c.topic_title),
      el('p', `案例 ${c.id} · ${leads[c.direction] || c.direction} · ${c.platform}`),
      el('p', c.lesson));
    if (c.views != null) item.append(el('p', `第 ${c.measured_day} 天播放／阅读 ${wholeNumber.format(c.views)}`));
    const final = el('details');
    final.append(el('summary', '查看案例稿件'), el('pre', c.body, 'desk-script'));
    item.append(final);
    return item;
  }

  function showPublication(pub) {
    const wrap = el('section', undefined, 'desk-publication desk-stack');
    const link = el('a', `${pub.platform} · ${pub.channel}`);
    link.href = pub.url;
    link.target = '_blank';
    link.rel = 'noreferrer';
    wrap.append(link, el('p', `作品 ${pub.id} · ${formatted(pub.published_at)} · 发布人 ${pub.publisher} · 登记人 ${pub.recorded_by_name} · ${promotions[pub.promotion]}`));
    const final = el('details');
    final.append(el('summary', '查看登记时的稿件'), el('pre', pub.body, 'desk-script'));
    wrap.append(final);
    for (const day of [1, 3, 7]) {
      const value = pub.metrics.find(row => row.day === day);
      const form = el('form', undefined, 'desk-fields desk-metric');
      const panel = el('details');
      const totals = value ? Object.entries(metrics).filter(([key]) => value[key] != null)
        .map(([key, label]) => `${label} ${wholeNumber.format(value[key])}`).join(' · ') : '';
      panel.append(el('summary', `第 ${day} 天${totals ? ' · ' + totals : ' · 待录入'}`));
      for (const [name, label] of Object.entries(metrics)) {
        const entry = input(name, 'number', value?.[name] ?? '');
        entry.min = '0';
        entry.max = '1000000000000';
        entry.step = '1';
        form.append(field(label, entry));
      }
      submitButton(form, '保存表现');
      formAction(form, async fields => api(`/desk/publications/${pub.id}/metrics`, 'PUT', {
        day, ...Object.fromEntries(Object.entries(fields).map(([key, count]) => [key, count === '' ? null : Number(count)])),
      }), '已保存表现数据');
      panel.append(form);
      wrap.append(panel);
      if (value?.baseline_views != null) wrap.append(el('p', `第 ${day} 天同账号、同平台、同形式、同投流条件的播放中位数 ${wholeNumber.format(value.baseline_views)}（${value.baseline_count} 条）`));
    }
    if (pub.case_id) wrap.append(el('p', `已收录为案例 ${pub.case_id}`));
    if (state.user.role !== 'agent') {
      const review = el('details');
      const form = el('form', undefined, 'desk-stack');
      review.append(el('summary', pub.case_id ? '更新案例复盘' : '收录为案例'));
      const lesson = textarea('lesson', pub.lesson || '', 3, 2000);
      lesson.minLength = 10;
      form.append(field('采用理由与可复用经验', lesson));
      submitButton(form, '审核并收录');
      formAction(form, values => api(`/desk/publications/${pub.id}/case`, 'PUT', values), '案例已收录');
      review.append(form);
      wrap.append(review);
    }
    return wrap;
  }

  function publicationForm(draft, claim) {
    const details = el('details');
    const form = el('form', undefined, 'desk-fields');
    details.append(el('summary', '登记一条已发布作品'));
    const platform = claim ? input('platform', 'text', accountPlatforms[claim.platform])
      : dropdown('platform', {'小红书':'小红书','抖音':'抖音','微信视频号':'微信视频号','微博':'微博','B站':'B站','其他':'其他'}, '小红书');
    const channel = input('channel', 'text', claim?.account_name || '');
    if (claim) platform.readOnly = channel.readOnly = true;
    const link = input('url', 'url');
    const published = input('published_at', 'datetime-local');
    channel.required = link.required = published.required = true;
    channel.maxLength = 100;
    link.maxLength = 2000;
    form.append(field('发布平台', platform), field('账号名称', channel), field('作品链接', link),
      field('发布时间（北京时间）', published), field('投流', dropdown('promotion', promotions, 'unknown')));
    if (state.user.role !== 'agent' && !claim) {
      form.append(field('发布人', dropdown('publisher_id',
        Object.fromEntries(team.map(member => [member.id, member.display_name])), state.user.id)));
    }
    submitButton(form, '保存发布记录');
    formAction(form, async values => {
      const publication = {...values, published_at: values.published_at + ':00+08:00'};
      if (values.publisher_id) publication.publisher_id = Number(values.publisher_id);
      await api(`/desk/drafts/${draft.id}/publications`, 'POST', publication);
    }, '作品已关联到选题');
    details.append(form);
    return details;
  }

  function showDraft(draft, claim) {
    const wrap = el('details');
    const date = formatted(draft.updated_at);
    const generatedBy = draft.generator.startsWith('template-') ? '模板草稿' : draft.generator;
    wrap.append(el('summary', `${formats[draft.kind]} · ${generatedBy} · ${date} · ${draft.publications.length} 条作品`));
    const form = el('form', undefined, 'desk-stack');
    const copy = textarea('body', draft.body, 11, 24000);
    form.append(field('编辑稿件', copy));
    const controls = el('div', undefined, 'desk-actions');
    submitButton(controls, '保存草稿');
    controls.append(button('下载 Markdown', () => exportDraft(formats[draft.kind], copy.value)));
    form.append(controls);
    formAction(form, values => api(`/desk/drafts/${draft.id}`, 'PUT', {body: values.body, revision: draft.revision}), '草稿已保存');
    wrap.append(form);
    if (draft.case_ids.length) wrap.append(el('p', `生成时参考案例 ${draft.case_ids.join('、')}`));
    wrap.append(publicationForm(draft, claim), ...draft.publications.map(showPublication));
    return wrap;
  }

  function showChoice(choice) {
    const card = el('article', undefined, 'desk-option desk-stack');
    card.dataset.choice = String(choice.id);
    card.append(el('h3', choice.angle), el('p', choice.topic_title),
      el('p', `${choice.selected_by} · ${formatted(choice.selected_at)} · ${choice.category || leads[choice.direction] || choice.direction}${choice.active ? '' : ' · 已取消选取'}`),
      evidenceLinks(choice.evidence));
    if (choice.claim) card.append(el('p', '认领 · ' + claimLabel(choice.claim), 'claim-summary'));
    const actions = el('div', undefined, 'desk-actions');
    const available = Object.keys(formats).filter(kind => !choice.drafts.some(draft => draft.kind === kind));
    if (choice.active && available.length) {
      const mode = state.user.model_enabled
        ? dropdown('mode', {grok: 'Grok 生成', template: '模板生成'}, 'grok')
        : null;
      if (mode) actions.append(field('生成方式', mode));
      for (const kind of available) {
        const generate = button(`生成${formats[kind]}`, async () => {
          generate.disabled = true;
          $('desk-status').textContent = `正在生成${formats[kind]}…`;
          try {
            await api(`/desk/choices/${choice.id}/drafts`, 'POST', {kind, mode: mode?.value || 'template'});
            await load();
            $('desk-status').textContent = `${formats[kind]}已生成`;
            const card = $('desk-choices').querySelector(`[data-choice="${choice.id}"]`);
            if (card) for (const detail of card.querySelectorAll('article > details')) detail.open = true;
          } catch (error) {
            $('desk-status').textContent = error.message;
          } finally {
            generate.disabled = false;
          }
        });
        actions.append(generate);
      }
    }
    card.append(actions, ...choice.drafts.map(draft => showDraft(draft, choice.claim)));
    return card;
  }

  function renderChoices() {
    const filtered = ['desk-query', 'owner-filter', 'publication-filter', 'direction-filter'].some(id => $(id).value);
    $('desk-choices').replaceChildren(...(choices.length ? choices.map(showChoice)
      : [el('p', filtered ? '没有匹配的选题记录' : '认领一个选题后，可在这里生成稿件并登记作品。')]));
    $('desk-more').hidden = !next;
  }

  function initializeAccount() {
    stableUser = state.user;
    loadedTrack = null;
    choices = [];
    team = [];
    next = null;
    $('owner-filter').replaceChildren(new Option('全部', ''));
    $('publication-filter').value = '';
    $('direction-filter').value = '';
    $('desk-query').value = '';
    $('desk-status').textContent = '';
    $('owner-field').hidden = state.user.role === 'agent';
    $('metrics-import').hidden = state.user.role === 'agent';
  }

  async function load(append = false) {
    if (!state.user) return;
    const user = state.user;
    const track = state.track;
    if (stableUser !== user) initializeAccount();
    if (loadedTrack !== track) {
      const categories = track === 'ai' ? [['ai_content', 'AI 选题']] : angleCategories[track];
      $('direction-filter').replaceChildren(new Option('全部', ''), ...categories.map(([value, label]) => new Option(label, value)));
      loadedTrack = track;
      void loadReviewNotes();
    }
    const request = ++revision;
    const params = new URLSearchParams({track});
    if (append && next) params.set('before', next);
    if ($('owner-filter').value) params.set('owner', $('owner-filter').value);
    if ($('publication-filter').value.trim()) params.set('platform', $('publication-filter').value.trim());
    if ($('direction-filter').value) params.set('direction', $('direction-filter').value);
    if ($('desk-query').value.trim()) params.set('search', $('desk-query').value.trim().slice(0, 120));
    try {
      const [data, reference, roster] = await Promise.all([
        api(`/desk/choices?${params}`), api(`/desk/cases?track=${track}`),
        user.role === 'agent' ? null : api('/desk/team'),
      ]);
      if (request !== revision || state.user !== user || state.track !== track) return;
      choices = append ? [...choices, ...data.items] : data.items;
      next = data.next_before;
      if (roster) {
        team = roster.items;
        const owner = $('owner-filter').value;
        $('owner-filter').replaceChildren(new Option('全部', ''), ...team.map(member =>
          new Option(member.display_name, member.id, false, String(member.id) === owner)));
      }
      renderChoices();
      $('desk-cases').replaceChildren(...(reference.items.length ? reference.items.map(showCase) : [el('p', '这个赛道暂无审核案例')]));
    } catch (error) {
      if (state.user === user) $('desk-status').textContent = error.message;
    }
  }

  function switchForm(active) {
    $('activate').hidden = !active;
    $('login').hidden = active;
    $('activation-toggle').textContent = active ? '返回个人账号登录' : '使用邀请激活';
    $('login-status').textContent = '';
    if (!active && new URLSearchParams(location.hash.slice(1)).has('invite')) {
      history.replaceState(null, '', location.pathname + location.search);
    }
  }

  async function enter(actor) {
    state.user = actor;
    if (actor.must_change_password) {
      $('access').hidden = false;
      $('workspace').hidden = true;
      $('login').hidden = true;
      $('activate').hidden = true;
      $('activation-toggle').hidden = true;
      $('change-password').hidden = false;
      $('logout').hidden = false;
      $('change-password').reset();
      $('personal-password').focus();
      return;
    }
    $('change-password').hidden = true;
    $('activation-toggle').hidden = false;
    const isAgent = typeof isRestrictedAgent === 'function'
      ? isRestrictedAgent(actor)
      : (actor.role === 'agent' && !actor.can_manage_members);
    if (isAgent) {
      const h = location.hash;
      const ok = !h || h === '#' || h === '#agent-studio' || h === '#publishing-accounts' ||
        /^#publishing-account\/[1-9]\d{0,18}$/.test(h);
      if (!ok) {
        history.replaceState(null, '', `${location.pathname}${location.search}#agent-studio`);
      }
      unlock(true);
      return;
    }
    unlock(true);
    await Promise.all([loadDashboard(), load(), matrixDesk.refresh()]);
  }

  async function start() {
    sessionStorage.removeItem('hotspot-read-token');
    const invitation = new URLSearchParams(location.hash.slice(1)).get('invite');
    if (invitation) {
      switchForm(true);
      $('activation-code').value = invitation;
      history.replaceState(null, '', location.pathname + location.search);
      return;
    }
    try {
      const response = await fetch('/api/v1/desk/me', {cache: 'no-store'});
      if (response.ok) await enter(await response.json());
    } catch (error) {
      $('login-status').textContent = '暂时无法连接工作台';
    }
  }

  function authenticate(form, endpoint) {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const submit = form.querySelector('button[type="submit"]');
      if (submit.disabled) return;
      submit.disabled = true;
      try {
        const values = Object.fromEntries(new FormData(form));
        if (endpoint === 'password' && values.new_password !== values.confirmation) {
          $('password-confirmation').focus();
          throw new Error('两次输入的新密码不一致');
        }
        const response = await fetch(`/api/v1/desk/${endpoint}`, {method: 'POST', cache: 'no-store',
          headers: {'Content-Type': 'application/json'}, body: JSON.stringify(values)});
        const body = await response.json();
        if (!response.ok) {
          if (endpoint === 'password' && response.status === 401) unlock(false);
          throw new Error(typeof body.detail === 'string' ? body.detail : '请检查账号和密码格式');
        }
        form.reset();
        switchForm(false);
        if (endpoint === 'password') $('password-saved').hidden = false;
        await enter(body);
      } catch (error) {
        $('login-status').textContent = error.message;
      } finally {
        submit.disabled = false;
      }
    });
  }

  authenticate($('login'), 'login');
  authenticate($('activate'), 'activate');
  authenticate($('change-password'), 'password');
  $('activation-toggle').addEventListener('click', () => switchForm($('activate').hidden));
  $('logout').addEventListener('click', async () => {
    try {
      await api('/desk/logout', 'POST');
      unlock(false);
      $('username').focus();
    } catch (error) { showError(error); }
  });
  if ($('topic-tabs')) {
    $('topic-tabs').addEventListener('click', event => {
      const tab = event.target.closest('[role="tab"]');
      if (tab) showTopicTab(tab);
    });
    $('topic-tabs').addEventListener('keydown', event => {
      const tab = event.target.closest('[role="tab"]');
      if (!tab || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const id = event.key === 'Home' ? 'trend-tab' : event.key === 'End' ? 'options-tab'
        : tab.id === 'trend-tab' ? 'options-tab' : 'trend-tab';
      showTopicTab($(id), true);
    });
  }
  for (const id of ['owner-filter', 'direction-filter', 'publication-filter']) {
    $(id).addEventListener('change', () => { void load(); });
  }
  $('desk-query').addEventListener('change', () => { void load(); });
  $('desk-more').addEventListener('click', () => { void load(true); });
  formAction($('metrics-import-form'), async values => {
    await api('/desk/metrics/import', 'POST', values);
    $('metrics-import-form').reset();
  }, '表现数据已导入');
  void start();
  return {load, angleActions, syncOptions, resetTopic};
})();
