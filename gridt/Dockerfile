# syntax=docker/dockerfile:1
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    GRIDT_UPLOAD_DIR=/dados/uploads

WORKDIR /app
COPY requirements.txt .
# Certificado extra só para redes com proxy corporativo (opcional, não fica na imagem):
#   docker build --secret id=ca_extra,src=/caminho/ca.crt .
RUN --mount=type=secret,id=ca_extra,required=false \
    if [ -f /run/secrets/ca_extra ]; then export PIP_CERT=/run/secrets/ca_extra; fi; \
    pip install -r requirements.txt

COPY alembic.ini .
COPY migracoes ./migracoes
COPY gridt ./gridt
COPY scripts ./scripts
COPY docker/iniciar.sh /usr/local/bin/iniciar

# Roda sem root; as fotos ficam num volume.
RUN useradd --create-home --uid 1000 gridt \
    && mkdir -p /dados/uploads && chown -R gridt:gridt /dados \
    && chmod +x /usr/local/bin/iniciar
USER gridt

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/saude', timeout=4).status == 200 else 1)"

ENTRYPOINT ["iniciar"]
CMD ["api"]
