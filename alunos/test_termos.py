import io
import tempfile
from datetime import date, timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from alunos import termos as regras
from alunos.cifra import PREFIXO, cifrar, decifrar
from alunos.models import Aluno, TermoConsentimento
from alunos.termo_pdf import gerar_termo
from alunos.testes_apoio import DADOS, assinar_pdf, criar_termo, preencher_instituicao
from alunos.validators import cnpj_valido, erro_documento, idade_em
from monitoramento.models import Evento
from transporte.models import LocalEscola, ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada, Veiculo
from usuarios import notificacoes
from usuarios.models import DadosInstituicao, Instituicao, Motorista, Notificacao, RegistroAuditoria, Responsavel, Usuario

SENHA = 'SenhaForte123!'
FETCH = {'X-Requested-With': 'fetch'}


def pdf(marca=b'assinado', nome='termo.pdf'):
    return SimpleUploadedFile(nome, b'%PDF-1.4\n' + marca + b'\n%%EOF', content_type='application/pdf')


def assinado(termo, nome='termo.pdf', quem=('responsavel',), **extras):
    """O termo certo, com assinaturas fictícias no texto."""
    termo.refresh_from_db()
    return SimpleUploadedFile(nome, gerar_termo(termo, DadosInstituicao.atual(), ficticias=quem, **extras), content_type='application/pdf')


DUAS = ('responsavel', 'instituicao')


def png(nome='logo.png', formato='PNG'):
    saida = io.BytesIO()
    Image.new('RGB', (900, 300), 'navy').save(saida, format=formato)
    return SimpleUploadedFile(nome, saida.getvalue())


