import { readFileSync } from 'node:fs';
import { join } from 'node:path';

export const PASTA = join(import.meta.dirname, '..', process.env.DADOS_TESTES ?? '.dados');

type Ids = Record<string, number>;
export interface Dados {
  senha: string; cpfLivre: string; cpfNovo: string; cpfUsado: string;
  alunos: Ids; termos: Ids; programacoes: Ids; rotas: Ids; veiculos: Ids; responsaveis: Ids; motoristas: Ids;
}

let lidos: Dados | undefined;
/** O que o servidor de testes criou (ambiente/preparar.py). */
export const dados = (): Dados => (lidos ??= JSON.parse(readFileSync(join(PASTA, 'dados.json'), 'utf8')) as Dados);
export const arquivo = (nome: string): string => join(PASTA, nome);

export const CONTAS = {
  escola: 'escola@teste.local',
  familia: 'familia@teste.local',
  outraFamilia: 'outra.familia@teste.local',
  cadastro: 'cadastro@teste.local',
  cancela: 'cancela@teste.local',
  revoga: 'revoga@teste.local',
  perfil: 'perfil@teste.local',
  bloqueio: 'bloqueio@teste.local',
  motorista: 'motorista@teste.local',
  motoristaParado: 'parada@teste.local',
} as const;
export type Conta = keyof typeof CONTAS;
export const sessao = (conta: Conta): string => arquivo(`sessao-${conta}.json`);
