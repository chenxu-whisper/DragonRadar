import { expect, test, type Page } from '@playwright/test';
import { ID, mockLeaders, resetSummary, snapshot } from '../fixtures/market';
import { CATALOG } from '../../src/features/strategies/catalog';
const date = snapshot.trade_date;
const taskId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const wrap = (data: unknown) => ({ ...resetSummary(), data });
const row = (index: number) => ({ security_id: `TEST${String(index).padStart(3, '0')}`,
  code: String(index).padStart(6, '0'), name: `策略测试股${index}`, score: null, score_status: 'not_applicable',
  close: '10.50', change_pct: '0.1', amount: '9007199254740993.12', volume_ratio: '1.8', rsi14: null,
  momentum_60d: null, continuity_boards: 2, signal_tags: ['放量'], concept_tags: ['测试概念'], industry: '测试行业' });
async function setup(page: Page, publicMode = false) {
  await mockLeaders(page);
  await page.route('**/api/news?**', route => route.fulfill({ status: 404, json: { code: 'NOT_FOUND' } }));
  await page.route('**/api/lhb?**', route => route.fulfill({ status: 404, json: { code: 'NOT_FOUND' } }));
  await page.route('**/api/owner/v1/session', route => route.fulfill({ json: {
    owner_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', session_id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
    expires_at: new Date(Date.now() + 3600000).toISOString(),
  } }));
  await page.route('**/api/strategies?**', route => route.fulfill({ json: wrap({ total: 31,
    strategies: CATALOG.map(def => ({ strategy_id: def.id, name: def.name, strategy_type: 'builtin', revision: 1,
      visibility: 'public', enabled: true, asset_type: 'stock', period: 'day',
      run: { run_id: `run_${def.id}`, status: 'succeeded', hit_count: 51, duration_ms: 120, finished_at: snapshot.as_of } })),
  }) }));
  await page.route('**/api/strategies/*/results?**', route => {
    const url = new URL(route.request().url()), strategy = url.pathname.split('/')[3];
    const pageNo = Number(url.searchParams.get('page'));
    return route.fulfill({ json: wrap({ strategy_id: strategy, strategy_revision: 1,
      run_id: url.searchParams.get('run_id'), publication_id: ID, status: 'succeeded', page: pageNo, size: 50, total: 51,
      results: Array.from({ length: pageNo === 1 ? 50 : 1 }, (_, i) => row((pageNo - 1) * 50 + i + 1)),
    }) });
  });
  await page.route('**/api/stock/*/factor-detail?**', route => {
    const url = new URL(route.request().url());
    return route.fulfill({ json: wrap({ run_id: url.searchParams.get('run_id'), strategy_id: url.searchParams.get('strategy_id'),
      strategy_revision: 1, security_id: 'TEST001', code: '000001',
      score: null, score_status: 'not_applicable', role_evidence: { snapshot_id: ID, role: 'emotion_leader' },
      factors: [{ factor: 'FAC-M01', value: null, unit: 'fraction', status: 'input_unavailable', reason: 'source_missing' },
        { factor: 'amount', value: '9007199254740993.12', unit: 'currency', status: 'available' }] }) });
  });
  await page.goto(`/strategies?snapshot=${ID}&date=${date}`);
  await expect(page.getByRole('heading', { name: '策略筛选', exact: true })).toBeVisible();
  if (!publicMode) await expect(page.getByRole('button', { name: '创建叠加策略', exact: true })).toBeEnabled();
}
test('31 real cards, four densities, fixed pagination, inline factor expansion, watchlist transaction and responsive layout', async ({ page }, info) => {
  await setup(page);
  const cards = page.locator('[data-strategy-id]');
  await expect(cards).toHaveCount(31);
  expect(await cards.evaluateAll(nodes => nodes.map(node => node.getAttribute('data-strategy-id')))).toEqual(CATALOG.map(row => row.id));
  await page.setViewportSize({ width: 1440, height: 1000 });
  expect(await page.locator('.strategy-grid').evaluate(node => getComputedStyle(node).gridTemplateColumns.split(' ').length)).toBe(4);
  await cards.first().click();
  const results = page.getByRole('region', { name: '情绪龙头结果', exact: true });
  await expect(results.getByRole('row')).toHaveCount(51);
  await page.getByLabel('隐藏', { exact: true }).check();
  await expect(results.getByRole('columnheader', { name: '评分', exact: true })).toBeVisible();
  await expect(results.getByRole('columnheader', { name: '成交额', exact: true })).toHaveCount(0);
  for (const density of ['紧凑', '标准', '详细']) {
    await page.getByLabel(density, { exact: true }).check();
    await expect(results.getByRole('columnheader', { name: '成交额', exact: true })).toBeVisible();
  }
  await results.getByRole('button', { name: '展开策略测试股1因子明细', exact: true }).click();
  const dialog = page.getByRole('region', { name: '策略测试股1 因子明细', exact: true });
  await expect(dialog.getByText('source_missing', { exact: false })).toBeVisible();
  await expect(dialog.getByText('9007199254740993.12', { exact: true })).toBeVisible();
  await results.getByRole('button', { name: '收起策略测试股1因子明细', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await results.getByLabel('选择本页全部结果').check();
  await results.getByRole('button', { name: '批量加自选 (50)', exact: true }).click();
  await expect(results.getByText('已加入 50 个本地自选')).toBeVisible();
  await results.getByRole('button', { name: '下一页', exact: true }).click();
  await expect(results.getByText('策略测试股51', { exact: true })).toBeVisible();
  expect(new URL(page.url()).searchParams.get('run')).toBe('run_builtin_01');
  expect(new URL(page.url()).searchParams.get('snapshot')).toBe(ID);
  await page.screenshot({ path: info.outputPath('strategies-desktop.png'), fullPage: true });
  await page.setViewportSize({ width: 900, height: 1000 });
  expect(await page.locator('.strategy-grid').evaluate(node => getComputedStyle(node).gridTemplateColumns.split(' ').length)).toBe(2);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.locator('.strategy-grid').evaluate(node => getComputedStyle(node).gridTemplateColumns.split(' ').length)).toBe(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath('strategies-mobile.png'), fullPage: true });
  await page.getByLabel('资产类型', { exact: true }).selectOption('etf');
  await expect(cards.filter({ hasText: '情绪龙头' })).toHaveCount(0);
  await page.getByLabel('周期', { exact: true }).selectOption('minute');
  await expect(cards.filter({ hasText: '底部放量' })).toHaveCount(0);
});

