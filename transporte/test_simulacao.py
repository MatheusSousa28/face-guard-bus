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


class ApresentacaoTests(TestCase):
    """Contas da apresentação: o motorista com a agenda livre e um filho do responsável na linha dele."""

    @classmethod
    def setUpTestData(cls):
        SimulacaoTests.setUpTestData.__func__(cls)
        from usuarios.models import Instituicao
        escola = Usuario.objects.create_user(
            username='escola@example.test', email='escola@example.test', password='SenhaForte123!',
            first_name='Escola', is_aprovado=True,
        )
        Instituicao.objects.create(usuario=escola)

    def setUp(self):
        self.agora = timezone.make_aware(datetime(2026, 12, 11, 20, 0))  # sexta-feira
        simulacao.preparar_cenario(lambda *_: ('Rua das Acácias', 'Centro'), dias=5, agora=self.agora)
        # As linhas do cenário existem desde antes do dia da apresentação.
        ProgramacaoTransporte.objects.update(criada_em=self.agora - timedelta(days=30))
        from unittest import mock
        variaveis = mock.patch.dict('os.environ', {
            'SIMULACAO_RESPONSAVEL': 'resp@example.test', 'SIMULACAO_MOTORISTA': 'mot0@example.test',
        })
        variaveis.start()
        self.addCleanup(variaveis.stop)
        self.motorista = Motorista.objects.get(usuario__email='mot0@example.test')

    def _pendentes(self):
        from usuarios.notificacoes import ocorrencias_do_motorista
        return ocorrencias_do_motorista(self.motorista).filter(justificativa='')

    def test_prepara_as_contas_uma_vez_e_completa_so_o_que_falta(self):
        from transporte import apresentacao
        from transporte.models import VinculoTransporte
        antigas = list(ProgramacaoTransporte.objects.filter(motorista=self.motorista, ativa=True))
        feito = apresentacao.garantir(self.agora)
        filho = Aluno.objects.get(nome=feito['filho'])
        # As linhas dele passam a outro motorista; as antigas ficam inativas, com o histórico dele.
        self.assertEqual(feito['linhas_passadas'], len(antigas))
        self.assertFalse(ProgramacaoTransporte.objects.filter(pk__in=[p.pk for p in antigas], ativa=True).exists())
        # No lugar delas, uma escala própria dele, que a simulação não dirige e não cruza com nada.
        from transporte.services import programacao_em_conflito
        escala = ProgramacaoTransporte.objects.filter(motorista=self.motorista, ativa=True)
        self.assertEqual(feito['escala'], escala.count())
        self.assertGreaterEqual(escala.count(), 3)
        self.assertTrue(all(programacao_em_conflito(p) is None for p in escala))
        self.assertFalse(set(escala) & set(simulacao.programacoes_demo()))
        self.assertEqual(apresentacao.escalar_motorista(self.agora), 0)
        programacoes = apresentacao._programacoes(self.motorista)
        self.assertEqual(len(programacoes), len(antigas))
        self.assertTrue(all(p.motorista_id != self.motorista.pk for p in programacoes))
        for programacao in programacoes:
            self.assertEqual(
                VinculoTransporte.objects.filter(aluno=filho, programacao=programacao, ativo=True).count(),
                len(programacao.dias_semana),
            )
        self.assertEqual(set(filho.veiculos.all()), {programacoes[0].veiculo})
        self.assertGreaterEqual(self._pendentes().count(), apresentacao.PENDENTES_MINIMAS)
        self.assertTrue(Rota.objects.filter(motorista=self.motorista, interrompida=True, resolvida_em__isnull=False).exists())
        total = OcorrenciaTransporte.objects.count()
        segunda = apresentacao.garantir(self.agora)
        self.assertEqual(segunda['ocorrencias'], 0)
        self.assertEqual(OcorrenciaTransporte.objects.count(), total)

    def test_motorista_da_apresentacao_fica_livre_e_a_simulacao_nao_dirige_por_ele(self):
        from transporte import apresentacao
        # Viagem que a simulação fazia por ele antes de a agenda ser liberada.
        antiga = ProgramacaoTransporte.objects.filter(motorista=self.motorista).first()
        viagem = Viagem.objects.create(
            programacao=antiga, data=self.agora.date(), horario_saida=time(19, 50), extra=True,
            motivo_extra=simulacao.MARCA, status=Viagem.STATUS_EM_ANDAMENTO,
        )
        simulada = Rota.objects.create(veiculo=antiga.veiculo, motorista=self.motorista, viagem=viagem,
                                       inicio=self.agora - timedelta(minutes=5), ativa=True)
        with simulacao.datas_livres():
            Localizacao.objects.create(rota=simulada, latitude=-15.7, longitude=-47.8, timestamp=self.agora)
        apresentacao.garantir(self.agora)
        for minutos in (0, 1, 2):
            simulacao.avancar(self.agora + timedelta(minutes=minutos), responsavel_email='resp@example.test')
        self.assertFalse(Rota.objects.filter(motorista=self.motorista, ativa=True).exists())
        self.assertFalse(Rota.objects.filter(pk=simulada.pk).exists())
        # A linha dele continua rodando, com o substituto.
        self.assertTrue(Rota.objects.filter(
            ativa=True, viagem__programacao__in=apresentacao._programacoes(self.motorista),
        ).exists())
        self.assertIn(Aluno.objects.get(nome=apresentacao.garantir(self.agora)['filho']).pk, simulacao.SEMPRE_PRESENTES)
        # As recentes dele não são justificadas pela simulação: ficam para a apresentação.
        pendentes = self._pendentes().count()
        simulacao.justificar_ocorrencias_pendentes(self.agora + timedelta(hours=1))
        self.assertEqual(self._pendentes().count(), pendentes)

    def test_motorista_justifica_pela_tela_e_recebe_as_notificacoes(self):
        from django.urls import reverse
        from transporte import apresentacao
        from usuarios.models import Notificacao
        apresentacao.garantir(self.agora)
        self.client.force_login(self.motorista.usuario)
        pagina = self.client.get(reverse('ocorrencias_motorista'))
        self.assertEqual(pagina.status_code, 200)
        pendente = self._pendentes().first()
        self.assertContains(pagina, f'id="ocorrencia-{pendente.pk}"')
        menu = {item['rotulo']: item['contagem'] for item in pagina.context['menu_lateral']}
        self.assertEqual(menu['Ocorrências'], self._pendentes().count())

        notificacoes = Notificacao.objects.filter(publico='motorista', destinatario=self.motorista.usuario)
        chave = f'ocorrencia:{pendente.pk}:motorista:{self.motorista.usuario_id}'
        self.assertIsNone(notificacoes.get(chave=chave).resolvida_em)
        resposta = self.client.post(
            reverse('justificar_ocorrencia_transporte', args=(pendente.pk,)),
            {'justificativa': 'O ponto estava interditado.'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resposta.status_code, 200)
        self.client.get(reverse('notificacoes'))
        self.assertIsNotNone(notificacoes.get(chave=chave).resolvida_em)
        dados = self.client.get(reverse('api_notificacoes'), {'exibir': 'todas'}).json()
        self.assertTrue(any(item['categoria'] == 'viagens' for item in dados['itens']))

    def test_familia_recebe_aviso_da_ocorrencia_com_o_filho(self):
        from django.urls import reverse
        from transporte import apresentacao
        from usuarios.models import Notificacao
        apresentacao.garantir(self.agora)
        ocorrencia = OcorrenciaTransporte.objects.filter(aluno__responsavel__usuario__email='resp@example.test').first()
        self.assertIsNotNone(ocorrencia)
        responsavel = ocorrencia.aluno.responsavel.usuario
        self.client.force_login(responsavel)
        self.client.get(reverse('notificacoes'))
        aviso = Notificacao.objects.get(chave=f'ocorrencia:{ocorrencia.pk}:responsavel:{responsavel.pk}')
        self.assertIn(ocorrencia.aluno.nome, aviso.titulo)

    def test_encerrar_viagem_com_ocorrencias_abre_a_tela_para_justificar(self):
        from django.urls import reverse
        programacao = ProgramacaoTransporte.objects.filter(motorista=self.motorista).first()
        viagem = Viagem.objects.create(
            programacao=programacao, data=timezone.localdate(), horario_saida=time(15), extra=True,
            motivo_extra='Teste', status=Viagem.STATUS_EM_ANDAMENTO,
        )
        Rota.objects.filter(motorista=self.motorista, ativa=True).delete()
        Rota.objects.create(veiculo=viagem.programacao.veiculo, motorista=self.motorista, viagem=viagem,
                            inicio=timezone.now() - timedelta(minutes=2), ativa=True)
        Evento.objects.filter(viagem=viagem).delete()
        OcorrenciaTransporte.objects.create(viagem=viagem, tipo=OcorrenciaTransporte.TIPO_DESVIO, alerta_instituicao=True)
        self.client.force_login(self.motorista.usuario)
        resposta = self.client.post(reverse('finalizar_rota'))
        self.assertRedirects(resposta, f"{reverse('ocorrencias_motorista')}?viagem={viagem.pk}")
        pagina = self.client.get(f"{reverse('ocorrencias_motorista')}?viagem={viagem.pk}")
        # As ocorrências vêm agrupadas por viagem, com a recém-encerrada primeiro.
        self.assertEqual(pagina.context['grupos_pendentes'][0]['viagem_id'], viagem.pk)
        self.assertContains(pagina, f'id="grupo-p-{viagem.pk}"')

    def test_responsavel_acompanha_a_viagem_reservada_antes_do_embarque(self):
        from django.urls import reverse
        from transporte import apresentacao
        from transporte.models import VinculoTransporte
        filho = Aluno.objects.get(nome=apresentacao.garantir(self.agora)['filho'])
        simulacao.avancar(self.agora, responsavel_email='resp@example.test')
        rota = Rota.objects.filter(
            ativa=True, viagem__programacao__in=apresentacao._programacoes(self.motorista),
        ).first()
        self.assertIsNotNone(rota)
        # Antes do embarque: nenhum evento do filho e um ônibus que não está entre os dele.
        rota.eventos.filter(aluno=filho).delete()
        filho.veiculos.clear()
        self.assertTrue(VinculoTransporte.objects.filter(
            aluno=filho, programacao=rota.viagem.programacao, dia_semana=rota.viagem.data.weekday(), ativo=True,
        ).exists())
        outra = Rota.objects.filter(ativa=True).exclude(pk=rota.pk).exclude(
            viagem__programacao__vinculos_alunos__aluno=filho,
        ).exclude(eventos__aluno__responsavel=filho.responsavel).first()
        if outra:
            filho.veiculos.add(outra.veiculo)  # só o ônibus autorizado não basta numa viagem programada

        # GPS recente: a viagem do cenário (de dias atrás) não é dada como sem sinal.
        from transporte.models import Localizacao
        Localizacao.objects.create(rota=rota, latitude=-15.7, longitude=-47.8)
        self.client.force_login(filho.responsavel.usuario)
        dados = self.client.get(reverse('api_mapa_unificado'), {'contexto': 'ativas', 'parte': 'lista'}).json()
        ids = {item['id'] for item in dados['rotas']}
        self.assertIn(rota.pk, ids)
        if outra:
            self.assertNotIn(outra.pk, ids)
        detalhes = self.client.get(reverse('api_mapa_unificado'), {'parte': 'rota', 'rota': rota.pk}).json()
        self.assertEqual([aluno['status'] for aluno in detalhes['rota']['alunos_previstos'] if aluno['id'] == filho.pk], ['Aguardando embarque'])

    def test_liberar_agenda_mantem_o_que_quem_apresenta_criou(self):
        from transporte import apresentacao
        antiga = ProgramacaoTransporte.objects.filter(motorista=self.motorista, rota__sentido='ida').first()
        # Viagem avulsa cadastrada para ele hoje, na linha antiga, e uma programação criada hoje.
        avulsa = Viagem.objects.create(programacao=antiga, data=self.agora.date(), horario_saida=time(21), extra=True,
                                       motivo_extra='Demonstração')
        propria = ProgramacaoTransporte.objects.create(
            veiculo=antiga.veiculo, rota=antiga.rota, motorista=self.motorista, turno='noite',
            horario_saida=time(22), duracao_minutos=20, dias_semana=[4],
        )
        apresentacao.garantir(self.agora)
        avulsa.refresh_from_db()
        propria.refresh_from_db()
        self.assertTrue(propria.ativa)
        self.assertEqual(propria.motorista_id, self.motorista.pk)
        self.assertEqual(avulsa.motorista_efetivo_id, self.motorista.pk)
        self.assertTrue(avulsa.programacao.ativa)
        # Roda uma vez só.
        self.assertEqual(apresentacao.liberar_agenda(self.agora), 0)
        # A viagem que ele mesmo começou, sem GPS ainda, fica com ele.
        rota = Rota.objects.create(veiculo=antiga.veiculo, motorista=self.motorista, viagem=avulsa,
                                   inicio=self.agora, ativa=True)
        simulacao.avancar(self.agora, responsavel_email='resp@example.test')
        self.assertTrue(Rota.objects.get(pk=rota.pk).ativa)
        self.assertEqual(rota.coordenadas.count(), 0)

    def test_viagem_com_gps_do_aparelho_nao_e_movida_pela_simulacao(self):
        from transporte import apresentacao
        from transporte.models import Localizacao
        apresentacao.garantir(self.agora)
        simulacao.avancar(self.agora, responsavel_email='resp@example.test')
        rota = Rota.objects.filter(ativa=True, interrompida=False).first()
        with simulacao.datas_livres():
            Localizacao.objects.create(rota=rota, latitude=-15.7, longitude=-47.8, timestamp=self.agora, do_aparelho=True)
        antes = rota.coordenadas.count()
        simulacao.avancar(self.agora + timedelta(seconds=30), responsavel_email='resp@example.test')
        self.assertEqual(rota.coordenadas.count(), antes)
        # Sem o celular por mais de três minutos, a simulação retoma a viagem.
        simulacao.avancar(self.agora + timedelta(minutes=4), responsavel_email='resp@example.test')
        self.assertGreater(rota.coordenadas.count(), antes)

    def test_contas_ganham_um_exemplo_de_cada_situacao_e_nada_se_repete(self):
        from django.urls import reverse
        from transporte import apresentacao
        from usuarios.models import Notificacao
        guardar_desvios_de_teste()
        # As linhas do filho já são de outro motorista há dias, e a simulação já fez o histórico delas.
        self.agora = timezone.now().replace(hour=20, minute=0)
        responsavel = Responsavel.objects.get(usuario__email='resp@example.test')
        for conta in (self.motorista.usuario, responsavel.usuario):
            Usuario.objects.filter(pk=conta.pk).update(ciencia_aviso_versao='1.0')
        apresentacao.liberar_agenda(self.agora)
        apresentacao._levar_filho_para_o_onibus(self.motorista, responsavel)
        simulacao.gerar_historico(12, self.agora)
        feito = apresentacao.garantir(self.agora)
        self.assertGreater(feito['emprestadas'], 6)

        minhas = OcorrenciaTransporte.objects.filter(viagem__motorista=self.motorista)
        self.assertEqual(set(minhas.values_list('tipo', flat=True)), {tipo for tipo, _ in OcorrenciaTransporte.TIPOS})
        fora = minhas.get(tipo=OcorrenciaTransporte.TIPO_ENCERRADA_FORA)
        self.assertEqual(simulacao.completar_percursos(self.agora), 0)  # não "conserta" a encerrada longe
        self.assertTrue(fora.justificativa)
        suas = Rota.objects.filter(motorista=self.motorista)
        self.assertTrue(suas.filter(encerrada_automaticamente=True).exists())
        self.assertTrue(suas.filter(interrompida=True, resolvida_em__isnull=True, ativa=False).exists())

        # O aviso de privacidade volta uma vez; confirmado, não volta.
        self.assertEqual(feito['aviso_privacidade'], 2)
        Usuario.objects.update(ciencia_aviso_versao='1.0')
        total = OcorrenciaTransporte.objects.count()
        segunda = apresentacao.garantir(self.agora)
        self.assertEqual((segunda['aviso_privacidade'], segunda['situacoes'], segunda['mudancas']), (0, [], 0))
        self.assertEqual(OcorrenciaTransporte.objects.count(), total)
        self.assertEqual(segunda['emprestadas'], 0)

        titulos = {}
        for conta in (self.motorista.usuario, responsavel.usuario):
            self.client.force_login(conta)
            self.assertEqual(self.client.get(reverse('notificacoes')).status_code, 200)
            self.assertEqual(self.client.get(reverse('home')).status_code, 200)
            titulos[conta.email] = ' | '.join(Notificacao.objects.filter(destinatario=conta).values_list('titulo', flat=True))
        for trecho in ('revisada pela instituição', 'encerrada pelo sistema', 'encerrada ao chegar', 'Viagem adiada'):
            self.assertIn(trecho, titulos['mot0@example.test'])
        for trecho in ('Desvio de rota com', 'a bordo', 'verificada pela escola', 'sem reserva', 'alterada', 'aprovado'):
            self.assertIn(trecho, titulos['resp@example.test'])

    def test_filhos_da_apresentacao_em_cadastro(self):
        from django.core.management import call_command
        from alunos.models import TermoConsentimento
        from io import StringIO
        for _ in range(2):
            call_command('povoar_cadastros_pendentes', confirmar_dados_ficticios=True, stdout=StringIO())
            call_command('gerar_termos_demo', confirmar_dados_ficticios=True, stdout=StringIO())
        novos = Aluno.objects.filter(responsavel__usuario__email='resp@example.test', is_aprovado=False)
        self.assertEqual(dict(novos.values_list('nome', 'termos__situacao')), {
            'Lucas Demo': TermoConsentimento.DEVOLVIDO, 'Sofia Demo': TermoConsentimento.ENVIADO,
        })
