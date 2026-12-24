"""Mudança de reservas de uma programação para outra, e troca do motorista de uma programação.

A migração existe para a escola poder desativar uma programação (ou um trajeto) sem
abrir reserva por reserva: escolhe-se outra programação compatível e o sistema leva
cada aluno para o ponto equivalente nela. Quem não couber fica onde está, com o motivo.
"""

from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import ProgramacaoTransporte, RotaPlanejada, Veiculo, VinculoTransporte
from .pedidos import MESMO_PONTO_METROS, distancia_metros
from .services import criar_vinculo_transporte, programacao_em_conflito, validar_disponibilidade_programacao

def destinos_compativeis(origem):
    """Programações que podem receber os alunos: mesmo sentido e turno, ativas e com ônibus ativo."""
    return ProgramacaoTransporte.objects.filter(
        ativa=True, rota__ativa=True, veiculo__ativo=True,
        rota__sentido=origem.rota.sentido, turno=origem.turno,
    ).exclude(pk=origem.pk).select_related(
        'rota', 'veiculo', 'motorista__usuario',
    ).prefetch_related('rota__paradas').order_by('horario_saida', 'rota__nome', 'pk')


def _minutos(horario):
    return horario.hour * 60 + horario.minute


def _ponto_equivalente(parada, paradas):
    """Parada do outro trajeto a até MESMO_PONTO_METROS, a mais perto."""
    posicao = (float(parada.latitude), float(parada.longitude))
    perto = [
        (distancia_metros(posicao, (float(p.latitude), float(p.longitude))), p.ordem, p) for p in paradas
    ]
    perto = [item for item in perto if item[0] <= MESMO_PONTO_METROS]
    return min(perto, key=lambda item: item[:2])[2] if perto else None


def planejar_migracao(origem, destino):
    """O que acontece com cada reserva ativa da origem ao mudar para o destino.

    Devolve {'migram': [{'vinculo', 'embarque', 'desembarque'}], 'ficam': [{'vinculo', 'motivo'}]}.
    """
    paradas = list(destino.rota.paradas.order_by('ordem'))
    vinculos = list(origem.vinculos_alunos.filter(ativo=True).select_related(
        'aluno__responsavel', 'ponto_embarque', 'ponto_desembarque',
    ).order_by('aluno__nome', 'dia_semana', 'pk'))
    # Lotação atual do destino por dia e trecho; os alunos aceitos vão somando.
    ocupacao = defaultdict(lambda: [0] * max(len(paradas) - 1, 0))
    for dia, sobe, desce in VinculoTransporte.objects.filter(
        programacao=destino, ativo=True, aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
    ).values_list('dia_semana', 'ponto_embarque__ordem', 'ponto_desembarque__ordem'):
        for indice, (de, ate) in enumerate(zip(paradas, paradas[1:])):
            if sobe <= de.ordem and desce >= ate.ordem:
                ocupacao[dia][indice] += 1
    # Para conferir o horário da ida com o da volta no mesmo dia.
    outro_sentido = {
        (vinculo.aluno_id, vinculo.dia_semana): vinculo.programacao
        for vinculo in VinculoTransporte.objects.filter(
            aluno_id__in={v.aluno_id for v in vinculos}, ativo=True,
        ).exclude(programacao__rota__sentido=origem.rota.sentido).select_related('programacao')
    }
    ida = destino.rota.sentido == RotaPlanejada.SENTIDO_IDA

    migram, ficam = [], []
    for vinculo in vinculos:
        def fica(motivo):
            ficam.append({'vinculo': vinculo, 'motivo': motivo})

        if vinculo.dia_semana not in destino.dias_semana:
            fica('a linha não roda neste dia')
            continue
        embarque = _ponto_equivalente(vinculo.ponto_embarque, paradas)
        desembarque = _ponto_equivalente(vinculo.ponto_desembarque, paradas)
        if not embarque or not desembarque:
            falta = vinculo.ponto_embarque if not embarque else vinculo.ponto_desembarque
            fica(f'a linha não passa perto de {falta.nome}')
            continue
        if embarque.ordem >= desembarque.ordem:
            fica('a linha passa pelos pontos na ordem inversa')
            continue
        outra = outro_sentido.get((vinculo.aluno_id, vinculo.dia_semana))
        if outra:
            chegada_ida = _minutos((destino if ida else outra).horario_saida) + (destino if ida else outra).duracao_minutos
            saida_volta = _minutos((outra if ida else destino).horario_saida)
            if saida_volta < chegada_ida:
                fica('o horário não combina com a outra viagem do aluno no dia')
                continue
        trechos = [
            indice for indice, (de, ate) in enumerate(zip(paradas, paradas[1:]))
            if embarque.ordem <= de.ordem and desembarque.ordem >= ate.ordem
        ]
        contar = vinculo.aluno.is_aprovado and not vinculo.aluno.deleted_at
        cheio = next((i for i in trechos if contar and ocupacao[vinculo.dia_semana][i] >= destino.veiculo.capacidade), None)
        if cheio is not None:
            fica(f'sem lugar entre {paradas[cheio].nome} e {paradas[cheio + 1].nome}')
            continue
        if contar:
            for indice in trechos:
                ocupacao[vinculo.dia_semana][indice] += 1
        migram.append({'vinculo': vinculo, 'embarque': embarque, 'desembarque': desembarque})
    return {'migram': migram, 'ficam': ficam}


