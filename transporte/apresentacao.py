"""Dados da apresentação: o que as contas usadas na demonstração precisam ter para mostrar o sistema.

A simulação (``transporte.simulacao``) mantém a frota fictícia rodando. Este módulo amarra a ela
as contas da apresentação, informadas por variáveis de ambiente:

- ``SIMULACAO_RESPONSAVEL``: um filho dessa conta viaja no ônibus do motorista da apresentação,
  que está sempre em viagem enquanto alguém usa o sistema; ele recebe avisos de ocorrências
  com o filho e de cadastro aprovado.
- ``SIMULACAO_MOTORISTA``: tem a viagem ao vivo, ocorrências para justificar, justificativas
  já enviadas e uma viagem interrompida revisada pela instituição no histórico.

Só altera contas de demonstração (``@example.test``) e é seguro rodar de novo: completa apenas o
que falta.
"""

import os
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from alunos.models import Aluno
from monitoramento.models import Evento, OcorrenciaTransporte
from usuarios.models import Instituicao, Motorista, Responsavel

from .models import Localizacao, ProgramacaoTransporte, RotaPlanejada, Rota, VinculoTransporte

DOMINIO_DEMO = '@example.test'
# Quantas ocorrências o motorista da apresentação mantém aguardando a justificativa dele.
PENDENTES_MINIMAS = 3
JUSTIFICADAS_MINIMAS = 3
# Depois de o motorista justificar na apresentação, novas pendências só surgem passado esse tempo.
PAUSA_APOS_JUSTIFICAR = timedelta(hours=2)
# Na viagem ao vivo, a ocorrência surge quando o ônibus já percorreu essa parte do trajeto.
OCORRENCIA_AO_VIVO_APOS = 0.3


def email_motorista():
    return os.environ.get('SIMULACAO_MOTORISTA', '').strip().lower()


def email_responsavel():
    return os.environ.get('SIMULACAO_RESPONSAVEL', '').strip().lower()


def motorista_da_apresentacao():
    email = email_motorista()
    if not email.endswith(DOMINIO_DEMO):
        return None
    return Motorista.objects.filter(usuario__email__iexact=email, deleted_at__isnull=True).first()


def responsavel_da_apresentacao():
    email = email_responsavel()
    if not email:
        return None
    return Responsavel.objects.filter(usuario__email__iexact=email).first()


def filhos_da_apresentacao():
    """Alunos que nunca faltam na simulação: a família da apresentação sempre tem o que acompanhar."""
    responsavel = responsavel_da_apresentacao()
    if not responsavel:
        return set()
    return set(Aluno.objects.filter(
        responsavel=responsavel, is_aprovado=True, deleted_at__isnull=True,
    ).values_list('pk', flat=True))


def _programacoes(motorista):
    return [
        programacao for programacao in ProgramacaoTransporte.objects.filter(
            motorista=motorista, ativa=True,
        ).select_related('rota', 'veiculo').order_by('rota__sentido', 'pk')
        if programacao.rota.paradas.count() >= 3 and len(programacao.rota.trajeto) > 1
    ]


def _levar_filho_para_o_onibus(motorista, responsavel):
    """Um filho do responsável passa a ter reserva nas linhas do motorista da apresentação."""
    programacoes = _programacoes(motorista)
    if not programacoes:
        return None
    filhos = list(Aluno.objects.filter(
        responsavel=responsavel, is_aprovado=True, deleted_at__isnull=True,
    ).order_by('pk'))
    if not filhos:
        return None
    ja = VinculoTransporte.objects.filter(
        programacao__in=programacoes, ativo=True, aluno__in=filhos,
    ).values_list('aluno_id', flat=True).first()
    filho = next((item for item in filhos if item.pk == ja), filhos[0])
    for programacao in programacoes:
        paradas = list(programacao.rota.paradas.order_by('ordem'))
        volta = programacao.rota.sentido == RotaPlanejada.SENTIDO_VOLTA
        # Casa no segundo ponto da ida; na volta, desce no penúltimo.
        embarque, desembarque = (paradas[0], paradas[-2]) if volta else (paradas[1], paradas[-1])
        for dia in programacao.dias_semana:
            if VinculoTransporte.objects.filter(
                aluno=filho, programacao=programacao, dia_semana=dia, ativo=True,
            ).exists():
                continue
            # Uma reserva por sentido e dia: a de outra linha dá lugar a esta.
            VinculoTransporte.objects.filter(
                aluno=filho, ativo=True, dia_semana=dia, programacao__rota__sentido=programacao.rota.sentido,
            ).delete()
            VinculoTransporte.objects.create(
                aluno=filho, programacao=programacao, dia_semana=dia,
                ponto_embarque=embarque, ponto_desembarque=desembarque,
            )
    # Só o ônibus da apresentação: assim ele não aparece a bordo de dois ônibus ao mesmo tempo.
    filho.veiculos.set({programacao.veiculo for programacao in programacoes})
    return filho


