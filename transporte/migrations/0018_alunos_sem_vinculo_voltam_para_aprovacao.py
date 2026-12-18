from django.db import migrations
from django.utils import timezone


def devolver_para_aprovacao(apps, schema_editor):
    """Todo aluno aprovado precisa de reservas; quem não tem volta para a análise da escola.

    Na aprovação a escola define programação, rota e pontos de cada dia (aprovar) ou
    remove o cadastro inválido (reprovar). Nada é apagado aqui.
    """
    Aluno = apps.get_model('alunos', 'Aluno')
    VinculoTransporte = apps.get_model('transporte', 'VinculoTransporte')
    com_reserva = VinculoTransporte.objects.filter(ativo=True).values('aluno_id')
    Aluno.objects.filter(is_aprovado=True, deleted_at__isnull=True).exclude(pk__in=com_reserva).update(
        is_aprovado=False,
        instituicao_notificacao_enviada_em=timezone.now(),
        instituicao_notificacao_vista=False,
    )


class Migration(migrations.Migration):

    dependencies = [
        ('alunos', '0010_aluno_foto_perfil_mini'),
        ('transporte', '0017_veiculo_foto_mini'),
    ]

    operations = [
        migrations.RunPython(devolver_para_aprovacao, migrations.RunPython.noop),
    ]
