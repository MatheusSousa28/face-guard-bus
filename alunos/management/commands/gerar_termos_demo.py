"""Dados da instituição e termos fictícios para os alunos que já existiam, na demonstração."""

import hashlib

from django.conf import settings
from django.core.files import File
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.utils import timezone

from alunos.models import Aluno, TermoConsentimento
from alunos.termo_pdf import gerar_termo
from alunos.termos import VERSAO_TERMO, apagar_arquivos, divergencia
from alunos.validators import idade_em
from usuarios.models import DadosInstituicao
from transporte.management.commands.povoar_cadastros_pendentes import (
    FILHO_COM_TERMO_DEVOLVIDO, FILHOS_DA_APRESENTACAO, email_da_apresentacao,
)
from usuarios.views_instituicao import preparar_logo

# CNPJ, telefone e endereços de e-mail de exemplo: não pertencem a ninguém de verdade.
FICTICIOS = {
    'razao_social': 'Instituição Fictícia de Ensino Ltda.', 'cnpj': '11222333000181',
    'endereco': 'Avenida de Exemplo, 100, Centro', 'cidade': 'Brasília', 'uf': 'DF',
    'telefone': '(61) 3000-0000', 'email': 'contato@example.test',
    'privacidade_nome': 'Marina Andrade', 'privacidade_email': 'privacidade@example.test',
    'assinante_nome': 'Marina Andrade', 'assinante_cargo': 'Diretora',
}
MOTIVO_EXEMPLO = 'A assinatura está ilegível. Assine de novo e envie todas as páginas.'


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--confirmar-dados-ficticios', action='store_true', required=True)

    def handle(self, *args, **options):
        if not settings.TERMOS_DEMONSTRACAO:
            raise CommandError('Com TERMOS_DEMONSTRACAO=0 (uso real), termos fictícios não podem ser gerados.')
        dados = self._instituicao()
        if dados.pendencias():
            self.stdout.write('Termos não gerados. Falta: ' + ', '.join(dados.pendencias()) + '.')
            return
        gerados = total_bytes = 0
        self.sem_armazenamento = False
        # Termos gerados quando o armazenamento recusava PDF: guarda o arquivo agora.
        for termo in TermoConsentimento.objects.filter(
            demonstracao=True, hash_final='', hash_responsavel='', aluno__deleted_at__isnull=True,
            situacao__in=(TermoConsentimento.ENVIADO, TermoConsentimento.DEVOLVIDO, TermoConsentimento.ASSINADO),
        ).select_related('aluno__responsavel__usuario'):
            if self.sem_armazenamento:
                break
            total_bytes += self._preencher(termo, termo.aluno, dados, termo.situacao)
        # O cenário pode passar um aluno para outra conta: o termo fictício acompanha.
        for termo in TermoConsentimento.objects.filter(
            demonstracao=True, situacao=TermoConsentimento.ASSINADO, aluno__deleted_at__isnull=True,
        ).select_related('aluno__responsavel__usuario'):
            if divergencia(termo, termo.aluno):
                total_bytes += self._preencher(termo, termo.aluno, dados, TermoConsentimento.ASSINADO)
                gerados += 1
        sem_termo = Aluno.objects.filter(
            termos__isnull=True, deleted_at__isnull=True,
        ).select_related('responsavel__usuario').order_by('pk')
        pendentes = 0
        for aluno in sem_termo:
            situacao = TermoConsentimento.ASSINADO
            exemplo = aluno.nome.split()[0]
            if (not aluno.is_aprovado and exemplo in dict(FILHOS_DA_APRESENTACAO)
                    and aluno.responsavel.usuario.email.lower() == email_da_apresentacao()):
                situacao = (TermoConsentimento.DEVOLVIDO if exemplo == FILHO_COM_TERMO_DEVOLVIDO
                            else TermoConsentimento.ENVIADO)
            elif not aluno.is_aprovado:
                pendentes += 1
                # Um em cada três fica devolvido, para mostrar a correção.
                situacao = TermoConsentimento.DEVOLVIDO if pendentes % 3 == 0 else TermoConsentimento.ENVIADO
            total_bytes += self._preencher(TermoConsentimento(), aluno, dados, situacao)
            gerados += 1
        self.stdout.write(f'Termos fictícios gerados: {gerados} ({total_bytes / 1024:.0f} KB).')
        if self.sem_armazenamento:
            self.stdout.write('O armazenamento não aceitou os PDFs: por enquanto eles são montados na hora em que alguém abre.')

    @staticmethod
    def _instituicao():
        dados = DadosInstituicao.atual()
        if not dados.razao_social and not dados.cnpj:
            for campo, valor in FICTICIOS.items():
                setattr(dados, campo, valor)
            origem = settings.BASE_DIR / 'static' / 'img' / 'icone_escola.png'
            if origem.exists():
                with origem.open('rb') as arquivo:
                    dados.logo = preparar_logo(File(arquivo, name='logo.png'))
            dados.save()
        return dados

    def _preencher(self, termo, aluno, dados, situacao):
        agora, responsavel = timezone.now(), aluno.responsavel
        antigos = [getattr(termo, campo).name for campo in TermoConsentimento.ARQUIVOS if getattr(termo, campo)]
        termo.versao, termo.demonstracao, termo.situacao = VERSAO_TERMO, True, situacao
        termo.aluno, termo.responsavel = aluno, responsavel
        termo.aluno_nome, termo.aluno_nascimento = aluno.nome, aluno.data_nascimento
        termo.responsavel_nome, termo.responsavel_cpf = responsavel.usuario.get_full_name(), responsavel.cpf
        termo.vinculo, termo.titular_adulto = 'mae' if responsavel.usuario.first_name.strip().lower().endswith('a') else 'pai', idade_em(aluno.data_nascimento) >= 18
        termo.enviado_em, termo.leitura_confere = agora, True
        final = situacao == termo.ASSINADO
        conteudo = gerar_termo(termo, dados, ficticias=('responsavel', 'instituicao') if final else ('responsavel',), demonstracao=True)
        if final:
            termo.conferido_em = agora
        elif situacao == termo.DEVOLVIDO:
            termo.motivo_devolucao, termo.devolvido_em = MOTIVO_EXEMPLO, agora
        campo, resumo = ('arquivo_final', 'hash_final') if final else ('arquivo_responsavel', 'hash_responsavel')
        if not self.sem_armazenamento:
            try:
                setattr(termo, campo, ContentFile(conteudo, name='termo.pdf'))
                setattr(termo, resumo, hashlib.sha256(conteudo).hexdigest())
                with transaction.atomic():
                    termo.save()
                apagar_arquivos(antigos)
                return len(conteudo)
            except DatabaseError:
                raise
            except Exception as erro:
                # Sem o arquivo, a tela monta o PDF fictício na hora. A próxima execução tenta guardar.
                self.sem_armazenamento = True
                self.stderr.write(f'Armazenamento: {erro}')
        setattr(termo, campo, None)
        setattr(termo, resumo, '')
        termo.save()
        return 0
