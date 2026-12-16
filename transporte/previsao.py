"""Previsão de chegada do ônibus a partir do trajeto planejado e do histórico de GPS."""

import math
from datetime import timedelta

from django.utils import timezone

from .services import GPS_SEM_SINAL_APOS, TOLERANCIA_DESVIO_METROS

METROS_POR_GRAU = 111_320
# Recuo aceito entre duas leituras, para absorver a imprecisão do GPS.
FOLGA_PROGRESSO_METROS = 50
# Impede saltar para uma volta posterior quando o trajeto passa duas vezes na mesma rua.
JANELA_PROGRESSO_METROS = 1500
AMOSTRA_MINIMA_METROS = 500
AMOSTRA_MINIMA_SEGUNDOS = 180


def distancia_metros(lat_a, lon_a, lat_b, lon_b):
    escala_lon = METROS_POR_GRAU * math.cos(math.radians((lat_a + lat_b) / 2))
    return math.hypot((lat_b - lat_a) * METROS_POR_GRAU, (lon_b - lon_a) * escala_lon)


class Trajeto:
    """Percurso planejado, medido em metros desde o início."""

    def __init__(self, pontos):
        self.pontos = [(float(lat), float(lon)) for lat, lon in pontos]
        self.acumulado = [0.0]
        for inicio, fim in zip(self.pontos, self.pontos[1:]):
            self.acumulado.append(self.acumulado[-1] + distancia_metros(*inicio, *fim))
        self.comprimento = self.acumulado[-1]

    def projecoes(self, latitude, longitude):
        """Ponto mais próximo da coordenada em cada segmento do percurso."""
        escala_lon = METROS_POR_GRAU * math.cos(math.radians(latitude))
        resultado = []
        for indice, ((lat_a, lon_a), (lat_b, lon_b)) in enumerate(
            zip(self.pontos, self.pontos[1:])
        ):
            ax, ay = (lon_a - longitude) * escala_lon, (lat_a - latitude) * METROS_POR_GRAU
            dx, dy = (lon_b - lon_a) * escala_lon, (lat_b - lat_a) * METROS_POR_GRAU
            tamanho = dx * dx + dy * dy
            fracao = max(0, min(1, -(ax * dx + ay * dy) / tamanho)) if tamanho else 0
            segmento = self.acumulado[indice + 1] - self.acumulado[indice]
            resultado.append({
                'afastamento': math.hypot(ax + fracao * dx, ay + fracao * dy),
                'posicao': self.acumulado[indice] + fracao * segmento,
                'latitude': lat_a + fracao * (lat_b - lat_a),
                'longitude': lon_a + fracao * (lon_b - lon_a),
            })
        return resultado


