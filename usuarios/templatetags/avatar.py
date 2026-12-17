from django import template

register = template.Library()


@register.filter
def iniciais(nome):
    """Primeira letra do primeiro e do último nome: 'Maria da Silva' vira 'MS'."""
    partes = str(nome or '').split()
    if not partes:
        return ''
    return (partes[0][0] + (partes[-1][0] if len(partes) > 1 else '')).upper()


@register.filter
def miniatura(foto):
    """URL da versão pequena da foto, para avatares, cartões e listas."""
    from core.imagens import url_miniatura
    return url_miniatura(foto)
