import { defineConfig, devices } from '@playwright/test';

const porta = Number(process.env.PORTA ?? 8199);
const python = process.env.PYTHON ?? '../.venv/bin/python';
const pasta = process.env.RESULTADOS ?? 'resultados';
// SEM_SANIDADE=1 serve só para repetir uma suíte durante o desenvolvimento.
const antes = [process.env.SEM_SANIDADE ? 'entrar' : 'sanidade'];
const celular = { ...devices['Pixel 7'], viewport: { width: 390, height: 844 } };

export default defineConfig({
  testDir: './e2e',
  outputDir: `./${pasta}/evidencias`,
  timeout: 45_000,
  expect: { timeout: 10_000 },
  workers: Number(process.env.WORKERS ?? 4),
  forbidOnly: true,
  fullyParallel: true, // cada teste usa a própria conta ou só consulta
  reporter: [['list'], ['html', { outputFolder: `${pasta}/html`, open: 'never' }], ['json', { outputFile: `${pasta}/e2e.json` }]],
  use: {
    baseURL: `http://127.0.0.1:${porta}`,
    locale: 'pt-BR',
    timezoneId: 'America/Sao_Paulo',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    permissions: ['camera'],
    launchOptions: { args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'] },
  },
  // Banco e arquivos próprios em .dados/, recriados a cada execução. Nunca usa o db.sqlite3 nem o .env do projeto.
  webServer: {
    command: `${python} ambiente/servidor.py ${porta}`,
    url: `http://127.0.0.1:${porta}/login/`,
    reuseExistingServer: false,
    timeout: 60_000,
  },
  projects: [
    { name: 'entrar', testMatch: /entrar\.setup\.ts/ },
    // Se a sanidade falhar, o resto nem começa.
    { name: 'sanidade', testDir: './e2e/sanidade', testMatch: /.*\.spec\.ts/, dependencies: ['entrar'] },
    { name: 'funcional', testDir: './e2e/funcional', dependencies: antes },
    { name: 'seguranca', testDir: './e2e/seguranca', dependencies: antes },
    { name: 'celular', testDir: './e2e/layout', use: celular, dependencies: antes },
    { name: 'tablet', testDir: './e2e/layout', use: { viewport: { width: 820, height: 1180 } }, dependencies: antes },
    { name: 'computador', testDir: './e2e/layout', use: { viewport: { width: 1440, height: 900 } }, dependencies: antes },
  ],
});
