"""Pedido de transporte do responsável e opções de linha para a instituição.

A escola não é cadastrada: é a última parada da ida e a primeira da volta.
"""

import json
from collections import Counter, defaultdict
from datetime import time
from math import cos, hypot, radians

from django.core.exceptions import ValidationError

from alunos.models import Aluno

from .models import ProgramacaoTransporte, VinculoTransporte

TURNOS_POR_ESTUDO = {
    'manha': {'ida': 'manha', 'volta': 'manha'},
    'tarde': {'ida': 'tarde', 'volta': 'tarde'},
    'noite': {'ida': 'noite', 'volta': 'noite'},
    'integral_manha_tarde': {'ida': 'manha', 'volta': 'tarde'},
    'integral_tarde_noite': {'ida': 'tarde', 'volta': 'noite'},
}
# Quem estuda de manhã volta para casa no começo da tarde: essas linhas também o atendem.
VOLTA_DA_MANHA_ATE = time(14, 0)


def atende_turno(programacao, estudo, sentido=None):
    """A linha serve a quem estuda nesse turno?"""
    sentido = sentido or programacao.rota.sentido
    if sentido == 'volta' and programacao.turno == 'tarde' and programacao.horario_saida <= VOLTA_DA_MANHA_ATE:
        # Para quem só estuda à tarde, esse ônibus sai antes de a aula começar.
        return estudo in ('manha', 'integral_manha_tarde')
    return programacao.turno == TURNOS_POR_ESTUDO[estudo][sentido]


NOMES_DIAS = ['segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado', 'domingo']
# Paradas de trajetos diferentes a esta distância são o mesmo ponto para a família.
MESMO_PONTO_METROS = 150


def programacoes_disponiveis():
    return ProgramacaoTransporte.objects.filter(
        ativa=True, rota__ativa=True, veiculo__ativo=True,
        motorista__usuario__is_aprovado=True, motorista__usuario__is_active=True,
    ).select_related('rota', 'veiculo').prefetch_related('rota__paradas').order_by('horario_saida', 'pk')


def _distancia(a, b):
    x = radians(b[1] - a[1]) * cos(radians((a[0] + b[0]) / 2))
    return 6_371_000 * hypot(x, radians(b[0] - a[0]))


def _ocupacao(programacoes, ignorar_aluno=None):
    """Alunos por dia e trecho de cada programação, com uma única consulta."""
    reservas = defaultdict(list)
    ocupadas = VinculoTransporte.objects.filter(
        programacao__in=programacoes, ativo=True,
        aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
    )
    # Ao editar as reservas de um aluno, os lugares dele não contam como ocupados.
    if ignorar_aluno is not None:
        ocupadas = ocupadas.exclude(aluno=ignorar_aluno)
    for item in ocupadas.values_list('programacao_id', 'dia_semana', 'ponto_embarque__ordem', 'ponto_desembarque__ordem'):
        reservas[item[0], item[1]].append(item[2:])
    resultado = {}
    for programacao in programacoes:
        paradas = list(programacao.rota.paradas.all())
        resultado[programacao.pk] = {
            dia: [
                sum(sobe <= de.ordem and desce >= ate.ordem for sobe, desce in reservas[programacao.pk, dia])
                for de, ate in zip(paradas, paradas[1:])
            ]
            for dia in programacao.dias_semana
        }
    return resultado


