from django.db import models
from django.utils import timezone
from usuarios.models import Responsavel

class Aluno(models.Model):
    TURNOS_ESTUDO = (
        ('manha', 'Manhã'),
        ('tarde', 'Tarde'),
        ('noite', 'Noite'),
        ('integral_manha_tarde', 'Integral (manhã até tarde)'),
        ('integral_tarde_noite', 'Integral (tarde até noite)'),
    )
    nome = models.CharField(max_length=100)
    data_nascimento = models.DateField()
    turno_estudo = models.CharField(max_length=32, choices=TURNOS_ESTUDO, blank=True)
    #fk para o responsavel pelo aluno
    responsavel = models.ForeignKey(Responsavel, on_delete=models.CASCADE, related_name='alunos')
    # O que o responsável pediu no cadastro: dias e ponto da ida e da volta.
    pedido_transporte = models.JSONField(null=True, blank=True)
    #campo para armazenar dados faciais dos alunos
    dados_faciais = models.TextField(blank=True, null=True) 
    #campo para a foto visual que aparecerá no painel
    foto_perfil = models.ImageField(upload_to='perfil_alunos/', null=False, blank=False)
    # Versão pequena da foto para avatares e listas.
    foto_perfil_mini = models.ImageField(upload_to='miniaturas/alunos/', null=True, blank=True)
    #campo de aprovação de cadastro pela instituição
    is_aprovado = models.BooleanField(default=False)
    instituicao_notificacao_vista = models.BooleanField(default=False, db_index=True)
    instituicao_notificacao_enviada_em = models.DateTimeField(null=True, blank=True, db_index=True)
    responsavel_aprovacao_notificada = models.BooleanField(default=True)
    responsavel_aprovacao_enviada_em = models.DateTimeField(null=True, blank=True, db_index=True)
    termo_consentimento = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)

    def save(self, *args, **kwargs):
        if self._state.adding:
            agora = timezone.now()
            if not self.is_aprovado and self.instituicao_notificacao_enviada_em is None:
                self.instituicao_notificacao_enviada_em = agora
            if self.is_aprovado and not self.responsavel_aprovacao_notificada:
                if self.responsavel_aprovacao_enviada_em is None:
                    self.responsavel_aprovacao_enviada_em = agora
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.nome} (resp: {self.responsavel.usuario.first_name})"
