import math
from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.db.models import Q
from django.utils import timezone

from monitoramento.models import Evento, OcorrenciaTransporte
from .models import (
    Localizacao, ProgramacaoTransporte, Rota, RotaPlanejada, Veiculo, Viagem,
    VinculoTransporte,
)


GPS_SEM_SINAL_APOS = timedelta(seconds=90)
ROTA_INTERROMPIDA_APOS = timedelta(minutes=15)
TOLERANCIA_DESVIO_METROS = 100
TEMPO_PERSISTENCIA_DESVIO_SEGUNDOS = 30
LIMITE_PONTOS_FORA_DA_ROTA = 3
JANELA_RECORRENCIA_DIAS = 30


def _intervalos_programacao(programacao):
    inicio = programacao.horario_saida.hour * 60 + programacao.horario_saida.minute
    fim = inicio + programacao.duracao_minutos
    if fim <= 1440:
        return [(0, inicio, fim)]
    return [(0, inicio, 1440), (1, 0, fim - 1440)]


def _sobrepoem(nova, existente):
    """As duas programações têm, em algum dia, horários que se cruzam (contando a virada da noite)."""
    return any(
        (dia_novo + deslocamento_novo) % 7 == (dia_existente + deslocamento_existente) % 7
        and inicio_novo < fim_existente
        and inicio_existente < fim_novo
        for dia_novo in nova.dias_semana
        for dia_existente in existente.dias_semana
        for deslocamento_novo, inicio_novo, fim_novo in _intervalos_programacao(nova)
        for deslocamento_existente, inicio_existente, fim_existente in _intervalos_programacao(existente)
    )


def ocupados_no_horario(horario, duracao_minutos, dias_semana, excluir=None):
    """Ônibus e motoristas já escalados em outra programação ativa que cruza esse horário.

    Devolve dois dicionários, de ônibus e de motoristas, com o motivo de cada um: a linha e o horário.
    """
    nova = ProgramacaoTransporte(horario_saida=horario, duracao_minutos=duracao_minutos, dias_semana=dias_semana)
    veiculos, motoristas = {}, {}
    existentes = ProgramacaoTransporte.objects.filter(ativa=True).select_related('rota')
    if excluir:
        existentes = existentes.exclude(pk=excluir)
    for existente in existentes:
        if not _sobrepoem(nova, existente):
            continue
        fim = (datetime.combine(datetime.min, existente.horario_saida)
               + timedelta(minutes=existente.duracao_minutos)).time()
        motivo = (f'{existente.rota.nome} ({existente.rota.get_sentido_display().lower()}), '
                  f'{existente.horario_saida:%H:%M} às {fim:%H:%M}, {existente.dias_resumo}')
        veiculos.setdefault(existente.veiculo_id, motivo)
        motoristas.setdefault(existente.motorista_id, motivo)
    return veiculos, motoristas


def validar_disponibilidade_programacao(programacao):
    """Impede sobreposição do ônibus ou do motorista nos mesmos dias."""
    if not programacao.veiculo_id or not programacao.motorista_id:
        raise ValidationError('Selecione um ônibus e um motorista para a programação.')
    if not programacao.dias_semana:
        raise ValidationError({'dias_semana': 'Selecione ao menos um dia da semana.'})
    if not programacao.veiculo.motoristas_autorizados.filter(pk=programacao.motorista_id).exists():
        raise ValidationError({'motorista': 'O motorista não está autorizado para este ônibus.'})

    conflito_de_horario(programacao)


def programacao_em_conflito(programacao):
    """Programação ativa que usa o mesmo ônibus ou motorista em horário sobreposto, se houver."""
    conflitos = ProgramacaoTransporte.objects.filter(
        ativa=True,
    ).filter(
        Q(veiculo_id=programacao.veiculo_id) | Q(motorista_id=programacao.motorista_id),
    ).select_related('rota')
    if programacao.pk:
        conflitos = conflitos.exclude(pk=programacao.pk)
    for existente in conflitos:
        if _sobrepoem(programacao, existente):
            return existente
    return None


