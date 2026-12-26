from django.contrib.auth import get_user_model
from django.shortcuts import redirect
from django.views.static import serve

from .models import RegistroAuditoria


class CienciaAvisoMiddleware:
    """Depois do login, a pessoa confirma a leitura do aviso de privacidade antes de usar o sistema."""

    LIVRES = {'ciencia_aviso', 'privacidade', 'logout', 'login'}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        # A marca nasce no login: quem já está no meio de uma viagem não é interrompido.
        if request.session.get('confirmar_aviso_privacidade') and request.user.is_authenticated:
            # Imagens locais (só em desenvolvimento) não têm nome de rota.
            if view is not serve and request.resolver_match.url_name not in self.LIVRES:
                return redirect('ciencia_aviso')


class AuditoriaMiddleware:
    """Registra ações que alteram dados sem armazenar conteúdo sensível do formulário."""

    METODOS_AUDITAVEIS = {'POST', 'PUT', 'PATCH', 'DELETE'}
    ROTAS_EXCLUIDAS = {'/transporte/api/gps/'}
    # Consultas enviadas por POST: não alteram dados e se repetem automaticamente.
    VIEWS_EXCLUIDAS = {'api_previsao_rota'}
    ACOES = {
        'login': 'Entrou no sistema',
        'logout': 'Saiu do sistema',
        'aprovar_cadastro': 'Aprovou um cadastro',
        'reprovar_cadastro': 'Reprovou um cadastro',
        'api_redefinir_senha_usuario': 'Redefiniu a senha de uma conta',
        'api_restaurar_usuario': 'Restaurou um perfil de usuário',
        'deletar_usuario': 'Excluiu um perfil de usuário',
        'iniciar_rota': 'Iniciou uma viagem',
        'finalizar_rota': 'Finalizou uma viagem',
        'resolver_rota_interrompida': 'Revisou uma viagem interrompida',
        'confirmar_ciencia_rota_encerrada': 'Confirmou ciência de uma viagem encerrada automaticamente',
        'api_reconhecimento': 'Registrou um evento de transporte',
        'gerenciar_veiculo': 'Cadastrou ou atualizou um veículo',
        'deletar_veiculo': 'Excluiu um veículo',
        'alterar_senha_propria': 'Alterou a própria senha',
        'ciencia_aviso': 'Confirmou a leitura do aviso de privacidade',
        'instituicao': 'Atualizou os dados da instituição',
        'cadastro_aluno': 'Iniciou o cadastro de um aluno',
        'cadastro_aluno_dados': 'Enviou foto e rosto de um aluno',
        'termo_detalhe': 'Enviou um termo de consentimento',
        'termo_devolver': 'Devolveu um termo de consentimento',
        'termo_descartar': 'Descartou um cadastro em andamento',
        'cadastro_cancelar': 'Cancelou um cadastro que aguardava aprovação',
        'termo_renovar': 'Gerou um novo termo de consentimento',
        'termo_revogar': 'Revogou uma autorização de uso de dados',
        'desembarque_revogado': 'Registrou o desembarque de aluno com autorização revogada',
    }

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        usuario_antes = getattr(request, 'user', None)
        id_antes = getattr(usuario_antes, 'pk', None) if getattr(usuario_antes, 'is_authenticated', False) else None
        email_antes = getattr(usuario_antes, 'email', '') if id_antes else ''

        response = self.get_response(request)

        if request.method not in self.METODOS_AUDITAVEIS or request.path_info in self.ROTAS_EXCLUIDAS:
            return response

        match = getattr(request, 'resolver_match', None)
        nome_view = match.url_name if match else ''
        if nome_view in self.VIEWS_EXCLUIDAS:
            return response

        usuario_depois = getattr(request, 'user', None)
        id_depois = getattr(usuario_depois, 'pk', None) if getattr(usuario_depois, 'is_authenticated', False) else None
        email_depois = getattr(usuario_depois, 'email', '') if id_depois else ''
        usuario_id = id_depois or id_antes
        usuario_email = email_depois or email_antes
        if not usuario_id:
            return response

        usuario = get_user_model().objects.filter(pk=usuario_id).first()
        acao = self.ACOES.get(nome_view)
        if nome_view in {'api_usuarios', 'api_usuario_detalhe'}:
            if request.method == 'DELETE':
                acao = 'Excluiu um perfil de usuário'
            elif request.method == 'POST':
                acao = 'Criou um perfil de usuário' if getattr(match, 'kwargs', {}).get('obj_id') is None else 'Atualizou um perfil de usuário'
        if not acao:
            acao = {
                'POST': 'Enviou uma ação',
                'PUT': 'Atualizou dados',
                'PATCH': 'Atualizou dados',
                'DELETE': 'Excluiu um registro',
            }[request.method]

        RegistroAuditoria.objects.create(
            usuario=usuario,
            usuario_email=usuario_email,
            acao=acao,
            caminho=request.path_info[:255],
            metodo=request.method,
            status_code=response.status_code,
            ip=request.META.get('REMOTE_ADDR') or None,
            user_agent=request.META.get('HTTP_USER_AGENT', '')[:512],
        )
        return response
