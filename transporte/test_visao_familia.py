from datetime import datetime, timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from monitoramento.models import Evento
from transporte import simulacao, test_simulacao
from transporte.models import Localizacao, Rota, Viagem, VinculoTransporte
from usuarios.models import Responsavel


class VisaoDaFamiliaTests(TestCase):
    """O responsável só vê o trecho da viagem em que o filho está ou esteve no ônibus."""

    @classmethod
    def setUpTestData(cls):
        test_simulacao.SimulacaoTests.setUpTestData.__func__(cls)

    def setUp(self):
        cache.clear()
        self.agora = timezone.make_aware(datetime(2026, 12, 9, 10, 0))  # quarta-feira
        simulacao.preparar_cenario(lambda *_: ('Rua das Acácias', 'Centro'), dias=5, agora=self.agora)
        Rota.objects.filter(ativa=True).update(ativa=False, fim=self.agora - timedelta(hours=1))
        relogio = mock.patch('django.utils.timezone.now', return_value=self.agora)
        relogio.start()
        self.addCleanup(relogio.stop)
        self.responsavel = Responsavel.objects.get(usuario__email='resp@example.test')
        self.client.force_login(self.responsavel.usuario)

    def viagem_do_filho(self, sentido):
        vinculo = VinculoTransporte.objects.filter(
            aluno__responsavel=self.responsavel, ativo=True, dia_semana=self.agora.weekday(),
            programacao__rota__sentido=sentido,
        ).select_related('programacao', 'aluno').first()
        self.assertIsNotNone(vinculo)
        viagem, _ = Viagem.objects.get_or_create(
            programacao=vinculo.programacao, data=self.agora.date(), extra=False,
            defaults={'horario_saida': vinculo.programacao.horario_saida},
        )
        Rota.objects.filter(viagem=viagem).delete()
        rota = Rota.objects.create(veiculo=vinculo.programacao.veiculo, motorista=vinculo.programacao.motorista,
                                   viagem=viagem, inicio=self.agora - timedelta(minutes=20), ativa=True)
        # Um ponto por minuto, até agora.
        with simulacao.datas_livres():
            for minuto in range(20, -1, -1):
                Localizacao.objects.create(rota=rota, latitude=-15.7 - minuto / 1000, longitude=-47.8,
                                           timestamp=self.agora - timedelta(minutes=minuto))
        return rota, vinculo.aluno

    def evento(self, rota, aluno, tipo, minutos_atras):
        with simulacao.datas_livres():
            Evento.objects.create(rota=rota, aluno=aluno, tipo=tipo, autorizado=True,
                                  data_hora=self.agora - timedelta(minutes=minutos_atras))

    def detalhes(self, rota):
        return self.client.get(reverse('api_mapa_unificado'), {'parte': 'rota', 'rota': rota.pk}).json()

    def lista(self, contexto):
        resposta = self.client.get(reverse('api_mapa_unificado'), {'parte': 'lista', 'contexto': contexto}).json()
        return {item['id'] for item in resposta['rotas']}

    def test_ida_antes_do_embarque_mostra_o_onibus_ao_vivo_sem_o_caminho_anterior(self):
        rota, _ = self.viagem_do_filho('ida')
        dados = self.detalhes(rota)
        self.assertEqual(dados['trajeto'], [])
        self.assertTrue(dados['posicoes_ativas'])
        self.assertTrue(dados['rota']['ativa'])
        self.assertIsNotNone(self.client.get(reverse('api_posicao_rota', args=[rota.pk])).json()['posicao'])

    def test_volta_antes_do_embarque_nao_mostra_o_onibus(self):
        rota, _ = self.viagem_do_filho('volta')
        dados = self.detalhes(rota)
        self.assertEqual((dados['trajeto'], dados['posicoes_ativas'], dados['posicao_atual']), ([], [], None))
        self.assertTrue(dados['trajeto_previsto'])
        self.assertIsNone(self.client.get(reverse('api_posicao_rota', args=[rota.pk])).json()['posicao'])
        resposta = self.client.post(reverse('api_previsao_rota', args=[rota.pk]),
                                    '{"latitude": -15.7, "longitude": -47.8}', content_type='application/json')
        self.assertEqual(resposta.status_code, 409)

    def test_a_bordo_mostra_o_rastro_so_desde_o_embarque(self):
        rota, filho = self.viagem_do_filho('ida')
        self.evento(rota, filho, 'embarque', 8)
        dados = self.detalhes(rota)
        self.assertEqual(len(dados['trajeto']), 9)  # do minuto 8 até agora
        self.assertTrue(dados['posicoes_ativas'])

    def test_depois_do_desembarque_a_viagem_acaba_para_a_familia(self):
        rota, filho = self.viagem_do_filho('volta')
        self.evento(rota, filho, 'embarque', 15)
        self.evento(rota, filho, 'desembarque', 5)
        dados = self.detalhes(rota)
        self.assertFalse(dados['rota']['ativa'])
        self.assertEqual((dados['posicoes_ativas'], dados['posicao_atual']), ([], None))
        self.assertEqual(len(dados['trajeto']), 11)  # do minuto 15 ao 5
        self.assertNotIn(rota.pk, self.lista('ativas'))
        self.assertIn(rota.pk, self.lista('historico'))
        # Para o sistema a viagem continua no ar; só a família deixa de vê-la.
        self.assertTrue(Rota.objects.get(pk=rota.pk).ativa)

    def test_tela_inicial_mostra_concluida_e_em_andamento_primeiro(self):
        from usuarios.dashboard import viagens_de_hoje_da_familia
        volta, filho = self.viagem_do_filho('volta')
        self.evento(volta, filho, 'embarque', 15)
        self.evento(volta, filho, 'desembarque', 5)
        cartoes = viagens_de_hoje_da_familia(self.responsavel, self.agora)
        cartao = next(c for c in cartoes if c['rota_id'] == volta.pk)
        self.assertEqual(cartao['situacao'], 'concluida')
        situacoes = [c['situacao'] for c in cartoes]
        ordem = {'andamento': 0, 'interrompida': 0, 'programada': 1}
        self.assertEqual(situacoes, sorted(situacoes, key=lambda s: ordem.get(s, 2)))

    def test_desvio_com_o_filho_a_bordo_avisa_a_familia(self):
        from monitoramento.models import OcorrenciaTransporte
        from usuarios.models import Notificacao
        from usuarios.notificacoes import sincronizar
        rota, filho = self.viagem_do_filho('volta')
        self.evento(rota, filho, 'embarque', 15)
        desvio = OcorrenciaTransporte.objects.create(viagem=rota.viagem, tipo=OcorrenciaTransporte.TIPO_DESVIO,
                                                     latitude=-2.877, longitude=-41.7, alerta_instituicao=True)
        OcorrenciaTransporte.objects.filter(pk=desvio.pk).update(criada_em=self.agora - timedelta(minutes=10))
        sincronizar(self.responsavel.usuario)
        aviso = Notificacao.objects.get(chave=f'ocorrencia:{desvio.pk}:responsavel:{self.responsavel.usuario_id}')
        self.assertIn(filho.nome, aviso.titulo)

    def test_desvio_antes_do_embarque_nao_avisa_a_familia(self):
        from monitoramento.models import OcorrenciaTransporte
        from usuarios.models import Notificacao
        from usuarios.notificacoes import sincronizar
        rota, filho = self.viagem_do_filho('volta')
        self.evento(rota, filho, 'embarque', 5)
        desvio = OcorrenciaTransporte.objects.create(viagem=rota.viagem, tipo=OcorrenciaTransporte.TIPO_DESVIO,
                                                     latitude=-2.877, longitude=-41.7, alerta_instituicao=True)
        OcorrenciaTransporte.objects.filter(pk=desvio.pk).update(criada_em=self.agora - timedelta(minutes=10))
        sincronizar(self.responsavel.usuario)
        self.assertFalse(Notificacao.objects.filter(chave__startswith=f'ocorrencia:{desvio.pk}:responsavel').exists())

    def test_tela_inicial_da_familia_muda_de_versao_com_o_embarque(self):
        rota, filho = self.viagem_do_filho('volta')
        antes = self.client.get(reverse('api_versao_inicio')).json()['versao']
        self.assertContains(self.client.get(reverse('home')), antes)
        self.assertEqual(self.client.get(reverse('api_versao_inicio')).json()['versao'], antes)
        self.evento(rota, filho, 'embarque', 1)
        self.assertNotEqual(self.client.get(reverse('api_versao_inicio')).json()['versao'], antes)
