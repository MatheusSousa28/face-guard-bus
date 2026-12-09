from datetime import date

from django.utils import timezone


def parse_data_nascimento(valor):
    """Retorna a data de nascimento se for válida e anterior a hoje."""
    try:
        nascimento = date.fromisoformat((valor or '').strip())
    except (TypeError, ValueError):
        return None
    if nascimento >= timezone.localdate():
        return None
    return nascimento
