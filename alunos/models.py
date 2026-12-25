import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone

from alunos.cifra import CampoCifrado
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
    # Vetor do rosto (dado sensível): cifrado no banco, aberto só em memória.
    dados_faciais = CampoCifrado(blank=True, null=True)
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


def novo_codigo_termo():
    return f'TC-{timezone.localdate():%Y}-{secrets.token_hex(4).upper()}'


def _caminho_termo(instancia, nome):
    # Nome aleatório: o original costuma trazer o nome da criança.
    extensao = nome.rsplit('.', 1)[-1].lower()
    return f'termos/{secrets.token_hex(16)}.{extensao}'


class TermoConsentimento(models.Model):
    """Consentimento do responsável para tratar os dados do aluno (LGPD, arts. 8º, 11 e 14).

    Nasce antes do aluno: o rosto só é capturado depois do termo assinado. Guarda uma cópia
    dos nomes e do CPF, porque é a prova do consentimento e vive mais que o cadastro.
    """
    RASCUNHO, ENVIADO, DEVOLVIDO, ASSINADO = 'rascunho', 'enviado', 'devolvido', 'assinado'
    SUBSTITUIDO, REVOGADO, ENCERRADO = 'substituido', 'revogado', 'encerrado'
    SITUACOES = (
        (RASCUNHO, 'Aguardando assinatura'), (ENVIADO, 'Aguardando conferência'),
        (DEVOLVIDO, 'Devolvido para correção'), (ASSINADO, 'Assinado'),
        (SUBSTITUIDO, 'Substituído'), (REVOGADO, 'Revogado'), (ENCERRADO, 'Encerrado'),
    )
    ABERTAS = (RASCUNHO, ENVIADO, DEVOLVIDO)
    VINCULOS = (('mae', 'Mãe'), ('pai', 'Pai'), ('tutor', 'Tutor(a)'), ('guardiao', 'Guardião(ã)'))
    VINCULOS_COM_DOCUMENTO = ('tutor', 'guardiao')
    CANAIS = (
        ('presencial', 'Presencialmente'), ('email', 'E-mail'), ('telefone', 'Telefone'), ('carta', 'Carta'),
    )

    codigo = models.CharField(max_length=20, unique=True, default=novo_codigo_termo)
    versao = models.CharField(max_length=10)
    situacao = models.CharField(max_length=12, choices=SITUACOES, default=RASCUNHO, db_index=True)
    demonstracao = models.BooleanField(default=False)

    aluno = models.ForeignKey(Aluno, null=True, blank=True, on_delete=models.SET_NULL, related_name='termos')
    responsavel = models.ForeignKey(Responsavel, null=True, blank=True, on_delete=models.SET_NULL, related_name='termos')
    aluno_nome = models.CharField(max_length=100)
    aluno_nascimento = models.DateField()
    responsavel_nome = models.CharField(max_length=301)
    responsavel_cpf = models.CharField(max_length=11)
    vinculo = models.CharField(max_length=10, choices=VINCULOS)
    # Aluno com 18 anos ou mais: o titular assina e autoriza o responsável a acompanhar.
    titular_adulto = models.BooleanField(default=False)

    arquivo_responsavel = models.FileField(upload_to=_caminho_termo, null=True, blank=True)
    hash_responsavel = models.CharField(max_length=64, blank=True)
    documento_vinculo = models.FileField(upload_to=_caminho_termo, null=True, blank=True)
    enviado_em = models.DateTimeField(null=True, blank=True)
    enviado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    arquivo_final = models.FileField(upload_to=_caminho_termo, null=True, blank=True)
    hash_final = models.CharField(max_length=64, blank=True)
    assinatura_digital = models.BooleanField(default=False)
    # Leitura automática do último arquivo enviado: o texto é deste termo, e quem assinou digitalmente.
    leitura_confere = models.BooleanField(default=False)
    assinantes = models.CharField(max_length=300, blank=True)
    conferido_em = models.DateTimeField(null=True, blank=True)
    conferido_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    motivo_devolucao = models.CharField(max_length=500, blank=True)
    devolvido_em = models.DateTimeField(null=True, blank=True)

    revogado_em = models.DateTimeField(null=True, blank=True)
    revogado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    motivo_revogacao = models.CharField(max_length=500, blank=True)
    # Só quando a instituição registra um pedido feito fora do sistema.
    canal_revogacao = models.CharField(max_length=12, choices=CANAIS, blank=True)
    pedido_revogacao_em = models.DateField(null=True, blank=True)
    comprovante_revogacao = models.FileField(upload_to=_caminho_termo, null=True, blank=True)

    # Fim do tratamento: a partir daqui contam os prazos de guarda.
    encerrado_em = models.DateTimeField(null=True, blank=True, db_index=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    ARQUIVOS = ('arquivo_responsavel', 'documento_vinculo', 'arquivo_final', 'comprovante_revogacao')

    class Meta:
        ordering = ['-criado_em', '-pk']
        verbose_name = 'termo de consentimento'
        verbose_name_plural = 'termos de consentimento'

    def __str__(self):
        return f'{self.codigo} ({self.get_situacao_display()})'

    @property
    def cpf_formatado(self):
        c = self.responsavel_cpf
        return f'{c[:3]}.{c[3:6]}.{c[6:9]}-{c[9:]}' if len(c) == 11 else c

    @property
    def em_preparo(self):
        """Ainda pode ser baixado, assinado e enviado."""
        return self.situacao in self.ABERTAS or (self.situacao == self.ASSINADO and not self.aluno_id)

    @property
    def campo_do_documento(self):
        """Onde fica o documento principal: a versão final ou, antes dela, a do responsável."""
        if self.arquivo_final or self.conferido_em:
            return 'arquivo_final'
        return 'arquivo_responsavel'

    @property
    def documento(self):
        """Endereço do documento a mostrar ('final' ou 'responsavel'), ou vazio."""
        campo = self.campo_do_documento
        if getattr(self, campo) or (self.demonstracao and self.enviado_em):
            return 'final' if campo == 'arquivo_final' else 'responsavel'
        return ''

    @property
    def exige_documento(self):
        return self.vinculo in self.VINCULOS_COM_DOCUMENTO and not self.titular_adulto
