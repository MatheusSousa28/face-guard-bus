from datetime import time, timedelta
from importlib import import_module
from io import BytesIO
from types import SimpleNamespace

from django.apps import apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from usuarios.models import Notificacao
from PIL import Image

from alunos.models import Aluno
from monitoramento.models import Evento
from usuarios.models import Instituicao, Motorista, Responsavel, Usuario
from .models import Localizacao, ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada, Veiculo


def imagem(nome='foto.png'):
    buffer = BytesIO()
    Image.new('RGB', (4, 4)).save(buffer, 'PNG')
    return SimpleUploadedFile(nome, buffer.getvalue(), 'image/png')


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class RegistroDaRevisaoTests(TestCase):
    def setUp(self):
        def usuario(nome):
            return Usuario.objects.create_user(
                username=nome, email=f'{nome}@teste.local', password='senha-teste-123',
                first_name=nome, last_name='Teste', is_aprovado=True,
            )

        self.escola = usuario('escola')
        Instituicao.objects.create(usuario=self.escola)
        self.pai = usuario('pai')
        self.aluno = Aluno.objects.create(
            nome='Aluno', data_nascimento='2015-01-01',
            responsavel=Responsavel.objects.create(usuario=self.pai, cpf='22222222222'),
            is_aprovado=True, foto_perfil='perfil_alunos/x.png',
        )
        self.veiculo = Veiculo.objects.create(
            modelo='Ônibus', capacidade=20, placa='AAA1A11', cor='Azul',
        )
        self.veiculo.alunos_autorizados.add(self.aluno)

    def interrompida(self, ativa=True):
        return Rota.objects.create(
            veiculo=self.veiculo, ativa=ativa, interrompida=True,
            inicio=timezone.now() - timedelta(hours=1), interrompida_em=timezone.now(),
        )

    def revisar(self, rota, **extra):
        self.client.force_login(self.escola)
        return self.client.post(
            reverse('resolver_rota_interrompida', args=(rota.pk,)),
            {'observacao': 'Alunos entregues.', 'confirmacao_seguranca': 'on', **extra},
            HTTP_ACCEPT='application/json',
        )

    def detalhes(self, usuario, rota, **filtros):
        self.client.force_login(usuario)
        return self.client.get(
            reverse('api_mapa_unificado'),
            {'contexto': 'historico', 'rota': rota.pk, **filtros},
        ).json()

    def test_historico_de_revisoes_registra_autor_observacao_e_anexos(self):
        rota = self.interrompida()
        self.assertEqual(self.revisar(rota, imagens=[imagem(), imagem('outra.png')]).status_code, 200)

        historico = self.client.get(reverse('api_revisoes'), {'aba': 'historico'}).json()
        pendentes = self.client.get(reverse('api_revisoes'), {'aba': 'pendentes'}).json()

        item = historico['itens'][0]
        self.assertEqual((item['id'], item['situacao']), (rota.pk, 'revisada'))
        self.assertEqual(item['revisado_por'], 'escola Teste')
        self.assertEqual(item['observacao'], 'Alunos entregues.')
        self.assertEqual(item['anexos'], 2)
        self.assertTrue(item['revisado_em'])
        self.assertEqual(pendentes['total'], 0)
        pagina = self.client.get(reverse('revisoes_viagens'), {'rota': rota.pk})
        self.assertEqual(pagina.context['aba_inicial'], 'historico')

    def test_historico_mostra_a_revisao_e_so_a_instituicao_ve_as_imagens(self):
        rota = self.interrompida()
        self.assertEqual(self.revisar(rota, imagens=[imagem()]).status_code, 200)

        registro = self.detalhes(self.escola, rota)['rota']['revisao']
        self.assertEqual(registro['observacao'], 'Alunos entregues.')
        self.assertEqual(registro['por'], 'escola Teste')
        self.assertTrue(registro['em'])
        self.assertEqual([item['nome'] for item in registro['imagens']], ['foto.png'])

        do_pai = self.detalhes(self.pai, rota)['rota']['revisao']
        self.assertEqual(do_pai['observacao'], 'Alunos entregues.')
        self.assertEqual(do_pai['imagens'], [])

    def test_anexo_invalido_ou_em_excesso_nao_encerra_a_viagem(self):
        rota = self.interrompida()
        falsa = SimpleUploadedFile('foto.png', b'nao e imagem', 'image/png')
        for anexos in ([falsa], [imagem() for _ in range(4)]):
            self.assertEqual(self.revisar(rota, imagens=anexos).status_code, 400)
        rota.refresh_from_db()
        self.assertTrue(rota.ativa)

    def test_aceita_so_png_e_jpg_de_ate_3_mb(self):
        def anexo(nome, formato, sobra=0):
            buffer = BytesIO()
            Image.new('RGB', (4, 4)).save(buffer, formato)
            return SimpleUploadedFile(nome, buffer.getvalue() + bytes(sobra))

        rota = self.interrompida()
        for recusado in (
            anexo('foto.webp', 'WEBP'), anexo('foto.png', 'WEBP'), anexo('foto.html', 'PNG'),
            anexo('foto.png', 'PNG', sobra=3 * 1024 * 1024),
        ):
            self.assertEqual(self.revisar(rota, imagens=[recusado]).status_code, 400, recusado.name)
        aceitos = [anexo('a.png', 'PNG'), anexo('b.jpg', 'JPEG'), anexo('c.JPEG', 'JPEG')]
        self.assertEqual(self.revisar(rota, imagens=aceitos).status_code, 200)
        self.assertEqual(rota.imagens_revisao.count(), 3)

    def test_ciencia_registra_autor_e_data(self):
        rota = self.interrompida(ativa=False)
        self.client.force_login(self.escola)
        self.client.post(
            reverse('confirmar_ciencia_rota_encerrada', args=(rota.pk,)),
            {'confirmacao_ciencia': 'on'},
        )
        registro = self.detalhes(self.escola, rota)['rota']['revisao']
        self.assertEqual((registro['tipo'], registro['ciente']), ('automatica', True))
        self.assertEqual(registro['por'], 'escola Teste')
        self.assertTrue(registro['em'])

    def test_filtro_separa_revisadas_de_encerradas_automaticamente(self):
        revisada = self.interrompida()
        self.revisar(revisada)
        encerrada = self.interrompida(ativa=False)
        # O responsável vê as verificadas pela escola; as encerradas pelo sistema (ninguém
        # embarcou) não são do interesse da família e ficam de fora.
        rotas = self.detalhes(self.pai, revisada, situacao='revisada')['rotas']
        self.assertEqual([item['id'] for item in rotas], [revisada.pk])
        self.assertEqual(self.detalhes(self.pai, encerrada, situacao='encerrada')['rotas'], [])
        historico = [item['id'] for item in self.detalhes(self.pai, revisada, situacao='')['rotas']]
        self.assertNotIn(encerrada.pk, historico)

    def test_busca_ignora_acentos_pontuacao_e_maiusculas(self):
        from transporte.views import _casa_com_busca, _filtrar_rotas_pela_busca, _palavras_da_busca
        rota = self.interrompida()
        rota.veiculo.placa = 'ABC-1D23'
        rota.veiculo.save(update_fields=['placa'])
        rotas = Rota.objects.filter(pk=rota.pk)
        for termo in ('abc1d23', 'ABC 1D23', 'abc-1d23', 'Abc.1d23'):
            self.assertEqual(_filtrar_rotas_pela_busca(rotas, termo).count(), 1, termo)
        self.assertEqual(_filtrar_rotas_pela_busca(rotas, 'xyz999').count(), 0)
        for termo in ('joao', 'CONCEICAO', 'joaoconceicao', 'João Conceição', 'joão-conceição'):
            self.assertTrue(_casa_com_busca(_palavras_da_busca(termo), 'João', 'Conceição'), termo)
        self.assertFalse(_casa_com_busca(_palavras_da_busca('maria'), 'João', 'Conceição'))

    def test_responsavel_ve_a_verificacao_sem_o_nome_de_quem_revisou(self):
        revisada = self.interrompida()
        self.revisar(revisada, imagens=[imagem()])
        encerrada = self.interrompida(ativa=False)

        da_familia = self.detalhes(self.pai, revisada, parte='rota')['rota']['revisao']
        da_escola = self.detalhes(self.escola, revisada, parte='rota')['rota']['revisao']
        self.assertEqual(da_familia['observacao'], 'Alunos entregues.')
        self.assertEqual(da_familia['por'], '')
        self.assertEqual(da_familia['imagens'], [])
        self.assertTrue(da_escola['por'])
        self.assertEqual(len(da_escola['imagens']), 1)
        self.assertEqual(
            self.detalhes(self.pai, encerrada, parte='rota')['rota']['revisao'], {'tipo': 'automatica'},
        )

    def test_instituicao_nao_ve_interrompidas_no_acompanhamento(self):
        pendente = self.interrompida()
        revisada = self.interrompida()
        self.revisar(revisada)
        encerrada = self.interrompida(ativa=False)
        self.client.force_login(self.escola)
        url = reverse('api_mapa_unificado')

        ativas = self.client.get(url, {'contexto': 'ativas'}).json()
        historico = self.client.get(url, {'contexto': 'historico'}).json()
        self.assertEqual(ativas['rotas'], [])
        self.assertEqual(historico['rotas'], [])
        self.assertEqual(ativas['resumo']['rotas_interrompidas'], 0)
        self.assertEqual(historico['resumo']['revisadas'], 0)
        # Os detalhes seguem disponíveis, e quem abre o link é levado à tela de revisões.
        self.assertTrue(self.detalhes(self.escola, revisada, parte='rota')['rota']['revisada'])
        mapa = reverse('mapa_unificado')
        self.assertRedirects(self.client.get(mapa, {'rota': pendente.pk}), f"{reverse('revisoes_viagens')}?aba=pendentes&rota={pendente.pk}", fetch_redirect_response=False)
        self.assertRedirects(self.client.get(mapa, {'rota': encerrada.pk}), f"{reverse('revisoes_viagens')}?aba=pendentes&rota={encerrada.pk}", fetch_redirect_response=False)
        self.assertRedirects(self.client.get(mapa, {'rota': revisada.pk}), f"{reverse('revisoes_viagens')}?aba=historico&rota={revisada.pk}", fetch_redirect_response=False)

    def test_pai_e_avisado_mesmo_depois_de_o_aluno_viajar_de_novo(self):
        rota = self.interrompida()
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        self.revisar(rota)
        outra = Rota.objects.create(veiculo=self.veiculo, ativa=True, inicio=timezone.now())
        Evento.objects.create(rota=outra, aluno=self.aluno, tipo='embarque', autorizado=True)

        self.client.force_login(self.pai)
        self.client.get(reverse('home'))
        verificadas = Notificacao.objects.filter(destinatario=self.pai, chave__startswith='viagem-verificada:')
        self.assertEqual([item.chave for item in verificadas], [f'viagem-verificada:{rota.pk}:responsavel:{self.pai.pk}'])
        self.assertEqual(verificadas[0].mensagem, 'Alunos entregues.')

    def test_filtro_recupera_o_nome_pelo_codigo_respeitando_o_perfil(self):
        url = reverse('api_filtros_monitoramento')
        self.client.force_login(self.escola)
        dados = self.client.get(url, {'tipo': 'veiculo', 'id': self.veiculo.pk}).json()
        self.assertEqual(dados['results'][0]['label'], 'Ônibus · AAA1A11')
        self.client.force_login(self.pai)
        dados = self.client.get(url, {'tipo': 'aluno', 'id': self.aluno.pk}).json()
        self.assertEqual(dados['results'][0]['label'], 'Aluno')
        self.assertEqual(
            self.client.get(url, {'tipo': 'veiculo', 'id': self.veiculo.pk}).status_code, 403,
        )


