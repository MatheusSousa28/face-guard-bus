"""O que o responsável pode ver de uma viagem no mapa, por segurança dos alunos.

Só importa o trecho em que o filho está ou esteve no ônibus:

- antes do embarque, na ida: o ônibus ao vivo, para a família saber quando ele chega ao ponto,
  sem o caminho que ele fez antes (com outros alunos);
- antes do embarque, na volta: só o trajeto previsto, sem o ônibus;
- com o filho a bordo: o ônibus ao vivo e o rastro a partir do embarque;
- depois que todos os filhos desceram (inclusive antes da escola, na ida): a viagem acabou para a
  família. Fica o rastro do embarque ao desembarque e o trajeto previsto, sem o ônibus.
"""

from collections import defaultdict

from monitoramento.models import Evento

from .models import RotaPlanejada

AGUARDANDO = 'aguardando'
A_BORDO = 'a_bordo'
CONCLUIDA = 'concluida'


def _janela(rota, eventos):
    """Janela da família numa viagem, a partir dos eventos dos filhos (em ordem de horário)."""
    ultimo_por_aluno = {}
    for evento in eventos:
        ultimo_por_aluno[evento.aluno_id] = evento
    embarques = [evento.data_hora for evento in eventos if evento.tipo == 'embarque']
    desembarques = [evento.data_hora for evento in eventos if evento.tipo == 'desembarque']
    desde = min(embarques) if embarques else None
    if rota.ativa and any(evento.tipo == 'embarque' for evento in ultimo_por_aluno.values()):
        return {'modo': A_BORDO, 'desde': desde, 'ate': None, 'ao_vivo': True, 'rastro': True}
    if embarques or not rota.ativa:
        ate = max(desembarques) if desembarques else rota.fim
        return {'modo': CONCLUIDA, 'desde': desde, 'ate': ate, 'ao_vivo': False, 'rastro': bool(desde)}
    ida = bool(rota.viagem_id) and rota.viagem.programacao.rota.sentido == RotaPlanejada.SENTIDO_IDA
    return {'modo': AGUARDANDO, 'desde': None, 'ate': None, 'ao_vivo': ida, 'rastro': False}


def janela_da_familia(rota, responsavel):
    eventos = list(Evento.objects.filter(
        rota=rota, aluno__responsavel=responsavel, aluno__isnull=False,
    ).order_by('data_hora', 'pk'))
    return _janela(rota, eventos)


def janelas_da_familia(rotas, responsavel):
    """Janela de cada viagem informada, com uma consulta só para os eventos."""
    rotas = list(rotas.select_related('viagem__programacao__rota'))
    eventos = defaultdict(list)
    for evento in Evento.objects.filter(
        rota__in=rotas, aluno__responsavel=responsavel, aluno__isnull=False,
    ).order_by('data_hora', 'pk'):
        eventos[evento.rota_id].append(evento)
    return {rota.pk: _janela(rota, eventos[rota.pk]) for rota in rotas}


def recortar_rastro(pontos, janela):
    """Só as posições do trecho em que o filho estava a bordo."""
    if not janela['rastro']:
        return []
    return [
        ponto for ponto in pontos
        if ponto.timestamp >= janela['desde'] and (janela['ate'] is None or ponto.timestamp <= janela['ate'])
    ]