test('G1 G2 G3 G5 dotted identities, frozen charts, quality and keyboard inline collapse', async ({ page }, info) => {
  await setup(page);
  const security = 'SZSE.300502';
  const quality = { quality_flags: ['stale', 'partial_coverage'], as_of: snapshot.as_of };
  await page.route('**/api/strategies/builtin_01/results?**', route => route.fulfill({ json: {
    ...wrap({ strategy_id: 'builtin_01', strategy_revision: 1, run_id: 'run_builtin_01', publication_id: ID,
      status: 'succeeded', page: 1, size: 50, total: 1, results: [{ ...row(1), security_id: security, code: '300502' }] }),
    ...quality,
  } }));
  const requests: string[] = [];
  page.on('request', request => { if (request.url().includes('/api/stock/')) requests.push(request.url()); });
  await page.route('**/api/stock/300502/factor-detail?**', route => route.fulfill({ json: {
    ...wrap({ run_id: 'run_builtin_01', strategy_id: 'builtin_01', strategy_revision: 1, security_id: security,
      code: '300502', score: null, role_evidence: null, factors: [
        { factor: 'rsi14', value: '25', unit: 'points', status: 'available' },
        { factor: 'position', value: '0.5', unit: 'fraction', status: 'available' },
        { factor: 'breadth', value: '0.75', unit: 'fraction', status: 'available' },
      ], display: { version: 'strategy-display-v1',
        radar: { status: 'available', axes: [
          { factor: 'rsi14', unit: 'points', min: '0', max: '100' },
          { factor: 'position', unit: 'fraction', min: '0', max: '1' },
          { factor: 'breadth', unit: 'fraction', min: '0', max: '1' },
        ] },
        trend: { status: 'available', run_id: 'run_builtin_01', publication_id: ID, security_id: security,
          cutoff: `${date}T07:00:00Z`, price_basis: 'forward_adjusted', currency: 'CNY', candles: [
            { end_at: `${date}T06:00:00Z`, close: '10.25' }, { end_at: `${date}T07:00:00Z`, close: '10.50' },
          ] },
      } }), ...quality,
  } }));
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.locator('[data-strategy-id="builtin_01"]').click();
  const results = page.getByRole('region', { name: '情绪龙头结果', exact: true });
  await expect(results).toContainText('数据已过期');
  await expect(results).toContainText(snapshot.as_of);
  const toggle = results.getByRole('button', { name: '展开策略测试股1因子明细', exact: true });
  await toggle.focus();
  await page.keyboard.press('Enter');
  await expect(results.getByRole('button', { name: '收起策略测试股1因子明细', exact: true })).toHaveAttribute('aria-expanded', 'true');
  const detail = results.getByRole('region', { name: '策略测试股1 因子明细', exact: true });
  await expect(detail.getByRole('img', { name: '因子雷达图' })).toBeVisible();
  await expect(detail.getByRole('img', { name: '冻结收盘价趋势' })).toBeVisible();
  await expect(detail.getByRole('table', { name: '因子明细等价数据表' })).toContainText('25');
  await detail.getByText('冻结趋势等价数据表', { exact: true }).click();
  await expect(detail.getByRole('table', { name: '冻结趋势等价数据表' })).toContainText('10.25');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(requests).toHaveLength(1);
  const request = new URL(requests[0]);
  expect(request.searchParams.get('run_id')).toBe('run_builtin_01');
  expect(request.searchParams.get('snapshot_id')).toBe(ID);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath('strategy-frozen-charts-mobile.png'), fullPage: true });
  await results.getByRole('button', { name: '收起策略测试股1因子明细', exact: true }).focus();
  await page.keyboard.press('Space');
  await expect(detail).toHaveCount(0);
  await expect(results.getByRole('button', { name: '展开策略测试股1因子明细', exact: true })).toHaveAttribute('aria-expanded', 'false');
});

