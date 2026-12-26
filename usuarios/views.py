from django.conf import settings
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.http import Http404, HttpResponseNotAllowed, JsonResponse
from django.views.decorators.cache import never_cache
from core.imagens import definir_foto, erro_foto, remover_foto as remover_foto_perfil, url_miniatura
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from .models import Usuario, Instituicao, Responsavel, Motorista, RegistroAuditoria, CORES_AVATAR, DadosInstituicao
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
from datetime import datetime, timedelta
from . import notificacoes as servico, privacidade as regras_privacidade
from .context_processors import preparar
from django.core.files.base import ContentFile
from alunos.models import Aluno, TermoConsentimento
from alunos import termos as regras_termo
from core.envio import sem_recarregar
from transporte.pedidos import ler_vinculos, montar_opcoes
from alunos.validators import parse_data_nascimento
from transporte.models import (
    ProgramacaoTransporte, Rota, Veiculo, Viagem,
)
from .atualizacao import versao_do_motorista, versao_do_responsavel
from transporte.services import (
    AVISO_ANTES_DA_SAIDA, LONGE_DO_DESTINO_METROS, contar_alunos_a_bordo, distancia_ate_o_destino, criar_vinculo_transporte, escala_do_motorista,
    gerar_viagens_programadas, liberada_em, processar_rotas_sem_gps,
)

from monitoramento.models import Evento, OcorrenciaTransporte
from .dashboard import (
    contexto_dashboard_responsavel,
    painel_instituicao,
    viagens_de_hoje_da_familia,
    data_por_extenso,
    tendencia_eventos_dashboard,
)
from PIL import Image, UnidentifiedImageError


