from datetime import datetime, time, timedelta

from django.db.models import Count, F, OuterRef, Q, Subquery
from django.db.models.functions import TruncDate, TruncHour
from django.utils import timezone

from alunos.models import Aluno, TermoConsentimento
from monitoramento.models import Evento, OcorrenciaTransporte
from transporte.models import Localizacao, Rota, RotaPlanejada, Veiculo
from usuarios.models import Motorista, Responsavel


def alertas_recentes_dashboard(limite=5):
    """Saídas de trajeto e embarques sem reserva, do mais recente para o mais antigo."""
    ocorrencias = OcorrenciaTransporte.objects.filter(
        tipo__in=(OcorrenciaTransporte.TIPO_DESVIO, OcorrenciaTransporte.TIPO_SEM_RESERVA),
    ).select_related('viagem__programacao__veiculo', 'viagem__veiculo', 'aluno').order_by('-criada_em', '-pk')[:limite]
    return [
        {
            'tipo': ocorrencia.tipo,
            'titulo': 'Ônibus fora do trajeto' if ocorrencia.tipo == OcorrenciaTransporte.TIPO_DESVIO
            else f'Embarque sem reserva · {ocorrencia.aluno.nome}' if ocorrencia.aluno_id
            else 'Embarque sem reserva',
            'veiculo': ocorrencia.viagem.veiculo_efetivo,
            'data_hora': ocorrencia.criada_em,
            'busca': ocorrencia.aluno.nome if ocorrencia.aluno_id else ocorrencia.viagem.veiculo_efetivo.placa,
        }
        for ocorrencia in ocorrencias
    ]


def contexto_dashboard_instituicao():
    """Métricas enxutas para a visão operacional institucional."""
    agora = timezone.now()
    limite_gps = agora - timedelta(seconds=90)
    ultima_localizacao = Localizacao.objects.filter(
        rota_id=OuterRef('pk'),
    ).order_by('-timestamp').values('timestamp')[:1]

    rotas_ativas_qs = Rota.objects.filter(
        ativa=True, interrompida=False,
    ).annotate(ultima_localizacao_dashboard=Subquery(ultima_localizacao))
    contagem_rotas = rotas_ativas_qs.aggregate(
        total=Count('pk'),
        gps_atualizado=Count('pk', filter=Q(ultima_localizacao_dashboard__gte=limite_gps)),
        sem_sinal=Count('pk', filter=(Q(ultima_localizacao_dashboard__lt=limite_gps)
                                      | Q(ultima_localizacao_dashboard__isnull=True))),
    )

    ultimo_evento_por_rota_aluno = Evento.objects.filter(
        rota_id=OuterRef('rota_id'), aluno_id=OuterRef('aluno_id'),
    ).order_by('-data_hora', '-pk').values('pk')[:1]
    alunos_a_bordo = Evento.objects.filter(
        rota__ativa=True,
        aluno__isnull=False,
        aluno__deleted_at__isnull=True,
    ).annotate(ultimo_evento=Subquery(ultimo_evento_por_rota_aluno)).filter(
        pk=F('ultimo_evento'), tipo='embarque',
    ).values('aluno_id').distinct().count()

    rotas_ativas = list(
        rotas_ativas_qs.select_related('veiculo', 'motorista__usuario')
        .order_by('-inicio')[:5]
    )
    for rota in rotas_ativas:
        rota.gps_atualizado_dashboard = bool(
            rota.ultima_localizacao_dashboard
            and rota.ultima_localizacao_dashboard >= limite_gps
        )

    return {
        'total_alunos': Aluno.objects.filter(deleted_at__isnull=True).count(),
        'alunos_pendentes': Aluno.objects.filter(
            deleted_at__isnull=True, is_aprovado=False,
        ).count(),
        'responsaveis_pendentes': Responsavel.objects.filter(
            deleted_at__isnull=True, usuario__is_aprovado=False,
        ).count(),
        'total_motoristas': Motorista.objects.filter(
            deleted_at__isnull=True, usuario__is_active=True, usuario__is_aprovado=True,
        ).count(),
        'total_veiculos': Veiculo.objects.count(),
        'rotas_ativas': contagem_rotas['total'],
        'rotas_com_gps': contagem_rotas['gps_atualizado'],
        'rotas_sem_sinal': contagem_rotas['sem_sinal'],
        'interrupcoes_pendentes': Rota.objects.filter(
            ativa=True, interrompida=True,
        ).count(),
        'alunos_a_bordo': alunos_a_bordo,
        'rotas_ativas_lista': rotas_ativas,
        'alertas_recentes': alertas_recentes_dashboard(),
    }


