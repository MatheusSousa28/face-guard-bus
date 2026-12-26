"""Dados fictícios dos testes. Tudo é inventado; cada suíte altera só as contas que são dela."""

import json
from datetime import date, time, timedelta

from django.core.files.base import ContentFile
from django.utils import timezone
from io import BytesIO
from PIL import Image

from alunos.models import Aluno, TermoConsentimento
from alunos.testes_apoio import criar_termo, preencher_instituicao
from rosto_ficticio import vetor
from transporte.models import (
    LocalEscola, ParadaRota, ProgramacaoTransporte, RotaPlanejada, Veiculo, VinculoTransporte,
)
from usuarios.models import Instituicao, Motorista, Responsavel, Usuario
from usuarios.privacidade import registrar_ciencia

SENHA = 'SenhaForte123!'
ESCOLA = (-15.7939, -47.8828)
PARADAS = (('Ponto da Asa Norte', -15.7600, -47.8800), ('Ponto do Parque', -15.7760, -47.8815), ('Escola Horizonte', *ESCOLA))
TODOS_OS_DIAS = list(range(7))


def cpf(numero):
    base = f'{numero:09d}'
    for tamanho in (9, 10):
        base += str(sum(int(d) * (tamanho + 1 - i) for i, d in enumerate(base)) * 10 % 11 % 10)
    return base


def imagem(cor, tamanho=(240, 240)):
    saida = BytesIO()
    Image.new('RGB', tamanho, cor).save(saida, 'PNG')
    return saida.getvalue()


def conta(nome, sobrenome, email, aprovado=True):
    usuario = Usuario.objects.create_user(
        username=email, email=email, password=SENHA, first_name=nome, last_name=sobrenome, is_aprovado=aprovado,
    )
    registrar_ciencia(usuario)
    return usuario


def familia(numero, nome, email, aprovado=True):
    responsavel = Responsavel(usuario=conta(nome, 'Ferreira', email, aprovado), cpf=cpf(numero))
    responsavel.foto_perfil.save('foto.png', ContentFile(imagem('#1d4ed8')), save=False)
    responsavel.save()
    return responsavel


def motorista(numero, nome, email):
    return Motorista.objects.create(usuario=conta(nome, 'Costa', email), cpf=cpf(numero))


def aluno(nome, responsavel, rosto=None, aprovado=True):
    novo = Aluno(
        nome=nome, responsavel=responsavel, data_nascimento=date(2016, 5, 10), turno_estudo='manha',
        is_aprovado=aprovado, termo_consentimento=True, dados_faciais=json.dumps(vetor(rosto).tolist()) if rosto else None,
    )
    novo.foto_perfil.save('foto.png', ContentFile(imagem('#0f766e')), save=False)
    novo.save()
    situacao = TermoConsentimento.ASSINADO if aprovado else TermoConsentimento.ENVIADO
    novo.termo = criar_termo(responsavel, aluno=novo, situacao=situacao, nascimento=novo.data_nascimento)
    return novo


def linha(nome, sentido, quem, placa, horarios, dias=TODOS_OS_DIAS, turno='manha'):
    rota = RotaPlanejada.objects.create(nome=nome, sentido=sentido)
    pontos = PARADAS if sentido == RotaPlanejada.SENTIDO_IDA else PARADAS[::-1]
    rota.trajeto = [[latitude, longitude] for _, latitude, longitude in pontos]
    rota.save()
    for ordem, (ponto, latitude, longitude) in enumerate(pontos, 1):
        ParadaRota.objects.create(rota=rota, nome=ponto, ordem=ordem, latitude=latitude, longitude=longitude)
    veiculo = Veiculo.objects.create(modelo='Micro-ônibus', capacidade=20, placa=placa, cor='Amarelo')
    veiculo.motoristas_autorizados.add(quem)
    return [ProgramacaoTransporte.objects.create(
        veiculo=veiculo, rota=rota, motorista=quem, turno=turno, horario_saida=horario, duracao_minutos=30, dias_semana=dias,
    ) for horario in horarios]


