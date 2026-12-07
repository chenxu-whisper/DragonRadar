import { afterEach, describe, expect, it, vi } from 'vitest';
import { request } from '../../src/api';

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe('v2.1 shared read boundary', () => {
  it.each([
    '/api/limit-up/ladder-summary?date=2026-11-25&snapshot_id=pub',
    '/api/market/overseas-index?source_id=licensed&as_of=2026-11-25T00:00:00Z',
    '/api/market/unusual-events?source_id=licensed&as_of=2026-11-25T00:00:00Z',
    '/api/news/flash?source_id=licensed&as_of=2026-11-25T00:00:00Z&publisher=cls',
    '/api/news/popularity?source_id=licensed&as_of=2026-11-25T00:00:00Z&ranking_id=active',
    '/api/strategies?date=2026-11-25&snapshot_id=pub',
    '/api/strategies/builtin_01/results?run_id=run',
    '/api/strategies/builtin_01/config?revision=1',
    '/api/stock/000001/factor-detail?run_id=run',
  ])('passes %s to the owning domain parser', async path => {
    vi.stubEnv('VITE_RESET_WORKBENCH', '1');
    const payload = { data: null, quality_flags: ['input_unavailable'] };
    const fetcher = vi.fn().mockResolvedValue(Response.json(payload));
    vi.stubGlobal('fetch', fetcher);
    await expect(request(path)).resolves.toEqual(payload);
    expect(fetcher).toHaveBeenCalledWith(path, expect.objectContaining({
      method: 'GET', credentials: 'same-origin', cache: 'no-store',
    }));
  });

  it.each([
    '/api/limit-up/ladder-summary-write',
    '/api/market/overseas-index/ingest',
    '/api/market/unusual-events-delete',
    'https://example.test/api/news/flash',
    '/api/strategies/custom',
    '/api/strategies/reload-all',
    '/api/strategies/ai-create',
    '/api/strategies/builtin_01/run',
    '/api/strategies/builtin_01/results/write',
    '/api/stock/000001/factor-detail/edit',
  ])('rejects undeclared operation %s before fetch', async path => {
    const fetcher = vi.fn();
    vi.stubGlobal('fetch', fetcher);
    await expect(request(path)).rejects.toMatchObject({ status: 400 });
    expect(fetcher).not.toHaveBeenCalled();
  });
});
