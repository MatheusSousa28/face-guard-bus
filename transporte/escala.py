"""Escala de trabalho dos motoristas: dias, horários e linhas de cada um numa semana."""

from datetime import datetime, timedelta

from django.utils import timezone

from usuarios.models import Motorista

from .models import Viagem
from .services import gerar_viagens_programadas

DIAS_CURTOS = ('Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom')
DIAS_LONGOS = ('Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo')
MESES = ('janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto',
         'setembro', 'outubro', 'novembro', 'dezembro')
# Até onde a escala navega, contado a partir da semana atual.
SEMANAS_ANTES = 4
SEMANAS_DEPOIS = 4
TURNOS_ESCALA = (('manha', 'Manhã'), ('tarde', 'Tarde'), ('noite', 'Noite'))


def inicio_da_semana(dia):
    return dia - timedelta(days=dia.weekday())


def semana_pedida(texto, hoje=None):
    """Segunda-feira da semana pedida (aaaa-mm-dd), limitada ao intervalo navegável."""
    hoje = hoje or timezone.localdate()
    atual = inicio_da_semana(hoje)
    try:
        pedida = inicio_da_semana(datetime.strptime(texto or '', '%Y-%m-%d').date())
    except ValueError:
        return atual
    menor = atual - timedelta(weeks=SEMANAS_ANTES)
    maior = atual + timedelta(weeks=SEMANAS_DEPOIS)
    return min(max(pedida, menor), maior)


def rotulo_da_semana(segunda):
    domingo = segunda + timedelta(days=6)
    if segunda.month == domingo.month:
        return f'{segunda.day} a {domingo.day} de {MESES[domingo.month - 1]}'
    fim = f'{domingo.day} de {MESES[domingo.month - 1]}'
    if segunda.year != domingo.year:
        return f'{segunda.day} de {MESES[segunda.month - 1]} de {segunda.year} a {fim} de {domingo.year}'
    return f'{segunda.day} de {MESES[segunda.month - 1]} a {fim}'


def _turno(horario):
    if horario.hour < 12:
        return 'manha'
    return 'tarde' if horario.hour < 18 else 'noite'


def _situacao(viagem, agora):
    """Rótulo e tom da viagem na escala."""
    if viagem.status == Viagem.STATUS_CANCELADA:
        return 'Cancelada', 'cancelada'
    if viagem.status == Viagem.STATUS_CONCLUIDA:
        return 'Concluída', 'concluida'
    if viagem.status == Viagem.STATUS_EM_ANDAMENTO:
        return 'Em andamento', 'andamento'
    if viagem.fim < agora:
        return 'Não realizada', 'perdida'
    if viagem.alterada:
        return 'Alterada', 'alterada'
    return 'Programada', 'programada'


def _item(viagem, agora):
    programacao = viagem.programacao
    inicio = timezone.make_aware(datetime.combine(viagem.data, viagem.horario_saida))
    viagem.fim = inicio + timedelta(minutes=programacao.duracao_minutos)
    situacao, tom = _situacao(viagem, agora)
    return {
        'id': viagem.pk,
        'programacao_id': programacao.pk,
        'saida': viagem.horario_saida,
        'chegada': timezone.localtime(viagem.fim).time(),
        'minutos': programacao.duracao_minutos,
        'linha': programacao.rota.nome,
        'sentido': programacao.rota.sentido,
        'sentido_rotulo': programacao.rota.get_sentido_display(),
        'placa': viagem.veiculo_efetivo.placa,
        'extra': viagem.extra,
        'turno': _turno(viagem.horario_saida),
        'situacao': situacao,
        'tom': tom,
        'motivo': viagem.motivo_alteracao if viagem.alterada else '',
        'momento': ('hoje' if viagem.data == timezone.localdate(agora)
                    else 'passada' if viagem.data < timezone.localdate(agora) else 'futura'),
        'ativa': viagem.status != Viagem.STATUS_CANCELADA,
    }


def _horas(minutos):
    horas, resto = divmod(minutos, 60)
    if not horas:
        return f'{resto} min'
    return f'{horas}h{resto:02d}' if resto else f'{horas}h'