def conflito_de_horario(programacao):
    """Impede que o ônibus ou o motorista estejam em duas programações ao mesmo tempo."""
    existente = programacao_em_conflito(programacao)
    if existente is None:
        return
    if existente.veiculo_id == programacao.veiculo_id:
        raise ValidationError(
            f'O ônibus já está reservado na programação {existente} durante esse horário.'
        )
    raise ValidationError(
        f'O motorista já está reservado na programação {existente} durante esse horário.'
    )


def calcular_ocupacao_trechos(programacao, dia_semana):
    paradas = list(programacao.rota.paradas.all())
    ocupacao = []
    vinculos = VinculoTransporte.objects.filter(
        programacao=programacao, dia_semana=dia_semana, ativo=True,
        aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
    ).select_related('ponto_embarque', 'ponto_desembarque')
    for primeira, segunda in zip(paradas, paradas[1:]):
        quantidade = sum(
            vinculo.ponto_embarque.ordem <= primeira.ordem
            and vinculo.ponto_desembarque.ordem >= segunda.ordem
            for vinculo in vinculos
        )
        ocupacao.append({
            'de': primeira,
            'ate': segunda,
            'alunos': quantidade,
            'disponiveis': max(0, programacao.veiculo.capacidade - quantidade),
        })
    return ocupacao


def validar_capacidade_veiculo(veiculo, capacidade):
    if capacidade < 1:
        raise ValidationError('A capacidade deve ser positiva.')
    programacoes = ProgramacaoTransporte.objects.filter(
        veiculo=veiculo, ativa=True,
    ).select_related('rota')
    for programacao in programacoes:
        for dia in programacao.dias_semana:
            for trecho in calcular_ocupacao_trechos(programacao, dia):
                if trecho['alunos'] > capacidade:
                    raise ValidationError(
                        f'A capacidade não pode ser reduzida: há {trecho["alunos"]} alunos '
                        f'reservados entre {trecho["de"].nome} e {trecho["ate"].nome}.'
                    )


@transaction.atomic
def trocar_veiculo_programacao(programacao, novo_veiculo):
    """Põe outro ônibus na programação; as reservas dos alunos acompanham sem mudar nada nelas."""
    programacao = ProgramacaoTransporte.objects.select_for_update(of=('self',)).select_related('rota').get(pk=programacao.pk)
    ids = sorted({programacao.veiculo_id, novo_veiculo.pk})
    bloqueados = {veiculo.pk: veiculo for veiculo in Veiculo.objects.select_for_update().filter(pk__in=ids).order_by('pk')}
    novo_veiculo = bloqueados[novo_veiculo.pk]
    if novo_veiculo.pk == programacao.veiculo_id:
        raise ValidationError('Escolha um ônibus diferente do atual.')
    if not novo_veiculo.ativo:
        raise ValidationError('O ônibus escolhido está inativo.')
    # Uma viagem já iniciada segue com o ônibus que saiu; a troca vale a partir da próxima.
    for dia in programacao.dias_semana:
        for trecho in calcular_ocupacao_trechos(programacao, dia):
            if trecho['alunos'] > novo_veiculo.capacidade:
                raise ValidationError(
                    f'O ônibus escolhido tem {novo_veiculo.capacidade} lugares, mas há {trecho["alunos"]} '
                    f'alunos reservados entre {trecho["de"].nome} e {trecho["ate"].nome}.'
                )
    # Quem já dirige a programação passa a poder dirigir o ônibus substituto.
    motorista_autorizado = novo_veiculo.motoristas_autorizados.filter(pk=programacao.motorista_id).exists()
    if not motorista_autorizado:
        novo_veiculo.motoristas_autorizados.add(programacao.motorista_id)
    programacao.veiculo = novo_veiculo
    validar_disponibilidade_programacao(programacao)
    programacao.save(update_fields=['veiculo'])
    # Mantém a relação aluno-ônibus derivada das reservas ativas.
    from alunos.models import Aluno
    alunos = Aluno.objects.filter(vinculos_transporte__programacao=programacao, vinculos_transporte__ativo=True).distinct()
    for aluno in alunos:
        aluno.veiculos.set(Veiculo.objects.filter(
            pk__in=aluno.vinculos_transporte.filter(ativo=True).values_list('programacao__veiculo_id', flat=True),
        ))
    return {'alunos': alunos.count(), 'motorista_autorizado': not motorista_autorizado}


