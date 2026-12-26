"""Regras do termo de consentimento, iguais para o cadastro dos pais e o da instituição.

Caminho: rascunho, enviado (assinado pelo responsável), assinado (conferido e assinado também
pela instituição). O rosto só é capturado depois do envio, e nenhum aluno é aprovado sem o
termo assinado pelas duas partes.
"""

import hashlib
import logging
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone

from alunos.leitura_termo import ler
from alunos.models import Aluno, TermoConsentimento, novo_codigo_termo
from alunos.termo_pdf import gerar_termo
from alunos.validators import erro_documento, idade_em
from usuarios.models import DadosInstituicao

# Mudou finalidade, dado coletado ou compartilhamento: suba a versão. Os termos antigos passam
# a pedir nova assinatura (LGPD, art. 8º, § 6º, e art. 9º, § 2º).
VERSAO_TERMO = '1.0'

logger = logging.getLogger(__name__)

GUARDA_TERMO = timedelta(days=5 * 365)
GUARDA_HISTORICO = timedelta(days=365)
VALIDADE_RASCUNHO = timedelta(days=30)


def _resumo(arquivo):
    arquivo.seek(0)
    resumo = hashlib.sha256()
    for parte in iter(lambda: arquivo.read(65536), b''):
        resumo.update(parte)
    arquivo.seek(0)
    return resumo.hexdigest()


class ArmazenamentoIndisponivel(ValidationError):
    """O arquivo é válido, mas o armazenamento não o aceitou. Nada foi gravado."""

    def __init__(self):
        super().__init__('Não foi possível guardar o arquivo agora. O que você preencheu continua na tela. Tente de novo em instantes.')


def _salvar(termo):
    """Grava o termo e os arquivos. Uma falha do armazenamento vira aviso, não página de erro."""
    try:
        termo.save()
    except (DatabaseError, ValidationError):
        raise
    except Exception as erro:
        logger.exception('Falha ao guardar documento do termo %s', termo.codigo)
        raise ArmazenamentoIndisponivel() from erro


def apagar_arquivos(nomes):
    """Apaga do armazenamento depois que o banco confirmar. Imagens do cenário fictício são compartilhadas."""
    nomes = [nome for nome in nomes if nome and not nome.startswith('seed_cenario/')]

    def apagar():
        for nome in nomes:
            try:
                default_storage.delete(nome)
            except Exception:  # o arquivo pode já não existir; o banco não aponta mais para ele
                pass
    if nomes:
        transaction.on_commit(apagar)


def criar_termo(*, responsavel, nome, nascimento, vinculo, usuario, aluno=None):
    faltam = DadosInstituicao.atual().pendencias()
    if faltam:
        raise ValidationError('A instituição ainda precisa completar os dados que aparecem no termo.')
    if vinculo not in dict(TermoConsentimento.VINCULOS):
        raise ValidationError('Informe o vínculo do responsável com o aluno.')
    return TermoConsentimento.objects.create(
        versao=VERSAO_TERMO, responsavel=responsavel, aluno=aluno, criado_por=usuario,
        aluno_nome=nome, aluno_nascimento=nascimento, vinculo=vinculo,
        responsavel_nome=responsavel.usuario.get_full_name(), responsavel_cpf=responsavel.cpf,
        titular_adulto=idade_em(nascimento) >= 18,
    )


