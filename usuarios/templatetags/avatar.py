from django import template

register = template.Library()


@register.filter
def iniciais(nome):
    """Primeira letra do primeiro e do último nome: 'Maria da Silva' vira 'MS'."""
    partes = str(nome or '').split()
    if not partes:
        return ''
    return (partes[0][0] + (partes[-1][0] if len(partes) > 1 else '')).upper()
