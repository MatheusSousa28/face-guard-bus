from datetime import date, datetime

from django.utils import timezone


def parse_data_nascimento(valor):
    """Retorna a data de nascimento se for válida e anterior a hoje."""
    try:
        valor = (valor or '').strip()
        try:
            nascimento = date.fromisoformat(valor)
        except ValueError:
            nascimento = datetime.strptime(valor, '%d/%m/%Y').date()
    except (TypeError, ValueError):
        return None
    if nascimento >= timezone.localdate():
        return None
    return nascimento