test('G4 AI failure manual fallback retains original text and manual draft without adopting AI conditions', async ({ page }) => {
  await setup(page);
  await page.getByRole('button', { name: '创建叠加策略', exact: true }).click();
  await page.getByLabel('策略名称', { exact: true }).fill('人工草稿');
  await page.getByLabel('阈值 1 (ratio)', { exact: true }).fill('2.75');
  await page.keyboard.press('Escape');
  await page.route('**/api/strategies/ai-create', route => route.fulfill({ status: 503, json: { code: 'MODEL_UNAVAILABLE' } }));
  await page.getByRole('button', { name: '创建策略·AI', exact: true }).click();
  await page.getByLabel('策略描述').fill('原始描述：低波动且有真实资金流');
  await page.getByRole('button', { name: '提交草稿任务' }).click();
  await expect(page.getByRole('dialog').getByRole('status')).toBeVisible();
  await page.getByRole('button', { name: '回退手动创建' }).click();
  await expect(page.getByLabel('原始策略描述')).toHaveValue('原始描述：低波动且有真实资金流');
  await expect(page.getByLabel('策略名称', { exact: true })).toHaveValue('人工草稿');
  await expect(page.getByLabel('阈值 1 (ratio)', { exact: true })).toHaveValue('2.75');
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: '创建策略·AI', exact: true }).click();
  await expect(page.getByLabel('策略描述')).toHaveValue('原始描述：低波动且有真实资金流');
});

