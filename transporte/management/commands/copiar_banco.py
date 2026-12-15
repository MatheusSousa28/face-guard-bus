"""Copia o banco atual para o banco definido em SUPABASE_URL_NOVO."""

import tempfile
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

IGNORADOS = ('contenttypes', 'auth.permission', 'sessions', 'admin.logentry')


class Command(BaseCommand):
    help = 'Copia os dados para o banco novo, sem alterar o atual.'

    def handle(self, *args, **options):
        if 'destino' not in settings.DATABASES:
            self.stdout.write('Nenhum banco novo pendente de cópia.')
            return
        call_command('migrate', database='destino', interactive=False, verbosity=0)
        usuario = apps.get_model('usuarios', 'Usuario')
        if usuario.objects.using('destino').exists():
            self.stdout.write('O banco novo já tem dados; nada foi copiado.')
            return

        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta) / 'dados.json'
            call_command('dumpdata', exclude=list(IGNORADOS), output=str(arquivo), verbosity=0)
            call_command('loaddata', str(arquivo), database='destino', verbosity=0)

        diferentes = []
        for modelo in apps.get_models():
            rotulo = modelo._meta.label_lower
            if modelo._meta.app_label in IGNORADOS or rotulo in IGNORADOS:
                continue
            origem = modelo._base_manager.count()
            copiados = modelo._base_manager.using('destino').count()
            self.stdout.write(f'{rotulo}: {origem} no atual, {copiados} no novo')
            if copiados < origem:
                diferentes.append(rotulo)
        self._proteger_tabelas()
        if diferentes:
            raise CommandError(f'Contagens diferentes: {", ".join(diferentes)}')
        self.stdout.write(self.style.SUCCESS('Cópia concluída e conferida.'))

    def _proteger_tabelas(self):
        """Impede a leitura das tabelas pela API pública do Supabase."""
        conexao = connections['destino']
        if conexao.vendor != 'postgresql':
            return
        with conexao.cursor() as cursor:
            for tabela in conexao.introspection.table_names(cursor):
                cursor.execute(f'ALTER TABLE {conexao.ops.quote_name(tabela)} ENABLE ROW LEVEL SECURITY')