@transaction.atomic
def atualizar_dados(termo, *, responsavel, nome, nascimento, vinculo, confirmado=False):
    """Volta à primeira etapa de um cadastro que ainda não virou aluno.

    Mudou algo que está no papel: o termo ganha outro código e precisa ser assinado de novo.
    Devolve False, sem gravar, quando isso descartaria um documento e ninguém confirmou.
    """
    termo = _travar(termo)
    if termo.aluno_id or termo.situacao not in (*termo.ABERTAS, termo.ASSINADO):
        raise ValidationError('Este cadastro não pode mais ser alterado por aqui.')
    if vinculo not in dict(TermoConsentimento.VINCULOS):
        raise ValidationError('Informe o vínculo do responsável com o aluno.')
    atuais = (termo.responsavel_id, termo.aluno_nome, termo.aluno_nascimento, termo.vinculo)
    if atuais == (responsavel.pk, nome, nascimento, vinculo):
        return True
    arquivos = [getattr(termo, campo).name for campo in termo.ARQUIVOS if getattr(termo, campo)]
    if arquivos and not confirmado:
        return False
    apagar_arquivos(arquivos)
    for campo in termo.ARQUIVOS:
        setattr(termo, campo, None)
    termo.codigo, termo.versao, termo.situacao = novo_codigo_termo(), VERSAO_TERMO, termo.RASCUNHO
    termo.responsavel, termo.vinculo = responsavel, vinculo
    termo.aluno_nome, termo.aluno_nascimento = nome, nascimento
    termo.responsavel_nome, termo.responsavel_cpf = responsavel.usuario.get_full_name(), responsavel.cpf
    termo.titular_adulto = idade_em(nascimento) >= 18
    termo.hash_responsavel = termo.hash_final = termo.motivo_devolucao = termo.assinantes = ''
    termo.assinatura_digital = termo.leitura_confere = False
    termo.enviado_em = termo.enviado_por = termo.conferido_em = termo.conferido_por = termo.devolvido_em = None
    termo.save()
    return True


def _conferir_arquivo(termo, arquivo):
    erro = erro_documento(arquivo)
    if erro:
        raise ValidationError(erro)
    resumo = _resumo(arquivo)
    if resumo == hashlib.sha256(gerar_termo(termo, DadosInstituicao.atual())).hexdigest():
        raise ValidationError('Este é o modelo sem assinatura. Assine o documento e envie a versão assinada.')
    leitura = ler(arquivo, termo)
    if leitura.erro:
        raise ValidationError(leitura.erro)
    termo.assinatura_digital, termo.leitura_confere = leitura.assinado, bool(leitura.confere)
    termo.assinantes = ', '.join(leitura.assinantes)[:300]
    return resumo


def _guardar_documento(termo, documento):
    if documento:
        erro = erro_documento(documento)
        if erro:
            raise ValidationError(f'Documento do vínculo: {erro}')
        apagar_arquivos([termo.documento_vinculo.name if termo.documento_vinculo else ''])
        termo.documento_vinculo = documento
    elif termo.exige_documento and not termo.documento_vinculo:
        raise ValidationError('Tutor e guardião precisam anexar o documento de tutela ou guarda.')


def _travar(termo):
    atual = TermoConsentimento.objects.select_for_update().filter(pk=termo.pk).first()
    if atual is None:  # descartado em outra aba, ou enquanto este pedido esperava
        raise ValidationError('Este termo foi descartado. Comece o cadastro de novo.')
    return atual


@transaction.atomic
def enviar_assinado(termo, arquivo, usuario, documento=None):
    """O responsável envia o termo que assinou."""
    termo = _travar(termo)
    # Antes de virar aluno, a família ainda pode trocar o arquivo que enviou.
    if termo.situacao not in (termo.RASCUNHO, termo.DEVOLVIDO) and not (termo.situacao == termo.ENVIADO and not termo.aluno_id):
        raise ValidationError('Este termo já foi enviado.')
    resumo = _conferir_arquivo(termo, arquivo)
    _guardar_documento(termo, documento)
    apagar_arquivos([termo.arquivo_responsavel.name if termo.arquivo_responsavel else ''])
    termo.arquivo_responsavel, termo.hash_responsavel = arquivo, resumo
    termo.enviado_em, termo.enviado_por = timezone.now(), usuario
    termo.situacao, termo.motivo_devolucao = termo.ENVIADO, ''
    _salvar(termo)
    return termo


