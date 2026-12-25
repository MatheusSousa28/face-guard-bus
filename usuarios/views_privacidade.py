"""Ciência do aviso de privacidade e cópia dos próprios dados (LGPD, arts. 9º e 18)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone

from alunos.termo_pdf import gerar_relatorio_perfil
from alunos.views_termos import _auditar, _resposta_pdf
from monitoramento.models import OcorrenciaTransporte
from transporte.models import Localizacao, Rota
from usuarios import privacidade
from usuarios.models import DadosInstituicao, RegistroAuditoria

LIMITE = 200


@login_required(login_url='login')
def ciencia_aviso(request):
    """Primeiro acesso, ou aviso alterado: a pessoa confirma que leu antes de seguir."""
    if not privacidade.precisa_confirmar(request.user):
        request.session.pop(privacidade.CHAVE_SESSAO, None)
        return redirect('home')
    if request.method == 'POST':
        if request.POST.get('ciencia') == 'on':
            privacidade.registrar_ciencia(request.user)
            request.session.pop(privacidade.CHAVE_SESSAO, None)
            return redirect('home')
        messages.error(request, 'Confirme que leu o aviso de privacidade.')
    return render(request, 'usuarios/ciencia_aviso.html', {
        'tipo': _tipo(request.user), 'atualizacao': bool(request.user.ciencia_aviso_versao),
        'dados': DadosInstituicao.atual(),
    })


def _tipo(usuario):
    return next((t for t in ('instituicao', 'motorista', 'responsavel') if hasattr(usuario, t)), 'instituicao')


def _quando(valor):
    return f'{timezone.localtime(valor):%d/%m/%Y %H:%M}' if valor else 'Não registrado'


def _secao(titulo, cabecalho, larguras, consulta, linha):
    total = consulta.count()
    aviso = f'Mostrando os {LIMITE} mais recentes de {total}. Para receber os demais, use o contato de privacidade.' if total > LIMITE else ''
    return titulo, cabecalho, larguras, [linha(item) for item in consulta[:LIMITE]], aviso


@login_required(login_url='login')
def meus_dados(request):
    """Cópia em PDF do que o sistema guarda da pessoa que está usando."""
    usuario, tipo = request.user, _tipo(request.user)
    perfil = getattr(usuario, tipo, None)
    fatos = [('Nome', usuario.get_full_name()), ('E-mail', usuario.email)]
    if getattr(perfil, 'cpf', ''):
        c = perfil.cpf
        fatos.append(('CPF', f'{c[:3]}.{c[3:6]}.{c[6:9]}-{c[9:]}'))
    fatos += [
        ('Perfil', {'instituicao': 'Instituição', 'motorista': 'Motorista', 'responsavel': 'Responsável'}[tipo]),
        ('Foto de perfil', 'Guardada' if perfil and perfil.foto_perfil else 'Não há'),
        ('Senha', 'Guardada só como código irreversível'),
        ('Conta criada em', _quando(usuario.date_joined)), ('Último acesso', _quando(usuario.last_login)),
        ('Leitura do aviso de privacidade', _quando(usuario.ciencia_aviso_em)
         + (f' (versão {usuario.ciencia_aviso_versao})' if usuario.ciencia_aviso_versao else '')),
    ]
    secoes = []
    if tipo == 'responsavel' and perfil:
        secoes += [
            _secao('Alunos vinculados', ('Aluno', 'Situação'), (110, 64), perfil.alunos.filter(deleted_at__isnull=True).order_by('nome'),
                   lambda a: (a.nome, 'Aprovado' if a.is_aprovado else 'Aguardando aprovação')),
            _secao('Termos de consentimento', ('Código', 'Aluno', 'Situação'), (45, 75, 54), perfil.termos.all(),
                   lambda t: (t.codigo, t.aluno_nome, t.get_situacao_display())),
        ]
    if tipo == 'motorista' and perfil:
        pontos = Localizacao.objects.filter(rota__motorista=perfil).count()
        fatos.append(('Localização nas viagens', f'{pontos} pontos de GPS guardados'))
        secoes += [
            _secao('Viagens conduzidas', ('Início', 'Fim', 'Linha', 'Placa'), (38, 38, 68, 30),
                   Rota.objects.filter(motorista=perfil).select_related('veiculo', 'viagem__programacao__rota').order_by('-inicio', '-pk'),
                   lambda r: (_quando(r.inicio), _quando(r.fim),
                              r.viagem.programacao.rota.nome if r.viagem_id and r.viagem.programacao_id else 'Não informada',
                              r.veiculo.placa if r.veiculo_id else 'Não informada')),
            _secao('Justificativas de ocorrências', ('Data', 'Ocorrência', 'Justificativa'), (38, 56, 80),
                   OcorrenciaTransporte.objects.filter(justificada_por=perfil).order_by('-justificada_em', '-pk'),
                   lambda o: (_quando(o.justificada_em), o.get_tipo_display(), o.justificativa)),
        ]
    secoes.append(_secao(
        'Registros de acesso e de ações', ('Data', 'Ação', 'Endereço IP'), (38, 96, 40),
        RegistroAuditoria.objects.filter(usuario=usuario), lambda r: (_quando(r.criado_em), r.acao, r.ip or 'Não registrado'),
    ))
    _auditar(request, 'Baixou os próprios dados')
    return _resposta_pdf(gerar_relatorio_perfil(usuario.get_full_name(), DadosInstituicao.atual(), fatos, secoes), 'meus-dados.pdf')
