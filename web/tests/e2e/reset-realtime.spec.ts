import { expect, test, type Page, type Route } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';

import { ID, mockMarket, snapshot } from '../fixtures/market';

const DATE = '2026-09-10';
const SECURITY = 'TEST001';
const SECTOR = 'SEC001';
const SOURCE = 'licensed-feed';
const BATCH = 'batch-1';
type RealtimeResourceName = 'quotes' | 'minutes' | 'anomalies' | 'flow';

type MockOptions = {
  failFirstQuote?: boolean;
  revokeFirstQuote?: boolean;
  flowGap?: boolean;
  flowMixedUnits?: boolean;
  minuteMultiSource?: boolean;
  nullResources?: RealtimeResourceName[];
  anomalyPages?: boolean;
};

function realtimeEnvelope(
  data: unknown,
  changes: Record<string, unknown> = {},
) {
  return {
    trade_date: DATE,
    as_of: snapshot.as_of,
    snapshot_id: null,
    source: SOURCE,
    source_version: 'v1',
    coverage: { expected: 1, valid: 1, excluded: 0, missing: 0 },
    quality_flags: [],
    rule_version: null,
    basis: {
      unit: null,
      currency: null,
      price_type: 'raw',
      benchmark: null,
    },
    data,
    ...changes,
  };
}

