import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.bootstrap import ensure_artifact_storage_path, validate_seed_admin_settings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.trustedhost import TrustedHostMiddleware


def test_ensure_artifact_storage_path_creates_missing_directory(tmp_path) -> None:
    storage_path = tmp_path / "artifacts"

    created = ensure_artifact_storage_path(str(storage_path))

    assert created is True
    assert storage_path.is_dir()


def test_ensure_artifact_storage_path_reuses_existing_directory(tmp_path) -> None:
    storage_path = tmp_path / "artifacts"
    storage_path.mkdir()

    created = ensure_artifact_storage_path(str(storage_path))

    assert created is False
    assert storage_path.is_dir()


def test_production_bootstrap_requires_seed_admin() -> None:
    settings = SimpleNamespace(app_env="production", seed_admin_email=None, seed_admin_password=None)

    with pytest.raises(RuntimeError, match="must both be set for production bootstrap"):
        validate_seed_admin_settings(settings)


def test_runtime_settings_can_omit_seed_admin_after_bootstrap() -> None:
    settings = SimpleNamespace(app_env="production", seed_admin_email="admin@example.com", seed_admin_password="secret")

    validate_seed_admin_settings(settings)


def test_production_bootstrap_normalizes_dns_hostname_for_browser_requests(tmp_path) -> None:
    # Keep environment generation independent of the host Docker installation.
    tools_path = tmp_path / "bin"
    tools_path.mkdir()
    docker = tools_path / "docker"
    docker.write_text("#!/bin/sh\nexit 1\n")
    docker.chmod(0o755)
    output = tmp_path / "production.env"
    subprocess.run(
        [str(Path(__file__).resolve().parents[2] / "bootstrap.sh"),
         "--production", "SENTINEL.Example.COM", "--output", str(output)],
        env={"PATH": f"{tools_path}:{os.defpath}", "ADMIN_PASSWORD": "SyntheticBootstrapPassword123"},
        check=True, capture_output=True, text=True,
    )
    values = dict(line.split("=", 1) for line in output.read_text().splitlines() if "=" in line and not line.startswith("#"))
    assert values["APP_HOST"] == "sentinel.example.com"
    assert values["TRUSTED_HOSTS"] == "sentinel.example.com"
    assert values["CORS_ORIGINS"] == "https://sentinel.example.com"
    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=values["TRUSTED_HOSTS"].split(","))

    @app.get("/")
    def home():
        return {"ok": True}

    with TestClient(app, base_url="http://sentinel.example.com") as client:
        assert client.get("/").status_code == 200
