import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, it, vi } from 'vitest';
import { MonitoringOverview } from '../../src/features/monitoring/Monitoring';

const state = vi.hoisted(() => ({ clock: '2026-11-25T02:05:01Z' }));
vi.mock('../../src/features/monitoring/config', () => ({
  configuredSources: () => ({ sources: {
    overseas: [{ source_id: 'licensed', label: 'Licensed' }],
    events: [{ source_id: 'licensed', label: 'Licensed' }], flash: [], popularity: [],
  } }),
}));
vi.mock('../../src/features/monitoring/useMonitoring', () => ({
  useMonitoring: (base: { kind: string }) => ({
    asOf: '2026-11-25T02:00:00Z', freshnessAsOf: state.clock, page: 1, paused: true,
    response: { data: {
      cutoff: '2026-11-25T02:00:00Z', ingested_at: '2026-11-25T02:00:00Z',
      complete: true, batch_id: 'archive', source_batch_id: 'source-batch', total: 1, page_size: 50,
      items: base.kind === 'events' ? [] : [{
        record_type: 'overseas', series: 'DJI', price: '123', change_ratio: null, market_status: 'open',
        published_at: '2026-11-25T02:00:00Z', fetched_at: '2026-11-25T02:00:00Z',
        first_available_at: '2026-11-25T02:00:00Z', source_version: 'v1', revision: 1, provenance: 'contemporaneous',
        local_date: '2026-11-25', timezone: 'America/New_York', currency: 'USD', price_basis: 'price_index', sparkline: [],
      }],
    } },
  }),
}));
const selection = { date: '2026-11-25', snapshot: 'publication', publicationAsOf: '2026-11-25T02:00:00Z', refreshToken: 0 };
it('uses the display clock for both archive and overseas freshness without rewriting read identity', () => {
  state.clock = '2026-11-25T02:05:01Z';
  const html = renderToStaticMarkup(createElement(MonitoringOverview, selection));
  expect(html.match(/归档已旧/g)).toHaveLength(2);
  expect(html).toContain('观测已旧');
  expect(html).not.toContain('归档在刷新间隔内');
  expect(html).toContain('读取截止 2026-11-25T02:00:00Z');
});
it('renders bound historical or page freshness as fresh despite the current wall clock', () => {
  state.clock = selection.publicationAsOf;
  const html = renderToStaticMarkup(createElement(MonitoringOverview, selection));
  expect(html.match(/归档在刷新间隔内/g)).toHaveLength(2);
  expect(html).not.toContain('观测已旧');
});
