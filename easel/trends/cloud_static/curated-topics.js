'use strict';

const curatedTopicsHub = (() => {
  let reqSeq = 0;
  let active = false;
  let kindFilter = 'all';
  let searchQuery = '';
  let payload = null;
  let officialFormOpen = false;
  let manualFormOpen = false;

  function setStatus(msg = '', isError = false) {
    const node = $('ct-status');
    if (!node) return;
    node.textContent = msg;
    node.className = isError ? 'ct-status error' : 'ct-status';
    node.hidden = !msg;
  }

  function jumpToAgentStudioWithPrefill(prefill) {
    try {
      sessionStorage.setItem('as_prefill_curated_topic', JSON.stringify(prefill));
    } catch {}
    location.hash = '#agent-studio';
  }

  async function load() {
    if (!state.user || state.user.must_change_password) return;
    if (typeof isRestrictedAgent === 'function' && isRestrictedAgent(state.user)) return;
    const seq = ++reqSeq;
    try {
      const qs = new URLSearchParams({ kind: 'all' });
      const data = await api(`/desk/curated-topics?${qs.toString()}`);
      if (seq !== reqSeq) return;
      payload = data;
      render();
    } catch (err) {
      if (seq === reqSeq) setStatus(err.message, true);
    }
  }

  function buildOfficialSection() {
    const box = el('section', undefined, 'ct-card ct-official-card');
    const isSuper = Boolean(payload?.can_manage_official || state.user?.is_super_admin);
    const officials = payload?.official_topics || [];
    const activeCnt = officials.filter(o => o.is_effective).length;

    const top = el('div', undefined, 'ct-section-top');
    const titleWrap = el('div', undefined, 'ct-badges');
    titleWrap.append(
      el('h2', '📢 平台官方扶持话题', 'ct-section-title'),
      el('span', `当前生效 ${activeCnt} 个 · 自动与热点走势碰撞置顶并同步至图文创作`, 'ct-pill-hint')
    );
    top.append(titleWrap);

    if (isSuper) {
      const toggleBtn = el('button', officialFormOpen ? '收起录入 ▴' : '+ 新增官方扶持话题', 'ct-btn primary');
      toggleBtn.type = 'button';
      toggleBtn.addEventListener('click', () => {
        officialFormOpen = !officialFormOpen;
        render();
      });
      top.append(toggleBtn);
    }
    box.append(top);

    if (!officials.length) {
      box.append(el('div', isSuper
        ? '暂未配置平台官方活动话题。超级管理员可点右上角录入小红书、抖音、视频号当期流量扶持话题（如 #控糖）。'
        : '暂未配置当期平台官方扶持话题（由超级管理员统一维护）。', 'ct-official-meta'));
    } else {
      const list = el('div', undefined, 'ct-official-list');
      for (const item of officials) {
        const row = el('div', undefined, `ct-official-item${item.is_effective ? '' : ' is-inactive'}`);
        const main = el('div', undefined, 'ct-official-main');
        const platBadge = el('span', item.platform_label, 'ct-plat-badge');
        platBadge.dataset.plat = item.platform;
        main.append(platBadge, el('span', item.display_tag, 'ct-official-tag'));
        if (item.boost_note) {
          main.append(el('span', item.boost_note, 'ct-official-note'));
        }
        const metaParts = [];
        if (item.keywords?.length) metaParts.push(`关联词：${item.keywords.join(' / ')}`);
        if (item.expires_on) metaParts.push(item.is_expired ? `已于 ${item.expires_on} 截止` : `截止 ${item.expires_on}`);
        if (!item.active) metaParts.push('已停用');
        if (metaParts.length) {
          main.append(el('span', `（${metaParts.join(' · ')}）`, 'ct-official-meta'));
        }

        const actions = el('div', undefined, 'ct-official-actions');
        if (item.is_effective) {
          const writeBtn = el('button', '✍️ 去图文创作 →', 'ct-btn');
          writeBtn.type = 'button';
          writeBtn.addEventListener('click', () => {
            jumpToAgentStudioWithPrefill({
              title: `${item.display_tag} ${item.boost_note || ''}`.trim(),
              summary: item.boost_note || `${item.platform_label}官方活动话题 ${item.display_tag}`,
              angle: '',
              official_tag: item.tag_name,
              topic_id: null,
              curated_topic_id: null,
            });
          });
          actions.append(writeBtn);
        }
        if (isSuper) {
          const swBtn = el('button', item.active ? '停用' : '启用', 'ct-btn');
          swBtn.type = 'button';
          swBtn.addEventListener('click', async () => {
            swBtn.disabled = true;
            try {
              await api(`/desk/official-topics/${item.id}`, 'PUT', {
                platform: item.platform,
                tag_name: item.tag_name,
                keywords: item.keywords || [],
                boost_note: item.boost_note || '',
                expires_on: item.expires_on || '',
                active: !item.active,
              });
              setStatus(item.active ? `已停用 ${item.display_tag}` : `已启用 ${item.display_tag}`);
              await load();
            } catch (err) {
              setStatus(err.message, true);
              swBtn.disabled = false;
            }
          });
          const delBtn = el('button', '删除', 'ct-btn danger');
          delBtn.type = 'button';
          delBtn.addEventListener('click', async () => {
            delBtn.disabled = true;
            try {
              await api(`/desk/official-topics/${item.id}`, 'DELETE');
              setStatus(`已删除官方话题 ${item.display_tag}`);
              await load();
            } catch (err) {
              setStatus(err.message, true);
              delBtn.disabled = false;
            }
          });
          actions.append(swBtn, delBtn);
        }
        row.append(main, actions);
        list.append(row);
      }
      box.append(list);
    }

    if (isSuper) {
      const form = el('form', undefined, 'ct-form');
      form.hidden = !officialFormOpen;

      const platLbl = el('label', '所属平台');
      const platSel = el('select');
      platSel.name = 'platform';
      for (const [val, txt] of [
        ['xiaohongshu', '小红书'],
        ['douyin', '抖音'],
        ['wechat_channels', '微信视频号'],
        ['kuaishou', '快手'],
        ['all', '全平台通用'],
      ]) {
        platSel.append(new Option(txt, val));
      }
      platLbl.append(platSel);

      const tagLbl = el('label', '官方话题词（必填）');
      const tagInp = el('input');
      tagInp.name = 'tag_name';
      tagInp.required = true;
      tagInp.maxLength = 40;
      tagInp.placeholder = '如：控糖 或 #秋冬养生季';
      tagLbl.append(tagInp);

      const kwLbl = el('label', '碰撞匹配关键词（选填，逗号分隔）');
      const kwInp = el('input');
      kwInp.name = 'keywords';
      kwInp.maxLength = 120;
      kwInp.placeholder = '如：升糖, 血糖, 胰岛素, 减糖';
      kwLbl.append(kwInp);

      const noteLbl = el('label', '扶持说明 / 切入提示（选填）');
      const noteInp = el('input');
      noteInp.name = 'boost_note';
      noteInp.maxLength = 180;
      noteInp.placeholder = '如：小红书控糖活动享流量加权';
      noteLbl.append(noteInp);

      const expLbl = el('label', '活动截止日（选填，到期自动下线）');
      const expInp = el('input');
      expInp.type = 'date';
      expInp.name = 'expires_on';
      expLbl.append(expInp);

      const subWrap = el('div');
      const subBtn = el('button', '保存官方话题', 'ct-btn primary');
      subBtn.type = 'submit';
      subWrap.append(subBtn);

      form.append(platLbl, tagLbl, kwLbl, noteLbl, expLbl, subWrap);
      form.addEventListener('submit', async e => {
        e.preventDefault();
        if (subBtn.disabled) return;
        subBtn.disabled = true;
        try {
          const saved = await api('/desk/official-topics', 'POST', {
            platform: platSel.value,
            tag_name: tagInp.value.trim(),
            keywords: kwInp.value.trim(),
            boost_note: noteInp.value.trim(),
            expires_on: expInp.value.trim(),
            active: true,
          });
          officialFormOpen = false;
          setStatus(`已保存官方扶持话题 ${saved.display_tag}，热点走势与图文创作已实时生效`);
          await load();
        } catch (err) {
          setStatus(err.message, true);
          subBtn.disabled = false;
        }
      });
      box.append(form);
    }

    return box;
  }

  function buildCuratedListSection() {
    const box = el('section', undefined, 'ct-card');
    const allItems = payload?.items || [];
    const q = searchQuery.trim().toLowerCase();
    const matchedByQuery = q
      ? allItems.filter(it => {
          const angs = (it.selected_angles || []).map(a => a.angle || '').join(' ');
          const offs = (it.official_topics || []).map(o => o.tag_name || '').join(' ');
          return `${it.title} ${it.dynamic_tag} ${it.what_happened} ${angs} ${offs}`.toLowerCase().includes(q);
        })
      : allItems;

    const cntAll = matchedByQuery.length;
    const cntEvent = matchedByQuery.filter(x => x.content_kind !== 'evergreen').length;
    const cntEver = matchedByQuery.filter(x => x.content_kind === 'evergreen').length;
    const visibleItems = kindFilter === 'all'
      ? matchedByQuery
      : matchedByQuery.filter(x => (kindFilter === 'evergreen' ? x.content_kind === 'evergreen' : x.content_kind !== 'evergreen'));

    const top = el('div', undefined, 'ct-section-top');
    top.append(el('h2', '🎯 每日精选话题库（按选入时间从新到旧排列）', 'ct-section-title'));
    const addManualBtn = el('button', manualFormOpen ? '收起手动补录 ▴' : '+ 手动补录精选话题', 'ct-btn');
    addManualBtn.type = 'button';
    addManualBtn.addEventListener('click', () => {
      manualFormOpen = !manualFormOpen;
      render();
    });
    top.append(addManualBtn);
    box.append(top);

    if (manualFormOpen) {
      const mForm = el('form', undefined, 'ct-form');
      mForm.style.marginBottom = '14px';
      const tLbl = el('label', '话题标题（必填）');
      const tInp = el('input');
      tInp.required = true;
      tInp.maxLength = 160;
      tInp.placeholder = '如：体检肝功能正常不等于筛查了肝癌';
      tLbl.append(tInp);

      const kLbl = el('label', '话题类型');
      const kSel = el('select');
      kSel.append(new Option('🌿 常青科普话题', 'evergreen'), new Option('🔥 时效热点事件', 'event'));
      kLbl.append(kSel);

      const tagLbl = el('label', '分类标签');
      const tagInp = el('input');
      tagInp.maxLength = 20;
      tagInp.value = '常青精选';
      tagLbl.append(tagInp);

      const angLbl = el('label', '推荐切入点（选填）');
      const angInp = el('input');
      angInp.maxLength = 160;
      angInp.placeholder = '如：防癌早筛真正该查B超+甲胎蛋白';
      angLbl.append(angInp);

      const bgLbl = el('label', '背景或要点说明（选填）');
      const bgInp = el('input');
      bgInp.maxLength = 400;
      bgInp.placeholder = '供创作者建稿参考的核心事实';
      bgLbl.append(bgInp);

      const subDiv = el('div');
      const subB = el('button', '存入精选库', 'ct-btn primary');
      subB.type = 'submit';
      subDiv.append(subB);

      mForm.append(tLbl, kLbl, tagLbl, angLbl, bgLbl, subDiv);
      mForm.addEventListener('submit', async e => {
        e.preventDefault();
        if (subB.disabled) return;
        subB.disabled = true;
        try {
          await api('/desk/curated-topics/manual', 'POST', {
            title: tInp.value.trim(),
            content_kind: kSel.value,
            dynamic_tag: tagInp.value.trim() || '常青精选',
            angle: angInp.value.trim(),
            what_happened: bgInp.value.trim(),
          });
          manualFormOpen = false;
          setStatus('已存入精选话题库');
          await load();
        } catch (err) {
          setStatus(err.message, true);
          subB.disabled = false;
        }
      });
      box.append(mForm);
    }

    const toolbar = el('div', undefined, 'ct-toolbar');
    const tabs = el('div', undefined, 'ct-tabs');
    for (const [kVal, kTxt] of [
      ['all', `全部精选 (${cntAll})`],
      ['event', `🔥 时效热点事件 (${cntEvent})`],
      ['evergreen', `🌿 常青科普话题 (${cntEver})`],
    ]) {
      const b = el('button', kTxt, 'ct-tab-btn');
      b.type = 'button';
      b.setAttribute('aria-pressed', String(kindFilter === kVal));
      b.addEventListener('click', () => {
        kindFilter = kVal;
        render();
      });
      tabs.append(b);
    }

    const sInp = el('input', undefined, 'ct-search');
    sInp.type = 'search';
    sInp.placeholder = '搜索精选话题、背景或切入点…';
    sInp.value = searchQuery;
    sInp.addEventListener('input', () => {
      searchQuery = sInp.value;
      render();
    });
    toolbar.append(tabs, sInp);
    box.append(toolbar);

    if (!visibleItems.length) {
      const empty = el('div', undefined, 'ct-empty');
      empty.append(
        el('div', allItems.length
          ? '当前筛选条件下暂无匹配的精选话题。'
          : '精选话题库暂无记录。午会在「热点走势」浏览热点时，点一下「⭐ 选入精选库」即可一键汇入此处，并同步推送至「图文创作」首屏。')
      );
      if (!allItems.length) {
        const goBtn = el('button', '前往「热点走势」挑选今日热点 →', 'ct-btn primary');
        goBtn.type = 'button';
        goBtn.style.marginTop = '12px';
        goBtn.addEventListener('click', () => { location.hash = '#hotspot-workspace'; });
        empty.append(goBtn);
      }
      box.append(empty);
      return box;
    }

    const list = el('div', undefined, 'ct-list');
    for (const item of visibleItems) {
      const card = el('article', undefined, 'ct-topic-card');
      const topRow = el('div', undefined, 'ct-topic-top');
      const badges = el('div', undefined, 'ct-badges');

      const kindTag = el('span', item.content_kind === 'evergreen' ? '🌿 常青科普' : '🔥 时效事件', 'ct-kind-tag');
      kindTag.dataset.kind = item.content_kind === 'evergreen' ? 'evergreen' : 'event';
      badges.append(kindTag, el('span', item.dynamic_tag || '热点精选', 'ct-cat-tag'));

      for (const off of item.official_topics || []) {
        badges.append(el('span', `📢 撞中${off.platform_label} ${off.display_tag}`, 'ct-off-hit-tag'));
      }
      badges.append(el('span', `团队已出稿 ${item.post_count || 0} 篇`, 'ct-adopt-tag'));

      const timeStr = formatted(item.selected_at);
      const whoStr = item.selected_by_name ? ` · ${item.selected_by_name} 选入` : '';
      const orgStr = item.org && item.org !== '总部' ? `（${item.org}）` : '';
      topRow.append(badges, el('span', `${timeStr}${whoStr}${orgStr}`, 'ct-time-meta'));
      card.append(topRow, el('h3', item.title, 'ct-topic-title'));

      if (item.what_happened) {
        card.append(el('p', item.what_happened, 'ct-topic-summary'));
      }

      const angs = item.selected_angles || [];
      if (angs.length) {
        const angBox = el('div', undefined, 'ct-angles-box');
        for (const a of angs) {
          if (!a?.angle) continue;
          const aRow = el('div', undefined, 'ct-angle-row');
          aRow.append(el('span', `🎯 切入点：${a.angle}`, 'ct-angle-title'));
          const useAngBtn = el('button', '用此切口建稿 →', 'ct-btn');
          useAngBtn.type = 'button';
          useAngBtn.addEventListener('click', () => {
            jumpToAgentStudioWithPrefill({
              title: item.title,
              summary: item.what_happened || a.reason || '',
              angle: a.angle,
              official_tag: item.official_topics?.[0]?.tag_name || '',
              topic_id: item.topic_id || null,
              curated_topic_id: item.id,
            });
          });
          aRow.append(useAngBtn);
          angBox.append(aRow);
        }
        card.append(angBox);
      }

      const foot = el('div', undefined, 'ct-topic-foot');
      const platMeta = el('span', item.platform_summary || '', 'ct-time-meta');
      const actWrap = el('div', undefined, 'ct-badges');

      const writePrimaryBtn = el('button', '✍️ 去图文创作 →', 'ct-btn primary');
      writePrimaryBtn.type = 'button';
      writePrimaryBtn.addEventListener('click', () => {
        jumpToAgentStudioWithPrefill({
          title: item.title,
          summary: item.what_happened || '',
          angle: angs[0]?.angle || '',
          official_tag: item.official_topics?.[0]?.tag_name || '',
          topic_id: item.topic_id || null,
          curated_topic_id: item.id,
        });
      });
      actWrap.append(writePrimaryBtn);

      if (item.can_remove) {
        const rmBtn = el('button', '移出精选', 'ct-btn danger');
        rmBtn.type = 'button';
        rmBtn.addEventListener('click', async () => {
          rmBtn.disabled = true;
          try {
            await api(`/desk/curated-topics/${item.id}`, 'DELETE');
            setStatus(`已将「${item.title.slice(0, 18)}」移出精选话题库`);
            await load();
          } catch (err) {
            setStatus(err.message, true);
            rmBtn.disabled = false;
          }
        });
        actWrap.append(rmBtn);
      }

      foot.append(platMeta, actWrap);
      card.append(foot);
      list.append(card);
    }

    box.append(list);
    return box;
  }

  function render() {
    const root = $('ct-root');
    if (!root) return;
    const preserveSearchFocus = document.activeElement?.classList?.contains('ct-search');
    const cursorStart = preserveSearchFocus ? document.activeElement.selectionStart : null;
    const cursorEnd = preserveSearchFocus ? document.activeElement.selectionEnd : null;

    root.replaceChildren(buildOfficialSection(), buildCuratedListSection());

    if (preserveSearchFocus) {
      const nextInp = root.querySelector('.ct-search');
      if (nextInp) {
        nextInp.focus();
        if (cursorStart !== null && cursorEnd !== null) {
          nextInp.setSelectionRange(cursorStart, cursorEnd);
        }
      }
    }
  }

  function syncView(canViewAdmin) {
    const isCurated = Boolean(canViewAdmin && location.hash === '#curated-topics');
    const panel = $('curated-topics');
    if (panel) panel.hidden = !isCurated;
    $('curated-topics-link')?.setAttribute('aria-current', isCurated ? 'page' : 'false');
    if (isCurated && !active) {
      active = true;
      window.scrollTo(0, 0);
      void load();
    } else if (!isCurated && active) {
      active = false;
    }
    return isCurated;
  }

  function reset() {
    reqSeq++;
    active = false;
    kindFilter = 'all';
    searchQuery = '';
    payload = null;
    officialFormOpen = false;
    manualFormOpen = false;
    if ($('curated-topics')) $('curated-topics').hidden = true;
    $('curated-topics-link')?.setAttribute('aria-current', 'false');
    $('ct-root')?.replaceChildren();
    setStatus('');
  }

  $('ct-refresh-btn')?.addEventListener('click', () => { void load(); });
  $('ct-go-briefing-btn')?.addEventListener('click', () => { location.hash = '#hotspot-workspace'; });

  return { syncView, reset, reload: load };
})();
