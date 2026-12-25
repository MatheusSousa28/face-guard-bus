"""Apoio aos testes: instituição preenchida, termos prontos e PDFs assinados com certificado fictício."""

import re
from datetime import date, datetime, timedelta, timezone as fuso
from io import BytesIO

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, ByteStringObject, DictionaryObject, NameObject, NumberObject, TextStringObject

from django.utils import timezone

from alunos.models import TermoConsentimento
from alunos.termos import VERSAO_TERMO
from alunos.validators import idade_em
from transporte.models import LocalEscola
from usuarios.models import DadosInstituicao

DADOS = {
    'razao_social': 'Escola Teste Ltda.', 'cnpj': '11222333000181', 'endereco': 'Rua A, 1', 'cidade': 'Brasília', 'uf': 'DF',
    'telefone': '(61) 3000-0000', 'email': 'escola@test.local', 'privacidade_nome': 'Ana Lima',
    'privacidade_email': 'privacidade@test.local', 'assinante_nome': 'Ana Lima', 'assinante_cargo': 'Diretora',
}


def preencher_instituicao():
    if LocalEscola.atual() is None:
        LocalEscola(nome='Escola Teste', latitude='-15.800000', longitude='-47.900000').save()
    dados = DadosInstituicao(**DADOS)
    dados.save()
    return dados


def criar_termo(responsavel, nome='Criança Teste', nascimento='2018-01-01', situacao=TermoConsentimento.ASSINADO, aluno=None, **extras):
    if isinstance(nascimento, str):
        nascimento = date.fromisoformat(nascimento)
    valores = {
        'versao': VERSAO_TERMO, 'situacao': situacao, 'aluno': aluno, 'responsavel': responsavel,
        'aluno_nome': aluno.nome if aluno else nome, 'aluno_nascimento': nascimento, 'vinculo': 'mae',
        'responsavel_nome': responsavel.usuario.get_full_name(), 'responsavel_cpf': responsavel.cpf,
        'titular_adulto': idade_em(nascimento) >= 18, 'enviado_em': timezone.now(),
    }
    if situacao == TermoConsentimento.DEVOLVIDO:
        valores.update(devolvido_em=timezone.now(), motivo_devolucao='Assinatura ilegível.')
    return TermoConsentimento.objects.create(**{**valores, **extras})


def assinar_pdf(conteudo, nome='Mae Teste:11122233344'):
    """Assina o PDF como o gov.br faz: texto intacto e assinatura digital embutida (certificado fictício)."""
    chave = ec.generate_private_key(ec.SECP256R1())
    sujeito = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nome)])
    agora = datetime.now(fuso.utc)
    certificado = (
        x509.CertificateBuilder().subject_name(sujeito).issuer_name(sujeito).public_key(chave.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(agora).not_valid_after(agora + timedelta(days=30))
        .sign(chave, hashes.SHA256())
    )
    escritor = PdfWriter(clone_from=BytesIO(conteudo))
    reserva, vaga = 4096, 2147483647
    assinatura = escritor._add_object(DictionaryObject({
        NameObject('/Type'): NameObject('/Sig'), NameObject('/Filter'): NameObject('/Adobe.PPKLite'),
        NameObject('/SubFilter'): NameObject('/adbe.pkcs7.detached'),
        NameObject('/ByteRange'): ArrayObject([NumberObject(0), *[NumberObject(vaga)] * 3]),
        NameObject('/Contents'): ByteStringObject(b'\xff' * reserva),
    }))
    campo = escritor._add_object(DictionaryObject({
        NameObject('/FT'): NameObject('/Sig'), NameObject('/T'): TextStringObject('Assinatura1'), NameObject('/V'): assinatura,
    }))
    escritor._root_object[NameObject('/AcroForm')] = DictionaryObject({
        NameObject('/Fields'): ArrayObject([campo]), NameObject('/SigFlags'): NumberObject(3),
    })
    saida = BytesIO()
    escritor.write(saida)
    pdf = saida.getvalue()
    inicio = pdf.lower().index(b'<' + b'ff' * reserva)
    fim = inicio + reserva * 2 + 2
    faixa = re.search(rb'/ByteRange \[[^\]]*\]', pdf)
    nova = f'/ByteRange [0 {inicio} {fim} {len(pdf) - fim}'.encode().ljust(len(faixa.group()) - 1) + b']'
    pdf = pdf.replace(faixa.group(), nova)
    assinado = pkcs7.PKCS7SignatureBuilder().set_data(pdf[:inicio] + pdf[fim:]).add_signer(
        certificado, chave, hashes.SHA256(),
    ).sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary])
    return pdf[:inicio] + b'<' + assinado.hex().encode().ljust(reserva * 2, b'0') + b'>' + pdf[fim:]
