"""Populates a fictional, repeatable school-transport scenario for demos."""

import json
import random
import urllib.error
import urllib.request
from io import BytesIO
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.core.files.storage import default_storage
from django.utils import timezone
from PIL import Image, ImageDraw

from alunos.models import Aluno
from monitoramento.models import Evento
from transporte.models import (
    Localizacao, ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada,
    Veiculo, Viagem, VinculoTransporte,
)
from usuarios.models import Instituicao, Motorista, Responsavel, Usuario


NOMES = (
    'Alice', 'Arthur', 'Beatriz', 'Bernardo', 'Bianca', 'Bruno', 'Caio',
    'Camila', 'Cecília', 'Daniel', 'Davi', 'Eduarda', 'Elisa', 'Enzo',
    'Esther', 'Felipe', 'Fernando', 'Gabriela', 'Giovana', 'Gustavo',
    'Heitor', 'Helena', 'Heloísa', 'Isabel', 'João', 'Laura', 'Lívia',
    'Lucas', 'Luiza', 'Manuela', 'Mariana', 'Mateus', 'Miguel', 'Nina',
    'Olívia', 'Pedro', 'Rafael', 'Samuel', 'Sofia', 'Theo', 'Valentina',
)
SOBRENOMES = (
    'Almeida', 'Alves', 'Barbosa', 'Barros', 'Batista', 'Campos', 'Cardoso',
    'Carvalho', 'Castro', 'Costa', 'Dias', 'Duarte', 'Fernandes', 'Ferreira',
    'Gomes', 'Lima', 'Lopes', 'Martins', 'Mendes', 'Moreira', 'Nascimento',
    'Oliveira', 'Pereira', 'Ramos', 'Rezende', 'Ribeiro', 'Rocha', 'Santos',
    'Silva', 'Souza', 'Teixeira', 'Vieira',
)
CORES = ('#2563eb', '#7c3aed', '#db2777', '#d97706', '#059669', '#0891b2')
CENTRO = (-15.7939, -47.8828)  # Plano Piloto, Brasília
DESTINOS = (
    (-15.7801, -47.9295), (-15.7650, -47.9100), (-15.8170, -47.9210),
    (-15.7350, -47.8990), (-15.8460, -47.9300), (-15.7100, -47.8820),
    (-15.8700, -47.9550), (-15.7650, -47.9700), (-15.8300, -47.8750),
    (-15.6900, -47.9200),
)


def _png_avatar(seed, adult=False, vehicle=False):
    rng = random.Random(seed)
    size = (240, 140) if vehicle else (160, 160)
    image = Image.new(
        'RGB', size,
        rng.choice(('#dbeafe', '#fce7f3', '#dcfce7', '#fef3c7', '#ede9fe')),
    )
    draw = ImageDraw.Draw(image)
    if vehicle:
        draw.rounded_rectangle((22, 28, 211, 111), radius=16, fill='#2563eb')
        draw.rectangle((38, 39, 95, 71), fill='#bfdbfe')
        draw.rectangle((103, 39, 157, 71), fill='#bfdbfe')
        draw.rectangle((165, 39, 196, 71), fill='#bfdbfe')
        draw.rectangle((29, 79, 207, 95), fill='#facc15')
        draw.ellipse((48, 95, 84, 131), fill='#1e293b')
        draw.ellipse((151, 95, 187, 131), fill='#1e293b')
        draw.ellipse((59, 106, 73, 120), fill='#cbd5e1')
        draw.ellipse((162, 106, 176, 120), fill='#cbd5e1')
    else:
        skin = rng.choice(('#f2c6a0', '#d89b72', '#8d5b43', '#f5d2b1'))
        hair = rng.choice(('#38251e', '#211b18', '#6b3f2a', '#171717'))
        shirt = rng.choice(CORES)
        draw.ellipse((25, 99, 135, 192), fill=shirt)
        draw.ellipse((42, 18, 118, 111), fill=hair)
        draw.ellipse((48, 28, 112, 119), fill=skin)
        draw.pieslice((43, 15, 119, 97), 180, 360, fill=hair)
        draw.ellipse((66, 67, 72, 73), fill='#30231d')
        draw.ellipse((89, 67, 95, 73), fill='#30231d')
        draw.arc((68, 75, 94, 96), 10, 170, fill='#9a4d4d', width=3)
    output = BytesIO()
    image.save(output, format='PNG', optimize=True)
    return output.getvalue()