async function mockRealtime(page: Page, options: MockOptions = {}) {
  let quoteAttempts = 0;
  const requests: { method: string; path: string }[] = [];
  const isNull = (name: RealtimeResourceName) => options.nullResources?.includes(name);
  await page.route('**/api/realtime/**', route => respond(route));
  await page.route('**/api/market/sector-flow/intraday?**', route => respond(route));
  // Task 28 overview-only research section: stub its sole request so the
  // visual/console-clean tests do not see an unstubbed 404.
  await page.route('**/api/market/sentiment/research?**', route =>
    route.fulfill({ json: realtimeEnvelope(null, {
      snapshot_id: ID,
      quality_flags: ['materialization_unavailable'],
    }) }));

  async function respond(route: Route) {
    const request = route.request();
    const url = new URL(request.url());
    const envelope = (data: unknown, changes: Record<string, unknown> = {}) =>
      realtimeEnvelope(data, {
        ...changes,
        ...(data === null && url.searchParams.has('source_id')
          ? { source: url.searchParams.get('source_id') } : {}),
        as_of: url.searchParams.get('as_of') ?? snapshot.as_of,
      });
    requests.push({ method: request.method(), path: url.pathname });
    if (request.method() !== 'GET') {
      return route.fulfill({ status: 405, json: { code: 'METHOD_NOT_ALLOWED' } });
    }
    if (url.pathname === '/api/realtime/quotes') {
      quoteAttempts += 1;
      if (options.failFirstQuote && quoteAttempts === 1) {
        return route.fulfill({ status: 503, json: { code: 'STORAGE_UNAVAILABLE' } });
      }
      if (options.revokeFirstQuote && quoteAttempts === 1) {
        return route.fulfill({ status: 403, json: { code: 'FORBIDDEN' } });
      }
      if (isNull('quotes')) {
        return route.fulfill({ json: envelope(null, {
          trade_date: null,
          source: null,
          source_version: null,
          coverage: { expected: 1, valid: 0, excluded: 0, missing: 1 },
          quality_flags: ['no_data'],
        }) });
      }
      return route.fulfill({ json: envelope({
        quote_batch_id: BATCH,
        source_event_at: '2026-09-10T01:30:00Z',
        received_at: '2026-09-10T01:30:05Z',
        delay_ms: 5000,
        status: 'delayed',
        quotes: [{
          security_id: SECURITY,
          last: 10.25,
          bid: null,
          ask: null,
          bid_size: null,
          ask_size: null,
          volume: 0,
          amount: 0,
          order_book_status: 'unavailable',
          order_book_unavailable_reason: 'field_not_authorized',
        }],
      }, {
        trade_date: null,
        quality_flags: ['delayed'],
      }) });
    }
    if (url.pathname === '/api/realtime/minutes') {
      if (isNull('minutes')) {
        return route.fulfill({ json: envelope(null, {
          source: null,
          source_version: null,
          coverage: { expected: 3, valid: 0, excluded: 0, missing: 3 },
          quality_flags: ['no_data'],
        }) });
      }
      if (options.minuteMultiSource) {
        return route.fulfill({ json: envelope({
          status: 'incomplete',
          bars: [
            minute('2026-09-10T01:30:00Z', 10, 'alpha-feed', 'alpha-batch'),
            minute('2026-09-10T01:32:00Z', 12, 'alpha-feed', 'alpha-batch'),
            minute('2026-09-10T01:30:00Z', 20, 'beta-feed', 'beta-batch'),
            minute('2026-09-10T01:31:00Z', 21, 'beta-feed', 'beta-batch'),
          ],
        }, {
          source: null,
          source_version: null,
          coverage: { expected: 6, valid: 4, excluded: 0, missing: 2 },
          quality_flags: ['stream_gap'],
        }) });
      }
      return route.fulfill({ json: envelope({
        status: 'incomplete',
        bars: [
          minute('2026-09-10T01:30:00Z', 10),
          minute('2026-09-10T01:32:00Z', 10.25),
        ],
      }, {
        coverage: { expected: 3, valid: 2, excluded: 0, missing: 1 },
        quality_flags: ['stream_gap'],
      }) });
    }
    if (url.pathname === '/api/realtime/anomalies') {
      if (options.anomalyPages) {
        const cursor = url.searchParams.get('cursor');
        const top = cursor === 'page-2' ? 11 : cursor === 'page-1' ? 61 : 111;
        const count = cursor === 'page-2' ? 11 : 50;
        return route.fulfill({ json: envelope({
          status: 'complete',
          events: Array.from({ length: count }, (_, index) => ({
            event_id: `event-${String(top - index).padStart(3, '0')}`,
            batch_id: `batch-${top - index}`, security_id: SECURITY,
            rule_version: top - index === 111 ? 'relative-volume-v1' : 'return-v1',
            event_at: '2026-09-10T01:32:00Z', available_at: '2026-09-10T01:32:02Z',
            metric: top - index === 111 ? 'relative_volume' : 'window_return',
            window: 3, value: top - index === 111 ? 2 : 0.03,
            threshold: top - index === 111 ? 1.5 : 0.02, quality: 'complete',
          })),
          next_cursor: cursor === 'page-2' ? null : cursor === 'page-1' ? 'page-2' : 'page-1',
        }, { source_version: null, coverage: { expected: count, valid: count, excluded: 0, missing: 0 } }) });
      }
      if (isNull('anomalies')) {
        return route.fulfill({ json: envelope(null, {
          source: null,
          source_version: null,
          coverage: null,
          quality_flags: ['no_data'],
        }) });
      }
      return route.fulfill({ json: envelope({
        status: 'complete',
        events: [{
          event_id: 'event-1',
          batch_id: BATCH,
          security_id: SECURITY,
          rule_version: 'return-v1',
          event_at: '2026-09-10T01:32:00Z',
          available_at: '2026-09-10T01:32:02Z',
          metric: 'window_return',
          window: 2,
          value: 0.025,
          threshold: 0.02,
          quality: 'incomplete',
        }],
        next_cursor: null,
      }, {
        source_version: null,
      }) });
    }
    if (url.pathname === '/api/market/sector-flow/intraday') {
      if (isNull('flow')) {
        return route.fulfill({ json: envelope(null, {
          coverage: { expected: 1, valid: 0, excluded: 0, missing: 1 },
          quality_flags: ['no_data'],
        }) });
      }
      const points = options.flowMixedUnits
        ? [
          flowPoint('2026-09-10T01:30:00Z', 0, null, 'CNY'),
          flowPoint('2026-09-10T01:31:00Z', 10, null, 'USD'),
          flowPoint('2026-09-10T01:32:00Z', null, 'field_not_authorized', 'CNY'),
        ]
        : options.flowGap ? [
          flowPoint('2026-09-10T01:30:00Z', 1, null),
          flowPoint('2026-09-10T01:31:00Z', null, 'field_not_authorized'),
          flowPoint('2026-09-10T01:32:00Z', 2, null),
        ]
        : [flowPoint(
          '2026-09-10T01:30:00Z',
          null,
          'field_not_authorized',
        )];
      const unavailableReason = points.find(point => point.net_inflow === null)
        ?.unavailable_reason;
      return route.fulfill({ json: envelope({
        status: unavailableReason ? 'unavailable' : 'complete',
        points,
      }, {
        coverage: {
          expected: points.length,
          valid: points.length,
          excluded: 0,
          missing: 0,
        },
        quality_flags: unavailableReason ? [unavailableReason] : [],
        basis: {
          unit: options.flowMixedUnits ? null : 'CNY',
          currency: options.flowMixedUnits ? null : 'CNY',
          price_type: 'raw',
          benchmark: null,
        },
      }) });
    }
    return route.fulfill({ status: 404, json: { code: 'NOT_FOUND' } });
  }

  return requests;
}

