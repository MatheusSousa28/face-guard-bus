from django.test import TestCase
from django.urls import reverse
from datetime import timedelta
from django.utils import timezone

from alunos.models import Aluno
from alunos.validators import parse_data_nascimento
from usuarios.models import Responsavel, Usuario


class EdicaoAlunoResponsavelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.usuario = Usuario.objects.create_user(
            username='familia@example.test', email='familia@example.test', password='SenhaForte123!',
            first_name='Ana', last_name='Responsável', is_aprovado=True,
        )
        cls.responsavel = Responsavel.objects.create(usuario=cls.usuario, cpf='90000000001')
        cls.aluno = Aluno.objects.create(
            nome='Davi', data_nascimento='2017-01-01', responsavel=cls.responsavel,
            dados_faciais='[]', foto_perfil='', is_aprovado=True,
        )

    def test_edicao_de_aluno_sem_foto_exige_nova_foto(self):
        self.client.force_login(self.usuario)

        response = self.client.post(reverse('editar_aluno_responsavel', args=(self.aluno.pk,)), {
            'nome': 'Davi Atualizado', 'data_nascimento': '2016-01-01',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'A foto do aluno é obrigatória para identificação')
        self.aluno.refresh_from_db()
        self.assertEqual(self.aluno.nome, 'Davi')
        self.assertEqual(self.aluno.data_nascimento.isoformat(), '2017-01-01')


    def test_responsavel_nao_edita_aluno_de_outra_familia(self):
        outro_usuario = Usuario.objects.create_user(
            username='outra@example.test', email='outra@example.test', password='SenhaForte123!',
            first_name='Bia', last_name='Responsável', is_aprovado=True,
        )
        Responsavel.objects.create(usuario=outro_usuario, cpf='90000000002')
        self.client.force_login(outro_usuario)

        response = self.client.get(reverse('editar_aluno_responsavel', args=(self.aluno.pk,)))

        self.assertEqual(response.status_code, 404)


class DataNascimentoTests(TestCase):
    def test_rejeita_data_invalida_hoje_e_futuro(self):
        hoje = timezone.localdate()

        self.assertIsNone(parse_data_nascimento(''))
        self.assertIsNone(parse_data_nascimento('31/02/2018'))
        self.assertIsNone(parse_data_nascimento(hoje.isoformat()))
        self.assertIsNone(parse_data_nascimento((hoje + timedelta(days=1)).isoformat()))

    def test_aceita_data_anterior_a_hoje(self):
        ontem = timezone.localdate() - timedelta(days=1)

        self.assertEqual(parse_data_nascimento(ontem.isoformat()), ontem)
        self.assertEqual(parse_data_nascimento(ontem.strftime('%d/%m/%Y')), ontem)