# O cartão de aluno aprovado sai do Início depois disso; a notificação segue no sininho.
AVISO_DE_APROVACAO = timedelta(days=7)


def contexto_dashboard_responsavel(responsavel):
    """Dados e eventos limitados aos alunos do responsável autenticado."""
    ultimo_evento = Evento.objects.filter(
        aluno_id=OuterRef('pk'),
    ).order_by('-data_hora', '-pk')
    evento_em_rota_ativa = Evento.objects.filter(
        aluno_id=OuterRef('pk'),
        rota__ativa=True, rota__interrompida=False,
    ).order_by('-data_hora', '-pk')

    alunos = list(
        Aluno.objects.filter(responsavel=responsavel, deleted_at__isnull=True)
        .annotate(
            ultimo_evento_tipo=Subquery(ultimo_evento.values('tipo')[:1]),
            ultimo_evento_data=Subquery(ultimo_evento.values('data_hora')[:1]),
            ultimo_evento_rota=Subquery(ultimo_evento.values('rota_id')[:1]),
            evento_ativo_tipo=Subquery(evento_em_rota_ativa.values('tipo')[:1]),
            evento_ativo_data=Subquery(evento_em_rota_ativa.values('data_hora')[:1]),
            evento_ativo_rota=Subquery(evento_em_rota_ativa.values('rota_id')[:1]),
        ).order_by('nome', 'pk')
    )
    alunos_aprovados_aviso = [
        aluno for aluno in alunos
        if aluno.is_aprovado and not aluno.responsavel_aprovacao_notificada
        and aluno.responsavel_aprovacao_enviada_em
        and aluno.responsavel_aprovacao_enviada_em >= timezone.now() - AVISO_DE_APROVACAO
    ]
    # Cadastros que esperam um passo da família: assinar, corrigir o termo ou capturar o rosto.
    termos_da_familia = [
        termo for termo in TermoConsentimento.objects.filter(
            responsavel=responsavel, situacao__in=(*TermoConsentimento.ABERTAS, TermoConsentimento.ASSINADO),
        ) if termo.aluno_id is None or termo.situacao in (termo.RASCUNHO, termo.DEVOLVIDO)
    ]
    return {
        'termos_da_familia': termos_da_familia,
        'alunos': alunos,
        'total_alunos': len(alunos),
        'alunos_pendentes': sum(not aluno.is_aprovado for aluno in alunos),
        'alunos_a_bordo': sum(aluno.evento_ativo_tipo == 'embarque' for aluno in alunos),
        'alunos_aprovados_aviso': alunos_aprovados_aviso,
    }


def tendencia_eventos_dashboard(dias=7):
    """Contagens por dia para o gráfico institucional carregado sob demanda."""
    hoje = timezone.localdate()
    inicio = hoje - timedelta(days=dias - 1)
    inicio_ts = timezone.make_aware(datetime.combine(inicio, time.min))
    fim_ts = timezone.make_aware(datetime.combine(hoje + timedelta(days=1), time.min))
    agregados = Evento.objects.filter(
        data_hora__gte=inicio_ts,
        data_hora__lt=fim_ts,
        tipo__in=('embarque', 'desembarque'),
    ).annotate(
        dia=TruncDate('data_hora', tzinfo=timezone.get_current_timezone()),
    ).values('dia', 'tipo').annotate(
        total=Count('pk'),
    )
    por_dia = {(item['dia'], item['tipo']): item['total'] for item in agregados}
    return [
        {
            'dia': inicio + timedelta(days=offset),
            'embarques': por_dia.get((inicio + timedelta(days=offset), 'embarque'), 0),
            'desembarques': por_dia.get((inicio + timedelta(days=offset), 'desembarque'), 0),
        }
        for offset in range(dias)
    ]


PERIODOS_PAINEL = {'hoje': 1, '7': 7, '30': 30, '90': 90}


def _limites_do_periodo(dias, hoje):
    inicio = hoje - timedelta(days=dias - 1)
    tz = timezone.get_current_timezone()
    inicio_ts = timezone.make_aware(datetime.combine(inicio, time.min), tz)
    fim_ts = timezone.make_aware(datetime.combine(hoje + timedelta(days=1), time.min), tz)
    return inicio, inicio_ts, fim_ts


