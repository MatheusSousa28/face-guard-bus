import { test, expect, entrar, visivel } from '../../apoio/base.ts';
import { arquivo, CONTAS, dados } from '../../apoio/dados.ts';

test('senha errada não entra e a mensagem não revela qual dado está errado', async ({ page }) => {
  await entrar(page, CONTAS.outraFamilia, 'Errada123!');
  await expect(visivel(page, 'Email ou senha incorretos.')).toBeVisible();
  await expect(page).toHaveURL(/\/login\//);
});

test('entrar aceita o e-mail em maiúsculas e sair encerra a sessão', async ({ page }) => {
  await entrar(page, CONTAS.outraFamilia.toUpperCase());
  await page.waitForURL('**/home/');
  await page.locator('form[action*="logout"] button[title="Sair"]').click();
  await page.waitForURL('**/login/**');
  await page.goto('/home/');
  await expect(page).toHaveURL(/\/login\//);
});

test('a tela de criar conta confere cada campo antes de liberar o envio', async ({ page }) => {
  await page.goto('/cadastro/');
  const enviar = page.locator('#form-cadastro [type=submit]'), cpf = page.locator('[name=cpf]');
  await expect(enviar).toBeDisabled();
  await cpf.pressSequentially('11111111111');
  await expect(cpf).toHaveValue('111.111.111-11');
  await cpf.blur();
  await expect(visivel(page, 'Informe um CPF válido, com 11 números.')).toBeVisible();
  await page.locator('#senha').fill('fraca');
  await page.locator('#confirmar_senha').fill('outra');
  await expect(visivel(page, 'As senhas não coincidem.')).toBeVisible();
  await expect(enviar).toBeDisabled();
});

test('cadastro de responsável: envia, espera aprovação, a escola aprova e a conta entra', async ({ page, entrarComo }) => {
  const email = 'lia.nova@teste.local', senha = 'NovaSenha123!';
  await page.goto('/cadastro/');
  await page.locator('[name=first_name]').fill('Lia');
  await page.locator('[name=last_name]').fill('Ramos');
  await page.locator('[name=cpf]').fill(dados().cpfNovo);
  await page.locator('[name=email]').fill(email);
  await page.locator('#senha').fill(senha);
  await page.locator('#confirmar_senha').fill(senha);
  await page.locator('[name=foto_perfil]').setInputFiles(arquivo('foto.png'));
  await page.locator('[name=ciencia]').check();
  await page.locator('#form-cadastro [type=submit]').click();
  await page.waitForURL('**/login/**');

  await entrar(page, email, senha);
  await expect(visivel(page, 'aguarda aprovação')).toBeVisible();

  const escola = await entrarComo('escola');
  await escola.goto('/usuarios/painel/aprovacoes/?categoria=responsavel');
  await escola.locator('.pending-card', { hasText: 'Lia Ramos' }).locator('form[action*="/aprovar/"] button').click();
  await escola.locator('#pending-confirm-submit').click();
  await expect(visivel(escola, 'Cadastro aprovado com sucesso!')).toBeVisible();

  await entrar(page, email, senha);
  await page.waitForURL('**/home/');
});

test('a escola recusa um cadastro e ele some da fila', async ({ entrarComo }) => {
  const escola = await entrarComo('escola');
  await escola.goto('/usuarios/painel/aprovacoes/?categoria=responsavel');
  const cartao = escola.locator('.pending-card', { hasText: 'Bento Ferreira' });
  await cartao.locator('form[action*="/reprovar/"] button').click();
  await escola.locator('#pending-confirm-submit').click();
  await escola.waitForURL('**/aprovacoes/**');
  await expect(cartao).toHaveCount(0);
});

test('trocar a senha exige a atual e a nova passa a valer', async ({ page, entrarComo }) => {
  const conta = await entrarComo('perfil'), nova = 'OutraSenha456!';
  await conta.goto('/usuarios/perfil/alterar-senha/');
  const enviar = conta.locator('#password-change-form [type=submit]');
  await conta.locator('[name=senha_atual]').fill('Errada123!');
  await conta.locator('[name=nova_senha]').fill('curta');
  await expect(enviar).toBeDisabled();
  await conta.locator('[name=nova_senha]').fill(nova);
  await conta.locator('[name=confirmar_senha]').fill(nova);
  await enviar.click();
  await expect(visivel(conta, 'A senha atual está incorreta.')).toBeVisible();
  await conta.locator('[name=senha_atual]').fill(dados().senha);
  await Promise.all([conta.waitForResponse(r => r.request().method() === 'POST' && r.ok()), enviar.click()]);
  await entrar(page, CONTAS.perfil, nova);
  await page.waitForURL('**/home/');
});
