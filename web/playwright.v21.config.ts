import { defineConfig } from '@playwright/test';

const suite = process.env.DRAGON_V21_SUITE;
if (!['market', 'strategies', 'monitoring-configured', 'monitoring-empty'].includes(suite ?? '')) {
  throw new Error('Use npm run test:e2e:v21 or set an explicit DRAGON_V21_SUITE');
}
const monitoring = suite!.startsWith('monitoring-');
// Synthetic identifiers are confined to this browser harness, never app defaults.
const sources = suite === 'monitoring-configured' ? JSON.stringify({
  overseas: [{ source_id: 'test-overseas', label: 'Test overseas' }],
  events: [{ source_id: 'test-overseas', label: 'Test events' }],
  popularity: [
    { source_id: 'test-a', label: 'Test A', ranking_id: 'test-ranking' },
    { source_id: 'test-b', label: 'Test B', ranking_id: 'test-ranking' },
  ],
  flash: [
    { source_id: 'test-cls', label: 'Test CLS', publisher: 'cls' },
    { source_id: 'test-jin10', label: 'Test Jin10', publisher: 'jin10' },
  ],
}) : '{}';
process.env.VITE_RESET_WORKBENCH = '1';
process.env.VITE_MONITORING_SOURCES = sources;

function server(port: number, owner: boolean) {
  return {
    command: `npm run dev -- --port ${port} --strictPort`,
    url: `http://127.0.0.1:${port}`,
    reuseExistingServer: false,
    timeout: 30000,
    env: {
      VITE_RESET_WORKBENCH: '1', VITE_PRIVATE_REVIEW: owner ? '1' : '0',
      VITE_PUBLIC_SHARING: owner ? '0' : '1',
      VITE_PRIVATE_AI: owner ? '1' : '0',
      VITE_MONITORING_SOURCES: sources,
    },
  };
}

export default defineConfig({
  testDir: './tests/e2e',
  testMatch: suite === 'strategies' ? 'strategies.spec.ts'
    : monitoring ? 'monitoring.spec.ts' : 'v21-market.spec.ts',
  outputDir: `./.temp/v21-e2e/${suite}`,
  workers: 1,
  timeout: 30000,
  expect: { timeout: 10000 },
  reporter: 'list',
  use: {
    browserName: 'chromium',
    channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge',
    locale: 'zh-CN',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  ...(monitoring ? {
    ...(suite === 'monitoring-empty'
      ? { grep: /unconfigured/ } : { grepInvert: /unconfigured/ }),
  } : {}),
  projects: suite === 'strategies' ? [
    { name: 'owner', grepInvert: /public strategy/, use: { baseURL: 'http://127.0.0.1:5196' } },
    { name: 'public', grep: /public strategy/, use: { baseURL: 'http://127.0.0.1:5197' } },
  ] : [{ name: suite, use: { baseURL: 'http://127.0.0.1:5197' } }],
  webServer: suite === 'strategies'
    ? [server(5196, true), server(5197, false)] : [server(5197, false)],
});
