from pathlib import Path
from uuid import uuid4

from django.db import models
from django.db.models import Q
from usuarios.models import Motorista
from alunos.models import Aluno
from usuarios.models import CORES_AVATAR

# Tons usados no ícone e no fundo do card de ônibus sem foto, na linha dos cards do painel.
TONS_AZUIS_VEICULO = ('#1e3a8a', '#1d4ed8', '#0369a1', '#2563eb', '#0284c7', '#172554', '#3b82f6')


class Veiculo(models.Model):
    modelo = models.CharField(max_length=100)
    capacidade = models.IntegerField()
    placa = models.CharField(max_length=10, unique=True)
    cor = models.CharField(max_length=30)
    cor_avatar = models.CharField(max_length=7, choices=CORES_AVATAR, default='#1d4ed8')
    foto = models.ImageField(upload_to='fotos_veiculos/', null=True, blank=True)
    foto_mini = models.ImageField(upload_to='miniaturas/veiculos/', null=True, blank=True)
    ativo = models.BooleanField(default=True)
        
    # Muitos-para-Muitos: Cria a tabela intermediária automaticamente
    alunos_autorizados = models.ManyToManyField(Aluno, related_name='veiculos', blank=True)
    motoristas_autorizados = models.ManyToManyField(Motorista, related_name='veiculos', blank=True)

    @property
    def tom_azul(self):
        return TONS_AZUIS_VEICULO[(self.pk or 1) % len(TONS_AZUIS_VEICULO)]

    def __str__(self):
        return f"{self.modelo} ({self.placa})"


class RotaPlanejada(models.Model):
    """Trajeto reutilizável, sem vínculo obrigatório com ônibus ou turno."""

    SENTIDO_IDA = 'ida'
    SENTIDO_VOLTA = 'volta'
    SENTIDOS = (
        (SENTIDO_IDA, 'Ida'),
        (SENTIDO_VOLTA, 'Volta'),
    )

    nome = models.CharField(max_length=120)
    sentido = models.CharField(max_length=8, choices=SENTIDOS)
    trajeto = models.JSONField(default=list, blank=True)
    ativa = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['nome', 'sentido', 'pk']

    def __str__(self):
        return f'{self.nome} ({self.get_sentido_display()})'


class ParadaRota(models.Model):
    rota = models.ForeignKey(RotaPlanejada, on_delete=models.CASCADE, related_name='paradas')
    nome = models.CharField(max_length=120)
    ordem = models.PositiveSmallIntegerField()
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)

    class Meta:
        ordering = ['ordem', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['rota', 'ordem'], name='unq_ordem_parada_rota'),
        ]

    def __str__(self):
        return f'{self.rota}: {self.ordem}. {self.nome}'


def resumo_dias(dias):
    """Dias da semana abreviados: 'Seg a Sex' para a semana útil completa."""
    dias = sorted(set(dias or []))
    if dias == [0, 1, 2, 3, 4]:
        return 'Seg a Sex'
    if dias == list(range(7)):
        return 'Todos os dias'
    nomes = ('Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom')
    return ', '.join(nomes[dia] for dia in dias if dia in range(7))


class ProgramacaoTransporte(models.Model):
    TURNO_MANHA = 'manha'
    TURNO_TARDE = 'tarde'
    TURNO_NOITE = 'noite'
    TURNO_INTEGRAL_MANHA_TARDE = 'integral_manha_tarde'
    TURNO_INTEGRAL_TARDE_NOITE = 'integral_tarde_noite'
    TURNOS = (
        (TURNO_MANHA, 'Manhã'),
        (TURNO_TARDE, 'Tarde'),
        (TURNO_NOITE, 'Noite'),
        (TURNO_INTEGRAL_MANHA_TARDE, 'Integral (manhã até tarde)'),
        (TURNO_INTEGRAL_TARDE_NOITE, 'Integral (tarde até noite)'),
    )
    DIAS_SEMANA = (
        (0, 'Segunda-feira'),
        (1, 'Terça-feira'),
        (2, 'Quarta-feira'),
        (3, 'Quinta-feira'),
        (4, 'Sexta-feira'),
        (5, 'Sábado'),
        (6, 'Domingo'),
    )

    veiculo = models.ForeignKey(Veiculo, on_delete=models.PROTECT, related_name='programacoes')
    rota = models.ForeignKey(RotaPlanejada, on_delete=models.PROTECT, related_name='programacoes')
    motorista = models.ForeignKey(
        Motorista, on_delete=models.PROTECT, related_name='programacoes_transporte',
    )
    turno = models.CharField(max_length=32, choices=TURNOS)
    horario_saida = models.TimeField()
    duracao_minutos = models.PositiveSmallIntegerField()
    dias_semana = models.JSONField(default=list)
    ativa = models.BooleanField(default=True)
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['horario_saida', 'pk']

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.duracao_minutos < 1 or self.duracao_minutos > 1440:
            raise ValidationError({'duracao_minutos': 'A duração deve estar entre 1 e 1440 minutos.'})
        if not isinstance(self.dias_semana, list) or not self.dias_semana:
            raise ValidationError({'dias_semana': 'Selecione ao menos um dia da semana.'})
        if any(type(dia) is not int or dia not in range(7) for dia in self.dias_semana):
            raise ValidationError({'dias_semana': 'A lista de dias da semana é inválida.'})
        if self.rota_id and not self.rota.ativa:
            raise ValidationError({'rota': 'O trajeto está inativo.'})
        if self.veiculo_id and self.motorista_id:
            if not self.veiculo.ativo:
                raise ValidationError({'veiculo': 'O ônibus está inativo.'})
            if not self.veiculo.motoristas_autorizados.filter(pk=self.motorista_id).exists():
                raise ValidationError({'motorista': 'O motorista não está autorizado para este veículo.'})

    @property
    def dias_resumo(self):
        """Dias de operação abreviados: 'Seg a Sex' para a semana útil completa."""
        return resumo_dias(self.dias_semana)

    def __str__(self):
        return f'{self.rota} · {self.veiculo} · {self.get_turno_display()}'


