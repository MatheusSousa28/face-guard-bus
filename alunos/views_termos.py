"""Telas do termo de consentimento: criar, assinar, devolver, revogar e a privacidade da família."""

import mimetypes
from datetime import date

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from alunos import termos as regras
from alunos.models import Aluno, TermoConsentimento
from alunos.termo_pdf import gerar_relatorio, gerar_termo
from alunos.validators import erro_documento, parse_data_nascimento
from monitoramento.models import Evento
from usuarios.models import DadosInstituicao, RegistroAuditoria, Responsavel
from usuarios.privacidade import VERSAO_AVISO

ETAPAS_FAMILIA = ('Dados do aluno', 'Termo assinado', 'Foto e rosto', 'Análise da instituição')
ETAPAS_INSTITUICAO = ('Dados do aluno', 'Termo assinado', 'Foto, rosto e transporte')


def etapas(atual, instituicao=False):
    """Passos do cadastro para o indicador no topo das telas (``atual`` começa em 1)."""
    return [
        {'numero': n, 'nome': nome, 'estado': 'feita' if n < atual else 'atual' if n == atual else 'futura'}
        for n, nome in enumerate(ETAPAS_INSTITUICAO if instituicao else ETAPAS_FAMILIA, 1)
    ]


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


@login_required(login_url='login')
def cadastro_aluno(request):
    """Primeiro passo do cadastro, igual para os pais e a instituição: os dados que vão no termo."""
    instituicao = _da_instituicao(request.user)
    if not instituicao and not hasattr(request.user, 'responsavel'):
        messages.error(request, 'Apenas responsáveis e a instituição podem cadastrar alunos.')
        return redirect('home')
    if instituicao:
        _trilha(request, ('Usuários', f"{reverse('painel_usuarios')}?categoria=aluno"), ('Cadastrar aluno', ''))
    if request.method == 'POST':
        nome = ' '.join(request.POST.get('nome', '').split())
        nascimento = parse_data_nascimento(request.POST.get('data_nascimento'))
        try:
            if not 2 <= len(nome) <= 100:
                raise ValidationError('O nome deve ter entre 2 e 100 caracteres.')
            if nascimento is None:
                raise ValidationError('Informe uma data de nascimento válida, anterior a hoje.')
            if instituicao:
                escolhido = request.POST.get('responsavel_id', '')
                responsavel = Responsavel.objects.filter(
                    pk=int(escolhido) if escolhido.isdigit() else 0, usuario__is_aprovado=True, deleted_at__isnull=True,
                ).select_related('usuario').first()
                if responsavel is None:
                    raise ValidationError('Selecione um responsável com cadastro aprovado.')
            else:
                responsavel = request.user.responsavel
            termo = regras.criar_termo(
                responsavel=responsavel, nome=nome, nascimento=nascimento,
                vinculo=request.POST.get('vinculo', ''), usuario=request.user,
            )
        except ValidationError as erro:
            _avisar_erro(request, erro)
            return redirect('cadastro_aluno')
        return redirect('termo_detalhe', termo_id=termo.pk)

    em_andamento = TermoConsentimento.objects.filter(aluno__isnull=True).exclude(
        situacao__in=(TermoConsentimento.REVOGADO, TermoConsentimento.ENCERRADO),
    )
    if instituicao:
        em_andamento = em_andamento.filter(criado_por__instituicao__isnull=False)
    else:
        em_andamento = em_andamento.filter(responsavel=request.user.responsavel)
    return render(request, 'alunos/cadastro_inicio.html', {
        'etapas': etapas(1, instituicao), 'da_instituicao': instituicao,
        'vinculos': TermoConsentimento.VINCULOS, 'em_andamento': em_andamento,
        'pendencias': DadosInstituicao.atual().pendencias(),
        'responsaveis': Responsavel.objects.filter(
            usuario__is_aprovado=True, deleted_at__isnull=True,
        ).select_related('usuario').order_by('usuario__first_name', 'usuario__last_name') if instituicao else [],
    })


