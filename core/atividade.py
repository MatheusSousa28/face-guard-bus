"""Registra quando houve alguém usando o sistema, para a simulação saber se deve rodar."""

import os
import time

from django.conf import settings


def registrar_atividade():
    caminho = settings.ATIVIDADE_ARQUIVO
    try:
        if time.time() - os.path.getmtime(caminho) < 30:
            return
    except OSError:
        pass
    try:
        with open(caminho, 'a'):
            os.utime(caminho)
    except OSError:
        pass


def segundos_sem_atividade():
    try:
        return max(time.time() - os.path.getmtime(settings.ATIVIDADE_ARQUIVO), 0)
    except OSError:
        return float('inf')


class AtividadeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        usuario = getattr(request, 'user', None)
        if usuario and usuario.is_authenticated:
            registrar_atividade()
        return response
