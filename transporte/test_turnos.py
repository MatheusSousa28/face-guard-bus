from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from alunos.models import Aluno
from transporte import simulacao, turnos
from transporte.models import ConfiguracaoFrota, ProgramacaoTransporte, Rota, Viagem, VinculoTransporte
from transporte.pedidos import atende_turno, montar_opcoes
from transporte.services import programacao_em_conflito
from transporte.test_simulacao import SimulacaoTests as Cenario


@patch('transporte.turnos._foto', return_value='')
class OutrosTurnosTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Cenario.setUpTestData.__func__(cls)

    def setUp(self):
        self.agora = timezone.make_aware(datetime(2026, 12, 11, 20, 0))
        simulacao.preparar_cenario(lambda *_: ('Rua das Acácias', 'Centro'), dias=2, agora=self.agora)

    def test_todos_os_turnos_atendem_os_mesmos_pontos_nos_dois_sentidos(self, _):
        self.assertEqual(turnos.povoar(), 5 * 4)
        linhas = montar_opcoes()['programacoes']
        for turno in ('manha', 'tarde', 'noite', 'integral_manha_tarde', 'integral_tarde_noite'):
            for sentido in ('ida', 'volta'):
                with self.subTest(turno=turno, sentido=sentido):
                    atendem = [p for p in linhas if p['sentido'] == sentido and turno in p['estudos']]
                    self.assertGreaterEqual(len(atendem), 5)

    def test_roda_uma_vez_sem_conflito_de_onibus_ou_motorista(self, _):
        turnos.povoar()
        self.assertEqual(turnos.povoar(), 0)
        for programacao in ProgramacaoTransporte.objects.filter(ativa=True):
            programacao.full_clean()
            self.assertIsNone(programacao_em_conflito(programacao))

    def test_onibus_ocupado_no_horario_sai_mais_tarde(self, _):
        base = ProgramacaoTransporte.objects.filter(rota__sentido='ida').order_by('veiculo_id').first()
        ProgramacaoTransporte.objects.create(
            veiculo=base.veiculo, rota=base.rota, motorista=base.motorista, turno='tarde',
            horario_saida=time(14, 0), duracao_minutos=20, dias_semana=[0, 1, 2, 3, 4],
        )
        self.assertEqual(turnos.povoar(), 5 * 4)

    def test_espera_o_cenario_ser_preparado(self, _):
        ConfiguracaoFrota.objects.filter(chave=simulacao.CHAVE).update(aplicado=False)
        self.assertEqual(turnos.povoar(), 0)
        self.assertFalse(ConfiguracaoFrota.objects.get(chave=turnos.CHAVE).aplicado)

    def test_alunos_mudam_de_turno_com_os_mesmos_pontos(self, _):
        aluno = Aluno.objects.order_by('pk').first()
        Aluno.objects.update(turno_estudo='integral_manha_tarde')
        antes = set(aluno.vinculos_transporte.values_list(
            'dia_semana', 'ponto_embarque_id', 'ponto_desembarque_id'))
        with patch('transporte.turnos.RODIZIO', ('noite',)):
            turnos.povoar()
        aluno.refresh_from_db()
        self.assertEqual(aluno.turno_estudo, 'noite')
        self.assertEqual(set(aluno.vinculos_transporte.values_list('programacao__turno', flat=True)), {'noite'})
        self.assertEqual(antes, set(aluno.vinculos_transporte.values_list(
            'dia_semana', 'ponto_embarque_id', 'ponto_desembarque_id')))

    def test_integrais_combinam_a_ida_de_um_turno_com_a_volta_do_outro(self, _):
        for estudo, ida, volta in (('integral_manha_tarde', 'manha', 'tarde'),
                                   ('integral_tarde_noite', 'tarde', 'noite')):
            with self.subTest(estudo=estudo), patch('transporte.turnos.RODIZIO', (estudo,)):
                sid = transaction.savepoint()
                Aluno.objects.update(turno_estudo='integral_manha_tarde')
                turnos.povoar()
                aluno = Aluno.objects.order_by('pk').first()
                self.assertEqual(aluno.turno_estudo, estudo)
                vinculos = aluno.vinculos_transporte.select_related('programacao__rota')
                self.assertEqual({(v.programacao.rota.sentido, v.programacao.turno) for v in vinculos},
                                 {('ida', ida), ('volta', volta)})
                for v in vinculos.filter(programacao__rota__sentido='volta'):
                    self.assertGreaterEqual(v.programacao.horario_saida, time(17, 30))
                    self.assertTrue(atende_turno(v.programacao, estudo))
                transaction.savepoint_rollback(sid)

    def test_familia_da_apresentacao_nao_muda(self, _):
        Aluno.objects.update(turno_estudo='integral_manha_tarde')
        with patch('transporte.turnos.RODIZIO', ('noite',)), patch(
                'transporte.apresentacao.filhos_da_apresentacao',
                return_value=set(Aluno.objects.values_list('pk', flat=True))):
            turnos.povoar()
        self.assertFalse(VinculoTransporte.objects.filter(programacao__turno='noite').exists())

    def test_historico_das_linhas_novas_comeca_na_criacao_e_elas_saem_no_horario(self, _):
        turnos.povoar()
        novas = turnos.programacoes_novas()
        ProgramacaoTransporte.objects.filter(pk__in=novas).update(criada_em=self.agora)
        simulacao.gerar_historico(5, self.agora)
        self.assertFalse(Viagem.objects.filter(programacao__in=novas).exists())
        segunda = timezone.make_aware(datetime(2026, 12, 14, 19, 20))
        simulacao.avancar(segunda)
        self.assertTrue(Rota.objects.filter(ativa=True, viagem__programacao__in=novas).exists())
        simulacao.gerar_historico(5, segunda + timedelta(hours=10))
        self.assertTrue(Viagem.objects.filter(programacao__in=novas, status=Viagem.STATUS_CONCLUIDA).exists())
