import Decimal from 'decimal.js';
import { TableScroll } from '../../components/Common';
import { regulationLink } from './context';
import { SERIES, type Archive, type Flash, type Overseas, type Popularity, type UnusualEvent } from './types';

const Exact = Decimal.clone({ precision: 96 });
export const publisherLabels = { cls: '财联社', jin10: '金十' };
export const scopeLabels = { stock: '个股', sector: '板块', market: '市场' };
export const typeLabels = { rapid_rise: '快速拉升', rapid_fall: '快速下跌', volume: '放量', seal: '封板', break: '开板', large_order: '大单' };
export const directionLabels = { buy: '买入方向', sell: '卖出方向', neutral: '中性' };
const names = { DJI: '道琼斯', IXIC: '纳斯达克', SPX: '标普 500', N225: '日经 225', KOSPI: '韩国综合' };
const statusLabels = { open: '交易中', closed: '休市', holiday: '节假日', halted: '暂停交易', unavailable: '数据源不可用' };
export function Clock({ value }: { value: string }) {
  return <time dateTime={value}>{value.replace('T', ' ').replace(/\+00:00$|Z$/, '')} UTC</time>;
}
function RowClocks({ item }: { item: Flash | Overseas | Popularity | UnusualEvent }) {
  return <details className="monitoring-clocks"><summary>观测时钟与版本</summary>
    <p>发布 <Clock value={item.published_at} /></p>
    <p>抓取 <Clock value={item.fetched_at} /></p>
    <p>首次可用 <Clock value={item.first_available_at} /></p>
    <p>来源版本 {item.source_version} · 修订 {item.revision} · {item.provenance === 'retrospective' ? '回溯输入' : '当时输入'}</p>
  </details>;
}
function Sparkline({ item }: { item: Overseas }) {
  const values = item.sparkline.map(point => new Exact(point.price));
  const low = Exact.min(...values), high = Exact.max(...values), spread = high.minus(low);
  const points = values.map((value, index) =>
    `${index * 180 / Math.max(values.length - 1, 1)},${spread.isZero() ? 20 : 36 - value.minus(low).div(spread).times(32).toNumber()}`).join(' ');
  return <>
    <svg viewBox="0 0 180 40" aria-hidden="true" className="monitoring-sparkline">
      {values.length === 1 ? <circle cx="90" cy="20" r="2.5" fill="currentColor" />
        : <polyline points={points} fill="none" stroke="currentColor" strokeWidth="2" />}
    </svg>
    <details><summary>查看 {item.series} 走势精确数据</summary>
    <TableScroll label={`${item.series} 走势数据横向滚动`}><table aria-label={`${item.series} 走势数据`}>
      <thead><tr><th>时间（UTC）</th><th>指数点</th></tr></thead>
      <tbody>{item.sparkline.map(point => <tr key={point.at}><td><Clock value={point.at} /></td><td>{point.price}</td></tr>)}</tbody>
    </table></TableScroll>
    </details>
  </>;
}
export function OverseasCards({ items, asOf }: { items: Overseas[]; asOf: string }) {
  return <div className="monitoring-overseas">{SERIES.map(series => {
    const item = items.find(row => row.series === series);
    const change = item?.change_ratio == null ? null : new Exact(item.change_ratio).times(100);
    const stale = item?.market_status === 'open' && Date.parse(asOf) - Date.parse(item.published_at) > 300000;
    return <article key={series} aria-label={`${names[series]} ${series}`}>
      <h3>{names[series]} <small>{series}</small></h3>
      {!item ? <p className="muted">未提供观测</p> : <>
        <p className="monitoring-price">{item.price ?? '不可用'}</p>
        <p className={change?.isPositive() ? 'positive' : change?.isNegative() ? 'negative' : ''}>
          {change === null ? '涨跌幅未知' : `${change.gt(0) ? '+' : ''}${change.toFixed(2)}%`}
        </p>
        <p>{statusLabels[item.market_status]}{stale ? ' · 观测已旧' : ''}</p>
        {item.unavailable_reason && <p className="notice">{item.unavailable_reason}</p>}
        <p>{item.local_date} · {item.timezone}</p>
        <p>{item.currency} · {item.price_basis === 'price_index' ? '价格指数' : '全收益指数'} · 指数点</p>
        <p>发布 <Clock value={item.published_at} /></p>
        <RowClocks item={item} />
        <details><summary>原始数值口径</summary>
          <p>涨跌比率（小数）{item.change_ratio ?? '未知'}</p>
          <p>前收 {item.previous_close ?? '未知'} · 开盘 {item.open ?? '未知'}</p>
          <p>最高 {item.high ?? '未知'} · 最低 {item.low ?? '未知'}</p>
        </details>
        {item.sparkline.length > 0 ? <Sparkline item={item} /> : <small>未提供走势</small>}
      </>}
    </article>;
  })}</div>;
}
export function PopularityItems({ items }: { items: Popularity[] }) {
  return <TableScroll label="来源热榜横向滚动"><table aria-label="来源热榜 Top 50">
    <thead><tr><th>名次</th><th>标的</th><th>热度 / 来源单位</th><th>发布 / 证据</th></tr></thead>
    <tbody>{items.map(item => <tr key={item.record_id}>
      <td>{item.rank}</td><th>{item.subject_id}</th><td>{item.heat ?? '未知'}<small>{item.heat_unit}</small></td>
      <td><Clock value={item.published_at} /><RowClocks item={item} /></td>
    </tr>)}</tbody>
  </table></TableScroll>;
}
export function FlashItems({ items }: { items: Flash[] }) {
  return <ol className="monitoring-timeline">{items.map(item => <li key={item.record_id}>
    <p className="eyebrow">{publisherLabels[item.publisher]} · 发布 <Clock value={item.published_at} /></p>
    <h4><a href={item.url} target="_blank" rel="noreferrer">{item.title}</a></h4>
    <p>抓取 <Clock value={item.fetched_at} /></p><p>首次可用 <Clock value={item.first_available_at} /></p>
    <p className="muted">版本 {item.source_version} · 修订 {item.revision}</p>
    {item.content !== null ? <details><summary>授权正文</summary><p className="monitoring-content">{item.content}</p></details>
      : <p className="muted">未提供授权正文，仅展示标题与来源链接。</p>}
  </li>)}</ol>;
}
export function EventResults({ items, stats, selection }: {
  items: UnusualEvent[]; stats: Archive['stats']; selection: { snapshot: string; date: string };
}) {
  return <>
    <p className="notice">观察记录，不是正式监管事实；方向为规则观测标签，不是交易指令。</p>
    <dl className="monitoring-stats" aria-label="完整筛选集异动统计">
      {([['total', '全部异动'], ['buy', '买入方向'], ['sell', '卖出方向'], ['seal_break', '封板 / 开板']] as const).map(([key, label]) =>
        <div key={key}><dt>{label}</dt><dd>{stats?.[key] ?? '未知'}</dd></div>)}
    </dl>
    <p className="muted">统计口径：同批次、同截止时间、同筛选的完整筛选集，不是当前页条数。</p>
    <ol className="monitoring-timeline">{items.map(item => <li key={item.record_id}>
      <h4>{typeLabels[item.event_type]} · {scopeLabels[item.scope]} · {item.security_id ?? item.sector_id ?? '全市场'}</h4>
      <p>{directionLabels[item.direction]} · 观测值 {item.value} / 阈值 {item.threshold} · {item.unit}</p>
      <p>规则版本 {item.rule_version} · 发布 <Clock value={item.published_at} /></p>
      {item.sector_id && <p>板块 {item.sector_id}</p>}
      <RowClocks item={item} />
      {item.security_id && <a href={regulationLink(selection, item.security_id)}>查看 {item.security_id} 的独立监管证据</a>}
    </li>)}</ol>
  </>;
}