test('explicit publish_builtin defaults false and public batch excludes custom and AI definitions', async ({ page }) => {
  await setup(page);
  const bodies: Record<string, unknown>[] = [];
  await page.route('**/api/strategies/builtin_01/run', route => {
    bodies.push(route.request().postDataJSON());
    return route.fulfill({ json: { strategy_id: 'builtin_01', strategy_revision: 1, run_id: 'new_run', publication_id: ID } });
  });
  await page.locator('[data-strategy-id="builtin_01"]').click();
  await page.getByRole('button', { name: '重新运行', exact: true }).click();
  await expect.poll(() => bodies.length).toBe(1);
  expect(bodies[0].publish_builtin).toBe(false);
  await page.getByLabel('公开发布本次内置策略运行').check();
  await page.getByRole('button', { name: '重新运行', exact: true }).click();
  await expect.poll(() => bodies.length).toBe(2);
  expect(bodies[1].publish_builtin).toBe(true);
  await page.route('**/api/strategies?**', route => route.fulfill({ json: wrap({ total: 3, strategies: [
    { strategy_id: 'builtin_01', strategy_type: 'builtin', name: '情绪龙头', revision: 1, visibility: 'public', enabled: true, asset_type: 'stock', period: 'day', run: null },
    { strategy_id: 'custom_01', strategy_type: 'custom', name: '私人条件', revision: 2, visibility: 'private', enabled: true, asset_type: 'stock', period: 'day', run: null },
    { strategy_id: 'ai_01', strategy_type: 'ai_generated', name: '私人AI', revision: 3, visibility: 'private', enabled: true, asset_type: 'stock', period: 'day', run: null },
  ] }) }));
  await page.getByRole('button', { name: '刷新归档' }).click();
  await page.getByRole('button', { name: '私人条件 · 启用', exact: true }).click();
  await expect(page.getByLabel('公开发布本次内置策略运行')).toBeDisabled();
  await expect(page.getByLabel('公开发布本次内置策略运行')).not.toBeChecked();
  await page.route('**/api/strategies/reload-all', route => {
    bodies.push(route.request().postDataJSON());
    return route.fulfill({ json: { batch_id: 'batch_01', runs: [] } });
  });
  await page.getByLabel('批量仅运行并公开发布启用的内置策略').check();
  await page.getByRole('button', { name: '重载全部策略', exact: true }).click();
  await expect.poll(() => bodies.length).toBe(3);
  expect(bodies[2]).toMatchObject({ publish_builtin: true, strategy_revisions: [{ strategy_id: 'builtin_01', revision: 1 }] });
});
test('late result from previous selection cannot replace the selected strategy', async ({ page }) => {
  await setup(page);
  let release: (() => void) | undefined;
  await page.route('**/api/strategies/builtin_01/results?**', async route => {
    await new Promise<void>(resolve => { release = resolve; });
    await route.fulfill({ json: wrap({ strategy_id: 'builtin_01', strategy_revision: 1, run_id: 'run_builtin_01',
      publication_id: ID, status: 'succeeded', page: 1, size: 50, total: 1, results: [{ ...row(1), name: '过期结果' }] }) }).catch(() => {});
  });
  await page.locator('[data-strategy-id="builtin_01"]').click();
  await expect.poll(() => Boolean(release)).toBe(true);
  await page.locator('[data-strategy-id="builtin_02"]').click();
  await expect(page.getByRole('region', { name: '龙头策略结果', exact: true }).getByText('策略测试股1', { exact: true })).toBeVisible();
  release!();
  await expect(page.getByText('过期结果', { exact: true })).toHaveCount(0);
});
test('config conflict retains draft; manual whitelist creation is disabled and owner expiry removes editor', async ({ page }) => {
  await setup(page);
  let submitted: unknown;
  await page.route('**/api/strategies/builtin_01/config**', route => route.request().method() === 'PUT'
    ? route.fulfill({ status: 409, json: { code: 'VERSION_CONFLICT' } })
    : route.fulfill({ json: { data: { strategy_id: 'builtin_01', revision: 1, enabled: true, params_json: { turnover_min: '0.03' } } } }));
  await page.locator('[data-strategy-id="builtin_01"]').click();
  await page.getByRole('button', { name: '配置所选策略' }).click();
  await expect(page.getByRole('button', { name: '保存新修订', exact: true })).toBeEnabled();
  await page.getByLabel('参数 JSON', { exact: true }).fill('{"turnover_min":"0.05"}');
  await page.getByRole('button', { name: '保存新修订', exact: true }).click();
  await expect(page.getByText('修订冲突：', { exact: false })).toBeVisible();
  await expect(page.getByLabel('参数 JSON', { exact: true })).toHaveValue('{"turnover_min":"0.05"}');
  await page.keyboard.press('Escape');
  await page.route('**/api/strategies/custom', async route => {
    submitted = route.request().postDataJSON();
    await route.fulfill({ json: { data: { strategy_id: 'custom_01', enabled: false, visibility: 'private' } } });
  });
  await page.getByRole('button', { name: '创建叠加策略', exact: true }).click();
  await page.getByLabel('策略名称', { exact: true }).fill('测试量比策略');
  await page.getByRole('button', { name: '创建停用策略', exact: true }).click();
  await expect(page.getByText('已创建停用配置，不会自动运行。')).toBeVisible();
  expect(submitted).toMatchObject({ name: '测试量比策略', factor_conditions_json: [{ factor: 'volume_ratio', op: '>=', value: '1.5' }] });
  await page.evaluate(() => window.dispatchEvent(new Event('private-session-lock')));
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByRole('button', { name: '创建叠加策略', exact: true })).toHaveCount(0);
});
test('AI polling, review and explicit confirmation create a disabled configuration only', async ({ page }) => {
  await setup(page);
  let status = 'pending', review = 'unreviewed', creates = 0;
  const task = () => ({ task_id: taskId, kind: 'strategy_create', snapshot_id: ID, status,
    verification_status: status === 'succeeded' ? 'passed' : 'pending', human_review_status: review, revision: status === 'succeeded' ? 1 : null,
    content_draft: status === 'succeeded' ? { inferences: [{ kind: 'strategy_proposal', definition: { name: 'AI量比',
      asset_type: 'stock', factor_conditions_json: { combinator: 'AND', conditions: [{ factor: 'volume_ratio', operator: 'ge', value: '1.5', unit: 'ratio' }] } } }] } : null });
  await page.route('**/api/strategies/ai-create', route => route.fulfill({ json: task() }));
  await page.route(`**/api/ai/task/${taskId}`, route => { status = 'succeeded'; return route.fulfill({ json: task() }); });
  await page.route(`**/api/ai/task/${taskId}/review`, route => { review = 'accepted'; return route.fulfill({ json: { revision: 1 } }); });
  await page.route('**/api/strategies/custom', route => {
    creates++;
    expect(route.request().postDataJSON()).toMatchObject({ task_id: taskId, reviewed_revision: 1, human_confirmed: true });
    return route.fulfill({ json: { data: { strategy_type: 'ai_generated', strategy_id: 'ai_01', enabled: false, visibility: 'private' } } });
  });
  await page.getByRole('button', { name: '创建策略·AI', exact: true }).click();
  await page.getByLabel('策略描述').fill('量比至少1.5的股票');
  await page.getByRole('button', { name: '提交草稿任务' }).click();
  await expect(page.getByRole('heading', { name: 'AI量比' })).toBeVisible();
  expect(creates).toBe(0);
  await page.getByRole('button', { name: '接受当前草稿' }).click();
  const confirm = page.getByRole('button', { name: '确认创建停用配置' });
  await expect(confirm).toBeDisabled();
  expect(creates).toBe(0);
  await page.getByLabel('我已核对当前修订，明确确认创建停用策略').check();
  await confirm.click();
  await expect(page.getByText('人工确认完成，已创建停用配置，不会自动启用或运行。')).toBeVisible();
  expect(creates).toBe(1);
});