def _rotas_concluidas(motorista, de, ate):
    return Rota.objects.filter(
        motorista=motorista, ativa=False, interrompida=False, viagem__isnull=False,
        fim__gte=de, fim__lte=ate,
    ).select_related('viagem__programacao__rota').order_by('-fim')


def _ocorrencia_de_ponto(rota, tipo, preferido=None, justificativa='', motorista=None):
    """Um embarque ou desembarque da viagem passa a ter sido registrado no ponto vizinho."""
    eventos = Evento.objects.filter(
        rota=rota, tipo='embarque' if tipo == OcorrenciaTransporte.TIPO_EMBARQUE_DIVERGENTE else 'desembarque',
        aluno__isnull=False, parada_prevista__isnull=False, ocorrencia__isnull=True,
    ).select_related('parada_prevista', 'aluno').order_by('data_hora')
    evento = (eventos.filter(aluno_id=preferido).first() if preferido else None) or eventos.first()
    if not evento:
        return None
    paradas = list(rota.viagem.programacao.rota.paradas.order_by('ordem'))
    indice = next((i for i, parada in enumerate(paradas) if parada.pk == evento.parada_prevista_id), None)
    if indice is None or len(paradas) < 2:
        return None
    outra = paradas[indice + 1] if indice + 1 < len(paradas) else paradas[indice - 1]
    Evento.objects.filter(pk=evento.pk).update(
        parada_detectada=outra, latitude_detectada=outra.latitude, longitude_detectada=outra.longitude,
    )
    from .simulacao import datas_livres
    with datas_livres():
        return OcorrenciaTransporte.objects.create(
            viagem=rota.viagem, evento=evento, aluno=evento.aluno, tipo=tipo,
            parada_prevista=evento.parada_prevista, parada_detectada=outra,
            latitude=outra.latitude, longitude=outra.longitude,
            alerta_instituicao=True, instituicao_vista=bool(justificativa), criada_em=evento.data_hora,
            justificativa=justificativa, justificada_por=motorista if justificativa else None,
            justificada_em=evento.data_hora + timedelta(minutes=9) if justificativa else None,
        )


def _criar_ocorrencias(motorista, rotas, quantidade, filho=None, justificar=False):
    from .simulacao import JUSTIFICATIVAS_POR_TIPO, _embarque_sem_reserva, datas_livres
    tipos = [
        OcorrenciaTransporte.TIPO_DESEMBARQUE_DIVERGENTE,
        OcorrenciaTransporte.TIPO_SEM_RESERVA,
        OcorrenciaTransporte.TIPO_EMBARQUE_DIVERGENTE,
    ]
    criadas = 0
    for indice, rota in enumerate(rotas):
        if criadas >= quantidade:
            break
        if OcorrenciaTransporte.objects.filter(viagem=rota.viagem).exists():
            continue
        tipo = tipos[(indice + int(justificar)) % len(tipos)]
        texto = JUSTIFICATIVAS_POR_TIPO[tipo][indice % len(JUSTIFICATIVAS_POR_TIPO[tipo])] if justificar else ''
        if tipo == OcorrenciaTransporte.TIPO_SEM_RESERVA:
            paradas = list(rota.viagem.programacao.rota.paradas.order_by('ordem'))
            with datas_livres():
                ocorrencia = _embarque_sem_reserva(
                    rota, rota.viagem, paradas, rota.inicio + (rota.fim - rota.inicio) * 0.35,
                )
            if ocorrencia and justificar:
                OcorrenciaTransporte.objects.filter(pk=ocorrencia.pk).update(
                    justificativa=texto, justificada_por=motorista, instituicao_vista=True,
                    justificada_em=ocorrencia.criada_em + timedelta(minutes=9),
                )
        else:
            ocorrencia = _ocorrencia_de_ponto(
                rota, tipo, filho.pk if filho and tipo == OcorrenciaTransporte.TIPO_DESEMBARQUE_DIVERGENTE else None,
                texto, motorista,
            )
        criadas += bool(ocorrencia)
    return criadas


def _garantir_ocorrencias(motorista, filho, agora):
    from usuarios.notificacoes import ocorrencias_do_motorista
    minhas = ocorrencias_do_motorista(motorista)
    pendentes = minhas.filter(justificativa='').count()
    justificou_ha_pouco = minhas.filter(
        justificada_por=motorista, justificada_em__gte=agora - PAUSA_APOS_JUSTIFICAR,
    ).exists()
    criadas = 0
    if pendentes < PENDENTES_MINIMAS and not justificou_ha_pouco:
        recentes = _rotas_concluidas(motorista, agora - timedelta(days=4), agora)
        criadas += _criar_ocorrencias(motorista, recentes, PENDENTES_MINIMAS - pendentes, filho)
    justificadas = minhas.exclude(justificativa='').filter(justificada_em__gte=agora - timedelta(days=25)).count()
    if justificadas < JUSTIFICADAS_MINIMAS:
        antigas = _rotas_concluidas(motorista, agora - timedelta(days=15), agora - timedelta(days=5))
        criadas += _criar_ocorrencias(motorista, antigas, JUSTIFICADAS_MINIMAS - justificadas, filho, justificar=True)
    return criadas


