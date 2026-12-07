import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { HookScope, button, elements } from './helpers/quality-hooks';
import OwnerControls from '../../src/features/strategies/OwnerControls';
import { ApiError } from '../../src/api';
import type { Strategy, Selection } from '../../src/features/strategies/types';

const mocks = vi.hoisted(() => ({
  write: vi.fn(), request: vi.fn(),
  session: { enabled: true, store: { locked: false, epoch: 1, session: {
    owner_id: 'owner', session_id: 'session', expires_at: '2099-01-01T00:00:00Z',
  } } },
  access: { denied: false, epoch: 0, revoke: vi.fn(), retry: vi.fn() },
}));
vi.mock('react', async original => ({
  ...await original<typeof import('react')>(), ...await import('./helpers/quality-hooks'),
}));
vi.mock('../../src/features/news/owner-api', () => ({ readSession: async () => mocks.session.store.session }));
vi.mock('../../src/features/review/SessionContext', () => ({ useSession: () => mocks.session }));
vi.mock('../../src/hooks/useResource', () => ({ useAccess: () => mocks.access }));
vi.mock('../../src/api', async original => ({ ...await original<typeof import('../../src/api')>(), request: mocks.request }));
vi.mock('../../src/features/strategies/owner-client', async original => ({
  ...await original<typeof import('../../src/features/strategies/owner-client')>(), strategyWrite: mocks.write,
}));
const selected = { strategy_id: 'builtin_01', revision: 1, strategy_type: 'builtin', enabled: true, name: 'Frozen' } as Strategy;
const selection: Selection = { snapshot: 'snap', date: '2026-11-25', strategy: 'builtin_01', run: 'run-current', page: 2, density: 'standard', q: '' };
const scopes: HookScope[] = [];
function scope() { const next = new HookScope(); scopes.push(next); return next; }
function props() { return { selected, rows: [selected], selection: { ...selection }, asOf: '', version: '',
  onChange: vi.fn(), onRun: vi.fn(), onExpired: vi.fn() }; }
async function mount(input = props()) {
  const outer = scope();
  outer.render(() => OwnerControls(input)); outer.flush();
  await Promise.resolve();
  const child = outer.render(() => OwnerControls(input)) as any;
  const inner = scope();
  const render = () => { const tree = inner.render(() => child.type(inputWithSession())); inner.flush(); return tree; };
  const inputWithSession = () => ({ ...input, session: mocks.session.store.session });
  render();
  return { input, render, outer };
}
beforeEach(() => {
  vi.stubGlobal('window', new EventTarget());
  mocks.session.store.locked = false; mocks.access.denied = false;
  mocks.write.mockReset(); mocks.request.mockReset();
});
afterEach(() => { scopes.splice(0).forEach(scope => scope.dispose()); vi.unstubAllGlobals(); });

