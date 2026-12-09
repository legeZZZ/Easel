import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchTrendEvents, trendMarkdownUrl } from '../lib/api';

type Snapshot = Awaited<ReturnType<typeof fetchTrendEvents>>;
type ReadMode = Parameters<typeof fetchTrendEvents>[0];
const STATUS: Record<string, string> = { fresh: '近期数据', stale: '榜单过期', error: '采集失败', pending: '待采集' };

function localTime(value: number) {
  return new Date(value * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
}

export default function TrendEvents() {
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [error, setError] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const requestId = useRef(0);
  const local = ['localhost', '127.0.0.1'].includes(window.location.hostname);
  const invalidate = useCallback(() => { requestId.current++; }, []);

  const load = useCallback(async (mode: ReadMode) => {
    const id = ++requestId.current;
    try {
      const next = await fetchTrendEvents(mode);
      if (requestId.current === id) {
        setSnapshot(next);
        setError('');
      }
    } catch (failure) {
      if (requestId.current === id) {
        setSnapshot(undefined);
        setError(failure instanceof Error ? failure.message : '读取实时热点失败');
      }
    }
  }, []);

  useEffect(() => {
    let mounted = true;
    const update = () => {
      if (document.visibilityState === 'visible') void load(local ? 'auto' : 'read');
    };
    void load('read').then(() => { if (mounted && local) update(); });
    const timer = window.setInterval(update, 60000);
    document.addEventListener('visibilitychange', update);
    return () => {
      mounted = false;
      invalidate();
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', update);
    };
  }, [invalidate, load, local]);

  const refresh = async () => {
    setRefreshing(true);
    await load(local ? 'refresh' : 'read');
    setRefreshing(false);
  };

  return <section className="trend-events" aria-labelledby="trend-events-title" aria-busy={refreshing}>
    <div className="trend-events-head">
      <div>
        <h2 id="trend-events-title">实时热点</h2>
        {snapshot?.checked_at && <p>最近检查 {localTime(snapshot.checked_at)} · {snapshot.fresh_sources}/{snapshot.sources.length} 个榜单有近期数据</p>}
      </div>
      <div className="trend-live-actions">
        {snapshot && <a className="btn btn-sm" href={trendMarkdownUrl}>下载 Markdown</a>}
        <button className="btn btn-sm" disabled={refreshing} onClick={() => { void refresh(); }}>{refreshing ? '刷新中…' : '刷新热榜'}</button>
      </div>
    </div>
    {error && <div className="notice-error" role="status">{error}</div>}
    {!!snapshot?.sources.length && <ul className="trend-events-sources" aria-label="榜单数据状态">
      {snapshot.sources.map(source => <li key={source.id} data-status={source.status} title={source.error || undefined}>
        <strong>{source.label}</strong>
        {source.data_at && <span>{source.time_basis === 'collected' ? '采集' : '榜单'} {localTime(source.data_at)}</span>}
        {source.status !== 'fresh' && <span>{STATUS[source.status]}</span>}
      </li>)}
    </ul>}
    {!snapshot && !error && <p className="trend-events-empty" role="status">正在读取最新热榜…</p>}
    {snapshot && !snapshot.events.length && <p className="trend-events-empty" role="status">
      {snapshot.checked_at ? `近 ${Math.round(snapshot.freshness_seconds / 60)} 分钟暂无可用榜单` : '正在等待首次采集'}
    </p>}
    {!!snapshot?.events.length && <ol className="trend-live-list" aria-label="当前热点排行">
      {snapshot.events.slice(0, expanded ? 30 : 10).map((event, index) => <li key={event.id}>
        <span className="trend-live-rank" aria-hidden="true">{index + 1}</span>
        <div className="trend-live-content">
          <h3>{event.title}</h3>
          <div className="trend-live-evidence">
            {event.source_count > 1 && <span className="trend-live-shared">{event.source_count} 平台在榜</span>}
            {event.signals.map((signal, signalIndex) => {
              const label = `${signal.label}${signal.rank ? ` 第 ${signal.rank} 名` : ''}${signal.rank_gain ? ` ↑${signal.rank_gain}` : ''}`;
              return signal.url
                ? <a key={`${signal.id}:${signalIndex}`} href={signal.url} target="_blank" rel="noreferrer" title={signal.title}>{label}</a>
                : <span key={`${signal.id}:${signalIndex}`}>{label}</span>;
            })}
          </div>
        </div>
      </li>)}
    </ol>}
    {snapshot && snapshot.events.length > 10 && <button className="btn btn-sm" aria-expanded={expanded}
      onClick={() => setExpanded(!expanded)}>{expanded ? '收起' : `查看前 ${snapshot.events.length} 条`}</button>}
  </section>;
}
