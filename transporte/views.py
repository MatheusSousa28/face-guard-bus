from collections import defaultdict
import json
import re
import unicodedata
from urllib.parse import urlencode, urlsplit
from datetime import datetime, timedelta
from django.conf import settings
from django.shortcuts import redirect, render, get_object_or_404
from django.core.paginator import Paginator
from django.http import HttpResponseForbidden, HttpResponseNotAllowed, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from .visao_familia import CONCLUIDA as JANELA_CONCLUIDA, janela_da_familia, janelas_da_familia, recortar_rastro
from .models import (
    ImagemRevisao,
    ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada, Localizacao,
    Veiculo, Viagem, VinculoTransporte, resumo_dias,
)
from .simulacao import MARCA as MARCA_DEMO
from core.imagens import definir_foto, erro_foto, remover_foto as remover_foto_perfil, url_miniatura
from .services import (
    LONGE_DO_DESTINO_METROS,
    TOLERANCIA_DESVIO_METROS,
    chegou_ao_destino,
    contar_alunos_a_bordo,
    distancia_ate_o_destino,
    encerrar_viagem,
    ocupados_no_horario,
    criar_vinculo_transporte,
    gerar_viagens_programadas,
    liberada_em,
    obter_estado_gps,
    processar_rotas_sem_gps,
    registrar_desvio_gps,
    trocar_veiculo_programacao,
    validar_capacidade_veiculo,
    validar_disponibilidade_programacao,
    validar_conflito_viagem,
)
from .previsao import calcular_previsao, prever_pontos
from usuarios.models import Motorista
from usuarios.monitoramento import tempo_decorrido_pt
from .pedidos import MESMO_PONTO_METROS, distancia_metros, local_da_escola, ler_vinculos, montar_opcoes, pedido_das_reservas
from alunos.models import Aluno
from django.contrib import messages
from django.db import transaction
from django.core.exceptions import ValidationError
from django.db.models import Case, Count, Exists, Max, OuterRef, Prefetch, Q, Subquery, When
from django.db.models.functions import ExtractIsoWeekDay
from monitoramento.models import Evento, OcorrenciaTransporte
import base64
from pathlib import Path
import binascii
import math
import numpy as np
from django.core.files.base import ContentFile
import face_recognition
from math import radians, sin, cos, sqrt, atan2
from PIL import Image, UnidentifiedImageError


def distancia_entre_coordenadas(lat_a, lon_a, lat_b, lon_b):
    raio = 6_371_000
    lat1, lat2 = radians(float(lat_a)), radians(float(lat_b))
    dlat = lat2 - lat1
    dlon = radians(float(lon_b) - float(lon_a))
    valor = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return 2 * raio * atan2(sqrt(valor), sqrt(1 - valor))