test('AI cancel preserves description and retry starts a fresh acknowledged command', async ({ page }) => {
  await setup(page);
  const keys: string[] = [];
  let cancelled = false;
  const task = () => ({ task_id: taskId, kind: 'strategy_create', snapshot_id: ID,
    status: cancelled ? 'cancelled' : 'pending', verification_status: 'pending',
    human_review_status: 'unreviewed', revision: null, content_draft: null });
  await page.route('**/api/strategies/ai-create', route => {
    keys.push(route.request().postDataJSON().idempotency_key); cancelled = false;
    return route.fulfill({ json: task() });
  });
  await page.route(`**/api/ai/task/${taskId}`, route => route.fulfill({ json: task() }));
  await page.route(`**/api/ai/task/${taskId}/cancel`, route => {
    cancelled = true; return route.fulfill({ json: { task_id: taskId, status: 'cancelled' } });
  });
  await page.getByRole('button', { name: '创建策略·AI', exact: true }).click();
  await page.getByLabel('策略描述').fill('保留这段描述');
  await page.getByRole('button', { name: '提交草稿任务' }).click();
  await page.getByRole('button', { name: '取消任务', exact: true }).click();
  await expect(page.getByLabel('策略描述')).toHaveValue('保留这段描述');
  await expect(page.getByRole('region', { name: '策略任务状态' })).toContainText('cancelled');
  await page.getByRole('button', { name: '重试生成', exact: true }).click();
  await expect.poll(() => keys.length).toBe(2);
  expect(keys[0]).not.toBe(keys[1]);
});

