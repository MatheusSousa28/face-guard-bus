from django.db import migrations


def concluir_viagens(apps, schema_editor):
    """Conclui viagens presas em andamento após revisão ou encerramento automático."""
    Viagem = apps.get_model('transporte', 'Viagem')
    Viagem.objects.using(schema_editor.connection.alias).filter(
        status='em_andamento',
        execucao__ativa=False,
        execucao__interrompida=True,
    ).update(status='concluida')


class Migration(migrations.Migration):
    dependencies = [('transporte', '0011_veiculo_ativo')]

    # Voltar a migração não reabre viagens: o status anterior era o erro.
    operations = [migrations.RunPython(concluir_viagens, migrations.RunPython.noop)]