def _serie_de_movimento(eventos, dias, inicio, agora):
    """Embarques e desembarques por hora (hoje), por dia (até 30 dias) ou por semana (90 dias)."""
    tz = timezone.get_current_timezone()
    if dias == 1:
        agregados = eventos.annotate(
            grupo=TruncHour('data_hora', tzinfo=tz),
        ).values('grupo', 'tipo').annotate(total=Count('pk'))
        contagem = {}
        for item in agregados:
            hora = timezone.localtime(item['grupo'], tz).hour
            contagem[(hora, item['tipo'])] = contagem.get((hora, item['tipo']), 0) + item['total']
        horas = [hora for hora, _ in contagem] or [agora.hour]
        primeira, ultima = min(min(horas), 6), max(max(horas), min(agora.hour, 23), 18)
        return 'hora', [
            {
                'rotulo': f'{hora:02d}h',
                'titulo': f'Hoje, das {hora:02d}h às {hora:02d}h59',
                'embarques': contagem.get((hora, 'embarque'), 0),
                'desembarques': contagem.get((hora, 'desembarque'), 0),
            }
            for hora in range(primeira, ultima + 1)
        ]
    agregados = eventos.annotate(
        dia=TruncDate('data_hora', tzinfo=tz),
    ).values('dia', 'tipo').annotate(total=Count('pk'))
    por_dia = {(item['dia'], item['tipo']): item['total'] for item in agregados}
    passo = 7 if dias > 31 else 1
    pontos = []
    for offset in range(0, dias, passo):
        primeiro = inicio + timedelta(days=offset)
        ultimo = min(primeiro + timedelta(days=passo - 1), inicio + timedelta(days=dias - 1))
        dias_do_grupo = [primeiro + timedelta(days=n) for n in range((ultimo - primeiro).days + 1)]
        pontos.append({
            'rotulo': primeiro.strftime('%d/%m'),
            'titulo': (f'{DIAS_SEMANA[primeiro.weekday()]}, {primeiro:%d/%m}' if passo == 1
                       else f'Semana de {primeiro:%d/%m} a {ultimo:%d/%m}'),
            'embarques': sum(por_dia.get((dia, 'embarque'), 0) for dia in dias_do_grupo),
            'desembarques': sum(por_dia.get((dia, 'desembarque'), 0) for dia in dias_do_grupo),
        })
    return ('semana' if passo == 7 else 'dia'), pontos


DIAS_SEMANA = ('Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo')


def _totais_do_periodo(inicio_ts, fim_ts):
    viagens = Rota.objects.filter(inicio__gte=inicio_ts, inicio__lt=fim_ts)
    eventos = Evento.objects.filter(data_hora__gte=inicio_ts, data_hora__lt=fim_ts)
    contagem = viagens.aggregate(
        total=Count('pk'),
        interrompidas=Count('pk', filter=Q(interrompida=True)),
    )
    return {
        'viagens': contagem['total'],
        'interrompidas': contagem['interrompidas'],
        'embarques': eventos.filter(tipo='embarque').count(),
        'ocorrencias': OcorrenciaTransporte.objects.filter(
            criada_em__gte=inicio_ts, criada_em__lt=fim_ts,
        ).count(),
    }


