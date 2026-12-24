import base64
import json
from datetime import date, time, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from transporte.models import Rota
from django.utils import timezone

from alunos.models import Aluno
from monitoramento.models import Evento, OcorrenciaTransporte
from transporte.models import (
    Localizacao, ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada,
    Veiculo, Viagem, VinculoTransporte,
)
from transporte.services import (
    calcular_ocupacao_trechos,
    criar_vinculo_transporte,
    distancia_ate_trajeto,
    gerar_viagens_programadas,
    processar_rotas_sem_gps,
    registrar_desvio_gps,
    validar_disponibilidade_programacao,
    validar_conflito_viagem,
)
from usuarios.dashboard import contexto_dashboard_instituicao
from usuarios.models import Instituicao, Motorista, Responsavel


Usuario = get_user_model()


class GestaoProgramacaoTransporteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.instituicao = Usuario.objects.create_user(
            username='escola-gestao@example.test',
            email='escola-gestao@example.test',
            password='SenhaForte123!',
            first_name='Escola',
            last_name='Gestão',
        )
        Instituicao.objects.create(usuario=cls.instituicao)
        cls.motorista_usuario = Usuario.objects.create_user(
            username='motorista-gestao@example.test',
            email='motorista-gestao@example.test',
            password='SenhaForte123!',
            first_name='Motorista',
            last_name='Gestão',
            is_aprovado=True,
        )
        cls.motorista = Motorista.objects.create(
            usuario=cls.motorista_usuario, cpf='21098765432',
        )
        cls.veiculo = Veiculo.objects.create(
            modelo='Ônibus gestão', capacidade=2, placa='GTA1234', cor='Azul',
        )
        cls.veiculo.motoristas_autorizados.add(cls.motorista)
        cls.motorista.veiculos.add(cls.veiculo)
        cls.responsavel_usuario = Usuario.objects.create_user(
            username='responsavel-gestao@example.test',
            email='responsavel-gestao@example.test',
            password='SenhaForte123!',
            first_name='Responsável',
            last_name='Gestão',
        )
        cls.responsavel = Responsavel.objects.create(
            usuario=cls.responsavel_usuario, cpf='21098765433',
        )
        cls.aluno_a = Aluno.objects.create(
            nome='Aluno A',
            data_nascimento='2016-01-01',
            responsavel=cls.responsavel,
            foto_perfil='alunos/a.jpg',
            is_aprovado=True,
        )
        cls.aluno_b = Aluno.objects.create(
            nome='Aluno B',
            data_nascimento='2016-02-01',
            responsavel=cls.responsavel,
            foto_perfil='alunos/b.jpg',
            is_aprovado=True,
        )
        cls.aluno_c = Aluno.objects.create(
            nome='Aluno C',
            data_nascimento='2016-03-01',
            responsavel=cls.responsavel,
            foto_perfil='alunos/c.jpg',
            is_aprovado=True,
        )
        cls.rota = RotaPlanejada.objects.create(nome='Centro', sentido='ida')
        cls.parada_a = ParadaRota.objects.create(
            rota=cls.rota, nome='Ponto A', ordem=1, latitude=-23.55, longitude=-46.63,
        )
        cls.parada_b = ParadaRota.objects.create(
            rota=cls.rota, nome='Ponto B', ordem=2, latitude=-23.56, longitude=-46.64,
        )
        cls.parada_c = ParadaRota.objects.create(
            rota=cls.rota, nome='Ponto C', ordem=3, latitude=-23.57, longitude=-46.65,
        )
        cls.parada_d = ParadaRota.objects.create(
            rota=cls.rota, nome='Ponto D', ordem=4, latitude=-23.58, longitude=-46.66,
        )
        cls.programacao = ProgramacaoTransporte.objects.create(
            veiculo=cls.veiculo,
            rota=cls.rota,
            motorista=cls.motorista,
            turno=ProgramacaoTransporte.TURNO_MANHA,
            horario_saida=time(7, 0),
            duracao_minutos=60,
            dias_semana=[0, 1, 2, 3, 4],
        )

    def criar_vinculo(self, aluno, embarque, desembarque, dia_semana=0):
        return criar_vinculo_transporte(
            aluno=aluno,
            programacao=self.programacao,
            dia_semana=dia_semana,
            ponto_embarque=embarque,
            ponto_desembarque=desembarque,
        )

    def test_veiculo_nao_desvincula_motorista_de_programacao_ativa(self):
        self.client.force_login(self.instituicao)
        dados = {
            'modelo': self.veiculo.modelo, 'capacidade': str(self.veiculo.capacidade),
            'placa': self.veiculo.placa, 'cor': 'Verde', 'ativo': '1',
        }

        recusado = self.client.post(reverse('editar_veiculo', args=(self.veiculo.id,)), {**dados, 'motoristas': []})
        aceito = self.client.post(reverse('editar_veiculo', args=(self.veiculo.id,)), {**dados, 'motoristas': [str(self.motorista.id)]})

        self.assertContains(recusado, 'dirige uma programação ativa')
        self.assertRedirects(aceito, reverse('painel_veiculos'))
        self.assertTrue(self.veiculo.motoristas_autorizados.filter(pk=self.motorista.pk).exists())

    def test_trocar_onibus_mantem_alunos_e_autoriza_motorista(self):
        self.criar_vinculo(self.aluno_a, self.parada_a, self.parada_c)
        self.criar_vinculo(self.aluno_b, self.parada_a, self.parada_c)
        pequeno = Veiculo.objects.create(modelo='Van pequena', capacidade=1, placa='PEQ1A11', cor='Branca')
        reserva = Veiculo.objects.create(modelo='Reserva', capacidade=30, placa='RES2B22', cor='Branca')
        self.client.force_login(self.instituicao)
        url = reverse('trocar_onibus_programacao', args=(self.programacao.pk,))

        self.client.post(url, {'veiculo': pequeno.pk})
        self.programacao.refresh_from_db()
        self.assertEqual(self.programacao.veiculo, self.veiculo)

        self.client.post(url, {'veiculo': reserva.pk})
        self.programacao.refresh_from_db()
        self.assertEqual(self.programacao.veiculo, reserva)
        self.assertTrue(reserva.motoristas_autorizados.filter(pk=self.motorista.pk).exists())
        self.assertEqual(self.programacao.vinculos_alunos.filter(ativo=True).count(), 2)
        self.assertSetEqual(set(self.aluno_a.veiculos.values_list('pk', flat=True)), {reserva.pk})

    def test_capacidade_e_contada_por_trecho_e_nao_pelo_total_da_rota(self):
        self.criar_vinculo(self.aluno_a, self.parada_a, self.parada_c)
        self.criar_vinculo(self.aluno_b, self.parada_b, self.parada_d)

        ocupacao = calcular_ocupacao_trechos(self.programacao, 0)

        self.assertEqual([trecho['alunos'] for trecho in ocupacao], [1, 2, 1])
        self.assertEqual([trecho['disponiveis'] for trecho in ocupacao], [1, 0, 1])
        self.criar_vinculo(self.aluno_c, self.parada_a, self.parada_b)

    def test_vinculo_nao_pode_exceder_capacidade_de_qualquer_trecho(self):
        self.criar_vinculo(self.aluno_a, self.parada_a, self.parada_d)
        self.criar_vinculo(self.aluno_b, self.parada_a, self.parada_c)

        with self.assertRaisesMessage(ValidationError, 'Não há assentos disponíveis'):
            self.criar_vinculo(self.aluno_c, self.parada_b, self.parada_d)

    def test_vinculo_rejeita_pontos_fora_de_ordem(self):
        with self.assertRaises(ValidationError):
            self.criar_vinculo(self.aluno_a, self.parada_c, self.parada_b)

    def test_programacoes_nao_podem_reservar_onibus_ou_motorista_em_conflito(self):
        segunda_rota = RotaPlanejada.objects.create(nome='Bairro', sentido='ida')
        conflito = ProgramacaoTransporte(
            veiculo=self.veiculo,
            rota=segunda_rota,
            motorista=self.motorista,
            turno=ProgramacaoTransporte.TURNO_MANHA,
            horario_saida=time(7, 30),
            duracao_minutos=45,
            dias_semana=[0, 2],
        )

        with self.assertRaisesMessage(ValidationError, 'já está reservado'):
            validar_disponibilidade_programacao(conflito)

    def test_programacoes_sem_dia_comum_nao_conflitam(self):
        segunda_rota = RotaPlanejada.objects.create(nome='Bairro', sentido='ida')
        fora_do_horario = ProgramacaoTransporte(
            veiculo=self.veiculo,
            rota=segunda_rota,
            motorista=self.motorista,
            turno=ProgramacaoTransporte.TURNO_MANHA,
            horario_saida=time(7, 30),
            duracao_minutos=45,
            dias_semana=[5, 6],
        )

        validar_disponibilidade_programacao(fora_do_horario)

    def test_programacao_noturna_conflita_com_a_programacao_do_dia_seguinte(self):
        segunda_rota = RotaPlanejada.objects.create(nome='Noite', sentido='ida')
        noturna = ProgramacaoTransporte(
            veiculo=self.veiculo,
            rota=segunda_rota,
            motorista=self.motorista,
            turno=ProgramacaoTransporte.TURNO_NOITE,
            horario_saida=time(23, 30),
            duracao_minutos=90,
            dias_semana=[0],
        )
        madrugada = ProgramacaoTransporte(
            veiculo=self.veiculo,
            rota=segunda_rota,
            motorista=self.motorista,
            turno=ProgramacaoTransporte.TURNO_MANHA,
            horario_saida=time(0, 15),
            duracao_minutos=30,
            dias_semana=[1],
        )

        noturna.save()
        validar_disponibilidade_programacao(noturna)
        with self.assertRaisesMessage(ValidationError, 'já está reservado'):
            validar_disponibilidade_programacao(madrugada)

    def test_geracao_de_viagens_e_idempotente_e_respeita_dias_programados(self):
        segunda = date(2026, 12, 7)
        primeira = gerar_viagens_programadas(segunda, segunda + timedelta(days=6))
        segunda_execucao = gerar_viagens_programadas(segunda, segunda + timedelta(days=6))

        self.assertEqual(len(primeira), 5)
        self.assertEqual(segunda_execucao, [])
        self.assertEqual(Viagem.objects.filter(programacao=self.programacao).count(), 5)

    def test_desvio_requer_tres_posicoes_e_mais_de_trinta_segundos(self):
        self.rota.trajeto = [[-23.55, -46.63], [-23.58, -46.66]]
        self.rota.save(update_fields=['trajeto'])
        hoje = timezone.localdate()
        viagem = Viagem.objects.create(
            programacao=self.programacao, data=hoje, horario_saida=time(7, 0),
        )
        execucao = Rota.objects.create(
            veiculo=self.veiculo, motorista=self.motorista, viagem=viagem,
            inicio=timezone.now(), ativa=True,
        )
        agora = timezone.now()
        posicoes = []
        for segundos in (40, 20, 0):
            posicao = Localizacao.objects.create(
                rota=execucao, latitude=-23.50, longitude=-46.60,
            )
            Localizacao.objects.filter(pk=posicao.pk).update(
                timestamp=agora - timedelta(seconds=segundos),
            )
            posicao.timestamp = agora - timedelta(seconds=segundos)
            posicoes.append(posicao)

        trajeto_atual = RotaPlanejada.objects.get(pk=self.rota.pk).trajeto
        self.assertGreater(distancia_ate_trajeto(-23.50, -46.60, trajeto_atual), 100)
        no_periodo = list(Localizacao.objects.filter(
            rota=execucao,
            timestamp__gte=posicoes[-1].timestamp - timedelta(seconds=60),
            timestamp__lte=posicoes[-1].timestamp,
        ).order_by('-timestamp'))
        self.assertEqual(len(no_periodo), 3)
        self.assertGreaterEqual(
            no_periodo[0].timestamp - no_periodo[-1].timestamp,
            timedelta(seconds=30),
        )
        ocorrencia = registrar_desvio_gps(execucao, posicoes[-1])

        self.assertIsNotNone(ocorrencia)
        self.assertEqual(ocorrencia.tipo, OcorrenciaTransporte.TIPO_DESVIO)
        self.assertTrue(ocorrencia.alerta_instituicao)

    def test_desvio_e_detectado_com_o_gps_do_celular_a_cada_tres_segundos(self):
        # Caso da viagem #1015: o celular mandava uma posição a cada 3 s, e as 10 mais recentes
        # cobriam só 27 s; o desvio nunca chegava aos 30 s exigidos.
        self.rota.trajeto = [[-23.55, -46.63], [-23.58, -46.66]]
        self.rota.save(update_fields=['trajeto'])
        viagem = Viagem.objects.create(programacao=self.programacao, data=timezone.localdate(), horario_saida=time(7, 0))
        execucao = Rota.objects.create(veiculo=self.veiculo, motorista=self.motorista, viagem=viagem,
                                       inicio=timezone.now(), ativa=True)
        agora = timezone.now()
        ocorrencia = None
        for segundos in range(36, -1, -3):
            posicao = Localizacao.objects.create(rota=execucao, latitude=-2.877, longitude=-41.70, do_aparelho=True)
            posicao.timestamp = agora - timedelta(seconds=segundos)
            Localizacao.objects.filter(pk=posicao.pk).update(timestamp=posicao.timestamp)
            ocorrencia = registrar_desvio_gps(execucao, posicao) or ocorrencia
        self.assertIsNotNone(ocorrencia)
        self.assertEqual(OcorrenciaTransporte.objects.filter(viagem=viagem, tipo=OcorrenciaTransporte.TIPO_DESVIO).count(), 1)

    def test_viagem_extra_e_cancelamento_preservam_status_e_motivo(self):
        regular = Viagem.objects.create(
            programacao=self.programacao, data=date(2026, 12, 7), horario_saida=time(7, 0),
        )
        extra = Viagem.objects.create(
            programacao=self.programacao, data=regular.data, horario_saida=time(8, 0),
            extra=True, motivo_extra='Substituição por imprevisto', substitui=regular,
        )
        self.client.force_login(self.instituicao)

        response = self.client.post(
            reverse('cancelar_viagem', args=(regular.pk,)),
            {'motivo_cancelamento': 'Veículo em manutenção'},
        )

        regular.refresh_from_db()
        self.assertRedirects(response, reverse('painel_gestao_transporte'))
        self.assertEqual(regular.status, Viagem.STATUS_CANCELADA)
        self.assertEqual(regular.motivo_cancelamento, 'Veículo em manutenção')
        self.assertTrue(Viagem.objects.filter(pk=extra.pk, substitui=regular).exists())

    def test_viagem_extra_nao_pode_sobrepor_outra_reserva_do_onibus(self):
        Viagem.objects.create(
            programacao=self.programacao,
            data=date(2026, 12, 7),
            horario_saida=time(7, 0),
        )

        with self.assertRaisesMessage(ValidationError, 'conflita'):
            validar_conflito_viagem(
                self.programacao, date(2026, 12, 7), time(7, 30),
            )

    def test_desativar_programacao_cancela_viagens_futuras_e_preserva_historico(self):
        viagem = Viagem.objects.create(
            programacao=self.programacao,
            data=timezone.localdate(),
            horario_saida=self.programacao.horario_saida,
        )
        self.client.force_login(self.instituicao)

        response = self.client.post(
            reverse('alterar_status_programacao', args=(self.programacao.pk,)),
        )

        self.programacao.refresh_from_db()
        viagem.refresh_from_db()
        self.assertRedirects(response, reverse('painel_gestao_transporte'))
        self.assertFalse(self.programacao.ativa)
        self.assertEqual(viagem.status, Viagem.STATUS_CANCELADA)
        self.assertEqual(
            viagem.motivo_cancelamento, 'Programação desativada pela instituição.',
        )

    def test_instituicao_consegue_abrir_painel_e_cadastrar_trajeto_com_paradas(self):
        self.client.force_login(self.instituicao)

        painel = self.client.get(reverse('painel_gestao_transporte'))
        formulario = self.client.get(reverse('nova_rota_planejada'))
        escola = (float(self.parada_d.latitude), float(self.parada_d.longitude))
        voltar = f"{reverse('painel_gestao_transporte')}?aba=trajetos&q=parques"
        # A ida precisa terminar na instituição: o formulário volta preenchido com o erro.
        fora = self.client.post(reverse('nova_rota_planejada'), {
            'nome': 'Rota dos parques', 'sentido': 'ida', 'voltar': voltar,
            'parada_nome': ['Portão', 'Praça'],
            'parada_latitude': ['-23.40', '-23.41'], 'parada_longitude': ['-46.50', '-46.51'],
        })
        response = self.client.post(reverse('nova_rota_planejada'), {
            'nome': 'Rota dos parques',
            'sentido': 'ida',
            'voltar': voltar,
            'parada_nome': ['Portão', 'Escola'],
            'parada_latitude': ['-23.50', str(escola[0])],
            'parada_longitude': ['-46.60', str(escola[1])],
            'trajeto': json.dumps([[-23.50, -46.60], [-23.505, -46.605], list(escola)]),
        })

        self.assertEqual(painel.status_code, 200)
        self.assertContains(painel, 'Gestão do transporte')
        self.assertEqual(formulario.status_code, 200)
        self.assertContains(formulario, 'route-map')
        self.assertEqual(formulario.context["escola"]["nome"], self.parada_d.nome)
        self.assertEqual(fora.status_code, 200)
        self.assertContains(fora, 'O trajeto de ida precisa terminar na instituição.')
        self.assertEqual(fora.context['valores']['paradas'][1]['nome'], 'Praça')
        self.assertRedirects(response, voltar, fetch_redirect_response=False)
        rota_criada = RotaPlanejada.objects.get(nome='Rota dos parques')
        self.assertEqual(rota_criada.paradas.count(), 2)
        self.assertEqual(len(rota_criada.trajeto), 3)

    def test_reservas_do_aluno_sao_editadas_no_montador_e_substituem_as_antigas(self):
        dia = timezone.localdate().weekday()
        self.programacao.dias_semana = [dia]
        self.programacao.save(update_fields=['dias_semana'])
        rota_volta = RotaPlanejada.objects.create(nome='Centro volta', sentido='volta')
        parada_inicio = ParadaRota.objects.create(
            rota=rota_volta, nome='Escola', ordem=1, latitude=-23.50, longitude=-46.60,
        )
        parada_fim = ParadaRota.objects.create(
            rota=rota_volta, nome='Casa', ordem=2, latitude=-23.51, longitude=-46.61,
        )
        programacao_volta = ProgramacaoTransporte.objects.create(
            veiculo=self.veiculo, rota=rota_volta, motorista=self.motorista,
            turno=ProgramacaoTransporte.TURNO_MANHA, horario_saida=time(17, 0),
            duracao_minutos=60, dias_semana=[dia],
        )
        dados = [
            {
                'dia_semana': dia, 'programacao_id': self.programacao.pk,
                'ponto_embarque_id': self.parada_a.pk,
                'ponto_desembarque_id': self.parada_c.pk,
            },
            {
                'dia_semana': dia, 'programacao_id': programacao_volta.pk,
                'ponto_embarque_id': parada_inicio.pk,
                'ponto_desembarque_id': parada_fim.pk,
            },
        ]
        antiga = self.criar_vinculo(self.aluno_a, self.parada_b, self.parada_c, dia_semana=dia)
        self.client.force_login(self.instituicao)
        url = reverse('editar_reservas_aluno', args=(self.aluno_a.pk,))
        voltar = f"{reverse('painel_gestao_transporte')}?aba=alunos&q=Ana&pagina=2"

        pagina = self.client.get(url, {'voltar': voltar})
        response = self.client.post(url, {
            'turno_estudo': 'manha',
            'vinculos_transporte': json.dumps(dados),
            'voltar': voltar,
        })

        self.assertEqual(pagina.status_code, 200)
        self.assertContains(pagina, 'Reservas de transporte')
        # O montador abre com a reserva atual: o ponto de ida é o embarque dela.
        self.assertEqual(pagina.context['pedido']['ida']['nome'], self.parada_b.nome)
        self.assertEqual(pagina.context['pedido']['linhas'], {'ida': self.programacao.pk})
        self.assertRedirects(response, voltar, fetch_redirect_response=False)
        antiga.refresh_from_db()
        self.assertFalse(antiga.ativo)
        self.assertEqual(self.aluno_a.vinculos_transporte.filter(ativo=True).count(), 2)
        self.assertEqual(self.aluno_a.veiculos.count(), 1)
        # Endereço de volta de outro site é ignorado.
        externo = self.client.get(url, {'voltar': 'https://exemplo.com/'})
        self.assertEqual(externo.context['voltar'], f"{reverse('painel_gestao_transporte')}?aba=alunos")

    def test_revisao_e_encerramento_automatico_concluem_a_viagem(self):
        def iniciar_viagem(dia):
            viagem = Viagem.objects.create(
                programacao=self.programacao, data=date(2026, 12, dia),
                horario_saida=time(7, 0), status=Viagem.STATUS_EM_ANDAMENTO,
            )
            rota = Rota.objects.create(
                viagem=viagem, veiculo=self.veiculo, motorista=self.motorista,
                inicio=timezone.now() - timedelta(minutes=20), ativa=True,
            )
            return viagem, rota

        sem_alunos, _ = iniciar_viagem(7)
        processar_rotas_sem_gps()
        sem_alunos.refresh_from_db()
        self.assertEqual(sem_alunos.status, Viagem.STATUS_CONCLUIDA)

        com_aluno, rota = iniciar_viagem(8)
        Evento.objects.create(rota=rota, aluno=self.aluno_a, tipo='embarque', autorizado=True)
        processar_rotas_sem_gps()
        com_aluno.refresh_from_db()
        self.assertEqual(com_aluno.status, Viagem.STATUS_EM_ANDAMENTO)

        self.client.force_login(self.instituicao)
        self.client.post(reverse('resolver_rota_interrompida', args=(rota.pk,)), {
            'observacao': 'Situação verificada.', 'confirmacao_seguranca': 'on',
        })
        com_aluno.refresh_from_db()
        self.assertEqual(com_aluno.status, Viagem.STATUS_CONCLUIDA)

    def test_painel_consulta_uma_aba_por_vez_e_pagina_os_itens(self):
        for indice in range(12):
            RotaPlanejada.objects.create(nome=f'Trajeto {indice:02d}', sentido='ida')
        self.client.force_login(self.instituicao)
        url = reverse('painel_gestao_transporte')

        primeira = self.client.get(url, {'aba': 'trajetos'})
        segunda = self.client.get(url, {'aba': 'trajetos', 'pagina': 2})
        busca = self.client.get(url, {'aba': 'trajetos', 'q': 'Trajeto 11'})

        self.assertEqual(len(primeira.context['pagina']), 10)
        self.assertEqual(segunda.context['pagina'].number, 2)
        self.assertEqual([item.nome for item in busca.context['pagina']], ['Trajeto 11'])
        self.assertNotContains(primeira, 'Salvar viagem extra')

    def test_aba_de_reservas_abre_a_tela_de_edicao_sem_vincular_nem_filtro_sem_vinculo(self):
        self.criar_vinculo(self.aluno_a, self.parada_a, self.parada_c, dia_semana=0)
        url = reverse('editar_reservas_aluno', args=(self.aluno_a.pk,))

        self.client.force_login(self.instituicao)
        lista = self.client.get(reverse('painel_gestao_transporte'), {'aba': 'alunos'})

        self.assertContains(lista, f'href="{url}" data-voltar')
        self.assertNotContains(lista, 'Vincular')
        self.assertNotContains(lista, 'sem_vinculo')
        self.assertNotContains(lista, '<div data-filtros')
        self.client.force_login(self.motorista_usuario)
        self.assertRedirects(self.client.get(url), reverse('home'), fetch_redirect_response=False)

    def test_reservas_viram_pedido_com_excecoes_por_dia(self):
        from transporte.pedidos import pedido_das_reservas
        self.programacao.dias_semana = [0, 1, 2]
        self.programacao.save(update_fields=['dias_semana'])
        for dia, embarque in ((0, self.parada_a), (1, self.parada_a), (2, self.parada_b)):
            self.criar_vinculo(self.aluno_a, embarque, self.parada_c, dia_semana=dia)

        pedido = pedido_das_reservas(self.aluno_a.vinculos_transporte.filter(ativo=True).select_related(
            'programacao__rota', 'ponto_embarque', 'ponto_desembarque',
        ))

        self.assertEqual(pedido['dias'], [0, 1, 2])
        self.assertEqual(pedido['ida']['nome'], self.parada_a.nome)
        self.assertIsNone(pedido['volta'])
        self.assertEqual(pedido['excecoes'], {'2-ida': {
            'nome': self.parada_b.nome, 'lat': float(self.parada_b.latitude), 'lng': float(self.parada_b.longitude),
        }})

    def test_contador_de_viagens_ignora_as_demonstracoes_encerradas_como_a_lista(self):
        from transporte.simulacao import MARCA

        hoje = timezone.localdate()
        Viagem.objects.filter(programacao=self.programacao, data=hoje).delete()
        Viagem.objects.create(
            programacao=self.programacao, data=hoje, horario_saida=time(6, 0), extra=True,
            motivo_extra=MARCA, status=Viagem.STATUS_CONCLUIDA,
        )
        self.client.force_login(self.instituicao)

        response = self.client.get(reverse('painel_gestao_transporte'), {'aba': 'viagens'})

        totais = {aba['chave']: aba['total'] for aba in response.context['abas']}
        self.assertEqual(totais['viagens'], response.context['pagina'].paginator.count)
        self.assertEqual(response.context['resumo_hoje']['total'], totais['viagens'])

    def test_viagens_de_hoje_mostram_primeiro_as_em_andamento(self):
        hoje = timezone.localdate()
        Viagem.objects.filter(data=hoje).delete()
        concluida = Viagem.objects.create(
            programacao=self.programacao, data=hoje, horario_saida=time(6, 0),
            extra=True, motivo_extra='Teste', status=Viagem.STATUS_CONCLUIDA,
        )
        programada = Viagem.objects.create(
            programacao=self.programacao, data=hoje, horario_saida=time(7, 0),
        )
        andamento = Viagem.objects.create(
            programacao=self.programacao, data=hoje, horario_saida=time(8, 0),
            extra=True, motivo_extra='Teste', status=Viagem.STATUS_EM_ANDAMENTO,
        )
        self.client.force_login(self.instituicao)

        response = self.client.get(reverse('painel_gestao_transporte'), {'aba': 'viagens'})

        self.assertEqual(list(response.context['pagina']), [andamento, programada, concluida])

    def test_viagem_mostra_alunos_reservados_no_dia(self):
        hoje = timezone.localdate()
        self.criar_vinculo(self.aluno_a, self.parada_a, self.parada_c, dia_semana=hoje.weekday())
        Viagem.objects.filter(data=hoje).delete()
        Viagem.objects.create(programacao=self.programacao, data=hoje, horario_saida=time(7, 0))
        self.client.force_login(self.instituicao)

        response = self.client.get(reverse('painel_gestao_transporte'), {'aba': 'viagens'})

        viagem = response.context['pagina'][0]
        self.assertEqual(viagem.reservados, 1)
        self.assertContains(response, f'1/{self.programacao.veiculo.capacidade}')

    def test_busca_de_reservas_encontra_por_placa_e_responsavel(self):
        self.criar_vinculo(self.aluno_a, self.parada_a, self.parada_c, dia_semana=0)
        self.client.force_login(self.instituicao)
        url = reverse('painel_gestao_transporte')

        por_placa = self.client.get(url, {'aba': 'alunos', 'q': self.programacao.veiculo.placa})
        por_responsavel = self.client.get(
            url, {'aba': 'alunos', 'q': self.aluno_b.responsavel.usuario.first_name},
        )

        self.assertEqual(list(por_placa.context['pagina']), [self.aluno_a])
        self.assertIn(self.aluno_b, list(por_responsavel.context['pagina']))

    def test_parcial_traz_so_a_parte_que_muda_e_a_busca_tem_um_unico_limpar(self):
        self.criar_vinculo(self.aluno_a, self.parada_a, self.parada_c, dia_semana=0)
        self.client.force_login(self.instituicao)
        url = reverse('painel_gestao_transporte')

        parcial = self.client.get(url, {'aba': 'alunos', 'q': self.aluno_a.nome, 'parcial': '1'})
        inteira = self.client.get(url, {'aba': 'alunos', 'q': self.aluno_a.nome})

        self.assertTemplateUsed(parcial, 'transporte/gestao/_conteudo.html')
        self.assertTemplateNotUsed(parcial, 'base.html')
        self.assertEqual(list(parcial.context['pagina']), [self.aluno_a])
        self.assertContains(parcial, 'id="gestao-lista"')
        self.assertNotContains(parcial, 'id="gestao-dinamico"')
        self.assertContains(inteira, 'id="gestao-dinamico"')
        html = inteira.content.decode()
        # Campo de texto comum com um único botão de limpar; sem o botão "Buscar".
        self.assertIn('id="busca-gestao" type="text"', html)
        self.assertEqual(html.count('<button type="button" data-limpar-busca'), 1)
        self.assertNotIn('>Buscar</button>', html)

    def test_desativar_mostra_o_impacto_e_bloqueia_com_alunos_reservados(self):
        hoje = timezone.localdate()
        self.client.force_login(self.instituicao)
        url = reverse('painel_gestao_transporte')

        # O painel gera as viagens da semana; a tela da programação mostra o impacto.
        self.client.get(url, {'aba': 'programacoes'})
        livre = self.client.get(reverse('editar_programacao', args=[self.programacao.pk]))
        futuras = Viagem.objects.filter(
            programacao=self.programacao, data__gte=hoje, status=Viagem.STATUS_PROGRAMADA,
        ).count()
        item = livre.context['programacao']
        self.assertGreater(futuras, 0)
        self.assertEqual((item.viagens_futuras, item.alunos_reservados), (futuras, 0))
        self.assertContains(livre, f'{futuras} viagens programadas a partir de hoje serão canceladas.')

        self.criar_vinculo(self.aluno_a, self.parada_a, self.parada_c, dia_semana=0)
        bloqueada = self.client.get(url, {'aba': 'trajetos'})
        trajeto = next(r for r in bloqueada.context['pagina'] if r.pk == self.programacao.rota_id)
        self.assertEqual(trajeto.alunos_reservados, 1)
        self.assertContains(bloqueada, 'Não é possível desativar agora')
        # No trajeto, cada programação com alunos leva à migração, sem as do mesmo trajeto.
        self.assertContains(bloqueada, reverse('migrar_reservas_programacao', args=[self.programacao.pk]) + '?de_trajeto=1')

    def test_marcar_todas_as_ocorrencias_como_vistas(self):
        viagem = Viagem.objects.create(
            programacao=self.programacao, data=timezone.localdate(), horario_saida=time(7, 0),
            extra=True, motivo_extra='Teste',
        )
        for _ in range(2):
            OcorrenciaTransporte.objects.create(
                viagem=viagem, tipo=OcorrenciaTransporte.TIPO_DESVIO, alerta_instituicao=True,
            )
        url = reverse('marcar_ocorrencias_transporte_vistas')

        self.client.force_login(self.motorista_usuario)
        self.client.post(url)
        self.assertEqual(OcorrenciaTransporte.objects.filter(instituicao_vista=False).count(), 2)

        self.client.force_login(self.instituicao)
        self.assertEqual(self.client.get(url).status_code, 405)
        response = self.client.post(url)

        self.assertRedirects(response, reverse('painel_gestao_transporte'))
        self.assertFalse(OcorrenciaTransporte.objects.filter(instituicao_vista=False).exists())

    def test_dias_da_programacao_sao_resumidos(self):
        self.programacao.dias_semana = [0, 1, 2, 3, 4]
        self.assertEqual(self.programacao.dias_resumo, 'Seg a Sex')
        self.programacao.dias_semana = [5, 0, 2]
        self.assertEqual(self.programacao.dias_resumo, 'Seg, Qua, Sáb')

    def test_acao_volta_para_a_aba_de_origem(self):
        viagem = Viagem.objects.create(
            programacao=self.programacao, data=date(2026, 12, 7), horario_saida=time(7, 0),
        )
        self.client.force_login(self.instituicao)
        origem = f"http://testserver{reverse('painel_gestao_transporte')}?filtro=proximas&pagina=2"

        response = self.client.post(
            reverse('cancelar_viagem', args=(viagem.pk,)),
            {'motivo_cancelamento': 'Manutenção'}, HTTP_REFERER=origem,
        )

        self.assertEqual(
            response['Location'],
            f"{reverse('painel_gestao_transporte')}?filtro=proximas&pagina=2",
        )

    def test_viagem_extra_aceita_a_data_no_formato_do_calendario(self):
        self.client.force_login(self.instituicao)

        self.client.post(reverse('criar_viagem_extra'), {
            'programacao': self.programacao.pk, 'data': '12/12/2026',
            'horario_saida': '15:00', 'motivo_extra': 'Passeio escolar',
        })

        self.assertTrue(Viagem.objects.filter(extra=True, data=date(2026, 12, 12)).exists())

    @patch('transporte.views.ROTAS_POR_PAGINA', 5)
    def test_rota_encerrada_abre_no_historico_e_na_pagina_em_que_esta(self):
        antiga, *recentes = [
            Rota.objects.create(veiculo=self.veiculo, ativa=False)
            for _ in range(7)
        ]
        self.client.force_login(self.instituicao)
        mapa = reverse('mapa_unificado')

        redirecionado = self.client.get(mapa, {'contexto': 'ativas', 'rota': antiga.pk})
        dados = self.client.get(reverse('api_mapa_unificado'), {
            'contexto': 'historico', 'rota': antiga.pk, 'localizar': '1',
        }).json()

        self.assertRedirects(redirecionado, f'{mapa}?contexto=historico&rota={antiga.pk}')
        self.assertEqual(dados['pagina'], 2)
        self.assertIn(antiga.pk, [item['id'] for item in dados['rotas']])

    def test_migracao_conclui_apenas_viagens_de_rotas_interrompidas_e_encerradas(self):
        casos = {7: (False, True), 8: (True, True), 9: (False, False)}
        viagens = {}
        for dia, (ativa, interrompida) in casos.items():
            viagens[dia] = Viagem.objects.create(
                programacao=self.programacao, data=date(2026, 12, dia),
                horario_saida=time(7, 0), status=Viagem.STATUS_EM_ANDAMENTO,
            )
            Rota.objects.create(
                viagem=viagens[dia], ativa=ativa, interrompida=interrompida,
            )
        migracao = import_module(
            'transporte.migrations.0012_concluir_viagens_de_rotas_encerradas'
        )

        migracao.concluir_viagens(apps, SimpleNamespace(connection=connection))

        status = {
            dia: Viagem.objects.get(pk=viagem.pk).status for dia, viagem in viagens.items()
        }
        self.assertEqual(status, {
            7: Viagem.STATUS_CONCLUIDA,
            8: Viagem.STATUS_EM_ANDAMENTO,
            9: Viagem.STATUS_EM_ANDAMENTO,
        })

    def test_dashboard_lista_saida_de_rota_nos_alertas_recentes(self):
        viagem = Viagem.objects.create(
            programacao=self.programacao, data=date(2026, 12, 7), horario_saida=time(7, 0),
        )
        OcorrenciaTransporte.objects.create(
            viagem=viagem, tipo=OcorrenciaTransporte.TIPO_DESVIO,
        )

        alertas = contexto_dashboard_instituicao()['alertas_recentes']

        self.assertEqual([alerta['tipo'] for alerta in alertas], ['desvio_rota'])
        self.assertEqual(alertas[0]['veiculo'], self.programacao.veiculo)

    def test_justificativa_de_ocorrencia_so_e_permitida_ao_motorista_escalado(self):
        viagem = Viagem.objects.create(
            programacao=self.programacao, data=date(2026, 12, 7), horario_saida=time(7, 0),
        )
        ocorrencia = OcorrenciaTransporte.objects.create(
            viagem=viagem, tipo=OcorrenciaTransporte.TIPO_DESVIO,
        )
        self.client.force_login(self.motorista_usuario)

        response = self.client.post(
            reverse('justificar_ocorrencia_transporte', args=(ocorrencia.pk,)),
            {'justificativa': 'Desvio autorizado por bloqueio viário.'},
        )

        ocorrencia.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ocorrencia.justificada_por, self.motorista)
        self.assertTrue(ocorrencia.justificada_em)
        self.assertEqual(
            ocorrencia.justificativa, 'Desvio autorizado por bloqueio viário.',
        )

    def test_ocorrencia_de_ponto_compara_previsto_e_real_e_abre_destacada_no_mapa(self):
        viagem = Viagem.objects.create(
            programacao=self.programacao, data=timezone.localdate(), horario_saida=time(7, 0),
        )
        execucao = Rota.objects.create(
            veiculo=self.veiculo, motorista=self.motorista, viagem=viagem, inicio=timezone.now(), ativa=False,
            fim=timezone.now(),
        )
        ocorrencia = OcorrenciaTransporte.objects.create(
            viagem=viagem, aluno=self.aluno_a, tipo=OcorrenciaTransporte.TIPO_DESEMBARQUE_DIVERGENTE,
            parada_prevista=self.parada_a, parada_detectada=self.parada_b,
            latitude=self.parada_b.latitude, longitude=self.parada_b.longitude, alerta_instituicao=True,
        )
        self.client.force_login(self.instituicao)

        lista = self.client.get(reverse('painel_gestao_transporte'), {'aba': 'ocorrencias'})
        self.assertContains(lista, 'Desembarque em ponto diferente do previsto')
        self.assertContains(lista, 'Desembarque previsto')
        self.assertContains(lista, f'Ponto {self.parada_a.ordem}: </span>{self.parada_a.nome}')
        self.assertContains(lista, f'Ponto {self.parada_b.ordem}: </span>{self.parada_b.nome}')
        self.assertContains(lista, 'do ponto previsto')
        # Só o desvio de rota abre o mapa; as demais são para ciência da instituição.
        self.assertNotContains(lista, f'?rota={execucao.pk}&amp;ocorrencia={ocorrencia.pk}')
        self.assertContains(lista, 'Marcar como lida')

        dados = self.client.get(
            reverse('api_mapa_unificado'), {'parte': 'rota', 'rota': execucao.pk, 'ocorrencia': ocorrencia.pk},
        ).json()['ocorrencia']
        self.assertEqual(dados['prevista']['id'], self.parada_a.pk)
        self.assertEqual(dados['detectada']['id'], self.parada_b.pk)
        self.assertTrue(dados['distancia'])
        # Ocorrência de outra viagem não é mostrada nesta.
        outra = self.client.get(
            reverse('api_mapa_unificado'), {'parte': 'rota', 'rota': execucao.pk, 'ocorrencia': ocorrencia.pk + 99},
        ).json()
        self.assertIsNone(outra['ocorrencia'])

    def test_aluno_reconhecido_sem_reserva_embarca_e_gera_ocorrencia_com_a_viagem_reservada(self):
        dia = timezone.localdate().weekday()
        self.programacao.dias_semana = [dia]
        self.programacao.save(update_fields=['dias_semana'])
        outro_veiculo = Veiculo.objects.create(modelo='Outro', capacidade=10, placa='OUT1234', cor='Branco')
        outro_motorista = Motorista.objects.create(
            usuario=Usuario.objects.create_user(
                username='outro-mot@example.test', email='outro-mot@example.test', password='SenhaForte123!',
            ),
            cpf='99988877766',
        )
        outro_veiculo.motoristas_autorizados.add(outro_motorista)
        outra_programacao = ProgramacaoTransporte.objects.create(
            veiculo=outro_veiculo, rota=self.rota, motorista=outro_motorista,
            turno=ProgramacaoTransporte.TURNO_MANHA, horario_saida=time(9, 0),
            duracao_minutos=60, dias_semana=[dia],
        )
        criar_vinculo_transporte(
            aluno=self.aluno_b, programacao=outra_programacao, dia_semana=dia,
            ponto_embarque=self.parada_a, ponto_desembarque=self.parada_d,
        )
        self.aluno_b.dados_faciais = json.dumps([0.2] * 128)
        self.aluno_b.save(update_fields=['dados_faciais'])
        reservada = Viagem.objects.create(
            programacao=outra_programacao, data=timezone.localdate(), horario_saida=time(9, 0),
        )
        viagem = Viagem.objects.create(
            programacao=self.programacao, data=timezone.localdate(), horario_saida=time(7, 0),
        )
        execucao = Rota.objects.create(
            veiculo=self.veiculo, motorista=self.motorista, viagem=viagem,
            inicio=timezone.now(), ativa=True,
        )
        Localizacao.objects.create(
            rota=execucao, latitude=self.parada_b.latitude, longitude=self.parada_b.longitude,
        )
        self.client.force_login(self.motorista_usuario)
        captura = 'data:image/jpeg;base64,' + base64.b64encode(b'teste').decode('ascii')

        with patch('transporte.views.face_recognition.load_image_file'), \
             patch('transporte.views.face_recognition.face_encodings', return_value=[object()]), \
             patch('transporte.views.face_recognition.compare_faces', return_value=[True]):
            embarque = self.client.post(
                reverse('api_reconhecimento'), data=json.dumps({'imagem': captura}),
                content_type='application/json',
            ).json()
            Evento.objects.filter(rota=execucao).update(data_hora=timezone.now() - timedelta(seconds=15))
            desembarque = self.client.post(
                reverse('api_reconhecimento'), data=json.dumps({'imagem': captura}),
                content_type='application/json',
            ).json()

        self.assertEqual((embarque['status'], embarque['tipo'], embarque['aluno']), ('sem_reserva', 'embarque', 'Aluno B'))
        self.assertEqual((desembarque['status'], desembarque['tipo']), ('sem_reserva', 'desembarque'))
        self.assertEqual(
            list(Evento.objects.filter(rota=execucao).order_by('data_hora', 'pk').values_list('tipo', 'autorizado')),
            [('embarque', False), ('desembarque', False)],
        )
        # Uma ocorrência só, no embarque, com a viagem que ele deveria ter pegado.
        ocorrencia = OcorrenciaTransporte.objects.get(viagem=viagem)
        self.assertEqual(ocorrencia.tipo, OcorrenciaTransporte.TIPO_SEM_RESERVA)
        self.assertEqual(ocorrencia.aluno, self.aluno_b)
        self.assertEqual(ocorrencia.viagem_reservada, reservada)
        self.assertEqual(ocorrencia.parada_prevista, self.parada_a)
        self.assertEqual(ocorrencia.parada_detectada, self.parada_b)
        self.assertTrue(ocorrencia.alerta_instituicao)

        self.client.force_login(self.instituicao)
        lista = self.client.get(reverse('painel_gestao_transporte'), {'aba': 'ocorrencias'})
        self.assertContains(lista, 'Embarque sem reserva')
        self.assertContains(lista, 'Viagem reservada para o dia')
        self.assertContains(lista, 'saída 09:00')
        self.assertContains(lista, 'OUT1234')
        self.assertContains(lista, 'Embarcou em Ponto B')
        self.assertNotContains(lista, 'Ver a viagem no mapa')

    def test_reconhecimento_registra_divergencia_e_alerta_na_terceira_ocorrencia(self):
        dia = timezone.localdate().weekday()
        self.programacao.dias_semana = [dia]
        self.programacao.save(update_fields=['dias_semana'])
        self.aluno_a.dados_faciais = json.dumps([0.1] * 128)
        self.aluno_a.save(update_fields=['dados_faciais'])
        self.veiculo.alunos_autorizados.add(self.aluno_a)
        self.criar_vinculo(self.aluno_a, self.parada_a, self.parada_c, dia_semana=dia)
        viagem = Viagem.objects.create(
            programacao=self.programacao,
            data=timezone.localdate(),
            horario_saida=time(7, 0),
        )
        execucao = Rota.objects.create(
            veiculo=self.veiculo, motorista=self.motorista, viagem=viagem,
            inicio=timezone.now(), ativa=True,
        )
        Localizacao.objects.create(
            rota=execucao,
            latitude=self.parada_b.latitude,
            longitude=self.parada_b.longitude,
        )
        self.client.force_login(self.motorista_usuario)
        captura = 'data:image/jpeg;base64,' + base64.b64encode(b'teste').decode('ascii')

        with patch('transporte.views.face_recognition.load_image_file'), \
             patch('transporte.views.face_recognition.face_encodings', return_value=[object()]), \
             patch('transporte.views.face_recognition.compare_faces', return_value=[True]):
            for _ in range(3):
                response = self.client.post(
                    reverse('api_reconhecimento'),
                    data=json.dumps({'imagem': captura}),
                    content_type='application/json',
                )
                self.assertEqual(response.json()['status'], 'sucesso')
                Evento.objects.filter(rota=execucao).update(
                    data_hora=timezone.now() - timedelta(seconds=15),
                )

        ocorrencias = OcorrenciaTransporte.objects.filter(
            viagem=viagem, tipo__in=OcorrenciaTransporte.TIPOS_PONTO,
        ).order_by('criada_em', 'pk')
        self.assertEqual(ocorrencias.count(), 3)
        # Cada passagem pela câmera alterna embarque e desembarque, e o tipo acompanha.
        self.assertEqual(
            [ocorrencia.tipo for ocorrencia in ocorrencias],
            ['embarque_divergente', 'desembarque_divergente', 'embarque_divergente'],
        )
        self.assertEqual(ocorrencias[1].parada_prevista, self.parada_c)
        self.assertEqual(ocorrencias.first().parada_prevista, self.parada_a)
        self.assertEqual(ocorrencias.first().parada_detectada, self.parada_b)
        self.assertFalse(ocorrencias[1].alerta_instituicao)
        self.assertTrue(ocorrencias[2].alerta_instituicao)
