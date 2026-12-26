"""Telas do termo de consentimento: criar, assinar, devolver, revogar e a privacidade da família."""

import mimetypes
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from alunos import termos as regras
from alunos.models import Aluno, TermoConsentimento
from alunos.termo_pdf import gerar_relatorio, gerar_termo
from alunos.validators import erro_documento, ler_data, parse_data_nascimento
from core.envio import por_fetch, sem_recarregar
from monitoramento.models import Evento
from transporte.pedidos import montar_opcoes
from usuarios.models import DadosInstituicao, RegistroAuditoria, Responsavel
from usuarios.privacidade import VERSAO_AVISO
from usuarios.validacao import nome_valido

ETAPAS_FAMILIA = ('Dados do aluno', 'Termo assinado', 'Foto e rosto', 'Análise da instituição')
ETAPAS_INSTITUICAO = ('Dados do aluno', 'Termo assinado', 'Foto, rosto e transporte', 'Cadastro concluído')


def _da_instituicao(usuario):
    return hasattr(usuario, 'instituicao')


def _trilha(request, *itens):
    request.migalhas = [{'rotulo': 'Início', 'url': reverse('home'), 'pronta': True}] + [
        {'rotulo': rotulo, 'url': url} for rotulo, url in itens
    ]


def _termo_visivel(usuario, termo_id):
    """O termo, se for da família de quem pede ou se quem pede for da instituição. Senão, 404."""
    termo = get_object_or_404(
        TermoConsentimento.objects.select_related('aluno__responsavel', 'responsavel__usuario'), pk=termo_id,
    )
    if _da_instituicao(usuario):
        return termo
    dono = termo.aluno.responsavel_id if termo.aluno_id else termo.responsavel_id
    if hasattr(usuario, 'responsavel') and dono == usuario.responsavel.pk:
        return termo
    raise Http404()


def _auditar(request, acao):
    """Leituras de documentos também ficam registradas (o middleware só grava alterações)."""
    RegistroAuditoria.objects.create(
        usuario=request.user, usuario_email=request.user.email, acao=acao[:150], caminho=request.path_info[:255],
        metodo=request.method, status_code=200, ip=request.META.get('REMOTE_ADDR') or None,
        user_agent=request.META.get('HTTP_USER_AGENT', '')[:512],
    )


def _avisar_erro(request, erro):
    messages.error(request, ' '.join(erro.messages))


def _resposta_pdf(conteudo, nome):
    resposta = HttpResponse(conteudo, content_type='application/pdf')
    resposta['Content-Disposition'] = f'attachment; filename="{nome}"'
    resposta['Cache-Control'] = 'private, no-store'
    return resposta


def _no_assistente(termo, instituicao):
    """Cadastro ainda sem aluno, de quem está pedindo: continua no passo a passo."""
    if termo.aluno_id or not termo.em_preparo:
        return False
    return not instituicao or bool(termo.criado_por_id and hasattr(termo.criado_por, 'instituicao'))


def _etapa_liberada(termo, instituicao):
    """Até onde o cadastro já chegou: 1 dados, 2 termo, 3 foto e rosto."""
    if termo is None:
        return 1
    prontas = (termo.ASSINADO,) if instituicao else (termo.ENVIADO, termo.ASSINADO)
    return 3 if termo.situacao in prontas else 2


def _contexto_assinatura(termo, instituicao):
    """O que a parte de baixar, assinar e enviar precisa, no passo a passo e na tela do termo."""
    return {
        'termo': termo, 'da_instituicao': instituicao, 'demonstracao': settings.TERMOS_DEMONSTRACAO,
        'ja_enviado': _etapa_liberada(termo, instituicao) == 3,
    }


def _estado_do_cadastro(request, termo, instituicao):
    """Situação do cadastro para o passo a passo, que muda de etapa sem recarregar a página."""
    return {
        'termo': termo.pk, 'liberada': _etapa_liberada(termo, instituicao),
        'codigo': termo.codigo, 'aluno': termo.aluno_nome, 'nascimento': f'{termo.aluno_nascimento:%d/%m/%Y}', 'responsavel': termo.responsavel_nome,
        'assinatura': render_to_string('alunos/_assinar_termo.html', _contexto_assinatura(termo, instituicao), request=request),
        'urls': {
            'pagina': f"{reverse('cadastro_aluno')}?termo={termo.pk}",
            'concluir': reverse('api_usuarios', args=('aluno',)) if instituicao else reverse('cadastro_aluno_dados', args=(termo.pk,)),
            'descartar': reverse('termo_descartar', args=(termo.pk,)),
        },
    }