def _senha_valida(senha):
    return bool(re.match(r'^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[^A-Za-z\d]).{8,}$', senha or ''))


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
                if regras_privacidade.precisa_confirmar(usuario):
                    request.session[regras_privacidade.CHAVE_SESSAO] = True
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
                elif foto and erro_foto(foto):
                    messages.error(request, erro_foto(foto))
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
                            definir_foto(perfil, 'foto_perfil', foto)
                        elif perfil and remover_foto and perfil.foto_perfil:
                            remover_foto_perfil(perfil, 'foto_perfil', apagar_arquivos=True)
                        if perfil and hasattr(perfil, 'cor_avatar'):
                            perfil.cor_avatar = cor_avatar
                        if perfil:
                            perfil.save()
                    messages.success(request, 'Perfil atualizado com sucesso.')
                    return redirect('home')

    return render(request, 'usuarios/editar_perfil.html', {
        'perfil': perfil,
        'tipo_perfil': tipo_perfil,
        'contato_privacidade': DadosInstituicao.atual().privacidade_email,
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
        # A página chega só com o esboço; os números vêm de api_dashboard_painel.
        return render(request, 'usuarios/home_instituicao.html', {
            'periodos': (('hoje', 'Hoje'), ('7', '7 dias'), ('30', '30 dias'), ('90', '90 dias')),
        })

    elif hasattr(usuario, 'motorista'):
        motorista = usuario.motorista
        processar_rotas_sem_gps(motorista_id=motorista.pk)
        hoje = timezone.localdate()
        gerar_viagens_programadas(hoje)
        
        #busca a rota ativa (se existir)
        rota_ativa = Rota.objects.filter(
            motorista=motorista, ativa=True,
        ).select_related('veiculo', 'viagem__programacao__rota').first()
        ultima_localizacao = (
            rota_ativa.coordenadas.order_by('-timestamp').first()
            if rota_ativa else None
        )
        
        viagens_programadas = list(Viagem.objects.filter(
            Viagem.do_motorista(motorista),
            data=hoje,
            status=Viagem.STATUS_PROGRAMADA,
        ).select_related('programacao__veiculo', 'programacao__rota', 'veiculo').order_by(
            'horario_saida', 'pk',
        ))
        # Como num aplicativo de corrida: a próxima viagem avisa 10 minutos antes e o botão
        # de iniciar aparece no horário da saída. O motorista não escolhe ônibus nem viagem.
        agora = timezone.now()

        def saida_de(viagem):
            return timezone.make_aware(datetime.combine(viagem.data, viagem.horario_saida))

        # A que passou do horário de chegada sem ser iniciada não é mais oferecida.
        viagens_programadas = [
            viagem for viagem in viagens_programadas
            if saida_de(viagem) + timedelta(minutes=viagem.programacao.duracao_minutos) > agora
        ]
        proxima = viagens_programadas[0] if viagens_programadas else None
        if proxima:
            proxima.saida = saida_de(proxima)
            proxima.liberada_em = liberada_em(proxima)
            proxima.aviso_em = proxima.saida - AVISO_ANTES_DA_SAIDA
            proxima.liberada = proxima.liberada_em <= agora
            proxima.prestes = proxima.aviso_em <= agora
            proxima.atraso = max(0, int((agora - proxima.saida).total_seconds() // 60))
        escala = escala_do_motorista(motorista, hoje)
        # Sem mais viagens hoje: a próxima de outro dia, para ele saber quando volta.
        proximo_dia = None
        if not proxima:
            for dia in escala[1:]:
                ativas = [v for v in dia['viagens'] if v.status != Viagem.STATUS_CANCELADA]
                if ativas:
                    proximo_dia = {'nome': dia['nome'], 'data': dia['data'], 'viagem': ativas[0]}
                    break

        contexto = {
            'rota_ativa': rota_ativa,
            'versao_inicio': '' if rota_ativa and not rota_ativa.interrompida else versao_do_motorista(motorista),
            'ultima_localizacao': ultima_localizacao,
            # Longe do destino, o encerramento pede o motivo (vira ocorrência para a instituição).
            'encerrar_com_motivo': bool(rota_ativa and not rota_ativa.interrompida and (
                request.GET.get('encerrar') == 'motivo'
                or (distancia_ate_o_destino(rota_ativa, ultima_localizacao) or 0) > LONGE_DO_DESTINO_METROS
            )),
            'viagens_programadas': viagens_programadas,
            'proxima': proxima,
            'proximo_dia': proximo_dia,
            'aviso_minutos': int(AVISO_ANTES_DA_SAIDA.total_seconds() // 60),
            'escala': escala,
            'ocorrencias_pendentes': servico.ocorrencias_do_motorista(motorista).filter(justificativa='').count(),
            'ocorrencias_da_viagem': (
                OcorrenciaTransporte.objects.filter(viagem=rota_ativa.viagem, justificativa='').count()
                if rota_ativa and rota_ativa.viagem_id else 0
            ),
            'linha_ativa': rota_ativa.viagem.programacao.rota if rota_ativa and rota_ativa.viagem_id else None,
            'alunos_a_bordo': contar_alunos_a_bordo(rota_ativa) if rota_ativa else 0,
            # A câmera não reconhece mais quem teve a autorização revogada: a saída é registrada à mão.
            'revogados_a_bordo': [
                aluno for aluno in regras_termo.revogado_a_bordo().filter(eventos__rota=rota_ativa).distinct()
                if regras_termo.esta_a_bordo(aluno)
            ] if rota_ativa else [],
            'concluidas_hoje': Viagem.objects.filter(
                Viagem.do_motorista(motorista), data=hoje, status=Viagem.STATUS_CONCLUIDA,
            ).count(),
        }
        return render(request, 'usuarios/home_motorista.html', contexto)

    elif hasattr(usuario, 'responsavel'):
        regras_termo.concluir_revogacoes()
        return render(
            request,
            'usuarios/home_responsavel.html',
            {
                **contexto_dashboard_responsavel(usuario.responsavel),
                'viagens_hoje': (viagens_hoje := viagens_de_hoje_da_familia(usuario.responsavel)),
                'versao_inicio': versao_do_responsavel(usuario.responsavel, cartoes=viagens_hoje),
                'hoje_rotulo': data_por_extenso(timezone.localdate()),
            },
        )

    # Caso o usuário não tenha perfil (erro de cadastro)
    return render(request, 'usuarios/home_generica.html')


@login_required(login_url='login')
@never_cache
def api_dashboard_painel(request):
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return JsonResponse({'erro': 'Acesso permitido apenas à instituição.'}, status=403)
    return JsonResponse(painel_instituicao(request.GET.get('periodo', '7')))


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

@sem_recarregar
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

        if erro_foto(foto):
            messages.error(request, erro_foto(foto))
            return render(request, 'usuarios/cadastro.html')

        if request.POST.get('ciencia') != 'on':
            messages.error(request, 'Confirme que leu o aviso de privacidade.')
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
                regras_privacidade.registrar_ciencia(novo_usuario)
                
                #cria o perfil e amarra ao login
                responsavel = Responsavel(usuario=novo_usuario, cpf=cpf_limpo, cor_avatar=cor_avatar)
                definir_foto(responsavel, 'foto_perfil', foto)
                responsavel.save()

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

    contexto = {
        'responsaveis_pendentes': responsaveis,
        'alunos_pendentes': alunos,
    }
    return render(request, 'usuarios/painel_aprovacoes.html', contexto)


@login_required(login_url='login')
def meus_alunos(request):
    """Todos os alunos do responsável, com a situação do cadastro e do transporte."""
    if not hasattr(request.user, 'responsavel'):
        return redirect('home')
    regras_termo.concluir_revogacoes()
    return render(request, 'usuarios/meus_alunos.html', contexto_dashboard_responsavel(request.user.responsavel))


@login_required(login_url='login')
def analisar_aluno_pendente(request, aluno_id):
    """Tela própria de aprovação: pedido do responsável, linha sugerida e ajustes."""
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    aluno = Aluno.objects.select_related('responsavel__usuario').filter(
        pk=aluno_id, is_aprovado=False, deleted_at__isnull=True,
    ).first()
    if aluno is None:
        messages.error(request, FORA_DA_FILA)
        return redirect(f"{reverse('painel_aprovacoes')}?categoria=aluno")
    Aluno.objects.filter(pk=aluno.pk).update(instituicao_notificacao_vista=True)
    termo = regras_termo.termo_atual(aluno)
    hoje = timezone.localdate()
    nascimento = aluno.data_nascimento
    return render(request, 'usuarios/analisar_aluno.html', {
        'aluno': aluno,
        'idade': hoje.year - nascimento.year - ((hoje.month, hoje.day) < (nascimento.month, nascimento.day)),
        'pedido': aluno.pedido_transporte,
        'termo': termo, 'demonstracao': settings.TERMOS_DEMONSTRACAO,
        'divergencia': regras_termo.divergencia(termo, aluno) if termo else '',
        'vinculos_familia': TermoConsentimento.VINCULOS,
        'opcoes': montar_opcoes(),
        'turnos_estudo': Aluno.TURNOS_ESTUDO,
        'carto_api_key': settings.CARTO_API_KEY,
    })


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
    # Da tela de análise a edição é feita num pop-up, sem recarregar e sem perder o que foi montado.
    em_json = 'application/json' in request.headers.get('Accept', '')
    if not 2 <= len(nome) <= 100 or data_nascimento is None:
        erro = 'Informe um nome válido e uma data de nascimento anterior a hoje.'
        if em_json:
            return JsonResponse({'erro': erro}, status=400)
        messages.error(request, erro)
        return redirect('editar_cadastro_pendente', tipo='aluno', obj_id=aluno.pk)
    aluno.nome = nome
    aluno.data_nascimento = data_nascimento
    aluno.save(update_fields=['nome', 'data_nascimento'])
    if em_json:
        hoje = timezone.localdate()
        idade = hoje.year - data_nascimento.year - ((hoje.month, hoje.day) < (data_nascimento.month, data_nascimento.day))
        return JsonResponse({
            'nome': aluno.nome, 'data_nascimento': data_nascimento.strftime('%d/%m/%Y'),
            'data_iso': data_nascimento.isoformat(), 'idade': idade,
            'divergencia': regras_termo.divergencia(termo, aluno) if (termo := regras_termo.termo_atual(aluno)) else '',
        })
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
    # O mesmo aviso no sininho também fica lido.
    servico.marcar_lidas(list(servico.visiveis(request.user).filter(chave=f'aprovacao:{aluno_id}')))
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': True})
    return redirect('home')


def _vincular_transporte(aluno, turno_estudo, vinculos_json):
    """Cria as reservas montadas pela instituição e aprova o aluno (dentro de uma transação)."""
    dias_selecionados = ler_vinculos(vinculos_json, turno_estudo)
    aluno.turno_estudo = turno_estudo
    veiculos_vinculados = set()
    for (dia, _), (programacao, embarque, desembarque) in sorted(
        dias_selecionados.items(), key=lambda par: par[0],
    ):
        criar_vinculo_transporte(
            aluno=aluno,
            programacao=programacao,
            dia_semana=dia,
            ponto_embarque=embarque,
            ponto_desembarque=desembarque,
            permitir_aluno_pendente=True,
        )
        veiculos_vinculados.add(programacao.veiculo_id)
    agora = timezone.now()
    aluno.is_aprovado = True
    aluno.responsavel_aprovacao_notificada = False
    aluno.responsavel_aprovacao_enviada_em = agora
    aluno.instituicao_notificacao_vista = True
    aluno.save(update_fields=[
        'turno_estudo', 'is_aprovado', 'responsavel_aprovacao_notificada',
        'responsavel_aprovacao_enviada_em', 'instituicao_notificacao_vista',
    ])
    aluno.veiculos.set(Veiculo.objects.filter(pk__in=veiculos_vinculados))


FORA_DA_FILA = 'Este cadastro não está mais na fila: já foi aprovado, recusado ou cancelado pelo responsável.'


def _erro_de_vinculo(erro):
    if isinstance(erro, ValidationError):
        return ' '.join(erro.messages)
    if isinstance(erro, ProgramacaoTransporte.DoesNotExist):
        return 'Uma programação selecionada não está mais disponível.'
    return 'Confira as programações e os pontos selecionados.'


@login_required(login_url='login')
@sem_recarregar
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
    if tipo == 'aluno' and not Aluno.objects.filter(pk=obj_id, **filtro_pendente).exists():
        messages.error(request, FORA_DA_FILA)
        return redirect(url_painel)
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
            with transaction.atomic():
                obj = Aluno.objects.select_for_update().get(pk=obj.pk, is_aprovado=False)
                _vincular_transporte(obj, turno_estudo, request.POST.get('vinculos_transporte'))
                # Sem o termo assinado pelas duas partes, ninguém é aprovado. Fica por último: um erro antes não deixa arquivo solto.
                regras_termo.exigir_termo_para_aprovar(
                    obj, request.FILES.get('termo_final'), request.POST.get('termo_conferido') == 'on', request.user,
                )
        except Aluno.DoesNotExist:  # cancelado enquanto a aprovação era enviada
            messages.error(request, FORA_DA_FILA)
            return redirect(url_painel)
        except (KeyError, TypeError, ValueError, ProgramacaoTransporte.DoesNotExist, ValidationError) as erro:
            messages.error(request, _erro_de_vinculo(erro))
            if request.POST.get('origem') == 'analise':
                return redirect('analisar_aluno_pendente', aluno_id=obj.pk)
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
        # Só cadastro pendente é reprovado: apagar uma conta em uso levaria junto os alunos.
        obj = get_object_or_404(Responsavel, id=obj_id, usuario__is_aprovado=False, deleted_at__isnull=True)
        regras_privacidade.eliminar_conta(obj)
    elif tipo == 'motorista':
        obj = get_object_or_404(Motorista, id=obj_id, usuario__is_aprovado=False, deleted_at__isnull=True)
        regras_privacidade.eliminar_conta(obj)
    elif tipo == 'aluno':
        # Só cadastro pendente é reprovado; aluno aprovado sai pela exclusão ou pela revogação.
        obj = Aluno.objects.filter(id=obj_id, is_aprovado=False, deleted_at__isnull=True).first()
        if obj is None:
            messages.error(request, FORA_DA_FILA)
            return redirect(url_painel)
        regras_termo.remover_cadastro(obj)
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
    chave = 'novo' if obj_id is None and modo == 'form' else 'senha' if modo == 'senha' else 'editar'
    titulo, subtitulo = titulos[chave]
    # O rastro volta para a aba deste tipo de usuário (ou para a lista exata de onde se veio).
    url_lista = f"{reverse('painel_usuarios')}?categoria={tipo}"
    request.migalhas = [
        {'rotulo': 'Início', 'url': reverse('home'), 'pronta': True},
        {'rotulo': 'Usuários', 'url': url_lista},
        {'rotulo': titulo, 'url': ''},
    ]
    contexto = {
        'modo': modo, 'tipo': tipo, 'obj_id': obj_id or '',
        'titulo_pagina': titulo, 'subtitulo_pagina': subtitulo, 'url_lista': url_lista,
    }
    if tipo == 'aluno' and chave == 'novo':
        # O aluno é cadastrado em etapas, com o termo de consentimento antes do rosto.
        termo = request.GET.get('termo', '')
        return redirect(f"{reverse('cadastro_aluno')}{f'?termo={termo}' if termo.isdecimal() else ''}")
    return render(request, 'usuarios/painel_usuarios.html', contexto)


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
                 'foto': url_miniatura(foto), 'aprovado': obj.is_aprovado,
                  'termo_consentimento': obj.termo_consentimento}
        if request and incluir_veiculos:
            termo = regras_termo.termo_atual(obj)
            dados['termo'] = {
                'codigo': termo.codigo, 'situacao': termo.get_situacao_display(), 'vinculo': termo.get_vinculo_display(),
                'url': reverse('termo_detalhe', args=(termo.pk,)),
                'documento': reverse('termo_arquivo', args=(termo.pk, termo.documento)) if termo.documento else '',
            } if termo else None
        dados['turno_estudo'] = obj.get_turno_estudo_display() if obj.turno_estudo else ''
        if incluir_veiculos:
            dados['veiculos'] = [{
                'id': veiculo.pk, 'modelo': veiculo.modelo, 'placa': veiculo.placa,
                'cor': veiculo.cor, 'foto': url_miniatura(veiculo.foto),
            } for veiculo in obj.veiculos.order_by('modelo', 'placa')]
            dados['viagens_semana'] = obj.vinculos_transporte.filter(ativo=True).count()
    elif tipo == 'instituicao':
        usuario = obj.usuario
        foto = obj.foto_perfil
        dados = {'id': obj.pk, 'first_name': usuario.first_name,
                 'last_name': usuario.last_name, 'nome': usuario.get_full_name(),
                 'email': usuario.email, 'foto': url_miniatura(foto),
                 'aprovado': usuario.is_aprovado,
                 'is_current_user': bool(request and usuario.pk == request.user.pk),
                 'cor_avatar': obj.cor_avatar}
    else:
        usuario = obj.usuario
        foto = obj.foto_perfil
        dados = {'id': obj.pk, 'first_name': usuario.first_name,
                 'last_name': usuario.last_name, 'nome': usuario.get_full_name(),
                 'email': usuario.email, 'cpf': obj.cpf,
                 'foto': url_miniatura(foto), 'aprovado': usuario.is_aprovado}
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
                'foto': url_miniatura(veiculo.foto),
            } for veiculo in veiculos]
    if tipo != 'aluno':
        lido = obj.usuario.ciencia_aviso_em
        dados['aviso_lido_em'] = f'{timezone.localtime(lido):%d/%m/%Y %H:%M}' if lido else ''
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

    if tipo != 'aluno':
        qs = qs.exclude(usuario__email__endswith=regras_privacidade.DOMINIO_REMOVIDO)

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
            regras_termo.encerrar_cadastro(item)
            return JsonResponse({'mensagem': 'Aluno excluído. O rosto e as fotos foram apagados.'})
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
    if foto and erro_foto(foto):
        return JsonResponse({'erro': erro_foto(foto)}, status=400)
    try:
        with transaction.atomic():
            if tipo == 'aluno':
                nome_aluno = data.get('nome', '').strip()
                data_nascimento = parse_data_nascimento(data.get('data_nascimento'))
                termo = regras_termo.termo_para_cadastro(data.get('termo_id')) if criando else None
                if criando:
                    if termo is None:
                        return JsonResponse({'erro': 'Conclua o termo de consentimento assinado antes de cadastrar o aluno.'}, status=400)
                    # Nome, nascimento e responsável vêm do termo assinado, nunca do formulário.
                    nome_aluno, data_nascimento = termo.aluno_nome, termo.aluno_nascimento
                if len(nome_aluno) < 2 or len(nome_aluno) > 100 or data_nascimento is None:
                    return JsonResponse({'erro': 'Informe nome válido e uma data de nascimento válida anterior a hoje.'}, status=400)
                if criando:
                    if not foto or not data.get('foto_base64'):
                        return JsonResponse({'erro': 'A captura facial e a foto de perfil são obrigatórias para cadastrar aluno.'}, status=400)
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
                    responsavel = termo.responsavel
                    # Todo aluno tem transporte: o cadastro da instituição já sai com as reservas montadas.
                    turno_estudo = data.get('turno_estudo', '')
                    if turno_estudo not in dict(Aluno.TURNOS_ESTUDO):
                        return JsonResponse({'erro': 'Selecione o turno de estudo do aluno.'}, status=400)
                    item = Aluno(nome=nome_aluno, data_nascimento=data_nascimento, responsavel=responsavel,
                                 dados_faciais=dados_faciais, termo_consentimento=True, is_aprovado=False)
                else:
                    item.nome, item.data_nascimento = nome_aluno, data_nascimento
                if foto:
                    definir_foto(item, 'foto_perfil', foto)
                elif not criando and not item.foto_perfil:
                    return JsonResponse({'erro': 'A foto do aluno é obrigatória para identificação. Envie uma foto antes de salvar.'}, status=400)
                item.save()
                if criando:
                    try:
                        regras_termo.vincular_ao_aluno(termo, item)
                        _vincular_transporte(item, turno_estudo, data.get('vinculos_transporte'))
                    except (KeyError, TypeError, ValueError, ProgramacaoTransporte.DoesNotExist, ValidationError) as erro:
                        transaction.set_rollback(True)
                        # O banco desfaz o cadastro, mas as fotos já foram gravadas.
                        for arquivo in (item.foto_perfil, item.foto_perfil_mini):
                            if arquivo:
                                arquivo.storage.delete(arquivo.name)
                        return JsonResponse({'erro': _erro_de_vinculo(erro)}, status=400)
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
                    item = (Instituicao(usuario=usuario)
                            if tipo == 'instituicao'
                            else model(usuario=usuario, cpf=cpf))
                else:
                    usuario = item.usuario
                    usuario.first_name, usuario.last_name, usuario.email, usuario.username = nome, sobrenome, email, email
                    usuario.save()
                    if tipo != 'instituicao':
                        item.cpf = cpf
                if foto:
                    definir_foto(item, 'foto_perfil', foto)
                elif remover_foto and getattr(item, 'foto_perfil', None):
                    remover_foto_perfil(item, 'foto_perfil', apagar_arquivos=True)
                if hasattr(item, 'cor_avatar') and cor_avatar in {cor for cor, _ in CORES_AVATAR}:
                    item.cor_avatar = cor_avatar
                item.save()
                if tipo == 'motorista' and data.get('atualizar_veiculos') == '1':
                    item.veiculos.set(Veiculo.objects.filter(pk__in=data.getlist('veiculos')))
        if criando and tipo == 'aluno':
            return JsonResponse({
                'mensagem': 'Aluno cadastrado com o transporte definido.',
                'item': _usuario_json(tipo, item, request),
            }, status=201)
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
        'foto': url_miniatura(veiculo.foto),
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
    if tipo == 'aluno':
        return JsonResponse({
            'erro': 'O rosto e as fotos deste aluno foram apagados. Para voltar, faça um novo cadastro com um novo termo.',
        }, status=409)
    if regras_privacidade.foi_eliminado(item):
        return JsonResponse({'erro': 'Os dados desta conta já foram eliminados. Faça um novo cadastro.'}, status=409)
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


def _perfil_do_usuario(usuario):
    if usuario is None:
        return ''
    for perfil in ('instituicao', 'motorista', 'responsavel'):
        if hasattr(usuario, perfil):
            return perfil
    return 'admin' if usuario.is_superuser else ''


@login_required(login_url='login')
def api_auditoria(request):
    if not hasattr(request.user, 'instituicao'):
        return JsonResponse({'erro': 'Acesso permitido apenas à instituição.'}, status=403)
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])
    registros = RegistroAuditoria.objects.select_related(
        'usuario__instituicao', 'usuario__motorista', 'usuario__responsavel',
    ).all()
    agora = timezone.localtime()
    inicio_hoje = agora.replace(hour=0, minute=0, second=0, microsecond=0)
    periodos = {
        'hoje': inicio_hoje,
        'ontem': inicio_hoje - timedelta(days=1),
        '7': inicio_hoje - timedelta(days=6),
        '30': inicio_hoje - timedelta(days=29),
    }
    periodo = request.GET.get('periodo', '')
    if periodo == 'ontem':
        registros = registros.filter(criado_em__gte=periodos['ontem'], criado_em__lt=inicio_hoje)
    elif periodo in periodos:
        registros = registros.filter(criado_em__gte=periodos[periodo])
    resultado = request.GET.get('resultado', '')
    if resultado == 'sucesso':
        registros = registros.filter(status_code__lt=400)
    elif resultado == 'falha':
        registros = registros.filter(status_code__gte=400)
    tipo_acao = request.GET.get('tipo', '')
    if tipo_acao == 'acesso':
        registros = registros.filter(Q(acao__icontains='entrou') | Q(acao__icontains='saiu'))
    elif tipo_acao == 'exclusao':
        registros = registros.filter(Q(metodo='DELETE') | Q(acao__icontains='exclu'))
    elif tipo_acao == 'cadastro':
        registros = registros.filter(Q(acao__icontains='cadastr') | Q(acao__icontains='atualiz')
                                     | Q(acao__icontains='aprov') | Q(acao__icontains='restaur'))
    elif tipo_acao == 'senha':
        registros = registros.filter(acao__icontains='senha')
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
            'perfil': _perfil_do_usuario(registro.usuario),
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
        regras_termo.encerrar_cadastro(perfil)
        messages.success(request, 'Aluno excluído. O rosto e as fotos foram apagados.')
        return redirect('painel_usuarios')
    perfil.deleted_at = timezone.now()
    perfil.save(update_fields=['deleted_at'])
    if tipo != 'aluno':
        perfil.usuario.is_active = False
        perfil.usuario.save(update_fields=['is_active'])

    messages.success(request, 'Usuário movido para excluídos com sucesso.')
    return redirect('painel_usuarios')