def montar_opcoes(com_vagas=True, ignorar_aluno=None):
    """Dados do montador de transporte. Sem vagas, não expõe ônibus nem lotação ao responsável."""
    programacoes = list(programacoes_disponiveis())
    ocupacao = _ocupacao(programacoes, ignorar_aluno) if com_vagas else {}
    pontos, dados, trajetos = [], [], {}
    for programacao in programacoes:
        paradas = list(programacao.rota.paradas.all())
        if len(paradas) < 2:
            continue
        sentido = programacao.rota.sentido
        escola = paradas[-1] if sentido == 'ida' else paradas[0]
        itens = []
        for parada in paradas:
            posicao = (float(parada.latitude), float(parada.longitude))
            indice = None
            if parada.pk != escola.pk:
                indice = next((
                    i for i, ponto in enumerate(pontos)
                    if _distancia((ponto['lat'], ponto['lng']), posicao) <= MESMO_PONTO_METROS
                ), None)
                if indice is None:
                    indice = len(pontos)
                    pontos.append({'nome': parada.nome, 'lat': posicao[0], 'lng': posicao[1]})
            itens.append({
                'id': parada.pk, 'nome': parada.nome, 'ordem': parada.ordem, 'ponto': indice,
                'lat': posicao[0], 'lng': posicao[1],
            })
        # O desenho do trajeto vai uma vez por rota, mesmo com várias programações nela.
        trajetos.setdefault(programacao.rota.pk, {
            'nome': programacao.rota.nome, 'sentido': sentido,
            'caminho': programacao.rota.trajeto or [[p['lat'], p['lng']] for p in itens],
        })
        item = {
            'id': programacao.pk, 'sentido': sentido, 'turno': programacao.turno,
            # Turnos de estudo que a linha atende. A regra fica só no servidor.
            'estudos': [estudo for estudo in TURNOS_POR_ESTUDO if atende_turno(programacao, estudo, sentido)],
            'dias': programacao.dias_semana, 'paradas': itens, 'trajeto': programacao.rota.pk,
        }
        # Nome, horário e duração ajudam a família a escolher; ônibus e lotação ficam com a escola.
        item.update(
            rota=programacao.rota.nome, saida=programacao.horario_saida.strftime('%H:%M'),
            duracao=programacao.duracao_minutos,
        )
        if com_vagas:
            item.update(
                veiculo=programacao.veiculo.placa, capacidade=programacao.veiculo.capacidade,
                ocupacao=ocupacao[programacao.pk],
            )
        dados.append(item)
    return {'programacoes': dados, 'pontos': pontos, 'trajetos': trajetos}


def local_da_escola():
    """Local da escola: o registro LocalEscola ou, antes de existir, o deduzido dos trajetos.

    A primeira vez que dá para deduzir, o local é gravado; dali em diante só muda pela
    tela "Local da escola". Sem registro nem trajetos, devolve None.
    """
    from .models import LocalEscola
    registro = LocalEscola.atual()
    if registro is None:
        deduzido = deduzir_local_da_escola()
        if deduzido is None:
            return None
        registro = LocalEscola(nome=deduzido['nome'], latitude=round(deduzido['lat'], 6), longitude=round(deduzido['lng'], 6))
        registro.save()
    return {'nome': registro.nome, 'lat': float(registro.latitude), 'lng': float(registro.longitude)}


def deduzir_local_da_escola(ignorar_rota=None):
    """O ponto em que mais trajetos encostam (fim das idas, começo das voltas), num raio de MESMO_PONTO_METROS."""
    from .models import RotaPlanejada
    pontas = []
    rotas = RotaPlanejada.objects.prefetch_related('paradas')
    if ignorar_rota is not None:
        rotas = rotas.exclude(pk=ignorar_rota.pk)
    for rota in rotas:
        paradas = list(rota.paradas.all())
        if len(paradas) >= 2:
            pontas.append(paradas[-1] if rota.sentido == 'ida' else paradas[0])
    if not pontas:
        return None
    posicoes = [(float(p.latitude), float(p.longitude)) for p in pontas]
    melhor = max(range(len(pontas)), key=lambda i: sum(
        _distancia(posicoes[i], outra) <= MESMO_PONTO_METROS for outra in posicoes
    ))
    return {'nome': pontas[melhor].nome, 'lat': posicoes[melhor][0], 'lng': posicoes[melhor][1]}


distancia_metros = _distancia


def _pontos_do_aluno(programacao):
    """Paradas em que o aluno pode subir ou descer: todas menos a escola."""
    paradas = list(programacao.rota.paradas.all())
    return paradas[:-1] if programacao.rota.sentido == 'ida' else paradas[1:]


def _local(parada):
    return {'nome': parada.nome, 'lat': float(parada.latitude), 'lng': float(parada.longitude)}


def _passa_perto(programacao, parada):
    posicao = (float(parada.latitude), float(parada.longitude))
    return any(
        _distancia(posicao, (float(p.latitude), float(p.longitude))) <= MESMO_PONTO_METROS
        for p in _pontos_do_aluno(programacao)
    )


