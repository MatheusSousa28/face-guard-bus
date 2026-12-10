from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from transporte.services import gerar_viagens_programadas


class Command(BaseCommand):
    help = 'Cria, de forma idempotente, as viagens regulares das programações ativas.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dias',
            type=int,
            default=7,
            help='Quantidade de dias a gerar, contando a partir de hoje (padrão: 7).',
        )

    def handle(self, *args, **options):
        quantidade_dias = options['dias']
        if not 1 <= quantidade_dias <= 90:
            raise CommandError('Informe uma janela entre 1 e 90 dias.')
        hoje = timezone.localdate()
        criadas = gerar_viagens_programadas(
            hoje,
            hoje + timedelta(days=quantidade_dias - 1),
        )
        self.stdout.write(
            self.style.SUCCESS(
                f'{len(criadas)} viagem(ns) criada(s) para os próximos {quantidade_dias} dia(s).'
            )
        )