@transaction.atomic
def concluir(termo, arquivo, usuario, conferido, documento=None):
    """A instituição confere, assina e envia a versão final, com as duas assinaturas."""
    termo = _travar(termo)
    if termo.situacao not in termo.ABERTAS and not (termo.situacao == termo.ASSINADO and not termo.aluno_id):
        raise ValidationError('Este termo não está aguardando conferência.')
    if not conferido:
        raise ValidationError('Confirme que conferiu a identidade e a assinatura de quem assinou.')
    erro = divergencia(termo, termo.aluno) if termo.aluno_id else ''
    if erro:
        raise ValidationError(f'{erro} Devolva o termo para correção.')
    resumo = _conferir_arquivo(termo, arquivo)
    if resumo == termo.hash_responsavel:
        raise ValidationError('Este é o arquivo enviado pelo responsável. Falta a assinatura da instituição.')
    _guardar_documento(termo, documento)
    apagar_arquivos([termo.arquivo_final.name if termo.arquivo_final else ''])
    agora = timezone.now()
    termo.arquivo_final, termo.hash_final = arquivo, resumo
    termo.conferido_em, termo.conferido_por = agora, usuario
    termo.situacao, termo.motivo_devolucao = termo.ASSINADO, ''
    _salvar(termo)
    if termo.aluno_id:
        _substituir_anteriores(termo, agora)
    return termo


def _substituir_anteriores(termo, agora):
    TermoConsentimento.objects.filter(aluno_id=termo.aluno_id, situacao=termo.ASSINADO).exclude(pk=termo.pk).update(
        situacao=termo.SUBSTITUIDO, encerrado_em=agora,
    )


def aguarda_aprovacao(termo):
    """Assinado pelas duas partes, com o aluno ainda na fila de aprovação."""
    return bool(termo.situacao == termo.ASSINADO and termo.aluno_id and not termo.aluno.is_aprovado)


@transaction.atomic
def devolver(termo, motivo):
    """Volta para o responsável corrigir. O modelo é refeito com os dados atuais do cadastro."""
    termo = _travar(termo)
    motivo = ' '.join((motivo or '').split())
    # Já assinado pela instituição, só volta enquanto o aluno ainda não foi aprovado.
    if termo.situacao != termo.ENVIADO and not aguarda_aprovacao(termo):
        raise ValidationError('Só um termo enviado pelo responsável pode ser devolvido.')
    if not 5 <= len(motivo) <= 500:
        raise ValidationError('Conte o motivo da devolução, com 5 a 500 caracteres.')
    if termo.arquivo_final:
        apagar_arquivos([termo.arquivo_final.name])
        termo.arquivo_final, termo.hash_final, termo.conferido_em, termo.conferido_por = '', '', None, None
    termo.situacao, termo.motivo_devolucao, termo.devolvido_em = termo.DEVOLVIDO, motivo, timezone.now()
    if termo.aluno_id:
        aluno = termo.aluno
        termo.aluno_nome, termo.aluno_nascimento = aluno.nome, aluno.data_nascimento
        termo.titular_adulto = idade_em(aluno.data_nascimento) >= 18
    if termo.responsavel_id:
        termo.responsavel_nome = termo.responsavel.usuario.get_full_name()
        termo.responsavel_cpf = termo.responsavel.cpf
    termo.save()
    return termo


def termo_para_cadastro(termo_id, *, responsavel=None):
    """Termo pronto para receber a foto e o rosto: assinado e ainda sem aluno. None se não houver.

    Os pais seguem com o termo que enviaram; a instituição, só com o já assinado pelas duas partes.
    """
    if not str(termo_id or '').isdigit():
        return None
    termos = TermoConsentimento.objects.filter(pk=int(termo_id), aluno__isnull=True)
    if responsavel is not None:
        termos = termos.filter(responsavel=responsavel, situacao__in=(TermoConsentimento.ENVIADO, TermoConsentimento.ASSINADO))
    else:
        termos = termos.filter(
            situacao=TermoConsentimento.ASSINADO, responsavel__deleted_at__isnull=True, responsavel__usuario__is_aprovado=True,
        )
    return termos.select_related('responsavel__usuario').first()


def vincular_ao_aluno(termo, aluno):
    """Liga o termo ao aluno criado. Recusa um termo usado por outro cadastro ao mesmo tempo."""
    if not TermoConsentimento.objects.filter(pk=termo.pk, aluno__isnull=True).update(aluno=aluno):
        raise ValidationError('Este termo já foi usado em outro cadastro.')


def termo_atual(aluno):
    """O termo que vale para o cadastro: o mais recente que não foi encerrado."""
    return aluno.termos.filter(
        situacao__in=(*TermoConsentimento.ABERTAS, TermoConsentimento.ASSINADO),
    ).order_by('-criado_em', '-pk').first()


