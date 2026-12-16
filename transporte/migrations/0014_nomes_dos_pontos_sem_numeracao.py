import re

from django.db import migrations

SUFIXO = re.compile(r', ponto \d+$')


def tirar_numeracao(apps, schema_editor):
    """Só nos dados de demonstração: nomes digitados por usuários ficam como estão."""
    ParadaRota = apps.get_model('transporte', 'ParadaRota')
    banco = schema_editor.connection.alias
    paradas = list(ParadaRota.objects.using(banco).filter(
        nome__contains=', ponto ',
        rota__programacoes__motorista__usuario__email__endswith='@example.test',
    ).distinct())
    for parada in paradas:
        parada.nome = SUFIXO.sub('', parada.nome)
    ParadaRota.objects.using(banco).bulk_update(paradas, ['nome'])


class Migration(migrations.Migration):
    dependencies = [('transporte', '0013_registro_da_revisao')]

    operations = [migrations.RunPython(tirar_numeracao, migrations.RunPython.noop)]
