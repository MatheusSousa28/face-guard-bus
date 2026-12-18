"""Desvios de rota da demonstração, traçados por ruas reais.

O ônibus sai do trajeto num ponto, segue por outras ruas (o caminho vem do OSRM, o mesmo
serviço que traçou as linhas) e volta ao trajeto mais adiante. O caminho calculado fica
guardado em ConfiguracaoFrota, então a internet só é usada uma vez por trajeto.
"""

import json
import time as relogio
import urllib.error
import urllib.request
from math import asin, atan2, cos, degrees, radians, sin, sqrt

from django.utils import timezone

from .models import ConfiguracaoFrota
from .services import TOLERANCIA_DESVIO_METROS, distancia_ate_trajeto

OSRM = 'https://routing.openstreetmap.de/routed-car/route/v1/driving/'
# Trechos do trajeto, em fração do comprimento, onde o desvio pode acontecer.
JANELAS = ((0.30, 0.50), (0.45, 0.65), (0.20, 0.40), (0.55, 0.75))
AFASTAMENTOS = (300, 450)  # metros, para os dois lados do trajeto
NOVA_TENTATIVA_APOS = 86400  # segundos, quando o serviço falha ou não acha um desvio bom


def _metros(a, b):
    lat1, lat2 = radians(a[0]), radians(b[0])
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin(radians(b[1] - a[1]) / 2) ** 2
    return 2 * 6371000 * asin(sqrt(h))


def _acumulado(trajeto):
    total, distancias = 0.0, [0.0]
    for a, b in zip(trajeto, trajeto[1:]):
        total += _metros(a, b)
        distancias.append(total)
    return distancias


def consultar_osrm(pontos):
    """Caminho de carro pelas ruas passando pelos pontos, ou None se o serviço falhar."""
    coordenadas = ';'.join(f'{lon:.6f},{lat:.6f}' for lat, lon in pontos)
    pedido = urllib.request.Request(
        f'{OSRM}{coordenadas}?overview=full&geometries=geojson&steps=false',
        headers={'User-Agent': 'FaceGuardBusDemo/1.0'},
    )
    try:
        with urllib.request.urlopen(pedido, timeout=20) as resposta:
            dados = json.loads(resposta.read())
    except (urllib.error.URLError, OSError, ValueError):
        return None
    finally:
        relogio.sleep(1.0)  # uso educado do serviço público
    if dados.get('code') != 'Ok' or not dados.get('routes'):
        return None
    return [[lat, lon] for lon, lat in dados['routes'][0]['geometry']['coordinates']]


def _rumo(a, b):
    dy = b[0] - a[0]
    dx = (b[1] - a[1]) * cos(radians(a[0]))
    return degrees(atan2(dx, dy)) % 360


def _vai_e_volta(caminho):
    """Verdadeiro se o caminho volta pela mesma rua ou faz retorno (meia-volta em pouco espaço)."""
    for i, ponto in enumerate(caminho):
        for outro in caminho[i + 8:]:
            if _metros(ponto, outro) < 12:
                return True
    trechos, andado = [], 0.0
    for a, b in zip(caminho, caminho[1:]):
        comprimento = _metros(a, b)
        if comprimento >= 5:
            trechos.append((andado, andado + comprimento, _rumo(a, b)))
        andado += comprimento
    # Meia-volta: um trecho em sentido oposto começa a menos de 80 m do fim de outro.
    for i, (_, fim, rumo) in enumerate(trechos):
        for inicio, _, outro in trechos[i + 1:]:
            if inicio - fim > 80:
                break
            if abs((outro - rumo + 180) % 360 - 180) > 150:
                return True
    return False