NOTIFICACOES_POR_PAGINA = 10


def _somente_quem_recebe_notificacoes(view):
    def protegida(request, *args, **kwargs):
        if not servico.recebe_notificacoes(request.user):
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.path.endswith('/api/'):
                return JsonResponse({'erro': 'Acesso negado.'}, status=403)
            return redirect('home')
        return view(request, *args, **kwargs)
    return login_required(protegida, login_url='login')


@_somente_quem_recebe_notificacoes
def tela_notificacoes(request):
    da_instituicao = servico.e_da_instituicao(request.user)
    return render(request, 'usuarios/notificacoes.html', {
        'periodos': servico.PERIODOS,
        'rotulo_aguardando': servico.rotulo_aguardando(request.user),
        'da_instituicao': da_instituicao,
        'categorias': servico.categorias(request.user),
    })


def _situacao_da_notificacao(item):
    if item.requer_acao and item.resolvida_em is None:
        return 'aguardando'
    if item.requer_acao:
        return 'resolvida'
    return ''


@_somente_quem_recebe_notificacoes
def api_notificacoes(request):
    preparar(request)
    agora = timezone.now()
    base = servico.visiveis(request.user)
    try:
        dias = int(request.GET.get('dias', '30'))
    except ValueError:
        dias = 30
    if dias not in servico.PERIODOS:
        dias = 30
    # Pendências seguem visíveis em qualquer período, por mais antigas que sejam.
    itens = base.filter(
        Q(criada_em__gte=agora - timedelta(days=dias)) | Q(requer_acao=True, resolvida_em__isnull=True),
    )
    categoria = request.GET.get('categoria', '')
    if categoria in dict(servico.Notificacao.CATEGORIAS):
        itens = itens.filter(categoria=categoria)
    exibir = request.GET.get('exibir', 'nao_lidas')
    da_instituicao = servico.e_da_instituicao(request.user)
    if exibir not in ('nao_lidas', 'todas') and not (exibir == 'aguardando' and da_instituicao):
        exibir = 'nao_lidas'
    termo = servico.normalizar(request.GET.get('q', '')[:100])
    for palavra in termo.split():
        itens = itens.filter(texto_busca__contains=palavra)
    # Na aba "Aguardam ação" a situação já está definida; o filtro só vale nas outras.
    aguardando = itens.filter(requer_acao=True, resolvida_em__isnull=True)
    situacao = request.GET.get('situacao', '')
    if exibir != 'aguardando' and situacao == 'aguardando':
        itens = aguardando
    elif exibir != 'aguardando' and situacao == 'resolvidas':
        itens = itens.filter(requer_acao=True, resolvida_em__isnull=False)
    nao_lidas_filtradas = itens.filter(lida_em__isnull=True)
    contagens = {'nao_lidas': nao_lidas_filtradas.count(), 'todas': itens.count()}
    if da_instituicao:
        contagens['aguardando'] = aguardando.count()
    if exibir == 'aguardando':
        itens = aguardando
    elif exibir == 'nao_lidas':
        itens = nao_lidas_filtradas
    itens = itens.order_by('-criada_em', '-pk')
    pagina = Paginator(itens, NOTIFICACOES_POR_PAGINA).get_page(request.GET.get('pagina'))

    def quando(momento):
        return timezone.localtime(momento).strftime('%d/%m/%Y %H:%M') if momento else ''

    return JsonResponse({
        'itens': [{
            'id': item.pk, 'categoria': item.categoria, 'categoria_rotulo': item.get_categoria_display(),
            'nivel': item.nivel, 'titulo': item.titulo, 'mensagem': item.mensagem,
            'url': reverse('abrir_notificacao', args=(item.pk,)), 'lida': item.lida_em is not None,
            'situacao': _situacao_da_notificacao(item), 'criada_em': quando(item.criada_em),
            'resolvida_em': quando(item.resolvida_em),
        } for item in pagina.object_list],
        'pagina': pagina.number, 'paginas': pagina.paginator.num_pages, 'total': pagina.paginator.count,
        'contagens': contagens,
        'nao_lidas_total': base.filter(lida_em__isnull=True).count(),
    })