def montar_escala(segunda, motorista=None, agora=None):
    """Escala da semana que começa em ``segunda``: de um motorista ou de todos os ativos."""
    agora = agora or timezone.now()
    hoje = timezone.localdate(agora)
    domingo = segunda + timedelta(days=6)
    # Só materializa viagens de hoje em diante: o passado mostra o que de fato existiu.
    if domingo >= hoje:
        gerar_viagens_programadas(max(segunda, hoje), domingo)
    dias = [segunda + timedelta(days=indice) for indice in range(7)]
    viagens = Viagem.objects.filter(data__range=(segunda, domingo)).select_related(
        'programacao__rota', 'programacao__veiculo', 'programacao__motorista', 'veiculo', 'motorista',
    ).order_by('data', 'horario_saida', 'pk')
    if motorista is not None:
        viagens = viagens.filter(Viagem.do_motorista(motorista))
        motoristas = [motorista]
    else:
        motoristas = list(Motorista.objects.filter(
            usuario__is_active=True, usuario__is_aprovado=True, deleted_at__isnull=True,
        ).select_related('usuario').order_by('usuario__first_name', 'usuario__last_name', 'pk'))
    por_motorista = {item.pk: {dia: [] for dia in dias} for item in motoristas}
    for viagem in viagens:
        grade = por_motorista.get(viagem.motorista_efetivo_id)
        if grade is not None:
            grade[viagem.data].append(_item(viagem, agora))

    linhas = []
    for item in motoristas:
        grade = por_motorista[item.pk]
        celulas = [{'data': dia, 'viagens': grade[dia],
                    'ativas': sum(1 for v in grade[dia] if v['ativa'])} for dia in dias]
        ativas = [v for celula in celulas for v in celula['viagens'] if v['ativa']]
        minutos = sum(v['minutos'] for v in ativas)
        nome = item.usuario.get_full_name() or item.usuario.email
        linhas.append({
            'id': item.pk,
            'nome': nome,
            'iniciais': ''.join(parte[0] for parte in nome.split()[:2]).upper(),
            'foto': item.foto_perfil_mini.url if item.foto_perfil_mini else '',
            'cor': item.cor_avatar,
            'celulas': celulas,
            'viagens': len(ativas),
            'dias_trabalho': sum(1 for celula in celulas if celula['ativas']),
            'horas': _horas(minutos),
            'minutos': minutos,
            'turnos': sorted({v['turno'] for v in ativas}),
            'linhas': sorted({v['linha'] for v in ativas}),
        })
    # Quem dirige na semana vem primeiro; quem está sem viagens fica no fim.
    linhas.sort(key=lambda linha: linha['viagens'] == 0)

    cabecalho = [{
        'data': dia, 'curto': DIAS_CURTOS[dia.weekday()], 'longo': DIAS_LONGOS[dia.weekday()],
        'hoje': dia == hoje, 'passado': dia < hoje,
        'viagens': sum(linha['celulas'][indice]['ativas'] for linha in linhas),
    } for indice, dia in enumerate(dias)]
    # Cada célula leva também o dia, para as telas que percorrem só as células.
    for linha in linhas:
        for celula, dia in zip(linha['celulas'], cabecalho):
            celula['dia'] = dia
    total_minutos = sum(linha['minutos'] for linha in linhas)
    escalados = [linha for linha in linhas if linha['viagens']]
    return {
        'semana': segunda,
        **navegacao_da_semana(segunda, hoje),
        'dias': cabecalho,
        'indice_hoje': next((indice for indice, dia in enumerate(cabecalho) if dia['hoje']), 0),
        'linhas': linhas,
        'resumo': {
            'escalados': len(escalados),
            'sem_viagens': len(linhas) - len(escalados),
            'viagens': sum(linha['viagens'] for linha in linhas),
            'horas': _horas(total_minutos),
            'dias_trabalho': linhas[0]['dias_trabalho'] if motorista is not None and linhas else 0,
            'folgas': 7 - linhas[0]['dias_trabalho'] if motorista is not None and linhas else 0,
        },
        'turnos': TURNOS_ESCALA,
    }


def navegacao_da_semana(segunda, hoje=None):
    """Rótulo e semanas vizinhas, dentro do intervalo navegável."""
    atual = inicio_da_semana(hoje or timezone.localdate())
    distancia = (segunda - atual).days // 7
    return {
        'rotulo': rotulo_da_semana(segunda),
        'e_atual': segunda == atual,
        # Selo ao lado das datas: só para a semana atual e as vizinhas.
        'selo': {0: 'Semana atual', -1: 'Semana passada', 1: 'Semana que vem'}.get(distancia, ''),
        'limite_antes': SEMANAS_ANTES,
        'limite_depois': SEMANAS_DEPOIS,
        'anterior': segunda - timedelta(weeks=1) if segunda > atual - timedelta(weeks=SEMANAS_ANTES) else None,
        'proxima': segunda + timedelta(weeks=1) if segunda < atual + timedelta(weeks=SEMANAS_DEPOIS) else None,
    }
