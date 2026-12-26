FROM python:3.14-slim-bookworm@sha256:516b51cb9db2ef061e465c803e50f64361b82cefd91e525b889b967b83e83527

RUN apt-get update && apt-get install -y --no-install-recommends iproute2 nftables wireguard-tools \
    && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /run/profile /run/vpn-status
COPY tunnel.py /opt/simpleoffice-wireguard/tunnel.py
ENTRYPOINT ["python", "/opt/simpleoffice-wireguard/tunnel.py"]
