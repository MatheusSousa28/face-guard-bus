import { test, expect, entrar, postar, visivel } from '../../apoio/base.ts';
import { arquivo, CONTAS, dados, type Conta } from '../../apoio/dados.ts';
import { TELAS } from '../../apoio/telas.ts';
import { readFileSync } from 'node:fs';

test('sem entrar, nenhuma tela interna abre', async ({ page }) => {
  for (const telas of Object.values(TELAS)) for (const [nome, url] of Object.entries(telas())) {
    const resposta = await page.request.get(url, { maxRedirects: 0 });
    expect(resposta.status(), nome).toBe(302);
    expect(resposta.headers()['location'], nome).toContain('/login/');
  }
});

for (const conta of ['familia', 'motoristaParado'] as Conta[]) {
  test(`${conta} não abre as telas de gestão da escola`, async ({ entrarComo }) => {
    const page = await entrarComo(conta);
    for (const [nome, url] of Object.entries(TELAS.escola!()).filter(([, u]) => u.includes('/painel/'))) {
      expect((await page.request.get(url, { maxRedirects: 0 })).status(), nome).not.toBe(200);
    }
  });
}

test('uma família não lê nem altera o que é de outra', async ({ entrarComo }) => {
  const page = await entrarComo('outraFamilia'), { alunos, termos, senha } = dados();
  await page.goto('/home/');
  for (const url of [`/alunos/termos/${termos.ana}/`, `/alunos/termos/${termos.ana}/arquivo/final/`, `/alunos/${alunos.ana}/dados/`, `/alunos/${alunos.ana}/editar/`]) {
    expect((await page.request.get(url, { maxRedirects: 0 })).status(), url).not.toBe(200);
  }
  await postar(page, `/alunos/${alunos.ana}/editar/`, { form: { nome: 'Nome Trocado', data_nascimento: '2016-05-10' } });
  await postar(page, `/alunos/${alunos.ana}/cancelar/`);
  await postar(page, `/alunos/termos/${termos.ana}/revogar/`, { form: { senha } });
  const dona = await entrarComo('familia');
  await dona.goto('/alunos/');
  await expect(dona.locator('[data-aluno]', { hasText: 'Ana Ferreira' })).toContainText('Cadastro aprovado');
});

test('envio de outro site, sem o token, é recusado', async ({ entrarComo }) => {
  const page = await entrarComo('escola');
  for (const url of [`/usuarios/painel/usuarios/deletar/aluno/${dados().alunos.bruno}/`, '/transporte/painel/veiculos/novo/', '/logout/']) {
    expect((await page.request.post(url, { form: { x: '1' } })).status(), url).toBe(403);
  }
});

test('muitas senhas erradas pausam a conta', async ({ page }) => {
  for (let i = 0; i < 8; i++) await entrar(page, CONTAS.bloqueio, `Errada${i}!`);
  await entrar(page, CONTAS.bloqueio);
  await expect(visivel(page, 'Muitas tentativas seguidas.')).toBeVisible();
  await expect(page).toHaveURL(/\/login\//);
});

test('texto de ataque no login é tratado como texto', async ({ page }) => {
  for (const ataque of ["' OR 1=1 --", '"; DROP TABLE usuarios_usuario; --']) {
    const token = await (await page.goto('/login/'))!.headerValue('set-cookie');
    expect(token).toContain('csrftoken');
    const resposta = await postar(page, '/login/', { form: { email: ataque, senha: ataque } });
    expect(resposta.status()).toBe(200);
  }
  await entrar(page, CONTAS.outraFamilia);
  await page.waitForURL('**/home/');
});

test('o servidor repete as validações do cadastro, sem depender da tela', async ({ page }) => {
  await page.goto('/cadastro/');
  const { senha, cpfLivre, cpfUsado } = dados();
  const foto = { name: 'foto.png', mimeType: 'image/png', buffer: readFileSync(arquivo('foto.png')) };
  const falsa = { ...foto, buffer: readFileSync(arquivo('falsa.png')) }, grande = { ...foto, buffer: readFileSync(arquivo('grande.png')) };
  const certo = { first_name: 'Nilo', last_name: 'Prado', email: 'nilo@teste.local', cpf: cpfLivre, senha, confirmar_senha: senha, ciencia: 'on', foto_perfil: foto };
  const casos: [string, Partial<Record<keyof typeof certo, unknown>>, RegExp][] = [
    ['nome com código', { first_name: '<script>alert(1)</script>' }, /só com letras/],
    ['CPF com dígito errado', { cpf: '12345678900' }, /CPF válido/],
    ['CPF repetido', { cpf: cpfUsado }, /já está cadastrado/],
    ['e-mail inválido', { email: 'sem-arroba' }, /e-mail válido/],
    ['e-mail repetido', { email: CONTAS.familia }, /já está cadastrado/],
    ['senha fraca', { senha: 'abc', confirmar_senha: 'abc' }, /8 a 128 caracteres/],
    ['senhas diferentes', { confirmar_senha: 'Outra123!' }, /não coincidem/],
    ['texto com nome de foto', { foto_perfil: falsa }, /PNG|JPG|imagem/i],
    ['foto acima do limite', { foto_perfil: grande }, /3 MB/],
    ['sem ler o aviso', { ciencia: '' }, /aviso de privacidade/],
  ];
  for (const [nome, troca, mensagem] of casos) {
    const resposta = await postar(page, '/cadastro/', { multipart: { ...certo, ...troca } as never });
    expect(resposta.status(), nome).toBe(200);
    const avisos = [...(await resposta.text()).matchAll(/data-action-message[^>]*>([^<]*)</g)].map(m => m[1]).join(' ');
    expect(avisos, nome).toMatch(mensagem);
  }
});

test('GPS e reconhecimento são só do motorista', async ({ entrarComo }) => {
  for (const conta of ['familia', 'escola'] as Conta[]) {
    const page = await entrarComo(conta);
    await page.goto('/home/');
    for (const url of ['/transporte/api/gps/', '/transporte/api/reconhecimento/']) {
      expect((await postar(page, url, { json: { latitude: 0, longitude: 0 } })).status(), `${conta} ${url}`).toBe(403);
    }
  }
});

test('cabeçalhos e cookies protegem a sessão', async ({ page }) => {
  await entrar(page, CONTAS.outraFamilia);
  await page.waitForURL('**/home/');
  const cabecalhos = (await page.request.get('/home/')).headers();
  expect(cabecalhos['x-frame-options']).toBe('DENY');
  expect(cabecalhos['x-content-type-options']).toBe('nosniff');
  expect(cabecalhos['referrer-policy']).toBe('same-origin');
  const cookie = (await page.context().cookies()).find(c => c.name === 'sessionid')!;
  expect(cookie.httpOnly).toBe(true);
  expect(cookie.sameSite).toBe('Lax');
});
