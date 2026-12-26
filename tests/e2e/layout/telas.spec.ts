import AxeBuilder from '@axe-core/playwright';
import { test, expect } from '../../apoio/base.ts';
import { PUBLICAS, TELAS } from '../../apoio/telas.ts';
import type { Conta } from '../../apoio/dados.ts';
import type { Page } from '@playwright/test';

const PARTES = 3;

/** O que está errado na tela aberta, em frases. Lista vazia: tudo certo. */
async function problemas(page: Page): Promise<string[]> {
  const doLayout = await page.evaluate(() => {
    const lista: string[] = [], largura = document.documentElement.clientWidth;
    if (document.documentElement.scrollWidth > largura + 1) {
      const culpado = [...document.querySelectorAll('main *')].filter(e => e.getBoundingClientRect().right > largura + 1).at(-1);
      lista.push(`rolagem lateral: ${culpado?.outerHTML.slice(0, 120)}`);
    }
    for (const img of document.images) if (img.complete && img.src && !img.naturalWidth && img.offsetParent) lista.push(`imagem quebrada: ${img.src}`);
    // Preferência do projeto: nada de setas nos textos da interface.
    if (/[←→↑↓⇐⇒➔➜»«]/.test(document.body.innerText)) lista.push('seta em texto da interface');
    if (/\{\{|\{%|undefined|\bNaN\b|\[object Object\]/.test(document.body.innerText)) lista.push('texto técnico aparecendo na tela');
    return lista;
  });
  const { violations } = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa']).exclude('.leaflet-container').analyze();
  return [...doLayout, ...violations.filter(v => v.impact === 'critical' || v.impact === 'serious')
    .map(v => `${v.id} (${v.nodes.length}): ${v.nodes.slice(0, 3).map(n => n.target.join(' ')).join(' | ')}`)];
}

async function conferir(page: Page, telas: [string, string][]): Promise<void> {
  const achados: string[] = [];
  for (const [nome, url] of telas) {
    await page.goto(url);
    await page.waitForLoadState('networkidle');
    achados.push(...(await problemas(page)).map(p => `${nome}: ${p}`));
  }
  expect(achados).toEqual([]);
}

test('telas públicas', async ({ page }) => conferir(page, Object.entries(PUBLICAS)));

for (const conta of Object.keys(TELAS) as Conta[]) {
  for (let parte = 0; parte < PARTES; parte++) {
    test(`telas de ${conta} (${parte + 1} de ${PARTES})`, async ({ entrarComo }) => {
      test.setTimeout(90_000);
      await conferir(await entrarComo(conta), Object.entries(TELAS[conta]!()).filter((_, i) => i % PARTES === parte));
    });
  }
}
