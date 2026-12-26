"""Notificações da instituição, dos responsáveis e dos motoristas.

Cada notificação nasce do estado do sistema: cadastros enviados, viagens interrompidas e
ocorrências de transporte. A sincronização acontece ao abrir as páginas de quem as recebe,
de modo que qualquer caminho que mude esse estado (telas, simulação, comandos) aparece aqui.

Níveis:
- crítico: viagem interrompida que ainda aguarda revisão; vira uma faixa fixa no topo das telas;
- importante: cadastros para analisar, ocorrências e viagens encerradas pelo sistema;
- informativo: o que só precisa ser sabido, como um cadastro aprovado.

O motorista recebe as ocorrências das próprias viagens, que aguardam a justificativa dele,
e o andamento das viagens dele interrompidas por falta de GPS.

"Lida" e "resolvida" são diferentes: ler uma viagem pendente não tira a pendência.
"""

import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlencode

from django.db import IntegrityError, transaction
from django.db.models import F, OuterRef, Q, Subquery
from django.urls import reverse
from django.utils import timezone

from alunos.models import Aluno, TermoConsentimento
from monitoramento.models import Evento, OcorrenciaTransporte
from transporte.models import Rota

from .models import Notificacao, Responsavel

RETENCAO = timedelta(days=30)
PERIODOS = (7, 15, 30)
CAMPOS = (
    'categoria', 'nivel', 'titulo', 'mensagem', 'url', 'texto_busca', 'requer_acao', 'criada_em', 'resolvida_em',
)


def normalizar(texto):
    """Minúsculas e sem acentos, para comparar pesquisas."""
    decomposto = unicodedata.normalize('NFKD', texto or '')
    return ''.join(c for c in decomposto if not unicodedata.combining(c)).lower().strip()


def e_da_instituicao(usuario):
    return usuario.is_superuser or hasattr(usuario, 'instituicao')


def e_motorista(usuario):
    return hasattr(usuario, 'motorista') and not e_da_instituicao(usuario)


def recebe_notificacoes(usuario):
    return usuario.is_authenticated and (
        e_da_instituicao(usuario) or hasattr(usuario, 'responsavel')
        or (e_motorista(usuario) and usuario.is_aprovado)
    )


def rotulo_aguardando(usuario):
    if e_da_instituicao(usuario):
        return 'Aguardando ação'
    if e_motorista(usuario):
        return 'Aguardando você'
    # Para a família, quem age é a escola: a pendência é uma verificação em andamento.
    return 'Em verificação'


def categorias(usuario):
    """Tipos de notificação que cada perfil recebe, para o filtro da tela."""
    if e_da_instituicao(usuario):
        return list(Notificacao.CATEGORIAS)
    if e_motorista(usuario):
        return [item for item in Notificacao.CATEGORIAS if item[0] != 'cadastros']
    return list(Notificacao.CATEGORIAS)


def visiveis(usuario):
    if e_da_instituicao(usuario):
        return Notificacao.objects.filter(publico=Notificacao.PUBLICO_INSTITUICAO)
    if hasattr(usuario, 'responsavel'):
        return Notificacao.objects.filter(publico=Notificacao.PUBLICO_RESPONSAVEL, destinatario=usuario)
    if e_motorista(usuario):
        return Notificacao.objects.filter(publico=Notificacao.PUBLICO_MOTORISTA, destinatario=usuario)
    return Notificacao.objects.none()


def _nome(usuario):
    return (usuario.get_full_name() or usuario.email) if usuario else ''


def _lista_de_nomes(nomes):
    nomes = sorted(set(nomes))
    return nomes[0] if len(nomes) == 1 else f"{', '.join(nomes[:-1])} e {nomes[-1]}"


def termos_para_conferir():
    """Termos renovados de alunos já aprovados; os de cadastro novo são conferidos em Aprovações."""
    return TermoConsentimento.objects.filter(
        situacao=TermoConsentimento.ENVIADO, aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
    )