@transaction.atomic
def criar_vinculo_transporte(
    *, aluno, programacao, dia_semana, ponto_embarque, ponto_desembarque,
    permitir_aluno_pendente=False,
):
    """Cria a reserva do aluno sob lock do ônibus para evitar exceder a capacidade."""
    veiculo = Veiculo.objects.select_for_update().get(pk=programacao.veiculo_id)
    vinculo = VinculoTransporte(
        aluno=aluno,
        programacao=programacao,
        dia_semana=dia_semana,
        ponto_embarque=ponto_embarque,
        ponto_desembarque=ponto_desembarque,
    )
    vinculo.full_clean()
    if not aluno.is_aprovado and not permitir_aluno_pendente:
        raise ValidationError('O aluno precisa estar aprovado antes de vincular o transporte.')
    if aluno.vinculos_transporte.filter(
        ativo=True, programacao__rota__sentido=programacao.rota.sentido,
        dia_semana=dia_semana,
    ).exists():
        raise ValidationError('O aluno já possui uma programação para este sentido e dia.')
    for trecho in calcular_ocupacao_trechos(programacao, dia_semana):
        usa_trecho = (
            ponto_embarque.ordem <= trecho['de'].ordem
            and ponto_desembarque.ordem >= trecho['ate'].ordem
        )
        if usa_trecho and trecho['alunos'] >= veiculo.capacidade:
            raise ValidationError(
                f'Não há assentos disponíveis no trecho {trecho["de"].nome} a {trecho["ate"].nome}.'
            )
    vinculo.save()
    return vinculo


def gerar_viagens_programadas(data_inicio, data_fim=None):
    """Gera viagens regulares idempotentemente para o intervalo solicitado."""
    data_fim = data_fim or data_inicio
    if data_fim < data_inicio:
        raise ValueError('A data final deve ser igual ou posterior à data inicial.')
    programacoes = list(ProgramacaoTransporte.objects.filter(
        ativa=True, veiculo__ativo=True, rota__ativa=True,
    ))
    existentes = set(Viagem.objects.filter(
        data__range=(data_inicio, data_fim), extra=False,
    ).values_list('programacao_id', 'data'))
    novas = []
    dia = data_inicio
    while dia <= data_fim:
        novas.extend(
            Viagem(programacao=programacao, data=dia, horario_saida=programacao.horario_saida)
            for programacao in programacoes
            if dia.weekday() in programacao.dias_semana
            and (programacao.pk, dia) not in existentes
        )
        dia += timedelta(days=1)
    # ignore_conflicts cobre duas requisições gerando a mesma semana ao mesmo tempo.
    Viagem.objects.bulk_create(novas, ignore_conflicts=True)
    return novas


def validar_conflito_viagem(programacao, data_viagem, horario_saida, excluding=None,
                            veiculo_id=None, motorista_id=None, rotulo='A viagem extra'):
    """Impede o mesmo ônibus ou motorista em duas viagens do dia ao mesmo tempo.

    Vale o ônibus e o motorista de cada viagem no dia, inclusive os trocados só naquela data.
    """
    veiculo_id = veiculo_id or programacao.veiculo_id
    motorista_id = motorista_id or programacao.motorista_id
    inicio = datetime.combine(data_viagem, horario_saida)
    fim = inicio + timedelta(minutes=programacao.duracao_minutos)
    viagens = Viagem.objects.filter(
        data=data_viagem,
        status__in=(Viagem.STATUS_PROGRAMADA, Viagem.STATUS_EM_ANDAMENTO),
    ).select_related('programacao')
    if excluding is not None:
        viagens = viagens.exclude(pk=excluding.pk)
    for viagem in viagens:
        mesmo_recurso = (
            viagem.veiculo_efetivo_id == veiculo_id
            or viagem.motorista_efetivo_id == motorista_id
        )
        if not mesmo_recurso:
            continue
        inicio_existente = datetime.combine(viagem.data, viagem.horario_saida)
        fim_existente = inicio_existente + timedelta(
            minutes=viagem.programacao.duracao_minutos,
        )
        if inicio < fim_existente and inicio_existente < fim:
            recurso = 'ônibus' if viagem.veiculo_efetivo_id == veiculo_id else 'motorista'
            raise ValidationError(
                f'{rotulo} conflita com outra viagem programada para o mesmo {recurso}.'
            )


