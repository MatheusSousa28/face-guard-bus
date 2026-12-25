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

    # Leitura do aviso de privacidade (LGPD, art. 9º). É ciência, não consentimento.
    ciencia_aviso_versao = models.CharField(max_length=10, blank=True, default='', editable=False)
    ciencia_aviso_em = models.DateTimeField(null=True, blank=True, editable=False)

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

class DadosInstituicao(models.Model):
    """Dados da escola que aparecem no termo de consentimento. Registro único do sistema.

    O nome e o local no mapa continuam em transporte.LocalEscola, que os trajetos usam:
    assim existe um só lugar para cada informação.
    """
    OBRIGATORIOS = (
        ('razao_social', 'razão social'), ('cnpj', 'CNPJ'), ('endereco', 'endereço'),
        ('cidade', 'cidade'), ('uf', 'UF'), ('telefone', 'telefone'), ('email', 'e-mail'),
        ('privacidade_nome', 'responsável pela privacidade'), ('privacidade_email', 'e-mail de privacidade'),
        ('assinante_nome', 'quem assina o termo'), ('assinante_cargo', 'cargo de quem assina'),
    )

    razao_social = models.CharField(max_length=150, blank=True)
    cnpj = models.CharField(max_length=14, blank=True)
    endereco = models.CharField(max_length=200, blank=True)
    cidade = models.CharField(max_length=80, blank=True)
    uf = models.CharField(max_length=2, blank=True)
    telefone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    privacidade_nome = models.CharField(max_length=150, blank=True)
    privacidade_email = models.EmailField(blank=True)
    assinante_nome = models.CharField(max_length=150, blank=True)
    assinante_cargo = models.CharField(max_length=80, blank=True)
    logo = models.ImageField(upload_to='logos_instituicao/', null=True, blank=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'dados da instituição'
        verbose_name_plural = 'dados da instituição'

    def __str__(self):
        return self.razao_social or 'Dados da instituição'

    def save(self, *args, **kwargs):
        self.pk = 1  # sempre o mesmo registro
        super().save(*args, **kwargs)

    @classmethod
    def atual(cls):
        return cls.objects.filter(pk=1).first() or cls(pk=1)

    @property
    def nome(self):
        from transporte.pedidos import local_da_escola
        local = local_da_escola()
        return local['nome'] if local else ''

    @property
    def cnpj_formatado(self):
        c = self.cnpj
        return f'{c[:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:]}' if len(c) == 14 else c

    def pendencias(self):
        """O que falta preencher para gerar termos."""
        faltam = [] if self.nome else ['nome e local da escola']
        return faltam + [rotulo for campo, rotulo in self.OBRIGATORIOS if not getattr(self, campo)]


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


class Notificacao(models.Model):
    """Aviso guardado para a tela de notificações.

    É mantido em dia a partir do estado do sistema (cadastros, viagens e ocorrências) por
    usuarios.notificacoes, e some depois de 30 dias, salvo se ainda aguardar ação.
    """

    PUBLICO_INSTITUICAO = 'instituicao'
    PUBLICO_RESPONSAVEL = 'responsavel'
    PUBLICO_MOTORISTA = 'motorista'
    PUBLICOS = (
        (PUBLICO_INSTITUICAO, 'Instituição'), (PUBLICO_RESPONSAVEL, 'Responsável'),
        (PUBLICO_MOTORISTA, 'Motorista'),
    )
    CATEGORIAS = (('viagens', 'Viagens'), ('cadastros', 'Cadastros'), ('ocorrencias', 'Ocorrências'))
    NIVEIS = (('critico', 'Crítico'), ('importante', 'Importante'), ('informativo', 'Informativo'))

    chave = models.CharField(max_length=80, unique=True)
    publico = models.CharField(max_length=12, choices=PUBLICOS)
    # Só nas do responsável e do motorista; as da instituição são compartilhadas pela equipe.
    destinatario = models.ForeignKey(
        Usuario, null=True, blank=True, on_delete=models.CASCADE, related_name='notificacoes',
    )
    categoria = models.CharField(max_length=12, choices=CATEGORIAS)
    nivel = models.CharField(max_length=12, choices=NIVEIS)
    titulo = models.CharField(max_length=160)
    mensagem = models.CharField(max_length=500, blank=True)
    url = models.CharField(max_length=300, blank=True)
    # Título e mensagem sem acentos e em minúsculas: a pesquisa encontra "joao" em "João".
    texto_busca = models.CharField(max_length=700, blank=True, default='')
    requer_acao = models.BooleanField(default=False)
    criada_em = models.DateTimeField(db_index=True)
    lida_em = models.DateTimeField(null=True, blank=True)
    resolvida_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-criada_em', '-pk']
        indexes = [models.Index(fields=['publico', 'destinatario', '-criada_em'])]
        verbose_name = 'notificação'
        verbose_name_plural = 'notificações'

    def __str__(self):
        return self.titulo

    @property
    def aguardando_acao(self):
        return self.requer_acao and self.resolvida_em is None