def _termos_da_instituicao(limite, agora):
    for termo in termos_para_conferir():
        yield {
            'chave': f'termo:{termo.pk}', 'categoria': 'cadastros', 'nivel': 'importante',
            'titulo': f'Termo para conferir: {termo.aluno_nome}',
            'mensagem': f'{termo.responsavel_nome} enviou o novo termo assinado.',
            'url': reverse('termo_detalhe', args=(termo.pk,)), 'requer_acao': True,
            'criada_em': termo.enviado_em or agora, 'resolvida_em': None, 'lida': False,
        }
    # O pedido registrado pela própria instituição não precisa de aviso para ela.
    for termo in TermoConsentimento.objects.filter(
        situacao=TermoConsentimento.REVOGADO, revogado_em__gte=limite, canal_revogacao='',
    ):
        yield {
            'chave': f'revogacao:{termo.pk}', 'categoria': 'cadastros', 'nivel': 'importante',
            'titulo': f'Autorização revogada: {termo.aluno_nome}',
            'mensagem': f'{termo.responsavel_nome} retirou o consentimento. O rosto e as fotos foram apagados.',
            'url': reverse('termo_detalhe', args=(termo.pk,)), 'requer_acao': False,
            'criada_em': termo.revogado_em, 'resolvida_em': None, 'lida': False,
        }


def _termos_do_responsavel(responsavel, agora):
    """Termo devolvido ou vencido: a família precisa assinar outro."""
    from alunos.termos import motivo_renovacao
    usuario_id = responsavel.usuario_id
    for termo in TermoConsentimento.objects.filter(responsavel=responsavel, situacao=TermoConsentimento.DEVOLVIDO):
        yield {
            'chave': f'termo-devolvido:{termo.pk}:{termo.devolvido_em.timestamp():.0f}'[:80], 'destinatario_id': usuario_id,
            'categoria': 'cadastros', 'nivel': 'importante',
            'titulo': f'Corrija o termo de {termo.aluno_nome}', 'mensagem': termo.motivo_devolucao,
            'url': reverse('termo_detalhe', args=(termo.pk,)), 'requer_acao': True,
            'criada_em': termo.devolvido_em, 'resolvida_em': None, 'lida': False,
        }
    assinados = TermoConsentimento.objects.filter(
        situacao=TermoConsentimento.ASSINADO, aluno__responsavel=responsavel,
        aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
    ).select_related('aluno')
    for termo in assinados:
        motivo = motivo_renovacao(termo.aluno, termo)
        if motivo and not termo.aluno.termos.filter(situacao__in=TermoConsentimento.ABERTAS).exists():
            yield {
                'chave': f'termo-renovar:{termo.pk}', 'destinatario_id': usuario_id,
                'categoria': 'cadastros', 'nivel': 'importante',
                'titulo': f'Assine o novo termo de {termo.aluno_nome}', 'mensagem': motivo,
                'url': reverse('privacidade_familia'), 'requer_acao': True,
                'criada_em': termo.conferido_em or termo.criado_em,
                'resolvida_em': None, 'lida': False,
            }


