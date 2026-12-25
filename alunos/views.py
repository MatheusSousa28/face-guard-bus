from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.shortcuts import render, redirect, get_object_or_404
import base64
import json
import face_recognition
from django.core.files.base import ContentFile
from alunos.models import Aluno
from alunos.validators import parse_data_nascimento
from alunos.termos import termo_para_cadastro, vincular_ao_aluno
from alunos.views_termos import etapas
from core.imagens import definir_foto, erro_foto
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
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
def cadastro_aluno_dados(request, termo_id):
    """Terceiro passo dos pais: foto, rosto e transporte. Só abre com o termo assinado e enviado."""
    if not hasattr(request.user, 'responsavel'):
        messages.error(request, "Apenas responsáveis têm permissão para cadastrar alunos.")
        return redirect('home')
    termo = termo_para_cadastro(termo_id, responsavel=request.user.responsavel)
    if termo is None:
        messages.error(request, 'Envie o termo de consentimento assinado antes de capturar o rosto.')
        return redirect('cadastro_aluno')

    if request.method == 'POST':
        foto_base64 = request.POST.get('foto_base64')
        foto_perfil = request.FILES.get('foto_perfil')

        if not foto_base64:
            messages.error(request, "A captura da biometria facial é obrigatória.")
            return redirect('cadastro_aluno_dados', termo_id=termo.pk)

        if not foto_perfil or erro_foto(foto_perfil):
            messages.error(request, erro_foto(foto_perfil))
            return redirect('cadastro_aluno_dados', termo_id=termo.pk)

        if len(foto_base64) > 8_000_000:
            messages.error(request, 'A captura excede o tamanho máximo permitido.')
            return redirect('cadastro_aluno_dados', termo_id=termo.pk)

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
            return redirect('cadastro_aluno_dados', termo_id=termo.pk)
        except Exception:
            messages.error(request, 'Não foi possível processar a captura facial. Verifique a imagem e tente novamente.')
            return redirect('cadastro_aluno_dados', termo_id=termo.pk)

        turno_estudo, pedido = '', None
        # Sem linhas cadastradas não há ponto a escolher.
        if montar_opcoes(com_vagas=False)['pontos']:
            try:
                turno_estudo, pedido = ler_pedido(request.POST)
            except ValidationError as erro:
                messages.error(request, ' '.join(erro.messages))
                return redirect('cadastro_aluno_dados', termo_id=termo.pk)

        novo_aluno = Aluno(
            turno_estudo=turno_estudo,
            pedido_transporte=pedido,
            # Nome e nascimento vêm do termo assinado, nunca do formulário.
            nome=termo.aluno_nome,
            data_nascimento=termo.aluno_nascimento,
            responsavel=request.user.responsavel,
            dados_faciais=vetor_128_numeros,
            termo_consentimento=True,
            is_aprovado=False,
        )
        definir_foto(novo_aluno, 'foto_perfil', foto_perfil)
        try:
            with transaction.atomic():
                novo_aluno.save()
                vincular_ao_aluno(termo, novo_aluno)
        except ValidationError as erro:
            messages.error(request, ' '.join(erro.messages))
            return redirect('cadastro_aluno')

        messages.success(request, "Aluno cadastrado com sucesso! Aguarde a aprovação da instituição.")
        return redirect('home')

    return render(request, 'alunos/cadastro_aluno.html', {
        'termo': termo,
        'etapas': etapas(3),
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
        elif foto and erro_foto(foto):
            messages.error(request, erro_foto(foto))
        else:
            aluno.nome, aluno.data_nascimento = nome, data_nascimento
            if foto:
                definir_foto(aluno, 'foto_perfil', foto)
            aluno.save(update_fields=['nome', 'data_nascimento', 'foto_perfil', 'foto_perfil_mini'])
            messages.success(request, 'Dados do aluno atualizados com sucesso.')
            return redirect('home')
    return render(request, 'alunos/editar_aluno.html', {'aluno': aluno})


