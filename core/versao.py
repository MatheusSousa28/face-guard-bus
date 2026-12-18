"""Versão do sistema: o commit em uso, que muda a cada publicação.

Lê a pasta .git direto, porque a imagem publicada não tem o programa git.
VERSAO_SISTEMA, se definida, tem prioridade.
"""

import os
import struct
import zlib
from datetime import datetime, timezone as dt_timezone
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.utils import timezone


def _commit(pasta_git):
    cabeca = (pasta_git / 'HEAD').read_text().strip()
    if not cabeca.startswith('ref: '):
        return cabeca
    ref = cabeca[5:]
    arquivo = pasta_git / ref
    if arquivo.exists():
        return arquivo.read_text().strip()
    empacotadas = pasta_git / 'packed-refs'
    for linha in empacotadas.read_text().splitlines() if empacotadas.exists() else []:
        partes = linha.split()
        if len(partes) == 2 and partes[1] == ref:
            return partes[0]
    return ''


def _aplicar_delta(base, delta):
    def tamanho(posicao):
        valor = deslocamento = 0
        while True:
            byte = delta[posicao]
            posicao += 1
            valor |= (byte & 0x7F) << deslocamento
            deslocamento += 7
            if not byte & 0x80:
                return valor, posicao

    _, posicao = tamanho(0)
    _, posicao = tamanho(posicao)
    resultado = bytearray()
    while posicao < len(delta):
        comando = delta[posicao]
        posicao += 1
        if comando & 0x80:
            inicio = quantidade = 0
            for bit in range(4):
                if comando & (1 << bit):
                    inicio |= delta[posicao] << (8 * bit)
                    posicao += 1
            for bit in range(3):
                if comando & (1 << (4 + bit)):
                    quantidade |= delta[posicao] << (8 * bit)
                    posicao += 1
            resultado += base[inicio:inicio + (quantidade or 0x10000)]
        else:
            resultado += delta[posicao:posicao + comando]
            posicao += comando
    return bytes(resultado)


def _objeto_no_pacote(pacote, posicao, indices):
    pacote.seek(posicao)
    cabecalho = pacote.read(32)
    byte = cabecalho[0]
    tipo = (byte >> 4) & 7
    i = 1
    while byte & 0x80:
        byte = cabecalho[i]
        i += 1
    if tipo == 6:  # delta em relação a um objeto anterior do mesmo pacote
        byte = cabecalho[i]
        i += 1
        recuo = byte & 0x7F
        while byte & 0x80:
            byte = cabecalho[i]
            i += 1
            recuo = ((recuo + 1) << 7) | (byte & 0x7F)
        base = _objeto_no_pacote(pacote, posicao - recuo, indices)
        pacote.seek(posicao + i)
        return _aplicar_delta(base, zlib.decompressobj().decompress(pacote.read(1 << 20)))
    if tipo == 7:  # delta em relação a um objeto identificado pelo hash
        base = _objeto_no_pacote(pacote, indices[cabecalho[i:i + 20].hex()], indices)
        pacote.seek(posicao + i + 20)
        return _aplicar_delta(base, zlib.decompressobj().decompress(pacote.read(1 << 20)))
    pacote.seek(posicao + i)
    return zlib.decompressobj().decompress(pacote.read(1 << 20))


def _indices_do_pacote(arquivo_idx):
    dados = arquivo_idx.read_bytes()
    if dados[:8] != b'\xfftOc\x00\x00\x00\x02':
        return {}
    total = struct.unpack('>I', dados[8 + 255 * 4:8 + 256 * 4])[0]
    inicio_hashes = 8 + 256 * 4
    inicio_posicoes = inicio_hashes + total * 24
    inicio_grandes = inicio_posicoes + total * 4
    indices = {}
    for n in range(total):
        hash_ = dados[inicio_hashes + n * 20:inicio_hashes + n * 20 + 20].hex()
        posicao = struct.unpack('>I', dados[inicio_posicoes + n * 4:inicio_posicoes + n * 4 + 4])[0]
        if posicao & 0x80000000:
            n_grande = posicao & 0x7FFFFFFF
            posicao = struct.unpack('>Q', dados[inicio_grandes + n_grande * 8:inicio_grandes + n_grande * 8 + 8])[0]
        indices[hash_] = posicao
    return indices


def _conteudo_do_commit(pasta_git, commit):
    solto = pasta_git / 'objects' / commit[:2] / commit[2:]
    if solto.exists():
        bruto = zlib.decompress(solto.read_bytes())
        return bruto.split(b'\x00', 1)[1]
    for arquivo_idx in (pasta_git / 'objects' / 'pack').glob('*.idx'):
        indices = _indices_do_pacote(arquivo_idx)
        if commit in indices:
            with open(arquivo_idx.with_suffix('.pack'), 'rb') as pacote:
                return _objeto_no_pacote(pacote, indices[commit], indices)
    return b''


@lru_cache(maxsize=4)
def _data_do_commit(pasta_git, commit):
    """Momento do commit, lido da linha "committer" do próprio objeto."""
    for linha in _conteudo_do_commit(Path(pasta_git), commit).decode('utf-8', 'replace').splitlines():
        if linha.startswith('committer '):
            segundos = int(linha.rsplit(' ', 2)[1])
            return datetime.fromtimestamp(segundos, tz=dt_timezone.utc)
        if not linha:
            break
    return None


def versao_sistema():
    if os.environ.get('VERSAO_SISTEMA'):
        return os.environ['VERSAO_SISTEMA'][:7]
    try:
        return _commit(Path(settings.BASE_DIR) / '.git')[:7] or None
    except OSError:
        return None


def data_da_versao():
    """Data e hora do commit em uso, no fuso do sistema, ou None se não der para ler."""
    pasta_git = Path(settings.BASE_DIR) / '.git'
    try:
        commit = _commit(pasta_git)
        momento = _data_do_commit(str(pasta_git), commit) if len(commit) == 40 else None
    except (OSError, ValueError, IndexError, KeyError, zlib.error, struct.error):
        return None
    return timezone.localtime(momento) if momento else None


def versao(request):
    return {'versao_sistema': versao_sistema(), 'versao_data': data_da_versao()}
