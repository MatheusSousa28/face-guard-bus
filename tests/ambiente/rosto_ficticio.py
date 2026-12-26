"""Dublê do reconhecimento facial.

Os testes não usam o rosto de ninguém. Cada cor lisa vale por um rosto, e a imagem da câmera falsa do
navegador vale por outro; preto é uma foto sem rosto. O resto do caminho (envio, cifra, comparação
de vetores, regras da viagem) é o do sistema real.
"""

import face_recognition
import numpy as np


def vetor(semente):
    return np.random.RandomState(semente).normal(0, 0.1, 128)


def _rostos(imagem, *_, **__):
    pontos = np.asarray(imagem)[..., :3].reshape(-1, 3)
    media = pontos.mean(axis=0)
    if media.max() < 10:
        return []
    if pontos.std(axis=0).max() > 12:
        return [vetor(1)]
    return [vetor(int(media.argmax()) + 10)]


def instalar():
    face_recognition.face_encodings = _rostos
