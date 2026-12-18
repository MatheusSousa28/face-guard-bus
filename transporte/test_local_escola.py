import json

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from transporte.local_escola import mover_escola
from transporte.models import LocalEscola, ParadaRota, RotaPlanejada
from transporte.pedidos import local_da_escola
from usuarios.models import Instituicao, Usuario

ESCOLA = (-15.800000, -47.900000)
NOVA = (-15.801000, -47.902000)


class LocalEscolaTests(TestCase):
    def setUp(self):
        def trajeto(nome, sentido, pontos, percurso):
            rota = RotaPlanejada.objects.create(nome=nome, sentido=sentido, trajeto=percurso)
            for ordem, (nome_parada, lat, lng) in enumerate(pontos, start=1):
                ParadaRota.objects.create(rota=rota, nome=nome_parada, ordem=ordem, latitude=lat, longitude=lng)
            return rota

        # Ida: A, B e a escola; o percurso tem pontos entre as paradas.
        self.ida = trajeto('Ida', 'ida', [('A', -15.79, -47.92), ('B', -15.795, -47.91), ('Escola', *ESCOLA)], [
            [-15.79, -47.92], [-15.792, -47.915], [-15.795, -47.91], [-15.797, -47.905], list(ESCOLA),
        ])
        self.volta = trajeto('Volta', 'volta', [('Escola', *ESCOLA), ('C', -15.81, -47.89), ('D', -15.82, -47.88)], [
            list(ESCOLA), [-15.805, -47.895], [-15.81, -47.89], [-15.815, -47.885], [-15.82, -47.88],
        ])
        self.longe = trajeto('Outra', 'ida', [('X', -15.70, -47.80), ('Y', -15.71, -47.81)], [])

    def test_primeiro_uso_grava_o_local_deduzido(self):
        self.assertIsNone(LocalEscola.atual())
        local = local_da_escola()
        self.assertEqual((local['nome'], local['lat'], local['lng']), ('Escola', *ESCOLA))
        self.assertIsNotNone(LocalEscola.atual())

    def test_mover_refaz_so_o_trecho_da_escola(self):
        local_da_escola()
        caminho_ida = [[-15.795, -47.91], [-15.7985, -47.9055], list(NOVA)]
        resultado = mover_escola('Escola Nova', *NOVA, {str(self.ida.pk): caminho_ida})

        self.assertEqual((resultado['trajetos'], resultado['pelas_ruas']), (2, 1))
        self.ida.refresh_from_db()
        self.volta.refresh_from_db()
        self.longe.refresh_from_db()
        # Ida: o começo fica, o fim vem do caminho novo.
        self.assertEqual(self.ida.trajeto, [[-15.79, -47.92], [-15.792, -47.915], *caminho_ida])
        # Volta sem caminho: o primeiro trecho vira linha reta e o resto fica.
        self.assertEqual(self.volta.trajeto, [list(NOVA), [-15.81, -47.89], [-15.815, -47.885], [-15.82, -47.88]])
        escola_ida = self.ida.paradas.order_by('ordem').last()
        self.assertEqual((escola_ida.nome, float(escola_ida.latitude), float(escola_ida.longitude)), ('Escola Nova', *NOVA))
        self.assertEqual(self.volta.paradas.order_by('ordem').first().nome, 'Escola Nova')
        self.assertEqual(self.longe.paradas.order_by('ordem').last().nome, 'Y')
        self.assertEqual(local_da_escola()['nome'], 'Escola Nova')

    def test_caminho_que_nao_chega_na_escola_vira_linha_reta(self):
        local_da_escola()
        torto = [[-15.795, -47.91], [-15.70, -47.70]]
        resultado = mover_escola('Escola', *NOVA, {str(self.ida.pk): torto})
        self.assertEqual(resultado['pelas_ruas'], 0)
        self.ida.refresh_from_db()
        self.assertEqual(self.ida.trajeto[-2:], [[-15.795, -47.91], list(NOVA)])

    def test_so_o_nome_nao_mexe_nos_percursos(self):
        local_da_escola()
        antes = self.ida.trajeto
        mover_escola('Colégio', *ESCOLA, {})
        self.ida.refresh_from_db()
        self.assertEqual(self.ida.trajeto, antes)
        self.assertEqual(self.ida.paradas.order_by('ordem').last().nome, 'Colégio')

    def test_bloqueia_com_viagem_em_andamento(self):
        from transporte.models import Rota, Veiculo
        from usuarios.models import Motorista

        local_da_escola()
        usuario = Usuario.objects.create_user(username='m@example.test', email='m@example.test', password='x', is_aprovado=True)
        motorista = Motorista.objects.create(usuario=usuario, cpf='10000000009')
        veiculo = Veiculo.objects.create(modelo='Bus', capacidade=10, placa='ZZZ9999', cor='Azul')
        Rota.objects.create(veiculo=veiculo, motorista=motorista, ativa=True)
        with self.assertRaises(ValidationError):
            mover_escola('Escola', *NOVA, {})

    def test_tela_lista_os_trechos_e_salva(self):
        usuario = Usuario.objects.create_user(username='e@example.test', email='e@example.test', password='x', is_aprovado=True)
        Instituicao.objects.create(usuario=usuario)
        self.client.force_login(usuario)
        url = reverse('local_escola')

        tela = self.client.get(url)
        self.assertEqual([item['rota'] for item in tela.context['mudam']], [self.ida, self.volta])
        self.assertEqual([item['rota'] for item in tela.context['fora']], [self.longe])
        resposta = self.client.post(url, {
            'nome': 'Escola', 'latitude': NOVA[0], 'longitude': NOVA[1], 'caminhos': json.dumps({}),
        })
        self.assertEqual(resposta.status_code, 302)
        self.assertEqual((local_da_escola()['lat'], local_da_escola()['lng']), NOVA)
