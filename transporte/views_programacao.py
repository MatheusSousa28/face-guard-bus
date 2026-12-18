"""Telas da programação (dados, alunos, trocas e migração), da alteração de uma viagem e do local da escola."""

import json
from collections import Counter
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from usuarios.models import Motorista

from .alteracao_viagem import alterar_viagem, horario_valido, opcoes, pode_alterar
from .local_escola import mover_escola, trajetos_da_escola, trecho_atual
from .migracao import (
    conflito, destinos_compativeis, executar_migracao, planejar_migracao, resumo_por_aluno,
    trocar_motorista_programacao,
)
from .models import ProgramacaoTransporte, Rota, Veiculo, Viagem, VinculoTransporte
from .pedidos import local_da_escola
from .services import calcular_ocupacao_trechos
from .views import _anotar_impacto, _endereco_de_volta

DIAS_CURTOS = ('Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom')


def _da_instituicao(usuario):
    return hasattr(usuario, 'instituicao') or usuario.is_superuser


def _programacao(programacao_id):
    return get_object_or_404(
        ProgramacaoTransporte.objects.select_related('rota', 'veiculo', 'motorista__usuario'), pk=programacao_id,
    )


def _painel_programacoes():
    return f"{reverse('painel_gestao_transporte')}?aba=programacoes"


def _alunos_da_programacao(programacao):
    """Um item por aluno: dias reservados e os pontos mais usados."""
    vinculos = list(programacao.vinculos_alunos.filter(ativo=True).select_related(
        'aluno', 'ponto_embarque', 'ponto_desembarque',
    ).order_by('aluno__nome', 'dia_semana'))
    alunos = {}
    for vinculo in vinculos:
        item = alunos.setdefault(vinculo.aluno_id, {'aluno': vinculo.aluno, 'dias': [], 'sobe': Counter(), 'desce': Counter()})
        item['dias'].append(vinculo.dia_semana)
        item['sobe'][vinculo.ponto_embarque] += 1
        item['desce'][vinculo.ponto_desembarque] += 1
    for item in alunos.values():
        item['sobe'] = item['sobe'].most_common(1)[0][0]
        item['desce'] = item['desce'].most_common(1)[0][0]
        item['dias_curtos'] = [DIAS_CURTOS[dia] for dia in item['dias']]
    return list(alunos.values())


@login_required(login_url='login')
def programacao_detalhe(request, programacao_id):
    if not _da_instituicao(request.user):
        return redirect('home')
    programacao = _programacao(programacao_id)
    hoje = timezone.localdate()
    voltar = _endereco_de_volta(request, _painel_programacoes())
    paradas = list(programacao.rota.paradas.order_by('ordem'))
    capacidade = programacao.veiculo.capacidade

    dias = []
    for dia in sorted(programacao.dias_semana):
        trechos = calcular_ocupacao_trechos(programacao, dia)
        pico = max((trecho['alunos'] for trecho in trechos), default=0)
        dias.append({
            'nome': DIAS_CURTOS[dia], 'pico': pico,
            'percentual': min(100, round(100 * pico / capacidade)) if capacidade else 0,
        })
    pico_semana = max((dia['pico'] for dia in dias), default=0)

    # Ônibus que podem assumir: o aviso aparece antes de escolher, não depois de falhar.
    onibus = []
    for veiculo in Veiculo.objects.filter(ativo=True).exclude(pk=programacao.veiculo_id).order_by('modelo', 'placa'):
        motivo = (
            f'{veiculo.capacidade} lugares, poucos para {pico_semana} alunos' if veiculo.capacidade < pico_semana
            else conflito(programacao, veiculo_id=veiculo.pk)
        )
        onibus.append({'veiculo': veiculo, 'motivo': motivo})
    onibus.sort(key=lambda item: bool(item['motivo']))

    autorizados = set(programacao.veiculo.motoristas_autorizados.values_list('pk', flat=True))
    motoristas = []
    for motorista in Motorista.objects.filter(
        usuario__is_aprovado=True, usuario__is_active=True, deleted_at__isnull=True,
    ).exclude(pk=programacao.motorista_id).select_related('usuario').order_by('usuario__first_name', 'usuario__last_name'):
        motoristas.append({
            'motorista': motorista, 'autorizado': motorista.pk in autorizados,
            'motivo': conflito(programacao, motorista_id=motorista.pk),
        })
    motoristas.sort(key=lambda item: (bool(item['motivo']), not item['autorizado']))

    proximas = list(Viagem.objects.filter(programacao=programacao, data__gte=hoje).select_related(
        'veiculo', 'motorista__usuario',
    ).order_by('data', 'horario_saida', 'pk')[:6])
    for viagem in proximas:
        viagem.dia_curto = DIAS_CURTOS[viagem.data.weekday()]
    _anotar_impacto([programacao], 'programacao', hoje)
    return render(request, 'transporte/programacao_detalhe.html', {
        'programacao': programacao,
        'paradas': paradas,
        'dias': dias,
        'alunos': _alunos_da_programacao(programacao),
        'proximas': proximas,
        'onibus': onibus,
        'motoristas': motoristas,
        'em_andamento': Viagem.objects.filter(programacao=programacao, status=Viagem.STATUS_EM_ANDAMENTO).exists(),
        'voltar': voltar,
        'aqui': f"{request.path}?{urlencode({'voltar': voltar})}",
    })


