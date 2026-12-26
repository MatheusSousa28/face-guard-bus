# Testes e qualidade do FaceGuard Bus

Material de apoio para a seção de testes da defesa: o que foi testado, como, os resultados, os problemas encontrados e o que ficou de fora.

> Resultados de 25/12/2026. Para obter os números do dia, rode a bateria (seção 7) e use `tests/resultados/resumo.md`.

## 1. Objetivo

Responder a quatro perguntas:

1. O sistema continua inteiro depois de cada mudança? (**sanidade**)
2. Os fluxos principais funcionam do começo ao fim? (**funcional**)
3. Alguém consegue ver, alterar ou enviar o que não deveria? (**segurança**)
4. As telas funcionam no celular, no tablet e no computador, também para quem usa leitor de tela? (**layout e acessibilidade**)

A regra foi não quebrar nada. Por isso a sanidade roda primeiro e, se falhar, as outras suítes de ponta a ponta não começam.

## 2. Como foi feito

| Camada | Ferramenta | O que verifica |
| --- | --- | --- |
| Testes do servidor | Django TestCase (Python) | Regras, validações, permissões e telas, sem navegador |
| Ponta a ponta | Playwright em TypeScript | O sistema rodando em um navegador Chromium, como uma pessoa usaria |
| Acessibilidade | axe-core, regras WCAG 2 A e AA | Contraste, nomes dos controles e estrutura das telas |
| Análise do código | ruff, bandit, TypeScript estrito | Erros, código sem uso e padrões inseguros |
| Dependências | pip-audit | Bibliotecas com falhas de segurança conhecidas |

O ambiente é **isolado e reproduzível**: cada execução cria um banco do zero, com pessoas fictícias, e nunca acessa o banco do projeto nem o site publicado. As suítes rodam ao mesmo tempo, cada uma com servidor e banco próprios.

O servidor foi testado em duas versões: a de desenvolvimento (Python 3.13, Django 6.1) e a do site (Python 3.10, Django 5.2.20).

## 3. Resultados

| Parte | Testes | Resultado |
| --- | --- | --- |
| Sanidade | 11 | Todos passaram |
| Funcional | 16 | Todos passaram |
| Segurança | 10 | Todos passaram |
| Layout e acessibilidade (celular, tablet e computador) | 30 | Todos passaram |
| **Ponta a ponta, total** | **67** | **Todos passaram** |
| **Servidor** | **373** | **Todos passaram, nas duas versões** |

| Outras verificações | Resultado |
| --- | --- |
| Cobertura dos testes do servidor | 85% das linhas do código Python; 89% sem contar os comandos de carga e demonstração |
| Análise de erros (ruff) e tipos (TypeScript) | Nenhum erro |
| Análise de segurança do código (bandit) | Nenhum problema médio ou alto. A regra B310 foi desligada (seção 6) |
| Migrações do banco | Em dia |
| Dependências (pip-audit) | Restam avisos em duas bibliotecas (seção 6) |

| O que foi medido | Navegador | Navegador e servidor juntos |
| --- | --- | --- |
| Telas abertas | 36 de 39 (92%) | 38 de 39 (97%) |
| Rotas (endereços) acessadas | 68 de 99 (69%) | 99 de 99 (100%) |

A tela que falta é a de uma conta sem nenhum perfil. Os testes passam pelos três perfis (instituição, responsável e motorista) e por quem não entrou no sistema.

Uma rota acessada não teve necessariamente todas as situações testadas: em parte delas, o teste só confere o acesso e a ausência de erro. Cobertura mede quais linhas foram executadas pelos testes. Ela não prova que não há erros.

## 4. O que cada suíte faz

**Sanidade.** Entra com cada conta de teste e abre as telas dos três perfis e as públicas. Falha se houver erro do servidor ou erro de JavaScript.

**Funcional**
- Entrar, sair, senha errada e troca de senha.
- Cadastro de responsável: validação na tela, envio, aprovação ou recusa pela escola e primeiro acesso.
- Cadastro completo de aluno: termo assinado, foto, rosto pela câmera, transporte no mapa, termo final e aprovação.
- Descartar, cancelar e revogar um cadastro.
- Viagem completa: início só com localização permitida, GPS, embarque pelo rosto, aluno sem reserva, rosto desconhecido, aviso à família, bloqueio do encerramento com aluno a bordo, desembarque, fim e justificativa do motorista.
- Veículos, pesquisas, viagens recolhíveis e aviso de dados não salvos.

**Segurança**