def _ler_dados_do_aluno(request, instituicao):
    """Primeira etapa: o que vai escrito no termo."""
    nome = ' '.join(request.POST.get('nome', '').split())
    nascimento = parse_data_nascimento(request.POST.get('data_nascimento'))
    if not nome_valido(nome, maximo=100):
        raise ValidationError('O nome deve ter entre 2 e 100 caracteres, só com letras.')
    if nascimento is None:
        raise ValidationError('Informe uma data de nascimento válida, anterior a hoje.')
    if instituicao:
        escolhido = request.POST.get('responsavel_id', '')
        responsavel = Responsavel.objects.filter(
            pk=int(escolhido) if escolhido.isdecimal() else 0, usuario__is_aprovado=True, deleted_at__isnull=True,
        ).select_related('usuario').first()
        if responsavel is None:
            raise ValidationError('Selecione um responsável com cadastro aprovado.')
    else:
        responsavel = request.user.responsavel
    return {'responsavel': responsavel, 'nome': nome, 'nascimento': nascimento, 'vinculo': request.POST.get('vinculo', '')}


# Os mais recentes ficam à mão no cadastro; a lista completa está em Instituição, Termos.
LIMITE_ANDAMENTO = 50


@login_required(login_url='login')
@sem_recarregar
def cadastro_aluno(request):
    """Cadastro do aluno em etapas, na mesma página, igual para os pais e a instituição.

    O POST é o da primeira etapa. O do termo vai para ``termo_detalhe`` e o da foto e do rosto,
    para ``cadastro_aluno_dados`` (pais) ou para a API de usuários (instituição).
    """
    instituicao = _da_instituicao(request.user)
    if not instituicao and not hasattr(request.user, 'responsavel'):
        messages.error(request, 'Apenas responsáveis e a instituição podem cadastrar alunos.')
        return redirect('home')
    if instituicao:
        _trilha(request, ('Usuários', f"{reverse('painel_usuarios')}?categoria=aluno"), ('Cadastrar aluno', ''))

    termo = None
    escolhido = request.POST.get('termo') or request.GET.get('termo') or ''
    if escolhido.isdecimal():
        termo = _termo_visivel(request.user, int(escolhido))
        if not _no_assistente(termo, instituicao):
            if por_fetch(request):
                messages.error(request, 'Este cadastro já foi concluído ou descartado. Comece um novo.')
                return redirect('cadastro_aluno')
            return redirect('termo_detalhe', termo_id=termo.pk)

    if request.method == 'POST':
        try:
            dados = _ler_dados_do_aluno(request, instituicao)
            if termo is None:
                termo = regras.criar_termo(usuario=request.user, **dados)
            elif not regras.atualizar_dados(termo, confirmado=request.POST.get('confirmar') == '1', **dados):
                aviso = 'O termo já enviado tem os dados antigos. Se continuar, ele será apagado e você vai assinar um novo.'
                if por_fetch(request):
                    return JsonResponse({'confirmar': aviso}, status=409)
                raise ValidationError(aviso)
        except ValidationError as erro:
            _avisar_erro(request, erro)
            return redirect('cadastro_aluno')
        if por_fetch(request):
            termo.refresh_from_db()
            return JsonResponse(_estado_do_cadastro(request, termo, instituicao))
        return redirect(f"{reverse('cadastro_aluno')}?termo={termo.pk}")

    em_andamento = TermoConsentimento.objects.filter(aluno__isnull=True).exclude(
        situacao__in=(TermoConsentimento.REVOGADO, TermoConsentimento.ENCERRADO),
    )
    if instituicao:
        em_andamento = em_andamento.filter(criado_por__instituicao__isnull=False)
    else:
        em_andamento = em_andamento.filter(responsavel=request.user.responsavel)
    total_andamento = em_andamento.count() if termo is None else 0
    return render(request, 'alunos/cadastro_aluno.html', {
        'termo': termo, 'da_instituicao': instituicao,
        'etapas': list(enumerate(ETAPAS_INSTITUICAO if instituicao else ETAPAS_FAMILIA, 1)),
        'estado': _estado_do_cadastro(request, termo, instituicao) if termo else None,
        'vinculos': TermoConsentimento.VINCULOS, 'total_andamento': total_andamento,
        'em_andamento': em_andamento.order_by('-criado_em', '-pk')[:LIMITE_ANDAMENTO] if total_andamento else [],
        'pendencias': DadosInstituicao.atual().pendencias() if termo is None else [],
        'responsaveis': Responsavel.objects.filter(
            usuario__is_aprovado=True, deleted_at__isnull=True,
        ).select_related('usuario').order_by('usuario__first_name', 'usuario__last_name') if instituicao else [],
        # A instituição reserva a vaga na hora; a família faz o pedido.
        'opcoes': montar_opcoes() if instituicao else montar_opcoes(com_vagas=False),
        'modo_transporte': 'vinculo' if instituicao else 'pedido',
        'turnos_estudo': Aluno.TURNOS_ESTUDO, 'carto_api_key': settings.CARTO_API_KEY,
    })


