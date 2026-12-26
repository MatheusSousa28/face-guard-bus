"""Um exemplo de cada situação do sistema nas contas da apresentação.

``apresentacao.garantir`` chama ``completar`` a cada manutenção. Só mexe em viagens fictícias já
encerradas em dias anteriores, em avisos e nas duas contas da apresentação, e cria apenas o que falta.
"""

from datetime import datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from alunos.models import Aluno
from monitoramento.models import Evento, OcorrenciaTransporte
from usuarios.models import Usuario
from usuarios.notificacoes import ocorrencias_do_motorista

from .alteracao_viagem import alterar_viagem
from .models import ConfiguracaoFrota, Localizacao, ProgramacaoTransporte, Rota, Viagem
from .services import gerar_viagens_programadas

DIAS_EMPRESTADOS = 12
MOTIVO_EMPRESTIMO = 'Cobriu a folga do motorista da linha.'
MOTIVO_FORA = 'O ônibus teve uma pane e os alunos seguiram em outro veículo da escola.'
CHAVE_PRIVACIDADE = 'apresentacao_aviso_privacidade_v1'
CHAVE_MUDANCAS = 'apresentacao_mudancas_v1'
REPETIR_MUDANCAS = timedelta(days=7)


def _livres(motorista, desde, ate):
    """Viagens dele, completas e sem nenhuma situação especial, para receber um exemplo."""
    return Rota.objects.filter(
        motorista=motorista, ativa=False, interrompida=False, encerrada_automaticamente=False,
        viagem__isnull=False, viagem__extra=False, viagem__ocorrencias__isnull=True,
        fim__gte=desde, fim__lte=ate,
    ).select_related('viagem__programacao__rota').order_by('-fim')


def emprestar_viagens(motorista, programacoes, agora):
    """O motorista da apresentação cobriu algumas viagens da linha do filho nos últimos dias.

    A simulação não dirige por ele; sem isso, o histórico dele esvazia com o passar do tempo.
    """
    hoje = timezone.localdate(agora)
    comeco = timezone.make_aware(datetime.combine(hoje - timedelta(days=DIAS_EMPRESTADOS), time.min))
    fim = timezone.make_aware(datetime.combine(hoje, time.min))
    emprestadas = 0
    for rota in Rota.objects.filter(
        viagem__programacao__in=programacoes, viagem__extra=False, viagem__ocorrencias__isnull=True,
        ativa=False, interrompida=False, inicio__gte=comeco, fim__lt=fim,
    ).exclude(motorista=motorista):
        if Rota.objects.filter(motorista=motorista, inicio__lt=rota.fim, fim__gt=rota.inicio).exists():
            continue
        Rota.objects.filter(pk=rota.pk).update(motorista=motorista)
        Viagem.objects.filter(pk=rota.viagem_id).update(motorista=motorista, motivo_alteracao=MOTIVO_EMPRESTIMO)
        emprestadas += 1
    return emprestadas


def _cortar(rota, corte):
    """Apaga o GPS depois do corte. Devolve a última posição que ficou."""
    Localizacao.objects.filter(rota=rota, timestamp__gt=corte).delete()
    return rota.coordenadas.order_by('-timestamp', '-pk').first()


def _encerrada_fora(motorista, rota):
    corte = rota.inicio + (rota.fim - rota.inicio) * 0.6
    ultima = _cortar(rota, corte)
    if not ultima:
        return False
    # Quem ainda estava a bordo desceu ali; quem ainda não tinha embarcado não embarcou nesta viagem.
    embarcados = Evento.objects.filter(rota=rota, tipo='embarque', data_hora__lte=corte).values('aluno_id')
    depois = Evento.objects.filter(rota=rota, data_hora__gt=corte)
    depois.exclude(tipo='desembarque', aluno_id__in=list(embarcados.values_list('aluno_id', flat=True))).delete()
    depois.update(data_hora=corte, parada_detectada=None,
                  latitude_detectada=ultima.latitude, longitude_detectada=ultima.longitude)
    Rota.objects.filter(pk=rota.pk).update(fim=corte + timedelta(minutes=2))
    from .simulacao import datas_livres
    with datas_livres():
        OcorrenciaTransporte.objects.create(
            viagem=rota.viagem, tipo=OcorrenciaTransporte.TIPO_ENCERRADA_FORA,
            latitude=ultima.latitude, longitude=ultima.longitude, criada_em=corte + timedelta(minutes=2),
            justificativa=MOTIVO_FORA, justificada_por=motorista, justificada_em=corte + timedelta(minutes=2),
            alerta_instituicao=True,
        )
    return True


