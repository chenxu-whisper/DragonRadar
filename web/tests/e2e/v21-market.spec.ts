import { expect, test, type Page } from '@playwright/test';
import { ID, mockLeaders, resetSummary, snapshot } from '../fixtures/market';

const date = snapshot.trade_date;
const selection = { date, snapshot: ID, sector: 'SEC001' };
const coverage = { expected: 2, valid: 2, excluded: 0, missing: 0 };
const envelope = (data: unknown) => ({ ...resetSummary(), data });
const score = (security_id: string) => ({ security_id, score: '50.0000000000000000000001', reason: null,
  components: Object.fromEntries([['change_ratio', '0.40', '20'], ['turnover', '0.30', '15'], ['amount', '0.30', '15']]
    .map(([key, weight, contribution]) => [key, { raw: '9007199254740993.1234', percentile: '0.5', weight, contribution }])) });
async function setup(page: Page) {
  await mockLeaders(page);
  await page.route('**/api/topics/rotation?**', route => route.fulfill({ json: envelope(null) }));
  await page.route('**/api/market/sentiment/research?**', route => route.fulfill({ json: envelope(null) }));
  await page.route('**/api/market/sector-flow?**', route => route.fulfill({ json: envelope({
    sectors: [], top_n: 10, gainers: [{ sector_id: 'SEC001', name: '测试领涨题材', change_ratio: 0.2 }],
    losers: [{ sector_id: 'SEC002', name: '测试领跌题材', change_ratio: -0.1 }],
  }) }));
  await page.route('**/api/role/candidates?**', route => {
    const role = new URL(route.request().url()).searchParams.get('role') || 'trend_leader';
    return route.fulfill({ json: envelope({ role,
      statuses: [{ sector_id: 'SEC001', status: 'ready', capability: 'ready', reasons: [] }],
      candidates: ['TEST002', 'TEST001'].map(security_id => ({ security_id, name: security_id, rank: 1,
        sector_id: 'SEC001', boards: 2, evidence_status: 'candidate' })),
      change_summaries: [], role_changes: [], total: 2,
      leader_display: { rule_version: 'leader-display-v1', topics: [{ sector_id: 'SEC001',
        rule_version: 'leader-display-v1', coverage, reason: null, members: [score('TEST001'), score('TEST002')] }] },
      leader_display_reason: null,
    }) });
  });
}

