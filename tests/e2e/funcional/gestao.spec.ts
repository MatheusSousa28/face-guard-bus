import { test, expect } from '../../apoio/base.ts';

test('veículo: a tela barra dados inválidos, salva e não repete placa', async ({ entrarComo }) => {
  const page = await entrarComo('escola');
  const preencher = async (placa: string) => {
    await page.goto('/transporte/painel/veiculos/novo/');
    await expect(page.locator('#save-vehicle')).toBeDisabled();
    await page.locator('[name=modelo]').fill('Volare');
    await page.locator('[name=placa]').fill(placa);
    await page.locator('[name=cor]').fill('Branco');
    await page.locator('[name=capacidade]').fill('24');
    await page.locator('label:has([name=motoristas])').first().click();
    await page.locator('#save-vehicle').click();
  };
  await preencher('NOV1A23');
  await page.waitForURL('**/painel/veiculos/');
  await expect(page.locator('main')).toContainText('NOV1A23');
  await preencher('NOV1A23');
  await expect(page).toHaveURL(/novo/);
});

test('usuários: pesquisar encontra pelo nome e mostra vazio quando não há', async ({ entrarComo }) => {
  const page = await entrarComo('escola');
  await page.goto('/usuarios/painel/usuarios/?categoria=responsavel');
  const busca = page.locator('input[type=search]:visible').first();
  await busca.fill('Helena');
  await expect(page.locator('main')).toContainText('familia@teste.local');
  await expect(page.locator('main')).not.toContainText('outra.familia@teste.local');
  await busca.fill('zzzz');
  await expect(page.locator('main')).not.toContainText('familia@teste.local');
});

test('meus alunos: pesquisar filtra os cartões', async ({ entrarComo }) => {
  const page = await entrarComo('outraFamilia');
  await page.goto('/alunos/');
  const cartoes = page.locator('[data-aluno]:visible');
  await expect(cartoes).toHaveCount(13);
  await page.locator('#busca-aluno').fill('carla');
  await expect(cartoes).toHaveCount(1);
  await page.locator('#busca-aluno').fill('zzzz');
  await expect(page.locator('#busca-vazia')).toBeVisible();
});

test('viagens de hoje: a escolha de abrir ou recolher continua depois de recarregar', async ({ entrarComo }) => {
  const page = await entrarComo('familia');
  await page.goto('/home/');
  const viagem = page.locator('[data-viagem]:visible').first(), aberta = () => viagem.evaluate(e => (e as HTMLDetailsElement).open);
  const antes = await aberta();
  await viagem.locator('summary').click();
  await expect.poll(aberta).toBe(!antes);
  await page.reload();
  await expect.poll(aberta).toBe(!antes);
});

test('sair de um formulário alterado pede confirmação', async ({ entrarComo }) => {
  const page = await entrarComo('escola');
  await page.goto('/transporte/painel/veiculos/novo/');
  await page.locator('[name=modelo]').pressSequentially('Volare');
  await page.locator('a[href*="/painel/veiculos/"]:visible').last().click();
  await expect(page.locator('dialog[open], .swal2-popup, [role=dialog]:visible').first()).toBeVisible();
  await expect(page).toHaveURL(/novo/);
});
