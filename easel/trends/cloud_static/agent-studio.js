'use strict';

const agentStudio = (() => {
  const BASE = '/desk/agent-studio';
  const PLATFORM_NAMES = {
    douyin: '抖音',
    xiaohongshu: '小红书',
    wechat_channels: '微信视频号',
    kuaishou: '快手',
  };
  const ROLE_LABELS = {
    cover: '封面（第1页）',
    content: '干货内页',
    summary: '总结清单尾页',
  };

  let sessionSeq = 0;
  let opened = false;
  let initialized = false;
  let pollTimer = null;
  const activeControllers = new Set();

  let boot = null;
  let scopeMode = 'mine'; // 'mine' | 'org' (for editor/admin review)
  let activeStep = 'persona'; // 'persona' | 'create'
  let editingPersona = null; // null = viewing card or creating; object = form state
  let showPersonaWizard = false;

  let createMode = 'question'; // 'hotspot' | 'question' | 'imitate'
  let hotspots = [];
  let hotspotsLoaded = false;
  let selectedHotspot = null;
  let draftInputText = '';
  let draftExtraNote = '';
  let selectedPersonaId = null;
  let selectedVisualStyle = 'warm_desk';

  let currentPost = null;
  const cardDomMap = new Map(); // page_no -> { frameEl, statusBadgeEl, actionsEl, headInput, subInput, sceneInput, renderTextChk }

  function panel() { return $('agent-studio'); }
  function root() { return $('as-root'); }
  function statusEl() { return $('as-status'); }

  function setStatus(msg = '', kind = '') {
    const node = statusEl();
    if (!node) return;
    if (!msg) {
      node.hidden = true;
      node.textContent = '';
      node.className = 'as-status';
      return;
    }
    node.hidden = false;
    node.textContent = msg;
    node.className = kind ? `as-status ${kind}` : 'as-status';
  }

  async function studioApi(path, method = 'GET', body = undefined) {
    const seq = sessionSeq;
    const ctrl = new AbortController();
    activeControllers.add(ctrl);
    const opts = { method, cache: 'no-store', signal: ctrl.signal };
    if (body !== undefined) {
      opts.headers = { 'Content-Type': 'application/json' };
      opts.body = JSON.stringify(body);
    }
    try {
      const resp = await fetch(`/api/v1${BASE}${path}`, opts);
      if (resp.status === 401) {
        unlock(false);
        throw new Error('登录已失效，请重新登录');
      }
      if (!resp.ok) {
        const errBody = await resp.json().catch(() => null);
        const issue = Array.isArray(errBody?.detail) ? errBody.detail[0] : null;
        const msg = issue ? (issue.msg || '').replace(/^Value error,\s*/, '') : errBody?.detail;
        throw new Error(typeof msg === 'string' && msg ? msg : `操作未成功（${resp.status}）`);
      }
      const data = await resp.json();
      if (seq !== sessionSeq) throw new DOMException('会话已切换', 'AbortError');
      return data;
    } finally {
      activeControllers.delete(ctrl);
    }
  }

  async function copyText(text, successMsg = '已复制到剪贴板') {
    try {
      await navigator.clipboard.writeText(text);
      setStatus(successMsg, 'ok');
    } catch {
      const ta = el('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.append(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      setStatus(successMsg, 'ok');
    }
  }

  function triggerDownload(url, filename) {
    const a = el('a');
    a.href = url;
    if (filename) a.download = filename;
    document.body.append(a);
    a.click();
    a.remove();
  }

  function openLightbox(imgUrl, captionText) {
    closeLightbox();
    const overlay = el('div', undefined, 'as-lightbox');
    overlay.id = 'as-lightbox-modal';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-label', '高清配图预览');
    const img = el('img');
    img.src = imgUrl;
    img.alt = captionText || '2K 高清配图';
    const bar = el('div', undefined, 'as-header-meta');
    const closeBtn = el('button', '关闭大图预览 ×', 'as-btn');
    closeBtn.type = 'button';
    closeBtn.addEventListener('click', closeLightbox);
    bar.append(closeBtn);
    overlay.append(img, bar);
    overlay.addEventListener('click', e => {
      if (e.target === overlay) closeLightbox();
    });
    document.body.append(overlay);
  }

  function closeLightbox() {
    $('as-lightbox-modal')?.remove();
  }

  function activePersona() {
    if (!boot?.personas?.length) return null;
    if (selectedPersonaId) {
      const found = boot.personas.find(p => p.id === Number(selectedPersonaId));
      if (found) return found;
    }
    return boot.personas[0];
  }

  function defaultWizardState(fromPersona = null) {
    const presets = boot?.presets || {};
    if (fromPersona) {
      return {
        id: fromPersona.id || null,
        name: fromPersona.name || '',
        publishing_account_id: fromPersona.publishing_account_id || (boot?.my_accounts?.[0]?.id ?? null),
        identity_tags: [...(fromPersona.identity_tags || [])],
        experience_note: fromPersona.experience_note || '',
        target_audiences: [...(fromPersona.target_audiences || [])],
        focus_topics: [...(fromPersona.focus_topics || [])],
        tone_style: fromPersona.tone_style || '实在唠嗑',
        visual_style: fromPersona.visual_style || 'warm_desk',
        positioning_summary: fromPersona.positioning_summary || '',
        bio_suggestion: fromPersona.bio_suggestion || '',
        columns: (fromPersona.columns || []).map(c => ({ ...c })),
        voice_sample: fromPersona.voice_sample || '',
        compliance_tips: [...(fromPersona.compliance_tips || [])],
        generated: Boolean(fromPersona.positioning_summary),
      };
    }
    return {
      id: null,
      name: state.user?.display_name || '',
      publishing_account_id: boot?.my_accounts?.[0]?.id ?? null,
      identity_tags: (presets.identity_tags || []).slice(0, 2),
      experience_note: '',
      target_audiences: (presets.target_audiences || []).slice(0, 2),
      focus_topics: (presets.focus_topics || []).slice(0, 2),
      tone_style: '实在唠嗑',
      visual_style: 'warm_desk',
      positioning_summary: '',
      bio_suggestion: '',
      columns: [],
      voice_sample: '',
      compliance_tips: [],
      generated: false,
    };
  }

  function updateQuotaBadges() {
    const quotaNode = $('as-quota-badge');
    if (quotaNode && boot?.quota) {
      quotaNode.textContent = `今日 2K 配图剩余 ${boot.quota.remaining}/${boot.quota.limit} 张`;
    }
  }

  /* -------------------- Polling Engine for In-Flight 2K Images -------------------- */
  function clearPolling() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function schedulePolling() {
    clearPolling();
    if (!opened || !currentPost || !Array.isArray(currentPost.cards)) return;
    const pending = currentPost.cards.filter(c => c.image_status === 'processing' && c.active_task_id);
    if (!pending.length) return;
    const seq = sessionSeq;
    const postId = currentPost.id;
    pollTimer = setTimeout(async () => {
      if (!opened || seq !== sessionSeq || !currentPost || currentPost.id !== postId) return;
      for (const card of pending) {
        if (!opened || seq !== sessionSeq || !currentPost || currentPost.id !== postId) return;
        try {
          const res = await studioApi(`/tasks/${encodeURIComponent(card.active_task_id)}`);
          if (res.quota && boot) {
            boot.quota = res.quota;
            updateQuotaBadges();
          }
          if (res.card && currentPost && currentPost.id === postId) {
            const idx = currentPost.cards.findIndex(item => item.page_no === card.page_no);
            if (idx >= 0) {
              currentPost.cards[idx] = res.card;
              currentPost.ready_image_count = currentPost.cards.filter(c => c.image_status === 'success').length;
              refreshSingleCardVisualDom(res.card);
            }
          }
        } catch (err) {
          if (err?.name === 'AbortError') return;
        }
      }
      schedulePolling();
    }, 3000);
  }

  function refreshSingleCardVisualDom(card) {
    const refs = cardDomMap.get(card.page_no);
    if (!refs) return;
    renderCardFrameAndActions(card, refs);
    const dlAllBtn = $('as-download-all-btn');
    if (dlAllBtn && currentPost) {
      const readyCnt = currentPost.cards.filter(c => c.image_status === 'success' && c.download_url).length;
      dlAllBtn.disabled = readyCnt === 0;
      dlAllBtn.textContent = readyCnt > 0 ? `📥 下载已完成高清图 (${readyCnt}张)` : '📥 下载高清配图';
    }
  }

  /* -------------------- Header & Step Navigation -------------------- */
  function renderHeaderMeta() {
    const meta = $('as-header-meta');
    if (!meta || !boot) return;
    meta.replaceChildren();
    meta.append(el('span', `机构：${boot.actor.org}`, 'as-badge neutral'));
    const qBadge = el('span', '', 'as-badge');
    qBadge.id = 'as-quota-badge';
    meta.append(qBadge);
    updateQuotaBadges();

    if (boot.actor.role === 'editor' || boot.actor.role === 'admin') {
      const toggleBtn = el(
        'button',
        scopeMode === 'mine' ? '👥 查看本机构成员作品' : '👤 返回我的创作台',
        'as-btn sm'
      );
      toggleBtn.type = 'button';
      toggleBtn.addEventListener('click', () => {
        scopeMode = scopeMode === 'mine' ? 'org' : 'mine';
        currentPost = null;
        void loadBootstrap();
      });
      meta.append(toggleBtn);
    }
  }

  function buildStepper() {
    const wrap = el('div', undefined, 'as-stepper');
    wrap.setAttribute('role', 'tablist');
    wrap.setAttribute('aria-label', '创作步骤导航');

    const p = activePersona();
    const step1 = el('button', undefined, 'as-step-tab');
    step1.type = 'button';
    step1.setAttribute('role', 'tab');
    step1.setAttribute('aria-selected', String(activeStep === 'persona'));
    const s1Text = el('div');
    s1Text.append(
      el('span', '第一步：搭好我的 IP 人设名片', 'as-step-title'),
      el('span', p ? `当前使用：${p.name}（点击可查看简介或修改）` : '点选标签 + 2句经历，30秒生成主页简介与人设栏目', 'as-step-desc')
    );
    step1.append(el('span', '1', 'as-step-num'), s1Text);
    step1.addEventListener('click', () => {
      activeStep = 'persona';
      renderWorkspace();
    });

    const step2 = el('button', undefined, 'as-step-tab');
    step2.type = 'button';
    step2.setAttribute('role', 'tab');
    step2.setAttribute('aria-selected', String(activeStep === 'create'));
    const s2Text = el('div');
    s2Text.append(
      el('span', '第二步：写图文 + 生成 2K 精品配图', 'as-step-title'),
      el('span', '蹭今日热点或答客户常问，一键出 4 页图文套稿与商业摄影级 2K 大图', 'as-step-desc')
    );
    step2.append(el('span', '2', 'as-step-num'), s2Text);
    step2.addEventListener('click', () => {
      activeStep = 'create';
      if (!hotspotsLoaded) void loadHotspots();
      renderWorkspace();
    });

    wrap.append(step1, step2);
    return wrap;
  }

  /* -------------------- Step 1: IP Persona Builder & Card -------------------- */
  function buildPersonaSection() {
    const container = el('div', undefined, 'as-form-grid');
    const personas = boot?.personas || [];
    const current = activePersona();

    if (personas.length > 0 && !showPersonaWizard && current) {
      // Showcase ready-to-use Persona Card
      const card = el('section', undefined, 'as-persona-card');
      const top = el('div', undefined, 'as-persona-top');
      const titleWrap = el('div');
      const nameRow = el('div', undefined, 'as-header-meta');
      nameRow.append(el('h2', current.name, 'as-persona-name'));
      nameRow.append(el('span', `语气：${current.tone_style}`, 'as-badge'));
      if (current.account_name) {
        const plat = PLATFORM_NAMES[current.account_platform] || current.account_platform;
        nameRow.append(el('span', `已绑账号：${plat} · ${current.account_name}`, 'as-badge orange'));
      }
      titleWrap.append(nameRow, el('p', current.positioning_summary, 'as-persona-pos'));

      const topActions = el('div', undefined, 'as-header-meta');
      if (personas.length > 1) {
        const switcher = el('select', undefined, 'as-select');
        switcher.style.width = 'auto';
        switcher.setAttribute('aria-label', '切换 IP 人设');
        for (const item of personas) {
          const label = scopeMode === 'org' && item.owner_name ? `${item.name}（${item.owner_name}）` : item.name;
          switcher.append(new Option(label, String(item.id), false, item.id === current.id));
        }
        switcher.addEventListener('change', () => {
          selectedPersonaId = Number(switcher.value);
          selectedVisualStyle = activePersona()?.visual_style || 'warm_desk';
          renderWorkspace();
        });
        topActions.append(switcher);
      }
      if (current.owner_id === state.user?.id) {
        const editBtn = el('button', '✏️ 修改人设', 'as-btn sm');
        editBtn.type = 'button';
        editBtn.addEventListener('click', () => {
          editingPersona = defaultWizardState(current);
          showPersonaWizard = true;
          renderWorkspace();
        });
        topActions.append(editBtn);
      }
      const newBtn = el('button', '＋ 新建另一套人设', 'as-btn sm');
      newBtn.type = 'button';
      newBtn.addEventListener('click', () => {
        editingPersona = defaultWizardState(null);
        showPersonaWizard = true;
        renderWorkspace();
      });
      topActions.append(newBtn);
      top.append(titleWrap, topActions);
      card.append(top);

      // Copyable Bio Box
      const bioWrap = el('div', undefined, 'as-field-block');
      bioWrap.append(el('div', '📌 小红书主页简介（可直接复制贴进 App 个人主页）', 'as-label'));
      const bioBox = el('div', undefined, 'as-bio-box');
      bioBox.append(el('pre', current.bio_suggestion, 'as-bio-pre'));
      const copyBioBtn = el('button', '📋 复制主页简介', 'as-btn sm primary');
      copyBioBtn.type = 'button';
      copyBioBtn.addEventListener('click', () => { void copyText(current.bio_suggestion, '主页简介已复制，可直接去小红书粘贴'); });
      bioBox.append(copyBioBtn);
      bioWrap.append(bioBox);
      card.append(bioWrap);

      // 3 Fixed Columns with 1-Click Write CTA
      if (Array.isArray(current.columns) && current.columns.length) {
        const colWrap = el('div', undefined, 'as-field-block');
        colWrap.append(el('div', '📚 专属常驻图文栏目（点击任意栏目直接开写第一篇）', 'as-label'));
        const colGrid = el('div', undefined, 'as-persona-cols');
        for (const col of current.columns) {
          const box = el('div', undefined, 'as-col-box');
          const info = el('div');
          info.append(el('h4', `【${col.name}】`), el('p', col.desc));
          if (col.example_title) {
            const ex = el('p', `示范题：《${col.example_title}》`);
            ex.style.color = '#0f766e';
            ex.style.fontWeight = '600';
            info.append(ex);
          }
          const writeColBtn = el('button', '用这个题目写一篇 →', 'as-btn sm');
          writeColBtn.type = 'button';
          writeColBtn.addEventListener('click', () => {
            createMode = 'question';
            draftInputText = col.example_title || `${col.name}：${col.desc}`;
            activeStep = 'create';
            renderWorkspace();
          });
          box.append(info, writeColBtn);
          colGrid.append(box);
        }
        colWrap.append(colGrid);
        card.append(colWrap);
      }

      const nextBar = el('div', undefined, 'as-header-meta');
      nextBar.style.justifyContent = 'flex-end';
      const goCreateBtn = el('button', '下一步：用这个人设写图文 + 生 2K 配图 →', 'as-btn primary lg');
      goCreateBtn.type = 'button';
      goCreateBtn.addEventListener('click', () => {
        activeStep = 'create';
        if (!hotspotsLoaded) void loadHotspots();
        renderWorkspace();
      });
      nextBar.append(goCreateBtn);
      card.append(nextBar);
      container.append(card);
      return container;
    }

    // Persona 3-Step Simple Wizard
    if (!editingPersona) editingPersona = defaultWizardState(null);
    const formState = editingPersona;
    const presets = boot?.presets || {};

    const wizard = el('section', undefined, 'as-card');
    const head = el('div', undefined, 'as-card-head');
    const hLeft = el('div');
    hLeft.append(
      el('h2', formState.id ? '修改我的 IP 人设名片' : '3 步搭好你的个人 IP 人设名片'),
      el('p', '不需要懂运营黑话，点选几个符合你真实情况的标签，AI 帮你写成亲切好记的主页简介与常驻栏目。')
    );
    head.append(hLeft);
    if (personas.length > 0) {
      const cancelBtn = el('button', '返回人设名片', 'as-btn sm');
      cancelBtn.type = 'button';
      cancelBtn.addEventListener('click', () => {
        showPersonaWizard = false;
        editingPersona = null;
        renderWorkspace();
      });
      head.append(cancelBtn);
    }
    wizard.append(head);

    const grid = el('div', undefined, 'as-form-grid');

    // Row 1: Name & Optional Publishing Account Binding
    const row1 = el('div', undefined, 'as-copy-grid');
    const nameBlock = el('div', undefined, 'as-field-block');
    const nameLbl = el('label', '① 你的 IP 称呼 / 拟用昵称', 'as-label');
    nameLbl.append(el('small', '可先填常用称呼，AI 也会帮你润色'));
    const nameInput = el('input', undefined, 'as-input');
    nameInput.type = 'text';
    nameInput.maxLength = 32;
    nameInput.placeholder = '例如：林姐聊保障 / 阿衡不折腾 / 参谋老陈';
    nameInput.value = formState.name;
    nameInput.addEventListener('input', () => { formState.name = nameInput.value; });
    nameBlock.append(nameLbl, nameInput);

    const accBlock = el('div', undefined, 'as-field-block');
    const accLbl = el('label', '关联已登记账号（选填，还没建号可跳过）', 'as-label');
    const accSelect = el('select', undefined, 'as-select');
    accSelect.append(new Option('暂不关联（先建人设出内容，后续随时可绑）', ''));
    for (const acc of boot?.my_accounts || []) {
      const pName = PLATFORM_NAMES[acc.platform] || acc.platform;
      accSelect.append(new Option(`${pName} · ${acc.name}`, String(acc.id), false, Number(formState.publishing_account_id) === acc.id));
    }
    accSelect.addEventListener('change', () => {
      formState.publishing_account_id = accSelect.value ? Number(accSelect.value) : null;
    });
    accBlock.append(accLbl, accSelect);
    row1.append(nameBlock, accBlock);
    grid.append(row1);

    // Chip Multi-Selector Helper
    function makeChipSelector(title, hint, options, selectedList, limit = 5) {
      const block = el('div', undefined, 'as-field-block');
      const lbl = el('div', title, 'as-label');
      lbl.append(el('small', hint));
      const chipsWrap = el('div', undefined, 'as-chips');
      const allOpts = [...new Set([...(options || []), ...selectedList])];

      function redrawChips() {
        chipsWrap.replaceChildren();
        for (const opt of allOpts) {
          const active = selectedList.includes(opt);
          const btn = el('button', opt, 'as-chip');
          btn.type = 'button';
          btn.setAttribute('aria-pressed', String(active));
          btn.addEventListener('click', () => {
            const idx = selectedList.indexOf(opt);
            if (idx >= 0) {
              selectedList.splice(idx, 1);
            } else {
              if (selectedList.length >= limit) {
                setStatus(`该项最多选 ${limit} 个标签，少即聚焦`, '');
                return;
              }
              selectedList.push(opt);
            }
            redrawChips();
          });
          chipsWrap.append(btn);
        }
      }
      redrawChips();
      block.append(lbl, chipsWrap);
      return block;
    }

    grid.append(
      makeChipSelector('② 我是谁（点选 1~4 个真实身份标签）', '越具体越有真人信任感', presets.identity_tags, formState.identity_tags, 4)
    );

    // Real Experience 2 sentences
    const expBlock = el('div', undefined, 'as-field-block');
    const expLbl = el('label', '补充 1~2 句你的真实经历或优势（强烈推荐填写）', 'as-label');
    expLbl.append(el('small', '例如：从业6年帮上百个家庭整理过旧保单，自己也是二胎妈妈'));
    const expArea = el('textarea', undefined, 'as-textarea');
    expArea.rows = 2;
    expArea.maxLength = 500;
    expArea.placeholder = '用大白话写一两句你的真实背景、平时常帮客户解决什么麻烦…';
    expArea.value = formState.experience_note;
    expArea.addEventListener('input', () => { formState.experience_note = expArea.value; });
    expBlock.append(expLbl, expArea);
    grid.append(expBlock);

    grid.append(
      makeChipSelector('③ 我想吸引谁来看（点选 1~3 类目标人群）', '不要试图讨好所有人', presets.target_audiences, formState.target_audiences, 3),
      makeChipSelector('④ 我平时主要聊什么（点选 1~3 个常聊方向）', '聚焦才能吸引精准关注', presets.focus_topics, formState.focus_topics, 3)
    );

    // Tone Style & Visual Style Single Selectors
    const toneBlock = el('div', undefined, 'as-field-block');
    toneBlock.append(el('div', '⑤ 选择说话语气 & 默认 2K 配图摄影质感', 'as-label'));
    const toneGrid = el('div', undefined, 'as-style-grid');
    for (const item of presets.tone_styles || []) {
      const btn = el('button', undefined, 'as-style-card');
      btn.type = 'button';
      btn.setAttribute('aria-pressed', String(formState.tone_style === item.id));
      btn.append(el('strong', item.label), el('span', item.desc));
      btn.addEventListener('click', () => {
        formState.tone_style = item.id;
        renderWorkspace();
      });
      toneGrid.append(btn);
    }
    toneBlock.append(toneGrid);
    grid.append(toneBlock);

    const visBlock = el('div', undefined, 'as-field-block');
    visBlock.append(el('div', '配图默认商业摄影画风（后续每篇也可单独切换）', 'as-label'));
    const visGrid = el('div', undefined, 'as-style-grid');
    for (const item of presets.visual_styles || []) {
      const btn = el('button', undefined, 'as-style-card');
      btn.type = 'button';
      btn.setAttribute('aria-pressed', String(formState.visual_style === item.id));
      btn.append(el('strong', item.label), el('span', item.desc));
      btn.addEventListener('click', () => {
        formState.visual_style = item.id;
        renderWorkspace();
      });
      visGrid.append(btn);
    }
    visBlock.append(visGrid);
    grid.append(visBlock);

    // Generate AI Preview Button
    const genActionRow = el('div', undefined, 'as-header-meta');
    const genBtn = el(
      'button',
      formState.generated ? '✨ 重新让 AI 生成人设方案' : '✨ AI 一键生成我的人设名片',
      'as-btn accent lg'
    );
    genBtn.type = 'button';
    genBtn.addEventListener('click', async () => {
      genBtn.disabled = true;
      genBtn.textContent = 'AI 正在为你策划人设名片（约 8~15 秒）…';
      setStatus('正在结合你的真实标签与目标读者生成专属 IP 人设…');
      try {
        const res = await studioApi('/personas/generate', 'POST', {
          name: formState.name,
          publishing_account_id: formState.publishing_account_id,
          identity_tags: formState.identity_tags,
          experience_note: formState.experience_note,
          target_audiences: formState.target_audiences,
          focus_topics: formState.focus_topics,
          tone_style: formState.tone_style,
          visual_style: formState.visual_style,
        });
        Object.assign(formState, res.preview, { generated: true });
        setStatus('人设名片已生成！你可在下方微调文字，确认无误后点击「保存并去写图文」。', 'ok');
        renderWorkspace();
      } catch (err) {
        if (err?.name !== 'AbortError') setStatus(err.message, 'error');
      } finally {
        genBtn.disabled = false;
      }
    });
    genActionRow.append(genBtn);
    grid.append(genActionRow);

    // Editable Generated Result Preview before saving
    if (formState.generated) {
      const previewCard = el('div', undefined, 'as-persona-card');
      previewCard.append(el('h3', '🎯 生成结果确认（所有文字均可直接手改微调）', 'as-persona-name'));

      const pNameField = el('div', undefined, 'as-field-block');
      pNameField.append(el('label', '最终采用的人设昵称', 'as-label'));
      const pNameInp = el('input', undefined, 'as-input');
      pNameInp.value = formState.name;
      pNameInp.maxLength = 32;
      pNameInp.addEventListener('input', () => { formState.name = pNameInp.value; });
      pNameField.append(pNameInp);

      const posField = el('div', undefined, 'as-field-block');
      posField.append(el('label', '一句话核心定位（后续 AI 写每篇图文都会按此定位把关）', 'as-label'));
      const posInp = el('textarea', undefined, 'as-textarea');
      posInp.rows = 2;
      posInp.maxLength = 300;
      posInp.value = formState.positioning_summary;
      posInp.addEventListener('input', () => { formState.positioning_summary = posInp.value; });
      posField.append(posInp);

      const bioField = el('div', undefined, 'as-field-block');
      bioField.append(el('label', '小红书主页 4 行简介建议（已自动避开限流词与违规引流）', 'as-label'));
      const bioInp = el('textarea', undefined, 'as-textarea');
      bioInp.rows = 4;
      bioInp.maxLength = 500;
      bioInp.value = formState.bio_suggestion;
      bioInp.addEventListener('input', () => { formState.bio_suggestion = bioInp.value; });
      bioField.append(bioInp);

      previewCard.append(pNameField, posField, bioField);

      const saveRow = el('div', undefined, 'as-header-meta');
      saveRow.style.justifyContent = 'flex-end';
      const saveBtn = el('button', '✅ 保存人设名片，去写第一篇图文 →', 'as-btn primary lg');
      saveBtn.type = 'button';
      saveBtn.addEventListener('click', async () => {
        if (!formState.name.trim() || !formState.positioning_summary.trim()) {
          setStatus('请填写人设昵称与核心定位后再保存', 'error');
          return;
        }
        saveBtn.disabled = true;
        saveBtn.textContent = '正在保存…';
        try {
          const payload = {
            name: formState.name.trim(),
            publishing_account_id: formState.publishing_account_id,
            identity_tags: formState.identity_tags,
            experience_note: formState.experience_note,
            target_audiences: formState.target_audiences,
            focus_topics: formState.focus_topics,
            tone_style: formState.tone_style,
            visual_style: formState.visual_style,
            positioning_summary: formState.positioning_summary.trim(),
            bio_suggestion: formState.bio_suggestion.trim(),
            columns: formState.columns || [],
            voice_sample: formState.voice_sample || '',
            compliance_tips: formState.compliance_tips || [],
            sync_account_positioning: true,
          };
          const saved = formState.id
            ? await studioApi(`/personas/${formState.id}`, 'PUT', payload)
            : await studioApi('/personas', 'POST', payload);
          const idx = boot.personas.findIndex(p => p.id === saved.id);
          if (idx >= 0) boot.personas[idx] = saved;
          else boot.personas.unshift(saved);
          selectedPersonaId = saved.id;
          selectedVisualStyle = saved.visual_style || 'warm_desk';
          showPersonaWizard = false;
          editingPersona = null;
          activeStep = 'create';
          if (!hotspotsLoaded) void loadHotspots();
          setStatus(`已保存人设「${saved.name}」！现在选个题目一键生成你的图文与 2K 配图吧。`, 'ok');
          renderWorkspace();
        } catch (err) {
          if (err?.name !== 'AbortError') setStatus(err.message, 'error');
          saveBtn.disabled = false;
          saveBtn.textContent = '✅ 保存人设名片，去写第一篇图文 →';
        }
      });
      saveRow.append(saveBtn);
      previewCard.append(saveRow);
      grid.append(previewCard);
    }

    wizard.append(grid);
    container.append(wizard);
    return container;
  }

  /* -------------------- Step 2: Image-Text Note Creator & 2K Image Pipeline -------------------- */
  async function loadHotspots() {
    try {
      const pid = activePersona()?.id;
      const q = pid ? `?persona_id=${pid}` : '';
      const res = await studioApi(`/hotspots${q}`);
      hotspots = res.items || [];
      hotspotsLoaded = true;
      if (opened && activeStep === 'create' && createMode === 'hotspot') {
        renderWorkspace();
      }
    } catch {
      hotspotsLoaded = true;
    }
  }

  function renderCardFrameAndActions(card, refs) {
    const { frameEl, statusBadgeEl, actionsEl } = refs;
    frameEl.replaceChildren();
    actionsEl.replaceChildren();

    const isOwner = currentPost && currentPost.owner_id === state.user?.id;

    if (card.image_status === 'success' && card.preview_url) {
      statusBadgeEl.textContent = '2K 已就绪';
      statusBadgeEl.className = 'as-badge';
      const img = el('img');
      img.src = card.preview_url;
      img.alt = `第 ${card.page_no} 页 2K 配图`;
      img.title = '点击放大查看 2K 原图细节';
      img.addEventListener('click', () => openLightbox(card.preview_url, card.headline));
      frameEl.append(img);

      if (card.download_url) {
        const dlBtn = el('button', '📥 下载原图', 'as-btn sm primary');
        dlBtn.type = 'button';
        dlBtn.addEventListener('click', () => triggerDownload(card.download_url));
        actionsEl.append(dlBtn);
      }
      if (isOwner) {
        const regenBtn = el('button', '🔄 按新文字重绘', 'as-btn sm');
        regenBtn.type = 'button';
        regenBtn.addEventListener('click', () => { void submitSingleCardImage(card.page_no, true); });
        actionsEl.append(regenBtn);
      }
    } else if (card.image_status === 'processing') {
      statusBadgeEl.textContent = '2K 渲染中…';
      statusBadgeEl.className = 'as-badge orange';
      const ph = el('div', undefined, 'as-visual-placeholder');
      ph.append(
        el('div', undefined, 'as-spinner'),
        el('div', '正在生成 1776×2368 2K 配图…', 'as-mock-headline'),
        el('div', '通常约需 15~25 秒，完成后自动展示，期间可继续编辑正文', 'as-mock-subtext')
      );
      frameEl.append(ph);
    } else {
      statusBadgeEl.textContent = card.image_status === 'failed' ? '需重绘' : '待生图';
      statusBadgeEl.className = card.image_status === 'failed' ? 'as-badge orange' : 'as-badge neutral';
      const ph = el('div', undefined, 'as-visual-placeholder');
      ph.append(
        el('div', card.headline || `第 ${card.page_no} 页`, 'as-mock-headline'),
        el('div', card.subtext || '', 'as-mock-subtext'),
        el('div', `摄影构图：${card.scene_desc || '自然光桌面商业静物'}`, 'as-mock-scene')
      );
      if (card.fail_reason) {
        const errTip = el('div', card.fail_reason, 'as-mock-subtext');
        errTip.style.color = '#be123c';
        ph.append(errTip);
      }
      if (isOwner) {
        const genBtn = el(
          'button',
          card.page_no === 1 ? '🎨 生成 2K 封面图' : `🎨 生成第 ${card.page_no} 页配图`,
          card.page_no === 1 ? 'as-btn accent' : 'as-btn primary sm'
        );
        genBtn.type = 'button';
        genBtn.addEventListener('click', () => { void submitSingleCardImage(card.page_no, true); });
        ph.append(genBtn);
      }
      frameEl.append(ph);
    }
  }

  async function submitSingleCardImage(pageNo, forceRegen = true) {
    if (!currentPost) return;
    const refs = cardDomMap.get(pageNo);
    const card = currentPost.cards.find(c => c.page_no === pageNo);
    if (!card) return;

    const payload = {
      headline: refs?.headInput ? refs.headInput.value.trim() : card.headline,
      subtext: refs?.subInput ? refs.subInput.value.trim() : card.subtext,
      scene_desc: refs?.sceneInput ? refs.sceneInput.value.trim() : card.scene_desc,
      visual_style: selectedVisualStyle,
      render_text: refs?.renderTextChk ? refs.renderTextChk.checked : Boolean(card.render_text),
      force_regenerate: forceRegen,
    };

    card.headline = payload.headline || card.headline;
    card.subtext = payload.subtext;
    card.scene_desc = payload.scene_desc || card.scene_desc;
    card.render_text = payload.render_text;
    card.image_status = 'processing';
    card.fail_reason = '';
    if (refs) renderCardFrameAndActions(card, refs);

    try {
      const res = await studioApi(`/posts/${currentPost.id}/cards/${pageNo}/image`, 'POST', payload);
      if (res.quota && boot) {
        boot.quota = res.quota;
        updateQuotaBadges();
      }
      if (res.card) {
        const idx = currentPost.cards.findIndex(c => c.page_no === pageNo);
        if (idx >= 0) currentPost.cards[idx] = res.card;
        if (refs) renderCardFrameAndActions(res.card, refs);
      }
      schedulePolling();
    } catch (err) {
      if (err?.name === 'AbortError') return;
      card.image_status = 'failed';
      card.fail_reason = err.message;
      if (refs) renderCardFrameAndActions(card, refs);
      setStatus(err.message, 'error');
    }
  }

  async function submitRemainingInnerImages() {
    if (!currentPost || !Array.isArray(currentPost.cards)) return;
    const targets = currentPost.cards.filter(c => c.image_status !== 'success' && c.image_status !== 'processing');
    if (!targets.length) {
      setStatus('全部页面都已生成或在生成队列中啦！', 'ok');
      return;
    }
    setStatus(`已开始批量提交 ${targets.length} 张 2K 配图任务，完成后会自动逐张点亮…`);
    for (const c of targets) {
      await submitSingleCardImage(c.page_no, false);
    }
  }

  function collectPostFormUpdates() {
    if (!currentPost) return null;
    const titleInp = $('as-selected-title-input');
    const bodyInp = $('as-caption-body-input');
    const tagsInp = $('as-hashtags-input');
    const cmtInp = $('as-first-comment-input');
    const updatedCards = currentPost.cards.map(c => {
      const refs = cardDomMap.get(c.page_no);
      return {
        page_no: c.page_no,
        role: c.role,
        headline: refs?.headInput ? refs.headInput.value.trim() || c.headline : c.headline,
        subtext: refs?.subInput ? refs.subInput.value.trim() : c.subtext,
        scene_desc: refs?.sceneInput ? refs.sceneInput.value.trim() || c.scene_desc : c.scene_desc,
        render_text: refs?.renderTextChk ? refs.renderTextChk.checked : Boolean(c.render_text),
      };
    });
    const rawTags = (tagsInp ? tagsInp.value : currentPost.hashtags.join(' '))
      .split(/[\s,#，、]+/)
      .map(s => s.trim())
      .filter(Boolean);
    return {
      selected_title: (titleInp ? titleInp.value.trim() : currentPost.selected_title) || currentPost.selected_title,
      title_options: currentPost.title_options || [],
      visual_style: selectedVisualStyle,
      cards: updatedCards,
      caption_body: (bodyInp ? bodyInp.value.trim() : currentPost.caption_body) || currentPost.caption_body,
      hashtags: rawTags,
      first_comment: cmtInp ? cmtInp.value.trim() : currentPost.first_comment,
    };
  }

  function buildCreateSection() {
    const container = el('div', undefined, 'as-form-grid');
    const persona = activePersona();
    const presets = boot?.presets || {};

    // Creation Input Card (only for own creation mode; hidden only if viewing org member read-only post)
    if (scopeMode === 'mine') {
      const composer = el('section', undefined, 'as-card');
      const head = el('div', undefined, 'as-card-head');
      const hLeft = el('div');
      hLeft.append(
        el('h2', '快速新建一篇小红书图文笔记'),
        el('p', persona ? `将自动套用「${persona.name}」的说话语气与合规护栏` : '未创建人设也可直接写稿，建议先在第一步保存你的人设名片效果更佳')
      );
      const hRight = el('div', undefined, 'as-header-meta');
      if (boot?.personas?.length > 0) {
        const pSel = el('select', undefined, 'as-select');
        pSel.style.width = 'auto';
        pSel.setAttribute('aria-label', '选择出稿人设');
        for (const p of boot.personas) {
          pSel.append(new Option(`出稿人设：${p.name}`, String(p.id), false, persona && p.id === persona.id));
        }
        pSel.addEventListener('change', () => {
          selectedPersonaId = Number(pSel.value);
          selectedVisualStyle = activePersona()?.visual_style || 'warm_desk';
          void loadHotspots();
          renderWorkspace();
        });
        hRight.append(pSel);
      }
      head.append(hLeft, hRight);
      composer.append(head);

      // 3 Entry Modes
      const modeBar = el('div', undefined, 'as-mode-bar');
      modeBar.setAttribute('role', 'tablist');
      const modes = [
        ['question', '💬 按客户常问 / 日常感悟写'],
        ['hotspot', '🔥 蹭今日健康与保障热点写'],
        ['imitate', '📋 贴好作品文案借结构原创'],
      ];
      for (const [mKey, mLabel] of modes) {
        const b = el('button', mLabel, 'as-mode-btn');
        b.type = 'button';
        b.setAttribute('role', 'tab');
        b.setAttribute('aria-selected', String(createMode === mKey));
        b.addEventListener('click', () => {
          createMode = mKey;
          if (mKey === 'hotspot' && !hotspotsLoaded) void loadHotspots();
          renderWorkspace();
        });
        modeBar.append(b);
      }
      composer.append(modeBar);

      if (createMode === 'hotspot') {
        const hsGrid = el('div', undefined, 'as-hotspot-grid');
        if (!hotspotsLoaded) {
          hsGrid.append(el('p', '正在加载今日精选健康与保险热点…', 'as-header-sub'));
        } else {
          for (const hs of hotspots) {
            const item = el('button', undefined, 'as-hotspot-item');
            item.type = 'button';
            if (selectedHotspot && selectedHotspot.title === hs.title) item.classList.add('selected');
            item.append(
              el('span', hs.track_label || '精选热点', 'as-hotspot-tag'),
              el('span', hs.suggested_angle || hs.title, 'as-hotspot-title'),
              el('span', `原话题：${hs.title}｜${hs.anchor}`, 'as-hotspot-anchor')
            );
            item.addEventListener('click', () => {
              selectedHotspot = hs;
              draftInputText = `${hs.title}（切入建议：${hs.suggested_angle}）`;
              renderWorkspace();
            });
            hsGrid.append(item);
          }
        }
        composer.append(hsGrid);
      } else if (createMode === 'question') {
        const capBlock = el('div', undefined, 'as-field-block');
        capBlock.style.marginBottom = '10px';
        capBlock.append(el('div', '💡 没灵感？点一下高频客户提问直接填入：', 'as-label'));
        const capChips = el('div', undefined, 'as-chips');
        for (const q of presets.question_capsules || []) {
          const c = el('button', q, 'as-chip');
          c.type = 'button';
          c.addEventListener('click', () => {
            draftInputText = q;
            renderWorkspace();
          });
          capChips.append(c);
        }
        capBlock.append(capChips);
        composer.append(capBlock);
      }

      const inputBlock = el('div', undefined, 'as-field-block');
      const lblMap = {
        question: '输入你想聊的一个具体问题、办事经验或客户常见误区：',
        hotspot: '已选热点话题（也可自行补充你想切入的角度）：',
        imitate: '粘贴一篇你觉得写得好的参考图文文案（AI 只借鉴节奏结构，内容会 100% 重新原创）：',
      };
      inputBlock.append(el('label', lblMap[createMode], 'as-label'));
      const mainTa = el('textarea', undefined, 'as-textarea');
      mainTa.rows = createMode === 'imitate' ? 5 : 3;
      mainTa.maxLength = 3500;
      mainTa.placeholder = createMode === 'imitate'
        ? '在此粘贴参考笔记的标题与正文（不超过 3500 字）…'
        : '例如：很多客户以为体检有结节就不能买医疗险了，其实分清楚这3种情况根本不用慌…';
      mainTa.value = draftInputText;
      mainTa.addEventListener('input', () => { draftInputText = mainTa.value; });
      inputBlock.append(mainTa);

      const actionBar = el('div', undefined, 'as-header-meta');
      actionBar.style.marginTop = '12px';
      actionBar.style.justifyContent = 'space-between';

      const visSelectWrap = el('div', undefined, 'as-header-meta');
      visSelectWrap.append(el('span', '配图摄影画风：', 'as-header-sub'));
      const visSelect = el('select', undefined, 'as-select');
      visSelect.style.width = 'auto';
      for (const vs of presets.visual_styles || []) {
        visSelect.append(new Option(vs.label, vs.id, false, selectedVisualStyle === vs.id));
      }
      visSelect.addEventListener('change', () => { selectedVisualStyle = visSelect.value; });
      visSelectWrap.append(visSelect);

      const createBtn = el('button', '✨ 一键生成 4 页图文套稿', 'as-btn primary lg');
      createBtn.type = 'button';
      createBtn.addEventListener('click', async () => {
        if (draftInputText.trim().length < 2) {
          setStatus('请先输入或点选一个要写的主题内容', 'error');
          mainTa.focus();
          return;
        }
        createBtn.disabled = true;
        createBtn.textContent = 'AI 正在按你的人设撰写 4 页图文套稿（约 12~20 秒）…';
        setStatus('正在构思 3 个高点击标题、4 页精炼图内大字与发布正文…');
        try {
          const created = await studioApi('/posts', 'POST', {
            persona_id: persona ? persona.id : null,
            source_kind: createMode,
            source_input: draftInputText.trim(),
            topic_id: createMode === 'hotspot' && selectedHotspot?.topic_id ? selectedHotspot.topic_id : null,
            visual_style: selectedVisualStyle,
            extra_note: draftExtraNote,
          });
          currentPost = created;
          selectedVisualStyle = created.visual_style || selectedVisualStyle;
          boot.posts = [created, ...(boot.posts || []).filter(p => p.id !== created.id)];
          setStatus('图文套稿已生成！建议先点击第 1 页的「🎨 生成 2K 封面图」，满意后再一键生成全部内页。', 'ok');
          renderWorkspace();
          $('as-active-post-card')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        } catch (err) {
          if (err?.name !== 'AbortError') setStatus(err.message, 'error');
        } finally {
          createBtn.disabled = false;
          createBtn.textContent = '✨ 一键生成 4 页图文套稿';
        }
      });

      actionBar.append(visSelectWrap, createBtn);
      composer.append(inputBlock, actionBar);
      container.append(composer);
    }

    // Active Post Editor & 2K Image Studio
    if (!currentPost && boot?.posts?.length) {
      currentPost = boot.posts[0];
      selectedVisualStyle = currentPost.visual_style || selectedVisualStyle;
    }

    if (currentPost) {
      container.append(buildActivePostWorkspace(currentPost));
    }

    // Recent Posts History List
    if (boot?.posts?.length > 0) {
      const histCard = el('section', undefined, 'as-card');
      const hHead = el('div', undefined, 'as-card-head');
      hHead.append(
        el('div').appendChild(el('h2', scopeMode === 'org' ? `本机构成员近期图文稿件（${boot.posts.length}）` : `我的历史图文稿件（${boot.posts.length}）`)).parentNode
      );
      histCard.append(hHead);
      const hList = el('div', undefined, 'as-history-list');
      for (const item of boot.posts) {
        const box = el('div', undefined, 'as-history-item');
        if (currentPost && item.id === currentPost.id) box.classList.add('active');
        const titleLine = el('strong', item.selected_title);
        titleLine.style.fontSize = '13.5px';
        const subMeta = [
          scopeMode === 'org' && item.owner_name ? `作者：${item.owner_name}` : '',
          item.persona_name ? `人设：${item.persona_name}` : '',
          `已出配图 ${item.ready_image_count || 0}/${item.card_count || 4} 张`,
        ].filter(Boolean).join(' · ');
        box.append(titleLine, el('span', subMeta, 'as-header-sub'));
        box.addEventListener('click', async () => {
          try {
            const fresh = await studioApi(`/posts/${item.id}`);
            currentPost = fresh;
            selectedVisualStyle = fresh.visual_style || 'warm_desk';
            renderWorkspace();
            schedulePolling();
            $('as-active-post-card')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
          } catch (err) {
            if (err?.name !== 'AbortError') setStatus(err.message, 'error');
          }
        });
        hList.append(box);
      }
      histCard.append(hList);
      container.append(histCard);
    }

    return container;
  }

  function buildActivePostWorkspace(post) {
    cardDomMap.clear();
    const isOwner = post.owner_id === state.user?.id;
    const wrap = el('section', undefined, 'as-card');
    wrap.id = 'as-active-post-card';

    const head = el('div', undefined, 'as-card-head');
    const hLeft = el('div');
    hLeft.append(
      el('h2', isOwner ? '图文成稿与 2K 精品配图工作台' : `审阅稿件：${post.selected_title}（作者：${post.owner_name || '成员'}）`),
      el('p', '图上大字与正文均可随时手改；配图采用生产级即梦 2K（1776×2368）自然光摄影直出。')
    );
    const hRight = el('div', undefined, 'as-header-meta');
    if (isOwner) {
      const saveAllBtn = el('button', '💾 保存文案修改', 'as-btn sm');
      saveAllBtn.type = 'button';
      saveAllBtn.addEventListener('click', async () => {
        const updates = collectPostFormUpdates();
        if (!updates) return;
        saveAllBtn.disabled = true;
        try {
          const saved = await studioApi(`/posts/${post.id}`, 'PUT', updates);
          currentPost = saved;
          boot.posts = (boot.posts || []).map(p => (p.id === saved.id ? saved : p));
          setStatus('文案与卡片文字修改已保存！如改了图上文字，点对应卡片的「按新文字重绘」即可更新图片。', 'ok');
          renderWorkspace();
          schedulePolling();
        } catch (err) {
          if (err?.name !== 'AbortError') setStatus(err.message, 'error');
        } finally {
          saveAllBtn.disabled = false;
        }
      });
      const delBtn = el('button', '删除本稿', 'as-btn sm');
      delBtn.type = 'button';
      delBtn.addEventListener('click', async () => {
        if (!window.confirm(`确定删除稿件《${post.selected_title}》吗？`)) return;
        try {
          await studioApi(`/posts/${post.id}`, 'DELETE');
          boot.posts = (boot.posts || []).filter(p => p.id !== post.id);
          currentPost = boot.posts[0] || null;
          setStatus('稿件已删除', '');
          renderWorkspace();
        } catch (err) {
          if (err?.name !== 'AbortError') setStatus(err.message, 'error');
        }
      });
      hRight.append(saveAllBtn, delBtn);
    }
    head.append(hLeft, hRight);
    wrap.append(head);

    const stack = el('div', undefined, 'as-form-grid');

    // Compliance / Anti-shadowban Notices
    if (Array.isArray(post.compliance_notices) && post.compliance_notices.length) {
      const noticeBox = el('div', undefined, 'as-notice-box');
      for (const n of post.compliance_notices) {
        noticeBox.append(el('div', `⚠️ ${n}`));
      }
      stack.append(noticeBox);
    }

    // 1. Title Picker + Copy
    const titleBlock = el('div', undefined, 'as-field-block');
    titleBlock.append(el('div', '① 发布标题（点选备选标题，或直接在框内微调，≤20字最佳）', 'as-label'));
    if (Array.isArray(post.title_options) && post.title_options.length) {
      const tChips = el('div', undefined, 'as-chips');
      for (const opt of post.title_options) {
        const chip = el('button', opt, 'as-chip');
        chip.type = 'button';
        chip.setAttribute('aria-pressed', String(post.selected_title === opt));
        chip.addEventListener('click', () => {
          post.selected_title = opt;
          const inp = $('as-selected-title-input');
          if (inp) inp.value = opt;
          for (const b of tChips.querySelectorAll('button')) {
            b.setAttribute('aria-pressed', String(b.textContent === opt));
          }
        });
        tChips.append(chip);
      }
      titleBlock.append(tChips);
    }
    const titleInputRow = el('div', undefined, 'as-header-meta');
    const titleInp = el('input', undefined, 'as-input');
    titleInp.id = 'as-selected-title-input';
    titleInp.style.flex = '1';
    titleInp.maxLength = 60;
    titleInp.readOnly = !isOwner;
    titleInp.value = post.selected_title;
    const copyTitleBtn = el('button', '📋 复制标题', 'as-btn sm primary');
    copyTitleBtn.type = 'button';
    copyTitleBtn.addEventListener('click', () => { void copyText(titleInp.value.trim(), '发布标题已复制'); });
    titleInputRow.append(titleInp, copyTitleBtn);
    titleBlock.append(titleInputRow);
    stack.append(titleBlock);

    // 2. 4-Page 3:4 2K Image Cards Studio
    const cardsBlock = el('div', undefined, 'as-field-block');
    cardsBlock.append(el('div', '② 4 页图文卡片与 2K 配图（建议先生成封面确认风格，再一键生成全部内页）', 'as-label'));

    const toolbar = el('div', undefined, 'as-cards-toolbar');
    const tbLeft = el('div', undefined, 'as-header-meta');
    if (isOwner) {
      const genCoverBtn = el('button', '🎨 第1步：生成 2K 封面图', 'as-btn accent');
      genCoverBtn.type = 'button';
      genCoverBtn.addEventListener('click', () => { void submitSingleCardImage(1, true); });

      const genAllBtn = el('button', '🚀 第2步：一键生成剩余全部配图', 'as-btn primary');
      genAllBtn.type = 'button';
      genAllBtn.addEventListener('click', async () => {
        genAllBtn.disabled = true;
        try {
          await submitRemainingInnerImages();
        } finally {
          genAllBtn.disabled = false;
        }
      });

      const vStyleSel = el('select', undefined, 'as-select');
      vStyleSel.style.width = 'auto';
      for (const vs of boot?.presets?.visual_styles || []) {
        vStyleSel.append(new Option(`画风：${vs.label}`, vs.id, false, selectedVisualStyle === vs.id));
      }
      vStyleSel.addEventListener('change', () => { selectedVisualStyle = vStyleSel.value; });
      tbLeft.append(genCoverBtn, genAllBtn, vStyleSel);
    }

    const tbRight = el('div', undefined, 'as-header-meta');
    const readyCards = (post.cards || []).filter(c => c.image_status === 'success' && c.download_url);
    const dlAllBtn = el(
      'button',
      readyCards.length > 0 ? `📥 下载已完成高清图 (${readyCards.length}张)` : '📥 下载高清配图',
      'as-btn'
    );
    dlAllBtn.id = 'as-download-all-btn';
    dlAllBtn.type = 'button';
    dlAllBtn.disabled = readyCards.length === 0;
    dlAllBtn.addEventListener('click', () => {
      const done = (currentPost?.cards || []).filter(c => c.image_status === 'success' && c.download_url);
      done.forEach((c, idx) => {
        setTimeout(() => triggerDownload(c.download_url), idx * 450);
      });
      setStatus(`已触发 ${done.length} 张 2K 高清配图下载`, 'ok');
    });
    tbRight.append(dlAllBtn);
    toolbar.append(tbLeft, tbRight);
    cardsBlock.append(toolbar);

    const cardsGrid = el('div', undefined, 'as-cards-grid');
    for (const card of post.cards || []) {
      const cardNode = el('article', undefined, 'as-note-card');
      const cHead = el('div', undefined, 'as-note-card-head');
      cHead.append(el('span', `P${card.page_no} · ${ROLE_LABELS[card.role] || '内页'}`));
      const statusBadge = el('span', '', 'as-badge neutral');
      cHead.append(statusBadge);

      const frameEl = el('div', undefined, 'as-visual-frame');
      const bodyEl = el('div', undefined, 'as-note-card-body');

      const headInp = el('input', undefined, 'as-input');
      headInp.maxLength = 26;
      headInp.readOnly = !isOwner;
      headInp.value = card.headline || '';
      headInp.placeholder = '图上醒目主大字（建议 ≤13 字）';
      headInp.title = '图上主大字标题';

      const subInp = el('input', undefined, 'as-input');
      subInp.maxLength = 60;
      subInp.readOnly = !isOwner;
      subInp.value = card.subtext || '';
      subInp.placeholder = '图上副标题短句（建议 ≤24 字）';
      subInp.title = '图上副标短句';

      const sceneDetails = el('details');
      const sceneSum = el('summary', '调整摄影画面与排字方式');
      sceneSum.style.fontSize = '12px';
      sceneSum.style.color = '#64748b';
      sceneSum.style.cursor = 'pointer';
      const sceneInner = el('div', undefined, 'as-field-block');
      sceneInner.style.marginTop = '6px';
      const sceneInp = el('textarea', undefined, 'as-textarea');
      sceneInp.rows = 2;
      sceneInp.maxLength = 220;
      sceneInp.readOnly = !isOwner;
      sceneInp.value = card.scene_desc || '';
      const chkLabel = el('label', undefined, 'as-header-sub');
      chkLabel.style.display = 'flex';
      chkLabel.style.alignItems = 'center';
      chkLabel.style.gap = '6px';
      const renderTextChk = el('input');
      renderTextChk.type = 'checkbox';
      renderTextChk.disabled = !isOwner;
      renderTextChk.checked = card.render_text !== false;
      chkLabel.append(renderTextChk, el('span', '在图片上直接排版上述中文大字（取消则生成纯无字摄影背景图）'));
      sceneInner.append(sceneInp, chkLabel);
      sceneDetails.append(sceneSum, sceneInner);

      const actionsEl = el('div', undefined, 'as-note-card-actions');
      bodyEl.append(headInp, subInp, sceneDetails, actionsEl);
      cardNode.append(cHead, frameEl, bodyEl);
      cardsGrid.append(cardNode);

      const refs = { frameEl, statusBadgeEl: statusBadge, actionsEl, headInput: headInp, subInput: subInp, sceneInput: sceneInp, renderTextChk };
      cardDomMap.set(card.page_no, refs);
      renderCardFrameAndActions(card, refs);
    }
    cardsBlock.append(cardsGrid);
    stack.append(cardsBlock);

    // 3. Copyable Caption Body + Hashtags + First Comment + Quick AI Refine
    const copyGrid = el('div', undefined, 'as-copy-grid');

    const capCol = el('div', undefined, 'as-field-block');
    capCol.append(el('label', '③ 发布正文与话题标签（可直接复制整段发小红书）', 'as-label'));
    const capTa = el('textarea', undefined, 'as-textarea');
    capTa.id = 'as-caption-body-input';
    capTa.rows = 9;
    capTa.maxLength = 5000;
    capTa.readOnly = !isOwner;
    capTa.value = post.caption_body || '';

    const tagInp = el('input', undefined, 'as-input');
    tagInp.id = 'as-hashtags-input';
    tagInp.readOnly = !isOwner;
    tagInp.value = (post.hashtags || []).map(t => `#${t}`).join(' ');
    tagInp.placeholder = '#家庭保障规划 #实用避坑清单';

    const copyFullBtn = el('button', '📋 一键复制完整正文（含 #话题标签）', 'as-btn primary');
    copyFullBtn.type = 'button';
    copyFullBtn.addEventListener('click', () => {
      const fullText = `${capTa.value.trim()}\n\n${tagInp.value.trim()}`.trim();
      void copyText(fullText, '完整发布正文与话题标签已复制！');
    });
    capCol.append(capTa, tagInp, copyFullBtn);

    const rightCol = el('div', undefined, 'as-form-grid');
    const cmtBlock = el('div', undefined, 'as-field-block');
    const cmtLbl = el('label', '④ 作者首评（发帖后立刻贴在自己评论区第1条，吸引读者互动）', 'as-label');
    const cmtTa = el('textarea', undefined, 'as-textarea');
    cmtTa.id = 'as-first-comment-input';
    cmtTa.rows = 4;
    cmtTa.maxLength = 500;
    cmtTa.readOnly = !isOwner;
    cmtTa.value = post.first_comment || '';
    const copyCmtBtn = el('button', '📋 一键复制首评', 'as-btn');
    copyCmtBtn.type = 'button';
    copyCmtBtn.addEventListener('click', () => { void copyText(cmtTa.value.trim(), '作者首评已复制！发布笔记后贴到第一条评论即可'); });
    cmtBlock.append(cmtLbl, cmtTa, copyCmtBtn);
    rightCol.append(cmtBlock);

    if (isOwner) {
      const refineBlock = el('div', undefined, 'as-field-block');
      refineBlock.append(el('div', '✨ 觉得语气想微调？点一下让 AI 改稿（已生成的配图不会丢失）：', 'as-label'));
      const refineChips = el('div', undefined, 'as-chips');
      const quickPrompts = [
        '语气更口语接地气一点，像和朋友聊天',
        '正文再精简利落一点，重点用清单列出',
        '换3个反差感更强、更让人想点进来的标题',
      ];
      for (const qp of quickPrompts) {
        const b = el('button', qp, 'as-chip');
        b.type = 'button';
        b.addEventListener('click', async () => {
          for (const btn of refineChips.querySelectorAll('button')) btn.disabled = true;
          setStatus(`AI 正在按「${qp}」为你调整文案…`);
          try {
            const refined = await studioApi(`/posts/${post.id}/refine`, 'POST', { instruction: qp });
            currentPost = refined;
            boot.posts = (boot.posts || []).map(p => (p.id === refined.id ? refined : p));
            setStatus('AI 改稿已完成！', 'ok');
            renderWorkspace();
            schedulePolling();
          } catch (err) {
            if (err?.name !== 'AbortError') setStatus(err.message, 'error');
          } finally {
            for (const btn of refineChips.querySelectorAll('button')) btn.disabled = false;
          }
        });
        refineChips.append(b);
      }
      refineBlock.append(refineChips);
      rightCol.append(refineBlock);
    }

    copyGrid.append(capCol, rightCol);
    stack.append(copyGrid);

    wrap.append(stack);
    return wrap;
  }

  function renderWorkspace() {
    const r = root();
    if (!r) return;
    renderHeaderMeta();
    r.replaceChildren();
    if (!boot) return;
    r.append(buildStepper());
    if (activeStep === 'persona') {
      r.append(buildPersonaSection());
    } else {
      r.append(buildCreateSection());
      schedulePolling();
    }
  }

  async function loadBootstrap(preserveStep = false) {
    const seq = sessionSeq;
    setStatus('正在加载你的 IP 人设与图文工作台…');
    try {
      const data = await studioApi(`/bootstrap?scope=${scopeMode}`);
      if (seq !== sessionSeq) return;
      const firstLoad = !initialized;
      boot = data;
      initialized = true;
      if (firstLoad || !preserveStep) {
        if (boot.personas.length > 0) {
          selectedPersonaId = boot.personas[0].id;
          selectedVisualStyle = boot.personas[0].visual_style || 'warm_desk';
          showPersonaWizard = false;
          editingPersona = null;
          activeStep = boot.posts.length > 0 ? 'create' : 'persona';
        } else {
          activeStep = 'persona';
          showPersonaWizard = true;
          editingPersona = defaultWizardState(null);
        }
      } else if (editingPersona && !editingPersona.publishing_account_id && boot.my_accounts.length > 0) {
        editingPersona.publishing_account_id = boot.my_accounts[0].id;
      }
      setStatus('');
      renderWorkspace();
      if (activeStep === 'create' && !hotspotsLoaded) {
        void loadHotspots();
      }
    } catch (err) {
      if (err?.name !== 'AbortError') setStatus(err.message, 'error');
    }
  }

  function isViewing(signedIn) {
    if (!signedIn) return false;
    if (location.hash === '#agent-studio') return true;
    return Boolean(state.user?.role === 'agent' && (!location.hash || location.hash === '#'));
  }

  function syncView(signedIn) {
    const viewing = isViewing(signedIn);
    const p = panel();
    if (p) p.hidden = !viewing;
    const navLink = $('agent-studio-link');
    if (navLink) navLink.setAttribute('aria-current', viewing ? 'page' : 'false');

    if (viewing && !opened) {
      opened = true;
      void loadBootstrap(initialized);
      window.scrollTo(0, 0);
    } else if (!viewing && opened) {
      opened = false;
      clearPolling();
      closeLightbox();
    }
    return viewing;
  }

  function reset() {
    sessionSeq++;
    opened = false;
    initialized = false;
    clearPolling();
    closeLightbox();
    for (const ctrl of activeControllers) {
      try { ctrl.abort(); } catch {}
    }
    activeControllers.clear();
    boot = null;
    scopeMode = 'mine';
    activeStep = 'persona';
    editingPersona = null;
    showPersonaWizard = false;
    createMode = 'question';
    hotspots = [];
    hotspotsLoaded = false;
    selectedHotspot = null;
    draftInputText = '';
    draftExtraNote = '';
    selectedPersonaId = null;
    selectedVisualStyle = 'warm_desk';
    currentPost = null;
    cardDomMap.clear();
    if (root()) root().replaceChildren();
    if ($('as-header-meta')) $('as-header-meta').replaceChildren();
    setStatus('');
    if (panel()) panel().hidden = true;
  }

  return { syncView, reset };
})();
