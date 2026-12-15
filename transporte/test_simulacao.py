from datetime import date, datetime, time, timedelta

from django.test import TestCase
from django.utils import timezone

from alunos.models import Aluno
from monitoramento.models import Evento
from transporte import simulacao
from transporte.models import (
    Localizacao, ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada, Veiculo, Viagem,
)
from usuarios.models import Motorista, Responsavel, Usuario


class SimulacaoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def usuario(email):
            return Usuario.objects.create_user(
                username=email, email=email, password='SenhaForte123!',
                first_name='Conta', last_name='Demo', is_aprovado=True,
            )

        responsavel = Responsavel.objects.create(usuario=usuario('resp@example.test'), cpf='1' * 11)
        trajeto = [[-15.70, -47.90], [-15.75, -47.89], [-15.80, -47.88]]
        for indice in range(5):
            motorista = Motorista.objects.create(usuario=usuario(f'mot{indice}@example.test'), cpf=f'{indice:011d}')
            veiculo = Veiculo.objects.create(placa=f'ABC{indice}D0{indice}', modelo='Van', cor='Azul', capacidade=20)
            veiculo.motoristas_autorizados.add(motorista)
            aluno = Aluno.objects.create(
                nome=f'Aluno {indice}', data_nascimento=date(2015, 1, 1), responsavel=responsavel,
                is_aprovado=True, foto_perfil='foto.png',
            )
            veiculo.alunos_autorizados.add(aluno)
            for sentido, hora in (('ida', time(7)), ('volta', time(13))):
                rota = RotaPlanejada.objects.create(
                    nome=f'Circuito {indice} {sentido}', sentido=sentido,
                    trajeto=trajeto if sentido == 'ida' else trajeto[::-1],
                )
                ProgramacaoTransporte.objects.create(
                    veiculo=veiculo, rota=rota, motorista=motorista, turno='manha',
                    horario_saida=hora, duracao_minutos=30, dias_semana=[0, 1, 2, 3, 4],
                )

    def setUp(self):
        self.agora = timezone.make_aware(datetime(2026, 12, 11, 20, 0))  # sexta-feira
        simulacao.preparar_cenario(lambda *_: ('Rua das Acácias', 'Centro'), dias=5, agora=self.agora)

    def test_historico_tem_paradas_nomeadas_gps_e_embarques_coerentes(self):
        self.assertEqual(ParadaRota.objects.count(), 10 * simulacao.TOTAL_PARADAS)
        self.assertTrue(ParadaRota.objects.filter(nome='Escola').exists())
        self.assertEqual(Viagem.objects.values('data').distinct().count(), 5)
        self.assertTrue(Localizacao.objects.exists())
        for desembarque in Evento.objects.filter(tipo='desembarque'):
            embarque = Evento.objects.get(rota=desembarque.rota, aluno=desembarque.aluno, tipo='embarque')
            self.assertLess(embarque.data_hora, desembarque.data_hora)
            self.assertLessEqual(desembarque.data_hora, desembarque.rota.fim + timedelta(minutes=2))

    def test_preparacao_acontece_uma_vez(self):
        self.assertFalse(simulacao.preparar_cenario(lambda *_: ('', ''), agora=self.agora))

    def test_mantem_rotas_no_ar_e_as_substitui_ao_terminar(self):
        noite = self.agora + timedelta(hours=2)
        self.assertEqual(simulacao.avancar(noite), simulacao.ROTAS_AO_VIVO)
        primeiras = set(Rota.objects.filter(ativa=True).values_list('pk', flat=True))
        gps = Localizacao.objects.filter(rota_id__in=primeiras).count()

        simulacao.avancar(noite + timedelta(seconds=8))
        self.assertGreater(Localizacao.objects.filter(rota_id__in=primeiras).count(), gps)

        self.assertEqual(simulacao.avancar(noite + timedelta(hours=1)), simulacao.ROTAS_AO_VIVO)
        self.assertFalse(Rota.objects.filter(pk__in=primeiras, ativa=True).exists())
        self.assertFalse(Rota.objects.filter(ativa=True, interrompida=True).exists())

    def test_programacoes_saem_no_horario_e_substituem_as_continuas(self):
        segunda = timezone.make_aware(datetime(2026, 12, 14, 5, 50))
        simulacao.avancar(segunda)
        self.assertEqual(Rota.objects.filter(ativa=True, viagem__extra=True).count(), simulacao.ROTAS_AO_VIVO)

        total = simulacao.avancar(segunda.replace(hour=6, minute=30))

        no_ar = Rota.objects.filter(ativa=True)
        self.assertEqual(total, 5)
        self.assertEqual(no_ar.filter(viagem__extra=False).count(), 5)
        self.assertFalse(no_ar.filter(viagem__extra=True).exists())
        self.assertTrue(Viagem.objects.filter(
            data=segunda.date(), extra=False, status=Viagem.STATUS_EM_ANDAMENTO,
        ).exists())

    def test_viagem_cancelada_por_alguem_nao_e_reescrita(self):
        viagem = Viagem.objects.filter(status=Viagem.STATUS_CONCLUIDA).first()
        Rota.objects.filter(viagem=viagem).delete()
        Viagem.objects.filter(pk=viagem.pk).update(status=Viagem.STATUS_CANCELADA)

        simulacao.gerar_historico(5, self.agora)

        viagem.refresh_from_db()
        self.assertEqual(viagem.status, Viagem.STATUS_CANCELADA)