def _desvio(rota):
    """Refaz o GPS da viagem por um caminho fora do trajeto. Fica para o motorista justificar."""
    from .desvios_demo import desvio_da_rota
    from .simulacao import PASSO_DESVIO, _ocorrencia_de_desvio, _pontos, datas_livres
    trajeto = rota.viagem.programacao.rota.trajeto
    desvio = desvio_da_rota(rota.viagem.programacao.rota, calcular=False)
    if not desvio:
        return False
    duracao = (rota.fim - rota.inicio).total_seconds()
    pontos = _pontos(rota, trajeto, duracao, 0, duracao, PASSO_DESVIO, desvio)
    with datas_livres():
        if not _ocorrencia_de_desvio(rota, rota.viagem, trajeto, pontos):
            return False
        rota.coordenadas.all().delete()
        Localizacao.objects.bulk_create(pontos)
    return True


def situacoes_do_motorista(motorista, filhos, agora):
    """Todos os tipos de ocorrência e todos os jeitos de uma viagem terminar."""
    from .apresentacao import _ocorrencia_de_ponto
    from .simulacao import _embarque_sem_reserva, datas_livres
    recentes = agora - timedelta(days=DIAS_EMPRESTADOS + 1)
    feitas = []

    def tentar(nome, ja_existe, criar):
        if ja_existe:
            return
        for rota in _livres(motorista, recentes, agora):
            if criar(rota):
                feitas.append(nome)
                return

    minhas = ocorrencias_do_motorista(motorista).filter(criada_em__gte=recentes)
    tem = lambda tipo: minhas.filter(tipo=tipo).exists()  # noqa: E731
    tipos = OcorrenciaTransporte

    def sem_reserva(rota):
        with datas_livres():
            return _embarque_sem_reserva(
                rota, rota.viagem, list(rota.viagem.programacao.rota.paradas.order_by('ordem')),
                rota.inicio + (rota.fim - rota.inicio) * 0.35,
            )

    tentar('desvio', tem(tipos.TIPO_DESVIO), _desvio)
    tentar('fora_do_destino', tem(tipos.TIPO_ENCERRADA_FORA), lambda rota: _encerrada_fora(motorista, rota))
    tentar('sem_reserva', tem(tipos.TIPO_SEM_RESERVA), sem_reserva)
    preferido = next(iter(sorted(filhos)), None)
    for nome, tipo in (('embarque', tipos.TIPO_EMBARQUE_DIVERGENTE), ('desembarque', tipos.TIPO_DESEMBARQUE_DIVERGENTE)):
        tentar(nome, tem(tipo), lambda rota, tipo=tipo: _ocorrencia_de_ponto(rota, tipo, preferido))
    suas = Rota.objects.filter(motorista=motorista, fim__gte=recentes)
    tentar(
        'encerrada_no_destino', suas.filter(encerrada_automaticamente=True).exists(),
        lambda rota: Rota.objects.filter(pk=rota.pk).update(encerrada_automaticamente=True),
    )
    tentar(
        'encerrada_pelo_sistema', suas.filter(interrompida=True, ativa=False, resolvida_em__isnull=True).exists(),
        lambda rota: Rota.objects.filter(pk=rota.pk).update(
            interrompida=True, interrompida_em=rota.fim + timedelta(minutes=15), fim=rota.fim + timedelta(minutes=15),
            responsaveis_notificados_revisao=True, instituicao_ciente_encerramento=True,
            instituicao_notificacao_vista=True,
        ),
    )
    return feitas


