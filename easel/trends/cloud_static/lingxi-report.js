'use strict';

const lingxiReport = (() => {
  const pages = {topics: '话题', content: '内容', learnings: '经验总结', ideas: '试做选题'};
  const labels = {
    public: '公共办事版无需企业蓝标',
    review: '先核专业资质',
    blue: '需企业蓝标及保险行业资质',
    conditional: '商业版需蓝标及保险行业资质',
    unknown: '发布资质待核',
  };
  const metrics = ['点赞', '收藏', '评论', '分享'];
  const pageSize = 36;
  const panel = $('lingxi-report-view');
  const body = $('lingxi-report-body');
  const status = $('lingxi-report-status');
  const heading = $('lingxi-report-title');
  const links = [...document.querySelectorAll('[data-lingxi-page]')];
  const cache = new Map();
  const number = new Intl.NumberFormat('zh-CN');
  let current = '';
  let revision = 0;

  function external(url, text) {
    const link = el('a', text);
    link.href = url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    return link;
  }

  function figure(note, description = '') {
    const box = el('figure', undefined, 'lingxi-cover');
    const placeholder = el('div', '原封面暂未取得', 'lingxi-no-cover');
    if (note?.cover) {
      const img = el('img');
      img.loading = 'lazy';
      img.decoding = 'async';
      img.referrerPolicy = 'no-referrer';
      img.alt = description || `${note.title}的原封面`;
      img.addEventListener('error', () => {
        placeholder.textContent = '原封面加载失败';
        img.replaceWith(placeholder);
      }, {once: true});
      img.src = note.cover;
      box.append(img);
    } else {
      box.append(placeholder);
    }
    return box;
  }

  function badge(note) {
    return el('span', note.license || labels[note.gate] || labels.unknown,
      `lingxi-badge lingxi-badge-${note.gate || 'unknown'}`);
  }

  function amounts(note) {
    const list = el('dl', undefined, 'lingxi-metrics');
    for (const metric of metrics) {
      const value = note.metrics?.[metric];
      const pair = el('div');
      pair.append(el('dt', metric), el('dd', value == null ? '—' : typeof value === 'number' ? number.format(value) : value));
      list.append(pair);
    }
    return list;
  }

  function noteCard(note) {
    const card = el('article', undefined, 'surface lingxi-note');
    const details = el('div', undefined, 'lingxi-note-info');
    details.append(el('p', note.source, 'lingxi-meta'));
    const name = el('h3');
    name.append(note.url ? external(note.url, note.title) : document.createTextNode(note.title));
    details.append(name, el('p', note.account || '账号待核', 'lingxi-meta'), badge(note), amounts(note));
    card.append(figure(note), details);
    return card;
  }

  function caseCard(note) {
    const card = el('article', undefined, 'surface lingxi-case');
    const details = el('div', undefined, 'lingxi-case-info');
    details.append(el('p', note.source, 'lingxi-meta'), el('h3', note.title),
      el('p', [note.account, note.kind].filter(Boolean).join(' · '), 'lingxi-meta'), badge(note), amounts(note));
    const reading = el('dl', undefined, 'lingxi-reading');
    for (const [term, text] of [['封面与正文', note.obs], ['表现线索', note.why], ['可以试什么', note.use], ['发布条件', note.condition]]) {
      reading.append(el('dt', term), el('dd', text));
    }
    const refs = el('div', undefined, 'lingxi-references');
    refs.append(external(note.url, '原笔记'));
    for (const [label, url] of note.refs || []) refs.append(external(url, label));
    details.append(reading, refs);
    card.append(figure(note, note.alt), details);
    return card;
  }

  function gallery(notes, controls) {
    const section = el('section', undefined, 'lingxi-section');
    section.append(el('h2', controls.title));
    const coverage = notes.filter(note => note.cover).length;
    section.append(el('p', `原封面已匹配 ${coverage}／${notes.length} 篇。发布标记用于借鉴后的拟稿，原作者认证状态以其主页为准。`));
    const filters = el('div', undefined, 'surface lingxi-filters');
    const search = el('input');
    search.type = 'search';
    search.placeholder = '标题或账号';
    function field(name, input) {
      const label = el('label', name);
      label.append(input);
      filters.append(label);
      return input;
    }
    function select(name, options) {
      const input = el('select');
      for (const [value, label] of options) input.add(new Option(label, value));
      return field(name, input);
    }
    field('搜索明细', search);
    const lane = select('险种', [['', '全部'], ...['医疗险', '重疾险', '意外险'].map(value => [value, value])]);
    const board = controls.boards ? select('原榜', [['', '全部'], ...controls.boards.map(value => [value, value])]) : null;
    const scope = controls.boards ? select('分析范围', [['', '全部'], ['core', '本期保险议题'], ['adjacent', '其余原榜记录']]) : null;
    const order = select('排序', [['', '报告顺序'], ...metrics.map(value => [value, value])]);
    const count = el('p', undefined, 'lingxi-meta');
    count.setAttribute('role', 'status');
    const grid = el('div', undefined, 'lingxi-note-grid');
    const more = el('button', '加载更多笔记', 'quiet');
    more.type = 'button';
    let filtered = [];
    let shown = 0;

    function append() {
      grid.append(...filtered.slice(shown, shown + pageSize).map(noteCard));
      shown = Math.min(shown + pageSize, filtered.length);
      count.textContent = `显示 ${shown}／${filtered.length} 篇`;
      more.hidden = shown >= filtered.length;
      if (!filtered.length) grid.append(el('p', '当前筛选下没有笔记。'));
    }

    function filter() {
      const query = search.value.trim().toLocaleLowerCase();
      filtered = notes.filter(note => `${note.title} ${note.account || ''}`.toLocaleLowerCase().includes(query)
        && (!lane.value || note.lanes.includes(lane.value))
        && (!board?.value || note.boards.includes(board.value))
        && (!scope?.value || note.core === (scope.value === 'core')));
      if (order.value) filtered.sort((a, b) => (b.sortMetrics?.[order.value] ?? b.metrics[order.value] ?? -1)
        - (a.sortMetrics?.[order.value] ?? a.metrics[order.value] ?? -1));
      shown = 0;
      grid.replaceChildren();
      append();
    }

    search.addEventListener('input', filter);
    filters.addEventListener('change', event => { if (event.target !== search) filter(); });
    more.addEventListener('click', append);
    section.append(filters, count, grid, more);
    filter();
    return section;
  }

  function plannedCard(item, isIdea) {
    const card = el('article', undefined, 'surface lingxi-plan');
    if (item.illustrations?.length) {
      const refs = el('div', undefined, 'lingxi-plan-covers');
      for (const note of item.illustrations) {
        const link = external(note.url, '');
        link.append(figure(note), el('span', note.title));
        refs.append(link);
      }
      card.append(refs);
    }
    const copy = el('div', undefined, 'lingxi-plan-copy');
    if (item.stage) copy.append(el('p', item.stage, 'lingxi-meta'));
    const title = el('h2', item.title);
    if (isIdea) title.append(badge(item));
    copy.append(title);
    if (item.evidence) copy.append(el('p', item.evidence, 'lingxi-evidence'));
    copy.append(el('p', item.action));
    if (item.condition) copy.append(el('p', item.condition));
    if (item.test) copy.append(el('p', item.test));
    if (item.refs?.length) {
      const refs = el('div', undefined, 'lingxi-references');
      for (const [label, url] of item.refs) refs.append(external(url, label));
      copy.append(refs);
    }
    card.append(copy);
    return card;
  }

  function render(data) {
    $('lingxi-report-edition').textContent = `灵犀报告 · ${data.date}`;
    $('lingxi-report-intro').textContent = data.intro;
    const sections = [];
    if (data.analysis) {
      const analysis = el('div', undefined, 'lingxi-analysis');
      // This markup is an editorial artifact bundled with the server. Note and account fields use text nodes.
      analysis.innerHTML = data.analysis;
      if (data.topic_previews) {
        const previews = new Map(data.topic_previews.map(note => [`${note.lanes[0]}\n${note.title}`, note]));
        for (const row of analysis.querySelectorAll('.topic-rankings tbody tr')) {
          const topic = row.cells[2];
          const note = previews.get(`${row.cells[0].textContent}\n${topic.textContent}`);
          if (note) {
            const link = external(note.url, '');
            link.title = '打开该话题的封面示例原笔记';
            link.className = 'lingxi-topic-preview';
            link.append(figure(note, `#${note.title} 的代表笔记封面`));
            topic.prepend(link);
          }
        }
      }
      sections.push(analysis);
    }
    if (data.cases?.length) {
      const selection = el('section', undefined, 'lingxi-section');
      selection.append(el('h2', '原封面精读'), ...data.cases.map(caseCard));
      sections.push(selection);
    }
    if (data.notes) sections.push(gallery(data.notes, data.controls));
    if (data.plans) {
      const plans = el('div', undefined, 'lingxi-plans');
      plans.append(...data.plans.map(item => plannedCard(item, current === 'ideas')));
      sections.push(plans);
    }
    body.replaceChildren(...sections);
    status.hidden = true;
  }

  async function load(page) {
    const request = ++revision;
    status.replaceChildren(document.createTextNode('正在读取灵犀报告…'));
    status.hidden = false;
    try {
      const data = cache.get(page) || await api(`/desk/lingxi-report/${page}`);
      if (request !== revision) return;
      cache.set(page, data);
      render(data);
    } catch (error) {
      if (request !== revision) return;
      const retry = el('button', '重试', 'quiet');
      retry.type = 'button';
      retry.addEventListener('click', () => { void load(page); });
      status.replaceChildren(document.createTextNode(`${error.message} `), retry);
    }
  }

  function syncView(signedIn) {
    const match = signedIn && /^#lingxi-report(?:\/(topics|content|learnings|ideas))?$/.exec(location.hash);
    const page = match ? match[1] || 'topics' : '';
    panel.hidden = !page;
    for (const link of links) link.setAttribute('aria-current', link.dataset.lingxiPage === page ? 'page' : 'false');
    if (page === current) return Boolean(page);
    revision++;
    current = page;
    body.replaceChildren();
    if (!page) return false;
    $('lingxi-menu').open = true;
    heading.textContent = pages[page];
    $('lingxi-report-edition').textContent = '灵犀报告';
    $('lingxi-report-intro').textContent = '';
    heading.focus({preventScroll: true});
    window.scrollTo(0, 0);
    void load(page);
    return true;
  }

  function reset() {
    syncView(false);
    cache.clear();
    status.hidden = true;
  }

  return {syncView, reset};
})();