def _mais_proxima(projecoes):
    # Afastamentos parecidos (faixas de 20 m) priorizam a primeira passagem.
    return min(projecoes, key=lambda item: (int(item['afastamento'] // 20), item['posicao']))


def calcular_progresso(trajeto, coordenadas):
    """Metros já percorridos, seguindo as leituras em ordem cronológica."""
    progresso = 0.0
    for latitude, longitude in coordenadas:
        proximas = [
            item for item in trajeto.projecoes(latitude, longitude)
            if item['afastamento'] <= TOLERANCIA_DESVIO_METROS
            and item['posicao'] >= progresso - FOLGA_PROGRESSO_METROS
        ]
        if not proximas:
            continue
        na_janela = [
            item for item in proximas
            if item['posicao'] <= progresso + JANELA_PROGRESSO_METROS
        ]
        escolhida = (
            _mais_proxima(na_janela) if na_janela
            else min(proximas, key=lambda item: item['posicao'])
        )
        progresso = max(progresso, escolhida['posicao'])
    return progresso


def calcular_velocidade(trajeto, duracao_minutos, progresso, segundos_decorridos):
    """Ritmo médio em m/s: o observado, limitado em torno do programado."""
    programada = trajeto.comprimento / (duracao_minutos * 60)
    if progresso < AMOSTRA_MINIMA_METROS or segundos_decorridos < AMOSTRA_MINIMA_SEGUNDOS:
        return programada
    return max(programada * 0.5, min(programada * 2, progresso / segundos_decorridos))


def posicionar_paradas(trajeto, paradas):
    anterior = 0.0
    resultado = []
    for parada in paradas:
        latitude, longitude = float(parada.latitude), float(parada.longitude)
        adiante = [
            item for item in trajeto.projecoes(latitude, longitude)
            if item['posicao'] >= anterior
        ]
        if adiante:
            anterior = _mais_proxima(adiante)['posicao']
        resultado.append({
            'id': parada.pk, 'nome': parada.nome, 'latitude': latitude, 'longitude': longitude,
            'posicao': anterior,
        })
    return resultado


def _indisponivel(motivo):
    return {'disponivel': False, 'motivo': motivo, 'fim': None, 'espera': None}


def _chegada(metros, velocidade, agora):
    segundos = max(0, metros) / velocidade
    return {
        'minutos': max(1, math.ceil(round(segundos) / 60)),
        'horario': timezone.localtime(agora + timedelta(seconds=segundos)).strftime('%H:%M'),
    }


def _calcular_espera(trajeto, paradas, progresso, velocidade, agora, latitude, longitude):
    projecoes = trajeto.projecoes(latitude, longitude)
    no_trajeto = [
        item for item in projecoes if item['afastamento'] <= TOLERANCIA_DESVIO_METROS
    ]
    adiante = [item for item in no_trajeto if item['posicao'] >= progresso - FOLGA_PROGRESSO_METROS]
    paradas_adiante = [
        item for item in paradas if item['posicao'] >= progresso - FOLGA_PROGRESSO_METROS
    ]

    def distancia_ate(item):
        return distancia_metros(latitude, longitude, item['latitude'], item['longitude'])

    parada = min(paradas_adiante, key=distancia_ate) if paradas_adiante else None

    situacao = 'no_trajeto' if adiante else 'ja_passou' if no_trajeto else 'fora_do_trajeto'
    # A espera é sempre num ponto de parada; o trajeto só serve quando não há nenhum adiante.
    if parada:
        destino, nome = parada, parada['nome']
    elif adiante:
        primeira_passagem = min(item['posicao'] for item in adiante)
        destino = _mais_proxima([
            item for item in adiante
            if item['posicao'] <= primeira_passagem + JANELA_PROGRESSO_METROS
        ])
        nome = 'Trecho do trajeto mais próximo de você'
    else:
        restantes = [item for item in projecoes if item['posicao'] >= progresso]
        if not restantes:
            return {'situacao': 'encerrado', 'destino': None, 'parada_proxima': None}
        destino = min(restantes, key=lambda item: item['afastamento'])
        nome = 'Ponto do trajeto que o ônibus ainda vai percorrer'

    return {
        'situacao': situacao,
        'destino': {
            'nome': nome,
            'latitude': destino['latitude'],
            'longitude': destino['longitude'],
            'distancia_metros': round(distancia_ate(destino)),
            **_chegada(destino['posicao'] - progresso, velocidade, agora),
        },
        'parada_proxima': parada and {
            'nome': parada['nome'], 'distancia_metros': round(distancia_ate(parada)),
        },
    }


def _acompanhar(rota, agora):
    """Onde o ônibus está no trajeto e, se não der para prever, o motivo."""
    if not rota.ativa or rota.interrompida:
        return 'A viagem não está em andamento.', None
    if not rota.viagem_id:
        return 'Esta viagem não tem trajeto predefinido.', None
    programacao = rota.viagem.programacao
    try:
        trajeto = Trajeto(programacao.rota.trajeto)
    except (TypeError, ValueError):
        return 'O trajeto predefinido é inválido.', None
    if trajeto.comprimento <= 0 or not programacao.duracao_minutos:
        return 'Esta viagem não tem trajeto predefinido.', None

    leituras = list(
        rota.coordenadas.order_by('timestamp', 'pk')
        .values_list('latitude', 'longitude', 'timestamp')
    )
    coordenadas = [(float(lat), float(lon)) for lat, lon, _ in leituras]
    progresso = calcular_progresso(trajeto, coordenadas)
    segundos = (agora - rota.inicio).total_seconds() if rota.inicio else 0
    sem_sinal = not leituras or agora - leituras[-1][2] > GPS_SEM_SINAL_APOS
    return 'Sem sinal de GPS recente do ônibus.' if sem_sinal else '', {
        'programacao': programacao, 'trajeto': trajeto, 'coordenadas': coordenadas,
        'progresso': progresso,
        'velocidade': calcular_velocidade(
            trajeto, programacao.duracao_minutos, progresso, segundos,
        ),
    }


def prever_pontos(rota, agora=None):
    """Chegada estimada a cada ponto que o ônibus ainda não alcançou.

    Sem sinal de GPS, os pontos pendentes vêm sem estimativa, apenas com o motivo.
    """
    agora = agora or timezone.now()
    motivo, viagem = _acompanhar(rota, agora)
    if viagem is None:
        return {'motivo': motivo, 'pontos': {}}
    trajeto, progresso = viagem['trajeto'], viagem['progresso']
    destinos = [
        (str(item['id']), item['posicao'])
        for item in posicionar_paradas(trajeto, viagem['programacao'].rota.paradas.all())
    ]
    # "fim" atende o marcador de chegada quando não há ponto cadastrado no fim do trajeto.
    destinos.append(('fim', trajeto.comprimento))
    return {
        'motivo': motivo,
        'pontos': {
            chave: None if motivo else _chegada(posicao - progresso, viagem['velocidade'], agora)
            for chave, posicao in destinos
            if posicao - progresso > FOLGA_PROGRESSO_METROS
        },
    }


def calcular_previsao(rota, localizacao_usuario=None, agora=None):
    """Previsão do fim da viagem e, com a localização do usuário, do tempo de espera."""
    agora = agora or timezone.now()
    motivo, viagem = _acompanhar(rota, agora)
    if motivo:
        return _indisponivel(motivo)
    trajeto, progresso = viagem['trajeto'], viagem['progresso']
    velocidade = viagem['velocidade']
    afastamento_onibus = min(
        item['afastamento'] for item in trajeto.projecoes(*viagem['coordenadas'][-1])
    )

    espera = None
    if localizacao_usuario:
        paradas = viagem['programacao'].rota.paradas.all()
        espera = _calcular_espera(
            trajeto, posicionar_paradas(trajeto, paradas),
            progresso, velocidade, agora, *localizacao_usuario,
        )
    return {
        'disponivel': True,
        'motivo': '',
        'onibus_fora_do_trajeto': afastamento_onibus > TOLERANCIA_DESVIO_METROS,
        'fim': _chegada(trajeto.comprimento - progresso, velocidade, agora),
        'espera': espera,
    }