def _desejadas_da_instituicao(agora):
    limite = agora - RETENCAO
    yield from _termos_da_instituicao(limite, agora)
    alunos = Aluno.objects.filter(
        deleted_at__isnull=True, instituicao_notificacao_enviada_em__isnull=False,
    ).filter(
        Q(is_aprovado=False) | Q(instituicao_notificacao_enviada_em__gte=limite),
    ).select_related('responsavel__usuario')
    for aluno in alunos:
        responsavel = _nome(aluno.responsavel.usuario) if aluno.responsavel_id else ''
        yield {
            'chave': f'cadastro:{aluno.pk}', 'categoria': 'cadastros', 'nivel': 'importante',
            'titulo': f'Cadastro de aluno: {aluno.nome}',
            'mensagem': 'Cadastro aprovado.' if aluno.is_aprovado else (
                f'Enviado por {responsavel}. Aguardando análise.' if responsavel else 'Aguardando análise.'
            ),
            # Pendente abre na análise; aprovado já não está lá, então abre o aluno na lista de usuários.
            'url': (
                f"{reverse('painel_usuarios')}?{urlencode({'categoria': 'aluno', 'q': aluno.nome})}"
                if aluno.is_aprovado else f"{reverse('painel_aprovacoes')}?categoria=aluno&foco={aluno.pk}"
            ),
            'requer_acao': True, 'criada_em': aluno.instituicao_notificacao_enviada_em,
            'resolvida_em': (aluno.responsavel_aprovacao_enviada_em or agora) if aluno.is_aprovado else None,
            'lida': aluno.instituicao_notificacao_vista or aluno.is_aprovado,
        }

    rotas = Rota.objects.filter(interrompida=True).filter(
        Q(ativa=True) | Q(interrompida_em__gte=limite)
        | Q(ativa=False, resolvida_em__isnull=True, instituicao_ciente_encerramento=False),
    ).select_related('veiculo', 'resolvida_por')
    revisoes = reverse('revisoes_viagens')
    for rota in rotas:
        titulo = f'Viagem #{rota.pk}' + (f' · {rota.veiculo.placa}' if rota.veiculo_id else '')
        if rota.ativa:
            nivel, mensagem, resolvida, aba = (
                'critico', 'Interrompida por falta de GPS. Verifique os alunos e registre a revisão.', None, 'pendentes',
            )
        elif rota.resolvida_em:
            revisor = _nome(rota.resolvida_por)
            nivel, mensagem, resolvida, aba = (
                'critico', f'Revisada por {revisor}.' if revisor else 'Revisada pela instituição.',
                rota.resolvida_em, 'historico',
            )
        elif rota.instituicao_ciente_encerramento:
            nivel, mensagem, resolvida, aba = (
                'importante', 'Encerrada pelo sistema, sem alunos a bordo. Ciência registrada.',
                rota.ciente_em or rota.fim or agora, 'historico',
            )
        else:
            nivel, mensagem, resolvida, aba = (
                'importante', 'Encerrada pelo sistema, sem alunos a bordo. Registre a ciência.', None, 'pendentes',
            )
        yield {
            'chave': f'viagem:{rota.pk}', 'categoria': 'viagens', 'nivel': nivel, 'titulo': titulo,
            'mensagem': mensagem, 'url': f'{revisoes}?aba={aba}&rota={rota.pk}', 'requer_acao': True,
            'criada_em': rota.interrompida_em or rota.inicio or agora, 'resolvida_em': resolvida,
            'lida': rota.instituicao_notificacao_vista,
        }

    ocorrencias = OcorrenciaTransporte.objects.filter(
        alerta_instituicao=True, criada_em__gte=limite,
    ).select_related('viagem__programacao__veiculo', 'viagem__veiculo', 'aluno')
    gestao = reverse('painel_gestao_transporte')
    for ocorrencia in ocorrencias:
        veiculo = ocorrencia.viagem.veiculo_efetivo if ocorrencia.viagem_id else None
        yield {
            'chave': f'ocorrencia:{ocorrencia.pk}', 'categoria': 'ocorrencias', 'nivel': 'importante',
            'titulo': ocorrencia.get_tipo_display() + (f' · {ocorrencia.aluno.nome}' if ocorrencia.aluno_id else ''),
            'mensagem': ocorrencia.justificativa or (f'Veículo {veiculo.placa}.' if veiculo else ''),
            # Abrir marca a ocorrência como vista; por isso a lista abre em "Últimos 30 dias", já filtrada.
            'url': f"{gestao}?{urlencode({'aba': 'ocorrencias', 'filtro': 'todas', 'q': ocorrencia.aluno.nome if ocorrencia.aluno_id else (veiculo.placa if veiculo else '')})}",
            'requer_acao': False,
            'criada_em': ocorrencia.criada_em, 'resolvida_em': None, 'lida': ocorrencia.instituicao_vista,
        }


def _alunos_a_bordo(responsavel, limite):
    """Viagens interrompidas em que algum aluno do responsável estava a bordo, com os nomes."""
    ultimo_na_rota = Evento.objects.filter(
        rota_id=OuterRef('rota_id'), aluno_id=OuterRef('aluno_id'),
    ).order_by('-data_hora', '-pk').values('pk')[:1]
    eventos = Evento.objects.filter(
        aluno__responsavel=responsavel, tipo='embarque', rota__interrompida=True,
    ).filter(
        Q(rota__ativa=True) | Q(rota__interrompida_em__gte=limite) | Q(rota__resolvida_em__gte=limite),
    ).annotate(ultimo=Subquery(ultimo_na_rota)).filter(pk=F('ultimo')).values_list('rota_id', 'aluno__nome')
    por_rota = defaultdict(list)
    for rota_id, nome in eventos:
        por_rota[rota_id].append(nome)
    return por_rota


