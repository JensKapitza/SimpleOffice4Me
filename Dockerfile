# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e
FROM python:3.14-slim-bookworm@sha256:516b51cb9db2ef061e465c803e50f64361b82cefd91e525b889b967b83e83527

ARG SIMPLEOFFICE_UID=10001
ARG SIMPLEOFFICE_GID=10001

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/opt/simpleoffice4me/.venv/bin:$PATH \
    SIMPLEOFFICE_DOCUMENT_ROOT=/var/lib/simpleoffice4me/documents \
    SIMPLEOFFICE_MINI_SERVICES_CONFIG=/var/lib/simpleoffice4me/instance/mini-services.json

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        cups-client \
        ffmpeg \
        ghostscript \
        fonts-dejavu-core \
        git \
        gosu \
        imagemagick \
        iproute2 \
        iputils-ping \
        libreoffice-writer \
        nftables \
        openssh-client \
        poppler-utils \
        tesseract-ocr \
        tesseract-ocr-deu \
        tesseract-ocr-eng \
        rsync \
        procps \
        util-linux \
        zstd \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid "${SIMPLEOFFICE_GID}" simpleoffice \
    && useradd --uid "${SIMPLEOFFICE_UID}" --gid simpleoffice --home-dir /var/lib/simpleoffice4me --shell /usr/sbin/nologin simpleoffice

WORKDIR /opt/simpleoffice4me
COPY . /opt/simpleoffice4me

RUN --mount=type=secret,id=proxy_ca,required=false \
    python -m venv /opt/simpleoffice4me/.venv \
    && if [ -s /run/secrets/proxy_ca ]; then \
        PIP_CERT=/run/secrets/proxy_ca /opt/simpleoffice4me/.venv/bin/pip install --no-cache-dir '.[ocr]'; \
    else \
        /opt/simpleoffice4me/.venv/bin/pip install --no-cache-dir '.[ocr]'; \
    fi \
    && install -m 0755 /opt/simpleoffice4me/deploy/docker/ollama-diagnostics /usr/local/bin/simpleoffice-ollama-test \
    && /opt/simpleoffice4me/.venv/bin/python -c "import tools.service_control; import app.audio_output_worker" \
    && rm -rf /opt/simpleoffice4me/database /opt/simpleoffice4me/instance \
    && install -d -o simpleoffice -g simpleoffice -m 0750 \
        /var/lib/simpleoffice4me \
        /var/lib/simpleoffice4me/database \
        /var/lib/simpleoffice4me/documents \
        /var/lib/simpleoffice4me/instance \
    && ln -s /var/lib/simpleoffice4me/database /opt/simpleoffice4me/database \
    && ln -s /var/lib/simpleoffice4me/instance /opt/simpleoffice4me/instance \
    && chown -R root:root /opt/simpleoffice4me \
    && chmod 0755 /opt/simpleoffice4me/deploy/docker/entrypoint.sh \
    && chmod -R a+rX /opt/simpleoffice4me \
    && chown -R simpleoffice:simpleoffice /var/lib/simpleoffice4me

VOLUME ["/var/lib/simpleoffice4me"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request; p='/api/error-reports/v1/health' if os.environ.get('SIMPLEOFFICE_CONTAINER_ROLE')=='error-relay' else '/'; urllib.request.urlopen('http://127.0.0.1:8080'+p, timeout=4).read(1)" || exit 1

ENTRYPOINT ["/opt/simpleoffice4me/deploy/docker/entrypoint.sh"]
CMD ["python", "-m", "tools.launcher", "start"]
