import { lazy, Suspense, useEffect, useState } from 'react';
import { ApiError, request } from '../api';
import type { Patch } from '../components/Common';
import type { ResearchState } from '../state';
import { CATALOG, supports } from '../features/strategies/catalog';
import { listPath, parseList, readResults } from '../features/strategies/client';
import { QualityNotice, StrategyResults } from '../features/strategies/Results';
import type { Results, Selection, StrategyList } from '../features/strategies/types';
import '../features/strategies/strategies.css';

const OwnerControls = import.meta.env.VITE_RESET_WORKBENCH === '1' && import.meta.env.VITE_PRIVATE_REVIEW === '1'
  && import.meta.env.VITE_PUBLIC_SHARING !== '1'
  ? lazy(() => import('../features/strategies/OwnerControls')) : null;
const LocalWatchButton = import.meta.env.VITE_RESET_WORKBENCH === '1' && import.meta.env.VITE_PUBLIC_SHARING !== '1'
  ? lazy(() => import('../features/strategies/LocalWatchButton')) : null;
const publicOnly = import.meta.env.VITE_PUBLIC_SHARING === '1';
export interface StrategiesProps {
  state: ResearchState; patch: Patch; refreshToken: number; asOf: string; version: string;
  open: (id: string, sector: string | undefined, trigger: HTMLElement) => void;
  onForbidden?: () => void;
}
export default function Strategies(props: StrategiesProps) {
  const { state, patch, refreshToken, open } = props;
  const asset = state.strategy_asset || 'stock', period = state.strategy_period || 'day';
  const density = state.strategy_density || 'standard';
  const [catalog, setCatalog] = useState<{ key: string; rows: StrategyList }>();
  const [listError, setListError] = useState(''), [reload, setReload] = useState(0);
  const key = JSON.stringify([state.snapshot, state.date, asset, period, refreshToken, reload]);
  const rows = catalog?.key === key ? catalog.rows : [];
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!state.snapshot || !state.date) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      setLoading(true); setListError('');
      try {
        const path = listPath(state, asset, period);
        const next = parseList(await request(path, { signal: controller.signal, snapshot: state.snapshot }), state, publicOnly);
        if (!controller.signal.aborted) {
          setCatalog({ key, rows: next });
          if (next.some(row => row.run && ['pending', 'running'].includes(row.run.status))) timer = setTimeout(() => void load(), 3000);
        }
      } catch (error) { if (!controller.signal.aborted) {
        setCatalog(undefined);
        if (error instanceof ApiError && error.status === 403) props.onForbidden?.();
        setListError(error instanceof Error ? error.message : '策略读取失败');
      } }
      finally { if (!controller.signal.aborted) setLoading(false); }
    };
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [key, state.snapshot, state.date, asset, period]);
  const chosen = state.strategy_id || '';
  const selected = rows.find(row => row.strategy_id === chosen);
  useEffect(() => {
    if (selected?.run && !state.strategy_run) patch({ strategy_run: selected.run.run_id, page: 1 }, true);
  }, [selected?.run?.run_id, chosen, state.strategy_run, patch]);
  const select = (strategy: string) => {
    const next = rows.find(row => row.strategy_id === strategy);
    patch({ strategy_id: strategy, strategy_run: next?.run?.run_id || '', page: 1, q: '' });
  };
  const selection: Selection = { snapshot: state.snapshot, date: state.date, strategy: chosen,
    run: state.strategy_run || '', page: state.page, density, q: state.q };
  const visible = CATALOG.filter(row => supports(row, asset, period));
  const available = rows.filter(row => row.enabled).length;
  return <section className="strategies" aria-label="策略筛选">
    <header className="strategy-heading"><div><h1>策略筛选</h1>
      <p>冻结规则 · 归档运行 · 因子证据</p></div>
      <span>策略池 {catalog?.key === key ? available : '不可用'} / {visible.length}</span>
    </header>
    {OwnerControls && <Suspense fallback={<p role="status">正在加载操作…</p>}><OwnerControls
      key={`${state.snapshot}:${state.date}`} rows={rows} selected={selected} selection={selection}
      asOf={props.asOf} version={props.version} onChange={() => setReload(v => v + 1)}
      onRun={(strategy, run) => patch({ strategy_id: strategy, strategy_run: run, page: 1 })}
      onExpired={() => { setCatalog(undefined); setReload(v => v + 1); patch({ strategy_id: '', strategy_run: '', page: 1 }); }}
    /></Suspense>}
    <div className="strategy-toolbar">
      <label>资产类型<select aria-label="资产类型" value={asset} onChange={event => patch({
        strategy_asset: event.target.value as 'stock' | 'etf', strategy_id: '', strategy_run: '', page: 1,
      })}><option value="stock">股票</option><option value="etf">ETF</option></select></label>
      <label>周期<select aria-label="周期" value={period} onChange={event => patch({
        strategy_period: event.target.value as 'all' | 'day' | 'minute', strategy_id: '', strategy_run: '', page: 1,
      })}><option value="all">全部</option><option value="day">日线</option><option value="minute">分钟</option></select></label>
      <button onClick={() => setReload(v => v + 1)} disabled={loading}>刷新归档</button>
      <fieldset className="strategy-density"><legend>显示密度</legend>
        {(['hidden', 'compact', 'standard', 'detailed'] as const).map((value, i) => <label key={value}>
          <input type="radio" name="strategy-density" checked={density === value} onChange={() => patch({ strategy_density: value })} />
          {['隐藏', '紧凑', '标准', '详细'][i]}</label>)}
      </fieldset>
    </div>
    {loading && <p role="status">正在加载策略归档…</p>}
    {listError && <p role="alert">{listError} <button onClick={() => setReload(v => v + 1)}>重试</button></p>}
    {catalog?.key === key && <QualityNotice quality={catalog.rows} />}
    <div className="strategy-grid" aria-label="内置策略目录">
      {visible.map(def => {
        const archived = rows.find(row => row.strategy_id === def.id);
        return <button className={`strategy-card ${chosen === def.id ? 'selected' : ''}`} key={def.id}
          data-strategy-id={def.id} aria-pressed={chosen === def.id} onClick={() => select(def.id)}>
          <span className="strategy-card-heading"><small>{def.ruleId} · 内置</small><strong>{def.name}</strong></span>
          <span className="strategy-card-description">{def.description}</span>
          <span>{asset === 'stock' ? '股票' : 'ETF'} · {archived ? archived.enabled ? '启用' : '停用' : '状态不可用'}</span>
          <span className={archived?.run?.hit_count ? 'strategy-up' : 'muted'}>
            {!archived?.run ? '运行未归档' : archived.run.status === 'succeeded' ? `命中 ${archived.run.hit_count ?? '不可用'} 只`
              : archived.run.status === 'failed' ? '运行失败' : '运行中'}
            {' · '}{archived?.run?.duration_ms == null ? '耗时不可用' : `${archived.run.duration_ms}ms`}
          </span>
          <small>最近运行：{archived?.run?.finished_at || '不可用'} · 近一年胜率：未归档</small>
        </button>;
      })}
    </div>
    {!publicOnly && rows.some(row => row.strategy_type !== 'builtin') && <section aria-label="自定义策略">
      <h2>自定义策略</h2>{rows.filter(row => row.strategy_type !== 'builtin').map(row =>
        <button key={row.strategy_id} aria-pressed={chosen === row.strategy_id} onClick={() => select(row.strategy_id)}>{row.name} · {row.enabled ? '启用' : '停用'}</button>)}
    </section>}
    {chosen ? <ResultsPanel key={JSON.stringify(selection)} selection={selection}
      name={selected?.name || CATALOG.find(row => row.id === chosen)?.name || chosen} patch={patch} open={open} onForbidden={props.onForbidden} />
      : <p className="empty">选择策略查看固定运行结果。未提供的输入不作为零值或零命中。</p>}
    <p className="muted">研究信号不代表投资建议。条件策略不虚构评分；只有归档结果可作为依据。</p>
  </section>;
}
function ResultsPanel({ selection, name, patch, open, onForbidden }: {
  selection: Selection; name: string; patch: Patch; open: StrategiesProps['open']; onForbidden?: () => void;
}) {
  const [data, setData] = useState<Results | null>(), [error, setError] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [retry, setRetry] = useState(0), [q, setQ] = useState(selection.q);
  useEffect(() => {
    if (!selection.run) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const result = await readResults(selection, controller.signal);
        if (!controller.signal.aborted) {
          setData(result); setError('');
          if (result && ['pending', 'running'].includes(result.status)) timer = setTimeout(() => void load(), 2500);
        }
      } catch (failure) { if (!controller.signal.aborted) {
        if (failure instanceof ApiError && failure.status === 403) onForbidden?.();
        setError(failure instanceof Error ? failure.message : '结果读取失败');
      } }
    };
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [selection.run, retry]);
  const rows = data?.results || [];
  return <section aria-label={`${name}结果`} className="strategy-results">
    <header><h2>{name}</h2><span>{data?.status === 'succeeded' ? `命中 ${data.total} 只` : '结果未完成'}</span></header>
    <p className="strategy-run-identity">运行 {selection.run || '未归档'} · {selection.date} · 快照 {selection.snapshot}</p>
    {data && <QualityNotice quality={data} />}
    <p className="muted">{data?.coverage
      ? `输入覆盖：应有 ${data.coverage.expected}，有效 ${data.coverage.valid}，不适用 ${data.coverage.excluded}，缺失 ${data.coverage.missing}`
      : '输入覆盖：不可用'} · 耗时 {data?.duration_ms == null ? '不可用' : `${data.duration_ms}ms`}</p>
    <div className="strategy-toolbar">
      <form onSubmit={event => { event.preventDefault(); patch({ q: q.trim(), page: 1 }); }}>
        <label>筛选代码 / 名称<input maxLength={100} value={q} onChange={event => setQ(event.target.value)} /></label>
        <button type="submit">筛选</button>
      </form>
      {LocalWatchButton && <Suspense fallback={null}><LocalWatchButton
        rows={rows.filter(row => selected.includes(row.security_id))} snapshot={selection.snapshot} date={selection.date} done={() => setSelected([])} />
      </Suspense>}
    </div>
    {error ? <p role="alert">{error} <button onClick={() => setRetry(v => v + 1)}>重试结果</button></p>
      : !selection.run ? <p>尚无可用的归档运行，输入不可用。</p>
        : data === undefined ? <p role="status">正在加载固定运行结果…</p>
          : data === null ? <p>该运行数据不可用，不表示零命中。</p>
            : data.status === 'failed' ? <p role="alert">运行失败：{data.failure_reason || '输入或计算不可用'}</p>
              : data.status !== 'succeeded' ? <p role="status">运行{data.status === 'pending' ? '排队中' : '处理中'}，不显示部分结果。</p>
                : rows.length === 0 ? <p>本次运行无命中结果。{data.coverage?.missing ? '存在缺失输入，不代表完整证券池无信号。' : ''}</p>
                  : <StrategyResults rows={rows} density={selection.density} selected={selected} onSelect={setSelected}
                    selectable={Boolean(LocalWatchButton)} selection={selection} onForbidden={onForbidden}
                    onOpen={(row, trigger) => open(row.security_id, undefined, trigger)} />}
    {data?.status === 'succeeded' && <nav aria-label="策略结果分页">
      <button disabled={selection.page <= 1} onClick={() => patch({ page: selection.page - 1 })}>上一页</button>
      <span>第 {selection.page} 页 / {Math.max(1, Math.ceil((data.total || 0) / 50))} 页 · 每页50条</span>
      <button disabled={selection.page * 50 >= (data.total || 0)} onClick={() => patch({ page: selection.page + 1 })}>下一页</button>
    </nav>}
  </section>;
}
