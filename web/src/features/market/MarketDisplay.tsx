import { useEffect, useMemo } from 'react';
import { ResourceStatus, shouldHandleSpaClick } from '../../components/Common';
import { useResource } from '../../hooks/useResource';
import {
  ladderSummaryPath, publicationLink, validateLadderSummary,
  type Coverage, type LadderSummary, type PublicationSelection, type SectorColumns,
} from './model';
import './market.css';

export function CoverageText({ coverage }: { coverage: Coverage }) {
  return <span>有效 {coverage.valid}/{coverage.expected} · 排除 {coverage.excluded} · 缺失 {coverage.missing}</span>;
}
export function MarketColumns({ columns, selection, onTopic }: {
  columns: SectorColumns | null; selection: PublicationSelection;
  onTopic?: (sector: string, trigger: HTMLElement) => void;
}) {
  return <div className="market-v21-columns" aria-label="题材领涨领跌">
    {(['gainers', 'losers'] as const).map(side => <section key={side} aria-label={side === 'gainers' ? '领涨题材' : '领跌题材'}>
      <h3>{side === 'gainers' ? '领涨题材' : '领跌题材'} <small>TOP 10</small></h3>
      {columns === null ? <p className="muted">归档不可用；不从旧排行推断此列。</p>
        : columns[side].length === 0 ? <p className="empty">{side === 'gainers' ? '暂无正收益题材' : '暂无负收益题材'}</p>
          : <ol>{columns[side].map(item => <li key={item.sector_id}>
            <a href={publicationLink(selection, { sector: item.sector_id })} onClick={event => {
              if (onTopic && shouldHandleSpaClick(event)) {
                event.preventDefault(); onTopic(item.sector_id, event.currentTarget);
              }
            }}>
              <span>{item.name || item.sector_id}<small>{item.sector_id}</small></span>
              <strong className={side === 'gainers' ? 'positive' : 'negative'}>
                {item.change_ratio > 0 ? '+' : ''}{(item.change_ratio * 100).toFixed(2)}%
              </strong>
            </a>
          </li>)}</ol>}
    </section>)}
  </div>;
}

export type LadderBucket = LadderSummary['buckets'][number];
export function LadderSummaryView({ data, selection, open, selectedBoards, onFilter }: {
  data: LadderSummary | null; selection: PublicationSelection;
  open?: (id: string, sector: string | undefined, trigger: HTMLElement) => void;
  selectedBoards?: number;
  onFilter?: (bucket: LadderBucket | null) => void;
}) {
  if (!data) return <p className="muted">梯队摘要归档不可用；旧快照不重算，不以当前页作为分母。</p>;
  return <>
    <p className="muted">{selection.date} · 发布 {selection.snapshot} · {selection.sector || '全市场'} · {data.rule_version}</p>
    <p><CoverageText coverage={data.coverage} /> · {data.denominator === null
      ? `完整分母未知；已观察涨停 ${data.observed_limit_up_count} 家`
      : `完整涨停池 ${data.denominator} 家`}</p>
    {data.reason && <p className="muted">{data.reason === 'no_limit_up_members' ? '完整池中无涨停成员，比率不适用。' : '成员覆盖不完整，比率不可用。'} <code>{data.reason}</code></p>}
    {onFilter && <button type="button" disabled={selectedBoards === undefined} onClick={() => onFilter(null)}>清除档位筛选</button>}
    <div className="market-v21-ladder" aria-label="连板分布摘要">
      {data.buckets.map(bucket => <div key={bucket.boards} className="market-v21-bucket">
        {onFilter && <button type="button" aria-label={`筛选${bucket.at_least ? '5板及以上' : `${bucket.boards}板`}`}
          aria-pressed={selectedBoards === bucket.boards} onClick={() => onFilter(selectedBoards === bucket.boards ? null : bucket)}>
          {bucket.at_least ? '5板及以上' : `${bucket.boards}板`} · {bucket.count} 家
        </button>}
        {data.denominator !== null && data.denominator > 0 && bucket.ratio !== null &&
          <div className="market-v21-ratio" role="meter"
            aria-label={`${bucket.at_least ? '5板及以上' : `${bucket.boards}板`}占比`}
            aria-valuemin={0} aria-valuemax={data.denominator} aria-valuenow={bucket.count}
            aria-valuetext={`${bucket.count}/${data.denominator}，${(bucket.ratio * 100).toFixed(2)}%`}>
            <span style={{ width: `${bucket.ratio * 100}%` }} />
          </div>}
        <details>
        <summary>
          <strong>{bucket.at_least ? '5板及以上' : `${bucket.boards}板`}</strong>
          <span>{bucket.count} 家</span>
          <span>{bucket.ratio === null ? '占比不可用' : `${(bucket.ratio * 100).toFixed(2)}%`}</span>
          <small>查看成员</small>
        </summary>
        {bucket.security_ids.length ? <ul>{bucket.security_ids.map(id => <li key={id}>
          <a href={publicationLink(selection, { security: id })} onClick={event => {
            if (open && shouldHandleSpaClick(event)) {
              event.preventDefault(); open(id, selection.sector || undefined, event.currentTarget);
            }
          }}>{id}</a>
        </li>)}</ul> : <p className="muted">无已观察成员</p>}
      </details></div>)}
    </div>
  </>;
}
export function LadderSummaryPanel({ selection, refreshToken, open, selectedBoards, onFilter }: {
  selection: PublicationSelection; refreshToken: number;
  open?: (id: string, sector: string | undefined, trigger: HTMLElement) => void;
  selectedBoards?: number;
  onFilter?: (bucket: LadderBucket | null) => void;
}) {
  const resource = useResource<unknown>(selection.date && selection.snapshot ? ladderSummaryPath(selection) : null,
    selection.snapshot, refreshToken);
  const decoded = useMemo(() => {
    if (resource.data === undefined || resource.error) return {};
    try { return { data: validateLadderSummary(resource.data, selection) }; }
    catch (error) { return { error: error instanceof Error ? error.message : '归档不可用' }; }
  }, [resource.data, resource.error, selection.snapshot, selection.date, selection.sector]);
  useEffect(() => {
    if (!decoded.data) onFilter?.(null);
  }, [decoded.data, onFilter]);
  return <section className="leaders-section market-v21-summary" aria-label="涨停梯队摘要">
    <div className="section-heading"><h2>涨停梯队摘要</h2><span className="muted">发布时完整池 · 同一证券仅计一次</span></div>
    <ResourceStatus resource={resource} name="涨停梯队摘要" />
    {decoded.error && <p className="notice error" role="alert">{decoded.error}</p>}
    {decoded.data !== undefined && <LadderSummaryView data={decoded.data} selection={selection} open={open}
      selectedBoards={selectedBoards} onFilter={onFilter} />}
    {!selection.snapshot && <p className="muted">请选择发布快照。</p>}
  </section>;
}
