import os
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from transporte import simulacao


class Command(BaseCommand):
    help = 'Mantém a operação fictícia viva: rotas em andamento, GPS e embarques.'

    def add_arguments(self, parser):
        parser.add_argument('--intervalo', type=int, default=8, help='Segundos entre os passos.')

    def handle(self, *args, **options):
        if os.environ.get('SIMULACAO_ATIVA') != '1' or settings.MIGRANDO_BANCO:
            self.stdout.write('Simulação desligada.')
            return
        responsavel = os.environ.get('SIMULACAO_RESPONSAVEL', '')
        if simulacao.preparar_cenario(responsavel_email=responsavel):
            self.stdout.write('Cenário de demonstração preparado.')
        simulacao.encerrar_abandonadas()
        ultima_manutencao = 0
        while True:
            try:
                close_old_connections()
                if time.monotonic() - ultima_manutencao > 900:
                    simulacao.manutencao()
                    ultima_manutencao = time.monotonic()
                simulacao.avancar(responsavel_email=responsavel)
            except Exception as erro:  # o laço não pode morrer por uma falha passageira
                self.stderr.write(f'Falha na simulação: {erro}')
            time.sleep(options['intervalo'])
