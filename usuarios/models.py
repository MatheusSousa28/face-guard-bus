from django.db import models
from django.contrib.auth.models import AbstractUser
import uuid
import os

CORES_AVATAR = [
    ('#1d4ed8', 'Azul'),
    ('#6d28d9', 'Roxo'),
    ('#be185d', 'Rosa'),
    ('#b45309', 'Âmbar'),
    ('#15803d', 'Verde'),
    ('#0f766e', 'Turquesa'),
    ('#334155', 'Grafite'),
]

def renomear_foto_responsavel(instance, filename):
    extensao = filename.split('.')[-1]
    # Gera um nome como: 8f2a1b3c9d.jpg
    novo_nome = f"{uuid.uuid4().hex}.{extensao}"
    # Devolve o caminho completo: perfil_responsaveis/8f2a1b3c9d.jpg
    return os.path.join('perfil_responsaveis/', novo_nome)

def renomear_foto_motorista(instance, filename):
    extensao = filename.split('.')[-1]
    novo_nome = f"{uuid.uuid4().hex}.{extensao}"
    return os.path.join('perfil_motoristas/', novo_nome)

def renomear_foto_instituicao(instance, filename):
    extensao = filename.split('.')[-1]
    return os.path.join('perfil_instituicoes/', f'{uuid.uuid4().hex}.{extensao}')

class Usuario(AbstractUser):
    email = models.EmailField(unique=True)
    #este campo existe pra que cadastros de responsáveis e alunos sejam aprovados pela instituição
    is_aprovado = models.BooleanField(default=False)

    #sobrescrevendo o campo de username padrão do django para email
    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['username'] 

    first_name = models.CharField("primeiro nome", max_length=150, blank=False)
    last_name = models.CharField("sobrenome", max_length=150, blank=False)

    def __str__(self):
        return self.email

class Instituicao(models.Model):
    #oneToOneField liga este perfil diretamente ao usuário base de login
    usuario = models.OneToOneField(Usuario, on_delete=models.CASCADE)
    foto_perfil = models.ImageField(upload_to=renomear_foto_instituicao, null=True, blank=True)
    foto_perfil_mini = models.ImageField(upload_to='miniaturas/instituicoes/', null=True, blank=True)
    cor_avatar = models.CharField(max_length=7, choices=CORES_AVATAR, default='#334155')
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    
    class Meta:
        verbose_name_plural = "Instituições"

    def __str__(self):
        return f"Instituição: {self.usuario.first_name}"

class Responsavel(models.Model):
    CORES_AVATAR = CORES_AVATAR
    usuario = models.OneToOneField(Usuario, on_delete=models.CASCADE)
    cpf = models.CharField(max_length=11, unique=True)
    foto_perfil = models.ImageField(upload_to=renomear_foto_responsavel, null=True, blank=True)
    foto_perfil_mini = models.ImageField(upload_to='miniaturas/responsaveis/', null=True, blank=True)
    cor_avatar = models.CharField(max_length=7, choices=CORES_AVATAR, default='#1d4ed8')
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        verbose_name_plural = "Responsáveis"

    def __str__(self):
        return f"Responsável: {self.usuario.first_name}"

class Motorista(models.Model):
    usuario = models.OneToOneField(Usuario, on_delete=models.CASCADE)
    cpf = models.CharField(max_length=11, unique=True)
    foto_perfil = models.ImageField(upload_to=renomear_foto_motorista, null=True, blank=True)
    foto_perfil_mini = models.ImageField(upload_to='miniaturas/motoristas/', null=True, blank=True)
    cor_avatar = models.CharField(max_length=7, choices=CORES_AVATAR, default='#334155')
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)

    def __str__(self):
        return f"Motorista: {self.usuario.first_name}"


class RegistroAuditoria(models.Model):
    usuario = models.ForeignKey(
        Usuario, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='registros_auditoria',
    )
    usuario_email = models.EmailField(blank=True)
    acao = models.CharField(max_length=150)
    caminho = models.CharField(max_length=255)
    metodo = models.CharField(max_length=10)
    status_code = models.PositiveSmallIntegerField()
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=512, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-criado_em', '-pk']
        verbose_name = 'registro de auditoria'
        verbose_name_plural = 'registros de auditoria'

    def __str__(self):
        return f'{self.usuario_email or "Usuário removido"} — {self.acao}'
