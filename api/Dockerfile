FROM python:3.15.3-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f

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

# Uvicorn's default access formatter includes the full query string. OIDC
# callbacks carry short-lived authorization codes and state in that query, so
# keep request logging in the application's redacting audit middleware instead.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