function flowPoint(
  eventAt: string,
  netInflow: number | null,
  unavailableReason: string | null,
  unit = 'CNY',
) {
  return {
    batch_id: BATCH,
    source_id: SOURCE,
    source_version: 'v1',
    sector: SECTOR,
    event_at: eventAt,
    available_at: eventAt,
    net_inflow: netInflow,
    unit,
    unavailable_reason: unavailableReason,
    basis: 'interval',
    amount: netInflow,
    currency: unit,
    interval_start_at: new Date(Date.parse(eventAt) - 60_000).toISOString(),
    source_sequence: null,
    session_id: 'morning',
    counter_id: null,
    continuity: unavailableReason ? 'gap' : 'contiguous',
    raw_unavailable_reason: unavailableReason,
    interval_basis: 'interval',
    interval_net_inflow: netInflow,
    interval_unavailable_reason: unavailableReason,
  };
}

function minute(
  eventAt: string,
  close: number,
  source = SOURCE,
  batch = BATCH,
) {
  return {
    batch_id: batch,
    source_id: source,
    source_version: 'v1',
    security_id: SECURITY,
    event_at: eventAt,
    received_at: eventAt,
    available_at: eventAt,
    open: close,
    high: close,
    low: close,
    close,
    volume: 0,
    amount: 0,
    revision: 1,
    final: true,
  };
}

async function openSelected(page: Page) {
  await page.goto(
    `/?view=overview&snapshot=${ID}&date=${DATE}&security=${SECURITY}&sector=${SECTOR}`,
  );
  await expect(page.getByRole('region', { name: '实时证据账本' })).toBeVisible();
}

async function fixFlowSelection(page: Page) {
  const ledger = page.getByRole('region', { name: '实时证据账本' });
  await ledger.getByLabel('实时来源 ID', { exact: true }).fill(SOURCE);
  await ledger.getByLabel('资金流批次 ID', { exact: true }).fill(BATCH);
  await ledger.getByRole('button', { name: '应用实时选择', exact: true }).click();
}