| Ameaça | O que o teste faz |
| --- | --- |
| Acesso sem entrar | Pede todas as telas internas sem sessão |
| Acesso com o perfil errado | Família e motorista tentam abrir a gestão da escola |
| Dados de outra família (IDOR) | Uma família tenta ler, editar, cancelar e revogar o cadastro de outra |
| Envio forjado por outro site (CSRF) | Envia sem o token e espera a recusa |
| Adivinhação de senha | Erra 8 vezes e confere que a conta fica pausada |
| Injeção de SQL e de código | Envia textos de ataque no login e no cadastro |
| Tela contornada | Envia direto ao servidor 10 cadastros inválidos, inclusive arquivo falso e foto grande demais |
| GPS e reconhecimento falsos | Família e escola tentam enviar como se fossem motorista |
| Sessão exposta | Confere cabeçalhos e proteções do cookie |

**Layout e acessibilidade.** Em três tamanhos (390, 820 e 1440 pixels de largura), abre as telas e procura rolagem lateral, imagens quebradas, textos técnicos visíveis e violações de acessibilidade graves ou críticas. O conteúdo desenhado dentro do mapa fica fora da análise de acessibilidade.

## 5. Problemas encontrados e corrigidos

| Tipo | Problema | Correção |
| --- | --- | --- |
| Segurança | O login aceitava tentativas sem limite | 8 erros seguidos pausam a conta por 5 minutos. A resposta é igual para e-mails que não existem |
| Segurança | Se o segredo do servidor faltasse, o site usaria a chave pública do código | Sem o segredo, uma chave aleatória é criada |
| Segurança | Versões com falhas conhecidas de Django, Pillow, sqlparse e setuptools | Atualizadas |
| Segurança | Um arquivo de outro formato chegava a ser interpretado como imagem | Só os leitores de PNG e JPEG são acionados, também na câmera do ônibus |
| Validação | CPF aceitava qualquer sequência de 11 números | Os dígitos verificadores são conferidos na tela e no servidor |
| Validação | O servidor aceitava números e símbolos no nome se a tela fosse contornada | Mesma regra nos dois lados |
| Validação | Fotos no formato MPO, um JPEG gravado por alguns celulares, eram recusadas | Aceitas como JPEG |
| Layout | A tela de migrar reservas rolava para o lado no celular | Colunas ajustadas |
| Acessibilidade | Textos cinza com pouco contraste em várias telas | Cinza mais escuro |
| Acessibilidade | Botão do perfil sem nome no celular, campo de foto sem rótulo e listas mal estruturadas | Rótulos e estrutura corrigidos |
| Texto | A tela de entrada prometia avisos de embarque; a família vê os horários, mas não recebe aviso | Texto corrigido |
| Código | Telas, rotas e arquivos sem uso, e validações repetidas em vários lugares | Removidos ou reunidos em funções únicas |

Os testes também precisaram de ajustes. O teste da viagem, por exemplo, falhou porque o sistema exige um motivo para encerrar longe da escola. O sistema estava certo, e o teste passou a conferir essa regra.

## 6. Limitações

- **Precisão do reconhecimento facial.** Os testes de ponta a ponta usam um dublê: cada cor vale por uma pessoa. Eles verificam o que o sistema faz com o resultado, não a taxa de acerto da biblioteca. Medir isso exigiria um conjunto de rostos com consentimento.
- **Pillow e setuptools.** A correção que falta no Pillow exige Python 3.11, e o site usa o 3.10. A do setuptools é incompatível com os modelos de reconhecimento facial. O risco foi reduzido ao aceitar só PNG e JPEG.
- **Sem política de segurança de conteúdo (CSP).** As telas usam estilos carregados de fora e scripts na própria página. Adotar a CSP exige reorganizar isso.
- **Regra B310 do bandit desligada.** Ela aponta toda abertura de endereço de internet, mesmo quando o endereço é fixo no código.
- **Pausa do login.** Fica na memória do servidor e zera quando ele reinicia.
- **Só Chromium.** Firefox e Safari não foram testados.
- **Banco.** Os testes usam SQLite, e o site usa PostgreSQL. Um verificador próprio detecta nos testes uma diferença de bloqueio entre os dois que já causou erro, mas não todas as possíveis.
- **Carga.** Não houve teste com muitas pessoas ao mesmo tempo nem teste de invasão por terceiros.

## 7. Como repetir

O passo a passo está em `tests/README.md`. Depois de preparar o ambiente, um comando roda tudo:

```bash
cd tests
npm run tudo
```

Em um computador com 8 núcleos, a bateria levou menos de 4 minutos.

## 8. Texto curto para a defesa

> A qualidade do sistema foi verificada por uma bateria automatizada e reproduzível, com 373 testes do servidor e 67 testes de ponta a ponta executados em um navegador real. Ela confere se todas as telas funcionam, percorre os fluxos do cadastro ao fim da viagem, simula tentativas de acesso indevido e avalia layout e acessibilidade em três tamanhos de tela. A bateria revelou falhas reais, como a falta de limite de tentativas no login e a aceitação de CPF inválido, que foram corrigidas. Na última execução, todos os testes passaram. A precisão do reconhecimento facial não foi medida e fica como trabalho futuro.
