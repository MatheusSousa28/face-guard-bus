"""Cifra dos dados faciais guardados no banco (LGPD, art. 46).

O vetor do rosto é dado pessoal sensível. No banco ele fica cifrado (Fernet: AES-128 com
autenticação) e só é aberto na memória, na hora de comparar rostos. A chave vem de
CHAVE_BIOMETRIA, fora do banco; sem ela, é derivada da chave secreta do sistema.
Ao definir CHAVE_BIOMETRIA depois, o que já estava gravado continua legível, porque a
chave derivada segue aceita só para leitura.
"""

import base64
import hashlib
import logging
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.db import models

PREFIXO = 'cif1:'
registro = logging.getLogger(__name__)


def _chave(segredo):
    resumo = hashlib.sha256(b'faceguard-biometria:' + segredo.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(resumo))


@lru_cache(maxsize=4)
def _cofre(chave_biometria, chave_do_sistema):
    # A primeira chave grava; todas leem.
    segredos = [item for item in (chave_biometria, chave_do_sistema) if item]
    return MultiFernet([_chave(item) for item in segredos])


def _atual():
    return _cofre(getattr(settings, 'CHAVE_BIOMETRIA', ''), settings.SECRET_KEY)


def cifrar(texto):
    if not texto or texto.startswith(PREFIXO):
        return texto
    return PREFIXO + _atual().encrypt(texto.encode()).decode()


def decifrar(texto):
    """Texto aberto; None quando a chave não abre o conteúdo (o rosto deixa de ser reconhecido)."""
    if not texto or not texto.startswith(PREFIXO):
        return texto
    try:
        return _atual().decrypt(texto[len(PREFIXO):].encode()).decode()
    except InvalidToken:
        registro.error('Dado facial ilegível: a chave de cifra mudou.')
        return None


class CampoCifrado(models.TextField):
    """Texto cifrado no banco e aberto no Python. Não serve para busca por igualdade."""

    def get_prep_value(self, value):
        return cifrar(super().get_prep_value(value))

    def from_db_value(self, value, expression, connection):
        return decifrar(value)
