from datetime import timedelta

from alunos.models import Aluno
from django.db.models import F, OuterRef, Q, Subquery
from django.urls import reverse
from django.utils import timezone
from monitoramento.models import Evento
from monitoramento.models import OcorrenciaTransporte
from transporte.models import Rota


# Depois disso o aviso de revisão sai do sino; o registro continua no histórico da viagem.
PRAZO_AVISO_REVISAO = timedelta(days=7)


def _prioridade_aviso(aviso):
    enviada_em = aviso['enviada_em']
    return aviso.get('urgente', False), enviada_em.timestamp() if enviada_em else 0


def notificacoes_instituicao(request):
    usuario = request.user
    contexto = {
        'exibir_sino_instituicao': False,
        'exibir_sino_responsavel': False,
        'notificacoes_instituicao_alunos': [],
        'notificacoes_instituicao_rotas': [],
        'notificacoes_instituicao_ocorrencias': [],
        'notificacoes_instituicao_total': 0,
        'notificacoes_responsavel_aprovacoes': [],
        'notificacoes_responsavel_rotas': [],
        'notificacoes_responsavel_rotas_revisadas': [],
        'notificacoes_responsavel_total': 0,
        'notificacoes_historico': [],
    }
    if not usuario.is_authenticated:
        return contexto

    if usuario.is_superuser or hasattr(usuario, 'instituicao'):
        alunos = list(
            Aluno.objects.filter(
                is_aprovado=False,
                instituicao_notificacao_vista=False,
                deleted_at__isnull=True,
            ).select_related('responsavel__usuario').order_by('-instituicao_notificacao_enviada_em', '-pk')
        )
        # Rota pendente continua no aviso até a revisão, mesmo já visualizada.
        rotas = list(
            Rota.objects.filter(ativa=True, interrompida=True)
            .select_related('veiculo', 'motorista__usuario')
            .order_by('-interrompida_em', '-pk')
        )
        ocorrencias_transporte = list(
            OcorrenciaTransporte.objects.filter(
                alerta_instituicao=True, instituicao_vista=False,
            ).select_related(
                'viagem__programacao__veiculo', 'aluno',
            ).order_by('-criada_em', '-pk')[:10]
        )
        historico_alunos = Aluno.objects.filter(
            deleted_at__isnull=True,
        ).filter(
            Q(instituicao_notificacao_enviada_em__isnull=False)
            | Q(is_aprovado=False),
        ).select_related('responsavel__usuario').order_by(
            '-instituicao_notificacao_enviada_em', '-pk',
        )[:10]
        historico_rotas = rotas + list(Rota.objects.filter(
            interrompida_em__isnull=False,
        ).exclude(pk__in=[rota.pk for rota in rotas]).select_related(
            'veiculo',
        ).order_by('-interrompida_em', '-pk')[:10])
        historico = [
            {
                'tipo': 'aluno_instituicao',
                'titulo': aluno.nome,
                'mensagem': 'Cadastro aprovado' if aluno.is_aprovado else 'Cadastro aguardando análise',
                'enviada_em': aluno.instituicao_notificacao_enviada_em,
                'vista': aluno.instituicao_notificacao_vista or aluno.is_aprovado,
                'url': f"{reverse('painel_aprovacoes')}?categoria=aluno&foco={aluno.pk}",
                'url_vista': reverse('marcar_notificacao_aluno_vista', args=(aluno.pk,)),
            }
            for aluno in historico_alunos
        ]
        historico.extend(
            {
                'tipo': 'rota_instituicao',
                'titulo': f"Viagem #{rota.pk}" + (f" · {rota.veiculo.placa}" if rota.veiculo_id else ''),
                'mensagem': (
                    'Aguardando revisão de segurança' if rota.ativa
                    else 'Revisada pela instituição' if rota.resolvida_por_id
                    else 'Encerrada automaticamente, sem alunos a bordo'
                ),
                'enviada_em': rota.interrompida_em,
                'vista': rota.instituicao_notificacao_vista,
                'urgente': rota.ativa and rota.interrompida,
                'url': f"{reverse('mapa_unificado')}?contexto={'ativas' if rota.ativa else 'historico'}&rota={rota.pk}",
                'url_vista': reverse('marcar_notificacao_rota_vista', args=(rota.pk,)),
            }
            for rota in historico_rotas
        )
        historico.extend(
            {
                'tipo': 'ocorrencia_transporte',
                'titulo': (
                    f'{ocorrencia.get_tipo_display()}'
                    + (f' · {ocorrencia.aluno.nome}' if ocorrencia.aluno_id else '')
                ),
                'mensagem': (
                    ocorrencia.justificativa
                    or f"Veículo {ocorrencia.viagem.programacao.veiculo.placa}"
                ),
                'enviada_em': ocorrencia.criada_em,
                'vista': ocorrencia.instituicao_vista,
                'url': f"{reverse('painel_gestao_transporte')}?aba=ocorrencias",
                'url_vista': reverse('marcar_ocorrencia_transporte_vista', args=(ocorrencia.pk,)),
            }
            for ocorrencia in OcorrenciaTransporte.objects.filter(
                alerta_instituicao=True,
            ).select_related('viagem__programacao__veiculo', 'aluno').order_by(
                '-criada_em', '-pk',
            )[:10]
        )
        historico.sort(key=_prioridade_aviso, reverse=True)
        contexto.update({
            'exibir_sino_instituicao': True,
            'notificacoes_instituicao_alunos': alunos,
            'notificacoes_instituicao_rotas': rotas,
            'notificacoes_instituicao_ocorrencias': ocorrencias_transporte,
            'notificacoes_instituicao_total': len(alunos) + len(rotas) + len(ocorrencias_transporte),
            'notificacoes_historico': historico[:10],
        })

    if hasattr(usuario, 'responsavel'):
        responsavel = usuario.responsavel
        aprovados = list(Aluno.objects.filter(
            responsavel=responsavel,
            is_aprovado=True,
            responsavel_aprovacao_notificada=False,
            deleted_at__isnull=True,
        ).order_by('-responsavel_aprovacao_enviada_em', 'nome', 'pk'))
        ultimo_evento = Evento.objects.filter(
            aluno_id=OuterRef('aluno_id'), autorizado=True,
        ).exclude(tipo='desconhecido').order_by('-data_hora', '-pk').values('pk')[:1]
        eventos_a_bordo = Evento.objects.filter(
            aluno__responsavel=responsavel,
            tipo='embarque',
            autorizado=True,
            rota__ativa=True,
            rota__interrompida=True,
        ).annotate(ultimo_evento=Subquery(ultimo_evento)).filter(
            pk=F('ultimo_evento'),
        ).values_list('rota_id', flat=True)
        # Quem estava a bordo naquela viagem, mesmo que o aluno já tenha viajado de novo.
        ultimo_evento_na_rota = Evento.objects.filter(
            rota_id=OuterRef('rota_id'), aluno_id=OuterRef('aluno_id'), autorizado=True,
        ).exclude(tipo='desconhecido').order_by('-data_hora', '-pk').values('pk')[:1]
        eventos_revisados = Evento.objects.filter(
            aluno__responsavel=responsavel,
            tipo='embarque', autorizado=True,
            rota__ativa=False, rota__interrompida=True,
            rota__resolvida_por__isnull=False,
            rota__resolvida_em__gte=timezone.now() - PRAZO_AVISO_REVISAO,
            rota__responsaveis_notificados_revisao=False,
        ).annotate(ultimo_evento=Subquery(ultimo_evento_na_rota)).filter(
            pk=F('ultimo_evento'),
        ).values_list('rota_id', flat=True)
        rotas = list(
            Rota.objects.filter(pk__in=eventos_a_bordo)
            .select_related('veiculo', 'motorista__usuario')
            .order_by('-interrompida_em', '-pk')
        )
        rotas_revisadas = list(Rota.objects.filter(
            pk__in=eventos_revisados,
        ).select_related('veiculo', 'motorista__usuario', 'resolvida_por').distinct().order_by('-resolvida_em', '-pk'))
        for rota in rotas + rotas_revisadas:
            rota.alunos_do_responsavel = list(
                Evento.objects.filter(
                    rota=rota, aluno__responsavel=responsavel, tipo='embarque', autorizado=True,
                ).values_list('aluno__nome', flat=True).distinct()
            )
        historico_aprovacoes = Aluno.objects.filter(
            responsavel=responsavel, is_aprovado=True, deleted_at__isnull=True,
        ).filter(
            Q(responsavel_aprovacao_enviada_em__isnull=False)
            | Q(responsavel_aprovacao_notificada=False),
        ).order_by('-responsavel_aprovacao_enviada_em', 'nome', 'pk')[:10]
        historico = [
            {
                'tipo': 'aprovacao_responsavel',
                'titulo': f'{aluno.nome} foi aprovado(a)',
                'mensagem': 'A instituição concluiu a análise do cadastro.',
                'enviada_em': aluno.responsavel_aprovacao_enviada_em,
                'vista': aluno.responsavel_aprovacao_notificada,
                'url': reverse('home'),
                'url_vista': reverse('marcar_aviso_aprovacao_aluno_visto', args=(aluno.pk,)),
            }
            for aluno in historico_aprovacoes
        ]
        historico.extend(
            {
                'tipo': 'rota_responsavel',
                'titulo': f"A viagem em que {', '.join(rota.alunos_do_responsavel)} está",
                'mensagem': 'A instituição está verificando a situação.',
                'enviada_em': rota.interrompida_em,
                'vista': False,
                'urgente': True,
                'url': f"{reverse('mapa_unificado')}?contexto=ativas&rota={rota.pk}",
                'url_vista': '',
            }
            for rota in rotas
        )
        historico.extend(
            {
                'tipo': 'rota_revisada_responsavel',
                'titulo': f"A viagem em que {', '.join(rota.alunos_do_responsavel)} está foi verificada",
                'mensagem': rota.observacao_resolucao or 'A instituição concluiu a revisão.',
                'enviada_em': rota.resolvida_em,
                'vista': False,
                'url': f"{reverse('mapa_unificado')}?contexto=historico&rota={rota.pk}",
                'url_vista': '',
            }
            for rota in rotas_revisadas
        )
        historico.sort(key=_prioridade_aviso, reverse=True)
        contexto.update({
            'exibir_sino_responsavel': True,
            'notificacoes_responsavel_aprovacoes': aprovados,
            'notificacoes_responsavel_rotas': rotas,
            'notificacoes_responsavel_rotas_revisadas': rotas_revisadas,
            'notificacoes_responsavel_total': len(aprovados) + len(rotas) + len(rotas_revisadas),
            'notificacoes_historico': historico[:10],
        })
    return contexto
