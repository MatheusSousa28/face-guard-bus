from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from PIL import Image

from core.imagens import comprimir, erro_foto


def arquivo(nome, formato, tamanho=(1600, 1200), modo='RGB', cor=(30, 90, 200)):
    saida = BytesIO()
    Image.new(modo, tamanho, cor).save(saida, format=formato)
    return SimpleUploadedFile(nome, saida.getvalue())


class FotosDePerfilTests(SimpleTestCase):
    def test_aceita_somente_png_ou_jpg_de_ate_tres_megabytes(self):
        self.assertIsNone(erro_foto(arquivo('foto.png', 'PNG')))
        self.assertIsNone(erro_foto(arquivo('foto.jpg', 'JPEG')))
        self.assertIsNotNone(erro_foto(SimpleUploadedFile('foto.txt', b'texto qualquer')))
        self.assertIsNotNone(erro_foto(SimpleUploadedFile('foto.png', b'texto com nome de imagem')))
        self.assertIsNotNone(erro_foto(arquivo('foto.webp', 'WEBP')))
        self.assertIsNotNone(erro_foto(arquivo('foto.png', 'WEBP')))
        self.assertIsNotNone(erro_foto(SimpleUploadedFile('grande.jpg', b'x' * (3 * 1024 * 1024 + 1))))

    def test_comprime_e_gera_miniatura_menor(self):
        # Textura de foto: ruído sobre um degradê, que só o JPEG comprime bem.
        ruido = Image.effect_noise((2400, 1800), 40).convert('RGB')
        saida = BytesIO()
        Image.blend(ruido, Image.linear_gradient('L').resize((2400, 1800)).convert('RGB'), 0.5).save(saida, format='PNG')
        original = SimpleUploadedFile('foto.png', saida.getvalue())
        foto, mini = comprimir(original)

        self.assertTrue(foto.name.endswith('.jpg'))
        self.assertLess(foto.size, original.size / 5)
        self.assertLessEqual(max(Image.open(foto).size), 1024)
        self.assertLessEqual(max(Image.open(mini).size), 256)
        self.assertLess(mini.size, foto.size)

    def test_mantem_transparencia_em_png(self):
        foto, mini = comprimir(arquivo('logo.png', 'PNG', modo='RGBA', cor=(0, 0, 0, 0)))
        self.assertTrue(foto.name.endswith('.png'))
        self.assertTrue(mini.name.endswith('_mini.png'))

    def test_imagem_pequena_nao_fica_maior_que_o_original(self):
        original = arquivo('icone.png', 'PNG', tamanho=(160, 160))
        foto, mini = comprimir(original)
        self.assertLessEqual(foto.size, original.size)
        self.assertLessEqual(mini.size, original.size)


class DataDaVersaoTests(SimpleTestCase):
    def test_le_a_data_do_commit_de_um_objeto_solto(self):
        import hashlib
        import tempfile
        import zlib
        from pathlib import Path

        from core.versao import _data_do_commit

        corpo = (b'tree 4b825dc642cb6eb9a060e54bf8d69288fbee4904\n'
                 b'author Teste <t@exemplo.com> 1766015987 -0300\n'
                 b'committer Teste <t@exemplo.com> 1766015987 -0300\n\nMensagem\n')
        bruto = b'commit %d\x00' % len(corpo) + corpo
        commit = hashlib.sha1(bruto, usedforsecurity=False).hexdigest()
        with tempfile.TemporaryDirectory() as pasta:
            destino = Path(pasta) / 'objects' / commit[:2]
            destino.mkdir(parents=True)
            (destino / commit[2:]).write_bytes(zlib.compress(bruto))
            momento = _data_do_commit(pasta, commit)
        self.assertEqual(int(momento.timestamp()), 1766015987)
