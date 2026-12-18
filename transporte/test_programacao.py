from datetime import time

from django.test import TestCase
from django.urls import reverse

from alunos.models import Aluno
from transporte.migracao import planejar_migracao
from transporte.models import ParadaRota, ProgramacaoTransporte, RotaPlanejada, Veiculo, VinculoTransporte
from transporte.services import criar_vinculo_transporte
from usuarios.models import Instituicao, Motorista, Notificacao, Responsavel, Usuario


def usuario(email, **extra):
    return Usuario.objects.create_user(
        username=email, email=email, password='SenhaForte123!', first_name=email.split('@')[0],
        last_name='Teste', is_aprovado=True, **extra,
    )


class Cenario(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.instituicao = usuario('escola@example.test')
        Instituicao.objects.create(usuario=cls.instituicao)
        cls.motorista = Motorista.objects.create(usuario=usuario('mot1@example.test'), cpf='10000000001')
        cls.outro_motorista = Motorista.objects.create(usuario=usuario('mot2@example.test'), cpf='10000000002')
        cls.ocupado = Motorista.objects.create(usuario=usuario('mot3@example.test'), cpf='10000000003')
        cls.livre = Motorista.objects.create(usuario=usuario('mot4@example.test'), cpf='10000000004')
        cls.onibus = Veiculo.objects.create(modelo='Grande', capacidade=3, placa='AAA1111', cor='Azul')
        cls.reserva = Veiculo.objects.create(modelo='Pequeno', capacidade=1, placa='BBB2222', cor='Azul')
        cls.outro = Veiculo.objects.create(modelo='Outro', capacidade=10, placa='CCC3333', cor='Azul')
        cls.onibus.motoristas_autorizados.add(cls.motorista)
        cls.reserva.motoristas_autorizados.add(cls.outro_motorista)
        cls.outro.motoristas_autorizados.add(cls.ocupado)
        responsavel = Responsavel.objects.create(usuario=usuario('resp@example.test'), cpf='20000000001')
        cls.alunos = [
            Aluno.objects.create(nome=f'Aluno {letra}', data_nascimento='2016-01-01', responsavel=responsavel,
                                 foto_perfil='a.jpg', is_aprovado=True)
            for letra in 'AB'
        ]

        def trajeto(nome, deslocamento):
            rota = RotaPlanejada.objects.create(nome=nome, sentido='ida')
            paradas = [
                ParadaRota.objects.create(rota=rota, nome=f'{nome} {i}', ordem=i,
                                          latitude=-15.80 + i * 0.01 + deslocamento, longitude=-47.90)
                for i in range(1, 4)
            ]
            return rota, paradas

        # O segundo trajeto passa a uns 30 m dos mesmos pontos.
        cls.rota, cls.paradas = trajeto('Linha Norte', 0)
        cls.rota_b, cls.paradas_b = trajeto('Linha Sul', 0.0003)
        cls.origem = ProgramacaoTransporte.objects.create(
            veiculo=cls.onibus, rota=cls.rota, motorista=cls.motorista, turno='manha',
            horario_saida=time(7), duracao_minutos=40, dias_semana=[0, 1, 2],
        )
        cls.destino = ProgramacaoTransporte.objects.create(
            veiculo=cls.reserva, rota=cls.rota_b, motorista=cls.outro_motorista, turno='manha',
            horario_saida=time(7, 10), duracao_minutos=40, dias_semana=[0, 1],
        )
        # Ocupa o motorista 3 no mesmo horário, em outro ônibus.
        ProgramacaoTransporte.objects.create(
            veiculo=cls.outro, rota=cls.rota_b, motorista=cls.ocupado, turno='tarde',
            horario_saida=time(7, 20), duracao_minutos=30, dias_semana=[0],
        )

    def reservar(self, aluno, dias):
        for dia in dias:
            criar_vinculo_transporte(aluno=aluno, programacao=self.origem, dia_semana=dia,
                                     ponto_embarque=self.paradas[0], ponto_desembarque=self.paradas[2])


class ProgramacaoTelaTests(Cenario):

    def test_tela_so_exibe_e_leva_para_a_edicao(self):
        self.reservar(self.alunos[0], [0, 1])
        self.client.force_login(self.instituicao)
        voltar = reverse('painel_gestao_transporte') + '?aba=programacoes&q=Norte'

        resposta = self.client.get(reverse('programacao_detalhe', args=[self.origem.pk]), {'voltar': voltar})

        self.assertContains(resposta, 'Linha Norte')
        self.assertContains(resposta, 'Sobe em Linha Norte 1 · desce em Linha Norte 3')
        self.assertContains(resposta, reverse('editar_programacao', args=[self.origem.pk]))
        self.assertNotContains(resposta, 'name="motorista"')
        # Veio da lista, que está na trilha: o item leva de volta com a busca e não há botão Voltar.
        trilha = [m['rotulo'] for m in resposta.context['migalhas']]
        self.assertEqual(trilha, ['Início', 'Transporte', 'Programações', '07:00 · Linha Norte'])
        self.assertEqual(resposta.context['migalhas'][2]['url'], voltar)
        self.assertFalse(resposta.context['mostrar_voltar'])

    def test_edicao_mostra_atuais_e_opcoes_com_motivo(self):
        self.reservar(self.alunos[0], [0, 1])
        self.client.force_login(self.instituicao)
        # Vindo de outro caminho (a aba Viagens), a tela mostra o botão Voltar.
        resposta = self.client.get(reverse('editar_programacao', args=[self.origem.pk]), {
            'voltar': reverse('painel_gestao_transporte') + '?aba=viagens',
        })

        self.assertTrue(resposta.context['mostrar_voltar'])
        motivos = {item['motorista'].pk: item['motivo'] for item in resposta.context['motoristas']}
        self.assertEqual(motivos[self.motorista.pk], '')  # o atual
        self.assertEqual(motivos[self.livre.pk], '')
        self.assertEqual(motivos[self.ocupado.pk], 'Ocupado em Linha Sul às 07:20')
        self.assertEqual(motivos[self.outro_motorista.pk], 'Ocupado em Linha Sul às 07:10')
        self.assertContains(resposta, f'name="motorista" value="{self.motorista.pk}" checked')
        self.assertContains(resposta, f'name="veiculo" value="{self.onibus.pk}" checked')
        self.assertContains(resposta, 'Migrar reservas')

    def test_edicao_troca_onibus_e_motorista_juntos(self):
        self.client.force_login(self.instituicao)
        livre = Veiculo.objects.create(modelo='Livre', capacidade=30, placa='DDD4444', cor='Azul')

        self.client.post(reverse('editar_programacao', args=[self.origem.pk]), {
            'veiculo': livre.pk, 'motorista': self.livre.pk,
        })

        self.origem.refresh_from_db()
        self.assertEqual((self.origem.veiculo, self.origem.motorista), (livre, self.livre))
        self.assertTrue(livre.motoristas_autorizados.filter(pk=self.livre.pk).exists())

    def test_troca_de_motorista_autoriza_no_onibus_e_recusa_conflito(self):
        self.client.force_login(self.instituicao)
        url = reverse('trocar_motorista_programacao', args=[self.origem.pk])

        self.client.post(url, {'motorista': self.ocupado.pk})
        self.origem.refresh_from_db()
        self.assertEqual(self.origem.motorista, self.motorista)

        self.client.post(url, {'motorista': self.livre.pk})
        self.origem.refresh_from_db()
        self.assertEqual(self.origem.motorista, self.livre)
        self.assertTrue(self.onibus.motoristas_autorizados.filter(pk=self.livre.pk).exists())

    def test_plano_leva_ao_ponto_equivalente_e_explica_quem_fica(self):
        self.reservar(self.alunos[0], [0, 1, 2])
        self.reservar(self.alunos[1], [0])

        plano = planejar_migracao(self.origem, self.destino)

        migram = {(i['vinculo'].aluno.nome, i['vinculo'].dia_semana): i for i in plano['migram']}
        ficam = {(i['vinculo'].aluno.nome, i['vinculo'].dia_semana): i['motivo'] for i in plano['ficam']}
        self.assertEqual(set(migram), {('Aluno A', 0), ('Aluno A', 1)})
        self.assertEqual(migram['Aluno A', 0]['embarque'], self.paradas_b[0])
        self.assertEqual(migram['Aluno A', 0]['desembarque'], self.paradas_b[2])
        self.assertEqual(ficam['Aluno A', 2], 'a linha não roda neste dia')
        self.assertIn('sem lugar', ficam['Aluno B', 0])  # o ônibus de destino tem 1 lugar

    def test_migracao_move_reservas_avisa_familia_e_libera_desativar(self):
        self.reservar(self.alunos[0], [0, 1])
        self.client.force_login(self.instituicao)
        url = reverse('migrar_reservas_programacao', args=[self.origem.pk])

        previa = self.client.get(url)
        self.assertEqual(previa.context['escolhido'], self.destino)
        self.assertContains(previa, 'Migrar 1 aluno')
        self.client.post(url, {'destino': self.destino.pk})

        self.assertFalse(self.origem.vinculos_alunos.filter(ativo=True).exists())
        novas = VinculoTransporte.objects.filter(programacao=self.destino, ativo=True, aluno=self.alunos[0])
        self.assertEqual(sorted(novas.values_list('dia_semana', flat=True)), [0, 1])
        self.assertEqual(list(self.alunos[0].veiculos.all()), [self.reserva])
        aviso = Notificacao.objects.get(destinatario__email='resp@example.test')
        self.assertIn('Linha Sul', aviso.mensagem)

        self.client.post(reverse('alterar_status_programacao', args=[self.origem.pk]))
        self.origem.refresh_from_db()
        self.assertFalse(self.origem.ativa)

    def test_migracao_vinda_do_trajeto_nao_oferece_o_mesmo_trajeto(self):
        mesma_rota = ProgramacaoTransporte.objects.create(
            veiculo=self.outro, rota=self.rota, motorista=self.ocupado, turno='manha',
            horario_saida=time(9), duracao_minutos=30, dias_semana=[0, 1, 2],
        )
        self.reservar(self.alunos[0], [0])
        self.client.force_login(self.instituicao)
        url = reverse('migrar_reservas_programacao', args=[self.origem.pk])

        self.assertIn(mesma_rota, self.client.get(url).context['destinos'])
        self.assertNotIn(mesma_rota, self.client.get(url, {'de_trajeto': '1'}).context['destinos'])


class AlterarViagemTests(Cenario):

    def setUp(self):
        from datetime import timedelta

        from django.utils import timezone

        from transporte.models import Viagem

        # Próxima segunda, sem viagens desse dia geradas para as outras programações.
        hoje = timezone.localdate()
        self.data = hoje + timedelta(days=(7 - hoje.weekday()) % 7 or 7)
        self.viagem = Viagem.objects.create(programacao=self.origem, data=self.data, horario_saida=time(7))
        self.reservar(self.alunos[0], [0])
        self.url = reverse('editar_viagem', args=[self.viagem.pk])
        self.client.force_login(self.instituicao)

    def test_troca_so_esta_viagem_autoriza_motorista_e_avisa_familia(self):
        ProgramacaoTransporte.objects.filter(veiculo=self.outro).update(horario_saida=time(12))
        resposta = self.client.post(self.url, {
            'veiculo': self.outro.pk, 'motorista': self.livre.pk, 'horario': '07:30', 'motivo': 'Ônibus na oficina',
        })

        self.assertEqual(resposta.status_code, 302)
        self.viagem.refresh_from_db()
        self.assertEqual((self.viagem.veiculo, self.viagem.motorista), (self.outro, self.livre))
        self.assertEqual(self.viagem.horario_saida, time(7, 30))
        self.origem.refresh_from_db()
        self.assertEqual((self.origem.veiculo, self.origem.motorista), (self.onibus, self.motorista))
        self.assertTrue(self.outro.motoristas_autorizados.filter(pk=self.livre.pk).exists())
        aviso = Notificacao.objects.get(destinatario__email='resp@example.test')
        self.assertIn('Ônibus na oficina', aviso.mensagem)
        self.assertIn('placa CCC3333', aviso.mensagem)

    def test_motorista_do_dia_ve_e_inicia_a_viagem(self):
        from django.utils import timezone

        from transporte.models import Rota, Viagem

        hoje = timezone.localdate()
        Viagem.objects.filter(pk=self.viagem.pk).update(data=hoje)
        self.viagem.refresh_from_db()
        self.viagem.motorista = self.livre
        self.viagem.veiculo = self.outro
        self.viagem.save()
        self.outro.motoristas_autorizados.add(self.livre)

        self.client.force_login(self.motorista.usuario)
        self.client.post(reverse('iniciar_rota'), {'viagem_id': self.viagem.pk})
        self.assertFalse(Rota.objects.filter(viagem=self.viagem).exists())

        self.client.force_login(self.livre.usuario)
        self.client.post(reverse('iniciar_rota'), {'viagem_id': self.viagem.pk})
        execucao = Rota.objects.get(viagem=self.viagem)
        self.assertEqual((execucao.veiculo, execucao.motorista), (self.outro, self.livre))

    def test_recusa_onibus_pequeno_e_conflito_no_dia(self):
        from transporte.models import Viagem

        self.reservar(self.alunos[1], [0])  # dois alunos; o ônibus reserva tem 1 lugar
        self.client.post(self.url, {
            'veiculo': self.reserva.pk, 'motorista': self.motorista.pk, 'horario': '07:00', 'motivo': 'Teste',
        })
        self.viagem.refresh_from_db()
        self.assertIsNone(self.viagem.veiculo)

        # Sem viagem gerada, vale a programação do ônibus "outro" (07:20 às segundas).
        outra = ProgramacaoTransporte.objects.get(veiculo=self.outro)
        tela = self.client.get(self.url)
        motivo = next(item['motivo'] for item in tela.context['opcoes']['onibus'] if item['veiculo'] == self.outro)
        self.assertEqual(motivo, 'Em Linha Sul às 07:20')
        # Gerada e adiantada para 07:10, vale a viagem.
        Viagem.objects.create(programacao=outra, data=self.data, horario_saida=time(7, 10))
        tela = self.client.get(self.url)
        motivo = next(item['motivo'] for item in tela.context['opcoes']['onibus'] if item['veiculo'] == self.outro)
        self.assertEqual(motivo, 'Em Linha Sul às 07:10')
        self.client.post(self.url, {
            'veiculo': self.outro.pk, 'motorista': self.motorista.pk, 'horario': '07:00', 'motivo': 'Teste',
        })
        self.viagem.refresh_from_db()
        self.assertIsNone(self.viagem.veiculo)

    def test_voltar_ao_padrao_tira_a_marca_de_alterada(self):
        ProgramacaoTransporte.objects.filter(veiculo=self.outro).update(horario_saida=time(12))
        self.client.post(self.url, {
            'veiculo': self.outro.pk, 'motorista': self.motorista.pk, 'horario': '07:00', 'motivo': 'Oficina',
        })
        self.viagem.refresh_from_db()
        self.assertTrue(self.viagem.alterada)
        self.client.post(self.url, {
            'veiculo': self.onibus.pk, 'motorista': self.motorista.pk, 'horario': '07:00', 'motivo': 'Voltou da oficina',
        })
        self.viagem.refresh_from_db()
        self.assertFalse(self.viagem.alterada)


class BotoesDasListasTests(Cenario):
    def test_trajeto_em_uso_so_tem_o_olho_e_explica_por_que_nao_edita(self):
        livre = RotaPlanejada.objects.create(nome='Linha Livre', sentido='ida')
        self.client.force_login(self.instituicao)

        resposta = self.client.get(reverse('painel_gestao_transporte'), {'aba': 'trajetos'})

        html = resposta.content.decode()
        self.assertIn(f'href="{reverse("editar_rota_planejada", args=[livre.pk])}"', html)
        self.assertNotIn(f'href="{reverse("editar_rota_planejada", args=[self.rota.pk])}"', html)
        self.assertIn('Edição bloqueada: 1 programação usa este trajeto', html)

    def test_viagem_programada_tem_lapis_na_lista(self):
        from datetime import timedelta

        from django.utils import timezone

        from transporte.models import Viagem

        viagem = Viagem.objects.create(programacao=self.origem, data=timezone.localdate() + timedelta(days=1), horario_saida=time(7))
        passada = Viagem.objects.create(programacao=self.origem, data=timezone.localdate() - timedelta(days=1), horario_saida=time(7))
        self.client.force_login(self.instituicao)

        proximas = self.client.get(reverse('painel_gestao_transporte'), {'aba': 'viagens', 'filtro': 'proximas'})
        anteriores = self.client.get(reverse('painel_gestao_transporte'), {'aba': 'viagens', 'filtro': 'anteriores'})

        self.assertContains(proximas, reverse('editar_viagem', args=[viagem.pk]))
        self.assertNotContains(anteriores, reverse('editar_viagem', args=[passada.pk]))
