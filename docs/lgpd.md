# LGPD no FaceGuard Bus

Material de apoio para o texto da defesa: a lei seguida, o que cada artigo pede, como o sistema atende e o que ainda falta para um uso real.

> Este texto não é parecer jurídico. O sistema é uma demonstração com dados fictícios. Antes de usar com pessoas reais, um advogado precisa revisar o termo e os itens da seção 10. Confira a redação dos artigos no texto oficial antes de citar.

## 1. A lei

**Lei nº 13.709, de 14 de agosto de 2018, Lei Geral de Proteção de Dados Pessoais (LGPD).**
Texto oficial: <https://www.planalto.gov.br/ccivil_03/_ato2015-2018/2018/lei/l13709.htm>
Quem fiscaliza: Autoridade Nacional de Proteção de Dados (ANPD).

Referência (ABNT):

> BRASIL. **Lei nº 13.709, de 14 de agosto de 2018**. Lei Geral de Proteção de Dados Pessoais (LGPD). Brasília, DF: Presidência da República, 2018. Disponível em: https://www.planalto.gov.br/ccivil_03/_ato2015-2018/2018/lei/l13709.htm. Acesso em: [data].

## 2. O problema

O sistema reconhece alunos pelo rosto no embarque e no desembarque. Isso junta duas proteções reforçadas:

- **dado biométrico é dado pessoal sensível** (art. 5º, II);
- os titulares são, em geral, **crianças e adolescentes** (art. 14).

Antes, a autorização era uma caixa de seleção. Ela não mostrava quem autorizou nem o que foi lido, e a lei põe no controlador o ônus de provar o consentimento (art. 8º, §2º).

## 3. A solução

Um **termo de consentimento em PDF**, assinado pelo responsável e pela instituição, ligado ao cadastro do aluno. A regra é a mesma nos dois caminhos de cadastro.

| Etapa | Cadastro pela família | Cadastro pela instituição |
|---|---|---|
| 1 | Informa os dados do aluno e o vínculo | Informa os dados, o responsável e o vínculo |
| 2 | Baixa o termo preenchido, assina e envia | Colhe as duas assinaturas, confere e envia |
| 3 | Foto e captura do rosto | Foto, captura do rosto e transporte |
| 4 | A instituição confere, assina e aprova | Não há: o aluno já fica aprovado |

O rosto **só é capturado depois** do envio do termo assinado. A assinatura pode ser à mão ou digital, pelo gov.br.

**Desistência:** enquanto a instituição não aprova, o responsável pode cancelar o cadastro sozinho. O termo, os documentos, o rosto e as fotos são apagados, porque nada chegou a ser usado. Depois da aprovação, vale a revogação (seção 6).

**Papéis:** a instituição de ensino é a controladora (decide sobre os dados). Supabase e Hugging Face são operadores (guardam e processam por conta dela). O aluno é o titular.

## 4. Artigos e como o sistema atende

| Artigo | O que pede | No sistema |
|---|---|---|
| 5º, II | Biometria é dado sensível | Termo específico, cifra e acesso restrito |
| 5º, XII | Consentimento livre, informado e inequívoco | Documento lido e assinado, não uma caixa marcada |
| 7º, I | Consentimento como base legal | Termo assinado antes da captura |
| 8º, §1º | Cláusula destacada das demais | Quadro próprio "Autorização específica para biometria facial" |
| 8º, §2º | O controlador prova o consentimento | PDF guardado, com data, quem conferiu e código SHA-256 |
| 8º, §4º | Finalidades determinadas | O termo lista as finalidades e exclui venda e publicidade |
| 8º, §5º | Revogação gratuita e facilitada | Botão na tela Privacidade, confirmado por senha |
| 8º, §6º | Informar mudanças | O termo tem versão. Versão nova pede nova assinatura |
| 9º | Informar finalidade, duração, controlador, compartilhamento e direitos | Seções 1 a 6 do termo e aviso público de privacidade |
| 9º, §3º | Avisar em destaque se o tratamento é condição do serviço | Aviso dentro do quadro da autorização |
| 11, I | Consentimento específico e destacado para dado sensível | O mesmo quadro, só para a biometria |
| 14, §1º | Consentimento de um dos pais ou do responsável legal | Vínculo declarado. Tutor e guardião anexam documento |
| 14, §2º | Informação pública sobre os dados coletados | Página `/privacidade/`, aberta sem login |
| 14, §5º | Esforço razoável para verificar quem consentiu | Conferência com documento oficial com foto, registrada |
| 14, §6º | Linguagem simples | Termo de uma página, com frases curtas |
| 15 e 16 | Eliminar ao fim do tratamento, com exceções | Prazos da seção 7 |
| 18 e 19 | Acesso, correção, cópia, eliminação e revogação | Tela Privacidade e relatório do aluno em PDF |
| 33 | Transferência internacional | Informada no termo. A base legal ainda depende de análise (seção 10) |
| 37 | Registro das operações | Auditoria de acessos, incluindo quem abriu cada documento |
| 41 | Encarregado | Nome e e-mail no módulo Instituição, no termo e no aviso |
| 46 | Medidas de segurança | Seção 8 |

