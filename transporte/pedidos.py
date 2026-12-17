"""Pedido de transporte do responsável e opções de linha para a instituição.

A escola não é cadastrada: é a última parada da ida e a primeira da volta.
"""

from collections import defaultdict
from math import cos, hypot, radians

from django.core.exceptions import ValidationError

from alunos.models import Aluno

from .models import ProgramacaoTransporte, VinculoTransporte

TURNOS_POR_ESTUDO = {
    'manha': {'ida': 'manha', 'volta': 'manha'},
    'tarde': {'ida': 'tarde', 'volta': 'tarde'},
    'noite': {'ida': 'noite', 'volta': 'noite'},
    'integral_manha_tarde': {'ida': 'manha', 'volta': 'tarde'},
    'integral_tarde_noite': {'ida': 'tarde', 'volta': 'noite'},
}
# Paradas de trajetos diferentes a esta distância são o mesmo ponto para a família.
MESMO_PONTO_METROS = 150


def programacoes_disponiveis():
    return ProgramacaoTransporte.objects.filter(
        ativa=True, rota__ativa=True, veiculo__ativo=True,
        motorista__usuario__is_aprovado=True, motorista__usuario__is_active=True,
    ).select_related('rota', 'veiculo').prefetch_related('rota__paradas').order_by('horario_saida', 'pk')


def _distancia(a, b):
    x = radians(b[1] - a[1]) * cos(radians((a[0] + b[0]) / 2))
    return 6_371_000 * hypot(x, radians(b[0] - a[0]))


def _ocupacao(programacoes):
    """Alunos por dia e trecho de cada programação, com uma única consulta."""
    reservas = defaultdict(list)
    for item in VinculoTransporte.objects.filter(
        programacao__in=programacoes, ativo=True,
        aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
    ).values_list('programacao_id', 'dia_semana', 'ponto_embarque__ordem', 'ponto_desembarque__ordem'):
        reservas[item[0], item[1]].append(item[2:])
    resultado = {}
    for programacao in programacoes:
        paradas = list(programacao.rota.paradas.all())
        resultado[programacao.pk] = {
            dia: [
                sum(sobe <= de.ordem and desce >= ate.ordem for sobe, desce in reservas[programacao.pk, dia])
                for de, ate in zip(paradas, paradas[1:])
            ]
            for dia in programacao.dias_semana
        }
    return resultado


def montar_opcoes(com_vagas=True):
    """Dados do montador de transporte. Sem vagas, não expõe ônibus nem lotação ao responsável."""
    programacoes = list(programacoes_disponiveis())
    ocupacao = _ocupacao(programacoes) if com_vagas else {}
    pontos, dados, trajetos = [], [], {}
    for programacao in programacoes:
        paradas = list(programacao.rota.paradas.all())
        if len(paradas) < 2:
            continue
        sentido = programacao.rota.sentido
        escola = paradas[-1] if sentido == 'ida' else paradas[0]
        itens = []
        for parada in paradas:
            posicao = (float(parada.latitude), float(parada.longitude))
            indice = None
            if parada.pk != escola.pk:
                indice = next((
                    i for i, ponto in enumerate(pontos)
                    if _distancia((ponto['lat'], ponto['lng']), posicao) <= MESMO_PONTO_METROS
                ), None)
                if indice is None:
                    indice = len(pontos)
                    pontos.append({'nome': parada.nome, 'lat': posicao[0], 'lng': posicao[1]})
            itens.append({
                'id': parada.pk, 'nome': parada.nome, 'ordem': parada.ordem, 'ponto': indice,
                'lat': posicao[0], 'lng': posicao[1],
            })
        # O desenho do trajeto vai uma vez por rota, mesmo com várias programações nela.
        trajetos.setdefault(programacao.rota.pk, {
            'nome': programacao.rota.nome, 'sentido': sentido,
            'caminho': programacao.rota.trajeto or [[p['lat'], p['lng']] for p in itens],
        })
        item = {
            'id': programacao.pk, 'sentido': sentido, 'turno': programacao.turno,
            'dias': programacao.dias_semana, 'paradas': itens, 'trajeto': programacao.rota.pk,
        }
        if com_vagas:
            item.update(
                rota=programacao.rota.nome, saida=programacao.horario_saida.strftime('%H:%M'),
                veiculo=programacao.veiculo.placa, capacidade=programacao.veiculo.capacidade,
                ocupacao=ocupacao[programacao.pk],
            )
        dados.append(item)
    return {'programacoes': dados, 'pontos': pontos, 'trajetos': trajetos}


def ler_pedido(dados):
    """Valida o pedido enviado pelo responsável. Devolve (turno de estudo, pedido)."""
    turno = dados.get('turno_estudo', '')
    if turno not in dict(Aluno.TURNOS_ESTUDO):
        raise ValidationError('Selecione o turno de estudo do aluno.')
    try:
        dias = sorted({int(dia) for dia in dados.getlist('dias')})
    except ValueError:
        dias = []
    if not dias or any(dia not in range(7) for dia in dias):
        raise ValidationError('Marque os dias em que o aluno vai usar o transporte.')
    pedido = {'dias': dias, 'ida': None, 'volta': None}
    for sentido in ('ida', 'volta'):
        escolhido = dados.get(f'ponto_{sentido}', '')
        if not escolhido:
            continue
        parada = next((
            parada
            for programacao in programacoes_disponiveis().filter(
                turno=TURNOS_POR_ESTUDO[turno][sentido], rota__sentido=sentido,
            )
            for parada in programacao.rota.paradas.all() if str(parada.pk) == escolhido
        ), None)
        if parada is None:
            raise ValidationError('Escolha um ponto que atenda o turno do aluno.')
        pedido[sentido] = {
            'nome': parada.nome, 'lat': float(parada.latitude), 'lng': float(parada.longitude),
        }
    if not pedido['ida'] and not pedido['volta']:
        raise ValidationError('Escolha o ponto do aluno para a ida, para a volta ou para as duas.')
    return turno, pedido