def painel_instituicao(periodo):
    """Dados do painel institucional: a situação de agora e os números do período escolhido."""
    from transporte.views import _posicoes_no_mapa, _revisoes_pendentes

    dias = PERIODOS_PAINEL.get(periodo, 7)
    agora = timezone.localtime()
    hoje = agora.date()
    inicio, inicio_ts, fim_ts = _limites_do_periodo(dias, hoje)
    _, anterior_ts, _ = _limites_do_periodo(dias, inicio - timedelta(days=1))

    base = contexto_dashboard_instituicao()
    rotas_ativas = Rota.objects.filter(ativa=True, interrompida=False)
    # Só para saber se o GPS de cada viagem está em dia; o mapa fica no monitoramento.
    posicoes = _posicoes_no_mapa(rotas_ativas, agora)
    a_bordo_por_rota = dict(
        Evento.objects.filter(rota__in=rotas_ativas, aluno__isnull=False)
        .values('rota_id').annotate(total=Count('aluno_id', distinct=True, filter=Q(tipo='embarque')))
        .values_list('rota_id', 'total')
    )
    viagens_ativas = []
    for rota in (rotas_ativas.select_related('veiculo', 'motorista__usuario', 'viagem__programacao__rota')
                 .order_by('-inicio')[:8]):
        trajeto = rota.viagem.programacao.rota if rota.viagem_id else None
        posicao = next((item for item in posicoes if item['rota_id'] == rota.pk), None)
        viagens_ativas.append({
            'id': rota.pk,
            'placa': rota.veiculo.placa if rota.veiculo_id else 'Sem ônibus',
            'linha': f'{trajeto.nome} · {trajeto.get_sentido_display()}' if trajeto else 'Viagem avulsa',
            'motorista': rota.motorista.usuario.get_full_name() if rota.motorista_id else 'Não informado',
            'inicio': timezone.localtime(rota.inicio).strftime('%H:%M') if rota.inicio else '',
            'gps': posicao['gps_status'] if posicao else 'sem_sinal',
            'embarcaram': a_bordo_por_rota.get(rota.pk, 0),
        })

    eventos = Evento.objects.filter(
        data_hora__gte=inicio_ts, data_hora__lt=fim_ts, tipo__in=('embarque', 'desembarque'),
    )
    granularidade, serie = _serie_de_movimento(eventos, dias, inicio, agora)

    viagens = Rota.objects.filter(inicio__gte=inicio_ts, inicio__lt=fim_ts)
    situacao = viagens.aggregate(
        andamento=Count('pk', filter=Q(ativa=True, interrompida=False)),
        concluidas=Count('pk', filter=Q(ativa=False, interrompida=False)),
        aguardando=Count('pk', filter=Q(interrompida=True, ativa=True)),
        revisadas=Count('pk', filter=Q(interrompida=True, ativa=False, resolvida_em__isnull=False)),
        automaticas=Count('pk', filter=Q(interrompida=True, ativa=False, resolvida_em__isnull=True)),
    )

    ocorrencias = OcorrenciaTransporte.objects.filter(criada_em__gte=inicio_ts, criada_em__lt=fim_ts)
    por_tipo = {
        item['tipo']: item
        for item in ocorrencias.values('tipo').annotate(
            total=Count('pk'), pendentes=Count('pk', filter=Q(justificada_em__isnull=True)),
        )
    }
    ocorrencias_por_tipo = sorted((
        {
            'tipo': tipo,
            'rotulo': rotulo,
            'total': por_tipo.get(tipo, {}).get('total', 0),
            'pendentes': por_tipo.get(tipo, {}).get('pendentes', 0),
        }
        for tipo, rotulo in OcorrenciaTransporte.TIPOS
    ), key=lambda item: -item['total'])

    linhas = (
        eventos.filter(tipo='embarque', rota__viagem__isnull=False)
        .values('rota__viagem__programacao__rota__nome', 'rota__viagem__programacao__rota__sentido')
        .annotate(total=Count('pk')).order_by('-total')[:6]
    )
    sentidos = dict(RotaPlanejada.SENTIDOS)
    linhas_movimentadas = [
        {
            'rotulo': f"{item['rota__viagem__programacao__rota__nome']} · "
                      f"{sentidos.get(item['rota__viagem__programacao__rota__sentido'], '')}",
            'total': item['total'],
        }
        for item in linhas if item['rota__viagem__programacao__rota__nome']
    ]

    atual = _totais_do_periodo(inicio_ts, fim_ts)
    # O período atual termina agora; o anterior é cortado no mesmo ponto, para comparar igual com igual.
    anterior = _totais_do_periodo(anterior_ts, anterior_ts + (agora - inicio_ts))
    return {
        'periodo': {
            'chave': periodo if periodo in PERIODOS_PAINEL else '7',
            'dias': dias,
            'inicio': inicio.strftime('%d/%m/%Y'),
            'fim': hoje.strftime('%d/%m/%Y'),
            'granularidade': granularidade,
        },
        'agora': {
            'viagens': base['rotas_ativas'],
            'com_gps': base['rotas_com_gps'],
            'sem_sinal': base['rotas_sem_sinal'],
            'alunos_a_bordo': base['alunos_a_bordo'],
            'revisoes_pendentes': _revisoes_pendentes().count(),
            'cadastros_pendentes': base['alunos_pendentes'] + base['responsaveis_pendentes'],
            'alunos_pendentes': base['alunos_pendentes'],
            'responsaveis_pendentes': base['responsaveis_pendentes'],
            'ocorrencias_sem_justificativa': OcorrenciaTransporte.objects.filter(
                justificada_em__isnull=True,
            ).count(),
            'atualizado_em': agora.strftime('%H:%M:%S'),
        },
        'viagens_ativas': viagens_ativas,
        'totais': atual,
        'anteriores': anterior,
        'serie': serie,
        'situacao': situacao,
        'ocorrencias_por_tipo': ocorrencias_por_tipo,
        'linhas': linhas_movimentadas,
    }