test('single and batch commands freeze revisions and security drill keeps snapshot and run', async ({ page }) => {
  await setup(page);
  const requests: URL[] = [];
  page.on('request', request => { if (request.url().includes('/api/stock/')) requests.push(new URL(request.url())); });
  await page.locator('[data-strategy-id="builtin_01"]').click();
  await page.getByRole('region', { name: '情绪龙头结果', exact: true }).getByRole('button', { name: '查看 000001 策略测试股1', exact: true }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect.poll(() => requests.length).toBeGreaterThan(0);
  expect(requests[0].searchParams.get('snapshot_id')).toBe(ID);
  expect(requests[0].searchParams.get('date')).toBe(date);
  expect(new URL(page.url()).searchParams.get('run')).toBe('run_builtin_01');
  await page.keyboard.press('Escape');
  await page.route('**/api/strategies/builtin_01/run', route => {
    expect(route.request().postDataJSON()).toMatchObject({ date, snapshot_id: ID, strategy_revision: 1 });
    return route.fulfill({ json: { strategy_id: 'builtin_01', strategy_revision: 1, run_id: 'new_run', publication_id: ID, status: 'pending' } });
  });
  await page.getByRole('button', { name: '重新运行', exact: true }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('run')).toBe('new_run');
  await page.route('**/api/strategies/reload-all', route => {
    expect(route.request().postDataJSON().strategy_revisions).toEqual(CATALOG.map(def => ({ strategy_id: def.id, revision: 1 })));
    return route.fulfill({ json: { batch_id: 'batch_01', publication_id: ID, runs: [] } });
  });
  await page.getByRole('button', { name: '重载全部策略', exact: true }).click();
  await expect(page.getByText('批次 batch_01 已排队；各策略状态独立更新。')).toBeVisible();
});

test('public strategy page reads only and never loads owner or AI modules', async ({ page }) => {
  const requests: string[] = [];
  page.on('request', request => requests.push(request.url()));
  await setup(page, true);
  await expect(page.locator('[data-strategy-id]')).toHaveCount(31);
  await page.locator('[data-strategy-id="builtin_01"]').click();
  await expect(page.getByRole('region', { name: '情绪龙头结果', exact: true }).getByText('策略测试股1', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: /创建叠加策略|创建策略·AI|配置所选策略|批量加自选/ })).toHaveCount(0);
  expect(requests.filter(url => /OwnerControls|owner-client|\/api\/owner\/|\/api\/ai\/|LocalWatchButton/.test(url))).toEqual([]);
});

