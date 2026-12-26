"""Fotos de perfil: validação única, compressão e miniatura para exibições pequenas."""
import os
import uuid
from io import BytesIO

from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

LIMITE_FOTO_BYTES = 3 * 1024 * 1024
FORMATOS_FOTO = {'JPEG', 'PNG'}
EXTENSOES_FOTO = {'.jpg', '.jpeg', '.png'}
LADO_FOTO = 1024
LADO_MINIATURA = 256
MENSAGEM_FOTO = 'A foto deve ser uma imagem PNG ou JPG válida, com até 3 MB.'


def formato_da_imagem(arquivo):
    """'PNG' ou 'JPEG' conforme o conteúdo do arquivo, ou None se não for uma imagem íntegra desses tipos.

    Só esses dois leitores são acionados: um arquivo de outro formato nem chega a ser interpretado.
    """
    try:
        arquivo.seek(0)
        imagem = Image.open(arquivo, formats=('PNG', 'JPEG'))
        imagem.verify()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, SyntaxError):
        return None
    finally:
        arquivo.seek(0)
    # MPO é o JPEG com imagens extras que muitos celulares gravam.
    return 'JPEG' if imagem.format == 'MPO' else imagem.format


def erro_foto(arquivo):
    """Mensagem de erro para a foto enviada, ou None quando ela é aceitável."""
    if not arquivo:
        return MENSAGEM_FOTO
    nome = getattr(arquivo, 'name', '') or ''
    if os.path.splitext(nome)[1].lower() not in EXTENSOES_FOTO or arquivo.size > LIMITE_FOTO_BYTES:
        return MENSAGEM_FOTO
    return None if formato_da_imagem(arquivo) else MENSAGEM_FOTO


def _abrir(dados):
    """Abre a imagem já virada conforme o EXIF, guardando o formato de origem."""
    imagem = Image.open(BytesIO(dados))
    formato = imagem.format
    virada = ImageOps.exif_transpose(imagem)
    virada.load()
    virada.format = formato
    return virada


def _tem_transparencia(imagem):
    if imagem.mode in ('RGBA', 'LA'):
        return imagem.getchannel('A').getextrema()[0] < 255
    return imagem.mode == 'P' and 'transparency' in imagem.info


def _gravar(imagem, lado, original=None):
    """Reduz para caber em lado x lado e fica com a codificação mais leve.

    Fotos costumam sair menores em JPEG; ilustrações e logotipos, em PNG. Com transparência, só PNG.
    Se a imagem já cabia no tamanho e o arquivo original era menor, ele é mantido.
    """
    copia = imagem.copy()
    copia.thumbnail((lado, lado), Image.LANCZOS)
    candidatos = []
    saida = BytesIO()
    if _tem_transparencia(copia):
        copia.convert('RGBA').save(saida, format='PNG', optimize=True)
        candidatos.append((saida.getvalue(), '.png'))
    else:
        rgb = copia.convert('RGB')
        rgb.save(saida, format='JPEG', quality=82, optimize=True, progressive=True)
        candidatos.append((saida.getvalue(), '.jpg'))
        png = BytesIO()
        (copia if copia.mode in ('L', 'P') else rgb).save(png, format='PNG', optimize=True)
        candidatos.append((png.getvalue(), '.png'))
    if original and max(imagem.size) <= lado and imagem.format in FORMATOS_FOTO:
        candidatos.append((original, '.png' if imagem.format == 'PNG' else '.jpg'))
    return min(candidatos, key=lambda item: len(item[0]))


def comprimir(arquivo):
    """Devolve (foto, miniatura) como ContentFile, já reduzidas e comprimidas."""
    arquivo.seek(0)
    original = arquivo.read()
    imagem = _abrir(original)
    arquivo.seek(0)
    base = uuid.uuid4().hex
    dados, extensao = _gravar(imagem, LADO_FOTO, original)
    mini, extensao_mini = _gravar(imagem, LADO_MINIATURA, original)
    return ContentFile(dados, name=f'{base}{extensao}'), ContentFile(mini, name=f'{base}_mini{extensao_mini}')


def _campo_mini(instancia, campo):
    return f'{campo}_mini' if hasattr(instancia, f'{campo}_mini') else None


def definir_foto(instancia, campo, arquivo):
    """Atribui a foto comprimida e sua miniatura ao objeto (sem salvar)."""
    foto, mini = comprimir(arquivo)
    setattr(instancia, campo, foto)
    nome_mini = _campo_mini(instancia, campo)
    if nome_mini:
        setattr(instancia, nome_mini, mini)


def remover_foto(instancia, campo, apagar_arquivos=False):
    """Limpa a foto e a miniatura (sem salvar); opcionalmente apaga os arquivos."""
    nomes = [campo] + ([_campo_mini(instancia, campo)] if _campo_mini(instancia, campo) else [])
    for nome in nomes:
        atual = getattr(instancia, nome)
        if apagar_arquivos and atual:
            atual.delete(save=False)
        setattr(instancia, nome, None)


def gerar_miniatura(instancia, campo):
    """Cria a miniatura de uma foto já gravada. Devolve True quando gerou."""
    nome_mini = _campo_mini(instancia, campo)
    foto = getattr(instancia, campo)
    if not nome_mini or not foto or getattr(instancia, nome_mini):
        return False
    with foto.open('rb') as origem:
        original = origem.read()
    imagem = _abrir(original)
    dados, extensao = _gravar(imagem, LADO_MINIATURA, original)
    getattr(instancia, nome_mini).save(f'{uuid.uuid4().hex}_mini{extensao}', ContentFile(dados), save=False)
    instancia.save(update_fields=[nome_mini])
    return True


def url_miniatura(foto):
    """URL da miniatura quando existe; senão, a da própria foto; vazio quando não há foto."""
    if not foto:
        return ''
    try:
        mini = getattr(foto.instance, f'{foto.field.name}_mini', None)
        return (mini or foto).url
    except (ValueError, AttributeError):
        return ''