class Base(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pasta = tempfile.TemporaryDirectory()
        cls.media = override_settings(MEDIA_ROOT=cls.pasta.name)
        cls.media.enable()

    @classmethod
    def tearDownClass(cls):
        cls.media.disable()
        cls.pasta.cleanup()
        super().tearDownClass()

    @classmethod
    def setUpTestData(cls):
        def usuario(nome):
            return Usuario.objects.create_user(
                username=f'{nome}@test.local', email=f'{nome}@test.local', password=SENHA,
                first_name=nome.title(), last_name='Teste', is_aprovado=True,
            )
        cls.escola = usuario('escola')
        Instituicao.objects.create(usuario=cls.escola)
        cls.mae, cls.outro = usuario('mae'), usuario('outro')
        cls.responsavel = Responsavel.objects.create(usuario=cls.mae, cpf='11122233344')
        cls.outro_responsavel = Responsavel.objects.create(usuario=cls.outro, cpf='11122233355')
        cls.motorista = Motorista.objects.create(usuario=usuario('motorista'), cpf='11122233366')
        cls.dados = preencher_instituicao()

    def aluno(self, situacao=TermoConsentimento.ASSINADO, **extras):
        aluno = Aluno.objects.create(**{
            'nome': 'Criança Teste', 'data_nascimento': date(2018, 1, 1), 'responsavel': self.responsavel,
            'dados_faciais': '[0.5]', 'is_aprovado': True, 'foto_perfil': ContentFile(b'foto', name='rosto.jpg'), **extras,
        })
        termo = criar_termo(self.responsavel, aluno=aluno, situacao=situacao, nascimento=aluno.data_nascimento)
        return aluno, termo


class CifraTests(Base):
    def test_rosto_fica_cifrado_no_banco_e_aberto_no_python(self):
        aluno, _ = self.aluno()
        with connection.cursor() as cursor:
            cursor.execute('SELECT dados_faciais FROM alunos_aluno WHERE id = %s', [aluno.pk])
            gravado = cursor.fetchone()[0]
        self.assertTrue(gravado.startswith(PREFIXO))
        self.assertNotIn('0.5', gravado)
        self.assertEqual(Aluno.objects.get(pk=aluno.pk).dados_faciais, '[0.5]')

    def test_chave_nova_ainda_le_o_que_a_antiga_gravou(self):
        antigo = cifrar('[1]')
        with override_settings(CHAVE_BIOMETRIA='chave-nova'):
            self.assertEqual(decifrar(antigo), '[1]')
            novo = cifrar('[2]')
        self.assertIsNone(decifrar(novo))
        self.assertEqual(decifrar('[texto antigo]'), '[texto antigo]')


class ValidacaoTests(Base):
    def test_documento_confere_conteudo_tamanho_e_extensao(self):
        self.assertIsNone(erro_documento(pdf()))
        self.assertIsNone(erro_documento(png('foto.png')))
        for ruim in (
            None, SimpleUploadedFile('a.pdf', b''), SimpleUploadedFile('a.pdf', b'nada disso'), SimpleUploadedFile('a.exe', b'%PDF-1.4 %%EOF'),
            SimpleUploadedFile('a.png', b'%PDF-1.4 %%EOF'), png('foto.jpg'), SimpleUploadedFile('a.pdf', b'%PDF-1.4 cortado'),
            SimpleUploadedFile('a.pdf', b'%PDF-' + b'0' * (10 * 1024 * 1024) + b'%%EOF'),
        ):
            self.assertTrue(erro_documento(ruim), ruim)

    def test_cnpj_e_idade(self):
        self.assertTrue(cnpj_valido('11222333000181'))
        for ruim in ('11222333000182', '11111111111111', '1122233300018', 'x'):
            self.assertFalse(cnpj_valido(ruim))
        self.assertEqual(idade_em(date(2008, 2, 29), date(2026, 2, 28)), 17)
        self.assertEqual(idade_em(date(2008, 2, 29), date(2026, 3, 1)), 18)


class CadastroTests(Base):
    def iniciar(self, **dados):
        return self.client.post(reverse('cadastro_aluno'), {
            'nome': 'Ana Souza', 'data_nascimento': '2018-05-10', 'vinculo': 'mae', **dados,
        })

    def test_familia_gera_baixa_e_envia_o_termo(self):
        self.client.force_login(self.mae)
        self.assertRedirects(self.iniciar(data_nascimento='10/05/2018'), f"{reverse('cadastro_aluno')}?termo={TermoConsentimento.objects.get().pk}")
        termo = TermoConsentimento.objects.get()
        self.assertEqual((termo.situacao, termo.responsavel_cpf, termo.titular_adulto), ('rascunho', '11122233344', False))
        modelo = self.client.get(reverse('termo_arquivo', args=(termo.pk, 'modelo')))
        self.assertTrue(modelo.content.startswith(b'%PDF-'))
        self.assertTrue(RegistroAuditoria.objects.filter(acao__contains=termo.codigo).exists())

        # O modelo sem assinatura é recusado.
        self.client.post(reverse('termo_detalhe', args=(termo.pk,)), {'arquivo': SimpleUploadedFile('t.pdf', modelo.content)})
        termo.refresh_from_db()
        self.assertEqual(termo.situacao, 'rascunho')

        resposta = self.client.post(reverse('termo_detalhe', args=(termo.pk,)), {
            'arquivo': SimpleUploadedFile('t.pdf', assinar_pdf(modelo.content)),
        }, headers=FETCH)
        self.assertEqual((resposta.status_code, resposta.json()['liberada']), (200, 3))
        termo.refresh_from_db()
        self.assertEqual(termo.situacao, 'enviado')
        self.assertEqual(len(termo.hash_responsavel), 64)
        self.assertTrue(termo.assinatura_digital and termo.leitura_confere)
        self.assertEqual(termo.assinantes, 'Mae Teste')
        self.assertNotIn('Ana', termo.arquivo_responsavel.name)

    def test_dados_invalidos_nao_geram_termo(self):
        self.client.force_login(self.mae)
        for ruim in ({'nome': 'A'}, {'nome': 'x' * 101}, {'data_nascimento': '2999-01-01'}, {'vinculo': 'tio'}):
            self.iniciar(**ruim)
        self.client.force_login(self.escola)
        for ruim in ({}, {'responsavel_id': 'x'}, {'responsavel_id': '99999'}):
            self.iniciar(**ruim)
        self.client.force_login(self.motorista.usuario)
        self.iniciar()
        self.assertFalse(TermoConsentimento.objects.exists())

    def test_instituicao_incompleta_bloqueia_o_cadastro(self):
        DadosInstituicao.objects.update(cnpj='')
        self.client.force_login(self.mae)
        self.iniciar()
        self.assertFalse(TermoConsentimento.objects.exists())
        self.assertContains(self.client.get(reverse('cadastro_aluno')), 'ainda não pode começar')

    def test_tutor_precisa_do_documento_e_adulto_assina_por_si(self):
        self.client.force_login(self.mae)
        self.iniciar(vinculo='tutor')
        termo = TermoConsentimento.objects.get()
        url = reverse('termo_detalhe', args=(termo.pk,))
        self.client.post(url, {'arquivo': assinado(termo)})
        termo.refresh_from_db()
        self.assertEqual(termo.situacao, 'rascunho')
        self.client.post(url, {'arquivo': assinado(termo), 'documento_vinculo': pdf(b'guarda')})
        termo.refresh_from_db()
        self.assertEqual(termo.situacao, 'enviado')

        self.iniciar(vinculo='tutor', data_nascimento='2000-01-01')
        adulto = TermoConsentimento.objects.first()
        self.assertTrue(adulto.titular_adulto)
        self.assertFalse(adulto.exige_documento)

    def test_instituicao_exige_conferencia_e_segue_para_a_captura(self):
        self.client.force_login(self.escola)
        self.iniciar(responsavel_id=self.responsavel.pk)
        termo = TermoConsentimento.objects.get()
        url = reverse('termo_detalhe', args=(termo.pk,))
        self.client.post(url, {'arquivo': assinado(termo, quem=DUAS)})
        termo.refresh_from_db()
        self.assertEqual(termo.situacao, 'rascunho')
        resposta = self.client.post(url, {'arquivo': assinado(termo, quem=DUAS), 'conferido': 'on'}, headers=FETCH)
        self.assertEqual(resposta.json()['liberada'], 3)
        self.assertEqual(resposta.json()['urls']['concluir'], reverse('api_usuarios', args=('aluno',)))
        termo.refresh_from_db()
        self.assertEqual((termo.situacao, termo.conferido_por), ('assinado', self.escola))

    def test_so_a_familia_e_a_instituicao_veem_o_termo(self):
        _, termo = self.aluno(TermoConsentimento.ENVIADO)
        termo.arquivo_responsavel.save('t.pdf', ContentFile(b'%PDF-x'))
        rotas = [reverse('termo_detalhe', args=(termo.pk,)), reverse('termo_arquivo', args=(termo.pk, 'responsavel'))]
        for usuario, codigo in ((self.mae, 200), (self.escola, 200), (self.outro, 404), (self.motorista.usuario, 404)):
            self.client.force_login(usuario)
            for rota in rotas:
                self.assertEqual(self.client.get(rota).status_code, codigo, (usuario, rota))
        self.client.logout()
        self.assertEqual(self.client.get(rotas[1]).status_code, 302)

    def test_descartar_apaga_so_o_que_ainda_nao_virou_aluno(self):
        self.client.force_login(self.mae)
        solto = criar_termo(self.responsavel, situacao=TermoConsentimento.RASCUNHO)
        _, usado = self.aluno()
        for termo in (solto, usado):
            self.client.post(reverse('termo_descartar', args=(termo.pk,)))
        self.assertEqual(list(TermoConsentimento.objects.all()), [usado])


class AprovacaoTests(Base):
    def setUp(self):
        self.pendente, self.termo = self.aluno(TermoConsentimento.ENVIADO, is_aprovado=False)
        self.termo.arquivo_responsavel.save('t.pdf', ContentFile(b'x'))
        veiculo = Veiculo.objects.create(modelo='Ônibus', capacidade=10, placa='TER1234', cor='Azul')
        rota = RotaPlanejada.objects.create(nome='Linha', sentido='ida')
        casa = ParadaRota.objects.create(rota=rota, nome='Praça', ordem=1, latitude=-15.7, longitude=-47.8)
        fim = ParadaRota.objects.create(rota=rota, nome='Escola', ordem=2, latitude=-15.8, longitude=-47.9)
        programacao = ProgramacaoTransporte.objects.create(
            veiculo=veiculo, rota=rota, motorista=self.motorista, turno='manha', horario_saida='07:00', duracao_minutos=40, dias_semana=[0],
        )
        self.dados_envio = {
            'origem': 'analise', 'turno_estudo': 'manha',
            'vinculos_transporte': f'[{{"dia_semana": 0, "programacao_id": {programacao.pk}, "ponto_embarque_id": {casa.pk}, "ponto_desembarque_id": {fim.pk}}}]',
        }
        self.client.force_login(self.escola)

    def aprovar(self, **extras):
        self.client.post(reverse('aprovar_cadastro', args=('aluno', self.pendente.pk)), {**self.dados_envio, **extras})
        self.pendente.refresh_from_db()
        self.termo.refresh_from_db()
        return self.pendente.is_aprovado

    def test_aprova_so_com_termo_final_e_conferencia(self):
        self.assertFalse(self.aprovar())
        self.assertFalse(self.aprovar(termo_final=assinado(self.termo, quem=DUAS)))
        self.assertFalse(self.aprovar(termo_conferido='on'))
        self.assertFalse(self.pendente.vinculos_transporte.exists())
        self.assertTrue(self.aprovar(termo_final=assinado(self.termo, quem=DUAS), termo_conferido='on'))
        self.assertEqual(self.termo.situacao, 'assinado')

    def test_sem_termo_ou_com_nome_diferente_nao_aprova(self):
        final = {'termo_conferido': 'on'}
        Aluno.objects.filter(pk=self.pendente.pk).update(nome='Outro Nome')
        self.assertFalse(self.aprovar(termo_final=pdf(), **final))
        Aluno.objects.filter(pk=self.pendente.pk).update(nome='Criança Teste')
        TermoConsentimento.objects.update(situacao='rascunho')
        self.assertFalse(self.aprovar(termo_final=pdf(), **final))
        TermoConsentimento.objects.all().delete()
        self.client.post(reverse('aprovar_cadastro', args=('aluno', self.pendente.pk)), {**self.dados_envio, 'termo_final': pdf(), **final})
        self.pendente.refresh_from_db()
        self.assertFalse(self.pendente.is_aprovado)

    def test_devolver_mantem_o_cadastro_avisa_e_permite_novo_envio(self):
        self.client.post(reverse('termo_devolver', args=(self.termo.pk,)), {'motivo': 'x'})
        self.termo.refresh_from_db()
        self.assertEqual(self.termo.situacao, 'enviado')
        self.client.post(reverse('termo_devolver', args=(self.termo.pk,)), {'motivo': 'Assinatura ilegível.'})
        self.assertTrue(Aluno.objects.filter(pk=self.pendente.pk).exists())
        notificacoes.sincronizar(self.mae)
        self.assertTrue(Notificacao.objects.get(chave__startswith='termo-devolvido').aguardando_acao)

        self.client.force_login(self.mae)
        self.assertContains(self.client.get(reverse('home')), 'Assinatura ilegível.')
        self.client.post(reverse('termo_detalhe', args=(self.termo.pk,)), {'arquivo': assinado(self.termo)})
        self.termo.refresh_from_db()
        self.assertEqual(self.termo.situacao, 'enviado')
        notificacoes.sincronizar(self.mae)
        self.assertFalse(Notificacao.objects.get(chave__startswith='termo-devolvido').aguardando_acao)

    def test_reprovar_apaga_termo_e_arquivos(self):
        arquivos = [self.pendente.foto_perfil, self.termo.arquivo_responsavel]
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('reprovar_cadastro', args=('aluno', self.pendente.pk)))
        self.assertFalse(TermoConsentimento.objects.exists())
        for arquivo in arquivos:
            self.assertFalse(arquivo.storage.exists(arquivo.name))

    def cancelar(self, usuario, **extras):
        self.client.force_login(usuario)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse('cadastro_cancelar', args=(self.pendente.pk,)), **extras)

    def test_responsavel_cancela_antes_da_aprovacao_e_tudo_e_apagado(self):
        arquivos = [self.pendente.foto_perfil, self.termo.arquivo_responsavel]
        self.client.force_login(self.mae)
        for rota in (reverse('meus_alunos'), reverse('privacidade_familia'), reverse('termo_detalhe', args=(self.termo.pk,))):
            self.assertContains(self.client.get(rota), reverse('cadastro_cancelar', args=(self.pendente.pk,)))
        self.assertEqual(self.cancelar(self.mae, headers=FETCH).json()['ir'], reverse('meus_alunos'))
        self.assertFalse(Aluno.objects.filter(pk=self.pendente.pk).exists())
        self.assertFalse(TermoConsentimento.objects.exists())
        for arquivo in arquivos:
            self.assertFalse(arquivo.storage.exists(arquivo.name))
        # A instituição que estava com a análise aberta recebe uma explicação, não um erro.
        self.client.force_login(self.escola)
        self.assertRedirects(
            self.client.get(reverse('analisar_aluno_pendente', args=(self.pendente.pk,))),
            f"{reverse('painel_aprovacoes')}?categoria=aluno",
        )
        for acao in ('aprovar_cadastro', 'reprovar_cadastro'):
            resposta = self.client.post(reverse(acao, args=('aluno', self.pendente.pk)), self.dados_envio, follow=True)
            self.assertContains(resposta, 'não está mais na fila')

    def test_so_o_responsavel_do_aluno_cancela_e_so_antes_da_aprovacao(self):
        for usuario in (self.outro, self.escola, self.motorista.usuario):
            self.cancelar(usuario)
            self.assertTrue(Aluno.objects.filter(pk=self.pendente.pk).exists(), usuario)
        self.client.force_login(self.mae)
        self.assertEqual(self.client.get(reverse('cadastro_cancelar', args=(self.pendente.pk,))).status_code, 405)
        Aluno.objects.filter(pk=self.pendente.pk).update(is_aprovado=True)
        self.assertIn('erro', self.cancelar(self.mae, headers=FETCH).json())
        self.assertTrue(Aluno.objects.filter(pk=self.pendente.pk).exists())
        self.assertNotContains(self.client.get(reverse('meus_alunos')), 'data-excluir="/')

    def test_meus_alunos_lista_so_os_filhos_do_responsavel(self):
        self.client.force_login(self.mae)
        resposta = self.client.get(reverse('meus_alunos'))
        self.assertContains(resposta, self.pendente.nome)
        self.assertContains(self.client.get(reverse('home')), reverse('meus_alunos'))
        self.client.force_login(self.outro)
        self.assertNotContains(self.client.get(reverse('meus_alunos'), follow=True), self.pendente.nome)
        self.client.force_login(self.escola)
        self.assertRedirects(self.client.get(reverse('meus_alunos')), reverse('home'))

    def test_lista_em_andamento_permite_descartar(self):
        solto = criar_termo(self.responsavel, situacao=TermoConsentimento.RASCUNHO)
        self.client.force_login(self.mae)
        self.assertContains(self.client.get(reverse('cadastro_aluno')), f'data-excluir="{reverse("termo_descartar", args=(solto.pk,))}"')

    def test_analise_mostra_o_termo(self):
        self.assertContains(self.client.get(reverse('analisar_aluno_pendente', args=(self.pendente.pk,))), 'id="form-termo-final"')

    def test_guarda_o_termo_na_analise_e_aprova_depois(self):
        url = reverse('termo_detalhe', args=(self.termo.pk,))
        resposta = self.client.post(url, {'arquivo': assinado(self.termo, quem=DUAS), 'conferido': 'on'}, headers=FETCH)
        self.assertIn('ir', resposta.json())
        self.termo.refresh_from_db()
        self.assertEqual(self.termo.situacao, 'assinado')
        analise = self.client.get(reverse('analisar_aluno_pendente', args=(self.pendente.pk,)))
        self.assertContains(analise, 'data-situacao="assinado"')
        self.assertNotContains(analise, 'id="form-termo-final"')
        self.assertTrue(self.aprovar())

    def test_termo_ja_assinado_volta_para_correcao_so_antes_da_aprovacao(self):
        final = {'termo_final': assinado(self.termo, quem=DUAS), 'termo_conferido': 'on'}
        regras.concluir(self.termo, assinado(self.termo, quem=DUAS), self.escola, True)
        self.termo.refresh_from_db()
        arquivo = self.termo.arquivo_final
        with self.captureOnCommitCallbacks(execute=True):
            regras.devolver(self.termo, 'O nome mudou no cadastro.')
        self.termo.refresh_from_db()
        self.assertEqual((self.termo.situacao, self.termo.hash_final, self.termo.conferido_por), ('devolvido', '', None))
        self.assertFalse(arquivo.storage.exists(arquivo.name))
        TermoConsentimento.objects.filter(pk=self.termo.pk).update(situacao='enviado')
        self.assertTrue(self.aprovar(**final))
        with self.assertRaises(ValidationError):
            regras.devolver(self.termo, 'Tarde demais para devolver.')

    def test_nao_assina_termo_diferente_do_cadastro(self):
        Aluno.objects.filter(pk=self.pendente.pk).update(nome='Outro Nome')
        self.termo.refresh_from_db()
        with self.assertRaises(ValidationError):
            regras.concluir(self.termo, assinado(self.termo, quem=DUAS), self.escola, True)


