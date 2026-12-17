"""Versão do sistema: o commit em uso, que muda a cada publicação.

Lê a pasta .git direto, porque a imagem publicada não tem o programa git.
VERSAO_SISTEMA, se definida, tem prioridade.
"""

import os
from pathlib import Path

from django.conf import settings


def _commit(pasta_git):
    cabeca = (pasta_git / 'HEAD').read_text().strip()
    if not cabeca.startswith('ref: '):
        return cabeca
    ref = cabeca[5:]
    arquivo = pasta_git / ref
    if arquivo.exists():
        return arquivo.read_text().strip()
    empacotadas = pasta_git / 'packed-refs'
    for linha in empacotadas.read_text().splitlines() if empacotadas.exists() else []:
        partes = linha.split()
        if len(partes) == 2 and partes[1] == ref:
            return partes[0]
    return ''


def versao_sistema():
    if os.environ.get('VERSAO_SISTEMA'):
        return os.environ['VERSAO_SISTEMA'][:7]
    try:
        return _commit(Path(settings.BASE_DIR) / '.git')[:7] or None
    except OSError:
        return None


def versao(request):
    return {'versao_sistema': versao_sistema()}
