"""Envio de formulário sem recarregar a página: em caso de erro, nada do que foi preenchido se perde."""

from functools import wraps

from django.contrib import messages
from django.http import JsonResponse


def por_fetch(request):
    return request.headers.get('X-Requested-With') == 'fetch'


def sem_recarregar(view):
    """Atende o mesmo POST de duas formas: página inteira ou, para ``data-envio``, JSON.

    A view continua usando ``messages`` e ``redirect``. No envio por fetch, uma mensagem de erro
    vira ``{'erro': ...}`` e a tela fica como está; sem erro, ``{'ir': ...}`` diz para onde seguir
    e as mensagens de sucesso aparecem na página de destino.
    """
    @wraps(view)
    def atendida(request, *args, **kwargs):
        resposta = view(request, *args, **kwargs)
        if request.method != 'POST' or not por_fetch(request) or isinstance(resposta, JsonResponse) or resposta.status_code >= 400:
            return resposta
        avisos = [(m.level, str(m), m.extra_tags) for m in messages.get_messages(request)]
        erros = [texto for nivel, texto, _ in avisos if nivel >= messages.ERROR]
        if erros:
            return JsonResponse({'erro': ' '.join(dict.fromkeys(erros))}, status=400)
        for nivel, texto, extras in avisos:
            messages.add_message(request, nivel, texto, extra_tags=extras or '')
        return JsonResponse({'ir': resposta.get('Location') or request.get_full_path()})
    return atendida
