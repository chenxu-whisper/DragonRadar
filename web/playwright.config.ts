import { defineConfig } from '@playwright/test';

const explicitResetSpec = process.argv.some(
  value => /(?:^|[\\/])reset-(?:realtime|lhb)\.spec\.ts$/.test(value),
);

const defaultWebServer = {
  command: 'npm run dev',
  url: 'http://127.0.0.1:5173',
  reuseExistingServer: false,
  timeout: 30000,
};

const defaultConfig = defineConfig({
  testDir: './tests/e2e',
  testIgnore: [
    '**/reset-*.spec.ts', '**/v21-market.spec.ts',
    '**/monitoring.spec.ts', '**/strategies.spec.ts',
    // These suites have their own capability flags and operator prerequisites.
    '**/b8-residual.spec.ts', '**/parent-frontend-fixes.spec.ts',
    '**/parent-source-clocks.spec.ts',
  ],
  outputDir: './.temp/playwright/results',
  fullyParallel: true,
  workers: 2,
  timeout: 30000,
  expect: { timeout: 7000 },
  reporter: [['list'], ['html', { outputFolder: '.temp/playwright/report', open: 'never' }]],
  use: {
    baseURL: 'http://127.0.0.1:5173',
    browserName: 'chromium',
    channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge',
    locale: 'zh-CN',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  webServer: defaultWebServer,
});

export default defineConfig({
  ...defaultConfig,
  ...(explicitResetSpec ? { testIgnore: [] } : {}),
  webServer: {
    ...defaultWebServer,
    ...(explicitResetSpec
      ? { env: { VITE_RESET_WORKBENCH: '1', VITE_PRIVATE_REVIEW: '0' } }
      : {}),
  },
});
