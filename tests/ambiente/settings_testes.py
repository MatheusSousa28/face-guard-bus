"""Configuração dos testes de ponta a ponta: tudo em tests/.dados, longe do banco e das fotos do projeto."""

import os
from pathlib import Path

for nome in ('SUPABASE_URL', 'SUPABASE_URL_NOVO', 'SUPABASE_S3_ACCESS_KEY_ID', 'SUPABASE_S3_SECRET_ACCESS_KEY',
             'AMBIENTE_PRODUCAO', 'SIMULACAO_ATIVA'):
    os.environ.pop(nome, None)

from core.settings import *  # noqa: E402,F401,F403

DADOS = Path(__file__).resolve().parent.parent / os.environ.get('DADOS_TESTES', '.dados')
DATABASES = {'default': {
    'ENGINE': 'django.db.backends.sqlite3', 'NAME': DADOS / 'testes.sqlite3',
    'OPTIONS': {'timeout': 20, 'transaction_mode': 'IMMEDIATE', 'init_command': 'PRAGMA journal_mode=WAL;'},
}}
MEDIA_ROOT = DADOS / 'arquivos_enviados'
MEDIA_URL = '/arquivos/'
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']  # só para os testes ficarem rápidos
# Só os erros aparecem na saída dos testes.
LOGGING = {**LOGGING, 'loggers': {**LOGGING['loggers'], 'django.server': {'level': 'ERROR', 'handlers': ['console'], 'propagate': False}}}  # noqa: F405