test('C3 mounted independent source/batch/PIT controls emit exact GET pins', async ({ page }) => {
  await mockRealtime(page);
  await openSelected(page);
  const ledger = page.getByRole('region', { name: '实时证据账本' });
  await ledger.getByLabel('实时来源 ID', { exact: true }).fill(SOURCE);
  await ledger.getByLabel('报价批次 ID', { exact: true }).fill(BATCH);
  await ledger.getByLabel('分钟批次 ID', { exact: true }).fill(BATCH);
  await ledger.getByLabel('资金流批次 ID', { exact: true }).fill(BATCH);
  await ledger.getByLabel('实时 PIT', { exact: true }).fill('2026-09-10T02:00:00Z');
  const observed: URL[] = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname.startsWith('/api/realtime/') || url.pathname.endsWith('/sector-flow/intraday')) {
      expect(request.method()).toBe('GET');
      observed.push(url);
    }
  });
  await ledger.getByRole('button', { name: '应用实时选择', exact: true }).click();
  await expect.poll(() => observed.length).toBe(4);
  for (const url of observed) {
    expect(url.searchParams.get('source_id')).toBe(SOURCE);
    expect(url.searchParams.get('as_of')).toBe('2026-09-10T02:00:00Z');
    expect(url.searchParams.has('snapshot_id')).toBe(false);
  }
  expect(observed.find(url => url.pathname.endsWith('/quotes'))?.searchParams.get('quote_batch_id')).toBe(BATCH);
  expect(observed.find(url => url.pathname.endsWith('/minutes'))?.searchParams.get('batch_id')).toBe(BATCH);
  expect(observed.find(url => url.pathname.endsWith('/anomalies'))?.searchParams.has('batch_id')).toBe(false);
});

test('C3 traverses all 111 equal-time anomalies, freezes PIT, and removes terminal action', async ({ page }) => {
  await mockRealtime(page, { anomalyPages: true });
  const calls: URL[] = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname === '/api/realtime/anomalies') calls.push(new URL(request.url()));
  });
  await openSelected(page);
  const table = page.getByRole('table', { name: '异动证据', exact: true });
  await expect(table.locator('tbody tr')).toHaveCount(50);
  await expect(table).toContainText('relative_volume');
  console.log('C3 pagination first-page evidence', JSON.stringify({
    rows: await table.locator('tbody tr').count(),
    loadMoreButtons: await page.getByRole('button', { name: '加载更多异动', exact: true }).count(),
    requests: calls.map(url => url.pathname + url.search),
    input: { total: 111, pageSizes: [50, 50, 11], firstNextCursor: 'page-1' },
  }));
  await expect(page.getByRole('button', { name: '加载更多异动', exact: true }),
    'A nonterminal 50-row page must expose continuation to all 111 events').toHaveCount(1);
  await page.getByRole('button', { name: '加载更多异动', exact: true }).click();
  await expect(table.locator('tbody tr')).toHaveCount(100);
  await page.getByRole('button', { name: '加载更多异动', exact: true }).click();
  await expect(table.locator('tbody tr')).toHaveCount(111);
  await expect(page.getByRole('button', { name: '加载更多异动', exact: true })).toHaveCount(0);
  const batches = await table.locator('tbody td[data-label="批次"]').allTextContents();
  expect(batches).toEqual(Array.from({ length: 111 }, (_, index) => `batch-${111 - index}`));
  expect(new Set(batches).size).toBe(111);
  expect(calls).toHaveLength(3);
  expect(calls.map(url => url.searchParams.get('as_of'))).toEqual([
    snapshot.as_of, snapshot.as_of, snapshot.as_of,
  ]);
  await page.getByRole('button', { name: '刷新实时证据', exact: true }).click();
  await expect(table.locator('tbody tr')).toHaveCount(50);
  expect(calls.at(-1)?.searchParams.has('cursor')).toBe(false);
});

test('C3 explicit missing batch and revoked source clear evidence without fallback', async ({ page }) => {
  await mockRealtime(page);
  await openSelected(page);
  const requests: URL[] = [];
  await page.route('**/api/realtime/**', route => {
    const url = new URL(route.request().url());
    requests.push(url);
    return route.fulfill({ status: url.searchParams.get('source_id') === 'revoked' ? 403 : 404,
      json: { code: url.searchParams.get('source_id') === 'revoked' ? 'FORBIDDEN' : 'NOT_FOUND' } });
  });
  const ledger = page.getByRole('region', { name: '实时证据账本' });
  await ledger.getByLabel('实时来源 ID', { exact: true }).fill('missing');
  await ledger.getByLabel('报价批次 ID', { exact: true }).fill('missing-batch');
  await ledger.getByLabel('分钟批次 ID', { exact: true }).fill('missing-batch');
  await ledger.getByRole('button', { name: '应用实时选择', exact: true }).click();
  await expect(ledger.getByRole('table', { name: '实时报价', exact: true })).toHaveCount(0);
  await expect(ledger.getByRole('table', { name: '分钟记录', exact: true })).toHaveCount(0);
  expect(requests.every(url => url.searchParams.get('source_id') === 'missing')).toBe(true);
  await ledger.getByLabel('实时来源 ID', { exact: true }).fill('revoked');
  await ledger.getByRole('button', { name: '应用实时选择', exact: true }).click();
  await expect(ledger.getByText('实时来源授权已撤销', { exact: true })).toBeVisible();
  await expect(ledger.getByRole('table')).toHaveCount(0);
});