class NomesDosPontosTests(TestCase):
    def test_migracao_tira_a_numeracao_so_dos_dados_de_demonstracao(self):
        def parada(sufixo, email):
            usuario = Usuario.objects.create_user(username=sufixo, email=email, password='senha-teste-123')
            motorista = Motorista.objects.create(usuario=usuario, cpf=sufixo.zfill(11))
            veiculo = Veiculo.objects.create(modelo='Ônibus', capacidade=20, placa=f'AAA{sufixo}', cor='Azul')
            rota = RotaPlanejada.objects.create(nome=sufixo, sentido='ida', trajeto=[])
            ProgramacaoTransporte.objects.create(
                veiculo=veiculo, rota=rota, motorista=motorista, turno='manha',
                horario_saida=time(7), duracao_minutos=20, dias_semana=[0],
            )
            return ParadaRota.objects.create(
                rota=rota, ordem=1, nome='Rua A, ponto 2', latitude=-16, longitude=-48,
            )

        demonstracao, real = parada('1', 'm@example.test'), parada('2', 'm@escola.local')
        migracao = import_module('transporte.migrations.0014_nomes_dos_pontos_sem_numeracao')
        migracao.tirar_numeracao(apps, SimpleNamespace(connection=connection))
        demonstracao.refresh_from_db()
        real.refresh_from_db()
        self.assertEqual((demonstracao.nome, real.nome), ('Rua A', 'Rua A, ponto 2'))