it('Q3 freezes editor target, revision and draft across catalog reload, error and new revision', async () => {
  mocks.request.mockResolvedValue({ data: { strategy_id: selected.strategy_id, revision: 1, enabled: true, params_json: { min: 1 } } });
  const owner = await mount();
  button(owner.render(), '配置所选策略').onClick();
  const editorElement = elements(owner.render()).find(node => node.type?.name === 'ConfigEditor');
  expect(editorElement).toBeDefined();
  const editor = scope();
  let tree = editor.render(() => editorElement.type(editorElement.props)); editor.flush();
  await Promise.resolve();
  tree = editor.render(() => editorElement.type(editorElement.props));
  elements(tree).find(node => node.type === 'textarea').props.onChange({ target: { value: '{"min":99}' } });
  for (const next of [undefined, { ...selected, revision: 2 }, { ...selected, strategy_id: 'builtin_02' }]) {
    owner.input.selected = next as Strategy;
    owner.input.rows = next ? [next] : [];
    const retained = elements(owner.render()).find(node => node.type?.name === 'ConfigEditor');
    expect(retained, 'catalog transitions must not unmount the editor').toBeDefined();
    expect(retained.key).toBe(editorElement.key);
    expect(retained.props.strategy).toMatchObject({ strategy_id: 'builtin_01', revision: 1 });
    tree = editor.render(() => retained.type(retained.props)); editor.flush();
    expect(elements(tree).find(node => node.type === 'textarea').props.value).toBe('{"min":99}');
  }
  expect(mocks.request).toHaveBeenCalledTimes(1);
  mocks.write.mockResolvedValue({ data: { strategy_id: 'builtin_01', revision: 2 } });
  button(tree, '保存新修订').onClick();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  expect(mocks.write.mock.calls[0][0]).toMatchObject({
    path: '/api/strategies/builtin_01/config', method: 'PUT',
    body: { expected_revision: 1, enabled: true, params_json: { min: 99 } },
  });
});
it.each(['run', 'page', 'roundtrip', 'popstate'])('Q4 late receipt cannot navigate after %s navigation', async kind => {
  let resolve!: (value: unknown) => void;
  mocks.write.mockImplementation(() => new Promise(done => { resolve = done; }));
  const owner = await mount();
  button(owner.render(), '重新运行').onClick();
  if (kind === 'popstate') window.dispatchEvent(new Event('popstate'));
  else {
    owner.input.selection = { ...selection, ...(kind === 'page' ? { page: 1 } : { run: 'run-previous' }) };
    owner.render();
    if (kind === 'roundtrip') { owner.input.selection = { ...selection }; owner.render(); }
  }
  resolve({ strategy_id: 'builtin_01', strategy_revision: 1, publication_id: 'snap', run_id: 'run-new' });
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  expect(owner.input.onRun).not.toHaveBeenCalled();
  expect(owner.input.onChange).toHaveBeenCalledOnce();
});
it('Q4 unchanged navigation permits the matching receipt', async () => {
  mocks.write.mockResolvedValue({ strategy_id: 'builtin_01', strategy_revision: 1, publication_id: 'snap', run_id: 'run-new' });
  const owner = await mount();
  button(owner.render(), '重新运行').onClick();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  expect(owner.input.onRun).toHaveBeenCalledWith('builtin_01', 'run-new');
});
it('Q3 permission expiry removes the authenticated editor session', async () => {
  const owner = await mount();
  window.dispatchEvent(new Event('private-session-lock'));
  mocks.session.store.locked = true;
  const tree = owner.outer.render(() => OwnerControls(owner.input));
  expect(elements(tree).some(node => node.type?.name === 'AuthenticatedControls')).toBe(false);
});
it.each([[401, 'session_unauthorized', 'private-session-lock'], [403, 'source_forbidden', 'private-source-revoked']] as const)(
  'Q3 config read %s clears the permission session through the shared protocol', async (status, code, event) => {
    const invalidated = vi.fn(); window.addEventListener(event, invalidated);
    mocks.request.mockRejectedValue(new ApiError(status, 'denied', code));
    const owner = await mount();
    button(owner.render(), '配置所选策略').onClick();
    const element = elements(owner.render()).find(node => node.type?.name === 'ConfigEditor');
    const editor = scope();
    editor.render(() => element.type(element.props)); editor.flush();
    await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
    expect(invalidated).toHaveBeenCalledOnce();
    expect(owner.input.onExpired).toHaveBeenCalledOnce();
  },
);
it('Q3 source invalidation aborts an inflight write before its receipt can navigate', async () => {
  let complete!: (value: unknown) => void;
  mocks.write.mockImplementation(() => new Promise(resolve => { complete = resolve; }));
  const owner = await mount();
  button(owner.render(), '重新运行').onClick();
  const signal = mocks.write.mock.calls[0][1] as AbortSignal;
  window.dispatchEvent(new Event('private-source-revoked'));
  expect(signal.aborted).toBe(true);
  complete({ strategy_id: 'builtin_01', strategy_revision: 1, publication_id: 'snap', run_id: 'late' });
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  expect(owner.input.onRun).not.toHaveBeenCalled();
  expect(owner.input.onChange).not.toHaveBeenCalled();
});
