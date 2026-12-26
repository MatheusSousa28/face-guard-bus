import { test as base, expect, type APIResponse, type Browser, type BrowserContext, type Locator, type Page } from '@playwright/test';
import { CONTAS, dados, sessao, type Conta } from './dados.ts';

const PIXEL = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64');

/** Guarda erros de JavaScript e respostas 500: o teste falha no fim, mesmo que a tela pareça certa. */
function vigiar(contexto: BrowserContext, erros: string[]): void {
  contexto.on('weberror', erro => erros.push(`JavaScript: ${erro.error().message}`));
  contexto.on('response', resposta => { if (resposta.status() >= 500) erros.push(`${resposta.status()} em ${resposta.url()}`); });
}

/** Os mapas não baixam imagens de fora: o teste não depende desse serviço. */
const semMapaExterno = (contexto: BrowserContext) =>
  contexto.route(/basemaps\.cartocdn|tile\.openstreetmap/, rota => rota.fulfill({ contentType: 'image/png', body: PIXEL }));

export interface Posicao { latitude: number; longitude: number; }
interface Extras { erros: string[]; vigia: void; entrarComo: (conta: Conta, posicao?: Posicao) => Promise<Page>; }

export const test = base.extend<Extras>({
  erros: async ({}, usar) => { await usar([]); },
  vigia: [async ({ context, erros }, usar) => {
    vigiar(context, erros);
    await semMapaExterno(context);
    await usar();
    expect(erros, 'erros de JavaScript ou respostas 500').toEqual([]);
  }, { auto: true }],
  /** Abre uma janela separada, já dentro da conta. */
  entrarComo: async ({ browser, erros, contextOptions, viewport, userAgent, isMobile, hasTouch }, usar) => {
    const abertas: BrowserContext[] = [];
    await usar(async (conta, posicao) => {
      const contexto = await browser.newContext({ ...contextOptions, viewport, userAgent, isMobile, hasTouch, locale: 'pt-BR', permissions: posicao ? ['camera', 'geolocation'] : ['camera'], ...(posicao && { geolocation: posicao }), storageState: sessao(conta) });
      abertas.push(contexto);
      vigiar(contexto, erros);
      await semMapaExterno(contexto);
      return contexto.newPage();
    });
    for (const contexto of abertas) await contexto.close();
  },
});
export { expect };

/** Texto que a pessoa vê: o mesmo aviso também existe escondido na página, à espera de ser exibido. */
export const visivel = (page: Page, texto: string | RegExp): Locator => page.getByText(texto).filter({ visible: true }).first();

export async function entrar(page: Page, email: string, senha = dados().senha): Promise<void> {
  await page.goto('/login/');
  await page.locator('[name=email]').fill(email);
  await page.locator('#senha').fill(senha);
  await page.locator('#form-login [type=submit]').click();
}

export async function guardarSessao(browser: Browser, conta: Conta): Promise<void> {
  const page = await browser.newPage();
  await entrar(page, CONTAS[conta]);
  await page.waitForURL('**/home/');
  await page.context().storageState({ path: sessao(conta) });
  await page.close();
}

type Corpo = { form?: Record<string, string>; json?: unknown; multipart?: Record<string, string | { name: string; mimeType: string; buffer: Buffer }> };
/** Envio direto ao servidor, com a sessão e o token da conta, pulando as validações da tela. */
export async function postar(page: Page, url: string, corpo: Corpo = {}, cabecalhos: Record<string, string> = {}): Promise<APIResponse> {
  const token = (await page.context().cookies()).find(c => c.name === 'csrftoken')?.value ?? '';
  return page.request.post(url, {
    ...(corpo.json === undefined ? {} : { data: corpo.json }), ...(corpo.form && { form: corpo.form }), ...(corpo.multipart && { multipart: corpo.multipart }),
    headers: { 'X-CSRFToken': token, ...cabecalhos }, maxRedirects: 0,
  });
}