def distancia_ponto_segmento_metros(latitude, longitude, inicio, fim):
    """Distância aproximada em metros entre coordenada e segmento GPS."""
    escala_lat = 111_320
    escala_lon = 111_320 * math.cos(math.radians(latitude))
    px, py = longitude * escala_lon, latitude * escala_lat
    ax, ay = float(inicio[1]) * escala_lon, float(inicio[0]) * escala_lat
    bx, by = float(fim[1]) * escala_lon, float(fim[0]) * escala_lat
    dx, dy = bx - ax, by - ay
    comprimento = dx * dx + dy * dy
    if comprimento == 0:
        return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
    proporcao = max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / comprimento))
    return ((px - (ax + proporcao * dx)) ** 2 + (py - (ay + proporcao * dy)) ** 2) ** 0.5


def distancia_ate_trajeto(latitude, longitude, trajeto):
    if not isinstance(trajeto, list) or len(trajeto) < 2:
        return None
    try:
        return min(
            distancia_ponto_segmento_metros(latitude, longitude, inicio, fim)
            for inicio, fim in zip(trajeto, trajeto[1:])
        )
    except (IndexError, TypeError, ValueError):
        return None


def registrar_desvio_gps(rota_execucao, localizacao):
    """Registra alerta se três posições confirmarem 30 segundos fora do corredor."""
    viagem = getattr(rota_execucao, 'viagem', None)
    if not viagem:
        return None
    trajeto = RotaPlanejada.objects.values_list('trajeto', flat=True).get(
        pk=viagem.programacao.rota_id,
    )
    distancia_atual = distancia_ate_trajeto(
        float(localizacao.latitude), float(localizacao.longitude), trajeto,
    )
    if distancia_atual is None or distancia_atual <= TOLERANCIA_DESVIO_METROS:
        return None

    limite = localizacao.timestamp - timedelta(
        seconds=TEMPO_PERSISTENCIA_DESVIO_SEGUNDOS * 2,
    )
    # Todas as posições da janela: o celular manda uma a cada 3 segundos, e um limite de 10
    # posições cobria só 27 segundos, menos que os 30 exigidos; o desvio nunca era registrado.
    posicoes = list(
        Localizacao.objects.filter(
            rota=rota_execucao, timestamp__gte=limite, timestamp__lte=localizacao.timestamp,
        ).order_by('-timestamp', '-pk')
    )
    posicoes_validas = [
        ponto for ponto in posicoes
        if (distancia_ate_trajeto(
            float(ponto.latitude), float(ponto.longitude), trajeto,
        ) or 0) > TOLERANCIA_DESVIO_METROS
    ]
    if len(posicoes_validas) < LIMITE_PONTOS_FORA_DA_ROTA:
        return None
    if (
        posicoes_validas[0].timestamp - posicoes_validas[-1].timestamp
        < timedelta(seconds=TEMPO_PERSISTENCIA_DESVIO_SEGUNDOS)
    ):
        return None
    ocorrencia_recente = OcorrenciaTransporte.objects.filter(
        viagem=viagem,
        tipo=OcorrenciaTransporte.TIPO_DESVIO,
        criada_em__gte=localizacao.timestamp - timedelta(minutes=15),
    ).first()
    if ocorrencia_recente:
        return ocorrencia_recente
    return OcorrenciaTransporte.objects.create(
        viagem=viagem,
        tipo=OcorrenciaTransporte.TIPO_DESVIO,
        latitude=localizacao.latitude,
        longitude=localizacao.longitude,
        alerta_instituicao=True,
    )


def contar_alunos_a_bordo(rota):
    status_por_aluno = {}
    eventos = Evento.objects.filter(
        rota=rota, aluno__isnull=False,
    ).order_by('data_hora', 'id').values_list('aluno_id', 'tipo')
    for aluno_id, tipo in eventos:
        status_por_aluno[aluno_id] = tipo
    return sum(tipo == 'embarque' for tipo in status_por_aluno.values())


RAIO_DESTINO_METROS = 150
LONGE_DO_DESTINO_METROS = 300
PERMANENCIA_NO_DESTINO = timedelta(minutes=2)