test('Q3 run receipt catalog reload and error retain frozen config target, revision and draft', async ({ page }) => {
  await setup(page);
  await page.locator('[data-strategy-id="builtin_01"]').click();
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let submitted = false, configReads = 0;
  await page.route('**/api/strategies/builtin_01/run', async route => {
    submitted = true; await gate;
    await route.fulfill({ json: { strategy_id: 'builtin_01', strategy_revision: 1, run_id: 'new_run', publication_id: ID } });
  });
  await page.route('**/api/strategies/builtin_01/config**', route => {
    if (route.request().method() === 'PUT') {
      expect(route.request().postDataJSON()).toMatchObject({ expected_revision: 1, params_json: { turnover_min: '0.05' } });
      return route.fulfill({ json: { data: { strategy_id: 'builtin_01', revision: 2 } } });
    }
    configReads++;
    expect(new URL(route.request().url()).searchParams.get('revision')).toBe('1');
    return route.fulfill({ json: { data: { strategy_id: 'builtin_01', revision: 1, enabled: true, params_json: { turnover_min: '0.03' } } } });
  });
  await page.getByRole('button', { name: '重新运行', exact: true }).click();
  await expect.poll(() => submitted).toBe(true);
  await page.getByRole('button', { name: '配置所选策略' }).click();
  const editor = page.getByRole('dialog', { name: '策略配置', exact: true });
  await expect(editor.getByLabel('参数 JSON', { exact: true })).toBeEnabled();
  await editor.getByLabel('参数 JSON', { exact: true }).fill('{"turnover_min":"0.05"}');
  let catalogFailed = false;
  await page.route('**/api/strategies?**', route => {
    catalogFailed = true;
    return route.fulfill({ status: 503, json: { code: 'STORAGE_UNAVAILABLE' } });
  });
  release();
  await expect.poll(() => catalogFailed).toBe(true);
  await expect(page.locator('.strategies > [role="alert"]')).toBeVisible();
  await expect(editor).toBeVisible();
  await expect(editor.getByLabel('参数 JSON', { exact: true })).toHaveValue('{"turnover_min":"0.05"}');
  await expect(editor).toContainText('固定修订 1');
  expect(configReads).toBe(1);
  await editor.getByRole('button', { name: '保存新修订' }).click();
  await expect(editor).toHaveCount(0);
});
test('Q4 late receipt does not overwrite same-strategy page back navigation', async ({ page }) => {
  await setup(page);
  await page.locator('[data-strategy-id="builtin_01"]').click();
  const results = page.getByRole('region', { name: '情绪龙头结果', exact: true });
  await results.getByRole('button', { name: '下一页', exact: true }).click();
  await expect(results.getByText('策略测试股51', { exact: true })).toBeVisible();
  let release!: () => void, submitted = false;
  const gate = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/api/strategies/builtin_01/run', async route => {
    submitted = true; await gate;
    await route.fulfill({ json: { strategy_id: 'builtin_01', strategy_revision: 1, run_id: 'late_run', publication_id: ID } });
  });
  await page.getByRole('button', { name: '重新运行', exact: true }).click();
  await expect.poll(() => submitted).toBe(true);
  await page.goBack();
  await expect(results.getByText('策略测试股1', { exact: true })).toBeVisible();
  const restored = page.url();
  release();
  await expect(page.getByText('新运行已排队，旧运行保持不变。', { exact: true })).toBeVisible();
  expect(page.url()).toBe(restored);
  expect(new URL(page.url()).searchParams.get('run')).toBe('run_builtin_01');
});
test('owner session gate preserves the strategies Workbench entry after explicit pairing check', async ({ page }) => {
  await setup(page);
  let paired = false;
  await page.route('**/api/owner/v1/session', route => route.fulfill(paired ? { json: {
    owner_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', session_id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
    expires_at: new Date(Date.now() + 3600000).toISOString(),
  } } : { status: 401, json: { code: 'session_unauthorized' } }));
  await page.route('**/api/owner/v1/pair', route => {
    paired = true;
    return route.fulfill({ json: {} });
  });
  await page.reload();
  await expect(page.getByRole('heading', { name: '私人会话已锁定' })).toBeVisible();
  await expect(page.getByRole('heading', { name: '策略筛选', exact: true })).not.toBeVisible();
  await expect(page.getByRole('button', { name: '创建叠加策略', exact: true })).toHaveCount(0);
  await page.getByLabel('一次性配对码').fill('synthetic-pairing-code');
  await page.getByRole('button', { name: '配对', exact: true }).click();
  await expect(page.getByRole('heading', { name: '策略筛选', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: '创建叠加策略', exact: true })).toBeEnabled();
});

test('catalog remains usable when no published snapshot is available', async ({ page }) => {
  await mockLeaders(page);
  await page.route('**/api/snapshots/list?**', route => route.fulfill({ json: wrap({ snapshots: [] }) }));
  await page.route('**/api/owner/v1/session', route => route.fulfill({ json: {
    owner_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', session_id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
    expires_at: new Date(Date.now() + 3600000).toISOString(),
  } }));
  await page.goto(`/strategies?date=${date}`);
  await expect(page.locator('[data-strategy-id]')).toHaveCount(31);
  await expect(page.getByText('运行未归档', { exact: false })).toHaveCount(31);
});