def _horarios_previstos(programacao, saida):
    """Hora prevista em cada parada: a saída mais a parte da duração até ela no trajeto."""
    from transporte.previsao import Trajeto, posicionar_paradas
    paradas = list(programacao.rota.paradas.order_by('ordem'))
    trajeto = Trajeto(programacao.rota.trajeto) if len(programacao.rota.trajeto or []) > 1 else None
    duracao = timedelta(minutes=programacao.duracao_minutos)
    if trajeto and trajeto.comprimento:
        return {
            item['id']: saida + duracao * (item['posicao'] / trajeto.comprimento)
            for item in posicionar_paradas(trajeto, paradas)
        }
    total = max(len(paradas) - 1, 1)
    return {parada.pk: saida + duracao * (indice / total) for indice, parada in enumerate(paradas)}


def _ordem_para_a_familia(cartoes):
    """Em andamento no topo; depois as próximas (a mais perto primeiro); por fim as já encerradas,
    da mais recente para a mais antiga."""
    em_curso = [c for c in cartoes if c['situacao'] in ('andamento', 'interrompida')]
    proximas = sorted((c for c in cartoes if c['situacao'] == 'programada'), key=lambda c: c['saida'])
    encerradas = sorted(
        (c for c in cartoes if c not in em_curso and c['situacao'] != 'programada'),
        key=lambda c: c['saida'], reverse=True,
    )
    return em_curso + proximas + encerradas


def _concluida_para_a_familia(cartao):
    """Viagem ainda no ar, mas todos os filhos dela já desceram: para a família, acabou."""
    if cartao['situacao'] == 'andamento' and cartao['alunos'] and all(
        aluno['estado'] == 'desembarcou' for aluno in cartao['alunos']
    ):
        cartao['situacao'] = 'concluida'
        cartao['situacao_rotulo'] = 'Concluída'