@login_required(login_url='login')
@sem_recarregar
def termo_detalhe(request, termo_id):
    """Baixar o modelo, enviar o documento assinado e acompanhar a situação do termo."""
    termo = _termo_visivel(request.user, termo_id)
    instituicao = _da_instituicao(request.user)
    no_assistente = _no_assistente(termo, instituicao)
    if request.method == 'POST':
        arquivo, documento = request.FILES.get('arquivo'), request.FILES.get('documento_vinculo')
        try:
            if instituicao:
                termo = regras.concluir(termo, arquivo, request.user, request.POST.get('conferido') == 'on', documento)
            else:
                termo = regras.enviar_assinado(termo, arquivo, request.user, documento)
        except ValidationError as erro:
            _avisar_erro(request, erro)
            return redirect('termo_detalhe', termo_id=termo.pk)
        if no_assistente and por_fetch(request):
            return JsonResponse(_estado_do_cadastro(request, termo, instituicao))
        messages.success(request, 'Termo assinado e guardado.' if instituicao else 'Termo enviado. A instituição vai conferir e assinar.')
        return redirect('termo_detalhe', termo_id=termo.pk)
    if no_assistente:
        return redirect(f"{reverse('cadastro_aluno')}?termo={termo.pk}")

    if instituicao:
        _trilha(request, ('Instituição', reverse('instituicao')), ('Termos', reverse('termos_instituicao')), (termo.codigo, ''))
    else:
        _trilha(request, ('Privacidade', reverse('privacidade_familia')), (termo.codigo, ''))
    aluno = termo.aluno
    vigente = bool(aluno and not aluno.deleted_at and termo.situacao == termo.ASSINADO)
    # Antes da aprovação a família cancela o cadastro inteiro; depois, revoga a autorização.
    pode_cancelar = bool(not instituicao and aluno and not aluno.is_aprovado and not aluno.deleted_at)
    return render(request, 'alunos/termo_detalhe.html', {
        **_contexto_assinatura(termo, instituicao),
        'pode_enviar': termo.situacao in (termo.ABERTAS if instituicao else (termo.RASCUNHO, termo.DEVOLVIDO)),
        'pode_devolver': instituicao and termo.situacao == termo.ENVIADO,
        'pode_descartar': not termo.aluno_id and termo.situacao in (*termo.ABERTAS, termo.ASSINADO),
        'pode_cancelar': pode_cancelar, 'pode_revogar': vigente and not pode_cancelar, 'a_bordo': vigente and regras.esta_a_bordo(aluno),
        # Aluno pendente é aprovado (e o termo concluído) na tela de análise, junto com o transporte.
        'analise': reverse('analisar_aluno_pendente', args=(aluno.pk,)) if instituicao and aluno and not aluno.is_aprovado and not aluno.deleted_at else '',
        'canais': TermoConsentimento.CANAIS, 'hoje': timezone.localdate(),
        'dados': DadosInstituicao.atual(),
    })