def _osrm_route(start, end):
    coords = f'{start[1]},{start[0]};{end[1]},{end[0]}'
    url = (
        'https://routing.openstreetmap.de/routed-car/route/v1/driving/'
        f'{coords}?overview=full&geometries=geojson&steps=false'
    )
    request = urllib.request.Request(
        url, headers={'User-Agent': 'FaceGuardBusDemo/1.0 (fictional seed data)'},
    )
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            result = json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise CommandError(f'Não foi possível obter rota rodoviária no OSRM: {exc}') from exc
    if result.get('code') != 'Ok' or not result.get('routes'):
        raise CommandError(f'OSRM não encontrou rota para {start} até {end}.')
    return [[lat, lon] for lon, lat in result['routes'][0]['geometry']['coordinates']]


class Command(BaseCommand):
    help = 'Cria um cenário fictício robusto para demonstração da gestão de transporte.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--confirmar-dados-ficticios', action='store_true',
            help='Confirma a criação de 46 responsáveis, 100 alunos e dados operacionais.',
        )
        parser.add_argument(
            '--permitir-banco-compartilhado', action='store_true',
            help='Permite a carga quando SUPABASE_URL estiver configurada.',
        )
        parser.add_argument(
            '--pular-se-ja-carregado', action='store_true',
            help='Não refaz a carga se a conta institucional fictícia já existir.',
        )

    def handle(self, *args, **options):
        if not options['confirmar_dados_ficticios']:
            raise CommandError('Use --confirmar-dados-ficticios para confirmar a carga fictícia.')
        if settings.SUPABASE_URL and not options['permitir_banco_compartilhado']:
            raise CommandError(
                'SUPABASE_URL está configurada. Use --permitir-banco-compartilhado '
                'somente no banco de demonstração correto.'
            )
        if options['pular_se_ja_carregado'] and Usuario.objects.filter(
            email='instituicao.001@example.test',
        ).exists():
            self.stdout.write('O cenário fictício já está carregado; nenhuma alteração feita.')
            return
        self.seed_asset_paths = set()
        self.stdout.write('Obtendo geometrias rodoviárias reais do OpenStreetMap/OSRM...')
        geometrias = []
        for destino in DESTINOS:
            ida = _osrm_route(destino, CENTRO)
            geometrias.append((ida, list(reversed(ida))))
        with transaction.atomic():
            self._populate(geometrias)

    def _populate(self, geometrias):
        instituicao_user = self._user('instituicao', 1, 'Marina', 'Andrade')
        instituicao, _ = Instituicao.objects.get_or_create(usuario=instituicao_user)
        self._avatar(instituicao, 'foto_perfil', 900, True)

        responsaveis = []
        for index in range(46):
            first, last = self._name(index)
            user = self._user('responsavel', index + 1, first, last)
            responsavel, _ = Responsavel.objects.get_or_create(
                usuario=user,
                defaults={'cpf': f'{70000000000 + index:011d}'},
            )
            self._avatar(responsavel, 'foto_perfil', index, True)
            responsaveis.append(responsavel)

        alunos = []
        for index in range(100):
            first, last = self._name(index + 46)
            responsavel = responsaveis[index % len(responsaveis)]
            nome = f'{first} {last}'
            aluno, _ = Aluno.objects.get_or_create(
                nome=nome, responsavel=responsavel,
                defaults={
                    'data_nascimento': date(2013 + index % 8, 1 + index % 12, 1 + index % 27),
                    'turno_estudo': 'integral_manha_tarde',
                    'dados_faciais': '[]', 'is_aprovado': True,
                    'termo_consentimento': True,
                },
            )
            aluno.is_aprovado = True
            aluno.termo_consentimento = True
            aluno.save(update_fields=['is_aprovado', 'termo_consentimento'])
            self._avatar(aluno, 'foto_perfil', index, False)
            alunos.append(aluno)

        veiculos, motoristas, programacoes = [], [], []
        for index in range(10):
            first, last = self._name(index + 140)
            user = self._user('motorista', index + 1, first, last)
            motorista, _ = Motorista.objects.get_or_create(
                usuario=user, defaults={'cpf': f'{80000000000 + index:011d}'},
            )
            self._avatar(motorista, 'foto_perfil', index + 60, True)
            motoristas.append(motorista)
            placa = f'ABC{index + 1}D{index + 1:02d}'
            veiculo, _ = Veiculo.objects.get_or_create(
                placa=placa,
                defaults={
                    'modelo': ('Marcopolo Senior', 'Mercedes-Benz Sprinter',
                               'Volkswagen 9.160')[index % 3],
                    'capacidade': 22, 'cor': ('Branca', 'Prata', 'Azul')[index % 3],
                    'ativo': True,
                },
            )
            veiculo.motoristas_autorizados.add(motorista)
            subset = [alunos[j] for j in range(index * 10, (index + 1) * 10)]
            veiculo.alunos_autorizados.add(*subset)
            self._avatar(veiculo, 'foto', index, False, vehicle=True)
            veiculos.append(veiculo)

            for direction, geo, hour, shift in (
                ('ida', geometrias[index][0], time(7, 0), 'manha'),
                ('volta', geometrias[index][1], time(13, 0), 'tarde'),
            ):
                rota, _ = RotaPlanejada.objects.get_or_create(
                    nome=f'Circuito {index + 1:02d} {direction}',
                    sentido=direction,
                )
                rota.trajeto = geo
                rota.ativa = True
                rota.save(update_fields=['trajeto', 'ativa'])
                points = (geo[0], geo[len(geo) // 2], geo[-1])
                for stop_index, (lat, lon) in enumerate(points, 1):
                    ParadaRota.objects.update_or_create(
                        rota=rota, ordem=stop_index,
                        defaults={
                            'nome': f'Ponto {stop_index}',
                            'latitude': Decimal(str(lat)),
                            'longitude': Decimal(str(lon)),
                        },
                    )
                programacao, _ = ProgramacaoTransporte.objects.update_or_create(
                    veiculo=veiculo, rota=rota, motorista=motorista,
                    defaults={
                        'turno': shift, 'horario_saida': hour,
                        'duracao_minutos': 90, 'dias_semana': [0, 1, 2, 3, 4],
                        'ativa': True,
                    },
                )
                programacoes.append(programacao)
                for weekday in range(5):
                    for stop_number, student in enumerate(subset[:5]):
                        VinculoTransporte.objects.update_or_create(
                            aluno=student, programacao=programacao, dia_semana=weekday,
                            defaults={
                                'ponto_embarque': rota.paradas.get(ordem=1),
                                'ponto_desembarque': rota.paradas.get(ordem=3),
                                'ativo': True,
                            },
                        )

        self._populate_trips(programacoes, veiculos, motoristas, alunos)
        self.stdout.write(self.style.SUCCESS(
            'Cenário pronto: 46 responsáveis, 100 alunos, 10 motoristas, 10 ônibus, '
            '20 programações com traçados OSRM, 50 viagens concluídas, '
            '10 em andamento e 3 com revisão pendente.'
        ))

    def _populate_trips(self, programacoes, veiculos, motoristas, alunos):
        from monitoramento.models import OcorrenciaTransporte

        today = timezone.localdate()
        weekdays = [today - timedelta(days=offset) for offset in range(1, 100)
                    if (today - timedelta(days=offset)).weekday() < 5]
        regular = programacoes
        executions = []
        for index in range(63):
            programacao = regular[index % len(regular)]
            day = weekdays[index // len(regular)] if index < 50 else today
            if day.weekday() not in programacao.dias_semana:
                day = day - timedelta(days=(day.weekday() - 4) % 7)
            running = 50 <= index
            review = 60 <= index
            status = Viagem.STATUS_EM_ANDAMENTO if running else Viagem.STATUS_CONCLUIDA
            trip, _ = Viagem.objects.update_or_create(
                programacao=programacao, data=day, extra=False,
                defaults={
                    'horario_saida': programacao.horario_saida,
                    'status': status,
                    'motivo_cancelamento': '',
                },
            )
            running = 50 <= index
            review = index >= 60
            start = (
                timezone.now() - timedelta(minutes=22 + index % 9)
                if running else
                timezone.make_aware(datetime.combine(day, programacao.horario_saida))
            )
            execution, _ = Rota.objects.update_or_create(
                viagem=trip,
                defaults={
                    'veiculo': programacao.veiculo,
                    'motorista': programacao.motorista,
                    'inicio': start, 'fim': None if running else start + timedelta(minutes=54),
                    'ativa': running, 'interrompida': review,
                    'interrompida_em': timezone.now() - timedelta(minutes=18) if review else None,
                    'instituicao_notificacao_vista': False,
                    'instituicao_ciente_encerramento': False,
                },
            )
            executions.append((trip, execution, programacao, review))

        for index, (trip, execution, programacao, review) in enumerate(executions):
            route_points = programacao.rota.trajeto
            if not route_points:
                continue
            if trip.status == Viagem.STATUS_EM_ANDAMENTO:
                progress = 0.68 if review else 0.52
                visible_points = route_points[:max(2, int(len(route_points) * progress))]
            else:
                visible_points = route_points
            step = max(1, len(visible_points) // 12)
            for point_index in range(0, len(visible_points), step):
                lat, lon = visible_points[point_index]
                duration = max(1, (timezone.now() - execution.inicio).total_seconds()) if trip.status == Viagem.STATUS_EM_ANDAMENTO else 54 * 60
                timestamp = execution.inicio + timedelta(seconds=duration * point_index / max(1, len(visible_points) - 1))
                location, _ = Localizacao.objects.get_or_create(
                    rota=execution, latitude=lat, longitude=lon,
                    defaults={'timestamp': timestamp},
                )
                Localizacao.objects.filter(pk=location.pk).update(timestamp=timestamp)
            student_links = list(
                VinculoTransporte.objects.filter(
                    programacao=programacao, dia_semana=trip.data.weekday(), ativo=True,
                ).select_related('aluno', 'ponto_embarque', 'ponto_desembarque')[:5]
            )
            for student_index, student_link in enumerate(student_links):
                event_specs = [('embarque', student_link.ponto_embarque, 8 + student_index)]
                if trip.status == Viagem.STATUS_CONCLUIDA:
                    event_specs.append(('desembarque', student_link.ponto_desembarque, 42 + student_index))
                elif student_index < 3:
                    event_specs[0] = ('embarque', student_link.ponto_embarque, min(18, 8 + student_index))
                for kind, stop, minute in event_specs:
                    event, _ = Evento.objects.get_or_create(
                        rota=execution, viagem=trip, aluno=student_link.aluno,
                        tipo=kind, defaults={'autorizado': True},
                    )
                    event_time = execution.inicio + timedelta(minutes=minute)
                    Evento.objects.filter(pk=event.pk).update(
                        data_hora=event_time,
                        autorizado=True, parada_prevista=stop,
                        parada_detectada=stop, latitude_detectada=stop.latitude,
                        longitude_detectada=stop.longitude,
                    )
                    location, _ = Localizacao.objects.get_or_create(
                        rota=execution, latitude=stop.latitude, longitude=stop.longitude,
                        timestamp=event_time,
                    )
                    if location.timestamp != event_time:
                        Localizacao.objects.filter(pk=location.pk).update(timestamp=event_time)
            if review:
                center_index = max(1, int(len(visible_points) * 0.75))
                lat, lon = visible_points[min(center_index, len(visible_points) - 1)]
                for gps_index in range(3):
                    off_lat = lat + 0.004
                    off_lon = lon + gps_index * 0.00001
                    timestamp = timezone.now() - timedelta(seconds=30 - gps_index * 15)
                    location, _ = Localizacao.objects.get_or_create(
                        rota=execution,
                        latitude=Decimal(str(round(off_lat, 6))),
                        longitude=Decimal(str(round(off_lon, 6))),
                        defaults={'timestamp': timestamp},
                    )
                    Localizacao.objects.filter(pk=location.pk).update(timestamp=timestamp)
                OcorrenciaTransporte.objects.get_or_create(
                    viagem=trip,
                    tipo=OcorrenciaTransporte.TIPO_DESVIO,
                    defaults={
                        'latitude': round(lat + 0.004, 6),
                        'longitude': round(lon + 0.00002, 6),
                        'alerta_instituicao': True,
                    },
                )

    @staticmethod
    def _name(index):
        rng = random.Random(20261210 + index)
        return rng.choice(NOMES), rng.choice(SOBRENOMES)

    @staticmethod
    def _user(role, index, first, last):
        email = f'{role}.{index:03d}@example.test'
        user, _ = Usuario.objects.get_or_create(
            email=email,
            defaults={'username': email, 'first_name': first, 'last_name': last,
                      'is_aprovado': True, 'is_active': True},
        )
        user.username = email
        user.first_name = first
        user.last_name = last
        user.is_aprovado = True
        user.is_active = True
        user.set_password('CenarioEscolar2026!')
        user.save(update_fields=[
            'username', 'first_name', 'last_name', 'is_aprovado',
            'is_active', 'password',
        ])
        return user

    def _avatar(self, instance, field_name, seed, adult, vehicle=False):
        field = getattr(instance, field_name)
        if field:
            return
        folder = 'seed_cenario/onibus' if vehicle else 'seed_cenario/perfis'
        asset = 'onibus.png' if vehicle else f'avatar-{seed % 12:02d}.png'
        storage_name = f'{folder}/{asset}'
        if storage_name not in self.seed_asset_paths:
            if not default_storage.exists(storage_name):
                default_storage.save(
                    storage_name,
                    ContentFile(_png_avatar(seed, adult, vehicle)),
                )
            self.seed_asset_paths.add(storage_name)
        getattr(instance, field_name).name = storage_name
        instance.save(update_fields=[field_name])