def reservar(crianca, programacao):
    paradas = list(programacao.rota.paradas.order_by('ordem'))
    for dia in TODOS_OS_DIAS:
        VinculoTransporte.objects.create(
            aluno=crianca, programacao=programacao, dia_semana=dia, ponto_embarque=paradas[0], ponto_desembarque=paradas[-1],
        )


def tudo(pasta):
    preencher_instituicao()
    LocalEscola.objects.update_or_create(pk=1, defaults={
        'nome': 'Escola Horizonte', 'latitude': ESCOLA[0], 'longitude': ESCOLA[1],
    })
    Instituicao.objects.create(usuario=conta('Escola', 'Horizonte', 'escola@teste.local'))

    ana, outra = familia(100000001, 'Helena', 'familia@teste.local'), familia(100000002, 'Marcos', 'outra.familia@teste.local')
    familia(100000003, 'Paulo', 'cadastro@teste.local')
    cancela = familia(100000004, 'Rita', 'cancela@teste.local')
    familia(100000005, 'Nadia', 'pendente@teste.local', aprovado=False)
    familia(100000006, 'Bento', 'recusada@teste.local', aprovado=False)
    familia(100000007, 'Igor', 'bloqueio@teste.local')
    familia(100000008, 'Sonia', 'perfil@teste.local')
    revoga = familia(100000009, 'Vera', 'revoga@teste.local')

    da_viagem = motorista(200000001, 'Jorge', 'motorista@teste.local')
    parado = motorista(200000002, 'Lucia', 'parada@teste.local')

    # Linhas de sempre, para o cadastro ter ida e volta à escolha.
    ida, = linha('Linha Norte ida', 'ida', parado, 'TST1A01', [time(6, 30)])
    volta, = linha('Linha Norte volta', 'volta', parado, 'TST1A02', [time(12, 15)])
    # Sai agora: é a que o motorista inicia no teste da viagem.
    agora = timezone.localtime()
    saida = max(agora - timedelta(minutes=1), agora.replace(hour=0, minute=0, second=0, microsecond=0))
    da_hora, = linha('Linha do teste', 'ida', da_viagem, 'TST2B01', [saida.time().replace(second=0, microsecond=0)])

    crianca = aluno('Ana Ferreira', ana, rosto=10)
    reservar(crianca, da_hora)
    irmao = aluno('Bruno Ferreira', ana)
    reservar(irmao, ida)
    reservar(irmao, volta)
    sem_reserva = aluno('Carla Souza', outra, rosto=12)
    pendente = aluno('Diego Pendente', cancela, aprovado=False)
    revogado = aluno('Elisa Ferreira', revoga, rosto=11)
    for numero in range(12):  # telas com bastante conteúdo
        aluno(f'Aluno Lista {chr(65 + numero)}', outra)

    (pasta / 'foto.png').write_bytes(imagem('#2563eb'))
    (pasta / 'falsa.png').write_bytes(b'<script>alert(1)</script>')
    (pasta / 'falso.pdf').write_bytes(b'isto nao e um PDF')
    (pasta / 'grande.png').write_bytes(imagem('#2563eb') + b'0' * (4 * 1024 * 1024))
    (pasta / 'dados.json').write_text(json.dumps({
        'senha': SENHA,
        'cpfLivre': cpf(300000001), 'cpfNovo': cpf(300000002), 'cpfUsado': ana.cpf,
        'alunos': {'ana': crianca.pk, 'carla': sem_reserva.pk, 'pendente': pendente.pk, 'revogado': revogado.pk, 'bruno': irmao.pk},
        'termos': {'ana': crianca.termo.pk, 'carla': sem_reserva.termo.pk, 'pendente': pendente.termo.pk, 'revogado': revogado.termo.pk},
        'programacoes': {'ida': ida.pk, 'volta': volta.pk, 'viagem': da_hora.pk},
        'rotas': {'ida': ida.rota_id}, 'veiculos': {'ida': ida.veiculo_id},
        'responsaveis': {'familia': ana.pk, 'pendente': Responsavel.objects.get(usuario__email='pendente@teste.local').pk},
        'motoristas': {'parado': parado.pk},
    }))
