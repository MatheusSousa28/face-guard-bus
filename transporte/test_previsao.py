import json
from datetime import time, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from alunos.models import Aluno
from usuarios.models import Instituicao, Motorista, RegistroAuditoria, Responsavel, Usuario
from .models import (
    Localizacao, ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada, Veiculo, Viagem, VinculoTransporte,
)
from .previsao import Trajeto, calcular_previsao, calcular_progresso, prever_pontos


class PrevisaoRotaTests(TestCase):
    """Trajeto reto de oeste para leste, com cerca de 4,4 km e 20 minutos."""

    PONTOS = [[-16.0, -48.00], [-16.0, -47.98], [-16.0, -47.96]]

    @classmethod
    def setUpTestData(cls):
        def usuario(nome):
            return Usuario.objects.create_user(
                username=nome, email=f'{nome}@teste.local', password='senha-teste-123',
                first_name=nome, last_name='Teste', is_aprovado=True,
            )

        cls.motorista = Motorista.objects.create(usuario=usuario('motorista'), cpf='11111111111')
        cls.responsavel = Responsavel.objects.create(usuario=usuario('responsavel'), cpf='22222222222')
        cls.alheio = Responsavel.objects.create(usuario=usuario('alheio'), cpf='33333333333')
        aluno = Aluno.objects.create(
            nome='Aluno', data_nascimento='2015-01-01', responsavel=cls.responsavel,
            is_aprovado=True, foto_perfil='perfil_alunos/x.png',
        )
        veiculo = Veiculo.objects.create(modelo='Ônibus', capacidade=20, placa='AAA1A11', cor='Azul')
        veiculo.alunos_autorizados.add(aluno)
        veiculo.motoristas_autorizados.add(cls.motorista)
        planejada = RotaPlanejada.objects.create(nome='Reta', sentido='ida', trajeto=cls.PONTOS)
        for ordem, (nome, longitude) in enumerate(
            [('Garagem', -48.00), ('Praça', -47.98), ('Escola', -47.96)], start=1,
        ):
            ParadaRota.objects.create(
                rota=planejada, nome=nome, ordem=ordem, latitude=-16, longitude=longitude,
            )
        programacao = ProgramacaoTransporte.objects.create(
            veiculo=veiculo, rota=planejada, motorista=cls.motorista, turno='manha',
            horario_saida=time(7), duracao_minutos=20, dias_semana=[0, 1, 2, 3, 4, 5, 6],
        )
        # O responsável acompanha a viagem pela reserva do filho nesta programação.
        paradas = list(planejada.paradas.order_by('ordem'))
        VinculoTransporte.objects.create(
            aluno=aluno, programacao=programacao, dia_semana=timezone.localdate().weekday(),
            ponto_embarque=paradas[1], ponto_desembarque=paradas[-1],
        )
        viagem = Viagem.objects.create(
            programacao=programacao, data=timezone.localdate(), horario_saida=time(7),
        )
        cls.rota = Rota.objects.create(
            veiculo=veiculo, motorista=cls.motorista, viagem=viagem,
            inicio=timezone.now(), ativa=True,
        )

    def posicionar_onibus(self, longitude, latitude=-16):
        return Localizacao.objects.create(rota=self.rota, latitude=latitude, longitude=longitude)

    def test_fim_da_rota_usa_o_ritmo_programado(self):
        self.posicionar_onibus(-47.98)
        previsao = calcular_previsao(self.rota)
        self.assertTrue(previsao['disponivel'])
        self.assertEqual(previsao['fim']['minutos'], 10)
        self.assertIsNone(previsao['espera'])

    def test_usuario_no_trajeto_recebe_espera_no_ponto_de_parada_mais_proximo(self):
        self.posicionar_onibus(-48.00)
        espera = calcular_previsao(self.rota, (-16.0002, -47.984))['espera']
        self.assertEqual(espera['situacao'], 'no_trajeto')
        self.assertEqual(espera['destino']['nome'], 'Praça')
        self.assertEqual(espera['destino']['minutos'], 10)
        self.assertGreater(espera['destino']['distancia_metros'], 400)

    def test_usuario_fora_do_trajeto_e_orientado_a_uma_parada(self):
        self.posicionar_onibus(-48.00)
        espera = calcular_previsao(self.rota, (-16.01, -47.98))['espera']
        self.assertEqual(espera['situacao'], 'fora_do_trajeto')
        self.assertEqual(espera['destino']['nome'], 'Praça')
        self.assertEqual(espera['destino']['minutos'], 10)

    def test_onibus_que_ja_passou_indica_parada_adiante(self):
        self.posicionar_onibus(-47.985)
        self.posicionar_onibus(-47.97)
        espera = calcular_previsao(self.rota, (-16.0, -47.99))['espera']
        self.assertEqual(espera['situacao'], 'ja_passou')
        self.assertEqual(espera['destino']['nome'], 'Escola')

    def test_gps_antigo_ou_ausente_deixa_previsao_indisponivel(self):
        self.assertFalse(calcular_previsao(self.rota)['disponivel'])
        self.posicionar_onibus(-47.99)
        depois = timezone.now() + timedelta(minutes=3)
        self.assertFalse(calcular_previsao(self.rota, agora=depois)['disponivel'])

    def test_pontos_ainda_nao_alcancados_recebem_estimativa(self):
        self.posicionar_onibus(-47.98)
        *_, escola = self.rota.viagem.programacao.rota.paradas.all()
        pontos = prever_pontos(self.rota)['pontos']
        self.assertEqual(set(pontos), {str(escola.pk), 'fim'})
        self.assertEqual(pontos[str(escola.pk)]['minutos'], 10)

    def test_pontos_pendentes_sem_sinal_informam_o_motivo(self):
        self.posicionar_onibus(-47.98)
        previsao = prever_pontos(self.rota, agora=timezone.now() + timedelta(minutes=3))
        self.assertIn('Sem sinal', previsao['motivo'])
        self.assertEqual(set(previsao['pontos'].values()), {None})

    def test_api_de_posicao_envia_a_previsao_dos_pontos(self):
        self.posicionar_onibus(-47.98)
        self.client.force_login(self.responsavel.usuario)
        dados = self.client.get(reverse('api_posicao_rota', args=(self.rota.pk,))).json()
        self.assertIn('fim', dados['previsao_pontos']['pontos'])

    def test_progresso_nao_salta_para_a_volta_na_mesma_rua(self):
        ida_e_volta = Trajeto([[-16, -48.00], [-16, -47.96], [-16.0001, -48.00]])
        progresso = calcular_progresso(ida_e_volta, [(-16.0001, -47.99)])
        self.assertLess(progresso, 1200)

    def consultar(self, usuario, corpo):
        self.client.force_login(usuario)
        return self.client.post(
            reverse('api_previsao_rota', args=(self.rota.pk,)),
            json.dumps(corpo), content_type='application/json',
        )

    def test_api_responde_ao_responsavel_sem_auditar_a_consulta(self):
        self.posicionar_onibus(-48.00)
        antes = RegistroAuditoria.objects.filter(metodo='POST').count()
        resposta = self.consultar(self.responsavel.usuario, {'latitude': -16, 'longitude': -47.99})
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.json()['espera']['situacao'], 'no_trajeto')
        self.assertEqual(RegistroAuditoria.objects.filter(metodo='POST').count(), antes)

    def test_mapa_envia_o_trajeto_predefinido(self):
        self.client.force_login(self.responsavel.usuario)
        dados = self.client.get(reverse('api_mapa_unificado'), {'rota': self.rota.pk}).json()
        self.assertEqual(dados['trajeto_previsto'], self.PONTOS)
        self.assertEqual(dados['tolerancia_trajeto_metros'], 100)

    def test_api_exige_localizacao(self):
        self.posicionar_onibus(-48.00)
        for corpo in ({}, {'latitude': -16}, {'latitude': None, 'longitude': None}, []):
            self.assertEqual(self.consultar(self.responsavel.usuario, corpo).status_code, 400, corpo)

    def test_estimativa_e_so_dos_responsaveis(self):
        self.posicionar_onibus(-48.00)
        usuario = Usuario.objects.create_user(
            username='escola', email='escola@teste.local', password='senha-teste-123',
            first_name='Escola', last_name='Teste', is_aprovado=True,
        )
        Instituicao.objects.create(usuario=usuario)
        resposta = self.consultar(usuario, {'latitude': -16, 'longitude': -47.99})
        self.assertEqual(resposta.status_code, 403)
        self.client.force_login(usuario)
        self.assertEqual(self.client.get(reverse('api_posicao_rota', args=(self.rota.pk,))).json()['previsao_pontos'], [])
        self.assertContains(self.client.get(reverse('mapa_unificado')), 'data-permitida="0"')
        self.client.force_login(self.responsavel.usuario)
        self.assertContains(self.client.get(reverse('mapa_unificado')), 'data-permitida="1"')

    def test_api_restringe_acesso_e_valida_coordenadas(self):
        self.assertEqual(self.consultar(self.alheio.usuario, {}).status_code, 404)
        self.assertEqual(self.consultar(self.motorista.usuario, {}).status_code, 403)
        resposta = self.consultar(self.responsavel.usuario, {'latitude': 200, 'longitude': 0})
        self.assertEqual(resposta.status_code, 400)