def _desejadas_do_responsavel(responsavel, agora):
    limite = agora - RETENCAO
    usuario_id = responsavel.usuario_id
    aprovados = Aluno.objects.filter(
        responsavel=responsavel, is_aprovado=True, deleted_at__isnull=True,
        responsavel_aprovacao_enviada_em__gte=limite,
    )
    for aluno in aprovados:
        yield {
            'chave': f'aprovacao:{aluno.pk}', 'destinatario_id': usuario_id,
            'categoria': 'cadastros', 'nivel': 'informativo', 'titulo': f'{aluno.nome} foi aprovado(a)',
            'mensagem': 'A escola concluiu a análise do cadastro.', 'url': reverse('home'),
            'requer_acao': False, 'criada_em': aluno.responsavel_aprovacao_enviada_em,
            'resolvida_em': None, 'lida': aluno.responsavel_aprovacao_notificada,
        }

    yield from _termos_do_responsavel(responsavel, agora)

    por_rota = _alunos_a_bordo(responsavel, limite)
    mapa = reverse('mapa_unificado')
    for rota in Rota.objects.filter(pk__in=por_rota):
        nomes = _lista_de_nomes(por_rota[rota.pk])
        if rota.ativa or (rota.interrompida_em and rota.interrompida_em >= limite):
            yield {
                'chave': f'viagem:{rota.pk}:responsavel:{usuario_id}', 'destinatario_id': usuario_id,
                'categoria': 'viagens', 'nivel': 'critico',
                'titulo': f'Viagem interrompida com {nomes} a bordo',
                'mensagem': (
                    'A escola já foi avisada e está verificando a situação.' if rota.ativa
                    else 'A escola verificou a situação e encerrou a viagem.'
                ),
                'url': f'{mapa}?contexto={"ativas" if rota.ativa else "historico"}&rota={rota.pk}',
                'requer_acao': True, 'criada_em': rota.interrompida_em or rota.inicio or agora,
                'resolvida_em': None if rota.ativa else (rota.resolvida_em or rota.fim or agora),
                'lida': False,
            }
        if rota.resolvida_em and rota.resolvida_em >= limite:
            yield {
                'chave': f'viagem-verificada:{rota.pk}:responsavel:{usuario_id}', 'destinatario_id': usuario_id,
                'categoria': 'viagens', 'nivel': 'informativo',
                'titulo': f'A viagem em que {nomes} estava foi verificada pela escola',
                'mensagem': rota.observacao_resolucao or 'A escola concluiu a verificação.',
                'url': f'{mapa}?contexto=historico&rota={rota.pk}',
                'requer_acao': False, 'criada_em': rota.resolvida_em, 'resolvida_em': None, 'lida': False,
            }

    yield from _ocorrencias_da_familia(responsavel, agora)
    yield from _desvios_da_familia(responsavel, agora)


# Ocorrências com um aluno, contadas à família na linguagem dela.
TITULOS_FAMILIA = {
    OcorrenciaTransporte.TIPO_EMBARQUE_DIVERGENTE: '{nome} embarcou em um ponto diferente do previsto',
    OcorrenciaTransporte.TIPO_DESEMBARQUE_DIVERGENTE: '{nome} desceu em um ponto diferente do previsto',
    OcorrenciaTransporte.TIPO_SEM_RESERVA: '{nome} embarcou em um ônibus sem reserva',
}


def _rotas_das_viagens(ocorrencias):
    viagens = {item.viagem_id for item in ocorrencias}
    return {
        rota.viagem_id: rota
        for rota in Rota.objects.filter(viagem_id__in=viagens).only('pk', 'viagem_id', 'ativa', 'inicio')
    }


def _quando(momento):
    return timezone.localtime(momento).strftime('%d/%m às %H:%M') if momento else ''


def _ocorrencias_da_familia(responsavel, agora):
    usuario_id = responsavel.usuario_id
    ocorrencias = list(OcorrenciaTransporte.objects.filter(
        aluno__responsavel=responsavel, tipo__in=TITULOS_FAMILIA, criada_em__gte=agora - RETENCAO,
    ).select_related('aluno', 'parada_prevista', 'parada_detectada', 'viagem__programacao__veiculo', 'viagem__veiculo'))
    rotas = _rotas_das_viagens(ocorrencias)
    mapa = reverse('mapa_unificado')
    for ocorrencia in ocorrencias:
        rota = rotas.get(ocorrencia.viagem_id)
        veiculo = ocorrencia.viagem.veiculo_efetivo
        partes = []
        if ocorrencia.tipo in OcorrenciaTransporte.TIPOS_PONTO and ocorrencia.parada_prevista_id and ocorrencia.parada_detectada_id:
            partes.append(f'Previsto: {ocorrencia.parada_prevista.nome}. Registrado: {ocorrencia.parada_detectada.nome}.')
        elif veiculo:
            partes.append(f'Ônibus {veiculo.placa}, {_quando(ocorrencia.criada_em)}.')
        if ocorrencia.justificativa:
            partes.append(f'Motorista: {ocorrencia.justificativa}')
        yield {
            'chave': f'ocorrencia:{ocorrencia.pk}:responsavel:{usuario_id}', 'destinatario_id': usuario_id,
            'categoria': 'ocorrencias', 'nivel': 'importante',
            'titulo': TITULOS_FAMILIA[ocorrencia.tipo].format(nome=ocorrencia.aluno.nome),
            'mensagem': ' '.join(partes),
            'url': (
                f'{mapa}?contexto={"ativas" if rota.ativa else "historico"}&rota={rota.pk}' if rota else reverse('home')
            ),
            'requer_acao': False, 'criada_em': ocorrencia.criada_em, 'resolvida_em': None, 'lida': False,
        }


