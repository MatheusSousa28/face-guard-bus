"""Operação fictícia e contínua para demonstração.

Só toca em programações cujo motorista é uma conta de demonstração
(``@example.test``); dados cadastrados por pessoas ficam como estão.
"""

import json
import random
import time as relogio
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import connection, transaction
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone

from alunos.models import Aluno
from monitoramento.models import Evento, OcorrenciaTransporte
from transporte import apresentacao, turnos
from transporte.desvios_demo import _metros, consultar_osrm, desvio_da_rota, tentou_ha_pouco
from transporte.models import (
    ConfiguracaoFrota, Localizacao, ParadaRota, ProgramacaoTransporte, Rota,
    RotaPlanejada, Veiculo, Viagem, VinculoTransporte,
)
from transporte.services import TOLERANCIA_DESVIO_METROS, distancia_ate_trajeto
from usuarios.models import Instituicao, Responsavel

MARCA = 'Operação contínua de demonstração'
GPS_DO_APARELHO = timedelta(minutes=3)
MARCA_REVISAO = 'Revisão de segurança de demonstração'
REVISAO_ESPERA = timedelta(minutes=2)  # intervalo até surgir outra revisão, depois de resolvida
REVISAO_SEM_SINAL = timedelta(minutes=16)
CHAVE = 'operacao_demo_preparada'
CHAVE_DESVIOS = 'desvios_realistas_v1'
CHAVE_SEM_RESERVA = 'embarques_sem_reserva_v1'
# Nas viagens com desvio o GPS é gravado mais vezes, para a linha seguir as ruas do caminho alternativo.
PASSO_DESVIO = 5
ROTAS_AO_VIVO = 4
PARADA_SEGUNDOS = 40
TOTAL_PARADAS = 6
ESPERA_NO_DESTINO = 35
DIAS_HISTORICO = 20
PLACAS = ('JKM4B27', 'OVT7F12', 'PAC2H85', 'REW9D43', 'SGH3J60',
          'JIX8C19', 'PBN5E74', 'QRA1G36', 'RZD6A58', 'SSL0I92')
CANCELAMENTOS = ('Manutenção preventiva do veículo.', 'Motorista em consulta médica.',
                 'Recesso escolar antecipado pela direção.')
JUSTIFICATIVAS = ('Desvio por obra na via.', 'Trânsito parado por acidente; usei a rua paralela.',
                  'Rua alagada depois da chuva.')
# O que o motorista escreve em cada tipo de ocorrência, para a apresentação mostrar a justificativa.
JUSTIFICATIVAS_POR_TIPO = {
    'desvio_rota': JUSTIFICATIVAS,
    'embarque_sem_reserva': (
        'O aluno perdeu o ônibus da linha dele e a coordenação autorizou o embarque.',
        'O responsável ligou pedindo que o aluno voltasse nesta linha hoje.',
        'A linha reservada atrasou e o aluno embarcou no ônibus seguinte com aviso à escola.',
    ),
    'embarque_divergente': (
        'O ponto de sempre estava interditado; o aluno embarcou no ponto seguinte.',
        'Parei antes do ponto por causa de um carro estacionado na baia.',
    ),
    'desembarque_divergente': (
        'O responsável pediu para o aluno descer no ponto anterior.',
        'O ponto estava interditado; o aluno desceu no seguinte.',
    ),
}
# Tempo que o motorista leva para justificar, contado da ocorrência.
JUSTIFICA_APOS = timedelta(minutes=8)


def programacoes_demo():
    # O motorista da apresentação dirige de verdade, com o celular: a simulação não usa as linhas dele.
    return ProgramacaoTransporte.objects.filter(
        ativa=True, motorista__usuario__email__endswith='@example.test',
    ).exclude(
        motorista__usuario__email__iexact=apresentacao.email_motorista() or '-',
    ).select_related('rota', 'veiculo', 'motorista').order_by('veiculo_id', 'rota__sentido', 'pk')


@contextmanager
def datas_livres():
    """Permite gravar registros no passado (os campos usam auto_now_add)."""
    campos = [
        Localizacao._meta.get_field('timestamp'), Evento._meta.get_field('data_hora'),
        OcorrenciaTransporte._meta.get_field('criada_em'), Viagem._meta.get_field('criada_em'),
    ]
    for campo in campos:
        campo.auto_now_add = False
    try:
        yield
    finally:
        for campo in campos:
            campo.auto_now_add = True


# Geometria -------------------------------------------------------------------

def _comprimento(trajeto):
    return sum(_metros(a, b) for a, b in zip(trajeto, trajeto[1:]))


def _ponto(trajeto, fracao):
    alvo = _comprimento(trajeto) * min(max(fracao, 0), 1)
    for a, b in zip(trajeto, trajeto[1:]):
        trecho = _metros(a, b)
        if alvo <= trecho and trecho:
            parte = alvo / trecho
            return a[0] + (b[0] - a[0]) * parte, a[1] + (b[1] - a[1]) * parte
        alvo -= trecho
    return tuple(trajeto[-1])


def chegada_na_parada(ordem, duracao):
    """Segundos após a saída em que o ônibus chega à parada."""
    trechos = TOTAL_PARADAS - 1
    andando = max(duracao - PARADA_SEGUNDOS * trechos, 60)
    return (ordem - 1) * (andando / trechos + PARADA_SEGUNDOS)


def posicao(trajeto, segundos, duracao, desvio=None):
    trechos = TOTAL_PARADAS - 1
    andando = max(duracao - PARADA_SEGUNDOS * trechos, 60) / trechos
    indice, resto = divmod(max(segundos, 0), andando + PARADA_SEGUNDOS)
    if indice >= trechos:
        return tuple(trajeto[-1])
    avanco = max(resto - PARADA_SEGUNDOS, 0) / andando
    fracao = (indice + avanco) / trechos
    if desvio:
        # No trecho desviado, o ônibus anda pelo caminho alternativo no mesmo intervalo de tempo.
        de = _comprimento(trajeto[:desvio['de'] + 1])
        ate = _comprimento(trajeto[:desvio['ate'] + 1])
        alvo = _comprimento(trajeto) * fracao
        if de <= alvo <= ate and ate > de:
            return _ponto(desvio['caminho'], (alvo - de) / (ate - de))
    return _ponto(trajeto, fracao)


