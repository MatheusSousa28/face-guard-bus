from datetime import timedelta
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from alunos.models import Aluno
from monitoramento.models import Evento
from usuarios.models import Instituicao, Responsavel, Usuario
from .models import Rota, Veiculo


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

    def test_historico_mostra_a_revisao_e_so_a_instituicao_ve_as_imagens(self):
        rota = self.interrompida()
        self.assertEqual(self.revisar(rota, imagens=[imagem()]).status_code, 200)

        registro = self.detalhes(self.escola, rota)['rota']['revisao']
        self.assertEqual(registro['observacao'], 'Alunos entregues.')
        self.assertEqual(registro['por'], 'escola Teste')
        self.assertTrue(registro['em'])
        self.assertEqual(len(registro['imagens']), 1)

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
        for estado, esperada in (('revisada', revisada), ('encerrada', encerrada)):
            rotas = self.detalhes(self.escola, esperada, situacao=estado)['rotas']
            self.assertEqual([item['id'] for item in rotas], [esperada.pk])

    def test_pai_e_avisado_mesmo_depois_de_o_aluno_viajar_de_novo(self):
        rota = self.interrompida()
        Evento.objects.create(rota=rota, aluno=self.aluno, tipo='embarque', autorizado=True)
        self.revisar(rota)
        outra = Rota.objects.create(veiculo=self.veiculo, ativa=True, inicio=timezone.now())
        Evento.objects.create(rota=outra, aluno=self.aluno, tipo='embarque', autorizado=True)

        self.client.force_login(self.pai)
        avisos = self.client.get(reverse('home')).context['notificacoes_responsavel_rotas_revisadas']
        self.assertEqual([item.pk for item in avisos], [rota.pk])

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