**Aluno com 18 anos ou mais:** o art. 14 não se aplica. Ele assina o próprio termo e autoriza o responsável a acompanhar as viagens. Quem completa 18 anos recebe um pedido de novo termo.

## 5. Os outros perfis: responsável, motorista e instituição

**Por que não assinam termo.** O termo existe porque o aluno reúne biometria (dado sensível) e idade de criança ou adolescente. Os outros perfis só têm dados comuns: nome, CPF, e-mail, foto e registros de acesso. Para dados comuns, o consentimento é só uma das bases legais do art. 7º, e não a mais adequada aqui.

| Perfil | Dados | Base legal | Justificativa |
|---|---|---|---|
| Responsável | Nome, CPF, e-mail, foto | Execução de contrato (art. 7º, V) | São necessários para o serviço que ele pediu e para confirmar quem assina o termo |
| Motorista | Nome, CPF, e-mail, foto | Execução de contrato (art. 7º, V) | Relação de trabalho |
| Motorista | GPS durante a viagem | Legítimo interesse (art. 7º, IX, e art. 10) | Segurança dos alunos e informação à família |
| Equipe da instituição | Nome, e-mail, foto | Contrato e legítimo interesse (art. 7º, V e IX) | Acesso ao sistema e registro de quem fez cada ação |
| Todos | Data, IP e navegador de cada acesso | Legítimo interesse (art. 7º, IX) | Segurança do sistema |

**Por que não pedir consentimento ao motorista.** Consentimento precisa ser livre (art. 5º, XII). Quem depende do emprego dificilmente pode recusar, então o "aceito" valeria pouco. Ele também poderia ser revogado a qualquer momento, o que inviabilizaria o serviço.

**Se a escola for pública,** a base pode mudar para a execução de políticas públicas (art. 7º, III, e art. 23). Isso depende de análise jurídica.

### O que o sistema faz por eles

| Obrigação | Artigo | No sistema |
|---|---|---|
| Transparência | 9º | O aviso de privacidade explica dados, bases e prazos de cada perfil |
| Ciência registrada | 6º, VI e X | A pessoa confirma "Li o aviso de privacidade". Ficam guardadas a data e a versão |
| Acesso e correção | 18, II e III | Em Meu perfil: baixar os próprios dados em PDF e corrigir o cadastro |
| Oposição e eliminação | 18, §2º e VI | Pedido pelo contato de privacidade, mostrado em Meu perfil |
| Prazo | 15 e 16 | Conta excluída é eliminada depois de 1 ano |
| Minimização | 6º, III | GPS do motorista enviado só com viagem em andamento |

**Ciência não é consentimento.** A caixa registra que a pessoa foi informada. O tratamento se apoia nas bases da tabela acima.

- O responsável confirma ao criar a conta.
- Quem é cadastrado pela instituição confirma no primeiro acesso e não usa o sistema antes disso.
- Se o aviso mudar, a versão sobe e todos confirmam de novo no próximo acesso. Quem já está com a sessão aberta, como um motorista em viagem, não é interrompido.

### Localização

- **Motorista:** a posição é enviada só durante a viagem e fica guardada no histórico dela.
- **Família:** pode compartilhar a localização, se quiser, para receber a previsão de chegada. Ela é usada no cálculo e não é guardada.

### O que acontece com a conta excluída

1. Fica até 1 ano em Excluídos, sem acesso, e pode ser restaurada.
2. Depois disso, a conta e a foto são apagadas. A auditoria mantém as ações, mas sem e-mail, IP e navegador.
3. **Exceção da prova:** quem assinou, enviou ou conferiu um termo continua identificado até o termo ser eliminado (5 anos). Sem isso, o documento perderia o autor. A foto é apagada já no primeiro ano.
4. **Motorista ligado a programações:** o registro não pode ser apagado sem quebrar o histórico das viagens. Ele é anonimizado e passa a se chamar "Motorista removido", sem CPF, e-mail ou foto (art. 12).

## 6. Revogação

- **Pela família:** na tela Privacidade, com a senha. Vale na hora.
- **Pela instituição:** só registra um pedido recebido do responsável, com canal, data e comprovante. Ela não revoga por decisão própria.

O rosto e as fotos são apagados, as reservas são encerradas e o aluno sai do sistema. O que foi feito antes continua válido (art. 8º, §5º). Voltar exige novo cadastro, novo termo e nova captura.

**Se o aluno estiver no ônibus:** o rosto é apagado na hora, mas a viagem continua visível para a família até o desembarque, que o motorista registra à mão. Assim a revogação não deixa uma criança sem acompanhamento no meio do trajeto.

## 7. Prazos de guarda

