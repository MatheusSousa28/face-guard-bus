"""Mudança do local da escola: refaz só o trecho que encosta nela em cada trajeto."""

import math

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import LocalEscola, ParadaRota, Rota, RotaPlanejada
from .pedidos import MESMO_PONTO_METROS, distancia_metros

# Tolerância para aceitar o caminho calculado no navegador: as pontas precisam bater com as paradas.
FOLGA_PONTAS_METROS = 60


def _ponta(rota, paradas):
    """A parada da escola no trajeto e a vizinha dela (a penúltima da ida, a segunda da volta)."""
    if rota.sentido == RotaPlanejada.SENTIDO_IDA:
        return paradas[-1], paradas[-2]
    return paradas[0], paradas[1]


def trajetos_da_escola(local):
    """Trajetos que encostam no local atual da escola e os que não encostam (ficam como estão)."""
    mudam, fora = [], []
    if local is None:
        return mudam, fora
    for rota in RotaPlanejada.objects.prefetch_related('paradas').order_by('nome', 'sentido', 'pk'):
        paradas = list(rota.paradas.all())
        if len(paradas) < 2:
            continue
        escola, vizinha = _ponta(rota, paradas)
        perto = distancia_metros((float(escola.latitude), float(escola.longitude)), (local['lat'], local['lng'])) <= MESMO_PONTO_METROS
        (mudam if perto else fora).append({'rota': rota, 'paradas': paradas, 'escola': escola, 'vizinha': vizinha})
    return mudam, fora


def indices_das_paradas(trajeto, paradas):
    """Índice do ponto do percurso mais perto de cada parada, sempre andando para a frente."""
    indices, inicio = [], 0
    for n, parada in enumerate(paradas):
        if n == 0:
            indices.append(0)
            continue
        if n == len(paradas) - 1:
            indices.append(len(trajeto) - 1)
            continue
        alvo = (float(parada.latitude), float(parada.longitude))
        melhor = min(range(inicio, len(trajeto)), key=lambda i: distancia_metros(tuple(trajeto[i]), alvo))
        indices.append(melhor)
        inicio = melhor
    return indices


def trecho_atual(item):
    """O pedaço do percurso entre a vizinha e a escola, para comparar antes e depois."""
    rota, paradas = item['rota'], item['paradas']
    trajeto = rota.trajeto or [[float(p.latitude), float(p.longitude)] for p in paradas]
    indices = indices_das_paradas(trajeto, paradas)
    if rota.sentido == RotaPlanejada.SENTIDO_IDA:
        return trajeto[indices[-2]:]
    return trajeto[:indices[1] + 1]


def _caminho_valido(caminho, de, ate):
    try:
        pontos = [[float(lat), float(lng)] for lat, lng in caminho]
    except (TypeError, ValueError):
        return None
    if not 2 <= len(pontos) <= 3000 or not all(
        math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180 for lat, lng in pontos
    ):
        return None
    if distancia_metros(tuple(pontos[0]), de) > FOLGA_PONTAS_METROS or distancia_metros(tuple(pontos[-1]), ate) > FOLGA_PONTAS_METROS:
        return None
    return [list(de), *pontos[1:-1], list(ate)]


def novo_trajeto(item, nova, caminho):
    """Percurso com o trecho da escola trocado; sem caminho válido, o trecho vira linha reta."""
    rota, paradas = item['rota'], item['paradas']
    vizinha = (float(item['vizinha'].latitude), float(item['vizinha'].longitude))
    trajeto = rota.trajeto or [[float(p.latitude), float(p.longitude)] for p in paradas]
    indices = indices_das_paradas(trajeto, paradas)
    if rota.sentido == RotaPlanejada.SENTIDO_IDA:
        trecho = _caminho_valido(caminho, vizinha, nova) if caminho else None
        trecho = trecho or [list(vizinha), list(nova)]
        return trajeto[:indices[-2]] + trecho, len(trecho) > 2
    trecho = _caminho_valido(caminho, nova, vizinha) if caminho else None
    trecho = trecho or [list(nova), list(vizinha)]
    return trecho + trajeto[indices[1] + 1:], len(trecho) > 2


@transaction.atomic
def mover_escola(nome, latitude, longitude, caminhos):
    """Grava o novo local e refaz o trecho da escola de cada trajeto que encosta nela.

    ``caminhos`` traz, por id de trajeto, o caminho pelas ruas calculado no navegador.
    Bloqueado com viagem em andamento: o ônibus na rua seguiria um percurso que mudou.
    """
    nome = (nome or '').strip()
    if not nome or len(nome) > 120:
        raise ValidationError('Informe o nome da escola, com até 120 caracteres.')
    if not (math.isfinite(latitude) and math.isfinite(longitude) and -90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValidationError('Marque o local da escola no mapa.')
    if Rota.objects.filter(ativa=True).exists():
        raise ValidationError('Há viagem em andamento. Mude o local da escola quando nenhum ônibus estiver na rua.')
    registro = LocalEscola.objects.select_for_update().filter(pk=1).first()
    atual = {'lat': float(registro.latitude), 'lng': float(registro.longitude)} if registro else None
    mudam, _ = trajetos_da_escola(atual)
    nova = (round(latitude, 6), round(longitude, 6))
    if atual and distancia_metros((atual['lat'], atual['lng']), nova) < 1:
        # Só o nome mudou: os percursos ficam como estão.
        ParadaRota.objects.filter(pk__in=[item['escola'].pk for item in mudam]).update(nome=nome)
        LocalEscola(nome=nome, latitude=registro.latitude, longitude=registro.longitude).save()
        return {'trajetos': 0, 'pelas_ruas': 0, 'so_nome': True}
    pelas_ruas = 0
    for item in mudam:
        rota = item['rota']
        trajeto, seguiu_ruas = novo_trajeto(item, nova, caminhos.get(str(rota.pk)))
        pelas_ruas += seguiu_ruas
        ParadaRota.objects.filter(pk=item['escola'].pk).update(nome=nome, latitude=nova[0], longitude=nova[1])
        RotaPlanejada.objects.filter(pk=rota.pk).update(trajeto=trajeto)
    LocalEscola(nome=nome, latitude=nova[0], longitude=nova[1]).save()
    return {'trajetos': len(mudam), 'pelas_ruas': pelas_ruas, 'so_nome': False}


@transaction.atomic
def renomear_escola(nome):
    """Troca só o nome, no registro e na parada da escola de cada trajeto. Os percursos não mudam."""
    nome = ' '.join((nome or '').split())
    if not nome or len(nome) > 120:
        raise ValidationError('Informe o nome da escola, com até 120 caracteres.')
    registro = LocalEscola.objects.select_for_update().filter(pk=1).first()
    if registro is None or registro.nome == nome:
        return
    mudam, _ = trajetos_da_escola({'lat': float(registro.latitude), 'lng': float(registro.longitude)})
    ParadaRota.objects.filter(pk__in=[item['escola'].pk for item in mudam]).update(nome=nome)
    registro.nome = nome
    registro.save()
