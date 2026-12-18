"""Migalhas de pão das telas da gestão do transporte e quando mostrar o botão Voltar."""

from urllib.parse import parse_qs, urlsplit

from django.urls import reverse


def _tela(url):
    """A mesma tela: mesmo caminho e, no painel, a mesma aba."""
    partes = urlsplit(url)
    return partes.path, parse_qs(partes.query).get('aba', [''])[0]


def aba(nome):
    return f"{reverse('painel_gestao_transporte')}?aba={nome}"


def montar(request, itens, voltar):
    """Grava a trilha no request e diz se o botão Voltar precisa aparecer.

    ``itens`` vem depois de Início e Transporte: pares (rótulo, endereço); o último é a tela
    atual. O item que é a tela de origem leva o ``voltar`` (com busca e filtros). Se a origem
    não está na trilha (veio de outro caminho), a tela mostra o botão Voltar.
    """
    base = [('Início', reverse('home')), ('Transporte', reverse('painel_gestao_transporte'))]
    migalhas, achou = [], False
    origem = _tela(voltar)
    for rotulo, url in base + list(itens):
        if url and not achou and _tela(url) == origem:
            url, achou = voltar, True
        migalhas.append({'rotulo': rotulo, 'url': url or '', 'pronta': True})
    request.migalhas = migalhas
    return not achou