def _garantir_viagem_revisada(motorista, agora):
    """Uma viagem do motorista, dias atrás, perdeu o GPS e foi revisada pela instituição."""
    if Rota.objects.filter(motorista=motorista, interrompida=True, interrompida_em__gte=agora - timedelta(days=18)).exists():
        return False
    rota = _rotas_concluidas(motorista, agora - timedelta(days=8), agora - timedelta(days=3)).filter(
        viagem__ocorrencias__isnull=True,
    ).first()
    instituicao = Instituicao.objects.select_related('usuario').first()
    if not rota or not instituicao:
        return False
    corte = rota.inicio + (rota.fim - rota.inicio) / 2
    resolvida = rota.fim + timedelta(minutes=14)
    Localizacao.objects.filter(rota=rota, timestamp__gt=corte).delete()
    Rota.objects.filter(pk=rota.pk).update(
        interrompida=True, interrompida_em=corte + timedelta(minutes=15), fim=resolvida,
        resolvida_em=resolvida, resolvida_por=instituicao.usuario,
        observacao_resolucao='O celular do motorista ficou sem bateria. A escola falou com ele por telefone e todos os alunos foram entregues.',
        responsaveis_notificados_revisao=True, instituicao_notificacao_vista=True,
    )
    return True


def _garantir_aprovacao_recente(responsavel, agora):
    """A família tem um aviso de cadastro aprovado nos últimos dias."""
    alunos = Aluno.objects.filter(responsavel=responsavel, is_aprovado=True, deleted_at__isnull=True)
    if not alunos.exists() or alunos.filter(responsavel_aprovacao_enviada_em__gte=agora - timedelta(days=25)).exists():
        return False
    aluno = alunos.order_by('-pk').first()
    Aluno.objects.filter(pk=aluno.pk).update(
        responsavel_aprovacao_enviada_em=agora - timedelta(days=2), responsavel_aprovacao_notificada=False,
    )
    return True


def _garantir_ocorrencia_da_familia(responsavel, agora):
    """Um filho desceu em outro ponto numa viagem recente, e o motorista já explicou o motivo."""
    if OcorrenciaTransporte.objects.filter(
        aluno__responsavel=responsavel, criada_em__gte=agora - timedelta(days=12),
    ).exists():
        return False
    from .simulacao import JUSTIFICATIVAS_POR_TIPO
    evento = Evento.objects.filter(
        aluno__responsavel=responsavel, tipo='desembarque', ocorrencia__isnull=True,
        rota__ativa=False, rota__interrompida=False, rota__viagem__isnull=False,
        rota__motorista__isnull=False, data_hora__gte=agora - timedelta(days=10),
        data_hora__lte=agora - timedelta(days=1),
    ).select_related('rota__viagem__programacao__rota', 'rota__motorista').order_by('-data_hora').first()
    if not evento:
        return False
    texto = JUSTIFICATIVAS_POR_TIPO[OcorrenciaTransporte.TIPO_DESEMBARQUE_DIVERGENTE][0]
    return bool(_ocorrencia_de_ponto(
        evento.rota, OcorrenciaTransporte.TIPO_DESEMBARQUE_DIVERGENTE, evento.aluno_id, texto, evento.rota.motorista,
    ))


@transaction.atomic
def garantir(agora=None):
    """Completa o que falta às contas da apresentação. Devolve um resumo do que foi feito."""
    agora = agora or timezone.now()
    motorista = motorista_da_apresentacao()
    responsavel = responsavel_da_apresentacao()
    feito = {}
    filho = None
    if motorista and responsavel:
        filho = _levar_filho_para_o_onibus(motorista, responsavel)
        feito['filho'] = filho.nome if filho else ''
    if motorista:
        feito['ocorrencias'] = _garantir_ocorrencias(motorista, filho, agora)
        feito['viagem_revisada'] = _garantir_viagem_revisada(motorista, agora)
    if responsavel:
        feito['aprovacao'] = _garantir_aprovacao_recente(responsavel, agora)
        feito['ocorrencia_familia'] = _garantir_ocorrencia_da_familia(responsavel, agora)
    return feito


def ocorrencia_ao_vivo(rota, segundos, duracao):
    """Na viagem ao vivo do motorista da apresentação, um embarque sai do ponto previsto."""
    motorista = motorista_da_apresentacao()
    if (not motorista or rota.motorista_id != motorista.pk or not rota.viagem_id
            or segundos < duracao * OCORRENCIA_AO_VIVO_APOS
            or OcorrenciaTransporte.objects.filter(viagem=rota.viagem).exists()):
        return None
    filhos = filhos_da_apresentacao()
    evento = Evento.objects.filter(
        rota=rota, tipo='embarque', aluno__isnull=False, parada_prevista__isnull=False,
    ).exclude(aluno_id__in=filhos).order_by('-data_hora').first()
    if not evento:
        return None
    return _ocorrencia_de_ponto(rota, OcorrenciaTransporte.TIPO_EMBARQUE_DIVERGENTE, evento.aluno_id)
