import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useMonitoring } from '../../src/features/monitoring/useMonitoring';
import type { Query } from '../../src/features/monitoring/types';

// Lightweight hook scheduler, following the existing node-only hook tests.
const hooks = vi.hoisted(() => ({
  slots: [] as any[], cursor: 0, pending: [] as (() => void)[], updates: 0, read: vi.fn(), revoke: vi.fn(),
}));
vi.mock('../../src/hooks/useResource', () => ({
  useAccess: () => ({ denied: false, epoch: 0, revoke: hooks.revoke }),
}));
vi.mock('../../src/features/review/SessionContext', () => ({
  useSession: () => ({ enabled: false, store: { locked: false, epoch: 0 } }),
}));
vi.mock('react', async original => ({
  ...await original<typeof import('react')>(),
  useState: (initial: any) => {
    const index = hooks.cursor++;
    if (!(index in hooks.slots)) hooks.slots[index] = typeof initial === 'function' ? initial() : initial;
    return [hooks.slots[index], (next: any) => {
      hooks.slots[index] = typeof next === 'function' ? next(hooks.slots[index]) : next;
      hooks.updates++;
    }];
  },
  useRef: (initial: unknown) => {
    const index = hooks.cursor++;
    return hooks.slots[index] ??= { current: initial };
  },
  useEffect: (effect: () => void | (() => void), deps: unknown[]) => {
    const index = hooks.cursor++, prior = hooks.slots[index];
    if (prior && deps.every((value, i) => Object.is(value, prior.deps[i]))) return;
    hooks.pending.push(() => {
      prior?.cleanup?.();
      hooks.slots[index] = { deps, cleanup: effect() };
    });
  },
}));
vi.mock('../../src/features/monitoring/client', async original => ({
  ...await original<typeof import('../../src/features/monitoring/client')>(),
  readMonitoring: hooks.read,
}));
const now = '2026-11-25T02:00:00.000Z';
const selection = { date: '2026-11-25', snapshot: 'publication', publicationAsOf: now, refreshToken: 0 };
let latest: boolean;
let kind: Query['kind'];
let nav: { onLine: boolean };
let win: EventTarget;
function render() {
  hooks.cursor = 0;
  const value = useMonitoring({ kind, source_id: 'licensed', page_size: 50 }, selection, latest);
  hooks.pending.splice(0).forEach(effect => effect());
  return value;
}
beforeEach(() => {
  vi.useFakeTimers(); vi.setSystemTime(new Date(now));
  hooks.slots = []; hooks.pending = []; hooks.cursor = 0; hooks.updates = 0;
  latest = true; kind = 'events';
  nav = { onLine: true }; win = new EventTarget();
  vi.stubGlobal('navigator', nav); vi.stubGlobal('window', win);
  vi.stubGlobal('document', Object.assign(new EventTarget(), { visibilityState: 'visible' }));
  hooks.read.mockReset().mockImplementation(async (query: Query) => ({
    quality_flags: [], data: { batch_id: 'batch-a', cutoff: now, ingested_at: now,
      page: query.page, page_size: 50, total: 65, items: [] },
  }));
});
afterEach(() => {
  for (const slot of hooks.slots) slot?.cleanup?.();
  vi.unstubAllGlobals(); vi.useRealTimers();
});
it.each([['events', 31000], ['overseas', 301000]] as const)(
  'ages visible offline %s data using real now without a new read', async (selectedKind, elapsed) => {
    kind = selectedKind; render(); await vi.advanceTimersByTimeAsync(0);
    expect(render().response?.data?.batch_id).toBe('batch-a');
    nav.onLine = false; win.dispatchEvent(new Event('offline'));
    const updates = hooks.updates;
    await vi.advanceTimersByTimeAsync(elapsed);
    expect(hooks.updates).toBeGreaterThan(updates);
    const current = render();
    expect(current.freshnessAsOf).toBe(new Date(Date.parse(now) + elapsed).toISOString());
    expect(current.asOf).toBe(now);
    expect(current.response?.data?.batch_id).toBe('batch-a');
    expect(hooks.read).toHaveBeenCalledTimes(1);
  },
);
it('ages latest data while a later read is unresolved', async () => {
  render(); await vi.advanceTimersByTimeAsync(0);
  hooks.read.mockImplementation(() => new Promise(() => {}));
  await vi.advanceTimersByTimeAsync(61000);
  expect(render().freshnessAsOf).toBe('2026-11-25T02:01:01.000Z');
  expect(hooks.read).toHaveBeenCalledTimes(2);
});
it('historical freshness stays bound and does not start a display ticker', async () => {
  latest = false; render(); await vi.advanceTimersByTimeAsync(0);
  const updates = hooks.updates;
  await vi.advanceTimersByTimeAsync(600000);
  expect(hooks.updates).toBe(updates);
  expect(render().freshnessAsOf).toBe(now);
  expect(hooks.read).toHaveBeenCalledTimes(1);
});
it('latest pagination binds freshness and reads to its original cutoff and batch', async () => {
  render(); await vi.advanceTimersByTimeAsync(0);
  render().changePage(2); render(); await vi.advanceTimersByTimeAsync(0);
  const updates = hooks.updates;
  await vi.advanceTimersByTimeAsync(600000);
  const current = render();
  expect(current.freshnessAsOf).toBe(now);
  expect(current.page).toBe(2);
  expect(hooks.updates).toBe(updates);
  expect(hooks.read).toHaveBeenCalledTimes(2);
  expect(hooks.read.mock.calls[1][0]).toMatchObject({ batch_id: 'batch-a', as_of: now, page: 2 });
});