test.beforeEach(async ({ page }) => {
  await mockMarket(page);
});

test('browser JSON.parse exposes lexical source for Decimal decoding', async ({ page }) => {
  expect(await page.evaluate(() => {
    let source: string | undefined;
    type Context = { source?: string };
    type Reviver = (
      this: unknown,
      key: string,
      value: unknown,
      context: Context,
    ) => unknown;
    (JSON.parse as (text: string, reviver: Reviver) => unknown)(
      '{"value":1.2300}',
      (key, value, context) => {
        if (key === 'value') source = context?.source;
        return value;
      },
    );
    return source;
  })).toBe('1.2300');
});

test('shows delayed source time, stream gap, unavailable flow, and auditable anomaly', async ({ page }) => {
  const requests = await mockRealtime(page);
  await openSelected(page);
  await fixFlowSelection(page);

  const panel = page.getByRole('region', { name: '实时证据账本' });
  await expect(panel.getByText('延迟 5,000 ms')).toBeVisible();
  await expect(panel.getByText('来源事件时间').locator('..').getByRole('time'))
    .toHaveAttribute('datetime', '2026-09-10T01:30:00Z');
  await expect(panel.getByText('缺失 1 分钟')).toBeVisible();
  const minuteTable = panel.getByRole('table', { name: '分钟记录' });
  await expect(minuteTable.getByRole('row', { name: /09:30/ })).toBeVisible();
  await expect(minuteTable.getByRole('row', { name: /09:32/ })).toBeVisible();
  await expect(minuteTable.getByRole('row', { name: /09:31/ })).toHaveCount(0);
  const flowSection = panel.getByRole('heading', {
    name: `题材分时资金流 · ${SECTOR}`,
  }).locator('..').locator('..');
  await expect(flowSection.getByText('不可用', { exact: true }).first()).toBeVisible();
  await expect(panel.getByRole('table', { name: '题材分时资金流审计记录' }))
    .toContainText('原始：field_not_authorized');
  await expect(flowSection.getByRole('img')).toHaveCount(0);
  await expect(panel.getByRole('row', {
    name: /return-v1.*0\.025.*0\.02.*batch-1.*incomplete/,
  })).toBeVisible();
  expect(requests.every(item => item.method === 'GET')).toBe(true);
});

test('keeps an unavailable funding point as a disconnected chart gap', async ({ page }) => {
  await mockRealtime(page, { flowGap: true });
  await openSelected(page);
  await fixFlowSelection(page);

  const chart = page.getByRole('img', { name: /区间净流入，金额 CNY/ });
  await expect(chart.locator('canvas')).toBeVisible();
  const series = await chart.evaluate(async element => {
    const url = performance.getEntriesByType('resource')
      .map(entry => entry.name)
      .find(name => name.includes('/echarts_core.js'));
    if (!url) throw new Error('ECharts module was not loaded');
    const echarts = await import(url);
    const option = echarts.getInstanceByDom(element).getOption();
    return {
      type: option.series[0].type,
      data: option.series[0].data.map((point: { value: unknown }) => point.value),
      axis: option.xAxis[0].type,
    };
  });
  expect(series).toEqual({
    type: 'bar',
    data: [
      [Date.parse(`${DATE}T01:30:00Z`), 1],
      [Date.parse(`${DATE}T01:31:00Z`), null],
      [Date.parse(`${DATE}T01:32:00Z`), 2],
    ],
    axis: 'time',
  });
});

