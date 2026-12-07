import { check, id, integer, object } from './client';
import { parseWireConditions, transportConditions, validateConditions } from './conditions';
import type { Condition, Config } from './types';

export class StrategyWriteError extends Error {
  constructor(readonly status: number, readonly code = '') {
    super(status === 409 ? '配置修订已变化，请重新读取后再操作。'
      : status === 0 || status === 408 || status >= 500
        ? '请求结果未知，请使用原幂等键重试。' : '请求未完成，请检查当前会话与输入。');
  }
}
export function invalidateStrategyAccess(status: number, code = '') {
  const event = status === 401 || (status === 403 && ['FORBIDDEN_GUEST', 'session_unauthorized'].includes(code))
    ? 'private-session-lock'
    : status === 403 && (code === 'source_forbidden' || !code) ? 'private-source-revoked' : null;
  if (event && typeof window !== 'undefined') window.dispatchEvent(new Event(event));
}
export interface StrategyCommand { path: string; method: 'POST' | 'PUT'; body: Record<string, unknown> }
export function commandFor(path: string, body: Record<string, unknown>, method: 'POST' | 'PUT' = 'POST'): StrategyCommand {
  return { path, method, body: { ...body, idempotency_key: crypto.randomUUID() } };
}
// Strategy-specific allowlist; same owner cookie, CSRF header and lock event as the existing AI/session clients.
export async function strategyWrite(command: StrategyCommand, signal?: AbortSignal): Promise<Record<string, unknown>> {
  const valid = command.method === 'PUT'
    ? /^\/api\/strategies\/[A-Za-z0-9_-]+\/config$/.test(command.path)
    : /^\/api\/strategies\/(?:custom|ai-create|reload-all|[A-Za-z0-9_-]+\/run)$/.test(command.path);
  if (!valid || !id(command.body.idempotency_key)) throw new StrategyWriteError(400, 'invalid_path');
  const controller = new AbortController();
  let rejectInterrupted: (error: unknown) => void = () => {};
  const interrupted = new Promise<never>((_, reject) => { rejectInterrupted = reject; });
  const abort = () => { controller.abort(); rejectInterrupted(new DOMException('请求已取消', 'AbortError')); };
  signal?.addEventListener('abort', abort, { once: true });
  if (signal?.aborted) abort();
  const timer = setTimeout(() => { controller.abort(); rejectInterrupted(new StrategyWriteError(408)); }, 15000);
  try {
    const csrf = typeof document === 'undefined' ? '' : document.cookie.split(';').map(item => item.trim())
      .find(item => item.startsWith('__Host-dragon-private-csrf='))?.slice('__Host-dragon-private-csrf='.length) || '';
    const response = await Promise.race([fetch(command.path, {
      method: command.method, credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
      headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify(command.body),
    }), interrupted]);
    const data = object(await Promise.race([response.json(), interrupted]));
    if (!response.ok) {
      invalidateStrategyAccess(response.status, String(data.code || ''));
      throw new StrategyWriteError(response.status, String(data.code || ''));
    }
    return data;
  } catch (error) {
    if (error instanceof StrategyWriteError || (error instanceof DOMException && error.name === 'AbortError')) throw error;
    throw new StrategyWriteError(0);
  } finally { clearTimeout(timer); signal?.removeEventListener('abort', abort); }
}
export function parseConfig(value: unknown, strategy: string, revision: number): Config {
  const data = object(object(value).data);
  check(data.strategy_id === strategy && data.revision === revision && typeof data.enabled === 'boolean');
  object(data.params_json);
  return data as unknown as Config;
}
export function configBody(kind: string, revision: number, enabled: boolean, draft: string): Record<string, unknown> {
  const parsed = JSON.parse(draft);
  return { expected_revision: revision, enabled, ...(kind === 'builtin'
    ? { params_json: object(parsed) }
    : { factor_conditions_json: transportConditions(parseWireConditions(parsed)) }) };
}
export interface StrategyTask {
  task_id: string; kind?: string; task_type?: string; snapshot_id: string; status: string;
  verification_status: string; human_review_status: string; revision?: number | null;
  content_draft: unknown;
}
export function parseTask(value: unknown, snapshot: string, taskId?: string): StrategyTask {
  const task = object(value);
  check(id(task.task_id) && (!taskId || task.task_id === taskId) && task.snapshot_id === snapshot
    && (task.kind === 'strategy_create' || task.task_type === 'strategy_create')
    && ['pending', 'running', 'succeeded', 'failed', 'cancelled'].includes(String(task.status))
    && ['pending', 'passed', 'failed', 'needs_human'].includes(String(task.verification_status))
    && ['unreviewed', 'accepted', 'edited', 'rejected'].includes(String(task.human_review_status)));
  return task as unknown as StrategyTask;
}
export function parseProposal(value: unknown): { name: string; asset_type: 'stock' | 'etf'; conditions: Condition[] } {
  const task = object(value), draft = object(task.content_draft);
  check(Array.isArray(draft.inferences) && draft.inferences.length === 1);
  const inference = object(draft.inferences[0]); check(inference.kind === 'strategy_proposal');
  const definition = object(inference.definition), set = object(definition.factor_conditions_json);
  check(typeof definition.name === 'string' && definition.name.trim().length > 0 && definition.name.length <= 100
    && ['stock', 'etf'].includes(String(definition.asset_type)) && set.combinator === 'AND');
  return { name: definition.name, asset_type: definition.asset_type as 'stock' | 'etf', conditions: validateConditions(set.conditions) };
}
export function canConfirm(value: unknown, snapshot: string, reviewedRevision: number | null): boolean {
  try {
    const task = parseTask(value, snapshot); parseProposal(task);
    return task.status === 'succeeded' && task.verification_status === 'passed'
      && task.human_review_status === 'accepted' && integer(task.revision, 1) && task.revision === reviewedRevision;
  } catch { return false; }
}