def _proximo_passo(termo, instituicao):
    """Para onde seguir depois do termo pronto, ou vazio quando não há o que fazer agora."""
    if termo.aluno_id:
        return ''
    if instituicao:
        return f"{reverse('usuario_novo', args=('aluno',))}?termo={termo.pk}" if termo.situacao == termo.ASSINADO else ''
    if termo.situacao in (termo.ENVIADO, termo.ASSINADO):
        return reverse('cadastro_aluno_dados', args=(termo.pk,))
    return ''


@login_required(login_url='login')
def termo_detalhe(request, termo_id):
    """Baixar o modelo, enviar o documento assinado e acompanhar a situação do termo."""
    termo = _termo_visivel(request.user, termo_id)
    instituicao = _da_instituicao(request.user)
    if request.method == 'POST':
        arquivo, documento = request.FILES.get('arquivo'), request.FILES.get('documento_vinculo')
        try:
            if instituicao:
                termo = regras.concluir(termo, arquivo, request.user, request.POST.get('conferido') == 'on', documento)
                messages.success(request, 'Termo assinado e guardado.')
            else:
                termo = regras.enviar_assinado(termo, arquivo, request.user, documento)
                messages.success(request, 'Termo enviado. A instituição vai conferir e assinar.')
        except ValidationError as erro:
            _avisar_erro(request, erro)
            return redirect('termo_detalhe', termo_id=termo.pk)
        return redirect(_proximo_passo(termo, instituicao) or reverse('termo_detalhe', args=(termo.pk,)))

    if instituicao:
        _trilha(request, ('Instituição', reverse('instituicao')), ('Termos', reverse('termos_instituicao')), (termo.codigo, ''))
    else:
        _trilha(request, ('Privacidade', reverse('privacidade_familia')), (termo.codigo, ''))
    aluno = termo.aluno
    vigente = bool(aluno and not aluno.deleted_at and termo.situacao == termo.ASSINADO)
    return render(request, 'alunos/termo_detalhe.html', {
        'termo': termo, 'da_instituicao': instituicao, 'proximo': _proximo_passo(termo, instituicao),
        'pode_enviar': termo.situacao in (termo.ABERTAS if instituicao else (termo.RASCUNHO, termo.DEVOLVIDO)),
        'pode_devolver': instituicao and termo.situacao == termo.ENVIADO,
        'pode_descartar': not termo.aluno_id and termo.situacao in (*termo.ABERTAS, termo.ASSINADO),
        'pode_revogar': vigente, 'a_bordo': vigente and regras.esta_a_bordo(aluno),
        # Aluno pendente é aprovado (e o termo concluído) na tela de análise, junto com o transporte.
        'analise': reverse('analisar_aluno_pendente', args=(aluno.pk,)) if instituicao and aluno and not aluno.is_aprovado and not aluno.deleted_at else '',
        'etapas': etapas(2, instituicao) if not aluno else None,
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
        if termo.situacao not in termo.ABERTAS or dados.pendencias():
            raise Http404()
        _auditar(request, f'Baixou o modelo do termo {termo.codigo}')
        return _resposta_pdf(gerar_termo(termo, dados), f'{termo.codigo}.pdf')
    if qual not in ARQUIVOS:
        raise Http404()
    campo, sufixo = ARQUIVOS[qual]
    arquivo = getattr(termo, campo)
    if not arquivo:
        raise Http404()
    try:
        aberto = arquivo.open('rb')
    except OSError as erro:
        raise Http404() from erro
    _auditar(request, f'Abriu um documento do termo {termo.codigo}')
    extensao = arquivo.name.rsplit('.', 1)[-1].lower()
    resposta = FileResponse(aberto, content_type=mimetypes.types_map.get(f'.{extensao}', 'application/octet-stream'))
    resposta['Content-Disposition'] = f'inline; filename="{termo.codigo}-{sufixo}.{extensao}"'
    resposta['Cache-Control'] = 'private, no-store'
    resposta['X-Content-Type-Options'] = 'nosniff'
    return resposta


@login_required(login_url='login')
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
        try:
            pedido_em = date.fromisoformat(request.POST.get('pedido_em', ''))
        except ValueError:
            pedido_em = None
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