def _decimal(valor):
    return Decimal(f'{valor:.6f}')


# Preparação ------------------------------------------------------------------

def endereco(latitude, longitude):
    """Nome da rua e do bairro pelo OpenStreetMap; vazio se indisponível."""
    pedido = urllib.request.Request(
        'https://nominatim.openstreetmap.org/reverse?format=jsonv2&zoom=17&addressdetails=1'
        f'&accept-language=pt-BR&lat={latitude:.6f}&lon={longitude:.6f}',
        headers={'User-Agent': 'FaceGuardBusDemo/1.0'},
    )
    try:
        with urllib.request.urlopen(pedido, timeout=10) as resposta:
            dados = json.loads(resposta.read()).get('address', {})
    except (OSError, ValueError):
        return '', ''
    finally:
        relogio.sleep(1.1)  # limite de uso do serviço
    return (dados.get('road', ''),
            dados.get('suburb') or dados.get('neighbourhood') or dados.get('city_district', ''))


@transaction.atomic
def preparar_cenario(geocodificar=endereco, responsavel_email='', dias=DIAS_HISTORICO, agora=None):
    """Troca o cenário genérico por linhas, paradas e histórico plausíveis (uma vez)."""
    marcador, _ = ConfiguracaoFrota.objects.get_or_create(chave=CHAVE)
    programacoes = list(programacoes_demo())
    if marcador.aplicado or not programacoes:
        return False

    limpar_historico(programacoes)
    VinculoTransporte.objects.filter(programacao__in=programacoes).delete()
    veiculos = list(dict.fromkeys(p.veiculo_id for p in programacoes))

    for indice, veiculo_id in enumerate(veiculos):
        veiculo = Veiculo.objects.get(pk=veiculo_id)
        if veiculo.placa.startswith('ABC') and not Veiculo.objects.filter(placa=PLACAS[indice % 10]).exists():
            veiculo.placa = PLACAS[indice % 10]
            veiculo.save(update_fields=['placa'])
        bairro, pontos = '', []
        do_veiculo = [p for p in programacoes if p.veiculo_id == veiculo_id]
        ida = next((p for p in do_veiculo if p.rota.sentido == RotaPlanejada.SENTIDO_IDA), do_veiculo[0])
        if len(ida.rota.trajeto) < 2:
            continue
        for ordem in range(1, TOTAL_PARADAS):
            ponto = _ponto(ida.rota.trajeto, (ordem - 1) / (TOTAL_PARADAS - 1))
            rua, regiao = geocodificar(*ponto)
            bairro = bairro or regiao
            # Ruas podem se repetir: quem distingue os pontos é o número na viagem.
            pontos.append((ponto, rua or f'Parada {ordem}'))
        pontos.append((tuple(ida.rota.trajeto[-1]), 'Escola'))
        linha = f'Linha {indice + 1:02d} {bairro}'.strip()

        for programacao in do_veiculo:
            rota = programacao.rota
            volta = rota.sentido == RotaPlanejada.SENTIDO_VOLTA
            rota.nome = linha[:120]
            rota.save(update_fields=['nome'])
            rota.paradas.all().delete()
            sequencia = list(reversed(pontos)) if volta else pontos
            ParadaRota.objects.bulk_create(
                ParadaRota(rota=rota, ordem=ordem, nome=nome[:120],
                           latitude=_decimal(ponto[0]), longitude=_decimal(ponto[1]))
                for ordem, (ponto, nome) in enumerate(sequencia, 1)
            )
            minutos = 12 * 60 + 15 + indice * 4 if volta else 6 * 60 + 5 + indice * 4
            programacao.horario_saida = datetime.min.replace(hour=minutos // 60, minute=minutos % 60).time()
            programacao.duracao_minutos = max(22, round(_comprimento(rota.trajeto) / 1000 / 22 * 60) + 6)
            programacao.turno = 'tarde' if volta else 'manha'
            programacao.save(update_fields=['horario_saida', 'duracao_minutos', 'turno'])

    _vincular_alunos(programacoes, responsavel_email)
    gerar_historico(dias, agora)
    marcador.aplicado = True
    marcador.save(update_fields=['aplicado'])
    return True


def _vincular_alunos(programacoes, responsavel_email):
    alunos_por_veiculo = {}
    for programacao in programacoes:
        if programacao.veiculo_id not in alunos_por_veiculo:
            alunos_por_veiculo[programacao.veiculo_id] = list(
                programacao.veiculo.alunos_autorizados.filter(
                    deleted_at__isnull=True, is_aprovado=True,
                    responsavel__usuario__email__endswith='@example.test',
                ).order_by('pk')
            )
    # A conta de teste de responsável acompanha um aluno em cada uma das duas primeiras linhas.
    responsavel = Responsavel.objects.filter(usuario__email__iexact=responsavel_email).first()
    if responsavel:
        for alunos in list(alunos_por_veiculo.values())[:2]:
            if alunos:
                Aluno.objects.filter(pk=alunos[0].pk).update(responsavel=responsavel)

    vinculos = []
    for programacao in programacoes:
        paradas = {p.ordem: p for p in programacao.rota.paradas.all()}
        if len(paradas) < TOTAL_PARADAS:
            continue
        volta = programacao.rota.sentido == RotaPlanejada.SENTIDO_VOLTA
        for posicao_aluno, aluno in enumerate(alunos_por_veiculo[programacao.veiculo_id]):
            casa = 1 + posicao_aluno % (TOTAL_PARADAS - 1)
            embarque, desembarque = (1, TOTAL_PARADAS + 1 - casa) if volta else (casa, TOTAL_PARADAS)
            vinculos += [
                VinculoTransporte(aluno=aluno, programacao=programacao, dia_semana=dia,
                                  ponto_embarque=paradas[embarque], ponto_desembarque=paradas[desembarque])
                for dia in programacao.dias_semana
            ]
    VinculoTransporte.objects.bulk_create(vinculos, ignore_conflicts=True)


def limpar_historico(programacoes):
    veiculos = {p.veiculo_id for p in programacoes}
    viagens = Viagem.objects.filter(programacao__in=programacoes)
    OcorrenciaTransporte.objects.filter(viagem__in=viagens).delete()
    Rota.objects.filter(veiculo_id__in=veiculos, motorista__usuario__email__endswith='@example.test').delete()
    viagens.delete()


# Histórico -------------------------------------------------------------------

def _dias_letivos(hoje, quantidade):
    """Os últimos dias úteis, do mais recente para o mais antigo."""
    datas = []
    dia = hoje
    while len(datas) < quantidade:
        if dia.weekday() < 5:
            datas.append(dia)
        dia -= timedelta(days=1)
    return datas


def _vinculos(programacao, dia):
    # No fim de semana a demonstração continua com os alunos de sexta-feira.
    dia_semana = dia.weekday() if dia.weekday() < 5 else 4
    return list(VinculoTransporte.objects.filter(
        programacao=programacao, dia_semana=dia_semana, ativo=True,
    ).select_related('aluno', 'ponto_embarque', 'ponto_desembarque'))


# Alunos da família da apresentação: nunca faltam, para sempre haver o que acompanhar.
SEMPRE_PRESENTES = set()


def _faltou(aluno_id, dia):
    if aluno_id in SEMPRE_PRESENTES:
        return False
    return random.Random(f'falta-{aluno_id}-{dia}').random() < 0.07


def _eventos(rota, viagem, vinculos, duracao, ate, ja=frozenset()):
    """Embarques e desembarques que já deveriam ter acontecido."""
    novos = []
    for vinculo in vinculos:
        if _faltou(vinculo.aluno_id, viagem.data):
            continue
        for tipo, parada, atraso in (('embarque', vinculo.ponto_embarque, 8),
                                     ('desembarque', vinculo.ponto_desembarque, 12)):
            segundos = chegada_na_parada(parada.ordem, duracao) + atraso + vinculo.aluno_id % 20
            if segundos <= ate and (vinculo.aluno_id, tipo) not in ja:
                novos.append(Evento(
                    rota=rota, viagem=viagem, aluno=vinculo.aluno, tipo=tipo, autorizado=True,
                    data_hora=rota.inicio + timedelta(seconds=segundos),
                    parada_prevista=parada, parada_detectada=parada,
                    latitude_detectada=parada.latitude, longitude_detectada=parada.longitude,
                ))
    return novos


def _pontos(rota, trajeto, duracao, de, ate, passo=30, desvio=None):
    sorteio = random.Random(f'gps-{rota.pk}-{de}')
    instantes = list(range(int(de), int(ate) + 1, passo))
    if instantes and instantes[-1] != int(ate):
        instantes.append(int(ate))
    return [
        Localizacao(
            rota=rota, timestamp=rota.inicio + timedelta(seconds=segundos),
            latitude=_decimal(lat + sorteio.uniform(-3e-5, 3e-5)),
            longitude=_decimal(lon + sorteio.uniform(-3e-5, 3e-5)),
        )
        for segundos in instantes
        for lat, lon in [posicao(trajeto, segundos, duracao, desvio)]
    ]


def _ocorrencia_de_desvio(rota, viagem, trajeto, pontos, justificativa='', motorista=None):
    """Registra o desvio como o sistema faria: na terceira posição seguida fora do corredor."""
    seguidas = 0
    for ponto in sorted(pontos, key=lambda item: item.timestamp):
        distancia = distancia_ate_trajeto(float(ponto.latitude), float(ponto.longitude), trajeto) or 0
        seguidas = seguidas + 1 if distancia > TOLERANCIA_DESVIO_METROS else 0
        if seguidas == 3:
            return OcorrenciaTransporte.objects.create(
                viagem=viagem, tipo=OcorrenciaTransporte.TIPO_DESVIO,
                latitude=ponto.latitude, longitude=ponto.longitude,
                alerta_instituicao=True, instituicao_vista=bool(justificativa), criada_em=ponto.timestamp,
                justificativa=justificativa, justificada_por=motorista if justificativa else None,
                justificada_em=ponto.timestamp + timedelta(minutes=12) if justificativa else None,
            )
    return None


@transaction.atomic
def gerar_historico(dias=1, agora=None):
    """Cria as viagens já encerradas dos últimos dias letivos que ainda não existem."""
    agora = agora or timezone.now()
    hoje = timezone.localtime(agora).date()
    programacoes = list(programacoes_demo())
    datas = _dias_letivos(hoje, dias)
    # As linhas da tarde e da noite não têm passado: antes delas, os alunos iam de manhã.
    inicio_da_linha = dict(ProgramacaoTransporte.objects.filter(
        pk__in=turnos.programacoes_novas()).values_list('pk', 'criada_em'))

    # Viagens já executadas, ou canceladas por alguém, não são reescritas.
    existentes = set(Viagem.objects.filter(
        Q(execucao__isnull=False) | Q(status=Viagem.STATUS_CANCELADA),
        programacao__in=programacoes, data__in=datas, extra=False,
    ).values_list('programacao_id', 'data'))
    instituicao = Instituicao.objects.select_related('usuario').first()
    pontos, eventos, criadas = [], [], 0

    with datas_livres():
        for data in reversed(datas):
            for programacao in programacoes:
                trajeto = programacao.rota.trajeto
                saida = timezone.make_aware(datetime.combine(data, programacao.horario_saida))
                sorteio = random.Random(f'viagem-{programacao.pk}-{data}')
                duracao = programacao.duracao_minutos * 60 + sorteio.randint(-150, 240)
                inicio = saida + timedelta(seconds=sorteio.randint(-60, 360))
                if (programacao.pk in inicio_da_linha and saida < inicio_da_linha[programacao.pk]) or (
                        len(trajeto) < 2 or data.weekday() not in programacao.dias_semana
                        or (programacao.pk, data) in existentes
                        or inicio + timedelta(seconds=duracao) > agora):
                    continue
                cancelada = sorteio.random() < 0.015
                viagem, _ = Viagem.objects.update_or_create(
                    programacao=programacao, data=data, extra=False,
                    defaults={
                        'horario_saida': programacao.horario_saida,
                        'status': Viagem.STATUS_CANCELADA if cancelada else Viagem.STATUS_CONCLUIDA,
                        'motivo_cancelamento': sorteio.choice(CANCELAMENTOS) if cancelada else '',
                        'criada_em': saida - timedelta(days=3),
                    },
                )
                criadas += 1
                if cancelada:
                    continue
                revisada = sorteio.random() < 0.012 and instituicao
                rota = Rota.objects.create(
                    veiculo=programacao.veiculo, motorista=programacao.motorista, viagem=viagem,
                    inicio=inicio, fim=inicio + timedelta(seconds=duracao), ativa=False,
                    instituicao_notificacao_vista=True, instituicao_ciente_encerramento=True,
                    interrompida=bool(revisada),
                    interrompida_em=inicio + timedelta(seconds=duracao / 2) if revisada else None,
                    resolvida_por=instituicao.usuario if revisada else None,
                    resolvida_em=inicio + timedelta(seconds=duracao) if revisada else None,
                    observacao_resolucao='Celular do motorista descarregou. Contato feito e alunos entregues.' if revisada else '',
                    responsaveis_notificados_revisao=True,
                )
                vinculos = _vinculos(programacao, data)
                # Na interrompida nada é registrado depois que o sinal se perde.
                gravado = duracao // 2 if revisada else duracao
                desvio = None if revisada or random.Random(f'desvio-{programacao.pk}-{data}').random() >= 0.012 \
                    else desvio_da_rota(programacao.rota, calcular=False)
                pontos_rota = _pontos(rota, trajeto, duracao, 0, gravado, PASSO_DESVIO if desvio else 30, desvio)
                pontos += pontos_rota
                eventos += _eventos(rota, viagem, vinculos, duracao, gravado if revisada else duracao + 60)
                if desvio:
                    _ocorrencia_de_desvio(rota, viagem, trajeto, pontos_rota,
                                          sorteio.choice(JUSTIFICATIVAS), programacao.motorista)
                if not revisada:
                    _anomalias(sorteio, rota, viagem, programacao, vinculos, duracao)

        Localizacao.objects.bulk_create(pontos, batch_size=2000)
        Evento.objects.bulk_create(eventos, batch_size=1000)
    return criadas


def _anomalias(sorteio, rota, viagem, programacao, vinculos, duracao):
    momento = rota.inicio + timedelta(seconds=duracao * sorteio.uniform(0.2, 0.8))
    chance = sorteio.random()
    if chance < 0.008:
        ocorrencia = _embarque_sem_reserva(rota, viagem, list(programacao.rota.paradas.order_by('ordem')), momento)
        if ocorrencia:
            OcorrenciaTransporte.objects.filter(pk=ocorrencia.pk).update(instituicao_vista=True)
    elif chance < 0.02 and vinculos:
        vinculo = sorteio.choice(vinculos)
        outra = programacao.rota.paradas.exclude(pk=vinculo.ponto_embarque_id).order_by('ordem').first()
        OcorrenciaTransporte.objects.create(
            viagem=viagem, aluno=vinculo.aluno, tipo=OcorrenciaTransporte.TIPO_EMBARQUE_DIVERGENTE,
            parada_prevista=vinculo.ponto_embarque, parada_detectada=outra,
            alerta_instituicao=True, instituicao_vista=True, criada_em=momento,
            justificativa='Responsável pediu o embarque em outro ponto.',
            justificada_por=programacao.motorista, justificada_em=momento + timedelta(minutes=8),
        )


def _embarque_sem_reserva(rota, viagem, paradas, momento, evitar=(), so=None):
    """Um aluno com reserva em outra viagem do mesmo sentido embarca nesta, como a câmera registraria.

    O aluno varia conforme a viagem, para não ser sempre o mesmo; ``evitar`` tira alunos já usados,
    e ``so`` limita a escolha a certos alunos.
    """
    sentido = viagem.programacao.rota.sentido
    reservados = VinculoTransporte.objects.filter(
        programacao_id=viagem.programacao_id, dia_semana=viagem.data.weekday(), ativo=True,
    ).values('aluno_id')
    vinculo = VinculoTransporte.objects.filter(
        dia_semana=viagem.data.weekday(), ativo=True, programacao__rota__sentido=sentido,
        aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
        # Só quem tem a viagem reservada já criada, para o card comparar as duas.
        programacao__viagens__data=viagem.data,
    ).exclude(programacao_id=viagem.programacao_id).exclude(aluno_id__in=reservados).exclude(
        aluno__in=Evento.objects.filter(rota=rota).values('aluno_id'),
    ).exclude(aluno_id__in=list(evitar)).select_related('aluno', 'ponto_embarque').order_by('pk').distinct()
    if so is not None:
        vinculo = vinculo.filter(aluno_id__in=list(so))
    candidatos = list(vinculo[:60])
    if not candidatos or not paradas:
        return None
    vinculo = candidatos[viagem.pk % len(candidatos)]
    reservada = Viagem.objects.filter(programacao_id=vinculo.programacao_id, data=viagem.data).order_by(
        'extra', 'horario_saida', 'pk',
    ).first()
    parada = paradas[min(1, len(paradas) - 1)]
    evento = Evento.objects.create(
        rota=rota, viagem=viagem, aluno=vinculo.aluno, tipo='embarque', autorizado=False,
        data_hora=momento, parada_detectada=parada,
        latitude_detectada=parada.latitude, longitude_detectada=parada.longitude,
    )
    return OcorrenciaTransporte.objects.create(
        viagem=viagem, evento=evento, aluno=vinculo.aluno, tipo=OcorrenciaTransporte.TIPO_SEM_RESERVA,
        viagem_reservada=reservada, parada_prevista=vinculo.ponto_embarque, parada_detectada=parada,
        latitude=parada.latitude, longitude=parada.longitude,
        alerta_instituicao=True, criada_em=momento,
    )


def garantir_desvios_realistas(consultar=consultar_osrm, por_vez=2):
    """Calcula aos poucos os desvios por ruas reais e troca os desvios antigos por dois deles.

    Os antigos eram um ponto solto ao lado do trajeto, com o GPS seguindo a linha normal.
    A cada chamada calcula no máximo ``por_vez`` trajetos (cada um consulta o OSRM algumas
    vezes), fora de transação, para não segurar a simulação; a troca é feita uma vez só.
    """
    programacoes = list(programacoes_demo())
    rotas = {p.rota_id: p.rota for p in programacoes if len(p.rota.trajeto) > 1}
    desvios, calculados = {}, 0
    for rota_id, rota in rotas.items():
        desvio = desvio_da_rota(rota, calcular=False)
        if not desvio and calculados < por_vez and not tentou_ha_pouco(rota):
            calculados += 1
            desvio = desvio_da_rota(rota, consultar)
        if desvio:
            desvios[rota_id] = desvio
    marcador, _ = ConfiguracaoFrota.objects.get_or_create(chave=CHAVE_DESVIOS)
    if marcador.aplicado or len(desvios) < 2:
        return 0
    with transaction.atomic(), datas_livres():
        OcorrenciaTransporte.objects.filter(
            tipo=OcorrenciaTransporte.TIPO_DESVIO, viagem__programacao__in=programacoes,
        ).exclude(viagem__execucao__ativa=True).delete()
        recentes = Rota.objects.filter(
            viagem__programacao__in=programacoes, viagem__programacao__rota_id__in=desvios,
            viagem__extra=False,  # as contínuas são apagadas no dia seguinte
            ativa=False, interrompida=False, inicio__isnull=False, fim__isnull=False,
        ).select_related('viagem__programacao__rota', 'viagem__programacao__motorista').order_by('-inicio', '-pk')
        escolhidas, usadas = [], set()
        for rota in recentes[:300]:
            rota_id = rota.viagem.programacao.rota_id
            if rota_id not in usadas:
                escolhidas.append(rota)
                usadas.add(rota_id)
            if len(escolhidas) == 2:
                break
        for indice, rota in enumerate(escolhidas):
            programacao = rota.viagem.programacao
            trajeto = programacao.rota.trajeto
            duracao = (rota.fim - rota.inicio).total_seconds()
            rota.coordenadas.all().delete()
            pontos = Localizacao.objects.bulk_create(
                _pontos(rota, trajeto, duracao, 0, duracao, PASSO_DESVIO, desvios[programacao.rota_id]),
            )
            # A mais recente fica pendente, para a apresentação; a outra já vem justificada.
            _ocorrencia_de_desvio(
                rota, rota.viagem, trajeto, pontos,
                JUSTIFICATIVAS[0] if indice else '', programacao.motorista,
            )
    if escolhidas:
        marcador.aplicado = True
        marcador.save(update_fields=['aplicado'])
    return len(escolhidas)


def garantir_embarques_sem_reserva(quantidade=3):
    """Cria, uma vez, embarques sem reserva em viagens recentes para a apresentação.

    O histórico gerado antes desse tipo existir não tem nenhum, e o sorteio diário é raro.
    Usa viagens já concluídas de trajetos diferentes; as duas mais recentes ficam pendentes.
    """
    marcador, _ = ConfiguracaoFrota.objects.get_or_create(chave=CHAVE_SEM_RESERVA)
    if marcador.aplicado:
        return 0
    programacoes = list(programacoes_demo())
    recentes = Rota.objects.filter(
        viagem__programacao__in=programacoes, viagem__extra=False,
        ativa=False, interrompida=False, inicio__isnull=False, fim__isnull=False,
    ).select_related('viagem__programacao__rota').order_by('-inicio', '-pk')
    criadas, usadas = [], set()
    with transaction.atomic(), datas_livres():
        for rota in recentes[:300]:
            viagem = rota.viagem
            if viagem.programacao.rota_id in usadas:
                continue
            paradas = list(viagem.programacao.rota.paradas.order_by('ordem'))
            momento = rota.inicio + (rota.fim - rota.inicio) * 0.25
            ocorrencia = _embarque_sem_reserva(rota, viagem, paradas, momento, evitar={o.aluno_id for o in criadas})
            if not ocorrencia:
                continue
            usadas.add(viagem.programacao.rota_id)
            criadas.append(ocorrencia)
            if len(criadas) == quantidade:
                break
        # A mais antiga já aparece como vista, para a lista ter os dois estados.
        if len(criadas) > 2:
            OcorrenciaTransporte.objects.filter(pk=criadas[-1].pk).update(instituicao_vista=True)
    if criadas:
        marcador.aplicado = True
        marcador.save(update_fields=['aplicado'])
    return len(criadas)


# Ao vivo ---------------------------------------------------------------------

def _rotas_vivas():
    return Rota.objects.filter(
        ativa=True, viagem__isnull=False, motorista__usuario__email__endswith='@example.test',
    ).exclude(
        motorista__usuario__email__iexact=apresentacao.email_motorista() or '-',
    ).select_related(
        'viagem__programacao__rota', 'viagem__programacao__veiculo', 'viagem__programacao__motorista',
    )


def _encerrar(rota, fim):
    Rota.objects.filter(pk=rota.pk).update(ativa=False, fim=fim)
    Viagem.objects.filter(pk=rota.viagem_id).update(status=Viagem.STATUS_CONCLUIDA)


def _completar(rota, programacao, duracao, percorrido):
    """Grava o resto do caminho, os embarques que faltavam e encerra no destino."""
    with datas_livres():
        Localizacao.objects.bulk_create(_pontos(
            rota, programacao.rota.trajeto, duracao, min(percorrido + 30, duracao), duracao,
        ))
        Evento.objects.bulk_create(_eventos(
            rota, rota.viagem, _vinculos(programacao, rota.viagem.data), duracao, duracao + 60,
            set(rota.eventos.values_list('aluno_id', 'tipo')),
        ))
    _encerrar(rota, rota.inicio + timedelta(seconds=duracao))


def _recolher_continua(rota, agora):
    """Uma viagem contínua só entra no histórico se chegou ao destino; senão é descartada."""
    programacao = rota.viagem.programacao
    duracao = programacao.duracao_minutos * 60
    ultimo = rota.coordenadas.order_by('-timestamp').values_list('timestamp', flat=True).first()
    if rota.inicio + timedelta(seconds=duracao) <= agora:
        _completar(rota, programacao, duracao, ((ultimo or rota.inicio) - rota.inicio).total_seconds())
        return
    viagem_id = rota.viagem_id
    OcorrenciaTransporte.objects.filter(viagem_id=viagem_id).delete()
    rota.delete()
    Viagem.objects.filter(pk=viagem_id).delete()


@transaction.atomic
def completar_percursos(agora=None):
    """Conserta viagens fictícias concluídas cujo GPS parou antes do destino."""
    agora = agora or timezone.now()
    ultima = Localizacao.objects.filter(rota_id=OuterRef('pk')).order_by('-timestamp')
    rotas = Rota.objects.filter(
        ativa=False, interrompida=False, viagem__status=Viagem.STATUS_CONCLUIDA,
        motorista__usuario__email__endswith='@example.test', inicio__isnull=False, fim__isnull=False,
    ).exclude(  # estas terminaram longe do destino de propósito, com o motivo
        viagem__ocorrencias__tipo=OcorrenciaTransporte.TIPO_ENCERRADA_FORA,
    ).annotate(
        latitude_final=Subquery(ultima.values('latitude')[:1]),
        longitude_final=Subquery(ultima.values('longitude')[:1]),
        momento_final=Subquery(ultima.values('timestamp')[:1]),
    ).select_related('viagem__programacao__rota')
    completadas = 0
    for rota in rotas:
        programacao = rota.viagem.programacao
        trajeto = programacao.rota.trajeto
        if len(trajeto) < 2 or rota.momento_final is None:
            continue
        if _metros((float(rota.latitude_final), float(rota.longitude_final)), trajeto[-1]) <= 30:
            continue
        # A contínua interrompida teve o fim adiantado; vale a duração da programação.
        duracao = (programacao.duracao_minutos * 60 if rota.viagem.motivo_extra == MARCA
                   else int((rota.fim - rota.inicio).total_seconds()))
        if rota.inicio + timedelta(seconds=duracao) > agora:
            continue
        _completar(rota, programacao, duracao, (rota.momento_final - rota.inicio).total_seconds())
        completadas += 1
    return completadas


@transaction.atomic
def recolher(agora=None):
    """Tira os ônibus da rua quando ninguém está usando ou após uma parada do servidor.

    A viagem programada volta a "programada": ela recomeça se alguém entrar ainda no
    horário, ou entra depois no histórico como concluída. A contínua é encerrada.
    """
    agora = agora or timezone.now()
    for rota in _rotas_vivas().filter(interrompida=False):
        if rota.viagem.extra:
            _recolher_continua(rota, agora)
        else:
            Viagem.objects.filter(pk=rota.viagem_id).update(status=Viagem.STATUS_PROGRAMADA)
            rota.delete()


def _iniciar_extra(programacao, agora, avanco):
    inicio = agora - timedelta(seconds=programacao.duracao_minutos * 60 * avanco)
    local = timezone.localtime(inicio)
    viagem = Viagem.objects.create(
        programacao=programacao, data=local.date(), horario_saida=local.time().replace(second=0, microsecond=0),
        status=Viagem.STATUS_EM_ANDAMENTO, extra=True, motivo_extra=MARCA,
    )
    return _executar(viagem, programacao, inicio, agora)


def _executar(viagem, programacao, inicio, agora):
    """Coloca a viagem na rua, já com o caminho percorrido desde a saída."""
    duracao = programacao.duracao_minutos * 60
    percorrido = max((agora - inicio).total_seconds(), 0)
    # Se a viagem do dia foi passada a outro ônibus ou motorista, a simulação usa esses.
    rota = Rota.objects.create(
        veiculo=viagem.veiculo_efetivo, motorista=viagem.motorista_efetivo, viagem=viagem,
        inicio=inicio, ativa=True,
    )
    with datas_livres():
        Localizacao.objects.bulk_create(_pontos(rota, programacao.rota.trajeto, duracao, 0, percorrido, 20))
        Evento.objects.bulk_create(_eventos(
            rota, viagem, _vinculos(programacao, viagem.data), duracao, percorrido,
        ))
    return rota


def _iniciar_programadas(programacoes, agora):
    """Começa, no horário, as viagens das programações do dia."""
    hoje = timezone.localtime(agora).date()
    for programacao in programacoes:
        if hoje.weekday() not in programacao.dias_semana or len(programacao.rota.trajeto) < 2:
            continue
        viagem = Viagem.objects.filter(programacao=programacao, data=hoje, extra=False).first()
        # Vale o horário, o ônibus e o motorista da viagem do dia, que podem ter sido trocados.
        saida = timezone.make_aware(datetime.combine(hoje, viagem.horario_saida if viagem else programacao.horario_saida))
        fim = saida + timedelta(minutes=programacao.duracao_minutos)
        if not saida <= agora < fim:
            continue
        if viagem and (viagem.status != Viagem.STATUS_PROGRAMADA or Rota.objects.filter(viagem=viagem).exists()):
            continue
        veiculo_id = viagem.veiculo_efetivo_id if viagem else programacao.veiculo_id
        motorista_id = viagem.motorista_efetivo_id if viagem else programacao.motorista_id
        ocupadas = Rota.objects.filter(
            Q(veiculo_id=veiculo_id) | Q(motorista_id=motorista_id), ativa=True,
        ).select_related('viagem')
        # A viagem programada tem preferência sobre uma contínua; outra ocupação é respeitada.
        if any(not r.viagem or r.viagem.motivo_extra != MARCA for r in ocupadas):
            continue
        for rota in ocupadas:
            _recolher_continua(rota, agora)
        if not viagem:
            viagem = Viagem.objects.create(
                programacao=programacao, data=hoje, horario_saida=programacao.horario_saida,
            )
        Viagem.objects.filter(pk=viagem.pk).update(status=Viagem.STATUS_EM_ANDAMENTO)
        _executar(viagem, programacao, saida, agora)


def _revisao_pendente(agora):
    """Há revisão em aberto, ou uma resolvida há pouco que ainda não deve ser substituída."""
    demo = Rota.objects.filter(motorista__usuario__email__endswith='@example.test')
    return (demo.filter(ativa=True, interrompida=True).exists()
            or demo.filter(viagem__motivo_extra=MARCA_REVISAO, resolvida_em__gte=agora - REVISAO_ESPERA).exists())


def _iniciar_revisao(agora, programacoes, responsavel_email=''):
    """Põe no ar uma rota interrompida, com os filhos do responsável de teste a bordo.

    Deixa também avisos ainda não vistos (desvio, ponto divergente e embarque sem
    reserva) para mostrar o ciclo das notificações.
    """
    ocupadas = Rota.objects.filter(ativa=True)
    veiculos = set(ocupadas.values_list('veiculo_id', flat=True))
    motoristas = set(ocupadas.values_list('motorista_id', flat=True))
    responsavel = (Responsavel.objects.filter(usuario__email__iexact=responsavel_email).first()
                   if responsavel_email else None)
    preferidos = set(Veiculo.objects.filter(alunos_autorizados__responsavel=responsavel)
                     .values_list('pk', flat=True)) if responsavel else set()
    dia_semana = timezone.localtime(agora).date().weekday()
    # O motorista da apresentação fica fora: a tela dele mostra a viagem ao vivo, não uma interrompida.
    da_apresentacao = apresentacao.motorista_da_apresentacao()
    livres = sorted(
        (p for p in programacoes if p.veiculo_id not in veiculos and p.motorista_id not in motoristas
         and len(p.rota.trajeto) > 1 and not (da_apresentacao and p.motorista_id == da_apresentacao.pk)),
        key=lambda p: (p.veiculo_id not in preferidos, dia_semana not in p.dias_semana, p.pk),
    )
    if not livres:
        return None
    programacao = livres[0]
    trajeto = programacao.rota.trajeto
    duracao = programacao.duracao_minutos * 60
    parado = min(14 * 60, duracao * 0.6)  # onde o ônibus ficou quando o sinal sumiu
    inicio = agora - REVISAO_SEM_SINAL - timedelta(seconds=parado)
    local = timezone.localtime(inicio)
    viagem = Viagem.objects.create(
        programacao=programacao, data=local.date(),
        horario_saida=local.time().replace(second=0, microsecond=0),
        status=Viagem.STATUS_EM_ANDAMENTO, extra=True, motivo_extra=MARCA_REVISAO,
    )
    rota = Rota.objects.create(
        veiculo=programacao.veiculo, motorista=programacao.motorista, viagem=viagem, inicio=inicio,
        ativa=True, interrompida=True, interrompida_em=agora - timedelta(minutes=1),
    )
    paradas = list(programacao.rota.paradas.order_by('ordem'))
    filhos = list(programacao.veiculo.alunos_autorizados.filter(
        responsavel=responsavel, is_aprovado=True, deleted_at__isnull=True,
    )) if responsavel else []
    momento = lambda fracao: inicio + timedelta(seconds=parado * fracao)  # noqa: E731
    with datas_livres():
        desvio = desvio_da_rota(programacao.rota, calcular=False)
        pontos_rota = Localizacao.objects.bulk_create(
            _pontos(rota, trajeto, duracao, 0, parado, PASSO_DESVIO if desvio else 20, desvio),
        )
        vinculos = [v for v in _vinculos(programacao, viagem.data)
                    if v.aluno in filhos or not _faltou(v.aluno_id, viagem.data)]
        Evento.objects.bulk_create(_eventos(rota, viagem, vinculos, duracao, parado + 1))
        a_bordo = set(rota.eventos.filter(tipo='embarque').values_list('aluno_id', flat=True))
        if paradas:
            Evento.objects.bulk_create(
                Evento(rota=rota, viagem=viagem, aluno=filho, tipo='embarque', autorizado=True,
                       data_hora=inicio + timedelta(seconds=10), parada_prevista=paradas[0],
                       parada_detectada=paradas[0], latitude_detectada=paradas[0].latitude,
                       longitude_detectada=paradas[0].longitude)
                for filho in filhos if filho.pk not in a_bordo
            )
        embarque = (rota.eventos.filter(tipo='embarque', aluno__in=filhos).first()
                    or rota.eventos.filter(tipo='embarque').first())
        if desvio:
            _ocorrencia_de_desvio(rota, viagem, trajeto, pontos_rota)
        if embarque and len(paradas) > 1:
            outra = paradas[1] if embarque.parada_prevista_id == paradas[0].pk else paradas[0]
            Evento.objects.filter(pk=embarque.pk).update(
                parada_detectada=outra, latitude_detectada=outra.latitude, longitude_detectada=outra.longitude,
            )
            OcorrenciaTransporte.objects.create(
                viagem=viagem, evento=embarque, aluno=embarque.aluno,
                tipo=OcorrenciaTransporte.TIPO_EMBARQUE_DIVERGENTE,
                parada_prevista=embarque.parada_prevista, parada_detectada=outra,
                latitude=outra.latitude, longitude=outra.longitude,
                alerta_instituicao=True, criada_em=momento(0.3),
            )
        _embarque_sem_reserva(rota, viagem, paradas, momento(0.4))
    return rota


def soltar_motorista_da_apresentacao(agora):
    """Encerra a viagem que a simulação fazia pelo motorista da apresentação.

    A viagem que ele mesmo começou (sem GPS ainda, ou com o do celular) fica como está.
    """
    motorista = apresentacao.motorista_da_apresentacao()
    if not motorista:
        return 0
    soltas = 0
    for rota in Rota.objects.filter(
        motorista=motorista, ativa=True, interrompida=False, viagem__isnull=False,
    ).select_related('viagem__programacao__rota'):
        pontos = rota.coordenadas.all()
        if not pontos.exists() or pontos.filter(do_aparelho=True).exists():
            continue
        if rota.viagem.motivo_extra == MARCA:
            _recolher_continua(rota, agora)
        else:
            programacao = rota.viagem.programacao
            ultimo = pontos.order_by('-timestamp').values_list('timestamp', flat=True).first()
            _completar(rota, programacao, programacao.duracao_minutos * 60, (ultimo - rota.inicio).total_seconds())
        soltas += 1
    return soltas


@transaction.atomic
def avancar(agora=None, sorteio=random, responsavel_email=''):
    """Um passo: inicia as programadas, move os ônibus e mantém um mínimo de rotas no ar."""
    agora = agora or timezone.now()
    SEMPRE_PRESENTES.clear()
    SEMPRE_PRESENTES.update(apresentacao.filhos_da_apresentacao())
    soltar_motorista_da_apresentacao(agora)
    programacoes = list(programacoes_demo())
    _iniciar_programadas(programacoes, agora)
    # As contínuas e a interrompida usam só as linhas da manhã, com mais alunos a bordo.
    novas = set(turnos.programacoes_novas())
    programacoes = [p for p in programacoes if p.pk not in novas]
    if not _revisao_pendente(agora):
        _iniciar_revisao(agora, programacoes, responsavel_email)
    vivas = 0
    # Viagem cujo motorista está mandando o GPS do próprio celular fica com ele: a simulação não a
    # move nem cria embarques. Se o celular parar de mandar, a simulação retoma.
    no_aparelho = set(Localizacao.objects.filter(
        do_aparelho=True, timestamp__gte=agora - GPS_DO_APARELHO, rota__ativa=True,
    ).values_list('rota_id', flat=True))
    for rota in _rotas_vivas().filter(interrompida=False):
        if rota.pk in no_aparelho:
            vivas += 1
            continue
        programacao = rota.viagem.programacao
        duracao = programacao.duracao_minutos * 60
        segundos = (agora - rota.inicio).total_seconds()
        lat, lon = posicao(programacao.rota.trajeto, segundos, duracao)
        with datas_livres():
            Localizacao.objects.create(
                rota=rota, timestamp=agora, latitude=_decimal(lat), longitude=_decimal(lon),
            )
            ja = set(rota.eventos.values_list('aluno_id', 'tipo'))
            Evento.objects.bulk_create(_eventos(
                rota, rota.viagem, _vinculos(programacao, rota.viagem.data), duracao, segundos, ja,
            ))
        # Encerra logo depois do último desembarque no destino (até 31 s após a chegada), para a
        # situação mudar assim que o ônibus termina o trajeto.
        apresentacao.ocorrencia_ao_vivo(rota, segundos, duracao)
        if segundos >= duracao + ESPERA_NO_DESTINO:
            _encerrar(rota, agora)
        else:
            vivas += 1

    ocupados = set(Rota.objects.filter(ativa=True).values_list('veiculo_id', flat=True))
    motoristas = set(Rota.objects.filter(ativa=True).values_list('motorista_id', flat=True))
    livres = [
        p for p in programacoes
        if p.veiculo_id not in ocupados and p.motorista_id not in motoristas and len(p.rota.trajeto) > 1
    ]
    sorteio.shuffle(livres)
    # As linhas dos filhos da conta de teste têm prioridade, para ela sempre ter o que acompanhar.
    preferidos = set(Veiculo.objects.filter(
        alunos_autorizados__responsavel__usuario__email__iexact=responsavel_email,
    ).values_list('pk', flat=True)) if responsavel_email else set()
    livres.sort(key=lambda p: p.veiculo_id not in preferidos)
    # Ao ligar, as rotas começam em pontos diferentes do caminho.
    avancos = [0.15, 0.4, 0.6, 0.75] if not vivas else [0] * ROTAS_AO_VIVO
    for programacao in livres:
        if vivas >= ROTAS_AO_VIVO:
            break
        if programacao.veiculo_id in ocupados or programacao.motorista_id in motoristas:
            continue
        _iniciar_extra(programacao, agora, avancos[vivas % len(avancos)])
        ocupados.add(programacao.veiculo_id)
        motoristas.add(programacao.motorista_id)
        vivas += 1
    return vivas


def tamanho_banco_mb():
    if connection.vendor != 'postgresql':
        return 0
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_database_size(current_database())')
        return cursor.fetchone()[0] / 1024 / 1024


@transaction.atomic
def podar(agora=None):
    """Apaga o que passou da janela de histórico e as viagens contínuas com mais de um dia."""
    agora = agora or timezone.now()
    corte = _dias_letivos(timezone.localtime(agora).date(), DIAS_HISTORICO)[-1]
    programacoes = list(programacoes_demo())
    motoristas = {p.motorista_id for p in programacoes}

    continuas = Rota.objects.filter(
        Q(ativa=False) | Q(interrompida=True),
        viagem__motivo_extra__in=(MARCA, MARCA_REVISAO), inicio__lt=agora - timedelta(days=1),
    )
    viagens_continuas = list(continuas.values_list('viagem_id', flat=True))
    continuas.delete()
    Viagem.objects.filter(pk__in=viagens_continuas).delete()

    antigas = Viagem.objects.filter(programacao__in=programacoes, data__lt=corte)
    OcorrenciaTransporte.objects.filter(viagem__in=antigas).delete()
    Rota.objects.filter(viagem__in=antigas).delete()
    Rota.objects.filter(
        viagem__isnull=True, ativa=False, motorista_id__in=motoristas,
        inicio__lt=timezone.make_aware(datetime.combine(corte, datetime.min.time())),
    ).delete()
    antigas.delete()


def justificar_ocorrencias_pendentes(agora=None):
    """Na demonstração, o motorista justifica toda ocorrência que a instituição ainda vai analisar.

    A ocorrência continua pendente para a instituição; só ganha o texto do motorista, como no
    fluxo real em que ele justifica pelo próprio painel.
    """
    agora = agora or timezone.now()
    pendentes = OcorrenciaTransporte.objects.filter(
        alerta_instituicao=True, justificativa='', criada_em__lte=agora - JUSTIFICA_APOS,
        viagem__programacao__motorista__usuario__email__endswith='@example.test',
    ).select_related('viagem__programacao', 'viagem__motorista')
    # As recentes do motorista da apresentação esperam por ele, para justificar ao vivo.
    da_apresentacao = apresentacao.motorista_da_apresentacao()
    if da_apresentacao:
        pendentes = pendentes.exclude(
            Q(viagem__motorista=da_apresentacao)
            | Q(viagem__motorista__isnull=True, viagem__programacao__motorista=da_apresentacao),
            criada_em__gte=agora - timedelta(days=3),
        )
    justificadas = 0
    for ocorrencia in pendentes:
        textos = JUSTIFICATIVAS_POR_TIPO.get(ocorrencia.tipo)
        if not textos:
            continue
        OcorrenciaTransporte.objects.filter(pk=ocorrencia.pk, justificativa='').update(
            justificativa=textos[ocorrencia.pk % len(textos)],
            justificada_por=ocorrencia.viagem.motorista_efetivo,
            justificada_em=ocorrencia.criada_em + JUSTIFICA_APOS,
        )
        justificadas += 1
    return justificadas


def manutencao(agora=None):
    """Mantém o histórico na janela atual: apaga o antigo e completa o que falta."""
    agora = agora or timezone.now()
    turnos.povoar()
    podar(agora)
    completar_percursos(agora)
    gerar_historico(DIAS_HISTORICO, agora)
    justificar_ocorrencias_pendentes(agora)
    apresentacao.garantir(agora)