def _filhos_a_bordo(rota, responsavel, momento):
    """Nomes dos filhos que estavam no ônibus naquele momento (último evento de cada um)."""
    ultimo = {}
    for aluno_id, nome, tipo in Evento.objects.filter(
        rota=rota, aluno__responsavel=responsavel, data_hora__lte=momento,
    ).order_by('data_hora', 'pk').values_list('aluno_id', 'aluno__nome', 'tipo'):
        ultimo[aluno_id] = (nome, tipo)
    return [nome for nome, tipo in ultimo.values() if tipo == 'embarque']


def _desvios_da_familia(responsavel, agora):
    """Desvio de rota com algum filho a bordo: a família precisa saber."""
    usuario_id = responsavel.usuario_id
    ocorrencias = list(OcorrenciaTransporte.objects.filter(
        tipo=OcorrenciaTransporte.TIPO_DESVIO, criada_em__gte=agora - RETENCAO,
        viagem__execucao__eventos__aluno__responsavel=responsavel,
    ).distinct().select_related('viagem__programacao__veiculo', 'viagem__veiculo', 'viagem__execucao'))
    mapa = reverse('mapa_unificado')
    for ocorrencia in ocorrencias:
        rota = ocorrencia.viagem.execucao
        filhos = _filhos_a_bordo(rota, responsavel, ocorrencia.criada_em)
        if not filhos:
            continue
        veiculo = ocorrencia.viagem.veiculo_efetivo
        partes = [f'Ônibus {veiculo.placa}, {_quando(ocorrencia.criada_em)}. O ônibus saiu do trajeto previsto.']
        if ocorrencia.justificativa:
            partes.append(f'Motorista: {ocorrencia.justificativa}')
        yield {
            'chave': f'ocorrencia:{ocorrencia.pk}:responsavel:{usuario_id}', 'destinatario_id': usuario_id,
            'categoria': 'ocorrencias', 'nivel': 'importante',
            'titulo': f'Desvio de rota com {" e ".join(filhos)} a bordo',
            'mensagem': ' '.join(partes),
            'url': f'{mapa}?contexto={"ativas" if rota.ativa else "historico"}&rota={rota.pk}',
            'requer_acao': False, 'criada_em': ocorrencia.criada_em, 'resolvida_em': None, 'lida': False,
        }


def ocorrencias_do_motorista(motorista):
    """Ocorrências das viagens que o motorista conduziu (ou que eram dele na programação)."""
    return OcorrenciaTransporte.objects.filter(
        Q(viagem__motorista=motorista) | Q(viagem__motorista__isnull=True, viagem__programacao__motorista=motorista),
    )


