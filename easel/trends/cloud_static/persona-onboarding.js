'use strict';

const personaOnboarding = (() => {
  const baseEndpoint = '/desk/persona-onboarding';
  let catalogCache = null;
  let pendingAccountBindPayload = null;
  let modalEl = null;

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

  async function fetchCatalog(accountId = null, force = false) {
    if (!force && catalogCache && !accountId) return catalogCache;
    const qs = accountId ? `?account_id=${encodeURIComponent(accountId)}` : '';
    const data = await api(`${baseEndpoint}/catalog${qs}`);
    if (!accountId) catalogCache = data;
    return data;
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

  function mountWorkshop(container, options = {}) {
    const {
      accountId = null,
      initialName = '',
      modeContext = 'embedded_form', // 'embedded_form' | 'standalone_modal'
      onSelectIntoForm = null,
      onAppliedImmediate = null,
    } = options;

    container.replaceChildren();
    const root = el('div', undefined, 'po-workshop-box');
    const statusLine = el('p', '正在加载人设选项…', 'publishing-hint');
    root.append(statusLine);
    container.append(root);

    const uiState = {
      tab: 'questionnaire', // 'questionnaire' | 'card_fission'
      gender: 'female',
      lifeStageId: 'sandwich_pillar_32_46',
      quadrantId: 'Q2_医保个税养老算账',
      motherTrackId: '2A_tax_pension',
      careerLensId: 'finance_acc',
      showAllCareers: false,
      voiceSkeletonId: '劝退算账派',
      cityAnchor: '',
      nicknameSeed: (initialName || '').slice(0, 6),
      confirmedRealExp: false,
      cardFilterGender: 'all',
      cardFilterQuadrant: 'all',
      selectedCardId: '',
      candidates: [],
      selectedCandIdx: 0,
      editedBio: '',
      editedPos: '',
      pickedNick: '',
      busy: false,
      showAdminImport: false,
    };

    let cat = null;

    function currentRequiresRealExp() {
      if (!cat) return false;
      if (uiState.tab === 'card_fission') {
        const sc = (cat.sample_cards || []).find(c => c.id === uiState.selectedCardId);
        const st = (cat.life_stages || []).find(s => s.id === uiState.lifeStageId);
        const cr = (cat.career_lenses || []).find(c => c.id === uiState.careerLensId);
        return Boolean(sc?.requires_real_experience || st?.requires_real_experience || cr?.requires_real_experience);
      }
      const st = (cat.life_stages || []).find(s => s.id === uiState.lifeStageId);
      const mt = (cat.mother_tracks || []).find(m => m.id === uiState.motherTrackId);
      const cr = (cat.career_lenses || []).find(c => c.id === uiState.careerLensId);
      return Boolean(st?.requires_real_experience || mt?.requires_real_experience || cr?.requires_real_experience);
    }

    function selectCandidate(idx) {
      uiState.selectedCandIdx = idx;
      const cand = uiState.candidates[idx];
      if (!cand) return;
      uiState.editedBio = cand.bio_suggestion || '';
      uiState.editedPos = cand.positioning || '';
      uiState.pickedNick = (cand.nickname_suggestions && cand.nickname_suggestions[0]) || '';
      if (modeContext === 'embedded_form') {
        syncEmbeddedSelection(cand, false);
      }
    }

    function buildApplyPayloadFromCurrent(cand) {
      return {
        source_mode: uiState.tab,
        mother_track_id: cand.mother_track_id,
        sample_card_id: cand.sample_card_id || '',
        gender: cand.gender || uiState.gender,
        life_stage_id: cand.life_stage_id || uiState.lifeStageId,
        career_lens_id: cand.career_lens_id || uiState.careerLensId,
        voice_skeleton_id: cand.voice_skeleton_id || uiState.voiceSkeletonId,
        city_anchor: cand.city_anchor || uiState.cityAnchor,
        bio_structure_id: cand.bio_structure_id || '',
        visual_skin_id: cand.visual_skin_id || '',
        palette_seed_id: cand.palette_seed_id || 'amber_oat',
        cover_layout_id: cand.cover_layout_id || 'alert_closeup',
        positioning: (uiState.editedPos || cand.positioning || '').trim(),
        bio_text: (uiState.editedBio || cand.bio_suggestion || '').trim(),
        confirmed_real_experience: Boolean(uiState.confirmedRealExp),
        answers_snapshot: {
          tab: uiState.tab,
          gender: uiState.gender,
          life_stage_id: uiState.lifeStageId,
          mother_track_id: uiState.motherTrackId,
          sample_card_id: uiState.selectedCardId,
          career_lens_id: uiState.careerLensId,
          voice_skeleton_id: uiState.voiceSkeletonId,
          city_anchor: uiState.cityAnchor,
        },
      };
    }

    function syncEmbeddedSelection(cand, notifyUser = true) {
      const payload = buildApplyPayloadFromCurrent(cand);
      pendingAccountBindPayload = payload;
      if (typeof onSelectIntoForm === 'function') {
        onSelectIntoForm({
          positioning: payload.positioning,
          bioText: payload.bio_text,
          nickname: uiState.pickedNick,
          notifyUser,
        });
      }
    }

    async function runAssemble() {
      if (uiState.busy || !cat) return;
      if (currentRequiresRealExp() && !uiState.confirmedRealExp) {
        statusLine.className = 'error';
        statusLine.textContent = '⚠️ 你选的话题需要本人或家人真有这段经历，请先勾选下方的真实经历确认框';
        return;
      }
      if (uiState.tab === 'card_fission' && !uiState.selectedCardId) {
        statusLine.className = 'error';
        statusLine.textContent = '请先从下方点选一张你喜欢的参考人设卡';
        return;
      }
      uiState.busy = true;
      statusLine.className = 'publishing-hint';
      statusLine.textContent = '✨ 正在结合你的城市和经历撰写 3 套不重样人设（约 3~5 秒）…';
      renderAll();
      try {
        const res = await api(`${baseEndpoint}/assemble`, 'POST', {
          mode: uiState.tab,
          account_id: accountId ? Number(accountId) : null,
          gender: uiState.gender,
          life_stage_id: uiState.lifeStageId,
          quadrant_id: uiState.quadrantId,
          mother_track_id: uiState.motherTrackId,
          sample_card_id: uiState.selectedCardId,
          career_lens_id: uiState.careerLensId,
          voice_skeleton_id: uiState.voiceSkeletonId,
          city_anchor: uiState.cityAnchor,
          nickname_seed: uiState.nicknameSeed,
          confirmed_real_experience: uiState.confirmedRealExp,
        });
        uiState.candidates = res.candidates || [];
        selectCandidate(0);
        statusLine.className = 'publishing-hint';
        statusLine.textContent = `🎉 已为你生成 ${uiState.candidates.length} 套不重样的人设方案，挑一套最顺眼的即可！`;
      } catch (err) {
        statusLine.className = 'error';
        statusLine.textContent = err.message || '生成失败，请稍后重试';
      } finally {
        uiState.busy = false;
        renderAll();
      }
    }

    async function handleImmediateApply() {
      const cand = uiState.candidates[uiState.selectedCandIdx];
      if (!cand || !accountId || uiState.busy) return;
      uiState.busy = true;
      statusLine.className = 'publishing-hint';
      statusLine.textContent = '正在保存你的人设…';
      renderAll();
      try {
        const payload = {
          ...buildApplyPayloadFromCurrent(cand),
          publishing_account_id: Number(accountId),
          update_account_name: uiState.pickedNick || '',
        };
        const saved = await api(`${baseEndpoint}/apply`, 'POST', payload);
        catalogCache = null;
        statusLine.className = 'publishing-hint';
        statusLine.textContent = '✅ 新人设已保存生效！';
        if (typeof onAppliedImmediate === 'function') {
          onAppliedImmediate(saved);
        }
      } catch (err) {
        statusLine.className = 'error';
        statusLine.textContent = err.message || '保存人设失败';
      } finally {
        uiState.busy = false;
        renderAll();
      }
    }

    function renderQuestionnaireBody() {
      const wrap = el('div', undefined, 'po-step-grid');

      // Step 1: Gender & Life Stage
      const s1 = el('div', undefined, 'po-step-card');
      s1.append(
        el('div', '1. 你想用谁的口吻来写？', 'po-step-title'),
        el('div', '选一个最贴近你现在生活状态的角色（带 🔒 的选项仅限本人或家里真有这段经历时选）', 'po-step-sub')
      );
      const gRow = el('div', undefined, 'po-chip-row');
      gRow.style.marginBottom = '8px';
      for (const [gid, glabel] of [['female', '👩 女生口吻'], ['male', '👨 男生口吻']]) {
        const b = el('button', glabel, `po-chip${uiState.gender === gid ? ' is-active' : ''}`);
        b.type = 'button';
        b.addEventListener('click', () => { uiState.gender = gid; renderAll(); });
        gRow.append(b);
      }
      s1.append(gRow);

      const stRow = el('div', undefined, 'po-chip-row');
      for (const st of cat.life_stages || []) {
        const prefix = st.requires_real_experience ? '🔒 ' : '';
        const b = el('button', `${prefix}${st.label}`, `po-chip${uiState.lifeStageId === st.id ? ' is-active' : ''}`);
        b.type = 'button';
        b.addEventListener('click', () => {
          uiState.lifeStageId = st.id;
          if (st.requires_real_experience) {
            uiState.quadrantId = 'Q3_贴近疾病体检就医与照护';
            uiState.motherTrackId = '3E_real_lived_care_recovery';
          }
          renderAll();
        });
        stRow.append(b);
      }
      s1.append(stRow);
      wrap.append(s1);

      // Step 2: Topic Category & Sub-topic
      const s2 = el('div', undefined, 'po-step-card');
      s2.append(
        el('div', '2. 你平时最想聊哪类内容？', 'po-step-title'),
        el('div', '先点上方大方向，再点下面一个具体话题', 'po-step-sub')
      );
      const qTreeStep2 = (cat.question_tree || []).find(q => q.id === 'q2_quadrant_mother');
      const qGrid = el('div', undefined, 'po-quad-grid');
      for (const grp of qTreeStep2?.groups || []) {
        const qCard = el('button', undefined, `po-quad-card${uiState.quadrantId === grp.id ? ' is-active' : ''}`);
        qCard.type = 'button';
        qCard.append(
          el('span', grp.badge, 'po-quad-badge'),
          el('div', grp.label, 'po-quad-title'),
          el('div', grp.desc, 'po-quad-desc')
        );
        qCard.addEventListener('click', () => {
          uiState.quadrantId = grp.id;
          const firstMt = (grp.mother_track_ids || [])[0];
          if (firstMt) {
            uiState.motherTrackId = firstMt;
            const mtObj = (cat.mother_tracks || []).find(m => m.id === firstMt);
            if (mtObj?.recommended_careers?.length) {
              uiState.careerLensId = mtObj.recommended_careers[0];
            }
          }
          renderAll();
        });
        qGrid.append(qCard);
      }
      s2.append(qGrid);

      const subMothers = (cat.mother_tracks || []).filter(m => m.quadrant === uiState.quadrantId);
      const mtRow = el('div', undefined, 'po-chip-row');
      for (const m of subMothers) {
        const lockIcon = m.requires_real_experience ? '🔒 ' : '';
        const b = el('button', `${lockIcon}${m.short_label}`, `po-chip${uiState.motherTrackId === m.id ? ' is-active' : ''}`);
        b.type = 'button';
        b.addEventListener('click', () => {
          uiState.motherTrackId = m.id;
          if (m.recommended_careers?.length && !m.recommended_careers.includes(uiState.careerLensId)) {
            uiState.careerLensId = m.recommended_careers[0];
          }
          renderAll();
        });
        mtRow.append(b);
      }
      s2.append(mtRow);
      const activeMother = (cat.mother_tracks || []).find(m => m.id === uiState.motherTrackId);
      if (activeMother?.evidence_summary) {
        const ev = el('div', activeMother.evidence_summary, 'po-step-sub');
        ev.style.marginTop = '7px';
        ev.style.marginBottom = '0';
        ev.style.color = '#0f6259';
        s2.append(ev);
      }
      wrap.append(s2);

      // Step 3: Experience & City
      const s3 = el('div', undefined, 'po-step-card');
      s3.append(
        el('div', '3. 你做过什么工作或有什么特长？平时在哪个城市？', 'po-step-title'),
        el('div', '选一个最像你的经历，加上所在城市，大家写出来就不会重样', 'po-step-sub')
      );
      const recCareerSet = new Set(activeMother?.recommended_careers || []);
      const allCareers = cat.career_lenses || [];
      const visibleCareers = uiState.showAllCareers
        ? allCareers
        : allCareers.filter(c => recCareerSet.has(c.id) || c.id === uiState.careerLensId);
      const crRow = el('div', undefined, 'po-chip-row');
      for (const c of visibleCareers) {
        const cls = [
          'po-chip',
          uiState.careerLensId === c.id ? 'is-active' : '',
          recCareerSet.has(c.id) ? 'is-recommended' : '',
        ].filter(Boolean).join(' ');
        const b = el('button', `${c.requires_real_experience ? '🔒 ' : ''}${c.label}`, cls);
        b.type = 'button';
        b.addEventListener('click', () => { uiState.careerLensId = c.id; renderAll(); });
        crRow.append(b);
      }
      const toggleMoreBtn = el(
        'button',
        uiState.showAllCareers ? '收起更多选项' : `＋ 看看其他全部 ${allCareers.length} 种经历`,
        'po-chip'
      );
      toggleMoreBtn.type = 'button';
      toggleMoreBtn.addEventListener('click', () => { uiState.showAllCareers = !uiState.showAllCareers; renderAll(); });
      crRow.append(toggleMoreBtn);
      s3.append(crRow);

      const cityWrap = el('div', undefined, 'po-inline-inputs');
      const cityChips = el('div', undefined, 'po-chip-row');
      const recCities = [...new Set([...(cat.recommended_cities || []), '全国通用'])];
      for (const ct of recCities) {
        const cb = el('button', `📍 ${ct}`, `po-chip${uiState.cityAnchor === ct ? ' is-active' : ''}`);
        cb.type = 'button';
        cb.addEventListener('click', () => { uiState.cityAnchor = ct; renderAll(); });
        cityChips.append(cb);
      }
      const customCityInput = el('input');
      customCityInput.type = 'text';
      customCityInput.maxLength = 16;
      customCityInput.placeholder = '也可填其他城市，如 宁波';
      customCityInput.value = uiState.cityAnchor;
      customCityInput.addEventListener('input', () => { uiState.cityAnchor = customCityInput.value.trim(); });

      const nickSeedInput = el('input');
      nickSeedInput.type = 'text';
      nickSeedInput.maxLength = 10;
      nickSeedInput.placeholder = '如 林姐 / 大鹏';
      nickSeedInput.value = uiState.nicknameSeed;
      nickSeedInput.addEventListener('input', () => { uiState.nicknameSeed = nickSeedInput.value.trim(); });

      const cityLabel = el('label', '所在城市：');
      cityLabel.append(customCityInput);
      const nickLabel = el('label', '大家怎么称呼你（选填）：');
      nickLabel.append(nickSeedInput);
      cityWrap.append(cityChips, cityLabel, nickLabel);
      s3.append(cityWrap);
      wrap.append(s3);

      // Step 4: Speaking Style
      const s4 = el('div', undefined, 'po-step-card');
      s4.append(
        el('div', '4. 平时朋友问你事，你习惯怎么说话？', 'po-step-title'),
        el('div', '选你平时最顺嘴的说话方式，以后 AI 写稿就按这个口气来写', 'po-step-sub')
      );
      const vRow = el('div', undefined, 'po-chip-row');
      for (const v of cat.voice_skeletons || []) {
        const b = el('button', v.label, `po-chip${uiState.voiceSkeletonId === v.id ? ' is-active' : ''}`);
        b.type = 'button';
        b.addEventListener('click', () => { uiState.voiceSkeletonId = v.id; renderAll(); });
        vRow.append(b);
      }
      s4.append(vRow);

      if (currentRequiresRealExp()) {
        const lockBox = el('label', undefined, 'po-real-exp-lock');
        const chk = el('input');
        chk.type = 'checkbox';
        chk.checked = uiState.confirmedRealExp;
        chk.addEventListener('change', () => { uiState.confirmedRealExp = chk.checked; });
        lockBox.append(chk, el('span', '🔒 我确认：本人或家里人真有上面选的生娃/陪护/调理经历（没有真实经历请勿虚构看病住院故事）'));
        s4.append(lockBox);
      }

      const actBar = el('div', undefined, 'po-action-bar');
      const genBtn = el(
        'button',
        uiState.busy ? '✨ 正在生成你的人设…' : '✨ 生成我的人设（给 3 套挑选）',
        'po-primary-btn'
      );
      genBtn.type = 'button';
      genBtn.disabled = uiState.busy;
      genBtn.addEventListener('click', () => { void runAssemble(); });
      actBar.append(
        el('span', '💡 会同时帮你写好推荐账号名、小红书主页简介和写稿口吻，并自动和同事错开配色与写法', 'publishing-hint'),
        genBtn
      );
      s4.append(actBar);
      wrap.append(s4);
      return wrap;
    }

    function renderCardFissionBody() {
      const wrap = el('div');
      const fBar = el('div', undefined, 'po-filter-bar');
      for (const [gf, gl] of [['all', '全部'], ['female', '👩 女生'], ['male', '👨 男生']]) {
        const b = el('button', gl, `po-chip${uiState.cardFilterGender === gf ? ' is-active' : ''}`);
        b.type = 'button';
        b.addEventListener('click', () => { uiState.cardFilterGender = gf; renderAll(); });
        fBar.append(b);
      }
      for (const [qf, ql] of [
        ['all', '全部话题'],
        ['Q2_医保个税养老算账', '医保·退税·养老'],
        ['Q1_家庭保障与理赔买方参谋', '家人买保险·理赔'],
        ['Q3_贴近疾病体检就医与照护', '体检·陪看病·照顾家人'],
        ['Q4_大健康宽口8:2软桥接', '吃喝配料·家常做饭'],
      ]) {
        const b = el('button', ql, `po-chip${uiState.cardFilterQuadrant === qf ? ' is-active' : ''}`);
        b.type = 'button';
        b.addEventListener('click', () => { uiState.cardFilterQuadrant = qf; renderAll(); });
        fBar.append(b);
      }
      wrap.append(fBar);

      const cards = (cat.sample_cards || []).filter(c => {
        if (c._status === 'archived') return false;
        if (uiState.cardFilterGender !== 'all' && c.gender !== uiState.cardFilterGender) return false;
        if (uiState.cardFilterQuadrant !== 'all' && c.quadrant !== uiState.cardFilterQuadrant) return false;
        return true;
      });

      const wall = el('div', undefined, 'po-cards-wall');
      for (const sc of cards) {
        const cardBtn = el('button', undefined, `po-sample-card${uiState.selectedCardId === sc.id ? ' is-selected' : ''}`);
        cardBtn.type = 'button';
        const head = el('div', undefined, 'po-sc-head');
        const gIcon = sc.gender === 'male' ? '👨' : '👩';
        const lockIcon = sc.requires_real_experience ? '🔒' : '';
        head.append(el('span', `${gIcon}${lockIcon} ${sc.style_tag}`, 'po-sc-name'));
        const cnt = Number(sc.org_usage_count || 0);
        head.append(
          el('span', cnt === 0 ? '本机构还没人选' : `本机构 ${cnt} 人参考`, `po-sc-usage${cnt === 0 ? ' is-zero' : ''}`)
        );
        const refs = (sc.benchmark_refs || []).slice(0, 2).join('、');
        cardBtn.append(
          head,
          el('div', sc.positioning, 'po-sc-pos'),
          el('div', refs ? `参考风格博主：${refs}` : '', 'po-sc-bench')
        );
        cardBtn.addEventListener('click', () => {
          uiState.selectedCardId = sc.id;
          uiState.gender = sc.gender || 'female';
          uiState.motherTrackId = sc.mother_track_id || uiState.motherTrackId;
          uiState.lifeStageId = sc.default_life_stage_id || uiState.lifeStageId;
          uiState.careerLensId = sc.default_career_lens_id || uiState.careerLensId;
          uiState.voiceSkeletonId = sc.default_voice_skeleton_id || uiState.voiceSkeletonId;
          renderAll();
        });
        wall.append(cardBtn);
      }
      wrap.append(wall);

      const picked = (cat.sample_cards || []).find(c => c.id === uiState.selectedCardId);
      if (picked) {
        const fis = el('div', undefined, 'po-fission-panel');
        fis.append(
          el('div', `👍 已选参考模板「${picked.style_tag}」→ 填上你的城市和个人经历，改成你自己的专属版`, 'po-step-title')
        );
        const rowInputs = el('div', undefined, 'po-inline-inputs');

        const cityInput = el('input');
        cityInput.type = 'text';
        cityInput.maxLength = 16;
        cityInput.value = uiState.cityAnchor;
        cityInput.placeholder = '如 深圳 / 西安';
        cityInput.addEventListener('input', () => { uiState.cityAnchor = cityInput.value.trim(); });
        const lbCity = el('label', '📍 所在城市：');
        lbCity.append(cityInput);

        const nickIn = el('input');
        nickIn.type = 'text';
        nickIn.maxLength = 10;
        nickIn.value = uiState.nicknameSeed;
        nickIn.placeholder = '如 林姐 / 大鹏';
        nickIn.addEventListener('input', () => { uiState.nicknameSeed = nickIn.value.trim(); });
        const lbNick = el('label', '🪪 称呼（选填）：');
        lbNick.append(nickIn);

        const careerSel = el('select');
        for (const cr of cat.career_lenses || []) {
          const opt = el('option', cr.label);
          opt.value = cr.id;
          opt.selected = cr.id === uiState.careerLensId;
          careerSel.append(opt);
        }
        careerSel.addEventListener('change', () => { uiState.careerLensId = careerSel.value; renderAll(); });
        const lbCareer = el('label', '💼 你的真实经历：');
        lbCareer.append(careerSel);

        rowInputs.append(lbCity, lbNick, lbCareer);
        fis.append(rowInputs);

        if (currentRequiresRealExp()) {
          const lockBox = el('label', undefined, 'po-real-exp-lock');
          const chk = el('input');
          chk.type = 'checkbox';
          chk.checked = uiState.confirmedRealExp;
          chk.addEventListener('change', () => { uiState.confirmedRealExp = chk.checked; });
          lockBox.append(chk, el('span', '🔒 我确认：本人或家里人真有这段生娃/陪护/调理经历（无真实经历请勿虚构看病住院故事）'));
          fis.append(lockBox);
        }

        const act = el('div', undefined, 'po-action-bar');
        const fisBtn = el('button', uiState.busy ? '✨ 正在生成你的专属版…' : '✨ 按我的情况生成专属人设', 'po-primary-btn');
        fisBtn.type = 'button';
        fisBtn.disabled = uiState.busy;
        fisBtn.addEventListener('click', () => { void runAssemble(); });
        act.append(el('span', '会自动结合你的城市和经历改写简介与配图颜色，不会跟同事重样', 'publishing-hint'), fisBtn);
        fis.append(act);
        wrap.append(fis);
      }
      return wrap;
    }

    function renderCandidatesResult() {
      if (!uiState.candidates.length) return null;
      const box = el('div', undefined, 'po-results-wrap');

      const tabRow = el('div', undefined, 'po-cand-tabs');
      uiState.candidates.forEach((c, idx) => {
        const tb = el(
          'button',
          `${c.recommend_badge || `方案 ${idx + 1}`} · ${c.career_badge}`,
          `po-cand-tab${uiState.selectedCandIdx === idx ? ' is-active' : ''}`
        );
        tb.type = 'button';
        tb.addEventListener('click', () => {
          selectCandidate(idx);
          renderAll();
        });
        tabRow.append(tb);
      });
      box.append(tabRow);

      const cand = uiState.candidates[uiState.selectedCandIdx];
      if (!cand) return box;

      const badges = el('div', undefined, 'po-meta-badges');
      badges.append(
        el('span', '✅ 已和同事账号错开，不重样', 'po-badge is-safe'),
        el('span', `🎨 配套图片风格：${cand.palette_name} · ${cand.cover_layout_label}`, 'po-badge is-skin')
      );
      if (Array.isArray(cand.benchmark_refs) && cand.benchmark_refs.length) {
        badges.append(el('span', `📌 参考风格博主：${cand.benchmark_refs.slice(0, 2).join('、')}`, 'po-badge'));
      }
      box.append(badges);

      // Nicknames
      if (Array.isArray(cand.nickname_suggestions) && cand.nickname_suggestions.length) {
        const nBlock = el('div', undefined, 'po-field-block');
        nBlock.append(el('div', '🪪 推荐账号名字（点一下可直接填入账号名称）：', 'po-field-head'));
        const nRow = el('div', undefined, 'po-chip-row');
        for (const nk of cand.nickname_suggestions) {
          const nb = el('button', `＋ ${nk}`, `po-chip${uiState.pickedNick === nk ? ' is-active' : ''}`);
          nb.type = 'button';
          nb.addEventListener('click', () => {
            uiState.pickedNick = nk;
            if (modeContext === 'embedded_form') syncEmbeddedSelection(cand, true);
            renderAll();
          });
          nRow.append(nb);
        }
        nBlock.append(nRow);
        box.append(nBlock);
      }

      // 4-line XHS Bio
      const bioBlock = el('div', undefined, 'po-field-block');
      const bioHead = el('div', undefined, 'po-field-head');
      bioHead.append(el('span', '📱 小红书 / 视频号主页简介（点右边一键复制，直接贴到 App 个人主页，也可改字）：'));
      const copyBioBtn = el('button', '📋 复制主页简介', 'as-btn sm');
      copyBioBtn.type = 'button';
      copyBioBtn.addEventListener('click', () => { void copyTextSafe(uiState.editedBio, copyBioBtn); });
      bioHead.append(copyBioBtn);
      const bioTa = el('textarea', undefined, 'po-textarea');
      bioTa.rows = 4;
      bioTa.value = uiState.editedBio;
      bioTa.addEventListener('input', () => {
        uiState.editedBio = bioTa.value;
        if (modeContext === 'embedded_form') syncEmbeddedSelection(cand, false);
      });
      bioBlock.append(bioHead, bioTa);
      box.append(bioBlock);

      // Positioning
      const posBlock = el('div', undefined, 'po-field-block');
      posBlock.append(el('div', '🎯 你的账号人设说明（以后 AI 写稿就按这个感觉写，想调整细节可直接在框里改）：', 'po-field-head'));
      const posTa = el('textarea', undefined, 'po-textarea');
      posTa.rows = 2;
      posTa.value = uiState.editedPos;
      posTa.addEventListener('input', () => {
        uiState.editedPos = posTa.value;
        if (modeContext === 'embedded_form') syncEmbeddedSelection(cand, false);
      });
      posBlock.append(posTa);
      box.append(posBlock);

      // Hotspot Demos
      if (Array.isArray(cand.hotspot_demos) && cand.hotspot_demos.length) {
        const dBlock = el('div', undefined, 'po-field-block');
        dBlock.append(el('div', '👀 以后遇到热门话题，你的账号写出来大概长这样：', 'po-field-head'));
        const dGrid = el('div', undefined, 'po-demo-row');
        for (const dm of cand.hotspot_demos) {
          const dItem = el('div', undefined, 'po-demo-item');
          dItem.append(
            el('div', `热门话题：${dm.hotspot}`, 'po-demo-tag'),
            el('div', `《${dm.demo_title}》`, 'po-demo-title'),
            el('div', dm.angle_note, 'po-demo-note')
          );
          dGrid.append(dItem);
        }
        dBlock.append(dGrid);
        box.append(dBlock);
      }

      const confirmBar = el('div', undefined, 'po-action-bar');
      if (modeContext === 'standalone_modal' && accountId) {
        const applyBtn = el('button', uiState.busy ? '正在保存…' : '✅ 就用这套人设（立即生效）', 'po-primary-btn');
        applyBtn.type = 'button';
        applyBtn.disabled = uiState.busy;
        applyBtn.addEventListener('click', () => { void handleImmediateApply(); });
        confirmBar.append(
          el('span', '💡 换人设不会改动你以前写好的稿子，之后新写的稿子按新人设来写', 'publishing-hint'),
          applyBtn
        );
      } else {
        const useBtn = el('button', '✅ 已填入下方表单（再点页面最底下「保存账号」就完成了）', 'po-primary-btn');
        useBtn.type = 'button';
        useBtn.addEventListener('click', () => { syncEmbeddedSelection(cand, true); });
        if (accountId) {
          const directBtn = el('button', '⚡ 直接保存并更新人设', 'as-btn primary');
          directBtn.type = 'button';
          directBtn.addEventListener('click', () => { void handleImmediateApply(); });
          confirmBar.append(useBtn, directBtn);
        } else {
          confirmBar.append(el('span', '💡 上面填好发布平台和账号名后，点页面最底下「保存账号」就完成了', 'publishing-hint'), useBtn);
        }
      }
      box.append(confirmBar);
      return box;
    }

    function renderSuperAdminDrawer() {
      if (!state.user?.is_super_admin) return null;
      const box = el('div', undefined, 'po-admin-drawer');
      const head = el('div', undefined, 'po-field-head');
      head.append(el('span', '🛠️ 管理员 · 导入新的参考人设包（上传 JSON 文件即可上线生效，无需重启服务）'));
      box.append(head);

      const fileIn = el('input');
      fileIn.type = 'file';
      fileIn.accept = '.json,application/json';
      const importStatus = el('span', '', 'publishing-hint');

      fileIn.addEventListener('change', async () => {
        const f = fileIn.files?.[0];
        if (!f) return;
        importStatus.className = 'publishing-hint';
        importStatus.textContent = '正在检查并导入…';
        try {
          const txt = await f.text();
          const parsed = JSON.parse(txt);
          const payload = Array.isArray(parsed)
            ? { source_tag: f.name.replace(/\.json$/i, ''), sample_cards: parsed }
            : parsed;
          const res = await api(`${baseEndpoint}/admin/import-pack`, 'POST', payload);
          catalogCache = null;
          cat = await fetchCatalog(accountId, true);
          importStatus.textContent = `✅ 成功导入 ${res.imported_count} 条人设模板！当前共 ${cat.evidence_stats.active_sample_cards_count} 款可选`;
          renderAll();
        } catch (err) {
          importStatus.className = 'error';
          importStatus.textContent = err.message || '导入失败，请检查文件内容格式';
        }
      });
      box.append(fileIn, importStatus);
      return box;
    }

    function renderAll() {
      root.replaceChildren();
      if (!cat) {
        root.append(statusLine);
        return;
      }

      const topBar = el('div', undefined, 'po-top-bar');
      const brand = el('div', undefined, 'po-brand-group');
      brand.append(
        el('span', '✨ 定制我的账号人设', 'po-title-badge'),
        el('span', '点选几步就能生成，自动和同事错开不重样', 'po-stat-pill')
      );

      const rightControls = el('div', undefined, 'po-brand-group');
      const tabs = el('div', undefined, 'po-mode-tabs');
      for (const [tid, tlabel] of [
        ['questionnaire', '📝 答 4 题定人设'],
        ['card_fission', `🗂️ 挑现成参考模板（${cat.evidence_stats.active_sample_cards_count}款）`],
      ]) {
        const tb = el('button', tlabel, 'po-mode-tab');
        tb.type = 'button';
        tb.setAttribute('aria-selected', String(uiState.tab === tid));
        tb.addEventListener('click', () => { uiState.tab = tid; renderAll(); });
        tabs.append(tb);
      }
      rightControls.append(tabs);

      if (state.user?.is_super_admin) {
        const admBtn = el('button', '📥 导入新人设包', 'as-btn sm');
        admBtn.type = 'button';
        admBtn.addEventListener('click', () => { uiState.showAdminImport = !uiState.showAdminImport; renderAll(); });
        rightControls.append(admBtn);
      }

      topBar.append(brand, rightControls);
      root.append(topBar);

      if (uiState.showAdminImport) {
        const drawer = renderSuperAdminDrawer();
        if (drawer) root.append(drawer);
      }

      if (uiState.tab === 'questionnaire') {
        root.append(renderQuestionnaireBody());
      } else {
        root.append(renderCardFissionBody());
      }

      if (statusLine.textContent) {
        root.append(statusLine);
      }

      const resEl = renderCandidatesResult();
      if (resEl) root.append(resEl);
    }

    (async () => {
      try {
        cat = await fetchCatalog(accountId, Boolean(accountId));
        uiState.cityAnchor = (cat.recommended_cities && cat.recommended_cities[0]) || '全国通用';
        if (cat.current_gene) {
          const g = cat.current_gene;
          uiState.gender = g.gender || uiState.gender;
          uiState.lifeStageId = g.life_stage_id || uiState.lifeStageId;
          uiState.motherTrackId = g.mother_track_id || uiState.motherTrackId;
          uiState.careerLensId = g.career_lens_id || uiState.careerLensId;
          uiState.voiceSkeletonId = g.voice_skeleton_id || uiState.voiceSkeletonId;
          uiState.cityAnchor = g.city_anchor || uiState.cityAnchor;
          const mtObj = (cat.mother_tracks || []).find(m => m.id === uiState.motherTrackId);
          if (mtObj) uiState.quadrantId = mtObj.quadrant;
          statusLine.textContent = `当前账号人设方向：${mtObj?.short_label || '已定制'}（城市：${g.city_anchor || '通用'}），随时可以重新挑选更换。`;
        } else {
          statusLine.textContent = '';
        }
        renderAll();
      } catch (err) {
        statusLine.className = 'error';
        statusLine.textContent = err.message || '加载人设选项失败';
      }
    })();
  }

  function openModalForAccount(account, onSuccess) {
    if (!account?.id) return;
    if (!modalEl) {
      modalEl = el('dialog', undefined, 'po-modal-dialog');
      document.body.append(modalEl);
    }
    modalEl.replaceChildren();
    const head = el('div', undefined, 'po-modal-head');
    head.append(el('strong', `✨ 给「${account.name}」定制 / 更换账号人设`));
    const closeBtn = el('button', '关闭 ×', 'po-modal-close');
    closeBtn.type = 'button';
    closeBtn.addEventListener('click', () => modalEl.close());
    head.append(closeBtn);

    const body = el('div');
    body.style.padding = '12px 16px 18px';
    modalEl.append(head, body);
    modalEl.showModal();

    mountWorkshop(body, {
      accountId: account.id,
      initialName: account.name || '',
      modeContext: 'standalone_modal',
      onAppliedImmediate: (saved) => {
        setTimeout(() => {
          if (modalEl?.open) modalEl.close();
          if (typeof onSuccess === 'function') onSuccess(saved);
        }, 450);
      },
    });
  }

  function reset() {
    catalogCache = null;
    pendingAccountBindPayload = null;
    if (modalEl?.open) modalEl.close();
  }

  return {
    mountWorkshop,
    openModalForAccount,
    commitPendingToAccount,
    clearPendingBind,
    reset,
  };
})();