| Dado | Prazo | Motivo |
|---|---|---|
| Rosto e foto do aluno | Até o fim do cadastro ou a revogação | Acabou a finalidade |
| Histórico de viagens | 1 ano depois disso | Esclarecer ocorrências |
| Termo e comprovante | 5 anos depois disso | Provar o consentimento |
| Cadastro abandonado | 30 dias | Não houve cadastro |
| Cadastro cancelado pelo responsável ou recusado | Apagado na hora | Não houve uso dos dados |
| Conta de responsável, motorista ou equipe | 1 ano depois de excluída, ou até o fim do termo que ela assinou ou conferiu | Corrigir exclusões por engano e provar o consentimento |

**A lei não fixa esses números.** Eles são decisão do projeto. O comando `aplicar_retencao` faz a eliminação: roda quando o sistema inicia e, no uso real, deve ser agendado todo dia.

## 8. Segurança

- A imagem da captura não é guardada: fica só o vetor numérico do rosto.
- O vetor é cifrado no banco (Fernet, AES-128 com autenticação), com chave fora do banco.
- Documentos ficam em armazenamento privado e só abrem para a família e para a instituição.
- Cada abertura de documento é registrada na auditoria.
- Arquivos são validados no navegador e no servidor: tipo real, extensão e até 10 MB.
- O modelo devolvido sem assinatura é recusado, pela comparação do código SHA-256.

## 9. Decisões do projeto

1. **Biometria obrigatória.** Sem ela o sistema perde o propósito. O termo avisa isso em destaque. É o ponto mais discutível: consentimento precisa ser livre, então num uso real a escola deveria oferecer outra forma de transporte a quem recusar.
2. **Sem brasão, logo ou nome de governo.** O termo é entre a escola e a família. O uso indevido de símbolos públicos é crime (Código Penal, art. 296, §1º, III).
3. **Papel ou gov.br.** O sistema não exige assinatura digital, para não excluir famílias.
4. **Alunos fictícios que já existiam.** Receberam termos com "Assinatura fictícia" e a faixa "Documento de demonstração, sem validade jurídica". Se o armazenamento recusar o arquivo, o termo é criado mesmo assim e o PDF é montado na hora de abrir.
5. **Ciência, e não consentimento, para os outros perfis.** O motivo está na seção 5.

## 10. Limites e o que falta para uso real

O sistema não garante sozinho a conformidade. Falta, fora do código:

- relatório de impacto à proteção de dados (art. 38);
- registro formal das operações de tratamento (art. 37);
- nomear o encarregado (art. 41);
- contratos com os fornecedores (art. 39) e base para a transferência internacional (art. 33);
- plano de resposta a incidentes (art. 48);
- avaliação do legítimo interesse no uso do GPS e dos registros de acesso (art. 10);
- revisão jurídica do termo, do aviso e das bases legais.

Limites técnicos conhecidos:

- o sistema não julga se uma assinatura à mão é verdadeira: quem confere é uma pessoa;
- o sistema lê o PDF enviado e só aceita se for o termo daquele cadastro: confere o código, o nome e o nascimento do aluno, o nome e o CPF do responsável. Outro documento é recusado, mesmo assinado pelo gov.br;
- foto e documento escaneado não têm texto para ler. Eles são aceitos e marcados para a instituição conferir a olho;
- a leitura não prova que o texto do termo ficou intacto nem quem assinou. Por isso a conferência da instituição continua obrigatória;
- na demonstração, um botão baixa o termo já com assinaturas fictícias. Ele some com `TERMOS_DEMONSTRACAO=0`;
- a assinatura digital é só detectada no arquivo; a validade é conferida em <https://validar.iti.gov.br>;
- os registros de auditoria de contas ativas não têm prazo de eliminação. Vale fixar um: o Marco Civil da Internet (Lei nº 12.965/2014, art. 15) fala em 6 meses, no mínimo, para certos provedores de aplicações;
- o histórico de viagens do motorista, com o GPS, fica guardado enquanto a conta existir;
- a foto do responsável é obrigatória, e isso pode ser questionado pelo princípio da necessidade (art. 6º, III);
- cópias de segurança dos fornecedores podem guardar dados apagados por algum tempo.

## 11. Onde está no código

| Parte | Arquivo |
|---|---|
| Regras do termo, revogação e prazos | `alunos/termos.py` |
| Texto do termo e relatório | `alunos/termo_pdf.py` |
| Cifra do rosto | `alunos/cifra.py` |
| Validação de arquivos | `alunos/validators.py` |
| Leitura automática do termo enviado | `alunos/leitura_termo.py` |
| Telas do termo e privacidade | `alunos/views_termos.py` |
| Módulo Instituição | `usuarios/views_instituicao.py` |
| Ciência e prazos dos outros perfis | `usuarios/privacidade.py` |
| Tela de ciência e cópia dos próprios dados | `usuarios/views_privacidade.py` |
| Testes | `alunos/test_termos.py` e `usuarios/test_privacidade.py` |

Configuração: `CHAVE_BIOMETRIA` (chave da cifra) e `TERMOS_DEMONSTRACAO` (`0` tira a faixa de demonstração).
