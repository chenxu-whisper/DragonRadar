import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const root = fileURLToPath(new URL('../', import.meta.url));
const cli = require.resolve('@playwright/test/cli');
for (const suite of ['market', 'monitoring-configured', 'monitoring-empty', 'strategies']) {
  const result = spawnSync(process.execPath, [
    cli, 'test', '--config', 'playwright.v21.config.ts', ...process.argv.slice(2),
  ], {
    cwd: root,
    env: { ...process.env, DRAGON_V21_SUITE: suite },
    stdio: 'inherit',
    shell: false,
  });
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(result.status ?? 1);
}