def viagens_de_hoje_da_familia(responsavel, agora=None):
    """Viagens reservadas hoje para os filhos, na ordem do dia, com a situação de cada uma."""
    from transporte.models import Viagem, VinculoTransporte
    from transporte.services import gerar_viagens_programadas

    agora = timezone.localtime(agora)
    hoje = agora.date()
    gerar_viagens_programadas(hoje)
    vinculos = list(VinculoTransporte.objects.filter(
        aluno__responsavel=responsavel, aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
        ativo=True, dia_semana=hoje.weekday(),
    ).select_related(
        'aluno', 'ponto_embarque', 'ponto_desembarque',
        'programacao__rota', 'programacao__veiculo', 'programacao__motorista__usuario',
    ))
    if not vinculos:
        return []
    programacoes = {vinculo.programacao_id: vinculo.programacao for vinculo in vinculos}
    viagens = {}
    for viagem in Viagem.objects.filter(
        programacao_id__in=programacoes, data=hoje, extra=False,
    ).select_related('veiculo', 'motorista__usuario').order_by('pk'):
        viagens.setdefault(viagem.programacao_id, viagem)
    # A viagem em andamento desta programação (a regular, uma extra ou a da demonstração).
    em_curso = {}
    for rota in Rota.objects.filter(
        ativa=True, viagem__programacao_id__in=programacoes, viagem__data=hoje,
    ).select_related('veiculo', 'motorista__usuario').order_by('-inicio'):
        em_curso.setdefault(rota.viagem.programacao_id, rota)
    concluidas = {
        rota.viagem.programacao_id: rota for rota in Rota.objects.filter(
            ativa=False, viagem__programacao_id__in=programacoes, viagem__data=hoje,
        ).select_related('viagem').order_by('fim')
    }
    eventos = {}
    rotas_do_dia = [rota.pk for rota in list(em_curso.values()) + list(concluidas.values())]
    for evento in Evento.objects.filter(
        rota_id__in=rotas_do_dia, aluno__responsavel=responsavel,
    ).order_by('data_hora', 'pk'):
        eventos.setdefault((evento.rota_id, evento.aluno_id), []).append(evento)

    cartoes = {}
    for vinculo in vinculos:
        programacao = vinculo.programacao
        viagem = viagens.get(programacao.pk)
        rota = em_curso.get(programacao.pk) or concluidas.get(programacao.pk)
        saida_hora = viagem.horario_saida if viagem else programacao.horario_saida
        saida = timezone.make_aware(datetime.combine(hoje, saida_hora))
        # Saída real, se a viagem já começou: a previsão nos pontos parte dela.
        partida = timezone.localtime(rota.inicio) if rota and rota.inicio else None
        cartao = cartoes.get(programacao.pk)
        if cartao is None:
            veiculo = (rota.veiculo if rota and rota.veiculo_id else None) or (
                viagem.veiculo_efetivo if viagem else programacao.veiculo)
            motorista = (rota.motorista if rota and rota.motorista_id else None) or (
                viagem.motorista_efetivo if viagem else programacao.motorista)
            if rota and rota.ativa and rota.interrompida:
                situacao = ('interrompida', 'Interrompida')
            elif rota and rota.ativa:
                situacao = ('andamento', 'Em andamento')
            elif viagem and viagem.status == Viagem.STATUS_CANCELADA:
                situacao = ('cancelada', 'Cancelada')
            elif rota or (viagem and viagem.status == Viagem.STATUS_CONCLUIDA):
                situacao = ('concluida', 'Concluída')
            elif saida + timedelta(minutes=programacao.duracao_minutos) < agora:
                situacao = ('perdida', 'Não realizada')
            else:
                situacao = ('programada', 'Programada')
            duracao = timedelta(minutes=programacao.duracao_minutos)
            cartao = cartoes[programacao.pk] = {
                'programacao_id': programacao.pk,
                'saida': saida,
                'partida': partida,
                'ordem': partida or saida,
                'chegada': (partida or saida) + duracao,
                'linha': programacao.rota.nome,
                'sentido': programacao.rota.get_sentido_display(),
                'sentido_chave': programacao.rota.sentido,
                'turno': programacao.get_turno_display(),
                'placa': veiculo.placa if veiculo else '',
                'modelo': veiculo.modelo if veiculo else '',
                'motorista': motorista.usuario.get_full_name() if motorista else 'A definir',
                'situacao': situacao[0],
                'situacao_rotulo': situacao[1],
                'rota_id': rota.pk if rota else None,
                'alterada': bool(viagem and viagem.alterada),
                'motivo_cancelamento': viagem.motivo_cancelamento if viagem else '',
                'proxima': False,
                'alunos': [],
                '_horarios': _horarios_previstos(programacao, partida or saida),
            }
        registros = eventos.get((rota.pk, vinculo.aluno_id), []) if rota else []
        embarque = next((e for e in registros if e.tipo == 'embarque'), None)
        desembarque = next((e for e in reversed(registros) if e.tipo == 'desembarque'), None)
        if desembarque and (not embarque or desembarque.data_hora >= embarque.data_hora):
            estado = ('desembarcou', f'Desembarcou às {timezone.localtime(desembarque.data_hora):%H:%M}')
        elif embarque:
            estado = ('a_bordo', f'A bordo desde {timezone.localtime(embarque.data_hora):%H:%M}')
        elif cartao['situacao'] == 'concluida' and rota:
            estado = ('ausente', 'Não embarcou')
        elif cartao['situacao'] == 'cancelada':
            estado = ('cancelada', 'Viagem cancelada')
        elif cartao['situacao'] == 'perdida':
            estado = ('ausente', 'A viagem não saiu')
        else:
            estado = ('aguardando', 'Aguardando o ônibus')
        horarios = cartao['_horarios']
        cartao['alunos'].append({
            'nome': vinculo.aluno.nome,
            'primeiro_nome': vinculo.aluno.nome.split()[0],
            'foto': vinculo.aluno.foto_perfil,
            'embarque': vinculo.ponto_embarque.nome,
            'embarque_hora': horarios.get(vinculo.ponto_embarque_id),
            'desembarque': vinculo.ponto_desembarque.nome,
            'desembarque_hora': horarios.get(vinculo.ponto_desembarque_id),
            'estado': estado[0],
            'estado_rotulo': estado[1],
        })
    for cartao in cartoes.values():
        _concluida_para_a_familia(cartao)
    resultado = _ordem_para_a_familia(list(cartoes.values()))
    for cartao in resultado:
        del cartao['_horarios']
    # A próxima do dia ganha destaque: a primeira que ainda não saiu.
    proxima = next((c for c in resultado if c['situacao'] == 'programada' and c['saida'] >= agora - timedelta(minutes=15)), None)
    if proxima:
        proxima['proxima'] = True
    return resultado


