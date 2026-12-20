FROM python:3.15.3-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get upgrade --no-install-recommends --yes && \
    DEBIAN_FRONTEND=noninteractive apt-get install --no-install-recommends --yes nfs-common && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /opt/share-sentinel

COPY requirements.txt requirements-linux-py315.lock requirements-build.lock ./
RUN pip install --no-cache-dir --upgrade --require-hashes -r requirements-build.lock && \
    pip install --no-cache-dir --require-hashes --no-build-isolation -r requirements-linux-py315.lock && \
    python -m pip uninstall --yes pip setuptools wheel

RUN groupadd --gid 10001 collector && \
    useradd --uid 10001 --gid collector --create-home --home-dir /home/collector collector && \
    mkdir -p /data && chown collector:collector /data

ENV TMPDIR=/data

COPY --chown=collector:collector collector_entrypoint.py share_sentinel_collector.py share_sentinel_sharepoint.py \
    identity_contract.py identity_snapshot.py windows_identity.py share_sentinel_identity.py ./
COPY --chown=collector:collector sharepoint ./sharepoint

USER collector
WORKDIR /data

ENTRYPOINT ["python", "/opt/share-sentinel/collector_entrypoint.py"]
CMD ["--help"]
