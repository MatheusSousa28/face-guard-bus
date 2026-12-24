"""Troca de ônibus, motorista ou horário de uma única viagem, com aviso às famílias."""

from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from usuarios.models import Motorista
from usuarios.notificacoes import avisar_motoristas, avisar_responsaveis

from .models import ProgramacaoTransporte, Veiculo, Viagem, VinculoTransporte
from .services import calcular_ocupacao_trechos


def pode_alterar(viagem):
    return viagem.status == Viagem.STATUS_PROGRAMADA and viagem.data >= timezone.localdate()


def pico_de_alunos(viagem):
    """Mais alunos ao mesmo tempo no ônibus, pelas reservas do dia da semana da viagem."""
    trechos = calcular_ocupacao_trechos(viagem.programacao, viagem.data.weekday())
    return max((trecho['alunos'] for trecho in trechos), default=0)


def ocupados(viagem, horario):
    """Ônibus e motoristas já em outra viagem do mesmo dia que cruza este horário."""
    inicio = datetime.combine(viagem.data, horario)
    fim = inicio + timedelta(minutes=viagem.programacao.duracao_minutos)
    veiculos, motoristas = {}, {}
    for outra in Viagem.objects.filter(
        data=viagem.data, status__in=(Viagem.STATUS_PROGRAMADA, Viagem.STATUS_EM_ANDAMENTO),
    ).exclude(pk=viagem.pk).select_related('programacao__rota'):
        inicio_outra = datetime.combine(outra.data, outra.horario_saida)
        if inicio < inicio_outra + timedelta(minutes=outra.programacao.duracao_minutos) and inicio_outra < fim:
            texto = f'Em {outra.programacao.rota.nome} às {outra.horario_saida:%H:%M}'
            veiculos.setdefault(outra.veiculo_efetivo_id, texto)
            motoristas.setdefault(outra.motorista_efetivo_id, texto)
    # Datas mais distantes ainda não têm as viagens geradas: vale a programação de cada dia.
    geradas = Viagem.objects.filter(data=viagem.data, extra=False).values('programacao_id')
    for programacao in ProgramacaoTransporte.objects.filter(ativa=True).exclude(
        pk__in=geradas,
    ).exclude(pk=viagem.programacao_id).select_related('rota'):
        if viagem.data.weekday() not in programacao.dias_semana:
            continue
        inicio_outra = datetime.combine(viagem.data, programacao.horario_saida)
        if inicio < inicio_outra + timedelta(minutes=programacao.duracao_minutos) and inicio_outra < fim:
            texto = f'Em {programacao.rota.nome} às {programacao.horario_saida:%H:%M}'
            veiculos.setdefault(programacao.veiculo_id, texto)
            motoristas.setdefault(programacao.motorista_id, texto)
    return veiculos, motoristas


def opcoes(viagem):
    """Ônibus e motoristas que podem fazer a viagem, com o motivo dos que não podem."""
    pico = pico_de_alunos(viagem)
    programacao = viagem.programacao
    veiculo_atual, motorista_atual = viagem.veiculo_efetivo_id, viagem.motorista_efetivo_id
    veiculos_ocupados, motoristas_ocupados = ocupados(viagem, viagem.horario_saida)
    onibus = []
    for veiculo in Veiculo.objects.filter(ativo=True).order_by('modelo', 'placa'):
        motivo = (
            f'{veiculo.capacidade} lugares, poucos para {pico} alunos' if veiculo.capacidade < pico
            else veiculos_ocupados.get(veiculo.pk, '')
        )
        onibus.append({
            'veiculo': veiculo, 'motivo': motivo, 'atual': veiculo.pk == veiculo_atual,
            'padrao': veiculo.pk == programacao.veiculo_id,
        })
    autorizados = set(
        Veiculo.motoristas_autorizados.through.objects.filter(veiculo_id=veiculo_atual).values_list('motorista_id', flat=True)
    )
    motoristas = []
    for motorista in Motorista.objects.filter(
        usuario__is_aprovado=True, usuario__is_active=True, deleted_at__isnull=True,
    ).select_related('usuario').order_by('usuario__first_name', 'usuario__last_name'):
        motoristas.append({
            'motorista': motorista, 'atual': motorista.pk == motorista_atual,
            'padrao': motorista.pk == programacao.motorista_id,
            'autorizado': motorista.pk in autorizados,
            'motivo': motoristas_ocupados.get(motorista.pk, ''),
        })
    # A escolha atual primeiro, depois as livres.
    onibus.sort(key=lambda item: (not item['atual'], bool(item['motivo'])))
    motoristas.sort(key=lambda item: (not item['atual'], bool(item['motivo']), not item['autorizado']))
    return {'onibus': onibus, 'motoristas': motoristas, 'pico': pico}


def _mudancas(viagem, veiculo, motorista, horario):
    mudou = []
    if horario != viagem.horario_saida:
        mudou.append(f'saída às {horario:%H:%M} (antes {viagem.horario_saida:%H:%M})')
    if veiculo.pk != viagem.veiculo_efetivo_id:
        mudou.append(f'ônibus {veiculo.modelo} placa {veiculo.placa}')
    if motorista.pk != viagem.motorista_efetivo_id:
        mudou.append(f'motorista {motorista.usuario.get_full_name()}')
    return mudou