ARQUIVOS = {
    'responsavel': ('arquivo_responsavel', 'assinado'), 'final': ('arquivo_final', 'final'),
    'vinculo': ('documento_vinculo', 'vinculo'), 'comprovante': ('comprovante_revogacao', 'comprovante'),
}


@login_required(login_url='login')
def termo_arquivo(request, termo_id, qual):
    """Entrega o documento só a quem pode vê-lo; o endereço do armazenamento nunca vai para a tela."""
    termo = _termo_visivel(request.user, termo_id)
    if qual == 'modelo':
        dados = DadosInstituicao.atual()
        if not termo.em_preparo or dados.pendencias():
            raise Http404()
        _auditar(request, f'Baixou o modelo do termo {termo.codigo}')
        return _resposta_pdf(gerar_termo(termo, dados), f'{termo.codigo}.pdf')
    if qual == 'exemplo':
        # Só na demonstração: o mesmo termo, já com assinaturas fictícias, para mostrar o envio.
        dados = DadosInstituicao.atual()
        if not settings.TERMOS_DEMONSTRACAO or not termo.em_preparo or dados.pendencias():
            raise Http404()
        quem = ('responsavel', 'instituicao') if _da_instituicao(request.user) else ('responsavel',)
        return _resposta_pdf(gerar_termo(termo, dados, ficticias=quem, demonstracao=True), f'{termo.codigo}-assinatura-ficticia.pdf')
    if qual not in ARQUIVOS:
        raise Http404()
    campo, sufixo = ARQUIVOS[qual]
    arquivo = getattr(termo, campo)
    ficticio = termo.demonstracao and campo == termo.campo_do_documento and not arquivo
    if not arquivo and not ficticio:
        raise Http404()
    baixar = request.GET.get('baixar') == '1'
    if ficticio:
        # Termo fictício sem arquivo guardado: o PDF é montado na hora.
        quem = ('responsavel', 'instituicao') if campo == 'arquivo_final' else ('responsavel',)
        _auditar(request, f'Abriu um documento do termo {termo.codigo}')
        resposta = _resposta_pdf(gerar_termo(termo, DadosInstituicao.atual(), ficticias=quem, demonstracao=True), f'{termo.codigo}-{sufixo}.pdf')
        if not baixar:
            resposta['Content-Disposition'] = f'inline; filename="{termo.codigo}-{sufixo}.pdf"'
        return resposta
    try:
        aberto = arquivo.open('rb')
    except Exception as erro:  # o S3 tem os próprios erros
        raise Http404() from erro
    _auditar(request, f'Abriu um documento do termo {termo.codigo}')
    extensao = arquivo.name.rsplit('.', 1)[-1].lower()
    resposta = FileResponse(aberto, content_type=mimetypes.types_map.get(f'.{extensao}', 'application/octet-stream'))
    resposta['Content-Disposition'] = f'{"attachment" if baixar else "inline"}; filename="{termo.codigo}-{sufixo}.{extensao}"'
    resposta['Cache-Control'] = 'private, no-store'
    resposta['X-Content-Type-Options'] = 'nosniff'
    return resposta


