"""Cria cadastros fictícios aguardando aprovação, para apresentar a aba de aprovações."""

import os
from datetime import date

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from alunos.models import Aluno
from transporte.pedidos import montar_opcoes
from usuarios.models import Responsavel, Usuario

from .povoar_cenario_transporte import _png_avatar

# (nome, sobrenome, CPF fictício, já aprovado, alunos aguardando aprovação)
FAMILIAS = (
    ('Renata', 'Albuquerque', '98765000001', False, ()),
    ('Marcos', 'Figueiredo', '98765000002', False, ()),
    ('Patrícia', 'Nogueira', '98765000003', False, ()),
    ('Eduardo', 'Sampaio', '98765000004', False, ()),
    ('Juliana', 'Monteiro', '98765000005', True, (
        ('Lara Monteiro', date(2017, 3, 14)), ('Benício Monteiro', date(2019, 8, 2)),
    )),
    ('Rodrigo', 'Peixoto', '98765000006', True, (
        ('Maitê Peixoto', date(2015, 11, 25)), ('Otávio Peixoto', date(2018, 1, 9)),
    )),
    ('Simone', 'Bittencourt', '98765000007', True, (
        ('Yasmin Bittencourt', date(2014, 6, 30)), ('Caetano Bittencourt', date(2016, 9, 18)),
    )),
)


# Filhos da conta de responsável da apresentação: o termo do primeiro volta para correção.
FILHO_COM_TERMO_DEVOLVIDO = 'Lucas'
FILHOS_DA_APRESENTACAO = ((FILHO_COM_TERMO_DEVOLVIDO, date(2016, 4, 12)), ('Sofia', date(2018, 10, 5)))


def email_da_apresentacao():
    email = os.environ.get('SIMULACAO_RESPONSAVEL', '').strip().lower()
    return email if email.endswith('@example.test') else ''


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--confirmar-dados-ficticios', action='store_true', required=True)

    @transaction.atomic
    def handle(self, *args, **options):
        responsaveis = alunos = 0
        for indice, (nome, sobrenome, cpf, aprovado, filhos) in enumerate(FAMILIAS):
            email = f'aprovacao.{indice + 1:02d}@example.test'
            usuario, criado = Usuario.objects.get_or_create(email=email, defaults={
                'username': email, 'first_name': nome, 'last_name': sobrenome,
                'is_aprovado': aprovado,
            })
            if criado:
                usuario.set_unusable_password()
                usuario.save(update_fields=['password'])
            responsavel, criado = Responsavel.objects.get_or_create(usuario=usuario, defaults={'cpf': cpf})
            responsaveis += criado and not aprovado
            for posicao, (nome_aluno, nascimento) in enumerate(filhos):
                if Aluno.objects.filter(responsavel=responsavel, nome=nome_aluno).exists():
                    continue
                Aluno.objects.create(
                    responsavel=responsavel, nome=nome_aluno, data_nascimento=nascimento,
                    foto_perfil=self._foto(indice * 10 + posicao), termo_consentimento=True,
                )
                alunos += 1
        alunos += self._filhos_da_apresentacao()
        self._preencher_pedidos()
        self.stdout.write(f'Criados {responsaveis} responsáveis e {alunos} alunos aguardando aprovação.')

    def _filhos_da_apresentacao(self):
        """Um cadastro com o termo devolvido e outro à espera da escola. Excluídos não voltam."""
        email = email_da_apresentacao()
        responsavel = Responsavel.objects.filter(usuario__email__iexact=email).first() if email else None
        if not responsavel:
            return 0
        criados = 0
        for indice, (nome, nascimento) in enumerate(FILHOS_DA_APRESENTACAO):
            nome_completo = f'{nome} {responsavel.usuario.last_name}'.strip()
            if Aluno.objects.filter(responsavel=responsavel, nome=nome_completo).exists():
                continue
            Aluno.objects.create(
                responsavel=responsavel, nome=nome_completo, data_nascimento=nascimento,
                foto_perfil=self._foto(90 + indice), termo_consentimento=True,
                instituicao_notificacao_enviada_em=timezone.now(),
            )
            criados += 1
        return criados

    @staticmethod
    def _preencher_pedidos():
        """Dá um pedido de transporte aos alunos de exemplo, quando já há linhas com ida e volta."""
        opcoes = montar_opcoes(com_vagas=False)
        pedidos = []
        for turno in ('manha', 'tarde', 'noite'):
            por_sentido = {
                sentido: [
                    parada['ponto'] for item in opcoes['programacoes']
                    if item['sentido'] == sentido and turno in item['estudos']
                    for parada in item['paradas'] if parada['ponto'] is not None
                ] for sentido in ('ida', 'volta')
            }
            for ponto in dict.fromkeys(por_sentido['ida']):
                if ponto in por_sentido['volta']:
                    pedidos.append((turno, opcoes['pontos'][ponto]))
        if not pedidos:
            return
        alunos = Aluno.objects.filter(
            Q(responsavel__usuario__email__startswith='aprovacao.')
            | Q(responsavel__usuario__email__iexact=email_da_apresentacao() or '-', nome__regex=(
                f"^({'|'.join(nome for nome, _ in FILHOS_DA_APRESENTACAO)}) "
            )),
            is_aprovado=False, deleted_at__isnull=True, pedido_transporte__isnull=True,
        ).order_by('pk')
        for indice, aluno in enumerate(alunos):
            turno, ponto = pedidos[indice % len(pedidos)]
            aluno.turno_estudo = turno
            aluno.pedido_transporte = {'dias': [0, 1, 2, 3, 4], 'ida': ponto, 'volta': ponto}
            aluno.save(update_fields=['turno_estudo', 'pedido_transporte'])

    @staticmethod
    def _foto(semente):
        nome = f'seed_cenario/perfis/aprovacao-{semente:02d}.png'
        if not default_storage.exists(nome):
            default_storage.save(nome, ContentFile(_png_avatar(semente)))
        return nome
