import io
import base64
import json
import re
import tempfile
from datetime import timedelta
from urllib.parse import urlencode
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from alunos.models import Aluno, TermoConsentimento
from alunos.testes_apoio import criar_termo
from monitoramento.models import Evento
from transporte.models import (
    ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada, Veiculo,
)
from usuarios.models import Instituicao, Motorista, Notificacao, Responsavel, RegistroAuditoria


Usuario = get_user_model()


class FluxosCadastroTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media_temporaria = tempfile.TemporaryDirectory()
        cls.config_media = override_settings(MEDIA_ROOT=cls.media_temporaria.name)
        cls.config_media.enable()

    @classmethod
    def tearDownClass(cls):
        cls.config_media.disable()
        cls.media_temporaria.cleanup()
        super().tearDownClass()

    @classmethod
    def setUpTestData(cls):
        cls.instituicao_usuario = Usuario.objects.create_user(
            username='instituicao@test.local', email='instituicao@test.local',
            password='SenhaForte123!', first_name='Escola', last_name='Teste', is_aprovado=True,
        )
        cls.instituicao = Instituicao.objects.create(usuario=cls.instituicao_usuario)
        cls.responsavel_usuario = Usuario.objects.create_user(
            username='responsavel@test.local', email='responsavel@test.local',
            password='SenhaForte123!', first_name='Responsável', last_name='Teste', is_aprovado=True,
        )
        cls.responsavel = Responsavel.objects.create(
            usuario=cls.responsavel_usuario, cpf='12345678901', foto_perfil='fotos/responsavel.png',
        )

    def imagem_png(self, nome='foto.png'):
        buffer = io.BytesIO()
        Image.new('RGB', (32, 32), color='blue').save(buffer, format='PNG')
        return SimpleUploadedFile(nome, buffer.getvalue(), content_type='image/png')

    def test_cadastro_exibe_requisitos_de_senha_para_validacao_dinamica(self):
        response = self.client.get(reverse('cadastro'))

        self.assertEqual(response.status_code, 200)
        for regra in ('length', 'lowercase', 'uppercase', 'number', 'symbol'):
            self.assertContains(response, f'data-password-rule="{regra}"')
        self.assertContains(response, 'updatePasswordRules')
        self.assertContains(response, 'A senha precisa ter:')
        self.assertContains(response, 'Uma letra maiúscula')
        self.assertContains(response, 'i-check-circle')

    def test_responsavel_cadastrado_fica_pendente_e_senha_tem_hash(self):
        response = self.client.post(reverse('cadastro'), {
            'first_name': 'Ana', 'last_name': 'Silva', 'email': ' ANA@example.test ',
            'cpf': '123.456.789-02', 'senha': 'SenhaForte123!',
            'confirmar_senha': 'SenhaForte123!', 'foto_perfil': self.imagem_png(), 'ciencia': 'on',
        })

        self.assertRedirects(response, reverse('login'))
        usuario = Usuario.objects.get(email='ana@example.test')
        self.assertFalse(usuario.is_aprovado)
        self.assertTrue(usuario.check_password('SenhaForte123!'))
        self.assertTrue(Responsavel.objects.filter(usuario=usuario).exists())

    def test_cadastro_de_responsavel_exige_foto(self):
        response = self.client.post(reverse('cadastro'), {
            'first_name': 'Ana', 'last_name': 'Silva', 'email': 'ana@example.test',
            'cpf': '12345678902', 'senha': 'SenhaForte123!', 'confirmar_senha': 'SenhaForte123!',
        })

        self.assertContains(response, 'A foto de perfil é obrigatória.')
        self.assertFalse(Usuario.objects.filter(email='ana@example.test').exists())

    def test_cadastro_usa_cor_padrao_quando_cor_for_invalida(self):
        self.client.post(reverse('cadastro'), {
            'first_name': 'Bea', 'last_name': 'Lima', 'email': 'bea@example.test',
            'cpf': '12345678912', 'senha': 'SenhaForte123!',
            'confirmar_senha': 'SenhaForte123!', 'cor_avatar': 'red; background: url(x)',
            'foto_perfil': self.imagem_png(), 'ciencia': 'on',
        })

        responsavel = Responsavel.objects.get(usuario__email='bea@example.test')
        self.assertEqual(responsavel.cor_avatar, '#1d4ed8')

    def test_instituicao_cadastra_motorista_pelo_painel_de_usuarios(self):
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(reverse('api_usuarios', kwargs={'tipo': 'motorista'}), {
            'first_name': 'João', 'last_name': 'Motorista', 'email': 'joao@example.test',
            'cpf': '12345678903', 'senha': 'SenhaForte123!',
            'foto_perfil': self.imagem_png('motorista.png'),
        })

        self.assertEqual(response.status_code, 201, response.content)
        motorista = Motorista.objects.get(usuario__email='joao@example.test')
        self.assertTrue(motorista.usuario.is_aprovado)
        self.assertTrue(motorista.usuario.check_password('SenhaForte123!'))

    def test_responsavel_nao_pode_criar_motorista_pela_api_institucional(self):
        self.client.force_login(self.responsavel_usuario)

        response = self.client.post(reverse('api_usuarios', kwargs={'tipo': 'motorista'}), {
            'first_name': 'João', 'last_name': 'Motorista', 'email': 'joao@example.test',
            'cpf': '12345678903', 'senha': 'SenhaForte123!',
            'foto_perfil': self.imagem_png('motorista.png'),
        })

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Motorista.objects.filter(usuario__email='joao@example.test').exists())

    def test_logout_encerra_sessao_para_permitir_troca_de_perfil(self):
        self.client.force_login(self.responsavel_usuario)

        response = self.client.post(reverse('logout'))

        self.assertRedirects(response, reverse('login') + '?logout=1')
        self.assertNotIn('_auth_user_id', self.client.session)
        login_response = self.client.get(reverse('login'), {'logout': '1'})
        self.assertNotContains(login_response, 'Sessão encerrada.')
        self.assertRedirects(
            self.client.get(reverse('home')),
            reverse('login') + '?' + urlencode({'next': reverse('home')}),
        )

    def test_tela_login_apos_logout_mantem_botao_entrar_ativo(self):
        response = self.client.get(reverse('login'), {'logout': '1'})

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '<button type="submit" disabled')
        self.assertContains(response, 'voltouDoSair')

    def test_login_nao_diferencia_maiusculas_no_email(self):
        response = self.client.post(reverse('login'), {
            'email': self.responsavel_usuario.email.upper(), 'senha': 'SenhaForte123!',
        })

        self.assertEqual(int(self.client.session['_auth_user_id']), self.responsavel_usuario.pk)
        self.assertEqual(response.status_code, 302)

    def test_usuario_edita_perfil_e_retorna_para_inicio(self):
        self.client.force_login(self.responsavel_usuario)

        response = self.client.post(reverse('editar_perfil'), {
            'first_name': 'Rita', 'last_name': 'Silva', 'email': 'rita@example.test',
            'cpf': '123.456.789-11', 'cor_avatar': '#6d28d9',
        })

        self.assertRedirects(response, reverse('home'))
        self.responsavel_usuario.refresh_from_db()
        self.responsavel.refresh_from_db()
        self.assertEqual(self.responsavel_usuario.get_full_name(), 'Rita Silva')
        self.assertEqual(self.responsavel_usuario.email, 'rita@example.test')
        self.assertEqual(self.responsavel.cpf, '12345678911')
        self.assertEqual(self.responsavel.cor_avatar, '#6d28d9')
        self.assertTrue(self.responsavel.foto_perfil)

    def test_responsavel_nao_pode_remover_a_propria_foto(self):
        self.client.force_login(self.responsavel_usuario)

        response = self.client.post(reverse('editar_perfil'), {
            'first_name': 'Rita', 'last_name': 'Silva', 'email': 'rita@example.test',
            'cpf': '12345678911', 'remover_foto': '1',
        })

        self.assertContains(response, 'A foto de perfil é obrigatória para responsáveis.')
        self.responsavel.refresh_from_db()
        self.assertTrue(self.responsavel.foto_perfil)

    def test_pagina_de_edicao_de_perfil_carrega_para_usuario_logado(self):
        self.client.force_login(self.responsavel_usuario)

        response = self.client.get(reverse('editar_perfil'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Editar perfil')
        self.assertContains(response, 'Alterar senha')

    def test_instituicao_pode_carregar_foto_no_perfil(self):
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(reverse('editar_perfil'), {
            'first_name': 'Escola', 'last_name': 'Atualizada',
            'email': self.instituicao_usuario.email,
            'foto_perfil': self.imagem_png('instituicao.png'),
        })

        self.assertRedirects(response, reverse('home'))
        self.instituicao.refresh_from_db()
        self.assertTrue(self.instituicao.foto_perfil.name.startswith('perfil_instituicoes/'))
        self.assertTrue(self.instituicao.foto_perfil_mini.name.startswith('miniaturas/instituicoes/'))

    def test_usuario_altera_senha_validando_senha_atual_e_repeticao(self):
        self.client.force_login(self.responsavel_usuario)
        url = reverse('alterar_senha_propria')

        resposta_incorreta = self.client.post(url, {
            'senha_atual': 'SenhaErrada123!', 'nova_senha': 'NovaSenha123!',
            'confirmar_senha': 'NovaSenha123!',
        })
        self.assertEqual(resposta_incorreta.status_code, 400)

        resposta = self.client.post(url, {
            'senha_atual': 'SenhaForte123!', 'nova_senha': 'NovaSenha123!',
            'confirmar_senha': 'NovaSenha123!',
        })
        self.assertEqual(resposta.status_code, 200)
        self.responsavel_usuario.refresh_from_db()
        self.assertTrue(self.responsavel_usuario.check_password('NovaSenha123!'))

    def test_aprovacao_de_cadastro_exige_post(self):
        pendente = Usuario.objects.create_user(
            username='pendente@test.local', email='pendente@test.local',
            password='SenhaForte123!', first_name='Pendente', last_name='Teste',
        )
        responsavel_pendente = Responsavel.objects.create(
            usuario=pendente, cpf='12345678904', foto_perfil='fotos/pendente.png',
        )
        self.client.force_login(self.instituicao_usuario)

        response_get = self.client.get(reverse('aprovar_cadastro', args=('responsavel', responsavel_pendente.id)))
        self.assertEqual(response_get.status_code, 405)
        self.assertFalse(Usuario.objects.get(pk=pendente.pk).is_aprovado)

        response_post = self.client.post(reverse('aprovar_cadastro', args=('responsavel', responsavel_pendente.id)))
        self.assertRedirects(response_post, f"{reverse('painel_aprovacoes')}?categoria=responsavel")
        self.assertTrue(Usuario.objects.get(pk=pendente.pk).is_aprovado)

    def test_instituicao_edita_responsavel_pendente_antes_de_aprovar(self):
        pendente = Usuario.objects.create_user(
            username='editar.resp@test.local', email='editar.resp@test.local',
            password='SenhaForte123!', first_name='Nome', last_name='Antigo',
        )
        responsavel = Responsavel.objects.create(usuario=pendente, cpf='12345678941')
        self.client.force_login(self.instituicao_usuario)

        url = f"{reverse('aprovar_cadastro', args=('responsavel', responsavel.pk))}?categoria=responsavel"
        response = self.client.post(url, {
            'editar': '1', 'first_name': 'Nome', 'last_name': 'Corrigido',
            'email': 'nome.corrigido@test.local', 'cpf': '12345678942',
        })

        self.assertRedirects(response, f"{reverse('painel_aprovacoes')}?categoria=responsavel")
        pendente.refresh_from_db()
        responsavel.refresh_from_db()
        self.assertTrue(pendente.is_aprovado)
        self.assertEqual(pendente.get_full_name(), 'Nome Corrigido')
        self.assertEqual(pendente.email, 'nome.corrigido@test.local')
        self.assertEqual(pendente.username, 'nome.corrigido@test.local')
        self.assertEqual(responsavel.cpf, '12345678942')

    def test_instituicao_edita_aluno_pendente_antes_de_aprovar(self):
        aluno = Aluno.objects.create(
            nome='Nome Antigo', data_nascimento='2019-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-pendente.png',
        )
        self.client.force_login(self.instituicao_usuario)

        url = reverse('editar_aluno_pendente_instituicao', args=(aluno.pk,))
        response = self.client.post(url, {
            'nome': 'Nome Corrigido', 'data_nascimento': '2017-01-01',
        })

        self.assertRedirects(response, f"{reverse('painel_aprovacoes')}?categoria=aluno&foco={aluno.pk}")
        aluno.refresh_from_db()
        self.assertFalse(aluno.is_aprovado)
        self.assertEqual(aluno.nome, 'Nome Corrigido')
        self.assertEqual(aluno.data_nascimento.isoformat(), '2017-01-01')

    def test_aprovacao_de_aluno_exige_vinculo_a_veiculo(self):
        aluno = Aluno.objects.create(
            nome='Aluno sem vínculo', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-sem-vinculo.png',
        )
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(reverse('aprovar_cadastro', args=('aluno', aluno.pk)))

        self.assertRedirects(response, f"{reverse('painel_aprovacoes')}?categoria=aluno")
        aluno.refresh_from_db()
        self.assertFalse(aluno.is_aprovado)

    def test_aprovacao_nao_aceita_vinculo_a_veiculo_sem_programacao_e_pontos(self):
        veiculo = Veiculo.objects.create(
            modelo='Van de capacidade informativa', capacidade=1,
            placa='INF1234', cor='Branca',
        )
        outro_aluno = Aluno.objects.create(
            nome='Outro aluno aprovado', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/outro-aluno.png', is_aprovado=True,
        )
        veiculo.alunos_autorizados.add(outro_aluno)
        aluno = Aluno.objects.create(
            nome='Aluno excedente', data_nascimento='2017-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-excedente.png',
        )
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(
            reverse('aprovar_cadastro', args=('aluno', aluno.pk)),
            {'veiculos': [str(veiculo.pk)]},
        )

        self.assertRedirects(response, f"{reverse('painel_aprovacoes')}?categoria=aluno")
        aluno.refresh_from_db()
        self.assertFalse(aluno.is_aprovado)
        self.assertFalse(aluno.vinculos_transporte.exists())
        self.assertEqual(veiculo.alunos_autorizados.count(), 1)

    def test_aprovacao_vincula_ida_e_volta_em_programacoes_e_turno_integral(self):
        motorista_usuario = Usuario.objects.create_user(
            username='motorista-programado@test.local',
            email='motorista-programado@test.local',
            password='SenhaForte123!',
            first_name='Motorista',
            last_name='Programado',
            is_aprovado=True,
        )
        motorista = Motorista.objects.create(usuario=motorista_usuario, cpf='12345678921')
        veiculo_ida = Veiculo.objects.create(
            modelo='Ônibus ida', capacidade=10, placa='IDA1234', cor='Azul',
        )
        veiculo_volta = Veiculo.objects.create(
            modelo='Ônibus volta', capacidade=10, placa='VOL1234', cor='Branco',
        )
        veiculo_ida.motoristas_autorizados.add(motorista)
        veiculo_volta.motoristas_autorizados.add(motorista)
        aluno = Aluno.objects.create(
            nome='Aluno integral', data_nascimento='2018-01-01',
            responsavel=self.responsavel, foto_perfil='fotos/integral.png',
        )
        criar_termo(self.responsavel, aluno=aluno)
        programacoes = []
        pontos_por_programacao = []
        for sentido, turno, veiculo in (
            ('ida', 'manha', veiculo_ida),
            ('volta', 'tarde', veiculo_volta),
        ):
            rota = RotaPlanejada.objects.create(nome=f'Rota {sentido}', sentido=sentido)
            embarque = ParadaRota.objects.create(
                rota=rota, nome='Embarque', ordem=1, latitude=-23.5, longitude=-46.6,
            )
            desembarque = ParadaRota.objects.create(
                rota=rota, nome='Desembarque', ordem=2, latitude=-23.6, longitude=-46.7,
            )
            programacao = ProgramacaoTransporte.objects.create(
                veiculo=veiculo, rota=rota, motorista=motorista, turno=turno,
                horario_saida='07:00' if sentido == 'ida' else '17:00',
                duracao_minutos=45, dias_semana=[0],
            )
            programacoes.append(programacao)
            pontos_por_programacao.append((embarque, desembarque))
        payload = [
            {
                'dia_semana': 0,
                'programacao_id': programacao.pk,
                'ponto_embarque_id': pontos[0].pk,
                'ponto_desembarque_id': pontos[1].pk,
            }
            for programacao, pontos in zip(programacoes, pontos_por_programacao)
        ]
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(
            reverse('aprovar_cadastro', args=('aluno', aluno.pk)),
            {
                'turno_estudo': 'integral_manha_tarde',
                'vinculos_transporte': json.dumps(payload),
            },
        )

        aluno.refresh_from_db()
        self.assertRedirects(response, f"{reverse('painel_aprovacoes')}?categoria=aluno")
        self.assertTrue(aluno.is_aprovado)
        self.assertEqual(aluno.turno_estudo, 'integral_manha_tarde')
        self.assertEqual(aluno.vinculos_transporte.count(), 2)
        self.assertEqual(
            set(aluno.veiculos.values_list('pk', flat=True)),
            {veiculo_ida.pk, veiculo_volta.pk},
        )

    def test_edicao_invalida_nao_aprova_cadastro_pendente(self):
        aluno = Aluno.objects.create(
            nome='Aluno Pendente', data_nascimento='2019-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-pendente.png',
        )
        self.client.force_login(self.instituicao_usuario)

        url = reverse('editar_aluno_pendente_instituicao', args=(aluno.pk,))
        response = self.client.post(url, {
            'nome': '', 'data_nascimento': 'not-a-date',
        }, follow=True)

        aluno.refresh_from_db()
        self.assertFalse(aluno.is_aprovado)
        self.assertRedirects(response, reverse('editar_cadastro_pendente', args=('aluno', aluno.pk)))
        self.assertContains(response, 'Informe um nome válido e uma data de nascimento anterior a hoje.')

    def test_reprovacao_retorna_para_mesma_categoria_do_painel(self):
        aluno = Aluno.objects.create(
            nome='Aluno para reprovar', data_nascimento='2019-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-reprovacao.png',
        )
        responsavel_usuario = Usuario.objects.create_user(
            username='reprovar.resp@test.local', email='reprovar.resp@test.local',
            password='SenhaForte123!', first_name='Responsável', last_name='Pendente',
        )
        responsavel = Responsavel.objects.create(usuario=responsavel_usuario, cpf='12345678945')
        self.client.force_login(self.instituicao_usuario)

        for categoria, perfil in (('aluno', aluno), ('responsavel', responsavel)):
            url = f"{reverse('reprovar_cadastro', args=(categoria, perfil.pk))}?categoria={categoria}"
            response = self.client.post(url)
            self.assertRedirects(response, f"{reverse('painel_aprovacoes')}?categoria={categoria}")
            self.assertFalse(type(perfil).objects.filter(pk=perfil.pk).exists())

    def test_painel_aprovacoes_usa_abas_pesquisa_e_lista_padronizada(self):
        self.client.force_login(self.instituicao_usuario)
        pendente = Aluno.objects.create(
            nome='Cadastro para revisar', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-revisao.png',
        )

        response = self.client.get(reverse('painel_aprovacoes'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-category="aluno"')
        self.assertContains(response, 'data-category="responsavel"')
        self.assertNotContains(response, 'data-category="motorista"')
        self.assertNotContains(response, 'motoristas_pendentes')
        self.assertContains(response, 'id="pending-search"')
        self.assertContains(response, 'id="pending-list"')
        self.assertContains(response, reverse('editar_cadastro_pendente', args=('aluno', pendente.pk)))
        self.assertNotContains(response, 'id="pending-edit-modal"')
        self.assertContains(response, 'id="pending-confirm-modal"')
        self.assertContains(response, reverse('analisar_aluno_pendente', args=(pendente.pk,)))
        self.assertContains(response, 'data-confirm-title="Reprovar cadastro?"')
        self.assertNotContains(response, 'onsubmit="return confirm(')

    def test_instituicao_recebe_notificacoes_de_alunos_e_rotas_no_sino(self):
        Aluno.objects.create(
            nome='Aluno Um', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-um.png',
        )
        Aluno.objects.create(
            nome='Aluno Dois', data_nascimento='2017-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-dois.png',
        )
        motorista_usuario = Usuario.objects.create_user(
            username='motorista.aviso@test.local', email='motorista.aviso@test.local',
            password='SenhaForte123!', first_name='Motorista', last_name='Aviso',
            is_aprovado=True,
        )
        motorista = Motorista.objects.create(usuario=motorista_usuario, cpf='12345678919')
        veiculo = Veiculo.objects.create(modelo='Micro-ônibus', capacidade=20, placa='AVS-1234', cor='Azul')
        rota = Rota.objects.create(
            veiculo=veiculo, motorista=motorista, inicio=timezone.now(),
            ativa=True, interrompida=True, interrompida_em=timezone.now(),
        )
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get(reverse('home'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['notificacoes_nao_lidas'], 3)
        self.assertContains(response, 'id="sino-notificacoes"')
        self.assertEqual(response.context['alerta_critico']['titulo'], '1 viagem interrompida aguardando revisão')
        menu = {item['rotulo']: item['contagem'] for item in response.context['menu_lateral']}
        self.assertEqual((menu['Revisões'], menu['Aprovações'], menu['Notificações']), (1, 2, 3))
        # Ler não resolve: a faixa crítica continua até a revisão.
        self.client.post(reverse('marcar_todas_notificacoes_lidas'), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        contexto = self.client.get(reverse('home')).context
        self.assertEqual(contexto['notificacoes_nao_lidas'], 0)
        self.assertIsNotNone(contexto['alerta_critico'])
        rota.refresh_from_db()
        self.assertTrue(rota.instituicao_notificacao_vista)
        self.client.post(reverse('resolver_rota_interrompida', args=(rota.pk,)), {
            'observacao': 'Situação verificada com a instituição.',
            'confirmacao_seguranca': 'on',
        })
        contexto = self.client.get(reverse('home')).context
        self.assertIsNone(contexto['alerta_critico'])
        viagem = Notificacao.objects.get(chave=f'viagem:{rota.pk}')
        self.assertIsNotNone(viagem.resolvida_em)
        resolvidas = self.client.get(reverse('api_notificacoes'), {'exibir': 'todas', 'situacao': 'resolvidas'}).json()
        self.assertEqual([item['id'] for item in resolvidas['itens']], [viagem.pk])

    def test_notificacao_de_aluno_so_e_marcada_vista_apos_clique_autorizado(self):
        aluno = Aluno.objects.create(
            nome='Aluno Aviso', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-aviso.png',
        )
        self.client.force_login(self.instituicao_usuario)

        response = self.client.post(reverse('marcar_notificacao_aluno_vista', args=(aluno.pk,)))

        self.assertEqual(response.status_code, 200)
        aluno.refresh_from_db()
        self.assertTrue(aluno.instituicao_notificacao_vista)

    def test_notificacao_lida_sai_da_contagem_mas_fica_na_lista_completa(self):
        aluno = Aluno.objects.create(
            nome='Aluno Histórico', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-historico.png',
        )
        self.client.force_login(self.instituicao_usuario)
        self.client.post(reverse('marcar_notificacao_aluno_vista', args=(aluno.pk,)))

        response = self.client.get(reverse('home'))
        todas = self.client.get(reverse('api_notificacoes'), {'exibir': 'todas'}).json()
        nao_lidas = self.client.get(reverse('api_notificacoes')).json()

        self.assertEqual(response.context['notificacoes_nao_lidas'], 0)
        self.assertNotContains(response, 'id="notification-count"')
        self.assertEqual(nao_lidas['itens'], [])
        self.assertEqual(len(todas['itens']), 1)
        self.assertTrue(todas['itens'][0]['lida'])
        self.assertEqual(todas['itens'][0]['titulo'], 'Cadastro de aluno: Aluno Histórico')
        self.assertEqual(todas['itens'][0]['situacao'], 'aguardando')

    def test_tela_de_notificacoes_pagina_pesquisa_e_filtra_por_tipo_e_periodo(self):
        for indice in range(12):
            Aluno.objects.create(
                nome=f'Aluno Histórico {indice}', data_nascimento='2018-01-01', responsavel=self.responsavel,
                foto_perfil=f'fotos/aluno-historico-{indice}.png',
            )
        antigo = Aluno.objects.create(
            nome='Cadastro Antigo', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/cadastro-antigo.png', is_aprovado=True,
        )
        Aluno.objects.filter(pk=antigo.pk).update(instituicao_notificacao_enviada_em=timezone.now() - timedelta(days=20))
        self.client.force_login(self.instituicao_usuario)
        api = reverse('api_notificacoes')

        self.assertEqual(self.client.get(reverse('notificacoes')).status_code, 200)
        primeira = self.client.get(api).json()
        busca = self.client.get(api, {'q': 'Histórico 11'}).json()
        viagens = self.client.get(api, {'categoria': 'viagens'}).json()
        trinta = self.client.get(api, {'exibir': 'todas', 'dias': '30'}).json()
        quinze = self.client.get(api, {'exibir': 'todas', 'dias': '15'}).json()

        self.assertEqual((len(primeira['itens']), primeira['paginas'], primeira['total']), (10, 2, 12))
        self.assertEqual([item['titulo'] for item in busca['itens']], ['Cadastro de aluno: Aluno Histórico 11'])
        self.assertEqual(viagens['itens'], [])
        self.assertEqual(trinta['total'], 13)
        self.assertEqual(quinze['total'], 12)

    def test_aba_aguardam_acao_pesquisa_sem_acento_e_destino_de_cada_tipo(self):
        pendente = Aluno.objects.create(
            nome='João Pendente', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/joao-pendente.png',
        )
        aprovado = Aluno.objects.create(
            nome='Ana Aprovada', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/ana-aprovada.png', is_aprovado=True,
        )
        Aluno.objects.filter(pk=aprovado.pk).update(instituicao_notificacao_enviada_em=timezone.now())
        veiculo = Veiculo.objects.create(modelo='Van', capacidade=12, placa='NOT-1234', cor='Branca')
        rota = Rota.objects.create(
            veiculo=veiculo, inicio=timezone.now(), ativa=True, interrompida=True, interrompida_em=timezone.now(),
        )
        self.client.force_login(self.instituicao_usuario)
        api = reverse('api_notificacoes')

        aguardando = self.client.get(api, {'exibir': 'aguardando'}).json()
        self.assertEqual(
            sorted(item['titulo'] for item in aguardando['itens']),
            ['Cadastro de aluno: João Pendente', f'Viagem #{rota.pk} · NOT-1234'],
        )
        self.assertEqual(aguardando['contagens']['aguardando'], 2)
        self.assertEqual(
            [item['titulo'] for item in self.client.get(api, {'exibir': 'todas', 'q': 'JOAO pend'}).json()['itens']],
            ['Cadastro de aluno: João Pendente'],
        )
        self.assertEqual(len(self.client.get(api, {'exibir': 'todas', 'q': 'not-1234'}).json()['itens']), 1)
        destinos = {item.chave: item.url for item in Notificacao.objects.all()}
        self.assertEqual(destinos[f'cadastro:{pendente.pk}'], f"{reverse('painel_aprovacoes')}?categoria=aluno&foco={pendente.pk}")
        self.assertEqual(destinos[f'cadastro:{aprovado.pk}'], f"{reverse('painel_usuarios')}?categoria=aluno&q=Ana+Aprovada")
        self.assertEqual(destinos[f'viagem:{rota.pk}'], f"{reverse('revisoes_viagens')}?aba=pendentes&rota={rota.pk}")
        # A aba é da instituição: para o responsável, cai em "Não lidas".
        self.client.force_login(self.responsavel_usuario)
        self.assertNotIn('aguardando', self.client.get(api, {'exibir': 'aguardando'}).json()['contagens'])

    def test_notificacoes_somem_depois_de_30_dias_salvo_as_que_aguardam_acao(self):
        agora = timezone.now()
        Notificacao.objects.create(
            chave='aviso-antigo', publico=Notificacao.PUBLICO_INSTITUICAO, categoria='ocorrencias',
            nivel='importante', titulo='Aviso antigo', criada_em=agora - timedelta(days=31),
        )
        pendente = Aluno.objects.create(
            nome='Cadastro Esquecido', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/cadastro-esquecido.png',
        )
        Aluno.objects.filter(pk=pendente.pk).update(instituicao_notificacao_enviada_em=agora - timedelta(days=40))
        self.client.force_login(self.instituicao_usuario)

        self.client.get(reverse('home'))
        sete_dias = self.client.get(reverse('api_notificacoes'), {'dias': '7'}).json()

        self.assertEqual(list(Notificacao.objects.values_list('chave', flat=True)), [f'cadastro:{pendente.pk}'])
        self.assertEqual([item['titulo'] for item in sete_dias['itens']], ['Cadastro de aluno: Cadastro Esquecido'])

    def test_abrir_notificacao_marca_como_lida_e_leva_ao_item(self):
        aluno = Aluno.objects.create(
            nome='Aluno Aberto', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-aberto.png',
        )
        self.client.force_login(self.instituicao_usuario)
        self.client.get(reverse('home'))
        notificacao = Notificacao.objects.get(chave=f'cadastro:{aluno.pk}')

        response = self.client.get(reverse('abrir_notificacao', args=(notificacao.pk,)))

        self.assertRedirects(response, notificacao.url, fetch_redirect_response=False)
        notificacao.refresh_from_db()
        aluno.refresh_from_db()
        self.assertIsNotNone(notificacao.lida_em)
        self.assertTrue(aluno.instituicao_notificacao_vista)
        self.client.force_login(self.responsavel_usuario)
        self.assertEqual(self.client.get(reverse('abrir_notificacao', args=(notificacao.pk,))).status_code, 404)

    def test_notificacao_abre_o_cadastro_selecionado_no_topo_da_lista(self):
        Aluno.objects.create(
            nome='Primeiro cadastro', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/primeiro-cadastro.png',
        )
        aluno_destino = Aluno.objects.create(
            nome='Cadastro escolhido', data_nascimento='2017-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/cadastro-escolhido.png',
        )
        self.client.force_login(self.instituicao_usuario)

        response = self.client.get(
            reverse('painel_aprovacoes'),
            {'categoria': 'aluno', 'foco': aluno_destino.pk},
        )

        self.assertEqual(response.context['alunos_pendentes'][0].pk, aluno_destino.pk)
        self.assertContains(response, f'id="pending-aluno-{aluno_destino.pk}"')

    def test_responsavel_recebe_aviso_calmo_apos_aprovacao_do_aluno(self):
        aluno = Aluno.objects.create(
            nome='Aluno Aprovado', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-aprovado.png',
            is_aprovado=True, responsavel_aprovacao_notificada=False,
        )
        self.client.force_login(self.responsavel_usuario)

        response = self.client.get(reverse('home'))

        self.assertContains(response, 'Boa notícia: Aluno Aprovado foi aprovado(a)!')
        self.assertIn(aluno, response.context['alunos_aprovados_aviso'])
        response = self.client.post(
            reverse('marcar_aviso_aprovacao_aluno_visto', args=(aluno.pk,)),
        )
        self.assertRedirects(response, reverse('home'))
        aluno.refresh_from_db()
        self.assertTrue(aluno.responsavel_aprovacao_notificada)
        self.assertTrue(Notificacao.objects.get(chave=f'aprovacao:{aluno.pk}').lida_em)
        self.assertNotContains(self.client.get(reverse('home')), 'Boa notícia')

    def test_aviso_de_aprovacao_sai_do_inicio_depois_de_sete_dias(self):
        aluno = Aluno.objects.create(
            nome='Aluno Aprovado', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-aprovado.png', is_aprovado=True, responsavel_aprovacao_notificada=False,
        )
        self.client.force_login(self.responsavel_usuario)
        for dias, aparece in ((6, True), (8, False)):
            Aluno.objects.filter(pk=aluno.pk).update(
                responsavel_aprovacao_enviada_em=timezone.now() - timedelta(days=dias))
            resposta = self.client.get(reverse('home'))
            self.assertEqual('Boa notícia' in resposta.content.decode(), aparece, dias)
        self.assertTrue(Notificacao.objects.filter(chave=f'aprovacao:{aluno.pk}', lida_em__isnull=True).exists())

    def test_motorista_e_responsavel_tem_notificacoes_com_os_tipos_de_cada_perfil(self):
        motorista_usuario = Usuario.objects.create_user(
            username='motorista.sino@test.local', email='motorista.sino@test.local',
            password='SenhaForte123!', is_aprovado=True,
        )
        Motorista.objects.create(usuario=motorista_usuario, cpf='12345678931')
        self.client.force_login(motorista_usuario)

        # O motorista recebe as ocorrências e as viagens dele, sem os cadastros.
        tela = self.client.get(reverse('notificacoes'))
        self.assertEqual(tela.status_code, 200)
        self.assertContains(tela, 'value="ocorrencias"')
        self.assertNotContains(tela, 'value="cadastros"')
        self.assertContains(tela, '<option value="aguardando">Aguardando justificativa</option>', html=True)
        self.assertEqual(self.client.get(reverse('api_notificacoes')).status_code, 200)
        self.client.force_login(self.responsavel_usuario)
        tela = self.client.get(reverse('notificacoes'))
        self.assertContains(tela, '<option value="aguardando">Em verificação</option>', html=True)
        self.assertContains(tela, 'value="ocorrencias"')

    def test_responsavel_acknowledge_aprovacao_remove_contagem_mas_preserva_historico(self):
        aluno = Aluno.objects.create(
            nome='Aluno Histórico Pai', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-historico-pai.png',
            is_aprovado=True, responsavel_aprovacao_notificada=False,
        )
        self.client.force_login(self.responsavel_usuario)

        inicial = self.client.get(reverse('home'))
        self.assertEqual(inicial.context['notificacoes_nao_lidas'], 1)

        marcada = self.client.post(
            reverse('marcar_aviso_aprovacao_aluno_visto', args=(aluno.pk,)),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        depois = self.client.get(reverse('home'))
        todas = self.client.get(reverse('api_notificacoes'), {'exibir': 'todas'}).json()

        self.assertEqual(marcada.status_code, 200)
        self.assertEqual(depois.context['notificacoes_nao_lidas'], 0)
        self.assertNotContains(depois, 'id="notification-count"')
        self.assertEqual([item['titulo'] for item in todas['itens']], ['Aluno Histórico Pai foi aprovado(a)'])
        self.assertTrue(todas['itens'][0]['lida'])

    def test_responsavel_recebe_aviso_tranquilizador_de_rota_pendente(self):
        aluno = Aluno.objects.create(
            nome='Aluno a Bordo', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/aluno-rota-pendente.png', is_aprovado=True,
        )
        motorista_usuario = Usuario.objects.create_user(
            username='motorista.rota@test.local', email='motorista.rota@test.local',
            password='SenhaForte123!', first_name='Motorista', last_name='Rota',
            is_aprovado=True,
        )
        motorista = Motorista.objects.create(usuario=motorista_usuario, cpf='12345678920')
        veiculo = Veiculo.objects.create(modelo='Van', capacidade=12, placa='ROT-1234', cor='Branca')
        veiculo.alunos_autorizados.add(aluno)
        rota = Rota.objects.create(
            veiculo=veiculo, motorista=motorista, inicio=timezone.now(),
            ativa=True, interrompida=True, interrompida_em=timezone.now(),
        )
        Evento.objects.create(rota=rota, aluno=aluno, tipo='embarque', autorizado=True)
        self.client.force_login(self.responsavel_usuario)

        response = self.client.get(reverse('home'))

        alerta = response.context['alerta_critico']
        self.assertEqual(alerta['titulo'], 'Viagem interrompida com Aluno a Bordo a bordo')
        self.assertEqual(alerta['mensagem'], 'A escola já foi avisada e está verificando a situação.')
        self.assertContains(response, 'Acompanhar viagem')
        self.assertContains(response, 'id="sino-notificacoes"')
        self.assertEqual(response.context['notificacoes_nao_lidas'], 1)
        mapa = self.client.get(reverse('api_mapa_unificado'), {'contexto': 'ativas', 'rota': rota.pk})
        self.assertEqual(mapa.status_code, 200)
        self.assertEqual(mapa.json()['rota']['id'], rota.pk)

    def test_captura_do_rosto_exige_termo_assinado_e_enviado(self):
        self.client.force_login(self.responsavel_usuario)
        for situacao in (TermoConsentimento.RASCUNHO, TermoConsentimento.DEVOLVIDO):
            termo = criar_termo(self.responsavel, situacao=situacao)
            url = reverse('cadastro_aluno_dados', args=(termo.pk,))
            for response in (self.client.get(url), self.client.post(url, {
                'foto_base64': 'data:image/jpeg;base64,ZmFrZQ==', 'foto_perfil': self.imagem_png(),
            })):
                self.assertRedirects(response, reverse('cadastro_aluno'))
        self.assertFalse(Aluno.objects.filter(nome='Criança Teste').exists())

    def test_cadastro_de_aluno_exibe_formulario_padronizado_com_foto_e_captura_separadas(self):
        self.client.force_login(self.responsavel_usuario)
        termo = criar_termo(self.responsavel, situacao=TermoConsentimento.ENVIADO)

        response = self.client.get(reverse('cadastro_aluno_dados', args=(termo.pk,)), follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="foto_perfil"')
        self.assertContains(response, 'Captura dos dados faciais')
        self.assertContains(response, 'Esta captura é separada da foto de perfil.')
        self.assertContains(response, termo.codigo)
        self.assertNotContains(response, 'name="responsavel_id"')
        self.assertNotContains(response, 'Selecionar veículos')

    def test_cadastro_de_aluno_exige_foto_de_perfil_separada_da_captura_facial(self):
        self.client.force_login(self.responsavel_usuario)
        url = reverse('cadastro_aluno_dados', args=(criar_termo(self.responsavel, situacao=TermoConsentimento.ENVIADO).pk,))

        response = self.client.post(url, {'foto_base64': 'data:image/jpeg;base64,ZmFrZQ=='})

        self.assertRedirects(response, url, target_status_code=302)
        self.assertFalse(Aluno.objects.filter(nome='Criança Teste').exists())

    def test_responsavel_nao_pode_aprovar_cadastros(self):
        pendente = Usuario.objects.create_user(
            username='aguardando@test.local', email='aguardando@test.local',
            password='SenhaForte123!', first_name='Aguardando', last_name='Teste',
        )
        perfil = Responsavel.objects.create(
            usuario=pendente, cpf='12345678905', foto_perfil='fotos/aguardando.png',
        )
        self.client.force_login(self.responsavel_usuario)

        response = self.client.post(reverse('aprovar_cadastro', args=('responsavel', perfil.id)))

        self.assertRedirects(response, reverse('home'))
        self.assertFalse(Usuario.objects.get(pk=pendente.pk).is_aprovado)

    @patch('alunos.views.face_recognition.face_encodings')
    @patch('alunos.views.face_recognition.load_image_file')
    def test_cadastro_de_aluno_registra_consentimento_e_aguarda_aprovacao(self, load_image, encodings):
        class Encoding:
            def tolist(self):
                return [0.1] * 128

        encodings.return_value = [Encoding()]
        self.client.force_login(self.responsavel_usuario)
        imagem = io.BytesIO()
        Image.new('RGB', (32, 32), color='green').save(imagem, format='JPEG')
        captura = 'data:image/jpeg;base64,' + base64.b64encode(imagem.getvalue()).decode('ascii')

        termo = criar_termo(self.responsavel, situacao=TermoConsentimento.ENVIADO)
        # O nome vem do termo assinado, mesmo que o formulário traga outro.
        response = self.client.post(reverse('cadastro_aluno_dados', args=(termo.pk,)), {
            'nome': 'Outro Nome', 'foto_base64': captura, 'foto_perfil': self.imagem_png('perfil-crianca.png'),
        })

        self.assertRedirects(response, reverse('home'))
        aluno = Aluno.objects.get(nome='Criança Teste')
        self.assertTrue(aluno.termo_consentimento)
        self.assertEqual(aluno.termos.get(), termo)
        self.assertFalse(aluno.is_aprovado)
        self.assertEqual(len(json.loads(aluno.dados_faciais)), 128)
        self.assertTrue(aluno.foto_perfil.name.startswith('perfil_alunos/'))
        self.assertTrue(aluno.foto_perfil_mini)
        load_image.assert_called_once()


class GerenciamentoUsuariosTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.instituicao_usuario = Usuario.objects.create_user(
            username='escola.api@test.local', email='escola.api@test.local', password='SenhaForte123!',
            first_name='Escola', last_name='API', is_aprovado=True,
        )
        cls.instituicao = Instituicao.objects.create(usuario=cls.instituicao_usuario)
        cls.responsavel_usuario = Usuario.objects.create_user(
            username='resp.api@test.local', email='resp.api@test.local', password='SenhaForte123!',
            first_name='Responsável', last_name='API', is_aprovado=True,
        )
        cls.responsavel = Responsavel.objects.create(
            usuario=cls.responsavel_usuario, cpf='12345678908', foto_perfil='fotos/resp-api.png',
        )

    def setUp(self):
        self.client.force_login(self.instituicao_usuario)

    def imagem_png(self, nome='foto.png'):
        buffer = io.BytesIO()
        Image.new('RGB', (32, 32), color='blue').save(buffer, format='PNG')
        return SimpleUploadedFile(nome, buffer.getvalue(), content_type='image/png')

    def api(self, tipo, obj_id=None):
        suffix = f'{tipo}/{obj_id}/' if obj_id else f'{tipo}/'
        return reverse('api_usuarios', kwargs={'tipo': tipo}) if obj_id is None else reverse('api_usuario_detalhe', kwargs={'tipo': tipo, 'obj_id': obj_id})

    def test_painel_oferece_categoria_instituicao_auditoria_e_olhos_no_reset(self):
        response = self.client.get(reverse('painel_usuarios'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-category="instituicao"')
        self.assertContains(response, 'data-category="auditoria"')
        html = response.content.decode()
        self.assertLess(html.index('data-category="aluno"'), html.index('data-category="responsavel"'))
        self.assertLess(html.index('data-category="responsavel"'), html.index('data-category="motorista"'))
        self.assertContains(response, 'id="toggle-deleted-users"')
        self.assertContains(response, 'role="switch" aria-checked="false"')
        self.assertContains(response, 'data-switch-knob')
        # Filtros de período da auditoria.
        for periodo in ('hoje', 'ontem', '7', '30'):
            self.assertContains(response, f'data-periodo="{periodo}"')
        # A exibição é só leitura: o formulário fica na página de edição.
        self.assertNotContains(response, 'id="user-form"')
        # Pop-up de exclusão padrão do sistema, com contador entre o campo e o botão.
        self.assertContains(response, 'id="modal-exclusao"')
        exclusao = html[html.index('id="modal-exclusao"'):]
        self.assertLess(exclusao.index('id="modal-exclusao-campo"'), exclusao.index('data-exclusao-contador'))
        self.assertLess(exclusao.index('data-exclusao-contador'), exclusao.index('data-confirmar-exclusao'))

        senha = self.client.get(reverse('usuario_senha', args=('responsavel', self.responsavel.pk)))
        password_form = re.search(r'<form id="password-form".*?</form>', senha.content.decode(), re.DOTALL)
        self.assertIsNotNone(password_form)
        self.assertEqual(password_form.group(0).count('data-toggle-password'), 2)
        self.assertEqual(password_form.group(0).count('aria-label="Mostrar senha"'), 2)
        self.assertContains(senha, 'mx-auto w-full max-w-lg')

        motorista_usuario = Usuario.objects.create_user(
            username='mot.form@test.local', email='mot.form@test.local', password='SenhaForte123!',
            first_name='Mot', last_name='Form', is_aprovado=True,
        )
        motorista = Motorista.objects.create(usuario=motorista_usuario, cpf='11122233396')
        edicao = self.client.get(reverse('usuario_editar', args=('motorista', motorista.pk)))
        self.assertContains(edicao, 'mx-auto w-full max-w-3xl')
        self.assertContains(edicao, 'id="vehicle-selection-modal"')
        self.assertContains(edicao, 'Marcar todos')

    def test_edicao_de_aluno_nao_vincula_onibus(self):
        aluno = Aluno.objects.create(
            nome='Sem Ônibus Manual', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='fotos/a.png', is_aprovado=True,
        )
        veiculo = Veiculo.objects.create(modelo='Van', capacidade=10, placa='VAN1234', cor='Branca')
        aluno.veiculos.add(veiculo)

        pagina = self.client.get(reverse('usuario_editar', args=('aluno', aluno.pk)))
        resposta = self.client.post(self.api('aluno', aluno.pk), {
            'nome': 'Sem Ônibus Manual', 'data_nascimento': '2018-01-02',
            'atualizar_veiculos': '1', 'veiculos': [],
        })

        self.assertNotContains(pagina, 'id="vehicle-selection-modal"')
        self.assertEqual(resposta.status_code, 200, resposta.content)
        self.assertEqual(list(aluno.veiculos.all()), [veiculo])
        detalhe = self.client.get(self.api('aluno', aluno.pk)).json()
        self.assertEqual(detalhe['veiculos'][0]['placa'], 'VAN1234')

    def test_rastro_das_paginas_de_usuario_volta_para_a_aba_do_tipo(self):
        resposta = self.client.get(reverse('usuario_senha', args=('responsavel', self.responsavel.pk)))
        self.assertContains(resposta, f'href="{reverse("painel_usuarios")}?categoria=responsavel"')
        resposta = self.client.get(reverse('usuario_novo', args=('motorista',)))
        self.assertContains(resposta, f'href="{reverse("painel_usuarios")}?categoria=motorista"')

    def test_auditoria_filtra_por_periodo_resultado_e_tipo(self):
        antigo = RegistroAuditoria.objects.create(
            usuario=self.instituicao_usuario, usuario_email='escola.api@test.local',
            acao='Entrou no sistema', caminho='/usuarios/login/', metodo='POST', status_code=302,
        )
        RegistroAuditoria.objects.filter(pk=antigo.pk).update(criado_em=timezone.now() - timedelta(days=10))
        RegistroAuditoria.objects.create(
            usuario=self.instituicao_usuario, usuario_email='escola.api@test.local',
            acao='Excluiu um perfil de usuário', caminho='/x/', metodo='DELETE', status_code=200,
        )
        RegistroAuditoria.objects.create(
            usuario=self.instituicao_usuario, usuario_email='escola.api@test.local',
            acao='Redefiniu a senha de uma conta', caminho='/y/', metodo='POST', status_code=400,
        )
        url = reverse('api_auditoria')

        def ids(**filtros):
            return [r['acao'] for r in self.client.get(url, filtros).json()['results']]

        self.assertNotIn('Entrou no sistema', ids(periodo='7'))
        self.assertIn('Entrou no sistema', ids(periodo='30'))
        self.assertEqual(ids(resultado='falha'), ['Redefiniu a senha de uma conta'])
        self.assertEqual(ids(tipo='exclusao'), ['Excluiu um perfil de usuário'])
        self.assertEqual(ids(tipo='acesso'), ['Entrou no sistema'])
        self.assertEqual(self.client.get(url, {'periodo': 'hoje'}).json()['results'][0]['perfil'], 'instituicao')

    def test_dashboard_institucional_mostra_frota_e_pendencias(self):
        response = self.client.get(reverse('home'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Visão geral da operação')
        self.assertContains(response, 'Viagens em andamento')
        self.assertContains(response, reverse('api_dashboard_painel'))
        self.assertContains(response, 'esboco-onda')

    def test_api_do_painel_traz_agora_periodo_e_graficos(self):
        url = reverse('api_dashboard_painel')
        for periodo, granularidade, pontos in (('hoje', 'hora', None), ('7', 'dia', 7), ('30', 'dia', 30), ('90', 'semana', 13)):
            dados = self.client.get(url, {'periodo': periodo}).json()
            self.assertEqual(dados['periodo']['granularidade'], granularidade)
            if pontos:
                self.assertEqual(len(dados['serie']), pontos)
            for chave in ('agora', 'totais', 'anteriores', 'situacao', 'ocorrencias_por_tipo', 'linhas', 'viagens_ativas'):
                self.assertIn(chave, dados)
        self.assertEqual(self.client.get(url, {'periodo': 'qualquer'}).json()['periodo']['chave'], '7')
        self.client.force_login(self.responsavel_usuario)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_dashboard_responsavel_exibe_apenas_os_proprios_alunos(self):
        outro_usuario = Usuario.objects.create_user(
            username='outra-familia@example.test', email='outra-familia@example.test',
            password='SenhaForte123!', first_name='Outra', last_name='Família', is_aprovado=True,
        )
        outro_responsavel = Responsavel.objects.create(usuario=outro_usuario, cpf='12345678912')
        meu_aluno = Aluno.objects.create(
            nome='Aluno da Família', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='alunos/meu.png', dados_faciais='[]', is_aprovado=True,
        )
        Aluno.objects.create(
            nome='Aluno de Outra Família', data_nascimento='2017-01-01', responsavel=outro_responsavel,
            foto_perfil='alunos/outro.png', dados_faciais='[]', is_aprovado=True,
        )
        self.client.force_login(self.responsavel_usuario)

        response = self.client.get(reverse('meus_alunos'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, meu_aluno.nome)
        self.assertNotContains(response, 'Aluno de Outra Família')
        self.assertEqual(response.context['total_alunos'], 1)

    def test_dashboard_responsavel_apresenta_estado_vazio_e_link_de_cadastro(self):
        self.client.force_login(self.responsavel_usuario)

        response = self.client.get(reverse('home'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Nenhum aluno vinculado ainda')
        self.assertContains(response, reverse('cadastro_aluno'))

    def test_endpoint_de_tendencia_e_restrito_a_instituicao(self):
        self.client.force_login(self.responsavel_usuario)

        response = self.client.get(reverse('api_dashboard_tendencia'))

        self.assertEqual(response.status_code, 403)

    def test_dashboard_institucional_calcula_rotas_ativas_e_alunos_a_bordo(self):
        aluno = Aluno.objects.create(
            nome='Aluno em rota', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='alunos/rota.png', dados_faciais='[]', is_aprovado=True,
        )
        veiculo = Veiculo.objects.create(
            modelo='Van do painel', capacidade=10, placa='DASH123', cor='Branca',
        )
        rota = Rota.objects.create(veiculo=veiculo, ativa=True)
        Evento.objects.create(rota=rota, aluno=aluno, tipo='embarque', autorizado=True)

        agora = self.client.get(reverse('api_dashboard_painel')).json()['agora']

        self.assertEqual(agora['viagens'], 1)
        self.assertEqual(agora['alunos_a_bordo'], 1)
        self.assertEqual(agora['sem_sinal'], 1)

    def test_api_tendencia_retorna_dias_reais_e_formato_estavel(self):
        aluno = Aluno.objects.create(
            nome='Aluno com evento', data_nascimento='2018-01-01', responsavel=self.responsavel,
            foto_perfil='alunos/evento.png', dados_faciais='[]', is_aprovado=True,
        )
        veiculo = Veiculo.objects.create(
            modelo='Van dos eventos', capacidade=10, placa='EVT1234', cor='Azul',
        )
        rota = Rota.objects.create(veiculo=veiculo)
        Evento.objects.create(rota=rota, aluno=aluno, tipo='embarque', autorizado=True)

        response = self.client.get(reverse('api_dashboard_tendencia'))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['tem_dados'])
        dia_atual = response.json()['dias'][-1]
        self.assertEqual(dia_atual['embarques'], 1)
        self.assertEqual(dia_atual['desembarques'], 0)

    def test_cadastro_exibe_regras_de_senha_em_estados_vermelho_e_verde(self):
        response = self.client.get(reverse('cadastro'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Pelo menos 8 caracteres')
        self.assertContains(response, 'i-check-circle')
        # Fica sempre visível: ao sumir, a página subia e o clique no aviso de privacidade se perdia.
        self.assertContains(response, 'id="password-rules" class="mt-4 rounded-xl')

    def test_api_exige_foto_no_cadastro_apenas_de_responsavel(self):
        self.client.force_login(self.instituicao_usuario)
        esperado = {'instituicao': 201, 'motorista': 201, 'responsavel': 400}

        for numero, (tipo, status) in enumerate(esperado.items()):
            response = self.client.post(reverse('api_usuarios', args=(tipo,)), {
                'first_name': 'Novo', 'last_name': 'Cadastro', 'email': f'novo.{tipo}@test.local',
                'cpf': f'9876543210{numero}', 'senha': 'SenhaForte123!',
            })
            self.assertEqual(response.status_code, status, f'{tipo}: {response.content!r}')

    def test_api_lista_e_pesquisa_perfis_institucionais(self):
        outro_usuario = Usuario.objects.create_user(
            username='secretaria@example.test', email='secretaria@example.test',
            password='SenhaForte123!', first_name='Maria', last_name='Secretaria',
            is_aprovado=True,
        )
        perfil = Instituicao.objects.create(usuario=outro_usuario)

        response = self.client.get(self.api('instituicao'), {'q': 'Maria'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['total'], 1)
        self.assertEqual(response.json()['results'][0]['id'], perfil.pk)
        self.assertFalse(response.json()['results'][0]['is_current_user'])

    def test_api_cria_edita_e_exclui_perfil_institucional(self):
        payload = {
            'first_name': 'Ana', 'last_name': 'Secretaria',
            'email': 'ana.secretaria@example.test', 'senha': 'SenhaForte123!',
            'cor_avatar': '#6d28d9',
            'foto_perfil': self.imagem_png('ana.png'),
        }
        created = self.client.post(self.api('instituicao'), payload)
        self.assertEqual(created.status_code, 201, created.content)
        conta = Instituicao.objects.get(usuario__email='ana.secretaria@example.test')
        self.assertTrue(conta.usuario.check_password('SenhaForte123!'))
        self.assertTrue(conta.usuario.is_aprovado)
        self.assertEqual(conta.cor_avatar, '#6d28d9')

        updated = self.client.post(self.api('instituicao', conta.pk), {
            'first_name': 'Ana Atualizada', 'last_name': 'Secretaria',
            'email': 'ana.secretaria@example.test',
            'cor_avatar': '#0f766e', 'remover_foto': '1',
        })
        self.assertEqual(updated.status_code, 200, updated.content)
        conta.usuario.refresh_from_db()
        self.assertEqual(conta.usuario.first_name, 'Ana Atualizada')
        conta.refresh_from_db()
        self.assertEqual(conta.cor_avatar, '#0f766e')
        self.assertFalse(conta.foto_perfil)

        deleted = self.client.delete(self.api('instituicao', conta.pk))
        self.assertEqual(deleted.status_code, 200)
        conta.refresh_from_db()
        self.assertIsNotNone(conta.deleted_at)
        self.assertFalse(conta.usuario.is_active)

    def test_api_nao_permite_excluir_a_propria_conta_institucional(self):
        response = self.client.delete(self.api('instituicao', self.instituicao.pk))

        self.assertEqual(response.status_code, 409)
        self.assertTrue(Instituicao.objects.filter(pk=self.instituicao.pk).exists())

    def test_excluidos_sao_listados_com_data_e_restaurados_por_categoria(self):
        responsavel_usuario = Usuario.objects.create_user(
            username='arquivado.resp@example.test', email='arquivado.resp@example.test',
            password='SenhaForte123!', first_name='Rita', last_name='Arquivo', is_aprovado=True,
        )
        responsavel = Responsavel.objects.create(usuario=responsavel_usuario, cpf='12345678931')
        aluno = Aluno.objects.create(
            nome='Aluno Arquivado', data_nascimento='2017-01-01', responsavel=responsavel,
            foto_perfil='perfil_alunos/arquivado.png', is_aprovado=True,
        )
        motorista_usuario = Usuario.objects.create_user(
            username='arquivado.mot@example.test', email='arquivado.mot@example.test',
            password='SenhaForte123!', first_name='Mário', last_name='Arquivo', is_aprovado=True,
        )
        motorista = Motorista.objects.create(usuario=motorista_usuario, cpf='12345678932')
        instituicao_usuario = Usuario.objects.create_user(
            username='arquivado.inst@example.test', email='arquivado.inst@example.test',
            password='SenhaForte123!', first_name='Inês', last_name='Arquivo', is_aprovado=True,
        )
        instituicao = Instituicao.objects.create(usuario=instituicao_usuario)
        perfis = {
            'aluno': aluno,
            'responsavel': responsavel,
            'motorista': motorista,
            'instituicao': instituicao,
        }

        for tipo, perfil in perfis.items():
            removido = self.client.delete(self.api(tipo, perfil.pk))
            self.assertEqual(removido.status_code, 200, removido.content)
            ativos = self.client.get(self.api(tipo))
            self.assertNotIn(perfil.pk, [registro['id'] for registro in ativos.json()['results']])
            arquivados = self.client.get(self.api(tipo), {'deleted': '1'})
            item = next(registro for registro in arquivados.json()['results'] if registro['id'] == perfil.pk)
            self.assertTrue(item['deleted_at'])

        for tipo, perfil in reversed(list(perfis.items())):
            restaurado = self.client.post(reverse('api_restaurar_usuario', kwargs={
                'tipo': tipo, 'obj_id': perfil.pk,
            }))
            if tipo == 'aluno':
                # Rosto e fotos foram apagados: a volta exige novo cadastro.
                self.assertEqual(restaurado.status_code, 409)
                perfil.refresh_from_db()
                self.assertFalse(perfil.foto_perfil)
                continue
            self.assertEqual(restaurado.status_code, 200, restaurado.content)
            perfil.refresh_from_db()
            self.assertIsNone(perfil.deleted_at)
            if tipo != 'aluno':
                self.assertTrue(perfil.usuario.is_active)
            ativos = self.client.get(self.api(tipo))
            self.assertIn(perfil.pk, [registro['id'] for registro in ativos.json()['results']])

    def test_redefinicao_de_senha_institucional(self):
        response = self.client.post(reverse('api_redefinir_senha_usuario', kwargs={
            'tipo': 'instituicao', 'obj_id': self.instituicao.pk,
        }), {'senha': 'NovaSenha123!', 'confirmar_senha': 'NovaSenha123!'})

        self.assertEqual(response.status_code, 200, response.content)
        self.instituicao_usuario.refresh_from_db()
        self.assertTrue(self.instituicao_usuario.check_password('NovaSenha123!'))

    def test_auditoria_registra_acao_e_api_lista_historico(self):
        response = self.client.post(self.api('instituicao'), {
            'first_name': 'Ana', 'last_name': 'Secretaria',
            'email': 'auditada@example.test', 'senha': 'SenhaForte123!',
            'foto_perfil': self.imagem_png('auditada.png'),
        })

        self.assertEqual(response.status_code, 201)
        log = RegistroAuditoria.objects.filter(usuario=self.instituicao_usuario).latest('pk')
        self.assertEqual(log.acao, 'Criou um perfil de usuário')
        self.assertEqual(log.metodo, 'POST')
        self.assertEqual(log.status_code, 201)

        historico = self.client.get(reverse('api_auditoria'), {'q': 'perfil de usuário'})
        self.assertEqual(historico.status_code, 200)
        self.assertEqual(historico.json()['total'], 1)
        self.assertEqual(historico.json()['results'][0]['email'], self.instituicao_usuario.email)

    def test_painel_carrega_vazio_e_api_pagina_por_categoria(self):
        aluno = Aluno.objects.create(nome='Lia', data_nascimento='2018-01-01', responsavel=self.responsavel,
                                     foto_perfil='alunos/lia.jpg', is_aprovado=True)
        response = self.client.get(self.api('aluno'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['total'], 1)
        self.assertEqual(response.json()['results'][0]['nome'], aluno.nome)
        self.assertEqual(self.client.get(self.api('motorista')).json()['total'], 0)

    def test_api_pesquisa_respeita_categoria_e_dados_do_tipo(self):
        aluno = Aluno.objects.create(nome='Lia da Silva', data_nascimento='2018-01-01', responsavel=self.responsavel,
                                     foto_perfil='alunos/lia.jpg', is_aprovado=True)
        motorista_usuario = Usuario.objects.create_user(
            username='marcos.motorista@test.local', email='marcos.motorista@test.local',
            password='SenhaForte123!', first_name='Marcos', last_name='Lima', is_aprovado=True,
        )
        Motorista.objects.create(usuario=motorista_usuario, cpf='11122233344', foto_perfil='fotos/marcos.jpg')

        resultado_aluno = self.client.get(self.api('aluno'), {'q': 'lia'})
        resultado_responsavel = self.client.get(self.api('responsavel'), {'q': 'lia'})
        resultado_motorista = self.client.get(self.api('motorista'), {'q': 'marcos'})

        self.assertEqual([item['id'] for item in resultado_aluno.json()['results']], [aluno.pk])
        self.assertEqual(resultado_responsavel.json()['total'], 0)
        self.assertEqual(resultado_motorista.json()['results'][0]['nome'], 'Marcos Lima')

        busca_id = self.client.get(self.api('aluno'), {'q': str(aluno.pk)})
        self.assertEqual(busca_id.json()['total'], 1)

    def test_api_cria_edita_e_exclui_motorista(self):
        veiculo_a = Veiculo.objects.create(modelo='Micro-ônibus A', capacidade=20, placa='AAA1234', cor='Azul')
        veiculo_b = Veiculo.objects.create(modelo='Van B', capacidade=12, placa='BBB1234', cor='Branca')
        payload = {'first_name': 'João', 'last_name': 'Condutor', 'email': 'joao.api@example.test',
                   'cpf': '12345678909', 'senha': 'SenhaForte123!',
                   'foto_perfil': self.imagem_png('perfil.png'), 'atualizar_veiculos': '1',
                   'veiculos': [str(veiculo_a.pk)]}
        created = self.client.post(self.api('motorista'), payload)
        self.assertEqual(created.status_code, 201, created.content)
        motorista = Motorista.objects.get(usuario__email='joao.api@example.test')
        self.assertTrue(motorista.usuario.check_password('SenhaForte123!'))
        self.assertQuerySetEqual(motorista.veiculos.order_by('pk'), [veiculo_a], transform=lambda v: v)
        detalhe = self.client.get(self.api('motorista', motorista.pk)).json()
        self.assertEqual([v['id'] for v in detalhe['veiculos']], [veiculo_a.pk])
        updated = self.client.post(self.api('motorista', motorista.pk), {
            'first_name': 'João Atualizado', 'last_name': 'Condutor',
            'email': 'joao.api@example.test', 'cpf': '12345678909',
            'atualizar_veiculos': '1', 'veiculos': [str(veiculo_b.pk)],
        })
        self.assertEqual(updated.status_code, 200, updated.content)
        motorista.usuario.refresh_from_db()
        self.assertEqual(motorista.usuario.first_name, 'João Atualizado')
        self.assertQuerySetEqual(motorista.veiculos.order_by('pk'), [veiculo_b], transform=lambda v: v)
        deleted = self.client.delete(self.api('motorista', motorista.pk))
        self.assertEqual(deleted.status_code, 200)
        motorista.refresh_from_db()
        self.assertIsNotNone(motorista.deleted_at)

    def test_api_lista_veiculos_com_foto_para_vinculo_do_motorista(self):
        veiculo = Veiculo.objects.create(
            modelo='Ônibus Escolar', capacidade=40, placa='CCC1234', cor='Amarela',
            foto='fotos_veiculos/onibus.png',
        )

        response = self.client.get(reverse('api_veiculos_disponiveis'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results'], [{
            'id': veiculo.pk, 'modelo': 'Ônibus Escolar', 'placa': 'CCC1234',
            'cor': 'Amarela', 'capacidade': 40, 'foto': veiculo.foto.url,
        }])

    def test_api_exige_perfil_institucional(self):
        self.client.force_login(self.responsavel_usuario)
        self.assertEqual(self.client.get(self.api('aluno')).status_code, 403)

    def test_arquiva_responsavel_com_alunos_sem_apagar_relacoes(self):
        aluno = Aluno.objects.create(nome='Vinculada', data_nascimento='2018-01-01', responsavel=self.responsavel)
        response = self.client.delete(self.api('responsavel', self.responsavel.pk))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Responsavel.objects.filter(pk=self.responsavel.pk).exists())
        self.responsavel.refresh_from_db()
        self.responsavel_usuario.refresh_from_db()
        self.assertIsNotNone(self.responsavel.deleted_at)
        self.assertFalse(self.responsavel_usuario.is_active)
        self.assertEqual(aluno.responsavel_id, self.responsavel.pk)

    def _programacao_de_teste(self):
        motorista_usuario = Usuario.objects.create_user(
            username='mot.cad@test.local', email='mot.cad@test.local', password='SenhaForte123!',
            first_name='Mot', last_name='Cad', is_aprovado=True,
        )
        motorista = Motorista.objects.create(usuario=motorista_usuario, cpf='11122233397')
        veiculo = Veiculo.objects.create(modelo='Ônibus', capacidade=10, placa='CAD1234', cor='Azul')
        veiculo.motoristas_autorizados.add(motorista)
        rota = RotaPlanejada.objects.create(nome='Linha Cadastro', sentido='ida')
        casa = ParadaRota.objects.create(rota=rota, nome='Praça', ordem=1, latitude=-15.70, longitude=-47.80)
        escola = ParadaRota.objects.create(rota=rota, nome='Escola', ordem=2, latitude=-15.80, longitude=-47.90)
        from datetime import time
        programacao = ProgramacaoTransporte.objects.create(
            veiculo=veiculo, rota=rota, motorista=motorista, turno='manha',
            horario_saida=time(7, 0), duracao_minutos=40, dias_semana=[0],
        )
        return programacao, casa, escola, veiculo

    def test_cadastro_de_aluno_preserva_validacao_biometrica_e_consentimento(self):
        programacao, casa, escola, veiculo = self._programacao_de_teste()
        sem_termo = self.client.post(self.api('aluno'), {'foto_base64': 'x', 'foto_perfil': self.imagem_png()})
        self.assertEqual(sem_termo.status_code, 400)
        self.assertIn('termo', sem_termo.json()['erro'])
        base = {
            'termo_id': criar_termo(self.responsavel, 'Nova Criança', '2019-01-01').pk,
            'foto_base64': 'data:image/jpeg;base64,ZmFrZQ==',
        }
        with patch('alunos.views.codificar_foto_aluno', return_value='[0.1]') as codificar:
            # Sem transporte definido o cadastro não acontece.
            sem_transporte = self.client.post(self.api('aluno'), {**base, 'foto_perfil': self.imagem_png('crianca.png')})
            sem_viagens = self.client.post(self.api('aluno'), {
                **base, 'foto_perfil': self.imagem_png('crianca.png'),
                'turno_estudo': 'manha', 'vinculos_transporte': '[]',
            })
            self.assertEqual(sem_transporte.status_code, 400)
            self.assertEqual(sem_viagens.status_code, 400)
            self.assertFalse(Aluno.objects.filter(nome='Nova Criança').exists())

            response = self.client.post(self.api('aluno'), {
                **base, 'foto_perfil': self.imagem_png('crianca.png'), 'turno_estudo': 'manha',
                'vinculos_transporte': json.dumps([{
                    'dia_semana': 0, 'programacao_id': programacao.pk,
                    'ponto_embarque_id': casa.pk, 'ponto_desembarque_id': escola.pk,
                }]),
            })
        self.assertEqual(response.status_code, 201, response.content)
        aluno = Aluno.objects.get(nome='Nova Criança')
        # Já nasce aprovado, com as reservas e o ônibus da programação.
        self.assertTrue(aluno.is_aprovado)
        self.assertEqual(aluno.turno_estudo, 'manha')
        self.assertEqual(aluno.vinculos_transporte.count(), 1)
        self.assertEqual(list(aluno.veiculos.all()), [veiculo])
        self.assertNotIn('proximo', response.json())
        self.assertTrue(aluno.termo_consentimento)
        codificar.assert_called()
        self.assertTrue(aluno.foto_perfil.name.startswith('perfil_alunos/'))
        self.assertTrue(aluno.foto_perfil_mini)

    def test_pagina_de_cadastro_de_aluno_traz_o_montador_de_transporte(self):
        self._programacao_de_teste()
        url = reverse('usuario_novo', args=('aluno',))
        self.assertRedirects(self.client.get(url), reverse('cadastro_aluno'))
        pagina = self.client.get(url, {'termo': criar_termo(self.responsavel, criado_por=self.instituicao_usuario).pk}, follow=True)
        self.assertContains(pagina, 'id="montador"')
        self.assertContains(pagina, 'data-modo="vinculo"')

    def test_instituicao_redefine_senha_de_motorista_com_hash(self):
        motorista_usuario = Usuario.objects.create_user(
            username='motorista.senha@test.local', email='motorista.senha@test.local',
            password='SenhaAntiga123!', first_name='Motorista', last_name='Teste', is_aprovado=True,
        )
        motorista = Motorista.objects.create(
            usuario=motorista_usuario, cpf='22233344455', foto_perfil='fotos/motorista.png',
        )
        response = self.client.post(reverse('api_redefinir_senha_usuario', kwargs={
            'tipo': 'motorista', 'obj_id': motorista.pk,
        }), {'senha': 'NovaSenha123!', 'confirmar_senha': 'NovaSenha123!'})
        self.assertEqual(response.status_code, 200, response.content)
        motorista_usuario.refresh_from_db()
        self.assertTrue(motorista_usuario.check_password('NovaSenha123!'))

    def test_redefinicao_de_senha_rejeita_confirmacao_diferente(self):
        response = self.client.post(reverse('api_redefinir_senha_usuario', kwargs={
            'tipo': 'responsavel', 'obj_id': self.responsavel.pk,
        }), {'senha': 'NovaSenha123!', 'confirmar_senha': 'OutraSenha123!'})
        self.assertEqual(response.status_code, 400)
        self.responsavel_usuario.refresh_from_db()
        self.assertTrue(self.responsavel_usuario.check_password('SenhaForte123!'))

    def test_edicao_rejeita_foto_acima_de_tres_megabytes(self):
        motorista_usuario = Usuario.objects.create_user(
            username='foto.limite@test.local', email='foto.limite@test.local',
            password='SenhaForte123!', first_name='Foto', last_name='Limite', is_aprovado=True,
        )
        motorista = Motorista.objects.create(
            usuario=motorista_usuario, cpf='33344455566', foto_perfil='fotos/atual.png',
        )
        grande = SimpleUploadedFile('grande.png', b'x' * (3 * 1024 * 1024 + 1), content_type='image/png')
        response = self.client.post(self.api('motorista', motorista.pk), {
            'first_name': 'Foto', 'last_name': 'Limite', 'email': 'foto.limite@test.local',
            'cpf': '33344455566', 'foto_perfil': grande,
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn('3 MB', response.json()['erro'])


class PaginasDeFormularioTests(TestCase):
    """Cadastro, edição e senha ficam em páginas próprias; o servidor valida o acesso."""

    @classmethod
    def setUpTestData(cls):
        def conta(email):
            return Usuario.objects.create_user(
                username=email, email=email, password='SenhaForte123!', first_name='Conta',
                last_name='Teste', is_aprovado=True,
            )
        cls.instituicao = Instituicao.objects.create(usuario=conta('inst.form@test.local'))
        cls.responsavel_usuario = conta('resp.form@test.local')
        cls.responsavel = Responsavel.objects.create(usuario=cls.responsavel_usuario, cpf='98765432100')

    def test_instituicao_abre_paginas_de_cadastro_edicao_e_senha(self):
        self.client.force_login(self.instituicao.usuario)
        for nome, args in (('usuario_novo', ('responsavel',)), ('usuario_editar', ('responsavel', self.responsavel.pk)),
                           ('usuario_senha', ('responsavel', self.responsavel.pk))):
            resposta = self.client.get(reverse(nome, args=args))
            self.assertEqual(resposta.status_code, 200, nome)
            self.assertContains(resposta, 'aria-label="Você está em"')

    def test_servidor_barra_perfis_tipos_e_registros_invalidos(self):
        self.client.force_login(self.responsavel_usuario)
        self.assertRedirects(self.client.get(reverse('usuario_novo', args=('aluno',))), reverse('home'))
        self.client.force_login(self.instituicao.usuario)
        self.assertEqual(self.client.get(reverse('usuario_novo', args=('admin',))).status_code, 404)
        self.assertEqual(self.client.get(reverse('usuario_editar', args=('aluno', 99999))).status_code, 404)
        self.assertEqual(self.client.get(reverse('usuario_senha', args=('aluno', 1))).status_code, 404)

    def test_pagina_de_alterar_senha_e_menu_lateral_por_perfil(self):
        self.client.force_login(self.responsavel_usuario)
        resposta = self.client.get(reverse('alterar_senha_propria'))
        self.assertContains(resposta, 'id="password-change-form"')
        self.assertContains(resposta, 'Cadastrar aluno')
        self.assertNotContains(resposta, reverse('painel_usuarios'))