def pedido_das_reservas(vinculos):
    """Converte as reservas ativas no formato do montador, para editá-las como na aprovação.

    O ponto e a linha mais usados de cada sentido viram o padrão; os dias diferentes
    ficam como exceções (outro ponto, ou 'nao' quando o aluno não usa o ônibus).
    """
    vinculos = list(vinculos)
    if not vinculos:
        return None
    dias = sorted({vinculo.dia_semana for vinculo in vinculos})
    pedido = {'dias': dias, 'ida': None, 'volta': None, 'linhas': {}, 'excecoes': {}}
    for sentido in ('ida', 'volta'):
        do_sentido = [v for v in vinculos if v.programacao.rota.sentido == sentido]
        if not do_sentido:
            continue
        # Na ida o aluno sobe no ponto dele; na volta, desce nele.
        ponto = (lambda v: v.ponto_embarque) if sentido == 'ida' else (lambda v: v.ponto_desembarque)
        principal = Counter(ponto(v).pk for v in do_sentido).most_common(1)[0][0]
        pedido[sentido] = _local(next(ponto(v) for v in do_sentido if ponto(v).pk == principal))
        pedido['linhas'][sentido] = Counter(v.programacao_id for v in do_sentido).most_common(1)[0][0]
        por_dia = {v.dia_semana: v for v in do_sentido}
        for dia in dias:
            vinculo = por_dia.get(dia)
            if vinculo is None:
                pedido['excecoes'][f'{dia}-{sentido}'] = 'nao'
            elif ponto(vinculo).pk != principal:
                pedido['excecoes'][f'{dia}-{sentido}'] = _local(ponto(vinculo))
    return pedido


def ler_pedido(dados):
    """Valida o pedido enviado pelo responsável. Devolve (turno de estudo, pedido).

    Além do ponto de cada sentido, o pedido guarda a linha preferida (`linhas`) e as
    mudanças de dias específicos (`excecoes`): 'nao' quando o aluno não usa o ônibus
    naquele dia e sentido, ou o local do outro ponto.
    """
    turno = dados.get('turno_estudo', '')
    if turno not in dict(Aluno.TURNOS_ESTUDO):
        raise ValidationError('Selecione o turno de estudo do aluno.')
    try:
        dias = sorted({int(dia) for dia in dados.getlist('dias')})
    except ValueError:
        dias = []
    if not dias or any(dia not in range(7) for dia in dias):
        raise ValidationError('Marque os dias em que o aluno vai usar o transporte.')
    linhas = {
        sentido: [
            p for p in programacoes_disponiveis().filter(rota__sentido=sentido) if atende_turno(p, turno, sentido)
        ]
        for sentido in ('ida', 'volta')
    }

    def parada_escolhida(sentido, escolhido):
        return next((
            parada for programacao in linhas[sentido] for parada in _pontos_do_aluno(programacao)
            if str(parada.pk) == str(escolhido)
        ), None)

    pedido = {'dias': dias, 'ida': None, 'volta': None, 'linhas': {}, 'excecoes': {}}
    paradas = {}
    for sentido in ('ida', 'volta'):
        escolhido = dados.get(f'ponto_{sentido}', '')
        if not escolhido:
            continue
        paradas[sentido] = parada_escolhida(sentido, escolhido)
        if paradas[sentido] is None:
            raise ValidationError('Escolha um ponto que atenda o turno do aluno.')
        pedido[sentido] = _local(paradas[sentido])
    if not paradas:
        raise ValidationError('Escolha o ponto do aluno para a ida, para a volta ou para as duas.')

    try:
        excecoes = json.loads(dados.get('excecoes') or '{}')
    except ValueError:
        excecoes = None
    if not isinstance(excecoes, dict):
        raise ValidationError('As mudanças de dias específicos são inválidas.')
    paradas_do_dia = {}
    for chave, valor in excecoes.items():
        dia, _, sentido = str(chave).partition('-')
        if not dia.isdigit() or int(dia) not in dias or sentido not in paradas:
            raise ValidationError('Há uma mudança para um dia ou sentido que não foi marcado.')
        if valor == 'nao':
            pedido['excecoes'][f'{int(dia)}-{sentido}'] = 'nao'
            continue
        parada = parada_escolhida(sentido, valor)
        if parada is None:
            raise ValidationError('Escolha um ponto que atenda o turno do aluno no dia alterado.')
        paradas_do_dia[int(dia), sentido] = parada
        pedido['excecoes'][f'{int(dia)}-{sentido}'] = _local(parada)

    # Cada dia e sentido usado precisa de uma linha que rode no dia e passe no ponto daquele dia.
    usados = 0
    for sentido, parada in paradas.items():
        faltam = []
        for dia in dias:
            if pedido['excecoes'].get(f'{dia}-{sentido}') == 'nao':
                continue
            ponto = paradas_do_dia.get((dia, sentido), parada)
            if any(dia in p.dias_semana and _passa_perto(p, ponto) for p in linhas[sentido]):
                usados += 1
            else:
                faltam.append(NOMES_DIAS[dia])
        if faltam:
            raise ValidationError(
                f'Nenhuma linha de {sentido} passa no ponto escolhido em: {", ".join(faltam)}. '
                'Desmarque esses dias ou escolha outro ponto.'
            )
    if not usados:
        raise ValidationError('Nenhum dia ficou com transporte.')

    for sentido, parada in paradas.items():
        escolhida = dados.get(f'linha_{sentido}', '')
        if not escolhida:
            continue
        programacao = next((p for p in linhas[sentido] if str(p.pk) == str(escolhida)), None)
        if programacao is None or not _passa_perto(programacao, parada):
            raise ValidationError(f'A linha de {sentido} escolhida não passa no ponto do aluno.')
        pedido['linhas'][sentido] = programacao.pk
    return turno, pedido