MESES = ('janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto',
         'setembro', 'outubro', 'novembro', 'dezembro')
DIAS_SEMANA_LONGOS = ('Segunda-feira', 'Terça-feira', 'Quarta-feira', 'Quinta-feira', 'Sexta-feira',
                      'Sábado', 'Domingo')


def data_por_extenso(dia):
    """Sexta-feira, 18 de dezembro: sem depender do idioma configurado no Django."""
    return f'{DIAS_SEMANA_LONGOS[dia.weekday()]}, {dia.day} de {MESES[dia.month - 1]}'


def agenda_da_familia(responsavel, segunda, agora=None):
    """Agenda da semana dos filhos: cada dia, as viagens reservadas, com ponto e hora prevista.

    Vale a reserva de cada dia da semana; a viagem do dia diz se saiu, foi cancelada ou alterada.
    """
    from transporte.escala import DIAS_CURTOS, DIAS_LONGOS, inicio_da_semana
    from transporte.models import Viagem, VinculoTransporte
    from transporte.services import gerar_viagens_programadas

    agora = timezone.localtime(agora)
    hoje = agora.date()
    domingo = segunda + timedelta(days=6)
    if domingo >= hoje:
        gerar_viagens_programadas(max(segunda, hoje), domingo)
    filhos = list(Aluno.objects.filter(
        responsavel=responsavel, is_aprovado=True, deleted_at__isnull=True,
    ).order_by('nome'))
    vinculos = list(VinculoTransporte.objects.filter(
        aluno__in=filhos, ativo=True,
    ).select_related(
        'aluno', 'ponto_embarque', 'ponto_desembarque',
        'programacao__rota', 'programacao__veiculo', 'programacao__motorista__usuario',
    ).order_by('programacao__horario_saida', 'aluno__nome'))
    programacoes = {vinculo.programacao_id for vinculo in vinculos}
    viagens = {}
    for viagem in Viagem.objects.filter(
        programacao_id__in=programacoes, data__range=(segunda, domingo), extra=False,
    ).select_related('veiculo', 'motorista__usuario').order_by('pk'):
        viagens.setdefault((viagem.programacao_id, viagem.data), viagem)
    rotas = {}
    for rota in Rota.objects.filter(
        viagem__programacao_id__in=programacoes, viagem__data__range=(segunda, domingo),
    ).select_related('viagem').order_by('inicio'):
        rotas[(rota.viagem.programacao_id, rota.viagem.data)] = rota
    eventos = {}
    for evento in Evento.objects.filter(
        rota_id__in=[rota.pk for rota in rotas.values()], aluno__in=filhos,
    ).order_by('data_hora', 'pk'):
        eventos.setdefault((evento.rota_id, evento.aluno_id), []).append(evento)

    resumo_filhos = {filho.pk: {'viagens': 0, 'dias': set()} for filho in filhos}
    dias, avisos = [], 0
    for indice in range(7):
        dia = segunda + timedelta(days=indice)
        cartoes = {}
        for vinculo in vinculos:
            if vinculo.dia_semana != dia.weekday():
                continue
            programacao = vinculo.programacao
            chave = (programacao.pk, dia)
            viagem, rota = viagens.get(chave), rotas.get(chave)
            if viagem is None:
                continue  # a programação não roda nesse dia (inativa, ou a reserva é mais nova que ele)
            cartao = cartoes.get(programacao.pk)
            if cartao is None:
                saida_hora = viagem.horario_saida if viagem else programacao.horario_saida
                saida = timezone.make_aware(datetime.combine(dia, saida_hora))
                partida = timezone.localtime(rota.inicio) if rota and rota.inicio else None
                fim = (partida or saida) + timedelta(minutes=programacao.duracao_minutos)
                if viagem and viagem.status == Viagem.STATUS_CANCELADA:
                    situacao = ('cancelada', 'Cancelada')
                elif rota and rota.ativa and rota.interrompida:
                    situacao = ('interrompida', 'Interrompida')
                elif rota and rota.ativa:
                    situacao = ('andamento', 'Em andamento')
                elif rota or (viagem and viagem.status == Viagem.STATUS_CONCLUIDA):
                    situacao = ('concluida', 'Concluída')
                elif fim < agora:
                    situacao = ('perdida', 'Não realizada')
                else:
                    situacao = ('programada', '')
                veiculo = viagem.veiculo_efetivo if viagem else programacao.veiculo
                motorista = viagem.motorista_efetivo if viagem else programacao.motorista
                alterada = bool(viagem and viagem.alterada and situacao[0] != 'cancelada')
                if situacao[0] == 'cancelada' or alterada:
                    avisos += 1
                cartao = cartoes[programacao.pk] = {
                    'id': programacao.pk,
                    'saida': saida,
                    'chegada': fim,
                    'linha': programacao.rota.nome,
                    'sentido': programacao.rota.sentido,
                    'sentido_rotulo': programacao.rota.get_sentido_display(),
                    'placa': veiculo.placa if veiculo else '',
                    'motorista': motorista.usuario.get_full_name() if motorista else 'A definir',
                    'situacao': situacao[0],
                    'situacao_rotulo': situacao[1],
                    'alterada': alterada,
                    'motivo': (viagem.motivo_cancelamento if situacao[0] == 'cancelada'
                               else viagem.motivo_alteracao if alterada else '') if viagem else '',
                    'rota_id': rota.pk if rota and rota.ativa else None,
                    'alunos': [],
                    '_horarios': _horarios_previstos(programacao, partida or saida),
                }
            horarios = cartao['_horarios']
            registros = eventos.get((rota.pk, vinculo.aluno_id), []) if rota else []
            embarque = next((e for e in registros if e.tipo == 'embarque'), None)
            desembarque = next((e for e in reversed(registros) if e.tipo == 'desembarque'), None)
            if desembarque and (not embarque or desembarque.data_hora >= embarque.data_hora):
                estado = ('desembarcou', f'Desembarcou às {timezone.localtime(desembarque.data_hora):%H:%M}')
            elif embarque:
                estado = ('a_bordo', f'A bordo desde {timezone.localtime(embarque.data_hora):%H:%M}')
            elif cartao['situacao'] in ('concluida', 'perdida') and rota:
                estado = ('ausente', 'Não embarcou')
            else:
                estado = ('', '')
            cartao['alunos'].append({
                'id': vinculo.aluno_id,
                'nome': vinculo.aluno.nome,
                'primeiro_nome': vinculo.aluno.nome.split()[0],
                'foto': vinculo.aluno.foto_perfil,
                'embarque': vinculo.ponto_embarque.nome,
                'embarque_hora': horarios.get(vinculo.ponto_embarque_id),
                'desembarque': vinculo.ponto_desembarque.nome,
                'desembarque_hora': horarios.get(vinculo.ponto_desembarque_id),
                'estado': estado[0],
                'estado_rotulo': estado[1],
            })
            if cartao['situacao'] != 'cancelada':
                resumo_filhos[vinculo.aluno_id]['viagens'] += 1
                resumo_filhos[vinculo.aluno_id]['dias'].add(dia)
        for cartao in cartoes.values():
            _concluida_para_a_familia(cartao)
            if cartao['situacao'] == 'concluida':
                cartao['rota_id'] = None
        lista = _ordem_para_a_familia(list(cartoes.values()))
        for cartao in lista:
            del cartao['_horarios']
            cartao['filhos'] = ' '.join(str(aluno['id']) for aluno in cartao['alunos'])
        dias.append({
            'data': dia, 'curto': DIAS_CURTOS[dia.weekday()], 'longo': DIAS_LONGOS[dia.weekday()],
            'hoje': dia == hoje, 'passado': dia < hoje, 'viagens': lista, 'mes': MESES[dia.month - 1][:3],
            'ativas': sum(1 for cartao in lista if cartao['situacao'] != 'cancelada'),
        })
    atual = inicio_da_semana(hoje)
    return {
        'dias': dias,
        'filhos': [{
            'id': filho.pk, 'nome': filho.nome, 'primeiro_nome': filho.nome.split()[0],
            'foto': filho.foto_perfil,
            'viagens': resumo_filhos[filho.pk]['viagens'],
            'dias': len(resumo_filhos[filho.pk]['dias']),
        } for filho in filhos],
        'resumo': {
            'viagens': sum(dia['ativas'] for dia in dias),
            'dias': sum(1 for dia in dias if dia['ativas']),
            'avisos': avisos,
        },
        'e_atual': segunda == atual,
    }