class RevogacaoTests(Base):
    def test_responsavel_revoga_com_a_senha(self):
        aluno, termo = self.aluno()
        foto = aluno.foto_perfil
        self.client.force_login(self.mae)
        url = reverse('termo_revogar', args=(termo.pk,))
        self.client.post(url, {'senha': 'errada'})
        termo.refresh_from_db()
        self.assertEqual(termo.situacao, 'assinado')
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, {'senha': SENHA, 'motivo': 'Mudança'})
        termo.refresh_from_db()
        aluno.refresh_from_db()
        self.assertEqual((termo.situacao, termo.motivo_revogacao), ('revogado', 'Mudança'))
        self.assertIsNone(aluno.dados_faciais)
        self.assertFalse(aluno.foto_perfil)
        self.assertIsNotNone(aluno.deleted_at)
        self.assertFalse(foto.storage.exists(foto.name))
        notificacoes.sincronizar(self.escola)
        self.assertTrue(Notificacao.objects.filter(chave=f'revogacao:{termo.pk}').exists())
        # O documento continua disponível para quem o assinou.
        self.assertEqual(self.client.get(reverse('termo_detalhe', args=(termo.pk,))).status_code, 200)

    def test_instituicao_so_registra_pedido_com_comprovante(self):
        aluno, termo = self.aluno()
        self.client.force_login(self.escola)
        url, hoje = reverse('termo_revogar', args=(termo.pk,)), timezone.localdate().isoformat()
        futuro = (timezone.localdate() + timedelta(days=1)).isoformat()
        for ruim in ({}, {'canal': 'presencial', 'pedido_em': hoje}, {'canal': 'x', 'pedido_em': hoje, 'comprovante': pdf()},
                     {'canal': 'email', 'pedido_em': futuro, 'comprovante': pdf()}):
            self.client.post(url, ruim)
            termo.refresh_from_db()
            self.assertEqual(termo.situacao, 'assinado', ruim)
        self.client.post(url, {'canal': 'presencial', 'pedido_em': hoje, 'comprovante': pdf()})
        termo.refresh_from_db()
        self.assertEqual((termo.situacao, termo.canal_revogacao), ('revogado', 'presencial'))
        self.assertTrue(Notificacao.objects.filter(destinatario=self.mae, chave__startswith='revogacao').exists())

    def test_outra_familia_nao_revoga(self):
        _, termo = self.aluno()
        self.client.force_login(self.outro)
        self.assertEqual(self.client.post(reverse('termo_revogar', args=(termo.pk,)), {'senha': SENHA}).status_code, 404)

    def test_a_bordo_apaga_o_rosto_e_encerra_no_desembarque(self):
        aluno, termo = self.aluno()
        veiculo = Veiculo.objects.create(modelo='Ônibus', capacidade=10, placa='BOR1234', cor='Azul')
        rota = Rota.objects.create(veiculo=veiculo, motorista=self.motorista, ativa=True, inicio=timezone.now())
        Evento.objects.create(rota=rota, aluno=aluno, tipo='embarque', autorizado=True)
        self.assertFalse(regras.revogar(aluno, self.mae))
        aluno.refresh_from_db()
        self.assertIsNone(aluno.dados_faciais)
        self.assertIsNone(aluno.deleted_at)
        self.assertEqual(regras.concluir_revogacoes(), 0)

        url = reverse('desembarque_revogado', args=(aluno.pk,))
        self.client.force_login(self.mae)
        self.client.post(url)
        self.assertEqual(Evento.objects.count(), 1)
        self.client.force_login(self.motorista.usuario)
        self.assertContains(self.client.get(reverse('home')), 'Registrar desembarque')
        self.client.post(url)
        self.client.post(url)
        aluno.refresh_from_db()
        self.assertEqual(list(Evento.objects.order_by('pk').values_list('tipo', flat=True)), ['embarque', 'desembarque'])
        self.assertIsNotNone(aluno.deleted_at)