test('keeps same-minute sources as separate minute series with independent gaps', async ({ page }) => {
  await mockRealtime(page, { minuteMultiSource: true });
  await openSelected(page);

  const panel = page.getByRole('region', { name: '实时证据账本' });
  const table = panel.getByRole('table', { name: '分钟记录' });
  await expect(table.getByRole('row', {
    name: /09:30.*10.*alpha-batch.*alpha-feed/,
  })).toBeVisible();
  await expect(table.getByRole('row', {
    name: /09:30.*20.*beta-batch.*beta-feed/,
  })).toBeVisible();

  const chart = panel.getByRole('img', { name: /分钟收盘价.*按来源拆分/ });
  const series = await chart.evaluate(async element => {
    const url = performance.getEntriesByType('resource')
      .map(entry => entry.name)
      .find(name => name.includes('/echarts_core.js'));
    if (!url) throw new Error('ECharts module was not loaded');
    const echarts = await import(url);
    const option = echarts.getInstanceByDom(element).getOption();
    return {
      labels: option.xAxis[0].data,
      series: option.series.map((item: {
        id: unknown;
        name: unknown;
        connectNulls: unknown;
        data: unknown;
        lineStyle: { color: unknown };
      }) => ({
        id: item.id,
        name: item.name,
        connectNulls: item.connectNulls,
        data: item.data,
        color: item.lineStyle.color,
      })),
    };
  });
  expect(series.labels).toEqual(['09:30', '09:31', '09:32']);
  expect(series.series).toMatchObject([
    {
      id: 'minute-source:alpha-feed',
      name: '分钟收盘 · alpha-feed',
      connectNulls: false,
      data: [10, null, 12],
    },
    {
      id: 'minute-source:beta-feed',
      name: '分钟收盘 · beta-feed',
      connectNulls: false,
      data: [20, 21, null],
    },
  ]);
  expect(new Set(series.series.map((item: { color: unknown }) => item.color)).size).toBe(2);
});

test('splits mixed-unit flow series while retaining zero, gaps, and audit units', async ({ page }) => {
  await mockRealtime(page, { flowMixedUnits: true });
  await openSelected(page);
  await fixFlowSelection(page);

  const panel = page.getByRole('region', { name: '实时证据账本' });
  await expect(panel.getByText(/混合单位.*按单位拆分/)).toBeVisible();
  const table = panel.getByRole('table', { name: '题材分时资金流审计记录' });
  await expect(table.getByRole('row', { name: /09:30.*0.*CNY/ })).toBeVisible();
  await expect(table.getByRole('row', { name: /09:31.*10.*USD/ })).toBeVisible();
  await expect(table.getByRole('row', {
    name: /09:32.*不可用.*CNY.*field_not_authorized/,
  })).toBeVisible();

  const charts = panel.getByRole('img', { name: /区间净流入，金额/ });
  await expect(charts).toHaveCount(2);
  await expect(charts.nth(0).locator('canvas')).toBeVisible();
  await expect(charts.nth(1).locator('canvas')).toBeVisible();
  const series = await charts.evaluateAll(async elements => {
    const url = performance.getEntriesByType('resource')
      .map(entry => entry.name)
      .find(name => name.includes('/echarts_core.js'));
    if (!url) throw new Error('ECharts module was not loaded');
    const echarts = await import(url);
    return elements.map(element => {
      const option = echarts.getInstanceByDom(element).getOption();
      return {
        unit: option.yAxis[0].name,
        type: option.series[0].type,
        data: option.series[0].data.map((point: { value: unknown }) => point.value),
      };
    });
  });
  expect(series).toEqual([
    { unit: 'CNY / CNY', type: 'bar', data: [
      [Date.parse(`${DATE}T01:30:00Z`), 0], [Date.parse(`${DATE}T01:32:00Z`), null],
    ] },
    { unit: 'USD / USD', type: 'bar', data: [[Date.parse(`${DATE}T01:31:00Z`), 10]] },
  ]);
});

