"""Menu lateral e migalhas de pão, montados no servidor para cada perfil."""

from django.urls import reverse


from . import notificacoes
from .context_processors import preparar

# nome da rota -> (rótulo, nome da rota "pai" na hierarquia de navegação)
HIERARQUIA = {
    'home': ('Início', None),
    'mapa_unificado': ('Acompanhamento da frota', 'home'),
    'revisoes_viagens': ('Revisões de viagens', 'mapa_unificado'),
    'notificacoes': ('Notificações', 'home'),
    'painel_aprovacoes': ('Aprovações', 'home'),
    'editar_cadastro_pendente': ('Editar cadastro pendente', 'painel_aprovacoes'),
    'painel_usuarios': ('Usuários', 'home'),
    'usuario_novo': ('Novo usuário', 'painel_usuarios'),
    'usuario_editar': ('Editar usuário', 'painel_usuarios'),
    'usuario_senha': ('Redefinir senha', 'painel_usuarios'),
    'painel_veiculos': ('Frota', 'home'),
    'novo_veiculo': ('Novo veículo', 'painel_veiculos'),
    'editar_veiculo': ('Editar veículo', 'painel_veiculos'),
    'painel_gestao_transporte': ('Transporte', 'home'),
    'analisar_aluno_pendente': ('Analisar aluno', 'painel_aprovacoes'),
    'editar_reservas_aluno': ('Reservas do aluno', 'painel_gestao_transporte'),
    'nova_rota_planejada': ('Novo trajeto', 'painel_gestao_transporte'),
    'editar_rota_planejada': ('Editar trajeto', 'painel_gestao_transporte'),
    'nova_programacao_transporte': ('Nova programação', 'painel_gestao_transporte'),
    'viagem_extra_nova': ('Nova viagem extra', 'painel_gestao_transporte'),
    'editar_perfil': ('Meu perfil', 'home'),
    'alterar_senha_propria': ('Alterar senha', 'editar_perfil'),
    'cadastro_aluno': ('Cadastrar aluno', 'home'),
    'cadastro_aluno_dados': ('Foto e rosto', 'cadastro_aluno'),
    'privacidade_familia': ('Privacidade', 'home'),
    'meus_alunos': ('Meus alunos', 'home'),
    'instituicao': ('Instituição', 'home'),
    'termos_instituicao': ('Termos', 'instituicao'),
    'editar_aluno_responsavel': ('Editar aluno', 'meus_alunos'),
    'ocorrencias_motorista': ('Ocorrências', 'home'),
    'escala_motoristas': ('Escala', 'home'),
    'agenda_familia': ('Agenda da semana', 'home'),
}

# Telas que acendem cada item do menu lateral.
GRUPOS = {
    'home': {'home'},
    'mapa_unificado': {'mapa_unificado'},
    'revisoes_viagens': {'revisoes_viagens'},
    'notificacoes': {'notificacoes'},
    'painel_aprovacoes': {'painel_aprovacoes', 'editar_cadastro_pendente', 'analisar_aluno_pendente'},
    'painel_veiculos': {'painel_veiculos', 'novo_veiculo', 'editar_veiculo'},
    'painel_gestao_transporte': {
        'painel_gestao_transporte', 'editar_reservas_aluno', 'nova_rota_planejada',
        'editar_rota_planejada', 'nova_programacao_transporte', 'viagem_extra_nova',
        'programacao_detalhe', 'editar_programacao', 'migrar_reservas_programacao', 'editar_viagem', 'local_escola',
    },
    'painel_usuarios': {'painel_usuarios', 'cadastro_aluno', 'usuario_novo', 'usuario_editar', 'usuario_senha'},
    'cadastro_aluno': {'cadastro_aluno', 'cadastro_aluno_dados'},
    'meus_alunos': {'meus_alunos', 'editar_aluno_responsavel'},
    'privacidade_familia': {'privacidade_familia', 'termo_detalhe'},
    'instituicao': {'instituicao', 'termos_instituicao', 'termo_detalhe'},
    'editar_perfil': {'editar_perfil', 'alterar_senha_propria'},
}


