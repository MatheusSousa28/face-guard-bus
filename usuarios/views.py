from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.http import Http404, HttpResponseNotAllowed, JsonResponse
from django.views.decorators.cache import never_cache
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from .models import Usuario, Instituicao, Responsavel, Motorista, RegistroAuditoria, CORES_AVATAR
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
import re
import base64
import json
import io
import secrets
from django.core.paginator import Paginator, EmptyPage
from django.core.files.base import ContentFile
from alunos.models import Aluno
from alunos.validators import parse_data_nascimento
from transporte.models import (
    ProgramacaoTransporte, Rota, Veiculo, Viagem,
)
from transporte.services import (
    criar_vinculo_transporte, gerar_viagens_programadas, processar_rotas_sem_gps,
)
from monitoramento.models import Evento, OcorrenciaTransporte
from .dashboard import (
    contexto_dashboard_instituicao,
    contexto_dashboard_responsavel,
    tendencia_eventos_dashboard,
)
from PIL import Image, UnidentifiedImageError


def _senha_valida(senha):
    return bool(re.match(r'^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[^A-Za-z\d]).{8,}$', senha or ''))


def _imagem_valida(arquivo, limite_bytes=5 * 1024 * 1024):
    if not arquivo or arquivo.size > limite_bytes:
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


def _imagem_perfil_edicao_valida(arquivo, limite_bytes=2 * 1024 * 1024):
    """Valida fotos de perfil alteradas pela gestão: JPEG/PNG até 2 MB."""
    if not arquivo or arquivo.size > limite_bytes:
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


def login_view(request):
    #se o usuário clicou no botão entrar então ele enviou um formulário
    if request.method == 'POST':
        email = request.POST.get('email')
        senha = request.POST.get('senha')

        # O e-mail não diferencia maiúsculas; o cadastro grava em minúsculas.
        email = (email or '').strip()
        if not Usuario.objects.filter(username=email).exists():
            conta = Usuario.objects.filter(username__iexact=email).first()
            email = conta.username if conta else email

        #checando se email e senha batem com os do banco, a função autenticate ja faz o hash p comparação
        usuario = authenticate(request, username=email, password=senha)

        if usuario is not None:
            if usuario.is_aprovado or usuario.is_superuser:
                auth_login(request, usuario) #inicia a sessão e cria o cookie de login
                messages.success(request, 'Logado com sucesso!')
                return redirect('home')
            else:
                #senha certa mas a instituição ainda não aprovou
                messages.warning(request, 'Sua conta ainda aguarda aprovação da instituição.', extra_tags='pending')
        else:
            #senha ou email errados
            messages.error(request, 'Email ou senha incorretos.')

    #se a requisição for GET (o usuário apenas digitou o site no navegador), mostra a tela vazia
    return render(request, 'usuarios/login.html')


