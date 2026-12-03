FROM python:3.15.2-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get upgrade --no-install-recommends --yes && \
    DEBIAN_FRONTEND=noninteractive apt-get install --no-install-recommends --yes nfs-common && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /opt/share-sentinel

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip==26.3 setuptools==84.2.1 wheel==0.48.0 && \
    pip install --no-cache-dir -r requirements.txt && \
    python -m pip uninstall --yes pip setuptools wheel

RUN groupadd --gid 10001 collector && \
    useradd --uid 10001 --gid collector --create-home --home-dir /home/collector collector && \
    mkdir -p /data && chown collector:collector /data

ENV TMPDIR=/data

COPY --chown=collector:collector collector_entrypoint.py share_sentinel_collector.py share_sentinel_sharepoint.py ./
COPY --chown=collector:collector sharepoint ./sharepoint

USER collector
WORKDIR /data

ENTRYPOINT ["python", "/opt/share-sentinel/collector_entrypoint.py"]
CMD ["--help"]
