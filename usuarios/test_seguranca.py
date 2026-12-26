"""Validações do servidor, freio de tentativas e barreiras de acesso, sem depender da tela."""

import os
import subprocess
import sys
from io import BytesIO

from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import Client, SimpleTestCase, TestCase
from django.urls import get_resolver, reverse

from PIL import Image

from core.imagens import erro_foto, formato_da_imagem
from usuarios import tentativas
from usuarios.models import Instituicao, Motorista, Responsavel, Usuario
from usuarios.validacao import cpf_valido, erro_cpf, nome_valido, senha_valida

SENHA = 'SenhaForte123!'


def conta(nome, **extra):
    email = f'{nome}@test.local'
    return Usuario.objects.create_user(
        username=email, email=email, password=SENHA, first_name='Pessoa', last_name='Teste', is_aprovado=True, **extra,
    )


class ValidacaoTests(SimpleTestCase):
    def test_cpf_confere_os_digitos_verificadores(self):
        for cpf in ('52998224725', '11144477735', '12345678909'):
            self.assertTrue(cpf_valido(cpf), cpf)
        for cpf in ('', '1', '11111111111', '00000000000', '52998224724', '12345678901', '5299822472a', '٥٢٩٩٨٢٢٤٧٢٥'):
            self.assertFalse(cpf_valido(cpf), cpf)

    def test_nome_aceita_acentos_e_recusa_numeros_e_codigo(self):
        for nome in ('Ana', 'João d’Ávila', "Maria O'Neil", 'Ana-Clara', 'José P. Silva'):
            self.assertTrue(nome_valido(nome), nome)
        for nome in ('', 'A', 'Ana2', '<b>Ana</b>', 'Ana;--', 'A' * 151):
            self.assertFalse(nome_valido(nome), nome)
        self.assertTrue(nome_valido('Aluno 01', atual='Aluno 01'))

    def test_senha_exige_todos_os_tipos_e_tem_tamanho_maximo(self):
        self.assertTrue(senha_valida(SENHA))
        for senha in ('', 'Curta1!', 'semmaiuscula1!', 'SEMMINUSCULA1!', 'SemNumero!!', 'SemSimbolo12', 'Aa1!' * 33):
            self.assertFalse(senha_valida(senha), senha)


class CadastroPeloServidorTests(TestCase):
    """O mesmo envio que a tela barraria, feito direto ao servidor."""

    def test_cpf_da_conta_continua_aceito_mas_um_novo_precisa_ser_valido(self):
        antigo = Responsavel.objects.create(usuario=conta('antigo'), cpf='12345678901')
        self.assertIsNone(erro_cpf('12345678901', Responsavel, antigo))
        self.assertIn('válido', erro_cpf('12345678902', Responsavel, antigo))
        self.assertIn('já está cadastrado', erro_cpf('52998224725', Responsavel, antigo)
                      if Responsavel.objects.create(usuario=conta('outro'), cpf='52998224725') else '')

    def test_cadastro_recusa_nome_e_cpf_invalidos(self):
        base = {'first_name': 'Nina', 'last_name': 'Reis', 'email': 'nina@test.local', 'cpf': '52998224725',
                'senha': SENHA, 'confirmar_senha': SENHA, 'ciencia': 'on'}
        for campo, valor, aviso in (('cpf', '11111111111', 'CPF válido'), ('first_name', 'Nina<script>', 'só com letras')):
            resposta = self.client.post(reverse('cadastro'), {**base, campo: valor})
            self.assertContains(resposta, aviso)
        self.assertFalse(Usuario.objects.filter(email='nina@test.local').exists())


class TentativasDeAcessoTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.usuario = conta('ana')

    def entrar(self, email, senha):
        return self.client.post(reverse('login'), {'email': email, 'senha': senha})

    def test_muitos_erros_pausam_a_conta_ate_com_a_senha_certa(self):
        for _ in range(tentativas.LIMITE):
            self.assertEqual(self.entrar('ana@test.local', 'errada').status_code, 200)
        resposta = self.entrar('ANA@test.local', SENHA)
        self.assertEqual(resposta.status_code, 429)
        self.assertContains(resposta, 'Muitas tentativas', status_code=429)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_acesso_certo_zera_a_contagem_e_outra_conta_nao_e_afetada(self):
        conta('bia')
        for _ in range(tentativas.LIMITE - 1):
            self.entrar('ana@test.local', 'errada')
        self.assertRedirects(self.entrar('ana@test.local', SENHA), reverse('home'), fetch_redirect_response=False)
        self.assertFalse(tentativas.bloqueado('ana@test.local'))
        for _ in range(tentativas.LIMITE):
            tentativas.registrar_erro('ana@test.local')
        self.assertFalse(tentativas.bloqueado('bia@test.local'))

    def test_email_que_nao_existe_recebe_a_mesma_resposta(self):
        existe, nao_existe = self.entrar('ana@test.local', 'errada'), self.entrar('ninguem@test.local', 'errada')
        self.assertEqual(existe.status_code, nao_existe.status_code)
        for resposta in (existe, nao_existe):
            self.assertContains(resposta, 'Email ou senha incorretos.')