def destino_da_viagem(rota):
    """(latitude, longitude) do ponto final previsto: a última parada, ou o fim do trajeto."""
    if not rota.viagem_id or not rota.viagem.programacao_id:
        return None
    planejada = rota.viagem.programacao.rota
    ultima = planejada.paradas.order_by('-ordem').values_list('latitude', 'longitude').first()
    if ultima:
        return float(ultima[0]), float(ultima[1])
    if isinstance(planejada.trajeto, list) and planejada.trajeto:
        return float(planejada.trajeto[-1][0]), float(planejada.trajeto[-1][1])
    return None


def distancia_metros(latitude, longitude, ponto):
    return distancia_ponto_segmento_metros(latitude, longitude, ponto, ponto)


def distancia_ate_o_destino(rota, localizacao=None):
    """Distância da última posição ao destino, ou None se não der para saber."""
    destino = destino_da_viagem(rota)
    localizacao = localizacao or rota.coordenadas.order_by('-timestamp', '-pk').first()
    if not destino or not localizacao:
        return None
    return distancia_metros(float(localizacao.latitude), float(localizacao.longitude), destino)


def chegou_ao_destino(rota, agora, exigir_permanencia=True):
    """Ônibus vazio, no destino depois de ter saído de perto dele, e (se pedido) parado lá há 2 min."""
    if not rota.ativa or rota.interrompida:
        return False
    destino = destino_da_viagem(rota)
    if not destino:
        return False
    pontos = rota.coordenadas.order_by('-timestamp', '-pk')
    ultima = pontos.first()
    if not ultima or distancia_metros(float(ultima.latitude), float(ultima.longitude), destino) > RAIO_DESTINO_METROS:
        return False
    if contar_alunos_a_bordo(rota):
        return False
    # Do mais recente para trás: a chegada é o primeiro ponto da permanência atual no raio.
    # Sem nenhum ponto longe antes, é o começo de uma linha que termina onde começa: não chegou.
    chegada, saiu_do_raio, esteve_longe = ultima.timestamp, False, False
    for momento, latitude, longitude in pontos.values_list('timestamp', 'latitude', 'longitude').iterator():
        distancia = distancia_metros(float(latitude), float(longitude), destino)
        if distancia <= RAIO_DESTINO_METROS:
            if not saiu_do_raio:
                chegada = momento
            continue
        saiu_do_raio = True
        if distancia > LONGE_DO_DESTINO_METROS:
            esteve_longe = True
            break
    if not esteve_longe:
        return False
    return not exigir_permanencia or agora - chegada >= PERMANENCIA_NO_DESTINO


def encerrar_viagem(rota, agora, automatica=False):
    """Encerra a execução e conclui a viagem programada."""
    rota.ativa = False
    rota.fim = agora
    rota.encerrada_automaticamente = automatica
    rota.save(update_fields=['ativa', 'fim', 'encerrada_automaticamente'])
    if rota.viagem_id:
        Viagem.objects.filter(pk=rota.viagem_id).update(status=Viagem.STATUS_CONCLUIDA)


def processar_rotas_sem_gps(agora=None, motorista_id=None, veiculo_id=None):
    """Marca rotas sem GPS há 15 minutos como interrompidas, sob lock."""
    agora = agora or timezone.now()
    rotas = Rota.objects.filter(ativa=True, interrompida=False).order_by('pk')
    if motorista_id is not None:
        rotas = rotas.filter(motorista_id=motorista_id)
    if veiculo_id is not None:
        rotas = rotas.filter(veiculo_id=veiculo_id)

    # Descobre em uma consulta quais parecem paradas; só elas são bloqueadas e conferidas.
    ultima = Localizacao.objects.filter(rota_id=OuterRef('pk')).order_by('-timestamp')
    limite = agora - ROTA_INTERROMPIDA_APOS
    paradas = [
        pk for pk, inicio, sinal in rotas.values_list(
            'pk', 'inicio', Subquery(ultima.values('timestamp')[:1]),
        )
        if not (sinal or inicio) or (sinal or inicio) <= limite
    ]
    atualizadas = []
    if not paradas:
        return atualizadas
    rotas = rotas.filter(pk__in=paradas)
    with transaction.atomic():
        for rota in rotas.select_for_update():
            ultima_localizacao = Localizacao.objects.filter(rota=rota).order_by('-timestamp').first()
            ultima_atividade = ultima_localizacao.timestamp if ultima_localizacao else rota.inicio
            if ultima_atividade and agora - ultima_atividade < ROTA_INTERROMPIDA_APOS:
                continue
            # O sinal acabou com o ônibus vazio no destino: a viagem terminou, não foi interrompida.
            if ultima_localizacao and chegou_ao_destino(rota, agora, exigir_permanencia=False):
                encerrar_viagem(rota, ultima_atividade, automatica=True)
                atualizadas.append(rota.pk)
                continue

            rota.interrompida = True
            rota.interrompida_em = agora
            campos = ['interrompida', 'interrompida_em']
            if contar_alunos_a_bordo(rota) == 0:
                rota.ativa = False
                rota.fim = agora
                campos.extend(['ativa', 'fim'])
            rota.save(update_fields=campos)
            if not rota.ativa and rota.viagem_id:
                Viagem.objects.filter(pk=rota.viagem_id).update(status=Viagem.STATUS_CONCLUIDA)
            atualizadas.append(rota.pk)

    return atualizadas


