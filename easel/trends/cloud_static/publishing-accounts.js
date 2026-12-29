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
  const distillEndpoint = '/desk/agent-studio/personas/distill';
  const LEGACY_CLONE_SET = new Set([
    '专注0-12岁儿童医疗险与门急诊险挑选对比，帮新手爸妈看懂条款少花冤枉钱',
    '拆解百万医疗险保证续保、免赔额与院外特药责任，帮三口之家把保障预算花在刀刃上',
    '专聊体检结节、三高与50-70岁父母防癌及医疗险怎么选，讲透健康告知与核保条件',
    '一线服务家庭客户，用大白话整理医保共济、异地就医备案与医疗险理赔材料清单',
    '专注50-75岁中老年日常健康养生、慢病生活调理与换季防病避坑科普',
  ]);
  const INSPIRATION_GROUPS = [
    {
      id: 'career',
      label: '💼 过往职业底色',
      leads: [
        {tag: '财务/会计出身', seed: '以前做过[6年财务会计]，看啥都习惯帮家里人算清隐藏成本和明白账'},
        {tag: '老师/幼师出身', seed: '以前当过[5年老师]，说话温和有条理，擅长把复杂健康常识拆成一页重点'},
        {tag: 'HR/行政出身', seed: '干过[多年HR行政]，对五险一金、体检福利和打工人办事避坑门道很熟'},
        {tag: '医护/药房/体检经历', seed: '有过[体检中心或药房工作经历]，平时亲戚朋友看不懂检查报告都爱找我翻成大白话'},
        {tag: '一线服务老手', seed: '做过[8年家庭客户服务]，见过太多看诊留单的小疏忽，说话实在不绕弯子'},
      ],
    },
    {
      id: 'life_stage',
      label: '🏠 家庭人生阶段',
      leads: [
        {tag: '上有老下有小', seed: '[36岁]上有退休爸妈下有上学娃，平时最操心一家老小换季少生病、看诊少折腾'},
        {tag: '95后独居养宠', seed: '[95后独居养猫]打工人，作息偶尔熬夜，爱研究年轻人低成本养生与体检省钱'},
        {tag: '二胎宝妈/奶爸', seed: '[二胎宝妈/奶爸]，踩过不少带娃突发急诊、校园磕碰和家庭常备清单的坑'},
        {tag: '陪诊独生子女', seed: '常陪[60多岁退休爸妈]检查办事的独生子女，专门攒长辈防摔控糖和异地备案经验'},
      ],
    },
    {
      id: 'lifestyle',
      label: '🏃 兴趣与活法',
      leads: [
        {tag: '跑步/球类运动党', seed: '平时喜欢[夜跑和打羽毛球]，爱研究中年人怎么科学运动不伤膝盖、突发扭伤怎么处理'},
        {tag: '配料表成分较真党', seed: '买吃喝日用必看[配料表和检测数据]，专帮身边朋友扒清网红健康传言的真假'},
        {tag: '菜场烟火买手', seed: '周末爱逛菜场研究[清爽控糖饮食]，关注一家人怎么吃得舒服又不给身体添负担'},
        {tag: '户外自驾玩家', seed: '周末爱带家人[徒步露营自驾]，习惯提前备齐出行安全防护与突发应急清单'},
      ],
    },
    {
      id: 'helper',
      label: '🧭 身边明白人',
      leads: [
        {tag: '办事百事通', seed: '朋友圈里的[办事明白人]，社区便民福利、看诊留单流程总能帮大家少跑冤枉路'},
        {tag: '反焦虑理性派', seed: '最讨厌吓唬人的营销号，遇到热搜健康传言喜欢[查清权威数据]，给朋友吃定心丸'},
        {tag: '一页清单控', seed: '重度[一页纸清单控]，再绕的规则和健康标准都能浓缩成3条连老人都能看懂的卡片'},
        {tag: '实在唠嗑老友', seed: '在[本地生活多年]的热心老友，不讲晦涩术语，只聊普通家庭省钱省心的实在话'},
      ],
    },
  ];
  const selfIntroInput = $('publishing-self-intro');
  const distillBtn = $('publishing-distill-btn');
  const quickStarterBtn = $('publishing-quick-starter-btn');
  const inspoTabsBox = $('publishing-inspo-tabs');
  const inspoChipsBox = $('publishing-inspo-chips');
  const personaPreviewBox = $('publishing-persona-preview');
  let activeInspoGroupId = 'career';
  let starterVariantCursor = null;
  let distilling = false;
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

  async function copyPlainText(text, btn, doneText = '✅ 已复制') {
    const orig = btn.textContent;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = el('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.append(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
      }
      btn.textContent = doneText;
      setTimeout(() => { btn.textContent = orig; }, 1800);
    } catch {
      btn.textContent = '请长按手动复制';
      setTimeout(() => { btn.textContent = orig; }, 2000);
    }
  }

  function renderInspirationPicker() {
    if (!inspoTabsBox || !inspoChipsBox) return;
    inspoTabsBox.replaceChildren(...INSPIRATION_GROUPS.map(group => {
      const btn = el('button', group.label, 'pub-inspo-tab');
      btn.type = 'button';
      btn.setAttribute('role', 'tab');
      btn.setAttribute('aria-selected', String(group.id === activeInspoGroupId));
      btn.addEventListener('click', () => {
        activeInspoGroupId = group.id;
        renderInspirationPicker();
      });
      return btn;
    }));
    const activeGroup = INSPIRATION_GROUPS.find(g => g.id === activeInspoGroupId) || INSPIRATION_GROUPS[0];
    inspoChipsBox.replaceChildren(...activeGroup.leads.map(lead => {
      const chip = el('button', undefined, 'pub-inspo-chip');
      chip.type = 'button';
      chip.append(el('strong', `${lead.tag}：`), document.createTextNode(lead.seed));
      chip.addEventListener('click', () => {
        if (!selfIntroInput) return;
        selfIntroInput.value = lead.seed;
        selfIntroInput.focus();
        const openIdx = lead.seed.indexOf('[');
        const closeIdx = lead.seed.indexOf(']');
        if (openIdx >= 0 && closeIdx > openIdx) {
          selfIntroInput.setSelectionRange(openIdx, closeIdx + 1);
        } else {
          selfIntroInput.setSelectionRange(lead.seed.length, lead.seed.length);
        }
      });
      return chip;
    }));
  }

  function resetPersonaBuilder() {
    starterVariantCursor = null;
    distilling = false;
    if (selfIntroInput) selfIntroInput.value = '';
    if (distillBtn) {
      distillBtn.disabled = false;
      distillBtn.textContent = '✨ AI 提炼我的人设';
    }
    if (quickStarterBtn) {
      quickStarterBtn.disabled = false;
      quickStarterBtn.textContent = '⚡ 没头绪？一键用「通用生活明白人」先起号';
    }
    if (personaPreviewBox) {
      personaPreviewBox.hidden = true;
      personaPreviewBox.replaceChildren();
    }
    renderInspirationPicker();
  }

  function renderLegacyUpgradeNoticeIfNeeded(positioningText) {
    if (!personaPreviewBox) return;
    const trimmed = (positioningText || '').trim();
    if (!LEGACY_CLONE_SET.has(trimmed)) return;
    const tip = el(
      'p',
      '💡 当前账号使用的是早期默认保险模板（同机构多人照抄易撞号、0粉新号较难拿自然流）。在上方随便写一句你的真实过往职业或生活特点并点「✨ AI 提炼我的人设」，即可升级成全网热点通吃的鲜活个人人设！',
      'pub-legacy-tip'
    );
    personaPreviewBox.replaceChildren(tip);
    personaPreviewBox.hidden = false;
  }

  function renderPersonaPreview(preview, generatorLabel = '') {
    if (!personaPreviewBox || !preview) return;
    const box = personaPreviewBox;
    box.replaceChildren();

    const head = el('div', undefined, 'pub-preview-head');
    const titleText = preview.mode === 'quick_starter'
      ? '⚡ 已启用「通用生活明白人」零门槛起号方案（可直接保存开干，后续随时可改）'
      : '🎉 已按你的真实特点定制专属账号人设';
    head.append(el('strong', titleText));
    if (preview.voice_tag) {
      head.append(el('span', `🏷️ ${preview.voice_tag}`, 'pub-voice-badge'));
    }
    box.append(head);

    if (Array.isArray(preview.nickname_suggestions) && preview.nickname_suggestions.length) {
      const nickRow = el('div', undefined, 'pub-preview-row');
      nickRow.append(el('div', '🪪 账号昵称灵感（点击可一键填入上方「账号名称」）：', 'pub-preview-label'));
      const nickWrap = el('div', undefined, 'pub-nick-chips');
      for (const nick of preview.nickname_suggestions) {
        const btn = el('button', `＋ ${nick}`, 'pub-nick-chip');
        btn.type = 'button';
        btn.addEventListener('click', () => {
          if (form.elements.name) {
            form.elements.name.value = nick;
            form.elements.name.focus();
          }
        });
        nickWrap.append(btn);
      }
      nickRow.append(nickWrap);
      box.append(nickRow);
    }

    if (preview.bio_suggestion) {
      const platLabel = platformNames[form.elements.platform?.value] || '小红书';
      const bioRow = el('div', undefined, 'pub-preview-row');
      const bioHead = el('div', undefined, 'pub-preview-label');
      bioHead.append(el('span', `📱 ${platLabel}个人主页简介建议（去硬广味，建号可直接贴）：`));
      const copyBtn = el('button', '📋 一键复制主页简介', 'as-btn sm');
      copyBtn.type = 'button';
      copyBtn.addEventListener('click', () => { void copyPlainText(preview.bio_suggestion, copyBtn, '✅ 简介已复制'); });
      bioHead.append(copyBtn);
      bioRow.append(bioHead, el('pre', preview.bio_suggestion, 'pub-bio-box'));
      box.append(bioRow);
    }

    if (Array.isArray(preview.hotspot_demos) && preview.hotspot_demos.length) {
      const demoRow = el('div', undefined, 'pub-preview-row');
      demoRow.append(el('div', '🔥 效果体感预览：用你这个人设接不同领域真热点，发出来是这种感觉：', 'pub-preview-label'));
      const grid = el('div', undefined, 'pub-demo-grid');
      for (const demo of preview.hotspot_demos) {
        const cardEl = el('div', undefined, 'pub-demo-card');
        cardEl.append(
          el('span', demo.hotspot || '日常热搜', 'pub-demo-hotspot'),
          el('div', `《${demo.demo_title}》`, 'pub-demo-title'),
          el('div', demo.angle_note || '', 'pub-demo-note')
        );
        grid.append(cardEl);
      }
      demoRow.append(grid);
      box.append(demoRow);
    }

    if (generatorLabel) {
      const foot = el('span', generatorLabel, 'publishing-hint');
      foot.style.fontSize = '11.5px';
      box.append(foot);
    }

    box.hidden = false;
  }

  async function runPersonaDistill(mode = 'custom') {
    if (distilling) return false;
    const version = formVersion;
    const introVal = (selfIntroInput?.value || '').trim();
    if (mode === 'custom' && introVal.replace(/[\[\]【】]/g, '').trim().length < 2) {
      formStatus.className = 'error';
      formStatus.textContent = '请先用一句大白话写下你的真实特点（或点灵感词带入，也可点右上角「⚡ 通用生活明白人先起号」）';
      selfIntroInput?.focus();
      return false;
    }

    let variantIdx = null;
    if (mode === 'quick_starter') {
      starterVariantCursor = starterVariantCursor === null
        ? Math.floor(Math.random() * 4)
        : (starterVariantCursor + 1) % 4;
      variantIdx = starterVariantCursor;
    }

    distilling = true;
    formStatus.className = '';
    formStatus.textContent = mode === 'quick_starter'
      ? '正在为你匹配差异化通用生活明白人底盘…'
      : '✨ AI 正在按你的真实底色提炼专属人设、主页简介与跨界热点示范（约 3~6 秒）…';
    if (distillBtn) {
      distillBtn.disabled = true;
      if (mode === 'custom') distillBtn.textContent = '✨ 正在提炼…';
    }
    if (quickStarterBtn) quickStarterBtn.disabled = true;

    try {
      const res = await api(distillEndpoint, 'POST', {
        mode,
        self_intro: mode === 'custom' ? introVal : '',
        account_name: (form.elements.name?.value || '').trim(),
        platform: form.elements.platform?.value || 'xiaohongshu',
        variant_index: variantIdx,
      });
      if (version !== formVersion) return false;
      const pv = res?.preview;
      if (pv?.positioning && form.elements.positioning) {
        form.elements.positioning.value = pv.positioning;
      }
      renderPersonaPreview(
        pv,
        mode === 'quick_starter'
          ? '💡 已自动填入下方「最终生效的一句话人设」，点页面底部「保存账号」即可直接去领今日成品包！'
          : '💡 已自动填入下方「最终生效的一句话人设」，满意可直接点底部「保存账号」（也可在下方框内顺手改字）。'
      );
      if (mode === 'quick_starter' && quickStarterBtn) {
        quickStarterBtn.textContent = '🔄 换一种通用明白人口吻（4种防撞号）';
      }
      const platLabel = platformNames[form.elements.platform?.value] || '小红书';
      formStatus.className = '';
      formStatus.textContent = mode === 'quick_starter'
        ? '已生成通用生活明白人起号人设！'
        : `✨ 专属人设与${platLabel}主页简介已生成！`;
      return true;
    } catch (err) {
      if (version !== formVersion) return false;
      formStatus.className = 'error';
      formStatus.textContent = err.message || '人设提炼失败，请稍后重试或直接在下方框内手写一句话定位';
      return false;
    } finally {
      if (version === formVersion) {
        distilling = false;
        if (distillBtn) {
          distillBtn.disabled = false;
          distillBtn.textContent = '✨ AI 提炼我的人设';
        }
        if (quickStarterBtn) quickStarterBtn.disabled = false;
      }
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
    if (typeof personaOnboarding !== 'undefined') {
      personaOnboarding.clearPendingBind();
    }
    $('publishing-persona-workshop-slot')?.replaceChildren();
    resetPersonaBuilder();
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
    renderLegacyUpgradeNoticeIfNeeded(account?.positioning || '');
    const workshopSlot = $('publishing-persona-workshop-slot');
    if (workshopSlot && typeof personaOnboarding !== 'undefined') {
      personaOnboarding.mountWorkshop(workshopSlot, {
        accountId: account?.id || null,
        initialName: account?.name || '',
        modeContext: 'embedded_form',
        onSelectIntoForm: ({ positioning, nickname, notifyUser }) => {
          if (positioning && form.elements.positioning) {
            form.elements.positioning.value = positioning;
          }
          if (nickname && form.elements.name && (!form.elements.name.value.trim() || notifyUser)) {
            form.elements.name.value = nickname;
          }
          if (notifyUser) {
            formStatus.className = '';
            formStatus.textContent = '✨ 已填入你的人设，再点页面最底下「保存账号」就生效了';
          }
        },
        onAppliedImmediate: async (saved) => {
          if (form.elements.positioning && saved?.positioning) {
            form.elements.positioning.value = saved.positioning;
          }
          if (saved?.account_name && form.elements.name) {
            form.elements.name.value = saved.account_name;
          }
          if (editing && saved?.revision) {
            editing.revision = saved.revision;
          }
          await load('已更新账号人设');
        },
      });
    }
    form.hidden = false;
    form.scrollIntoView({block: 'nearest'});
    if (account) {
      form.elements.positioning.focus({preventScroll: true});
    } else {
      form.elements.platform.focus({preventScroll: true});
    }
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
      const allowed = !h || h === '#' || h === '#agent-studio' || h === '#persona-workshop' || h === '#publishing-accounts' ||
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
    const viewingPersonaWorkshop = typeof personaOnboarding !== 'undefined' && typeof personaOnboarding.syncView === 'function'
      ? personaOnboarding.syncView(signedIn)
      : false;
    const wasWorkspaceHidden = $('hotspot-workspace').hidden;
    panel.hidden = !viewing;
    $('hotspot-workspace').hidden = Boolean(
      viewing || detail || managingMembers || viewingReport || viewingOverview || viewingEnterprise || viewingCurated || viewingAgentStudio || viewingPersonaWorkshop
    );
    const workspaceRevealed = wasWorkspaceHidden && !$('hotspot-workspace').hidden;
    const hashChanged = lastHash !== location.hash;
    lastHash = location.hash;
    $('workspace').setAttribute('aria-labelledby', managingMembers ? 'member-admin-title'
      : detail ? 'publishing-detail-title' : viewing ? 'publishing-title'
      : viewingPersonaWorkshop ? 'persona-workshop-title'
      : viewingAgentStudio ? 'agent-studio-title'
      : viewingCurated ? 'curated-topics-title'
      : viewingReport ? 'lingxi-report-title'
      : viewingOverview === 'accounts' ? 'accounts-overview-title'
      : viewingOverview === 'dispatch' ? 'hotspot-dispatch-title'
      : viewingEnterprise === 'matrix' ? 'matrix-dashboard-title'
      : viewingEnterprise === 'sparks' ? 'spark-studio-title'
      : viewingEnterprise === 'insights' ? 'platform-insights-title' : 'title');
    if ($('persona-workshop-link')) {
      $('persona-workshop-link').setAttribute('aria-current', viewingPersonaWorkshop ? 'page' : 'false');
    }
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
  renderInspirationPicker();
  distillBtn?.addEventListener('click', () => { void runPersonaDistill('custom'); });
  quickStarterBtn?.addEventListener('click', () => { void runPersonaDistill('quick_starter'); });
  selfIntroInput?.addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      void runPersonaDistill('custom');
    }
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
    if (submit.disabled || distilling) return;
    if (!form.elements.positioning.value.trim()) {
      const pendingIntro = (selfIntroInput?.value || '').replace(/[\[\]【】]/g, '').trim();
      if (pendingIntro.length >= 2) {
        const ok = await runPersonaDistill('custom');
        if (!ok || !form.elements.positioning.value.trim()) return;
      } else {
        formStatus.className = 'error';
        formStatus.textContent = '请先在上方点「✨ 生成我的人设」，或直接在人设框里写一句介绍';
        form.elements.positioning.focus();
        return;
      }
    }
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
      let geneFeedback = '';
      if (typeof personaOnboarding !== 'undefined' && saved?.id) {
        try {
          const appliedGene = await personaOnboarding.commitPendingToAccount(
            saved.id,
            form.elements.positioning.value,
            form.elements.name.value
          );
          if (appliedGene?.ok) {
            geneFeedback = '（人设已保存，已自动和同事错开不重样）';
          }
        } catch (geneErr) {
          geneFeedback = `（账号已保存，人设提示：${geneErr.message || '请稍后重试'}）`;
        }
      }
      try {
        if (saved?.id) sessionStorage.setItem('as_select_pub_id', String(saved.id));
      } catch {}
      closeForm();
      if (filter.value && filter.value !== saved.platform) filter.value = '';
      add.focus({preventScroll: true});
      await load(`已保存「${saved.name}」${geneFeedback}`);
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