def divergencia(termo, aluno):
    """O cadastro mudou depois do documento? O papel precisa dizer o mesmo que o sistema."""
    if termo.aluno_nome.strip().casefold() != aluno.nome.strip().casefold():
        return f'O termo está em nome de {termo.aluno_nome}, diferente do cadastro.'
    if termo.aluno_nascimento != aluno.data_nascimento:
        return f'A data de nascimento do termo ({termo.aluno_nascimento:%d/%m/%Y}) é diferente do cadastro.'
    if termo.responsavel_id != aluno.responsavel_id:
        return 'O termo foi assinado por outro responsável.'
    return ''


def exigir_termo_para_aprovar(aluno, arquivo, conferido, usuario):
    """Barra a aprovação sem termo; com o arquivo final em mãos, conclui o termo."""
    termo = termo_atual(aluno)
    if termo is None:
        raise ValidationError('O aluno não tem termo de consentimento. Gere o termo antes de aprovar.')
    erro = divergencia(termo, aluno)
    if erro:
        raise ValidationError(f'{erro} Devolva o termo para correção.')
    if termo.situacao == termo.ASSINADO:
        return termo
    if termo.situacao != termo.ENVIADO:
        raise ValidationError('O responsável ainda não enviou o termo assinado.')
    return concluir(termo, arquivo, usuario, conferido)


def motivo_renovacao(aluno, termo=None):
    """Por que o aluno precisa de um novo termo, ou texto vazio."""
    termo = termo or aluno.termos.filter(situacao=TermoConsentimento.ASSINADO).first()
    if termo is None:
        return 'O cadastro ainda não tem um termo assinado.'
    if termo.versao != VERSAO_TERMO:
        return 'O termo mudou e precisa de nova assinatura.'
    if not termo.titular_adulto and idade_em(aluno.data_nascimento) >= 18:
        return 'O aluno completou 18 anos e agora assina o próprio termo.'
    return ''


# Fim do tratamento -----------------------------------------------------------------------

def apagar_biometria(aluno):
    """Apaga o rosto e as fotos do aluno, no banco e no armazenamento."""
    apagar_arquivos([aluno.foto_perfil.name, aluno.foto_perfil_mini.name if aluno.foto_perfil_mini else ''])
    aluno.dados_faciais, aluno.foto_perfil, aluno.foto_perfil_mini = None, '', None
    aluno.save(update_fields=['dados_faciais', 'foto_perfil', 'foto_perfil_mini'])


def esta_a_bordo(aluno):
    from monitoramento.models import Evento
    ultimo = Evento.objects.filter(aluno=aluno, rota__ativa=True).order_by('-data_hora', '-pk').first()
    return bool(ultimo and ultimo.tipo == 'embarque')


@transaction.atomic
def encerrar_cadastro(aluno, agora=None):
    """Exclui o aluno: apaga rosto e fotos, encerra reservas e começa a contar os prazos de guarda."""
    agora = agora or timezone.now()
    apagar_biometria(aluno)
    aluno.vinculos_transporte.filter(ativo=True).update(ativo=False)
    aluno.veiculos.clear()
    aluno.deleted_at = aluno.deleted_at or agora
    aluno.save(update_fields=['deleted_at'])
    abertos = aluno.termos.exclude(situacao__in=(TermoConsentimento.REVOGADO, TermoConsentimento.SUBSTITUIDO))
    abertos.update(situacao=TermoConsentimento.ENCERRADO)
    aluno.termos.filter(encerrado_em__isnull=True).update(encerrado_em=agora)


@transaction.atomic
def remover_cadastro(aluno):
    """Cadastro recusado: nada chegou a ser usado, então nada fica guardado."""
    apagar_biometria(aluno)
    for termo in list(aluno.termos.all()):
        remover_termo(termo)
    aluno.delete()


@transaction.atomic
def cancelar_cadastro(aluno_id, responsavel):
    """O responsável desiste antes da aprovação: apaga tudo, como na recusa. Devolve o nome do aluno."""
    # A trava evita cancelar no mesmo instante em que a instituição aprova.
    aluno = Aluno.objects.select_for_update().filter(
        pk=aluno_id, responsavel=responsavel, is_aprovado=False, deleted_at__isnull=True,
    ).first()
    if aluno is None:
        raise ValidationError('Este cadastro já foi aprovado, recusado ou cancelado. Atualize a página.')
    nome = aluno.nome
    remover_cadastro(aluno)
    return nome


