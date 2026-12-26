/**
 * Roda a bateria inteira e escreve resultados/resumo.md.
 *   node executar.ts tudo       tudo: Django, análise do código, dependências e ponta a ponta
 *   node executar.ts servidor   só a parte do servidor
 * A sanidade vem primeiro. Se ela falhar, os outros grupos de ponta a ponta nem começam.
 * Cada grupo tem servidor, banco e arquivos próprios, por isso rodam ao mesmo tempo sem se misturar.
 */
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';

const AQUI = import.meta.dirname, RAIZ = resolve(AQUI, '..'), SAIDA = join(AQUI, 'resultados');
const PYTHON = resolve(AQUI, process.env.PYTHON ?? '../.venv/bin/python');
// ruff, bandit e pip-audit ficam em um ambiente à parte (requisitos.txt), fora do que vai ao ar.
const FERRAMENTAS = resolve(AQUI, process.env.FERRAMENTAS ?? '.ferramentas/bin');

interface Linha { parte: string; ok: boolean | null; detalhe: string; segundos: number; }
interface Suite { suites?: Suite[]; specs?: { tests: { projectName: string; status: string }[] }[]; }
// Os acessos preparatórios (projeto "entrar") não contam como testes no resumo.
const situacoes = (s: Suite, projetos: string[]): string[] => [
  ...(s.specs ?? []).flatMap(e => e.tests).filter(t => projetos.includes(t.projectName)).map(t => t.status),
  ...(s.suites ?? []).flatMap(filha => situacoes(filha, projetos)),
];

function rodar(comando: string, args: string[], cwd: string, env: Record<string, string> = {}): Promise<{ codigo: number; texto: string; segundos: number }> {
  const inicio = Date.now();
  return new Promise(resolver => {
    let texto = '';
    const processo = spawn(comando, args, { cwd, env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'pipe'] });
    for (const canal of [processo.stdout, processo.stderr]) canal.on('data', pedaco => { texto += pedaco; });
    const fim = (codigo: number) => resolver({ codigo, texto, segundos: Math.round((Date.now() - inicio) / 1000) });
    processo.on('error', erro => { texto += erro.message; fim(1); });
    processo.on('close', codigo => fim(codigo ?? 1));
  });
}

async function parte(nome: string, arquivo: string, comando: string, args: string[], cwd: string, resumir: (texto: string) => string, env?: Record<string, string>): Promise<Linha> {
  if (comando.startsWith(FERRAMENTAS) && !existsSync(comando)) return { parte: nome, ok: null, detalhe: 'não executado: ferramenta não instalada (veja o README)', segundos: 0 };
  const { codigo, texto, segundos } = await rodar(comando, args, cwd, env);
  writeFileSync(join(SAIDA, `${arquivo}.txt`), texto);
  const linha = { parte: nome, ok: codigo === 0, detalhe: resumir(texto).trim(), segundos };
  console.log(`terminou  ${nome}: ${linha.detalhe} (${segundos} s)`);
  return linha;
}

const achar = (padrao: RegExp, senao: string) => (texto: string) => texto.match(padrao)?.slice(1).join(' ') ?? senao;

const django = () => parte('Testes do servidor (Django)', 'django', PYTHON, ['-W', 'ignore', 'manage.py', 'test', '--parallel', '6'], RAIZ,
  texto => `${achar(/Ran (\d+) tests?/, '0')(texto)} testes${/FAILED|Error/.test(texto.split('Ran ').at(-1) ?? '') ? ', com falhas' : ', nenhuma falha'}`);

// Sem correção para o Python 3.10 do servidor, ou presas por outra biblioteca. O motivo está em docs/testes.md.
const LIMITACOES = ['pillow', 'setuptools'];
async function dependencias(ferramenta: string): Promise<Linha> {
  // As versões fixadas. As demais são instaladas sempre na mais nova.
  const lista = join(SAIDA, 'fixadas.txt');
  writeFileSync(lista, readFileSync(join(RAIZ, 'requirements.txt'), 'utf8').split('\n').filter(l => l.includes('==')).join('\n'));
  let novas: string[] = ['?'];
  const linha = await parte('Dependências (pip-audit)', 'dependencias', ferramenta, ['-r', lista, '--no-deps', '--disable-pip'], RAIZ, texto => {
    if (/No known vulnerabilities/.test(texto)) { novas = []; return 'nenhuma falha conhecida'; }
    const pacotes = [...new Set([...texto.matchAll(/^([\w.-]+) +\d\S* +(?:PYSEC|CVE|GHSA)-/gm)].map(m => m[1]!))];
    if (!pacotes.length) return 'não terminou';
    novas = pacotes.filter(p => !LIMITACOES.includes(p));
    return novas.length ? `atualizar ${novas.join(', ')}` : `só as limitações conhecidas (${pacotes.join(', ')})`;
  });
  return { ...linha, ok: linha.ok === null ? null : novas.length === 0 };
}