test('keeps per-resource unavailable evidence when another resource has data', async ({ page }) => {
  await mockRealtime(page, { nullResources: ['flow'] });
  await openSelected(page);
  await fixFlowSelection(page);

  const panel = page.getByRole('region', { name: '实时证据账本' });
  await expect(panel.getByRole('table', { name: '实时报价' })).toBeVisible();
  const flowState = panel.getByLabel('分时资金流状态');
  await expect(flowState.getByText('不可用', { exact: true })).toBeVisible();
  await expect(flowState.getByText(/有效 0\/1.*缺失 1/)).toBeVisible();
  await expect(flowState.getByText('质量标记：no_data')).toBeVisible();
  await expect(flowState.getByText('无可用数据')).toBeVisible();
  await expect(panel.getByText('当前选择没有可审计的实时证据', {
    exact: false,
  })).toHaveCount(0);
});

test('shows all resource evidence and the global empty state when all data is null', async ({ page }) => {
  await mockRealtime(page, {
    nullResources: ['quotes', 'minutes', 'anomalies', 'flow'],
  });
  await openSelected(page);
  await fixFlowSelection(page);

  const panel = page.getByRole('region', { name: '实时证据账本' });
  for (const name of ['实时报价', '分钟记录', '异动最近一页', '分时资金流']) {
    const state = panel.getByLabel(`${name}状态`);
    await expect(state.getByText('不可用', { exact: true })).toBeVisible();
    await expect(state.getByText('质量标记：no_data')).toBeVisible();
    await expect(state.getByText('无可用数据')).toBeVisible();
  }
  await expect(panel.getByText(
    '当前选择没有可审计的实时证据；不会用日线或其他批次替代。',
  )).toBeVisible();
});

test('retry is keyboard reachable and restores the quote ledger without layout shift', async ({ page }) => {
  await mockRealtime(page, { failFirstQuote: true });
  await openSelected(page);

  const panel = page.getByRole('region', { name: '实时证据账本' });
  const retry = panel.getByRole('button', { name: '重试实时报价' });
  await expect(retry).toBeVisible();
  await retry.focus();
  await expect(retry).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(panel.getByText('延迟 5,000 ms')).toBeVisible();
  await expect(retry).toHaveCount(0);
});

test('shows revoked state and keyboard-reachable recovery without retaining evidence', async ({ page }) => {
  await mockRealtime(page, { revokeFirstQuote: true });
  await openSelected(page);

  const panel = page.getByRole('region', { name: '实时证据账本' });
  await expect(panel.getByText('实时来源授权已撤销')).toBeVisible();
  await expect(panel.getByText(BATCH, { exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: '市场总览' })).toBeVisible();
  await page.getByLabel('来源、覆盖率与版本详情').click();
  await expect(page.getByText('合成测试来源', { exact: false }).first()).toBeVisible();
  await page.getByLabel('来源、覆盖率与版本详情').click();
  const retry = panel.getByRole('button', { name: '重新检查实时来源' });
  await retry.focus();
  await expect(retry).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(panel.getByText('延迟 5,000 ms')).toBeVisible();
  await expect(panel.getByText('实时来源授权已撤销')).toHaveCount(0);
});

