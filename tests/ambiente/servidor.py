"""Cria o banco de testes do zero e sobe o servidor. Uso: python ambiente/servidor.py PORTA"""

import os
import shutil
import sys
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path[:0] = [str(AQUI.parent.parent), str(AQUI)]
os.chdir(AQUI.parent.parent)
os.environ['DJANGO_SETTINGS_MODULE'] = 'settings_testes'

import django  # noqa: E402

import rosto_ficticio  # noqa: E402

rosto_ficticio.instalar()
django.setup()

from django.conf import settings  # noqa: E402
from django.core.management import call_command  # noqa: E402

shutil.rmtree(settings.DADOS, ignore_errors=True)
settings.DADOS.mkdir()
call_command('migrate', verbosity=0)

import preparar  # noqa: E402

preparar.tudo(settings.DADOS)
call_command('runserver', f'127.0.0.1:{sys.argv[1]}', use_reloader=False)
