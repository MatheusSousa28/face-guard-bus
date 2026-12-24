from datetime import date, datetime, timedelta
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from transporte import simulacao
from transporte.escala import montar_escala, rotulo_da_semana, semana_pedida
from alunos.models import Aluno
from transporte.models import ProgramacaoTransporte, Viagem
from transporte import test_simulacao
from usuarios.models import Instituicao, Motorista, Responsavel, Usuario


class EscalaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        test_simulacao.SimulacaoTests.setUpTestData.__func__(cls)
        escola = Usuario.objects.create_user(
            username='escola@example.test', email='escola@example.test', password='SenhaForte123!',
            first_name='Escola', is_aprovado=True,
        )
        Instituicao.objects.create(usuario=escola)
        cls.escola = escola

    def setUp(self):
        self.agora = timezone.make_aware(datetime(2026, 12, 9, 10, 0))  # quarta-feira
        simulacao.preparar_cenario(lambda *_: ('Rua das Acácias', 'Centro'), dias=5, agora=self.agora)
        self.motorista = Motorista.objects.get(usuario__email='mot0@example.test')
        relogio = mock.patch('django.utils.timezone.now', return_value=self.agora)
        relogio.start()
        self.addCleanup(relogio.stop)

    def test_semana_vai_de_segunda_a_domingo_e_tem_limite(self):
        hoje = date(2026, 12, 9)
        self.assertEqual(semana_pedida('', hoje), date(2026, 12, 7))
        self.assertEqual(semana_pedida('2026-12-12', hoje), date(2026, 12, 7))
        self.assertEqual(semana_pedida('2030-01-01', hoje), date(2026, 12, 7) + timedelta(weeks=4))
        self.assertEqual(semana_pedida('2020-01-01', hoje), date(2026, 12, 7) - timedelta(weeks=4))
        self.assertEqual(rotulo_da_semana(date(2026, 12, 28)), '28 de dezembro de 2026 a 3 de janeiro de 2027')

    def test_instituicao_ve_todos_os_motoristas_com_dias_horarios_e_linhas(self):
        escala = montar_escala(date(2026, 12, 7), agora=self.agora)
        self.assertEqual(len(escala['linhas']), Motorista.objects.count())
        linha = next(item for item in escala['linhas'] if item['id'] == self.motorista.pk)
        programacoes = ProgramacaoTransporte.objects.filter(motorista=self.motorista, ativa=True)
        esperadas = Viagem.objects.filter(
            Viagem.do_motorista(self.motorista), data__range=(date(2026, 12, 7), date(2026, 12, 13)),
        ).exclude(status=Viagem.STATUS_CANCELADA).count()
        self.assertEqual(linha['viagens'], esperadas)
        self.assertGreater(esperadas, 0)
        segunda = linha['celulas'][0]['viagens']
        self.assertEqual([v['saida'] for v in segunda], sorted(p.horario_saida for p in programacoes))
        self.assertTrue(all(v['linha'] and v['placa'] for v in segunda))
        # Sábado e domingo de folga; a quarta é hoje.
        self.assertEqual(linha['celulas'][5]['viagens'], [])
        self.assertTrue(escala['dias'][2]['hoje'])

        self.client.force_login(self.escola)
        pagina = self.client.get(reverse('escala_motoristas'))
        self.assertContains(pagina, 'Escala dos motoristas')
        self.assertContains(pagina, self.motorista.usuario.get_full_name())

    def test_motorista_ve_so_a_propria_escala_e_a_viagem_passada_a_ele(self):
        outro = Motorista.objects.get(usuario__email='mot1@example.test')
        viagem = Viagem.objects.filter(programacao__motorista=outro, data=date(2026, 12, 10)).first()
        if viagem is None:
            programacao = ProgramacaoTransporte.objects.filter(motorista=outro).first()
            viagem = Viagem.objects.create(programacao=programacao, data=date(2026, 12, 10),
                                           horario_saida=programacao.horario_saida)
        viagem.motorista = self.motorista
        viagem.save(update_fields=['motorista'])
        self.client.force_login(self.motorista.usuario)
        pagina = self.client.get(reverse('escala_motoristas'))
        self.assertContains(pagina, 'Minha escala')
        escala = pagina.context['escala']
        self.assertEqual([linha['id'] for linha in escala['linhas']], [self.motorista.pk])
        self.assertIn(viagem.pk, [v['id'] for v in escala['linhas'][0]['celulas'][3]['viagens']])
        self.assertNotContains(pagina, outro.usuario.get_full_name())

    def test_responsavel_nao_abre_a_escala(self):
        responsavel = Responsavel.objects.get(usuario__email='resp@example.test')
        self.client.force_login(responsavel.usuario)
        self.assertEqual(self.client.get(reverse('escala_motoristas')).status_code, 403)


class AgendaDaFamiliaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        test_simulacao.SimulacaoTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.agora = timezone.make_aware(datetime(2026, 12, 9, 10, 0))  # quarta-feira
        simulacao.preparar_cenario(lambda *_: ('Rua das Acácias', 'Centro'), dias=5, agora=self.agora)
        relogio = mock.patch('django.utils.timezone.now', return_value=self.agora)
        relogio.start()
        self.addCleanup(relogio.stop)
        self.responsavel = Responsavel.objects.get(usuario__email='resp@example.test')
        from transporte.models import VinculoTransporte
        self.vinculo = VinculoTransporte.objects.filter(
            aluno__responsavel=self.responsavel, ativo=True,
        ).select_related('aluno', 'ponto_embarque', 'programacao').first()

    def test_agenda_mostra_cada_dia_com_ponto_e_hora_prevista(self):
        from usuarios.dashboard import agenda_da_familia
        self.assertIsNotNone(self.vinculo)
        agenda = agenda_da_familia(self.responsavel, date(2026, 12, 7), self.agora)
        self.assertEqual(len(agenda['dias']), 7)
        dia = agenda['dias'][self.vinculo.dia_semana]
        cartao = next(c for c in dia['viagens'] if c['id'] == self.vinculo.programacao_id)
        aluno = next(a for a in cartao['alunos'] if a['id'] == self.vinculo.aluno_id)
        self.assertEqual(aluno['embarque'], self.vinculo.ponto_embarque.nome)
        self.assertIsNotNone(aluno['embarque_hora'])
        self.assertLessEqual(cartao['saida'], aluno['embarque_hora'])
        # Só filhos deste responsável aparecem.
        ids = {a['id'] for d in agenda['dias'] for c in d['viagens'] for a in c['alunos']}
        self.assertTrue(ids <= set(Aluno.objects.filter(responsavel=self.responsavel).values_list('pk', flat=True)))

    def test_viagem_cancelada_aparece_com_o_motivo(self):
        from usuarios.dashboard import agenda_da_familia
        from transporte.models import VinculoTransporte
        quinta = date(2026, 12, 10)
        self.vinculo = VinculoTransporte.objects.filter(
            aluno__responsavel=self.responsavel, ativo=True, dia_semana=quinta.weekday(),
        ).first()
        self.assertIsNotNone(self.vinculo)
        agenda_da_familia(self.responsavel, date(2026, 12, 7), self.agora)
        viagem = Viagem.objects.get(programacao=self.vinculo.programacao, data=quinta, extra=False)
        viagem.status = Viagem.STATUS_CANCELADA
        viagem.motivo_cancelamento = 'Feriado escolar.'
        viagem.save(update_fields=['status', 'motivo_cancelamento'])
        agenda = agenda_da_familia(self.responsavel, date(2026, 12, 7), self.agora)
        cartao = next(c for c in agenda['dias'][3]['viagens'] if c['id'] == self.vinculo.programacao_id)
        self.assertEqual(cartao['situacao'], 'cancelada')
        self.assertEqual(cartao['motivo'], 'Feriado escolar.')
        self.assertGreaterEqual(agenda['resumo']['avisos'], 1)

    def test_so_o_responsavel_abre_a_agenda(self):
        self.client.force_login(self.responsavel.usuario)
        pagina = self.client.get(reverse('agenda_familia'), {'semana': '2026-12-07'})
        self.assertContains(pagina, 'Agenda da semana')
        self.assertContains(pagina, self.vinculo.aluno.nome.split()[0])
        motorista = Motorista.objects.get(usuario__email='mot0@example.test')
        self.client.force_login(motorista.usuario)
        self.assertEqual(self.client.get(reverse('agenda_familia')).status_code, 403)
