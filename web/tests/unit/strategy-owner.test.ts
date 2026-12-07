import { expect, it, vi } from 'vitest';
import { strategyWrite, commandFor, parseProposal, canConfirm, parseConfig, configBody } from '../../src/features/strategies/owner-client';
import { transportConditions } from '../../src/features/strategies/conditions';

it('keeps idempotency identity stable and uses same-origin credentials and CSRF for PUT', async () => {
  vi.stubGlobal('document', { cookie: '__Host-dragon-private-csrf=csrf-test' });
  const fetcher = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ data: { revision: 2 } }) });
  vi.stubGlobal('fetch', fetcher);
  const command = commandFor('/api/strategies/builtin_01/config', { expected_revision: 1, enabled: false, params_json: {} }, 'PUT');
  await strategyWrite(command);
  await strategyWrite(command);
  const options = fetcher.mock.calls[0][1];
  expect(options.method).toBe('PUT');
  expect(options.credentials).toBe('same-origin');
  expect(options.headers['X-CSRF-Token']).toBe('csrf-test');
  expect(options.body).toBe(fetcher.mock.calls[1][1].body);
  await expect(strategyWrite({ ...command, path: '/api/owner/v1/notes' })).rejects.toThrow();
  vi.unstubAllGlobals();
});
it('rejects stale config and only confirms the current reviewed validated strategy proposal', () => {
  expect(() => parseConfig({ data: { strategy_id: 'builtin_01', revision: 2, enabled: true, params_json: {} } }, 'builtin_01', 1)).toThrow();
  const task = { task_id: 'task-1', kind: 'strategy_create', snapshot_id: 'snap', status: 'succeeded',
    verification_status: 'passed', human_review_status: 'accepted', revision: 2,
    content_draft: { inferences: [{ kind: 'strategy_proposal', definition: { name: 'test', asset_type: 'stock',
      factor_conditions_json: { combinator: 'AND', conditions: [{ factor: 'close', operator: 'gt', unit: 'currency', value: '3' }] } } }] } };
  expect(parseProposal(task).conditions[0].value).toBe('3');
  expect(canConfirm(task, 'snap', 2)).toBe(true);
  expect(canConfirm(task, 'snap', 1)).toBe(false);
  expect(canConfirm({ ...task, verification_status: 'needs_human' }, 'snap', 2)).toBe(false);
  expect(canConfirm({ ...task, human_review_status: 'unreviewed' }, 'snap', 2)).toBe(false);
  expect(canConfirm({ ...task, status: 'cancelled' }, 'snap', 2)).toBe(false);
});
it('sends exact PRD predicates and edits custom conditions without builtin params', () => {
  const conditions = [{ factor: 'volume_ratio', operator: 'ge', value: '1.5', unit: 'ratio' }];
  expect(transportConditions(conditions)).toEqual([{ factor: 'volume_ratio', op: '>=', value: '1.5' }]);
  expect(configBody('custom', 2, true, JSON.stringify([{ factor: 'volume_ratio', op: '>=', value: '1.5' }]))).toEqual({
    expected_revision: 2, enabled: true, factor_conditions_json: [{ factor: 'volume_ratio', op: '>=', value: '1.5' }],
  });
});
