import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { HookScope } from './helpers/quality-hooks';
import { useMonitoring } from '../../src/features/monitoring/useMonitoring';
import { ApiError } from '../../src/api';
const mocks = vi.hoisted(() => ({
  read: vi.fn(),
  access: { denied: false, epoch: 0, revoke: vi.fn(), retry: vi.fn() },
  session: { enabled: true, store: { locked: false, epoch: 0 } },
}));
vi.mock('react', async original => ({
  ...await original<typeof import('react')>(), ...await import('./helpers/quality-hooks'),
}));
vi.mock('../../src/hooks/useResource', () => ({ useAccess: () => mocks.access }));
vi.mock('../../src/features/review/SessionContext', () => ({ useSession: () => mocks.session }));
vi.mock('../../src/features/monitoring/client', async original => ({
  ...await original<typeof import('../../src/features/monitoring/client')>(), readMonitoring: mocks.read,
}));
const scopes: HookScope[] = [];
const selection = { snapshot: 'snap', date: '2026-11-25', publicationAsOf: '2026-11-25T02:00:00Z', refreshToken: 0 };
const archive = (batch_id = 'old') => ({ data: { batch_id, total: 100, page_size: 50, items: [] } });
function mount(kind: 'events' | 'overseas', latest = true) {
  const scope = new HookScope(); scopes.push(scope);
  const input = { ...selection };
  const render = () => {
    const result = scope.render(() => useMonitoring({ kind, source_id: 'shared', page_size: 50 }, input, latest));
    scope.flush();
    return result;
  };
  render();
  return { render, input };
}
beforeEach(() => {
  vi.useFakeTimers(); vi.setSystemTime(new Date('2026-11-25T02:00:00Z'));
  vi.stubGlobal('document', Object.assign(new EventTarget(), { visibilityState: 'visible' }));
  vi.stubGlobal('window', new EventTarget()); vi.stubGlobal('navigator', { onLine: true });
  mocks.access.denied = false; mocks.access.epoch = 0;
  mocks.session.enabled = true; mocks.session.store.locked = false; mocks.session.store.epoch = 0;
  mocks.access.revoke.mockImplementation(() => { mocks.access.denied = true; });
  mocks.read.mockReset(); mocks.read.mockResolvedValue(archive());
});
afterEach(() => { scopes.splice(0).forEach(scope => scope.dispose()); vi.unstubAllGlobals(); vi.useRealTimers(); });

it.each([true, false])('Q2 source 403 clears sibling archive and pinned page, stops polling until Access retry (private=%s)', async enabled => {
  mocks.session.enabled = enabled;
  const overseas = mount('overseas'), events = mount('events');
  await vi.advanceTimersByTimeAsync(0);
  events.render().changePage(2); events.render();
  await vi.advanceTimersByTimeAsync(0);
  expect(events.render().response?.data).toBeDefined();
  mocks.read.mockRejectedValue(new ApiError(403, 'revoked', 'source_forbidden'));
  await vi.advanceTimersByTimeAsync(300000);
  expect(overseas.render().response).toBeUndefined();
  expect(overseas.render().page).toBe(1);
  expect(events.render().response).toBeUndefined();
  expect(events.render().page).toBe(1);
  expect(mocks.access.revoke).toHaveBeenCalledOnce();
  const count = mocks.read.mock.calls.length;
  window.dispatchEvent(new Event('online'));
  overseas.input.refreshToken++; overseas.render(); events.render();
  await vi.advanceTimersByTimeAsync(600000);
  expect(mocks.read).toHaveBeenCalledTimes(count);
  mocks.access.epoch++; mocks.access.denied = false;
  mocks.read.mockResolvedValue(archive('fresh'));
  overseas.render(); events.render();
  await vi.advanceTimersByTimeAsync(0);
  expect(overseas.render().response?.data?.batch_id).toBe('fresh');
  const query = mocks.read.mock.calls.at(-1)![0];
  expect(query.page).toBe(1); expect(query.batch_id).toBeUndefined();
});
it('Q2 source rejection synchronously aborts sibling inflight and discards late success before rerender', async () => {
  let complete!: (value: unknown) => void;
  mocks.read.mockImplementation(query => query.kind === 'overseas'
    ? new Promise(resolve => { complete = resolve; }) : Promise.resolve(archive()));
  const overseas = mount('overseas'), events = mount('events');
  await vi.advanceTimersByTimeAsync(0);
  const signal = mocks.read.mock.calls.find(([query]) => query.kind === 'overseas')![1] as AbortSignal;
  mocks.read.mockRejectedValue(new ApiError(403, 'revoked', 'source_forbidden'));
  await vi.advanceTimersByTimeAsync(30000);
  expect(signal.aborted).toBe(true);
  complete(archive('late'));
  await vi.advanceTimersByTimeAsync(0);
  expect(overseas.render().response).toBeUndefined();
  expect(events.render().response).toBeUndefined();
});
it('Q2 owner 401 locks session without revoking source access and clears all visible streams', async () => {
  const lock = vi.fn(); window.addEventListener('private-session-lock', lock);
  const overseas = mount('overseas'), events = mount('events');
  await vi.advanceTimersByTimeAsync(0);
  mocks.read.mockRejectedValue(new ApiError(401, 'expired', 'session_unauthorized'));
  await vi.advanceTimersByTimeAsync(30000);
  expect(lock).toHaveBeenCalledOnce();
  expect(mocks.access.revoke).not.toHaveBeenCalled();
  expect(overseas.render().response).toBeUndefined();
  events.render();
  const count = mocks.read.mock.calls.length;
  await vi.advanceTimersByTimeAsync(600000);
  expect(mocks.read).toHaveBeenCalledTimes(count);
});
it('Q2 unrelated private FORBIDDEN stops that read without revoking the source', async () => {
  mocks.read.mockRejectedValue(new ApiError(403, 'forbidden', 'FORBIDDEN'));
  mount('events');
  await vi.advanceTimersByTimeAsync(600000);
  expect(mocks.access.revoke).not.toHaveBeenCalled();
  expect(mocks.read).toHaveBeenCalledOnce();
});
it('Q2 transient errors still back off without access revocation', async () => {
  mocks.read.mockRejectedValue(new ApiError(503));
  mount('events');
  await vi.advanceTimersByTimeAsync(59999);
  expect(mocks.read).toHaveBeenCalledOnce();
  await vi.advanceTimersByTimeAsync(1);
  expect(mocks.read).toHaveBeenCalledTimes(2);
  expect(mocks.access.revoke).not.toHaveBeenCalled();
});