@login_required(login_url='login')
def iniciar_rota(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not hasattr(request.user, 'motorista') or not request.user.is_aprovado:
        messages.error(request, 'Apenas motoristas aprovados podem iniciar viagens.')
        return redirect('home')

    # Só viagens programadas pela instituição: o motorista não escolhe ônibus nem cria viagem.
    viagem_id = request.POST.get('viagem_id', '')
    if not viagem_id.isdigit():
        messages.error(request, 'Escolha a viagem programada para iniciar.')
        return redirect('home')

    try:
        with transaction.atomic():
            motorista = Motorista.objects.select_for_update().get(pk=request.user.motorista.pk)
            # of=('self',): no PostgreSQL, travar com junção opcional (LEFT JOIN) dá erro.
            viagem = Viagem.objects.select_for_update(of=('self',)).filter(
                Viagem.do_motorista(motorista),
                pk=viagem_id,
                programacao__ativa=True,
                data=timezone.localdate(),
                status=Viagem.STATUS_PROGRAMADA,
            ).select_related('programacao__veiculo', 'veiculo').first()
            veiculo = viagem.veiculo_efetivo if viagem else None
            # O ônibus do dia precisa estar ativo e liberado para este motorista.
            if veiculo and not (veiculo.ativo and veiculo.motoristas_autorizados.filter(pk=motorista.pk).exists()):
                veiculo = None
            if not veiculo:
                messages.error(request, 'Viagem inválida ou não programada para você hoje.')
                return redirect('home')
            if timezone.now() < liberada_em(viagem):
                messages.error(
                    request,
                    f'Esta viagem sai às {viagem.horario_saida:%H:%M}. O botão de iniciar aparece nesse horário.',
                )
                return redirect('home')

            processar_rotas_sem_gps(motorista_id=motorista.pk)
            processar_rotas_sem_gps(veiculo_id=veiculo.pk)

            if Rota.objects.filter(motorista=motorista, ativa=True).exists():
                pendente = Rota.objects.filter(
                    motorista=motorista, ativa=True, interrompida=True,
                ).exists()
                if pendente:
                    messages.error(request, 'Sua viagem foi interrompida e aguarda revisão da instituição.')
                else:
                    messages.error(request, 'Você já possui uma viagem em andamento.')
                return redirect('home')
            if Rota.objects.filter(veiculo=veiculo, ativa=True).exists():
                pendente = Rota.objects.filter(
                    veiculo=veiculo, ativa=True, interrompida=True,
                ).exists()
                if pendente:
                    messages.error(request, 'Este veículo está reservado por uma viagem interrompida que aguarda revisão.')
                else:
                    messages.error(request, 'Este veículo já possui uma viagem em andamento.')
                return redirect('home')

            Rota.objects.create(
                veiculo=veiculo,
                motorista=motorista,
                viagem=viagem,
                inicio=timezone.now(),
                ativa=True,
            )
            viagem.status = Viagem.STATUS_EM_ANDAMENTO
            viagem.save(update_fields=['status'])
    except Motorista.DoesNotExist:
        messages.error(request, 'Perfil de motorista não encontrado.')
        return redirect('home')

    messages.success(request, f'Viagem iniciada com sucesso no veículo {veiculo.placa}!')
    return redirect('home')

@login_required(login_url='login')
def finalizar_rota(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not hasattr(request.user, 'motorista') or not request.user.is_aprovado:
        messages.error(request, 'Apenas motoristas aprovados podem finalizar viagens.')
        return redirect('home')

    with transaction.atomic():
        processar_rotas_sem_gps(motorista_id=request.user.motorista.pk)
        rota_ativa = Rota.objects.select_for_update().filter(
            motorista=request.user.motorista, ativa=True
        ).first()
        if rota_ativa:
            if rota_ativa.interrompida:
                messages.error(request, 'Esta viagem foi interrompida e precisa ser revisada pela instituição.')
                return redirect('home')
            alunos_abordo = contar_alunos_a_bordo(rota_ativa)
            if alunos_abordo:
                messages.error(request, f'Atenção! Ainda há {alunos_abordo} aluno(s) dentro do veículo.')
                return redirect('home')

            # Longe do destino, pode encerrar (pane, acidente, mudança de planos), mas com o motivo:
            # vira uma ocorrência para a instituição.
            distancia = distancia_ate_o_destino(rota_ativa)
            motivo = ' '.join((request.POST.get('motivo') or '').split())[:500]
            longe = distancia is not None and distancia > LONGE_DO_DESTINO_METROS
            if longe and len(motivo) < 5:
                messages.error(request, 'Você está longe do destino da viagem. Conte o motivo para encerrar aqui.')
                return redirect(f"{reverse('home')}?encerrar=motivo")

            agora = timezone.now()
            encerrar_viagem(rota_ativa, agora)
            if longe and rota_ativa.viagem_id:
                ultima = rota_ativa.coordenadas.order_by('-timestamp', '-pk').first()
                OcorrenciaTransporte.objects.create(
                    viagem=rota_ativa.viagem, tipo=OcorrenciaTransporte.TIPO_ENCERRADA_FORA,
                    latitude=ultima.latitude if ultima else None, longitude=ultima.longitude if ultima else None,
                    justificativa=motivo, justificada_por=request.user.motorista, justificada_em=agora,
                    alerta_instituicao=True,
                )
            if rota_ativa.viagem_id:
                # Com o ônibus parado é a hora de contar o que aconteceu: as ocorrências abrem em seguida.
                pendentes = OcorrenciaTransporte.objects.filter(viagem=rota_ativa.viagem, justificativa='').count()
                if pendentes:
                    messages.success(request, (
                        'Viagem finalizada. Há 1 ocorrência desta viagem para justificar.' if pendentes == 1
                        else f'Viagem finalizada. Há {pendentes} ocorrências desta viagem para justificar.'
                    ))
                    return redirect(f"{reverse('ocorrencias_motorista')}?viagem={rota_ativa.viagem_id}")
            messages.success(request, 'Viagem finalizada com sucesso. Bom descanso!')
        else:
            messages.error(request, 'Não foi encontrada nenhuma viagem ativa para encerrar.')

    return redirect('home')


@login_required(login_url='login')
def desembarque_revogado(request, aluno_id):
    """O motorista registra a saída de quem teve o rosto apagado durante a viagem."""
    from alunos.termos import concluir_revogacoes, revogado_a_bordo
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not hasattr(request.user, 'motorista') or not request.user.is_aprovado:
        return redirect('home')
    with transaction.atomic():
        rota = Rota.objects.select_for_update().filter(
            motorista=request.user.motorista, ativa=True, interrompida=False,
        ).first()
        ultimo = Evento.objects.filter(rota=rota, aluno_id=aluno_id).order_by('-data_hora', '-pk').first() if rota else None
        aluno = revogado_a_bordo().filter(pk=aluno_id).first()
        if not ultimo or ultimo.tipo != 'embarque' or not aluno:
            messages.error(request, 'Este aluno não está a bordo da sua viagem.')
            return redirect('home')
        posicao = _posicao_recente(rota)
        Evento.objects.create(
            rota=rota, viagem=rota.viagem, aluno=aluno, tipo='desembarque', autorizado=ultimo.autorizado,
            **(_local_detectado(rota, posicao) if posicao else {}),
        )
        concluir_revogacoes()
    messages.success(request, f'Desembarque de {aluno.nome} registrado.')
    return redirect('home')


MAXIMO_IMAGENS_REVISAO = 3
TAMANHO_MAXIMO_IMAGEM_REVISAO = 3 * 1024 * 1024
FORMATOS_IMAGEM_REVISAO = {'.png': 'PNG', '.jpg': 'JPEG', '.jpeg': 'JPEG'}


def _imagem_valida(arquivo):
    # A extensão vai para o nome salvo, então ela precisa corresponder ao conteúdo.
    esperado = FORMATOS_IMAGEM_REVISAO.get(Path(arquivo.name).suffix.lower())
    if not esperado or arquivo.size > TAMANHO_MAXIMO_IMAGEM_REVISAO:
        return False
    try:
        imagem = Image.open(arquivo)
        imagem.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return False
    finally:
        arquivo.seek(0)
    return imagem.format == esperado


def _registro_da_revisao(rota, ver_imagens):
    """Como uma viagem interrompida foi encerrada; None para as demais.

    ver_imagens é verdadeiro só para a instituição: os responsáveis não recebem as imagens,
    o nome de quem revisou nem o registro interno de ciência.
    """
    if rota.ativa or not rota.interrompida:
        return None

    def autor(usuario):
        return (usuario.get_full_name() or usuario.email) if usuario else ''

    def quando(momento):
        return timezone.localtime(momento).strftime('%d/%m/%Y %H:%M') if momento else ''

    if rota.resolvida_em:
        imagens = rota.imagens_revisao.all() if ver_imagens else []
        return {
            'tipo': 'revisao', 'por': autor(rota.resolvida_por) if ver_imagens else '', 'em': quando(rota.resolvida_em),
            'observacao': rota.observacao_resolucao,
            'imagens': [{'url': item.imagem.url, 'nome': item.nome_original} for item in imagens],
        }
    if not ver_imagens:
        return {'tipo': 'automatica'}
    return {
        'tipo': 'automatica', 'ciente': rota.instituicao_ciente_encerramento,
        'por': autor(rota.ciente_por), 'em': quando(rota.ciente_em),
    }


@login_required(login_url='login')
def resolver_rota_interrompida(request, rota_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    resposta_ajax = (
        request.headers.get('x-requested-with') == 'XMLHttpRequest'
        or 'application/json' in request.headers.get('Accept', '')
    )

    def erro_revisao(mensagem, status=400):
        if resposta_ajax:
            return JsonResponse({'ok': False, 'mensagem': mensagem}, status=status)
        messages.error(request, mensagem)
        return redirect('home')

    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return erro_revisao('Apenas a instituição pode revisar uma viagem interrompida.', 403)

    observacao = request.POST.get('observacao', '').strip()
    if not observacao or len(observacao) > 500:
        return erro_revisao('Informe uma observação de até 500 caracteres para registrar a revisão da viagem.')
    if request.POST.get('confirmacao_seguranca') != 'on':
        return erro_revisao('Confirme que a situação dos alunos foi verificada antes de encerrar a viagem.')
    imagens = request.FILES.getlist('imagens')
    if len(imagens) > MAXIMO_IMAGENS_REVISAO:
        return erro_revisao(f'Anexe no máximo {MAXIMO_IMAGENS_REVISAO} imagens.')
    if not all(_imagem_valida(imagem) for imagem in imagens):
        return erro_revisao('Cada anexo deve ser uma imagem PNG ou JPG de até 3 MB.')

    with transaction.atomic():
        rota = Rota.objects.select_for_update().filter(
            pk=rota_id, ativa=True, interrompida=True,
        ).first()
        if not rota:
            return erro_revisao('Esta viagem não está mais aguardando revisão.', 404)
        agora = timezone.now()
        rota.ativa = False
        rota.fim = agora
        rota.resolvida_por = request.user
        rota.resolvida_em = agora
        rota.observacao_resolucao = observacao
        rota.responsaveis_notificados_revisao = False
        rota.save(update_fields=[
            'ativa', 'fim', 'resolvida_por', 'resolvida_em', 'observacao_resolucao',
            'responsaveis_notificados_revisao',
        ])
        if rota.viagem_id:
            Viagem.objects.filter(pk=rota.viagem_id).update(status=Viagem.STATUS_CONCLUIDA)
        for imagem in imagens:
            ImagemRevisao.objects.create(rota=rota, imagem=imagem, nome_original=imagem.name[:255])

    if resposta_ajax:
        return JsonResponse({
            'ok': True,
            'mensagem': 'Ação concluída. A viagem foi revisada e encerrada.',
            'rota_id': rota.pk,
        })
    messages.success(request, 'A viagem interrompida foi encerrada após revisão.')
    return redirect('home')


@login_required(login_url='login')
def confirmar_ciencia_rota_encerrada(request, rota_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    resposta_ajax = (
        request.headers.get('x-requested-with') == 'XMLHttpRequest'
        or 'application/json' in request.headers.get('Accept', '')
    )

    def erro_ciencia(mensagem, status=400):
        if resposta_ajax:
            return JsonResponse({'ok': False, 'mensagem': mensagem}, status=status)
        messages.error(request, mensagem)
        return redirect('home')

    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return erro_ciencia('Apenas a instituição pode confirmar ciência de uma viagem encerrada.', 403)
    if request.POST.get('confirmacao_ciencia') != 'on':
        return erro_ciencia('Marque a confirmação de ciência para ocultar este aviso.')

    with transaction.atomic():
        rota = Rota.objects.select_for_update().filter(
            pk=rota_id,
            ativa=False,
            interrompida=True,
            resolvida_por__isnull=True,
            instituicao_ciente_encerramento=False,
        ).first()
        if not rota:
            return erro_ciencia('Esta viagem não possui um aviso pendente de ciência.', 404)
        rota.instituicao_ciente_encerramento = True
        rota.ciente_por = request.user
        rota.ciente_em = timezone.now()
        rota.save(update_fields=['instituicao_ciente_encerramento', 'ciente_por', 'ciente_em'])

    if resposta_ajax:
        return JsonResponse({
            'ok': True,
            'mensagem': 'Ciência registrada. O aviso da viagem foi dispensado.',
            'rota_id': rota.pk,
        })
    messages.success(request, 'Ciência registrada; o aviso da viagem foi dispensado.')
    return redirect('home')


@login_required(login_url='login')
def receber_localizacao(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'erro', 'mensagem': 'Método não permitido.'}, status=405)
    if not hasattr(request.user, 'motorista') or not request.user.is_aprovado:
        return JsonResponse({'status': 'erro', 'mensagem': 'Apenas motoristas aprovados podem enviar GPS.'}, status=403)
    if request.content_type != 'application/json':
        return JsonResponse({'status': 'erro', 'mensagem': 'Envie as coordenadas em JSON.'}, status=415)

    try:
        dados = json.loads(request.body)
        lat = float(dados.get('latitude'))
        lng = float(dados.get('longitude'))
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError, AttributeError):
        return JsonResponse({'status': 'erro', 'mensagem': 'Coordenadas inválidas.'}, status=400)

    if not (math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
        return JsonResponse({'status': 'erro', 'mensagem': 'Coordenadas fora do intervalo válido.'}, status=400)

    with transaction.atomic():
        processar_rotas_sem_gps(motorista_id=request.user.motorista.pk)
        rota_ativa = Rota.objects.select_for_update().filter(
            motorista=request.user.motorista, ativa=True, interrompida=False,
        ).first()
        if not rota_ativa:
            rota_interrompida = Rota.objects.filter(
                motorista=request.user.motorista, ativa=True, interrompida=True,
            ).exists()
            if rota_interrompida:
                return JsonResponse({
                    'status': 'interrompida',
                    'mensagem': 'A viagem foi interrompida e aguarda revisão da instituição.',
                }, status=409)
            return JsonResponse({'status': 'erro', 'mensagem': 'Nenhuma viagem ativa encontrada.'}, status=400)
        localizacao = Localizacao.objects.create(rota=rota_ativa, latitude=lat, longitude=lng, do_aparelho=True)
        ocorrencia_desvio = registrar_desvio_gps(rota_ativa, localizacao)
        if chegou_ao_destino(rota_ativa, localizacao.timestamp):
            encerrar_viagem(rota_ativa, localizacao.timestamp, automatica=True)
            return JsonResponse({
                'status': 'encerrada',
                'mensagem': 'Você chegou ao destino com o ônibus vazio: a viagem foi encerrada automaticamente.',
            })
    return JsonResponse({
        'status': 'sucesso',
        'atualizado_em': timezone.localtime(localizacao.timestamp).strftime('%H:%M:%S'),
        'desvio_detectado': bool(ocorrencia_desvio),
    })

@login_required(login_url='login')
def monitoramento_instituicao(request):
    # Apenas escola ou admin
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
        
    if cache.add('transporte:monitoramento:processar-rotas', True, timeout=20):
        processar_rotas_sem_gps()
    rotas_ativas = Rota.objects.filter(
        ativa=True, interrompida=False,
    ).select_related('veiculo', 'motorista')
    return render(request, 'transporte/monitoramento_geral.html', {
        'rotas': rotas_ativas, 'carto_api_key': settings.CARTO_API_KEY,
    })

def _aluno_da_face(alunos, encoding):
    """Primeiro aluno da lista cujo cadastro facial corresponde à captura."""
    for aluno in alunos:
        if not aluno.dados_faciais:
            continue
        try:
            dados_brutos = json.loads(aluno.dados_faciais) if isinstance(aluno.dados_faciais, str) else aluno.dados_faciais
            conhecido_encoding = np.asarray(dados_brutos, dtype=float)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if conhecido_encoding.shape != (128,):
            continue
        if face_recognition.compare_faces([conhecido_encoding], encoding, tolerance=0.5)[0]:
            return aluno
    return None


def _posicao_recente(rota):
    """Última posição do GPS, se tiver chegado nos últimos três minutos."""
    ultima = rota.coordenadas.order_by('-timestamp', '-pk').first()
    if ultima and timezone.now() - ultima.timestamp <= timedelta(minutes=3):
        return ultima
    return None


def _local_detectado(rota, posicao):
    """Onde a câmera registrou o aluno: a posição do GPS e a parada a até 150 m dela."""
    dados = {'latitude_detectada': posicao.latitude, 'longitude_detectada': posicao.longitude}
    paradas = list(rota.viagem.programacao.rota.paradas.all()) if rota.viagem_id else []
    if paradas:
        def distancia_ate_parada(parada):
            return distancia_entre_coordenadas(
                posicao.latitude, posicao.longitude, parada.latitude, parada.longitude,
            )
        mais_perto = min(paradas, key=distancia_ate_parada)
        if distancia_ate_parada(mais_perto) <= 150:
            dados['parada_detectada'] = mais_perto
    return dados


def _reserva_do_dia(aluno, viagem):
    """Reserva do aluno no mesmo dia e sentido da viagem que ele pegou, e a viagem dessa reserva."""
    vinculo = VinculoTransporte.objects.filter(
        aluno=aluno, dia_semana=viagem.data.weekday(), ativo=True,
        programacao__rota__sentido=viagem.programacao.rota.sentido,
    ).exclude(programacao_id=viagem.programacao_id).select_related('ponto_embarque').order_by('pk').first()
    if not vinculo:
        return None, None
    reservada = Viagem.objects.filter(programacao_id=vinculo.programacao_id, data=viagem.data).order_by(
        Case(When(status=Viagem.STATUS_CANCELADA, then=1), default=0), 'extra', 'horario_saida', 'pk',
    ).first()
    return vinculo, reservada


#api que detecta a face do aluno no embarque/desembarque
@login_required(login_url='login')
def api_reconhecimento(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'erro', 'mensagem': 'Método não permitido.'}, status=405)
    if not hasattr(request.user, 'motorista') or not request.user.is_aprovado:
        return JsonResponse({'status': 'erro', 'mensagem': 'Apenas motoristas aprovados podem operar a câmera.'}, status=403)
    if request.content_type != 'application/json':
        return JsonResponse({'status': 'erro', 'mensagem': 'Envie a captura em JSON.'}, status=415)

    try:
        data = json.loads(request.body)
        img_base64 = data.get('imagem')
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
        return JsonResponse({'status': 'erro', 'mensagem': 'Requisição inválida.'}, status=400)
    if not img_base64 or not isinstance(img_base64, str) or ';base64,' not in img_base64:
        return JsonResponse({'status': 'erro', 'mensagem': 'Imagem inválida.'}, status=400)
    if len(img_base64) > 8_000_000:
        return JsonResponse({'status': 'erro', 'mensagem': 'A captura excede o tamanho permitido.'}, status=413)

    processar_rotas_sem_gps(motorista_id=request.user.motorista.pk)
    rota_ativa = Rota.objects.filter(
        motorista=request.user.motorista, ativa=True, interrompida=False,
    ).select_related('veiculo').first()
    if not rota_ativa:
        if Rota.objects.filter(
            motorista=request.user.motorista, ativa=True, interrompida=True,
        ).exists():
            return JsonResponse({
                'status': 'interrompida',
                'mensagem': 'A viagem foi interrompida e aguarda revisão da instituição.',
            }, status=409)
        return JsonResponse({'status': 'erro', 'mensagem': 'Nenhuma viagem ativa.'}, status=400)

    formato, imgstr = img_base64.split(';base64,', 1)
    extensao = formato.removeprefix('data:image/')
    if extensao not in ('jpeg', 'png'):
        return JsonResponse({'status': 'erro', 'mensagem': 'Formato de imagem não permitido.'}, status=400)
    try:
        bytes_imagem = base64.b64decode(imgstr, validate=True)
        if len(bytes_imagem) > 6 * 1024 * 1024:
            return JsonResponse({'status': 'erro', 'mensagem': 'A captura excede o tamanho permitido.'}, status=413)
        arquivo_imagem = ContentFile(bytes_imagem, name=f'captura.{extensao}')
        imagem_carregada = face_recognition.load_image_file(arquivo_imagem)
        encodings_capturados = face_recognition.face_encodings(imagem_carregada)
    except (binascii.Error, ValueError, OSError):
        return JsonResponse({'status': 'erro', 'mensagem': 'A captura não é uma imagem válida.'}, status=400)

    if not encodings_capturados:
        return JsonResponse({'status': 'nenhum_rosto'})
    if len(encodings_capturados) > 1:
        return JsonResponse({
            'status': 'multiplos_rostos',
            'mensagem': 'A captura deve conter apenas um rosto.',
        }, status=400)

    encoding_atual = encodings_capturados[0]
    # Em viagem programada vale a reserva na programação, qualquer que seja o ônibus que a faz hoje.
    if rota_ativa.viagem_id:
        alunos_vinculados = VinculoTransporte.objects.filter(
            programacao=rota_ativa.viagem.programacao,
            dia_semana=timezone.localdate().weekday(),
            ativo=True,
        ).values_list('aluno_id', flat=True)
        alunos_autorizados = Aluno.objects.filter(
            pk__in=alunos_vinculados, is_aprovado=True, deleted_at__isnull=True,
        )
    else:
        alunos_autorizados = rota_ativa.veiculo.alunos_autorizados.filter(
            is_aprovado=True, deleted_at__isnull=True,
        )
    aluno_reconhecido = _aluno_da_face(alunos_autorizados, encoding_atual)
    # Fora das reservas, procura entre os demais alunos: quem embarcou sem reserva também é registrado.
    if not aluno_reconhecido and rota_ativa.viagem_id:
        aluno_reconhecido = _aluno_da_face(
            Aluno.objects.filter(is_aprovado=True, deleted_at__isnull=True).exclude(
                pk__in=alunos_autorizados.values('pk'),
            ),
            encoding_atual,
        )

    # Serializa eventos concorrentes para não registrar dois embarques no mesmo instante.
    with transaction.atomic():
        processar_rotas_sem_gps(motorista_id=request.user.motorista.pk)
        # Trava só a viagem (of=self): o ônibus vem por LEFT JOIN, e o PostgreSQL recusa
        # FOR UPDATE no lado anulável de um LEFT JOIN. O SQLite ignora a trava e escondia o erro.
        rota_ativa = Rota.objects.select_for_update(of=('self',)).filter(
            pk=rota_ativa.pk, motorista=request.user.motorista,
            ativa=True, interrompida=False,
        ).select_related('veiculo').first()
        if not rota_ativa:
            return JsonResponse({'status': 'erro', 'mensagem': 'A viagem foi encerrada durante a captura.'}, status=409)

        if aluno_reconhecido and not rota_ativa.viagem_id and not rota_ativa.veiculo.alunos_autorizados.filter(
            pk=aluno_reconhecido.pk, is_aprovado=True, deleted_at__isnull=True,
        ).exists():
            aluno_reconhecido = None
        if not aluno_reconhecido:
            # Rosto que não bate com nenhum aluno: só o aviso na câmera, sem registro.
            return JsonResponse({'status': 'desconhecido'})
        vinculo = VinculoTransporte.objects.filter(
            aluno=aluno_reconhecido,
            programacao=rota_ativa.viagem.programacao,
            dia_semana=timezone.localdate().weekday(),
            ativo=True,
        ).select_related('ponto_embarque', 'ponto_desembarque').first() if rota_ativa.viagem_id else None
        sem_reserva = bool(rota_ativa.viagem_id) and not vinculo

        ultimo_evento = Evento.objects.filter(
            rota=rota_ativa, aluno=aluno_reconhecido,
        ).order_by('-data_hora', '-id').first()
        if ultimo_evento and (timezone.now() - ultimo_evento.data_hora).total_seconds() < 10:
            return JsonResponse({
                'status': 'carencia', 'aluno': aluno_reconhecido.nome,
                'mensagem': 'Aguarde alguns segundos antes de registrar outro evento.',
            })

        tipo_evento = 'embarque' if not ultimo_evento or ultimo_evento.tipo == 'desembarque' else 'desembarque'
        evento_kwargs = {
            'rota': rota_ativa,
            'viagem': rota_ativa.viagem,
            'aluno': aluno_reconhecido,
            'tipo': tipo_evento,
            'autorizado': not sem_reserva,
        }
        parada_prevista = None
        if vinculo:
            parada_prevista = (
                vinculo.ponto_embarque if tipo_evento == 'embarque'
                else vinculo.ponto_desembarque
            )
            evento_kwargs['parada_prevista'] = parada_prevista
        posicao_evento = _posicao_recente(rota_ativa) if vinculo or sem_reserva else None
        if posicao_evento:
            evento_kwargs.update(_local_detectado(rota_ativa, posicao_evento))

        evento = Evento.objects.create(**evento_kwargs)
        if sem_reserva:
            if tipo_evento == 'embarque':
                vinculo_reservado, viagem_reservada = _reserva_do_dia(aluno_reconhecido, rota_ativa.viagem)
                OcorrenciaTransporte.objects.create(
                    viagem=rota_ativa.viagem,
                    evento=evento,
                    aluno=aluno_reconhecido,
                    tipo=OcorrenciaTransporte.TIPO_SEM_RESERVA,
                    viagem_reservada=viagem_reservada,
                    parada_prevista=vinculo_reservado.ponto_embarque if vinculo_reservado else None,
                    parada_detectada=evento.parada_detectada,
                    latitude=evento.latitude_detectada,
                    longitude=evento.longitude_detectada,
                    alerta_instituicao=True,
                )
            return JsonResponse({'status': 'sem_reserva', 'tipo': tipo_evento, 'aluno': aluno_reconhecido.nome})
        if vinculo and posicao_evento and (
            not evento.parada_detectada_id
            or evento.parada_detectada_id != parada_prevista.pk
        ):
            desde = timezone.now() - timedelta(days=30)
            ocorrencias_previas = OcorrenciaTransporte.objects.filter(
                aluno=aluno_reconhecido,
                tipo__in=OcorrenciaTransporte.TIPOS_PONTO,
                criada_em__gte=desde,
            ).count()
            OcorrenciaTransporte.objects.create(
                viagem=rota_ativa.viagem,
                evento=evento,
                aluno=aluno_reconhecido,
                tipo=(
                    OcorrenciaTransporte.TIPO_EMBARQUE_DIVERGENTE if tipo_evento == 'embarque'
                    else OcorrenciaTransporte.TIPO_DESEMBARQUE_DIVERGENTE
                ),
                parada_prevista=parada_prevista,
                parada_detectada=evento.parada_detectada,
                latitude=evento.latitude_detectada,
                longitude=evento.longitude_detectada,
                alerta_instituicao=ocorrencias_previas >= 2,
            )
        return JsonResponse({'status': 'sucesso', 'tipo': tipo_evento, 'aluno': aluno_reconhecido.nome})

@login_required(login_url='login')
def simulador_catraca(request):
    if not hasattr(request.user, 'motorista') or not request.user.is_aprovado:
        messages.error(request, 'Apenas motoristas aprovados podem operar a câmera.')
        return redirect('home')
    # A câmera só existe dentro da viagem em andamento, no Início.
    processar_rotas_sem_gps(motorista_id=request.user.motorista.pk)
    if not Rota.objects.filter(
        motorista=request.user.motorista, ativa=True, interrompida=False,
    ).exists():
        messages.error(request, 'Inicie uma viagem antes de ativar a câmera.')
    return redirect(reverse('home') + '#camera')

# A listagem rola dentro do card do mapa; dez itens preenchem também os cards altos.
ROTAS_POR_PAGINA = 10


def _pagina_da_rota(request, rotas):
    """Com ``localizar``, devolve a página (de ROTAS_POR_PAGINA em ROTAS_POR_PAGINA) que contém a viagem pedida."""
    rota_id = request.GET.get('rota', '')
    if request.GET.get('localizar') != '1' or not rota_id.isdigit():
        return None
    ids = list(rotas.order_by('-inicio', '-pk').values_list('pk', flat=True))
    return ids.index(int(rota_id)) // ROTAS_POR_PAGINA + 1 if int(rota_id) in ids else None


def _posicoes_no_mapa(rotas, agora):
    """Última posição de cada ônibus das viagens ativas informadas."""
    ultima = Localizacao.objects.filter(rota_id=OuterRef('pk')).order_by('-timestamp', '-pk')
    rotas = list(
        rotas.filter(ativa=True, veiculo__isnull=False)
        .annotate(_posicao_id=Subquery(ultima.values('pk')[:1]))
        .select_related('veiculo', 'motorista__usuario')
    )
    localizacoes = Localizacao.objects.in_bulk(
        [rota._posicao_id for rota in rotas if rota._posicao_id],
    )

    def url_imagem(campo):
        # Avatares pequenos no mapa e nas listas usam a miniatura.
        return url_miniatura(campo)

    posicoes = []
    for rota in rotas:
        posicao = localizacoes.get(rota._posicao_id)
        if not posicao:
            continue
        posicoes.append({
            'rota_id': rota.id,
            'latitude': float(posicao.latitude),
            'longitude': float(posicao.longitude),
            'veiculo': str(rota.veiculo),
            'placa': rota.veiculo.placa,
            'cor': rota.veiculo.tom_azul,
            'veiculo_foto': url_imagem(rota.veiculo.foto),
            'motorista_foto': url_imagem(rota.motorista.foto_perfil) if rota.motorista_id else '',
            'motorista': (
                f"{rota.motorista.usuario.first_name} {rota.motorista.usuario.last_name}".strip()
                if rota.motorista_id else 'Não informado'
            ),
            'gps_status': 'interrompida' if rota.interrompida else (
                'atualizado' if agora - posicao.timestamp <= timedelta(seconds=90)
                else 'sem_sinal'
            ),
            'atualizado_em': timezone.localtime(posicao.timestamp).strftime('%H:%M:%S'),
            'inicio_iso': rota.inicio.isoformat() if rota.inicio else None,
        })
    return posicoes


def _detalhes_da_rota(rota, usuario, is_admin, is_responsavel, agora):
    """Trajeto, eventos, alunos e revisão de uma viagem, como o mapa os desenha."""
    url_imagem = url_miniatura
    pontos = list(Localizacao.objects.filter(rota=rota).order_by('timestamp'))
    ultimo_ponto = pontos[-1] if pontos else None
    # Para a família, só o trecho em que o filho está ou esteve no ônibus (ver visao_familia).
    janela = janela_da_familia(rota, usuario.responsavel) if is_responsavel and not is_admin else None
    if janela is not None:
        pontos = recortar_rastro(pontos, janela)
    ao_vivo = rota.ativa and (janela is None or janela['ao_vivo'])
    encerrada_para_familia = janela is not None and janela['modo'] == JANELA_CONCLUIDA
    eventos_qs = Evento.objects.filter(rota=rota).select_related('aluno')
    if is_responsavel and not is_admin:
        eventos_qs = eventos_qs.filter(aluno__responsavel=usuario.responsavel)
    eventos = list(eventos_qs.order_by('data_hora'))

    def ponto_proximo_do_evento(evento):
        if not pontos:
            return None
        ponto = min(pontos, key=lambda item: abs((item.timestamp - evento.data_hora).total_seconds()))
        # Não atribui ao evento uma posição antiga se o GPS estava sem sinal.
        if abs((ponto.timestamp - evento.data_hora).total_seconds()) > 180:
            return None
        return ponto

    def distancia_metros(a, b):
        raio = 6371000
        lat1, lat2 = radians(float(a.latitude)), radians(float(b.latitude))
        dlat = lat2 - lat1
        dlon = radians(float(b.longitude) - float(a.longitude))
        valor = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
        return 2 * raio * atan2(sqrt(valor), sqrt(1 - valor))

    # Parada: leituras seguidas em torno do mesmo local. A comparação é com a primeira
    # leitura do grupo, para um ônibus em marcha lenta não ser dado como parado.
    paradas = []
    grupo = []

    def registrar_parada():
        if not grupo:
            return
        segundos = round((grupo[-1].timestamp - grupo[0].timestamp).total_seconds())
        if segundos >= 30:
            paradas.append({'latitude': float(grupo[0].latitude), 'longitude': float(grupo[0].longitude),
                            'inicio': timezone.localtime(grupo[0].timestamp).strftime('%H:%M'),
                            'fim': timezone.localtime(grupo[-1].timestamp).strftime('%H:%M'),
                            'duracao_segundos': segundos, 'duracao_minutos': round(segundos / 60)})

    for ponto in pontos:
        if grupo and distancia_metros(grupo[0], ponto) > 25:
            registrar_parada()
            grupo = []
        grupo.append(ponto)
    registrar_parada()

    eventos_json = []
    status_por_aluno = {}
    embarques = 0
    desembarques = 0
    for evento in eventos:
        if evento.tipo == 'embarque':
            embarques += 1
        elif evento.tipo == 'desembarque':
            desembarques += 1
        ponto = ponto_proximo_do_evento(evento)
        eventos_json.append({
            'aluno': evento.aluno.nome if evento.aluno else 'Aluno não informado',
            'aluno_id': evento.aluno_id, 'tipo': evento.get_tipo_display(),
            'hora': timezone.localtime(evento.data_hora).strftime('%d/%m/%Y %H:%M:%S'),
            'timestamp': evento.data_hora.isoformat(),
            'foto': url_imagem(evento.aluno.foto_perfil) if evento.aluno_id else '',
            'latitude': float(ponto.latitude) if ponto else None,
            'longitude': float(ponto.longitude) if ponto else None,
        })
        if evento.aluno_id is None:
            continue
        status_atual = status_por_aluno.setdefault(evento.aluno_id, {
            'id': evento.aluno_id,
            'nome': evento.aluno.nome,
            'foto': url_imagem(evento.aluno.foto_perfil),
            'a_bordo': False,
            'hora': '',
            'hora_embarque': None,
            'hora_desembarque': None,
            'embarcou': False,
        })
        hora_evento = timezone.localtime(evento.data_hora).strftime('%H:%M:%S')
        if evento.tipo == 'embarque':
            status_atual['hora_embarque'] = hora_evento
            status_atual['embarcou'] = True
        elif evento.tipo == 'desembarque':
            status_atual['hora_desembarque'] = hora_evento
        status_atual['a_bordo'] = evento.tipo == 'embarque'
        status_atual['hora'] = hora_evento
        status_atual['tipo'] = evento.get_tipo_display()
    # Rota encerrada não tem ninguém a bordo. Quem não teve a saída registrada aparece como
    # desembarcado no fim, com a indicação de que a câmera não registrou.
    if not rota.ativa:
        hora_fim = timezone.localtime(rota.fim).strftime('%H:%M:%S') if rota.fim else None
        for status_atual in status_por_aluno.values():
            if status_atual['a_bordo']:
                status_atual.update(a_bordo=False, hora_desembarque=hora_fim, sem_registro=True)
    alunos_historico = [aluno for aluno in status_por_aluno.values() if aluno['embarcou']]
    alunos_abordo = [aluno for aluno in alunos_historico if aluno['a_bordo']]
    alunos_previstos = []
    ocupacao_trechos_json = []
    pontos_trecho_json = []
    vagas_reservadas = 0
    if rota.viagem_id:
        vinculos_viagem = VinculoTransporte.objects.filter(
            programacao=rota.viagem.programacao,
            dia_semana=rota.viagem.data.weekday(),
            ativo=True,
            aluno__is_aprovado=True,
            aluno__deleted_at__isnull=True,
        ).select_related('aluno', 'ponto_embarque', 'ponto_desembarque')
        if is_responsavel and not is_admin:
            vinculos_viagem = vinculos_viagem.filter(aluno__responsavel=usuario.responsavel)
        for vinculo in vinculos_viagem:
            status_atual = status_por_aluno.get(vinculo.aluno_id, {})
            status_presenca = (
                'A bordo' if status_atual.get('a_bordo')
                else 'Desembarcou' if status_atual.get('embarcou')
                else 'Ausente' if not rota.ativa or rota.viagem.status == Viagem.STATUS_CONCLUIDA
                else 'Aguardando embarque'
            )
            alunos_previstos.append({
                'id': vinculo.aluno_id,
                'nome': vinculo.aluno.nome,
                'foto': url_imagem(vinculo.aluno.foto_perfil),
                'ponto_embarque': vinculo.ponto_embarque.nome,
                'ponto_desembarque': vinculo.ponto_desembarque.nome,
                'status': status_presenca,
                'a_bordo': bool(status_atual.get('a_bordo')),
            })
        # A lotação e as vagas do ônibus são da operação: o responsável vê só os próprios alunos.
        apenas_filhos = is_responsavel and not is_admin
        vagas_reservadas = None if apenas_filhos else vinculos_viagem.count()
        from .services import calcular_ocupacao_trechos
        trechos = [] if apenas_filhos else calcular_ocupacao_trechos(
            rota.viagem.programacao, rota.viagem.data.weekday(),
        )
        palette = ('#7c3aed', '#db2777', '#d97706', '#0891b2', '#65a30d', '#4f46e5')
        point_colors = {}
        paradas_rota = list(rota.viagem.programacao.rota.paradas.all())
        for parada in paradas_rota:
            point_colors[parada.pk] = (
                '#ffffff' if parada.ordem == 1 else
                '#111827' if parada.pk == paradas_rota[-1].pk else
                palette[(parada.ordem - 2) % len(palette)]
            )
            pontos_trecho_json.append({
                'id': parada.pk, 'ordem': parada.ordem, 'nome': parada.nome,
                'latitude': float(parada.latitude), 'longitude': float(parada.longitude),
                'cor': point_colors[parada.pk],
            })
        for trecho in trechos:
            ocupacao_trechos_json.append({
                'de': trecho['de'].nome,
                'ate': trecho['ate'].nome,
                'alunos': trecho['alunos'],
                'disponiveis': trecho['disponiveis'],
                'cor_de': point_colors.get(trecho['de'].pk, palette[0]),
                'cor_ate': point_colors.get(trecho['ate'].pk, palette[1]),
            })

    estado_gps = obter_estado_gps(rota, ultimo_ponto, agora)
    fim = rota.fim
    if encerrada_para_familia and janela['ate']:
        fim = janela['ate']

    return {
        'posicoes_ativas': _posicoes_no_mapa(Rota.objects.filter(pk=rota.pk), agora) if ao_vivo else [],
        'rota': {
            'id': rota.id,
            'ativa': rota.ativa and not encerrada_para_familia,
            'ao_vivo': ao_vivo,
            'visao_familia': janela['modo'] if janela else '',
            'eventos_versao': _versao_dos_eventos(rota, usuario),
            'interrompida': rota.interrompida,
            'revisada': bool(not rota.ativa and rota.resolvida_em),
            'revisao': _registro_da_revisao(rota, is_admin),
            'inicio': timezone.localtime(rota.inicio).strftime('%d/%m/%Y %H:%M:%S') if rota.inicio else None,
            'fim': timezone.localtime(fim).strftime('%d/%m/%Y %H:%M:%S') if fim else None,
            'interrompida_em': (
                timezone.localtime(rota.interrompida_em).strftime('%d/%m/%Y %H:%M') if rota.interrompida_em else None
            ),
            'duracao_segundos': max(0, int(((fim or agora) - rota.inicio).total_seconds())) if rota.inicio else None,
            'gps_status': estado_gps,
            'sentido': rota.viagem.programacao.rota.get_sentido_display() if rota.viagem_id else '',
            'trajeto_nome': rota.viagem.programacao.rota.nome if rota.viagem_id else '',
            'ultima_atualizacao': (
                timezone.localtime(ultimo_ponto.timestamp).strftime('%d/%m/%Y %H:%M:%S') if ultimo_ponto and ao_vivo
                else timezone.localtime(pontos[-1].timestamp).strftime('%d/%m/%Y %H:%M:%S') if pontos else None
            ),
            'veiculo': str(rota.veiculo) if rota.veiculo_id else 'Não informado',
            'veiculo_foto': url_imagem(rota.veiculo.foto) if rota.veiculo_id else '',
            'motorista': (
                f"{rota.motorista.usuario.first_name} {rota.motorista.usuario.last_name}".strip()
                if rota.motorista_id else 'Não informado'
            ),
            'motorista_foto': url_imagem(rota.motorista.foto_perfil) if rota.motorista_id else '',
            'placa': rota.veiculo.placa if rota.veiculo else 'Não informado',
            'capacidade': rota.veiculo.capacidade if rota.veiculo_id else 0,
            'embarques': embarques,
            'desembarques': desembarques,
            'total_alunos': len(alunos_historico),
            'alunos_historico': alunos_historico,
            'vagas_reservadas': vagas_reservadas,
            'alunos_previstos': alunos_previstos,
            'ocupacao_trechos': ocupacao_trechos_json,
            'passageiros_presentes': len(alunos_abordo),
        },
        'trajeto': [{
            'id': p.pk,
            'latitude': float(p.latitude),
            'longitude': float(p.longitude),
            'hora': timezone.localtime(p.timestamp).strftime('%H:%M:%S'),
        } for p in pontos],
        'eventos': eventos_json, 'paradas': paradas, 'pontos_trecho': pontos_trecho_json,
        'trajeto_previsto': rota.viagem.programacao.rota.trajeto if rota.viagem_id else [],
        'tolerancia_trajeto_metros': TOLERANCIA_DESVIO_METROS,
        'alunos_abordo': alunos_abordo,
        'posicao_atual': ({
            'latitude': float(ultimo_ponto.latitude),
            'longitude': float(ultimo_ponto.longitude),
            'atualizado_em': timezone.localtime(ultimo_ponto.timestamp).strftime('%H:%M:%S'),
        } if ultimo_ponto and ao_vivo and not rota.interrompida and estado_gps == 'atualizado' else None),
    }



def _compacto(texto):
    """Minúsculo, sem acentos e só com letras e números: "ABC-1234" e "abc 1234" ficam iguais."""
    decomposto = unicodedata.normalize('NFKD', str(texto or ''))
    return ''.join(c for c in decomposto if c.isalnum() and not unicodedata.combining(c)).lower()


def _palavras_da_busca(termo):
    return [palavra for palavra in (_compacto(parte) for parte in str(termo or '').split()) if palavra]


def _casa_com_busca(palavras, *textos):
    """Cada palavra digitada precisa aparecer em algum dos textos, sem exigir acento ou pontuação."""
    partes = [_compacto(texto) for texto in textos]
    # Também junto, para "joaosilva" achar nome e sobrenome guardados separados.
    alvo = ' '.join(partes) + ' ' + ''.join(partes)
    return all(palavra in alvo for palavra in palavras)


def _filtrar_rotas_pela_busca(rotas, termo):
    """Busca por código da viagem, placa, modelo do ônibus ou nome do motorista."""
    palavras = _palavras_da_busca(termo)
    if not palavras:
        return rotas
    veiculos = Veiculo.objects.only('pk', 'placa', 'modelo')
    motoristas = Motorista.objects.select_related('usuario').only(
        'pk', 'usuario__first_name', 'usuario__last_name',
    )
    for palavra in palavras:
        ids_veiculos = [v.pk for v in veiculos if _casa_com_busca([palavra], v.placa, v.modelo)]
        ids_motoristas = [
            m.pk for m in motoristas
            if _casa_com_busca([palavra], m.usuario.first_name, m.usuario.last_name)
        ]
        condicao = Q(veiculo_id__in=ids_veiculos) | Q(motorista_id__in=ids_motoristas)
        if palavra.isdigit():
            condicao |= Q(pk=int(palavra))
        rotas = rotas.filter(condicao)
    return rotas


@login_required(login_url='login')
def api_frota_mapa_unificada(request):
    usuario = request.user
    is_admin = hasattr(usuario, 'instituicao') or usuario.is_superuser
    is_responsavel = hasattr(usuario, 'responsavel')

    # Proteção de acesso
    if not (is_admin or is_responsavel):
        return JsonResponse({'error': 'Acesso negado'}, status=403)

    if cache.add('transporte:monitoramento:processar-rotas', True, timeout=20):
        processar_rotas_sem_gps()

    rotas = Rota.objects.select_related(
        'veiculo', 'motorista', 'motorista__usuario', 'viagem__programacao__rota',
    )
    if is_responsavel and not is_admin:
        rotas = rotas.filter(
            _viagens_da_familia(responsavel=usuario.responsavel),
        ).distinct()
    # A tela carrega cada parte em separado: indicadores, lista, posições e detalhes.
    parte = request.GET.get('parte', '')
    if parte == 'rota':
        rota_id = request.GET.get('rota', '')
        rota = rotas.filter(pk=rota_id).first() if rota_id.isdigit() else None
        if rota is None:
            return JsonResponse({'error': 'Viagem não encontrada.'}, status=404)
        detalhes = _detalhes_da_rota(rota, usuario, is_admin, is_responsavel, timezone.now())
        ocorrencia_id = request.GET.get('ocorrencia', '')
        if is_admin and ocorrencia_id.isdigit():
            detalhes['ocorrencia'] = _ocorrencia_no_mapa(rota, ocorrencia_id)
        return JsonResponse(detalhes)
    # Para a instituição, as viagens interrompidas (pendentes, revisadas ou encerradas pelo sistema)
    # ficam só na tela de revisões; o acompanhamento mostra apenas um aviso das pendentes.
    if _usuario_da_instituicao(usuario):
        rotas = rotas.exclude(interrompida=True)
    elif is_responsavel and not is_admin:
        # Encerrada pelo sistema = interrompida sem ninguém a bordo: o aluno não chegou a embarcar.
        rotas = rotas.exclude(ativa=False, interrompida=True, resolvida_em__isnull=True)
    # Para a família, a viagem acaba quando os filhos descem, mesmo com o ônibus ainda rodando;
    # e o ônibus só aparece ao vivo quando a regra de segurança permite (ver visao_familia).
    encerradas_familia, sem_ao_vivo = set(), set()
    if is_responsavel and not is_admin:
        janelas = janelas_da_familia(rotas.filter(ativa=True), usuario.responsavel)
        encerradas_familia = {pk for pk, janela in janelas.items() if janela['modo'] == JANELA_CONCLUIDA}
        sem_ao_vivo = {pk for pk, janela in janelas.items() if not janela['ao_vivo']}
    no_historico = Q(ativa=False) | Q(pk__in=encerradas_familia)
    # Consideram só o escopo do perfil, sem filtros: distinguem "nada ainda" de "busca sem resultado".
    possui_ativas = rotas.filter(ativa=True).exclude(pk__in=encerradas_familia).exists()
    possui_historico = rotas.filter(no_historico).exists()
    contexto = request.GET.get('contexto', 'ativas')
    termo = request.GET.get('q', '').strip()[:100]
    estado = request.GET.get('situacao', '').strip()[:40]
    aluno_id = request.GET.get('aluno', '').strip()[:20]
    motorista_id = request.GET.get('motorista', '').strip()[:20]
    veiculo_id = request.GET.get('veiculo', '').strip()[:20]
    if aluno_id.isdigit():
        rotas = rotas.filter(_viagens_da_familia(aluno_id=int(aluno_id))).distinct()
    if motorista_id.isdigit() and (is_admin or not is_responsavel):
        rotas = rotas.filter(motorista_id=motorista_id)
    if veiculo_id.isdigit() and (is_admin or not is_responsavel):
        rotas = rotas.filter(veiculo_id=veiculo_id)
    def ler_data_filtro(valor):
        valor = (valor or '').strip()[:10]
        if not valor:
            return None
        for formato in ('%Y-%m-%d', '%d/%m/%Y'):
            try:
                return datetime.strptime(valor, formato).date()
            except ValueError:
                continue
        return False

    data_inicio = ler_data_filtro(request.GET.get('data_inicio'))
    data_fim = ler_data_filtro(request.GET.get('data_fim'))
    if data_inicio is False or data_fim is False:
        return JsonResponse({'erro': 'Informe datas válidas no formato dia/mês/ano.'}, status=400)
    if data_inicio and data_fim and data_inicio > data_fim:
        return JsonResponse({'erro': 'A data inicial deve ser anterior à data final.'}, status=400)

    agora = timezone.now()
    resumo = {}
    # Para o responsável, embarques, desembarques e alunos a bordo contam só os próprios alunos.
    eventos_do_perfil = Evento.objects.all()
    if is_responsavel and not is_admin:
        eventos_do_perfil = eventos_do_perfil.filter(aluno__responsavel=usuario.responsavel)
    somente_lista = parte == 'lista' or (
        request.GET.get('somente_lista') == '1' and contexto != 'historico'
    )
    somente_resumo = parte == 'resumo'

    def resposta_resumo(total):
        return JsonResponse({
            'contexto': contexto, 'resumo': resumo, 'total': total,
            'possui_ativas': possui_ativas, 'possui_historico': possui_historico,
        })
    total_ativas = 0
    pagina = 1
    paginas_ativas = 1
    ultima_localizacao_qs = Localizacao.objects.filter(
        rota_id=OuterRef('pk'),
    ).order_by('-timestamp', '-pk')
    if contexto == 'historico':
        rotas = rotas.filter(no_historico)
        if data_inicio:
            rotas = rotas.filter(inicio__date__gte=data_inicio)
        if data_fim:
            rotas = rotas.filter(inicio__date__lte=data_fim)
        if estado == 'revisada':
            rotas = rotas.filter(interrompida=True, resolvida_em__isnull=False)
        elif estado == 'encerrada':
            rotas = rotas.filter(interrompida=True, resolvida_em__isnull=True)
        elif estado == 'concluida':
            rotas = rotas.filter(interrompida=False)
        rotas = _filtrar_rotas_pela_busca(rotas, termo)
        rotas_filtradas = rotas
        total_historico = rotas_filtradas.count()
        if not somente_lista:
            resumo['concluidas'] = rotas_filtradas.filter(interrompida=False).count()
            resumo['revisadas'] = rotas_filtradas.filter(
                interrompida=True, resolvida_em__isnull=False,
            ).count()
            resumo['embarques'] = eventos_do_perfil.filter(
                rota__in=rotas_filtradas, tipo='embarque',
            ).count()
            resumo['desembarques'] = eventos_do_perfil.filter(
                rota__in=rotas_filtradas, tipo='desembarque',
            ).count()
        if somente_resumo:
            return resposta_resumo(total_historico)
        try:
            pagina = max(1, int(request.GET.get('pagina', '1')))
        except (TypeError, ValueError):
            pagina = 1
        pagina = _pagina_da_rota(request, rotas) or pagina
        rotas = list(rotas.order_by('-inicio', '-pk')[(pagina - 1) * ROTAS_POR_PAGINA:pagina * ROTAS_POR_PAGINA])
    else:
        rotas = rotas.filter(ativa=True).exclude(pk__in=encerradas_familia)
        if estado == 'andamento':
            rotas = rotas.filter(interrompida=False)
        elif estado == 'interrompida':
            rotas = rotas.filter(interrompida=True)
        rotas = _filtrar_rotas_pela_busca(rotas, termo)
        rotas = rotas.annotate(
            _ultima_gps_timestamp=Subquery(ultima_localizacao_qs.values('timestamp')[:1]),
        )
        if estado == 'sem_sinal':
            limite_sinal = agora - timedelta(seconds=90)
            rotas = rotas.filter(
                interrompida=False,
            ).filter(
                Q(_ultima_gps_timestamp__isnull=True) | Q(_ultima_gps_timestamp__lt=limite_sinal)
            )
        rotas_filtradas = rotas
        # Acompanhamento da visão geral: só as posições, sem refazer a lista e os indicadores.
        if request.GET.get('somente_posicoes') == '1' or parte == 'posicoes':
            return JsonResponse({'posicoes_ativas': _posicoes_no_mapa(rotas_filtradas.exclude(pk__in=sem_ao_vivo), agora)})
        total_ativas = rotas_filtradas.count()
        if not somente_lista:
            resumo['rotas_em_andamento'] = rotas_filtradas.filter(interrompida=False).count()
            resumo['rotas_interrompidas'] = rotas_filtradas.filter(interrompida=True).count()
            resumo['rotas_sem_sinal'] = rotas_filtradas.filter(
                interrompida=False,
            ).filter(
                Q(_ultima_gps_timestamp__isnull=True)
                | Q(_ultima_gps_timestamp__lt=agora - timedelta(seconds=90))
            ).count()
            resumo['onibus_em_circulacao'] = rotas_filtradas.filter(
                interrompida=False,
                _ultima_gps_timestamp__gte=agora - timedelta(seconds=90),
            ).count()
        try:
            pagina = max(1, int(request.GET.get('pagina', '1')))
        except (TypeError, ValueError):
            pagina = 1
        paginas_ativas = max(1, (total_ativas + ROTAS_POR_PAGINA - 1) // ROTAS_POR_PAGINA)
        pagina = _pagina_da_rota(request, rotas_filtradas) or min(pagina, paginas_ativas)
        if not somente_lista:
            resumo['embarques'] = eventos_do_perfil.filter(
                rota__in=rotas_filtradas, tipo='embarque',
            ).count()
            resumo['desembarques'] = eventos_do_perfil.filter(
                rota__in=rotas_filtradas, tipo='desembarque',
            ).count()
            ultimo_evento_aluno = Evento.objects.filter(
                rota_id=OuterRef('rota_id'), aluno_id=OuterRef('aluno_id'),
                aluno__isnull=False,
            ).order_by('-data_hora', '-pk')
            eventos_a_bordo = eventos_do_perfil.filter(
                rota__in=rotas_filtradas, aluno__isnull=False,
            ).filter(pk=Subquery(ultimo_evento_aluno.values('pk')[:1]), tipo='embarque').count()
            resumo['alunos_abordo'] = eventos_a_bordo
        if somente_resumo:
            return resposta_resumo(total_ativas)
        total_historico = 0
        rotas = list(
            rotas_filtradas.order_by('-inicio', '-pk')[
                (pagina - 1) * ROTAS_POR_PAGINA:pagina * ROTAS_POR_PAGINA
            ]
        )

    route_id = request.GET.get('rota')
    rota = None
    if route_id:
        rota = Rota.objects.select_related(
            'veiculo', 'motorista', 'motorista__usuario',
        ).filter(pk=route_id)
        if is_responsavel and not is_admin:
            rota = rota.filter(
                _viagens_da_familia(responsavel=usuario.responsavel),
            )
        rota = rota.first()
    if route_id and rota is None:
        return JsonResponse({'error': 'Viagem não encontrada.'}, status=404)

    def url_imagem(campo):
        # Avatares pequenos no mapa e nas listas usam a miniatura.
        return url_miniatura(campo)

    def rotulo_rota(item):
        if item.pk in encerradas_familia:
            # Os filhos já desceram: para a família, a viagem terminou.
            inicio = timezone.localtime(item.inicio).strftime('%d/%m/%Y %H:%M') if item.inicio else 'Data não informada'
            placa = item.veiculo.placa if item.veiculo_id else 'Veículo não informado'
            return {
                'id': item.id, 'label': f'{placa} · {inicio} · Concluída', 'placa': placa,
                'motorista': (f"{item.motorista.usuario.first_name} {item.motorista.usuario.last_name}".strip()
                              if item.motorista_id else 'Não informado'),
                'sentido': item.viagem.programacao.rota.get_sentido_display() if item.viagem_id else '',
                'trajeto_nome': item.viagem.programacao.rota.nome if item.viagem_id else '',
                'capacidade': item.veiculo.capacidade if item.veiculo_id else 0,
                'inicio': inicio, 'ativa': False, 'interrompida': False, 'revisada': False,
                'gps_status': 'historica',
                'veiculo_foto': url_imagem(item.veiculo.foto) if item.veiculo_id else '',
                'motorista_foto': url_imagem(item.motorista.foto_perfil) if item.motorista_id else '',
            }
        if item.interrompida:
            if item.ativa:
                estado = 'Interrompida · revisão pendente'
            elif item.resolvida_por_id:
                estado = 'Revisada'
            else:
                estado = 'Interrompida · encerrada automaticamente'
        elif item.ativa:
            atualizado = bool(
                item._ultima_gps_timestamp
                and agora - item._ultima_gps_timestamp <= timedelta(seconds=90)
            )
            estado = 'Em andamento' if atualizado else 'Sem sinal'
        else:
            estado = 'Concluída'
        inicio = timezone.localtime(item.inicio).strftime('%d/%m/%Y %H:%M') if item.inicio else 'Data não informada'
        placa = item.veiculo.placa if item.veiculo_id else 'Veículo não informado'
        motorista = (
            f"{item.motorista.usuario.first_name} {item.motorista.usuario.last_name}".strip()
            if item.motorista_id else 'Não informado'
        )
        gps_status = 'historica'
        if item.ativa:
            gps_status = 'interrompida' if item.interrompida else (
                'atualizado' if item._ultima_gps_timestamp
                and agora - item._ultima_gps_timestamp <= timedelta(seconds=90)
                else 'sem_sinal'
            )
        return {
            'id': item.id, 'label': f'{placa} · {inicio} · {estado}',
            'placa': placa, 'motorista': motorista,
            'sentido': item.viagem.programacao.rota.get_sentido_display() if item.viagem_id else '',
            'trajeto_nome': item.viagem.programacao.rota.nome if item.viagem_id else '',
            'capacidade': item.veiculo.capacidade if item.veiculo_id else 0,
            'inicio': inicio, 'ativa': item.ativa, 'interrompida': item.interrompida,
            'revisada': bool(not item.ativa and item.resolvida_em),
            'gps_status': gps_status,
            'veiculo_foto': url_imagem(item.veiculo.foto) if item.veiculo_id else '',
            'motorista_foto': url_imagem(item.motorista.foto_perfil) if item.motorista_id else '',
        }

    rotas_json = [rotulo_rota(item) for item in rotas]
    if somente_lista:
        return JsonResponse({
            'rotas': rotas_json,
            'posicoes_ativas': [],
            'contexto': contexto,
            'possui_ativas': possui_ativas,
            'possui_historico': possui_historico,
            'total': total_historico if contexto == 'historico' else total_ativas,
            'resumo': {},
            'pagina': pagina,
            'paginas': ((total_historico + ROTAS_POR_PAGINA - 1) // ROTAS_POR_PAGINA) if contexto == 'historico' else paginas_ativas,
        })
    posicoes_ativas = []
    if rota is None and contexto != 'historico':
        posicoes_ativas = _posicoes_no_mapa(rotas_filtradas.exclude(pk__in=sem_ao_vivo), agora)

    if rota is None:
        return JsonResponse({
            'rotas': rotas_json,
            'posicoes_ativas': posicoes_ativas,
            'contexto': contexto,
            'possui_ativas': possui_ativas,
            'possui_historico': possui_historico,
            'total': total_historico if contexto == 'historico' else total_ativas,
            'resumo': resumo,
            'pagina': pagina,
            'paginas': ((total_historico + ROTAS_POR_PAGINA - 1) // ROTAS_POR_PAGINA) if contexto == 'historico' else paginas_ativas,
            'rota': None,
            'trajeto': [],
            'eventos': [],
            'paradas': [],
            'alunos_abordo': [],
            'posicao_atual': None,
        })

    return JsonResponse({
        'rotas': rotas_json,
        'contexto': contexto,
        'possui_ativas': possui_ativas,
        'possui_historico': possui_historico,
        'total': total_historico if contexto == 'historico' else total_ativas,
        'resumo': resumo,
        'pagina': pagina,
        'paginas': ((total_historico + ROTAS_POR_PAGINA - 1) // ROTAS_POR_PAGINA) if contexto == 'historico' else paginas_ativas,
        **_detalhes_da_rota(rota, usuario, is_admin, is_responsavel, agora),
    })


def _viagens_da_familia(responsavel=None, aluno_id=None):
    """Viagens em que o aluno (ou um filho do responsável) vai, está ou esteve a bordo.

    Vale a reserva na programação para o dia da semana da viagem, qualquer que seja o ônibus
    que a faz hoje: o responsável acompanha desde a saída do primeiro ponto, antes do embarque.
    Também entram as viagens em que ele embarcou e, nas avulsas, os ônibus autorizados do aluno.
    """
    alunos = Q(aluno__responsavel=responsavel) if responsavel is not None else Q(aluno_id=aluno_id)
    reservada = Exists(VinculoTransporte.objects.filter(
        alunos, ativo=True,
        programacao_id=OuterRef('viagem__programacao_id'),
        # dia_semana segue o weekday() do Python (segunda = 0); o dia ISO começa em 1.
        dia_semana=ExtractIsoWeekDay(OuterRef('viagem__data')) - 1,
    ))
    embarcou = Exists(Evento.objects.filter(alunos, rota_id=OuterRef('pk')))
    autorizado = (Q(veiculo__alunos_autorizados__responsavel=responsavel) if responsavel is not None
                  else Q(veiculo__alunos_autorizados__id=aluno_id))
    return reservada | embarcou | (Q(viagem__isnull=True) & autorizado)


def _rota_visivel(usuario, rota_id):
    rotas = Rota.objects.filter(pk=rota_id)
    is_admin = hasattr(usuario, 'instituicao') or usuario.is_superuser
    if not is_admin:
        rotas = rotas.filter(
            _viagens_da_familia(responsavel=usuario.responsavel),
        ).distinct()
    return rotas.first()


@login_required(login_url='login')
def api_previsao_rota(request, rota_id):
    # POST para que a localização do usuário não apareça em URLs nem em logs de acesso.
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    usuario = request.user
    # A estimativa de chegada é da família, que espera o ônibus no ponto.
    if not _so_responsavel(usuario):
        return JsonResponse({'error': 'A estimativa de chegada é exclusiva dos responsáveis.'}, status=403)
    rota = _rota_visivel(usuario, rota_id)
    if rota is None:
        return JsonResponse({'error': 'Viagem não encontrada.'}, status=404)
    if not janela_da_familia(rota, usuario.responsavel)['ao_vivo']:
        return JsonResponse({'error': 'A previsão aparece enquanto o ônibus vem buscar ou leva o seu filho.'}, status=409)

    # As estimativas são opcionais e exigem que o usuário compartilhe a localização.
    try:
        dados = json.loads(request.body)
        latitude, longitude = float(dados['latitude']), float(dados['longitude'])
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ValueError
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError, ValueError):
        return JsonResponse({'error': 'Compartilhe uma localização válida para receber estimativas.'}, status=400)

    return JsonResponse(calcular_previsao(rota, (latitude, longitude)))


def _versao_dos_eventos(rota, usuario):
    """Muda a cada embarque ou desembarque que o usuário pode ver: a tela recarrega a viagem."""
    eventos = Evento.objects.filter(rota=rota)
    if _so_responsavel(usuario):
        eventos = eventos.filter(aluno__responsavel=usuario.responsavel)
    resumo = eventos.aggregate(total=Count('pk'), ultimo=Max('pk'))
    return f"{resumo['total']}-{resumo['ultimo'] or 0}"


def _so_responsavel(usuario):
    return hasattr(usuario, 'responsavel') and not (hasattr(usuario, 'instituicao') or usuario.is_superuser)


@login_required(login_url='login')
def api_posicao_rota(request, rota_id):
    usuario = request.user
    is_admin = hasattr(usuario, 'instituicao') or usuario.is_superuser
    is_responsavel = hasattr(usuario, 'responsavel')
    if not (is_admin or is_responsavel):
        return JsonResponse({'error': 'Acesso negado'}, status=403)

    rota = _rota_visivel(usuario, rota_id)
    if rota is None:
        return JsonResponse({'error': 'Viagem não encontrada.'}, status=404)

    if is_responsavel and not is_admin:
        janela = janela_da_familia(rota, usuario.responsavel)
        if not janela['ao_vivo']:
            return JsonResponse({
                'rota_id': rota.pk, 'ativa': rota.ativa and janela['modo'] != JANELA_CONCLUIDA,
                'interrompida': rota.interrompida, 'inicio_iso': rota.inicio.isoformat() if rota.inicio else None,
                'gps_status': 'historica', 'posicao': None, 'previsao_pontos': [],
                'visao_familia': janela['modo'], 'eventos_versao': _versao_dos_eventos(rota, usuario),
            })
    ultima_posicao = rota.coordenadas.order_by('-timestamp', '-pk').first()
    gps_recente = bool(
        ultima_posicao
        and timezone.now() - ultima_posicao.timestamp <= timedelta(seconds=90)
    )
    return JsonResponse({
        'rota_id': rota.pk,
        'ativa': rota.ativa,
        'interrompida': rota.interrompida,
        'inicio_iso': rota.inicio.isoformat() if rota.inicio else None,
        'gps_status': 'atualizado' if gps_recente else 'sem_sinal',
        'posicao': {
            'latitude': float(ultima_posicao.latitude),
            'longitude': float(ultima_posicao.longitude),
            'atualizado_em': timezone.localtime(ultima_posicao.timestamp).strftime('%H:%M:%S'),
            'id': ultima_posicao.pk,
        } if ultima_posicao else None,
        'previsao_pontos': prever_pontos(rota) if is_responsavel and not is_admin else [],
        'eventos_versao': _versao_dos_eventos(rota, usuario),
    })


@login_required(login_url='login')
def marcar_notificacao_rota_vista(request, rota_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return JsonResponse({'erro': 'Acesso negado.'}, status=403)
    atualizada = Rota.objects.filter(
        pk=rota_id, interrompida=True,
    ).update(instituicao_notificacao_vista=True)
    if not atualizada:
        return JsonResponse({'erro': 'Notificação não encontrada.'}, status=404)
    return JsonResponse({'ok': True})


@login_required(login_url='login')
def marcar_notificacoes_rotas_vistas(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return JsonResponse({'erro': 'Acesso negado.'}, status=403)
    Rota.objects.filter(
        ativa=True, interrompida=True, instituicao_notificacao_vista=False,
    ).update(instituicao_notificacao_vista=True)
    return JsonResponse({'ok': True})


@login_required(login_url='login')
def api_filtros_monitoramento(request):
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])
    usuario = request.user
    is_admin = hasattr(usuario, 'instituicao') or usuario.is_superuser
    is_responsavel = hasattr(usuario, 'responsavel')
    tipo = request.GET.get('tipo', '')
    termo = request.GET.get('q', '').strip()[:80]
    # Com ``id``, devolve o nome de uma opção já escolhida (usado ao recarregar a página).
    identificador = request.GET.get('id', '')[:18]
    identificador = int(identificador) if identificador.isdecimal() else None
    if not termo and identificador is None:
        return JsonResponse({'results': []})

    if tipo == 'aluno' and (is_admin or is_responsavel):
        alunos = Aluno.objects.filter(deleted_at__isnull=True)
        if is_responsavel and not is_admin:
            alunos = alunos.filter(responsavel=usuario.responsavel)
        else:
            alunos = alunos.filter(is_aprovado=True)
        if identificador is not None:
            alunos = list(alunos.filter(pk=identificador))
        else:
            palavras = _palavras_da_busca(termo)
            alunos = [aluno for aluno in alunos.only('pk', 'nome').order_by('nome', 'pk') if _casa_com_busca(palavras, aluno.nome)]
        resultados = [{'id': aluno.pk, 'label': aluno.nome} for aluno in alunos[:25]]
    elif tipo == 'motorista' and is_admin:
        if identificador is not None:
            motoristas = Motorista.objects.filter(pk=identificador)
        else:
            palavras = _palavras_da_busca(termo)
            ativos = Motorista.objects.filter(
                deleted_at__isnull=True, usuario__is_active=True, usuario__is_aprovado=True,
            ).select_related('usuario')
            motoristas = Motorista.objects.filter(pk__in=[
                pessoa.pk for pessoa in ativos
                if _casa_com_busca(palavras, pessoa.usuario.first_name, pessoa.usuario.last_name)
            ])
        motoristas = motoristas.select_related('usuario').order_by(
            'usuario__first_name', 'usuario__last_name', 'pk',
        )[:25]
        resultados = [{'id': pessoa.pk, 'label': pessoa.usuario.get_full_name()} for pessoa in motoristas]
    elif tipo == 'veiculo' and is_admin:
        if identificador is not None:
            busca = Q(pk=identificador)
        else:
            palavras = _palavras_da_busca(termo)
            busca = Q(pk__in=[
                veiculo.pk for veiculo in Veiculo.objects.only('pk', 'placa', 'modelo')
                if _casa_com_busca(palavras, veiculo.placa, veiculo.modelo)
            ])
        veiculos = Veiculo.objects.filter(busca).order_by('modelo', 'placa', 'pk')[:25]
        resultados = [{'id': veiculo.pk, 'label': f'{veiculo.modelo} · {veiculo.placa}'} for veiculo in veiculos]
    else:
        return JsonResponse({'error': 'Filtro indisponível para este perfil.'}, status=403)
    return JsonResponse({'results': resultados})


@login_required(login_url='login')
def tela_mapa_unificado(request):
    if not (hasattr(request.user, 'instituicao') or hasattr(request.user, 'responsavel') or request.user.is_superuser):
        messages.error(request, 'Acesso permitido apenas à instituição e aos responsáveis.')
        return redirect('home')
    # Nada é consultado aqui: cada parte da tela busca os próprios dados ao abrir.
    contexto = {}
    rota_id = request.GET.get('rota', '')
    if rota_id.isdigit():
        # Viagem interrompida é acompanhada na tela de revisões, não aqui.
        if _usuario_da_instituicao(request.user) and Rota.objects.filter(pk=rota_id, interrompida=True).exists():
            aba = 'pendentes' if _revisoes_pendentes().filter(pk=rota_id).exists() else 'historico'
            return redirect(f"{reverse('revisoes_viagens')}?aba={aba}&rota={rota_id}")
        ativa = Rota.objects.filter(pk=rota_id).values_list('ativa', flat=True).first()
        aba = 'ativas' if ativa else 'historico'
        if ativa is not None and request.GET.get('contexto', 'ativas') != aba:
            parametros = request.GET.copy()
            parametros['contexto'] = aba
            parametros.pop('pagina', None)
            parametros.pop('situacao', None)
            return redirect(f'{request.path}?{parametros.urlencode()}')
    contexto['carto_api_key'] = settings.CARTO_API_KEY
    contexto['mostrar_estimativa'] = _so_responsavel(request.user)
    return render(request, 'transporte/mapa_unificado.html', contexto)

REVISOES_POR_PAGINA = 10


def _usuario_da_instituicao(usuario):
    return hasattr(usuario, 'instituicao') or usuario.is_superuser


def _revisoes_pendentes():
    """Viagens interrompidas que ainda pedem uma ação: revisão ou ciência do encerramento."""
    return Rota.objects.filter(interrompida=True).filter(
        Q(ativa=True)
        | Q(ativa=False, resolvida_em__isnull=True, instituicao_ciente_encerramento=False)
    )


def _revisoes_concluidas():
    return Rota.objects.filter(interrompida=True, ativa=False).filter(
        Q(resolvida_em__isnull=False) | Q(instituicao_ciente_encerramento=True)
    )


def _contagem_revisoes():
    return {
        'aguardando_revisao': Rota.objects.filter(interrompida=True, ativa=True).count(),
        'aguardando_ciencia': Rota.objects.filter(
            interrompida=True, ativa=False, resolvida_em__isnull=True,
            instituicao_ciente_encerramento=False,
        ).count(),
        'revisadas': Rota.objects.filter(
            interrompida=True, ativa=False, resolvida_em__isnull=False,
        ).count(),
        'automaticas': Rota.objects.filter(
            interrompida=True, ativa=False, resolvida_em__isnull=True,
            instituicao_ciente_encerramento=True,
        ).count(),
    }


def _item_da_revisao(rota, a_bordo, anexos, ultima_posicao, agora):
    def quando(momento):
        return timezone.localtime(momento).strftime('%d/%m/%Y %H:%M') if momento else ''

    def nome(usuario):
        return (usuario.get_full_name() or usuario.email) if usuario else ''

    if rota.ativa:
        situacao = 'pendente'
    elif rota.resolvida_em:
        situacao = 'revisada'
    elif rota.instituicao_ciente_encerramento:
        situacao = 'automatica'
    else:
        situacao = 'ciencia'
    programacao = rota.viagem.programacao if rota.viagem_id else None
    return {
        'id': rota.pk,
        'situacao': situacao,
        'placa': rota.veiculo.placa if rota.veiculo_id else 'Veículo não informado',
        'veiculo': str(rota.veiculo) if rota.veiculo_id else 'Veículo não informado',
        'veiculo_foto': url_miniatura(rota.veiculo.foto) if rota.veiculo_id else '',
        'motorista': (
            f"{rota.motorista.usuario.first_name} {rota.motorista.usuario.last_name}".strip()
            if rota.motorista_id else 'Não informado'
        ),
        'motorista_foto': url_miniatura(rota.motorista.foto_perfil) if rota.motorista_id else '',
        'trajeto_nome': programacao.rota.nome if programacao else '',
        'sentido': programacao.rota.get_sentido_display() if programacao else '',
        'inicio': quando(rota.inicio),
        'interrompida_em': quando(rota.interrompida_em),
        'fim': quando(rota.fim),
        'revisado_por': nome(rota.resolvida_por) if rota.resolvida_em else nome(rota.ciente_por),
        'revisado_em': quando(rota.resolvida_em or rota.ciente_em),
        'observacao': rota.observacao_resolucao,
        'anexos': anexos,
        'alunos_a_bordo': a_bordo,
        'ultimo_gps': quando(ultima_posicao.timestamp) if ultima_posicao else '',
        'sem_atualizacao_ha': (
            tempo_decorrido_pt(ultima_posicao.timestamp, agora) if ultima_posicao and rota.ativa else ''
        ),
    }


@login_required(login_url='login')
def tela_revisoes(request):
    if not _usuario_da_instituicao(request.user):
        messages.error(request, 'Acesso permitido apenas à instituição.')
        return redirect('home')
    # Uma viagem pedida pelo endereço abre na aba em que ela está.
    rota_id = request.GET.get('rota', '')
    aba = 'historico' if request.GET.get('aba') == 'historico' else 'pendentes'
    if rota_id.isdigit():
        if _revisoes_pendentes().filter(pk=rota_id).exists():
            aba = 'pendentes'
        elif _revisoes_concluidas().filter(pk=rota_id).exists():
            aba = 'historico'
    return render(request, 'transporte/revisoes.html', {
        'carto_api_key': settings.CARTO_API_KEY,
        'aba_inicial': aba,
    })


@login_required(login_url='login')
def api_revisoes(request):
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])
    if not _usuario_da_instituicao(request.user):
        return JsonResponse({'erro': 'Acesso negado.'}, status=403)
    if cache.add('transporte:monitoramento:processar-rotas', True, timeout=20):
        processar_rotas_sem_gps()
    if request.GET.get('parte') == 'contagem':
        return JsonResponse({'contagem': _contagem_revisoes()})

    aba = 'historico' if request.GET.get('aba') == 'historico' else 'pendentes'
    rotas = (_revisoes_concluidas() if aba == 'historico' else _revisoes_pendentes()).select_related(
        'veiculo', 'motorista__usuario', 'resolvida_por', 'ciente_por', 'viagem__programacao__rota',
    )
    situacao = request.GET.get('situacao', '')
    if aba == 'historico' and situacao == 'revisada':
        rotas = rotas.filter(resolvida_em__isnull=False)
    elif aba == 'historico' and situacao == 'automatica':
        rotas = rotas.filter(resolvida_em__isnull=True)
    elif aba == 'pendentes' and situacao == 'revisao':
        rotas = rotas.filter(ativa=True)
    elif aba == 'pendentes' and situacao == 'ciencia':
        rotas = rotas.filter(ativa=False)

    termo = request.GET.get('q', '').strip()[:100]
    if termo:
        busca = (
            Q(veiculo__placa__icontains=termo) | Q(veiculo__modelo__icontains=termo)
            | Q(motorista__usuario__first_name__icontains=termo)
            | Q(motorista__usuario__last_name__icontains=termo)
            | Q(resolvida_por__first_name__icontains=termo)
            | Q(resolvida_por__last_name__icontains=termo)
            | Q(observacao_resolucao__icontains=termo)
            | Q(viagem__programacao__rota__nome__icontains=termo)
        )
        if termo.isdigit():
            busca |= Q(pk=int(termo))
        rotas = rotas.filter(busca)

    datas = {}
    for chave in ('data_inicio', 'data_fim'):
        valor = request.GET.get(chave, '').strip()[:10]
        if not valor:
            continue
        try:
            datas[chave] = datetime.strptime(valor, '%Y-%m-%d').date()
        except ValueError:
            return JsonResponse({'erro': 'Informe datas válidas no formato dia/mês/ano.'}, status=400)
    if datas.get('data_inicio') and datas.get('data_fim') and datas['data_inicio'] > datas['data_fim']:
        return JsonResponse({'erro': 'A data inicial deve ser anterior à data final.'}, status=400)
    if datas.get('data_inicio'):
        rotas = rotas.filter(inicio__date__gte=datas['data_inicio'])
    if datas.get('data_fim'):
        rotas = rotas.filter(inicio__date__lte=datas['data_fim'])

    total = rotas.count()
    paginas = max(1, (total + REVISOES_POR_PAGINA - 1) // REVISOES_POR_PAGINA)
    rota_pedida = request.GET.get('rota', '')
    pagina = None
    if request.GET.get('localizar') == '1' and rota_pedida.isdigit():
        ids = list(rotas.order_by('-interrompida_em', '-pk').values_list('pk', flat=True))
        if int(rota_pedida) in ids:
            pagina = ids.index(int(rota_pedida)) // REVISOES_POR_PAGINA + 1
    if pagina is None:
        try:
            pagina = min(paginas, max(1, int(request.GET.get('pagina', '1'))))
        except ValueError:
            pagina = 1
    inicio = (pagina - 1) * REVISOES_POR_PAGINA
    lista = list(
        rotas.annotate(_anexos=Count('imagens_revisao', distinct=True))
        .order_by('-interrompida_em', '-pk')[inicio:inicio + REVISOES_POR_PAGINA]
    )

    # Quem estava a bordo: último evento de cada aluno foi um embarque.
    ultimo = Evento.objects.filter(
        rota_id=OuterRef('rota_id'), aluno_id=OuterRef('aluno_id'),
    ).order_by('-data_hora', '-pk')
    a_bordo = dict(
        Evento.objects.filter(rota__in=[rota.pk for rota in lista], aluno__isnull=False)
        .filter(pk=Subquery(ultimo.values('pk')[:1]), tipo='embarque')
        .values('rota_id').annotate(total=Count('aluno_id', distinct=True))
        .values_list('rota_id', 'total')
    )
    ultima = Localizacao.objects.filter(rota_id=OuterRef('pk')).order_by('-timestamp', '-pk')
    ids_posicao = Rota.objects.filter(pk__in=[rota.pk for rota in lista]).values_list(
        'pk', Subquery(ultima.values('pk')[:1]),
    )
    posicoes = Localizacao.objects.in_bulk([pk for _, pk in ids_posicao if pk])
    posicao_da_rota = {rota_id: posicoes.get(pk) for rota_id, pk in ids_posicao}
    agora = timezone.now()
    return JsonResponse({
        'aba': aba,
        'itens': [
            _item_da_revisao(rota, a_bordo.get(rota.pk, 0), rota._anexos, posicao_da_rota.get(rota.pk), agora)
            for rota in lista
        ],
        'total': total,
        'pagina': pagina,
        'paginas': paginas,
        'contagem': _contagem_revisoes(),
    })


@login_required(login_url='login')
def painel_veiculos(request):
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    # Motoristas vêm junto para a busca por nome sem uma consulta por veículo.
    veiculos = Veiculo.objects.prefetch_related(
        Prefetch('motoristas_autorizados', queryset=Motorista.objects.select_related('usuario').order_by('usuario__first_name')),
    ).order_by('modelo', 'placa')
    return render(request, 'transporte/painel_veiculos.html', {'veiculos': veiculos})


@login_required(login_url='login')
def gerenciar_veiculo(request, id=None):
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    
    veiculo = get_object_or_404(Veiculo, id=id) if id else None
    motoristas = Motorista.objects.filter(
        usuario__is_aprovado=True, usuario__is_active=True, deleted_at__isnull=True,
    ).select_related('usuario').order_by('usuario__first_name', 'usuario__last_name')
    # Os alunos do ônibus vêm dos vínculos com as programações; aqui só se cuida dos motoristas.
    # Quem dirige uma programação ativa deste ônibus não pode perder a autorização.
    motoristas_em_uso = set(veiculo.programacoes.filter(
        ativa=True, motorista__in=motoristas,
    ).values_list('motorista_id', flat=True)) if veiculo else set()

    def tela(**extra):
        return render(request, 'transporte/form_veiculo.html', {
            'veiculo': veiculo, 'motoristas': motoristas, 'motoristas_em_uso': motoristas_em_uso,
            # Depois de um erro, a tela volta com o que foi enviado, não com o que está gravado.
            'autorizados': (
                {int(valor) for valor in request.POST.getlist('motoristas') if valor.isdigit()}
                if request.method == 'POST'
                else set(veiculo.motoristas_autorizados.values_list('id', flat=True)) if veiculo else set()
            ),
            **extra,
        })

    if request.method == 'POST':
        modelo = request.POST.get('modelo', '').strip()
        capacidade = request.POST.get('capacidade')
        placa = request.POST.get('placa', '').strip().upper()
        cor = request.POST.get('cor', '').strip()
        foto = request.FILES.get('foto')
        remover_foto = request.POST.get('remover_foto') == '1'
        motoristas_ids = request.POST.getlist('motoristas') # Pega a lista de IDs dos checkboxes

        faltando = motoristas_em_uso - {int(valor) for valor in motoristas_ids if valor.isdigit()}
        if faltando:
            messages.error(request, 'Não é possível desvincular um motorista que dirige uma programação ativa deste ônibus.')
            return tela()
        if not all((modelo, capacidade, placa, cor)):
            messages.error(request, 'Preencha todos os campos obrigatórios do veículo.')
            return tela()
        if len(modelo) > 100 or len(cor) > 30 or len(placa) > 10:
            messages.error(request, 'Modelo, cor ou placa excede o limite de caracteres permitido.')
            return tela()
        if not all(re.fullmatch(r"[\w\s.,()/'’-]+", texto) for texto in (modelo, cor)):
            messages.error(request, 'Modelo e cor aceitam letras, números, espaços e . , ( ) / \' -.')
            return tela()
        placa = re.sub(r'[\s-]', '', placa)
        if (not veiculo or placa != veiculo.placa) and not re.fullmatch(r'[A-Z]{3}\d[A-Z0-9]\d{2}', placa):
            messages.error(request, 'Informe a placa no padrão brasileiro, como ABC1D23 ou ABC1234.')
            return tela()
        try:
            capacidade = int(capacidade)
            if not 1 <= capacidade <= 100:
                raise ValueError
        except (TypeError, ValueError):
            messages.error(request, 'A capacidade deve estar entre 1 e 100 alunos.')
            return tela()
        if veiculo:
            try:
                validar_capacidade_veiculo(veiculo, capacidade)
            except ValidationError as erro:
                messages.error(request, ' '.join(erro.messages))
                return tela()
            if (
                request.POST.get('ativo') == '0'
                and veiculo.programacoes.filter(ativa=True).exists()
            ):
                messages.error(
                    request,
                    'Desative as programações associadas antes de inativar este ônibus.',
                )
                return tela()

        placa_em_uso = Veiculo.objects.filter(placa=placa)
        if veiculo:
            placa_em_uso = placa_em_uso.exclude(pk=veiculo.pk)
        if placa_em_uso.exists():
            messages.error(request, 'Já existe um veículo cadastrado com esta placa.')
            return tela()

        if foto and erro_foto(foto):
            messages.error(request, erro_foto(foto))
            return tela()

        try:
            with transaction.atomic():
                if not veiculo:
                    veiculo = Veiculo.objects.create(
                        modelo=modelo, capacidade=capacidade, placa=placa,
                        cor=cor,
                        ativo=request.POST.get('ativo', '1') == '1',
                    )
                else:
                    veiculo.modelo = modelo
                    veiculo.capacidade = capacidade
                    veiculo.placa = placa
                    veiculo.cor = cor
                    if 'ativo' in request.POST:
                        veiculo.ativo = request.POST.get('ativo') == '1'
                    veiculo.save()

                if foto:
                    definir_foto(veiculo, 'foto', foto)
                    veiculo.save(update_fields=['foto', 'foto_mini'])
                elif remover_foto and veiculo.foto:
                    remover_foto_perfil(veiculo, 'foto', apagar_arquivos=True)
                    veiculo.save(update_fields=['foto', 'foto_mini'])

                veiculo.motoristas_autorizados.set(motoristas.filter(id__in=motoristas_ids))
        except Exception:
            messages.error(request, 'Não foi possível salvar o veículo. Verifique os dados e tente novamente.')
            return tela()

        messages.success(request, 'Veículo salvo com sucesso.')

        return redirect('painel_veiculos')

    return tela()

@login_required(login_url='login')
def deletar_veiculo(request, id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not hasattr(request.user, 'instituicao'):
        return redirect('home')
    veiculo = get_object_or_404(Veiculo, id=id)
    confirmacao = request.POST.get('confirmacao_numero', '')
    if confirmacao != str(veiculo.pk):
        messages.error(request, 'Número de confirmação incorreto. O veículo não foi excluído.')
        return redirect('painel_veiculos')
    if Rota.objects.filter(veiculo=veiculo).exists():
        messages.error(request, 'Não é possível excluir um veículo associado ao histórico de viagens.')
        return redirect('painel_veiculos')
    veiculo.delete()
    messages.success(request, 'Veículo removido do sistema.')
    return redirect('painel_veiculos')


ITENS_POR_PAGINA = 10

# Operação do dia primeiro; os cadastros que a sustentam vêm depois, separados na barra.
ABAS_GESTAO = {
    'viagens': {
        'titulo': 'Viagens', 'busca': 'Buscar trajeto, ônibus ou motorista',
        'icone': 'bus', 'grupo': 'operacao',
        'filtros': (('hoje', 'Hoje'), ('proximas', 'Próximos 7 dias'),
                    ('anteriores', 'Anteriores'), ('canceladas', 'Canceladas')),
    },
    'ocorrencias': {
        'titulo': 'Ocorrências', 'busca': 'Buscar ônibus ou aluno',
        'icone': 'alert', 'grupo': 'operacao',
        'filtros': (('pendentes', 'Pendentes'), ('todas', 'Últimos 30 dias')),
    },
    'alunos': {
        'titulo': 'Reservas', 'busca': 'Buscar aluno, responsável, trajeto ou placa',
        'icone': 'ticket', 'grupo': 'cadastro',
        'filtros': (('todos', 'Todos'),),
    },
    'programacoes': {
        'titulo': 'Programações', 'busca': 'Buscar trajeto, ônibus ou motorista',
        'icone': 'calendar', 'grupo': 'cadastro',
        'filtros': (('ativas', 'Ativas'), ('inativas', 'Inativas'), ('todas', 'Todas')),
    },
    'trajetos': {
        'titulo': 'Trajetos', 'busca': 'Buscar trajeto',
        'icone': 'route', 'grupo': 'cadastro',
        'filtros': (('ativos', 'Ativos'), ('inativos', 'Inativos'), ('todos', 'Todos')),
    },
}


def _voltar_painel(request):
    """Volta para a mesma aba, página e busca de onde a ação partiu."""
    painel = reverse('painel_gestao_transporte')
    origem = request.META.get('HTTP_REFERER', '')
    if url_has_allowed_host_and_scheme(origem, allowed_hosts={request.get_host()}):
        partes = urlsplit(origem)
        # Também as telas dentro da gestão, como a de uma programação.
        if partes.path.startswith(painel):
            return redirect(f'{partes.path}?{partes.query}' if partes.query else partes.path)
    return redirect(painel)


def _alunos_aprovados():
    return Aluno.objects.filter(is_aprovado=True, deleted_at__isnull=True)


def _viagens_do_painel():
    # Viagens contínuas de demonstração já encerradas ficam só no histórico do mapa.
    return Viagem.objects.exclude(motivo_extra=MARCA_DEMO, status=Viagem.STATUS_CONCLUIDA)


def _ocorrencias_recentes(hoje):
    return OcorrenciaTransporte.objects.filter(viagem__data__gte=hoje - timedelta(days=30))


def _busca_programacao(termo, prefixo=''):
    return (
        Q(**{f'{prefixo}rota__nome__icontains': termo})
        | Q(**{f'{prefixo}veiculo__placa__icontains': termo})
        | Q(**{f'{prefixo}motorista__usuario__first_name__icontains': termo})
        | Q(**{f'{prefixo}motorista__usuario__last_name__icontains': termo})
    )


def _itens_gestao(aba, filtro, termo, hoje):
    """Consulta somente a aba aberta; a paginação é aplicada por quem chama."""
    if aba == 'viagens':
        itens = _viagens_do_painel().select_related(
            'programacao__veiculo', 'programacao__rota', 'programacao__motorista__usuario',
            'execucao', 'veiculo', 'motorista__usuario',
        )
        if filtro == 'proximas':
            itens = itens.filter(data__gt=hoje, data__lte=hoje + timedelta(days=7))
        elif filtro == 'anteriores':
            itens = itens.filter(data__lt=hoje, data__gte=hoje - timedelta(days=30)).order_by(
                '-data', '-horario_saida', '-pk',
            )
        elif filtro == 'canceladas':
            itens = itens.filter(status=Viagem.STATUS_CANCELADA, data__gte=hoje - timedelta(days=30))
        else:
            # O que pede atenção agora vem antes; o que já terminou, por último.
            itens = itens.filter(data=hoje).order_by(
                Case(
                    When(status=Viagem.STATUS_EM_ANDAMENTO, then=0),
                    When(status=Viagem.STATUS_PROGRAMADA, then=1),
                    When(status=Viagem.STATUS_CONCLUIDA, then=2),
                    default=3,
                ),
                'horario_saida', 'pk',
            )
        return itens.filter(_busca_programacao(termo, 'programacao__')) if termo else itens
    if aba == 'alunos':
        itens = _alunos_aprovados()
        if termo:
            reservas = VinculoTransporte.objects.filter(ativo=True).filter(
                _busca_programacao(termo, 'programacao__'),
            )
            itens = itens.filter(
                Q(nome__icontains=termo)
                | Q(responsavel__usuario__first_name__icontains=termo)
                | Q(responsavel__usuario__last_name__icontains=termo)
                | Q(pk__in=reservas.values('aluno_id'))
            )
        return itens.order_by('nome', 'pk').prefetch_related(Prefetch(
            'vinculos_transporte',
            queryset=VinculoTransporte.objects.filter(ativo=True).select_related(
                'programacao__rota', 'programacao__veiculo',
            ).order_by('dia_semana', 'pk'),
            to_attr='vinculos_ativos',
        ))
    if aba == 'programacoes':
        itens = ProgramacaoTransporte.objects.select_related(
            'veiculo', 'rota', 'motorista__usuario',
        ).order_by('rota__nome', 'horario_saida', 'pk')
        if filtro in ('ativas', 'inativas'):
            itens = itens.filter(ativa=filtro == 'ativas')
        return itens.filter(_busca_programacao(termo)) if termo else itens
    if aba == 'trajetos':
        # Trajeto com programação (mesmo inativa) fica só para consulta, como no formulário.
        itens = RotaPlanejada.objects.prefetch_related('paradas').annotate(
            total_programacoes=Count('programacoes', distinct=True),
            programacoes_ativas=Count('programacoes', filter=Q(programacoes__ativa=True), distinct=True),
        ).order_by('nome', 'sentido', 'pk')
        if filtro in ('ativos', 'inativos'):
            itens = itens.filter(ativa=filtro == 'ativos')
        return itens.filter(nome__icontains=termo) if termo else itens
    itens = _ocorrencias_recentes(hoje).select_related(
        'viagem__programacao__veiculo', 'viagem__programacao__rota', 'viagem__execucao', 'aluno', 'viagem__veiculo',
        'parada_prevista', 'parada_detectada', 'evento',
        'viagem_reservada__programacao__rota', 'viagem_reservada__programacao__veiculo',
    ).order_by('-criada_em', '-pk')
    if filtro == 'pendentes':
        itens = itens.filter(alerta_instituicao=True, instituicao_vista=False)
    if termo:
        itens = itens.filter(
            Q(viagem__programacao__veiculo__placa__icontains=termo)
            | Q(viagem__veiculo__placa__icontains=termo)
            | Q(aluno__nome__icontains=termo)
        )
    return itens


def _anotar_lotacao(viagens):
    """Alunos com reserva no dia de cada viagem, para comparar com a capacidade do ônibus."""
    if not viagens:
        return
    reservas = defaultdict(int)
    for programacao_id, dia, total in VinculoTransporte.objects.filter(
        programacao_id__in={viagem.programacao_id for viagem in viagens}, ativo=True,
        aluno__is_aprovado=True, aluno__deleted_at__isnull=True,
    ).values_list('programacao_id', 'dia_semana').annotate(total=Count('pk')).order_by():
        reservas[programacao_id, dia] = total
    for viagem in viagens:
        viagem.reservados = reservas[viagem.programacao_id, viagem.data.weekday()]
        capacidade = viagem.veiculo_efetivo.capacidade
        viagem.lotacao_percentual = min(100, round(100 * viagem.reservados / capacidade)) if capacidade else 0


def _local_da_ocorrencia(ocorrencia):
    """Onde a ocorrência aconteceu, pelo registro mais preciso disponível."""
    if ocorrencia.latitude is not None and ocorrencia.longitude is not None:
        return ocorrencia.latitude, ocorrencia.longitude
    evento = ocorrencia.evento if ocorrencia.evento_id else None
    if evento and evento.latitude_detectada is not None and evento.longitude_detectada is not None:
        return evento.latitude_detectada, evento.longitude_detectada
    if ocorrencia.parada_detectada_id:
        return ocorrencia.parada_detectada.latitude, ocorrencia.parada_detectada.longitude
    return None


def _ocorrencia_no_mapa(rota, ocorrencia_id):
    """Dados para destacar uma ocorrência no mapa da viagem: ponto previsto, local real e distância."""
    if not rota.viagem_id:
        return None
    ocorrencia = OcorrenciaTransporte.objects.filter(pk=ocorrencia_id, viagem_id=rota.viagem_id).select_related(
        'aluno', 'evento', 'parada_prevista', 'parada_detectada',
    ).first()
    if ocorrencia is None:
        return None
    momento = ocorrencia.evento.data_hora if ocorrencia.evento_id else ocorrencia.criada_em
    local = _local_da_ocorrencia(ocorrencia)
    aproximado = False
    if local is None:
        # Sem posição própria: a do GPS mais próxima no tempo, marcada como aproximada.
        perto = rota.coordenadas.filter(timestamp__lte=momento).order_by('-timestamp', '-pk').first() or (
            rota.coordenadas.filter(timestamp__gte=momento).order_by('timestamp', 'pk').first()
        )
        if perto:
            local, aproximado = (perto.latitude, perto.longitude), True

    def ponto(parada):
        return parada and {
            'id': parada.pk, 'nome': parada.nome, 'ordem': parada.ordem,
            'latitude': float(parada.latitude), 'longitude': float(parada.longitude),
        }

    _anotar_ocorrencias([ocorrencia])
    return {
        'id': ocorrencia.pk,
        'tipo': ocorrencia.tipo,
        'rotulo': ocorrencia.get_tipo_display(),
        'aluno': ocorrencia.aluno.nome if ocorrencia.aluno_id else '',
        'quando': timezone.localtime(momento).strftime('%d/%m/%Y %H:%M'),
        'prevista': ponto(ocorrencia.parada_prevista),
        'detectada': None if ocorrencia.mesmo_ponto else ponto(ocorrencia.parada_detectada),
        'local': {'latitude': float(local[0]), 'longitude': float(local[1])} if local else None,
        'aproximado': aproximado,
        'distancia': ocorrencia.distancia_texto,
        'justificativa': ocorrencia.justificativa,
    }


def _anotar_linhas_do_aluno(alunos):
    """Resumo curto das reservas: a linha mais usada na ida e na volta, e quantas outras há.

    Os nomes das linhas são longos; a lista mostra só a principal de cada sentido e o
    detalhe completo (linhas e dias) fica na dica e na tela de edição.
    """
    for aluno in alunos:
        por_sentido = {RotaPlanejada.SENTIDO_IDA: defaultdict(set), RotaPlanejada.SENTIDO_VOLTA: defaultdict(set)}
        for vinculo in aluno.vinculos_ativos:
            rota = vinculo.programacao.rota
            por_sentido[rota.sentido][rota.nome].add(vinculo.dia_semana)
        aluno.linhas = []
        for sentido, rotulo in ((RotaPlanejada.SENTIDO_IDA, 'Ida'), (RotaPlanejada.SENTIDO_VOLTA, 'Volta')):
            linhas = sorted(por_sentido[sentido].items(), key=lambda item: (-len(item[1]), item[0]))
            aluno.linhas.append({
                'sentido': rotulo,
                'nome': linhas[0][0] if linhas else '',
                'outras': len(linhas) - 1,
                'detalhe': '; '.join(f'{nome} ({resumo_dias(dias)})' for nome, dias in linhas),
            })


def _anotar_ocorrencias(ocorrencias):
    """Distância entre o ponto previsto e o local real, para a comparação não depender só do nome."""
    for ocorrencia in ocorrencias:
        local = _local_da_ocorrencia(ocorrencia)
        prevista = ocorrencia.parada_prevista
        ocorrencia.distancia_m = (
            round(distancia_entre_coordenadas(prevista.latitude, prevista.longitude, *local))
            if prevista and local else None
        )
        ocorrencia.distancia_texto = (
            '' if ocorrencia.distancia_m is None
            else f'{ocorrencia.distancia_m} m' if ocorrencia.distancia_m < 1000
            else f'{ocorrencia.distancia_m / 1000:.1f} km'.replace('.', ',')
        )
        ocorrencia.mesmo_ponto = bool(
            ocorrencia.parada_prevista_id and ocorrencia.parada_prevista_id == ocorrencia.parada_detectada_id
        )


def _anotar_impacto(itens, campo, hoje):
    """O que acontece ao desativar: viagens futuras canceladas e alunos que impedem a ação."""
    if not itens:
        return
    ids = [item.pk for item in itens]
    # Trajetos agem por meio das suas programações ativas.
    filtro_programacao = {'pk__in': ids} if campo == 'programacao' else {'rota_id__in': ids, 'ativa': True}
    dono = {
        pk: (pk if campo == 'programacao' else rota_id)
        for pk, rota_id in ProgramacaoTransporte.objects.filter(
            **filtro_programacao,
        ).values_list('pk', 'rota_id')
    }
    viagens = defaultdict(int)
    for programacao_id, total in Viagem.objects.filter(
        programacao_id__in=dono, data__gte=hoje, status=Viagem.STATUS_PROGRAMADA,
    ).values_list('programacao_id').annotate(total=Count('pk')).order_by():
        viagens[dono[programacao_id]] += total
    alunos = defaultdict(set)
    por_programacao = defaultdict(set)
    for programacao_id, aluno_id in VinculoTransporte.objects.filter(
        programacao_id__in=dono, ativo=True,
    ).values_list('programacao_id', 'aluno_id'):
        alunos[dono[programacao_id]].add(aluno_id)
        por_programacao[programacao_id].add(aluno_id)
    # No trajeto, as programações que ainda têm alunos, para migrar cada uma.
    com_reservas = defaultdict(list)
    if campo != 'programacao':
        for programacao in ProgramacaoTransporte.objects.filter(pk__in=por_programacao).order_by('horario_saida', 'pk'):
            programacao.alunos_reservados = len(por_programacao[programacao.pk])
            com_reservas[programacao.rota_id].append(programacao)
    for item in itens:
        item.viagens_futuras = viagens[item.pk]
        item.alunos_reservados = len(alunos[item.pk])
        item.programacoes_com_reservas = com_reservas[item.pk]


@login_required(login_url='login')
def painel_gestao_transporte(request):
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    hoje = timezone.localdate()
    gerar_viagens_programadas(hoje, hoje + timedelta(days=7))

    aba = request.GET.get('aba', 'viagens')
    if aba not in ABAS_GESTAO:
        aba = 'viagens'
    configuracao = ABAS_GESTAO[aba]
    filtro = request.GET.get('filtro', '')
    if filtro not in dict(configuracao['filtros']):
        filtro = configuracao['filtros'][0][0]
    termo = request.GET.get('q', '').strip()[:100]
    pagina = Paginator(
        _itens_gestao(aba, filtro, termo, hoje), ITENS_POR_PAGINA,
    ).get_page(request.GET.get('pagina'))

    pendentes = _ocorrencias_recentes(hoje).filter(
        alerta_instituicao=True, instituicao_vista=False,
    ).count()
    # Cada contador mostra o mesmo que o filtro inicial da aba lista.
    viagens_hoje = _viagens_do_painel().filter(data=hoje)
    totais = {
        'viagens': viagens_hoje.count(),
        'alunos': _alunos_aprovados().count(),
        'programacoes': ProgramacaoTransporte.objects.filter(ativa=True).count(),
        'trajetos': RotaPlanejada.objects.filter(ativa=True).count(),
        'ocorrencias': pendentes,
    }
    situacao_hoje = dict(
        viagens_hoje.values_list('status').annotate(total=Count('pk')).order_by()
    )
    contexto = {
        'aba': aba,
        'filtro': filtro,
        'termo': termo,
        'pagina': pagina,
        'busca_placeholder': configuracao['busca'],
        'filtros': configuracao['filtros'],
        'abas': [
            {'chave': chave, 'total': totais[chave], **dados} for chave, dados in ABAS_GESTAO.items()
        ],
        'icone_aba': configuracao['icone'],
        'hoje': hoje,
        'resumo_hoje': {
            'total': totais['viagens'],
            # Só as situações presentes, para o resumo caber numa linha.
            'detalhe': ' · '.join(
                f'{situacao_hoje[status]} {rotulo if situacao_hoje[status] == 1 else plural}'
                for status, rotulo, plural in (
                    (Viagem.STATUS_EM_ANDAMENTO, 'em andamento', 'em andamento'),
                    (Viagem.STATUS_PROGRAMADA, 'programada', 'programadas'),
                    (Viagem.STATUS_CONCLUIDA, 'concluída', 'concluídas'),
                    (Viagem.STATUS_CANCELADA, 'cancelada', 'canceladas'),
                )
                if situacao_hoje.get(status)
            ),
        },
        'ocorrencias_pendentes': pendentes,
        # Aluno só entra no transporte pela aprovação, onde a escola define as reservas.
        'alunos_aguardando_aprovacao': Aluno.objects.filter(is_aprovado=False, deleted_at__isnull=True).count(),
    }
    itens_da_pagina = list(pagina.object_list)
    if aba == 'viagens':
        _anotar_lotacao(itens_da_pagina)
    elif aba == 'ocorrencias':
        _anotar_ocorrencias(itens_da_pagina)
    elif aba == 'alunos':
        _anotar_linhas_do_aluno(itens_da_pagina)
    elif aba == 'trajetos':
        # A programação mostra o impacto na tela dela; o trajeto, na gaveta da lista.
        _anotar_impacto(itens_da_pagina, 'rota', hoje)
    pagina.object_list = itens_da_pagina
    if aba == 'viagens':
        contexto['programacoes_ativas'] = ProgramacaoTransporte.objects.filter(
            ativa=True, veiculo__ativo=True,
        ).select_related('rota', 'veiculo')
    # A página troca aba, filtro, busca e página buscando só a parte que muda.
    if request.GET.get('parcial') == '1':
        return render(request, 'transporte/gestao/_conteudo.html', contexto)
    return render(request, 'transporte/painel_gestao.html', contexto)


def _endereco_de_volta(request, padrao):
    """Endereço de origem (mesma aba, filtro, busca e página) vindo em ?voltar=, se for deste site."""
    voltar = request.POST.get('voltar') or request.GET.get('voltar', '')
    if voltar and url_has_allowed_host_and_scheme(voltar, allowed_hosts={request.get_host()}) and voltar.startswith('/'):
        return voltar
    return padrao


@login_required(login_url='login')
def editar_reservas_aluno(request, aluno_id):
    """Reservas do aluno no mesmo montador da aprovação: dias, pontos e linhas de cada sentido."""
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    aluno = get_object_or_404(
        _alunos_aprovados().select_related('responsavel__usuario'), pk=aluno_id,
    )
    voltar = _endereco_de_volta(request, f"{reverse('painel_gestao_transporte')}?aba=alunos")
    if request.method == 'POST':
        turno_estudo = request.POST.get('turno_estudo', '')
        try:
            if turno_estudo not in dict(Aluno.TURNOS_ESTUDO):
                raise ValidationError('Selecione o turno de estudo do aluno.')
            atribuicoes = ler_vinculos(request.POST.get('vinculos_transporte'), turno_estudo)
            with transaction.atomic():
                aluno = Aluno.objects.select_for_update().get(pk=aluno.pk, is_aprovado=True, deleted_at__isnull=True)
                # As reservas novas substituem as antigas; se algo falhar, nada muda.
                aluno.vinculos_transporte.filter(ativo=True).update(ativo=False)
                veiculos = set()
                for (dia, _), (programacao, embarque, desembarque) in sorted(atribuicoes.items(), key=lambda par: par[0]):
                    criar_vinculo_transporte(
                        aluno=aluno, programacao=programacao, dia_semana=dia,
                        ponto_embarque=embarque, ponto_desembarque=desembarque,
                    )
                    veiculos.add(programacao.veiculo_id)
                aluno.turno_estudo = turno_estudo
                aluno.save(update_fields=['turno_estudo'])
                aluno.veiculos.set(Veiculo.objects.filter(pk__in=veiculos))
        except ValidationError as erro:
            messages.error(request, ' '.join(erro.messages))
            return redirect(f"{request.path}?{urlencode({'voltar': voltar})}")
        messages.success(request, f'Reservas de {aluno.nome} atualizadas.')
        return redirect(voltar)

    vinculos = VinculoTransporte.objects.filter(aluno=aluno, ativo=True).select_related(
        'programacao__rota', 'ponto_embarque', 'ponto_desembarque',
    )
    hoje = timezone.localdate()
    nascimento = aluno.data_nascimento
    return render(request, 'transporte/editar_reservas.html', {
        'aluno': aluno,
        'idade': hoje.year - nascimento.year - ((hoje.month, hoje.day) < (nascimento.month, nascimento.day)),
        'pedido': pedido_das_reservas(vinculos),
        'tem_reservas': vinculos.exists(),
        'opcoes': montar_opcoes(ignorar_aluno=aluno),
        'turnos_estudo': Aluno.TURNOS_ESTUDO,
        'carto_api_key': settings.CARTO_API_KEY,
        'voltar': voltar,
    })


def _ler_trajeto(request):
    """Lê nome, sentido, paradas e percurso do formulário; devolve (dados, erro)."""
    nome = request.POST.get('nome', '').strip()
    sentido = request.POST.get('sentido', '')
    nomes = request.POST.getlist('parada_nome')
    latitudes = request.POST.getlist('parada_latitude')
    longitudes = request.POST.getlist('parada_longitude')
    if not nome or len(nome) > 120 or sentido not in dict(RotaPlanejada.SENTIDOS):
        return None, 'Informe um nome e um sentido válidos para o trajeto.'
    if not (2 <= len(nomes) <= 60) or len(nomes) != len(latitudes) or len(nomes) != len(longitudes):
        return None, 'Cadastre entre 2 e 60 paradas, com nome e coordenadas para cada uma.'
    pontos = []
    try:
        for nome_parada, lat_texto, lng_texto in zip(nomes, latitudes, longitudes):
            nome_parada = nome_parada.strip()
            latitude, longitude = float(lat_texto), float(lng_texto)
            if (
                not nome_parada or len(nome_parada) > 120
                or not math.isfinite(latitude) or not math.isfinite(longitude)
                or not -90 <= latitude <= 90 or not -180 <= longitude <= 180
            ):
                raise ValueError
            pontos.append((nome_parada, latitude, longitude))
    except (TypeError, ValueError):
        return None, 'Confira os nomes e as coordenadas de todas as paradas.'
    trajeto_recebido = request.POST.get('trajeto', '').strip()
    if trajeto_recebido:
        try:
            trajeto = json.loads(trajeto_recebido)
            # Caminhos pelas ruas têm algumas centenas de pontos; o limite só barra envios absurdos.
            if not isinstance(trajeto, list) or not 2 <= len(trajeto) <= 3000:
                raise ValueError
            convertido = []
            for coordenada in trajeto:
                if not isinstance(coordenada, list) or len(coordenada) != 2:
                    raise ValueError
                latitude, longitude = map(float, coordenada)
                if (
                    not math.isfinite(latitude) or not math.isfinite(longitude)
                    or not -90 <= latitude <= 90 or not -180 <= longitude <= 180
                ):
                    raise ValueError
                convertido.append([latitude, longitude])
            trajeto = convertido
        except (json.JSONDecodeError, TypeError, ValueError):
            return None, 'Confira os pontos geográficos do trajeto no mapa.'
    else:
        trajeto = [[lat, lng] for _, lat, lng in pontos]
    return {'nome': nome, 'sentido': sentido, 'pontos': pontos, 'trajeto': trajeto}, None


@login_required(login_url='login')
def gerenciar_rota_planejada(request, rota_id=None):
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    rota = get_object_or_404(RotaPlanejada, pk=rota_id) if rota_id else None
    voltar = _endereco_de_volta(request, f"{reverse('painel_gestao_transporte')}?aba=trajetos")
    escola = local_da_escola()
    bloqueado = bool(rota and rota.programacoes.exists())
    dados = None
    if request.method == 'POST':
        dados, erro = _ler_trajeto(request)
        if erro is None and bloqueado:
            erro = 'O trajeto já está em uso por programações. Seus pontos não podem ser alterados.'
        if erro is None and escola:
            # A instituição é o fim de toda ida e o começo de toda volta.
            _, lat, lng = dados['pontos'][-1] if dados['sentido'] == 'ida' else dados['pontos'][0]
            if distancia_metros((lat, lng), (escola['lat'], escola['lng'])) > MESMO_PONTO_METROS:
                erro = (
                    'O trajeto de ida precisa terminar na instituição.' if dados['sentido'] == 'ida'
                    else 'O trajeto de volta precisa começar na instituição.'
                )
        if erro is None:
            with transaction.atomic():
                if rota is None:
                    rota = RotaPlanejada()
                rota.nome = dados['nome']
                rota.sentido = dados['sentido']
                rota.trajeto = dados['trajeto']
                rota.save()
                rota.paradas.all().delete()
                ParadaRota.objects.bulk_create([
                    ParadaRota(rota=rota, nome=nome_parada, ordem=ordem, latitude=lat, longitude=lng)
                    for ordem, (nome_parada, lat, lng) in enumerate(dados['pontos'], start=1)
                ])
            messages.success(request, 'Trajeto e sequência de paradas salvos.')
            return redirect(voltar)
        # Volta ao formulário com o que foi enviado: nada do que foi marcado no mapa se perde.
        messages.error(request, erro)

    if request.method == 'POST':
        valores = {
            'nome': request.POST.get('nome', '').strip(),
            'sentido': request.POST.get('sentido', ''),
            'paradas': [
                {'nome': n, 'lat': la, 'lng': lo} for n, la, lo in zip(
                    request.POST.getlist('parada_nome'), request.POST.getlist('parada_latitude'),
                    request.POST.getlist('parada_longitude'),
                )
            ],
            'trajeto': dados['trajeto'] if dados else None,
        }
    elif rota:
        valores = {
            'nome': rota.nome, 'sentido': rota.sentido,
            'paradas': [
                {'nome': p.nome, 'lat': float(p.latitude), 'lng': float(p.longitude)}
                for p in rota.paradas.all()
            ],
            'trajeto': rota.trajeto,
        }
    else:
        valores = {'nome': '', 'sentido': '', 'paradas': [], 'trajeto': None}
    return render(request, 'transporte/form_rota_planejada.html', {
        'rota': rota,
        'valores': valores,
        'formulario': {'paradas': valores['paradas'], 'trajeto': valores['trajeto'], 'escola': escola},
        'bloqueado': bloqueado,
        'escola': escola,
        'sentidos': RotaPlanejada.SENTIDOS,
        'carto_api_key': settings.CARTO_API_KEY,
        'voltar': voltar,
        'raio_escola': MESMO_PONTO_METROS,
    })


@login_required(login_url='login')
def api_disponibilidade_programacao(request):
    """Ônibus e motoristas já escalados no horário e dias informados, com o motivo de cada um."""
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return JsonResponse({'erro': 'Acesso negado.'}, status=403)
    try:
        horario = datetime.strptime(request.GET.get('horario', ''), '%H:%M').time()
        duracao = int(request.GET.get('duracao', ''))
        dias = sorted({int(dia) for dia in request.GET.get('dias', '').split(',') if dia != ''})
    except (TypeError, ValueError):
        return JsonResponse({'erro': 'Informe horário, duração e dias.'}, status=400)
    if not (1 <= duracao <= 1440) or not dias or any(dia not in range(7) for dia in dias):
        return JsonResponse({'erro': 'Informe horário, duração e dias.'}, status=400)
    excluir = request.GET.get('excluir', '')
    veiculos, motoristas = ocupados_no_horario(horario, duracao, dias, int(excluir) if excluir.isdigit() else None)
    return JsonResponse({
        'veiculos': {str(chave): texto for chave, texto in veiculos.items()},
        'motoristas': {str(chave): texto for chave, texto in motoristas.items()},
    })


@login_required(login_url='login')
def nova_programacao_transporte(request):
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    rotas = RotaPlanejada.objects.filter(ativa=True).prefetch_related('paradas')
    veiculos = Veiculo.objects.filter(ativo=True).order_by('modelo', 'placa')
    voltar = _endereco_de_volta(request, f"{reverse('painel_gestao_transporte')}?aba=programacoes")
    if request.method == 'POST':
        erro = None
        rota = rotas.filter(pk=request.POST.get('rota') or 0).first()
        veiculo = veiculos.filter(pk=request.POST.get('veiculo') or 0).first()
        motorista = Motorista.objects.filter(
            usuario__is_aprovado=True, usuario__is_active=True, deleted_at__isnull=True,
            pk=request.POST.get('motorista') or 0,
        ).first()
        if not (rota and veiculo and motorista):
            erro = 'Escolha o trajeto, o ônibus e o motorista.'
        else:
            try:
                dias = sorted({int(item) for item in request.POST.getlist('dias_semana')})
                duracao = int(request.POST.get('duracao_minutos', ''))
                horario = datetime.strptime(request.POST.get('horario_saida', ''), '%H:%M').time()
            except (TypeError, ValueError):
                erro = 'Confira o horário, a duração e os dias de operação.'
        if erro is None:
            programacao = ProgramacaoTransporte(
                rota=rota, veiculo=veiculo, motorista=motorista, turno=request.POST.get('turno', ''),
                horario_saida=horario, duracao_minutos=duracao, dias_semana=dias,
            )
            try:
                programacao.full_clean()
                with transaction.atomic():
                    Veiculo.objects.select_for_update().get(pk=veiculo.pk)
                    Motorista.objects.select_for_update().get(pk=motorista.pk)
                    validar_disponibilidade_programacao(programacao)
                    programacao.save()
            except ValidationError as falha:
                erro = ' '.join(falha.messages)
        if erro is None:
            messages.success(request, 'Programação cadastrada. As viagens serão geradas automaticamente.')
            return redirect(voltar)
        # O formulário volta preenchido: quem errou um campo não refaz os outros.
        messages.error(request, erro)

    rotas = list(rotas.order_by('nome', 'sentido', 'pk'))
    for rota in rotas:
        paradas = list(rota.paradas.all())
        rota.total_paradas = len(paradas)
        rota.inicio_trajeto = paradas[0].nome if paradas else ''
        rota.fim_trajeto = paradas[-1].nome if len(paradas) > 1 else ''
    veiculos = list(veiculos.prefetch_related(Prefetch(
        'motoristas_autorizados',
        queryset=Motorista.objects.filter(
            usuario__is_aprovado=True, usuario__is_active=True, deleted_at__isnull=True,
        ).select_related('usuario').order_by('usuario__first_name', 'usuario__last_name'),
        to_attr='motoristas_aptos',
    )))
    enviado = request.POST if request.method == 'POST' else {}
    return render(request, 'transporte/form_programacao.html', {
        'rotas': rotas,
        'veiculos': veiculos,
        'turnos': ProgramacaoTransporte.TURNOS,
        'dias_semana': [(valor, DIAS_CURTOS[valor], rotulo) for valor, rotulo in ProgramacaoTransporte.DIAS_SEMANA],
        'sentidos': SENTIDOS_FILTRO,
        'valores': {
            'rota': enviado.get('rota', ''), 'veiculo': enviado.get('veiculo', ''),
            'motorista': enviado.get('motorista', ''), 'turno': enviado.get('turno', ''),
            'horario_saida': enviado.get('horario_saida', ''), 'duracao_minutos': enviado.get('duracao_minutos', ''),
            'dias': [str(dia) for dia in (enviado.getlist('dias_semana') if enviado else [])],
        },
        'voltar': voltar,
    })


DIAS_CURTOS = ('Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom')
SENTIDOS_FILTRO = (('', 'Todos'), ('ida', 'Ida'), ('volta', 'Volta'))


def _resumo_programacoes(programacoes):
    """Dados para os cartões de escolha: dias curtos e onde o trajeto começa e termina."""
    for programacao in programacoes:
        paradas = list(programacao.rota.paradas.all())
        programacao.dias_curtos = [DIAS_CURTOS[dia] for dia in sorted(programacao.dias_semana)]
        programacao.inicio_trajeto = paradas[0].nome if paradas else ''
        programacao.fim_trajeto = paradas[-1].nome if len(paradas) > 1 else ''
    return programacoes


def _voltar_formulario_extra(request):
    """Mantém quem errou no formulário da viagem extra, com os dados já escolhidos."""
    campos = {
        k: request.POST.get(k, '') for k in ('programacao', 'data', 'substitui', 'horario_saida', 'motivo_extra', 'voltar')
        if request.POST.get(k)
    }
    base = reverse('viagem_extra_nova')
    return redirect(f'{base}?{urlencode(campos)}' if campos else base)


@login_required(login_url='login')
def nova_viagem_extra(request):
    """Página própria de cadastro de viagem extra (reposição ou imprevisto)."""
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    programacoes = _resumo_programacoes(list(ProgramacaoTransporte.objects.filter(
        ativa=True, veiculo__ativo=True,
    ).select_related('rota', 'veiculo', 'motorista__usuario').prefetch_related('rota__paradas').order_by(
        'rota__nome', 'horario_saida', 'pk',
    )))
    substitui = request.GET.get('substitui', '')
    viagem_substituida = None
    if substitui.isdigit():
        viagem_substituida = Viagem.objects.filter(
            pk=substitui, status=Viagem.STATUS_CANCELADA,
        ).select_related('programacao__rota', 'programacao__veiculo').first()
    programacao_id = request.GET.get('programacao', '')
    data = request.GET.get('data', '')
    if viagem_substituida:
        programacao_id = str(viagem_substituida.programacao_id)
        data = viagem_substituida.data.strftime('%Y-%m-%d')
    return render(request, 'transporte/form_viagem_extra.html', {
        'programacoes_ativas': programacoes,
        'programacao_escolhida': programacao_id,
        'data_escolhida': data,
        'viagem_substituida': viagem_substituida,
        'sentidos': SENTIDOS_FILTRO,
        'horario_escolhido': request.GET.get('horario_saida', ''),
        'motivo_escolhido': request.GET.get('motivo_extra', '')[:500],
        'hoje': timezone.localdate(),
        'voltar': _endereco_de_volta(request, f"{reverse('painel_gestao_transporte')}?aba=viagens"),
    })


@login_required(login_url='login')
def criar_viagem_extra(request):
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    if request.method != 'POST':
        return redirect('viagem_extra_nova')
    programacao = get_object_or_404(
        ProgramacaoTransporte.objects.select_related('rota', 'veiculo'),
        pk=request.POST.get('programacao'), ativa=True, veiculo__ativo=True,
    )
    try:
        texto_data = request.POST.get('data', '')
        formato_data = '%d/%m/%Y' if '/' in texto_data else '%Y-%m-%d'
        data_viagem = datetime.strptime(texto_data, formato_data).date()
        horario = datetime.strptime(request.POST.get('horario_saida', ''), '%H:%M').time()
    except (TypeError, ValueError):
        messages.error(request, 'Informe uma data e um horário válidos para a viagem extra.')
        return _voltar_formulario_extra(request)
    motivo = request.POST.get('motivo_extra', '').strip()
    if not motivo or len(motivo) > 500:
        messages.error(request, 'Informe o motivo da viagem extra, com até 500 caracteres.')
        return _voltar_formulario_extra(request)
    substituir_id = request.POST.get('substitui')
    substituir = None
    if substituir_id:
        substituir = get_object_or_404(
            Viagem, pk=substituir_id, programacao=programacao, data=data_viagem,
            status=Viagem.STATUS_CANCELADA,
        )
    viagem = Viagem(
        programacao=programacao,
        data=data_viagem,
        horario_saida=horario,
        extra=True,
        motivo_extra=motivo,
        substitui=substituir,
    )
    try:
        viagem.full_clean()
        with transaction.atomic():
            Veiculo.objects.select_for_update().get(pk=programacao.veiculo_id)
            Motorista.objects.select_for_update().get(pk=programacao.motorista_id)
            validar_conflito_viagem(programacao, data_viagem, horario)
            viagem.save()
    except ValidationError as erro:
        messages.error(request, ' '.join(erro.messages))
        return _voltar_formulario_extra(request)
    messages.success(request, 'Viagem extra cadastrada.')
    return redirect(_endereco_de_volta(request, f"{reverse('painel_gestao_transporte')}?aba=viagens"))


@login_required(login_url='login')
def cancelar_viagem(request, viagem_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    motivo = request.POST.get('motivo_cancelamento', '').strip()
    if not motivo or len(motivo) > 500:
        messages.error(request, 'Informe o motivo do cancelamento, com até 500 caracteres.')
        return _voltar_painel(request)
    with transaction.atomic():
        viagem = get_object_or_404(Viagem.objects.select_for_update(), pk=viagem_id)
        if viagem.status != Viagem.STATUS_PROGRAMADA:
            messages.error(request, 'Somente viagens ainda programadas podem ser canceladas.')
            return _voltar_painel(request)
        viagem.status = Viagem.STATUS_CANCELADA
        viagem.motivo_cancelamento = motivo
        viagem.save(update_fields=['status', 'motivo_cancelamento'])
    messages.success(request, 'Viagem cancelada e mantida no histórico.')
    return _voltar_painel(request)


@login_required(login_url='login')
def trocar_onibus_programacao(request, programacao_id):
    """Substitui o ônibus de uma programação, por exemplo quando o atual quebra."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    programacao = get_object_or_404(ProgramacaoTransporte, pk=programacao_id, ativa=True)
    novo = Veiculo.objects.filter(pk=request.POST.get('veiculo', '')).first() if request.POST.get('veiculo', '').isdigit() else None
    if not novo:
        messages.error(request, 'Escolha o ônibus que vai assumir a programação.')
        return _voltar_painel(request)
    try:
        resultado = trocar_veiculo_programacao(programacao, novo)
    except ValidationError as erro:
        messages.error(request, ' '.join(erro.messages))
        return _voltar_painel(request)
    texto = f'{novo.modelo} ({novo.placa}) assume a programação a partir da próxima viagem.'
    if resultado['alunos']:
        texto += f" {resultado['alunos']} aluno{'s' if resultado['alunos'] != 1 else ''} seguem vinculados sem mudanças."
    if resultado['motorista_autorizado']:
        texto += ' O motorista da programação foi autorizado neste ônibus.'
    messages.success(request, texto)
    return _voltar_painel(request)


@login_required(login_url='login')
def alterar_status_programacao(request, programacao_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    with transaction.atomic():
        programacao = get_object_or_404(
            ProgramacaoTransporte.objects.select_for_update(of=('self',)).select_related(
                'veiculo', 'motorista', 'rota',
            ),
            pk=programacao_id,
        )
        if programacao.ativa:
            if programacao.vinculos_alunos.filter(ativo=True).exists():
                messages.error(
                    request,
                    'Transfira ou remova os alunos vinculados antes de desativar a programação.',
                )
                return _voltar_painel(request)
            programacao.ativa = False
            programacao.save(update_fields=['ativa'])
            Viagem.objects.filter(
                programacao=programacao,
                data__gte=timezone.localdate(),
                status=Viagem.STATUS_PROGRAMADA,
            ).update(
                status=Viagem.STATUS_CANCELADA,
                motivo_cancelamento='Programação desativada pela instituição.',
            )
            messages.success(request, 'Programação desativada; viagens futuras foram canceladas.')
        else:
            try:
                programacao.full_clean()
                Veiculo.objects.select_for_update().get(pk=programacao.veiculo_id)
                Motorista.objects.select_for_update().get(pk=programacao.motorista_id)
                validar_disponibilidade_programacao(programacao)
            except ValidationError as erro:
                messages.error(request, ' '.join(erro.messages))
                return _voltar_painel(request)
            programacao.ativa = True
            programacao.save(update_fields=['ativa'])
            messages.success(request, 'Programação reativada.')
    return _voltar_painel(request)


@login_required(login_url='login')
def alterar_status_rota_planejada(request, rota_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    with transaction.atomic():
        rota = get_object_or_404(
            RotaPlanejada.objects.select_for_update(),
            pk=rota_id,
        )
        if rota.ativa:
            programacoes_ativas = ProgramacaoTransporte.objects.select_for_update().filter(
                rota=rota, ativa=True,
            )
            if programacoes_ativas.filter(vinculos_alunos__ativo=True).exists():
                messages.error(
                    request,
                    'Transfira ou remova os alunos vinculados antes de desativar o trajeto.',
                )
                return _voltar_painel(request)
            agora = timezone.localdate()
            ids_programacoes = list(programacoes_ativas.values_list('pk', flat=True))
            programacoes_ativas.update(ativa=False)
            Viagem.objects.filter(
                programacao_id__in=ids_programacoes,
                data__gte=agora,
                status=Viagem.STATUS_PROGRAMADA,
            ).update(
                status=Viagem.STATUS_CANCELADA,
                motivo_cancelamento='Trajeto desativado pela instituição.',
            )
            rota.ativa = False
            rota.save(update_fields=['ativa'])
            messages.success(request, 'Trajeto desativado e viagens futuras canceladas.')
        else:
            rota.ativa = True
            rota.save(update_fields=['ativa'])
            messages.success(request, 'Trajeto reativado. Reative também as programações desejadas.')
    return _voltar_painel(request)


@login_required(login_url='login')
def justificar_ocorrencia_transporte(request, ocorrencia_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not hasattr(request.user, 'motorista') or not request.user.is_aprovado:
        return JsonResponse({'erro': 'Apenas o motorista da programação pode justificar a ocorrência.'}, status=403)
    justificativa = request.POST.get('justificativa', '').strip()
    if not justificativa or len(justificativa) > 500:
        return JsonResponse({'erro': 'Informe uma justificativa de até 500 caracteres.'}, status=400)
    with transaction.atomic():
        ocorrencia = OcorrenciaTransporte.objects.select_for_update(of=('self',)).filter(
            Q(viagem__motorista=request.user.motorista)
            | Q(viagem__motorista__isnull=True, viagem__programacao__motorista=request.user.motorista),
            pk=ocorrencia_id,
        ).first()
        if not ocorrencia:
            return JsonResponse({'erro': 'Ocorrência não encontrada.'}, status=404)
        if ocorrencia.justificativa:
            return JsonResponse({'erro': 'Esta ocorrência já foi justificada.'}, status=409)
        ocorrencia.justificativa = justificativa
        ocorrencia.justificada_por = request.user.motorista
        ocorrencia.justificada_em = timezone.now()
        ocorrencia.save(update_fields=['justificativa', 'justificada_por', 'justificada_em'])
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': True})
    messages.success(request, 'Justificativa registrada para a instituição.')
    return redirect('home')


# Respostas prontas que o motorista pode tocar e ajustar, em vez de digitar tudo no celular.
SUGESTOES_JUSTIFICATIVA = {
    OcorrenciaTransporte.TIPO_DESVIO: (
        'Obra na via; usei a rua paralela.',
        'Trânsito parado por acidente; desviei pelo caminho mais seguro.',
        'Rua alagada; voltei ao trajeto logo depois.',
    ),
    OcorrenciaTransporte.TIPO_EMBARQUE_DIVERGENTE: (
        'O ponto estava interditado; o aluno embarcou no ponto seguinte.',
        'O responsável pediu o embarque em outro ponto.',
        'Parei antes do ponto por falta de espaço na baia.',
    ),
    OcorrenciaTransporte.TIPO_DESEMBARQUE_DIVERGENTE: (
        'O responsável pediu que o aluno descesse em outro ponto.',
        'O ponto estava interditado; o aluno desceu no seguinte.',
    ),
    OcorrenciaTransporte.TIPO_SEM_RESERVA: (
        'O aluno perdeu o ônibus da linha dele e a escola autorizou o embarque.',
        'O responsável pediu que o aluno voltasse nesta linha hoje.',
        'A linha reservada atrasou; o aluno embarcou com aviso à escola.',
    ),
}
ICONES_OCORRENCIA = {
    OcorrenciaTransporte.TIPO_ENCERRADA_FORA: 'flag',
    OcorrenciaTransporte.TIPO_DESVIO: 'route',
    OcorrenciaTransporte.TIPO_EMBARQUE_DIVERGENTE: 'user-plus',
    OcorrenciaTransporte.TIPO_DESEMBARQUE_DIVERGENTE: 'user-minus',
    OcorrenciaTransporte.TIPO_SEM_RESERVA: 'ticket',
}


def _cartao_de_ocorrencia(ocorrencia, rotas):
    viagem = ocorrencia.viagem
    rota = rotas.get(viagem.pk)
    linha = viagem.programacao.rota if viagem.programacao_id else None
    veiculo = viagem.veiculo_efetivo
    detalhes = []
    if ocorrencia.tipo in OcorrenciaTransporte.TIPOS_PONTO:
        detalhes += [
            ('Ponto previsto', ocorrencia.parada_prevista.nome if ocorrencia.parada_prevista_id else 'Não informado'),
            ('Ponto registrado', ocorrencia.parada_detectada.nome if ocorrencia.parada_detectada_id else 'Não informado'),
        ]
    elif ocorrencia.tipo == OcorrenciaTransporte.TIPO_SEM_RESERVA:
        reservada = ocorrencia.viagem_reservada
        if reservada and reservada.programacao_id:
            detalhes.append(('Reserva do aluno', (
                f'{reservada.programacao.rota.nome} · saída {reservada.horario_saida:%H:%M}'
            )))
        else:
            detalhes.append(('Reserva do aluno', 'Sem reserva em outra viagem neste dia'))
        if ocorrencia.parada_detectada_id:
            detalhes.append(('Embarcou em', ocorrencia.parada_detectada.nome))
    else:
        detalhes.append(('O que houve', 'O ônibus saiu do trajeto previsto por alguns minutos.'))
    return {
        'id': ocorrencia.pk,
        'viagem_id': viagem.pk,
        'data': viagem.data,
        'tipo': ocorrencia.get_tipo_display(),
        'icone': ICONES_OCORRENCIA.get(ocorrencia.tipo, 'alert'),
        'aluno': ocorrencia.aluno.nome if ocorrencia.aluno_id else '',
        'aluno_foto': url_miniatura(ocorrencia.aluno.foto_perfil) if ocorrencia.aluno_id else '',
        'quando': timezone.localtime(ocorrencia.criada_em),
        'viagem': f'Viagem #{rota.pk}' if rota else f'Viagem de {viagem.data:%d/%m}',
        'linha': linha.nome if linha else '',
        'sentido': linha.get_sentido_display() if linha else '',
        'placa': veiculo.placa if veiculo else '',
        'em_andamento': bool(rota and rota.ativa),
        'detalhes': detalhes,
        'sugestoes': SUGESTOES_JUSTIFICATIVA.get(ocorrencia.tipo, ()),
        'justificativa': ocorrencia.justificativa,
        'justificada_em': timezone.localtime(ocorrencia.justificada_em) if ocorrencia.justificada_em else None,
    }


@login_required(login_url='login')
def ocorrencias_motorista(request):
    """Ocorrências das viagens do motorista: as que aguardam a justificativa dele e as já justificadas."""
    if not hasattr(request.user, 'motorista') or not request.user.is_aprovado:
        messages.error(request, 'Esta tela é do motorista.')
        return redirect('home')
    from usuarios.notificacoes import ocorrencias_do_motorista
    base = ocorrencias_do_motorista(request.user.motorista).select_related(
        'aluno', 'parada_prevista', 'parada_detectada', 'viagem__programacao__rota',
        'viagem__programacao__veiculo', 'viagem__veiculo', 'viagem_reservada__programacao__rota',
    )
    pendentes = list(base.filter(justificativa='').order_by('-criada_em', '-pk'))
    justificadas = list(base.exclude(justificativa='').filter(
        justificada_em__gte=timezone.now() - timedelta(days=30),
    ).order_by('-justificada_em', '-pk')[:30])
    rotas = {
        rota.viagem_id: rota for rota in Rota.objects.filter(
            viagem_id__in={item.viagem_id for item in pendentes + justificadas},
        ).only('pk', 'viagem_id', 'ativa')
    }
    foco = request.GET.get('foco', '')
    foco = int(foco) if foco.isdigit() else None
    viagem_foco = request.GET.get('viagem', '')
    viagem_foco = int(viagem_foco) if viagem_foco.isdigit() else None
    aba = 'justificadas' if foco and any(item.pk == foco for item in justificadas) else 'pendentes'
    return render(request, 'transporte/ocorrencias_motorista.html', {
        'grupos_pendentes': _ocorrencias_por_viagem([_cartao_de_ocorrencia(item, rotas) for item in pendentes], viagem_foco),
        'grupos_justificadas': _ocorrencias_por_viagem([_cartao_de_ocorrencia(item, rotas) for item in justificadas]),
        'total_pendentes': len(pendentes),
        'total_justificadas': len(justificadas),
        'foco': foco,
        'viagem_foco': viagem_foco,
        'aba': aba,
    })


def _ocorrencias_por_viagem(cartoes, viagem_foco=None):
    """Junta as ocorrências de cada viagem; a viagem recém-encerrada vem primeiro."""
    grupos = {}
    for cartao in cartoes:
        grupo = grupos.setdefault(cartao['viagem_id'], {
            'viagem_id': cartao['viagem_id'], 'viagem': cartao['viagem'], 'data': cartao['data'],
            'linha': cartao['linha'], 'sentido': cartao['sentido'], 'placa': cartao['placa'],
            'em_andamento': cartao['em_andamento'], 'itens': [],
        })
        grupo['itens'].append(cartao)
    return sorted(grupos.values(), key=lambda grupo: grupo['viagem_id'] != viagem_foco)


@login_required(login_url='login')
def marcar_ocorrencia_transporte_vista(request, ocorrencia_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return JsonResponse({'erro': 'Acesso permitido apenas à instituição.'}, status=403)
    atualizada = OcorrenciaTransporte.objects.filter(
        pk=ocorrencia_id, alerta_instituicao=True,
    ).update(instituicao_vista=True)
    if not atualizada:
        return JsonResponse({'erro': 'Alerta não encontrado.'}, status=404)
    return JsonResponse({'ok': True})


@login_required(login_url='login')
def marcar_ocorrencias_transporte_vistas(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not (hasattr(request.user, 'instituicao') or request.user.is_superuser):
        return redirect('home')
    # Só as que o painel mostra como pendentes; as mais antigas continuam como estão.
    total = _ocorrencias_recentes(timezone.localdate()).filter(
        alerta_instituicao=True, instituicao_vista=False,
    ).update(instituicao_vista=True)
    if total:
        messages.success(
            request, f'{total} ocorrência{"s" if total != 1 else ""} marcada{"s" if total != 1 else ""} como vista{"s" if total != 1 else ""}.',
        )
    else:
        messages.info(request, 'Não havia ocorrências pendentes.')
    return _voltar_painel(request)