class VinculoTransporte(models.Model):
    """Reserva recorrente de um aluno em uma programação e em seus trechos."""

    aluno = models.ForeignKey(Aluno, on_delete=models.CASCADE, related_name='vinculos_transporte')
    programacao = models.ForeignKey(
        ProgramacaoTransporte, on_delete=models.PROTECT, related_name='vinculos_alunos',
    )
    dia_semana = models.PositiveSmallIntegerField(choices=ProgramacaoTransporte.DIAS_SEMANA)
    ponto_embarque = models.ForeignKey(
        ParadaRota, on_delete=models.PROTECT, related_name='vinculos_embarque',
    )
    ponto_desembarque = models.ForeignKey(
        ParadaRota, on_delete=models.PROTECT, related_name='vinculos_desembarque',
    )
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['aluno__nome', 'dia_semana', 'pk']
        constraints = [
            models.UniqueConstraint(
                fields=['aluno', 'programacao', 'dia_semana'],
                condition=Q(ativo=True),
                name='unq_vinculo_ativo_aluno_prog_dia',
            ),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError

        if not self.programacao_id:
            return
        paradas = self.programacao.rota.paradas
        if self.ponto_embarque_id and self.ponto_desembarque_id:
            embarque = paradas.filter(pk=self.ponto_embarque_id).first()
            desembarque = paradas.filter(pk=self.ponto_desembarque_id).first()
            if not embarque or not desembarque:
                raise ValidationError('Os pontos devem pertencer ao trajeto da programação.')
            if embarque.ordem >= desembarque.ordem:
                raise ValidationError({
                    'ponto_desembarque': 'O desembarque deve ocorrer depois do embarque no sentido do trajeto.',
                })
        if self.dia_semana not in self.programacao.dias_semana:
            raise ValidationError({'dia_semana': 'A programação não opera neste dia da semana.'})

    def __str__(self):
        return f'{self.aluno} · {self.programacao} · {self.get_dia_semana_display()}'


class Viagem(models.Model):
    STATUS_PROGRAMADA = 'programada'
    STATUS_EM_ANDAMENTO = 'em_andamento'
    STATUS_CONCLUIDA = 'concluida'
    STATUS_CANCELADA = 'cancelada'
    STATUS = (
        (STATUS_PROGRAMADA, 'Programada'),
        (STATUS_EM_ANDAMENTO, 'Em andamento'),
        (STATUS_CONCLUIDA, 'Concluída'),
        (STATUS_CANCELADA, 'Cancelada'),
    )

    programacao = models.ForeignKey(
        ProgramacaoTransporte, on_delete=models.PROTECT, related_name='viagens',
    )
    data = models.DateField()
    horario_saida = models.TimeField()
    status = models.CharField(max_length=16, choices=STATUS, default=STATUS_PROGRAMADA)
    extra = models.BooleanField(default=False)
    substitui = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.SET_NULL, related_name='substitutas',
    )
    motivo_cancelamento = models.CharField(max_length=500, blank=True)
    motivo_extra = models.CharField(max_length=500, blank=True)
    # Troca só deste dia (ônibus quebrado, motorista de folga). Vazio usa o da programação.
    veiculo = models.ForeignKey(
        'Veiculo', null=True, blank=True, on_delete=models.PROTECT, related_name='viagens_avulsas',
    )
    motorista = models.ForeignKey(
        'usuarios.Motorista', null=True, blank=True, on_delete=models.PROTECT, related_name='viagens_avulsas',
    )
    motivo_alteracao = models.CharField(max_length=500, blank=True)
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['data', 'horario_saida', 'pk']
        constraints = [
            models.UniqueConstraint(
                fields=['programacao', 'data'],
                condition=Q(extra=False),
                name='unq_viagem_regular_programacao_data',
            ),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.substitui_id and (
            self.substitui.programacao_id != self.programacao_id
            or self.substitui.data != self.data
        ):
            raise ValidationError({'substitui': 'A viagem substituída deve ser da mesma programação e data.'})
        if self.status == self.STATUS_CANCELADA and not self.motivo_cancelamento.strip():
            raise ValidationError({'motivo_cancelamento': 'Informe o motivo do cancelamento.'})
        if self.extra and not self.motivo_extra.strip():
            raise ValidationError({'motivo_extra': 'Informe o motivo da viagem extra.'})

    def __str__(self):
        return f'{self.programacao} · {self.data:%d/%m/%Y} · {self.get_status_display()}'

    # O ônibus e o motorista que de fato fazem esta viagem.
    @property
    def veiculo_efetivo(self):
        return self.veiculo if self.veiculo_id else self.programacao.veiculo

    @property
    def veiculo_efetivo_id(self):
        return self.veiculo_id or self.programacao.veiculo_id

    @property
    def motorista_efetivo(self):
        return self.motorista if self.motorista_id else self.programacao.motorista

    @property
    def motorista_efetivo_id(self):
        return self.motorista_id or self.programacao.motorista_id

    @property
    def alterada(self):
        return bool(self.veiculo_id or self.motorista_id or self.motivo_alteracao)

    @staticmethod
    def do_motorista(motorista):
        """Filtro das viagens que o motorista dirige: as dele na programação e as passadas a ele no dia."""
        return Q(motorista=motorista) | Q(motorista__isnull=True, programacao__motorista=motorista)


class LocalEscola(models.Model):
    """Onde fica a escola: fim de toda ida e começo de toda volta.

    Registro único do sistema. As contas da instituição são da equipe, não a escola,
    por isso o local não mora em perfil nenhum.
    """
    nome = models.CharField(max_length=120)
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'local da escola'
        verbose_name_plural = 'local da escola'

    def __str__(self):
        return self.nome

    def save(self, *args, **kwargs):
        self.pk = 1  # sempre o mesmo registro
        super().save(*args, **kwargs)

    @classmethod
    def atual(cls):
        return cls.objects.filter(pk=1).first()


class ConfiguracaoFrota(models.Model):
    chave = models.CharField(max_length=80, primary_key=True)
    aplicado = models.BooleanField(default=False)
    # Dados guardados junto com a marca, como o desvio calculado de um trajeto da demonstração.
    dados = models.JSONField(default=dict, blank=True)

class Rota(models.Model):
    # Execução legada mantida para preservar o histórico e os fluxos existentes.
    veiculo = models.ForeignKey(Veiculo, on_delete=models.SET_NULL, null=True, blank=True)
    motorista = models.ForeignKey(Motorista, on_delete=models.SET_NULL, null=True, blank=True)
    viagem = models.OneToOneField(
        Viagem, on_delete=models.SET_NULL, null=True, blank=True, related_name='execucao',
    )
    inicio = models.DateTimeField(null=True, blank=True)
    fim = models.DateTimeField(null=True, blank=True)
    ativa = models.BooleanField(default=False)
    interrompida = models.BooleanField(default=False)
    interrompida_em = models.DateTimeField(null=True, blank=True)
    # O sistema encerrou ao ver o ônibus vazio e parado no destino (o motorista é avisado).
    encerrada_automaticamente = models.BooleanField(default=False)
    instituicao_notificacao_vista = models.BooleanField(default=False, db_index=True)
    resolvida_por = models.ForeignKey(
        'usuarios.Usuario', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='interrupcoes_de_rotas_resolvidas',
    )
    resolvida_em = models.DateTimeField(null=True, blank=True)
    observacao_resolucao = models.TextField(blank=True)
    instituicao_ciente_encerramento = models.BooleanField(default=False)
    ciente_por = models.ForeignKey(
        'usuarios.Usuario', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='encerramentos_de_rotas_cientes',
    )
    ciente_em = models.DateTimeField(null=True, blank=True)
    responsaveis_notificados_revisao = models.BooleanField(default=False)

    def __str__(self):
        return f"Viagem {self.id} - {self.veiculo.placa}"

def caminho_imagem_revisao(instancia, nome):
    # Nome aleatório: o original pode identificar pessoas.
    return f'revisoes_viagens/{uuid4().hex}{Path(nome).suffix.lower()}'


class ImagemRevisao(models.Model):
    """Imagem anexada pela instituição ao revisar uma viagem interrompida."""

    rota = models.ForeignKey(Rota, on_delete=models.CASCADE, related_name='imagens_revisao')
    imagem = models.ImageField(upload_to=caminho_imagem_revisao)
    # Exibido só à instituição; o arquivo em si é salvo com nome aleatório.
    nome_original = models.CharField(max_length=255, blank=True)
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['pk']


class Localizacao(models.Model):
    rota = models.ForeignKey(Rota, on_delete=models.CASCADE, related_name='coordenadas')
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)
    timestamp = models.DateTimeField(auto_now_add=True)
    # Veio do GPS do celular do motorista (e não da simulação da demonstração).
    do_aparelho = models.BooleanField(default=False)

    class Meta:
        verbose_name_plural = "Localizações"