def _avisos_de_saida(motorista, agora):
    """Aviso de que a viagem programada vai começar, a partir de 10 minutos antes da saída.

    O aviso fica no histórico; enquanto a viagem não começa ele segue pendente de ação.
    """
    from transporte.models import Viagem
    from transporte.services import AVISO_ANTES_DA_SAIDA
    local = timezone.localtime(agora)
    viagens = Viagem.objects.filter(
        Viagem.do_motorista(motorista), data=local.date(),
        status__in=[Viagem.STATUS_PROGRAMADA, Viagem.STATUS_EM_ANDAMENTO, Viagem.STATUS_CONCLUIDA],
    ).select_related('programacao__rota', 'programacao__veiculo', 'veiculo')
    for viagem in viagens:
        saida = timezone.make_aware(datetime.combine(viagem.data, viagem.horario_saida))
        aviso = saida - AVISO_ANTES_DA_SAIDA
        if agora < aviso:
            continue
        nao_iniciada = viagem.status == Viagem.STATUS_PROGRAMADA
        # Depois do horário de chegada, deixa de cobrar: a viagem não aconteceu.
        perdida = nao_iniciada and agora >= saida + timedelta(minutes=viagem.programacao.duracao_minutos)
        pendente = nao_iniciada and not perdida
        linha = f'{viagem.programacao.rota.nome}, ônibus {viagem.veiculo_efetivo.placa}.'
        yield {
            'chave': f'saida:{viagem.pk}:motorista:{motorista.usuario_id}',
            'destinatario_id': motorista.usuario_id,
            'categoria': 'viagens', 'nivel': 'importante',
            'titulo': f'A viagem das {viagem.horario_saida:%H:%M} não foi iniciada' if perdida else f'Sua viagem começa às {viagem.horario_saida:%H:%M}',
            'mensagem': f'{linha} O horário passou sem o início da viagem.' if perdida else (
                f'{linha} Fique pronto: o botão Iniciar rota aparece na tela inicial no horário da saída.'
            ),
            'url': reverse('home'), 'requer_acao': pendente,
            'criada_em': aviso, 'resolvida_em': None if nao_iniciada else saida, 'lida': False,
        }


def _desejadas_do_motorista(motorista, agora):
    limite = agora - RETENCAO
    usuario_id = motorista.usuario_id
    ocorrencias = list(ocorrencias_do_motorista(motorista).filter(
        Q(criada_em__gte=limite) | Q(justificativa=''),
    ).select_related('aluno', 'viagem__programacao__rota'))
    tela = reverse('ocorrencias_motorista')
    for ocorrencia in ocorrencias:
        linha = ocorrencia.viagem.programacao.rota.nome if ocorrencia.viagem.programacao_id else ''
        contexto = ' · '.join(filter(None, [_quando(ocorrencia.criada_em), linha]))
        yield {
            'chave': f'ocorrencia:{ocorrencia.pk}:motorista:{usuario_id}', 'destinatario_id': usuario_id,
            'categoria': 'ocorrencias', 'nivel': 'importante',
            'titulo': ocorrencia.get_tipo_display() + (f' · {ocorrencia.aluno.nome}' if ocorrencia.aluno_id else ''),
            'mensagem': (
                f'Justificada: {ocorrencia.justificativa}' if ocorrencia.justificativa
                else f'{contexto}. Conte à instituição o que aconteceu.'
            ),
            'url': f'{tela}?foco={ocorrencia.pk}', 'requer_acao': True,
            'criada_em': ocorrencia.criada_em, 'resolvida_em': ocorrencia.justificada_em, 'lida': False,
        }

    yield from _avisos_de_saida(motorista, agora)

    # Viagens que o sistema encerrou ao ver o ônibus vazio e parado no destino.
    for rota in Rota.objects.filter(
        motorista=motorista, encerrada_automaticamente=True, fim__gte=limite,
    ).select_related('veiculo', 'viagem__programacao__rota'):
        linha = rota.viagem.programacao.rota.nome if rota.viagem_id else ''
        yield {
            'chave': f'encerrada:{rota.pk}:motorista:{usuario_id}', 'destinatario_id': usuario_id,
            'categoria': 'viagens', 'nivel': 'informativo',
            'titulo': f'Viagem #{rota.pk} encerrada ao chegar ao destino',
            'mensagem': ' · '.join(filter(None, [linha, rota.veiculo.placa if rota.veiculo_id else '', _quando(rota.fim)]))
                        + '. O ônibus estava vazio e parado no destino.',
            'url': reverse('home'), 'requer_acao': False,
            'criada_em': rota.fim, 'resolvida_em': None, 'lida': False,
        }

    rotas = Rota.objects.filter(motorista=motorista, interrompida=True).filter(
        Q(ativa=True) | Q(interrompida_em__gte=limite),
    ).select_related('veiculo')
    for rota in rotas:
        titulo = f'Viagem #{rota.pk}' + (f' · {rota.veiculo.placa}' if rota.veiculo_id else '')
        if rota.ativa:
            nivel, titulo, mensagem = (
                'critico', f'{titulo} interrompida por falta de GPS',
                'A instituição foi avisada e vai verificar a situação dos alunos. Aguarde o contato.',
            )
        elif rota.resolvida_em:
            nivel, titulo, mensagem = (
                'informativo', f'{titulo} revisada pela instituição',
                rota.observacao_resolucao or 'A instituição concluiu a verificação.',
            )
        else:
            nivel, titulo, mensagem = (
                'informativo', f'{titulo} encerrada pelo sistema',
                'O GPS parou de responder e não havia alunos a bordo; a viagem foi fechada.',
            )
        yield {
            'chave': f'viagem:{rota.pk}:motorista:{usuario_id}', 'destinatario_id': usuario_id,
            'categoria': 'viagens', 'nivel': nivel, 'titulo': titulo, 'mensagem': mensagem,
            'url': reverse('home'), 'requer_acao': False,
            'criada_em': rota.interrompida_em or rota.inicio or agora, 'resolvida_em': None, 'lida': False,
        }