function analises(): Promise<Linha>[] {
  const f = (nome: string) => join(FERRAMENTAS, nome);
  return [
    parte('Migrações em dia', 'migracoes', PYTHON, ['-W', 'ignore', 'manage.py', 'makemigrations', '--check', '--dry-run'], RAIZ, t => t.trim().split('\n').at(-1) ?? ''),
    parte('Tipos do TypeScript', 'tipos', 'npx', ['tsc', '--noEmit'], AQUI, t => t.trim() ? 'há erros de tipo' : 'sem erros'),
    parte('Código Python (ruff)', 'ruff', f('ruff'), ['check', '--no-cache', '--select', 'E9,F', '--exclude', 'seed_cenario,.claude', '.'], RAIZ, t => t.trim().split('\n').at(-1) ?? ''),
    parte('Segurança do código (bandit)', 'bandit', f('bandit'), ['-q', '-r', '-ll', '-ii', '-s', 'B310', '-x', './.venv,./tests,./seed_cenario', '.'], RAIZ, t => /Issue:/.test(t) ? 'há apontamentos' : 'nenhum problema médio ou alto'),
    dependencias(f('pip-audit')),
  ];
}

let proximaPorta = Number(process.env.PORTA ?? 8210);
async function e2e(nome: string, projetos: string[], workers: number, extra: Record<string, string> = {}): Promise<Linha> {
  const chave = projetos.join('-'), porta = String(proximaPorta++);
  const env = { PORTA: porta, DADOS_TESTES: `.dados-${chave}`, RESULTADOS: `resultados/${chave}`, WORKERS: String(workers), ...extra };
  return parte(nome, `e2e-${chave}`, 'npx', ['playwright', 'test', ...projetos.map(p => `--project=${p}`)], AQUI, () => {
    const caminho = join(SAIDA, chave, 'e2e.json');
    if (!existsSync(caminho)) return 'não terminou';
    const lista = situacoes(JSON.parse(readFileSync(caminho, 'utf8')) as Suite, projetos), quantos = (s: string) => lista.filter(x => x === s).length;
    return `${quantos('expected')} de ${lista.length} testes passaram${quantos('skipped') ? `, ${quantos('skipped')} não executados` : ''}`;
  }, env);
}

const modo = process.argv[2] ?? 'tudo';
rmSync(SAIDA, { recursive: true, force: true });
mkdirSync(SAIDA, { recursive: true });
const linhas: Linha[] = [];

if (modo === 'servidor') {
  linhas.push(...await Promise.all([django(), ...analises()]));
} else {
  const sanidade = await e2e('Sanidade: todas as telas abrem', ['sanidade'], 4);
  linhas.push(sanidade);
  if (sanidade.ok) {
    const depois = { SEM_SANIDADE: '1' };
    linhas.push(...await Promise.all([
      e2e('Funcional: os fluxos principais', ['funcional'], 2, depois),
      e2e('Segurança', ['seguranca'], 2, depois),
      e2e('Layout e acessibilidade no celular', ['celular'], 2, depois),
    ]));
    linhas.push(...await Promise.all([
      e2e('Layout e acessibilidade no tablet', ['tablet'], 3, depois),
      e2e('Layout e acessibilidade no computador', ['computador'], 3, depois),
    ]));
  }
  linhas.push(...await Promise.all([django(), ...analises()]));
}

const marca = (ok: boolean | null) => ok === null ? 'Não executado' : ok ? 'Passou' : 'Falhou';
const resumo = [
  '# Resultado da bateria', '', `Executada em ${new Date().toLocaleString('pt-BR')}.`, '',
  '| Parte | Situação | Detalhe | Duração |', '| --- | --- | --- | --- |',
  ...linhas.map(l => `| ${l.parte} | ${marca(l.ok)} | ${l.detalhe.trim()} | ${l.segundos} s |`), '',
].join('\n');
writeFileSync(join(SAIDA, 'resumo.md'), resumo);
console.log(`\n${resumo}`);
process.exitCode = linhas.some(l => l.ok === false) ? 1 : 0;
