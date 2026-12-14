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
    content: '连续答疑内页',
    summary: '可收藏行动清单',
  };

  let sessionSeq = 0;
  let opened = false;
  let initialized = false;
  let pollTimer = null;
  const activeControllers = new Set();

  let boot = null;
  let scopeMode = 'mine'; // 'mine' | 'org' (for editor/admin review)
  let selectedAccountId = null;
  let customPositioningText = '';

  let createMode = 'question'; // 'hotspot' | 'question' | 'imitate'
  let hotspots = [];
  let hotspotsLoaded = false;
  let selectedHotspot = null;
  let draftInputText = '';
  let draftTargetTopic = '';
  let selectedVisualStyle = 'warm_desk';

  let angleCandidates = []; // Step 1 output: 3 angles with 选题三问
  let anglesLoading = false;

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

  function activeAccount() {
    const list = boot?.my_accounts || [];
    if (!list.length) return null;
    if (selectedAccountId) {
      const found = list.find(a => a.id === Number(selectedAccountId));
      if (found) return found;
    }
    return list[0];
  }

  function effectivePositioningText() {
    const acc = activeAccount();
    if (acc) return (acc.positioning || '').trim();
    return customPositioningText.trim();
  }

  function updateCachedPost(updatedPost) {
    if (!boot || !updatedPost) return;
    const list = boot.posts || [];
    const idx = list.findIndex(p => p.id === updatedPost.id);
    if (idx >= 0) list[idx] = updatedPost;
    else list.unshift(updatedPost);
    boot.posts = list;
  }

  function updateCachedPostCard(targetPostId, updatedCard) {
    if (!boot?.posts || !updatedCard) return;
    const postItem = boot.posts.find(p => p.id === targetPostId);
    if (!postItem || !Array.isArray(postItem.cards)) return;
    const idx = postItem.cards.findIndex(c => c.page_no === updatedCard.page_no);
    if (idx >= 0) postItem.cards[idx] = updatedCard;
    postItem.ready_image_count = postItem.cards.filter(c => c.image_status === 'success').length;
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
    const withTask = currentPost.cards.filter(c => c.image_status === 'processing' && c.active_task_id);
    const awaitingStageC = currentPost.cards.filter(c => c.image_status === 'processing' && !c.active_task_id);
    if (!withTask.length && !awaitingStageC.length) return;

    const seq = sessionSeq;
    const targetPostId = currentPost.id;

    pollTimer = setTimeout(async () => {
      if (!opened || seq !== sessionSeq || !currentPost || currentPost.id !== targetPostId) return;

      // Sync Stage C task_id if user saved text while Stage B submission was still in flight ([M-2])
      if (awaitingStageC.length > 0) {
        try {
          const freshPost = await studioApi(`/posts/${targetPostId}`);
          updateCachedPost(freshPost);
          if (currentPost && currentPost.id === targetPostId) {
            for (const fc of freshPost.cards || []) {
              const localIdx = currentPost.cards.findIndex(c => c.page_no === fc.page_no);
              if (
                localIdx >= 0 &&
                !currentPost.cards[localIdx].active_task_id &&
                (fc.active_task_id || fc.image_status !== 'processing')
              ) {
                currentPost.cards[localIdx] = fc;
                currentPost.ready_image_count = currentPost.cards.filter(c => c.image_status === 'success').length;
                refreshSingleCardVisualDom(fc);
              }
            }
          }
        } catch (err) {
          if (err?.name === 'AbortError') return;
        }
      }

      for (const card of withTask) {
        if (!opened || seq !== sessionSeq || !currentPost || currentPost.id !== targetPostId) return;
        try {
          const res = await studioApi(`/tasks/${encodeURIComponent(card.active_task_id)}`);
          if (res.quota && boot) {
            boot.quota = res.quota;
            updateQuotaBadges();
          }
          if (res.card) {
            updateCachedPostCard(targetPostId, res.card);
            if (currentPost && currentPost.id === targetPostId) {
              const idx = currentPost.cards.findIndex(item => item.page_no === card.page_no);
              if (idx >= 0) {
                currentPost.cards[idx] = res.card;
                currentPost.ready_image_count = currentPost.cards.filter(c => c.image_status === 'success').length;
                refreshSingleCardVisualDom(res.card);
              }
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

  /* -------------------- Header Meta -------------------- */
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
        angleCandidates = [];
        void loadBootstrap(true);
      });
      meta.append(toggleBtn);
    }
  }

  /* -------------------- Top Bar: Registered Account & One-Sentence Persona -------------------- */
  function buildAccountBar() {
    const bar = el('section', undefined, 'as-account-bar');
    const acc = activeAccount();
    const accounts = boot?.my_accounts || [];

    if (acc) {
      const topRow = el('div', undefined, 'as-account-row');
      const leftGroup = el('div', undefined, 'as-header-meta');
      leftGroup.append(el('strong', '当前创作账号：'));

      const accSel = el('select', undefined, 'as-select');
      accSel.style.width = 'auto';
      accSel.setAttribute('aria-label', '选择已登记的发布账号');
      for (const item of accounts) {
        const pName = PLATFORM_NAMES[item.platform] || item.platform;
        accSel.append(new Option(`${pName} · ${item.name}`, String(item.id), false, item.id === acc.id));
      }
      accSel.addEventListener('change', () => {
        selectedAccountId = Number(accSel.value);
        angleCandidates = [];
        hotspotsLoaded = false;
        void loadHotspots();
        renderWorkspace();
      });
      leftGroup.append(accSel);

      const manageLink = el('a', '＋ 登记新账号 / 管理', 'as-btn sm');
      manageLink.href = '#publishing-accounts';
      topRow.append(leftGroup, manageLink);
      bar.append(topRow);

      const posBlock = el('div', undefined, 'as-field-block');
      const posLbl = el('label', '一句话人设定位（在「我的账号」登记时填写，AI 定切口与写稿均按此人设把关，可随手微调）', 'as-label');
      const posRow = el('div', undefined, 'as-pos-editor');
      const posInp = el('input', undefined, 'as-input');
      posInp.type = 'text';
      posInp.maxLength = 400;
      posInp.value = acc.positioning || '';
      posInp.placeholder = '用一句话概括你是谁、常给谁分享什么日常经验…';

      const savePosBtn = el('button', '保存定位修改', 'as-btn sm primary');
      savePosBtn.type = 'button';
      savePosBtn.disabled = true;

      posInp.addEventListener('input', () => {
        savePosBtn.disabled = posInp.value.trim() === (acc.positioning || '').trim() || posInp.value.trim().length < 2;
      });

      savePosBtn.addEventListener('click', async () => {
        const nextPos = posInp.value.trim();
        if (nextPos.length < 2) return;
        savePosBtn.disabled = true;
        savePosBtn.textContent = '保存中…';
        try {
          const res = await studioApi(`/accounts/${acc.id}/positioning`, 'PATCH', {
            positioning: nextPos,
            revision: acc.revision,
          });
          const updatedAcc = res.account;
          Object.assign(acc, updatedAcc);
          const idx = boot.my_accounts.findIndex(a => a.id === updatedAcc.id);
          if (idx >= 0) boot.my_accounts[idx] = acc;
          savePosBtn.disabled = posInp.value.trim() === (acc.positioning || '').trim() || posInp.value.trim().length < 2;
          savePosBtn.textContent = '已保存 ✓';
          if (res.compliance_notices?.length) {
            setStatus(res.compliance_notices.join(' '), 'error');
          } else {
            setStatus('账号一句话人设定位已同步更新！', 'ok');
          }
          hotspotsLoaded = false;
          void loadHotspots();
          setTimeout(() => { savePosBtn.textContent = '保存定位修改'; }, 1500);
        } catch (err) {
          if (err?.name !== 'AbortError') setStatus(err.message, 'error');
          savePosBtn.disabled = false;
          savePosBtn.textContent = '保存定位修改';
        }
      });

      posRow.append(posInp, savePosBtn);
      posBlock.append(posLbl, posRow);
      bar.append(posBlock);
      return bar;
    }

    // Zero active publishing accounts -> seamless 1-sentence inline input + link to #publishing-accounts
    const topRow = el('div', undefined, 'as-account-row');
    const hintTitle = el('div');
    hintTitle.append(
      el('strong', '一句话概括你的人设 / 常聊方向'),
      el(
        'p',
        boot?.inactive_account_count > 0
          ? `提示：你在「我的账号」中有 ${boot.inactive_account_count} 个已停用账号，点右侧去重新启用即可直接使用；也可先在下方填一句话人设直接开写。`
          : '正式登记账号时填写一句话概括即可长期复用；现在还没登记账号？直接在下方填一句话也能马上写稿。',
        'as-header-sub'
      )
    );
    const goRegLink = el('a', '去「我的账号」正式登记 →', 'as-btn sm primary');
    goRegLink.href = '#publishing-accounts';
    topRow.append(hintTitle, goRegLink);
    bar.append(topRow);

    const posInp = el('input', undefined, 'as-input');
    posInp.type = 'text';
    posInp.maxLength = 400;
    posInp.placeholder = '例如：二胎宝妈，常记录一家四口不折腾的家常食养和带娃看病少跑腿经验';
    posInp.value = customPositioningText;
    posInp.addEventListener('input', () => { customPositioningText = posInp.value; });
    bar.append(posInp);

    const examples = boot?.presets?.positioning_examples || [];
    if (examples.length) {
      const exWrap = el('div', undefined, 'as-chips');
      for (const ex of examples) {
        const chip = el('button', `示范：${ex}`, 'as-chip');
        chip.type = 'button';
        chip.addEventListener('click', () => {
          customPositioningText = ex;
          posInp.value = ex;
        });
        exWrap.append(chip);
      }
      bar.append(exWrap);
    }

    return bar;
  }

  /* -------------------- Hotspots Loader -------------------- */
  async function loadHotspots() {
    try {
      const acc = activeAccount();
      const params = new URLSearchParams();
      if (acc?.id) params.set('account_id', String(acc.id));
      const pos = effectivePositioningText();
      if (pos) params.set('positioning', pos.slice(0, 200));
      const qs = params.toString() ? `?${params.toString()}` : '';
      const res = await studioApi(`/hotspots${qs}`);
      hotspots = res.items || [];
      hotspotsLoaded = true;
      if (opened && scopeMode === 'mine' && createMode === 'hotspot') {
        renderWorkspace();
      }
    } catch {
      hotspotsLoaded = true;
    }
  }

  /* -------------------- Step 1: Topic & Angle Generation (Option A) -------------------- */
  async function requestTopicAngles() {
    if (draftInputText.trim().length < 2) {
      setStatus(createMode === 'imitate' ? '请先粘贴参考好帖文案' : '请先输入或点选一个要写的主题', 'error');
      $('as-topic-main-input')?.focus();
      return;
    }
    const acc = activeAccount();
    const posText = effectivePositioningText();
    if (!acc && posText.length < 2) {
      setStatus('请先在顶部用一句话概括你的人设或常聊方向（也可点示范填入）', 'error');
      return;
    }

    anglesLoading = true;
    renderWorkspace();
    setStatus('正在按「选题三问」与你的账号定位构思 3 个差异化切入角度（约 6~12 秒）…');

    try {
      const res = await studioApi('/angles', 'POST', {
        publishing_account_id: acc ? acc.id : null,
        custom_positioning: acc ? posText : customPositioningText.trim(),
        source_kind: createMode,
        source_input: draftInputText.trim(),
        target_topic: createMode === 'imitate' ? draftTargetTopic.trim() : '',
        topic_id: createMode === 'hotspot' && selectedHotspot?.topic_id ? selectedHotspot.topic_id : null,
      });
      angleCandidates = (res.angles || []).map(a => ({ ...a }));
      setStatus('已生成 3 个切入角度！挑一个最顺眼的（标题可顺手微调），点击即可生成全稿并自动渲染 2K 封面实图。', 'ok');
      anglesLoading = false;
      renderWorkspace();
      $('as-angles-panel')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } catch (err) {
      anglesLoading = false;
      renderWorkspace();
      if (err?.name !== 'AbortError') setStatus(err.message, 'error');
    }
  }

  async function createPostFromAngle(angleItem, editedTitle, triggerBtn) {
    const acc = activeAccount();
    const posText = effectivePositioningText();
    const finalTitle = (editedTitle || angleItem.draft_title || '').trim();
    if (finalTitle.length < 2) {
      setStatus('请保留至少 2 个字的拟定发布标题', 'error');
      return;
    }

    const panelBtns = Array.from(document.querySelectorAll('#as-angles-panel button'));
    for (const b of panelBtns) b.disabled = true;
    if (triggerBtn) {
      triggerBtn.textContent = '正在撰写全稿并准备 2K 封面（约 12~18 秒）…';
    }
    setStatus(`已锁定角度《${finalTitle}》，正在生成连续答疑内页、去 AI 腔正文与作者首评…`);

    try {
      const anglePayload = {
        id: angleItem.id || 'angle_1',
        hook_type: angleItem.hook_type || '',
        draft_title: finalTitle,
        cover_headline: angleItem.cover_headline || '',
        cover_subtext: angleItem.cover_subtext || '',
        cover_scene: angleItem.cover_scene || '',
        who_stops: angleItem.who_stops || '',
        inner_value: angleItem.inner_value || '',
        who_replies: angleItem.who_replies || '',
      };

      const created = await studioApi('/posts', 'POST', {
        publishing_account_id: acc ? acc.id : null,
        custom_positioning: acc ? posText : customPositioningText.trim(),
        source_kind: createMode,
        source_input: draftInputText.trim(),
        target_topic: createMode === 'imitate' ? draftTargetTopic.trim() : '',
        topic_id: createMode === 'hotspot' && selectedHotspot?.topic_id ? selectedHotspot.topic_id : null,
        selected_angle: anglePayload,
        selected_title: finalTitle,
        visual_style: selectedVisualStyle,
      });

      currentPost = created;
      selectedVisualStyle = created.visual_style || selectedVisualStyle;
      updateCachedPost(created);
      renderWorkspace();
      $('as-active-post-card')?.scrollIntoView({ behavior: 'smooth', block: 'start' });

      // Enforce [H-2]: Only auto-submit real 2K cover image when generated by live LLM and daily quota > 0
      const isTemplateFallback = String(created.generator || '').startsWith('template');
      const hasQuota = (boot?.quota?.remaining ?? 0) > 0;
      if (!isTemplateFallback && hasQuota) {
        setStatus('全套文案已就绪！正在为你自动渲染第 1 张 2K 封面实图，封面与标题满意后再点一键生成其余内页…', 'ok');
        void submitSingleCardImage(created.id, 1, false);
      } else if (!hasQuota) {
        setStatus('全套文案已生成！今日 2K 配图额度已用满，你可先复制或微调文案，明日 0 点自动恢复配图额度。', '');
      } else {
        setStatus('已生成基础图文框架稿，请确认封面大字后点击第 1 页「🎨 生成 2K 封面图」。', 'ok');
      }
    } catch (err) {
      if (err?.name !== 'AbortError') setStatus(err.message, 'error');
      for (const b of panelBtns) b.disabled = false;
      if (triggerBtn) {
        triggerBtn.textContent = '✅ 选这个角度：出全稿 + 2K 封面 →';
      }
    }
  }

  function buildAnglesSection() {
    if (!angleCandidates.length) return null;
    const sec = el('section', undefined, 'as-angles-section');
    sec.id = 'as-angles-panel';

    const head = el('div', undefined, 'as-card-head');
    const hLeft = el('div');
    hLeft.append(
      el('h2', '第一步确认：挑 1 个切入角度（均已过「选题三问」与封面遮字检查）'),
      el('p', '拟定标题与封面大字互补不泄底；你可直接在框内顺手改标题，点选后立刻生成全稿并自动画第 1 张 2K 封面实图。')
    );
    const regenBtn = el('button', anglesLoading ? '重新构思中…' : '🔄 换一批切入角度', 'as-btn sm');
    regenBtn.type = 'button';
    regenBtn.disabled = anglesLoading;
    regenBtn.addEventListener('click', () => { void requestTopicAngles(); });
    head.append(hLeft, regenBtn);
    sec.append(head);

    const grid = el('div', undefined, 'as-angles-grid');
    angleCandidates.forEach((ang, idx) => {
      const card = el('article', undefined, 'as-angle-card');
      const top = el('div', undefined, 'as-form-grid');
      top.style.gap = '10px';

      const badgeRow = el('div', undefined, 'as-header-meta');
      badgeRow.append(
        el('span', `方案 ${idx + 1}`, 'as-badge neutral'),
        el('span', ang.hook_type || '差异化切口', 'as-badge orange')
      );
      top.append(badgeRow);

      const titleField = el('div', undefined, 'as-field-block');
      const titleLbl = el('label', '拟定发布标题（可顺手微调，≤20字）', 'as-label');
      const titleInp = el('input', undefined, 'as-input');
      titleInp.type = 'text';
      titleInp.maxLength = 40;
      titleInp.value = ang.draft_title || '';
      titleInp.addEventListener('input', () => { ang.draft_title = titleInp.value; });
      titleField.append(titleLbl, titleInp);
      top.append(titleField);

      const coverBox = el('div', undefined, 'as-angle-cover-box');
      coverBox.append(
        el('div', `封面大字：${ang.cover_headline || ''}`, 'as-angle-cover-head'),
        el('div', `封面副句：${ang.cover_subtext || ''}`, 'as-angle-cover-sub'),
        el('div', `📷 封面画面：${ang.cover_scene || ''}`, 'as-angle-cover-scene')
      );
      top.append(coverBox);

      const qList = el('ul', undefined, 'as-angle-qlist');
      const qItems = [
        ['① 谁会停：', ang.who_stops],
        ['② 内页兑现：', ang.inner_value],
        ['③ 评论接话：', ang.who_replies],
      ];
      for (const [prefix, val] of qItems) {
        if (!val) continue;
        const li = el('li');
        li.append(el('strong', prefix), document.createTextNode(val));
        qList.append(li);
      }
      top.append(qList);

      const pickBtn = el('button', '✅ 选这个角度：出全稿 + 2K 封面 →', 'as-btn primary');
      pickBtn.type = 'button';
      pickBtn.style.width = '100%';
      pickBtn.addEventListener('click', () => {
        void createPostFromAngle(ang, titleInp.value, pickBtn);
      });

      card.append(top, pickBtn);
      grid.append(card);
    });

    sec.append(grid);
    return sec;
  }

  /* -------------------- 2K Card Rendering & Fencing ([H-1]) -------------------- */
  function renderCardFrameAndActions(card, refs) {
    const { frameEl, statusBadgeEl, actionsEl } = refs;
    frameEl.replaceChildren();
    actionsEl.replaceChildren();

    const activePostId = currentPost?.id;
    const isOwner = Boolean(currentPost && currentPost.owner_id === state.user?.id && scopeMode === 'mine');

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
      if (isOwner && activePostId) {
        const regenBtn = el('button', '🔄 按新文字重绘', 'as-btn sm');
        regenBtn.type = 'button';
        regenBtn.addEventListener('click', () => { void submitSingleCardImage(activePostId, card.page_no, true); });
        actionsEl.append(regenBtn);
      }
    } else if (card.image_status === 'processing') {
      statusBadgeEl.textContent = '2K 渲染中…';
      statusBadgeEl.className = 'as-badge orange';
      const ph = el('div', undefined, 'as-visual-placeholder');
      ph.append(
        el('div', undefined, 'as-spinner'),
        el('div', '正在渲染 1776×2368 2K 真实摄影图…', 'as-mock-headline'),
        el('div', '约需 15~25 秒，完成后自动点亮，期间可随时看改下方正文', 'as-mock-subtext')
      );
      frameEl.append(ph);
    } else {
      statusBadgeEl.textContent = card.image_status === 'failed' ? '需重绘' : '待生图';
      statusBadgeEl.className = card.image_status === 'failed' ? 'as-badge orange' : 'as-badge neutral';
      const ph = el('div', undefined, 'as-visual-placeholder');
      ph.append(
        el('div', card.headline || `第 ${card.page_no} 页`, 'as-mock-headline'),
        el('div', card.subtext || '', 'as-mock-subtext'),
        el('div', `实拍画面：${card.scene_desc || '对应主题具体实物自然光近景'}`, 'as-mock-scene')
      );
      if (card.fail_reason) {
        const errTip = el('div', card.fail_reason, 'as-mock-subtext');
        errTip.style.color = '#be123c';
        ph.append(errTip);
      }
      if (isOwner && activePostId) {
        const genBtn = el(
          'button',
          card.page_no === 1 ? '🎨 生成 2K 封面图' : `🎨 生成第 ${card.page_no} 页配图`,
          card.page_no === 1 ? 'as-btn accent' : 'as-btn primary sm'
        );
        genBtn.type = 'button';
        genBtn.addEventListener('click', () => { void submitSingleCardImage(activePostId, card.page_no, true); });
        ph.append(genBtn);
      }
      frameEl.append(ph);
    }
  }

  async function submitSingleCardImage(postId, pageNo, forceRegen = true) {
    const targetPostId = Number(postId);
    if (!targetPostId) return;

    const isCurrent = Boolean(currentPost && currentPost.id === targetPostId);
    const targetPostObj = isCurrent ? currentPost : (boot?.posts || []).find(p => p.id === targetPostId);
    if (!targetPostObj || !Array.isArray(targetPostObj.cards)) return;

    const card = targetPostObj.cards.find(c => c.page_no === pageNo);
    if (!card) return;
    const refs = isCurrent ? cardDomMap.get(pageNo) : null;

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
    if (isCurrent && refs) renderCardFrameAndActions(card, refs);

    try {
      const res = await studioApi(`/posts/${targetPostId}/cards/${pageNo}/image`, 'POST', payload);
      if (res.quota && boot) {
        boot.quota = res.quota;
        updateQuotaBadges();
      }
      if (res.card) {
        updateCachedPostCard(targetPostId, res.card);
        if (currentPost && currentPost.id === targetPostId) {
          const idx = currentPost.cards.findIndex(c => c.page_no === pageNo);
          if (idx >= 0) currentPost.cards[idx] = res.card;
          const liveRefs = cardDomMap.get(pageNo);
          if (liveRefs) renderCardFrameAndActions(res.card, liveRefs);
          schedulePolling();
        }
      }
    } catch (err) {
      if (err?.name === 'AbortError') return;
      card.image_status = 'failed';
      card.fail_reason = err.message;
      updateCachedPostCard(targetPostId, card);
      if (currentPost && currentPost.id === targetPostId) {
        const liveRefs = cardDomMap.get(pageNo);
        if (liveRefs) renderCardFrameAndActions(card, liveRefs);
        setStatus(err.message, 'error');
      }
    }
  }

  async function submitRemainingInnerImages(postId) {
    const targetPostId = Number(postId);
    if (!currentPost || currentPost.id !== targetPostId || !Array.isArray(currentPost.cards)) return;
    const targets = currentPost.cards
      .filter(c => c.image_status !== 'success' && c.image_status !== 'processing')
      .map(c => c.page_no);
    if (!targets.length) {
      setStatus('全部页面都已生成或在渲染队列中啦！', 'ok');
      return;
    }
    setStatus(`已开始提交其余 ${targets.length} 张 2K 配图任务，完成后将逐张点亮…`);
    for (const pageNo of targets) {
      if (!currentPost || currentPost.id !== targetPostId) return;
      await submitSingleCardImage(targetPostId, pageNo, false);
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

  /* -------------------- Main Single-Screen Workspace -------------------- */
  function buildTopicComposerCard() {
    const presets = boot?.presets || {};
    const composer = el('section', undefined, 'as-card');
    const head = el('div', undefined, 'as-card-head');
    const hLeft = el('div');
    hLeft.append(
      el('h2', '选话题 → 两步生成爆款图文与 2K 真实摄影配图'),
      el('p', '第一步先出 3 个「选题三问」切入角度供你拍板；第二步自动锁定封面与标题出全稿，封面满意再一键出齐内页。')
    );
    head.append(hLeft);
    composer.append(head);

    const modeBar = el('div', undefined, 'as-mode-bar');
    modeBar.setAttribute('role', 'tablist');
    const modes = [
      ['question', '💬 写我的想法 / 客户常问'],
      ['hotspot', '🔥 选今日匹配热点'],
      ['imitate', '📋 贴参考好帖借结构'],
    ];
    for (const [mKey, mLabel] of modes) {
      const b = el('button', mLabel, 'as-mode-btn');
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', String(createMode === mKey));
      b.addEventListener('click', () => {
        createMode = mKey;
        angleCandidates = [];
        if (mKey === 'hotspot' && !hotspotsLoaded) void loadHotspots();
        renderWorkspace();
      });
      modeBar.append(b);
    }
    composer.append(modeBar);

    if (createMode === 'hotspot') {
      const hsGrid = el('div', undefined, 'as-hotspot-grid');
      if (!hotspotsLoaded) {
        hsGrid.append(el('p', '正在按你的账号定位匹配今日热点…', 'as-header-sub'));
      } else {
        for (const hs of hotspots) {
          const item = el('button', undefined, 'as-hotspot-item');
          item.type = 'button';
          if (selectedHotspot && selectedHotspot.title === hs.title) item.classList.add('selected');
          item.append(
            el('span', hs.track_label || '今日热点', 'as-hotspot-tag'),
            el('span', hs.suggested_angle || hs.title, 'as-hotspot-title'),
            el('span', `原话题：${hs.title}｜${hs.anchor}`, 'as-hotspot-anchor')
          );
          item.addEventListener('click', () => {
            selectedHotspot = hs;
            draftInputText = hs.title;
            angleCandidates = [];
            renderWorkspace();
          });
          hsGrid.append(item);
        }
      }
      composer.append(hsGrid);
    } else if (createMode === 'question') {
      const capBlock = el('div', undefined, 'as-field-block');
      capBlock.style.marginBottom = '10px';
      capBlock.append(el('div', '💡 没灵感？点一下高频生活与办事话题直接填入：', 'as-label'));
      const capChips = el('div', undefined, 'as-chips');
      for (const q of presets.question_capsules || []) {
        const c = el('button', q, 'as-chip');
        c.type = 'button';
        c.addEventListener('click', () => {
          draftInputText = q;
          angleCandidates = [];
          renderWorkspace();
        });
        capChips.append(c);
      }
      capBlock.append(capChips);
      composer.append(capBlock);
    }

    const inputBlock = el('div', undefined, 'as-field-block');
    const lblMap = {
      question: '输入你想聊的一个具体问题、生活观察或常见误区：',
      hotspot: '已选热点话题（也可补充你想结合的生活场景）：',
      imitate: '① 粘贴参考好帖文案（必填，AI 只拆解钩子与分页推进节奏，绝不照抄原句）：',
    };
    inputBlock.append(el('label', lblMap[createMode], 'as-label'));
    const mainTa = el('textarea', undefined, 'as-textarea');
    mainTa.id = 'as-topic-main-input';
    mainTa.rows = createMode === 'imitate' ? 4 : 3;
    mainTa.maxLength = 3500;
    mainTa.placeholder = createMode === 'imitate'
      ? '在此粘贴参考笔记的标题与正文（不超过 3500 字）…'
      : '例如：天冷下班不想大动干戈，有哪些15分钟能端上桌的热乎家常砂锅菜？';
    mainTa.value = draftInputText;
    mainTa.addEventListener('input', () => { draftInputText = mainTa.value; });
    inputBlock.append(mainTa);
    composer.append(inputBlock);

    if (createMode === 'imitate') {
      const targetBlock = el('div', undefined, 'as-field-block');
      targetBlock.style.marginTop = '10px';
      const tLbl = el('label', '② 想借它的结构写什么具体新主题？（选填）', 'as-label');
      tLbl.append(el('small', '留空则结合你的一句话人设，自动迁移衍生 3 个新选题角度'));
      const targetInp = el('input', undefined, 'as-input');
      targetInp.type = 'text';
      targetInp.maxLength = 200;
      targetInp.placeholder = '例如：异地就医手机备案步骤 / 一周不重样快手暖身汤…';
      targetInp.value = draftTargetTopic;
      targetInp.addEventListener('input', () => { draftTargetTopic = targetInp.value; });
      targetBlock.append(tLbl, targetInp);
      composer.append(targetBlock);
    }

    const actionBar = el('div', undefined, 'as-header-meta');
    actionBar.style.marginTop = '14px';
    actionBar.style.justifyContent = 'space-between';

    const visSelectWrap = el('div', undefined, 'as-header-meta');
    visSelectWrap.append(el('span', '2K 摄影质感：', 'as-header-sub'));
    const visSelect = el('select', undefined, 'as-select');
    visSelect.style.width = 'auto';
    for (const vs of presets.visual_styles || []) {
      visSelect.append(new Option(vs.label, vs.id, false, selectedVisualStyle === vs.id));
    }
    visSelect.addEventListener('change', () => { selectedVisualStyle = visSelect.value; });
    visSelectWrap.append(visSelect);

    const step1Btn = el(
      'button',
      anglesLoading ? '正在构思 3 个切入角度…' : '✨ 第一步：生成 3 个切入角度（含选题三问）',
      'as-btn accent lg'
    );
    step1Btn.type = 'button';
    step1Btn.disabled = anglesLoading;
    step1Btn.addEventListener('click', () => { void requestTopicAngles(); });

    actionBar.append(visSelectWrap, step1Btn);
    composer.append(actionBar);
    return composer;
  }

  function buildActivePostWorkspace(post) {
    cardDomMap.clear();
    const isOwner = Boolean(post.owner_id === state.user?.id && scopeMode === 'mine');
    const wrap = el('section', undefined, 'as-card');
    wrap.id = 'as-active-post-card';

    const head = el('div', undefined, 'as-card-head');
    const hLeft = el('div');
    hLeft.append(
      el(
        'h2',
        isOwner
          ? '第二步：核对 2K 封面与标题 → 一键出齐内页、正文与作者首评'
          : `只读审阅：${post.selected_title}（作者：${post.owner_name || '机构成员'}）`
      ),
      el(
        'p',
        post.positioning_snapshot
          ? `出稿人设快照：${post.positioning_snapshot}`
          : '配图采用生产级即梦 2K（1776×2368）真实摄影直出，无边框无海报模板感。'
      )
    );

    const hRight = el('div', undefined, 'as-header-meta');
    if (isOwner) {
      const saveAllBtn = el('button', '💾 保存文字修改', 'as-btn sm');
      saveAllBtn.type = 'button';
      saveAllBtn.addEventListener('click', async () => {
        const updates = collectPostFormUpdates();
        if (!updates) return;
        const targetId = post.id;
        const prevTaskIds = new Map(
          (currentPost?.cards || []).map(c => [c.page_no, c.active_task_id || ''])
        );
        saveAllBtn.disabled = true;
        try {
          const saved = await studioApi(`/posts/${targetId}`, 'PUT', updates);
          // Preserve in-flight local active_task_id if Stage B/C raced with PUT ([M-2])
          for (const c of saved.cards || []) {
            if (c.image_status === 'processing' && !c.active_task_id && prevTaskIds.get(c.page_no)) {
              c.active_task_id = prevTaskIds.get(c.page_no);
            }
          }
          updateCachedPost(saved);
          if (currentPost && currentPost.id === targetId) {
            currentPost = saved;
            setStatus('文案与图上大字修改已保存！如改了图内文字，点对应卡片「🔄 按新文字重绘」即可更新配图。', 'ok');
            renderWorkspace();
            schedulePolling();
          }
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

    // Show locked angle & 3-question summary if available
    if (post.selected_angle && post.selected_angle.who_stops) {
      const angInfo = el('div', undefined, 'as-publish-reminder');
      angInfo.append(
        el('strong', `🎯 本篇锁定切口（${post.selected_angle.hook_type || '选题三问核验'}）：`),
        document.createTextNode(
          ` ① 谁会停：${post.selected_angle.who_stops} ｜ ② 内页兑现：${post.selected_angle.inner_value || ''} ｜ ③ 评论接话：${post.selected_angle.who_replies || ''}`
        )
      );
      stack.append(angInfo);
    }

    // Dynamic Compliance / Anti-Shadowban / Methodology Notices
    if (Array.isArray(post.compliance_notices) && post.compliance_notices.length) {
      const noticeBox = el('div', undefined, 'as-notice-box');
      for (const n of post.compliance_notices) {
        noticeBox.append(el('div', `⚠️ ${n}`));
      }
      stack.append(noticeBox);
    }

    // 1. Title Picker + Char Counter + Copy
    const titleBlock = el('div', undefined, 'as-field-block');
    const titleLbl = el('div', '① 发布标题（大白话不泄底，与封面大字互补，≤20字最佳）', 'as-label');
    const titleLenHint = el('small', `当前 ${(post.selected_title || '').length}/20 字`);
    titleLbl.append(titleLenHint);
    titleBlock.append(titleLbl);

    if (Array.isArray(post.title_options) && post.title_options.length) {
      const tChips = el('div', undefined, 'as-chips');
      for (const opt of post.title_options) {
        const chip = el('button', opt, 'as-chip');
        chip.type = 'button';
        chip.disabled = !isOwner;
        chip.setAttribute('aria-pressed', String(post.selected_title === opt));
        chip.addEventListener('click', () => {
          post.selected_title = opt;
          const inp = $('as-selected-title-input');
          if (inp) inp.value = opt;
          titleLenHint.textContent = `当前 ${opt.length}/20 字`;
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
    titleInp.addEventListener('input', () => {
      titleLenHint.textContent = `当前 ${titleInp.value.trim().length}/20 字`;
    });
    const copyTitleBtn = el('button', '📋 复制标题', 'as-btn sm primary');
    copyTitleBtn.type = 'button';
    copyTitleBtn.addEventListener('click', () => { void copyText(titleInp.value.trim(), '发布标题已复制'); });
    titleInputRow.append(titleInp, copyTitleBtn);
    titleBlock.append(titleInputRow);
    stack.append(titleBlock);

    // 2. 3:4 2K Image Cards Studio
    const cardsBlock = el('div', undefined, 'as-field-block');
    cardsBlock.append(
      el(
        'div',
        `② ${post.cards?.length || 4} 页连续答疑图卡与 2K 配图（首张内页直接给结论，尾页落可收藏行动清单）`,
        'as-label'
      )
    );

    const toolbar = el('div', undefined, 'as-cards-toolbar');
    const tbLeft = el('div', undefined, 'as-header-meta');
    if (isOwner) {
      const genCoverBtn = el('button', '🎨 生成 / 重绘 2K 封面', 'as-btn accent');
      genCoverBtn.type = 'button';
      genCoverBtn.addEventListener('click', () => { void submitSingleCardImage(post.id, 1, true); });

      const genAllBtn = el('button', '🚀 封面满意，一键生成其余内页 2K 配图', 'as-btn primary');
      genAllBtn.type = 'button';
      genAllBtn.addEventListener('click', async () => {
        genAllBtn.disabled = true;
        try {
          await submitRemainingInnerImages(post.id);
        } finally {
          genAllBtn.disabled = false;
        }
      });

      const vStyleSel = el('select', undefined, 'as-select');
      vStyleSel.style.width = 'auto';
      for (const vs of boot?.presets?.visual_styles || []) {
        vStyleSel.append(new Option(`摄影质感：${vs.label}`, vs.id, false, selectedVisualStyle === vs.id));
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
      setStatus(`已触发 ${done.length} 张 2K 高清原图下载`, 'ok');
    });
    tbRight.append(dlAllBtn);
    toolbar.append(tbLeft, tbRight);
    cardsBlock.append(toolbar);

    const cardsGrid = el('div', undefined, 'as-cards-grid');
    for (const card of post.cards || []) {
      const cardNode = el('article', undefined, 'as-note-card');
      const cHead = el('div', undefined, 'as-note-card-head');
      const pageLabel = card.page_no === 2 ? 'P2 · 首张内页直接答疑' : `P${card.page_no} · ${ROLE_LABELS[card.role] || '内页'}`;
      cHead.append(el('span', pageLabel));
      const statusBadge = el('span', '', 'as-badge neutral');
      cHead.append(statusBadge);

      const frameEl = el('div', undefined, 'as-visual-frame');
      const bodyEl = el('div', undefined, 'as-note-card-body');

      const headInp = el('input', undefined, 'as-input');
      headInp.maxLength = 26;
      headInp.readOnly = !isOwner;
      headInp.value = card.headline || '';
      headInp.placeholder = '图上醒目主大字（建议 ≤12 字）';
      headInp.title = '图上主大字标题';

      const subInp = el('input', undefined, 'as-input');
      subInp.maxLength = 70;
      subInp.readOnly = !isOwner;
      subInp.value = card.subtext || '';
      subInp.placeholder = card.role === 'summary' ? '尾页清单（用｜分隔2~3条短句，总长≤36字）' : '图上副句（建议 ≤22 字）';
      subInp.title = '图上副句或尾页短清单';

      const sceneDetails = el('details');
      const sceneSum = el('summary', '查看 / 调整具体实拍画面构想');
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
      chkLabel.append(renderTextChk, el('span', '在图片留白区直接排好上述中文大字（取消则生成纯摄影无字底图）'));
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

    // 3. Copyable Caption Body + Hashtags + Standalone Author First Comment + Quick AI Refine
    const copyGrid = el('div', undefined, 'as-copy-grid');

    const capCol = el('div', undefined, 'as-field-block');
    const capLbl = el('label', '③ 发布正文与话题标签（补图外细节、不当图片复读机）', 'as-label');
    const capLenNode = el('small', `${(post.caption_body || '').length} 字（建议 250~450 字 · 上限 ≤750 字）`);
    capLbl.append(capLenNode);

    const capTa = el('textarea', undefined, 'as-textarea');
    capTa.id = 'as-caption-body-input';
    capTa.rows = 9;
    capTa.maxLength = 5000;
    capTa.readOnly = !isOwner;
    capTa.value = post.caption_body || '';
    capTa.addEventListener('input', () => {
      const len = capTa.value.trim().length;
      capLenNode.textContent = `${len} 字（建议 250~450 字 · 上限 ≤750 字）`;
      capLenNode.style.color = len > 750 ? '#be123c' : '';
    });

    const tagInp = el('input', undefined, 'as-input');
    tagInp.id = 'as-hashtags-input';
    tagInp.readOnly = !isOwner;
    tagInp.value = (post.hashtags || []).map(t => `#${t}`).join(' ');
    tagInp.placeholder = '#家常食养记录 #实用避坑清单';

    const copyFullBtn = el('button', '📋 一键复制完整正文（含 #话题标签）', 'as-btn primary');
    copyFullBtn.type = 'button';
    copyFullBtn.addEventListener('click', () => {
      const fullText = `${capTa.value.trim()}\n\n${tagInp.value.trim()}`.trim();
      void copyText(fullText, '完整发布正文与话题标签已复制！');
    });
    capCol.append(capLbl, capTa, tagInp, copyFullBtn);

    const rightCol = el('div', undefined, 'as-form-grid');
    const cmtBlock = el('div', undefined, 'as-field-block');
    const cmtLbl = el('label', '④ 独立「作者首评」（发帖后立刻贴在自己评论区第1条，专破 0 评论）', 'as-label');
    const cmtTa = el('textarea', undefined, 'as-textarea');
    cmtTa.id = 'as-first-comment-input';
    cmtTa.rows = 4;
    cmtTa.maxLength = 500;
    cmtTa.readOnly = !isOwner;
    cmtTa.value = post.first_comment || '';
    const copyCmtBtn = el('button', '📋 一键复制首评', 'as-btn accent');
    copyCmtBtn.type = 'button';
    copyCmtBtn.addEventListener('click', () => {
      void copyText(cmtTa.value.trim(), '作者首评已复制！发布笔记后立刻贴到自己评论区第 1 条即可');
    });
    cmtBlock.append(cmtLbl, cmtTa, copyCmtBtn);
    rightCol.append(cmtBlock);

    if (isOwner) {
      const refineBlock = el('div', undefined, 'as-field-block');
      refineBlock.append(el('div', '✨ 想微调口吻？点一下让 AI 改文案（已生成的 2K 配图不会丢失）：', 'as-label'));
      const refineChips = el('div', undefined, 'as-chips');
      const quickPrompts = [
        '语气更像平时和朋友唠嗑，彻底去掉书面词',
        '正文精简到350字以内，只补图里没写的实用细节',
        '换一条更容易让读者用自身经历接话的作者首评',
      ];
      for (const qp of quickPrompts) {
        const b = el('button', qp, 'as-chip');
        b.type = 'button';
        b.addEventListener('click', async () => {
          const targetId = post.id;
          for (const btn of refineChips.querySelectorAll('button')) btn.disabled = true;
          setStatus(`AI 正在按「${qp}」调整文案…`);
          try {
            const refined = await studioApi(`/posts/${targetId}/refine`, 'POST', { instruction: qp });
            updateCachedPost(refined);
            if (currentPost && currentPost.id === targetId) {
              currentPost = refined;
              setStatus('AI 改稿已完成！', 'ok');
              renderWorkspace();
              schedulePolling();
            }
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

    // Fixed AIGC & Anti-Shadowban Publish Checklist Reminder ([M-5])
    const publishTip = el('div', undefined, 'as-publish-reminder');
    publishTip.append(
      el('strong', '📌 小红书发布前 3 秒核对：'),
      document.createTextNode(
        ' ① 上传 AI 配图时请在发布页勾选「自主声明 → AI 生成/辅助生成」防限流；② 笔记发出后立刻把上方「作者首评」发到评论区第 1 条撬动互动；③ 无医疗资质账号请勿手动加具体医院、科室或处方词，防搜索未收录。'
      )
    );
    stack.append(publishTip);

    wrap.append(stack);
    return wrap;
  }

  function buildHistorySection() {
    if (!boot?.posts?.length) return null;
    const histCard = el('section', undefined, 'as-card');
    const hHead = el('div', undefined, 'as-card-head');
    const titleWrap = el('div');
    titleWrap.append(
      el('h2', scopeMode === 'org' ? `本机构成员近期图文稿件（${boot.posts.length}）` : `我的历史图文稿件（${boot.posts.length}）`)
    );
    hHead.append(titleWrap);
    histCard.append(hHead);

    const hList = el('div', undefined, 'as-history-list');
    for (const item of boot.posts) {
      const box = el('div', undefined, 'as-history-item');
      if (currentPost && item.id === currentPost.id) box.classList.add('active');
      const titleLine = el('strong', item.selected_title);
      titleLine.style.fontSize = '13.5px';
      const accLabel = item.account_name
        ? `${PLATFORM_NAMES[item.account_platform] || ''}${item.account_platform ? '·' : ''}${item.account_name}`
        : (item.persona_name || '');
      const subMeta = [
        scopeMode === 'org' && item.owner_name ? `作者：${item.owner_name}` : '',
        accLabel ? `账号：${accLabel}` : '',
        `2K配图 ${item.ready_image_count || 0}/${item.card_count || 4} 张`,
      ].filter(Boolean).join(' · ');
      box.append(titleLine, el('span', subMeta, 'as-header-sub'));
      box.addEventListener('click', async () => {
        try {
          const fresh = await studioApi(`/posts/${item.id}`);
          updateCachedPost(fresh);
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
    return histCard;
  }

  function renderWorkspace() {
    const r = root();
    if (!r) return;
    renderHeaderMeta();
    r.replaceChildren();
    if (!boot) return;

    const stack = el('div', undefined, 'as-form-grid');

    // Enforce [M-3]: Hide personal account positioning editor & creation composer when editor/admin is in org review mode
    if (scopeMode === 'mine') {
      stack.append(buildAccountBar());
      stack.append(buildTopicComposerCard());
      const anglesNode = buildAnglesSection();
      if (anglesNode) stack.append(anglesNode);
    }

    if (!currentPost && boot.posts?.length) {
      currentPost = boot.posts[0];
      selectedVisualStyle = currentPost.visual_style || selectedVisualStyle;
    }

    if (currentPost) {
      stack.append(buildActivePostWorkspace(currentPost));
    } else if (scopeMode === 'org') {
      const emptyCard = el('section', undefined, 'as-card');
      emptyCard.append(el('p', '本机构成员暂未创建图文稿件。', 'as-header-sub'));
      stack.append(emptyCard);
    }

    const histNode = buildHistorySection();
    if (histNode) stack.append(histNode);

    r.append(stack);
    schedulePolling();
  }

  async function loadBootstrap(preserveSelection = false) {
    const seq = sessionSeq;
    setStatus('正在加载你的账号定位与图文创作台…');
    try {
      const data = await studioApi(`/bootstrap?scope=${scopeMode}`);
      if (seq !== sessionSeq) return;
      boot = data;
      initialized = true;

      if (boot.my_accounts?.length > 0) {
        const stillValid = preserveSelection && selectedAccountId && boot.my_accounts.some(a => a.id === Number(selectedAccountId));
        if (!stillValid) {
          selectedAccountId = boot.my_accounts[0].id;
        }
      } else {
        selectedAccountId = null;
        if (!customPositioningText && boot.last_custom_positioning) {
          customPositioningText = boot.last_custom_positioning;
        }
      }

      if (currentPost) {
        const refreshed = (boot.posts || []).find(p => p.id === currentPost.id);
        if (refreshed) currentPost = refreshed;
      }

      setStatus('');
      renderWorkspace();
      if (scopeMode === 'mine' && !hotspotsLoaded) {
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
      // Re-fetch bootstrap on return from #publishing-accounts so newly registered account & 1-sentence positioning sync immediately ([M-4])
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
    selectedAccountId = null;
    customPositioningText = '';
    createMode = 'question';
    hotspots = [];
    hotspotsLoaded = false;
    selectedHotspot = null;
    draftInputText = '';
    draftTargetTopic = '';
    selectedVisualStyle = 'warm_desk';
    angleCandidates = [];
    anglesLoading = false;
    currentPost = null;
    cardDomMap.clear();
    if (root()) root().replaceChildren();
    if ($('as-header-meta')) $('as-header-meta').replaceChildren();
    setStatus('');
    if (panel()) panel().hidden = true;
  }

  return { syncView, reset };
})();