def ler_vinculos(texto, turno):
    """Valida as viagens montadas pela instituição.

    Devolve {(dia, sentido): (programação, embarque, desembarque)}.
    """
    try:
        itens = json.loads(texto or '')
    except ValueError:
        raise ValidationError('Os dados das viagens são inválidos.')
    if not isinstance(itens, list) or not itens:
        raise ValidationError('Defina ao menos uma viagem de ida ou de volta.')
    if turno not in TURNOS_POR_ESTUDO:
        raise ValidationError('Selecione o turno de estudo do aluno.')
    disponiveis = {p.pk: p for p in programacoes_disponiveis()}
    escolhas = {}
    for item in itens:
        try:
            if not isinstance(item, dict) or any(isinstance(item.get(c), bool) for c in item):
                raise TypeError
            dia = int(item['dia_semana'])
            programacao_id = int(item['programacao_id'])
            embarque_id = int(item['ponto_embarque_id'])
            desembarque_id = int(item['ponto_desembarque_id'])
        except (KeyError, TypeError, ValueError):
            raise ValidationError('Os dados das viagens são inválidos.')
        programacao = disponiveis.get(programacao_id)
        if programacao is None:
            raise ValidationError('Uma linha selecionada não está mais disponível.')
        sentido = programacao.rota.sentido
        if sentido not in TURNOS_POR_ESTUDO[turno]:
            raise ValidationError('O sentido da linha selecionada é inválido.')
        if dia not in programacao.dias_semana:
            raise ValidationError('Uma linha selecionada não roda no dia informado.')
        if not atende_turno(programacao, turno, sentido):
            raise ValidationError(f'A linha de {sentido} não corresponde ao turno de estudo do aluno.')
        if (dia, sentido) in escolhas:
            raise ValidationError('Escolha apenas uma linha por sentido em cada dia.')
        paradas = list(programacao.rota.paradas.all())
        por_id = {parada.pk: parada for parada in paradas}
        embarque, desembarque = por_id.get(embarque_id), por_id.get(desembarque_id)
        if not embarque or not desembarque:
            raise ValidationError('Escolha pontos que pertençam ao trajeto da linha selecionada.')
        if embarque.ordem >= desembarque.ordem:
            raise ValidationError('O desembarque precisa vir depois do embarque no trajeto.')
        # A escola é o fim da ida e o começo da volta: não serve de ponto do aluno.
        if (embarque if sentido == 'ida' else desembarque) == (paradas[-1] if sentido == 'ida' else paradas[0]):
            raise ValidationError('O ponto do aluno não pode ser a escola.')
        escolhas[dia, sentido] = (programacao, embarque, desembarque)
    # Com ida e volta no mesmo dia, a volta não pode sair antes de a ida chegar.
    for (dia, sentido), (volta, _, _) in escolhas.items():
        ida = escolhas.get((dia, 'ida'))
        if sentido != 'volta' or not ida:
            continue
        inicio = ida[0].horario_saida
        chegada = inicio.hour * 60 + inicio.minute + ida[0].duracao_minutos
        if volta.horario_saida.hour * 60 + volta.horario_saida.minute < chegada:
            raise ValidationError('A linha de volta sai antes de a linha de ida chegar à escola.')
    return escolhas
