"""Linhas fictícias da tarde e da noite, para a demonstração não ter ônibus só de manhã.

Cada linha da manhã ganha ida à tarde, volta no fim da tarde, ida e volta à noite, no mesmo trajeto e
ônibus, com um motorista do segundo turno. Parte dos alunos fictícios muda de turno junto.
"""

from datetime import time

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction

from alunos.models import Aluno
from usuarios.models import Motorista, Usuario

from .models import ConfiguracaoFrota, ProgramacaoTransporte, RotaPlanejada, VinculoTransporte
from .services import programacao_em_conflito

CHAVE = 'turnos_tarde_e_noite_v1'
DOMINIO = '@example.test'
IDA, VOLTA = RotaPlanejada.SENTIDO_IDA, RotaPlanejada.SENTIDO_VOLTA
# (turno, sentido, primeira saída). As linhas saem a cada 4 minutos, como as da manhã.
HORARIOS = (
    ('tarde', IDA, 14 * 60), ('tarde', VOLTA, 17 * 60 + 30),
    ('noite', IDA, 19 * 60), ('noite', VOLTA, 22 * 60 + 10),
)
INTERVALO = 4
# Se o ônibus já tem viagem no horário, a linha sai um pouco depois.
ESPERAS = (0, 15, 30, 45)
# Turno de estudo dos alunos de cada ônibus, em rodízio. Vazio: continua como está.
RODIZIO = ('manha', 'tarde', 'integral_manha_tarde', 'noite', 'integral_tarde_noite',
           'manha', 'tarde', 'integral_manha_tarde', 'noite', '')
# Linhas novas que cada turno de estudo passa a usar; no sentido ausente, o aluno segue na linha atual.
LINHAS_DO_ESTUDO = {
    'manha': {},
    'tarde': {IDA: 'tarde', VOLTA: 'tarde'},
    'noite': {IDA: 'noite', VOLTA: 'noite'},
    'integral_manha_tarde': {VOLTA: 'tarde'},
    'integral_tarde_noite': {IDA: 'tarde', VOLTA: 'noite'},
}
NOMES = (
    ('Renata', 'Farias'), ('Cláudio', 'Nogueira'), ('Vanessa', 'Prado'), ('Sérgio', 'Amaral'),
    ('Luciana', 'Teles'), ('Marcelo', 'Queiroz'), ('Patrícia', 'Leal'), ('Edson', 'Vasques'),
    ('Simara', 'Brandão'), ('Rogério', 'Pacheco'),
)


def programacoes_novas():
    """Identificadores das linhas criadas aqui."""
    marcador = ConfiguracaoFrota.objects.filter(chave=CHAVE, aplicado=True).first()
    return marcador.dados.get('programacoes', []) if marcador else []


def _motorista(indice):
    email = f'motorista.turno2.{indice + 1:02d}{DOMINIO}'
    existente = Motorista.objects.filter(usuario__email=email).first()
    if existente:
        return existente
    nome, sobrenome = NOMES[indice % len(NOMES)]
    usuario = Usuario.objects.create_user(
        username=email, email=email, password=None, first_name=nome, last_name=sobrenome, is_aprovado=True,
    )
    cpf = next(
        f'{numero:011d}' for numero in range(81000000000 + indice, 81000001000)
        if not Motorista.objects.filter(cpf=f'{numero:011d}').exists()
    )
    return Motorista.objects.create(usuario=usuario, cpf=cpf, foto_perfil=_foto(indice))


def _foto(indice):
    from .management.commands.povoar_cenario_transporte import _png_avatar
    nome = f'seed_cenario/perfis/motorista-turno2-{indice + 1:02d}.png'
    try:
        if not default_storage.exists(nome):
            default_storage.save(nome, ContentFile(_png_avatar(700 + indice)))
    except Exception:  # sem armazenamento, o motorista fica com as iniciais
        return ''
    return nome


def _linhas_da_manha():
    """Um par (ida, volta) por ônibus da demonstração: as linhas que vão ganhar outros turnos."""
    from .simulacao import programacoes_demo
    pares = {}
    for programacao in programacoes_demo():
        if programacao.rota.paradas.count() >= 3 and len(programacao.rota.trajeto) > 1:
            pares.setdefault(programacao.veiculo_id, {}).setdefault(programacao.rota.sentido, programacao)
    return [(par[IDA], par[VOLTA]) for par in pares.values() if len(par) == 2]


def _mudar_alunos(ida, volta, novas):
    """Passa alunos fictícios para os outros turnos, com os mesmos pontos e dias."""
    from .apresentacao import filhos_da_apresentacao
    alunos = Aluno.objects.filter(
        vinculos_transporte__programacao=ida, vinculos_transporte__ativo=True,
        is_aprovado=True, deleted_at__isnull=True, turno_estudo='integral_manha_tarde',
        responsavel__usuario__email__endswith=DOMINIO,
    ).exclude(pk__in=filhos_da_apresentacao()).exclude(
        # Quem está numa viagem agora precisa da reserva para o desembarque.
        eventos__rota__ativa=True,
    ).distinct().order_by('pk')
    for indice, aluno in enumerate(alunos):
        turno = RODIZIO[indice % len(RODIZIO)]
        if not turno:
            continue
        destino = {sentido: novas.get((linha, sentido)) for sentido, linha in LINHAS_DO_ESTUDO[turno].items()}
        if None in destino.values():
            continue
        for sentido, nova in destino.items():
            VinculoTransporte.objects.filter(
                aluno=aluno, programacao=ida if sentido == IDA else volta,
            ).update(programacao=nova)
        Aluno.objects.filter(pk=aluno.pk).update(turno_estudo=turno)


@transaction.atomic
def povoar():
    """Cria as linhas dos outros turnos. Roda uma vez; devolve quantas criou."""
    marcador, _ = ConfiguracaoFrota.objects.get_or_create(chave=CHAVE)
    # Antes de o cenário estar preparado, os horários da manhã ainda vão mudar.
    preparado = ConfiguracaoFrota.objects.filter(chave='operacao_demo_preparada', aplicado=True).exists()
    linhas = _linhas_da_manha() if preparado and not marcador.aplicado else []
    if not linhas:
        return 0
    criadas = []
    for indice, (ida, volta) in enumerate(linhas):
        motorista, novas = _motorista(indice), {}
        for turno, sentido, primeira in HORARIOS:
            base = ida if sentido == IDA else volta
            for espera in ESPERAS:
                minutos = primeira + indice % len(NOMES) * INTERVALO + espera
                nova = ProgramacaoTransporte(
                    veiculo=base.veiculo, rota=base.rota, motorista=motorista, turno=turno,
                    horario_saida=time(minutos // 60, minutos % 60), duracao_minutos=base.duracao_minutos,
                    dias_semana=[dia for dia in base.dias_semana if dia < 5] or base.dias_semana,
                )
                if programacao_em_conflito(nova) is None:
                    break
            else:  # o ônibus está ocupado por quem usa o sistema: fica como está
                continue
            base.veiculo.motoristas_autorizados.add(motorista)
            nova.save()
            novas[turno, sentido] = nova
            criadas.append(nova.pk)
        _mudar_alunos(ida, volta, novas)
    marcador.aplicado, marcador.dados = True, {'programacoes': criadas}
    marcador.save(update_fields=['aplicado', 'dados'])
    return len(criadas)