def obter_estado_gps(rota, ultima_localizacao=None, agora=None):
    if rota.interrompida:
        return 'interrompida'
    if ultima_localizacao is None:
        ultima_localizacao = Localizacao.objects.filter(rota=rota).order_by('-timestamp').first()
    agora = agora or timezone.now()
    if ultima_localizacao and agora - ultima_localizacao.timestamp <= GPS_SEM_SINAL_APOS:
        return 'atualizado'
    return 'sem_sinal'


# O botão de iniciar aparece no horário da saída, como num aplicativo de corrida.
ANTECEDENCIA_INICIO = timedelta(0)
# O motorista recebe um aviso esse tempo antes da saída, para ficar pronto.
AVISO_ANTES_DA_SAIDA = timedelta(minutes=10)
LIMITE_PREVIA = 5
DIAS_ESCALA = ('Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo')


def liberada_em(viagem):
    """Momento a partir do qual o motorista pode iniciar a viagem."""
    saida = timezone.make_aware(datetime.combine(viagem.data, viagem.horario_saida))
    return saida - ANTECEDENCIA_INICIO


def escala_do_motorista(motorista, hoje=None, dias=7):
    """As viagens do motorista nos próximos dias, dia a dia, a começar por hoje."""
    hoje = hoje or timezone.localdate()
    fim = hoje + timedelta(days=dias - 1)
    gerar_viagens_programadas(hoje, fim)
    viagens = Viagem.objects.filter(
        Viagem.do_motorista(motorista), data__range=(hoje, fim),
    ).select_related('programacao__rota', 'programacao__veiculo', 'veiculo').order_by('data', 'horario_saida', 'pk')
    por_dia = {}
    for viagem in viagens:
        por_dia.setdefault(viagem.data, []).append(viagem)
    escala = []
    for indice in range(dias):
        dia = hoje + timedelta(days=indice)
        lista = por_dia.get(dia, [])
        for viagem in lista:
            viagem.chegada = (datetime.combine(dia, viagem.horario_saida)
                              + timedelta(minutes=viagem.programacao.duracao_minutos)).time()
        # A prévia mostra até 5 viagens por dia. Hoje, primeiro as que ainda vão acontecer.
        if indice == 0:
            abertas = [v for v in lista if v.status in (Viagem.STATUS_PROGRAMADA, Viagem.STATUS_EM_ANDAMENTO)]
            feitas = [v for v in reversed(lista) if v not in abertas]
            escolhidas = set(v.pk for v in (abertas + feitas)[:LIMITE_PREVIA])
            visiveis = [v for v in lista if v.pk in escolhidas]
        else:
            visiveis = lista[:LIMITE_PREVIA]
        escala.append({
            'data': dia,
            'nome': 'Hoje' if indice == 0 else 'Amanhã' if indice == 1 else DIAS_ESCALA[dia.weekday()],
            'viagens': lista,
            'visiveis': visiveis,
            'ocultas': len(lista) - len(visiveis),
            'ativas': sum(1 for viagem in lista if viagem.status != Viagem.STATUS_CANCELADA),
        })
    return escala
