import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './tests',
  testMatch: '**/*.spec.ts',
  fullyParallel: false,
  workers: 1,
  timeout: 35_000,
  use: {
    baseURL: 'http://127.0.0.1:18866/nh/',
    viewport: { width: 1440, height: 900 },
    trace: 'retain-on-failure',
  },
  webServer: {
    command: 'python3 ../tests/e2e/spa_fixture.py --port 18866 --large',
    url: 'http://127.0.0.1:18866/nh/',
    timeout: 90_000,
  },
});
