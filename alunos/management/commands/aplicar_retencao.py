from django.core.management.base import BaseCommand

from alunos.termos import aplicar_retencao
from usuarios.privacidade import eliminar_perfis_vencidos


class Command(BaseCommand):
    help = 'Elimina os dados que passaram do prazo de guarda (LGPD, arts. 15 e 16). Agende uma vez por dia.'

    def handle(self, *args, **options):
        # Primeiro alunos e termos: são eles que ainda prendem a conta do responsável.
        totais = {**aplicar_retencao(), **eliminar_perfis_vencidos()}
        self.stdout.write('Retenção: ' + ', '.join(f'{total} {nome}' for nome, total in totais.items()) + '.')