def resumo_por_aluno(plano):
    """Agrupa o plano por aluno, para a tela.

    Os dias que mudam com os mesmos pontos ficam juntos ('Seg, Ter: sobe em X'); os que
    ficam trazem o motivo. Quem tem dia que não cabe aparece primeiro.
    """
    curtos = ('Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom')
    alunos = {}
    for item in plano['migram']:
        vinculo = item['vinculo']
        linha = alunos.setdefault(vinculo.aluno_id, {'aluno': vinculo.aluno, 'migram': {}, 'ficam': {}})
        grupo = linha['migram'].setdefault((item['embarque'].pk, item['desembarque'].pk), {
            'dias': [], 'embarque': item['embarque'], 'desembarque': item['desembarque'],
        })
        grupo['dias'].append(curtos[vinculo.dia_semana])
    for item in plano['ficam']:
        vinculo = item['vinculo']
        linha = alunos.setdefault(vinculo.aluno_id, {'aluno': vinculo.aluno, 'migram': {}, 'ficam': {}})
        # Os dias com o mesmo motivo se juntam.
        linha['ficam'].setdefault(item['motivo'], []).append(curtos[vinculo.dia_semana])
    for linha in alunos.values():
        linha['migram'] = list(linha['migram'].values())
        linha['ficam'] = [{'dias': dias, 'motivo': motivo} for motivo, dias in dict(linha['ficam']).items()]
    return sorted(alunos.values(), key=lambda linha: (not linha['ficam'], linha['aluno'].nome))


def _texto_programacao(programacao):
    return f'{programacao.rota.nome} ({programacao.rota.get_sentido_display().lower()}, saída {programacao.horario_saida:%H:%M})'


@transaction.atomic
def executar_migracao(origem, destino):
    """Move as reservas que cabem no destino e avisa as famílias. Devolve o plano executado."""
    origem = ProgramacaoTransporte.objects.select_for_update(of=('self',)).select_related('rota').get(pk=origem.pk)
    destino = ProgramacaoTransporte.objects.select_for_update(of=('self',)).select_related('rota', 'veiculo').get(pk=destino.pk)
    if not destinos_compativeis(origem).filter(pk=destino.pk).exists():
        raise ValidationError('A programação escolhida não pode receber estes alunos.')
    Veiculo.objects.select_for_update().get(pk=destino.veiculo_id)
    plano = planejar_migracao(origem, destino)
    if not plano['migram']:
        raise ValidationError('Nenhuma reserva cabe na programação escolhida.')
    alunos = {}
    for item in plano['migram']:
        vinculo = item['vinculo']
        VinculoTransporte.objects.filter(pk=vinculo.pk).update(ativo=False)
        criar_vinculo_transporte(
            aluno=vinculo.aluno, programacao=destino, dia_semana=vinculo.dia_semana,
            ponto_embarque=item['embarque'], ponto_desembarque=item['desembarque'],
            permitir_aluno_pendente=True,
        )
        alunos.setdefault(vinculo.aluno_id, (vinculo.aluno, []))[1].append(vinculo.dia_semana)
    for aluno, _ in alunos.values():
        # A relação aluno-ônibus segue as reservas ativas.
        aluno.veiculos.set(Veiculo.objects.filter(
            pk__in=aluno.vinculos_transporte.filter(ativo=True).values_list('programacao__veiculo_id', flat=True),
        ))
    from usuarios.notificacoes import avisar_responsaveis
    from .models import resumo_dias
    avisar_responsaveis([
        (
            aluno,
            f'Transporte de {aluno.nome} mudou de linha',
            f'A partir de agora, {resumo_dias(dias)}: {_texto_programacao(destino)}, '
            f'no lugar de {_texto_programacao(origem)}.',
        )
        for aluno, dias in alunos.values()
    ], chave='reserva-migrada')
    return plano


@transaction.atomic
def trocar_motorista_programacao(programacao, motorista):
    """Põe outro motorista na programação a partir da próxima viagem.

    Não muda nada para os alunos: horário, trajeto, ônibus e reservas continuam iguais.
    O motorista passa a poder dirigir o ônibus da programação, se ainda não podia.
    """
    programacao = ProgramacaoTransporte.objects.select_for_update().select_related('veiculo').get(pk=programacao.pk)
    if motorista.pk == programacao.motorista_id:
        raise ValidationError('Escolha um motorista diferente do atual.')
    usuario = motorista.usuario
    if not usuario.is_aprovado or not usuario.is_active or getattr(motorista, 'deleted_at', None):
        raise ValidationError('O motorista escolhido não está aprovado ou está inativo.')
    autorizado = programacao.veiculo.motoristas_autorizados.filter(pk=motorista.pk).exists()
    programacao.motorista = motorista
    if not autorizado:
        programacao.veiculo.motoristas_autorizados.add(motorista)
    validar_disponibilidade_programacao(programacao)
    programacao.save(update_fields=['motorista'])
    return {'motorista_autorizado': not autorizado}


def conflito(programacao, **mudancas):
    """Motivo curto se a programação mudasse assim e batesse com outra ('' se pode mudar)."""
    copia = ProgramacaoTransporte(
        pk=programacao.pk, rota_id=programacao.rota_id, turno=programacao.turno,
        horario_saida=programacao.horario_saida, duracao_minutos=programacao.duracao_minutos,
        dias_semana=programacao.dias_semana, veiculo_id=programacao.veiculo_id,
        motorista_id=programacao.motorista_id, ativa=True,
    )
    for campo, valor in mudancas.items():
        setattr(copia, campo, valor)
    existente = programacao_em_conflito(copia)
    if existente is None:
        return ''
    return f'Ocupado em {existente.rota.nome} às {existente.horario_saida:%H:%M}'
