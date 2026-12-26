import { test, expect, visivel } from '../../apoio/base.ts';
import { arquivo, dados } from '../../apoio/dados.ts';
import type { Page } from '@playwright/test';

async function iniciar(page: Page, nome: string): Promise<void> {
  await page.goto('/alunos/cadastrar/');
  await page.locator('#form-dados [name=nome]').fill(nome);
  const data = page.locator('#form-dados input:visible[placeholder*="/"], #form-dados input[type=date]:visible').first();
  await data.click();
  await data.pressSequentially('10052017');
  await page.keyboard.press('Tab');
  await page.locator('[name=vinculo]').selectOption('mae');
  await page.locator('#form-dados [type=submit]').click();
  await expect(page.locator('#etapa2-titulo')).toBeVisible();
}

async function baixarExemplo(page: Page, destino: string): Promise<string> {
  const [baixado] = await Promise.all([page.waitForEvent('download'), page.locator('a[href*="/arquivo/exemplo/"]:visible').first().click()]);
  const caminho = arquivo(destino);
  await baixado.saveAs(caminho);
  return caminho;
}

test('do termo assinado à aprovação: o cadastro completo de um aluno', async ({ entrarComo }) => {
  test.setTimeout(90_000);
  const nome = 'Fabio Ramos', familia = await entrarComo('cadastro');
  await iniciar(familia, nome);

  await test.step('um PDF qualquer é recusado e o termo certo é aceito', async () => {
    const form = familia.locator('[data-form-termo]');
    await form.locator('[name=arquivo]').setInputFiles(arquivo('falso.pdf'));
    await form.locator('[type=submit]').click();
    await expect(visivel(familia, 'O PDF está incompleto ou corrompido.')).toBeVisible();
    await form.locator('[name=arquivo]').setInputFiles(await baixarExemplo(familia, 'termo-familia.pdf'));
    await form.locator('[type=submit]').click();
    await expect(familia.locator('#etapa3-titulo')).toBeVisible();
  });

  await test.step('foto, rosto pela câmera, turno e pontos', async () => {
    await expect(familia.locator('#btn-salvar')).toBeDisabled();
    await familia.locator('#profile-photo-input').setInputFiles(arquivo('foto.png'));
    await familia.locator('#activate-face-camera').click();
    await expect(familia.locator('#capture-face')).toBeEnabled();
    await familia.waitForTimeout(500); // a câmera falsa leva um instante para entregar a primeira imagem
    await familia.locator('#capture-face').click();
    await expect(familia.locator('#face-preview')).toBeVisible();
    await familia.locator('[data-turno=manha]').click();
    for (const sentido of ['ida', 'volta']) {
      const campo = familia.locator(`[data-abrir-mapa=${sentido}]`);
      if (!(await campo.isVisible())) continue;
      await campo.click();
      const mapa = familia.locator('[data-dialogo-mapa]'), usar = mapa.locator('[data-usar-ponto]');
      await expect(mapa.locator('.leaflet-marker-icon').first()).toBeVisible();
      for (let i = 0; !(await usar.isEnabled()) && i < await mapa.locator('.leaflet-marker-icon').count(); i++) {
        await mapa.locator('.leaflet-marker-icon').nth(i).click({ force: true });
      }
      await usar.click();
      await expect(mapa).toBeHidden();
    }
    await expect(familia.locator('#btn-salvar')).toBeEnabled();
    await familia.locator('#btn-salvar').click();
    await expect(familia.locator('#etapa4-titulo')).toBeVisible();
  });

  await familia.goto('/alunos/');
  await expect(familia.locator('[data-aluno]', { hasText: nome })).toContainText('Aguardando aprovação');

  await test.step('a escola confere, guarda o termo final e aprova', async () => {
    const escola = await entrarComo('escola');
    await escola.goto('/usuarios/painel/aprovacoes/');
    await escola.locator('.pending-card', { hasText: nome }).getByRole('link', { name: /Analisar/ }).click();
    await expect(escola.locator('[data-aprovar]')).toBeDisabled();
    await escola.locator('#form-termo-final [name=arquivo]').setInputFiles(await baixarExemplo(escola, 'termo-final.pdf'));
    await escola.locator('#form-termo-final [name=conferido]').check();
    await escola.locator('#form-termo-final [type=submit]').click();
    await expect(visivel(escola, 'Termo guardado com as duas assinaturas.')).toBeVisible();
    await escola.locator('[data-aprovar]').click();
    await expect(visivel(escola, 'Cadastro aprovado com sucesso!')).toBeVisible();
  });

  await familia.goto('/home/');
  await expect(familia.getByText(`Boa notícia: ${nome} foi aprovado(a)!`)).toBeVisible();
  await familia.getByRole('button', { name: /Entendi/ }).click();
  await expect(visivel(familia, 'Boa notícia')).toHaveCount(0);
});

test('o responsável descarta um cadastro começado', async ({ entrarComo }) => {
  const page = await entrarComo('cancela');
  await iniciar(page, 'Gina Rascunho');
  await page.goto('/alunos/cadastrar/');
  await page.locator('#em-andamento summary').click();
  await page.locator('#em-andamento [data-excluir]').click();
  await page.locator('#confirmar-exclusao [type=submit]').click();
  await expect(visivel(page, 'Cadastro descartado.')).toBeVisible();
  await expect(page.locator('#em-andamento')).toHaveCount(0);
});

test('o responsável cancela o cadastro que espera aprovação e a escola deixa de ver', async ({ entrarComo }) => {
  const page = await entrarComo('cancela');
  await page.goto('/alunos/');
  await page.locator('[data-aluno]', { hasText: 'Diego Pendente' }).locator('[data-excluir]').click();
  await expect(page.locator('#confirmar-exclusao')).toContainText('Diego Pendente');
  await page.locator('#confirmar-exclusao [type=submit]').click();
  await expect(page.locator('[data-aluno]')).toHaveCount(0);
  const escola = await entrarComo('escola');
  await escola.goto('/usuarios/painel/aprovacoes/');
  await expect(escola.locator('.pending-card', { hasText: 'Diego Pendente' })).toHaveCount(0);
});

test('revogar a autorização pede a senha e encerra o uso do rosto', async ({ entrarComo }) => {
  const page = await entrarComo('revoga');
  await page.goto(`/alunos/termos/${dados().termos.revogado}/`);
  await page.locator('[data-abrir=revogar]').click();
  const form = page.locator('#revogar form');
  await form.locator('[name=senha]').fill('Errada123!');
  await form.locator('[type=submit]').click();
  await expect(form.locator('[data-erro-envio]')).toBeVisible();
  await form.locator('[name=senha]').fill(dados().senha);
  await form.locator('[type=submit]').click();
  await expect(page.locator('#revogar')).toBeHidden();
  await expect(page.locator('main')).toContainText('Revogado');
});
