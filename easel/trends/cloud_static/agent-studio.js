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
    cover: '高点击封面',
    content: '分块答疑卡',
    summary: '一页收藏清单',
  };
  const LAYOUT_LABELS = {
    split_vs: '左右对照封面',
    alert_closeup: '红条痛点封面',
    editorial_diagram: '杂志机理图解卡',
    food_macro: '家常熟食封面',
    info_blocks: '分块干货卡',
    matrix_compare: '红黄绿对照矩阵表',
    checklist_card: '一页勾选核对单',
    recipe_dual: '双菜谱步骤卡',
  };
  const BRIDGE_MODES = [
    { id: 'stealth_9_1', label: '9:1 纯干货轻点拨' },
    { id: 'soft_8_2', label: '8:2 买方内行软桥接（推荐）' },
    { id: 'direct_5_5', label: '5:5 保障核保直切' },
  ];

  let sessionSeq = 0;
  let opened = false;
  let initialized = false;
  let pollTimer = null;
  let dailyPollTimer = null;
  const activeControllers = new Set();

  let boot = null;
  let scopeMode = 'mine'; // 'mine' | 'org'
  let studioWorkMode = 'free_create'; // 'daily_ready' | 'free_create'
  let studioModeInitialized = false;
  let dailyWakeupSubmitting = false;
  let selectedAccountId = null;
  let lastAccountSig = '';

  let createMode = 'hotspot'; // 'hotspot' | 'question'
  let ideasItems = [];
  let ideasTrackLabel = '';
  let ideasLoadedForSig = '';
  let ideasInFlightSig = '';
  let ideasLoading = false;
  let ideasReqSeq = 0;

  let hotspots = [];
  let hotspotsTrackLabel = '';
  let hotspotsLoadedForSig = '';
  let hotspotsInFlightSig = '';
  let hotspotsLoading = false;
  let hotspotsReqSeq = 0;
  let selectedHotspot = null;

  let draftInputText = '';
  let packageDownloading = false;

  let angleCandidates = [];
  let currentResearchBrief = null;
  let currentResearchToken = '';
  let anglesLoading = false;
  let selectedBridgeMode = 'soft_8_2';
  let refineLoading = false;
  let customRefineText = '';

  let currentPost = null;
  const cardDomMap = new Map();
  let feedPreviewRefs = null; // { thumbEl, titleEl } for live mobile dual-column feed preview ([M-1])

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

  function openLightbox(imgUrl, captionText, saveHintText = '') {
    closeLightbox();
    const overlay = el('div', undefined, 'as-lightbox');
    overlay.id = 'as-lightbox-modal';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-label', '高清配图预览');
    if (saveHintText) {
      overlay.append(el('div', saveHintText, 'as-save-sheet-tip'));
    }
    const img = el('img');
    img.src = imgUrl;
    img.alt = captionText || '高清配图';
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

  async function saveCardImageSmart(card, pageIdx, totalCnt) {
    if (!card?.preview_url) return;
    const roleTag = card.page_no === 1 ? '封面' : (card.role === 'summary' && card.page_no === totalCnt ? '尾页清单' : `内页${card.page_no - 1}`);
    const fname = `0${card.page_no}-${roleTag}.jpg`;
    const ua = navigator.userAgent || '';
    const isWeChat = /MicroMessenger/i.test(ua);
    const isMobile = /iPhone|iPad|iPod|Android|Mobile/i.test(ua);

    if (isWeChat) {
      openLightbox(card.preview_url, fname, '👆 请长按下方高清原图 → 选择「保存到手机 / 存储图像」即可存入相册');
      return;
    }

    if (isMobile && typeof navigator.canShare === 'function' && typeof navigator.share === 'function') {
      try {
        // Fetch cached inline image URL without cache:'no-store' so WebKit gesture activation stays alive (<30ms)
        const resp = await fetch(card.preview_url);
        if (resp.ok) {
          const blob = await resp.blob();
          const file = new File([blob], fname, { type: blob.type || 'image/jpeg' });
          if (navigator.canShare({ files: [file] })) {
            await navigator.share({ files: [file], title: fname });
            setStatus(`第 ${pageIdx} 张配图已唤起系统存图面板！`, 'ok');
            return;
          }
        }
      } catch (err) {
        if (err?.name === 'AbortError') return;
      }
      openLightbox(card.preview_url, fname, '👆 请长按下方高清原图 → 选择「存储图像 / 保存图片」存入系统相册');
      return;
    }

    if (isMobile) {
      openLightbox(card.preview_url, fname, '👆 请长按下方高清原图 → 选择「存储图像 / 保存图片」存入系统相册');
      return;
    }

    triggerDownload(card.download_url || card.preview_url, fname);
    setStatus(`已开始下载「${fname}」`, 'ok');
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

  function computeAccountSig(acc) {
    if (!acc) return 'none';
    return `${acc.id}:${acc.revision || 1}:${acc.positioning || ''}`;
  }

  function jumpToPublishingAccounts({ editAccountId = null, openNew = false } = {}) {
    try {
      if (editAccountId) {
        sessionStorage.setItem('as_edit_pub_id', String(editAccountId));
      } else if (openNew) {
        sessionStorage.setItem('as_open_pub_form', '1');
      }
    } catch {}
    location.hash = '#publishing-accounts';
  }

  function ensureActiveTabRecommendationsLoaded() {
    if (scopeMode !== 'mine') return;
    const acc = activeAccount();
    if (!acc) return;
    const sig = computeAccountSig(acc);
    if (createMode === 'question' && ideasLoadedForSig !== sig && (!ideasLoading || ideasInFlightSig !== sig)) {
      void loadIdeas(false);
    } else if (createMode === 'hotspot' && hotspotsLoadedForSig !== sig && (!hotspotsLoading || hotspotsInFlightSig !== sig)) {
      void loadHotspots(false);
    }
  }

  function updateCachedPost(updatedPost) {
    if (!boot || !updatedPost) return;
    const list = boot.posts || [];
    const idx = list.findIndex(p => p.id === updatedPost.id);
    if (idx >= 0) list[idx] = updatedPost;
    else list.unshift(updatedPost);
    boot.posts = list;

    if (boot.daily_packages) {
      for (const pkg of Object.values(boot.daily_packages)) {
        if (pkg?.post && pkg.post.id === updatedPost.id) {
          pkg.post = updatedPost;
          const allReady = Array.isArray(updatedPost.cards) && updatedPost.cards.length > 0 &&
            updatedPost.cards.every(c => c.image_status === 'success');
          if (allReady && (pkg.status === 'partial' || pkg.status === 'generating')) {
            pkg.status = 'ready';
          }
        }
      }
    }
  }

  function updateCachedPostCard(targetPostId, updatedCard) {
    if (!boot?.posts || !updatedCard) return;
    const postItem = boot.posts.find(p => p.id === targetPostId);
    if (postItem && Array.isArray(postItem.cards)) {
      const idx = postItem.cards.findIndex(c => c.page_no === updatedCard.page_no);
      if (idx >= 0) postItem.cards[idx] = updatedCard;
      postItem.ready_image_count = postItem.cards.filter(c => c.image_status === 'success').length;
    }
    if (boot.daily_packages) {
      for (const pkg of Object.values(boot.daily_packages)) {
        if (pkg?.post && pkg.post.id === targetPostId && Array.isArray(pkg.post.cards)) {
          const cIdx = pkg.post.cards.findIndex(c => c.page_no === updatedCard.page_no);
          if (cIdx >= 0) pkg.post.cards[cIdx] = updatedCard;
          pkg.post.ready_image_count = pkg.post.cards.filter(c => c.image_status === 'success').length;
          if (pkg.post.ready_image_count >= pkg.post.cards.length && pkg.post.cards.length > 0) {
            pkg.status = 'ready';
          }
        }
      }
    }
  }

  function updateQuotaBadges() {
    const quotaNode = $('as-quota-badge');
    if (quotaNode && boot?.quota) {
      quotaNode.textContent = `今日配图额度剩余 ${boot.quota.remaining}/${boot.quota.limit} 张`;
    }
  }

  /* -------------------- Live Sync for Mobile Dual-Column Feed Preview ([M-1]) -------------------- */
  function syncFeedMockPreview(coverCard) {
    if (!feedPreviewRefs || !currentPost) return;
    const { thumbEl, titleEl } = feedPreviewRefs;
    const titleInput = $('as-selected-title-input');
    if (titleEl) {
      titleEl.textContent = (titleInput ? titleInput.value.trim() : currentPost.selected_title) || '未命名标题';
    }
    if (thumbEl && coverCard) {
      thumbEl.replaceChildren();
      if (coverCard.image_status === 'success' && coverCard.preview_url) {
        const img = el('img');
        img.src = coverCard.preview_url;
        img.alt = '双列封面缩略图';
        thumbEl.append(img);
      } else {
        const h = el('div', coverCard.headline || '封面主大字', 'as-mock-headline');
        h.style.fontSize = '13px';
        const s = el('div', coverCard.image_status === 'processing' ? '封面生成中…' : (coverCard.subtext || ''), 'as-mock-subtext');
        s.style.fontSize = '11px';
        s.style.marginTop = '4px';
        thumbEl.append(h, s);
      }
    }
  }

  /* -------------------- Polling Engine for In-Flight Images -------------------- */
  function clearCardPolling() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function clearPolling() {
    clearCardPolling();
    if (dailyPollTimer) {
      clearTimeout(dailyPollTimer);
      dailyPollTimer = null;
    }
  }

  function activeDailyPackage() {
    if (!boot?.daily_ready_enabled) return null;
    const acc = activeAccount();
    if (!acc) return null;
    return (boot.daily_packages && boot.daily_packages[String(acc.id)]) || {
      status: 'empty',
      stage_text: '今日成品包尚未生成，可一键立即备好全套图文',
      post: null,
    };
  }

  function scheduleDailyPackagePolling() {
    if (dailyPollTimer) {
      clearTimeout(dailyPollTimer);
      dailyPollTimer = null;
    }
    if (!opened || scopeMode !== 'mine' || !boot?.daily_ready_enabled) return;
    const acc = activeAccount();
    const pkg = activeDailyPackage();
    if (!acc || !pkg || pkg.status !== 'generating') return;

    const seq = sessionSeq;
    const targetAccId = acc.id;
    dailyPollTimer = setTimeout(async () => {
      if (!opened || seq !== sessionSeq) return;
      try {
        const res = await studioApi(`/daily-ready?account_id=${targetAccId}`);
        if (seq !== sessionSeq || !boot) return;
        if (res?.package) {
          boot.daily_packages = boot.daily_packages || {};
          boot.daily_packages[String(targetAccId)] = res.package;
          if (res.package.post) {
            updateCachedPost(res.package.post);
          }
          renderWorkspace();
          if (res.package.status === 'ready') {
            setStatus('今日全套高清图文成品已备好！可直接保存配图并复制标题正文发布。', 'ok');
          } else if (res.package.status === 'partial') {
            setStatus('今日成品文案与部分配图已备好！剩余配图可一键补齐。', 'ok');
          }
        }
      } catch (err) {
        if (err?.name === 'AbortError') return;
      }
      scheduleDailyPackagePolling();
    }, 2500);
  }

  function activePollingPost() {
    if (boot?.daily_ready_enabled && studioWorkMode === 'daily_ready') {
      const pkg = activeDailyPackage();
      if (pkg?.post && Array.isArray(pkg.post.cards)) return pkg.post;
    }
    return currentPost;
  }

  function schedulePolling() {
    clearCardPolling();
    const pollPost = activePollingPost();
    if (!opened || !pollPost || !Array.isArray(pollPost.cards)) return;
    const withTask = pollPost.cards.filter(c => c.image_status === 'processing' && c.active_task_id);
    const awaitingStageC = pollPost.cards.filter(c => c.image_status === 'processing' && !c.active_task_id);
    if (!withTask.length && !awaitingStageC.length) return;

    const seq = sessionSeq;
    const targetPostId = pollPost.id;

    pollTimer = setTimeout(async () => {
      const latestPollPost = activePollingPost();
      if (!opened || seq !== sessionSeq || !latestPollPost || latestPollPost.id !== targetPostId) return;
      let readyViewDirty = false;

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
          if (boot?.daily_ready_enabled && studioWorkMode === 'daily_ready') {
            readyViewDirty = true;
          }
        } catch (err) {
          if (err?.name === 'AbortError') return;
        }
      }

      for (const card of withTask) {
        const curPoll = activePollingPost();
        if (!opened || seq !== sessionSeq || !curPoll || curPoll.id !== targetPostId) return;
        try {
          const res = await studioApi(`/tasks/${encodeURIComponent(card.active_task_id)}`);
          if (res.quota && boot) {
            boot.quota = res.quota;
            updateQuotaBadges();
          }
          if (res.card) {
            const prevSt = card.image_status;
            updateCachedPostCard(targetPostId, res.card);
            if (currentPost && currentPost.id === targetPostId) {
              const idx = currentPost.cards.findIndex(item => item.page_no === card.page_no);
              if (idx >= 0) {
                currentPost.cards[idx] = res.card;
                currentPost.ready_image_count = currentPost.cards.filter(c => c.image_status === 'success').length;
                refreshSingleCardVisualDom(res.card);
              }
            }
            if (boot?.daily_ready_enabled && studioWorkMode === 'daily_ready' && res.card.image_status !== prevSt) {
              readyViewDirty = true;
            }
          }
        } catch (err) {
          if (err?.name === 'AbortError') return;
        }
      }
      if (readyViewDirty) {
        renderWorkspace();
      } else {
        schedulePolling();
      }
    }, 3000);
  }

  function updateDownloadButtonsState() {
    if (!currentPost || !Array.isArray(currentPost.cards)) return;
    const totalCnt = currentPost.cards.length || 4;
    const readyCnt = currentPost.cards.filter(c => c.image_status === 'success').length;
    const processingCnt = currentPost.cards.filter(c => c.image_status === 'processing').length;

    const zipBtn = $('as-download-zip-btn');
    if (zipBtn) {
      if (packageDownloading) {
        zipBtn.disabled = true;
        zipBtn.textContent = '📦 正在打包图片与文案…';
      } else if (readyCnt === 0 && processingCnt > 0) {
        zipBtn.disabled = true;
        zipBtn.textContent = '⏳ 配图生成中，完成后可下整包';
      } else if (readyCnt === 0) {
        zipBtn.disabled = true;
        zipBtn.textContent = '📦 生成配图后可一键下整包';
      } else if (readyCnt >= totalCnt) {
        zipBtn.disabled = false;
        zipBtn.textContent = '📦 一键下载完整发布包 (.zip)';
      } else {
        zipBtn.disabled = false;
        zipBtn.textContent = `📦 下载发布包 (${readyCnt}/${totalCnt}图+文案.zip)`;
      }
    }
  }

  function refreshSingleCardVisualDom(card) {
    const refs = cardDomMap.get(card.page_no);
    if (refs) {
      renderCardFrameAndActions(card, refs);
    }
    if (card.page_no === 1) {
      syncFeedMockPreview(card);
    }
    updateDownloadButtonsState();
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
        currentResearchBrief = null;
        currentResearchToken = '';
        void loadBootstrap(true);
      });
      meta.append(toggleBtn);
    }
  }

  /* -------------------- Top Bar: Read-Only Registered Account & One-Sentence Persona -------------------- */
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
        lastAccountSig = computeAccountSig(activeAccount());
        hotspots = [];
        ideasItems = [];
        angleCandidates = [];
        currentResearchBrief = null;
        currentResearchToken = '';
        selectedHotspot = null;
        draftInputText = '';
        if (studioWorkMode === 'free_create') {
          ensureActiveTabRecommendationsLoaded();
        }
        renderWorkspace();
      });
      leftGroup.append(accSel);

      const rightBtns = el('div', undefined, 'as-header-meta');
      const openPersonaWorkshopForActive = () => {
        if (typeof personaOnboarding !== 'undefined') {
          personaOnboarding.openModalForAccount(acc, (saved) => {
            acc.positioning = saved.positioning;
            if (saved.account_name) acc.name = saved.account_name;
            if (saved.revision) acc.revision = saved.revision;
            lastAccountSig = computeAccountSig(acc);
            hotspots = [];
            ideasItems = [];
            angleCandidates = [];
            if (studioWorkMode === 'free_create') {
              ensureActiveTabRecommendationsLoaded();
            }
            renderWorkspace();
          });
        } else {
          jumpToPublishingAccounts({ editAccountId: acc.id });
        }
      };

      const personaBtn = el('button', '🧬 35秒定制防撞人设', 'as-btn sm primary');
      personaBtn.type = 'button';
      personaBtn.addEventListener('click', openPersonaWorkshopForActive);

      const editAccBtn = el('button', '✏️ 账号资料', 'as-btn sm');
      editAccBtn.type = 'button';
      editAccBtn.addEventListener('click', () => jumpToPublishingAccounts({ editAccountId: acc.id }));

      const newAccBtn = el('button', '＋ 登记新账号', 'as-btn sm');
      newAccBtn.type = 'button';
      newAccBtn.addEventListener('click', () => jumpToPublishingAccounts({ openNew: true }));

      rightBtns.append(personaBtn, editAccBtn, newAccBtn);
      topRow.append(leftGroup, rightBtns);
      bar.append(topRow);

      // Read-only display of the account's one-sentence persona (no inline editing during creation!)
      const roBox = el('div', undefined, 'as-readonly-persona');
      roBox.append(
        el('strong', '🎯 账号一句话人设：'),
        document.createTextNode(acc.positioning || '（暂未填写人设定位）')
      );
      const legacyClones = boot?.presets?.legacy_clone_examples || [];
      if (acc.positioning && legacyClones.includes(acc.positioning.trim())) {
        const upgBtn = el('button', '✨ 35秒升级专属防撞人设（防撞号·更易拿自然流）→', 'as-legacy-upgrade-btn');
        upgBtn.type = 'button';
        upgBtn.addEventListener('click', openPersonaWorkshopForActive);
        roBox.append(upgBtn);
      }
      bar.append(roBox);
      return bar;
    }

    // Zero active accounts -> clean onboarding card jumping directly to #publishing-accounts
    const topRow = el('div', undefined, 'as-account-row');
    const titleWrap = el('div');
    titleWrap.append(
      el('strong', '第一步：先花 10 秒在「我的账号」登记账号（不用憋专业定位词！）'),
      el(
        'p',
        boot?.inactive_account_count > 0
          ? `提示：你在「我的账号」中有 ${boot.inactive_account_count} 个已停用账号，重新勾选“使用中”即可直接开始创作。`
          : '随便用大白话写一句你的过往工作或生活特点，AI 自动帮你提炼全网热点通吃的生活人设与小红书主页简介；实在没头绪也能一键选「通用生活明白人」直接起号。',
        'as-header-sub'
      )
    );
    const goBtn = el('button', '➕ 去「我的账号」10秒定人设 →', 'as-btn primary');
    goBtn.type = 'button';
    goBtn.addEventListener('click', () => jumpToPublishingAccounts({ openNew: true }));
    topRow.append(titleWrap, goBtn);
    bar.append(topRow);

    const refExamples = boot?.presets?.persona_reference_examples || [];
    if (refExamples.length) {
      const refBox = el('div', undefined, 'as-pos-examples-box');
      refBox.append(el('p', '💡 不同真实背景提炼出的生活化人设效果参考（不锁死题材，全网热点都能接）：', 'publishing-hint'));
      const list = el('div', undefined, 'as-chips');
      for (const ex of refExamples) {
        const tag = el('span', `${ex.tag}：${ex.text}`, 'as-chip');
        tag.style.cursor = 'default';
        list.append(tag);
      }
      refBox.append(list);
      bar.append(refBox);
    }

    return bar;
  }

  /* -------------------- Dynamic Account-Tailored Ideas & Hotspots ([B-1], [H-1]) -------------------- */
  async function loadIdeas(refresh = false) {
    const acc = activeAccount();
    if (!acc) return;
    const targetAccId = acc.id;
    const targetSig = computeAccountSig(acc);
    const reqId = ++ideasReqSeq;
    ideasInFlightSig = targetSig;
    ideasLoading = true;
    renderWorkspace();

    try {
      const qs = new URLSearchParams({ account_id: String(targetAccId) });
      if (refresh) qs.set('refresh', '1');
      const res = await studioApi(`/ideas?${qs.toString()}`);
      if (reqId !== ideasReqSeq || activeAccount()?.id !== targetAccId) return;
      ideasItems = res.items || [];
      ideasTrackLabel = res.track_label || '';
      ideasLoadedForSig = targetSig;
    } catch (err) {
      if (err?.name === 'AbortError') return;
      if (reqId === ideasReqSeq) setStatus(err.message, 'error');
    } finally {
      if (reqId === ideasReqSeq) {
        ideasLoading = false;
        if (opened && scopeMode === 'mine' && createMode === 'question') {
          renderWorkspace();
        }
      }
    }
  }

  async function loadHotspots(refresh = false) {
    const acc = activeAccount();
    if (!acc) return;
    const targetAccId = acc.id;
    const targetSig = computeAccountSig(acc);
    const reqId = ++hotspotsReqSeq;
    hotspotsInFlightSig = targetSig;
    hotspotsLoading = true;
    renderWorkspace();

    try {
      const qs = new URLSearchParams({ account_id: String(targetAccId) });
      if (refresh) qs.set('refresh', '1');
      const res = await studioApi(`/hotspots?${qs.toString()}`);
      if (reqId !== hotspotsReqSeq || activeAccount()?.id !== targetAccId) return;
      hotspots = res.items || [];
      hotspotsTrackLabel = res.track_label || '';
      hotspotsLoadedForSig = targetSig;
    } catch (err) {
      if (err?.name === 'AbortError') return;
      if (reqId === hotspotsReqSeq) setStatus(err.message, 'error');
    } finally {
      if (reqId === hotspotsReqSeq) {
        hotspotsLoading = false;
        if (opened && scopeMode === 'mine' && createMode === 'hotspot') {
          renderWorkspace();
        }
      }
    }
  }

  /* -------------------- Step 0 + Step 1: Dual-Track Research & 3 Angles -------------------- */
  async function requestTopicAngles() {
    const acc = activeAccount();
    if (!acc) {
      setStatus('请先在「我的账号」登记并启用一个发布账号', 'error');
      return;
    }
    if (draftInputText.trim().length < 2) {
      setStatus('请先点选或输入一个要写的主题', 'error');
      $('as-topic-main-input')?.focus();
      return;
    }

    anglesLoading = true;
    renderWorkspace();
    setStatus('正在实时联网查证事件原文与专业依据，并深度推演 3 个切入角度（约 12~20 秒）…');

    try {
      const res = await studioApi('/angles', 'POST', {
        publishing_account_id: acc.id,
        source_kind: createMode,
        source_input: draftInputText.trim(),
        topic_id: createMode === 'hotspot' && selectedHotspot?.topic_id ? selectedHotspot.topic_id : null,
        hotspot_summary: createMode === 'hotspot' && selectedHotspot?.news_summary ? selectedHotspot.news_summary : '',
        account_bridge: createMode === 'hotspot' && selectedHotspot?.account_bridge ? selectedHotspot.account_bridge : '',
        bridge_mode: selectedBridgeMode,
      });
      angleCandidates = (res.angles || []).map(a => ({ ...a }));
      currentResearchBrief = res.research_brief || null;
      currentResearchToken = res.research_token || '';
      setStatus('已完成原文与专业口径核查！请在下方核对事实依据并挑 1 个切入角度（标题可顺手微调）。', 'ok');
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
    if (!acc) return;
    const finalTitle = (editedTitle || angleItem.draft_title || '').trim();
    if (finalTitle.length < 2) {
      setStatus('请保留至少 2 个字的拟定发布标题', 'error');
      return;
    }

    const panelBtns = Array.from(document.querySelectorAll('#as-angles-panel button'));
    for (const b of panelBtns) b.disabled = true;
    if (triggerBtn) {
      triggerBtn.textContent = '正在专项核实切口依据、总编审校定稿并定制全套专属画面（约 18~35 秒）…';
    }
    setStatus(`已锁定《${finalTitle}》，正在专项联网查证机理/规则依据，协同定稿全套图文并由视觉总监定制专属画面…`);

    try {
      const anglePayload = {
        id: angleItem.id || 'angle_1',
        hook_type: angleItem.hook_type || '',
        draft_title: finalTitle,
        traffic_hook: angleItem.traffic_hook || '',
        bridge_hook: angleItem.bridge_hook || '',
        core_thesis: angleItem.core_thesis || angleItem.inner_value || '',
        cover_layout: angleItem.cover_layout || '',
        cover_headline: angleItem.cover_headline || '',
        cover_subtext: angleItem.cover_subtext || '',
        cover_cta: angleItem.cover_cta || '',
        cover_scene: angleItem.cover_scene || '',
        who_stops: angleItem.who_stops || '',
        inner_value: angleItem.inner_value || '',
        who_replies: angleItem.who_replies || '',
      };

      const created = await studioApi('/posts', 'POST', {
        publishing_account_id: acc.id,
        source_kind: createMode,
        source_input: draftInputText.trim(),
        topic_id: createMode === 'hotspot' && selectedHotspot?.topic_id ? selectedHotspot.topic_id : null,
        curated_topic_id: createMode === 'hotspot' && selectedHotspot?.curated_topic_id ? selectedHotspot.curated_topic_id : null,
        official_tag: createMode === 'hotspot' && selectedHotspot?.official_tag ? selectedHotspot.official_tag : '',
        research_token: currentResearchToken,
        selected_angle: anglePayload,
        selected_title: finalTitle,
        bridge_mode: selectedBridgeMode,
      });

      currentPost = created;
      updateCachedPost(created);
      renderWorkspace();
      $('as-active-post-card')?.scrollIntoView({ behavior: 'smooth', block: 'start' });

      const isTemplateFallback = String(created.generator || '').startsWith('template');
      const hasQuota = (boot?.quota?.remaining ?? 0) > 0;
      if (!isTemplateFallback && hasQuota) {
        setStatus('全套分块图文稿已就绪！正在为你自动渲染第 1 张高清封面图，封面满意后点一键生成其余内页卡即可打包下载…', 'ok');
        void submitSingleCardImage(created.id, 1, false);
      } else if (!hasQuota) {
        setStatus('全套文案已生成！今日配图额度已用满，明日 0 点自动恢复。', '');
      } else {
        setStatus('已生成图文框架稿，请确认封面文字后点击第 1 页「🎨 生成封面图」。', 'ok');
      }
    } catch (err) {
      if (err?.name !== 'AbortError') setStatus(err.message, 'error');
      for (const b of panelBtns) b.disabled = false;
      if (triggerBtn) {
        triggerBtn.textContent = '✅ 选这个角度：出全套图文稿 + 封面 →';
      }
    }
  }

  /* -------------------- Safe Research Brief Panel ([B-2]) -------------------- */
  function buildResearchBriefBox(brief) {
    if (!brief || (!brief.event_facts?.length && !brief.angle_facts?.length && !brief.domain_guardrails?.length)) return null;
    const box = el('div', undefined, 'as-research-box');

    const headRow = el('div', undefined, 'as-header-meta');
    headRow.append(
      el(
        'span',
        brief.web_searched ? '🌐 已实时联网核实原文与专业依据' : '📚 已按账号一句话人设挂载合规口径',
        'as-badge'
      )
    );
    if (brief.track_label) {
      headRow.append(el('span', `细分口径参考：${brief.track_label}`, 'as-badge neutral'));
    }
    box.append(headRow);

    const mergedFacts = [
      ...(Array.isArray(brief.event_facts) ? brief.event_facts : []),
      ...(Array.isArray(brief.angle_facts) ? brief.angle_facts : []),
    ];
    if (mergedFacts.length) {
      const ul = el('ul', undefined, 'as-research-list');
      for (const fact of mergedFacts.slice(0, 6)) {
        ul.append(el('li', fact));
      }
      box.append(ul);
    }

    if (Array.isArray(brief.sources) && brief.sources.length) {
      const pills = el('div', undefined, 'as-source-pills');
      for (const src of brief.sources) {
        const labelText = src.media ? `${src.media}：${src.title}` : src.title;
        if (src.url && /^https?:\/\//i.test(src.url)) {
          const link = el('a', `🔗 ${labelText}`, 'as-source-pill');
          link.href = src.url;
          link.target = '_blank';
          link.rel = 'noopener noreferrer nofollow';
          pills.append(link);
        } else {
          pills.append(el('span', `📄 ${labelText}`, 'as-source-pill'));
        }
      }
      box.append(pills);
    }

    if (Array.isArray(brief.domain_guardrails) && brief.domain_guardrails.length) {
      const det = el('details');
      const sumText = brief.track_label
        ? `查看本次遵循的「${brief.track_label}」专业防错标尺（${brief.domain_guardrails.length}条）`
        : `查看本次遵循的合规与专业防错口径（${brief.domain_guardrails.length}条）`;
      const sum = el('summary', sumText);
      sum.style.fontSize = '12px';
      sum.style.fontWeight = '600';
      sum.style.color = '#0f766e';
      sum.style.cursor = 'pointer';
      const gList = el('ul', undefined, 'as-research-list');
      gList.style.marginTop = '6px';
      for (const g of brief.domain_guardrails) {
        gList.append(el('li', g));
      }
      det.append(sum, gList);
      box.append(det);
    }

    return box;
  }

  function buildAnglesSection() {
    if (!angleCandidates.length) return null;
    const sec = el('section', undefined, 'as-angles-section');
    sec.id = 'as-angles-panel';

    const head = el('div', undefined, 'as-card-head');
    const hLeft = el('div');
    hLeft.append(
      el('h2', '第一步确认：核对原文事实 → 挑 1 个贴合你账号本行的切入主线'),
      el('p', '标题可顺手微调；拍板切口后，系统将专项查证深层依据、协同定稿全篇文案，并由视觉总监统一设计封面与内页专属画面。')
    );
    const regenBtn = el('button', anglesLoading ? '重新调研构思中…' : '🔄 换一批切入角度', 'as-btn sm');
    regenBtn.type = 'button';
    regenBtn.disabled = anglesLoading;
    regenBtn.addEventListener('click', () => { void requestTopicAngles(); });
    head.append(hLeft, regenBtn);
    sec.append(head);

    const researchNode = buildResearchBriefBox(currentResearchBrief);
    if (researchNode) sec.append(researchNode);

    const bridgeBar = el('div', undefined, 'as-header-meta');
    bridgeBar.style.marginBottom = '12px';
    bridgeBar.append(el('span', '业务桥接浓度：', 'as-label'));
    BRIDGE_MODES.forEach(m => {
      const mBtn = el('button', m.label, selectedBridgeMode === m.id ? 'as-btn sm primary' : 'as-btn sm');
      mBtn.type = 'button';
      mBtn.disabled = anglesLoading;
      mBtn.addEventListener('click', () => {
        if (selectedBridgeMode === m.id) return;
        selectedBridgeMode = m.id;
        void requestTopicAngles();
      });
      bridgeBar.append(mBtn);
    });
    sec.append(bridgeBar);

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

      const trafficText = String(ang.traffic_hook || '').replace(/^🔥\s*/, '').trim();
      const bridgeText = String(ang.bridge_hook || '').replace(/^🌉\s*/, '').trim();
      if (trafficText || bridgeText) {
        const dualBox = el('div', undefined, 'as-angle-cover-box');
        if (trafficText) {
          dualBox.append(
            el('div', '🔥 前 80% 拿流量二阶干货切口', 'as-angle-cover-sub'),
            el('div', trafficText, 'as-angle-cover-scene')
          );
        }
        if (bridgeText) {
          const bTitle = el('div', '🌉 后 20% 买方内行软桥接', 'as-angle-cover-sub');
          if (trafficText) bTitle.style.marginTop = '6px';
          dualBox.append(bTitle, el('div', bridgeText, 'as-angle-cover-scene'));
        }
        top.append(dualBox);
      } else {
        const thesisText = (ang.core_thesis || ang.inner_value || '').trim();
        if (thesisText) {
          const thesisBox = el('div', undefined, 'as-angle-cover-box');
          thesisBox.append(
            el('div', '🎯 核心切入主线', 'as-angle-cover-sub'),
            el('div', thesisText, 'as-angle-cover-scene')
          );
          top.append(thesisBox);
        }
      }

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

      const pickBtn = el('button', '✅ 选这个角度：出全套图文稿 + 封面 →', 'as-btn primary');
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

  /* -------------------- Content-Driven Card Rendering, Block Editing & ZIP Package -------------------- */
  function collectCardBlocksFromRefs(card, refs) {
    if (!refs?.blockInputs?.length) {
      return Array.isArray(card.blocks) ? card.blocks : [];
    }
    const out = [];
    for (const row of refs.blockInputs) {
      const t = row.titleInput.value.trim();
      const d = row.descInput.value.trim();
      const icon = row.iconHint || '极简现代几何线性符号';
      if (t || d) {
        out.push({ icon_hint: icon, title: t || d.slice(0, 8), desc: d });
      }
    }
    return out;
  }

  function renderCardFrameAndActions(card, refs) {
    const { frameEl, statusBadgeEl, actionsEl } = refs;
    frameEl.replaceChildren();
    actionsEl.replaceChildren();

    const activePostId = currentPost?.id;
    const isOwner = Boolean(currentPost && currentPost.owner_id === state.user?.id && scopeMode === 'mine');

    if (card.image_status === 'success' && card.preview_url) {
      statusBadgeEl.textContent = '配图已就绪';
      statusBadgeEl.className = 'as-badge';
      const img = el('img');
      img.src = card.preview_url;
      img.alt = `第 ${card.page_no} 页配图`;
      img.title = '点击放大查看高清原图细节';
      img.addEventListener('click', () => openLightbox(card.preview_url, card.headline));
      frameEl.append(img);

      if (card.download_url) {
        const dlBtn = el('button', '📥 下载单图', 'as-btn sm');
        dlBtn.type = 'button';
        dlBtn.addEventListener('click', () => triggerDownload(card.download_url));
        actionsEl.append(dlBtn);
      }
      if (isOwner && activePostId) {
        const regenBtn = el('button', '🔄 按新文字重绘', 'as-btn sm primary');
        regenBtn.type = 'button';
        regenBtn.addEventListener('click', () => { void submitSingleCardImage(activePostId, card.page_no, true); });
        actionsEl.append(regenBtn);
      }
    } else if (card.image_status === 'processing') {
      statusBadgeEl.textContent = '配图生成中…';
      statusBadgeEl.className = 'as-badge orange';
      const ph = el('div', undefined, 'as-visual-placeholder');
      ph.append(
        el('div', undefined, 'as-spinner'),
        el('div', '正在生成 1080×1440 高信息密度图文卡…', 'as-mock-headline'),
        el('div', '约需 12~20 秒，完成后可一键打包整套图文下载', 'as-mock-subtext')
      );
      frameEl.append(ph);
    } else {
      statusBadgeEl.textContent = card.image_status === 'failed' ? '需重绘' : '待生图';
      statusBadgeEl.className = card.image_status === 'failed' ? 'as-badge orange' : 'as-badge neutral';
      const ph = el('div', undefined, 'as-visual-placeholder');
      ph.append(el('div', card.headline || `第 ${card.page_no} 页`, 'as-mock-headline'));
      if (card.subtext) {
        ph.append(el('div', card.subtext, 'as-mock-subtext'));
      }
      if (card.role !== 'cover' && Array.isArray(card.blocks) && card.blocks.length) {
        const bWrap = el('div', undefined, 'as-mock-blocks');
        card.blocks.slice(0, 3).forEach((blk, idx) => {
          const item = el('div', undefined, 'as-mock-block-item');
          item.append(
            el('div', `${idx + 1}. ${blk.title || ''}`, 'as-mock-block-title'),
            el('div', blk.desc || '', 'as-mock-block-desc')
          );
          bWrap.append(item);
        });
        ph.append(bWrap);
      } else if (card.scene_desc) {
        ph.append(el('div', `构图：${card.scene_desc}`, 'as-mock-scene'));
      }
      if (card.bottom_bar) {
        ph.append(el('div', card.bottom_bar, 'as-mock-bottom-bar'));
      }
      if (card.fail_reason) {
        const errTip = el('div', card.fail_reason, 'as-mock-subtext');
        errTip.style.color = '#be123c';
        ph.append(errTip);
      }
      if (isOwner && activePostId) {
        const genBtn = el(
          'button',
          card.page_no === 1 ? '🎨 生成封面图' : `🎨 生成第 ${card.page_no} 页图文卡`,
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
    const editedBlocks = collectCardBlocksFromRefs(card, refs);

    const payload = {
      card_layout: card.card_layout || null,
      headline: refs?.headInput ? refs.headInput.value.trim() : card.headline,
      subtext: refs?.subInput ? refs.subInput.value.trim() : card.subtext,
      scene_desc: refs?.sceneInput ? refs.sceneInput.value.trim() : (card.scene_desc || ''),
      blocks: card.role !== 'cover' && editedBlocks.length ? editedBlocks : null,
      bottom_bar: refs?.bottomInput ? refs.bottomInput.value.trim() : (card.bottom_bar || ''),
      render_text: true,
      force_regenerate: forceRegen,
    };

    card.headline = payload.headline || card.headline;
    card.subtext = payload.subtext;
    card.scene_desc = payload.scene_desc;
    card.visual_concept = payload.scene_desc;
    if (payload.blocks) card.blocks = payload.blocks;
    card.bottom_bar = payload.bottom_bar;
    card.image_status = 'processing';
    card.fail_reason = '';
    if (isCurrent) {
      if (refs) renderCardFrameAndActions(card, refs);
      if (pageNo === 1) syncFeedMockPreview(card);
      updateDownloadButtonsState();
    }
    if (boot?.daily_ready_enabled && studioWorkMode === 'daily_ready') {
      renderWorkspace();
    }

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
          refreshSingleCardVisualDom(res.card);
        }
        if (boot?.daily_ready_enabled && studioWorkMode === 'daily_ready') {
          renderWorkspace();
        } else {
          schedulePolling();
        }
      }
    } catch (err) {
      if (err?.name === 'AbortError') return;
      card.image_status = 'failed';
      card.fail_reason = err.message;
      updateCachedPostCard(targetPostId, card);
      if (currentPost && currentPost.id === targetPostId) {
        refreshSingleCardVisualDom(card);
        setStatus(err.message, 'error');
      } else {
        setStatus(err.message, 'error');
      }
      if (boot?.daily_ready_enabled && studioWorkMode === 'daily_ready') {
        renderWorkspace();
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
      setStatus('全部页面配图都已生成或在队列中啦！', 'ok');
      return;
    }
    setStatus(`已开始生成其余 ${targets.length} 张分块干货图文卡，全部点亮后即可一键下载完整发布包…`);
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
      const editedBlocks = collectCardBlocksFromRefs(c, refs);
      return {
        page_no: c.page_no,
        role: c.role,
        card_layout: c.card_layout || null,
        headline: refs?.headInput ? refs.headInput.value.trim() || c.headline : c.headline,
        subtext: refs?.subInput ? refs.subInput.value.trim() : c.subtext,
        scene_desc: refs?.sceneInput ? refs.sceneInput.value.trim() : (c.scene_desc || ''),
        blocks: c.role !== 'cover' && editedBlocks.length ? editedBlocks : null,
        bottom_bar: refs?.bottomInput ? refs.bottomInput.value.trim() : (c.bottom_bar || ''),
        render_text: true,
      };
    });
    const rawTags = (tagsInp ? tagsInp.value : currentPost.hashtags.join(' '))
      .split(/[\s,#，、]+/)
      .map(s => s.trim())
      .filter(Boolean)
      .slice(0, 12);
    return {
      selected_title: (titleInp ? titleInp.value.trim() : currentPost.selected_title) || currentPost.selected_title,
      title_options: currentPost.title_options || [],
      visual_style: currentPost.visual_style || 'warm_desk',
      cards: updatedCards,
      caption_body: (bodyInp ? bodyInp.value.trim() : currentPost.caption_body) || currentPost.caption_body,
      hashtags: rawTags,
      first_comment: cmtInp ? cmtInp.value.trim() : currentPost.first_comment,
    };
  }

  function parseDispositionFilename(headerVal, fallbackName) {
    if (!headerVal) return fallbackName;
    const utf8Match = headerVal.match(/filename\*=UTF-8''([^;\s]+)/i);
    if (utf8Match && utf8Match[1]) {
      try {
        return decodeURIComponent(utf8Match[1]);
      } catch {}
    }
    const asciiMatch = headerVal.match(/filename="([^"]+)"/i);
    if (asciiMatch && asciiMatch[1]) return asciiMatch[1];
    return fallbackName;
  }

  async function downloadPostPackageZip(post) {
    if (!post || packageDownloading) return;
    const isOwner = Boolean(post.owner_id === state.user?.id && scopeMode === 'mine');
    const cards = currentPost && currentPost.id === post.id ? currentPost.cards : (post.cards || []);
    const totalCnt = cards.length || 4;
    const readyCnt = cards.filter(c => c.image_status === 'success').length;
    const processingCnt = cards.filter(c => c.image_status === 'processing').length;

    if (readyCnt === 0) {
      setStatus('请先生成至少 1 张配图后再打包下载', 'error');
      return;
    }
    if (processingCnt > 0) {
      const ok = window.confirm(
        `当前还有 ${processingCnt} 张配图正在生成中（已完成 ${readyCnt}/${totalCnt} 张）。\n要现在先打包已完成的图片，还是点“取消”等全部生完再下载？`
      );
      if (!ok) return;
    } else if (readyCnt < totalCnt && isOwner) {
      const ok = window.confirm(
        `当前已生成 ${readyCnt}/${totalCnt} 张配图（还有 ${totalCnt - readyCnt} 张内页待生成）。\n确定直接打包已有图片+完整文案吗？（点“取消”可先点左侧「一键生成其余内页图文卡」）`
      );
      if (!ok) return;
    }

    packageDownloading = true;
    updateDownloadButtonsState();
    setStatus('正在保存最新文案并打包全套高清配图与首评（.zip）…');

    const seq = sessionSeq;
    const ctrl = new AbortController();
    activeControllers.add(ctrl);

    try {
      // [H-4] Auto-save any unsaved text tweaks before building the .zip release package
      if (isOwner && currentPost && currentPost.id === post.id) {
        const updates = collectPostFormUpdates();
        if (updates) {
          const prevTaskIds = new Map(
            (currentPost.cards || []).map(c => [c.page_no, c.active_task_id || ''])
          );
          const saved = await studioApi(`/posts/${post.id}`, 'PUT', updates);
          for (const c of saved.cards || []) {
            if (c.image_status === 'processing' && !c.active_task_id && prevTaskIds.get(c.page_no)) {
              c.active_task_id = prevTaskIds.get(c.page_no);
            }
          }
          updateCachedPost(saved);
          if (currentPost && currentPost.id === post.id) {
            currentPost = saved;
          }
        }
      }

      const resp = await fetch(`/api/v1${BASE}/posts/${post.id}/package`, {
        method: 'GET',
        cache: 'no-store',
        signal: ctrl.signal,
      });
      if (resp.status === 401) {
        unlock(false);
        throw new Error('登录已失效，请重新登录');
      }
      if (!resp.ok) {
        const errBody = await resp.json().catch(() => null);
        throw new Error(errBody?.detail || `打包下载未成功（${resp.status}）`);
      }
      const blob = await resp.blob();
      if (seq !== sessionSeq) return;

      const fallbackZip = `${(post.selected_title || '图文笔记').slice(0, 18)}-发布包.zip`;
      const zipName = parseDispositionFilename(resp.headers.get('Content-Disposition'), fallbackZip);
      const blobUrl = URL.createObjectURL(blob);
      triggerDownload(blobUrl, zipName);
      // Delay revoke 30s so Safari / WebKit finishes streaming the blob download ([H-4])
      setTimeout(() => URL.revokeObjectURL(blobUrl), 30000);
      setStatus(`完整发布包「${zipName}」已开始下载！（内含排好序的配图 + 标题正文首评文本）`, 'ok');
    } catch (err) {
      if (err?.name !== 'AbortError') setStatus(err.message, 'error');
    } finally {
      activeControllers.delete(ctrl);
      packageDownloading = false;
      updateDownloadButtonsState();
    }
  }

  /* -------------------- Topic Composer Card (2 Crisp Tabs: Hotspots & Ideas) -------------------- */
  function buildTopicComposerCard() {
    const acc = activeAccount();
    if (!acc) return null;
    const composer = el('section', undefined, 'as-card');
    const head = el('div', undefined, 'as-card-head');
    const hLeft = el('div');
    hLeft.append(
      el('h2', '选话题 → 联网查证完整事实 → 两步出全套分块图文卡与首评'),
      el('p', '热点切法与选题推荐均按上方账号人设实时定制；配图自动采用高点击对比封面与高收藏分块干货卡。')
    );
    head.append(hLeft);
    composer.append(head);

    const modeBar = el('div', undefined, 'as-mode-bar');
    modeBar.setAttribute('role', 'tablist');
    const modes = [
      ['hotspot', '🔥 选今日匹配热点（带切法建议）'],
      ['question', '💡 写我的想法 / 客户常问'],
    ];
    for (const [mKey, mLabel] of modes) {
      const b = el('button', mLabel, 'as-mode-btn');
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', String(createMode === mKey));
      b.addEventListener('click', () => {
        createMode = mKey;
        angleCandidates = [];
        currentResearchBrief = null;
        currentResearchToken = '';
        renderWorkspace();
        ensureActiveTabRecommendationsLoaded();
      });
      modeBar.append(b);
    }
    composer.append(modeBar);

    if (createMode === 'question') {
      const ideaBlock = el('div', undefined, 'as-field-block');
      ideaBlock.style.marginBottom = '12px';
      const ideaHead = el('div', undefined, 'as-label');
      ideaHead.append(
        el(
          'span',
          `💡 已围绕「${acc.name}」一句话人设为你定制选题方向：`
        )
      );
      const refreshIdeasBtn = el('button', ideasLoading ? '正在定制推荐…' : '🔄 换一批推荐', 'as-btn sm');
      refreshIdeasBtn.type = 'button';
      refreshIdeasBtn.disabled = ideasLoading;
      refreshIdeasBtn.addEventListener('click', () => { void loadIdeas(true); });
      ideaHead.append(refreshIdeasBtn);
      ideaBlock.append(ideaHead);

      if (ideasLoading && !ideasItems.length) {
        ideaBlock.append(el('p', '正在按你的账号一句话人设生成对口选题想法…', 'as-header-sub'));
      } else {
        const ideaGrid = el('div', undefined, 'as-idea-grid');
        for (const item of ideasItems) {
          const card = el('button', undefined, 'as-idea-card');
          card.type = 'button';
          if (draftInputText.trim() === item.title) card.classList.add('selected');
          card.append(
            el('span', item.title, 'as-idea-title'),
            el('span', `🎯 ${item.why_fit || '贴合账号人设高收藏痛点'}`, 'as-idea-why')
          );
          card.addEventListener('click', () => {
            draftInputText = item.title;
            angleCandidates = [];
            currentResearchBrief = null;
            currentResearchToken = '';
            renderWorkspace();
          });
          ideaGrid.append(card);
        }
        ideaBlock.append(ideaGrid);
      }
      composer.append(ideaBlock);
    } else {
      const hsToolbar = el('div', undefined, 'as-label');
      hsToolbar.style.marginBottom = '10px';
      hsToolbar.append(
        el(
          'span',
          `🔥 已结合「${acc.name}」一句话人设与实时热榜原文筛出可切入话题：`
        )
      );
      const refreshHsBtn = el('button', hotspotsLoading ? '正在筛查热榜原文…' : '🔄 重新匹配热点', 'as-btn sm');
      refreshHsBtn.type = 'button';
      refreshHsBtn.disabled = hotspotsLoading;
      refreshHsBtn.addEventListener('click', () => { void loadHotspots(true); });
      hsToolbar.append(refreshHsBtn);
      composer.append(hsToolbar);

      const hsGrid = el('div', undefined, 'as-hotspot-grid');
      if (hotspotsLoading && !hotspots.length) {
        hsGrid.append(el('p', '正在读取实时热榜原文摘要并筛选真正契合你账号人设的话题…', 'as-header-sub'));
      } else if (!hotspots.length) {
        hsGrid.append(
          el(
            'p',
            '当前实时热榜暂无与你账号一句话人设高度契合的新闻事件（系统严格宁缺毋滥，绝不硬塞无关假热点凑数）。可点「重新匹配热点」或切换到「💡 写我的想法 / 客户常问」直接创作。',
            'as-header-sub'
          )
        );
      } else {
        for (const hs of hotspots) {
          const item = el('button', undefined, 'as-hotspot-item');
          item.type = 'button';
          if (selectedHotspot && selectedHotspot.title === hs.title) item.classList.add('selected');

          const isOfficial = hs.source_type === 'official';
          const isCurated = hs.source_type === 'curated';
          const isRealtime = hs.source_type === 'realtime';
          const badgeTxt = isOfficial
            ? `📢 ${hs.track_label || '平台官方扶持话题'}`
            : (isCurated
                ? `🎯 ${hs.track_label || '团队精选话题库'}`
                : (isRealtime ? '🔥 今日实时热榜' : `📈 ${hs.track_label || '赛道高频热议'}`));
          const badge = el(
            'span',
            badgeTxt,
            (isOfficial || isRealtime) ? 'as-hotspot-tag' : 'as-hotspot-tag track'
          );
          item.append(badge, el('span', hs.title, 'as-hotspot-title'));

          if (hs.account_bridge) {
            const bridgeBox = el('div', undefined, 'as-hotspot-bridge');
            bridgeBox.append(el('strong', '🎯 结合本号切法：'), document.createTextNode(hs.account_bridge));
            item.append(bridgeBox);
          }
          if (hs.news_summary && hs.news_summary !== hs.anchor) {
            item.append(
              el('span', `原文脉络：${hs.news_summary.slice(0, 88)}${hs.news_summary.length > 88 ? '…' : ''}`, 'as-hotspot-anchor')
            );
          }

          item.addEventListener('click', () => {
            selectedHotspot = hs;
            draftInputText = hs.title;
            angleCandidates = [];
            currentResearchBrief = null;
            currentResearchToken = '';
            renderWorkspace();
          });
          hsGrid.append(item);
        }
      }
      composer.append(hsGrid);
    }

    const inputBlock = el('div', undefined, 'as-field-block');
    const lblText = createMode === 'question'
      ? '输入或微调你想写的具体问题 / 选购对比 / 客户常见纠结：'
      : '已选话题（点下方按钮将自动联网搜完整报道与本赛道专业规则，也可在此补充你的侧重点）：';
    inputBlock.append(el('label', lblText, 'as-label'));
    const mainTa = el('textarea', undefined, 'as-textarea');
    mainTa.id = 'as-topic-main-input';
    mainTa.rows = 3;
    mainTa.maxLength = 3500;
    mainTa.placeholder = `例如围绕「${acc.positioning.slice(0, 18)}」输入或点选上方话题…`;
    mainTa.value = draftInputText;
    mainTa.addEventListener('input', () => { draftInputText = mainTa.value; });
    inputBlock.append(mainTa);
    composer.append(inputBlock);

    const actionBar = el('div', undefined, 'as-header-meta');
    actionBar.style.marginTop = '14px';
    actionBar.style.justifyContent = 'flex-end';

    const step1Btn = el(
      'button',
      anglesLoading ? '🌐 正在联网查证原文并构思角度…' : '✨ 第一步：联网查证事实 + 生成 3 个切入角度',
      'as-btn accent lg'
    );
    step1Btn.type = 'button';
    step1Btn.disabled = anglesLoading;
    step1Btn.addEventListener('click', () => { void requestTopicAngles(); });

    actionBar.append(step1Btn);
    composer.append(actionBar);
    return composer;
  }

  /* -------------------- Step 2: Active Post Workspace, Dual-Column Preview & Freeform Refine -------------------- */
  async function executePostRefine(postId, instructionText) {
    const cleanInst = (instructionText || '').trim();
    if (cleanInst.length < 2 || refineLoading) return;
    refineLoading = true;
    renderWorkspace();
    setStatus(`AI 正在按你的指令「${cleanInst.slice(0, 36)}」调整文案与分块要点（已生成的配图不会丢失）…`);
    try {
      const refined = await studioApi(`/posts/${postId}/refine`, 'POST', { instruction: cleanInst });
      updateCachedPost(refined);
      if (currentPost && currentPost.id === postId) {
        currentPost = refined;
        customRefineText = '';
        setStatus('AI 改稿已完成！如调整了某页图内分块文字，点该页「🔄 按新文字重绘」即可更新配图。', 'ok');
      }
    } catch (err) {
      if (err?.name !== 'AbortError') setStatus(err.message, 'error');
    } finally {
      refineLoading = false;
      renderWorkspace();
      schedulePolling();
    }
  }

  function buildActivePostWorkspace(post) {
    cardDomMap.clear();
    feedPreviewRefs = null;
    const isOwner = Boolean(post.owner_id === state.user?.id && scopeMode === 'mine');
    const wrap = el('section', undefined, 'as-card');
    wrap.id = 'as-active-post-card';

    const head = el('div', undefined, 'as-card-head');
    const hLeft = el('div');
    hLeft.append(
      el(
        'h2',
        isOwner
          ? '第二步：核对双列封面与分块干货卡 → 一键生成配图并下载完整发布包'
          : `只读审阅：${post.selected_title}（作者：${post.owner_name || '机构成员'}）`
      ),
      el(
        'p',
        post.positioning_snapshot
          ? `账号人设：${post.positioning_snapshot}`
          : '配图按内容自动匹配对比封面与暖米白高信息密度分块干货卡（1080×1440）。'
      )
    );

    const hRight = el('div', undefined, 'as-header-meta');
    if (isOwner) {
      const saveAllBtn = el('button', '💾 保存文字修改', 'as-btn sm');
      saveAllBtn.id = 'as-save-post-btn';
      saveAllBtn.type = 'button';
      saveAllBtn.disabled = refineLoading;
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
          for (const c of saved.cards || []) {
            if (c.image_status === 'processing' && !c.active_task_id && prevTaskIds.get(c.page_no)) {
              c.active_task_id = prevTaskIds.get(c.page_no);
            }
          }
          updateCachedPost(saved);
          if (currentPost && currentPost.id === targetId) {
            currentPost = saved;
            setStatus('文案与图卡分块要点已保存！如改了图内文字，点对应卡片「🔄 按新文字重绘」即可更新配图。', 'ok');
            renderWorkspace();
            schedulePolling();
          }
        } catch (err) {
          if (err?.name !== 'AbortError') setStatus(err.message, 'error');
        } finally {
          saveAllBtn.disabled = refineLoading;
        }
      });

      const delBtn = el('button', '删除本稿', 'as-btn sm');
      delBtn.type = 'button';
      delBtn.disabled = refineLoading;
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

    const persistedResearchNode = buildResearchBriefBox(post.research_brief);
    if (persistedResearchNode) stack.append(persistedResearchNode);

      if (post.selected_angle && (post.selected_angle.core_thesis || post.selected_angle.who_stops)) {
      const angInfo = el('div', undefined, 'as-publish-reminder');
      const thesisPart = post.selected_angle.core_thesis ? ` 主线：${post.selected_angle.core_thesis} ｜` : '';
      angInfo.append(
        el('strong', `🎯 本篇锁定切口（${post.selected_angle.hook_type || '选题三问核验'}）：`),
        document.createTextNode(
          `${thesisPart} ① 谁会停：${post.selected_angle.who_stops || ''} ｜ ② 内页兑现：${post.selected_angle.inner_value || ''} ｜ ③ 评论接话：${post.selected_angle.who_replies || ''}`
        )
      );
      stack.append(angInfo);
    }

    if (Array.isArray(post.compliance_notices) && post.compliance_notices.length) {
      const noticeBox = el('div', undefined, 'as-notice-box');
      for (const n of post.compliance_notices) {
        noticeBox.append(el('div', `⚠️ ${n}`));
      }
      stack.append(noticeBox);
    }

    // 1. Title Picker + Mobile Dual-Column Feed Preview ([M-1])
    const titleFeedLayout = el('div', undefined, 'as-title-feed-layout');

    const titleBlock = el('div', undefined, 'as-field-block');
    const titleLbl = el('div', '① 发布标题（大白话不泄底，与右侧双列封面大字互补，≤20字最佳）', 'as-label');
    const titleLenHint = el('small', `当前 ${(post.selected_title || '').length}/20 字`);
    titleLbl.append(titleLenHint);
    titleBlock.append(titleLbl);

    if (Array.isArray(post.title_options) && post.title_options.length) {
      const tChips = el('div', undefined, 'as-chips');
      for (const opt of post.title_options) {
        const chip = el('button', opt, 'as-chip');
        chip.type = 'button';
        chip.disabled = !isOwner || refineLoading;
        chip.setAttribute('aria-pressed', String(post.selected_title === opt));
        chip.addEventListener('click', () => {
          post.selected_title = opt;
          const inp = $('as-selected-title-input');
          if (inp) inp.value = opt;
          titleLenHint.textContent = `当前 ${opt.length}/20 字`;
          for (const b of tChips.querySelectorAll('button')) {
            b.setAttribute('aria-pressed', String(b.textContent === opt));
          }
          syncFeedMockPreview(post.cards?.[0]);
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
      syncFeedMockPreview(post.cards?.[0]);
    });
    const copyTitleBtn = el('button', '📋 复制标题', 'as-btn sm primary');
    copyTitleBtn.type = 'button';
    copyTitleBtn.addEventListener('click', () => { void copyText(titleInp.value.trim(), '发布标题已复制'); });
    titleInputRow.append(titleInp, copyTitleBtn);
    titleBlock.append(titleInputRow);

    const mockWrap = el('div', undefined, 'as-feed-mock-wrap');
    mockWrap.append(el('span', '📱 手机双列信息流预览', 'as-feed-mock-caption'));
    const mockCard = el('div', undefined, 'as-feed-mock');
    const mockThumb = el('div', undefined, 'as-feed-mock-thumb');
    const mockTitle = el('div', post.selected_title || '未命名标题', 'as-feed-mock-title');
    const mockAuthor = el('div', undefined, 'as-feed-mock-author');
    mockAuthor.append(
      el('span', post.account_name || post.persona_name || state.user?.display_name || '我的账号'),
      el('span', '♡ 赞')
    );
    mockCard.append(mockThumb, mockTitle, mockAuthor);
    mockWrap.append(mockCard);
    feedPreviewRefs = { thumbEl: mockThumb, titleEl: mockTitle };
    syncFeedMockPreview(post.cards?.[0]);

    titleFeedLayout.append(titleBlock, mockWrap);
    stack.append(titleFeedLayout);

    // 2. 3:4 1080P Content-Driven Infographic Cards Studio + 1-Click ZIP Package
    const cardsBlock = el('div', undefined, 'as-field-block');
    cardsBlock.append(
      el(
        'div',
        `② ${post.cards?.length || 4} 页结构化干货图文卡（1080×1440，内页直接生成带示意图标的分块知识卡）`,
        'as-label'
      )
    );

    const toolbar = el('div', undefined, 'as-cards-toolbar');
    const tbLeft = el('div', undefined, 'as-header-meta');
    if (isOwner) {
      const genCoverBtn = el('button', '🎨 生成 / 重绘封面', 'as-btn');
      genCoverBtn.type = 'button';
      genCoverBtn.addEventListener('click', () => { void submitSingleCardImage(post.id, 1, true); });

      const genAllBtn = el('button', '🚀 一键生成其余内页图文卡', 'as-btn primary');
      genAllBtn.type = 'button';
      genAllBtn.addEventListener('click', async () => {
        genAllBtn.disabled = true;
        try {
          await submitRemainingInnerImages(post.id);
        } finally {
          genAllBtn.disabled = false;
        }
      });

      tbLeft.append(genCoverBtn, genAllBtn);
    }

    const tbRight = el('div', undefined, 'as-header-meta');
    const zipBtn = el('button', '📦 一键下载完整发布包 (.zip)', 'as-btn accent');
    zipBtn.id = 'as-download-zip-btn';
    zipBtn.type = 'button';
    zipBtn.addEventListener('click', () => { void downloadPostPackageZip(currentPost || post); });
    tbRight.append(zipBtn);
    toolbar.append(tbLeft, tbRight);
    cardsBlock.append(toolbar);

    const cardsGrid = el('div', undefined, 'as-cards-grid');
    for (const card of post.cards || []) {
      const cardNode = el('article', undefined, 'as-note-card');
      const cHead = el('div', undefined, 'as-note-card-head');
      const layoutTag = LAYOUT_LABELS[card.card_layout] || ROLE_LABELS[card.role] || '图文卡';
      const pageLabel = card.page_no === 1
        ? `P1 · ${layoutTag}`
        : `P${card.page_no} · ${layoutTag}`;
      cHead.append(el('span', pageLabel));
      const statusBadge = el('span', '', 'as-badge neutral');
      cHead.append(statusBadge);

      const frameEl = el('div', undefined, 'as-visual-frame');
      const bodyEl = el('div', undefined, 'as-note-card-body');

      const headInp = el('input', undefined, 'as-input');
      headInp.maxLength = 26;
      headInp.readOnly = !isOwner;
      headInp.value = card.headline || '';
      headInp.placeholder = card.role === 'cover' ? '封面主大字（建议 6~13 字）' : '卡片主标题（建议 7~15 字）';
      headInp.title = '卡片主标题';

      const subInp = el('input', undefined, 'as-input');
      subInp.maxLength = 48;
      subInp.readOnly = !isOwner;
      subInp.value = card.subtext || '';
      subInp.placeholder = card.role === 'cover'
        ? (card.card_layout === 'split_vs' ? '左右对比标签（用“｜”隔开，如：生拉硬拽起身｜先问痛查能动）' : '红条重点副标（6~15字）')
        : '重点提示横条（10~22字完整句子）';
      subInp.title = '重点提示横条或对比标签';

      bodyEl.append(headInp, subInp);

      const blockInputs = [];
      let sceneInp = null;

      if (card.role !== 'cover' && Array.isArray(card.blocks) && card.blocks.length) {
        const blocksWrap = el('div', undefined, 'as-block-editors');
        card.blocks.slice(0, 3).forEach((blk, bIdx) => {
          const bRow = el('div', undefined, 'as-block-editor-row');
          const bHead = el('div', undefined, 'as-block-editor-head');
          bHead.append(el('span', `要点 ${bIdx + 1}`, 'as-block-num'));
          const bTitleInp = el('input', undefined, 'as-input');
          bTitleInp.maxLength = card.card_layout === 'recipe_dual' ? 20 : 16;
          bTitleInp.readOnly = !isOwner;
          bTitleInp.value = blk.title || '';
          bTitleInp.placeholder = '分块小标题（4~10字）';
          bTitleInp.style.padding = '5px 8px';
          bTitleInp.style.fontSize = '12px';
          bHead.append(bTitleInp);

          const bDescInp = el('input', undefined, 'as-input');
          bDescInp.maxLength = card.card_layout === 'recipe_dual' ? 48 : 36;
          bDescInp.readOnly = !isOwner;
          bDescInp.value = blk.desc || '';
          bDescInp.placeholder = '大白话干货说明（15~26字完整句子）';
          bDescInp.style.padding = '5px 8px';
          bDescInp.style.fontSize = '12px';

          bRow.append(bHead, bDescInp);
          blocksWrap.append(bRow);
          blockInputs.push({
            iconHint: blk.icon_hint || '',
            titleInput: bTitleInp,
            descInput: bDescInp,
          });
        });
        bodyEl.append(blocksWrap);
      }

      const sceneDetails = el('details');
      const sceneSum = el(
        'summary',
        card.role === 'cover' ? '查看 / 微调封面专属视觉载体描述' : '查看 / 微调本页视觉载体描述'
      );
      sceneSum.style.fontSize = '12px';
      sceneSum.style.color = '#64748b';
      sceneSum.style.cursor = 'pointer';
      sceneInp = el('textarea', undefined, 'as-textarea');
      sceneInp.rows = 2;
      sceneInp.maxLength = 220;
      sceneInp.readOnly = !isOwner;
      sceneInp.style.marginTop = '6px';
      sceneInp.value = card.visual_concept || card.scene_desc || '';
      sceneDetails.append(sceneSum, sceneInp);
      bodyEl.append(sceneDetails);

      const bottomInp = el('input', undefined, 'as-input');
      bottomInp.maxLength = card.role === 'cover' ? 18 : 30;
      bottomInp.readOnly = !isOwner;
      bottomInp.value = card.bottom_bar || '';
      bottomInp.placeholder = card.role === 'cover' ? '右下角翻页角标（如：看3步报销顺序 →）' : '底部温馨提示条（8~20字）';
      bottomInp.style.fontSize = '12px';
      bodyEl.append(bottomInp);

      const actionsEl = el('div', undefined, 'as-note-card-actions');
      bodyEl.append(actionsEl);
      cardNode.append(cHead, frameEl, bodyEl);
      cardsGrid.append(cardNode);

      const refs = {
        frameEl,
        statusBadgeEl: statusBadge,
        actionsEl,
        headInput: headInp,
        subInput: subInp,
        sceneInput: sceneInp,
        blockInputs,
        bottomInput: bottomInp,
      };
      cardDomMap.set(card.page_no, refs);
      renderCardFrameAndActions(card, refs);
    }
    cardsBlock.append(cardsGrid);
    stack.append(cardsBlock);

    // 3. Copyable Caption Body + Hashtags + Standalone First Comment + Freeform Conversational AI Refine
    const copyGrid = el('div', undefined, 'as-copy-grid');

    const capCol = el('div', undefined, 'as-field-block');
    const capLbl = el('label', '③ 发布正文与话题标签（补图外细节、不当图片复读机）', 'as-label');
    const capLenNode = el('small', `${(post.caption_body || '').length} 字（建议 250~450 字 · 上限 ≤750 字）`);
    capLbl.append(capLenNode);

    const capTa = el('textarea', undefined, 'as-textarea');
    capTa.id = 'as-caption-body-input';
    capTa.rows = 10;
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
    tagInp.placeholder = '#少儿医疗险 #家庭保障避坑';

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
    cmtTa.rows = 3;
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
      refineBlock.append(el('div', '✨ 多轮协作改稿（直接打字吩咐怎么改，或点快捷指令，已生配图不会丢）：', 'as-label'));

      const freeRow = el('div', undefined, 'as-header-meta');
      const freeInp = el('input', undefined, 'as-input');
      freeInp.type = 'text';
      freeInp.style.flex = '1';
      freeInp.maxLength = 280;
      freeInp.disabled = refineLoading;
      freeInp.placeholder = '例如：把第2页改成学平险和少儿长期医疗险的报销顺序对比…';
      freeInp.value = customRefineText;
      freeInp.addEventListener('input', () => { customRefineText = freeInp.value; });

      const sendRefineBtn = el('button', refineLoading ? '改稿中…' : '发送指令', 'as-btn sm primary');
      sendRefineBtn.type = 'button';
      sendRefineBtn.disabled = refineLoading;
      sendRefineBtn.addEventListener('click', () => {
        if (freeInp.value.trim().length < 2) {
          setStatus('请先输入你想调整的具体要求', 'error');
          freeInp.focus();
          return;
        }
        void executePostRefine(post.id, freeInp.value.trim());
      });
      freeInp.addEventListener('keydown', e => {
        if (e.key === 'Enter') {
          e.preventDefault();
          sendRefineBtn.click();
        }
      });
      freeRow.append(freeInp, sendRefineBtn);
      refineBlock.append(freeRow);

      const refineChips = el('div', undefined, 'as-chips');
      const quickPrompts = [
        '语气更像平时和朋友唠嗑，彻底去掉书面词',
        '正文精简到350字以内，只补图里没写的条款细节',
        '换一条更容易让读者晒自家经历或预算的作者首评',
      ];
      for (const qp of quickPrompts) {
        const b = el('button', qp, 'as-chip');
        b.type = 'button';
        b.disabled = refineLoading;
        b.addEventListener('click', () => { void executePostRefine(post.id, qp); });
        refineChips.append(b);
      }
      refineBlock.append(refineChips);
      rightCol.append(refineBlock);
    }

    copyGrid.append(capCol, rightCol);
    stack.append(copyGrid);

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

  async function requestDailyReadyWakeup(accId) {
    if (!accId || dailyWakeupSubmitting) return;
    dailyWakeupSubmitting = true;
    renderWorkspace();
    setStatus('正在为你启动今日成品包自动创作与高清生图（约 45~75 秒）…');
    try {
      const res = await studioApi('/daily-ready/generate', 'POST', {
        publishing_account_id: accId,
      });
      if (boot && res?.package) {
        boot.daily_packages = boot.daily_packages || {};
        boot.daily_packages[String(accId)] = res.package;
        if (res.package.post) updateCachedPost(res.package.post);
      }
    } catch (err) {
      if (err?.name !== 'AbortError') setStatus(err.message, 'error');
    } finally {
      dailyWakeupSubmitting = false;
      renderWorkspace();
      scheduleDailyPackagePolling();
    }
  }

  function buildBranchDualModeBar() {
    if (!boot?.daily_ready_enabled || scopeMode !== 'mine' || !activeAccount()) return null;
    const pkg = activeDailyPackage();
    let badgeTxt = '一键领用';
    if (pkg?.status === 'ready') badgeTxt = '今日已备好';
    else if (pkg?.status === 'partial') badgeTxt = '文案已备好';
    else if (pkg?.status === 'generating') badgeTxt = '生成中…';

    const bar = el('div', undefined, 'as-dual-mode-bar');
    bar.setAttribute('role', 'tablist');

    const readyBtn = el('button', undefined, `as-dual-mode-btn${studioWorkMode === 'daily_ready' ? ' active' : ''}`);
    readyBtn.type = 'button';
    readyBtn.setAttribute('role', 'tab');
    readyBtn.setAttribute('aria-selected', String(studioWorkMode === 'daily_ready'));
    readyBtn.append(
      document.createTextNode('🎁 今日备好成品（进来直接发）'),
      el('span', badgeTxt, pkg?.status === 'ready' ? 'as-badge green' : 'as-badge orange')
    );
    readyBtn.addEventListener('click', () => {
      if (studioWorkMode === 'daily_ready') return;
      studioWorkMode = 'daily_ready';
      renderWorkspace();
    });

    const freeBtn = el('button', '✍️ 自由选题创作（自选热点 / 写想法）', `as-dual-mode-btn${studioWorkMode === 'free_create' ? ' active' : ''}`);
    freeBtn.type = 'button';
    freeBtn.setAttribute('role', 'tab');
    freeBtn.setAttribute('aria-selected', String(studioWorkMode === 'free_create'));
    freeBtn.addEventListener('click', () => {
      if (studioWorkMode === 'free_create') return;
      studioWorkMode = 'free_create';
      renderWorkspace();
      ensureActiveTabRecommendationsLoaded();
    });

    bar.append(readyBtn, freeBtn);
    return bar;
  }

  function buildDailyReadySection() {
    const acc = activeAccount();
    if (!acc || !boot?.daily_ready_enabled) return null;
    const pkg = activeDailyPackage() || { status: 'empty', post: null };

    const sec = el('section', undefined, 'as-ready-hero');
    sec.id = 'as-daily-ready-panel';

    const head = el('div', undefined, 'as-card-head');
    const hLeft = el('div');
    hLeft.append(
      el('h2', `🎁 「${acc.name}」今日直发成品笔记`),
      el('p', '无需构思与排版，系统已结合你的账号人设与当日热点为你备齐高清图卡、标题正文与首评，下载复制即可直接发小红书。')
    );
    head.append(hLeft);

    if (pkg.post && (pkg.status === 'ready' || pkg.status === 'partial')) {
      const editSwitchBtn = el('button', '✏️ 我想微调这篇文字或重绘配图 →', 'as-btn sm');
      editSwitchBtn.type = 'button';
      editSwitchBtn.addEventListener('click', () => {
        currentPost = pkg.post;
        studioWorkMode = 'free_create';
        renderWorkspace();
        $('as-active-post-card')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
      head.append(editSwitchBtn);
    }
    sec.append(head);

    if (pkg.status === 'generating') {
      const genBox = el('div', undefined, 'as-ready-empty-box');
      genBox.append(
        el('span', '⏳ 正在为你定制今日专属成品图文', 'as-badge orange'),
        el('strong', pkg.stage_text || '正在匹配今日对口热点、审校文案并渲染全套高清配图…'),
        el('p', '全程约需 45~75 秒（切到微信或其他页面不影响后台继续生成，完成后自动刷新展示）。', 'as-header-sub')
      );
      sec.append(genBox);
      return sec;
    }

    if (!pkg.post || ['empty', 'dormant', 'deleted', 'failed'].includes(pkg.status)) {
      const emptyBox = el('div', undefined, 'as-ready-empty-box');
      const badgeLabel = pkg.status === 'dormant'
        ? '已自动省流暂停（一键可唤醒）'
        : (pkg.status === 'failed' ? '上次生成未完成' : '待一键领用');
      emptyBox.append(
        el('span', badgeLabel, 'as-badge neutral'),
        el('strong', pkg.fail_reason || pkg.stage_text || '点击下方按钮，立即为本账号生成今日全套成品图文与高清配图'),
        el('p', '唤醒生成后，未来 5 天内每天清晨早会前系统都会自动为你提前备好 1 篇不撞题成品。', 'as-header-sub')
      );
      const btnRow = el('div', undefined, 'as-header-meta');
      const wakeBtn = el(
        'button',
        dailyWakeupSubmitting ? '⏳ 正在启动生成…' : '⚡ 立即生成今日成品图文包（含全套高清图）',
        'as-btn primary lg'
      );
      wakeBtn.type = 'button';
      wakeBtn.disabled = dailyWakeupSubmitting;
      wakeBtn.addEventListener('click', () => { void requestDailyReadyWakeup(acc.id); });

      const goFreeBtn = el('button', '去「自由选题创作」自选话题 →', 'as-btn');
      goFreeBtn.type = 'button';
      goFreeBtn.addEventListener('click', () => {
        studioWorkMode = 'free_create';
        renderWorkspace();
        ensureActiveTabRecommendationsLoaded();
      });
      btnRow.append(wakeBtn, goFreeBtn);
      emptyBox.append(btnRow);
      sec.append(emptyBox);
      return sec;
    }

    const post = pkg.post;
    const cards = post.cards || [];
    const totalCnt = cards.length || 3;
    const readyCnt = cards.filter(c => c.image_status === 'success').length;

    // Brief Fit Explanation Banner
    const angleInfo = post.selected_angle || {};
    const trafficTxt = String(angleInfo.traffic_hook || '').replace(/^🔥\s*/, '').trim();
    const bridgeTxt = String(angleInfo.bridge_hook || '').replace(/^🌉\s*/, '').trim();
    const fitBox = el('div', undefined, 'as-research-box');
    fitBox.style.marginBottom = '0';
    const fitBadges = el('div', undefined, 'as-header-meta');
    fitBadges.append(
      el('span', post.source_kind === 'hotspot' ? '🔥 今日热点直出' : '🌿 账号常青痛点直出', 'as-badge orange'),
      el('span', `选题原委：${post.source_input || post.selected_title}`, 'as-header-sub')
    );
    fitBox.append(fitBadges);
    if (trafficTxt || bridgeTxt) {
      const ul = el('ul', undefined, 'as-research-list');
      if (trafficTxt) {
        const li1 = el('li');
        li1.append(el('strong', '拿流量切口：'), document.createTextNode(trafficTxt));
        ul.append(li1);
      }
      if (bridgeTxt) {
        const li2 = el('li');
        li2.append(el('strong', '买方软桥接：'), document.createTextNode(bridgeTxt));
        ul.append(li2);
      }
      fitBox.append(ul);
    }
    sec.append(fitBox);

    // Step 1: Save Ordered HD Images
    const step1 = el('div', undefined, 'as-ready-step-box');
    const s1Head = el('div', undefined, 'as-ready-step-head');
    s1Head.append(
      el('span', `第一步：保存排好序的 1080×1440 高清配图（已就绪 ${readyCnt}/${totalCnt} 张）`, 'as-ready-step-title')
    );
    const zipDirectBtn = el('button', packageDownloading ? '📦 正在打包…' : '📦 电脑一键下载整套发布包 (.zip)', 'as-btn primary');
    zipDirectBtn.type = 'button';
    zipDirectBtn.disabled = packageDownloading || readyCnt === 0;
    zipDirectBtn.addEventListener('click', () => { void downloadPostPackageZip(post); });
    s1Head.append(zipDirectBtn);
    step1.append(s1Head);
    step1.append(
      el('p', '手机端直接点每张图下方的「📲 保存到手机」（微信内弹大图后长按即可存入系统相册），按 01 → 03 顺序上传小红书。', 'as-header-sub')
    );

    const gallery = el('div', undefined, 'as-ready-gallery');
    cards.forEach((card, idx) => {
      const tile = el('div', undefined, 'as-ready-img-tile');
      const roleName = card.page_no === 1 ? '封面' : (card.role === 'summary' && card.page_no === totalCnt ? '尾页清单' : `内页 ${card.page_no - 1}`);
      const tHead = el('div', undefined, 'as-header-meta');
      tHead.style.justifyContent = 'space-between';
      tHead.append(
        el('strong', `0${card.page_no} · ${roleName}`),
        el('span', card.image_status === 'success' ? '高清就绪' : '待补图', card.image_status === 'success' ? 'as-badge green' : 'as-badge orange')
      );
      tile.append(tHead);

      const imgWrap = el('div', undefined, 'as-ready-img-wrap');
      if (card.image_status === 'success' && card.preview_url) {
        const img = el('img');
        img.src = card.preview_url;
        img.alt = card.headline || roleName;
        img.loading = 'lazy';
        imgWrap.append(img);
        imgWrap.addEventListener('click', () => {
          openLightbox(card.preview_url, card.headline || roleName, '👆 手机端可长按下方高清原图直接存入相册');
        });
      } else {
        imgWrap.append(el('span', card.image_status === 'processing' ? '配图渲染中…' : '暂未成图', 'as-header-sub'));
      }
      tile.append(imgWrap);

      if (card.image_status === 'success' && card.preview_url) {
        const saveBtn = el('button', `📲 保存第 ${idx + 1} 张配图`, 'as-btn sm primary');
        saveBtn.type = 'button';
        saveBtn.style.width = '100%';
        saveBtn.addEventListener('click', () => { void saveCardImageSmart(card, idx + 1, totalCnt); });
        tile.append(saveBtn);
      } else {
        const fixBtn = el('button', '🔄 补生本张配图', 'as-btn sm');
        fixBtn.type = 'button';
        fixBtn.style.width = '100%';
        fixBtn.addEventListener('click', () => {
          currentPost = post;
          void submitSingleCardImage(post.id, card.page_no, true);
        });
        tile.append(fixBtn);
      }
      gallery.append(tile);
    });
    step1.append(gallery);
    sec.append(step1);

    // Step 2: 1-Click Copy Title & Caption + Hashtags
    const step2 = el('div', undefined, 'as-ready-step-box');
    const s2Head = el('div', undefined, 'as-ready-step-head');
    s2Head.append(el('span', '第二步：一键复制发布标题与正文（直接粘贴到小红书发布页）', 'as-ready-step-title'));
    step2.append(s2Head);

    const titleRow = el('div', undefined, 'as-ready-step-head');
    const titlePill = el('div', post.selected_title || '', 'as-ready-title-pill');
    titlePill.style.flex = '1';
    const copyTitleBtn = el('button', '📋 一键复制标题', 'as-btn accent');
    copyTitleBtn.type = 'button';
    copyTitleBtn.addEventListener('click', () => {
      void copyText((post.selected_title || '').trim(), '发布标题已复制！可直接粘贴到小红书标题栏');
    });
    titleRow.append(titlePill, copyTitleBtn);
    step2.append(titleRow);

    const tagsStr = (post.hashtags || []).map(t => `#${t}`).join(' ');
    const fullCaption = `${(post.caption_body || '').trim()}\n\n${tagsStr}`.trim();
    step2.append(el('div', fullCaption, 'as-ready-text-preview'));
    const copyBodyBtn = el('button', '📋 一键复制完整正文（含 #话题标签）', 'as-btn primary');
    copyBodyBtn.type = 'button';
    copyBodyBtn.addEventListener('click', () => {
      void copyText(fullCaption, '完整正文与话题标签已复制！');
    });
    step2.append(copyBodyBtn);
    sec.append(step2);

    // Step 3: 1-Click Copy First Comment
    if (post.first_comment) {
      const step3 = el('div', undefined, 'as-ready-step-box');
      step3.append(
        el('span', '第三步：复制「作者置顶首评」（笔记发出后立刻贴到自己评论区第 1 楼破零评）', 'as-ready-step-title'),
        el('div', post.first_comment, 'as-ready-text-preview')
      );
      const copyCmtBtn = el('button', '📋 一键复制置顶首评', 'as-btn accent');
      copyCmtBtn.type = 'button';
      copyCmtBtn.addEventListener('click', () => {
        void copyText(post.first_comment.trim(), '作者首评已复制！发帖后立刻贴在自己评论区第 1 条即可');
      });
      step3.append(copyCmtBtn);
      sec.append(step3);
    }

    const tip = el('div', undefined, 'as-publish-reminder');
    tip.append(
      el('strong', '📌 发布前 3 秒提醒：'),
      document.createTextNode('上传 AI 辅助配图时，记得在发布页顺手勾选「自主声明 → AI 生成/辅助生成」，流量推荐更稳。')
    );
    sec.append(tip);

    return sec;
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
        `配图 ${item.ready_image_count || 0}/${item.card_count || 4} 张`,
      ].filter(Boolean).join(' · ');
      box.append(titleLine, el('span', subMeta, 'as-header-sub'));
      box.addEventListener('click', async () => {
        try {
          const fresh = await studioApi(`/posts/${item.id}`);
          updateCachedPost(fresh);
          currentPost = fresh;
          if (boot?.daily_ready_enabled && studioWorkMode === 'daily_ready') {
            studioWorkMode = 'free_create';
          }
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

    if (scopeMode === 'mine') {
      stack.append(buildAccountBar());
      const dualBar = buildBranchDualModeBar();
      if (dualBar) stack.append(dualBar);

      if (boot.daily_ready_enabled && studioWorkMode === 'daily_ready') {
        const readyNode = buildDailyReadySection();
        if (readyNode) stack.append(readyNode);
      } else {
        const composerNode = buildTopicComposerCard();
        if (composerNode) stack.append(composerNode);
        const anglesNode = buildAnglesSection();
        if (anglesNode) stack.append(anglesNode);

        if (!currentPost && boot.posts?.length) {
          currentPost = boot.posts[0];
        }
        if (currentPost) {
          stack.append(buildActivePostWorkspace(currentPost));
        }
      }
    } else {
      if (!currentPost && boot.posts?.length) {
        currentPost = boot.posts[0];
      }
      if (currentPost) {
        stack.append(buildActivePostWorkspace(currentPost));
      } else if (scopeMode === 'org') {
        const emptyCard = el('section', undefined, 'as-card');
        emptyCard.append(el('p', '本机构成员暂未创建图文稿件。', 'as-header-sub'));
        stack.append(emptyCard);
      }
    }

    const histNode = buildHistorySection();
    if (histNode) stack.append(histNode);

    r.append(stack);
    updateDownloadButtonsState();
    schedulePolling();
    scheduleDailyPackagePolling();
  }

  async function loadBootstrap(preserveSelection = false) {
    const seq = sessionSeq;
    setStatus('正在加载你的账号人设与图文工作台…');
    try {
      const data = await studioApi(`/bootstrap?scope=${scopeMode}`);
      if (seq !== sessionSeq) return;
      boot = data;
      initialized = true;
      if (!studioModeInitialized) {
        studioWorkMode = data.daily_ready_enabled ? 'daily_ready' : 'free_create';
        studioModeInitialized = true;
      } else if (!data.daily_ready_enabled) {
        studioWorkMode = 'free_create';
      }

      let preferredNewId = 0;
      try {
        const rawSel = sessionStorage.getItem('as_select_pub_id');
        if (rawSel) {
          preferredNewId = Number(rawSel) || 0;
          sessionStorage.removeItem('as_select_pub_id');
        }
      } catch {}

      if (boot.my_accounts?.length > 0) {
        if (preferredNewId && boot.my_accounts.some(a => a.id === preferredNewId)) {
          selectedAccountId = preferredNewId;
        } else {
          const stillValid = preserveSelection && selectedAccountId && boot.my_accounts.some(a => a.id === Number(selectedAccountId));
          if (!stillValid) {
            selectedAccountId = boot.my_accounts[0].id;
          }
        }
      } else {
        selectedAccountId = null;
      }

      // [H-1] Detect account or positioning edits after returning from #publishing-accounts -> invalidate stale caches
      const newSig = computeAccountSig(activeAccount());
      if (newSig !== lastAccountSig) {
        lastAccountSig = newSig;
        hotspots = [];
        ideasItems = [];
        angleCandidates = [];
        currentResearchBrief = null;
        currentResearchToken = '';
        selectedHotspot = null;
      }

      if (currentPost) {
        const refreshed = (boot.posts || []).find(p => p.id === currentPost.id);
        if (refreshed) currentPost = refreshed;
      }

      let prefilledMsg = '';
      try {
        const rawPrefill = sessionStorage.getItem('as_prefill_curated_topic');
        if (rawPrefill) {
          sessionStorage.removeItem('as_prefill_curated_topic');
          const pf = JSON.parse(rawPrefill);
          if (pf && pf.title) {
            studioWorkMode = 'free_create';
            createMode = 'hotspot';
            selectedHotspot = {
              topic_id: pf.topic_id || null,
              curated_topic_id: pf.curated_topic_id || null,
              official_tag: pf.official_tag || '',
              source_type: pf.official_tag ? 'official' : 'curated',
              track_label: pf.official_tag ? `官方扶持 #${pf.official_tag}` : '精选话题库带入',
              title: pf.title,
              news_summary: pf.summary || '',
              account_bridge: pf.angle || '',
            };
            draftInputText = pf.angle ? `${pf.title}（建议切入方向：${pf.angle}）` : pf.title;
            angleCandidates = [];
            currentResearchBrief = null;
            currentResearchToken = '';
            currentPost = null;
            prefilledMsg = `已带入精选话题「${pf.title.slice(0, 22)}」，点击下方「第一步」即可联网查证并按本号人设生成切入角度。`;
          }
        }
      } catch {}

      setStatus(prefilledMsg, prefilledMsg ? 'ok' : '');
      renderWorkspace();
      if (studioWorkMode === 'free_create') {
        ensureActiveTabRecommendationsLoaded();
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
    ideasReqSeq++;
    hotspotsReqSeq++;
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
    studioWorkMode = 'free_create';
    studioModeInitialized = false;
    dailyWakeupSubmitting = false;
    selectedAccountId = null;
    lastAccountSig = '';
    createMode = 'hotspot';
    ideasItems = [];
    ideasTrackLabel = '';
    ideasLoadedForSig = '';
    ideasInFlightSig = '';
    ideasLoading = false;
    hotspots = [];
    hotspotsTrackLabel = '';
    hotspotsLoadedForSig = '';
    hotspotsInFlightSig = '';
    hotspotsLoading = false;
    selectedHotspot = null;
    draftInputText = '';
    packageDownloading = false;
    angleCandidates = [];
    currentResearchBrief = null;
    currentResearchToken = '';
    anglesLoading = false;
    refineLoading = false;
    customRefineText = '';
    currentPost = null;
    cardDomMap.clear();
    feedPreviewRefs = null;
    if (root()) root().replaceChildren();
    if ($('as-header-meta')) $('as-header-meta').replaceChildren();
    setStatus('');
    if (panel()) panel().hidden = true;
  }

  return { syncView, reset };
})();
