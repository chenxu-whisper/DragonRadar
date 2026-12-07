import { useEffect, useId, useState, type ReactNode } from 'react';
import { configuredSources, type Source } from './config';
import { beijingDate, monitoringContext } from './context';
import { directions, eventTypes, scopes } from './client';
import { Clock, directionLabels, EventResults, FlashItems, OverseasCards, PopularityItems, publisherLabels, scopeLabels, typeLabels } from './Display';
import { useMonitoring, type Selection } from './useMonitoring';
import type { Filters, Kind, Publisher } from './types';
import './monitoring.css';

const configured = configuredSources();
function useLatestMode(date: string) {
  const [latest, setLatest] = useState(false);
  useEffect(() => {
    if (!latest) return;
    const today = beijingDate(new Date());
    if (date !== today) { setLatest(false); return; }
    const expires = Date.parse(`${today}T00:00:00+08:00`) + 86400000;
    const expire = () => { if (Date.now() >= expires) setLatest(false); };
    const timer = setTimeout(expire, Math.max(0, expires - Date.now()));
    document.addEventListener('visibilitychange', expire);
    window.addEventListener('online', expire);
    return () => {
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', expire);
      window.removeEventListener('online', expire);
    };
  }, [date, latest]);
  return [latest, setLatest] as const;
}
function SourceTabs({ sources, title, children }: { sources: Source[]; title: string; children: (source: Source | null) => ReactNode }) {
  const [index, setIndex] = useState(0);
  const id = useId();
  const source = sources[index] ?? null;
  return <>
    {sources.length > 0 && <div role="tablist" aria-label={`${title}来源`} className="monitoring-tabs">
      {sources.map((item, position) => <button key={`${item.source_id}:${item.ranking_id ?? item.publisher ?? ''}`} type="button" role="tab"
        id={`${id}-tab-${position}`} aria-controls={`${id}-panel`} aria-selected={index === position} tabIndex={index === position ? 0 : -1}
        onClick={() => setIndex(position)} onKeyDown={event => {
          if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
          event.preventDefault();
          const next = event.key === 'Home' ? 0 : event.key === 'End' ? sources.length - 1
            : (index + (event.key === 'ArrowRight' ? 1 : -1) + sources.length) % sources.length;
          setIndex(next);
          document.getElementById(`${id}-tab-${next}`)?.focus();
        }}>{item.label}</button>)}
    </div>}
    <div role={source ? 'tabpanel' : undefined} id={`${id}-panel`} aria-labelledby={source ? `${id}-tab-${index}` : undefined} tabIndex={source ? 0 : undefined}>
      {children(source)}
    </div>
  </>;
}
function Mode({ selection, latest, setLatest }: { selection: Selection; latest: boolean; setLatest: (value: boolean) => void }) {
  const today = selection.date === beijingDate(new Date());
  return <div className="monitoring-mode">
    <p>独立监测归档 · 顶部发布快照保持不变</p>
    <label><input type="checkbox" checked={latest && today} disabled={!today || !selection.publicationAsOf}
      onChange={event => setLatest(event.target.checked)} />读取最新监测（仅当前日期）</label>
    <p className="muted">{latest && today
      ? '快讯 / 热榜 / 异动每 30 秒，海外指数每 300 秒；隐藏或离线暂停。分页期间固定归档。'
      : `历史模式：截止 ${selection.publicationAsOf ?? '未知，未发起请求'}，固定监测归档；不混入今日数据。`}</p>
    {configured.error && <p role="alert">{configured.error}</p>}
  </div>;
}
function EventFilters({ apply }: { apply: (filters: Filters) => void }) {
  return <form className="monitoring-filters" aria-label="异动筛选" onSubmit={event => {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const value = (key: string) => String(fields.get(key) ?? '').trim();
    apply({
      ...(value('scope') ? { scope: value('scope') as Filters['scope'] } : {}),
      ...(value('security_id') ? { security_id: value('security_id') } : {}),
      ...(value('sector_id') ? { sector_id: value('sector_id') } : {}),
      ...(value('event_type') ? { event_type: value('event_type') as Filters['event_type'] } : {}),
      ...(value('direction') ? { direction: value('direction') as Filters['direction'] } : {}),
    });
  }}>
    <label>范围<select aria-label="范围" name="scope"><option value="">全部范围</option>{scopes.map(value => <option key={value} value={value}>{scopeLabels[value]}</option>)}</select></label>
    <label>证券标识<input aria-label="证券标识" name="security_id" maxLength={200} /></label>
    <label>板块标识<input aria-label="板块标识" name="sector_id" maxLength={200} /></label>
    <label>异动类型<select aria-label="异动类型" name="event_type"><option value="">全部类型</option>{eventTypes.map(value => <option key={value} value={value}>{typeLabels[value]}</option>)}</select></label>
    <label>方向<select aria-label="方向" name="direction"><option value="">全部方向</option>{directions.map(value => <option key={value} value={value}>{directionLabels[value]}</option>)}</select></label>
    <button type="submit">应用异动筛选</button>
    <button type="reset" onClick={() => apply({})}>清除异动筛选</button>
  </form>;
}
function Stream({ kind, source, selection, latest, filters = {}, publisher }: {
  kind: Kind; source: Source | null; selection: Selection; latest: boolean; filters?: Filters; publisher?: Publisher;
}) {
  const context = monitoringContext(selection.date, selection.publicationAsOf, latest);
  const resource = useMonitoring(source ? { kind, source_id: source.source_id, page_size: 50,
    ...(source.ranking_id ? { ranking_id: source.ranking_id } : {}), ...(publisher ? { publisher } : {}), ...filters } : null, selection, latest);
  const data = resource.response?.data;
  const asOf = resource.asOf ?? context?.as_of ?? '';
  const freshnessAsOf = resource.freshnessAsOf ?? asOf;
  const stale = Boolean(data && Date.parse(freshnessAsOf) - Date.parse(data.cutoff) > (kind === 'overseas' ? 300000 : 30000));
  return <>
    {!source ? <p className="notice">未配置授权来源，监测不可用。不推测供应商，不填充默认数据。</p>
      : !context ? <p className="notice">发布截止时间未知，监测不可用；不会回退到今日。</p>
      : <>
        <p className="muted">来源 {source.label} · {source.source_id}{source.ranking_id ? ` · 榜单 ${source.ranking_id}` : ''}</p>
        {resource.paused && <p role="status">页面隐藏或离线，监测读取已暂停。</p>}
        {resource.loading && <p role="status">正在读取监测归档…</p>}
        {resource.error && <p role="alert">{resource.error} {context.live ? '按退避间隔重试。' : '请使用页面刷新重试。'}</p>}
        {resource.response?.data === null && <p className="notice">当前截止时间无可用归档（input_unavailable），不解释为零。</p>}
      </>}
    {data && <>
      <p className={`monitoring-freshness${stale ? ' notice' : ''}`}>
        {data.complete ? '输入完整' : `输入不完整 · ${data.unavailable_reason}`} · {stale ? '归档已旧' : '归档在刷新间隔内'}（不代表供应商在线）
      </p>
      <p className="muted">截止 <Clock value={data.cutoff} /> · 入库 <Clock value={data.ingested_at} /></p>
      <details><summary>归档身份与读取时点</summary><p>归档 {data.batch_id}</p><p>来源批次 {data.source_batch_id}</p><p>读取截止 {asOf}</p></details>
    </>}
    {kind === 'overseas' && <OverseasCards items={data?.items.filter(item => item.record_type === 'overseas') ?? []} asOf={freshnessAsOf} />}
    {kind === 'popularity' && data && <>
      <p>来源独立 Top 50 · 已归档 {data.total}/50 · 不跨来源合并热度、不补齐缺失名次。</p>
      <PopularityItems items={data.items.filter(item => item.record_type === 'popularity')} />
    </>}
    {kind === 'flash' && data && <FlashItems items={data.items.filter(item => item.record_type === 'flash')} />}
    {kind === 'events' && <EventResults items={data?.items.filter(item => item.record_type === 'events') ?? []}
      stats={data?.stats ?? null} selection={selection} />}
    {data && data.total === 0 && <p className="empty">{data.complete ? '当前归档筛选集为空。' : '当前归档未列记录，输入不完整，不能解释为没有事件。'}</p>}
    {data && data.total > 50 && <nav aria-label={`${kind}监测分页`} className="toolbar">
      <button type="button" disabled={resource.page === 1} onClick={() => resource.changePage(resource.page - 1)}>上一页</button>
      <span>第 {resource.page} 页 · 共 {data.total} 条 · 翻页固定归档</span>
      <button type="button" disabled={resource.page * data.page_size >= data.total} onClick={() => resource.changePage(resource.page + 1)}>下一页</button>
    </nav>}
  </>;
}
export function MonitoringOverview(selection: Selection) {
  const [latest, setLatest] = useLatestMode(selection.date);
  const [filters, setFilters] = useState<Filters>({});
  return <section className="monitoring-workbench" aria-label="市场监测">
    <h2>市场监测</h2><Mode selection={selection} latest={latest} setLatest={setLatest} />
    <section aria-label="海外五指数" className="monitoring-section"><h3>海外五指数</h3>
      <p className="muted">各市场独立交易日期、时区与币种；休市或节假日不等于数据源中断。</p>
      <SourceTabs sources={configured.sources.overseas} title="海外指数">{source =>
        <Stream kind="overseas" source={source} selection={selection} latest={latest} />}</SourceTabs>
    </section>
    <section aria-label="市场异动" className="monitoring-section"><h3>市场异动</h3>
      <EventFilters apply={setFilters} />
      <SourceTabs sources={configured.sources.events} title="异动">{source =>
        <Stream kind="events" source={source} selection={selection} latest={latest} filters={filters} />}</SourceTabs>
    </section>
  </section>;
}
export function MonitoringNews(selection: Selection) {
  const [latest, setLatest] = useLatestMode(selection.date);
  return <section className="monitoring-workbench" aria-label="消息监测">
    <h2>消息监测</h2><Mode selection={selection} latest={latest} setLatest={setLatest} />
    <section aria-label="来源热榜" className="monitoring-section"><h3>来源热榜</h3>
      <SourceTabs sources={configured.sources.popularity} title="热榜">{source =>
        <Stream kind="popularity" source={source} selection={selection} latest={latest} />}</SourceTabs>
    </section>
    <div className="monitoring-flashes">{(['cls', 'jin10'] as const).map(publisher =>
      <section key={publisher} aria-label={`${publisherLabels[publisher]}快讯`} className="monitoring-section">
        <h3>{publisherLabels[publisher]}快讯</h3><p className="muted">归档截止前 24 小时 · 不跨来源去重</p>
        <SourceTabs sources={configured.sources.flash.filter(source => source.publisher === publisher)} title={publisherLabels[publisher]}>{source =>
          <Stream kind="flash" publisher={publisher} source={source} selection={selection} latest={latest} />}</SourceTabs>
      </section>)}</div>
  </section>;
}
