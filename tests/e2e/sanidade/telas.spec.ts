import { test, expect } from '../../apoio/base.ts';
import { PUBLICAS, TELAS } from '../../apoio/telas.ts';
import type { Conta } from '../../apoio/dados.ts';

const PARTES = 3;

test('as telas públicas abrem', async ({ page }) => {
  for (const [nome, url] of Object.entries(PUBLICAS)) {
    await test.step(nome, async () => {
      expect((await page.goto(url))?.status(), nome).toBe(200);
      await expect(page.locator('h1').first(), nome).toBeVisible();
    });
  }
});

for (const conta of Object.keys(TELAS) as Conta[]) {
  // Em partes, para rodarem ao mesmo tempo.
  for (let parte = 0; parte < PARTES; parte++) test(`as telas de ${conta} abrem sem erro (${parte + 1} de ${PARTES})`, async ({ entrarComo }) => {
    const page = await entrarComo(conta);
    for (const [nome, url] of Object.entries(TELAS[conta]!()).filter((_, i) => i % PARTES === parte)) {
      await test.step(nome, async () => {
        const resposta = await page.goto(url);
        expect(resposta?.status(), nome).toBe(200);
        expect(new URL(page.url()).pathname, `${nome} não desvia para outra tela`).toBe(url.split('?')[0]);
        await expect(page.locator('h1').first(), nome).toBeVisible();
      });
    }
  });
}

test('os links do menu levam a telas que existem', async ({ entrarComo }) => {
  for (const conta of Object.keys(TELAS) as Conta[]) {
    const page = await entrarComo(conta);
    await page.goto('/home/');
    const links = await page.locator('a[href^="/"]').evaluateAll(itens => [...new Set(itens.map(i => i.getAttribute('href')!.split('#')[0]!))]);
    expect(links.length).toBeGreaterThan(4);
    for (const link of links) expect((await page.request.get(link)).status(), `${conta}: ${link}`).toBeLessThan(400);
  }
});
