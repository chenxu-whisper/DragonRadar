import { expect, test, type Page } from '@playwright/test';
import { ID, mockLeaders, snapshot } from '../fixtures/market';
import { mockNews, NEWS_SNAPSHOT } from '../fixtures/news';

test.skip(process.env.VITE_RESET_WORKBENCH !== '1', 'Dedicated reset-workbench monitoring suite');
// All sources and records below are synthetic and confined to this test file.
const date = '2026-09-10';
const published = `${date}T07:00:00Z`;
const batch = 'a'.repeat(64);
const common = {
  record_id: 'r1', revision: 1, published_at: published, fetched_at: `${date}T07:01:00Z`,
  first_available_at: `${date}T07:02:00Z`, source_version: 'fixture-v1', provenance: 'contemporaneous',
};
function reply(url: URL) {
  const q = url.searchParams;
  const kind = url.pathname.endsWith('overseas-index') ? 'overseas' : url.pathname.endsWith('unusual-events') ? 'events'
    : url.pathname.endsWith('popularity') ? 'popularity' : 'flash';
  let items: Record<string, unknown>[] = [];
  const filters = Object.fromEntries(['security_id', 'sector_id', 'scope', 'event_type', 'direction'].map(key => [key, q.get(key)]));
  if (kind === 'overseas') items = ['DJI', 'IXIC', 'SPX', 'N225', 'KOSPI'].map(series => ({
    ...common, record_id: series, record_type: kind, series, local_date: date,
    timezone: series === 'N225' ? 'Asia/Tokyo' : series === 'KOSPI' ? 'Asia/Seoul' : 'America/New_York',
    currency: series === 'N225' ? 'JPY' : series === 'KOSPI' ? 'KRW' : 'USD',
    price_basis: 'price_index', market_status: 'closed', price: '12345.123456789012345678',
    previous_close: null, change_ratio: '-0.001', open: null, high: null, low: null,
    sparkline: [{ at: published, price: '12345.123456789012345678' }], unavailable_reason: null,
  }));
  if (kind === 'popularity') items = Array.from({ length: 50 }, (_, i) => ({
    ...common, record_id: `rank${i}`, record_type: kind, ranking_id: q.get('ranking_id'),
    subject_id: `${q.get('source_id')}-subject-${i + 1}`, rank: i + 1,
    heat: '9007199254740993.123456789012345678', heat_unit: 'provider_score',
  }));
  if (kind === 'flash') items = [{ ...common, record_type: kind, publisher: q.get('publisher'),
    title: `TEST ${q.get('publisher')} FLASH`, url: 'https://example.test/flash', content: null, content_license: null }];
  if (kind === 'events') items = Array.from({ length: 65 }, (_, i) => ({
    ...common, record_id: `event${i}`, record_type: kind, scope: 'stock',
    security_id: i % 2 ? 'TEST002' : 'TEST001', sector_id: 'SEC001', event_type: i % 2 ? 'break' : 'seal',
    direction: i % 2 ? 'sell' : 'buy', rule_version: 'fixture-v1', value: '1', threshold: '1',
    unit: 'transition', evidence_kind: 'calculated_observation',
  })).filter(row => Object.entries(filters).every(([key, value]) => value === null || row[key as keyof typeof row] === value));
  const stats = kind === 'events' ? { total: items.length, buy: items.filter(row => row.direction === 'buy').length,
    sell: items.filter(row => row.direction === 'sell').length, seal_break: items.length } : null;
  const page = Number(q.get('page')), pageSize = Number(q.get('page_size'));
  return { quality_flags: [], data: { batch_id: batch, source_batch_id: 'fixture-batch', source_id: q.get('source_id'), kind,
    cutoff: `${date}T07:59:00Z`, ingested_at: `${date}T08:00:00Z`, complete: true, unavailable_reason: null,
    page, page_size: pageSize, total: items.length, stats, filters, publisher: q.get('publisher'),
    ranking_id: q.get('ranking_id'), items: items.slice((page - 1) * pageSize, page * pageSize) } };
}
async function monitoringRoutes(page: Page, requests: URL[]) {
  await page.route(/\/api\/(?:market\/(?:overseas-index|unusual-events)|news\/(?:flash|popularity))\?/, route => {
    const url = new URL(route.request().url()); requests.push(url);
    return route.fulfill({ json: reply(url) });
  });
}
test.describe('configured sources', () => {
test.skip(!process.env.VITE_MONITORING_SOURCES || process.env.VITE_MONITORING_SOURCES === '{}', 'Requires explicit test-only source bindings');
test('S04 offline latest freshness ages at 30s and 300s without collecting new data', async ({ page, context }) => {
  await page.clock.install({ time: new Date(`${date}T12:00:00Z`) });
  await mockLeaders(page);
  const requests: URL[] = [];
  await page.route(/\/api\/market\/(?:overseas-index|unusual-events)\?/, route => {
    const url = new URL(route.request().url()); requests.push(url);
    const response = reply(url);
    const cutoff = url.searchParams.get('as_of')!;
    response.data.cutoff = cutoff; response.data.ingested_at = cutoff;
    for (const item of response.data.items) {
      item.published_at = cutoff; item.fetched_at = cutoff; item.first_available_at = cutoff;
      if (item.record_type === 'overseas') {
        item.market_status = 'open'; item.sparkline = [{ at: cutoff, price: '12345.123456789012345678' }];
      }
    }
    return route.fulfill({ json: response });
  });
  await page.goto(`/?view=overview&snapshot=${ID}&date=${date}`);
  const monitoring = page.getByRole('region', { name: '市场监测', exact: true });
  const events = monitoring.getByRole('region', { name: '市场异动', exact: true });
  const overseas = monitoring.getByRole('region', { name: '海外五指数', exact: true });
  await expect(events.getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  await expect(overseas.getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  const initial = requests.length;
  await page.clock.pauseAt(new Date(`${date}T12:01:00Z`));
  await page.clock.runFor(301000);
  await expect(events.getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  expect(requests).toHaveLength(initial);
  await monitoring.getByRole('checkbox').check();
  await expect.poll(() => requests.length).toBe(initial + 2);
  await expect(overseas.getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  await expect(events.getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  await context.setOffline(true);
  await page.clock.runFor(31000);
  await expect(events.getByText('归档已旧', { exact: false })).toBeVisible();
  await expect(overseas.getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  await page.clock.runFor(270000);
  await expect(overseas.getByText('归档已旧', { exact: false })).toBeVisible();
  await expect(overseas.getByText('交易中 · 观测已旧')).toHaveCount(5);
  expect(requests).toHaveLength(initial + 2);
  await expect(page).toHaveURL(new RegExp(`snapshot=${ID}`));
});

test('S04 latest fixed page freshness remains bound to the page cutoff', async ({ page, context }) => {
  await page.clock.install({ time: new Date(`${date}T12:00:00Z`) });
  await mockLeaders(page);
  const requests: URL[] = [];
  await page.route(/\/api\/market\/(?:overseas-index|unusual-events)\?/, route => {
    const url = new URL(route.request().url()); requests.push(url);
    const response = reply(url);
    response.data.cutoff = url.searchParams.get('as_of')!;
    response.data.ingested_at = response.data.cutoff;
    return route.fulfill({ json: response });
  });
  await page.goto(`/?view=overview&snapshot=${ID}&date=${date}`);
  const monitoring = page.getByRole('region', { name: '市场监测', exact: true });
  const events = monitoring.getByRole('region', { name: '市场异动', exact: true });
  await expect(events.getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  await expect(monitoring.getByRole('region', { name: '海外五指数', exact: true })
    .getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  const initial = requests.length;
  await page.clock.pauseAt(new Date(`${date}T12:01:00Z`));
  await monitoring.getByRole('checkbox').check();
  await expect.poll(() => requests.length).toBe(initial + 2);
  await expect(events.getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  await events.getByRole('button', { name: '下一页' }).click();
  await expect(events.getByText('第 2 页', { exact: false })).toBeVisible();
  await expect(events.getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  const bound = requests.at(-1)!;
  expect(bound.searchParams.get('batch_id')).toBe(batch);
  expect(bound.searchParams.get('as_of')).toBe(`${date}T12:01:00.000Z`);
  await context.setOffline(true);
  await page.clock.runFor(601000);
  await expect(events.getByText('归档在刷新间隔内', { exact: false })).toBeVisible();
  expect(requests).toHaveLength(initial + 3);
});
test('historical overview pins pages, uses full statistics, filters, and deep-links to independent regulator evidence', async ({ page }, info) => {
  await mockLeaders(page);
  await page.route('**/api/regulation/**', route => route.fulfill({ status: 503, json: { code: 'STORAGE_UNAVAILABLE' } }));
  const requests: URL[] = [];
  await monitoringRoutes(page, requests);
  await page.goto(`/?view=overview&snapshot=${ID}&date=${date}`);
  const monitoring = page.getByRole('region', { name: '市场监测', exact: true });
  await expect(monitoring.getByRole('article')).toHaveCount(5);
  await expect(monitoring.getByRole('article').first()).toContainText('12345.123456789012345678');
  await expect(monitoring.getByRole('article').first()).toContainText('休市');
  await expect(monitoring.getByLabel('完整筛选集异动统计')).toContainText('65');
  expect(requests.every(url => url.searchParams.get('as_of') === snapshot.result.published_at)).toBe(true);
  await expect(monitoring.getByRole('checkbox')).toBeDisabled();
  await monitoring.getByRole('button', { name: '下一页' }).click();
  await expect(monitoring.getByText('第 2 页', { exact: false })).toBeVisible();
  expect(requests.at(-1)?.searchParams.get('batch_id')).toBe(batch);
  await monitoring.getByLabel('方向', { exact: true }).selectOption('buy');
  await monitoring.getByLabel('证券标识', { exact: true }).fill('TEST001');
  await monitoring.getByLabel('范围', { exact: true }).selectOption('stock');
  await monitoring.getByLabel('板块标识', { exact: true }).fill('SEC001');
  await monitoring.getByLabel('异动类型', { exact: true }).selectOption('seal');
  await monitoring.getByRole('button', { name: '应用异动筛选' }).click();
  await expect(monitoring.getByLabel('完整筛选集异动统计').locator('dd').first()).toHaveText('33');
  expect(requests.at(-1)?.searchParams.get('page')).toBe('1');
  expect(requests.at(-1)?.searchParams.get('direction')).toBe('buy');
  expect(requests.at(-1)?.searchParams.get('scope')).toBe('stock');
  expect(requests.at(-1)?.searchParams.get('sector_id')).toBe('SEC001');
  expect(requests.at(-1)?.searchParams.get('event_type')).toBe('seal');
  await monitoring.getByRole('region', { name: '海外五指数' }).screenshot({ path: info.outputPath('task9-ui-overview-desktop.png') });
  await monitoring.getByLabel('完整筛选集异动统计').screenshot({ path: info.outputPath('task9-ui-event-stats.png') });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: 'dark' });
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; document.documentElement.dataset.density = 'compact'; });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await monitoring.getByRole('region', { name: '海外五指数' }).screenshot({ path: info.outputPath('task9-ui-overview-narrow.png') });
  await monitoring.getByRole('link', { name: /独立监管证据/ }).first().click();
  await expect(page).toHaveURL(/view=regulation/);
  await expect(page.getByRole('region', { name: '异动联动上下文' })).toContainText('TEST001');
  await expect(page.getByRole('region', { name: '异动联动上下文' })).toContainText('不代表已被监管认定');
  await page.goBack();
  await expect(page).toHaveURL(new RegExp(`snapshot=${ID}`));
  await expect(monitoring).toBeVisible();
});
test('provider tabs are keyboard accessible and flash timelines remain publisher-separated', async ({ page }, info) => {
  await mockNews(page);
  const requests: URL[] = [];
  await monitoringRoutes(page, requests);
  await page.goto(`/?view=news&snapshot=${NEWS_SNAPSHOT}&date=${date}`);
  const monitoring = page.getByRole('region', { name: '消息监测', exact: true });
  await expect(monitoring.getByRole('table', { name: '来源热榜 Top 50' }).locator('tbody tr')).toHaveCount(50);
  await expect(monitoring.getByText('test-a-subject-1', { exact: true })).toBeVisible();
  await monitoring.getByRole('tab', { name: 'Test A', exact: true }).focus();
  await page.keyboard.press('ArrowRight');
  await expect(monitoring.getByRole('tab', { name: 'Test B', exact: true })).toBeFocused();
  await expect(monitoring.getByText('test-b-subject-1', { exact: true })).toBeVisible();
  await expect(monitoring.getByText('test-a-subject-1', { exact: true })).toHaveCount(0);
  await expect(monitoring.getByRole('region', { name: '财联社快讯' })).toContainText('TEST cls FLASH');
  await expect(monitoring.getByRole('region', { name: '金十快讯' })).toContainText('TEST jin10 FLASH');
  expect(requests.every(url => url.searchParams.get('as_of') === `${date}T10:05:00Z`)).toBe(true);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await monitoring.getByRole('region', { name: '财联社快讯' }).screenshot({ path: info.outputPath('task9-ui-news-narrow.png') });
});

test('latest flash refreshes at 30 seconds, pauses offline/hidden, backs off, and never changes the publication', async ({ page, context }) => {
  await page.clock.install({ time: new Date(`${date}T12:00:00Z`) });
  await mockNews(page);
  const requests: URL[] = [];
  let failing = false;
  await page.route(/\/api\/news\/(?:flash|popularity)\?/, route => {
    const url = new URL(route.request().url()); requests.push(url);
    return route.fulfill(failing ? { status: 503, json: { code: 'STORAGE_UNAVAILABLE' } } : { json: reply(url) });
  });
  await page.goto(`/?view=news&snapshot=${NEWS_SNAPSHOT}&date=${date}`);
  const monitoring = page.getByRole('region', { name: '消息监测', exact: true });
  await expect(monitoring.getByText('TEST cls FLASH')).toBeVisible();
  await expect(monitoring.getByText('TEST jin10 FLASH')).toBeVisible();
  await page.clock.pauseAt(new Date(`${date}T12:01:00Z`));
  const flashCount = () => requests.filter(url => url.pathname.endsWith('/flash')).length;
  const initial = flashCount();
  await monitoring.getByRole('checkbox').check();
  await expect.poll(flashCount).toBe(initial + 2);
  await expect(monitoring.getByText('TEST cls FLASH')).toBeVisible();
  await expect(monitoring.getByText('TEST jin10 FLASH')).toBeVisible();
  expect(requests.at(-1)?.searchParams.get('as_of')).toBe(`${date}T12:01:00.000Z`);
  await page.clock.runFor(29999);
  expect(flashCount()).toBe(initial + 2);
  await page.clock.runFor(1);
  await expect.poll(flashCount).toBe(initial + 4);
  await context.setOffline(true);
  await page.clock.runFor(90000);
  expect(flashCount()).toBe(initial + 4);
  await context.setOffline(false);
  await expect.poll(flashCount).toBe(initial + 6);
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await page.clock.runFor(90000);
  expect(flashCount()).toBe(initial + 6);
  failing = true;
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect(monitoring.getByRole('alert').first()).toBeVisible();
  const count = requests.length;
  await expect(monitoring.getByText('TEST cls FLASH')).toHaveCount(0);
  await page.clock.runFor(59999);
  expect(requests).toHaveLength(count);
  failing = false;
  await page.clock.runFor(1);
  await expect(monitoring.getByText('TEST cls FLASH')).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`snapshot=${NEWS_SNAPSHOT}`));
  expect(requests.every(url => !url.searchParams.has('snapshot_id'))).toBe(true);
});

test('latest overseas uses 300 seconds and source switches discard a late old response', async ({ page }) => {
  await page.clock.install({ time: new Date(`${date}T12:00:00Z`) });
  await mockLeaders(page);
  const requests: URL[] = [];
  await monitoringRoutes(page, requests);
  await page.goto(`/?view=overview&snapshot=${ID}&date=${date}`);
  const monitoring = page.getByRole('region', { name: '市场监测', exact: true });
  await expect(monitoring.getByRole('article').first()).toContainText('12345');
  await page.clock.pauseAt(new Date(`${date}T12:01:00Z`));
  const overseasCount = () => requests.filter(url => url.pathname.endsWith('overseas-index')).length;
  const initial = overseasCount();
  await monitoring.getByRole('checkbox').check();
  await expect.poll(overseasCount).toBe(initial + 1);
  await expect(monitoring.getByRole('article').first()).toContainText('12345');
  await page.clock.runFor(299999);
  expect(overseasCount()).toBe(initial + 1);
  await page.clock.runFor(1);
  await expect.poll(overseasCount).toBe(initial + 2);
  await expect(page).toHaveURL(new RegExp(`snapshot=${ID}`));

  await mockNews(page);
  let release: (() => void) | undefined;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let held = false;
  await page.route('**/api/news/popularity?**', async route => {
    const url = new URL(route.request().url());
    if (url.searchParams.get('source_id') === 'test-a') { held = true; await gate; }
    await route.fulfill({ json: reply(url) }).catch(() => {});
  });
  await page.goto(`/?view=news&snapshot=${NEWS_SNAPSHOT}&date=${date}`);
  await expect.poll(async () => { await page.clock.runFor(100); return held; }).toBe(true);
  const news = page.getByRole('region', { name: '消息监测', exact: true });
  await news.getByRole('tab', { name: 'Test B', exact: true }).click();
  await expect(news.getByText('test-b-subject-1', { exact: true })).toBeVisible();
  release?.();
  await page.clock.runFor(100);
  await expect(news.getByText('test-a-subject-1', { exact: true })).toHaveCount(0);
});

test('unavailable, denied, and malformed archives never leave old source contents visible', async ({ page }) => {
  await mockNews(page);
  let mode: 'data' | 'null' | 'denied' | 'malformed' = 'data';
  await page.route(/\/api\/news\/(?:flash|popularity)\?/, route => {
    const url = new URL(route.request().url());
    if (mode === 'denied') return route.fulfill({ status: 403, json: { code: 'FORBIDDEN' } });
    if (mode === 'null') return route.fulfill({ json: { data: null, quality_flags: ['input_unavailable'] } });
    const data = reply(url);
    if (mode === 'malformed') data.data.source_id = 'wrong-source';
    return route.fulfill({ json: data });
  });
  await page.goto(`/?view=news&snapshot=${NEWS_SNAPSHOT}&date=${date}`);
  const monitoring = page.getByRole('region', { name: '消息监测', exact: true });
  await expect(monitoring.getByText('TEST cls FLASH')).toBeVisible();
  mode = 'null';
  await page.getByRole('button', { name: '刷新快照', exact: true }).click();
  await expect(monitoring.getByText('TEST cls FLASH')).toHaveCount(0);
  await expect(monitoring.getByText(/当前截止时间无可用归档/).first()).toBeVisible();
  mode = 'data';
  await page.getByRole('button', { name: '刷新快照', exact: true }).click();
  await expect(monitoring.getByText('TEST cls FLASH')).toBeVisible();
  mode = 'denied';
  await page.getByRole('button', { name: '刷新快照', exact: true }).click();
  await expect(page.getByRole('heading', { name: '来源访问已被拒绝' })).toBeVisible();
  await expect(monitoring.getByText('TEST cls FLASH')).toHaveCount(0);
  mode = 'malformed';
  await page.getByRole('button', { name: '重新检查访问权限', exact: true }).click();
  await expect(monitoring.getByRole('alert').first()).toContainText('监测归档格式或请求身份不匹配');
});
test('Q2 same-source revocation clears a pinned sibling and polling resumes only after Access recheck', async ({ page }) => {
  await page.clock.install({ time: new Date(`${date}T12:00:00Z`) });
  await mockLeaders(page);
  const requests: URL[] = [];
  let denied = false;
  await page.route(/\/api\/market\/(?:overseas-index|unusual-events)\?/, route => {
    const url = new URL(route.request().url()); requests.push(url);
    return route.fulfill(denied && url.pathname.endsWith('overseas-index')
      ? { status: 403, json: { code: 'source_forbidden' } } : { json: reply(url) });
  });
  await page.goto(`/?view=overview&snapshot=${ID}&date=${date}`);
  const monitoring = page.getByRole('region', { name: '市场监测', exact: true });
  await expect(monitoring.getByRole('article').first()).toContainText('12345');
  await page.clock.pauseAt(new Date(`${date}T12:01:00Z`));
  const initial = requests.length;
  await monitoring.getByRole('checkbox').check();
  await expect.poll(() => requests.length).toBe(initial + 2);
  const events = monitoring.getByRole('region', { name: '市场异动', exact: true });
  await events.getByRole('button', { name: '下一页' }).click();
  await expect(events.getByText('第 2 页', { exact: false })).toBeVisible();
  expect(requests.at(-1)!.searchParams.get('batch_id')).toBe(batch);
  expect(new Set(requests.map(url => url.searchParams.get('source_id'))).size).toBe(1);
  denied = true;
  await page.clock.runFor(300000);
  await expect(page.getByRole('heading', { name: '来源访问已被拒绝' })).toBeVisible();
  await expect(monitoring).toHaveCount(0);
  const stopped = requests.length;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await page.clock.runFor(600000);
  expect(requests).toHaveLength(stopped);
  denied = false;
  await page.getByRole('button', { name: '重新检查访问权限', exact: true }).click();
  await expect(monitoring.getByRole('article').first()).toContainText('12345');
  await expect(events.getByText('第 1 页', { exact: false })).toBeVisible();
  expect(requests.slice(stopped).every(url => url.searchParams.get('page') === '1'
    && !url.searchParams.has('batch_id'))).toBe(true);
});
test('crossing Beijing midnight cannot reuse a latest archive as a historical publication', async ({ page }) => {
  await page.clock.install({ time: new Date(`${date}T15:59:00Z`) });
  await mockNews(page);
  const requests: URL[] = [];
  await monitoringRoutes(page, requests);
  await page.goto(`/?view=news&snapshot=${NEWS_SNAPSHOT}&date=${date}`);
  const monitoring = page.getByRole('region', { name: '消息监测', exact: true });
  await expect(monitoring.getByText('TEST cls FLASH')).toBeVisible();
  await page.clock.pauseAt(new Date(`${date}T15:59:50Z`));
  await monitoring.getByRole('checkbox').check();
  await expect.poll(() => requests.some(url => url.searchParams.get('as_of') === `${date}T15:59:50.000Z`)).toBe(true);
  await expect(monitoring.getByText('TEST cls FLASH')).toBeVisible();
  const before = requests.length;
  await page.clock.runFor(30000);
  await expect.poll(() => requests.length).toBeGreaterThan(before);
  expect(requests.slice(before).every(url => url.searchParams.get('as_of') === `${date}T10:05:00Z`)).toBe(true);
  await expect(monitoring.getByRole('checkbox')).toBeDisabled();
});
});

test('unconfigured sources display unavailable and make no monitoring requests', async ({ page }) => {
  test.skip(process.env.VITE_MONITORING_SOURCES !== '{}', 'Run with empty explicit config');
  await mockLeaders(page);
  const requests: URL[] = [];
  await monitoringRoutes(page, requests);
  await page.goto(`/?view=overview&snapshot=${ID}&date=${date}`);
  const monitoring = page.getByRole('region', { name: '市场监测', exact: true });
  await expect(monitoring.getByRole('article')).toHaveCount(5);
  await expect(monitoring.getByText('未配置授权来源', { exact: false }).first()).toBeVisible();
  await expect(monitoring.getByLabel('完整筛选集异动统计')).toContainText('未知');
  expect(requests).toHaveLength(0);
});
