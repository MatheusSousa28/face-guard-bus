"""Módulo da instituição: os dados que aparecem no termo e a lista de termos."""

import re
from io import BytesIO

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from alunos.models import TermoConsentimento
from alunos.termo_pdf import gerar_termo
from alunos.termos import VERSAO_TERMO, apagar_arquivos
from alunos.validators import cnpj_valido
from transporte.local_escola import renomear_escola
from transporte.pedidos import local_da_escola

from .models import DadosInstituicao

LIMITE_LOGO_BYTES = 2 * 1024 * 1024
MENSAGEM_LOGO = 'A logo deve ser uma imagem PNG válida, com até 2 MB.'
LADO_LOGO = 600
UFS = ('AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO').split()


def preparar_logo(arquivo):
    """Valida e reduz a logo: ela vai em cada PDF, então precisa ser leve."""
    if not arquivo.name.lower().endswith('.png') or arquivo.size > LIMITE_LOGO_BYTES:
        raise ValidationError(MENSAGEM_LOGO)
    try:
        imagem = Image.open(arquivo)
        if imagem.format != 'PNG':
            raise ValidationError(MENSAGEM_LOGO)
        imagem.load()
        imagem = imagem.convert('RGBA')
        imagem.thumbnail((LADO_LOGO, LADO_LOGO), Image.LANCZOS)
        saida = BytesIO()
        imagem.save(saida, format='PNG', optimize=True)
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as erro:
        raise ValidationError(MENSAGEM_LOGO) from erro
    return ContentFile(saida.getvalue(), name='logo.png')


def _ler(post):
    """Valida o formulário e devolve os campos prontos para gravar."""
    limites = {campo.name: campo.max_length for campo in DadosInstituicao._meta.fields if campo.max_length}
    valores, erros = {}, []
    for campo, rotulo in DadosInstituicao.OBRIGATORIOS:
        valor = ' '.join(post.get(campo, '').split())
        if campo == 'cnpj':
            valor = re.sub(r'\D', '', valor)
        elif campo == 'uf':
            valor = valor.upper()
        if not valor:
            erros.append(f'Informe {rotulo}.')
        elif len(valor) > limites[campo]:
            erros.append(f'O campo {rotulo} aceita até {limites[campo]} caracteres.')
        valores[campo] = valor
    if valores['cnpj'] and not cnpj_valido(valores['cnpj']):
        erros.append('Informe um CNPJ válido.')
    if valores['uf'] and valores['uf'] not in UFS:
        erros.append('Selecione a UF.')
    if valores['telefone'] and not 10 <= len(re.sub(r'\D', '', valores['telefone'])) <= 11:
        erros.append('Informe o telefone com DDD.')
    for campo in ('email', 'privacidade_email'):
        try:
            if valores[campo]:
                validate_email(valores[campo])
        except ValidationError:
            erros.append(f'O endereço "{valores[campo]}" não é um e-mail válido.')
    if erros:
        raise ValidationError(erros)
    return valores


@login_required(login_url='login')
def instituicao(request):
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    dados = DadosInstituicao.atual()
    if request.method == 'POST':
        logo = request.FILES.get('logo')
        try:
            valores = _ler(request.POST)
            nova_logo = preparar_logo(logo) if logo else None
            with transaction.atomic():
                if local_da_escola():
                    renomear_escola(request.POST.get('nome', ''))
                for campo, valor in valores.items():
                    setattr(dados, campo, valor)
                if nova_logo or request.POST.get('remover_logo') == '1':
                    apagar_arquivos([dados.logo.name if dados.logo else ''])
                    dados.logo = nova_logo
                dados.save()
        except ValidationError as erro:
            messages.error(request, ' '.join(erro.messages))
            # Devolve o que foi digitado, para a pessoa corrigir sem recomeçar.
            digitado = DadosInstituicao(pk=1, logo=dados.logo.name if dados.logo else None)
            for campo, _ in DadosInstituicao.OBRIGATORIOS:
                setattr(digitado, campo, request.POST.get(campo, '').strip())
            return _tela(request, digitado, request.POST.get('nome', ''), status=400)
        messages.success(request, 'Dados da instituição salvos.')
        return redirect('instituicao')
    return _tela(request, dados, dados.nome)


def _tela(request, dados, nome, status=200):
    return render(request, 'usuarios/instituicao.html', {
        'aba': 'dados', 'dados': dados, 'nome': nome, 'local': local_da_escola(), 'ufs': UFS,
        'pendencias': DadosInstituicao.atual().pendencias(),
        'aguardando': _aguardando(), 'carto_api_key': settings.CARTO_API_KEY,
        'url_local': f"{reverse('local_escola')}?voltar={reverse('instituicao')}",
    }, status=status)


def _aguardando():
    return TermoConsentimento.objects.filter(situacao=TermoConsentimento.ENVIADO, aluno__isnull=False).count()


@login_required(login_url='login')
def previa_termo(request):
    """Prévia do termo com um aluno de exemplo; nada é gravado."""
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    dados = DadosInstituicao.atual()
    if dados.pendencias():
        raise Http404()
    hoje = timezone.localdate()
    exemplo = TermoConsentimento(
        codigo='TC-EXEMPLO', versao=VERSAO_TERMO, aluno_nome='Nome do Aluno', aluno_nascimento=hoje.replace(year=hoje.year - 10, day=1),
        responsavel_nome='Nome do Responsável', responsavel_cpf='00000000000', vinculo='mae',
    )
    resposta = HttpResponse(gerar_termo(exemplo, dados), content_type='application/pdf')
    resposta['Content-Disposition'] = 'inline; filename="previa-do-termo.pdf"'
    return resposta


FILTROS = (
    ('', 'Todos'), ('enviado', 'Aguardando conferência'), ('rascunho', 'Aguardando assinatura'),
    ('devolvido', 'Devolvidos'), ('assinado', 'Assinados'), ('encerrados', 'Encerrados'),
)
ENCERRADOS = (TermoConsentimento.REVOGADO, TermoConsentimento.ENCERRADO, TermoConsentimento.SUBSTITUIDO)


@login_required(login_url='login')
def termos_instituicao(request):
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    busca = ' '.join(request.GET.get('q', '').split())[:100]
    filtro = request.GET.get('situacao', '')
    filtro = filtro if filtro in dict(FILTROS) else ''
    termos = TermoConsentimento.objects.all()
    if busca:
        termos = termos.filter(
            Q(codigo__icontains=busca) | Q(aluno_nome__icontains=busca) | Q(responsavel_nome__icontains=busca)
        )
    totais = dict(termos.order_by().values_list('situacao').annotate(Count('pk')))
    totais['encerrados'] = sum(totais.get(s, 0) for s in ENCERRADOS)
    totais[''] = sum(n for s, n in totais.items() if s != 'encerrados')
    if filtro == 'encerrados':
        termos = termos.filter(situacao__in=ENCERRADOS)
    elif filtro:
        termos = termos.filter(situacao=filtro)
    return render(request, 'usuarios/termos_instituicao.html', {
        'aba': 'termos', 'pagina': Paginator(termos, 10).get_page(request.GET.get('page')), 'busca': busca, 'filtro': filtro,
        'filtros': [(valor, rotulo, totais.get(valor, 0)) for valor, rotulo in FILTROS],
        'aguardando': _aguardando(),
    })