@login_required(login_url='login')
@sem_recarregar
def termo_devolver(request, termo_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not _da_instituicao(request.user):
        return redirect('home')
    termo = _termo_visivel(request.user, termo_id)
    try:
        regras.devolver(termo, request.POST.get('motivo'))
        messages.success(request, 'Termo devolvido. O responsável foi avisado e pode enviar outro.')
    except ValidationError as erro:
        _avisar_erro(request, erro)
    return redirect('termo_detalhe', termo_id=termo.pk)


@login_required(login_url='login')
@sem_recarregar
def termo_descartar(request, termo_id):
    """Desiste de um cadastro que ainda não virou aluno: apaga o termo e os documentos enviados."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    termo = _termo_visivel(request.user, termo_id)
    if termo.aluno_id or termo.situacao not in (*termo.ABERTAS, termo.ASSINADO):
        messages.error(request, 'Este termo já pertence a um cadastro e não pode ser descartado.')
        return redirect('termo_detalhe', termo_id=termo.pk)
    regras.remover_termo(termo)
    messages.success(request, 'Cadastro descartado. Os documentos enviados foram apagados.')
    return redirect('cadastro_aluno')


@login_required(login_url='login')
@sem_recarregar
def cadastro_cancelar(request, aluno_id):
    """O responsável desiste de um cadastro que ainda aguarda a aprovação."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not hasattr(request.user, 'responsavel'):
        messages.error(request, 'Só o responsável pode cancelar. A instituição pode reprovar o cadastro na análise.')
        return redirect('home')
    try:
        nome = regras.cancelar_cadastro(aluno_id, request.user.responsavel)
        messages.success(request, f'Cadastro de {nome} cancelado. O termo, o rosto e as fotos foram apagados.')
    except ValidationError as erro:
        _avisar_erro(request, erro)
    return redirect('meus_alunos')


@login_required(login_url='login')
def termo_renovar(request, aluno_id):
    """Gera um novo termo para um aluno já cadastrado, quando há motivo para isso."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    alunos = Aluno.objects.filter(deleted_at__isnull=True).select_related('responsavel__usuario')
    if not _da_instituicao(request.user):
        if not hasattr(request.user, 'responsavel'):
            return redirect('home')
        alunos = alunos.filter(responsavel=request.user.responsavel)
    aluno = get_object_or_404(alunos, pk=aluno_id)
    aberto = aluno.termos.filter(situacao__in=TermoConsentimento.ABERTAS).first()
    if aberto:
        return redirect('termo_detalhe', termo_id=aberto.pk)
    if aluno.pk in regras.revogado_a_bordo().values_list('pk', flat=True):
        messages.error(request, 'A autorização foi revogada. Para voltar, faça um novo cadastro.')
        return redirect('home')
    if not regras.motivo_renovacao(aluno):
        messages.info(request, 'O termo deste aluno está em dia.')
        return redirect('termo_detalhe', termo_id=regras.termo_atual(aluno).pk)
    anterior = aluno.termos.first()
    vinculo = request.POST.get('vinculo') or (anterior.vinculo if anterior else '')
    try:
        termo = regras.criar_termo(
            responsavel=aluno.responsavel, nome=aluno.nome, nascimento=aluno.data_nascimento,
            vinculo=vinculo, usuario=request.user, aluno=aluno,
        )
    except ValidationError as erro:
        _avisar_erro(request, erro)
        return redirect('analisar_aluno_pendente', aluno_id=aluno.pk) if _da_instituicao(request.user) and not aluno.is_aprovado else redirect('home')
    return redirect('termo_detalhe', termo_id=termo.pk)


@login_required(login_url='login')
@sem_recarregar
def termo_revogar(request, termo_id):
    """O responsável revoga com a senha; a instituição só registra um pedido recebido dele."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    termo = _termo_visivel(request.user, termo_id)
    volta = redirect('termo_detalhe', termo_id=termo.pk)
    if termo.situacao != termo.ASSINADO or not termo.aluno_id or termo.aluno.deleted_at:
        messages.error(request, 'Este termo não está em vigor.')
        return volta
    motivo, extras = request.POST.get('motivo', ''), {}
    if _da_instituicao(request.user):
        canal, comprovante = request.POST.get('canal', ''), request.FILES.get('comprovante')
        pedido_em = ler_data(request.POST.get('pedido_em'))
        erro = (
            'Informe como o responsável fez o pedido.' if canal not in dict(TermoConsentimento.CANAIS)
            else 'Informe a data do pedido, que não pode ser futura nem anterior ao termo.'
            if pedido_em is None or not timezone.localdate(termo.criado_em) <= pedido_em <= timezone.localdate()
            else erro_documento(comprovante)
        )
        if erro:
            messages.error(request, f'Comprovante: {erro}' if comprovante and erro_documento(comprovante) == erro else erro)
            return volta
        extras = {'canal': canal, 'pedido_em': pedido_em, 'comprovante': comprovante}
    elif not request.user.check_password(request.POST.get('senha', '')):
        messages.error(request, 'Senha incorreta. A autorização não foi revogada.')
        return volta
    aluno = termo.aluno
    try:
        encerrou = regras.revogar(aluno, request.user, motivo, **extras)
    except ValidationError as erro:
        _avisar_erro(request, erro)
        return volta
    if _da_instituicao(request.user):
        from usuarios.notificacoes import avisar_responsaveis
        avisar_responsaveis(
            [(aluno, f'Autorização de {aluno.nome} revogada', 'A instituição registrou o seu pedido. O rosto e as fotos foram apagados.')],
            'revogacao',
        )
    messages.success(request, (
        'Autorização revogada. O rosto e as fotos foram apagados e as reservas, encerradas.' if encerrou else
        'Autorização revogada e rosto apagado. O aluno está no ônibus: a viagem continua visível até o desembarque.'
    ))
    return volta


@login_required(login_url='login')
def privacidade_familia(request):
    """O que o sistema guarda de cada aluno da família e o que o responsável pode pedir."""
    if not hasattr(request.user, 'responsavel'):
        return redirect('home')
    regras.concluir_revogacoes()
    responsavel = request.user.responsavel
    alunos = list(Aluno.objects.filter(responsavel=responsavel, deleted_at__isnull=True).order_by('nome'))
    for aluno in alunos:
        aluno.termo = regras.termo_atual(aluno)
        aluno.renovar = regras.motivo_renovacao(aluno) if aluno.is_aprovado and not (
            aluno.termo and aluno.termo.situacao in TermoConsentimento.ABERTAS
        ) else ''
        aluno.revogado = aluno.termo is None and aluno.termos.filter(situacao=TermoConsentimento.REVOGADO).exists()
    return render(request, 'alunos/privacidade_familia.html', {
        'alunos': alunos, 'dados': DadosInstituicao.atual(), 'vinculos': TermoConsentimento.VINCULOS,
        'encerrados': TermoConsentimento.objects.filter(
            responsavel=responsavel, situacao__in=(TermoConsentimento.REVOGADO, TermoConsentimento.ENCERRADO),
        ).select_related('aluno'),
    })


@login_required(login_url='login')
def dados_do_aluno(request, aluno_id):
    """Cópia em PDF de tudo o que o sistema guarda do aluno (LGPD, art. 18, II e V)."""
    if not hasattr(request.user, 'responsavel'):
        return redirect('home')
    aluno = get_object_or_404(
        Aluno.objects.select_related('responsavel__usuario'), pk=aluno_id,
        responsavel=request.user.responsavel, deleted_at__isnull=True,
    )
    reservas = [
        (v.get_dia_semana_display(), v.programacao.rota.nome, v.ponto_embarque.nome, v.ponto_desembarque.nome)
        for v in aluno.vinculos_transporte.filter(ativo=True).select_related(
            'programacao__rota', 'ponto_embarque', 'ponto_desembarque',
        ).order_by('dia_semana', 'programacao__horario_saida')
    ]
    eventos = [
        (f'{timezone.localtime(e.data_hora):%d/%m/%Y %H:%M}', e.get_tipo_display(),
         e.viagem.programacao.rota.nome if e.viagem_id and e.viagem.programacao_id else 'Não informada')
        for e in Evento.objects.filter(aluno=aluno).select_related('viagem__programacao__rota').order_by('-data_hora')
    ]
    termos = [
        (t.codigo, t.versao, t.get_situacao_display(), f'{timezone.localtime(t.criado_em):%d/%m/%Y}') for t in aluno.termos.all()
    ]
    _auditar(request, f'Baixou os dados do aluno {aluno.pk}')
    return _resposta_pdf(
        gerar_relatorio(aluno, DadosInstituicao.atual(), reservas, eventos, termos), f'dados-do-aluno-{aluno.pk}.pdf',
    )


def privacidade(request):
    """Aviso de privacidade, aberto a qualquer pessoa (LGPD, arts. 9º e 14, § 2º)."""
    return render(request, 'alunos/privacidade.html', {
        'dados': DadosInstituicao.atual(), 'versao': regras.VERSAO_TERMO, 'versao_aviso': VERSAO_AVISO,
        'demonstracao': settings.TERMOS_DEMONSTRACAO,
    })
