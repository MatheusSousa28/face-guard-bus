FROM python:3.10-slim

RUN useradd -m -u 1000 user
USER user
ENV PATH="/home/user/.local/bin:$PATH"

WORKDIR /app

COPY --chown=user requirements.txt /app/

RUN pip install --no-cache-dir --upgrade pip
RUN pip install --no-cache-dir -r requirements.txt

RUN pip install --no-cache-dir --no-deps face_recognition==1.3.0

COPY --chown=user . /app

RUN python manage.py collectstatic --noinput

# Sem páginas de depuração no ar. Definido depois do collectstatic de propósito.
ENV AMBIENTE_PRODUCAO=True

# Operação fictícia contínua para apresentações. Defina SIMULACAO_ATIVA=0 para desligar.
ENV SIMULACAO_ATIVA=1
# Contas da apresentação: um filho do responsável viaja no ônibus do motorista, sempre em viagem.
ENV SIMULACAO_RESPONSAVEL=responsavel.037@example.test
ENV SIMULACAO_MOTORISTA=motorista.003@example.test

EXPOSE 7860
CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py povoar_cenario_transporte --confirmar-dados-ficticios --permitir-banco-compartilhado --pular-se-ja-carregado && python manage.py aplicar_fotos_referencia_veiculos && (python manage.py povoar_cadastros_pendentes --confirmar-dados-ficticios || true) && (python manage.py gerar_miniaturas || true) && (python manage.py copiar_banco || true) && { (python manage.py gerar_termos_demo --confirmar-dados-ficticios || true; python manage.py aplicar_retencao || true; exec python manage.py simular_operacao) & exec gunicorn core.wsgi:application --bind 0.0.0.0:7860 --workers 1 --threads 8 --timeout 120; }"]
