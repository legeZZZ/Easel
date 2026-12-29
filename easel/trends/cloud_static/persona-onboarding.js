'use strict';

const personaOnboarding = (() => {
  const baseEndpoint = '/desk/persona-onboarding';
  const pubEndpoint = '/desk/publishing-accounts';
  const platformNames = {
    xiaohongshu: '小红书',
    wechat_channels: '微信视频号',
    douyin: '抖音',
    kuaishou: '快手',
  };

  const LIFE_CHOICES = [
    { key: '年轻上班族', label: '💼 年轻上班族（20-32岁打拼）' },
    { key: '宝妈奶爸', label: '👶 宝妈 / 奶爸（重心在孩子）' },
    { key: '上有老下有小', label: '🏠 上有老下有小（全家都要顾）' },
    { key: '常操心爸妈', label: '🧓 常操心退休爸妈健康' },
    { key: '熟龄', label: '🌷 45岁+ 自在熟龄生活' },
  ];

  const SKILL_CHOICES = [
    { key: '爱做饭研究吃', label: '🍳 爱买菜做饭研究吃' },
    { key: '调理过小毛病', label: '🌿 自己或家人调理过小毛病' },
    { key: '爱算账', label: '🧮 爱算账 / 做过财务人事懂政策' },
    { key: '医疗药店健康', label: '🩺 干过医院药店或健康保障服务' },
    { key: '理科较真', label: '🔬 买东西爱看配料成分与细则' },
    { key: '零基础好开口', label: '✨ 零基础，想找最简单好开口的' },
  ];

  const TONE_CHOICES = [
    { label: '📝 直接给步骤清单', desc: '一步二步列清楚，大家照着抄就行', voiceId: '红圈保姆派', match: '直接给清单' },
    { label: '🌿 温和像自家人', desc: '不吓唬人不制造焦虑，像自家姐弟慢慢聊', voiceId: '温和定心派', match: '温和像家人' },
    { label: '📊 帮人算账省钱', desc: '不划算的先劝别花冤枉钱，只挑实在的', voiceId: '劝退算账派', match: '算账帮省钱' },
    { label: '🔍 较真帮人避坑', desc: '专扒网上传言和容易踩的小坑，只留真管用的', voiceId: '较真辟谣派', match: '较真拆套路' },
  ];

  const AD_TRAP_WORDS = ['益生菌', '鱼油', '辅酶', '蛋白粉', '保健品', '氨糖', '意外险', '宝宝保险', '百万医疗', '重疾险'];

  let catalogCache = null;
  let pendingAccountBindPayload = null;
  let activePageOpened = false;
  let studioReturnCallback = null;

  const ws = {
    step: 1,
    entryMode: 'topic', // 'topic' | 'role'
    queryText: '',
    roleLife: '上有老下有小',
    roleSkill: '爱做饭研究吃',
    matchedCards: [],
    matchSummary: '',
    trapNotice: '',
    batchIdx: 0,
    selectedCard: null,
    voiceId: '温和定心派',
    gender: 'female',
    city: '',
    callName: '',
    customExp: '',
    saltOffset: 0,
    candidates: [],
    selectedCandIdx: 0,
    editedBio: '',
    editedPos: '',
    pickedNick: '',
    newPlatform: 'xiaohongshu',
    newPlatformAccount: '',
    targetAccountId: '', // '' means create a brand-new account!
    myAccounts: [],
    busy: false,
    statusText: '',
    statusErr: false,
    catalogModalOpen: false,
    catalogDoorFilter: 'ALL',
    importModalOpen: false,
  };

  async function copyTextSafe(text, btn, okLabel = '✅ 已复制') {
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
      btn.textContent = okLabel;
      setTimeout(() => { btn.textContent = orig; }, 1800);
    } catch {
      btn.textContent = '请手动长按复制';
      setTimeout(() => { btn.textContent = orig; }, 1800);
    }
  }

  async function fetchCatalog(force = false) {
    if (!force && catalogCache) return catalogCache;
    catalogCache = await api(`${baseEndpoint}/catalog`);
    return catalogCache;
  }

  async function fetchWritableAccounts() {
    try {
      const res = await api(`${pubEndpoint}?scope=mine`);
      ws.myAccounts = Array.isArray(res.items) ? res.items : [];
    } catch {
      ws.myAccounts = [];
    }
  }

  function clearPendingBind() {
    pendingAccountBindPayload = null;
  }

  async function commitPendingToAccount(publishingAccountId, finalPositioningText = '', finalNameText = '') {
    if (!pendingAccountBindPayload || !publishingAccountId) return null;
    const payload = {
      ...pendingAccountBindPayload,
      publishing_account_id: Number(publishingAccountId),
      positioning: (finalPositioningText || pendingAccountBindPayload.positioning || '').trim(),
      update_account_name: (finalNameText || '').trim(),
    };
    const res = await api(`${baseEndpoint}/apply`, 'POST', payload);
    pendingAccountBindPayload = null;
    catalogCache = null;
    return res;
  }

  function scoreCard(card, rawQuery, preferDoorId = '') {
    const q = (rawQuery || '').trim().toLowerCase();
    if (!q) return 0;
    const kws = Array.isArray(card.search_keywords) ? card.search_keywords : [];
    const demos = (card.hotspot_demos || []).map(d => `${d.hotspot || ''} ${d.demo_title || ''}`);
    const hay = [
      card.style_tag || '',
      card.one_liner || '',
      card.positioning || '',
      card.sector_label || '',
      card.life_stage_tag || '',
      card.skill_tag || '',
      ...kws,
      ...demos,
    ].join(' ').toLowerCase();

    let s = preferDoorId && card.door_id === preferDoorId ? 5 : 0;
    if (hay.includes(q)) s += 30;
    for (const kw of kws) {
      const kl = String(kw || '').toLowerCase();
      if (kl && (q.includes(kl) || kl.includes(q))) s += 22;
    }
    const cleanChars = q.replace(/[\s，。！？、,.!?]/g, '');
    const stopBigrams = new Set(['我是', '我想', '平时', '可以', '怎么', '什么', '想聊', '顺便', '做个', '账号']);
    for (let i = 0; i < cleanChars.length - 1; i++) {
      const bg = cleanChars.slice(i, i + 2);
      if (!stopBigrams.has(bg) && hay.includes(bg)) s += 4;
    }
    if (/宝妈|带娃|孩子|二胎|宝宝/.test(q) && /宝妈|孩子|娃|辅食|少儿/.test(hay)) s += 8;
    if (/老爸|爸妈|父母|老人|奶奶|爷爷/.test(q) && /爸妈|父母|老人|长辈|慢病/.test(hay)) s += 8;
    if (/护士|医院|药店|药房/.test(q) && /药|医院|陪诊|护理/.test(hay)) s += 12;
    if (/财务|会计|算账|人事|hr/.test(q) && /财务|算账|人事|退税|社保/.test(hay)) s += 12;
    return s;
  }

  function applyCardDefaults(card) {
    ws.selectedCard = card;
    ws.gender = card.gender === 'male' ? 'male' : 'female';
    const matchedTone = TONE_CHOICES.find(t => t.match === card.voice_tag || t.voiceId === card.default_voice_skeleton_id);
    ws.voiceId = matchedTone ? matchedTone.voiceId : (card.default_voice_skeleton_id || '温和定心派');
  }

  function runSearchMatch(queryStr, preferDoorId = '') {
    if (!catalogCache) return;
    const q = (queryStr || '').trim();
    if (!q) return;
    ws.queryText = q;
    const allCards = catalogCache.sample_cards || [];
    const scored = allCards
      .map(c => ({ c, s: scoreCard(c, q, preferDoorId) }))
      .sort((a, b) => b.s - a.s || (a.c.org_usage_count || 0) - (b.c.org_usage_count || 0));

    let hits = scored.filter(x => x.s >= 8).map(x => x.c);
    if (hits.length < 4) {
      const fallbackDoor = (scored[0] && scored[0].c.door_id) || 'D1_meal_gut_metabolic';
      const extra = allCards.filter(c => c.door_id === fallbackDoor && !hits.some(h => h.id === c.id));
      hits = hits.concat(extra);
    }
    ws.matchedCards = hits.slice(0, 16);
    ws.batchIdx = 0;
    ws.matchSummary = `按「${q}」为你挑出最贴近的参考人设（每次看 4 张，点选一张直接下一步）`;
    if (q.length >= 6 && /我|以前|当过|干过|自家|老公|老爸|老妈|孩子/.test(q) && !ws.customExp) {
      ws.customExp = q;
    }
    const trap = AD_TRAP_WORDS.find(w => q.includes(w));
    ws.trapNotice = trap
      ? `💡 温馨提示：直接发「${trap}」单品推销，前排大多是品牌花钱投的商业广告，新号很难拿流量。下面已帮你匹配更容易涨粉的【成分避坑 / 日常调养 / 替自家人省钱算账】方向！`
      : '';
    ws.step = 2;
    ws.statusText = '';
    renderStandalonePage();
  }

  function runDoorMatch(door) {
    if (!catalogCache) return;
    const allCards = catalogCache.sample_cards || [];
    const pool = allCards
      .filter(c => c.door_id === door.id)
      .sort((a, b) => (a.org_usage_count || 0) - (b.org_usage_count || 0));
    ws.matchedCards = pool.length ? pool : allCards.slice(0, 12);
    ws.batchIdx = 0;
    ws.trapNotice = '';
    ws.matchSummary = `已选「${door.label}」，优先把同城同事较少选过的人设排在前面`;
    ws.step = 2;
    ws.statusText = '';
    renderStandalonePage();
  }

  function runIdentityMatch() {
    if (!catalogCache) return;
    const allCards = catalogCache.sample_cards || [];
    const scored = allCards.map(c => {
      let s = 0;
      const lifeBlob = `${c.life_stage_tag || ''} ${c.life_stage || ''}`;
      const skillBlob = `${c.skill_tag || ''} ${c.voice_tag || ''}`;
      if (lifeBlob.includes(ws.roleLife)) s += 16;
      if (ws.roleSkill === '爱算账' && /算账|财务|人事|政策|做表/.test(skillBlob)) s += 16;
      else if (ws.roleSkill === '医疗药店健康' && /医疗|药店|健康|护理|保障/.test(skillBlob)) s += 16;
      else if (skillBlob.includes(ws.roleSkill.slice(0, 3))) s += 16;
      s -= Math.min(6, (c.org_usage_count || 0) * 2);
      return { c, s };
    }).sort((a, b) => b.s - a.s);

    ws.matchedCards = scored.slice(0, 12).map(x => x.c);
    ws.batchIdx = 0;
    ws.trapNotice = '';
    ws.matchSummary = '按你的生活状态与顺手特长，跨 15 个健康领域挑出最容易起步的人设';
    ws.step = 2;
    ws.statusText = '';
    renderStandalonePage();
  }

  async function requestGenerateCandidates() {
    if (!ws.selectedCard || ws.busy) return;
    ws.busy = true;
    ws.statusErr = false;
    ws.statusText = '⏳ 正在结合你的情况写 3 套不重样的人设（约 6 秒）…';
    renderStandalonePage();
    try {
      const payload = {
        mode: 'card_fission',
        account_id: ws.targetAccountId ? Number(ws.targetAccountId) : null,
        sample_card_id: ws.selectedCard.id,
        gender: ws.gender,
        life_stage_id: ws.selectedCard.default_life_stage_id || 'sandwich_pillar_32_46',
        career_lens_id: ws.selectedCard.default_career_lens_id || 'family_steward',
        voice_skeleton_id: ws.voiceId || '温和定心派',
        city_anchor: (ws.city || '').trim(),
        nickname_seed: (ws.callName || '').trim(),
        custom_experience: (ws.customExp || '').trim(),
        salt_offset: ws.saltOffset,
        confirmed_real_experience: true,
      };
      const res = await api(`${baseEndpoint}/assemble`, 'POST', payload);
      ws.candidates = Array.isArray(res.candidates) ? res.candidates : [];
      if (!ws.candidates.length) throw new Error('未能生成候选方案，请重试');
      pickSchemeIndex(0);
      ws.step = 4;
      ws.statusText = '';
    } catch (err) {
      ws.statusErr = true;
      ws.statusText = err.message || '生成失败，请稍后重试';
    } finally {
      ws.busy = false;
      renderStandalonePage();
    }
  }

  function pickSchemeIndex(idx) {
    ws.selectedCandIdx = idx;
    const cand = ws.candidates[idx];
    if (!cand) return;
    ws.editedBio = cand.bio_suggestion || '';
    ws.editedPos = cand.positioning || '';
    const existingAcc = ws.myAccounts.find(a => String(a.id) === String(ws.targetAccountId));
    ws.pickedNick = (cand.nickname_suggestions && cand.nickname_suggestions[0]) || (existingAcc ? existingAcc.name : '');
  }

  async function saveAndGoCreatePost() {
    const cand = ws.candidates[ws.selectedCandIdx];
    if (!cand || ws.busy) return;
    const finalName = (ws.pickedNick || '').trim();
    const finalPos = (ws.editedPos || cand.positioning || '').trim();
    const finalBio = (ws.editedBio || cand.bio_suggestion || '').trim();
    if (!finalName) {
      ws.statusErr = true;
      ws.statusText = '请先填一个账号名字（也可以直接点上面的推荐名字）';
      renderStandalonePage();
      return;
    }
    if (finalPos.length < 12) {
      ws.statusErr = true;
      ws.statusText = '写稿人设说明至少需要写一句 12 字以上的完整介绍';
      renderStandalonePage();
      return;
    }

    ws.busy = true;
    ws.statusErr = false;
    ws.statusText = '⏳ 正在保存账号与专属人设…';
    renderStandalonePage();

    try {
      let pubAccId = ws.targetAccountId ? Number(ws.targetAccountId) : null;
      if (!pubAccId) {
        const platCode = (ws.newPlatformAccount || '').trim() ||
          `待填号_${(state.user && state.user.id) || 'u'}_${Date.now().toString(36).slice(-5)}`;
        const created = await api(pubEndpoint, 'POST', {
          platform: ws.newPlatform || 'xiaohongshu',
          name: finalName,
          platform_account: platCode,
          profile_url: '',
          positioning: finalPos,
          active: true,
          audience_ids: [],
        });
        pubAccId = Number(created.id);
        ws.targetAccountId = String(pubAccId);
      }

      const applied = await api(`${baseEndpoint}/apply`, 'POST', {
        publishing_account_id: pubAccId,
        source_mode: 'card_fission',
        mother_track_id: cand.mother_track_id,
        sample_card_id: cand.sample_card_id || (ws.selectedCard ? ws.selectedCard.id : ''),
        gender: cand.gender || ws.gender,
        life_stage_id: cand.life_stage_id || 'sandwich_pillar_32_46',
        career_lens_id: cand.career_lens_id || 'family_steward',
        voice_skeleton_id: cand.voice_skeleton_id || ws.voiceId,
        city_anchor: cand.city_anchor || ws.city,
        bio_structure_id: cand.bio_structure_id || '',
        visual_skin_id: cand.visual_skin_id || '',
        palette_seed_id: cand.palette_seed_id || 'amber_oat',
        cover_layout_id: cand.cover_layout_id || 'alert_closeup',
        positioning: finalPos,
        bio_text: finalBio,
        update_account_name: finalName,
        confirmed_real_experience: true,
        answers_snapshot: {
          custom_experience: ws.customExp,
          selected_card_id: ws.selectedCard ? ws.selectedCard.id : '',
          city: ws.city,
        },
      });

      catalogCache = null;
      await fetchWritableAccounts();
      try {
        sessionStorage.setItem('as_select_pub_id', String(pubAccId));
      } catch {}

      if (typeof studioReturnCallback === 'function') {
        const cb = studioReturnCallback;
        studioReturnCallback = null;
        cb(applied);
      }
      ws.statusErr = false;
      ws.statusText = `✅ 已保存账号「${finalName}」！正在打开图文创作…`;
      renderStandalonePage();
      setTimeout(() => {
        location.hash = '#agent-studio';
      }, 450);
    } catch (err) {
      ws.statusErr = true;
      ws.statusText = err.message || '保存失败，请检查填写内容后重试';
      renderStandalonePage();
    } finally {
      ws.busy = false;
    }
  }

  function buildHeaderSection() {
    const head = el('div', undefined, 'pw-top-head');
    const left = el('div');
    const h1 = el('h1', '人设搭建', 'pw-title');
    h1.id = 'persona-workshop-title';
    h1.tabIndex = -1;
    left.append(h1, el('p', '3 步定好账号名字、主页简介和写稿风格，自动和同城同事错开不重样', 'pw-subtitle'));

    const controls = el('div', undefined, 'pw-top-controls');
    const selWrap = el('label', undefined, 'pw-acct-select-wrap');
    selWrap.append(el('span', '目标账号：'));
    const sel = el('select', undefined, 'pw-acct-select');
    sel.append(new Option('➕ 新建一个账号', ''));
    for (const acc of ws.myAccounts) {
      const pName = platformNames[acc.platform] || acc.platform;
      sel.append(new Option(`换人设：${acc.name}（${pName}）`, String(acc.id)));
    }
    sel.value = String(ws.targetAccountId || '');
    sel.addEventListener('change', () => {
      ws.targetAccountId = sel.value;
      const hit = ws.myAccounts.find(a => String(a.id) === ws.targetAccountId);
      if (hit && !ws.callName) ws.callName = hit.name.slice(0, 5);
      renderStandalonePage();
    });
    selWrap.append(sel);
    controls.append(selWrap);

    const allBtn = el('button', '📚 全部 90 张人设卡', 'pw-btn');
    allBtn.type = 'button';
    allBtn.addEventListener('click', () => {
      ws.catalogModalOpen = true;
      renderStandalonePage();
    });
    controls.append(allBtn);

    if (state.user && state.user.is_super_admin) {
      const impBtn = el('button', '📥 导入卡包', 'pw-btn');
      impBtn.type = 'button';
      impBtn.addEventListener('click', () => {
        ws.importModalOpen = !ws.importModalOpen;
        renderStandalonePage();
      });
      controls.append(impBtn);
    }

    head.append(left, controls);
    return head;
  }

  function buildStepperSection() {
    const bar = el('div', undefined, 'pw-stepper');
    const steps = [
      [1, '第 1 步', '找你想做的方向'],
      [2, '第 2 步', '挑顺眼的参考人设'],
      [3, '第 3 步', '确认口气与称呼'],
      [4, '生成完成', '选 1 套保存开写'],
    ];
    for (const [num, sTop, sName] of steps) {
      const btn = el('button', undefined, 'pw-step-pill');
      btn.type = 'button';
      const st = ws.step === num ? 'active' : (ws.step > num ? 'done' : 'idle');
      btn.dataset.state = st;
      btn.append(
        el('div', `${ws.step > num ? '✓ ' : ''}${sTop}`, 'pw-step-num'),
        el('div', sName, 'pw-step-name')
      );
      btn.addEventListener('click', () => {
        if (num === 1) { ws.step = 1; renderStandalonePage(); }
        else if (num === 2 && ws.matchedCards.length) { ws.step = 2; renderStandalonePage(); }
        else if (num === 3 && ws.selectedCard) { ws.step = 3; renderStandalonePage(); }
        else if (num === 4 && ws.candidates.length) { ws.step = 4; renderStandalonePage(); }
      });
      bar.append(btn);
    }
    return bar;
  }

  function buildStep1View() {
    const wrap = el('div');

    // 1) Top Instant Search / Natural Idea Bar
    const searchCard = el('div', undefined, 'pw-card-surface');
    searchCard.append(el('p', '🔍 心里已经有想聊的词或自己的经历？直接输入 1 秒帮你找：', 'pw-search-title'));
    const row = el('div', undefined, 'pw-search-row');
    const inp = el('input', undefined, 'pw-search-input');
    inp.type = 'text';
    inp.value = ws.queryText;
    inp.placeholder = '例如：痛风 / 更年期 / 孩子追高 / 除甲醛 / 以前当过护士想聊带娃…';
    inp.addEventListener('input', () => { ws.queryText = inp.value; });
    inp.addEventListener('keydown', e => {
      if (e.key === 'Enter') {
        e.preventDefault();
        runSearchMatch(inp.value);
      }
    });
    const goBtn = el('button', '帮我找人设 →', 'pw-btn primary');
    goBtn.type = 'button';
    goBtn.addEventListener('click', () => runSearchMatch(inp.value));
    row.append(inp, goBtn);
    searchCard.append(row);

    const tryRow = el('div', undefined, 'pw-try-row');
    tryRow.append(el('span', '点一下试试：'));
    const examples = ['痛风高尿酸', '45岁更年期', '孩子脾胃追高', '新房除甲醛', '鱼油益生菌', '我是爱煲汤的宝妈，老公有脂肪肝'];
    for (const ex of examples) {
      const c = el('button', ex, 'pw-mini-chip');
      c.type = 'button';
      c.addEventListener('click', () => runSearchMatch(ex));
      tryRow.append(c);
    }
    searchCard.append(tryRow);
    wrap.append(searchCard);

    // 2) Mode Switcher: By Topic vs By My Identity
    const modeBar = el('div', undefined, 'pw-mode-bar');
    const seg = el('div', undefined, 'pw-mode-seg');
    const bTopic = el('button', '💬 按想聊的话题选', 'pw-mode-btn');
    bTopic.type = 'button';
    bTopic.setAttribute('aria-selected', String(ws.entryMode === 'topic'));
    bTopic.addEventListener('click', () => { ws.entryMode = 'topic'; renderStandalonePage(); });

    const bRole = el('button', '👤 不知道聊啥？按我的情况帮我推', 'pw-mode-btn');
    bRole.type = 'button';
    bRole.setAttribute('aria-selected', String(ws.entryMode === 'role'));
    bRole.addEventListener('click', () => { ws.entryMode = 'role'; renderStandalonePage(); });
    seg.append(bTopic, bRole);
    modeBar.append(
      seg,
      el('span', ws.entryMode === 'topic' ? '点大卡片，或直接点卡里面的具体小词都能进下一步' : '选两项你最熟的自身情况，自动跨领域帮你挑', 'pw-subtitle')
    );
    wrap.append(modeBar);

    if (ws.entryMode === 'topic') {
      const doorsGrid = el('div', undefined, 'pw-doors-grid');
      const doors = (catalogCache && catalogCache.doors) || [];
      for (const d of doors) {
        const card = el('div', undefined, 'pw-door-card');
        card.addEventListener('click', () => runDoorMatch(d));
        const top = el('div');
        top.append(el('span', d.badge, 'pw-door-badge'), el('h3', d.label, 'pw-door-title'));
        const kwsBox = el('div', undefined, 'pw-door-kws');
        for (const kw of (d.exposed_keywords || [])) {
          const kb = el('button', kw, 'pw-door-kw');
          kb.type = 'button';
          kb.addEventListener('click', e => {
            e.stopPropagation();
            runSearchMatch(kw, d.id);
          });
          kwsBox.append(kb);
        }
        card.append(top, kwsBox);
        doorsGrid.append(card);
      }
      wrap.append(doorsGrid);
    } else {
      const roleBox = el('div', undefined, 'pw-card-surface');
      const g1 = el('div', undefined, 'pw-role-group');
      g1.append(el('p', '1. 你现在的生活状态更像哪个？', 'pw-role-q'));
      const w1 = el('div', undefined, 'pw-choice-wrap');
      for (const opt of LIFE_CHOICES) {
        const b = el('button', opt.label, 'pw-choice-pill');
        b.type = 'button';
        b.setAttribute('aria-pressed', String(ws.roleLife === opt.key));
        b.addEventListener('click', () => { ws.roleLife = opt.key; renderStandalonePage(); });
        w1.append(b);
      }
      g1.append(w1);

      const g2 = el('div', undefined, 'pw-role-group');
      g2.append(el('p', '2. 你平时最顺手的老本行或习惯是？', 'pw-role-q'));
      const w2 = el('div', undefined, 'pw-choice-wrap');
      for (const opt of SKILL_CHOICES) {
        const b = el('button', opt.label, 'pw-choice-pill');
        b.type = 'button';
        b.setAttribute('aria-pressed', String(ws.roleSkill === opt.key));
        b.addEventListener('click', () => { ws.roleSkill = opt.key; renderStandalonePage(); });
        w2.append(b);
      }
      g2.append(w2);

      const act = el('div', undefined, 'pw-top-controls');
      const pushBtn = el('button', '帮我挑最适合我的 4 张人设卡 →', 'pw-btn primary lg');
      pushBtn.type = 'button';
      pushBtn.addEventListener('click', runIdentityMatch);
      act.append(pushBtn);
      roleBox.append(g1, g2, act);
      wrap.append(roleBox);
    }
    return wrap;
  }

  function buildStep2View() {
    const wrap = el('div');
    if (ws.trapNotice) {
      wrap.append(el('div', ws.trapNotice, 'pw-tip-banner'));
    }

    const pool = ws.matchedCards;
    const totalBatches = Math.max(1, Math.ceil(pool.length / 4));
    const bIdx = ws.batchIdx % totalBatches;
    const slice = pool.slice(bIdx * 4, bIdx * 4 + 4);

    const bar = el('div', undefined, 'pw-mode-bar');
    const left = el('div');
    const backBtn = el('button', '← 返回换方向', 'pw-btn');
    backBtn.type = 'button';
    backBtn.addEventListener('click', () => { ws.step = 1; renderStandalonePage(); });
    const titleSpan = el('strong', '  点选 1 张最顺眼的参考人设（点中即进下一步）：');
    titleSpan.style.fontSize = '15px';
    left.append(backBtn, titleSpan, el('p', `${ws.matchSummary}（第 ${bIdx + 1}/${totalBatches} 批）`, 'pw-subtitle'));

    const rotBtn = el('button', `🔄 换 4 张看看 (${bIdx + 1}/${totalBatches})`, 'pw-btn');
    rotBtn.type = 'button';
    rotBtn.addEventListener('click', () => {
      if (totalBatches <= 1 && catalogCache) {
        const curDoor = slice[0] ? slice[0].door_id : 'D1_meal_gut_metabolic';
        const extra = (catalogCache.sample_cards || []).filter(c => c.door_id === curDoor && !ws.matchedCards.some(m => m.id === c.id));
        ws.matchedCards = ws.matchedCards.concat(extra);
      }
      ws.batchIdx += 1;
      renderStandalonePage();
    });
    bar.append(left, rotBtn);
    wrap.append(bar);

    const grid = el('div', undefined, 'pw-four-grid');
    for (const c of slice) {
      const btn = el('button', undefined, 'pw-persona-card');
      btn.type = 'button';
      const top = el('div');
      const meta = el('div', undefined, 'pw-persona-meta');
      const secShort = (c.sector_label || c.sub_niche || '大健康').split('·')[0];
      meta.append(
        el('span', secShort, 'pw-persona-tag'),
        el('span', c.gender === 'male' ? '👨 适合男号/通用' : '👩 适合女号/通用')
      );
      top.append(
        meta,
        el('div', c.style_tag || '健康生活达人', 'pw-persona-title'),
        el('p', c.one_liner || c.positioning || '', 'pw-persona-desc')
      );
      const refs = (c.benchmark_refs || []).slice(0, 2).join('、');
      const foot = el('div', undefined, 'pw-persona-foot');
      foot.append(el('span', refs ? `📌 参考热门博主：${refs}` : '📌 热门个人号风格'), el('span', '选这张 →'));
      btn.append(top, foot);
      btn.addEventListener('click', () => {
        applyCardDefaults(c);
        ws.step = 3;
        ws.statusText = '';
        renderStandalonePage();
      });
      grid.append(btn);
    }
    wrap.append(grid);
    return wrap;
  }

  function buildStep3View() {
    const wrap = el('div', undefined, 'pw-card-surface');
    const c = ws.selectedCard;
    if (!c) {
      ws.step = 1;
      return buildStep1View();
    }

    const headRow = el('div', undefined, 'pw-mode-bar');
    headRow.style.marginTop = '0';
    const pickedInfo = el('div');
    pickedInfo.append(
      el('strong', `已选参考人设：${c.style_tag}`),
      el('p', c.one_liner || c.positioning || '', 'pw-subtitle')
    );
    const backBtn = el('button', '← 换一张卡', 'pw-btn');
    backBtn.type = 'button';
    backBtn.addEventListener('click', () => { ws.step = 2; renderStandalonePage(); });
    headRow.append(pickedInfo, backBtn);
    wrap.append(headRow);

    wrap.append(el('p', '1. 平时朋友问你事，你最像哪种说话口气？（已按卡片默认选好，也可换）', 'pw-role-q'));
    const toneGrid = el('div', undefined, 'pw-four-grid');
    for (const t of TONE_CHOICES) {
      const tb = el('button', undefined, 'pw-tone-card');
      tb.type = 'button';
      tb.setAttribute('aria-pressed', String(ws.voiceId === t.voiceId));
      tb.append(el('div', t.label, 'pw-tone-title'), el('div', t.desc, 'pw-tone-desc'));
      tb.addEventListener('click', () => { ws.voiceId = t.voiceId; renderStandalonePage(); });
      toneGrid.append(tb);
    }
    wrap.append(toneGrid);

    const fields = el('div', undefined, 'pw-fields-grid');
    // Gender
    const f1 = el('div');
    f1.append(el('label', '账号口吻性别', 'pw-field-label'));
    const gWrap = el('div', undefined, 'pw-choice-wrap');
    for (const [gcode, glabel] of [['female', '👩 女生'], ['male', '👨 男生']]) {
      const gb = el('button', glabel, 'pw-choice-pill');
      gb.type = 'button';
      gb.setAttribute('aria-pressed', String(ws.gender === gcode));
      gb.addEventListener('click', () => { ws.gender = gcode; renderStandalonePage(); });
      gWrap.append(gb);
    }
    f1.append(gWrap);

    // City
    const f2 = el('div');
    f2.append(el('label', '平时所在城市（和同事错开重样）', 'pw-field-label'));
    const cityInp = el('input', undefined, 'pw-input');
    cityInp.type = 'text';
    cityInp.value = ws.city;
    cityInp.placeholder = '如：上海 / 深圳 / 北京';
    cityInp.addEventListener('input', () => { ws.city = cityInp.value; });
    f2.append(cityInp);

    // Call name
    const f3 = el('div');
    f3.append(el('label', '账号里怎么称呼你', 'pw-field-label'));
    const nameInp = el('input', undefined, 'pw-input');
    nameInp.type = 'text';
    nameInp.value = ws.callName;
    nameInp.placeholder = '如：林姐 / 梁煜 / 大鹏';
    nameInp.addEventListener('input', () => { ws.callName = nameInp.value; });
    f3.append(nameInp);

    fields.append(f1, f2, f3);
    wrap.append(fields);

    const expBox = el('div');
    expBox.style.marginTop = '14px';
    expBox.append(el('label', '2. 有句你自己的真实经历想写进去吗？（选填，不填也能直接生成；填了吸粉更快）', 'pw-field-label'));
    const expInp = el('input', undefined, 'pw-input');
    expInp.type = 'text';
    expInp.value = ws.customExp;
    expInp.placeholder = '例如：陪老爸控糖5年 / 自己干眼3年调好了 / 以前在财务待过6年…';
    expInp.addEventListener('input', () => { ws.customExp = expInp.value; });
    expBox.append(expInp);
    wrap.append(expBox);

    const foot = el('div', undefined, 'pw-mode-bar');
    foot.style.marginTop = '18px';
    const msg = el('span', ws.statusText, ws.statusErr ? 'pw-status-msg error' : 'pw-status-msg');
    const genBtn = el('button', ws.busy ? '⏳ 正在为你写 3 套专属人设…' : '✨ 生成我的人设', 'pw-btn primary lg');
    genBtn.type = 'button';
    genBtn.disabled = ws.busy;
    genBtn.addEventListener('click', () => { void requestGenerateCandidates(); });
    foot.append(msg, genBtn);
    wrap.append(foot);

    return wrap;
  }

  function buildStep4View() {
    const wrap = el('div');
    const cand = ws.candidates[ws.selectedCandIdx];
    if (!cand) {
      ws.step = 3;
      return buildStep3View();
    }

    const topBar = el('div', undefined, 'pw-mode-bar');
    topBar.style.marginTop = '0';
    const backBtn = el('button', '← 返回微调上一页', 'pw-btn');
    backBtn.type = 'button';
    backBtn.addEventListener('click', () => { ws.step = 3; renderStandalonePage(); });
    const regenBtn = el('button', ws.busy ? '⏳ 正在重新写…' : '🔄 不满意？重新写 3 套', 'pw-btn');
    regenBtn.type = 'button';
    regenBtn.disabled = ws.busy;
    regenBtn.addEventListener('click', () => {
      ws.saltOffset += 1;
      void requestGenerateCandidates();
    });
    topBar.append(backBtn, regenBtn);
    wrap.append(topBar);

    const tabs = el('div', undefined, 'pw-scheme-tabs');
    ws.candidates.forEach((item, idx) => {
      const tb = el('button', `${item.recommend_badge || `方案 ${idx + 1}`} · ${item.sample_style_tag || ''}`, 'pw-scheme-tab');
      tb.type = 'button';
      tb.setAttribute('aria-selected', String(idx === ws.selectedCandIdx));
      tb.addEventListener('click', () => {
        pickSchemeIndex(idx);
        renderStandalonePage();
      });
      tabs.append(tb);
    });
    wrap.append(tabs);

    const card = el('div', undefined, 'pw-card-surface');

    // 1) Nicknames
    card.append(el('label', '🏷️ 推荐账号名字（点一下直接选用，也可在底下自己改）：', 'pw-field-label'));
    const nickRow = el('div', undefined, 'pw-choice-wrap');
    nickRow.style.marginBottom = '14px';
    for (const nk of (cand.nickname_suggestions || [])) {
      const nb = el('button', `+ ${nk}`, 'pw-nick-pill');
      nb.type = 'button';
      nb.setAttribute('aria-pressed', String(ws.pickedNick === nk));
      nb.addEventListener('click', () => {
        ws.pickedNick = nk;
        renderStandalonePage();
      });
      nickRow.append(nb);
    }
    card.append(nickRow);

    // 2) Bio
    const bioHead = el('div', undefined, 'pw-mode-bar');
    bioHead.style.margin = '0 0 6px';
    bioHead.append(el('label', '📱 小红书 / 视频号主页简介（点右边复制贴到手机 App 主页，也可直接在框里改字）：', 'pw-field-label'));
    const copyBioBtn = el('button', '📋 复制主页简介', 'pw-btn');
    copyBioBtn.type = 'button';
    copyBioBtn.addEventListener('click', () => { void copyTextSafe(ws.editedBio, copyBioBtn); });
    bioHead.append(copyBioBtn);
    card.append(bioHead);

    const bioTa = el('textarea', undefined, 'pw-textarea');
    bioTa.rows = 4;
    bioTa.value = ws.editedBio;
    bioTa.addEventListener('input', () => { ws.editedBio = bioTa.value; });
    card.append(bioTa);

    // 3) Positioning
    const posWrap = el('div');
    posWrap.style.marginTop = '14px';
    posWrap.append(el('label', '🎯 你的账号写稿人设（以后系统给你写图文就按这个感觉写，也可直接改）：', 'pw-field-label'));
    const posTa = el('textarea', undefined, 'pw-textarea');
    posTa.rows = 3;
    posTa.value = ws.editedPos;
    posTa.addEventListener('input', () => { ws.editedPos = posTa.value; });
    posWrap.append(posTa);
    card.append(posWrap);

    // 4) 2 Starter Topic Demos
    if (Array.isArray(cand.hotspot_demos) && cand.hotspot_demos.length) {
      const demoWrap = el('div');
      demoWrap.style.marginTop = '14px';
      demoWrap.append(el('label', '👀 按这个人设，第一周最容易火的 2 篇起步标题示范：', 'pw-field-label'));
      const dGrid = el('div', undefined, 'pw-demo-grid');
      for (const dm of cand.hotspot_demos) {
        const db = el('div', undefined, 'pw-demo-box');
        const dt = el('div', `《${dm.demo_title || ''}》`);
        dt.style.fontWeight = '700';
        dt.style.fontSize = '13.5px';
        const dn = el('p', dm.angle_note || '', 'pw-subtitle');
        db.append(dt, dn);
        dGrid.append(db);
      }
      demoWrap.append(dGrid);
      card.append(demoWrap);
    }

    // 5) 1-Click Save / Create Account & Go Write!
    const saveBar = el('div', undefined, 'pw-save-bar');
    const isCreatingNew = !ws.targetAccountId;
    saveBar.append(el(
      'div',
      isCreatingNew ? '🚀 最后一步：用这套人设直接创建账号并去写第一篇图文' : '🚀 最后一步：把这套新人设保存到当前选中的账号',
      'pw-role-q'
    ));

    const saveFields = el('div', undefined, 'pw-fields-grid');
    if (isCreatingNew) {
      const pf = el('div');
      pf.append(el('label', '发布平台', 'pw-field-label'));
      const pSel = el('select', undefined, 'pw-select');
      for (const [k, v] of Object.entries(platformNames)) {
        pSel.append(new Option(v, k));
      }
      pSel.value = ws.newPlatform;
      pSel.addEventListener('change', () => { ws.newPlatform = pSel.value; });
      pf.append(pSel);
      saveFields.append(pf);
    }

    const nf = el('div');
    nf.append(el('label', '最终账号名字', 'pw-field-label'));
    const nInp = el('input', undefined, 'pw-input');
    nInp.type = 'text';
    nInp.value = ws.pickedNick;
    nInp.addEventListener('input', () => { ws.pickedNick = nInp.value; });
    nf.append(nInp);
    saveFields.append(nf);

    if (isCreatingNew) {
      const af = el('div');
      af.append(el('label', '平台账号ID（选填，还没注册可留空）', 'pw-field-label'));
      const aInp = el('input', undefined, 'pw-input');
      aInp.type = 'text';
      aInp.value = ws.newPlatformAccount;
      aInp.placeholder = '如小红书号，可先留空以后再补';
      aInp.addEventListener('input', () => { ws.newPlatformAccount = aInp.value; });
      af.append(aInp);
      saveFields.append(af);
    }
    saveBar.append(saveFields);

    const saveFoot = el('div', undefined, 'pw-mode-bar');
    saveFoot.style.marginBottom = '0';
    const stMsg = el('span', ws.statusText, ws.statusErr ? 'pw-status-msg error' : 'pw-status-msg');
    const saveBtn = el(
      'button',
      ws.busy ? '⏳ 正在保存…' : (isCreatingNew ? '✅ 创建账号并保存人设，去写第一篇 →' : '✅ 保存到该账号，去写图文 →'),
      'pw-btn primary lg'
    );
    saveBtn.type = 'button';
    saveBtn.disabled = ws.busy;
    saveBtn.addEventListener('click', () => { void saveAndGoCreatePost(); });
    saveFoot.append(stMsg, saveBtn);
    saveBar.append(saveFoot);

    card.append(saveBar);
    wrap.append(card);
    return wrap;
  }

  function buildCatalogModal() {
    const backdrop = el('div', undefined, 'pw-modal-backdrop');
    backdrop.addEventListener('click', e => {
      if (e.target === backdrop) {
        ws.catalogModalOpen = false;
        renderStandalonePage();
      }
    });
    const dlg = el('div', undefined, 'pw-modal-dialog');
    const head = el('div', undefined, 'pw-mode-bar');
    head.style.marginTop = '0';
    head.append(el('strong', '📚 大健康 15 领域 · 全部 90 张参考人设卡（点任意一张直接带入定制）'));
    const closeBtn = el('button', '关闭 ✕', 'pw-btn');
    closeBtn.type = 'button';
    closeBtn.addEventListener('click', () => { ws.catalogModalOpen = false; renderStandalonePage(); });
    head.append(closeBtn);
    dlg.append(head);

    const allCards = (catalogCache && catalogCache.sample_cards) || [];
    const doors = (catalogCache && catalogCache.doors) || [];
    const filterRow = el('div', undefined, 'pw-choice-wrap');
    filterRow.style.marginBottom = '12px';

    const allPill = el('button', `全部 (${allCards.length})`, 'pw-mini-chip');
    allPill.type = 'button';
    if (ws.catalogDoorFilter === 'ALL') allPill.style.borderColor = '#0f766e';
    allPill.addEventListener('click', () => { ws.catalogDoorFilter = 'ALL'; renderStandalonePage(); });
    filterRow.append(allPill);

    for (const d of doors) {
      const cnt = allCards.filter(c => c.door_id === d.id).length;
      const dp = el('button', `${d.label} (${cnt})`, 'pw-mini-chip');
      dp.type = 'button';
      if (ws.catalogDoorFilter === d.id) dp.style.borderColor = '#0f766e';
      dp.addEventListener('click', () => { ws.catalogDoorFilter = d.id; renderStandalonePage(); });
      filterRow.append(dp);
    }
    dlg.append(filterRow);

    const shown = ws.catalogDoorFilter === 'ALL' ? allCards : allCards.filter(c => c.door_id === ws.catalogDoorFilter);
    const grid = el('div', undefined, 'pw-four-grid');
    grid.style.maxHeight = '62vh';
    grid.style.overflowY = 'auto';
    for (const c of shown) {
      const item = el('button', undefined, 'pw-persona-card');
      item.type = 'button';
      const top = el('div');
      top.append(
        el('div', `${(c.sector_label || '').split('·')[0]} · 参考：${(c.benchmark_refs || [])[0] || ''}`, 'pw-subtitle'),
        el('div', c.style_tag, 'pw-persona-title'),
        el('p', c.one_liner || c.positioning || '', 'pw-persona-desc')
      );
      item.append(top);
      item.addEventListener('click', () => {
        ws.catalogModalOpen = false;
        ws.matchedCards = allCards.filter(x => x.door_id === c.door_id);
        applyCardDefaults(c);
        ws.step = 3;
        renderStandalonePage();
      });
      grid.append(item);
    }
    dlg.append(grid);
    backdrop.append(dlg);
    return backdrop;
  }

  function buildSuperAdminImportBox() {
    const box = el('div', undefined, 'pw-card-surface');
    box.append(el('p', '📥 管理员扩充人设卡包（粘贴 JSON 后一键热更新入库，无需重启服务）', 'pw-role-q'));
    const ta = el('textarea', undefined, 'pw-textarea');
    ta.rows = 4;
    ta.placeholder = '{"source_tag":"202612_new_batch","sample_cards":[...]}';
    const msg = el('p', '', 'pw-status-msg');
    const row = el('div', undefined, 'pw-top-controls');
    row.style.marginTop = '8px';
    const btn = el('button', '校验并导入人设库', 'pw-btn primary');
    btn.type = 'button';
    btn.addEventListener('click', async () => {
      try {
        const parsed = JSON.parse(ta.value.trim());
        const res = await api(`${baseEndpoint}/admin/import-pack`, 'POST', parsed);
        catalogCache = null;
        await fetchCatalog(true);
        msg.className = 'pw-status-msg';
        msg.textContent = `✅ 成功导入 ${res.imported_count} 条人设卡片`;
      } catch (e) {
        msg.className = 'pw-status-msg error';
        msg.textContent = e.message || 'JSON 格式有误或缺少对标博主';
      }
    });
    row.append(btn);
    box.append(ta, row, msg);
    return box;
  }

  function renderStandalonePage() {
    const root = $('persona-workshop-root');
    if (!root) return;
    root.replaceChildren();
    if (!catalogCache) {
      root.append(el('p', '正在加载大健康人设库…', 'pw-subtitle'));
      return;
    }
    root.append(buildHeaderSection());
    if (ws.importModalOpen && state.user && state.user.is_super_admin) {
      root.append(buildSuperAdminImportBox());
    }
    root.append(buildStepperSection());

    if (ws.step === 1) root.append(buildStep1View());
    else if (ws.step === 2) root.append(buildStep2View());
    else if (ws.step === 3) root.append(buildStep3View());
    else root.append(buildStep4View());

    if (ws.catalogModalOpen) {
      root.append(buildCatalogModal());
    }
  }

  async function bootStandalonePage() {
    const root = $('persona-workshop-root');
    if (root && !catalogCache) {
      root.replaceChildren(el('p', '正在加载 15 大健康领域 · 90 张真人原型卡库…', 'pw-subtitle'));
    }
    try {
      const [cat] = await Promise.all([fetchCatalog(), fetchWritableAccounts()]);
      if (!ws.city) {
        ws.city = (cat.recommended_cities && cat.recommended_cities[0]) || '上海';
      }
      if (!ws.callName && state.user && state.user.display_name) {
        ws.callName = String(state.user.display_name).trim().slice(0, 5);
      }
      renderStandalonePage();
    } catch (err) {
      if (root) {
        root.replaceChildren(el('p', err.message || '加载人设库失败，请刷新重试', 'pw-status-msg error'));
      }
    }
  }

  function syncView(signedIn) {
    const panel = $('persona-workshop');
    if (!panel) return false;
    const active = Boolean(signedIn && location.hash === '#persona-workshop');
    panel.hidden = !active;
    if (active && !activePageOpened) {
      activePageOpened = true;
      void bootStandalonePage();
      window.scrollTo(0, 0);
    } else if (!active) {
      activePageOpened = false;
    }
    return active;
  }

  function openModalForAccount(account, onSaved) {
    ws.targetAccountId = account && account.id ? String(account.id) : '';
    if (account && account.name) ws.callName = account.name.slice(0, 5);
    ws.step = 1;
    studioReturnCallback = typeof onSaved === 'function' ? onSaved : null;
    location.hash = '#persona-workshop';
    if (activePageOpened) renderStandalonePage();
  }

  function mountWorkshop(container, options = {}) {
    if (!container) return;
    container.replaceChildren();
    const banner = el('div', undefined, 'pw-shortcut-banner');
    banner.append(
      el('span', '💡 不知道怎么起名或写人设？去「人设搭建」点 3 下就能自动生成名字、主页简介和写稿风格'),
    );
    const goBtn = el('button', '✨ 去「人设搭建」自动生成 →', 'pw-btn primary');
    goBtn.type = 'button';
    goBtn.addEventListener('click', () => {
      ws.targetAccountId = options.accountId ? String(options.accountId) : '';
      if (options.initialName) ws.callName = String(options.initialName).slice(0, 5);
      ws.step = 1;
      location.hash = '#persona-workshop';
    });
    banner.append(goBtn);
    container.append(banner);
  }

  function reset() {
    catalogCache = null;
    pendingAccountBindPayload = null;
    activePageOpened = false;
    studioReturnCallback = null;
    ws.step = 1;
    ws.queryText = '';
    ws.matchedCards = [];
    ws.selectedCard = null;
    ws.candidates = [];
    ws.targetAccountId = '';
    ws.customExp = '';
    ws.statusText = '';
    const panel = $('persona-workshop');
    if (panel) panel.hidden = true;
  }

  return {
    syncView,
    mountWorkshop,
    openModalForAccount,
    clearPendingBind,
    commitPendingToAccount,
    reset,
  };
})();
