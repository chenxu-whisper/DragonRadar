import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useRealtimeResource } from '../../src/features/realtime/useRealtimeResource';
import { ApiError } from '../../src/api';

const hooks = vi.hoisted(() => ({
  effects: [] as (() => void | (() => void))[],
  values: [] as unknown[],
  request: vi.fn(),
  revoke: vi.fn(),
}));
vi.mock('react', async original => ({
  ...await original<typeof import('react')>(),
  useState: (initial: unknown) => {
    let value = initial;
    return [value, (next: unknown) => {
      value = typeof next === 'function' ? next(value) : next;
      hooks.values.push(value);
    }];
  },
  useRef: (current: unknown) => ({ current }),
  useEffect: (effect: () => void | (() => void)) => hooks.effects.push(effect),
}));
vi.mock('../../src/hooks/useResource', () => ({
  useAccess: () => ({ denied: false, epoch: 0, revoke: hooks.revoke }),
}));
vi.mock('../../src/features/review/SessionContext', () => ({
  useSession: () => ({ enabled: false, store: {} }),
}));
vi.mock('../../src/features/realtime/client', () => ({ requestRealtime: hooks.request }));

let cleanup: (() => void) | undefined;
let doc: EventTarget & { visibilityState: string };
let win: EventTarget;
let nav: { onLine: boolean };
beforeEach(() => {
  vi.useFakeTimers();
  hooks.effects = []; hooks.values = []; hooks.request.mockReset(); hooks.revoke.mockClear();
  doc = Object.assign(new EventTarget(), { visibilityState: 'visible' });
  win = new EventTarget(); nav = { onLine: true };
  vi.stubGlobal('document', doc); vi.stubGlobal('window', win); vi.stubGlobal('navigator', nav);
});
afterEach(() => { cleanup?.(); cleanup = undefined; vi.unstubAllGlobals(); vi.useRealTimers(); });
function mount(interval: number | null = 60000, expiresAt?: number) {
  useRealtimeResource('/api/market/sector-flow/intraday?source_id=feed', 0, interval, expiresAt);
  cleanup = hooks.effects[0]() || undefined;
}
it('reads latest at sixty seconds without overlapping or polling fixed history', async () => {
  hooks.request.mockResolvedValue('batch-one');
  mount();
  await vi.advanceTimersByTimeAsync(0);
  expect(hooks.request).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(59999);
  expect(hooks.request).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(hooks.request).toHaveBeenCalledTimes(2);
  cleanup?.();
  hooks.effects = []; hooks.request.mockClear();
  mount(null);
  await vi.advanceTimersByTimeAsync(180000);
  expect(hooks.request).toHaveBeenCalledTimes(1);
});
it.each(['hidden', 'offline'])('pauses %s and ignores late completion after resume and disposal', async reason => {
  const resolvers: ((value: string) => void)[] = [];
  hooks.request.mockImplementation(() => new Promise<string>(resolve => resolvers.push(resolve)));
  mount();
  await vi.advanceTimersByTimeAsync(0);
  const signal = hooks.request.mock.calls[0][1].signal as AbortSignal;
  if (reason === 'hidden') { doc.visibilityState = 'hidden'; doc.dispatchEvent(new Event('visibilitychange')); }
  else { nav.onLine = false; win.dispatchEvent(new Event('offline')); }
  expect(signal.aborted).toBe(true);
  await vi.advanceTimersByTimeAsync(180000);
  expect(hooks.request).toHaveBeenCalledTimes(1);
  doc.visibilityState = 'visible'; nav.onLine = true; win.dispatchEvent(new Event('online'));
  await vi.advanceTimersByTimeAsync(0);
  resolvers[0]('late'); resolvers[1]('current');
  await vi.advanceTimersByTimeAsync(0);
  expect(hooks.values).not.toContainEqual(expect.objectContaining({ data: 'late' }));
  expect(hooks.values).toContainEqual(expect.objectContaining({ data: 'current' }));
  await vi.advanceTimersByTimeAsync(60000);
  cleanup?.();
  resolvers[2]('disposed');
  await vi.advanceTimersByTimeAsync(0);
  expect(hooks.values).not.toContainEqual(expect.objectContaining({ data: 'disposed' }));
});
it('keeps source revocation fail closed and stops polling until explicit recheck', async () => {
  hooks.request.mockRejectedValue(new ApiError(403, 'denied', 'FORBIDDEN'));
  mount();
  await vi.advanceTimersByTimeAsync(180000);
  expect(hooks.request).toHaveBeenCalledTimes(1);
  expect(hooks.values).toContainEqual(expect.objectContaining({ error: expect.objectContaining({ status: 403 }) }));
});
it('expires live work at Beijing midnight and cannot resume it after a suspended page wakes', async () => {
  let resolve: (value: string) => void = () => {};
  hooks.request.mockImplementation(() => new Promise<string>(done => { resolve = done; }));
  mount(60000, Date.now() + 1000);
  await vi.advanceTimersByTimeAsync(0);
  const signal = hooks.request.mock.calls[0][1].signal as AbortSignal;
  await vi.advanceTimersByTimeAsync(1000);
  expect(signal.aborted).toBe(true);
  win.dispatchEvent(new Event('online'));
  resolve('yesterday-late');
  await vi.advanceTimersByTimeAsync(120000);
  expect(hooks.request).toHaveBeenCalledTimes(1);
  expect(hooks.values).not.toContainEqual(expect.objectContaining({ data: 'yesterday-late' }));
});
it('does not send a request when a StrictMode setup is synchronously cleaned up', async () => {
  hooks.request.mockResolvedValue('unused');
  mount();
  cleanup?.();
  await vi.advanceTimersByTimeAsync(0);
  expect(hooks.request).not.toHaveBeenCalled();
});
