"""Cifra os vetores faciais que já estavam gravados em texto aberto."""

from django.db import migrations


def cifrar(apps, schema_editor):
    Aluno = apps.get_model('alunos', 'Aluno')
    banco = schema_editor.connection.alias
    alunos = Aluno.objects.using(banco).exclude(dados_faciais__isnull=True).values_list('pk', 'dados_faciais')
    for pk, dados in list(alunos):
        if dados:
            # O campo cifra na gravação e lê tanto o texto aberto quanto o cifrado.
            Aluno.objects.using(banco).filter(pk=pk).update(dados_faciais=dados)


class Migration(migrations.Migration):

    dependencies = [('alunos', '0011_termo_de_consentimento')]

    operations = [migrations.RunPython(cifrar, migrations.RunPython.noop)]
