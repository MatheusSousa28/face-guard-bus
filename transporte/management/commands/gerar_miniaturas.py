from django.core.management.base import BaseCommand

from alunos.models import Aluno
from core.imagens import gerar_miniatura
from transporte.models import Veiculo
from usuarios.models import Instituicao, Motorista, Responsavel


class Command(BaseCommand):
    help = 'Gera a miniatura das fotos de perfil que ainda não têm uma.'

    def handle(self, *args, **options):
        geradas = falhas = 0
        alvos = (
            (Aluno, 'foto_perfil'), (Responsavel, 'foto_perfil'), (Motorista, 'foto_perfil'),
            (Instituicao, 'foto_perfil'), (Veiculo, 'foto'),
        )
        for modelo, campo in alvos:
            pendentes = modelo.objects.exclude(**{campo: ''}).exclude(**{f'{campo}__isnull': True}).filter(
                **{f'{campo}_mini__isnull': True},
            ) | modelo.objects.exclude(**{campo: ''}).exclude(**{f'{campo}__isnull': True}).filter(**{f'{campo}_mini': ''})
            for item in pendentes.distinct().iterator():
                try:
                    geradas += gerar_miniatura(item, campo)
                except Exception as erro:  # uma foto ausente ou corrompida não deve travar a subida
                    falhas += 1
                    self.stderr.write(f'{modelo.__name__} {item.pk}: {erro}')
        self.stdout.write(f'Miniaturas geradas: {geradas}. Falhas: {falhas}.')
