import json
from datetime import time

from django.core.exceptions import ValidationError
from django.http import QueryDict
from django.test import TestCase
from django.urls import reverse

from alunos.models import Aluno
from alunos.testes_apoio import criar_termo
from transporte.models import ParadaRota, ProgramacaoTransporte, RotaPlanejada, Veiculo
from transporte.pedidos import ler_pedido, ler_vinculos, montar_opcoes
from usuarios.models import Instituicao, Motorista, Responsavel, Usuario


class PedidoDeTransporteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def usuario(nome):
            return Usuario.objects.create_user(
                username=f'{nome}@example.test', email=f'{nome}@example.test', password='SenhaForte123!',
                first_name=nome, last_name='Teste', is_aprovado=True,
            )

        cls.instituicao = usuario('escola')
        Instituicao.objects.create(usuario=cls.instituicao)
        responsavel = Responsavel.objects.create(usuario=usuario('pai'), cpf='11122233344')
        motorista = Motorista.objects.create(usuario=usuario('motorista'), cpf='55566677788')
        veiculo = Veiculo.objects.create(modelo='Ônibus', capacidade=10, placa='PED1234', cor='Azul')
        veiculo.motoristas_autorizados.add(motorista)
        rota = RotaPlanejada.objects.create(nome='Linha', sentido='ida')
        cls.casa = ParadaRota.objects.create(rota=rota, nome='Praça', ordem=1, latitude=-15.70, longitude=-47.80)
        cls.escola = ParadaRota.objects.create(rota=rota, nome='Escola', ordem=2, latitude=-15.80, longitude=-47.90)
        cls.programacao = ProgramacaoTransporte.objects.create(
            veiculo=veiculo, rota=rota, motorista=motorista, turno='manha',
            horario_saida=time(7, 0), duracao_minutos=40, dias_semana=[0],
        )
        cls.aluno = Aluno.objects.create(
            nome='Aluno', data_nascimento='2018-01-01', responsavel=responsavel, foto_perfil='fotos/a.png',
        )
        criar_termo(responsavel, aluno=cls.aluno)

    def pedido(self, **valores):
        dados = QueryDict(mutable=True)
        dados['turno_estudo'] = 'manha'
        dados.setlist('dias', ['0'])
        dados.update(valores)
        return ler_pedido(dados)

    def test_escola_nao_aparece_como_ponto_da_familia(self):
        self.assertEqual([p['nome'] for p in montar_opcoes()['pontos']], ['Praça'])

    def test_mapa_recebe_o_trajeto_de_cada_rota(self):
        opcoes = montar_opcoes(com_vagas=False)
        programacao = opcoes['programacoes'][0]
        trajeto = opcoes['trajetos'][programacao['trajeto']]
        self.assertEqual(len(trajeto['caminho']), len(programacao['paradas']))
        self.assertTrue(all('lat' in parada and 'lng' in parada for parada in programacao['paradas']))
        self.assertNotIn('veiculo', programacao)
        self.assertNotIn('ocupacao', programacao)

    def test_pedido_so_de_ida_guarda_o_local(self):
        turno, pedido = self.pedido(ponto_ida=str(self.casa.pk))

        self.assertEqual(turno, 'manha')
        self.assertEqual(pedido['ida']['nome'], 'Praça')
        self.assertIsNone(pedido['volta'])

    def test_pedido_recusa_ponto_de_outro_sentido_e_pedido_sem_ponto(self):
        for valores in ({'ponto_volta': str(self.casa.pk)}, {}):
            with self.assertRaises(ValidationError):
                self.pedido(**valores)

    def test_instituicao_analisa_e_aprova_somente_a_ida(self):
        self.client.force_login(self.instituicao)
        analise = self.client.get(reverse('analisar_aluno_pendente', args=(self.aluno.pk,)))

        resposta = self.client.post(reverse('aprovar_cadastro', args=('aluno', self.aluno.pk)), {
            'origem': 'analise', 'turno_estudo': 'manha',
            'vinculos_transporte': json.dumps([{
                'dia_semana': 0, 'programacao_id': self.programacao.pk,
                'ponto_embarque_id': self.casa.pk, 'ponto_desembarque_id': self.escola.pk,
            }]),
        })

        self.assertContains(analise, 'Aprovar aluno')
        self.assertRedirects(resposta, f"{reverse('painel_aprovacoes')}?categoria=aluno")
        self.aluno.refresh_from_db()
        self.assertTrue(self.aluno.is_aprovado)
        self.assertEqual(self.aluno.vinculos_transporte.count(), 1)

    def test_erro_na_aprovacao_volta_para_a_analise(self):
        self.client.force_login(self.instituicao)

        resposta = self.client.post(reverse('aprovar_cadastro', args=('aluno', self.aluno.pk)), {
            'origem': 'analise', 'turno_estudo': 'manha', 'vinculos_transporte': '[]',
        })

        self.assertRedirects(resposta, reverse('analisar_aluno_pendente', args=(self.aluno.pk,)))

    def test_pedido_recusa_a_escola_como_ponto(self):
        with self.assertRaises(ValidationError):
            self.pedido(ponto_ida=str(self.escola.pk))

    def viagem(self, programacao=None, embarque=None, desembarque=None, dia=0):
        return {
            'dia_semana': dia, 'programacao_id': (programacao or self.programacao).pk,
            'ponto_embarque_id': (embarque or self.casa).pk, 'ponto_desembarque_id': (desembarque or self.escola).pk,
        }

    def volta(self, saida):
        rota = RotaPlanejada.objects.create(nome='Linha volta', sentido='volta')
        escola = ParadaRota.objects.create(rota=rota, nome='Escola', ordem=1, latitude=-15.80, longitude=-47.90)
        casa = ParadaRota.objects.create(rota=rota, nome='Praça', ordem=2, latitude=-15.70, longitude=-47.80)
        programacao = ProgramacaoTransporte.objects.create(
            veiculo=self.programacao.veiculo, rota=rota, motorista=self.programacao.motorista, turno='manha',
            horario_saida=saida, duracao_minutos=40, dias_semana=[0],
        )
        return programacao, escola, casa

    def test_vinculos_validos_trazem_os_pontos(self):
        escolhas = ler_vinculos(json.dumps([self.viagem()]), 'manha')

        self.assertEqual(escolhas[0, 'ida'], (self.programacao, self.casa, self.escola))

    def test_vinculos_recusam_dados_incoerentes(self):
        volta, escola_volta, casa_volta = self.volta(time(12, 0))
        invalidos = {
            'texto quebrado': '{',
            'lista vazia': '[]',
            'item que não é objeto': json.dumps([1]),
            'campo booleano': json.dumps([{**self.viagem(), 'dia_semana': True}]),
            'dia em que a linha não roda': json.dumps([self.viagem(dia=1)]),
            'linha inexistente': json.dumps([{**self.viagem(), 'programacao_id': 999999}]),
            'escola como ponto da ida': json.dumps([self.viagem(embarque=self.escola)]),
            'desembarque antes do embarque': json.dumps([self.viagem(embarque=self.escola, desembarque=self.casa)]),
            'escola como ponto da volta': json.dumps([self.viagem(volta, escola_volta, escola_volta)]),
            'parada de outro trajeto': json.dumps([self.viagem(desembarque=casa_volta)]),
            'duas linhas no mesmo sentido e dia': json.dumps([self.viagem(), self.viagem()]),
        }
        for caso, texto in invalidos.items():
            with self.subTest(caso), self.assertRaises(ValidationError):
                ler_vinculos(texto, 'manha')
        with self.assertRaises(ValidationError):
            ler_vinculos(json.dumps([self.viagem()]), 'tarde')

    def test_volta_nao_pode_sair_antes_de_a_ida_chegar(self):
        cedo, escola, casa = self.volta(time(7, 20))
        with self.assertRaisesMessage(ValidationError, 'antes de a linha de ida chegar'):
            ler_vinculos(json.dumps([self.viagem(), self.viagem(cedo, escola, casa)]), 'manha')

        tarde, escola, casa = self.volta(time(12, 0))
        self.assertEqual(len(ler_vinculos(json.dumps([self.viagem(), self.viagem(tarde, escola, casa)]), 'manha')), 2)

    def test_linha_com_onibus_inativo_nao_pode_ser_reservada(self):
        Veiculo.objects.filter(pk=self.programacao.veiculo_id).update(ativo=False)

        with self.assertRaisesMessage(ValidationError, 'não está mais disponível'):
            ler_vinculos(json.dumps([self.viagem()]), 'manha')

    def test_pedido_recusa_dia_sem_linha_no_ponto(self):
        dados = QueryDict(mutable=True)
        dados.update({'turno_estudo': 'manha', 'ponto_ida': str(self.casa.pk)})
        dados.setlist('dias', ['0', '2'])

        with self.assertRaisesMessage(ValidationError, 'quarta'):
            ler_pedido(dados)

    def test_pedido_guarda_a_linha_e_as_mudancas_do_dia(self):
        _, pedido = self.pedido(
            ponto_ida=str(self.casa.pk), linha_ida=str(self.programacao.pk),
            excecoes=json.dumps({'0-ida': self.casa.pk}),
        )

        self.assertEqual(pedido['linhas'], {'ida': self.programacao.pk})
        self.assertEqual(pedido['excecoes']['0-ida']['nome'], 'Praça')

    def test_pedido_recusa_linha_ou_mudanca_incoerente(self):
        invalidos = {
            'linha que não existe': {'linha_ida': '999999'},
            'mudança em dia não marcado': {'excecoes': json.dumps({'3-ida': 'nao'})},
            'mudança em sentido não usado': {'excecoes': json.dumps({'0-volta': 'nao'})},
            'mudança para a escola': {'excecoes': json.dumps({'0-ida': self.escola.pk})},
            'mudanças que não são objeto': {'excecoes': '[1]'},
            'nenhum dia com transporte': {'excecoes': json.dumps({'0-ida': 'nao'})},
        }
        for caso, valores in invalidos.items():
            with self.subTest(caso), self.assertRaises(ValidationError):
                self.pedido(ponto_ida=str(self.casa.pk), **valores)

    def test_edicao_pela_analise_responde_sem_recarregar(self):
        self.client.force_login(self.instituicao)
        url = reverse('editar_aluno_pendente_instituicao', args=(self.aluno.pk,))

        resposta = self.client.post(url, {'nome': 'Aluno Corrigido', 'data_nascimento': '2017-05-04'}, HTTP_ACCEPT='application/json')
        invalida = self.client.post(url, {'nome': 'A', 'data_nascimento': '2017-05-04'}, HTTP_ACCEPT='application/json')

        self.assertEqual(resposta.json()['nome'], 'Aluno Corrigido')
        self.assertEqual(resposta.json()['data_nascimento'], '04/05/2017')
        self.assertEqual(invalida.status_code, 400)
        self.aluno.refresh_from_db()
        self.assertEqual(self.aluno.nome, 'Aluno Corrigido')

    def _volta(self, turno, saida):
        rota = RotaPlanejada.objects.create(nome=f'Volta {saida}', sentido='volta')
        escola = ParadaRota.objects.create(rota=rota, nome='Escola', ordem=1, latitude=-15.80, longitude=-47.90)
        casa = ParadaRota.objects.create(rota=rota, nome='Praça', ordem=2, latitude=-15.70, longitude=-47.80)
        linha = ProgramacaoTransporte.objects.create(
            veiculo=self.programacao.veiculo, rota=rota, motorista=self.programacao.motorista, turno=turno,
            horario_saida=saida, duracao_minutos=40, dias_semana=[0],
        )
        return linha, escola, casa

    def test_quem_estuda_de_manha_volta_nas_linhas_do_comeco_da_tarde(self):
        cedo, escola, casa = self._volta('tarde', time(12, 15))
        tarde, _, casa_tarde = self._volta('tarde', time(17, 30))
        estudos = {p['id']: p['estudos'] for p in montar_opcoes()['programacoes']}
        self.assertIn('manha', estudos[cedo.pk])
        self.assertNotIn('manha', estudos[tarde.pk])
        self.assertNotIn('tarde', estudos[cedo.pk])
        self.assertIn('tarde', estudos[tarde.pk])
        self.assertEqual(estudos[self.programacao.pk], ['manha', 'integral_manha_tarde'])

        _, pedido = self.pedido(ponto_volta=str(casa.pk), linha_volta=str(cedo.pk))
        self.assertEqual(pedido['linhas']['volta'], cedo.pk)
        with self.assertRaises(ValidationError):
            self.pedido(ponto_volta=str(casa_tarde.pk))

        def item(linha, sobe, desce):
            return json.dumps([{'dia_semana': 0, 'programacao_id': linha.pk,
                                'ponto_embarque_id': sobe.pk, 'ponto_desembarque_id': desce.pk}])
        self.assertIn((0, 'volta'), ler_vinculos(item(cedo, escola, casa), 'manha'))
        with self.assertRaises(ValidationError):
            ler_vinculos(item(tarde, tarde.rota.paradas.get(ordem=1), casa_tarde), 'manha')
        with self.assertRaises(ValidationError):
            ler_vinculos(item(cedo, escola, casa), 'noite')
