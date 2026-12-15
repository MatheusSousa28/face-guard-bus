from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend


class PerfilBackend(ModelBackend):
    """Traz o usuário já com o perfil, evitando uma consulta por tipo em cada tela."""

    def get_user(self, user_id):
        usuario = get_user_model()._default_manager.select_related(
            'instituicao', 'motorista', 'responsavel',
        ).filter(pk=user_id).first()
        return usuario if usuario and self.user_can_authenticate(usuario) else None
