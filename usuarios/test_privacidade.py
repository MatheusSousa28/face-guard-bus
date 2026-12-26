import io
from datetime import timedelta

from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from alunos.models import Aluno, TermoConsentimento
from alunos.test_termos import SENHA, Base
from alunos.testes_apoio import criar_termo
from transporte.models import Localizacao, ProgramacaoTransporte, Rota, RotaPlanejada, Veiculo
from usuarios import privacidade
from usuarios.models import Instituicao, Motorista, Notificacao, RegistroAuditoria, Responsavel, Usuario


class CienciaTests(Base):
    def entrar(self, usuario):
        return self.client.post(reverse('login'), {'email': usuario.email, 'senha': SENHA})

    def test_primeiro_acesso_de_cada_perfil_pede_a_leitura(self):
        aviso = reverse('ciencia_aviso')
        for usuario, texto in ((self.motorista.usuario, 'só durante a viagem'), (self.mae, 'termo próprio'), (self.escola, 'transporte escolar')):
            self.entrar(usuario)
            for rota in ('home', 'editar_perfil', 'meus_dados'):
                self.assertRedirects(self.client.get(reverse(rota)), aviso)
            self.assertRedirects(self.client.post(reverse('editar_perfil'), {'first_name': 'Xx'}), aviso)
            self.assertContains(self.client.get(aviso), texto)
            self.assertEqual(self.client.get(reverse('privacidade')).status_code, 200)

            self.client.post(aviso)
            usuario.refresh_from_db()
            self.assertEqual(usuario.ciencia_aviso_versao, '')
            self.assertEqual(self.client.post(aviso, {'ciencia': 'on'}).url, reverse('home'))
            usuario.refresh_from_db()
            self.assertEqual(usuario.ciencia_aviso_versao, privacidade.VERSAO_AVISO)
            self.assertIsNotNone(usuario.ciencia_aviso_em)
            self.assertEqual(self.client.get(reverse('home')).status_code, 200)
            self.client.post(reverse('logout'))

        # Quem já confirmou não vê de novo, até o aviso mudar.
        self.entrar(self.mae)
        self.assertEqual(self.client.get(reverse('home')).status_code, 200)
        self.client.post(reverse('logout'))
        Usuario.objects.filter(pk=self.mae.pk).update(ciencia_aviso_versao='0.9')
        self.entrar(self.mae)
        self.assertContains(self.client.get(aviso), 'O aviso de privacidade mudou')

    def test_sessao_em_andamento_nao_e_interrompida(self):
        self.client.force_login(self.motorista.usuario)
        self.assertEqual(self.client.get(reverse('home')).status_code, 200)

    def test_cadastro_do_responsavel_exige_e_registra_a_leitura(self):
        def enviar(**extras):
            imagem = io.BytesIO()
            Image.new('RGB', (50, 50), 'navy').save(imagem, 'PNG')
            return self.client.post(reverse('cadastro'), {
                'first_name': 'Nina', 'last_name': 'Reis', 'email': 'nina@test.local', 'cpf': '52998224725', 'senha': SENHA,
                'confirmar_senha': SENHA, 'foto_perfil': SimpleUploadedFile('a.png', imagem.getvalue(), 'image/png'), **extras,
            })
        self.assertContains(enviar(), 'Confirme que leu o aviso')
        self.assertFalse(Usuario.objects.filter(email='nina@test.local').exists())
        self.assertRedirects(enviar(ciencia='on'), reverse('login'))
        self.assertFalse(privacidade.precisa_confirmar(Usuario.objects.get(email='nina@test.local')))


class MeusDadosTests(Base):
    def test_cada_perfil_baixa_os_proprios_dados(self):
        self.aluno()
        rota = Rota.objects.create(motorista=self.motorista, inicio=timezone.now())
        Localizacao.objects.create(rota=rota, latitude='-15.8', longitude='-47.9')
        for usuario in (self.mae, self.motorista.usuario, self.escola):
            self.client.force_login(usuario)
            resposta = self.client.get(reverse('meus_dados'))
            self.assertTrue(resposta.content.startswith(b'%PDF-'))
            self.assertTrue(RegistroAuditoria.objects.filter(usuario=usuario, acao='Baixou os próprios dados').exists())
            self.assertContains(self.client.get(reverse('editar_perfil')), reverse('meus_dados'))
        self.client.logout()
        self.assertEqual(self.client.get(reverse('meus_dados')).status_code, 302)


