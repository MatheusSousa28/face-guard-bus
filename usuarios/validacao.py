"""Regras dos dados pessoais, num lugar só. A tela repete as mesmas em _form_feedback_script.html."""

import re

SENHA_MAXIMA = 128
MENSAGEM_SENHA = (
    f'A senha deve ter de 8 a {SENHA_MAXIMA} caracteres, com letras maiúsculas e minúsculas, número e símbolo.'
)


def senha_valida(senha):
    return len(senha or '') <= SENHA_MAXIMA and bool(
        re.match(r'^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[^A-Za-z\d]).{8,}$', senha or '')
    )


def ler_cpf(valor):
    return re.sub(r'[^0-9]', '', valor or '')


def cpf_valido(cpf):
    """Confere os dois dígitos verificadores."""
    if not re.fullmatch(r'[0-9]{11}', cpf) or len(set(cpf)) == 1:
        return False
    for tamanho in (9, 10):
        resto = sum(int(d) * (tamanho + 1 - i) for i, d in enumerate(cpf[:tamanho])) * 10 % 11
        if int(cpf[tamanho]) != resto % 10:
            return False
    return True


def erro_cpf(cpf, modelo, dono=None):
    """Mensagem de erro do CPF, ou None. O CPF que a conta já tinha continua aceito."""
    if dono is not None and dono.cpf == cpf:
        return None
    if not cpf_valido(cpf):
        return 'Informe um CPF válido, com 11 números.'
    if modelo.objects.filter(cpf=cpf).exclude(pk=dono.pk if dono else None).exists():
        return 'Este CPF já está cadastrado no sistema.'
    return None


def nome_valido(nome, minimo=2, maximo=150, atual=None):
    """Letras (com acento), espaço, hífen, ponto e apóstrofo. O nome já gravado continua aceito."""
    if atual is not None and nome == atual:
        return True
    return minimo <= len(nome) <= maximo and all(c.isalpha() or c in " '’-." for c in nome)
