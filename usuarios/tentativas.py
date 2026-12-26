"""Freio contra adivinhação de senha: muitas tentativas erradas pausam o acesso àquela conta."""

import hashlib

from django.core.cache import cache

LIMITE = 8
PAUSA_SEGUNDOS = 5 * 60
MENSAGEM = 'Muitas tentativas seguidas. Aguarde 5 minutos e tente novamente.'


def _chave(identificacao):
    resumo = hashlib.sha256((identificacao or '').strip().lower().encode()).hexdigest()
    return f'tentativas:{resumo}'


def bloqueado(identificacao):
    return cache.get(_chave(identificacao), 0) >= LIMITE


def registrar_erro(identificacao):
    """Conta igual para e-mail que existe e que não existe: a resposta não revela quem tem conta."""
    chave = _chave(identificacao)
    if not cache.add(chave, 1, PAUSA_SEGUNDOS):
        cache.incr(chave)


def limpar(identificacao):
    cache.delete(_chave(identificacao))