class RenovacaoTests(Base):
    def test_versao_nova_e_maioridade_pedem_outro_termo(self):
        aluno, termo = self.aluno()
        self.assertEqual(regras.motivo_renovacao(aluno), '')
        self.client.force_login(self.mae)
        self.client.post(reverse('termo_renovar', args=(aluno.pk,)))
        self.assertEqual(aluno.termos.count(), 1)

        with patch('alunos.termos.VERSAO_TERMO', '2.0'):
            notificacoes.sincronizar(self.mae)
            self.assertTrue(Notificacao.objects.filter(chave=f'termo-renovar:{termo.pk}').exists())
            self.client.post(reverse('termo_renovar', args=(aluno.pk,)))
        novo = aluno.termos.exclude(pk=termo.pk).get()
        regras.enviar_assinado(novo, assinado(novo), self.mae)
        self.assertEqual(notificacoes.termos_para_conferir().get(), novo)
        regras.concluir(novo, assinado(novo, quem=DUAS), self.escola, True)
        termo.refresh_from_db()
        self.assertEqual(termo.situacao, 'substituido')

        aluno.data_nascimento = date(2000, 1, 1)
        self.assertIn('18 anos', regras.motivo_renovacao(aluno, termo))

    def test_privacidade_e_copia_dos_dados(self):
        aluno, _ = self.aluno()
        self.client.force_login(self.mae)
        self.assertContains(self.client.get(reverse('privacidade_familia')), aluno.nome)
        copia = self.client.get(reverse('dados_do_aluno', args=(aluno.pk,)))
        self.assertTrue(copia.content.startswith(b'%PDF-'))
        self.client.force_login(self.outro)
        self.assertEqual(self.client.get(reverse('dados_do_aluno', args=(aluno.pk,))).status_code, 404)
        self.client.logout()
        self.assertContains(self.client.get(reverse('privacidade')), DADOS['privacidade_email'])


