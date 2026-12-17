import json
from datetime import time

from django.core.exceptions import ValidationError
from django.http import QueryDict
from django.test import TestCase
from django.urls import reverse

from alunos.models import Aluno
from transporte.models import ParadaRota, ProgramacaoTransporte, RotaPlanejada, Veiculo
from transporte.pedidos import ler_pedido, montar_opcoes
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
        self.assertNotIn('saida', programacao)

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
