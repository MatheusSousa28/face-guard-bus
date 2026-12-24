"""Tela da escala: a da frota inteira para a instituição e a própria para o motorista."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from usuarios.notificacoes import e_da_instituicao, e_motorista

from .escala import montar_escala, navegacao_da_semana, semana_pedida


@login_required(login_url='login')
def escala(request):
    usuario = request.user
    if e_da_instituicao(usuario):
        motorista = None
    elif e_motorista(usuario) and usuario.is_aprovado:
        motorista = usuario.motorista
    else:
        raise PermissionDenied
    segunda = semana_pedida(request.GET.get('semana'))
    return render(request, 'transporte/escala.html', {
        'escala': montar_escala(segunda, motorista=motorista),
        'da_instituicao': motorista is None,
    })


@login_required(login_url='login')
def agenda_familia(request):
    """Agenda da semana do transporte dos filhos, para o responsável."""
    from usuarios.dashboard import agenda_da_familia
    usuario = request.user
    if not hasattr(usuario, 'responsavel') or e_da_instituicao(usuario):
        raise PermissionDenied
    segunda = semana_pedida(request.GET.get('semana'))
    return render(request, 'transporte/agenda_familia.html', {
        'agenda': agenda_da_familia(usuario.responsavel, segunda),
        'semana': navegacao_da_semana(segunda),
    })
