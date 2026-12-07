import { afterEach, expect, it, vi } from 'vitest';
import { commandFor, strategyWrite } from '../../src/features/strategies/owner-client';
afterEach(() => vi.unstubAllGlobals());
it.each([
  [401, 'session_unauthorized', 'private-session-lock'],
  [403, 'source_forbidden', 'private-source-revoked'],
  [403, 'csrf_forbidden', null],
  [409, 'VERSION_CONFLICT', null],
] as const)('Q3 owner write %s/%s preserves status and classifies permission invalidation', async (status, code, event) => {
  const win = new EventTarget(), lock = vi.fn(), revoked = vi.fn();
  win.addEventListener('private-session-lock', lock); win.addEventListener('private-source-revoked', revoked);
  vi.stubGlobal('window', win);
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status, json: async () => ({ code }) }));
  await expect(strategyWrite(commandFor('/api/strategies/builtin_01/run', {}))).rejects.toMatchObject({ status, code });
  expect(lock).toHaveBeenCalledTimes(event === 'private-session-lock' ? 1 : 0);
  expect(revoked).toHaveBeenCalledTimes(event === 'private-source-revoked' ? 1 : 0);
});