@login_required(login_url='login')
def trocar_motorista(request, programacao_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not _da_instituicao(request.user):
        return redirect('home')
    programacao = get_object_or_404(ProgramacaoTransporte, pk=programacao_id, ativa=True)
    aqui = _endereco_de_volta(request, reverse('programacao_detalhe', args=[programacao.pk]))
    motorista_id = request.POST.get('motorista', '')
    motorista = Motorista.objects.select_related('usuario').filter(pk=motorista_id).first() if motorista_id.isdigit() else None
    if not motorista:
        messages.error(request, 'Escolha o motorista que vai assumir a programação.')
        return redirect(aqui)
    try:
        resultado = trocar_motorista_programacao(programacao, motorista)
    except ValidationError as erro:
        messages.error(request, ' '.join(erro.messages))
        return redirect(aqui)
    texto = f'{motorista.usuario.get_full_name()} assume a programação a partir da próxima viagem.'
    if resultado['motorista_autorizado']:
        texto += ' Também recebeu autorização para dirigir o ônibus da programação.'
    messages.success(request, texto)
    return redirect(aqui)


@login_required(login_url='login')
def migrar_reservas(request, programacao_id):
    if not _da_instituicao(request.user):
        return redirect('home')
    origem = _programacao(programacao_id)
    detalhe = reverse('programacao_detalhe', args=[origem.pk])
    voltar = _endereco_de_volta(request, detalhe)
    # Vindo da desativação de um trajeto, as outras programações dele não servem de destino.
    de_trajeto = (request.POST.get('de_trajeto') or request.GET.get('de_trajeto')) == '1'
    destinos = destinos_compativeis(origem)
    if de_trajeto:
        destinos = destinos.exclude(rota_id=origem.rota_id)

    if request.method == 'POST':
        destino_id = request.POST.get('destino', '')
        destino = destinos.filter(pk=destino_id).first() if destino_id.isdigit() else None
        if not destino:
            messages.error(request, 'Escolha a programação que vai receber os alunos.')
            return redirect(f"{request.path}?{urlencode({'voltar': voltar, 'de_trajeto': int(de_trajeto)})}")
        try:
            plano = executar_migracao(origem, destino)
        except ValidationError as erro:
            messages.error(request, ' '.join(erro.messages))
            return redirect(f"{request.path}?{urlencode({'voltar': voltar, 'destino': destino.pk, 'de_trajeto': int(de_trajeto)})}")
        alunos = len({item['vinculo'].aluno_id for item in plano['migram']})
        texto = f"Reservas de {alunos} aluno{'s' if alunos != 1 else ''} levadas para {destino.rota.nome} às {destino.horario_saida:%H:%M}. As famílias foram avisadas."
        if origem.vinculos_alunos.filter(ativo=True).exists():
            messages.warning(request, texto + ' Algumas reservas não cabiam e continuam nesta programação.')
        else:
            messages.success(request, texto + ' Já é possível desativar a programação.')
        return redirect(voltar)

    destinos = list(destinos)
    for destino in destinos:
        destino.plano = planejar_migracao(origem, destino)
        destino.alunos_migram = len({item['vinculo'].aluno_id for item in destino.plano['migram']})
        destino.alunos_ficam = len({item['vinculo'].aluno_id for item in destino.plano['ficam']})
        destino.dias_curtos = [DIAS_CURTOS[dia] for dia in sorted(destino.dias_semana)]
    # As que recebem mais alunos primeiro.
    destinos.sort(key=lambda d: (-d.alunos_migram, d.alunos_ficam))
    escolhido_id = request.GET.get('destino', '')
    escolhido = next((d for d in destinos if str(d.pk) == escolhido_id), None) or (destinos[0] if destinos else None)
    return render(request, 'transporte/migrar_reservas.html', {
        'origem': origem,
        'destinos': destinos,
        'escolhido': escolhido,
        'resumo': resumo_por_aluno(escolhido.plano) if escolhido else [],
        'total_alunos': origem.vinculos_alunos.filter(ativo=True).values('aluno_id').distinct().count(),
        'voltar': voltar,
        'de_trajeto': de_trajeto,
        'dias_curtos': DIAS_CURTOS,
    })


@login_required(login_url='login')
def editar_viagem(request, viagem_id):
    """Troca o ônibus, o motorista ou o horário só desta viagem e avisa as famílias."""
    if not _da_instituicao(request.user):
        return redirect('home')
    viagem = get_object_or_404(Viagem.objects.select_related(
        'programacao__rota', 'programacao__veiculo', 'programacao__motorista__usuario', 'veiculo', 'motorista__usuario',
    ), pk=viagem_id)
    voltar = _endereco_de_volta(request, f"{reverse('painel_gestao_transporte')}?aba=viagens")
    if not pode_alterar(viagem):
        messages.error(request, 'Só viagens programadas de hoje em diante podem ser alteradas.')
        return redirect(voltar)

    valores = {
        'veiculo': str(viagem.veiculo_efetivo_id), 'motorista': str(viagem.motorista_efetivo_id),
        'horario': f'{viagem.horario_saida:%H:%M}', 'motivo': viagem.motivo_alteracao,
    }
    if request.method == 'POST':
        valores = {campo: request.POST.get(campo, '').strip() for campo in valores}
        veiculo = Veiculo.objects.filter(pk=valores['veiculo']).first() if valores['veiculo'].isdigit() else None
        motorista = (
            Motorista.objects.select_related('usuario').filter(pk=valores['motorista']).first()
            if valores['motorista'].isdigit() else None
        )
        horario = horario_valido(valores['horario'])
        if not (veiculo and motorista and horario):
            messages.error(request, 'Escolha o ônibus, o motorista e um horário válido.')
        else:
            try:
                resultado = alterar_viagem(viagem, veiculo, motorista, horario, valores['motivo'])
            except ValidationError as erro:
                messages.error(request, ' '.join(erro.messages))
            else:
                texto = f"Viagem de {viagem.data:%d/%m} alterada: {', '.join(resultado['mudou'])}."
                if resultado['motorista_autorizado']:
                    texto += f' {motorista.usuario.get_full_name()} agora tem autorização para dirigir o ônibus {veiculo.placa}.'
                avisados = resultado['avisados']
                texto += f" {avisados} família{'s' if avisados != 1 else ''} avisada{'s' if avisados != 1 else ''}." if avisados else ' Nenhum aluno tinha reserva nesta data.'
                messages.success(request, texto)
                return redirect(voltar)

    return render(request, 'transporte/editar_viagem.html', {
        'viagem': viagem,
        'programacao': viagem.programacao,
        'opcoes': opcoes(viagem),
        'valores': valores,
        'reservados': VinculoTransporte.objects.filter(
            programacao=viagem.programacao, dia_semana=viagem.data.weekday(), ativo=True,
            aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
        ).values('aluno_id').distinct().count(),
        'dia_curto': DIAS_CURTOS[viagem.data.weekday()],
        'voltar': voltar,
    })


@login_required(login_url='login')
def local_da_escola_tela(request):
    """Mostra e muda o local da escola, com a prévia dos trechos de cada trajeto que mudam."""
    if not _da_instituicao(request.user):
        return redirect('home')
    voltar = _endereco_de_volta(request, f"{reverse('painel_gestao_transporte')}?aba=trajetos")
    atual = local_da_escola()
    if request.method == 'POST':
        try:
            latitude = float(request.POST.get('latitude', ''))
            longitude = float(request.POST.get('longitude', ''))
            caminhos = json.loads(request.POST.get('caminhos') or '{}')
            if not isinstance(caminhos, dict):
                raise ValueError
        except (TypeError, ValueError):
            messages.error(request, 'Marque o local da escola no mapa.')
            return redirect(f"{request.path}?{urlencode({'voltar': voltar})}")
        try:
            resultado = mover_escola(request.POST.get('nome', ''), latitude, longitude, caminhos)
        except ValidationError as erro:
            messages.error(request, ' '.join(erro.messages))
            return redirect(f"{request.path}?{urlencode({'voltar': voltar})}")
        if resultado['so_nome']:
            messages.success(request, 'Nome da escola atualizado nos trajetos.')
            return redirect(voltar)
        total, retos = resultado['trajetos'], resultado['trajetos'] - resultado['pelas_ruas']
        texto = f"Local da escola atualizado. {total} trajeto{'s' if total != 1 else ''} com o trecho da escola refeito."
        if retos:
            texto += f" {retos} ficou em linha reta nesse trecho; ajuste as ruas na edição do trajeto." if retos == 1 else f" {retos} ficaram em linha reta nesse trecho; ajuste as ruas na edição de cada trajeto."
        messages.success(request, texto)
        return redirect(voltar)

    mudam, fora = trajetos_da_escola(atual)
    dados = {
        'escola': atual,
        'trajetos': [{
            'id': item['rota'].pk, 'nome': item['rota'].nome, 'sentido': item['rota'].sentido,
            'vizinha': {'nome': item['vizinha'].nome, 'lat': float(item['vizinha'].latitude), 'lng': float(item['vizinha'].longitude)},
            'trecho': trecho_atual(item),
        } for item in mudam],
    }
    return render(request, 'transporte/local_escola.html', {
        'escola': atual,
        'dados': dados,
        'mudam': mudam,
        'fora': fora,
        'em_andamento': Rota.objects.filter(ativa=True).select_related('viagem__programacao__rota', 'veiculo')[:5],
        'carto_api_key': settings.CARTO_API_KEY,
        'voltar': voltar,
    })