@transaction.atomic
def remover_termo(termo):
    apagar_arquivos([getattr(termo, campo).name for campo in TermoConsentimento.ARQUIVOS if getattr(termo, campo)])
    termo.delete()


@transaction.atomic
def revogar(aluno, usuario, motivo='', canal='', pedido_em=None, comprovante=None):
    """Retira o consentimento. O rosto é apagado na hora.

    Com o aluno dentro do ônibus, a família continua vendo a viagem até o desembarque, que o
    motorista registra sem o rosto; só então o cadastro se encerra. Devolve True se já encerrou.
    """
    aluno = Aluno.objects.select_for_update().get(pk=aluno.pk)
    if aluno.deleted_at:
        raise ValidationError('O cadastro deste aluno já foi encerrado.')
    agora = timezone.now()
    termo = aluno.termos.filter(situacao=TermoConsentimento.ASSINADO).first() or termo_atual(aluno)
    if termo is None:
        raise ValidationError('Este aluno não tem um termo para revogar.')
    termo.situacao = termo.REVOGADO
    termo.revogado_em, termo.revogado_por = agora, usuario
    termo.motivo_revogacao = ' '.join((motivo or '').split())[:500]
    termo.canal_revogacao, termo.pedido_revogacao_em = canal, pedido_em
    if comprovante:
        termo.comprovante_revogacao = comprovante
    termo.encerrado_em = agora
    _salvar(termo)
    if esta_a_bordo(aluno):
        apagar_biometria(aluno)
        return False
    encerrar_cadastro(aluno, agora)
    return True


def revogado_a_bordo():
    """Alunos que ainda não encerraram porque estavam no ônibus quando o consentimento foi retirado."""
    return Aluno.objects.filter(deleted_at__isnull=True, termos__situacao=TermoConsentimento.REVOGADO).exclude(
        termos__situacao__in=(*TermoConsentimento.ABERTAS, TermoConsentimento.ASSINADO),
    ).distinct()


def concluir_revogacoes(agora=None):
    """Encerra os cadastros revogados de quem já desembarcou."""
    encerrados = 0
    for aluno in revogado_a_bordo():
        if not esta_a_bordo(aluno):
            encerrar_cadastro(aluno, agora)
            encerrados += 1
    return encerrados


def aplicar_retencao(agora=None):
    """Elimina o que passou do prazo (LGPD, arts. 15 e 16). Devolve o total de cada tipo."""
    agora = agora or timezone.now()
    totais = {'revogacoes': concluir_revogacoes(agora), 'biometrias': 0, 'cadastros': 0, 'rascunhos': 0, 'termos': 0}
    # Excluídos antes desta regra ainda guardavam rosto e foto.
    for aluno in Aluno.objects.filter(deleted_at__isnull=False).filter(
        Q(dados_faciais__isnull=False) | ~Q(foto_perfil='') | Q(veiculos__isnull=False),
    ).distinct():
        encerrar_cadastro(aluno, aluno.deleted_at)
        totais['biometrias'] += 1
    for aluno in Aluno.objects.filter(deleted_at__lt=agora - GUARDA_HISTORICO):
        aluno.delete()  # leva junto as reservas e os embarques; o termo permanece
        totais['cadastros'] += 1
    parados = TermoConsentimento.objects.filter(situacao__in=TermoConsentimento.ABERTAS, criado_em__lt=agora - VALIDADE_RASCUNHO)
    for termo in parados.filter(aluno__isnull=True):
        remover_termo(termo)
        totais['rascunhos'] += 1
    for termo in parados.filter(
        situacao=TermoConsentimento.DEVOLVIDO, devolvido_em__lt=agora - VALIDADE_RASCUNHO, aluno__is_aprovado=False,
    ).select_related('aluno'):
        remover_cadastro(termo.aluno)
        totais['rascunhos'] += 1
    for termo in TermoConsentimento.objects.filter(encerrado_em__lt=agora - GUARDA_TERMO):
        remover_termo(termo)
        totais['termos'] += 1
    return totais