class RetencaoTests(Base):
    def test_elimina_cada_dado_no_seu_prazo(self):
        agora = timezone.now()
        excluido, termo = self.aluno()
        Aluno.objects.filter(pk=excluido.pk).update(deleted_at=agora)
        rascunho = criar_termo(self.responsavel, 'Abandonado', situacao=TermoConsentimento.RASCUNHO)
        regras.aplicar_retencao(agora)
        excluido.refresh_from_db()
        termo.refresh_from_db()
        self.assertIsNone(excluido.dados_faciais)
        self.assertEqual(termo.situacao, 'encerrado')
        self.assertTrue(TermoConsentimento.objects.filter(pk=rascunho.pk).exists())

        regras.aplicar_retencao(agora + timedelta(days=31))
        self.assertFalse(TermoConsentimento.objects.filter(pk=rascunho.pk).exists())
        self.assertTrue(Aluno.objects.filter(pk=excluido.pk).exists())
        regras.aplicar_retencao(agora + timedelta(days=366))
        self.assertFalse(Aluno.objects.filter(pk=excluido.pk).exists())
        self.assertTrue(TermoConsentimento.objects.filter(pk=termo.pk).exists())
        regras.aplicar_retencao(agora + timedelta(days=5 * 365 + 1))
        self.assertFalse(TermoConsentimento.objects.filter(pk=termo.pk).exists())

    def test_foto_do_cenario_ficticio_nao_e_apagada(self):
        with patch('alunos.termos.default_storage.delete') as apagar, self.captureOnCommitCallbacks(execute=True):
            regras.apagar_arquivos(['seed_cenario/perfis/a.png', 'perfil_alunos/b.png', ''])
        apagar.assert_called_once_with('perfil_alunos/b.png')

    def test_comando_de_demonstracao_e_idempotente_e_travado_no_uso_real(self):
        DadosInstituicao.objects.all().delete()
        Aluno.objects.create(nome='Antigo', data_nascimento=date(2018, 1, 1), responsavel=self.responsavel, is_aprovado=True, foto_perfil='x.png')
        with override_settings(TERMOS_DEMONSTRACAO=False), self.assertRaises(CommandError):
            call_command('gerar_termos_demo', '--confirmar-dados-ficticios', verbosity=0)
        for _ in range(2):
            call_command('gerar_termos_demo', '--confirmar-dados-ficticios', stdout=io.StringIO())
        termo = TermoConsentimento.objects.get()
        self.assertTrue(termo.demonstracao and termo.arquivo_final)
        self.assertEqual(termo.situacao, 'assinado')


    def test_demonstracao_funciona_mesmo_se_o_armazenamento_recusar_pdf(self):
        Aluno.objects.create(nome='Antigo', data_nascimento=date(2018, 1, 1), responsavel=self.responsavel, is_aprovado=True, foto_perfil='x.png')
        with patch('django.core.files.storage.FileSystemStorage._save', side_effect=RuntimeError('InvalidMimeType')):
            call_command('gerar_termos_demo', '--confirmar-dados-ficticios', stdout=io.StringIO(), stderr=io.StringIO())
        termo = TermoConsentimento.objects.get()
        self.assertFalse(termo.arquivo_final)
        self.assertEqual((termo.situacao, termo.vinculo, termo.documento), ('assinado', 'pai', 'final'))
        self.client.force_login(self.mae)
        resposta = self.client.get(reverse('termo_arquivo', args=(termo.pk, 'final')), {'baixar': '1'})
        self.assertTrue(resposta.content.startswith(b'%PDF-'))
        self.assertIn('attachment', resposta['Content-Disposition'])
        # Com o armazenamento de volta, o arquivo é guardado no mesmo termo.
        call_command('gerar_termos_demo', '--confirmar-dados-ficticios', stdout=io.StringIO())
        self.assertTrue(TermoConsentimento.objects.get().arquivo_final)


