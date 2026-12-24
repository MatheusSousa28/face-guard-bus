"""Dados das notificações usados em todas as páginas: sino, prévia e faixa de alerta crítico."""

from django.urls import reverse

from . import notificacoes

# Telas que já mostram o próprio alerta de viagens pendentes, atualizado ao vivo.
TELAS_COM_ALERTA_PROPRIO = {'revisoes_viagens', 'mapa_unificado'}


def preparar(request):
    """Sincroniza uma única vez por requisição e devolve o que as páginas precisam."""
    if hasattr(request, '_notificacoes'):
        return request._notificacoes
    usuario = request.user
    dados = None
    if notificacoes.recebe_notificacoes(usuario):
        notificacoes.sincronizar(usuario)
        visiveis = notificacoes.visiveis(usuario)
        nao_lidas = visiveis.filter(lida_em__isnull=True)
        criticas = list(visiveis.filter(nivel='critico', requer_acao=True, resolvida_em__isnull=True))
        dados = {
            'nao_lidas': nao_lidas.count(),
            'recentes': list(nao_lidas[:5]),
            'criticas': criticas,
            'pendentes_viagens': visiveis.filter(
                categoria='viagens', requer_acao=True, resolvida_em__isnull=True,
            ).count(),
        }
    request._notificacoes = dados
    return dados


def notificacoes_do_usuario(request):
    dados = preparar(request)
    if dados is None:
        return {'exibir_sino': False}
    usuario = request.user
    da_instituicao = notificacoes.e_da_instituicao(usuario)
    tela = getattr(request.resolver_match, 'url_name', None)
    criticas = dados['criticas']
    alerta = None
    if criticas and not (da_instituicao and tela in TELAS_COM_ALERTA_PROPRIO):
        if da_instituicao:
            total = len(criticas)
            alerta = {
                'titulo': (
                    '1 viagem interrompida aguardando revisão' if total == 1
                    else f'{total} viagens interrompidas aguardando revisão'
                ),
                'mensagem': 'Pode haver alunos a bordo. Verifique a situação e registre a revisão.',
                'url': criticas[0].url if total == 1 else f"{reverse('revisoes_viagens')}?aba=pendentes",
                'acao': 'Revisar agora',
            }
        else:
            alerta = {
                'titulo': criticas[0].titulo if len(criticas) == 1 else f'{len(criticas)} viagens interrompidas com seus alunos a bordo',
                'mensagem': criticas[0].mensagem,
                'url': criticas[0].url if len(criticas) == 1 else reverse('notificacoes'),
                'acao': 'Acompanhar viagem' if len(criticas) == 1 else 'Ver notificações',
            }
    return {
        'exibir_sino': True,
        'notificacoes_nao_lidas': dados['nao_lidas'],
        'notificacoes_recentes': dados['recentes'],
        'alerta_critico': alerta,
        'notificacoes_rotulo_aguardando': notificacoes.rotulo_aguardando(usuario),
    }


def gps_do_motorista(request):
    """Liga o envio do GPS em todas as telas do motorista que está com uma viagem em andamento."""
    usuario = getattr(request, 'user', None)
    if not (usuario and usuario.is_authenticated and usuario.is_aprovado and hasattr(usuario, 'motorista')):
        return {}
    from transporte.models import Rota
    return {'gps_motorista_ativo': Rota.objects.filter(
        motorista=usuario.motorista, ativa=True, interrompida=False,
    ).exists()}
