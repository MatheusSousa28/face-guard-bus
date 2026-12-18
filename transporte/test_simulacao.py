from datetime import date, datetime, time, timedelta

from django.test import TestCase
from django.utils import timezone

from alunos.models import Aluno
from monitoramento.models import Evento, OcorrenciaTransporte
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

    def _distancia_do_destino(self, rota):
        ultimo = rota.coordenadas.order_by('-timestamp').first()
        return simulacao._metros(
            (float(ultimo.latitude), float(ultimo.longitude)), rota.viagem.programacao.rota.trajeto[-1],
        )

    def test_viagens_concluidas_terminam_no_destino_mesmo_apos_um_corte(self):
        concluidas = Rota.objects.filter(ativa=False, interrompida=False)
        for rota in concluidas:
            self.assertLess(self._distancia_do_destino(rota), 30)

        rota = concluidas.first()
        corte = rota.inicio + (rota.fim - rota.inicio) / 3
        rota.coordenadas.filter(timestamp__gt=corte).delete()

        self.assertEqual(simulacao.completar_percursos(self.agora), 1)
        self.assertLess(self._distancia_do_destino(Rota.objects.get(pk=rota.pk)), 30)
        self.assertEqual(simulacao.completar_percursos(self.agora), 0)

    def test_pausa_descarta_viagem_continua_que_nao_chegou(self):
        noite = self.agora + timedelta(hours=1)
        simulacao.avancar(noite)

        simulacao.recolher(noite)

        for rota in Rota.objects.filter(viagem__motivo_extra=simulacao.MARCA):
            self.assertLess(self._distancia_do_destino(rota), 30)

    def test_preparacao_acontece_uma_vez(self):
        self.assertFalse(simulacao.preparar_cenario(lambda *_: ('', ''), agora=self.agora))

    def test_mantem_rotas_no_ar_e_as_substitui_ao_terminar(self):
        noite = self.agora + timedelta(hours=2)
        self.assertEqual(simulacao.avancar(noite), simulacao.ROTAS_AO_VIVO)
        primeiras = set(Rota.objects.filter(ativa=True, interrompida=False).values_list('pk', flat=True))
        gps = Localizacao.objects.filter(rota_id__in=primeiras).count()

        simulacao.avancar(noite + timedelta(seconds=8))
        self.assertGreater(Localizacao.objects.filter(rota_id__in=primeiras).count(), gps)

        self.assertEqual(simulacao.avancar(noite + timedelta(hours=1)), simulacao.ROTAS_AO_VIVO)
        self.assertFalse(Rota.objects.filter(pk__in=primeiras, ativa=True).exists())
        self.assertEqual(Rota.objects.filter(ativa=True, interrompida=True).count(), 1)

    def test_programacoes_saem_no_horario_e_substituem_as_continuas(self):
        segunda = timezone.make_aware(datetime(2026, 12, 14, 5, 50))
        simulacao.avancar(segunda)
        self.assertEqual(
            Rota.objects.filter(ativa=True, interrompida=False, viagem__extra=True).count(), simulacao.ROTAS_AO_VIVO,
        )

        total = simulacao.avancar(segunda.replace(hour=6, minute=30))

        no_ar = Rota.objects.filter(ativa=True)
        self.assertEqual(total, 4)  # a quinta linha está ocupada pela rota em revisão
        self.assertEqual(no_ar.filter(viagem__extra=False).count(), 4)
        self.assertFalse(no_ar.filter(viagem__extra=True, interrompida=False).exists())
        self.assertTrue(Viagem.objects.filter(
            data=segunda.date(), extra=False, status=Viagem.STATUS_EM_ANDAMENTO,
        ).exists())

    def test_rota_em_revisao_leva_o_filho_do_responsavel_e_avisos_nao_vistos(self):
        simulacao.avancar(self.agora + timedelta(hours=2), responsavel_email='resp@example.test')

        rota = Rota.objects.get(ativa=True, interrompida=True)
        self.assertEqual(rota.viagem.motivo_extra, simulacao.MARCA_REVISAO)
        self.assertLess(rota.interrompida_em, self.agora + timedelta(hours=2))
        self.assertTrue(Evento.objects.filter(
            rota=rota, tipo='embarque', autorizado=True, aluno__responsavel__usuario__email='resp@example.test',
        ).exists())
        tipos = set(OcorrenciaTransporte.objects.filter(
            viagem=rota.viagem, alerta_instituicao=True, instituicao_vista=False,
        ).values_list('tipo', flat=True))
        self.assertEqual(tipos, {'desvio_rota', 'embarque_divergente', 'face_desconhecida'})

        # Resolvida a revisão, outra só surge depois da espera.
        agora = self.agora + timedelta(hours=2, minutes=5)
        Rota.objects.filter(pk=rota.pk).update(ativa=False, resolvida_em=agora)
        simulacao.avancar(agora + timedelta(seconds=30), responsavel_email='resp@example.test')
        self.assertFalse(Rota.objects.filter(ativa=True, interrompida=True).exists())
        simulacao.avancar(agora + simulacao.REVISAO_ESPERA + timedelta(seconds=30), responsavel_email='resp@example.test')
        self.assertTrue(Rota.objects.filter(ativa=True, interrompida=True).exists())

    def test_pausa_recolhe_os_onibus_e_o_horario_pode_ser_retomado(self):
        manha = timezone.make_aware(datetime(2026, 12, 14, 6, 30))
        simulacao.avancar(manha)

        simulacao.recolher(manha)

        self.assertFalse(Rota.objects.filter(ativa=True).exists())
        self.assertEqual(
            Viagem.objects.filter(data=manha.date(), extra=False, status=Viagem.STATUS_PROGRAMADA).count(), 5,
        )
        simulacao.avancar(manha + timedelta(minutes=1))
        self.assertEqual(Rota.objects.filter(ativa=True, viagem__extra=False).count(), 5)
        simulacao.recolher(manha + timedelta(minutes=2))
        simulacao.manutencao(manha + timedelta(hours=3))
        self.assertEqual(
            Viagem.objects.filter(data=manha.date(), extra=False, execucao__isnull=False).count(), 5,
        )

    def test_historico_fica_na_janela_e_viagens_continuas_duram_um_dia(self):
        noite = self.agora + timedelta(hours=1)
        simulacao.avancar(noite)
        simulacao.recolher(noite)
        depois = noite + timedelta(days=40)

        simulacao.manutencao(depois)

        corte = simulacao._dias_letivos(depois.date(), simulacao.DIAS_HISTORICO)[-1]
        self.assertFalse(Viagem.objects.filter(data__lt=corte).exists())
        self.assertFalse(Viagem.objects.filter(motivo_extra=simulacao.MARCA).exists())
        self.assertEqual(Viagem.objects.values('data').distinct().count(), simulacao.DIAS_HISTORICO)

    def test_viagem_cancelada_por_alguem_nao_e_reescrita(self):
        viagem = Viagem.objects.filter(status=Viagem.STATUS_CONCLUIDA).first()
        Rota.objects.filter(viagem=viagem).delete()
        Viagem.objects.filter(pk=viagem.pk).update(status=Viagem.STATUS_CANCELADA)

        simulacao.gerar_historico(5, self.agora)

        viagem.refresh_from_db()
        self.assertEqual(viagem.status, Viagem.STATUS_CANCELADA)
