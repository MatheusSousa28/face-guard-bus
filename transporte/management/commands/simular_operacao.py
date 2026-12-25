import os
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from core.atividade import segundos_sem_atividade
from transporte import simulacao, turnos


# Menor que o prazo em que uma rota sem GPS é dada como interrompida (15 minutos).
OCIOSO_APOS = 600


class Command(BaseCommand):
    help = 'Mantém a operação fictícia viva enquanto há alguém usando o sistema.'

    def add_arguments(self, parser):
        parser.add_argument('--intervalo', type=int, default=8, help='Segundos entre os passos.')

    def handle(self, *args, **options):
        if os.environ.get('SIMULACAO_ATIVA') != '1' or settings.MIGRANDO_BANCO:
            self.stdout.write('Simulação desligada.')
            return
        responsavel = os.environ.get('SIMULACAO_RESPONSAVEL', '')
        if simulacao.preparar_cenario(responsavel_email=responsavel):
            self.stdout.write('Cenário de demonstração preparado.')
        try:
            criadas = turnos.povoar()
            if criadas:
                self.stdout.write(f'{criadas} linhas da tarde e da noite criadas.')
        except Exception as erro:  # a manutenção, dentro do laço, tenta de novo
            self.stderr.write(f'Falha ao criar as linhas dos outros turnos: {erro}')
        # Os ônibus deixados pela execução anterior são recolhidos dentro do laço: durante
        # uma publicação o servidor antigo ainda grava posições e a primeira tentativa falha.
        recolhido = False
        rodando, proxima_manutencao = False, 0
        while True:
            espera = options['intervalo']
            try:
                close_old_connections()
                if not recolhido:
                    simulacao.recolher()
                    recolhido = True
                if segundos_sem_atividade() > OCIOSO_APOS:
                    if rodando:
                        simulacao.recolher()
                        rodando = False
                        self.stdout.write('Ninguém usando o sistema; simulação em pausa.')
                    espera = 3
                elif simulacao.tamanho_banco_mb() > settings.SIMULACAO_LIMITE_MB:
                    simulacao.recolher()
                    simulacao.podar()
                    rodando = False
                    self.stderr.write('Banco perto do limite; simulação parada.')
                    espera = 600
                else:
                    simulacao.avancar(responsavel_email=responsavel)
                    # Depois de uma pausa, as rotas aparecem antes de o histórico ser completado.
                    if not rodando or time.monotonic() > proxima_manutencao:
                        simulacao.manutencao()
                        proxima_manutencao = time.monotonic() + 900
                        if simulacao.garantir_desvios_realistas():
                            self.stdout.write('Desvios de demonstração traçados por ruas reais.')
                        if simulacao.garantir_embarques_sem_reserva():
                            self.stdout.write('Embarques sem reserva de demonstração criados.')
                    rodando = True
            except Exception as erro:  # o laço não pode morrer por uma falha passageira
                self.stderr.write(f'Falha na simulação: {erro}')
                espera = options['intervalo']
            time.sleep(espera)