@_somente_quem_recebe_notificacoes
def abrir_notificacao(request, notificacao_id):
    item = get_object_or_404(servico.visiveis(request.user), pk=notificacao_id)
    servico.marcar_lidas([item])
    return redirect(item.url or 'notificacoes')


@_somente_quem_recebe_notificacoes
def marcar_notificacao_lida(request, notificacao_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    item = get_object_or_404(servico.visiveis(request.user), pk=notificacao_id)
    servico.marcar_lidas([item])
    return JsonResponse({'ok': True, 'nao_lidas_total': servico.visiveis(request.user).filter(lida_em__isnull=True).count()})


@_somente_quem_recebe_notificacoes
def marcar_todas_notificacoes_lidas(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    total = servico.marcar_lidas(list(servico.visiveis(request.user).filter(lida_em__isnull=True)))
    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({'ok': True, 'marcadas': total, 'nao_lidas_total': 0})
    return redirect('notificacoes')


@login_required(login_url='login')
def api_versao_inicio(request):
    """Versão do que a tela inicial mostra: quando muda, a tela se recarrega (ver atualizacao.py)."""
    from .atualizacao import versao_da_tela_inicial
    if hasattr(request.user, 'motorista'):
        processar_rotas_sem_gps(motorista_id=request.user.motorista.pk)
    return JsonResponse({'versao': versao_da_tela_inicial(request.user)})