test('archived columns retain equal desktop height, signed colors and frozen links', async ({ page }, testInfo) => {
  await setup(page);
  await page.goto(`/?view=overview&snapshot=${ID}&date=${date}`);
  const columns = page.getByLabel('题材领涨领跌');
  await expect(columns.getByText('+20.00%')).toBeVisible();
  await expect(columns.getByText('-10.00%')).toBeVisible();
  const gain = columns.getByRole('region', { name: '领涨题材', exact: true });
  const loss = columns.getByRole('region', { name: '领跌题材', exact: true });
  const sizes = await Promise.all([gain.boundingBox(), loss.boundingBox()]);
  expect(sizes[0]!.height).toBe(sizes[1]!.height);
  await expect(loss.getByRole('link')).toHaveAttribute('href', new RegExp(`snapshot=${ID}.*date=${date}.*sector=SEC002`));
  const colors = await columns.locator('strong').evaluateAll(nodes => nodes.map(node => getComputedStyle(node).color));
  expect(colors[0]).not.toBe(colors[1]);
  await columns.screenshot({ path: testInfo.outputPath('task7-ui-columns-desktop.png') });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(columns.getByText('-10.00%')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await columns.screenshot({ path: testInfo.outputPath('task7-ui-columns-mobile.png') });
});

test('actual leaders route retains role order, ties, missing slot and exact score breakdown', async ({ page }, testInfo) => {
  await setup(page);
  await page.goto(`/?view=leaders&snapshot=${ID}&date=${date}&sector=SEC001&role=trend_leader`);
  const cards = page.getByLabel('三候选速览').first();
  await expect(cards.getByRole('article')).toHaveCount(3);
  await expect(cards.getByRole('article').nth(0).getByRole('link')).toHaveText('TEST002');
  await expect(cards.getByRole('article').nth(1).getByRole('link')).toHaveText('TEST001');
  await expect(cards.getByRole('article').nth(2)).toContainText('候选空缺');
  await expect(cards.getByRole('article').nth(0)).toContainText('并列 1');
  const summary = cards.getByText('查看评分分解').first();
  await summary.focus();
  await page.keyboard.press('Enter');
  await expect(cards.getByText('原值 9007199254740993.1234', { exact: false }).first()).toBeVisible();
  await expect(cards.getByText('50.0000000000000000000001', { exact: false }).first()).toBeVisible();
  await cards.screenshot({ path: testInfo.outputPath('task7-ui-candidates-desktop.png') });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await cards.screenshot({ path: testInfo.outputPath('task7-ui-candidates-mobile.png') });
});

test('historical flow waits for source and batch; renders interval, gaps and raw basis separately', async ({ page }, testInfo) => {
  await setup(page);
  const flowRequests: URL[] = [];
  await page.route('**/api/market/sector-flow/intraday?**', route => {
    const url = new URL(route.request().url());
    flowRequests.push(url);
    const points = ['10', null, '-4'].map((value, index) => ({
      batch_id: 'batch-1', source_id: 'licensed-feed', source_version: 'v1', sector: 'SEC001',
      event_at: `${date}T01:${31 + index}:00Z`, available_at: `${date}T01:${31 + index}:01Z`,
      net_inflow: `${100 + index}`, amount: `${100 + index}`, unit: 'yuan', currency: 'CNY',
      basis: 'cumulative', unavailable_reason: null, raw_unavailable_reason: null,
      interval_start_at: `${date}T01:${30 + index}:00Z`, source_sequence: index + 2,
      session_id: 'am', counter_id: 'counter', continuity: value === null ? 'gap' : 'contiguous',
      interval_basis: 'interval', interval_net_inflow: value, interval_unavailable_reason: value === null ? 'stream_gap' : null,
    }));
    return route.fulfill({ json: { trade_date: date, as_of: snapshot.as_of, snapshot_id: null,
      source: 'licensed-feed', source_version: 'v1', coverage: { expected: 3, valid: 3, excluded: 0, missing: 0 },
      quality_flags: [], rule_version: null, basis: { unit: 'yuan', currency: 'CNY', price_type: 'raw', benchmark: null },
      data: { status: 'complete', points } } });
  });
  await page.goto(`/?view=overview&snapshot=${ID}&date=${date}&sector=SEC001`);
  await expect(page.getByText('历史上下文的资金流需要固定来源 ID', { exact: false })).toBeVisible();
  expect(flowRequests).toHaveLength(0);
  await page.getByLabel('实时来源 ID', { exact: true }).fill('licensed-feed');
  await page.getByLabel('资金流批次 ID', { exact: true }).fill('batch-1');
  await page.getByRole('button', { name: '应用实时选择' }).click();
  const flow = page.getByRole('region', { name: '题材分时资金流 · SEC001', exact: true });
  await expect(flow.getByRole('img', { name: /区间净流入.*零轴/ })).toBeVisible();
  expect(flowRequests[0].searchParams.get('as_of')).toBe(snapshot.as_of);
  expect(flowRequests[0].searchParams.get('batch_id')).toBe('batch-1');
  await expect(flow.getByRole('table')).toContainText('stream_gap');
  await expect(flow.getByRole('table')).toContainText('-4');
  await flow.screenshot({ path: testInfo.outputPath('task7-ui-flow-interval.png') });
  await flow.getByLabel('资金流口径').selectOption('raw');
  await expect(flow.getByRole('img', { name: /累计净流入.*零轴/ })).toBeVisible();
  await page.getByLabel('实时 PIT', { exact: true }).fill('2026-11-25T08:00:00Z');
  await page.getByRole('button', { name: '应用实时选择' }).click();
  await expect(page.getByText('发布截止不可用或实时 PIT 晚于发布', { exact: false })).toBeVisible();
  await expect(page.getByRole('table', { name: '题材分时资金流审计记录' })).toHaveCount(0);
});

test('ladder renderer preserves unknown pool and keyboard member drilldown identity', async ({ page }, testInfo) => {
  const data = { rule_version: 'ladder-summary-v1', trade_date: date, denominator: null,
    observed_limit_up_count: 2, reason: 'incomplete_limit_event_coverage',
    coverage: { expected: 3, valid: 2, excluded: 0, missing: 1 },
    buckets: [5, 4, 3, 2, 1].map(boards => ({ boards, at_least: boards === 5,
      count: boards === 5 ? 2 : 0, security_ids: boards === 5 ? ['TEST001', 'TEST002'] : [], ratio: null })) };
  // Isolated renderer uses the production component without bypassing the shared API allowlist.
  await page.route('**/task7-market-renderer', route => route.fulfill({ contentType: 'text/html', body: `
    <!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="stylesheet" href="/src/styles.css"></head><body><main id="task7" style="padding:24px"></main>
    <script type="module">
      import React from '/.temp/vite/deps/react.js';
      import ReactDOM from '/.temp/vite/deps/react-dom_client.js';
      import { LadderSummaryView } from '/src/features/market/MarketDisplay.tsx';
      ReactDOM.createRoot(document.getElementById('task7')).render(React.createElement(LadderSummaryView,
        ${JSON.stringify({ data, selection })}));
    </script></body></html>` }));
  await page.goto('/task7-market-renderer');
  await expect(page.getByText('完整分母未知', { exact: false })).toBeVisible();
  await page.locator('summary').first().focus();
  await page.keyboard.press('Enter');
  const member = page.getByRole('link', { name: 'TEST001' });
  await expect(member).toBeVisible();
  await expect(member).toHaveAttribute('href', new RegExp(`snapshot=${ID}.*date=${date}.*sector=SEC001.*security=TEST001`));
  await page.getByLabel('连板分布摘要').screenshot({ path: testInfo.outputPath('task7-ui-ladder.png') });
});

test('S02 explicit intraday flow advances batches every 60s, pauses and returns to frozen history', async ({ page, context }) => {
  await page.clock.install({ time: new Date(`${date}T10:00:00Z`) });
  await setup(page);
  const requests: URL[] = [];
  let sequence = 0;
  await page.route('**/api/market/sector-flow/intraday?**', route => {
    const url = new URL(route.request().url()); requests.push(url);
    const batchId = url.searchParams.get('batch_id') ?? `live-${++sequence}`;
    return route.fulfill({ json: {
      trade_date: date, as_of: url.searchParams.get('as_of') ?? `${date}T12:00:00Z`, snapshot_id: null,
      source: url.searchParams.get('source_id'), source_version: 'v1',
      coverage: { expected: 1, valid: 1, excluded: 0, missing: 0 }, quality_flags: [], rule_version: null,
      basis: { unit: 'yuan', currency: 'CNY', price_type: 'raw', benchmark: null },
      data: { status: 'complete', points: [{
        batch_id: batchId, source_id: url.searchParams.get('source_id'), source_version: 'v1', sector: 'SEC001',
        event_at: `${date}T01:31:00Z`, available_at: `${date}T01:31:01Z`,
        net_inflow: '100', amount: '100', unit: 'yuan', currency: 'CNY', basis: 'cumulative',
        unavailable_reason: null, raw_unavailable_reason: null, interval_start_at: `${date}T01:30:00Z`,
        source_sequence: 2, session_id: 'am', counter_id: 'counter', continuity: 'contiguous',
        interval_basis: 'interval', interval_net_inflow: '-4', interval_unavailable_reason: null,
      }] },
    } });
  });
  await page.goto(`/?view=overview&snapshot=${ID}&date=${date}&sector=SEC001`);
  const mode = page.getByLabel('资金流读取模式', { exact: true });
  await expect(mode).toHaveValue('fixed');
  await page.clock.pauseAt(new Date(`${date}T11:00:00Z`));
  await mode.selectOption('intraday');
  expect(requests).toHaveLength(0);
  await page.getByLabel('实时来源 ID', { exact: true }).fill('licensed-feed');
  await page.getByLabel('资金流批次 ID', { exact: true }).fill('frozen-batch');
  await page.getByRole('button', { name: '应用实时选择' }).click();
  const ledger = page.getByRole('table', { name: '题材分时资金流审计记录' });
  await expect(ledger).toContainText('live-1');
  expect(requests[0].searchParams.has('batch_id')).toBe(false);
  expect(requests[0].searchParams.has('as_of')).toBe(false);
  await page.clock.runFor(59999);
  expect(requests).toHaveLength(1);
  await page.clock.runFor(1);
  await expect(ledger).toContainText('live-2');
  await context.setOffline(true);
  await page.clock.runFor(180000);
  expect(requests).toHaveLength(2);
  await context.setOffline(false);
  await expect(ledger).toContainText('live-3');
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await page.clock.runFor(180000);
  expect(requests).toHaveLength(3);
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect(ledger).toContainText('live-4');
  await mode.selectOption('fixed');
  await expect(ledger).toContainText('frozen-batch');
  expect(requests.at(-1)?.searchParams.get('as_of')).toBe(snapshot.as_of);
  await page.clock.runFor(180000);
  expect(requests).toHaveLength(5);
  await expect(page).toHaveURL(new RegExp(`snapshot=${ID}`));
});

test('S03 actual ladder route filters archived 5+ members and preserves role order', async ({ page }) => {
  await setup(page);
  await page.route('**/api/limit-up/ladder?**', route => route.fulfill({ json: envelope({
    columns: [1, 5, 6], total: 3,
    cells: [1, 5, 6].map((boards, index) => ({ boards, count: 1, stocks: [{
      security_id: `TEST00${index + 1}`, name: `TEST00${index + 1}`, roles: [], sector_id: 'SEC001',
    }] })),
    promote_rate: { yesterday_ge2: 3, today_sealed: 1, tradable: 2, rate: 0.5 },
  }) }));
  await page.route('**/api/limit-up/ladder-summary?**', route => route.fulfill({ json: envelope({
    rule_version: 'ladder-summary-v1', trade_date: date, sector_id: 'SEC001', denominator: 3,
    observed_limit_up_count: 3, reason: null, coverage: { expected: 3, valid: 3, excluded: 0, missing: 0 },
    buckets: [5, 4, 3, 2, 1].map(boards => ({
      boards, at_least: boards === 5, count: boards === 5 ? 2 : boards === 1 ? 1 : 0,
      security_ids: boards === 5 ? ['TEST002', 'TEST003'] : boards === 1 ? ['TEST001'] : [],
      ratio: boards === 5 ? 2 / 3 : boards === 1 ? 1 / 3 : 0,
    })),
  }) }));
  await page.goto(`/?view=leaders&snapshot=${ID}&date=${date}&sector=SEC001&role=trend_leader`);
  const matrix = page.getByRole('table', { name: '日期与板数矩阵' });
  await expect(matrix.getByRole('button')).toHaveCount(3);
  const summary = page.getByRole('region', { name: '涨停梯队摘要', exact: true });
  await expect(summary.getByRole('meter', { name: '5板及以上占比' })).toHaveAttribute('aria-valuenow', '2');
  await expect(summary.getByRole('meter', { name: '5板及以上占比' }).locator('span'))
    .toHaveAttribute('style', /width: 66\.66/);
  await summary.getByRole('button', { name: '筛选5板及以上', exact: true }).focus();
  await page.keyboard.press('Enter');
  await expect(matrix.getByRole('button')).toHaveCount(2);
  await expect(matrix.getByRole('button').nth(0)).toContainText('TEST002');
  await expect(matrix.getByRole('button').nth(1)).toContainText('TEST003');
  await expect(page.getByLabel('三候选速览').first().getByRole('article').nth(0)).toContainText('TEST002');
  await summary.getByRole('button', { name: '筛选4板', exact: true }).click();
  await expect(matrix.getByRole('button')).toHaveCount(0);
  await summary.getByRole('button', { name: '清除档位筛选', exact: true }).click();
  await expect(matrix.getByRole('button')).toHaveCount(3);
  await expect(page).toHaveURL(new RegExp(`snapshot=${ID}`));
});
