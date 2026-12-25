"""Apoio aos testes: instituição preenchida e termos prontos."""

from datetime import date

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
