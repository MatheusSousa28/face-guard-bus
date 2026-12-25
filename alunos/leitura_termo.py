"""Leitura automática do documento enviado: é mesmo este termo? Tem assinatura digital? De quem?

O PDF baixado do sistema guarda o texto mesmo depois de assinado no gov.br, então o código, os
nomes e o CPF podem ser conferidos. Papel fotografado ou escaneado é só imagem: a leitura não
opina e a conferência fica com a instituição. A validade criptográfica da assinatura também é
conferida por ela, em validar.iti.gov.br.
"""

import re
import unicodedata
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID
from pypdf import PdfReader

PAGINAS_LIDAS = 10
LARGURA_DIGITALIZADA = 800


@dataclass
class Leitura:
    # True: é este termo. None: imagem, não dá para ler. False: outro documento.
    confere: bool | None = None
    assinado: bool = False
    assinantes: list = field(default_factory=list)
    erro: str = ''


def normalizar(texto):
    texto = unicodedata.normalize('NFKD', texto or '').casefold()
    return re.sub(r'[^a-z0-9]', '', texto)


def _digitalizada(pagina):
    """A página é, na prática, uma foto: tem uma imagem grande."""
    objetos = ((pagina.get('/Resources') or {}).get('/XObject') or {})
    for nome in objetos:
        item = objetos[nome].get_object()
        if item.get('/Subtype') == '/Image' and item.get('/Width', 0) >= LARGURA_DIGITALIZADA:
            return True
    return False


def _campos(lista, nivel=0):
    for referencia in lista or []:
        campo = referencia.get_object()
        yield campo
        if nivel < 5:
            yield from _campos(campo.get('/Kids'), nivel + 1)


def _nome_do_assinante(conteudo):
    """Nome no certificado de quem assinou, ou texto vazio."""
    conteudo = bytes(conteudo)
    # O PDF reserva mais espaço do que a assinatura usa: o tamanho real está no início dela.
    if len(conteudo) > 4 and conteudo[1] & 0x80:
        extra = conteudo[1] & 0x7F
        conteudo = conteudo[:2 + extra + int.from_bytes(conteudo[2:2 + extra], 'big')]
    try:
        certificados = pkcs7.load_der_pkcs7_certificates(conteudo)
    except Exception:
        return ''
    emissores = {c.issuer for c in certificados if c.issuer != c.subject}
    pessoas = [c for c in certificados if c.subject not in emissores] or certificados
    nomes = pessoas[0].subject.get_attributes_for_oid(NameOID.COMMON_NAME) if pessoas else []
    # Certificados da ICP-Brasil trazem "NOME:CPF"; o CPF não precisa aparecer.
    return str(nomes[0].value).split(':')[0].strip()[:100] if nomes else ''


def ler(arquivo, termo):
    """Confere um PDF já aceito por ``erro_documento``. Imagens não são lidas."""
    if not arquivo.name.lower().endswith('.pdf'):
        return Leitura()
    leitura = Leitura()
    try:
        arquivo.seek(0)
        leitor = PdfReader(arquivo, strict=False)
        if leitor.is_encrypted:
            return Leitura(erro='O PDF está protegido por senha. Envie uma versão sem senha.')
        paginas = list(leitor.pages[:PAGINAS_LIDAS])
        texto = normalizar(' '.join(pagina.extract_text() or '' for pagina in paginas))
        digitalizado = bool(paginas) and all(_digitalizada(pagina) for pagina in paginas)
        formulario = (leitor.trailer['/Root'].get('/AcroForm') or {})
        for campo in _campos(formulario.get('/Fields')):
            if campo.get('/FT') != '/Sig' or not campo.get('/V'):
                continue
            leitura.assinado = True
            nome = _nome_do_assinante(campo['/V'].get('/Contents', b''))
            if nome and nome not in leitura.assinantes:
                leitura.assinantes.append(nome)
        if not paginas:
            raise ValueError('sem páginas')
    except Exception:
        return Leitura(erro='O PDF está incompleto ou corrompido. Baixe ou gere o arquivo de novo.')
    finally:
        arquivo.seek(0)

    if normalizar(termo.codigo) in texto:
        esperado = (termo.aluno_nome, termo.responsavel_nome, termo.responsavel_cpf, f'{termo.aluno_nascimento:%d%m%Y}')
        leitura.confere = all(normalizar(parte) in texto for parte in esperado)
        if not leitura.confere:
            leitura.erro = f'Os dados deste arquivo são diferentes do termo {termo.codigo}. Baixe o termo de novo e assine.'
    elif len(texto) > 20 and not digitalizado:
        leitura.confere = False
        leitura.erro = f'Este documento não é o termo {termo.codigo}. Baixe o termo nesta tela, assine e envie o mesmo arquivo.'
    return leitura
