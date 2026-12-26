from django.core.files.uploadedfile import SimpleUploadedFile
import json
import base64
from datetime import time, timedelta
from io import BytesIO, StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command, CommandError
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from alunos.models import Aluno
from monitoramento.models import Evento, OcorrenciaTransporte
from transporte.models import Localizacao, ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada, Veiculo, Viagem
from usuarios.monitoramento import tempo_decorrido_pt
from usuarios.models import Instituicao, Motorista, Responsavel


Usuario = get_user_model()


def _captura():
    saida = BytesIO()
    Image.new('RGB', (32, 32), 'gray').save(saida, format='JPEG')
    return base64.b64encode(saida.getvalue()).decode('ascii')


CAPTURA_JPEG = _captura()


class TransporteFluxosTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.instituicao_usuario = Usuario.objects.create_user(
            username='escola@example.test',
            email='escola@example.test',
            password='SenhaForte123',
            first_name='Escola',
            last_name='Teste',
            is_aprovado=True,
        )
        cls.instituicao = Instituicao.objects.create(usuario=cls.instituicao_usuario)

        cls.motorista_usuario = Usuario.objects.create_user(
            username='motorista@example.test',
            email='motorista@example.test',
            password='SenhaForte123',
            first_name='Motorista',
            last_name='Teste',
            is_aprovado=True,
        )
        cls.motorista = Motorista.objects.create(usuario=cls.motorista_usuario, cpf='12345678901')

        cls.responsavel_usuario = Usuario.objects.create_user(
            username='responsavel@example.test',
            email='responsavel@example.test',
            password='SenhaForte123',
            first_name='Responsável',
            last_name='Teste',
            is_aprovado=True,
        )
        cls.responsavel = Responsavel.objects.create(
            usuario=cls.responsavel_usuario,
            cpf='10987654321',
            foto_perfil='perfil_responsaveis/teste.jpg',
        )
        cls.aluno = Aluno.objects.create(
            nome='Aluno Teste',
            data_nascimento='2016-01-01',
            responsavel=cls.responsavel,
            dados_faciais='[]',
            foto_perfil='perfil_alunos/teste.jpg',
            is_aprovado=True,
            termo_consentimento=True,
        )
        cls.veiculo = Veiculo.objects.create(
            modelo='Van de teste', capacidade=12, placa='ABC1234', cor='Branca'
        )
        cls.veiculo.motoristas_autorizados.add(cls.motorista)
        cls.veiculo.alunos_autorizados.add(cls.aluno)

    def setUp(self):
        # As APIs só reprocessam viagens sem GPS a cada 20 s; cada teste começa do zero.
        cache.clear()

    def revisoes(self, **parametros):
        return self.client.get(reverse('api_revisoes'), parametros).json()

    def viagem_de_agora(self, veiculo=None):
        """Viagem programada para o motorista, com saída há um minuto: o botão já apareceu."""
        veiculo = veiculo or self.veiculo
        rota = RotaPlanejada.objects.create(nome=f'Linha {veiculo.placa}', sentido='ida')
        for ordem in (1, 2, 3):
            ParadaRota.objects.create(rota=rota, nome=f'Ponto {ordem}', ordem=ordem,
                                      latitude=-15.80 + ordem * 0.01, longitude=-47.90)
        saida = timezone.localtime() - timedelta(minutes=1)
        programacao = ProgramacaoTransporte.objects.create(
            veiculo=veiculo, rota=rota, motorista=self.motorista, turno='manha',
            horario_saida=saida.time().replace(microsecond=0), duracao_minutos=30,
            dias_semana=[saida.weekday()],
        )
        return Viagem.objects.create(programacao=programacao, data=saida.date(),
                                     horario_saida=programacao.horario_saida)

    def criar_rota(self):
        return Rota.objects.create(
            veiculo=self.veiculo,
            motorista=self.motorista,
            inicio=timezone.now(),
            ativa=True,
        )

    def test_motorista_nao_pode_finalizar_com_aluno_a_bordo(self):
        rota = self.criar_rota()
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        self.client.force_login(self.motorista_usuario)

        response = self.client.post(reverse('finalizar_rota'))

        rota.refresh_from_db()
        self.assertRedirects(response, reverse('home'))
        self.assertTrue(rota.ativa)

    def test_motorista_inicia_a_viagem_programada(self):
        viagem = self.viagem_de_agora()
        self.client.force_login(self.motorista_usuario)

        response = self.client.post(reverse('iniciar_rota'), {'viagem_id': viagem.pk})

        self.assertRedirects(response, reverse('home'))
        rota = Rota.objects.get(motorista=self.motorista, ativa=True)
        self.assertEqual((rota.veiculo, rota.viagem), (self.veiculo, viagem))
        self.assertIsNotNone(rota.inicio)

    def test_motorista_nao_inicia_viagem_escolhendo_so_o_onibus(self):
        self.client.force_login(self.motorista_usuario)

        response = self.client.post(reverse('iniciar_rota'), {'veiculo_id': self.veiculo.id})

        self.assertRedirects(response, reverse('home'))
        self.assertFalse(Rota.objects.filter(motorista=self.motorista).exists())

    def test_botao_de_iniciar_so_vale_a_partir_da_saida(self):
        viagem = self.viagem_de_agora()
        Viagem.objects.filter(pk=viagem.pk).update(
            horario_saida=(timezone.localtime() + timedelta(minutes=8)).time().replace(microsecond=0),
        )
        self.client.force_login(self.motorista_usuario)

        self.client.post(reverse('iniciar_rota'), {'viagem_id': viagem.pk})

        self.assertFalse(Rota.objects.filter(motorista=self.motorista).exists())

    def test_motorista_nao_pode_iniciar_veiculo_nao_autorizado(self):
        outro_veiculo = Veiculo.objects.create(
            modelo='Van não autorizada', capacidade=8, placa='ZZZ1111', cor='Prata',
        )
        viagem = self.viagem_de_agora(outro_veiculo)
        self.client.force_login(self.motorista_usuario)

        response = self.client.post(reverse('iniciar_rota'), {'viagem_id': viagem.pk})

        self.assertRedirects(response, reverse('home'))
        self.assertFalse(Rota.objects.filter(motorista=self.motorista, ativa=True).exists())

    def test_inicio_e_fim_de_rota_rejeitam_get(self):
        self.client.force_login(self.motorista_usuario)

        inicio = self.client.get(reverse('iniciar_rota'))
        fim = self.client.get(reverse('finalizar_rota'))

        self.assertEqual(inicio.status_code, 405)
        self.assertEqual(fim.status_code, 405)

    def test_motorista_pode_finalizar_quando_todos_desembarcaram(self):
        rota = self.criar_rota()
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='desembarque', autorizado=True)
        self.client.force_login(self.motorista_usuario)

        response = self.client.post(reverse('finalizar_rota'))

        rota.refresh_from_db()
        self.assertRedirects(response, reverse('home'))
        self.assertFalse(rota.ativa)
        self.assertIsNotNone(rota.fim)

    def test_painel_de_rota_ativa_exibe_camera_embutida(self):
        self.criar_rota()
        self.client.force_login(self.motorista_usuario)

        response = self.client.get(reverse('home'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Ativar câmera')
        self.assertContains(response, 'Capturar embarque/desembarque')
        self.assertContains(response, 'intervalo = setInterval(enviar, 3000)')
        self.assertContains(response, 'maximumAge: 0')

    def test_camera_fica_so_dentro_da_viagem_em_andamento(self):
        self.client.force_login(self.motorista_usuario)
        self.assertNotContains(self.client.get(reverse('home')), 'Capturar embarque/desembarque')
        self.assertRedirects(self.client.get(reverse('simulador_catraca')), reverse('home') + '#camera', fetch_redirect_response=False)

        self.criar_rota()
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'id="camera"')
        self.assertNotContains(response, 'Câmera de embarque')

    def test_reconhecimento_trava_so_a_viagem(self):
        # No PostgreSQL, FOR UPDATE no lado anulável de um LEFT JOIN (o ônibus) derruba a leitura;
        # o SQLite dos testes ignora a trava, então o teste confere como ela é pedida.
        from django.db.models.query import QuerySet
        original = QuerySet.select_for_update
        pedidos = []

        def registrar(queryset, *args, **kwargs):
            pedidos.append((queryset.model, kwargs.get('of')))
            return original(queryset, *args, **kwargs)
        self.criar_rota()
        self.client.force_login(self.motorista_usuario)
        captura = 'data:image/jpeg;base64,' + CAPTURA_JPEG
        with patch.object(QuerySet, 'select_for_update', registrar), \
             patch('transporte.views.face_recognition.load_image_file'), \
             patch('transporte.views.face_recognition.face_encodings', return_value=[object()]), \
             patch('transporte.views.face_recognition.compare_faces', return_value=[False]):
            response = self.client.post(
                reverse('api_reconhecimento'), data=json.dumps({'imagem': captura}),
                content_type='application/json',
            )

        self.assertEqual(response.json()['status'], 'desconhecido')
        self.assertIn((Rota, ('self',)), pedidos)

    def test_tela_de_monitoramento_exibe_abas_e_carrega_contadores_dinamicos(self):
        rota = self.criar_rota()
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        Localizacao.objects.create(rota=rota, latitude=-15.78, longitude=-47.92)
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get(reverse('mapa_unificado'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Viagens ativas')
        self.assertContains(response, 'Histórico de viagens')
        self.assertContains(response, 'indicadores')

    def test_home_da_instituicao_exibe_dashboard_e_acesso_ao_monitoramento(self):
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get(reverse('home'))
        html = response.content.decode()

        self.assertLess(html.index('Visão geral da operação'), html.index('Abrir monitoramento'))
        self.assertContains(response, 'aria-label="Menu principal"')
        self.assertNotContains(response, 'aria-label="Ações rápidas"')
        self.assertContains(response, 'Abrir monitoramento')
        self.assertNotContains(response, 'Resumo do monitoramento')
        self.assertNotContains(response, 'Rotas com GPS atualizado')

    @override_settings(CARTO_API_KEY='cartotestkey')
    def test_tela_de_mapa_mostra_indicadores_proprios_e_area_do_mapa(self):
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get(reverse('mapa_unificado'))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertLess(html.index('id="indicadores"'), html.index('id="mapa-frota"'))
        self.assertContains(response, 'Acompanhamento da frota')
        self.assertContains(response, 'id="aba-ativas"')
        self.assertContains(response, 'id="aba-historico"')
        self.assertContains(response, 'class="abas-linha mb-6" role="tablist"')
        self.assertContains(response, 'id="lista-rotas"')
        self.assertNotContains(response, 'id="carregando-aba"')
        self.assertContains(response, 'id="indicadores" class="esboco-onda')
        self.assertContains(response, 'aria-label="Carregando viagens"')
        self.assertContains(response, reverse('revisoes_viagens'))
        self.assertNotContains(response, 'interrupcao-slide')
        self.assertContains(response, 'id="pagina-anterior"')
        self.assertContains(response, 'id="pagina-proxima"')
        self.assertContains(response, 'id="legenda-mapa"')
        self.assertContains(response, 'viagens ativas')
        self.assertContains(response, 'Viagens exibidas')
        self.assertNotContains(response, 'Canceladas')
        self.assertNotContains(response, 'id="seletor-rota"')
        self.assertContains(response, "const cartoApiKey = 'cartotestkey';")
        self.assertContains(response, 'basemaps.cartocdn.com')
        self.assertNotContains(response, 'tile.openstreetmap.org')

    def test_interrupcoes_sao_exibidas_em_carrossel_navegavel(self):
        primeira = self.criar_rota()
        primeira.interrompida = True
        primeira.interrompida_em = timezone.now()
        primeira.save(update_fields=['interrompida', 'interrompida_em'])
        segundo_veiculo = Veiculo.objects.create(
            modelo='Ônibus de teste', capacidade=30, placa='DEF5678', cor='Azul',
        )
        Rota.objects.create(
            veiculo=segundo_veiculo, motorista=self.motorista, inicio=timezone.now(),
            ativa=False, interrompida=True, interrompida_em=timezone.now(),
        )
        self.client.force_login(self.instituicao_usuario)

        pagina = self.client.get(reverse('revisoes_viagens'))
        pendentes = self.revisoes(aba='pendentes')
        so_revisao = self.revisoes(aba='pendentes', situacao='revisao')

        self.assertEqual(pagina.status_code, 200)
        self.assertContains(pagina, 'id="mapa-revisao"')
        self.assertContains(pagina, 'id="modelo-formulario-revisao"')
        self.assertEqual(pendentes['total'], 2)
        self.assertEqual({item['situacao'] for item in pendentes['itens']}, {'pendente', 'ciencia'})
        self.assertEqual([item['id'] for item in so_revisao['itens']], [primeira.pk])
        self.assertEqual(pendentes['contagem']['aguardando_revisao'], 1)
        self.assertEqual(pendentes['contagem']['aguardando_ciencia'], 1)

    def test_mapa_sem_rota_selecionada_mostra_todos_os_onibus(self):
        rota_1 = self.criar_rota()
        Localizacao.objects.create(rota=rota_1, latitude=-15.78, longitude=-47.92)
        veiculo_2 = Veiculo.objects.create(
            modelo='Micro-ônibus teste', capacidade=20, placa='XYZ9876', cor='Azul',
        )
        rota_2 = Rota.objects.create(
            veiculo=veiculo_2, motorista=self.motorista, inicio=timezone.now(), ativa=True,
        )
        Localizacao.objects.create(rota=rota_2, latitude=-15.77, longitude=-47.91)
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get(reverse('api_mapa_unificado'))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIsNone(payload['rota'])
        self.assertEqual(payload['trajeto'], [])
        self.assertEqual(
            {p['rota_id'] for p in payload['posicoes_ativas']}, {rota_1.pk, rota_2.pk},
        )
        self.assertEqual(len(payload['rotas']), 2)

        somente = self.client.get(
            reverse('api_mapa_unificado'), {'somente_posicoes': '1', 'veiculo': veiculo_2.pk},
        ).json()
        self.assertEqual([p['rota_id'] for p in somente['posicoes_ativas']], [rota_2.pk])

    def test_mapa_busca_a_posicao_apenas_da_rota_selecionada(self):
        rota_1 = self.criar_rota()
        Localizacao.objects.create(rota=rota_1, latitude=-15.78, longitude=-47.92)
        rota_2 = self.criar_rota()
        Localizacao.objects.create(rota=rota_2, latitude=-15.77, longitude=-47.91)
        self.client.force_login(self.instituicao_usuario)

        payload = self.client.get(
            reverse('api_mapa_unificado'),
            {'contexto': 'ativas', 'rota': rota_2.pk},
        ).json()

        self.assertEqual(payload['rota']['id'], rota_2.pk)
        self.assertEqual([p['rota_id'] for p in payload['posicoes_ativas']], [rota_2.pk])

    def test_api_atualiza_posicao_somente_da_rota_solicitada(self):
        rota = self.criar_rota()
        localizacao = Localizacao.objects.create(
            rota=rota, latitude=-15.78, longitude=-47.92,
        )
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get(
            reverse('api_posicao_rota', args=[rota.pk]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['rota_id'], rota.pk)
        self.assertEqual(response.json()['posicao']['latitude'], float(localizacao.latitude))

    def test_tempo_sem_atualizacao_e_exibido_em_portugues(self):
        agora = timezone.now()

        self.assertEqual(
            tempo_decorrido_pt(agora - timedelta(days=14), agora),
            '2 semanas',
        )

    @patch('transporte.views.ROTAS_POR_PAGINA', 5)
    def test_rotas_ativas_sao_paginadas_no_servidor(self):
        for _ in range(6):
            self.criar_rota()
        self.client.force_login(self.instituicao_usuario)

        payload = self.client.get(
            reverse('api_mapa_unificado'),
            {'contexto': 'ativas', 'pagina': 2, 'somente_lista': '1'},
        ).json()

        self.assertEqual(payload['total'], 6)
        self.assertEqual(payload['pagina'], 2)
        self.assertEqual(payload['paginas'], 2)
        self.assertEqual(len(payload['rotas']), 1)
        self.assertEqual(payload['posicoes_ativas'], [])
        self.assertEqual(payload['resumo'], {})

    def test_busca_dos_filtros_de_monitoramento_respeita_o_perfil(self):
        self.client.force_login(self.responsavel_usuario)

        alunos = self.client.get(
            reverse('api_filtros_monitoramento'),
            {'tipo': 'aluno', 'q': 'Aluno'},
        ).json()['results']
        motoristas = self.client.get(
            reverse('api_filtros_monitoramento'),
            {'tipo': 'motorista', 'q': 'Motorista'},
        )

        self.assertEqual(alunos, [{'id': self.aluno.pk, 'label': self.aluno.nome}])
        self.assertEqual(motoristas.status_code, 403)

    def test_api_do_mapa_entrega_cada_parte_da_tela_em_separado(self):
        rota = self.criar_rota()
        Localizacao.objects.create(rota=rota, latitude=-15.78, longitude=-47.92)
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        self.client.force_login(self.instituicao_usuario)
        url = reverse('api_mapa_unificado')

        resumo = self.client.get(url, {'parte': 'resumo'}).json()
        lista = self.client.get(url, {'parte': 'lista'}).json()
        posicoes = self.client.get(url, {'parte': 'posicoes'}).json()
        detalhes = self.client.get(url, {'parte': 'rota', 'rota': rota.pk}).json()
        historico = self.client.get(url, {'parte': 'lista', 'contexto': 'historico'}).json()

        self.assertEqual(resumo['resumo']['alunos_abordo'], 1)
        self.assertNotIn('rotas', resumo)
        self.assertEqual([item['id'] for item in lista['rotas']], [rota.pk])
        self.assertEqual(lista['resumo'], {})
        self.assertEqual([item['rota_id'] for item in posicoes['posicoes_ativas']], [rota.pk])
        self.assertEqual(detalhes['rota']['id'], rota.pk)
        self.assertEqual([aluno['id'] for aluno in detalhes['alunos_abordo']], [self.aluno.pk])
        self.assertEqual([item['rota_id'] for item in detalhes['posicoes_ativas']], [rota.pk])
        self.assertNotIn('rotas', detalhes)
        self.assertEqual(historico['total'], 0)

    def test_detalhes_por_parte_respeitam_o_responsavel(self):
        rota = Rota.objects.create(
            veiculo=Veiculo.objects.create(modelo='Outro', capacidade=10, placa='OUT1234', cor='Azul'),
            motorista=self.motorista, inicio=timezone.now(), ativa=True,
        )
        self.client.force_login(self.responsavel_usuario)

        response = self.client.get(reverse('api_mapa_unificado'), {'parte': 'rota', 'rota': rota.pk})

        self.assertEqual(response.status_code, 404)

    def test_pagina_de_revisoes_e_exclusiva_da_instituicao(self):
        self.client.force_login(self.responsavel_usuario)

        pagina = self.client.get(reverse('revisoes_viagens'))
        api = self.client.get(reverse('api_revisoes'))

        self.assertRedirects(pagina, reverse('home'))
        self.assertEqual(api.status_code, 403)

    def test_resumo_de_rotas_ativas_ignora_eventos_de_rotas_encerradas(self):
        ativa = self.criar_rota()
        encerrada = self.criar_rota()
        encerrada.ativa = False
        encerrada.fim = timezone.now()
        encerrada.save(update_fields=['ativa', 'fim'])
        Evento.objects.create(rota=ativa, aluno=self.aluno, tipo='embarque', autorizado=True)
        Evento.objects.create(rota=encerrada, aluno=self.aluno, tipo='embarque', autorizado=True)
        Evento.objects.create(rota=encerrada, aluno=self.aluno, tipo='desembarque', autorizado=True)
        self.client.force_login(self.instituicao_usuario)

        payload = self.client.get(reverse('api_mapa_unificado')).json()

        self.assertEqual(payload['resumo']['embarques'], 1)
        self.assertEqual(payload['resumo']['desembarques'], 0)
        self.assertEqual(payload['resumo']['alunos_abordo'], 1)

    def test_mapa_pode_selecionar_rota_historica_e_exibir_seu_trajeto(self):
        rota = self.criar_rota()
        rota.ativa = False
        rota.fim = timezone.now()
        rota.save(update_fields=['ativa', 'fim'])
        Localizacao.objects.create(rota=rota, latitude=-15.78, longitude=-47.92)
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get(reverse('api_mapa_unificado'), {'rota': rota.id})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['rota']['id'], rota.id)
        self.assertEqual(payload['rota']['capacidade'], self.veiculo.capacidade)
        self.assertEqual(len(payload['trajeto']), 1)

    def test_historico_filtra_rotas_e_calcula_totais_no_periodo(self):
        rota = self.criar_rota()
        rota.ativa = False
        rota.fim = timezone.now()
        rota.save(update_fields=['ativa', 'fim'])
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='desembarque', autorizado=True)
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get(reverse('api_mapa_unificado'), {'contexto': 'historico'})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['total'], 1)
        self.assertEqual(payload['resumo']['concluidas'], 1)
        self.assertEqual(payload['resumo']['embarques'], 1)
        self.assertEqual(payload['resumo']['desembarques'], 1)

        dia = timezone.localdate().strftime('%d/%m/%Y')
        resposta_formato_brasileiro = self.client.get(
            reverse('api_mapa_unificado'),
            {'contexto': 'historico', 'data_inicio': dia, 'data_fim': dia},
        )
        self.assertEqual(resposta_formato_brasileiro.status_code, 200)
        self.assertEqual(resposta_formato_brasileiro.json()['total'], 1)

    def test_api_distingue_historico_vazio_de_busca_sem_resultado(self):
        self.client.force_login(self.instituicao_usuario)
        url = reverse('api_mapa_unificado')

        vazio = self.client.get(url, {'contexto': 'historico'}).json()
        self.assertFalse(vazio['possui_historico'])
        self.assertFalse(vazio['possui_ativas'])

        Rota.objects.create(
            veiculo=self.veiculo, motorista=self.motorista,
            inicio=timezone.now(), fim=timezone.now(), ativa=False,
        )
        filtrado = self.client.get(url, {'contexto': 'historico', 'q': 'inexistente'}).json()
        self.assertEqual(filtrado['total'], 0)
        self.assertTrue(filtrado['possui_historico'])

    def test_rota_interrompida_entra_no_historico_como_revisada_apos_revisao(self):
        rota = self.criar_rota()
        Rota.objects.filter(pk=rota.pk).update(interrompida=True, interrompida_em=timezone.now())
        self.client.force_login(self.instituicao_usuario)
        url = reverse('api_mapa_unificado')

        self.assertEqual(self.client.get(url, {'contexto': 'historico'}).json()['rotas'], [])
        self.client.post(reverse('resolver_rota_interrompida', args=(rota.pk,)), {
            'observacao': 'Situação verificada.', 'confirmacao_seguranca': 'on',
        })
        historico = self.client.get(url, {'contexto': 'historico'}).json()
        detalhes = self.client.get(url, {'parte': 'rota', 'rota': rota.pk}).json()

        # A revisada fica só na tela de revisões; os detalhes continuam acessíveis.
        self.assertEqual(historico['rotas'], [])
        self.assertTrue(detalhes['rota']['revisada'])
        lista = self.client.get(url, {'somente_lista': '1'}).json()
        self.assertFalse(lista['possui_ativas'])
        self.assertFalse(lista['possui_historico'])

    @patch('transporte.views.ROTAS_POR_PAGINA', 5)
    def test_historico_carrega_cinco_rotas_por_pagina(self):
        for minutos in range(6):
            Rota.objects.create(
                veiculo=self.veiculo,
                motorista=self.motorista,
                inicio=timezone.now() - timedelta(minutes=minutos),
                fim=timezone.now(),
                ativa=False,
            )
        self.client.force_login(self.instituicao_usuario)

        primeira = self.client.get(
            reverse('api_mapa_unificado'),
            {'contexto': 'historico'},
        ).json()
        segunda = self.client.get(
            reverse('api_mapa_unificado'),
            {'contexto': 'historico', 'pagina': 2},
        ).json()

        self.assertEqual(primeira['total'], 6)
        self.assertEqual(primeira['paginas'], 2)
        self.assertEqual(len(primeira['rotas']), 5)
        self.assertEqual(len(segunda['rotas']), 1)

    def test_rota_encerrada_nao_deixa_aluno_a_bordo_e_avisa_saida_sem_registro(self):
        rota = self.criar_rota()
        rota.ativa = False
        rota.fim = timezone.now()
        rota.save(update_fields=['ativa', 'fim'])
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        self.client.force_login(self.instituicao_usuario)

        payload = self.client.get(
            reverse('api_mapa_unificado'), {'contexto': 'historico', 'rota': rota.id},
        ).json()

        aluno = payload['rota']['alunos_historico'][0]
        self.assertEqual(payload['alunos_abordo'], [])
        self.assertFalse(aluno['a_bordo'])
        self.assertTrue(aluno['sem_registro'])
        self.assertIsNotNone(aluno['hora_desembarque'])

    def test_detalhe_historico_preserva_aluno_desembarcado_na_lista_completa(self):
        rota = self.criar_rota()
        rota.ativa = False
        rota.fim = timezone.now()
        rota.save(update_fields=['ativa', 'fim'])
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='desembarque', autorizado=True)
        self.client.force_login(self.instituicao_usuario)

        payload = self.client.get(
            reverse('api_mapa_unificado'),
            {'contexto': 'historico', 'rota': rota.id},
        ).json()

        self.assertEqual(payload['alunos_abordo'], [])
        self.assertEqual(payload['rota']['total_alunos'], 1)
        self.assertFalse(payload['rota']['alunos_historico'][0]['a_bordo'])
        self.assertIsNotNone(payload['rota']['alunos_historico'][0]['hora_embarque'])
        self.assertIsNotNone(payload['rota']['alunos_historico'][0]['hora_desembarque'])
        self.assertIsNotNone(payload['rota']['duracao_segundos'])

    def test_comando_de_dados_demo_cria_fluxo_completo_e_e_idempotente(self):
        with override_settings(SUPABASE_URL=''):
            call_command('popular_dados_demo', stdout=StringIO())
            call_command('popular_dados_demo', stdout=StringIO())

        self.assertTrue(Instituicao.objects.filter(usuario__email='demo.escola@example.test').exists())
        self.assertEqual(Veiculo.objects.filter(placa__startswith='DEMO').count(), 2)
        self.assertEqual(Rota.objects.filter(veiculo__placa__startswith='DEMO', ativa=True).count(), 2)
        self.assertEqual(Rota.objects.filter(veiculo__placa__startswith='DEMO', ativa=False).count(), 1)
        self.assertTrue(Evento.objects.filter(rota__veiculo__placa__startswith='DEMO', tipo='embarque').exists())
        self.assertTrue(Evento.objects.filter(rota__veiculo__placa__startswith='DEMO', tipo='desembarque').exists())

    @override_settings(SUPABASE_URL='postgresql://demo.invalid/example')
    def test_comando_de_dados_demo_bloqueia_banco_supabase_sem_confirmacao(self):
        with self.assertRaises(CommandError):
            call_command('popular_dados_demo', stdout=StringIO())

        self.assertFalse(Usuario.objects.filter(email='demo.escola@example.test').exists())

    def test_rota_sem_gps_por_mais_de_15_minutos_e_encerrada_sem_alunos_a_bordo(self):
        rota = self.criar_rota()
        Rota.objects.filter(pk=rota.pk).update(inicio=timezone.now() - timedelta(minutes=16))
        self.client.force_login(self.instituicao_usuario)

        pendentes = self.revisoes(aba='pendentes')

        rota.refresh_from_db()
        self.assertFalse(rota.ativa)
        self.assertTrue(rota.interrompida)
        self.assertIsNotNone(rota.fim)
        self.assertEqual([(item['id'], item['situacao']) for item in pendentes['itens']], [(rota.pk, 'ciencia')])
        pagina = self.client.get(reverse('revisoes_viagens'))
        self.assertContains(pagina, 'Estou ciente deste encerramento automático')

    def test_instituicao_pode_confirmar_ciencia_de_rota_encerrada_automaticamente(self):
        rota = self.criar_rota()
        Rota.objects.filter(pk=rota.pk).update(
            ativa=False, interrompida=True, fim=timezone.now(),
        )
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(
            reverse('confirmar_ciencia_rota_encerrada', args=(rota.pk,)),
            {'confirmacao_ciencia': 'on'},
        )

        rota.refresh_from_db()
        self.assertRedirects(response, reverse('home'))
        self.assertTrue(rota.instituicao_ciente_encerramento)
        self.assertFalse(rota.ativa)
        self.assertIsNone(rota.resolvida_por)
        self.assertEqual(self.revisoes(aba='pendentes')['total'], 0)
        historico = self.revisoes(aba='historico')
        self.assertEqual([(item['id'], item['situacao']) for item in historico['itens']], [(rota.pk, 'automatica')])
        self.assertEqual(historico['itens'][0]['revisado_por'], self.instituicao_usuario.get_full_name() or self.instituicao_usuario.email)

    def test_responsavel_nao_pode_confirmar_ciencia_de_rota_encerrada(self):
        rota = self.criar_rota()
        Rota.objects.filter(pk=rota.pk).update(
            ativa=False, interrompida=True, fim=timezone.now(),
        )
        self.client.force_login(self.responsavel_usuario)

        response = self.client.post(
            reverse('confirmar_ciencia_rota_encerrada', args=(rota.pk,)),
            {'confirmacao_ciencia': 'on'},
        )

        rota.refresh_from_db()
        self.assertRedirects(response, reverse('home'))
        self.assertFalse(rota.instituicao_ciente_encerramento)

    def test_confirmar_ciencia_via_ajax_responde_json_sem_redirecionar(self):
        rota = self.criar_rota()
        Rota.objects.filter(pk=rota.pk).update(
            ativa=False, interrompida=True, fim=timezone.now(),
        )
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(
            reverse('confirmar_ciencia_rota_encerrada', args=(rota.pk,)),
            {'confirmacao_ciencia': 'on'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        rota.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        self.assertTrue(rota.instituicao_ciente_encerramento)

    def test_monitoramento_lista_apenas_interrupcoes_pendentes(self):
        revisada = self.criar_rota()
        Rota.objects.filter(pk=revisada.pk).update(
            ativa=False, interrompida=True, interrompida_em=timezone.now(), fim=timezone.now(),
            resolvida_por=self.instituicao_usuario, resolvida_em=timezone.now(),
            observacao_resolucao='Alunos verificados',
        )
        pendente = self.criar_rota()
        Rota.objects.filter(pk=pendente.pk).update(
            interrompida=True, interrompida_em=timezone.now(),
        )
        self.client.force_login(self.instituicao_usuario)

        pendentes = self.revisoes(aba='pendentes')
        historico = self.revisoes(aba='historico', q='verificados')

        self.assertEqual([item['id'] for item in pendentes['itens']], [pendente.pk])
        self.assertEqual([item['id'] for item in historico['itens']], [revisada.pk])
        self.assertEqual(historico['itens'][0]['situacao'], 'revisada')
        self.assertEqual(historico['itens'][0]['observacao'], 'Alunos verificados')
        self.assertEqual(self.revisoes(parte='contagem')['contagem'], {
            'aguardando_revisao': 1, 'aguardando_ciencia': 0, 'revisadas': 1, 'automaticas': 0,
        })

    def test_rota_sem_gps_com_aluno_a_bordo_fica_pendente_e_reserva_recursos(self):
        rota = self.criar_rota()
        Rota.objects.filter(pk=rota.pk).update(inicio=timezone.now() - timedelta(minutes=16))
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        self.client.force_login(self.instituicao_usuario)

        pendentes = self.revisoes(aba='pendentes')

        rota.refresh_from_db()
        self.assertTrue(rota.ativa)
        self.assertTrue(rota.interrompida)
        self.assertEqual(pendentes['itens'][0]['situacao'], 'pendente')
        self.assertEqual(pendentes['itens'][0]['alunos_a_bordo'], 1)
        pagina = self.client.get(reverse('revisoes_viagens'), {'rota': rota.pk})
        self.assertEqual(pagina.context['aba_inicial'], 'pendentes')
        self.assertContains(pagina, 'permanecem reservados')

    def test_rota_com_gps_sem_sinal_por_mais_de_90_segundos_ainda_pode_retornar(self):
        rota = self.criar_rota()
        ponto = Localizacao.objects.create(rota=rota, latitude=-15.78, longitude=-47.92)
        Localizacao.objects.filter(pk=ponto.pk).update(timestamp=timezone.now() - timedelta(minutes=2))
        self.client.force_login(self.instituicao_usuario)

        resumo = self.client.get(reverse('api_mapa_unificado'), {'parte': 'resumo'}).json()

        rota.refresh_from_db()
        self.assertTrue(rota.ativa)
        self.assertFalse(rota.interrompida)
        self.assertEqual(resumo['resumo']['rotas_sem_sinal'], 1)
        self.assertNotIn('rotas', resumo)

    def test_iniciar_rota_libera_rota_fantasma_sem_alunos_a_bordo(self):
        rota_antiga = self.criar_rota()
        Rota.objects.filter(pk=rota_antiga.pk).update(inicio=timezone.now() - timedelta(minutes=16))
        viagem = self.viagem_de_agora()
        self.client.force_login(self.motorista_usuario)

        response = self.client.post(reverse('iniciar_rota'), {'viagem_id': viagem.pk})

        rota_antiga.refresh_from_db()
        self.assertRedirects(response, reverse('home'))
        self.assertFalse(rota_antiga.ativa)
        self.assertTrue(rota_antiga.interrompida)
        self.assertEqual(Rota.objects.filter(motorista=self.motorista, ativa=True).count(), 1)

    def test_instituicao_pode_resolver_interrupcao_com_registro_de_revisao(self):
        rota = self.criar_rota()
        Rota.objects.filter(pk=rota.pk).update(inicio=timezone.now() - timedelta(minutes=16))
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        self.client.force_login(self.instituicao_usuario)
        self.revisoes(parte='contagem')

        response = self.client.post(reverse('resolver_rota_interrompida', args=(rota.pk,)), {
            'observacao': 'Aluno localizado e situação confirmada pela instituição.',
            'confirmacao_seguranca': 'on',
        })

        rota.refresh_from_db()
        self.assertRedirects(response, reverse('home'))
        self.assertFalse(rota.ativa)
        self.assertEqual(rota.resolvida_por, self.instituicao_usuario)
        self.assertIsNotNone(rota.resolvida_em)
        self.assertEqual(rota.observacao_resolucao, 'Aluno localizado e situação confirmada pela instituição.')

    def test_revisao_assincrona_mantem_usuario_no_monitoramento_sem_alunos(self):
        rota = self.criar_rota()
        Rota.objects.filter(pk=rota.pk).update(interrompida=True)
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(
            reverse('resolver_rota_interrompida', args=(rota.pk,)),
            {
                'observacao': 'Veículo verificado e nenhum aluno estava a bordo.',
                'confirmacao_seguranca': 'on',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )

        rota.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('Location', response)
        self.assertTrue(response.json()['ok'])
        self.assertIn('Ação concluída', response.json()['mensagem'])
        self.assertFalse(rota.ativa)
        self.assertEqual(rota.resolvida_por, self.instituicao_usuario)

    def test_gps_nao_reativa_rota_interrompida_aguardando_revisao(self):
        rota = self.criar_rota()
        Rota.objects.filter(pk=rota.pk).update(inicio=timezone.now() - timedelta(minutes=16))
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        self.client.force_login(self.motorista_usuario)

        response = self.client.post(
            reverse('api_gps'),
            data=json.dumps({'latitude': -15.78, 'longitude': -47.92}),
            content_type='application/json',
        )

        rota.refresh_from_db()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['status'], 'interrompida')
        self.assertTrue(rota.ativa)
        self.assertTrue(rota.interrompida)
        self.assertFalse(Localizacao.objects.filter(rota=rota).exists())

    def test_cadastro_separado_de_motorista_foi_removido(self):
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get('/usuarios/painel/motoristas/novo/')

        self.assertEqual(response.status_code, 404)

    def test_cadastro_separado_de_motorista_nao_existe_para_responsavel(self):
        self.client.force_login(self.responsavel_usuario)

        response = self.client.get('/usuarios/painel/motoristas/novo/')

        self.assertEqual(response.status_code, 404)

    def test_veiculo_nao_altera_alunos_vinculados_pelas_programacoes(self):
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(reverse('editar_veiculo', args=(self.veiculo.id,)), {
            'modelo': self.veiculo.modelo, 'capacidade': str(self.veiculo.capacidade), 'placa': self.veiculo.placa,
            'cor': 'Verde', 'motoristas': [str(self.motorista.id)], 'alunos': [],
        })

        self.assertRedirects(response, reverse('painel_veiculos'))
        self.assertTrue(self.veiculo.alunos_autorizados.filter(pk=self.aluno.pk).exists())

    def test_servidor_recusa_placa_fora_do_padrao_mesmo_sem_validacao_no_navegador(self):
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(reverse('novo_veiculo'), {
            'modelo': 'Van', 'capacidade': '10', 'placa': '<b>12', 'cor': 'Branca',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'padrão brasileiro')
        self.assertFalse(Veiculo.objects.filter(modelo='Van', cor='Branca').exists())

    def test_veiculo_nao_associa_alunos_ou_motoristas_nao_aprovados(self):
        motorista_pendente_usuario = Usuario.objects.create_user(
            username='pendente-motorista@example.test', email='pendente-motorista@example.test',
            password='SenhaForte123', first_name='Pendente', last_name='Motorista',
        )
        motorista_pendente = Motorista.objects.create(
            usuario=motorista_pendente_usuario, cpf='12345678902',
        )
        aluno_pendente = Aluno.objects.create(
            nome='Aluno Pendente', data_nascimento='2017-01-01', responsavel=self.responsavel,
            dados_faciais='[]', foto_perfil='perfil_alunos/pendente.jpg', is_aprovado=False,
        )
        self.client.force_login(self.instituicao_usuario)

        self.client.post(reverse('novo_veiculo'), {
            'modelo': 'Van', 'capacidade': '10', 'placa': 'DEF5678', 'cor': 'Branca',
            'motoristas': [str(motorista_pendente.id)], 'alunos': [str(aluno_pendente.id)],
        })

        veiculo = Veiculo.objects.get(placa='DEF5678')
        self.assertFalse(veiculo.motoristas_autorizados.exists())
        self.assertFalse(veiculo.alunos_autorizados.exists())

    def test_cadastro_de_veiculo_recusa_arquivo_que_nao_e_foto_e_mantem_o_digitado(self):
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(reverse('novo_veiculo'), {
            'modelo': 'Van escolar', 'capacidade': '15', 'placa': 'TXT1A23', 'cor': 'Branca',
            'foto': SimpleUploadedFile('foto.txt', b'nao sou imagem', content_type='text/plain'),
        })

        self.assertContains(response, 'PNG ou JPG')
        self.assertContains(response, 'value="Van escolar"')
        self.assertFalse(Veiculo.objects.filter(placa='TXT1A23').exists())

    def test_veiculo_rejeita_placa_duplicada_sem_alterar_o_existente(self):
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(reverse('novo_veiculo'), {
            'modelo': 'Outro modelo', 'capacidade': '10', 'placa': self.veiculo.placa.lower(),
            'cor': 'Preta', 'motoristas': [], 'alunos': [],
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Veiculo.objects.filter(placa=self.veiculo.placa).count(), 1)
        self.assertEqual(Veiculo.objects.get(pk=self.veiculo.pk).modelo, 'Van de teste')

    def test_nao_pode_excluir_veiculo_com_historico_de_rota(self):
        self.criar_rota()
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(reverse('deletar_veiculo', args=(self.veiculo.id,)))

        self.assertRedirects(response, reverse('painel_veiculos'))
        self.assertTrue(Veiculo.objects.filter(pk=self.veiculo.pk).exists())

    def test_gps_rejeita_coordenada_fora_do_intervalo(self):
        self.criar_rota()
        self.client.force_login(self.motorista_usuario)

        response = self.client.post(
            reverse('api_gps'),
            data=json.dumps({'latitude': 120, 'longitude': -70}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Localizacao.objects.count(), 0)

    def test_gps_rejeita_nan_e_json_malformado(self):
        self.criar_rota()
        self.client.force_login(self.motorista_usuario)

        nan_response = self.client.post(
            reverse('api_gps'), data='{"latitude":"NaN","longitude":-70}', content_type='application/json',
        )
        malformed_response = self.client.post(
            reverse('api_gps'), data='{', content_type='application/json',
        )

        self.assertEqual(nan_response.status_code, 400)
        self.assertEqual(malformed_response.status_code, 400)
        self.assertEqual(Localizacao.objects.count(), 0)

    def test_reconhecimento_registra_embarque_e_depois_desembarque(self):
        rota = self.criar_rota()
        self.aluno.dados_faciais = json.dumps([0.1] * 128)
        self.aluno.save(update_fields=['dados_faciais'])
        self.client.force_login(self.motorista_usuario)
        captura = 'data:image/jpeg;base64,' + CAPTURA_JPEG

        with patch('transporte.views.face_recognition.load_image_file'), \
             patch('transporte.views.face_recognition.face_encodings', return_value=[object()]), \
             patch('transporte.views.face_recognition.compare_faces', return_value=[True]):
            embarque = self.client.post(
                reverse('api_reconhecimento'), data=json.dumps({'imagem': captura}),
                content_type='application/json',
            )
            Evento.objects.filter(rota=rota, aluno=self.aluno).update(
                data_hora=timezone.now() - timedelta(seconds=15),
            )
            desembarque = self.client.post(
                reverse('api_reconhecimento'), data=json.dumps({'imagem': captura}),
                content_type='application/json',
            )

        self.assertEqual(embarque.json()['tipo'], 'embarque')
        self.assertEqual(desembarque.json()['tipo'], 'desembarque')
        self.assertEqual(
            list(Evento.objects.filter(rota=rota, aluno=self.aluno).values_list('tipo', flat=True)),
            ['desembarque', 'embarque'],
        )

    def test_rosto_nao_reconhecido_so_avisa_a_camera_sem_registrar_nada(self):
        rota = self.criar_rota()
        self.client.force_login(self.motorista_usuario)
        captura = 'data:image/jpeg;base64,' + CAPTURA_JPEG

        with patch('transporte.views.face_recognition.load_image_file'), \
             patch('transporte.views.face_recognition.face_encodings', return_value=[object()]):
            response = self.client.post(
                reverse('api_reconhecimento'), data=json.dumps({'imagem': captura}),
                content_type='application/json',
            )

        self.assertEqual(response.json()['status'], 'desconhecido')
        self.assertFalse(Evento.objects.filter(rota=rota).exists())
        self.assertFalse(OcorrenciaTransporte.objects.exists())

    def test_reconhecimento_recusa_arquivo_que_nao_e_imagem(self):
        self.criar_rota()
        self.client.force_login(self.motorista_usuario)
        for conteudo in (b'texto', b'GIF89a' + b'\x00' * 40):
            resposta = self.client.post(
                reverse('api_reconhecimento'),
                json.dumps({'imagem': 'data:image/jpeg;base64,' + base64.b64encode(conteudo).decode('ascii')}),
                content_type='application/json',
            )
            self.assertEqual(resposta.status_code, 400)
        self.assertFalse(Evento.objects.exists())

    def test_reconhecimento_rejeita_captura_com_multiplos_rostos(self):
        rota = self.criar_rota()
        self.client.force_login(self.motorista_usuario)
        captura = 'data:image/jpeg;base64,' + CAPTURA_JPEG

        with patch('transporte.views.face_recognition.load_image_file'), \
             patch('transporte.views.face_recognition.face_encodings', return_value=[object(), object()]):
            response = self.client.post(
                reverse('api_reconhecimento'), data=json.dumps({'imagem': captura}),
                content_type='application/json',
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['status'], 'multiplos_rostos')
        self.assertFalse(Evento.objects.filter(rota=rota).exists())

    def test_historico_do_responsavel_retorna_apenas_rotas_com_seu_aluno(self):
        rota = self.criar_rota()
        Localizacao.objects.create(rota=rota, latitude=-23.550520, longitude=-46.633308)
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        self.client.force_login(self.responsavel_usuario)

        response = self.client.get(reverse('api_mapa_unificado'), {'rota': rota.id})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['rota']['id'], rota.id)
        self.assertEqual(len(payload['eventos']), 1)
        self.assertEqual(payload['eventos'][0]['aluno'], self.aluno.nome)

    def test_instituicao_ve_parada_estimada(self):
        rota = self.criar_rota()
        inicio = timezone.now() - timedelta(minutes=6)
        Rota.objects.filter(pk=rota.pk).update(inicio=inicio)
        for minuto in (0, 2, 4):
            ponto = Localizacao.objects.create(
                rota=rota, latitude=-15.78, longitude=-47.92,
            )
            Localizacao.objects.filter(pk=ponto.pk).update(
                timestamp=inicio + timedelta(minutes=minuto)
            )
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get(reverse('api_mapa_unificado'), {'rota': rota.id})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload['paradas']), 1)
        self.assertEqual(payload['paradas'][0]['duracao_minutos'], 4)

    def test_responsavel_nao_recebe_eventos_de_outro_responsavel(self):
        rota = self.criar_rota()
        outro_usuario = Usuario.objects.create_user(
            username='outro@example.test', email='outro@example.test', password='SenhaForte123',
            first_name='Outro', last_name='Responsável', is_aprovado=True,
        )
        outro_responsavel = Responsavel.objects.create(
            usuario=outro_usuario, cpf='11223344556', foto_perfil='perfil_responsaveis/outro.jpg'
        )
        outro_aluno = Aluno.objects.create(
            nome='Aluno de outra família', data_nascimento='2017-01-01', responsavel=outro_responsavel,
            dados_faciais='[]', foto_perfil='perfil_alunos/outro.jpg', is_aprovado=True,
        )
        Evento.objects.create(rota=rota, aluno=outro_aluno, tipo='embarque', autorizado=True)
        self.client.force_login(self.responsavel_usuario)

        response = self.client.get(reverse('api_mapa_unificado'))

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()['rota'])


class InicioPeloMotoristaTests(TransporteFluxosTests.__base__):
    """O motorista só inicia o que foi programado, no horário, e é avisado 10 minutos antes."""

    @classmethod
    def setUpTestData(cls):
        TransporteFluxosTests.setUpTestData.__func__(cls)

    def setUp(self):
        # Relógio fixo às 10h: perto da meia-noite, "daqui a 40 minutos" cairia no dia seguinte.
        from unittest import mock
        agora = timezone.make_aware(timezone.datetime.combine(timezone.localdate(), time(10, 0)))
        relogio = mock.patch('django.utils.timezone.now', return_value=agora)
        relogio.start()
        self.addCleanup(relogio.stop)

    def test_aviso_dez_minutos_antes_e_botao_no_horario(self):
        from usuarios.models import Notificacao
        from usuarios.notificacoes import sincronizar
        viagem = TransporteFluxosTests.viagem_de_agora(self)
        saida = timezone.localtime() + timedelta(minutes=8)
        Viagem.objects.filter(pk=viagem.pk).update(horario_saida=saida.time().replace(second=0, microsecond=0))
        self.client.force_login(self.motorista_usuario)

        pagina = self.client.get(reverse('home'))
        self.assertContains(pagina, 'Prepare-se')
        self.assertNotContains(pagina, 'name="viagem_id"')
        self.assertNotContains(pagina, 'veiculo_id')
        sincronizar(self.motorista_usuario)
        aviso = Notificacao.objects.get(chave=f'saida:{viagem.pk}:motorista:{self.motorista_usuario.pk}')
        self.assertTrue(aviso.requer_acao)

        Viagem.objects.filter(pk=viagem.pk).update(
            horario_saida=(timezone.localtime() - timedelta(minutes=1)).time().replace(microsecond=0),
        )
        pagina = self.client.get(reverse('home'))
        self.assertContains(pagina, 'Iniciar rota')
        self.assertContains(pagina, f'name="viagem_id" value="{viagem.pk}"')

    def test_sem_aviso_quando_falta_mais_de_dez_minutos(self):
        from usuarios.models import Notificacao
        from usuarios.notificacoes import sincronizar
        viagem = TransporteFluxosTests.viagem_de_agora(self)
        Viagem.objects.filter(pk=viagem.pk).update(
            horario_saida=(timezone.localtime() + timedelta(minutes=40)).time().replace(microsecond=0),
        )
        sincronizar(self.motorista_usuario)
        self.assertFalse(Notificacao.objects.filter(chave__startswith=f'saida:{viagem.pk}:').exists())
        self.client.force_login(self.motorista_usuario)
        self.assertContains(self.client.get(reverse('home')), 'Próxima viagem')


class GpsEmTodasAsTelasTests(TransporteFluxosTests.__base__):
    """O GPS do motorista em viagem vai em qualquer tela do perfil dele, não só na catraca."""

    @classmethod
    def setUpTestData(cls):
        TransporteFluxosTests.setUpTestData.__func__(cls)

    def test_envio_do_gps_em_qualquer_tela_so_durante_a_viagem(self):
        self.client.force_login(self.motorista_usuario)
        telas = [reverse('home'), reverse('escala_motoristas'), reverse('notificacoes'), reverse('ocorrencias_motorista')]
        for tela in telas:
            self.assertNotContains(self.client.get(tela), 'id="gps-selo"')
        viagem = TransporteFluxosTests.viagem_de_agora(self)
        Rota.objects.create(veiculo=viagem.programacao.veiculo, motorista=self.motorista_usuario.motorista,
                            viagem=viagem, inicio=timezone.now(), ativa=True)
        for tela in telas:
            pagina = self.client.get(tela)
            self.assertContains(pagina, reverse('api_gps'), msg_prefix=tela)
            self.assertContains(pagina, 'id="gps-selo"', count=1, msg_prefix=tela)


class EventosNoMapaTests(TransporteFluxosTests.__base__):
    """Embarque ou desembarque novo muda a versão: o mapa recarrega a viagem na hora."""

    @classmethod
    def setUpTestData(cls):
        TransporteFluxosTests.setUpTestData.__func__(cls)

    def test_versao_dos_eventos_muda_com_o_desembarque(self):
        from monitoramento.models import Evento
        viagem = TransporteFluxosTests.viagem_de_agora(self)
        rota = Rota.objects.create(veiculo=viagem.programacao.veiculo, motorista=self.motorista_usuario.motorista,
                                   viagem=viagem, inicio=timezone.now(), ativa=True)
        self.client.force_login(self.instituicao_usuario)
        url = reverse('api_posicao_rota', args=[rota.pk])
        detalhes = self.client.get(reverse('api_mapa_unificado'), {'parte': 'rota', 'rota': rota.pk}).json()
        antes = self.client.get(url).json()['eventos_versao']
        self.assertEqual(detalhes['rota']['eventos_versao'], antes)
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='desembarque', autorizado=True)
        self.assertNotEqual(self.client.get(url).json()['eventos_versao'], antes)