@login_required(login_url='login')
def logout_view(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    auth_logout(request)
    return redirect(f"{reverse('login')}?logout=1")


@login_required(login_url='login')
def editar_perfil(request):
    usuario = request.user
    perfil = None
    tipo_perfil = 'Instituição' if usuario.is_superuser else 'Usuário'
    if hasattr(usuario, 'instituicao'):
        perfil, tipo_perfil = usuario.instituicao, 'Instituição'
    elif hasattr(usuario, 'motorista'):
        perfil, tipo_perfil = usuario.motorista, 'Motorista'
    elif hasattr(usuario, 'responsavel'):
        perfil, tipo_perfil = usuario.responsavel, 'Responsável'

    if request.method == 'POST':
        nome = request.POST.get('first_name', '').strip()
        sobrenome = request.POST.get('last_name', '').strip()
        email = request.POST.get('email', '').strip().lower()
        cpf = re.sub(r'\D', '', request.POST.get('cpf', ''))
        foto = request.FILES.get('foto_perfil')
        remover_foto = request.POST.get('remover_foto') == '1'
        cor_avatar = request.POST.get('cor_avatar', getattr(perfil, 'cor_avatar', '#334155'))

        if not 2 <= len(nome) <= 150 or not 2 <= len(sobrenome) <= 150:
            messages.error(request, 'Nome e sobrenome devem ter entre 2 e 150 caracteres.')
        else:
            try:
                validate_email(email)
            except ValidationError:
                messages.error(request, 'Digite um formato de e-mail válido.')
            else:
                cpf_duplicado = perfil and hasattr(perfil, 'cpf') and (
                    len(cpf) != 11 or perfil.__class__.objects.filter(cpf=cpf).exclude(pk=perfil.pk).exists()
                )
                if cpf_duplicado:
                    messages.error(request, 'O CPF deve conter 11 números e não pode estar em uso por outra conta.')
                elif Usuario.objects.filter(email=email).exclude(pk=usuario.pk).exists():
                    messages.error(request, 'Este e-mail já está cadastrado.')
                elif foto and not _imagem_valida(foto):
                    messages.error(request, 'Envie uma foto válida em JPEG, PNG ou WebP com até 5 MB.')
                elif tipo_perfil == 'Responsável' and not foto and (remover_foto or not perfil.foto_perfil):
                    messages.error(request, 'A foto de perfil é obrigatória para responsáveis.')
                else:
                    cores_validas = {cor for cor, _ in Responsavel.CORES_AVATAR}
                    if cor_avatar not in cores_validas:
                        cor_avatar = getattr(perfil, 'cor_avatar', '#334155')
                    with transaction.atomic():
                        usuario.first_name = nome
                        usuario.last_name = sobrenome
                        usuario.email = email
                        usuario.username = email
                        usuario.save(update_fields=['first_name', 'last_name', 'email', 'username'])
                        if perfil is None and usuario.is_superuser:
                            perfil = Instituicao.objects.create(usuario=usuario)
                        if perfil and hasattr(perfil, 'cpf'):
                            perfil.cpf = cpf
                        if perfil and foto:
                            perfil.foto_perfil = foto
                        elif perfil and remover_foto and perfil.foto_perfil:
                            perfil.foto_perfil.delete(save=False)
                            perfil.foto_perfil = None
                        if perfil and hasattr(perfil, 'cor_avatar'):
                            perfil.cor_avatar = cor_avatar
                        if perfil:
                            perfil.save()
                    messages.success(request, 'Perfil atualizado com sucesso.')
                    return redirect('home')

    return render(request, 'usuarios/editar_perfil.html', {
        'perfil': perfil,
        'tipo_perfil': tipo_perfil,
        'cpf': request.POST.get('cpf', perfil.cpf if perfil and hasattr(perfil, 'cpf') else ''),
        'cor_avatar': request.POST.get('cor_avatar', getattr(perfil, 'cor_avatar', '#334155')),
    })


@login_required(login_url='login')
def alterar_senha_propria(request):
    if request.method != 'POST':
        return render(request, 'usuarios/alterar_senha.html', {'campos': [
            {'rotulo': 'Senha atual', 'nome': 'senha_atual', 'id': '', 'autocomplete': 'current-password'},
            {'rotulo': 'Nova senha', 'nome': 'nova_senha', 'id': 'new-password', 'autocomplete': 'new-password'},
            {'rotulo': 'Confirmar nova senha', 'nome': 'confirmar_senha', 'id': 'confirm-new-password', 'autocomplete': 'new-password'},
        ]})
    senha_atual = request.POST.get('senha_atual', '')
    nova_senha = request.POST.get('nova_senha', '')
    confirmar_senha = request.POST.get('confirmar_senha', '')
    if not request.user.check_password(senha_atual):
        return JsonResponse({'erro': 'A senha atual está incorreta.'}, status=400)
    if nova_senha != confirmar_senha:
        return JsonResponse({'erro': 'As senhas novas não coincidem.'}, status=400)
    if not _senha_valida(nova_senha) or len(nova_senha) > 128:
        return JsonResponse({'erro': 'A nova senha deve ter no mínimo 8 caracteres, letras maiúsculas e minúsculas, número e símbolo.'}, status=400)
    request.user.set_password(nova_senha)
    request.user.save(update_fields=['password'])
    update_session_auth_hash(request, request.user)
    return JsonResponse({'mensagem': 'Senha alterada com sucesso.'})

#o login requiered protege a página, se não estiver logado, vai pro login
@login_required(login_url='login')
def painel_home(request):
    usuario = request.user
    
    if hasattr(usuario, 'instituicao') or usuario.is_superuser:
        return render(request, 'usuarios/home_instituicao.html', contexto_dashboard_instituicao())

    elif hasattr(usuario, 'motorista'):
        motorista = usuario.motorista
        processar_rotas_sem_gps(motorista_id=motorista.pk)
        hoje = timezone.localdate()
        gerar_viagens_programadas(hoje)
        
        #busca a rota ativa (se existir)
        rota_ativa = Rota.objects.filter(
            motorista=motorista, ativa=True,
        ).select_related('veiculo').first()
        ultima_localizacao = (
            rota_ativa.coordenadas.order_by('-timestamp').first()
            if rota_ativa else None
        )
        
        #busca veículos autorizados para o motorista
        veiculos = motorista.veiculos.all()
        viagens_programadas = Viagem.objects.filter(
            programacao__motorista=motorista,
            data=hoje,
            status=Viagem.STATUS_PROGRAMADA,
        ).select_related('programacao__veiculo', 'programacao__rota').order_by(
            'horario_saida', 'pk',
        )
        possui_programacao_transporte = ProgramacaoTransporte.objects.filter(
            motorista=motorista, ativa=True,
        ).exists()

        contexto = {
            'rota_ativa': rota_ativa,
            'ultima_localizacao': ultima_localizacao,
            'veiculos': veiculos,
            'viagens_programadas': viagens_programadas,
            'possui_programacao_transporte': possui_programacao_transporte,
            'ocorrencias_motorista': (
                OcorrenciaTransporte.objects.filter(
                    viagem=rota_ativa.viagem, justificada_em__isnull=True,
                ).order_by('-criada_em')
                if rota_ativa and rota_ativa.viagem_id else []
            ),
        }
        return render(request, 'usuarios/home_motorista.html', contexto)

    elif hasattr(usuario, 'responsavel'):
        return render(
            request,
            'usuarios/home_responsavel.html',
            contexto_dashboard_responsavel(usuario.responsavel),
        )

    # Caso o usuário não tenha perfil (erro de cadastro)
    return render(request, 'usuarios/home_generica.html')


@login_required(login_url='login')
@never_cache
def api_dashboard_tendencia(request):
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return JsonResponse({'erro': 'Acesso permitido apenas à instituição.'}, status=403)
    dias = tendencia_eventos_dashboard()
    totais = [item['embarques'] + item['desembarques'] for item in dias]
    return JsonResponse({
        'dias': [{
            'dia': item['dia'].strftime('%Y-%m-%d'),
            'rotulo': item['dia'].strftime('%d/%m'),
            'embarques': item['embarques'],
            'desembarques': item['desembarques'],
        } for item in dias],
        'tem_dados': any(totais),
    })

def cadastro_responsavel(request):
    if request.method == 'POST':
        nome = request.POST.get('first_name', '').strip()
        sobrenome = request.POST.get('last_name', '').strip()
        email = request.POST.get('email', '').strip().lower()
        cpf = request.POST.get('cpf', '')
        senha = request.POST.get('senha', '')
        confirmar_senha = request.POST.get('confirmar_senha', '')
        foto = request.FILES.get('foto_perfil')
        cor_avatar = request.POST.get('cor_avatar', '#1d4ed8')


        if len(nome) < 2 or len(nome) > 50:
            messages.error(request, 'O nome deve ter entre 2 e 50 caracteres.')
            return render(request, 'usuarios/cadastro.html')
            
        if len(sobrenome) < 2 or len(sobrenome) > 100:
            messages.error(request, 'O sobrenome deve ter entre 2 e 100 caracteres.')
            return render(request, 'usuarios/cadastro.html')

        if senha != confirmar_senha:
            messages.error(request, 'As senhas não coincidem.')
            return render(request, 'usuarios/cadastro.html')

        if not _senha_valida(senha) or len(senha) > 128:
            messages.error(request, 'A senha deve ter de 8 a 128 caracteres, com letras maiúsculas e minúsculas, número e símbolo.')
            return render(request, 'usuarios/cadastro.html')

        try:
            validate_email(email)
        except ValidationError:
            messages.error(request, 'Digite um formato de e-mail válido.')
            return render(request, 'usuarios/cadastro.html')

        #tirando traços e pontos caso o usuario tenha digitado
        cpf_limpo = re.sub(r'[^0-9]', '', cpf)
        if len(cpf_limpo) != 11:
            messages.error(request, 'O CPF deve conter exatamente 11 números.')
            return render(request, 'usuarios/cadastro.html')

        #verifica se o e-mail ou CPF já existem no banco
        if Usuario.objects.filter(email=email).exists():
            messages.error(request, 'Este e-mail já está cadastrado.')
            return render(request, 'usuarios/cadastro.html')
            
        if Responsavel.objects.filter(cpf=cpf_limpo).exists():
            messages.error(request, 'Este CPF já está cadastrado no sistema.')
            return render(request, 'usuarios/cadastro.html')

        if not foto:
            messages.error(request, 'A foto de perfil é obrigatória.')
            return render(request, 'usuarios/cadastro.html')

        if not _imagem_valida(foto):
            messages.error(request, 'Envie uma foto válida em JPEG, PNG ou WebP com até 5 MB.')
            return render(request, 'usuarios/cadastro.html')

        cores_validas = {cor for cor, _ in Responsavel.CORES_AVATAR}
        if cor_avatar not in cores_validas:
            cor_avatar = '#1d4ed8'

        try:
            with transaction.atomic():
                #cria o login
                novo_usuario = Usuario.objects.create_user(
                    username=email,
                    email=email,
                    password=senha,
                    first_name=nome,
                    last_name=sobrenome
                )
                
                #cria o perfil e amarra ao login
                Responsavel.objects.create(usuario=novo_usuario, cpf=cpf_limpo, foto_perfil=foto, cor_avatar=cor_avatar)

            messages.success(request, 'Cadastro realizado com sucesso!')
            messages.success(request, 'Sua conta aguarda aprovação da instituição.', extra_tags='pending')
            return redirect('login')

        except Exception:
            messages.error(request, 'Não foi possível concluir o cadastro. Verifique os dados enviados e tente novamente.')
            return render(request, 'usuarios/cadastro.html')

    return render(request, 'usuarios/cadastro.html')

@login_required(login_url='login')
def painel_instituicao_aprovacoes(request):
    # Trava de segurança
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')

    # Busca todo mundo que o is_aprovado é False
    responsaveis = Responsavel.objects.filter(usuario__is_aprovado=False, deleted_at__isnull=True)
    alunos = list(Aluno.objects.filter(is_aprovado=False, deleted_at__isnull=True))
    foco = request.GET.get('foco', '')
    if foco.isdigit():
        alunos.sort(key=lambda aluno: (aluno.pk != int(foco), aluno.pk))

    programacoes = ProgramacaoTransporte.objects.filter(
        ativa=True, rota__ativa=True, motorista__usuario__is_aprovado=True,
        motorista__usuario__is_active=True, veiculo__ativo=True,
    ).order_by('horario_saida', 'pk')
    contexto = {
        'responsaveis_pendentes': responsaveis,
        'alunos_pendentes': alunos,
        'programacoes_transporte': [{
            'id': item.pk,
            'sentido': item.rota.sentido,
            'turno': item.turno,
            'saida': item.horario_saida.strftime('%H:%M'),
            'veiculo': f'{item.veiculo.modelo} · {item.veiculo.placa}',
            'rota': item.rota.nome,
            'dias': item.dias_semana,
            'paradas': [{
                'id': parada.pk,
                'nome': parada.nome,
                'ordem': parada.ordem,
            } for parada in item.rota.paradas.all()],
        } for item in programacoes.select_related('rota', 'veiculo').prefetch_related('rota__paradas')],
        'turnos_estudo': Aluno.TURNOS_ESTUDO,
    }
    return render(request, 'usuarios/painel_aprovacoes.html', contexto)


@login_required(login_url='login')
def editar_aluno_pendente_instituicao(request, aluno_id):
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    if request.method != 'POST':
        return redirect('editar_cadastro_pendente', tipo='aluno', obj_id=aluno_id)
    aluno = get_object_or_404(
        Aluno, pk=aluno_id, is_aprovado=False, deleted_at__isnull=True,
    )
    nome = request.POST.get('nome', '').strip()
    data_nascimento = parse_data_nascimento(request.POST.get('data_nascimento'))
    if not 2 <= len(nome) <= 100 or data_nascimento is None:
        messages.error(request, 'Informe um nome válido e uma data de nascimento anterior a hoje.')
        return redirect('editar_cadastro_pendente', tipo='aluno', obj_id=aluno.pk)
    else:
        aluno.nome = nome
        aluno.data_nascimento = data_nascimento
        aluno.save(update_fields=['nome', 'data_nascimento'])
        messages.success(request, 'Dados do cadastro atualizados. O aluno continua pendente de aprovação.')
    return redirect(f"{reverse('painel_aprovacoes')}?categoria=aluno&foco={aluno.pk}")


@login_required(login_url='login')
def editar_cadastro_pendente(request, tipo, obj_id):
    """Página própria para corrigir um cadastro pendente antes de aprová-lo."""
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    if tipo == 'aluno':
        objeto = get_object_or_404(Aluno, pk=obj_id, is_aprovado=False, deleted_at__isnull=True)
    elif tipo == 'responsavel':
        objeto = get_object_or_404(
            Responsavel.objects.select_related('usuario'), pk=obj_id,
            usuario__is_aprovado=False, deleted_at__isnull=True,
        )
    else:
        raise Http404()
    return render(request, 'usuarios/editar_pendente.html', {'tipo': tipo, 'objeto': objeto})


@login_required(login_url='login')
def marcar_notificacao_aluno_vista(request, aluno_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return JsonResponse({'erro': 'Acesso negado.'}, status=403)
    aluno = get_object_or_404(
        Aluno, pk=aluno_id, is_aprovado=False, deleted_at__isnull=True,
    )
    Aluno.objects.filter(pk=aluno.pk).update(instituicao_notificacao_vista=True)
    return JsonResponse({'ok': True})


@login_required(login_url='login')
def marcar_notificacoes_alunos_vistas(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return JsonResponse({'erro': 'Acesso negado.'}, status=403)
    Aluno.objects.filter(
        is_aprovado=False, instituicao_notificacao_vista=False, deleted_at__isnull=True,
    ).update(instituicao_notificacao_vista=True)
    return JsonResponse({'ok': True})


@login_required(login_url='login')
def marcar_aviso_aprovacao_aluno_visto(request, aluno_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not hasattr(request.user, 'responsavel'):
        return redirect('home')
    Aluno.objects.filter(
        pk=aluno_id,
        responsavel=request.user.responsavel,
        is_aprovado=True,
        deleted_at__isnull=True,
    ).update(responsavel_aprovacao_notificada=True)
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': True})
    return redirect('home')


@login_required(login_url='login')
def aprovar_cadastro(request, tipo, obj_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    categoria = request.GET.get('categoria')
    if categoria not in {'aluno', 'responsavel'}:
        categoria = 'aluno' if tipo == 'aluno' else 'responsavel'
    url_painel = f"{reverse('painel_aprovacoes')}?categoria={categoria}"

    modelos = {'responsavel': Responsavel, 'motorista': Motorista, 'aluno': Aluno}
    model = modelos.get(tipo)
    if model is None:
        return redirect(url_painel)

    filtro_pendente = {'deleted_at__isnull': True}
    if tipo == 'aluno':
        filtro_pendente['is_aprovado'] = False
    else:
        filtro_pendente['usuario__is_aprovado'] = False
    obj = get_object_or_404(model, pk=obj_id, **filtro_pendente)

    if request.POST.get('editar') == '1':
        if tipo == 'aluno':
            return redirect(f"{reverse('painel_aprovacoes')}?categoria=aluno")
        else:
            nome = request.POST.get('first_name', '').strip()
            sobrenome = request.POST.get('last_name', '').strip()
            email = request.POST.get('email', '').strip().lower()
            cpf = re.sub(r'\D', '', request.POST.get('cpf', ''))
            try:
                validate_email(email)
            except ValidationError:
                messages.error(request, 'Informe um e-mail válido. O cadastro não foi aprovado.')
                return redirect(url_painel)
            if (not nome or not sobrenome or len(nome) > 150 or len(sobrenome) > 150
                    or len(cpf) != 11
                    or Usuario.objects.filter(email=email).exclude(pk=obj.usuario_id).exists()
                    or model.objects.filter(cpf=cpf).exclude(pk=obj.pk).exists()):
                messages.error(request, 'Confira nome, sobrenome, e-mail e CPF. O e-mail e o CPF devem ser únicos. O cadastro não foi aprovado.')
                return redirect(url_painel)
            with transaction.atomic():
                usuario = obj.usuario
                usuario.first_name, usuario.last_name = nome, sobrenome
                usuario.email = usuario.username = email
                usuario.is_aprovado = True
                usuario.save(update_fields=['first_name', 'last_name', 'email', 'username', 'is_aprovado'])
                obj.cpf = cpf
                obj.save(update_fields=['cpf'])
    elif tipo in {'responsavel', 'motorista'}:
        obj.usuario.is_aprovado = True
        obj.usuario.save(update_fields=['is_aprovado'])
    else:
        turno_estudo = request.POST.get('turno_estudo', '')
        if turno_estudo not in dict(Aluno.TURNOS_ESTUDO):
            messages.error(request, 'Selecione o turno de estudo do aluno antes de aprovar.')
            return redirect(url_painel)
        try:
            vinculos = json.loads(request.POST.get('vinculos_transporte', ''))
            if not isinstance(vinculos, list) or not vinculos:
                raise ValidationError('Defina ao menos uma programação de ida e volta.')
            dias_selecionados = {}
            for item in vinculos:
                if not isinstance(item, dict):
                    raise ValidationError('Os dados das programações são inválidos.')
                dia = int(item['dia_semana'])
                programacao = ProgramacaoTransporte.objects.select_related(
                    'rota', 'veiculo',
                ).get(pk=int(item['programacao_id']), ativa=True, rota__ativa=True)
                if dia not in programacao.dias_semana:
                    raise ValidationError('Uma programação selecionada não opera no dia informado.')
                sentido = programacao.rota.sentido
                if sentido not in {'ida', 'volta'}:
                    raise ValidationError('O sentido da programação selecionada é inválido.')
                esperados = {
                    'manha': {'ida': 'manha', 'volta': 'manha'},
                    'tarde': {'ida': 'tarde', 'volta': 'tarde'},
                    'noite': {'ida': 'noite', 'volta': 'noite'},
                    'integral_manha_tarde': {'ida': 'manha', 'volta': 'tarde'},
                    'integral_tarde_noite': {'ida': 'tarde', 'volta': 'noite'},
                }
                if programacao.turno != esperados[turno_estudo][sentido]:
                    raise ValidationError(
                        f'O turno da programação de {sentido} não corresponde ao turno de estudo.'
                    )
                chave = (dia, sentido)
                if chave in dias_selecionados:
                    raise ValidationError('Escolha apenas uma programação por sentido em cada dia.')
                dias_selecionados[chave] = (
                    programacao,
                    int(item['ponto_embarque_id']),
                    int(item['ponto_desembarque_id']),
                )
            dias_ativos = {dia for dia, _ in dias_selecionados}
            for dia in dias_ativos:
                if (dia, 'ida') not in dias_selecionados or (dia, 'volta') not in dias_selecionados:
                    raise ValidationError('Cada dia de transporte precisa ter programação de ida e volta.')
            if len(dias_selecionados) != len(vinculos):
                raise ValidationError('Há programações repetidas na seleção.')

            with transaction.atomic():
                obj = Aluno.objects.select_for_update().get(pk=obj.pk, is_aprovado=False)
                obj.turno_estudo = turno_estudo
                veiculos_vinculados = set()
                for (dia, _), (programacao, embarque_id, desembarque_id) in sorted(
                    dias_selecionados.items(),
                ):
                    embarque = programacao.rota.paradas.filter(pk=embarque_id).first()
                    desembarque = programacao.rota.paradas.filter(pk=desembarque_id).first()
                    if not embarque or not desembarque:
                        raise ValidationError('Escolha pontos de embarque e desembarque do trajeto selecionado.')
                    criar_vinculo_transporte(
                        aluno=obj,
                        programacao=programacao,
                        dia_semana=dia,
                        ponto_embarque=embarque,
                        ponto_desembarque=desembarque,
                        permitir_aluno_pendente=True,
                    )
                    veiculos_vinculados.add(programacao.veiculo_id)
                agora = timezone.now()
                obj.is_aprovado = True
                obj.responsavel_aprovacao_notificada = False
                obj.responsavel_aprovacao_enviada_em = agora
                obj.instituicao_notificacao_vista = True
                obj.save(update_fields=[
                    'turno_estudo', 'is_aprovado', 'responsavel_aprovacao_notificada',
                    'responsavel_aprovacao_enviada_em', 'instituicao_notificacao_vista',
                ])
                obj.veiculos.set(Veiculo.objects.filter(pk__in=veiculos_vinculados))
        except (KeyError, TypeError, ValueError, ProgramacaoTransporte.DoesNotExist, ValidationError) as erro:
            if isinstance(erro, ValidationError):
                detalhe = ' '.join(erro.messages)
            elif isinstance(erro, ProgramacaoTransporte.DoesNotExist):
                detalhe = 'Uma programação selecionada não está mais disponível.'
            else:
                detalhe = 'Confira as programações e os pontos selecionados.'
            messages.error(request, detalhe)
            return redirect(url_painel)

    messages.success(request, 'Cadastro aprovado com sucesso!')
    return redirect(url_painel)

@login_required(login_url='login')
def reprovar_cadastro(request, tipo, obj_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    categoria = request.GET.get('categoria')
    if categoria not in {'aluno', 'responsavel'}:
        categoria = 'aluno' if tipo == 'aluno' else 'responsavel'
    url_painel = f"{reverse('painel_aprovacoes')}?categoria={categoria}"

    if tipo == 'responsavel':
        obj = get_object_or_404(Responsavel, id=obj_id)
        obj.usuario.delete() 
    elif tipo == 'motorista':
        obj = get_object_or_404(Motorista, id=obj_id)
        obj.usuario.delete()
    elif tipo == 'aluno':
        obj = get_object_or_404(Aluno, id=obj_id)
        obj.delete()
    else:
        return redirect(url_painel)

    messages.error(request, f"Cadastro rejeitado e removido do sistema.")
    return redirect(url_painel)

@login_required(login_url='login')
def painel_usuarios_ativos(request):
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    
    return render(request, 'usuarios/painel_usuarios.html')


ROTULOS_USUARIO = {
    'aluno': 'aluno', 'responsavel': 'responsável', 'motorista': 'motorista',
    'instituicao': 'perfil da instituição',
}


def _pagina_usuario(request, tipo, obj_id, modo):
    """Cadastro, edição e redefinição de senha em página própria (a API valida tudo no envio)."""
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    if tipo not in ROTULOS_USUARIO or (modo == 'senha' and tipo == 'aluno'):
        raise Http404()
    if obj_id is not None:
        modelo = {'aluno': Aluno, 'motorista': Motorista, 'responsavel': Responsavel,
                  'instituicao': Instituicao}[tipo]
        get_object_or_404(modelo, pk=obj_id, deleted_at__isnull=True)
    rotulo = ROTULOS_USUARIO[tipo]
    titulos = {
        'novo': (f'Cadastrar {rotulo}', 'Preencha os dados. Os campos com asterisco são obrigatórios.'),
        'editar': (f'Editar {rotulo}', 'Altere os dados e salve. Nada muda até você confirmar.'),
        'senha': (f'Redefinir senha do {rotulo}', 'Defina uma nova senha de acesso para esta conta.'),
    }
    titulo, subtitulo = titulos['novo' if obj_id is None and modo == 'form' else 'senha' if modo == 'senha' else 'editar']
    return render(request, 'usuarios/painel_usuarios.html', {
        'modo': modo, 'tipo': tipo, 'obj_id': obj_id or '',
        'titulo_pagina': titulo, 'subtitulo_pagina': subtitulo,
    })


@login_required(login_url='login')
def usuario_novo(request, tipo):
    return _pagina_usuario(request, tipo, None, 'form')


@login_required(login_url='login')
def usuario_editar(request, tipo, obj_id):
    return _pagina_usuario(request, tipo, obj_id, 'form')


@login_required(login_url='login')
def usuario_senha(request, tipo, obj_id):
    return _pagina_usuario(request, tipo, obj_id, 'senha')


def _usuario_json(tipo, obj, request=None, incluir_veiculos=False):
    if tipo == 'aluno':
        foto = obj.foto_perfil
        dados = {'id': obj.pk, 'nome': obj.nome,
                 'data_nascimento': obj.data_nascimento.isoformat(),
                 'responsavel': str(obj.responsavel.usuario.get_full_name()),
                 'responsavel_id': obj.responsavel_id,
                 'email': obj.responsavel.usuario.email,
                 'foto': foto.url if foto else '', 'aprovado': obj.is_aprovado,
                  'termo_consentimento': obj.termo_consentimento}
        if incluir_veiculos:
            dados['veiculos'] = [{'id': vehicle.pk} for vehicle in obj.veiculos.order_by('modelo', 'placa')]
    elif tipo == 'instituicao':
        usuario = obj.usuario
        foto = obj.foto_perfil
        dados = {'id': obj.pk, 'first_name': usuario.first_name,
                 'last_name': usuario.last_name, 'nome': usuario.get_full_name(),
                 'email': usuario.email, 'foto': foto.url if foto else '',
                 'aprovado': usuario.is_aprovado,
                 'is_current_user': bool(request and usuario.pk == request.user.pk),
                 'cor_avatar': obj.cor_avatar}
    else:
        usuario = obj.usuario
        foto = obj.foto_perfil
        dados = {'id': obj.pk, 'first_name': usuario.first_name,
                 'last_name': usuario.last_name, 'nome': usuario.get_full_name(),
                 'email': usuario.email, 'cpf': obj.cpf,
                 'foto': foto.url if foto else '', 'aprovado': usuario.is_aprovado}
        if hasattr(obj, 'cor_avatar'):
            dados['cor_avatar'] = obj.cor_avatar
        if tipo == 'motorista' and incluir_veiculos:
            veiculos = obj.veiculos.order_by('modelo', 'placa')
            dados['veiculos'] = [{
                'id': veiculo.pk,
                'modelo': veiculo.modelo,
                'placa': veiculo.placa,
                'cor': veiculo.cor,
                'capacidade': veiculo.capacidade,
                'foto': veiculo.foto.url if veiculo.foto else '',
            } for veiculo in veiculos]
    dados['deleted_at'] = obj.deleted_at.isoformat() if obj.deleted_at else None
    return dados


@login_required(login_url='login')
def api_usuarios(request, tipo, obj_id=None):
    """CRUD JSON usado pela tela institucional; mantém regras e dados no servidor."""
    if not hasattr(request.user, 'instituicao'):
        return JsonResponse({'erro': 'Acesso permitido apenas à instituição.'}, status=403)
    if tipo not in {'aluno', 'motorista', 'responsavel', 'instituicao'}:
        return JsonResponse({'erro': 'Categoria inválida.'}, status=404)
    model = {'aluno': Aluno, 'motorista': Motorista, 'responsavel': Responsavel,
             'instituicao': Instituicao}[tipo]
    excluidos = request.GET.get('deleted') == '1'
    qs = model.objects.all()
    if tipo == 'aluno':
        qs = qs.filter(is_aprovado=True, deleted_at__isnull=not excluidos).select_related('responsavel__usuario').order_by('nome')
    elif tipo == 'instituicao':
        qs = qs.filter(usuario__is_aprovado=True, deleted_at__isnull=not excluidos).select_related('usuario').order_by(
            'usuario__first_name', 'usuario__last_name'
        )
    else:
        qs = qs.filter(usuario__is_aprovado=True, deleted_at__isnull=not excluidos).select_related('usuario').order_by('usuario__first_name', 'usuario__last_name')

    if request.method == 'GET' and obj_id is None:
        termo = request.GET.get('q', '').strip()
        if termo:
            if tipo == 'aluno':
                condicao = (Q(nome__icontains=termo)
                            | Q(responsavel__usuario__first_name__icontains=termo)
                            | Q(responsavel__usuario__last_name__icontains=termo)
                            | Q(responsavel__usuario__email__icontains=termo))
            elif tipo == 'instituicao':
                condicao = (Q(usuario__first_name__icontains=termo)
                            | Q(usuario__last_name__icontains=termo)
                            | Q(usuario__email__icontains=termo))
            else:
                condicao = (Q(usuario__first_name__icontains=termo)
                            | Q(usuario__last_name__icontains=termo)
                            | Q(usuario__email__icontains=termo)
                            | Q(cpf__icontains=termo))
            if termo.isdigit():
                condicao |= Q(pk=int(termo))
            qs = qs.filter(condicao)
        paginator = Paginator(qs, 8)
        try:
            page = paginator.page(request.GET.get('page', 1))
        except (EmptyPage, TypeError, ValueError):
            page = paginator.page(paginator.num_pages or 1)
        return JsonResponse({'results': [_usuario_json(tipo, item, request) for item in page.object_list],
                             'page': page.number, 'pages': paginator.num_pages,
                             'total': paginator.count})
    if request.method == 'GET' and obj_id is not None:
        return JsonResponse(_usuario_json(
            tipo, get_object_or_404(qs, pk=obj_id), request,
            incluir_veiculos=(tipo in {'motorista', 'aluno'}),
        ))
    if request.method not in {'POST', 'DELETE'}:
        return HttpResponseNotAllowed(['GET', 'POST', 'DELETE'])

    if request.method == 'DELETE':
        item = get_object_or_404(qs, pk=obj_id)
        if tipo == 'instituicao' and item.usuario_id == request.user.pk:
            return JsonResponse({'erro': 'Não é possível excluir a própria conta institucional.'}, status=409)
        if tipo == 'motorista':
            from transporte.models import Rota
            if Rota.objects.filter(motorista=item, ativa=True).exists():
                return JsonResponse({'erro': 'Não é possível excluir um motorista com viagem ativa.'}, status=409)
        if tipo == 'aluno':
            from transporte.models import Rota
            if Rota.objects.filter(ativa=True, veiculo__alunos_autorizados=item).exists():
                return JsonResponse({'erro': 'Não é possível excluir um aluno vinculado a uma viagem ativa.'}, status=409)
            item.vinculos_transporte.filter(ativo=True).update(ativo=False)
            item.veiculos.clear()
        item.deleted_at = timezone.now()
        item.save(update_fields=['deleted_at'])
        if tipo in {'motorista', 'responsavel', 'instituicao'}:
            item.usuario.is_active = False
            item.usuario.save(update_fields=['is_active'])
        return JsonResponse({'mensagem': 'Usuário movido para excluídos com sucesso.'})

    criando = obj_id is None
    if not criando:
        item = get_object_or_404(qs, pk=obj_id)
    data = request.POST
    nome, sobrenome = data.get('first_name', '').strip(), data.get('last_name', '').strip()
    foto = request.FILES.get('foto_perfil')
    remover_foto = data.get('remover_foto') == '1'
    cor_avatar = data.get('cor_avatar', '')
    if foto and not (_imagem_valida(foto) if criando else _imagem_perfil_edicao_valida(foto)):
        mensagem = 'Envie uma imagem PNG ou JPEG válida com no máximo 2 MB.' if not criando else 'A foto deve ser JPEG, PNG ou WebP válida e ter até 5 MB.'
        return JsonResponse({'erro': mensagem}, status=400)
    try:
        with transaction.atomic():
            if tipo == 'aluno':
                nome_aluno = data.get('nome', '').strip()
                data_nascimento = parse_data_nascimento(data.get('data_nascimento'))
                if len(nome_aluno) < 2 or len(nome_aluno) > 100 or data_nascimento is None:
                    return JsonResponse({'erro': 'Informe nome válido e uma data de nascimento válida anterior a hoje.'}, status=400)
                if criando:
                    if not data.get('termo_consentimento') or not foto or not data.get('foto_base64'):
                        return JsonResponse({'erro': 'Consentimento, captura facial e foto de perfil são obrigatórios para cadastrar aluno.'}, status=400)
                    try:
                        formato, imagem_b64 = data['foto_base64'].split(';base64,', 1)
                        extensao = formato.split('/')[-1].lower()
                        if extensao not in {'jpeg', 'png'}:
                            raise ValueError
                        bytes_faciais = base64.b64decode(imagem_b64, validate=True)
                        if len(bytes_faciais) > 8 * 1024 * 1024:
                            raise ValueError
                    except (ValueError, TypeError):
                        return JsonResponse({'erro': 'A captura facial deve ser uma imagem JPEG ou PNG válida, de até 8 MB.'}, status=400)
                    from alunos.views import codificar_foto_aluno
                    try:
                        dados_faciais = codificar_foto_aluno(ContentFile(bytes_faciais, name=f'captura_faciais.{extensao}'))
                    except ValueError as exc:
                        return JsonResponse({'erro': str(exc)}, status=400)
                    responsavel = get_object_or_404(Responsavel, pk=data.get('responsavel_id'), usuario__is_aprovado=True)
                    item = Aluno(nome=nome_aluno, data_nascimento=data_nascimento, responsavel=responsavel,
                                 dados_faciais=dados_faciais, termo_consentimento=True, is_aprovado=True)
                else:
                    item.nome, item.data_nascimento = nome_aluno, data_nascimento
                if foto:
                    item.foto_perfil = foto
                elif not criando and not item.foto_perfil:
                    return JsonResponse({'erro': 'A foto do aluno é obrigatória para identificação. Envie uma foto antes de salvar.'}, status=400)
                item.save()
                if data.get('atualizar_veiculos') == '1':
                    veiculos_selecionados = Veiculo.objects.filter(pk__in=data.getlist('veiculos'))
                    item.veiculos.set(veiculos_selecionados)
            else:
                email = data.get('email', '').strip().lower()
                if not nome or not sobrenome or len(nome) > 150 or len(sobrenome) > 150:
                    return JsonResponse({'erro': 'Informe nome e sobrenome (até 150 caracteres).'}, status=400)
                try:
                    validate_email(email)
                except ValidationError:
                    return JsonResponse({'erro': 'Informe um e-mail válido.'}, status=400)
                if tipo == 'responsavel' and not foto and (criando or remover_foto or not item.foto_perfil):
                    return JsonResponse({'erro': 'A foto de perfil é obrigatória para responsáveis.'}, status=400)
                cpf = ''
                if tipo != 'instituicao':
                    cpf = re.sub(r'\D', '', data.get('cpf', ''))
                    if len(cpf) != 11 or model.objects.filter(cpf=cpf).exclude(pk=None if criando else item.pk).exists():
                        return JsonResponse({'erro': 'CPF inválido ou já cadastrado.'}, status=400)
                usuario_atual = None if criando else item.usuario
                if Usuario.objects.filter(email=email).exclude(pk=None if criando else usuario_atual.pk).exists():
                    return JsonResponse({'erro': 'Este e-mail já está cadastrado.'}, status=400)
                if criando:
                    senha = data.get('senha', '')
                    if not _senha_valida(senha):
                        return JsonResponse({'erro': 'A senha não atende aos requisitos.'}, status=400)
                    usuario = Usuario.objects.create_user(username=email, email=email, password=senha,
                        first_name=nome, last_name=sobrenome, is_aprovado=True)
                    item = (Instituicao(usuario=usuario, foto_perfil=foto)
                            if tipo == 'instituicao'
                            else model(usuario=usuario, cpf=cpf, foto_perfil=foto))
                else:
                    usuario = item.usuario
                    usuario.first_name, usuario.last_name, usuario.email, usuario.username = nome, sobrenome, email, email
                    usuario.save()
                    if tipo != 'instituicao':
                        item.cpf = cpf
                if foto:
                    item.foto_perfil = foto
                elif remover_foto and getattr(item, 'foto_perfil', None):
                    item.foto_perfil.delete(save=False)
                    item.foto_perfil = None
                if hasattr(item, 'cor_avatar') and cor_avatar in {cor for cor, _ in CORES_AVATAR}:
                    item.cor_avatar = cor_avatar
                item.save()
                if tipo == 'motorista' and data.get('atualizar_veiculos') == '1':
                    item.veiculos.set(Veiculo.objects.filter(pk__in=data.getlist('veiculos')))
        return JsonResponse({'mensagem': 'Cadastro salvo com sucesso.', 'item': _usuario_json(tipo, item, request)}, status=201 if criando else 200)
    except Exception as exc:
        if str(exc) and exc.__class__.__name__ in {'IntegrityError', 'ValidationError'}:
            return JsonResponse({'erro': 'Não foi possível salvar. Verifique se e-mail e CPF são únicos.'}, status=400)
        return JsonResponse({'erro': 'Não foi possível salvar os dados. Tente novamente.'}, status=400)


@login_required(login_url='login')
def api_veiculos_disponiveis(request):
    if not hasattr(request.user, 'instituicao'):
        return JsonResponse({'erro': 'Acesso permitido apenas à instituição.'}, status=403)
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])
    veiculos = Veiculo.objects.order_by('modelo', 'placa')
    return JsonResponse({'results': [{
        'id': veiculo.pk,
        'modelo': veiculo.modelo,
        'placa': veiculo.placa,
        'cor': veiculo.cor,
        'capacidade': veiculo.capacidade,
        'foto': veiculo.foto.url if veiculo.foto else '',
    } for veiculo in veiculos]})


@login_required(login_url='login')
def api_restaurar_usuario(request, tipo, obj_id):
    if not hasattr(request.user, 'instituicao'):
        return JsonResponse({'erro': 'Acesso permitido apenas à instituição.'}, status=403)
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    modelos = {'aluno': Aluno, 'motorista': Motorista, 'responsavel': Responsavel,
               'instituicao': Instituicao}
    model = modelos.get(tipo)
    if model is None:
        return JsonResponse({'erro': 'Categoria inválida.'}, status=404)
    item = get_object_or_404(model, pk=obj_id, deleted_at__isnull=False)
    with transaction.atomic():
        item.deleted_at = None
        item.save(update_fields=['deleted_at'])
        if tipo != 'aluno':
            usuario = item.usuario
            usuario.is_active = True
            usuario.save(update_fields=['is_active'])
    return JsonResponse({'mensagem': 'Usuário restaurado com sucesso.'})


@login_required(login_url='login')
def api_redefinir_senha_usuario(request, tipo, obj_id):
    if not hasattr(request.user, 'instituicao'):
        return JsonResponse({'erro': 'Acesso permitido apenas à instituição.'}, status=403)
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if tipo not in {'motorista', 'responsavel', 'instituicao'}:
        return JsonResponse({'erro': 'A redefinição de senha não está disponível para esta categoria.'}, status=400)
    usuario = get_object_or_404(Usuario, **{
        'is_aprovado': True,
        'is_active': True,
        f'{tipo}__deleted_at__isnull': True,
        f'{tipo}__pk': obj_id,
    })
    senha = request.POST.get('senha', '')
    confirmar_senha = request.POST.get('confirmar_senha', '')
    if senha != confirmar_senha:
        return JsonResponse({'erro': 'As senhas não coincidem.'}, status=400)
    if not _senha_valida(senha):
        return JsonResponse({'erro': 'A senha deve ter ao menos 8 caracteres, letras maiúsculas e minúsculas, número e símbolo.'}, status=400)
    usuario.set_password(senha)
    usuario.save(update_fields=['password'])
    return JsonResponse({'mensagem': 'Senha redefinida com sucesso.'})


@login_required(login_url='login')
def api_auditoria(request):
    if not hasattr(request.user, 'instituicao'):
        return JsonResponse({'erro': 'Acesso permitido apenas à instituição.'}, status=403)
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])
    registros = RegistroAuditoria.objects.select_related('usuario').all()
    termo = request.GET.get('q', '').strip()
    if termo:
        registros = registros.filter(
            Q(usuario_email__icontains=termo)
            | Q(usuario__first_name__icontains=termo)
            | Q(usuario__last_name__icontains=termo)
            | Q(acao__icontains=termo)
            | Q(caminho__icontains=termo)
        )
    paginator = Paginator(registros, 20)
    try:
        page = paginator.page(request.GET.get('page', 1))
    except (EmptyPage, TypeError, ValueError):
        page = paginator.page(paginator.num_pages or 1)
    results = []
    for registro in page.object_list:
        nome = registro.usuario.get_full_name() if registro.usuario else ''
        results.append({
            'id': registro.pk,
            'usuario': nome or registro.usuario_email or 'Usuário removido',
            'email': registro.usuario_email,
            'acao': registro.acao,
            'caminho': registro.caminho,
            'metodo': registro.metodo,
            'status_code': registro.status_code,
            'ip': registro.ip or '',
            'criado_em': registro.criado_em.isoformat(),
        })
    return JsonResponse({
        'results': results,
        'page': page.number,
        'pages': paginator.num_pages,
        'total': paginator.count,
    })

@login_required(login_url='login')
def deletar_usuario(request, tipo, obj_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')

    modelos = {'responsavel': Responsavel, 'motorista': Motorista,
               'aluno': Aluno, 'instituicao': Instituicao}
    model = modelos.get(tipo)
    if model is None:
        return redirect('painel_usuarios')
    perfil = get_object_or_404(model, pk=obj_id, deleted_at__isnull=True)
    if tipo == 'instituicao' and perfil.usuario_id == request.user.pk:
        messages.error(request, 'Não é possível excluir a própria conta institucional.')
        return redirect('painel_usuarios')
    if tipo == 'aluno':
        from transporte.models import Rota
        if Rota.objects.filter(ativa=True, veiculo__alunos_autorizados=perfil).exists():
            messages.error(request, 'Não é possível excluir um aluno vinculado a uma viagem em andamento.')
            return redirect('painel_usuarios')
        perfil.vinculos_transporte.filter(ativo=True).update(ativo=False)
        perfil.veiculos.clear()
    perfil.deleted_at = timezone.now()
    perfil.save(update_fields=['deleted_at'])
    if tipo != 'aluno':
        perfil.usuario.is_active = False
        perfil.usuario.save(update_fields=['is_active'])

    messages.success(request, 'Usuário movido para excluídos com sucesso.')
    return redirect('painel_usuarios')