class EtapasTests(Base):
    """Cadastro sem trocar de tela: cada etapa responde em JSON e nada se perde num erro."""

    DADOS_ALUNO = {'nome': 'Ana Souza', 'data_nascimento': '10/05/2018', 'vinculo': 'mae'}

    def setUp(self):
        self.client.force_login(self.mae)
        self.url = reverse('cadastro_aluno')

    def iniciar(self, **extras):
        return self.client.post(self.url, {**self.DADOS_ALUNO, **extras}, headers=FETCH)

    def enviar(self, termo, arquivo, **extras):
        resposta = self.client.post(reverse('termo_detalhe', args=(termo.pk,)), {'arquivo': arquivo, **extras}, headers=FETCH)
        termo.refresh_from_db()
        return resposta

    def test_erro_volta_em_json_sem_deixar_mensagem_para_depois(self):
        resposta = self.iniciar(nome='A')
        self.assertEqual(resposta.status_code, 400)
        self.assertIn('2 e 100', resposta.json()['erro'])
        self.assertNotContains(self.client.get(self.url), '2 e 100 caracteres')

    def test_editar_a_primeira_etapa_refaz_o_termo_so_se_algo_mudou(self):
        termo = TermoConsentimento.objects.get(pk=self.iniciar().json()['termo'])
        codigo = termo.codigo
        # Sem arquivo enviado, muda direto e continua sendo o mesmo cadastro.
        self.assertEqual(self.iniciar(termo=termo.pk, nome='Ana Lima').status_code, 200)
        termo.refresh_from_db()
        self.assertEqual((termo.aluno_nome, TermoConsentimento.objects.count()), ('Ana Lima', 1))
        self.assertNotEqual(termo.codigo, codigo)

        self.assertEqual(self.enviar(termo, assinado(termo)).json()['liberada'], 3)
        # Nada mudou: o documento continua valendo.
        self.assertEqual(self.iniciar(termo=termo.pk, nome='Ana Lima').json()['liberada'], 3)
        resposta = self.iniciar(termo=termo.pk, nome='Ana Costa')
        self.assertEqual(resposta.status_code, 409)
        self.assertIn('confirmar', resposta.json())
        termo.refresh_from_db()
        self.assertEqual((termo.aluno_nome, termo.situacao), ('Ana Lima', 'enviado'))
        self.assertEqual(self.iniciar(termo=termo.pk, nome='Ana Costa', confirmar='1').json()['liberada'], 2)
        termo.refresh_from_db()
        self.assertEqual((termo.aluno_nome, termo.situacao, bool(termo.arquivo_responsavel)), ('Ana Costa', 'rascunho', False))

    def test_ninguem_mexe_no_cadastro_de_outra_familia(self):
        termo = criar_termo(self.outro_responsavel, situacao=TermoConsentimento.RASCUNHO)
        self.assertEqual(self.iniciar(termo=termo.pk).status_code, 404)
        self.assertEqual(self.client.get(self.url, {'termo': termo.pk}).status_code, 404)

    def test_documento_que_nao_e_o_termo_e_recusado_mesmo_assinado(self):
        termo = TermoConsentimento.objects.get(pk=self.iniciar().json()['termo'])
        outro = criar_termo(self.responsavel, 'Outra Criança', situacao=TermoConsentimento.RASCUNHO)
        for arquivo in (
            SimpleUploadedFile('outro.pdf', assinar_pdf(gerar_termo(outro, self.dados))), assinado(outro), pdf(),
            SimpleUploadedFile('a.exe', b'MZ'), png('foto.jpg'),
        ):
            resposta = self.enviar(termo, arquivo)
            self.assertEqual((resposta.status_code, termo.situacao), (400, 'rascunho'), arquivo.name)
        # Foto do papel não dá para ler: passa e fica marcada para a instituição conferir.
        self.assertEqual(self.enviar(termo, png('foto.png')).status_code, 200)
        self.assertFalse(termo.leitura_confere)
        # A família ainda pode trocar o arquivo enviado.
        self.assertEqual(self.enviar(termo, assinado(termo)).status_code, 200)
        self.assertTrue(termo.leitura_confere)

    def test_termo_com_dados_trocados_e_recusado(self):
        termo = TermoConsentimento.objects.get(pk=self.iniciar().json()['termo'])
        copia = TermoConsentimento.objects.get(pk=termo.pk)
        copia.aluno_nome = 'Nome Trocado'
        falso = SimpleUploadedFile('t.pdf', gerar_termo(copia, self.dados, ficticias=('responsavel',)))
        resposta = self.enviar(termo, falso)
        self.assertIn('diferentes do termo', resposta.json()['erro'])

    def test_armazenamento_fora_do_ar_vira_aviso_e_nao_erro_500(self):
        termo = TermoConsentimento.objects.get(pk=self.iniciar().json()['termo'])
        arquivo = assinado(termo)
        with patch('django.core.files.storage.FileSystemStorage._save', side_effect=RuntimeError('InvalidMimeType')), self.assertLogs('alunos.termos', 'ERROR'):
            resposta = self.enviar(termo, arquivo)
        self.assertEqual((resposta.status_code, termo.situacao), (400, 'rascunho'))
        self.assertIn('Não foi possível guardar', resposta.json()['erro'])

    def test_termo_descartado_no_meio_do_envio_vira_aviso(self):
        termo = TermoConsentimento.objects.get(pk=self.iniciar().json()['termo'])
        arquivo = assinado(termo)
        TermoConsentimento.objects.all().delete()
        with self.assertRaisesMessage(ValidationError, 'foi descartado'):
            regras.enviar_assinado(termo, arquivo, self.mae)

    def test_cadastros_em_andamento_ficam_recolhidos_e_limitados(self):
        for n in range(4):
            criar_termo(self.responsavel, f'Aluno {n}', situacao=TermoConsentimento.RASCUNHO)
        criar_termo(self.outro_responsavel, 'De Outra Família', situacao=TermoConsentimento.RASCUNHO)
        with patch('alunos.views_termos.LIMITE_ANDAMENTO', 3):
            resposta = self.client.get(self.url)
        self.assertEqual((resposta.context['total_andamento'], len(resposta.context['em_andamento'])), (4, 3))
        self.assertContains(resposta, '<details id="em-andamento" class=')
        self.assertContains(resposta, 'Mostrando os 3 mais recentes')
        self.assertNotContains(resposta, 'De Outra Família')

    def test_exemplo_assinado_so_existe_na_demonstracao(self):
        termo = TermoConsentimento.objects.get(pk=self.iniciar().json()['termo'])
        url = reverse('termo_arquivo', args=(termo.pk, 'exemplo'))
        exemplo = self.client.get(url)
        self.assertEqual(self.enviar(termo, SimpleUploadedFile('t.pdf', exemplo.content)).status_code, 200)
        with override_settings(TERMOS_DEMONSTRACAO=False):
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_termo_do_aluno_aparece_para_a_instituicao_e_a_familia(self):
        aluno, termo = self.aluno()
        termo.arquivo_final.save('t.pdf', ContentFile(b'%PDF-x'))
        documento = reverse('termo_arquivo', args=(termo.pk, 'final'))
        self.assertContains(self.client.get(reverse('editar_aluno_responsavel', args=(aluno.pk,))), documento)
        self.assertContains(self.client.get(reverse('privacidade_familia')), documento)
        self.client.force_login(self.escola)
        dados = self.client.get(reverse('api_usuario_detalhe', args=('aluno', aluno.pk))).json()['termo']
        self.assertEqual((dados['documento'], dados['vinculo']), (documento, 'Mãe'))


