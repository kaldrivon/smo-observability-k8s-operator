# Plain OCI build (Docker / Podman / BuildKit). The rock (rockcraft.yaml) is the preferred image for Juju;
# this file is for building where rockcraft is not available.
#   docker build -f containers/Dockerfile -t smo-observability:0.1.0 .
FROM ubuntu:26.04 AS build
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml README.md requirements.lock /src/
COPY src /src/src
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir --require-hashes -r /src/requirements.lock \
    && /opt/venv/bin/pip install --no-cache-dir --no-deps /src

FROM ubuntu:26.04
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 584792 _daemon_ && useradd -u 584792 -g 584792 -M -s /usr/sbin/nologin _daemon_ \
    && mkdir -p /etc/smo-observability /var/lib/smo-observability \
    && chown 584792:584792 /var/lib/smo-observability
COPY --from=build /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1
USER 584792:584792
EXPOSE 8080 8443
HEALTHCHECK --interval=30s --timeout=5s CMD python3 -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"
ENTRYPOINT ["smo-observability"]
CMD ["run", "--config", "/etc/smo-observability/config.yaml"]
