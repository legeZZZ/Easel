const fields = {
  impressions: 'imp_count',
  views: 'read_count',
  cover_click_rate: 'coverClickRate',
  likes: 'like_count',
  comments: 'comment_count',
  favorites: 'fav_count',
  followers_gained: 'increase_fans_count',
  shares: 'share_count',
  average_view_seconds: 'view_time_avg',
  danmaku: 'danmaku_count',
};
const isID = value => typeof value === 'string' && /^[a-f0-9]{24}$/.test(value);

function metric(value, key) {
  if (typeof value !== 'number' && typeof value !== 'string') return null;
  const raw = String(value).trim();
  if (!/^\d+(?:\.\d+)?%?$/.test(raw)) return null;
  if (raw.endsWith('%') && key !== 'cover_click_rate') return null;
  const number = raw.endsWith('%') ? Number(raw.slice(0, -1)) / 100 : Number(raw);
  if (!Number.isFinite(number) || number < 0) return null;
  if (key === 'cover_click_rate') return number <= 1 ? number : null;
  if (key === 'average_view_seconds') return number;
  return Number.isSafeInteger(number) && number <= 1e12 ? number : null;
}

function timestamp(value) {
  if (typeof value !== 'number' && typeof value !== 'string') return null;
  if (typeof value === 'number' || /^\d+$/.test(value)) {
    value = Number(value);
    value = value < 1e11 ? value * 1000 : value;
  }
  const time = new Date(value);
  return Number.isFinite(time.getTime()) ? time.toISOString() : null;
}

function coverURL(value, platform) {
  if (typeof value !== 'string' || value.length > 4096) return null;
  try {
    const url = new URL(value);
    if (['https:', 'http:'].includes(url.protocol) && (platform === 'douyin' ? ['.douyinpic.com', '.douyincdn.com', '.byteimg.com', '.ibytedtos.com', '.bytedance.com'].some(suffix => url.hostname.endsWith(suffix)) : url.hostname.endsWith('.xhscdn.com')) &&
        !url.username && !url.password) return url.href;
  } catch { /* Some responses omit a usable cover. */ }
  return null;
}

const numericWork = /^[1-9]\d{0,29}$/;

// The existing workbench accepts at most 30 decimal digits. Keep original numeric
// IDs, and put opaque WeChat IDs in a deterministic range above uint64.
async function channelsWorkId(value) {
  if (typeof value !== 'string') return null;
  const id = value.trim();
  if (numericWork.test(id)) return id;
  if (!id || id.length > 1024 || /^(?:0+|undefined|null|nan|true|false)$/i.test(id) ||
      !/^[A-Za-z0-9_.@+%:~\/=-]+$/.test(id) || id.includes('://') || !/[A-Za-z0-9]/.test(id)) return null;
  const bytes = new TextEncoder().encode('wechat_channels:objectId:' + id);
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  let number = 0n;
  for (const byte of digest.slice(0, 12)) number = (number << 8n) | BigInt(byte);
  return '9' + number.toString().padStart(29, '0');
}

function channelsTime(value) {
  if (typeof value !== 'string' && typeof value !== 'number') return null;
  let raw = String(value).trim();
  if (/^\d{10}(?:\.\d+)?$/.test(raw)) raw = Math.round(Number(raw) * 1000);
  else if (/^\d{13}(?:\d{3}|\d{6})?$/.test(raw)) raw = Number(raw.slice(0, 13));
  else if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(raw)) {
    raw = raw.replace(' ', 'T') + '+08:00';
  } else if (!/^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d\d:\d\d)$/.test(raw)) return null;
  return timestamp(raw);
}