class InstituicaoTests(Base):
    def setUp(self):
        self.client.force_login(self.escola)
        self.url = reverse('instituicao')

    def test_salva_dados_nome_e_logo(self):
        resposta = self.client.post(self.url, {**DADOS, 'nome': 'Escola Nova', 'cnpj': '11.222.333/0001-81', 'logo': png()})
        self.assertRedirects(resposta, self.url)
        dados = DadosInstituicao.atual()
        self.assertEqual((dados.nome, LocalEscola.atual().nome, dados.cnpj), ('Escola Nova', 'Escola Nova', '11222333000181'))
        self.assertLessEqual(max(Image.open(dados.logo).size), 600)
        previa = self.client.get(reverse('previa_termo'))
        self.assertEqual(previa['Content-Type'], 'application/pdf')

    def test_recusa_dados_invalidos_e_mantem_o_digitado(self):
        base = {**DADOS, 'nome': 'Escola'}
        for ruim in ({'cnpj': '11.111.111/1111-11'}, {'uf': 'XX'}, {'email': 'nada'}, {'telefone': '123'}, {'razao_social': ''},
                     {'nome': ''}, {'logo': png('logo.jpg', 'JPEG')}, {'logo': png('logo.png', 'JPEG')}, {'razao_social': 'x' * 151}):
            self.assertEqual(self.client.post(self.url, {**base, **ruim}).status_code, 400, ruim)
        self.assertEqual(DadosInstituicao.atual().razao_social, DADOS['razao_social'])
        self.assertContains(self.client.post(self.url, {**base, 'uf': 'XX', 'cidade': 'Goiânia'}), 'Goiânia', status_code=400)

    def test_lista_de_termos_filtra_e_so_a_instituicao_acessa(self):
        self.aluno()
        criar_termo(self.responsavel, 'Beatriz', situacao=TermoConsentimento.RASCUNHO)
        url = reverse('termos_instituicao')
        self.assertContains(self.client.get(url, {'q': 'beat'}), 'Beatriz')
        self.assertNotContains(self.client.get(url, {'situacao': 'assinado'}), 'Beatriz')
        self.client.force_login(self.mae)
        for rota in (url, self.url, reverse('previa_termo')):
            self.assertRedirects(self.client.get(rota), reverse('home'))

    def test_termo_e_reproduzivel_e_leva_a_faixa_de_demonstracao(self):
        termo = criar_termo(self.responsavel, situacao=TermoConsentimento.RASCUNHO)
        self.assertEqual(gerar_termo(termo, self.dados), gerar_termo(termo, self.dados))
        self.assertIn(b'/Count 1', gerar_termo(termo, self.dados))
        self.assertNotEqual(gerar_termo(termo, self.dados, demonstracao=False), gerar_termo(termo, self.dados, demonstracao=True))