def _desvio_valido(trajeto, caminho, original):
    if not caminho or len(caminho) < 3 or _vai_e_volta(caminho):
        return False
    distancias = [distancia_ate_trajeto(lat, lon, trajeto) or 0 for lat, lon in caminho]
    if not 150 <= max(distancias) <= 900:
        return False
    comprimento = _acumulado(caminho)[-1]
    fora = sum(
        _metros(a, b) for (a, b), d in zip(zip(caminho, caminho[1:]), distancias[1:])
        if d > TOLERANCIA_DESVIO_METROS
    )
    # Um desvio de verdade: boa parte fora do corredor, sem dar uma volta enorme.
    return fora >= 0.35 * comprimento and comprimento <= 2.6 * original + 800


def calcular_desvio(trajeto, consultar=consultar_osrm):
    """Escolhe um trecho do trajeto e um caminho alternativo pelas ruas que volta a ele."""
    if not isinstance(trajeto, list) or len(trajeto) < 10:
        return None
    acumulado = _acumulado(trajeto)
    total = acumulado[-1]
    if total < 1500:
        return None

    def indice(fracao):
        alvo = total * fracao
        return next(i for i, d in enumerate(acumulado) if d >= alvo)

    for inicio, fim in JANELAS:
        de, ate = indice(inicio), indice(fim)
        if ate - de < 3:
            continue
        a, b = trajeto[de], trajeto[ate]
        meio = trajeto[indice((inicio + fim) / 2)]
        # Direção do trecho em metros, e a perpendicular a ela.
        dx = (b[1] - a[1]) * 111320 * cos(radians(meio[0]))
        dy = (b[0] - a[0]) * 110540
        norma = sqrt(dx * dx + dy * dy) or 1
        px, py = -dy / norma, dx / norma
        for afastamento in AFASTAMENTOS:
            for lado in (1, -1):
                via = (
                    meio[0] + lado * py * afastamento / 110540,
                    meio[1] + lado * px * afastamento / (111320 * cos(radians(meio[0]))),
                )
                caminho = consultar([a, via, b])
                if _desvio_valido(trajeto, caminho, acumulado[ate] - acumulado[de]):
                    return {'de': de, 'ate': ate, 'caminho': [[round(lat, 6), round(lon, 6)] for lat, lon in caminho]}
    return None


def _chave(rota):
    return f'desvio-rota-{rota.pk}'


def _confere(rota, dados):
    """O desvio guardado ainda serve se o trajeto não mudou desde o cálculo."""
    trajeto = rota.trajeto
    return (
        dados.get('pontos') == len(trajeto)
        and 0 <= dados.get('de', -1) < dados.get('ate', -1) < len(trajeto)
        and _metros(trajeto[dados['de']], dados['caminho'][0]) < 150
    )


def desvio_da_rota(rota, consultar=consultar_osrm, calcular=True):
    """Desvio guardado do trajeto; calcula e guarda se faltar (e calcular=True)."""
    registro = ConfiguracaoFrota.objects.filter(chave=_chave(rota)).first()
    dados = registro.dados if registro else {}
    if dados.get('caminho') and _confere(rota, dados):
        return dados
    if not calcular or tentou_ha_pouco(rota, dados):
        return None
    desvio = calcular_desvio(rota.trajeto, consultar)
    novo = {**desvio, 'pontos': len(rota.trajeto)} if desvio else {
        'falhou_em': timezone.now().timestamp(), 'pontos': len(rota.trajeto),
    }
    ConfiguracaoFrota.objects.update_or_create(chave=_chave(rota), defaults={'aplicado': bool(desvio), 'dados': novo})
    return novo if desvio else None


def tentou_ha_pouco(rota, dados=None):
    """Já tentou calcular para este trajeto e não conseguiu, há menos de NOVA_TENTATIVA_APOS."""
    if dados is None:
        registro = ConfiguracaoFrota.objects.filter(chave=_chave(rota)).first()
        dados = registro.dados if registro else {}
    return bool(
        dados.get('falhou_em') and dados.get('pontos') == len(rota.trajeto)
        and timezone.now().timestamp() - dados['falhou_em'] < NOVA_TENTATIVA_APOS
    )
