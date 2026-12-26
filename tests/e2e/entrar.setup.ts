import { test as preparar } from '@playwright/test';
import { guardarSessao } from '../apoio/base.ts';
import { CONTAS, type Conta } from '../apoio/dados.ts';

for (const conta of Object.keys(CONTAS) as Conta[]) {
  preparar(`entra como ${conta}`, async ({ browser }) => guardarSessao(browser, conta));
}
