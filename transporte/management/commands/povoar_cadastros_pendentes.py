"""Cria cadastros fictícios aguardando aprovação, para apresentar a aba de aprovações."""

from datetime import date

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand
from django.db import transaction

from alunos.models import Aluno
from transporte.pedidos import TURNOS_POR_ESTUDO, montar_opcoes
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
        self._preencher_pedidos()
        self.stdout.write(f'Criados {responsaveis} responsáveis e {alunos} alunos aguardando aprovação.')

    @staticmethod
    def _preencher_pedidos():
        """Dá um pedido de transporte aos alunos de exemplo, quando já há linhas com ida e volta."""
        opcoes = montar_opcoes(com_vagas=False)
        pedidos = []
        for turno in ('manha', 'tarde', 'noite'):
            esperado = TURNOS_POR_ESTUDO[turno]
            por_sentido = {
                sentido: [
                    parada['ponto'] for item in opcoes['programacoes']
                    if item['sentido'] == sentido and item['turno'] == esperado[sentido]
                    for parada in item['paradas'] if parada['ponto'] is not None
                ] for sentido in ('ida', 'volta')
            }
            for ponto in dict.fromkeys(por_sentido['ida']):
                if ponto in por_sentido['volta']:
                    pedidos.append((turno, opcoes['pontos'][ponto]))
        if not pedidos:
            return
        alunos = Aluno.objects.filter(
            responsavel__usuario__email__startswith='aprovacao.', is_aprovado=False,
            pedido_transporte__isnull=True,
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
