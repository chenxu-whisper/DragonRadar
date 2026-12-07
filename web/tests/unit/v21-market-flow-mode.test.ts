import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import RealtimePanel from '../../src/features/realtime/RealtimePanel';

const probe = vi.hoisted(() => ({ resource: vi.fn(), live: false, pins: {} as Record<string, string> }));
vi.mock('react', async original => {
  const react = await original<typeof import('react')>();
  return { ...react, useState: (initial: unknown) => {
    if (initial === false) return react.useState(probe.live);
    if (initial && typeof initial === 'object' && 'flowBatchId' in initial && initial.flowBatchId === undefined)
      return react.useState(probe.pins);
    return react.useState(initial);
  } };
});
vi.mock('../../src/features/realtime/useRealtimeResource', () => ({ useRealtimeResource: probe.resource }));
vi.mock('../../src/features/realtime/useAnomalyPages', () => ({
  useAnomalyPages: () => ({ loading: false, refresh: vi.fn(), hasMore: false }),
}));
beforeEach(() => {
  vi.useFakeTimers(); vi.setSystemTime(new Date('2026-11-25T02:00:00Z'));
  probe.resource.mockReset().mockReturnValue({ loading: false, refresh: vi.fn() });
  probe.live = false; probe.pins = {};
});
afterEach(() => vi.useRealTimers());
const props = { date: '2026-11-25', securityIds: ['a'], sectorId: 'topic',
  publicationSnapshot: 'frozen', publicationAsOf: '2026-11-25T01:00:00Z' };
it('offers an explicit intraday mode but starts with no unbound flow request', () => {
  const html = renderToStaticMarkup(createElement(RealtimePanel, props));
  expect(html).toContain('资金流读取模式');
  expect(html).toContain('盘后固定');
  expect(probe.resource.mock.calls[2][0]).toBeNull();
});
it('live flow alone removes PIT and batch, polls once a minute and leaves other evidence frozen', () => {
  probe.live = true;
  probe.pins = { sourceId: 'licensed', flowBatchId: 'old' };
  renderToStaticMarkup(createElement(RealtimePanel, props));
  const [path, , interval] = probe.resource.mock.calls[2];
  const query = new URL(path, 'http://test').searchParams;
  expect(query.get('source_id')).toBe('licensed');
  expect(query.has('batch_id')).toBe(false);
  expect(query.has('as_of')).toBe(false);
  expect(interval).toBe(60000);
  expect(new URL(probe.resource.mock.calls[0][0], 'http://test').searchParams.get('as_of')).toBe(props.publicationAsOf);
});
it('historical dates disable intraday mode and retain explicit frozen pins', () => {
  probe.pins = { sourceId: 'licensed', flowBatchId: 'old' };
  const html = renderToStaticMarkup(createElement(RealtimePanel, { ...props, date: '2026-11-24' }));
  expect(html).toMatch(/<option[^>]*value="intraday"[^>]*disabled/);
  const [path, , interval] = probe.resource.mock.calls[2];
  expect(new URL(path, 'http://test').searchParams.get('batch_id')).toBe('old');
  expect(interval).toBeNull();
});
