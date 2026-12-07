import { useEffect, useRef, useState } from 'react';
import { aiRequest } from '../ai/client';
import { check, object } from './client';
import { OPERATORS } from './conditions';
import { canConfirm, parseProposal, parseTask, type StrategyTask } from './owner-client';
import { StrategyDialog } from './Results';
import type { Props, Send } from './OwnerControls';

export default function AIEditor(props: Props & { close: () => void; send: Send; manual: (context: string) => void;
  description: string; setDescription: (value: string) => void }) {
  const { description, setDescription } = props;
  const [task, setTask] = useState<StrategyTask>();
  const [busy, setBusy] = useState(false), [message, setMessage] = useState('');
  const [reviewed, setReviewed] = useState<number | null>(null), [confirmed, setConfirmed] = useState(false);
  const [pollAgain, setPollAgain] = useState(0), [created, setCreated] = useState(false);
  const controller = useRef(new AbortController()), commands = useRef(new Map<string, Record<string, unknown>>());
  const generation = useRef(0);
  useEffect(() => {
    const active = new AbortController(); controller.current = active;
    return () => { active.abort(); generation.current++; };
  }, []);
  const alive = () => !controller.current.signal.aborted;
  const proposal = (() => { try { return task ? parseProposal(task) : null; } catch { return null; } })();
  useEffect(() => {
    if (!task || !['pending', 'running'].includes(task.status)) return;
    const selected = task.task_id, current = generation.current;
    const timer = setTimeout(async () => {
      try {
        const next = parseTask(await aiRequest(`/api/ai/task/${selected}`, { signal: controller.current.signal }), props.selection.snapshot, selected);
        if (alive() && current === generation.current) { setTask(next); setPollAgain(v => v + 1); }
      } catch (error) { if (alive()) setMessage(error instanceof Error ? error.message : '轮询失败，请重试读取'); }
    }, 2000);
    return () => clearTimeout(timer);
  }, [task, pollAgain, props.selection.snapshot]);
  const submit = async () => {
    setBusy(true); setMessage(''); setConfirmed(false); setReviewed(null); setCreated(false);
    generation.current++;
    try {
      const next = parseTask(await props.send('/api/strategies/ai-create', {
        description, date: props.selection.date, snapshot_id: props.selection.snapshot, as_of: props.asOf, version: props.version,
      }, 'POST', Boolean(task && !['pending', 'running'].includes(task.status))), props.selection.snapshot);
      if (alive()) setTask(next);
    } catch (error) { if (alive()) setMessage(error instanceof Error ? error.message : '生成失败，输入保留，可手动创建'); }
    finally { if (alive()) setBusy(false); }
  };
  const action = async (kind: 'cancel' | 'accept' | 'reject') => {
    if (!task) return;
    setBusy(true); setConfirmed(false);
    generation.current++;
    try {
      const path = `/api/ai/task/${task.task_id}/${kind === 'cancel' ? 'cancel' : 'review'}`;
      const payload = kind === 'cancel' ? {} : { decision: kind, revision: task.revision };
      const signature = JSON.stringify([path, payload]);
      let body = commands.current.get(signature);
      if (!body) { body = { ...payload, idempotency_key: crypto.randomUUID() }; commands.current.set(signature, body); }
      await aiRequest(path, { method: 'POST', body, signal: controller.current.signal });
      const next = parseTask(await aiRequest(`/api/ai/task/${task.task_id}`, { signal: controller.current.signal }), props.selection.snapshot, task.task_id);
      if (alive()) { setTask(next); setReviewed(kind === 'accept' ? next.revision ?? null : null); setMessage('审核 / 取消状态已重新读取。'); }
    } catch (error) { if (alive()) setMessage(error instanceof Error ? error.message : '操作失败'); }
    finally { if (alive()) setBusy(false); }
  };
  const create = async () => {
    if (!task || !confirmed || !canConfirm(task, props.selection.snapshot, reviewed)) return;
    setBusy(true);
    try {
      const next = parseTask(await aiRequest(`/api/ai/task/${task.task_id}`, { signal: controller.current.signal }), props.selection.snapshot, task.task_id);
      check(canConfirm(next, props.selection.snapshot, reviewed));
      const result = object((await props.send('/api/strategies/custom', {
        task_id: task.task_id, reviewed_revision: reviewed, human_confirmed: true,
      })).data);
      check(result.enabled === false && result.visibility === 'private' && result.strategy_type === 'ai_generated');
      if (alive()) { setCreated(true); setMessage('人工确认完成，已创建停用配置，不会自动启用或运行。'); props.onChange(); }
    } catch (error) { if (alive()) { setConfirmed(false); setMessage(error instanceof Error ? error.message : '确认失败'); } }
    finally { if (alive()) setBusy(false); }
  };
  const active = task && ['pending', 'running'].includes(task.status);
  return <StrategyDialog title="AI 策略草稿" close={props.close}>
    <label>策略描述<textarea disabled={busy || Boolean(active)} maxLength={4000} value={description} onChange={event => setDescription(event.target.value)} /></label>
    <p>仅发送上述描述与当前发布身份。生成草稿不创建配置。</p>
    <button disabled={busy || Boolean(active) || !description.trim()} onClick={() => void submit()}>{task ? '重试生成' : '提交草稿任务'}</button>
    <button onClick={() => props.manual(task?.content_draft ? JSON.stringify(task.content_draft, null, 2) : '')}>回退手动创建</button>
    {task && <section aria-label="策略任务状态"><p>任务 {task.task_id} · {task.status}</p>
      <p>验证：{task.verification_status} · 人工审核：{task.human_review_status} · 修订 {task.revision ?? '未生成'}</p>
      {active && <><button disabled={busy} onClick={() => void action('cancel')}>取消任务</button>
        <button disabled={busy} onClick={() => setPollAgain(v => v + 1)}>重试读取任务</button></>}
      {proposal && <><h3>{proposal.name}</h3><ul>{proposal.conditions.map((condition, i) =>
        <li key={i}>{condition.factor} {OPERATORS[condition.operator]} {condition.value} {condition.unit}</li>)}</ul>
        <p>条件全部 AND。资产：{proposal.asset_type}。</p></>}
      {task.status === 'succeeded' && <><button disabled={busy || !proposal || task.verification_status !== 'passed'} onClick={() => void action('accept')}>接受当前草稿</button>
        <button disabled={busy} onClick={() => void action('reject')}>拒绝草稿</button></>}
      {canConfirm(task, props.selection.snapshot, reviewed) && <><label>
        <input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />我已核对当前修订，明确确认创建停用策略
      </label><button disabled={busy || !confirmed || created} onClick={() => void create()}>确认创建停用配置</button></>}
    </section>}
    {message && <p role="status">{message}</p>}
  </StrategyDialog>;
}
