from django.db import models
from alunos.models import Aluno
from transporte.models import ParadaRota, Rota, Viagem
from usuarios.models import Motorista

class Evento(models.Model):
    TIPO_EVENTO_CHOICES = (
        ('embarque', 'Embarque'),
        ('desembarque', 'Desembarque'),
    )
    data_hora = models.DateTimeField(auto_now_add=True)
    
    #rota na qual o evento ocorreu
    rota = models.ForeignKey(Rota, on_delete=models.CASCADE, related_name='eventos')
    viagem = models.ForeignKey(
        Viagem, on_delete=models.SET_NULL, null=True, blank=True, related_name='eventos',
    )
    
    #aluno reconhecido.
    aluno = models.ForeignKey(Aluno, on_delete=models.CASCADE, null=True, blank=True, related_name='eventos')
    
    tipo = models.CharField(max_length=20, choices=TIPO_EVENTO_CHOICES)
    
    #para salvar a foto que a câmera tirou no momento
    foto_capturada = models.ImageField(upload_to='capturas_camera/', null=True, blank=True)
    
    #falso quando o aluno passou pela câmera numa viagem em que não tinha reserva
    autorizado = models.BooleanField(default=False)
    parada_prevista = models.ForeignKey(
        ParadaRota, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='eventos_previstos',
    )
    parada_detectada = models.ForeignKey(
        ParadaRota, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='eventos_detectados',
    )
    latitude_detectada = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude_detectada = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)

    def __str__(self):
        nome_aluno = self.aluno.nome if self.aluno else "Desconhecido"
        return f"{self.get_tipo_display()} - {nome_aluno} em {self.data_hora.strftime('%d/%m/%Y %H:%M')}"

    class Meta:
        verbose_name_plural = "Eventos"
        ordering = ['-data_hora'] #ordena do mais recente para o mais antigo


class OcorrenciaTransporte(models.Model):
    TIPO_DESVIO = 'desvio_rota'
    TIPO_EMBARQUE_DIVERGENTE = 'embarque_divergente'
    TIPO_DESEMBARQUE_DIVERGENTE = 'desembarque_divergente'
    TIPO_SEM_RESERVA = 'embarque_sem_reserva'
    TIPO_ENCERRADA_FORA = 'encerrada_fora_destino'
    TIPOS = (
        (TIPO_SEM_RESERVA, 'Embarque sem reserva'),
        (TIPO_EMBARQUE_DIVERGENTE, 'Embarque em ponto diferente do previsto'),
        (TIPO_DESEMBARQUE_DIVERGENTE, 'Desembarque em ponto diferente do previsto'),
        (TIPO_DESVIO, 'Desvio de rota'),
        (TIPO_ENCERRADA_FORA, 'Viagem encerrada fora do destino'),
    )
    # Ocorrências que comparam o ponto previsto com o ponto onde o aluno passou pela câmera.
    TIPOS_PONTO = (TIPO_EMBARQUE_DIVERGENTE, TIPO_DESEMBARQUE_DIVERGENTE)

    viagem = models.ForeignKey(Viagem, on_delete=models.CASCADE, related_name='ocorrencias')
    evento = models.OneToOneField(
        Evento, on_delete=models.SET_NULL, null=True, blank=True, related_name='ocorrencia',
    )
    aluno = models.ForeignKey(
        Aluno, on_delete=models.SET_NULL, null=True, blank=True, related_name='ocorrencias_transporte',
    )
    tipo = models.CharField(max_length=24, choices=TIPOS)
    parada_prevista = models.ForeignKey(
        ParadaRota, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ocorrencias_previstas',
    )
    parada_detectada = models.ForeignKey(
        ParadaRota, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ocorrencias_detectadas',
    )
    # No embarque sem reserva: a viagem que o aluno tinha reservada no mesmo dia e sentido.
    viagem_reservada = models.ForeignKey(
        Viagem, on_delete=models.SET_NULL, null=True, blank=True, related_name='ocorrencias_reserva',
    )
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    alerta_instituicao = models.BooleanField(default=False, db_index=True)
    instituicao_vista = models.BooleanField(default=False, db_index=True)
    justificativa = models.CharField(max_length=500, blank=True)
    justificada_por = models.ForeignKey(
        Motorista, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ocorrencias_justificadas',
    )
    justificada_em = models.DateTimeField(null=True, blank=True)
    criada_em = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-criada_em', '-pk']

    def __str__(self):
        return f'{self.get_tipo_display()} · viagem {self.viagem_id}'
