from datetime import date, datetime, time, timedelta

from django.test import TestCase
from django.utils import timezone

from alunos.models import Aluno
from monitoramento.models import Evento, OcorrenciaTransporte
from transporte import desvios_demo, simulacao
from transporte.models import (
    ConfiguracaoFrota, Localizacao, ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada, Veiculo, Viagem,
)
from transporte.services import TOLERANCIA_DESVIO_METROS, distancia_ate_trajeto


def desvio_falso(pontos):
    """Faz as vezes do OSRM: vai do início ao ponto de passagem e dele ao fim, em linha reta."""
    return [list(ponto) for ponto in pontos]


def guardar_desvios_de_teste():
    """Desvio guardado para cada trajeto: sai do primeiro ponto, passa 1 km a leste e volta no segundo."""
    for rota in RotaPlanejada.objects.all():
        a, b = rota.trajeto[0], rota.trajeto[1]
        ConfiguracaoFrota.objects.create(chave=f'desvio-rota-{rota.pk}', aplicado=True, dados={
            'de': 0, 'ate': 1, 'pontos': len(rota.trajeto),
            'caminho': [a, [a[0], a[1] + 0.01], [b[0], b[1] + 0.01], b],
        })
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
        guardar_desvios_de_teste()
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
        self.assertEqual(tipos, {'desvio_rota', 'embarque_divergente', 'embarque_sem_reserva'})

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

    # Desvios por ruas reais ---------------------------------------------------
    def test_calcula_desvio_que_sai_do_corredor_e_volta(self):
        trajeto = [[-15.80, -47.90 + i * 0.002] for i in range(25)]  # cerca de 5 km para leste

        desvio = desvios_demo.calcular_desvio(trajeto, desvio_falso)

        self.assertIsNotNone(desvio)
        self.assertLess(desvio['de'], desvio['ate'])
        for ponta, indice in ((desvio['caminho'][0], desvio['de']), (desvio['caminho'][-1], desvio['ate'])):
            self.assertLess(simulacao._metros(ponta, trajeto[indice]), 1)
        self.assertGreater(max(distancia_ate_trajeto(*p, trajeto) for p in desvio['caminho']), TOLERANCIA_DESVIO_METROS)

    def test_descarta_caminho_que_faz_retorno(self):
        trajeto = [[-15.80, -47.90 + i * 0.002] for i in range(25)]

        def com_retorno(pontos):
            a, via, b = pontos
            # Vai ao ponto de passagem, segue mais um pouco e volta pela mesma pista.
            alem = [via[0] + 0.002, via[1]]
            return [list(a), list(via), alem, [via[0] + 0.00005, via[1] + 0.0001], list(b)]

        self.assertIsNone(desvios_demo.calcular_desvio(trajeto, com_retorno))

    def test_troca_os_desvios_antigos_por_dois_com_gps_fora_do_trajeto(self):
        guardar_desvios_de_teste()
        antigo = OcorrenciaTransporte.objects.create(
            viagem=Rota.objects.filter(ativa=False).first().viagem, tipo=OcorrenciaTransporte.TIPO_DESVIO,
        )

        self.assertEqual(simulacao.garantir_desvios_realistas(desvio_falso), 2)

        self.assertFalse(OcorrenciaTransporte.objects.filter(pk=antigo.pk).exists())
        desvios = OcorrenciaTransporte.objects.filter(tipo=OcorrenciaTransporte.TIPO_DESVIO)
        self.assertEqual(desvios.count(), 2)
        # Uma pendente para mostrar, outra já justificada pelo motorista.
        self.assertEqual(sorted(bool(o.justificativa) for o in desvios), [False, True])
        for ocorrencia in desvios:
            trajeto = ocorrencia.viagem.programacao.rota.trajeto
            fora = [
                p for p in ocorrencia.viagem.execucao.coordenadas.all()
                if distancia_ate_trajeto(float(p.latitude), float(p.longitude), trajeto) > TOLERANCIA_DESVIO_METROS
            ]
            self.assertGreaterEqual(len(fora), 3)
            # O GPS volta ao trajeto e a viagem termina no destino.
            self.assertLess(self._distancia_do_destino(ocorrencia.viagem.execucao), 30)
        # Feito uma vez só.
        self.assertEqual(simulacao.garantir_desvios_realistas(desvio_falso), 0)

    def test_cria_embarques_sem_reserva_uma_vez_para_a_apresentacao(self):
        OcorrenciaTransporte.objects.filter(tipo=OcorrenciaTransporte.TIPO_SEM_RESERVA).delete()

        criadas = simulacao.garantir_embarques_sem_reserva()

        self.assertGreater(criadas, 0)
        ocorrencias = OcorrenciaTransporte.objects.filter(tipo=OcorrenciaTransporte.TIPO_SEM_RESERVA)
        self.assertEqual(ocorrencias.count(), criadas)
        for ocorrencia in ocorrencias:
            # O card compara a viagem reservada com a que o aluno pegou.
            self.assertIsNotNone(ocorrencia.viagem_reservada)
            self.assertNotEqual(ocorrencia.viagem_reservada.programacao_id, ocorrencia.viagem.programacao_id)
            self.assertFalse(ocorrencia.evento.autorizado)
        self.assertEqual(len({o.viagem.programacao.rota_id for o in ocorrencias}), criadas)
        # Um aluno diferente em cada uma.
        self.assertEqual(len({o.aluno_id for o in ocorrencias}), criadas)
        self.assertEqual(simulacao.garantir_embarques_sem_reserva(), 0)

    def test_motorista_da_demo_justifica_as_pendentes_que_continuam_para_a_instituicao(self):
        from datetime import timedelta

        from django.utils import timezone

        viagem = Rota.objects.filter(ativa=False).first().viagem
        antiga = OcorrenciaTransporte.objects.create(
            viagem=viagem, tipo=OcorrenciaTransporte.TIPO_SEM_RESERVA, alerta_instituicao=True,
        )
        OcorrenciaTransporte.objects.filter(pk=antiga.pk).update(criada_em=timezone.now() - timedelta(minutes=30))
        recente = OcorrenciaTransporte.objects.create(
            viagem=viagem, tipo=OcorrenciaTransporte.TIPO_DESVIO, alerta_instituicao=True,
        )

        simulacao.justificar_ocorrencias_pendentes()

        antiga.refresh_from_db()
        recente.refresh_from_db()
        self.assertIn(antiga.justificativa, simulacao.JUSTIFICATIVAS_POR_TIPO['embarque_sem_reserva'])
        self.assertEqual(antiga.justificada_por, viagem.motorista_efetivo)
        self.assertFalse(antiga.instituicao_vista)  # segue pendente para a instituição
        self.assertEqual(recente.justificativa, '')  # o motorista ainda não teve tempo