def rotas():
    """Todas as rotas do sistema, com valores de exemplo, fora o admin."""
    exemplo = {'tipo': 'aluno', 'qual': 'modelo'}
    vistas = {}
    for grupo in get_resolver().url_patterns:
        for rota in getattr(grupo, 'url_patterns', [grupo]):
            if getattr(rota, 'name', None) and getattr(grupo, 'app_name', None) != 'admin':
                argumentos = {nome: exemplo.get(nome, 999999) for nome in rota.pattern.converters}
                vistas[rota.name] = reverse(rota.name, kwargs=argumentos)
    return vistas


PUBLICAS = {'login', 'cadastro', 'privacidade', 'raiz'}


class BarreirasDeAcessoTests(TestCase):
    """Varre todas as rotas: uma rota nova sem proteção faz o teste falhar."""

    @classmethod
    def setUpTestData(cls):
        cls.escola, cls.motorista, cls.familia = conta('escola'), conta('motorista'), conta('familia')
        Instituicao.objects.create(usuario=cls.escola)
        Motorista.objects.create(usuario=cls.motorista, cpf='11144477735')
        Responsavel.objects.create(usuario=cls.familia, cpf='52998224725')

    def test_sem_entrar_so_as_telas_publicas_abrem(self):
        encontradas = rotas()
        self.assertGreater(len(encontradas), 70)
        for nome, url in encontradas.items():
            if nome in PUBLICAS:
                continue
            for metodo in ('get', 'post'):
                resposta = getattr(self.client, metodo)(url)
                self.assertEqual(resposta.status_code, 302, f'{metodo} {nome}')
                self.assertIn('/login/', resposta['Location'], nome)

    def test_nenhuma_rota_da_erro_interno_para_nenhum_perfil(self):
        for usuario in (self.escola, self.motorista, self.familia):
            for nome, url in rotas().items():
                if nome == 'logout':
                    continue
                self.client.force_login(usuario)
                for metodo in ('get', 'post'):
                    codigo = getattr(self.client, metodo)(url).status_code
                    self.assertLess(codigo, 500, f'{usuario.email} {metodo} {nome}')

    def test_gestao_e_so_da_instituicao(self):
        for usuario in (self.motorista, self.familia):
            self.client.force_login(usuario)
            for nome, url in rotas().items():
                if '/painel/' in url:
                    codigo = self.client.get(url).status_code
                    self.assertIn(codigo, (302, 403, 404, 405), f'{usuario.email} {nome}')

    def test_envio_sem_token_e_recusado(self):
        cliente = Client(enforce_csrf_checks=True)
        self.assertEqual(cliente.post(reverse('login'), {'email': 'escola@test.local', 'senha': SENHA}).status_code, 403)
        cliente.force_login(self.escola)
        for nome, url in rotas().items():
            if nome not in PUBLICAS:
                self.assertEqual(cliente.post(url).status_code, 403, nome)


class ConfiguracaoDeProducaoTests(SimpleTestCase):
    def ler(self, **ambiente):
        codigo = ('from django.conf import settings as s; '
                  'print(s.DEBUG, s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE, s.SECURE_HSTS_SECONDS > 0, s.SECRET_KEY)')
        base = {k: v for k, v in os.environ.items() if k not in ('DJANGO_SECRET_KEY', 'SUPABASE_URL')}
        saida = subprocess.run(
            [sys.executable, '-c', codigo], cwd=settings.BASE_DIR, capture_output=True, text=True, check=True,
            env={**base, 'DJANGO_SETTINGS_MODULE': 'core.settings', 'AMBIENTE_PRODUCAO': 'True', **ambiente},
        )
        return saida.stdout.split()

    def test_no_ar_sem_depuracao_com_cookies_seguros_e_sem_a_chave_do_codigo(self):
        *opcoes, chave = self.ler()
        self.assertEqual(opcoes, ['False', 'True', 'True', 'True'])
        self.assertNotIn('insecure', chave)
        self.assertGreater(len(chave), 50)
        self.assertEqual(self.ler(DJANGO_SECRET_KEY='chave-do-servidor')[-1], 'chave-do-servidor')


class FormatoDaImagemTests(SimpleTestCase):
    def gerar(self, formato, **opcoes):
        saida = BytesIO()
        Image.new('RGB', (40, 40), 'navy').save(saida, format=formato, **opcoes)
        return ContentFile(saida.getvalue(), name='foto.jpg')

    def test_aceita_png_e_jpeg_inclusive_o_jpeg_multiplo_dos_celulares(self):
        self.assertEqual(formato_da_imagem(self.gerar('PNG')), 'PNG')
        self.assertEqual(formato_da_imagem(self.gerar('JPEG')), 'JPEG')
        celular = self.gerar('MPO', save_all=True, append_images=[Image.new('RGB', (40, 40), 'red')])
        self.assertEqual(Image.open(celular).format, 'MPO')
        self.assertEqual(formato_da_imagem(celular), 'JPEG')
        self.assertIsNone(erro_foto(celular))

    def test_recusa_outros_formatos_e_arquivos_quebrados(self):
        for formato in ('GIF', 'BMP', 'TIFF'):
            self.assertIsNone(formato_da_imagem(self.gerar(formato)), formato)
        self.assertIsNone(formato_da_imagem(ContentFile(b'texto', name='foto.png')))
