from django.db import migrations

# Texto gravado pelo gerador do histórico: identifica só as viagens criadas por ele.
OBSERVACAO = 'Celular do motorista descarregou. Contato feito e alunos entregues.'


def cortar_registros(apps, schema_editor):
    """As interrompidas de demonstração seguiam com GPS e desembarques até o destino."""
    banco = schema_editor.connection.alias
    Rota = apps.get_model('transporte', 'Rota')
    Localizacao = apps.get_model('transporte', 'Localizacao')
    Evento = apps.get_model('monitoramento', 'Evento')
    rotas = Rota.objects.using(banco).filter(
        ativa=False, interrompida=True, interrompida_em__isnull=False,
        observacao_resolucao=OBSERVACAO, motorista__usuario__email__endswith='@example.test',
    )
    for rota_id, perdido_em in rotas.values_list('pk', 'interrompida_em'):
        Localizacao.objects.using(banco).filter(rota_id=rota_id, timestamp__gt=perdido_em).delete()
        Evento.objects.using(banco).filter(rota_id=rota_id, data_hora__gt=perdido_em).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('transporte', '0014_nomes_dos_pontos_sem_numeracao'),
        ('monitoramento', '0003_ocorrencia_face_desconhecida'),
    ]

    operations = [migrations.RunPython(cortar_registros, migrations.RunPython.noop)]
