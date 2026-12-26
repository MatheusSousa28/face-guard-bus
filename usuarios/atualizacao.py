"""Versão do que a tela inicial mostra, para ela se atualizar sozinha quando algo muda.

Só entram as telas em que esperar o recarregamento atrapalha:
- responsável: a viagem do filho sai, ele embarca ou desce, a viagem é cancelada ou interrompida;
- motorista sem viagem em andamento: a instituição altera, antecipa ou cancela uma viagem dele,
  ou uma viagem dele começa ou é interrompida. Com viagem em andamento a câmera está ligada, e
  quem avisa do fim da viagem é o envio do GPS (ver _gps_motorista.html).
"""

import hashlib
import json

from django.db.models import Q
from django.utils import timezone


def _resumo(dados):
    return hashlib.sha1(json.dumps(dados, default=str, sort_keys=True).encode(), usedforsecurity=False).hexdigest()[:16]


def versao_do_responsavel(responsavel, agora=None, cartoes=None):
    from transporte.models import Rota

    from .dashboard import viagens_de_hoje_da_familia
    if cartoes is None:
        cartoes = viagens_de_hoje_da_familia(responsavel, agora)
    interrompidas = list(Rota.objects.filter(
        ativa=True, interrompida=True, eventos__aluno__responsavel=responsavel,
    ).values_list('pk', flat=True).distinct())
    return _resumo({
        'viagens': [
            (c['situacao'], c.get('rota_id'), str(c['saida']), [(a['nome'], a['estado']) for a in c['alunos']])
            for c in cartoes
        ],
        'interrompidas': sorted(interrompidas),
    })


def versao_do_motorista(motorista, agora=None):
    from transporte.models import Rota, Viagem
    hoje = timezone.localdate(agora)
    viagens = list(Viagem.objects.filter(
        Viagem.do_motorista(motorista), data__gte=hoje,
    ).order_by('pk').values_list(
        'pk', 'data', 'status', 'horario_saida', 'veiculo_id', 'motorista_id', 'motivo_alteracao',
    )[:200])
    rotas = list(Rota.objects.filter(motorista=motorista).filter(
        Q(ativa=True) | Q(fim__date=hoje),
    ).values_list('pk', 'ativa', 'interrompida'))
    return _resumo({'viagens': viagens, 'rotas': sorted(rotas)})


def versao_da_tela_inicial(usuario):
    if hasattr(usuario, 'instituicao') or usuario.is_superuser:
        return ''
    if hasattr(usuario, 'responsavel'):
        return versao_do_responsavel(usuario.responsavel)
    if hasattr(usuario, 'motorista') and usuario.is_aprovado:
        return versao_do_motorista(usuario.motorista)
    return ''