export async function uploadBatch(snapshot) {
  if (snapshot?.platform !== 'wechat_channels' || !snapshot.list?.rows?.length) return pageBatch(snapshot);
  let badId = 0, badTime = 0, mapped = 0;
  const rows = await Promise.all(snapshot.list.rows.map(async row => {
    const id = await channelsWorkId(row?.id);
    const published = channelsTime(row?.post_time);
    if (!id) badId++;
    if (!published) badTime++;
    if (!id || !published) return null;
    if (id !== row.id.trim()) mapped++;
    return {...row, id, published};
  }));
  const valid = rows.filter(Boolean);
  const warnings = [];
  if (valid.length !== rows.length) {
    const message = '跳过 ' + (rows.length - valid.length) + ' 条作品（ID 异常 ' + badId + '，发布时间异常 ' + badTime + '）';
    if (!valid.length) throw new Error(message + '，本次未上传。' + (badId ? '[WX-id]' : '[WX-time]'));
    warnings.push(message);
  }
  if (mapped) warnings.push(mapped + ' 条视频号作品使用内部数字标识');
  const batch = pageBatch({...snapshot, list: {...snapshot.list, rows: valid}});
  batch.warnings = warnings;
  return batch;
}

export function pageBatch(snapshot) {
  const platform = snapshot?.platform || 'xiaohongshu';
  if (!['xiaohongshu', 'douyin', 'wechat_channels'].includes(platform)) throw new Error('不支持的采集平台');
  const channels = platform === 'wechat_channels';
  const validId = platform !== 'xiaohongshu' ? value => typeof value === 'string' && numericWork.test(value) : isID;
  const list = snapshot?.list;
  if (!list?.success || !(channels ? typeof snapshot.accountId === 'string' && /^[\w.-][\w.@-]{0,119}$/.test(snapshot.accountId) : validId(snapshot.accountId))) throw new Error('页面尚无可上传的报文，请刷新当前采集页面');
  const captured = timestamp(list.captured_at);
  if (!captured || !Array.isArray(list.rows) || !list.rows.length) throw new Error('当前页没有可上传的作品');
  const unique = new Map();
  for (const row of list.rows) {
    if (!row || !validId(row.id)) continue;
    const published = timestamp(channels ? row.published ?? row.post_time : row.post_time);
    if (!published) continue;
    const metrics = {};
    const raw = {};
    for (const [key, field] of Object.entries(fields)) {
      metrics[key] = metric(row[field], key);
      raw[key] = ['number', 'string'].includes(typeof row[field]) ? String(row[field]).slice(0, 80) : null;
    }
    unique.set(row.id, {
      ...(channels ? {recommends: metric(row.recommend_count, 'recommends')} : {}),
      note_id: row.id, title: platform === 'douyin'
        ? Array.from(String(row.title ?? '')).slice(0, 20).join('')
        : String(row.title ?? '').slice(0, 500),
      published_at: published,
      published_text: String(row.post_time).slice(0, 100), captured_at: captured, cover_url: channels ? null : coverURL(row.cover_url, platform),
      note_type: [1, 2].includes(row.type) ? row.type : null, metrics, raw_metrics: raw,
      public_url: null, visibility: (channels ? row.visibility !== 'unknown' : platform === 'douyin' && row.visibility === 'owner_only') ? 'owner_only' : 'unknown', link_status: 'missing', link_captured_at: null,
    });
  }
  const notes = [...unique.values()];
  if (!notes.length) throw new Error('当前报文没有带有效 ID 和发布时间的作品');
  const page = Number.isSafeInteger(list.meta?.page_num) && list.meta.page_num > 0 ? list.meta.page_num : 1;
  return {
    schema_version: '1.0', batch_id: snapshot.batchId, platform,
    source: 'creator_existing_page_response', account_id: snapshot.accountId,
    ...(platform === 'douyin' ? {account_profile_id: snapshot.accountProfileId || null} : {}),
    started_at: captured, finished_at: captured,
    scope: {
      type: 'loaded_page', note_type: 'current_filter', published_from: null, published_to: null,
      platform_notice: '仅记录当前页已返回的笔记数据',
    },
    completeness: {
      rows_complete: false, expected_total: Number.isSafeInteger(list.total) && list.total >= 0 ? list.total : null,
      collected_total: notes.length, pages: [{page, count: notes.length, captured_at: captured}],
      links_complete: false, missing_link_ids: notes.map(note => note.note_id), owner_only_ids: notes.filter(note => note.visibility === 'owner_only').map(note => note.note_id),
      missing_field_ids: notes.filter(note => !note.cover_url || Object.values(note.metrics).includes(null)).map(note => note.note_id),
      link_access_verified: false, complete: false,
    },
    notes, warnings: [],
  };
}