def _aplicar(desejadas, existentes, publico, agora):
    """Cria o que falta e atualiza o que mudou, sem reescrever o que já está igual."""
    novas, alteradas = [], []
    for dados in desejadas:
        dados = dict(dados)
        lida = dados.pop('lida')
        dados['texto_busca'] = normalizar(f"{dados['titulo']} {dados['mensagem']}")[:700]
        atual = existentes.pop(dados['chave'], None)
        if atual is None:
            novas.append(Notificacao(publico=publico, lida_em=agora if lida else None, **dados))
            continue
        mudou = False
        for campo in CAMPOS:
            if getattr(atual, campo) != dados[campo]:
                setattr(atual, campo, dados[campo])
                mudou = True
        if lida and atual.lida_em is None:
            atual.lida_em = agora
            mudou = True
        if mudou:
            alteradas.append(atual)
    # Pendências cujo objeto sumiu (cadastro recusado, viagem apagada) deixam de aguardar ação.
    orfas = [item for item in existentes.values() if item.aguardando_acao]
    aprovados = set(Aluno.objects.filter(
        pk__in=[int(item.chave.split(':')[1]) for item in orfas if item.chave.startswith('cadastro:')],
        is_aprovado=True, deleted_at__isnull=True,
    ).values_list('pk', flat=True))
    for orfa in orfas:
        orfa.resolvida_em = agora
        if orfa.chave.startswith('cadastro:'):
            aprovado = int(orfa.chave.split(':')[1]) in aprovados
            nome = orfa.titulo.removeprefix('Cadastro de aluno: ')
            orfa.mensagem = 'Cadastro aprovado.' if aprovado else 'Cadastro recusado ou removido.'
            orfa.url = (
                f"{reverse('painel_usuarios')}?{urlencode({'categoria': 'aluno', 'q': nome})}" if aprovado
                else f"{reverse('painel_aprovacoes')}?categoria=aluno"
            )
        orfa.texto_busca = normalizar(f'{orfa.titulo} {orfa.mensagem}')[:700]
        alteradas.append(orfa)
    if alteradas:
        Notificacao.objects.bulk_update(alteradas, [*CAMPOS, 'lida_em'])
    if novas:
        try:
            with transaction.atomic():
                Notificacao.objects.bulk_create(novas)
        except IntegrityError:
            # Outra requisição criou as mesmas ao mesmo tempo: cria só as que faltam.
            for nova in novas:
                Notificacao.objects.get_or_create(chave=nova.chave, defaults={
                    campo: getattr(nova, campo)
                    for campo in ('publico', 'destinatario_id', 'lida_em', *CAMPOS)
                })


def _apagar_antigas(agora):
    Notificacao.objects.filter(criada_em__lt=agora - RETENCAO).exclude(
        requer_acao=True, resolvida_em__isnull=True,
    ).delete()


def sincronizar(usuario, agora=None):
    """Atualiza as notificações do público de quem está usando o sistema."""
    agora = agora or timezone.now()
    if e_da_instituicao(usuario):
        publico = Notificacao.PUBLICO_INSTITUICAO
        desejadas = list(_desejadas_da_instituicao(agora))
        existentes = Notificacao.objects.filter(publico=publico).filter(
            Q(chave__in=[d['chave'] for d in desejadas]) | Q(requer_acao=True, resolvida_em__isnull=True),
        )
    elif hasattr(usuario, 'responsavel'):
        publico = Notificacao.PUBLICO_RESPONSAVEL
        desejadas = list(_desejadas_do_responsavel(usuario.responsavel, agora))
        existentes = Notificacao.objects.filter(publico=publico, destinatario=usuario).filter(
            Q(chave__in=[d['chave'] for d in desejadas]) | Q(requer_acao=True, resolvida_em__isnull=True),
        )
    elif e_motorista(usuario) and usuario.is_aprovado:
        publico = Notificacao.PUBLICO_MOTORISTA
        desejadas = list(_desejadas_do_motorista(usuario.motorista, agora))
        existentes = Notificacao.objects.filter(publico=publico, destinatario=usuario).filter(
            Q(chave__in=[d['chave'] for d in desejadas]) | Q(requer_acao=True, resolvida_em__isnull=True),
        )
    else:
        return
    _aplicar(desejadas, {item.chave: item for item in existentes}, publico, agora)
    _apagar_antigas(agora)


