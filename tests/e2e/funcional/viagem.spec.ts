import { test, expect, postar, visivel, type Posicao } from '../../apoio/base.ts';
import type { Page } from '@playwright/test';

// Cada cor lisa vale por um rosto (ambiente/rosto_ficticio.py).
const cor = (page: Page, tom: string) => page.evaluate(preenchimento => {
  const tela = Object.assign(document.createElement('canvas'), { width: 64, height: 64 }), lapis = tela.getContext('2d')!;
  lapis.fillStyle = preenchimento;
  lapis.fillRect(0, 0, 64, 64);
  return tela.toDataURL('image/png');
}, tom);
const reconhecer = async (page: Page, tom: string) => (await postar(page, '/transporte/api/reconhecimento/', { json: { imagem: await cor(page, tom) } })).json();
const PARTIDA = { latitude: -15.76, longitude: -47.88 }, ESCOLA = { latitude: -15.7939, longitude: -47.8828 };
const gps = (page: Page, { latitude, longitude }: Posicao) => postar(page, '/transporte/api/gps/', { json: { latitude, longitude } });

test('a viagem inteira: iniciar, embarcar, acompanhar, desembarcar e encerrar', async ({ entrarComo }) => {
  test.setTimeout(90_000);
  const motorista = await entrarComo('motorista', PARTIDA), familia = await entrarComo('familia'), escola = await entrarComo('escola');

  await test.step('sem permitir a localização, a viagem não começa', async () => {
    const semGps = await entrarComo('motorista');
    await semGps.goto('/home/');
    await semGps.locator('#form-iniciar-rota [type=submit]').click();
    await expect(visivel(semGps, 'Permita o acesso à localização para iniciar a rota.')).toBeVisible();
    await expect(semGps.locator('#camera')).toHaveCount(0);
  });

  await test.step('com a localização, inicia pelo botão da viagem programada', async () => {
    await motorista.goto('/home/');
    await motorista.locator('#form-iniciar-rota [type=submit]').click();
    await expect(motorista.locator('#camera')).toBeVisible();
  });

  await test.step('GPS: recusa coordenadas impossíveis e aceita as certas', async () => {
    expect((await gps(motorista, { latitude: 200, longitude: 0 })).status()).toBe(400);
    expect((await gps(motorista, PARTIDA)).status()).toBe(200);
  });

  await test.step('embarque de quem tem reserva', async () => {
    expect(await reconhecer(motorista, '#ff0000')).toMatchObject({ status: 'sucesso', tipo: 'embarque', aluno: 'Ana Ferreira' });
    expect((await reconhecer(motorista, '#ff0000')).status, 'leitura repetida não vira desembarque').toBe('carencia');
  });

  await test.step('rosto sem cadastro, foto sem rosto e aluno sem reserva', async () => {
    expect((await reconhecer(motorista, '#000000')).status).not.toBe('sucesso');
    expect(await reconhecer(motorista, '#0000ff')).toMatchObject({ status: 'sem_reserva', aluno: 'Carla Souza' });
  });

  await test.step('a família vê o embarque e a posição do ônibus; outra família não vê a Ana', async () => {
    await familia.goto('/home/');
    await expect(familia.locator('[data-viagem]', { hasText: 'Linha do teste' })).toContainText('A bordo');
    const outra = await entrarComo('outraFamilia');
    await outra.goto('/home/');
    await expect(outra.locator('main')).not.toContainText('Ana Ferreira');
    await outra.goto('/usuarios/notificacoes/');
    await expect(outra.locator('#area-notificacoes')).toContainText('Carla Souza embarcou em um ônibus sem reserva');
  });

  await test.step('a escola recebe a ocorrência de embarque sem reserva', async () => {
    await escola.goto('/transporte/painel/gestao/?aba=ocorrencias&filtro=todas');
    await expect(escola.locator('main')).toContainText('Carla Souza');
  });

  await test.step('longe da escola pede o motivo, e com aluno a bordo não encerra', async () => {
    await motorista.goto('/home/');
    const form = motorista.locator('form[action*="finalizar"]');
    await expect(form.locator('[type=submit]')).toBeDisabled();
    await form.locator('[name=motivo]').fill('Teste de encerramento antes da hora.');
    await form.locator('[type=submit]').click();
    await expect(visivel(motorista, /Ainda há 2 aluno/)).toBeVisible();
  });

  await test.step('na escola, os dois desembarcam e a viagem é encerrada', async () => {
    await motorista.context().setGeolocation(ESCOLA);
    expect((await gps(motorista, ESCOLA)).ok()).toBe(true);
    // Entre dois registros do mesmo aluno o sistema exige 10 segundos.
    for (const tom of ['#ff0000', '#0000ff']) {
      await expect.poll(async () => (await reconhecer(motorista, tom)).tipo, { timeout: 15_000, intervals: [1000] }).toBe('desembarque');
    }
    await motorista.goto('/home/');
    await motorista.locator('form[action*="finalizar"] [type=submit]').click();
    await expect(motorista.locator('#camera')).toHaveCount(0);
  });

  await test.step('o motorista justifica a ocorrência', async () => {
    await motorista.goto('/transporte/motorista/ocorrencias/');
    const item = motorista.locator('[id^=ocorrencia-]').first();
    await item.locator('textarea').fill('Entrou no ponto errado e avisei a escola.');
    await item.locator('form [type=submit]').click();
    await expect(motorista.locator('#painel-pendentes [id^=ocorrencia-]')).toHaveCount(0);
  });

  expect((await gps(motorista, PARTIDA)).status(), 'sem viagem, o GPS é recusado').toBe(400);
  await familia.goto('/home/');
  await expect(familia.locator('main')).not.toContainText('A bordo da');
});