class EncerramentoNoDestinoTests(TransporteFluxosTests.__base__):
    """Encerra sozinho com o ônibus vazio e parado no destino; longe dele, só com o motivo."""

    DESTINO = (-15.77, -47.90)  # último ponto de viagem_de_agora
    ORIGEM = (-15.79, -47.90)

    @classmethod
    def setUpTestData(cls):
        TransporteFluxosTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.viagem = TransporteFluxosTests.viagem_de_agora(self)
        self.rota = Rota.objects.create(veiculo=self.veiculo, motorista=self.motorista, viagem=self.viagem,
                                        inicio=timezone.now() - timedelta(minutes=20), ativa=True)
        self.client.force_login(self.motorista_usuario)

    def posicao(self, lugar, minutos_atras):
        ponto = Localizacao.objects.create(rota=self.rota, latitude=lugar[0], longitude=lugar[1], do_aparelho=True)
        Localizacao.objects.filter(pk=ponto.pk).update(timestamp=timezone.now() - timedelta(minutes=minutos_atras))

    def enviar_gps(self, lugar):
        return self.client.post(reverse('api_gps'), json.dumps({'latitude': lugar[0], 'longitude': lugar[1]}),
                                content_type='application/json').json()

    def test_encerra_sozinho_depois_de_dois_minutos_no_destino(self):
        from usuarios.models import Notificacao
        from usuarios.notificacoes import sincronizar
        self.posicao(self.ORIGEM, 10)
        self.posicao(self.DESTINO, 3)
        resposta = self.enviar_gps(self.DESTINO)
        self.assertEqual(resposta['status'], 'encerrada')
        self.rota.refresh_from_db()
        self.assertFalse(self.rota.ativa)
        self.assertTrue(self.rota.encerrada_automaticamente)
        self.assertEqual(Viagem.objects.get(pk=self.viagem.pk).status, Viagem.STATUS_CONCLUIDA)
        sincronizar(self.motorista_usuario)
        self.assertTrue(Notificacao.objects.filter(chave=f'encerrada:{self.rota.pk}:motorista:{self.motorista_usuario.pk}').exists())

    def test_nao_encerra_recem_chegado_com_aluno_ou_sem_ter_saido_do_destino(self):
        self.posicao(self.ORIGEM, 10)
        self.assertEqual(self.enviar_gps(self.DESTINO)['status'], 'sucesso')  # acabou de chegar
        self.posicao(self.DESTINO, 3)
        Evento.objects.create(rota=self.rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        self.assertEqual(self.enviar_gps(self.DESTINO)['status'], 'sucesso')  # aluno a bordo
        Evento.objects.filter(rota=self.rota).delete()
        Localizacao.objects.filter(rota=self.rota).exclude(latitude=self.DESTINO[0]).delete()
        self.assertEqual(self.enviar_gps(self.DESTINO)['status'], 'sucesso')  # nunca saiu de perto
        self.assertTrue(Rota.objects.get(pk=self.rota.pk).ativa)

    def test_sem_sinal_no_destino_e_vazio_encerra_em_vez_de_interromper(self):
        from transporte.services import processar_rotas_sem_gps
        self.posicao(self.ORIGEM, 40)
        self.posicao(self.DESTINO, 20)
        processar_rotas_sem_gps()
        self.rota.refresh_from_db()
        self.assertEqual((self.rota.ativa, self.rota.interrompida, self.rota.encerrada_automaticamente), (False, False, True))

    def test_longe_do_destino_encerra_so_com_o_motivo(self):
        from monitoramento.models import OcorrenciaTransporte
        self.posicao(self.ORIGEM, 1)
        self.assertContains(self.client.get(reverse('home')), 'name="motivo"')
        resposta = self.client.post(reverse('finalizar_rota'))
        self.assertRedirects(resposta, f"{reverse('home')}?encerrar=motivo", fetch_redirect_response=False)
        self.assertTrue(Rota.objects.get(pk=self.rota.pk).ativa)
        self.client.post(reverse('finalizar_rota'), {'motivo': 'O ônibus quebrou; os alunos seguiram em outro.'})
        self.assertFalse(Rota.objects.get(pk=self.rota.pk).ativa)
        ocorrencia = OcorrenciaTransporte.objects.get(viagem=self.viagem, tipo=OcorrenciaTransporte.TIPO_ENCERRADA_FORA)
        self.assertIn('quebrou', ocorrencia.justificativa)
        self.assertTrue(ocorrencia.alerta_instituicao)

    def test_no_destino_encerra_sem_pedir_motivo(self):
        from monitoramento.models import OcorrenciaTransporte
        self.posicao(self.DESTINO, 0)
        self.assertNotContains(self.client.get(reverse('home')), 'name="motivo"')
        self.client.post(reverse('finalizar_rota'))
        self.assertFalse(Rota.objects.get(pk=self.rota.pk).ativa)
        self.assertFalse(OcorrenciaTransporte.objects.filter(viagem=self.viagem).exists())

    def test_tela_inicial_do_motorista_muda_de_versao_quando_a_instituicao_cancela(self):
        Rota.objects.filter(pk=self.rota.pk).update(ativa=False, fim=timezone.now())
        outra = TransporteFluxosTests.viagem_de_agora(self)
        antes = self.client.get(reverse('api_versao_inicio')).json()['versao']
        self.assertContains(self.client.get(reverse('home')), antes)
        Viagem.objects.filter(pk=outra.pk).update(status=Viagem.STATUS_CANCELADA, motivo_cancelamento='Chuva')
        self.assertNotEqual(self.client.get(reverse('api_versao_inicio')).json()['versao'], antes)
