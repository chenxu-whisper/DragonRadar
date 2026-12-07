import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, it } from 'vitest';
import { OverseasCards, EventResults, FlashItems, PopularityItems } from '../../src/features/monitoring/Display';
import { SERIES, type Overseas, type UnusualEvent } from '../../src/features/monitoring/types';

const clocks = { record_id: 'test', revision: 1, published_at: '2026-09-10T08:00:00Z',
  fetched_at: '2026-09-10T08:01:00Z', first_available_at: '2026-09-10T08:02:00Z',
  source_version: 'v1', provenance: 'contemporaneous' as const };
it('renders all five missing index slots without inventing prices', () => {
  const html = renderToStaticMarkup(createElement(OverseasCards, { items: [], asOf: clocks.published_at }));
  for (const series of SERIES) expect(html).toContain(series);
  expect(html.match(/未提供观测/g)).toHaveLength(5);
  expect(html).not.toContain('0.00');
});
it('distinguishes a closed market from an outage and preserves local basis and exact prices', () => {
  const item: Overseas = { ...clocks, record_type: 'overseas', series: 'DJI', local_date: '2026-09-10',
    timezone: 'America/New_York', currency: 'USD', price_basis: 'price_index', market_status: 'closed',
    price: '9007199254740993.123456789012345678', previous_close: null, change_ratio: '-0.0001',
    open: null, high: null, low: null, sparkline: [], unavailable_reason: null };
  const html = renderToStaticMarkup(createElement(OverseasCards, { items: [item], asOf: '2026-09-11T00:00:00Z' }));
  expect(html).toContain('休市');
  expect(html).toContain('America/New_York');
  expect(html).toContain('USD');
  expect(html).toContain(item.price);
  expect(html).toContain('-0.01%');
});
it('renders four statistics from the full filtered denominator, not page length', () => {
  const item: UnusualEvent = { ...clocks, record_type: 'events', scope: 'stock', security_id: 'TEST001',
    sector_id: null, event_type: 'seal', direction: 'buy', rule_version: 'v1', value: '1',
    threshold: '1', unit: 'transition', evidence_kind: 'calculated_observation' };
  const html = renderToStaticMarkup(createElement(EventResults, { items: [item],
    stats: { total: 80, buy: 60, sell: 20, seal_break: 10 }, selection: { snapshot: 'snap', date: '2026-09-10' } }));
  expect(html).toContain('80');
  expect(html).toContain('完整筛选集');
  expect(html).toContain('观察记录，不是正式监管事实');
  expect(html).toContain('view=regulation');
  expect(html).toContain('snapshot=snap');
});
it('keeps flash clocks and publishers explicit with no inferred text license', () => {
  const html = renderToStaticMarkup(createElement(FlashItems, { items: [{ ...clocks, record_type: 'flash',
    publisher: 'cls', title: 'TEST FLASH', url: 'https://example.test', content: null, content_license: null }] }));
  expect(html).toContain('TEST FLASH');
  expect(html).toContain('首次可用');
  expect(html).toContain('抓取');
  expect(html).toContain('未提供授权正文');
  expect(html).toContain('财联社');
});
it('does not fill missing popularity ranks or round the heat value', () => {
  const html = renderToStaticMarkup(createElement(PopularityItems, { items: [{ ...clocks, record_type: 'popularity',
    ranking_id: 'hot', subject_id: 'TEST001', rank: 12, heat: '123.000000000000000001', heat_unit: 'provider_score' }] }));
  expect(html).toContain('123.000000000000000001');
  expect(html).toContain('12');
  expect(html.match(/<tbody>.*<\/tbody>/)?.[0].match(/<tr>/g)).toHaveLength(1);
});
it('shows the provided sparkline without requiring disclosure and preserves raw ratio', () => {
  const item: Overseas = { ...clocks, record_type: 'overseas', series: 'DJI', local_date: '2026-09-10',
    timezone: 'America/New_York', currency: 'USD', price_basis: 'price_index', market_status: 'closed',
    price: '123', previous_close: null, change_ratio: '0.000000000000000001',
    open: null, high: null, low: null, sparkline: [{ at: clocks.published_at, price: '123' }], unavailable_reason: null };
  const html = renderToStaticMarkup(createElement(OverseasCards, { items: [item], asOf: clocks.published_at }));
  const start = html.indexOf('<svg');
  expect(start).toBeGreaterThan(0);
  expect(html.slice(0, start).lastIndexOf('<details')).toBeLessThan(html.slice(0, start).lastIndexOf('</details>'));
  expect(html).toContain('0.000000000000000001');
  expect(html).toContain('<circle');
});