def marcar_lidas(notificacoes, agora=None):
    """Marca como lidas e repassa a leitura aos avisos de origem, que outras telas usam."""
    agora = agora or timezone.now()
    notificacoes = [item for item in notificacoes if item.lida_em is None]
    if not notificacoes:
        return 0
    Notificacao.objects.filter(pk__in=[item.pk for item in notificacoes]).update(lida_em=agora)
    por_tipo = defaultdict(list)
    for item in notificacoes:
        partes = item.chave.split(':')
        if len(partes) > 1 and partes[1].isdigit():
            por_tipo[partes[0] if item.publico == Notificacao.PUBLICO_INSTITUICAO else f'{partes[0]}-familia'].append(int(partes[1]))
    if por_tipo['cadastro']:
        Aluno.objects.filter(pk__in=por_tipo['cadastro']).update(instituicao_notificacao_vista=True)
    if por_tipo['viagem']:
        Rota.objects.filter(pk__in=por_tipo['viagem']).update(instituicao_notificacao_vista=True)
    if por_tipo['ocorrencia']:
        OcorrenciaTransporte.objects.filter(pk__in=por_tipo['ocorrencia']).update(instituicao_vista=True)
    if por_tipo['aprovacao-familia']:
        Aluno.objects.filter(pk__in=por_tipo['aprovacao-familia']).update(responsavel_aprovacao_notificada=True)
    return len(notificacoes)


def cadastros_pendentes():
    return (
        Aluno.objects.filter(is_aprovado=False, deleted_at__isnull=True).count()
        + Responsavel.objects.filter(usuario__is_aprovado=False, deleted_at__isnull=True).count()
    )


def avisar_responsaveis(avisos, chave, agora=None):
    """Grava avisos avulsos para as famílias, como a troca de linha de um aluno.

    ``avisos`` é uma lista de (aluno, título, mensagem). Eles não nascem do estado do
    sistema, então a sincronização não os recria nem os apaga; somem com a retenção.
    """
    agora = agora or timezone.now()
    novas = []
    for aluno, titulo, mensagem in avisos:
        if not aluno.responsavel_id:
            continue
        novas.append(Notificacao(
            chave=f'{chave}:{aluno.pk}:{agora.timestamp():.6f}'[:80],
            publico=Notificacao.PUBLICO_RESPONSAVEL, destinatario_id=aluno.responsavel.usuario_id,
            categoria='viagens', nivel='importante', titulo=titulo[:160], mensagem=mensagem[:500],
            url=reverse('home'), texto_busca=normalizar(f'{titulo} {mensagem}')[:700],
            requer_acao=False, criada_em=agora,
        ))
    Notificacao.objects.bulk_create(novas)
    return len(novas)


def avisar_motoristas(avisos, chave, agora=None):
    """Grava avisos avulsos para motoristas, como a viagem antecipada pela instituição.

    ``avisos`` é uma lista de (motorista, título, mensagem). Como os das famílias, não são recriados
    nem apagados pela sincronização; somem com a retenção.
    """
    agora = agora or timezone.now()
    novas = [
        Notificacao(
            chave=f'{chave}:{motorista.pk}:{agora.timestamp():.6f}'[:80],
            publico=Notificacao.PUBLICO_MOTORISTA, destinatario_id=motorista.usuario_id,
            categoria='viagens', nivel='importante', titulo=titulo[:160], mensagem=mensagem[:500],
            url=reverse('home'), texto_busca=normalizar(f'{titulo} {mensagem}')[:700],
            requer_acao=False, criada_em=agora,
        )
        for motorista, titulo, mensagem in avisos if motorista is not None
    ]
    Notificacao.objects.bulk_create(novas)
    return len(novas)
