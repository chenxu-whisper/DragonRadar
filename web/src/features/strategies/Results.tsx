import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react';
import { ApiError, request } from '../../api';
import { columnsFor } from './catalog';
import { formatValue, parseFactor } from './client';
import { FactorCharts } from './FactorCharts';
import type { ArchiveQuality, Density, Factor, FactorDetail, ResultRow, Selection } from './types';

const labels: Record<string, string> = { identity: '标的', score: '评分', close: '现价', change_pct: '涨跌幅',
  amount: '成交额', volume_ratio: '量比', rsi14: 'RSI14', momentum_60d: '60D动量',
  continuity_boards: '连板', signal_tags: '信号', concept_tags: '概念', industry: '行业', factors: '全部因子' };
export function FactorValues({ factors }: { factors: Factor[] }) {
  return <table className="strategy-factor-values" aria-label="因子明细等价数据表">
    <caption>原始因子值与单位；不同量纲不合成虚构雷达分数</caption>
    <thead><tr><th>因子</th><th>值</th><th>单位</th><th>状态 / 缺失原因</th></tr></thead>
    <tbody>{factors.map((factor, i) => <tr key={`${factor.factor}:${i}`}>
      <th scope="row">{factor.factor}</th><td>{formatValue(factor.value)}</td><td>{factor.unit}</td>
      <td>{factor.status}{factor.reason ? ` · ${factor.reason}` : ''}</td>
    </tr>)}</tbody>
  </table>;
}
export function QualityNotice({ quality }: { quality: ArchiveQuality }) {
  const flags = quality.quality_flags || [];
  return <p className={flags.length ? 'strategy-quality-warning' : 'muted'} role={flags.length ? 'status' : undefined}>
    {flags.includes('stale') ? '数据已过期 · ' : ''}{flags.length ? `质量标记：${flags.join('、')} · ` : ''}
    归档时间：{quality.as_of || '不可用'}
  </p>;
}
export function StrategyDialog({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const trigger = document.activeElement as HTMLElement | null;
    ref.current?.showModal();
    return () => { trigger?.focus(); };
  }, []);
  return <dialog ref={ref} className="strategy-dialog" aria-label={title} onCancel={event => { event.preventDefault(); close(); }}>
    <header><h2>{title}</h2><button onClick={close} aria-label={`关闭${title}`}>关闭</button></header>
    {children}
  </dialog>;
}
export function FactorDetailPanel({ selection, row, onForbidden }: { selection: Selection; row: ResultRow; onForbidden?: () => void }) {
  const [data, setData] = useState<FactorDetail>();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!row.code) { setError('证券代码未归档，因子明细不可用。'); return; }
    const controller = new AbortController();
    const params = new URLSearchParams({ date: selection.date, snapshot_id: selection.snapshot,
      run_id: selection.run, strategy_id: selection.strategy });
    const url = `/api/stock/${encodeURIComponent(row.code)}/factor-detail?${params}`;
    setData(undefined); setError('');
    void Promise.resolve().then(() => {
      if (controller.signal.aborted) throw new DOMException('请求已取消', 'AbortError');
      return request(url, { signal: controller.signal, snapshot: selection.snapshot });
    })
      .then(value => { const parsed = parseFactor(value, selection, row.security_id); if (!controller.signal.aborted) setData(parsed); })
      .catch(failure => { if (!controller.signal.aborted) {
        if (failure instanceof ApiError && failure.status === 403) onForbidden?.();
        setError(failure.message);
      } });
    return () => controller.abort();
  }, [selection.snapshot, selection.date, selection.run, selection.strategy, row.security_id, row.code, retry]);
  return <section className="strategy-inline-detail" aria-label={`${row.name || row.security_id} 因子明细`}>
    <p className="muted">{selection.date} · {selection.run} · {selection.snapshot}</p>
    {error ? <p role="alert">{error} <button onClick={() => setRetry(v => v + 1)}>重试读取</button></p>
      : !data ? <p role="status">正在加载因子归档…</p> : <>
        <QualityNotice quality={data} />
        <FactorCharts data={data} selection={selection} />
        <FactorValues factors={data.factors} />
        <h3>角色证据链</h3>
        {data.role_evidence ? <dl>{Object.entries(data.role_evidence).map(([key, value]) =>
          <div key={key}><dt>{key}</dt><dd>{typeof value === 'string' ? value : JSON.stringify(value)}</dd></div>)}</dl>
          : <p>角色证据不可用</p>}
      </>}
  </section>;
}
export function StrategyResults({ rows, density, selected, onSelect, onOpen, selectable, selection, onForbidden }: {
  rows: ResultRow[]; density: Density; selected: string[]; selectable: boolean;
  onSelect: (ids: string[]) => void; selection: Selection; onForbidden?: () => void;
  onOpen: (row: ResultRow, trigger: HTMLElement) => void;
}) {
  const columns = columnsFor(density);
  const [expanded, setExpanded] = useState<string[]>([]);
  const cell = (row: ResultRow, key: string) => {
    if (key === 'identity') return <><button className="strategy-stock" aria-label={`查看 ${row.code || row.security_id} ${row.name || '名称不可用'}`} onClick={event => onOpen(row, event.currentTarget)}>
      {row.code || '代码不可用'}<strong>{row.name || '名称不可用'}</strong></button></>;
    if (key === 'factors') return row.factors?.length ? <FactorValues factors={row.factors} /> : '因子输入不可用';
    if (key === 'signal_tags' || key === 'concept_tags') return row[key].map(tag =>
      <span key={tag} className={`strategy-tag ${/放量/.test(tag) ? 'volume' : /新高/.test(tag) ? 'high' : /龙头|中军|接力/.test(tag) ? 'role' : /FAC|因子/.test(tag) ? 'factor' : 'breakout'}`}>{tag}</span>);
    const value = row[key as keyof ResultRow];
    if (key === 'change_pct' || key === 'momentum_60d') return <span className={typeof value === 'string' ? value.startsWith('-') ? 'strategy-down' : 'strategy-up' : ''}>
      {formatValue(value as string | null, true)}</span>;
    return value === null || value === undefined ? <span title={row.unavailable_reasons?.[key]}>不可用</span> : String(value);
  };
  return <div className="strategy-table-scroll" tabIndex={0} role="region" aria-label="策略结果表，可横向滚动">
    <table><thead><tr><th scope="col">明细</th>{selectable && <th scope="col">
      <input type="checkbox" aria-label="选择本页全部结果" checked={rows.length > 0 && rows.every(row => selected.includes(row.security_id))}
        onChange={event => onSelect(event.target.checked ? rows.map(row => row.security_id) : [])} />
    </th>}{columns.map(key => <th scope="col" key={key}>{labels[key]}</th>)}</tr></thead>
      <tbody>{rows.map(row => {
        const isExpanded = expanded.includes(row.security_id);
        const detailId = `strategy-detail-${encodeURIComponent(row.security_id)}`;
        return <Fragment key={row.security_id}><tr>
        <td><button aria-label={`${isExpanded ? '收起' : '展开'}${row.name || row.security_id}因子明细`}
          aria-expanded={isExpanded} aria-controls={isExpanded ? detailId : undefined}
          onClick={() => setExpanded(current => isExpanded ? current.filter(id => id !== row.security_id) : [...current, row.security_id])}>
          {isExpanded ? '−' : '+'}</button></td>
        {selectable && <td><input type="checkbox" aria-label={`选择${row.name || row.security_id}`} checked={selected.includes(row.security_id)}
          onChange={event => onSelect(event.target.checked ? [...selected, row.security_id] : selected.filter(id => id !== row.security_id))} /></td>}
        {columns.map(key => <td key={key}>{cell(row, key)}</td>)}
      </tr>{isExpanded && <tr><td colSpan={columns.length + (selectable ? 2 : 1)} id={detailId}>
        <FactorDetailPanel selection={selection} row={row} onForbidden={onForbidden} />
      </td></tr>}</Fragment>;
      })}</tbody></table>
  </div>;
}
