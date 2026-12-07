import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { ApiError, request } from '../../api';
import { useAccess } from '../../hooks/useResource';
import { useSession } from '../review/SessionContext';
import type { Session } from '../review/types';
import { FACTORS, OPERATORS, transportConditions, validateConditions } from './conditions';
import { check, id, integer, object } from './client';
import { commandFor, configBody, invalidateStrategyAccess, parseConfig, strategyWrite, StrategyWriteError,
  type StrategyCommand } from './owner-client';
import { StrategyDialog } from './Results';
import type { Condition, Config, Selection, Strategy } from './types';
import './owner.css';

const AIEditor = import.meta.env.VITE_PRIVATE_AI === '1' && import.meta.env.VITE_PUBLIC_SHARING !== '1'
  ? lazy(() => import('./AIEditor')) : null;
export interface Props {
  rows: Strategy[]; selected?: Strategy; selection: Selection; asOf: string; version: string;
  onChange: () => void; onRun: (strategy: string, run: string) => void;
  onExpired: () => void;
}
export default function OwnerControls(props: Props) {
  const { enabled, store, check } = useSession();
  const { denied } = useAccess();
  const [generation, setGeneration] = useState(0);
  const expired = useRef(props.onExpired);
  expired.current = props.onExpired;
  useEffect(() => {
    const lock = () => { setGeneration(value => value + 1); expired.current(); };
    window.addEventListener('private-session-lock', lock);
    window.addEventListener('private-source-revoked', lock);
    return () => { window.removeEventListener('private-session-lock', lock); window.removeEventListener('private-source-revoked', lock); };
  }, []);
  return enabled && !store.locked && !denied && store.session
    ? <AuthenticatedControls key={`${store.session.session_id}:${store.epoch}:${generation}`} {...props} session={store.session} />
    : <div className="strategy-owner-actions"><span role="status">所有者会话或来源权限不可用；写入已停止。</span>
      <button onClick={() => void check()}>检查会话</button></div>;
}
function AuthenticatedControls(props: Props & { session: Session }) {
  const [panel, setPanel] = useState<'config' | 'manual' | 'ai'>();
  const [editing, setEditing] = useState<Strategy>();
  const [description, setDescription] = useState('');
  const [manualDraft, setManualDraft] = useState<ManualDraft>({ name: '', asset: 'stock',
    conditions: [{ factor: 'volume_ratio', operator: 'ge', unit: 'ratio', value: '1.5' }] });
  const [aiContext, setAIContext] = useState('');
  const [publishSelection, setPublishSelection] = useState('');
  const [publishBatch, setPublishBatch] = useState(false);
  const publishKey = props.selected?.strategy_type === 'builtin'
    ? `${props.selected.strategy_id}:${props.selected.revision}` : '';
  const publishSingle = Boolean(publishKey && publishSelection === publishKey);
  useEffect(() => { setPublishSelection(''); }, [props.selected?.strategy_id, props.selected?.revision]);
  const [busy, setBusy] = useState(false), [message, setMessage] = useState('');
  const commands = useRef(new Map<string, StrategyCommand>());
  const selectionKey = JSON.stringify(props.selection);
  const navigation = useRef({ key: selectionKey, generation: 0 });
  if (navigation.current.key !== selectionKey) {
    navigation.current = { key: selectionKey, generation: navigation.current.generation + 1 };
  }
  const controller = useRef(new AbortController());
  useEffect(() => {
    const active = new AbortController(); controller.current = active;
    const navigated = () => { navigation.current.generation++; };
    const lock = () => active.abort();
    window.addEventListener('popstate', navigated);
    window.addEventListener('private-session-lock', lock);
    window.addEventListener('private-source-revoked', lock);
    return () => {
      active.abort();
      window.removeEventListener('popstate', navigated);
      window.removeEventListener('private-session-lock', lock);
      window.removeEventListener('private-source-revoked', lock);
    };
  }, []);
  const send = async (path: string, body: Record<string, unknown>, method: 'POST' | 'PUT' = 'POST', fresh = false) => {
    if (controller.current.signal.aborted || Date.parse(props.session.expires_at) <= Date.now()) throw new Error('会话已失效');
    const signature = JSON.stringify([path, body, method]);
    if (fresh) commands.current.delete(signature);
    let command = commands.current.get(signature);
    if (!command) { command = commandFor(path, body, method); commands.current.set(signature, command); }
    const data = await strategyWrite(command, controller.current.signal);
    if (controller.current.signal.aborted) throw new DOMException('请求已取消', 'AbortError');
    return data;
  };
  const run = async (all: boolean) => {
    if (busy) return;
    setBusy(true); setMessage('');
    const frozen = props.selected;
    const submittedGeneration = navigation.current.generation;
    try {
      const body = { date: props.selection.date, snapshot_id: props.selection.snapshot,
        publish_builtin: all ? publishBatch : publishSingle && frozen?.strategy_type === 'builtin' };
      const receipt = all ? await send('/api/strategies/reload-all', { ...body,
        strategy_revisions: props.rows.filter(row => row.enabled && (!publishBatch || row.strategy_type === 'builtin'))
          .map(row => ({ strategy_id: row.strategy_id, revision: row.revision })),
      }) : await send(`/api/strategies/${frozen!.strategy_id}/run`, { ...body, strategy_revision: frozen!.revision });
      if (all) {
        check(id(receipt.batch_id) && Array.isArray(receipt.runs));
        setMessage(`批次 ${receipt.batch_id} 已排队；各策略状态独立更新。`);
      } else {
        check(receipt.strategy_id === frozen!.strategy_id && id(receipt.run_id)
          && receipt.publication_id === props.selection.snapshot && receipt.strategy_revision === frozen!.revision);
        if (navigation.current.generation === submittedGeneration) props.onRun(frozen!.strategy_id, receipt.run_id);
        setMessage('新运行已排队，旧运行保持不变。');
      }
      props.onChange();
      setPublishSelection(''); setPublishBatch(false);
      for (const [signature, command] of commands.current) {
        if (command.path.endsWith('/run') || command.path.endsWith('/reload-all')) commands.current.delete(signature);
      }
    } catch (error) { if (!controller.current.signal.aborted) setMessage(error instanceof Error ? error.message : '运行提交失败'); }
    finally { if (!controller.current.signal.aborted) setBusy(false); }
  };
  return <div className="strategy-owner-actions">
    <label><input type="checkbox" disabled={busy || !props.rows.some(row => row.enabled && row.strategy_type === 'builtin')}
      checked={publishBatch} onChange={event => setPublishBatch(event.target.checked)} />批量仅运行并公开发布启用的内置策略</label>
    <button disabled={busy || !props.rows.some(row => row.enabled && (!publishBatch || row.strategy_type === 'builtin'))} onClick={() => void run(true)}>重载全部策略</button>
    <label><input type="checkbox" disabled={busy || !publishKey} checked={publishSingle}
      onChange={event => setPublishSelection(event.target.checked ? publishKey : '')} />公开发布本次内置策略运行</label>
    <button disabled={busy || !props.selected} onClick={() => void run(false)}>重新运行</button>
    <button disabled={!props.selected} onClick={() => { setEditing(props.selected); setPanel('config'); }}>配置所选策略</button>
    <button onClick={() => setPanel('manual')}>创建叠加策略</button>
    {AIEditor && <button disabled={!props.selection.snapshot || !props.asOf || !props.version} onClick={() => setPanel('ai')}>创建策略·AI</button>}
    {message && <span role="status">{message}</span>}
    {panel === 'config' && editing && <ConfigEditor key={`${editing.strategy_id}:${editing.revision}`}
      strategy={editing} close={() => { setPanel(undefined); setEditing(undefined); }} send={send} saved={props.onChange} />}
    {panel === 'manual' && <ManualEditor close={() => setPanel(undefined)} send={send} saved={props.onChange}
      draft={manualDraft} setDraft={setManualDraft} description={description} aiContext={aiContext} />}
    {panel === 'ai' && AIEditor && <Suspense fallback={<p role="status">正在加载 AI 编辑器…</p>}>
      <AIEditor {...props} description={description} setDescription={setDescription}
        close={() => setPanel(undefined)} send={send} manual={context => { setAIContext(context); setPanel('manual'); }} />
    </Suspense>}
  </div>;
}
export type Send = (path: string, body: Record<string, unknown>, method?: 'POST' | 'PUT', fresh?: boolean) => Promise<Record<string, unknown>>;
function ConfigEditor({ strategy, close, send, saved }: { strategy: Strategy; close: () => void; send: Send; saved: () => void }) {
  const [baseline, setBaseline] = useState<Config>(), [draft, setDraft] = useState('');
  const [enabled, setEnabled] = useState(false), [busy, setBusy] = useState(false), [message, setMessage] = useState('');
  const [conflict, setConflict] = useState(false), [server, setServer] = useState<Config>();
  const controller = useRef(new AbortController());
  useEffect(() => {
    const active = new AbortController(); controller.current = active;
    const signal = active.signal;
    void request(`/api/strategies/${strategy.strategy_id}/config?revision=${strategy.revision}`, { signal })
      .then(value => {
        const config = parseConfig(value, strategy.strategy_id, strategy.revision);
        if (!signal.aborted) { setBaseline(config); setDraft(JSON.stringify(
          strategy.strategy_type === 'builtin' ? config.params_json : config.factor_conditions_json, null, 2)); setEnabled(config.enabled); }
      }).catch(error => { if (!signal.aborted) {
        if (error instanceof ApiError) invalidateStrategyAccess(error.status, error.code);
        setMessage(error.message);
      } });
    return () => active.abort();
  }, [strategy.strategy_id, strategy.revision]);
  const submit = async () => {
    if (!baseline || busy || conflict) return;
    setBusy(true); setMessage('');
    try {
      const result = object((await send(`/api/strategies/${strategy.strategy_id}/config`,
        configBody(strategy.strategy_type, baseline.revision, enabled, draft), 'PUT')).data);
      check(result.strategy_id === strategy.strategy_id && integer(result.revision, baseline.revision + 1));
      if (!controller.current.signal.aborted) { setMessage(`已保存新修订 ${result.revision}`); saved(); close(); }
    } catch (error) {
      if (controller.current.signal.aborted) return;
      if (error instanceof StrategyWriteError && error.status === 409) {
        setConflict(true); setMessage('修订冲突：你的编辑已保留。读取当前修订并对照后，显式确认继续。');
      } else setMessage(error instanceof SyntaxError ? '参数必须是有效 JSON 对象；编辑已保留。' : error instanceof Error ? error.message : '保存失败');
    } finally { if (!controller.current.signal.aborted) setBusy(false); }
  };
  const [revision, setRevision] = useState('');
  const readRevision = async () => {
    try {
      const number = Number(revision); check(integer(number, 1));
      const value = await request(`/api/strategies/${strategy.strategy_id}/config?revision=${number}`, { signal: controller.current.signal });
      const current = parseConfig(value, strategy.strategy_id, number);
      if (!controller.current.signal.aborted) setServer(current);
    } catch (error) { if (!controller.current.signal.aborted) {
      if (error instanceof ApiError) invalidateStrategyAccess(error.status, error.code);
      setMessage(error instanceof Error ? error.message : '读取失败');
    } }
  };
  return <StrategyDialog title="策略配置" close={close}>
    <p>{strategy.name} · 固定修订 {baseline?.revision ?? strategy.revision}</p>
    <label><span>启用状态</span><input type="checkbox" checked={enabled} onChange={event => setEnabled(event.target.checked)} /></label>
    <label>参数 JSON<textarea disabled={!baseline || busy} aria-label="参数 JSON" value={draft} onChange={event => setDraft(event.target.value)} /></label>
    <p>参数必须符合该策略冻结规则；保存只创建新修订，不改写旧运行。</p>
    {message && <p role="alert">{message}</p>}
    {conflict && <section><label>当前服务端修订号<input inputMode="numeric" value={revision} onChange={event => setRevision(event.target.value)} /></label>
      <button onClick={() => void readRevision()}>读取修订以对照</button>
      {server && <><pre aria-label="服务端配置">{JSON.stringify(server, null, 2)}</pre>
        <button onClick={() => { setBaseline(server); setConflict(false); setServer(undefined); setMessage('已确认基于读取修订保存，你的编辑未改变。'); }}>
          保留我的编辑，确认以此修订为基线
        </button></>}
    </section>}
    <button className="primary" disabled={!baseline || busy || conflict} onClick={() => void submit()}>保存新修订</button>
  </StrategyDialog>;
}
function ConditionsEditor({ conditions, setConditions }: { conditions: Condition[]; setConditions: (value: Condition[]) => void }) {
  const change = (index: number, patch: Partial<Condition>) => setConditions(conditions.map((row, i) => i === index ? { ...row, ...patch } : row));
  return <fieldset><legend>因子条件 AND（最多16项）</legend>{conditions.map((row, index) => <div className="strategy-condition" key={index}>
    <label>因子 {index + 1}<select value={row.factor} onChange={event => change(index, { factor: event.target.value, unit: FACTORS[event.target.value] })}>
      {Object.keys(FACTORS).map(factor => <option key={factor}>{factor}</option>)}</select></label>
    <label>运算符 {index + 1}<select value={row.operator} onChange={event => change(index, { operator: event.target.value })}>
      {Object.entries(OPERATORS).map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select></label>
    <label>阈值 {index + 1} ({row.unit})<input value={row.value} onChange={event => change(index, { value: event.target.value })} /></label>
    <button disabled={conditions.length === 1} onClick={() => setConditions(conditions.filter((_, i) => i !== index))}>移除</button>
  </div>)}<button disabled={conditions.length >= 16} onClick={() => setConditions([...conditions, { factor: 'volume_ratio', operator: 'ge', unit: 'ratio', value: '1.5' }])}>添加条件</button></fieldset>;
}
interface ManualDraft { name: string; asset: string; conditions: Condition[] }
function ManualEditor({ close, send, saved, draft, setDraft, description, aiContext }: {
  close: () => void; send: Send; saved: () => void; draft: ManualDraft; setDraft: (draft: ManualDraft) => void;
  description: string; aiContext: string;
}) {
  const { name, asset, conditions } = draft;
  const [busy, setBusy] = useState(false), [message, setMessage] = useState('');
  const alive = useRef(true); useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const save = async () => {
    setBusy(true); setMessage('');
    try {
      check(name.trim().length > 0 && name.length <= 100); validateConditions(conditions);
      const result = object((await send('/api/strategies/custom', {
        name: name.trim(), asset_type: asset, factor_conditions_json: transportConditions(conditions),
      })).data);
      check(id(result.strategy_id) && result.enabled === false && result.visibility === 'private');
      if (alive.current) { setMessage('已创建停用配置，不会自动运行。'); saved(); }
    } catch (error) { if (alive.current) setMessage(error instanceof Error ? error.message : '创建失败，编辑已保留'); }
    finally { if (alive.current) setBusy(false); }
  };
  return <StrategyDialog title="创建叠加策略" close={close}>
    {description && <label>原始策略描述<textarea readOnly value={description} /></label>}
    {aiContext && <details><summary>AI 草稿上下文（仅供对照，未采纳）</summary><pre>{aiContext}</pre></details>}
    <label>策略名称<input maxLength={100} value={name} onChange={event => setDraft({ ...draft, name: event.target.value })} /></label>
    <label>资产<select value={asset} onChange={event => setDraft({ ...draft, asset: event.target.value })}><option value="stock">股票</option><option value="etf">ETF</option></select></label>
    <ConditionsEditor conditions={conditions} setConditions={conditions => setDraft({ ...draft, conditions })} />
    <p>只支持白名单 AND，不接受代码或表达式。新策略默认停用。</p>
    {message && <p role="status">{message}</p>}
    <button disabled={busy || !name.trim()} onClick={() => void save()}>创建停用策略</button>
  </StrategyDialog>;
}
