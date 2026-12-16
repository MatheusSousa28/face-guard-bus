from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.shortcuts import render, redirect, get_object_or_404
import base64
import json
import face_recognition
from django.core.files.base import ContentFile
from alunos.models import Aluno
from PIL import Image, UnidentifiedImageError
from alunos.validators import parse_data_nascimento
from django.conf import settings
from django.core.exceptions import ValidationError
from transporte.pedidos import ler_pedido, montar_opcoes


def codificar_foto_aluno(arquivo):
    """Valida imagem de rosto e retorna o vetor facial persistível."""
    arquivo.seek(0)
    imagem = face_recognition.load_image_file(arquivo)
    rostos = face_recognition.face_encodings(imagem)
    arquivo.seek(0)
    if len(rostos) != 1:
        raise ValueError('A foto deve conter exatamente um rosto.')
    return json.dumps(rostos[0].tolist())

@login_required(login_url='login')
def cadastro_aluno(request):
    #só Responsáveis podem acessar essa view
    if not hasattr(request.user, 'responsavel'):
        messages.error(request, "Apenas responsáveis têm permissão para cadastrar alunos.")
        return redirect('home')

    if request.method == 'POST':
        nome = request.POST.get('nome', '').strip()
        data_nascimento_raw = request.POST.get('data_nascimento')
        foto_base64 = request.POST.get('foto_base64')
        foto_perfil = request.FILES.get('foto_perfil')
        termo = request.POST.get('termo')

        # Validações Iniciais
        if not termo:
            messages.error(request, "Aceite o termo de consentimento para realizar o cadastro.")
            return redirect('cadastro_aluno')

        if len(nome) < 2 or len(nome) > 100:
            messages.error(request, 'O nome deve ter entre 2 e 100 caracteres.')
            return redirect('cadastro_aluno')

        data_nascimento = parse_data_nascimento(data_nascimento_raw)
        if data_nascimento is None:
            messages.error(request, "Informe uma data de nascimento válida, anterior a hoje.")
            return redirect('cadastro_aluno')

        if not foto_base64:
            messages.error(request, "A captura da biometria facial é obrigatória.")
            return redirect('cadastro_aluno')

        if not foto_perfil or not _foto_aluno_valida(foto_perfil):
            messages.error(request, 'Adicione uma foto de perfil JPEG, PNG ou WebP válida, com até 5 MB.')
            return redirect('cadastro_aluno')

        if len(foto_base64) > 8_000_000:
            messages.error(request, 'A captura excede o tamanho máximo permitido.')
            return redirect('cadastro_aluno')

        try:
            formato, imgstr = foto_base64.split(';base64,', 1)
            extensao = formato.split('/')[-1].lower()
            if extensao not in ('jpeg', 'png'):
                raise ValueError('A captura deve estar em JPEG ou PNG. Tente novamente.')
            image_data = base64.b64decode(imgstr, validate=True)
            if len(image_data) > 8 * 1024 * 1024:
                raise ValueError('A captura excede o tamanho máximo permitido.')
            vetor_128_numeros = codificar_foto_aluno(
                ContentFile(image_data, name=f'captura_faciais.{extensao}'),
            )
        except ValueError as erro:
            messages.error(request, str(erro))
            return redirect('cadastro_aluno')
        except Exception:
            messages.error(request, 'Não foi possível processar a captura facial. Verifique a imagem e tente novamente.')
            return redirect('cadastro_aluno')

        turno_estudo, pedido = '', None
        # Sem linhas cadastradas não há ponto a escolher.
        if montar_opcoes(com_vagas=False)['pontos']:
            try:
                turno_estudo, pedido = ler_pedido(request.POST)
            except ValidationError as erro:
                messages.error(request, ' '.join(erro.messages))
                return redirect('cadastro_aluno')

        novo_aluno = Aluno(
            turno_estudo=turno_estudo,
            pedido_transporte=pedido,
            nome=nome,
            data_nascimento=data_nascimento,
            responsavel=request.user.responsavel,
            dados_faciais=vetor_128_numeros,
            termo_consentimento=True,
            is_aprovado=False,
            foto_perfil=foto_perfil,
        )
        novo_aluno.save()

        messages.success(request, "Aluno cadastrado com sucesso! Aguarde a aprovação da instituição.")
        return redirect('home')

    return render(request, 'alunos/cadastro_aluno.html', {
        'opcoes': montar_opcoes(com_vagas=False),
        'turnos_estudo': Aluno.TURNOS_ESTUDO,
        'carto_api_key': settings.CARTO_API_KEY,
    })


@login_required(login_url='login')
def editar_aluno_responsavel(request, aluno_id):
    if not hasattr(request.user, 'responsavel'):
        messages.error(request, 'Apenas responsáveis podem editar os dados dos próprios alunos.')
        return redirect('home')
    aluno = get_object_or_404(
        Aluno, pk=aluno_id, responsavel=request.user.responsavel, deleted_at__isnull=True,
    )
    if request.method == 'POST':
        nome = request.POST.get('nome', '').strip()
        data_nascimento = parse_data_nascimento(request.POST.get('data_nascimento'))
        foto = request.FILES.get('foto_perfil')
        if not 2 <= len(nome) <= 100 or data_nascimento is None:
            messages.error(request, 'Informe nome (2 a 100 caracteres) e uma data de nascimento válida anterior a hoje.')
        elif not foto and not aluno.foto_perfil:
            messages.error(request, 'A foto do aluno é obrigatória para identificação. Envie uma foto antes de salvar.')
        elif foto and not _foto_aluno_edicao_valida(foto):
            messages.error(request, 'Envie uma foto PNG ou JPEG válida, com até 2 MB.')
        else:
            aluno.nome, aluno.data_nascimento = nome, data_nascimento
            if foto:
                aluno.foto_perfil = foto
            aluno.save(update_fields=['nome', 'data_nascimento', 'foto_perfil'])
            messages.success(request, 'Dados do aluno atualizados com sucesso.')
            return redirect('home')
    return render(request, 'alunos/editar_aluno.html', {'aluno': aluno})


def _foto_aluno_valida(arquivo, limite=5 * 1024 * 1024):
    if arquivo.size > limite:
        return False
    try:
        arquivo.seek(0)
        imagem = Image.open(arquivo)
        imagem.verify()
        arquivo.seek(0)
        return imagem.format in {'JPEG', 'PNG', 'WEBP'}
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        arquivo.seek(0)
        return False


def _foto_aluno_edicao_valida(arquivo, limite=2 * 1024 * 1024):
    if not arquivo or arquivo.size > limite:
        return False
    try:
        arquivo.seek(0)
        imagem = Image.open(arquivo)
        imagem.verify()
        arquivo.seek(0)
        return imagem.format in {'JPEG', 'PNG'}
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        arquivo.seek(0)
        return False
