# Gestão do transporte escolar

## Gerar viagens regulares

O painel da instituição e o painel do motorista materializam as viagens de forma
idempotente ao serem acessados. Para garantir a geração mesmo sem acesso às telas,
configure um agendador no ambiente de execução para chamar diariamente:

```bash
python manage.py gerar_viagens_programadas --dias 7
```

O comando pode ser executado repetidamente; uma programação não cria duas viagens
regulares na mesma data. A janela aceita de 1 a 90 dias.

## Migração dos vínculos antigos

As migrações preservam os cadastros antigos de veículos, execuções de rota e eventos.
Os vínculos antigos aluno/veículo não são convertidos automaticamente em reservas:
eles não contêm turno, sentido, dia de operação nem pontos de embarque/desembarque.
Depois de cadastrar os trajetos e as programações, a instituição pode usar **Vincular
aluno aprovado** no painel de gestão para completar esses dados sem reapresentar o
cadastro do aluno.

## Cenário fictício para demonstração

Depois de aplicar as migrações, crie a massa fictícia com:

```bash
python manage.py povoar_cenario_transporte --confirmar-dados-ficticios
```

O comando solicita as geometrias de carro ao OSRM/OpenStreetMap e grava os perfis
cartoon pelas `ImageField`s, usando o storage configurado no Django (incluindo
Supabase S3 quando habilitado). Cria contas com e-mails `@example.test`; a senha
comum é `CenarioEscolar2026!`. Não use essas credenciais fora do ambiente de
demonstração. Em uma instância com `SUPABASE_URL`, a opção extra
`--permitir-banco-compartilhado` também é obrigatória.