def _itens(usuario):
    if usuario.is_superuser or hasattr(usuario, 'instituicao'):
        return [
            ('home', 'Início', 'home'), ('mapa_unificado', 'Mapa da frota', 'map'),
            ('revisoes_viagens', 'Revisões', 'shield'), ('notificacoes', 'Notificações', 'bell'),
            ('painel_aprovacoes', 'Aprovações', 'approve'), ('painel_veiculos', 'Frota', 'bus'),
            ('painel_gestao_transporte', 'Transporte', 'route'), ('escala_motoristas', 'Escala', 'calendar'),
            ('painel_usuarios', 'Usuários', 'users'), ('instituicao', 'Instituição', 'school'),
            ('editar_perfil', 'Meu perfil', 'user'),
        ]
    if hasattr(usuario, 'motorista'):
        # A câmera fica dentro do cartão da viagem em andamento, no Início; não tem item próprio.
        itens = [('home', 'Início', 'home')]
        if usuario.is_aprovado:
            itens += [('escala_motoristas', 'Minha escala', 'calendar'), ('ocorrencias_motorista', 'Ocorrências', 'alert'), ('notificacoes', 'Notificações', 'bell')]
        return itens + [('editar_perfil', 'Meu perfil', 'user')]
    if hasattr(usuario, 'responsavel'):
        return [
            ('home', 'Início', 'home'), ('mapa_unificado', 'Acompanhar viagem', 'map'),
            ('meus_alunos', 'Meus alunos', 'users'), ('agenda_familia', 'Agenda', 'calendar'),
            ('notificacoes', 'Notificações', 'bell'), ('cadastro_aluno', 'Cadastrar aluno', 'user-plus'),
            ('privacidade_familia', 'Privacidade', 'shield'), ('editar_perfil', 'Meu perfil', 'user'),
        ]
    return [('home', 'Início', 'home'), ('editar_perfil', 'Meu perfil', 'user')]


def navegacao(request):
    usuario = request.user
    if not usuario.is_authenticated:
        return {}
    atual = getattr(request.resolver_match, 'url_name', None)
    # Contadores do menu: o que aguarda ação em cada tela.
    contagens = {}
    dados = preparar(request)
    if dados is not None:
        contagens['notificacoes'] = dados['nao_lidas']
        if notificacoes.e_da_instituicao(usuario):
            contagens['revisoes_viagens'] = dados['pendentes_viagens']
            contagens['painel_aprovacoes'] = notificacoes.cadastros_pendentes()
            contagens['instituicao'] = notificacoes.termos_para_conferir().count()
        elif notificacoes.e_motorista(usuario):
            contagens['ocorrencias_motorista'] = notificacoes.ocorrencias_do_motorista(
                usuario.motorista,
            ).filter(justificativa='').count()
    menu = [
        {
            'url': reverse(nome), 'rotulo': rotulo, 'icone': icone,
            'ativo': atual in GRUPOS.get(nome, {nome}),
            'contagem': contagens.get(nome, 0),
        }
        for nome, rotulo, icone in _itens(usuario)
    ]
    migalhas, nome = [], atual
    # Telas com trilha própria (rótulos com o nome do item e links com argumento) a deixam no request.
    if getattr(request, 'migalhas', None):
        migalhas, nome = list(request.migalhas), None
    while nome in HIERARQUIA:
        rotulo, pai = HIERARQUIA[nome]
        try:
            url = reverse(nome)
        except Exception:  # rotas com argumento (editar) não têm endereço próprio na trilha
            url = ''
        migalhas.insert(0, {'rotulo': rotulo, 'url': url})
        nome = pai
    ativo = next((m for m in menu if m['ativo']), None)
    return {
        'menu_lateral': menu,
        'migalhas': migalhas if len(migalhas) > 1 else [],
        'titulo_secao': ativo['rotulo'] if ativo else 'FaceGuard Bus',
    }
