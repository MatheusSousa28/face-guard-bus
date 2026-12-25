import os
from datetime import datetime

from django.utils import timezone
from PIL import Image, UnidentifiedImageError


def ler_data(valor):
    """Data em AAAA-MM-DD ou DD/MM/AAAA, ou None."""
    valor = (valor or '').strip()
    for formato in ('%Y-%m-%d', '%d/%m/%Y'):
        try:
            return datetime.strptime(valor, formato).date()
        except ValueError:
            continue
    return None


def parse_data_nascimento(valor):
    """Retorna a data de nascimento se for válida e anterior a hoje."""
    nascimento = ler_data(valor)
    # Ano com menos de quatro dígitos ou antigo demais é erro de digitação.
    if nascimento is None or nascimento.year < 1900 or nascimento >= timezone.localdate():
        return None
    return nascimento


LIMITE_TERMO_BYTES = 10 * 1024 * 1024
MENSAGEM_TERMO = 'Envie o documento em PDF, JPG ou PNG, com até 10 MB.'
FORMATOS_TERMO = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.png': 'PNG'}


def erro_documento(arquivo):
    """Mensagem de erro do documento enviado, ou None. Confere o conteúdo, não só a extensão."""
    if not arquivo:
        return 'Escolha o arquivo do documento.'
    extensao = os.path.splitext(getattr(arquivo, 'name', '') or '')[1].lower()
    if arquivo.size > LIMITE_TERMO_BYTES or arquivo.size == 0:
        return MENSAGEM_TERMO
    try:
        arquivo.seek(0)
        if extensao == '.pdf':
            inicio = arquivo.read(1024)
            arquivo.seek(max(0, arquivo.size - 2048))
            return None if b'%PDF-' in inicio and b'%%EOF' in arquivo.read() else 'O PDF está incompleto ou corrompido.'
        if extensao not in FORMATOS_TERMO:
            return MENSAGEM_TERMO
        imagem = Image.open(arquivo)
        formato = imagem.format
        imagem.verify()
        return None if formato == FORMATOS_TERMO[extensao] else MENSAGEM_TERMO
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, SyntaxError):
        return MENSAGEM_TERMO
    finally:
        arquivo.seek(0)


def cnpj_valido(cnpj):
    if len(cnpj) != 14 or not cnpj.isdigit() or len(set(cnpj)) == 1:
        return False
    for tamanho in (12, 13):
        pesos = [(tamanho - 1 - i) % 8 + 2 for i in range(tamanho)]
        resto = sum(int(d) * p for d, p in zip(cnpj, pesos)) % 11
        if int(cnpj[tamanho]) != (0 if resto < 2 else 11 - resto):
            return False
    return True


def idade_em(nascimento, dia=None):
    dia = dia or timezone.localdate()
    return dia.year - nascimento.year - ((dia.month, dia.day) < (nascimento.month, nascimento.day))
