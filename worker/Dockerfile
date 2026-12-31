FROM python:3.15.3-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get upgrade --no-install-recommends --yes && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-linux-py315.lock requirements-build.lock ./
RUN pip install --no-cache-dir --upgrade --require-hashes -r requirements-build.lock && \
    pip install --no-cache-dir --require-hashes --no-build-isolation -r requirements-linux-py315.lock && \
    python -m pip uninstall --yes pip setuptools wheel

RUN groupadd --gid 10001 app && \
    useradd --uid 10001 --gid app --create-home --home-dir /home/app app && \
    mkdir -p /artifacts && chown app:app /artifacts

COPY --chown=app:app . .

USER app

CMD ["python", "-m", "worker.main"]