def filho_sem_reserva(filhos, programacoes, agora):
    """Um filho perdeu o ônibus dele e embarcou em outro, sem reserva."""
    from .simulacao import JUSTIFICATIVAS_POR_TIPO, _embarque_sem_reserva, datas_livres
    desde = agora - timedelta(days=DIAS_EMPRESTADOS)
    tipo = OcorrenciaTransporte.TIPO_SEM_RESERVA
    if not filhos or OcorrenciaTransporte.objects.filter(aluno_id__in=filhos, tipo=tipo, criada_em__gte=desde).exists():
        return False
    hoje = timezone.localdate(agora)
    outras = Rota.objects.filter(
        viagem__programacao__motorista__usuario__email__endswith='@example.test', viagem__extra=False,
        viagem__ocorrencias__isnull=True, viagem__data__lt=hoje, ativa=False, interrompida=False,
        inicio__gte=desde, fim__isnull=False,
    ).exclude(viagem__programacao__in=programacoes).select_related('viagem__programacao__rota', 'motorista').order_by('-fim')
    for rota in outras[:80]:
        paradas = list(rota.viagem.programacao.rota.paradas.order_by('ordem'))
        with datas_livres():
            ocorrencia = _embarque_sem_reserva(
                rota, rota.viagem, paradas, rota.inicio + (rota.fim - rota.inicio) * 0.35, so=filhos,
            )
            if not ocorrencia:
                continue
            reservada, aluno = ocorrencia.viagem_reservada, ocorrencia.aluno
            if reservada and OcorrenciaTransporte.objects.filter(viagem=reservada, aluno=aluno).exists():
                evento = ocorrencia.evento
                ocorrencia.delete()
                evento.delete()
                continue
            Evento.objects.filter(viagem=reservada, aluno=aluno).delete()
            Evento.objects.create(
                rota=rota, viagem=rota.viagem, aluno=aluno, tipo='desembarque', autorizado=False,
                data_hora=rota.fim - timedelta(seconds=20), parada_detectada=paradas[-1],
                latitude_detectada=paradas[-1].latitude, longitude_detectada=paradas[-1].longitude,
            )
        OcorrenciaTransporte.objects.filter(pk=ocorrencia.pk).update(
            justificativa=JUSTIFICATIVAS_POR_TIPO[tipo][0], justificada_por=rota.motorista,
            justificada_em=ocorrencia.criada_em + timedelta(minutes=9), instituicao_vista=True,
        )
        return True
    return False


def mudancas_da_semana(motorista, programacoes, agora):
    """Viagens dos próximos dias adiadas e canceladas pela instituição, com os avisos de verdade.

    Repete a cada semana. Nunca mexe em hoje nem amanhã, para não atrapalhar quem apresenta.
    """
    marcador, _ = ConfiguracaoFrota.objects.get_or_create(chave=CHAVE_MUDANCAS)
    ultima = marcador.dados.get('em') if marcador.dados else None
    if ultima and agora - datetime.fromisoformat(ultima) < REPETIR_MUDANCAS:
        return 0
    hoje = timezone.localdate(agora)
    gerar_viagens_programadas(hoje, hoje + timedelta(days=6))
    feitas = 0
    da_escala = ProgramacaoTransporte.objects.filter(motorista=motorista, ativa=True)

    def proximas(escolhidas):
        return Viagem.objects.filter(
            programacao__in=escolhidas, data__gt=hoje + timedelta(days=1), data__lte=hoje + timedelta(days=6),
            status=Viagem.STATUS_PROGRAMADA, extra=False, motivo_alteracao='',
        ).order_by('data', 'horario_saida')

    for escolhidas, motivo in (
        (da_escala, 'Reunião de pais: a saída foi adiada.'), (programacoes, 'Obra na avenida da escola.'),
    ):
        for viagem in proximas(escolhidas):
            horario = (datetime.combine(viagem.data, viagem.horario_saida) + timedelta(minutes=10)).time()
            try:
                alterar_viagem(viagem, viagem.veiculo_efetivo, viagem.motorista_efetivo, horario, motivo)
            except ValidationError:
                continue
            feitas += 1
            break
    cancelar = proximas(programacoes).last()
    if cancelar:
        Viagem.objects.filter(pk=cancelar.pk).update(
            status=Viagem.STATUS_CANCELADA, motivo_cancelamento='Conselho de classe: não haverá aula neste turno.',
        )
        feitas += 1
    marcador.aplicado, marcador.dados = True, {'em': agora.isoformat()}
    marcador.save(update_fields=['aplicado', 'dados'])
    return feitas


def mostrar_aviso_de_privacidade(usuarios):
    """Uma única vez: o aviso volta a aparecer no próximo login, até a pessoa confirmar de novo."""
    marcador, _ = ConfiguracaoFrota.objects.get_or_create(chave=CHAVE_PRIVACIDADE)
    if marcador.aplicado:
        return 0
    marcador.aplicado = True
    marcador.save(update_fields=['aplicado'])
    return Usuario.objects.filter(pk__in=[u.pk for u in usuarios]).update(
        ciencia_aviso_versao='', ciencia_aviso_em=None,
    )


@transaction.atomic
def completar(motorista, responsavel, programacoes, agora):
    filhos = set(Aluno.objects.filter(
        responsavel=responsavel, is_aprovado=True, deleted_at__isnull=True,
    ).values_list('pk', flat=True))
    return {
        'aviso_privacidade': mostrar_aviso_de_privacidade((motorista.usuario, responsavel.usuario)),
        'situacoes': situacoes_do_motorista(motorista, filhos, agora),
        'filho_sem_reserva': filho_sem_reserva(filhos, programacoes, agora),
        'mudancas': mudancas_da_semana(motorista, programacoes, agora),
    }
