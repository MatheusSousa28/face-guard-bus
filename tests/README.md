# Testes do FaceGuard Bus

Bateria reproduzível. Usa um banco e arquivos próprios, criados do zero a cada execução dentro desta pasta. Nunca lê o `.env` nem o `db.sqlite3` do projeto e não acessa o site publicado.

## Preparar (uma vez)

Com o ambiente Python do projeto em `.venv` e o Node 22 ou mais novo:

```bash
cd tests
npm ci
npm run preparar                       # baixa o navegador
python3 -m venv .ferramentas && .ferramentas/bin/pip install -r requisitos.txt
```

## Rodar

| Comando | O que faz |
| --- | --- |
| `npm run tudo` | A bateria inteira. O resumo fica em `resultados/resumo.md` |
| `npm run sanidade` | Só confere que nada quebrou: todas as telas de todos os perfis abrem |
| `npm run funcional` | Os fluxos principais, do cadastro ao fim da viagem |
| `npm run seguranca` | Acesso indevido, ataques comuns e validações do servidor |
| `npm run layout` | Telas em celular, tablet e computador, com acessibilidade |
| `npm run servidor` | Testes do Django, migrações, tipos, análise do código e dependências |
| `npm run relatorio` | Abre o relatório da última execução feita por suíte |

A sanidade vem sempre antes. Se ela falhar, as outras suítes não começam.

## Cobertura

Com `coverage` instalado no mesmo Python do Django, na raiz do projeto:

```bash
mkdir -p tests/resultados
python -m coverage run --rcfile=tests/cobertura.ini manage.py test --parallel 6
python -m coverage combine --rcfile=tests/cobertura.ini
python -m coverage report --rcfile=tests/cobertura.ini
```

## Pastas

- `ambiente/`: servidor de teste, dados fictícios e o dublê do reconhecimento facial.
- `apoio/`: contas, lista de telas e funções comuns.
- `e2e/`: `sanidade`, `funcional`, `seguranca` e `layout`.
- `resultados/`: criada ao rodar, fora do Git. Cada falha guarda a imagem da tela e a gravação dos passos.

## O dublê do rosto

O navegador de teste não tem um rosto diante da câmera. Em `ambiente/rosto_ficticio.py`, cada cor lisa vale por uma pessoa. O caminho da imagem é o mesmo do sistema real: câmera, envio, validação, comparação, embarque e avisos. Só o cálculo do rosto é trocado, então a precisão da biblioteca de reconhecimento não é medida aqui.
