from unittest.mock import patch

from django.core.management import call_command
from django.db import IntegrityError
from django.test import SimpleTestCase


class Parar(BaseException):
    """Interrompe o laço infinito do comando."""


class SimularOperacaoTests(SimpleTestCase):
    @patch.dict('os.environ', {'SIMULACAO_ATIVA': '1'})
    @patch('transporte.management.commands.simular_operacao.close_old_connections')
    @patch('transporte.management.commands.simular_operacao.segundos_sem_atividade', return_value=10_000)
    @patch('transporte.management.commands.simular_operacao.time.sleep', side_effect=[None, Parar])
    @patch('transporte.management.commands.simular_operacao.simulacao')
    def test_falha_ao_recolher_na_partida_nao_derruba_a_simulacao(self, simulacao, *_):
        simulacao.preparar_cenario.return_value = False
        simulacao.recolher.side_effect = [IntegrityError('posição gravada em paralelo'), None]
        with self.assertRaises(Parar):
            call_command('simular_operacao', verbosity=0)
        self.assertEqual(simulacao.recolher.call_count, 2)