class EliminacaoTests(Base):
    def excluir(self, perfil, dias):
        perfil.deleted_at = timezone.now() - timedelta(days=dias)
        perfil.foto_perfil.save('foto.png', ContentFile(b'x'))
        return perfil.foto_perfil

    def test_conta_vencida_some_com_a_foto_e_os_rastros(self):
        foto = self.excluir(self.outro_responsavel, 366)
        recente = self.excluir(self.motorista, 300)
        RegistroAuditoria.objects.create(usuario=self.outro, usuario_email=self.outro.email, acao='Entrou', caminho='/', metodo='POST', status_code=200, ip='10.0.0.1', user_agent='x')
        with self.captureOnCommitCallbacks(execute=True):
            call_command('aplicar_retencao', stdout=io.StringIO())
        self.assertFalse(Usuario.objects.filter(pk=self.outro.pk).exists())
        self.assertFalse(foto.storage.exists(foto.name))
        self.assertTrue(recente.storage.exists(recente.name))
        registro = RegistroAuditoria.objects.get(acao='Entrou')
        self.assertEqual((registro.usuario_email, registro.ip, registro.user_agent), ('', None, ''))

    def test_responsavel_com_aluno_ou_termo_espera_o_prazo_deles(self):
        aluno, termo = self.aluno()
        foto = self.excluir(self.responsavel, 400)
        with self.captureOnCommitCallbacks(execute=True):
            privacidade.eliminar_perfis_vencidos()
        self.assertTrue(Aluno.objects.filter(pk=aluno.pk).exists())
        self.assertTrue(Responsavel.objects.filter(pk=self.responsavel.pk).exists())
        self.assertFalse(foto.storage.exists(foto.name))
        aluno.delete()
        privacidade.eliminar_perfis_vencidos()
        self.assertTrue(Responsavel.objects.filter(pk=self.responsavel.pk).exists())
        TermoConsentimento.objects.all().delete()
        privacidade.eliminar_perfis_vencidos()
        self.assertFalse(Usuario.objects.filter(pk=self.mae.pk).exists())

    def test_quem_conferiu_um_termo_continua_identificavel(self):
        termo = criar_termo(self.responsavel, conferido_por=self.escola)
        self.excluir(self.escola.instituicao, 400)
        privacidade.eliminar_perfis_vencidos()
        termo.refresh_from_db()
        self.assertEqual(termo.conferido_por, self.escola)
        termo.delete()
        privacidade.eliminar_perfis_vencidos()
        self.assertFalse(Instituicao.objects.filter(usuario_id=self.escola.pk).exists())

    def test_motorista_com_programacao_e_anonimizado_e_nao_volta(self):
        veiculo = Veiculo.objects.create(modelo='Ônibus', capacidade=10, placa='ANO1234', cor='Azul')
        ProgramacaoTransporte.objects.create(
            veiculo=veiculo, rota=RotaPlanejada.objects.create(nome='Linha', sentido='ida'), motorista=self.motorista, turno='manha',
            horario_saida='07:00', duracao_minutos=40, dias_semana=[0],
        )
        email = self.motorista.usuario.email
        self.excluir(self.motorista, 366)
        Notificacao.objects.create(chave='x', publico='motorista', destinatario=self.motorista.usuario, categoria='viagens', nivel='critico', titulo='t', criada_em=timezone.now())
        for _ in range(2):
            privacidade.eliminar_perfis_vencidos()
        motorista = Motorista.objects.select_related('usuario').get(pk=self.motorista.pk)
        self.assertEqual(motorista.usuario.get_full_name(), 'Motorista removido')
        self.assertNotEqual(motorista.cpf, '11122233366')
        self.assertFalse(motorista.foto_perfil)
        self.assertFalse(Usuario.objects.filter(email=email).exists())
        self.assertFalse(Notificacao.objects.filter(chave='x').exists())
        self.client.force_login(self.escola)
        self.assertEqual(self.client.get(reverse('api_usuarios', args=('motorista',)), {'deleted': '1'}).json()['total'], 0)
        self.assertEqual(self.client.post(reverse('api_restaurar_usuario', args=('motorista', motorista.pk))).status_code, 409)

    def test_reprovar_so_vale_para_pendente_e_apaga_a_foto(self):
        self.client.force_login(self.escola)
        url = reverse('reprovar_cadastro', args=('responsavel', self.outro_responsavel.pk))
        self.assertEqual(self.client.post(url).status_code, 404)
        Usuario.objects.filter(pk=self.outro.pk).update(is_aprovado=False)
        self.outro_responsavel.foto_perfil.save('foto.png', ContentFile(b'x'))
        foto = self.outro_responsavel.foto_perfil
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url)
        self.assertFalse(Usuario.objects.filter(pk=self.outro.pk).exists())
        self.assertFalse(foto.storage.exists(foto.name))