@transaction.atomic
def alterar_viagem(viagem, veiculo, motorista, horario, motivo):
    """Grava a troca só nesta data, autoriza o motorista no ônibus se preciso e avisa as famílias."""
    # Trava só a viagem: ônibus e motorista próprios dela são opcionais (LEFT JOIN), e o
    # PostgreSQL recusa FOR UPDATE no lado anulável de um LEFT JOIN.
    viagem = Viagem.objects.select_for_update(of=('self',)).select_related(
        'programacao__rota', 'programacao__veiculo', 'programacao__motorista', 'veiculo', 'motorista',
    ).get(pk=viagem.pk)
    if not pode_alterar(viagem):
        raise ValidationError('Só viagens programadas de hoje em diante podem ser alteradas.')
    motivo = (motivo or '').strip()
    if not motivo or len(motivo) > 500:
        raise ValidationError('Explique o motivo em até 500 caracteres; as famílias recebem esse texto.')
    if viagem.data == timezone.localdate() and horario < timezone.localtime().time().replace(second=0, microsecond=0):
        raise ValidationError('O novo horário de saída já passou.')
    veiculo = Veiculo.objects.select_for_update().get(pk=veiculo.pk)
    Motorista.objects.select_for_update().get(pk=motorista.pk)
    if not veiculo.ativo:
        raise ValidationError('Este ônibus está desativado.')
    if not (motorista.usuario.is_aprovado and motorista.usuario.is_active and motorista.deleted_at is None):
        raise ValidationError('O motorista precisa estar aprovado e ativo.')
    pico = pico_de_alunos(viagem)
    if veiculo.capacidade < pico:
        raise ValidationError(f'O ônibus tem {veiculo.capacidade} lugares e a viagem chega a {pico} alunos ao mesmo tempo.')
    mudou = _mudancas(viagem, veiculo, motorista, horario)
    if not mudou:
        raise ValidationError('Nada mudou: escolha outro ônibus, motorista ou horário.')
    veiculos_ocupados, motoristas_ocupados = ocupados(viagem, horario)
    if veiculo.pk in veiculos_ocupados:
        raise ValidationError(f'O ônibus {veiculo.placa} está ocupado nesse horário: {veiculos_ocupados[veiculo.pk].lower()}.')
    if motorista.pk in motoristas_ocupados:
        raise ValidationError(f'{motorista.usuario.get_full_name()} dirige outra viagem nesse horário: {motoristas_ocupados[motorista.pk].lower()}.')
    motorista_autorizado = not veiculo.motoristas_autorizados.filter(pk=motorista.pk).exists()
    if motorista_autorizado:
        veiculo.motoristas_autorizados.add(motorista)

    programacao = viagem.programacao
    motorista_antes, horario_antes = viagem.motorista_efetivo, viagem.horario_saida
    viagem.veiculo = None if veiculo.pk == programacao.veiculo_id else veiculo
    viagem.motorista = None if motorista.pk == programacao.motorista_id else motorista
    viagem.horario_saida = horario
    # De volta ao padrão da programação, a viagem deixa de aparecer como alterada.
    padrao = not viagem.veiculo and not viagem.motorista and (viagem.extra or horario == programacao.horario_saida)
    viagem.motivo_alteracao = '' if padrao else motivo
    viagem.save(update_fields=['veiculo', 'motorista', 'horario_saida', 'motivo_alteracao'])

    vinculos = VinculoTransporte.objects.filter(
        programacao=programacao, dia_semana=viagem.data.weekday(), ativo=True,
        aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
    ).select_related('aluno__responsavel')
    titulo = f'Viagem de {viagem.data:%d/%m} alterada'
    rota = programacao.rota.nome
    avisos = [
        (vinculo.aluno, titulo, f'{vinculo.aluno.nome}, {rota}: {", ".join(mudou)}. Motivo: {motivo}')
        for vinculo in vinculos
    ]
    avisados = avisar_responsaveis(avisos, chave=f'viagem-alterada:{viagem.pk}')
    avisar_motoristas(
        _avisos_aos_motoristas(viagem, motorista_antes, motorista, horario_antes, horario, motivo),
        chave=f'viagem-alterada:{viagem.pk}',
    )
    return {'viagem': viagem, 'motorista_autorizado': motorista_autorizado, 'avisados': avisados, 'mudou': mudou}


def _avisos_aos_motoristas(viagem, antes, depois, horario_antes, horario, motivo):
    """Quem dirige fica sabendo da mudança; quem deixou de dirigir, também."""
    rota = viagem.programacao.rota.nome
    dia = 'hoje' if viagem.data == timezone.localdate() else f'em {viagem.data:%d/%m}'
    placa = viagem.veiculo_efetivo.placa
    if antes.pk != depois.pk:
        return [
            (depois, 'Nova viagem para você',
             f'{rota}, {dia} às {horario:%H:%M}, no ônibus {placa}. Motivo: {motivo}'),
            (antes, 'Viagem passada a outro motorista',
             f'{rota}, {dia} às {horario_antes:%H:%M}, não está mais com você. Motivo: {motivo}'),
        ]
    if horario < horario_antes:
        titulo = 'Viagem antecipada'
        texto = f'{rota}, {dia}: a saída passou das {horario_antes:%H:%M} para as {horario:%H:%M}.'
    elif horario > horario_antes:
        titulo = 'Viagem adiada'
        texto = f'{rota}, {dia}: a saída passou das {horario_antes:%H:%M} para as {horario:%H:%M}.'
    else:
        titulo = 'Ônibus da viagem trocado'
        texto = f'{rota}, {dia} às {horario:%H:%M}: você vai no ônibus {placa}.'
    return [(depois, titulo, f'{texto} Motivo: {motivo}')]


def horario_valido(texto):
    try:
        return datetime.strptime(texto, '%H:%M').time()
    except (TypeError, ValueError):
        return None