class RegistrosDaInterrompidaTests(TestCase):
    def test_migracao_corta_o_que_veio_depois_da_perda_do_sinal(self):
        usuario = Usuario.objects.create_user(username='m', email='m@example.test', password='senha-teste-123')
        motorista = Motorista.objects.create(usuario=usuario, cpf='33333333333')
        veiculo = Veiculo.objects.create(modelo='Ônibus', capacidade=20, placa='BBB1B11', cor='Azul')
        perdido = timezone.now() - timedelta(hours=1)
        migracao = import_module('transporte.migrations.0015_interrompidas_sem_registro_apos_a_perda_do_sinal')

        def viagem(observacao):
            rota = Rota.objects.create(
                veiculo=veiculo, motorista=motorista, ativa=False, interrompida=True,
                inicio=perdido - timedelta(minutes=10), interrompida_em=perdido,
                observacao_resolucao=observacao,
            )
            for minutos in (-5, 5):
                ponto = Localizacao.objects.create(rota=rota, latitude=-16, longitude=-48)
                Localizacao.objects.filter(pk=ponto.pk).update(timestamp=perdido + timedelta(minutes=minutos))
            return rota

        gerada, manual = viagem(migracao.OBSERVACAO), viagem('Revisada por uma pessoa.')
        migracao.cortar_registros(apps, SimpleNamespace(connection=connection))
        self.assertEqual((gerada.coordenadas.count(), manual.coordenadas.count()), (1, 2))
