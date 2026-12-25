"""Privacidade dos perfis que não são alunos: responsável, motorista e instituição.

Eles só têm dados comuns, usados por contrato ou legítimo interesse (LGPD, art. 7º, V e IX).
Por isso o sistema registra a ciência do aviso, e não um consentimento.
"""

from datetime import timedelta

from django.db import transaction
from django.db.models import ProtectedError, Q
from django.utils import timezone

from usuarios.models import Instituicao, Motorista, RegistroAuditoria, Responsavel

# Mudou o que é coletado, a finalidade ou o compartilhamento: suba a versão.
# Cada pessoa volta a confirmar a leitura no próximo acesso.
VERSAO_AVISO = '1.0'

GUARDA_PERFIL = timedelta(days=365)
DOMINIO_REMOVIDO = '@removido.invalid'
CHAVE_SESSAO = 'confirmar_aviso_privacidade'


def precisa_confirmar(usuario):
    return usuario.ciencia_aviso_versao != VERSAO_AVISO


def registrar_ciencia(usuario, salvar=True):
    usuario.ciencia_aviso_versao, usuario.ciencia_aviso_em = VERSAO_AVISO, timezone.now()
    if salvar:
        usuario.save(update_fields=['ciencia_aviso_versao', 'ciencia_aviso_em'])


def _fotos(perfil):
    return [perfil.foto_perfil.name, perfil.foto_perfil_mini.name]


def _apagar_foto(perfil):
    from alunos.termos import apagar_arquivos
    nomes = _fotos(perfil)
    if not any(nomes):
        return False
    perfil.foto_perfil = perfil.foto_perfil_mini = None
    perfil.save(update_fields=['foto_perfil', 'foto_perfil_mini'])
    apagar_arquivos(nomes)
    return True


def _limpar_rastros(usuario):
    # A auditoria mantém o que foi feito, sem dizer por quem.
    RegistroAuditoria.objects.filter(Q(usuario=usuario) | Q(usuario_email__iexact=usuario.email)).update(
        usuario_email='', ip=None, user_agent='',
    )


@transaction.atomic
def eliminar_conta(perfil):
    """Apaga a conta e os dados pessoais. O histórico das viagens continua, sem identificar a pessoa."""
    from alunos.termos import apagar_arquivos
    usuario = perfil.usuario
    _limpar_rastros(usuario)
    try:
        with transaction.atomic():
            nomes = _fotos(perfil)
            usuario.delete()
            apagar_arquivos(nomes)
            return
    except ProtectedError:
        pass
    # Motorista ligado a programações: o registro fica, sem nenhum dado que o identifique.
    _apagar_foto(perfil)
    perfil.cpf = f'X{perfil.pk:010d}'
    perfil.save(update_fields=['cpf'])
    usuario.first_name, usuario.last_name = 'Motorista', 'removido'
    usuario.email = usuario.username = f'conta-{usuario.pk}{DOMINIO_REMOVIDO}'
    usuario.is_active, usuario.last_login = False, None
    usuario.ciencia_aviso_versao, usuario.ciencia_aviso_em = '', None
    usuario.set_unusable_password()
    usuario.save()
    usuario.notificacoes.all().delete()


def _tem_prova_guardada(perfil):
    """A conta de quem assinou, enviou ou conferiu um termo existe enquanto o termo existir."""
    from alunos.models import TermoConsentimento
    usuario = perfil.usuario
    condicao = Q(enviado_por=usuario) | Q(conferido_por=usuario) | Q(revogado_por=usuario) | Q(criado_por=usuario)
    if isinstance(perfil, Responsavel):
        # Apagar o responsável levaria junto os alunos, que têm prazo próprio.
        if perfil.alunos.exists():
            return True
        condicao |= Q(responsavel=perfil)
    return TermoConsentimento.objects.filter(condicao).exists()


def eliminar_perfis_vencidos(agora=None):
    """Contas excluídas há mais de um ano (LGPD, arts. 15 e 16)."""
    limite = (agora or timezone.now()) - GUARDA_PERFIL
    totais = {'contas': 0, 'fotos_de_contas': 0}
    for modelo in (Responsavel, Motorista, Instituicao):
        vencidos = modelo.objects.filter(deleted_at__lt=limite, usuario__is_superuser=False).exclude(
            usuario__email__endswith=DOMINIO_REMOVIDO,
        ).select_related('usuario')
        for perfil in vencidos:
            if _tem_prova_guardada(perfil):
                with transaction.atomic():
                    totais['fotos_de_contas'] += _apagar_foto(perfil)
            else:
                eliminar_conta(perfil)
                totais['contas'] += 1
    return totais


def foi_eliminado(perfil):
    return perfil.usuario.email.endswith(DOMINIO_REMOVIDO)
