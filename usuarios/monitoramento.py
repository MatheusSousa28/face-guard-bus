def tempo_decorrido_pt(inicio, fim):
    segundos = max(0, int((fim - inicio).total_seconds()))
    unidades = (
        (604800, 'semana', 'semanas'),
        (86400, 'dia', 'dias'),
        (3600, 'hora', 'horas'),
        (60, 'minuto', 'minutos'),
    )
    for quantidade, singular, plural in unidades:
        valor = segundos // quantidade
        if valor:
            return f'{valor} {singular if valor == 1 else plural}'
    return 'menos de um minuto'