for (const target of [
  { name: '375px', width: 375, height: 900 },
  { name: '1440px', width: 1440, height: 1000 },
  { name: '200% equivalent', width: 720, height: 900 },
]) {
  test(`has no overlap or page overflow at ${target.name}`, async ({ page }) => {
    const consoleErrors: string[] = [];
    page.on('console', message => {
      if (message.type() === 'error') consoleErrors.push(message.text());
    });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.setViewportSize({ width: target.width, height: target.height });
    await mockRealtime(page);
    await openSelected(page);
    await fixFlowSelection(page);
    await expect(page.getByRole('table', { name: '实时报价', exact: true })).toBeVisible();
    await expect(page.getByRole('table', { name: '题材分时资金流审计记录' })).toBeVisible();

    const metrics = await page.evaluate(() => {
      const panel = document.querySelector('[aria-label="实时证据账本"]');
      const tables = [...document.querySelectorAll('[aria-label="实时证据账本"] table')];
      const rects = tables.map(table => table.getBoundingClientRect());
      return {
        bodyOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        panelOverflow: panel ? panel.scrollWidth > panel.clientWidth : true,
        tableOverlap: rects.some((rect, index) =>
          rects.slice(index + 1).some(other =>
            rect.top < other.bottom && rect.bottom > other.top
            && rect.left < other.right && rect.right > other.left)),
      };
    });
    expect(metrics).toEqual({
      bodyOverflow: false,
      panelOverflow: false,
      tableOverlap: false,
    });
    expect(await page.evaluate(
      () => matchMedia('(prefers-reduced-motion: reduce)').matches,
    )).toBe(true);
    expect(await new AxeBuilder({ page }).include('[aria-label="实时证据账本"]').analyze())
      .toMatchObject({ violations: [] });
    expect(consoleErrors).toEqual([]);
  });
}

test('does not request realtime endpoints without a selected security or sector', async ({ page }) => {
  const requests = await mockRealtime(page);
  await page.goto(`/?view=overview&snapshot=${ID}&date=${DATE}`);
  await expect(page.getByRole('heading', { name: '市场总览' })).toBeVisible();
  await expect(page.getByRole('region', { name: '实时证据账本' })).toHaveCount(0);
  expect(requests).toEqual([]);
});

test('historical flow requires explicit source and batch and retains publication PIT', async ({ page }) => {
  await mockRealtime(page);
  const flows: URL[] = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname === '/api/market/sector-flow/intraday') flows.push(url);
  });
  await openSelected(page);
  const ledger = page.getByRole('region', { name: '实时证据账本' });
  await expect(ledger.getByText('延迟 5,000 ms')).toBeVisible();
  await expect(ledger.getByText(/历史上下文的资金流需要固定来源/)).toBeVisible();
  expect(flows).toEqual([]);
  await ledger.getByLabel('实时来源 ID', { exact: true }).fill(SOURCE);
  await ledger.getByRole('button', { name: '应用实时选择', exact: true }).click();
  await expect(ledger.getByText('延迟 5,000 ms')).toBeVisible();
  expect(flows).toEqual([]);
  await fixFlowSelection(page);
  await expect(ledger.getByRole('table', { name: '题材分时资金流审计记录' })).toBeVisible();
  expect(flows).toHaveLength(1);
  expect(Object.fromEntries(flows[0].searchParams)).toEqual({
    date: DATE, sector: SECTOR, source_id: SOURCE, batch_id: BATCH, as_of: snapshot.as_of,
  });
  await ledger.getByLabel('实时 PIT', { exact: true }).fill('2026-09-10T09:00:00Z');
  await ledger.getByRole('button', { name: '应用实时选择', exact: true }).click();
  await expect(ledger.getByText(/发布截止不可用或实时 PIT 晚于发布/)).toBeVisible();
  await expect(ledger.getByRole('table')).toHaveCount(0);
  expect(flows).toHaveLength(1);
});

test('rejects a realtime response with a PIT different from the publication request', async ({ page }) => {
  await mockRealtime(page);
  await page.route('**/api/realtime/quotes?**', route => route.fulfill({ json: realtimeEnvelope(null, {
    trade_date: null, as_of: '2026-09-10T02:00:00Z',
    coverage: { expected: 1, valid: 0, excluded: 0, missing: 1 },
    quality_flags: ['no_data'],
  }) }));
  await openSelected(page);
  const ledger = page.getByRole('region', { name: '实时证据账本' });
  await expect(ledger.getByText('实时报价响应格式无效，已丢弃该响应。')).toBeVisible();
  await expect(ledger.getByRole('table', { name: '实时报价', exact: true })).toHaveCount(0);
});
