"""Opt-in real two-process HTTP/Redis outage and leased-capacity recovery lab.

Each test owns one UUID PostgreSQL schema, two loopback Uvicorn processes and
one Redis namespace. It never stops a shared server or flushes a Redis database.
"""

import multiprocessing
import os
import socket
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace

import httpx2 as httpx
import pytest


def _serve_api(listener, database_url, schema, values, namespace, pipe):
    # This module has no app imports at module scope: spawn configures the
    # disposable environment before any cached production Settings are read.
    from app import config

    settings = config.Settings(_env_file=None, database_url=database_url, **values)
    config.get_settings = lambda: settings
    from app import db
    from sqlalchemy import create_engine

    old_engine = db.engine
    db.engine = create_engine(
        database_url,
        pool_size=2,
        max_overflow=2,
        pool_timeout=2,
        pool_pre_ping=True,
        connect_args={
            "connect_timeout": 2,
            "options": f"-csearch_path={schema},public -cstatement_timeout=5000 -clock_timeout=4000",
        },
        execution_options={"schema_translate_map": {None: schema}},
    )
    db.SessionLocal.configure(bind=db.engine)
    old_engine.dispose()
    import uvicorn
    from app.main import app
    from app.routers import inventory
    from app.services import auth_rate_limit
    from app.services.admission import AdmissionBackendUnavailable

    # The actual export admission object/code is shared by the HTTP routes;
    # only its test key is unique so another fixture cannot lose capacity.
    admission = inventory.inventory_export_admission
    admission._key = namespace
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="critical", lifespan="off"))

    def control():
        lease = None
        try:
            for _ in range(128):
                message = pipe.recv()
                operation = message["operation"]
                if operation == "stop":
                    server.should_exit = True
                    return
                if operation == "record_failures":
                    for _ in range(min(3, max(0, message["count"]))):
                        auth_rate_limit.record_login_failure(message["email"], "127.0.0.1")
                    result = {"recorded": True}
                elif operation == "check_throttle":
                    state = auth_rate_limit.check_login_throttle(message["email"], "127.0.0.1")
                    result = {"blocked": state.blocked, "retry_after_seconds": state.retry_after_seconds}
                elif operation == "acquire":
                    try:
                        acquired = admission.acquire()
                        if acquired is not None:
                            lease = acquired
                        result = {
                            "admitted": acquired is not None,
                            "active": admission.active,
                            "reason": "capacity" if acquired is None else None,
                        }
                    except AdmissionBackendUnavailable:
                        result = {"admitted": False, "active": admission.active, "reason": "backend"}
                elif operation == "renew":
                    result = {"renewed": lease.renew() if lease else False, "active": admission.active}
                elif operation == "release":
                    if lease:
                        lease.release()
                    result = {"active": admission.active}
                else:
                    result = {"error": "unsupported_test_operation"}
                pipe.send(result)
        except (EOFError, BrokenPipeError):
            server.should_exit = True
        finally:
            if lease is not None:
                lease.release()

    threading.Thread(target=control, daemon=True).start()
    try:
        server.run(sockets=[listener])
    finally:
        db.engine.dispose()
        pipe.close()


def _stop_owned_process(process):
    if process.is_alive():
        process.kill()
    process.join(timeout=5)
    assert not process.is_alive()


class ApiProcess:
    def __init__(self, process, pipe, url):
        self.process, self.pipe = process, pipe
        self.client = httpx.Client(base_url=url, timeout=5, trust_env=False)

    def control(self, operation, **values):
        self.pipe.send({"operation": operation, **values})
        if not self.pipe.poll(10):
            raise AssertionError("owned API control deadline expired")
        return self.pipe.recv()

    def close(self):
        with ExitStack() as cleanup:
            cleanup.callback(self.pipe.close)
            cleanup.callback(_stop_owned_process, self.process)
            self.client.close()
            if self.process.is_alive():
                try:
                    self.pipe.send({"operation": "stop"})
                except (BrokenPipeError, OSError):
                    pass
                self.process.join(timeout=5)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    url = os.getenv("DEPENDENCY_RESILIENCE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("DEPENDENCY_RESILIENCE_TEST_DATABASE_URL must identify a disposable PostgreSQL database")
    from app import security
    from app.config import Settings
    from app.db import Base
    from app.enums import ProjectRole, RunStatus
    from app.models import Project, ProjectMember, ScanRun, User
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    schema = "resilience_" + uuid.uuid4().hex
    namespace = "resilience:export:" + uuid.uuid4().hex
    with ExitStack() as cleanup:
        admin = create_engine(url, connect_args={"options": "-cstatement_timeout=10000 -clock_timeout=3000"})
        cleanup.callback(admin.dispose)

        def drop_schema():
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))

        with admin.begin() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            cleanup.callback(drop_schema)
        engine = create_engine(
            url,
            connect_args={"options": f"-csearch_path={schema},public"},
            execution_options={"schema_translate_map": {None: schema}},
        )
        cleanup.callback(engine.dispose)
        Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        with factory.begin() as db:
            user = User(
                email=uuid.uuid4().hex + "@example.com",
                password_hash="unused-synthetic-hash",
                is_active=True,
                is_approved=True,
            )
            project = Project(name="Synthetic dependency resilience")
            db.add_all([user, project])
            db.flush()
            db.add(ProjectMember(user_id=user.id, project_id=project.id, role=ProjectRole.ADMIN))
            run = ScanRun(project_id=project.id, name="Synthetic pending artifact", status=RunStatus.PENDING_UPLOAD)
            db.add(run)
            db.flush()
        artifacts = tmp_path / "artifacts"
        artifacts.mkdir(mode=0o700)
        common = {
            "app_env": "testing",
            "log_level": "ERROR",
            "oidc_enabled": False,
            "seed_admin_email": None,
            "seed_admin_password": None,
            "artifact_storage_path": str(artifacts),
            "auth_cookie_secure": False,
            "jwt_secret": "SyntheticResilienceJwtSecret012345678901234567890123456789",
            "token_pepper": "SyntheticResiliencePepper012345678901234567890123456789",
            "api_database_pool_size": 2,
            "api_database_max_overflow": 2,
            "api_inventory_export_max_concurrent": 1,
            "api_inventory_export_lease_seconds": 30,
            "auth_login_max_attempts": 2,
            "auth_login_window_seconds": 60,
            "auth_login_lockout_seconds": 60,
            "redis_connect_timeout_seconds": 1,
            "redis_socket_timeout_seconds": 1,
        }
        identity_settings = Settings(_env_file=None, database_url=url, **common)
        monkeypatch.setattr(security, "get_settings", lambda: identity_settings)
        headers = {"Authorization": "Bearer " + security.make_access_token(str(user.id), session_version=1)}

        def start(redis_url):
            values = {**common, "redis_url": redis_url}
            pair = []
            for _ in range(2):
                listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                cleanup.callback(listener.close)
                listener.bind(("127.0.0.1", 0))
                listener.listen(8)
                port = listener.getsockname()[1]
                context = multiprocessing.get_context("spawn")
                parent, child = context.Pipe()
                cleanup.callback(parent.close)
                cleanup.callback(child.close)
                process = context.Process(
                    target=_serve_api, args=(listener, url, schema, values, namespace, child), daemon=True
                )
                process.start()
                cleanup.callback(_stop_owned_process, process)
                listener.close()
                child.close()
                instance = ApiProcess(process, parent, f"http://127.0.0.1:{port}")
                cleanup.callback(instance.close)
                pair.append(instance)
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    try:
                        if instance.client.get("/healthz").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if not process.is_alive():
                        raise AssertionError("owned API process exited before readiness")
                    time.sleep(0.05)
                else:
                    raise AssertionError("owned API startup deadline expired")
            return pair

        yield SimpleNamespace(
            start=start,
            headers=headers,
            project=project,
            user=user,
            run=run,
            namespace=namespace,
            artifacts=artifacts,
            factory=factory,
        )


@contextmanager
def unavailable_redis():
    # A bound but non-listening owned socket deterministically refuses TCP and
    # prevents another fixture from claiming this port during the test.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    try:
        yield f"redis://127.0.0.1:{listener.getsockname()[1]}/0"
    finally:
        listener.close()


def test_two_real_api_processes_fail_closed_on_redis_outage_without_artifact_or_lease_leaks(lab):
    with unavailable_redis() as url:
        first, second = lab.start(url)
        for instance in (first, second):
            response = instance.client.get("/projects", headers=lab.headers)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "private, no-store"
            response = instance.client.post(
                "/auth/login", json={"email": lab.user.email, "password": "SyntheticInvalidPassword123!"}
            )
            assert response.status_code == 503
            response = instance.client.get(f"/projects/{lab.project.id}/inventory/export.csv", headers=lab.headers)
            assert response.status_code == 503
            response = instance.client.post(
                f"/projects/{lab.project.id}/runs/{lab.run.id}/artifact",
                headers={**lab.headers, "Content-Type": "application/x-ndjson", "If-None-Match": "*"},
                content=b'{"type":"run_meta","schema_version":1}\n',
            )
            assert response.status_code == 503
            for _ in range(3):
                assert instance.control("acquire") == {"admitted": False, "active": 0, "reason": "backend"}
        assert not any(lab.artifacts.rglob("*"))
        with lab.factory() as db:
            current = db.get(type(lab.run), lab.run.id)
            assert current.artifact_key is None and current.status.value == "PENDING_UPLOAD"

        # Directly exercise each real process's existing fallback helper. The
        # actual HTTP login endpoint remains fail-closed on its Redis limiter;
        # helper-local counters must never be described as a global throttle.
        first.control("record_failures", email=lab.user.email, count=2)
        assert first.control("check_throttle", email=lab.user.email)["blocked"]
        assert not second.control("check_throttle", email=lab.user.email)["blocked"]
        assert (
            first.client.post(
                "/auth/login", json={"email": lab.user.email, "password": "SyntheticInvalidPassword123!"}
            ).status_code
            == 429
        )
        assert (
            second.client.post(
                "/auth/login", json={"email": lab.user.email, "password": "SyntheticInvalidPassword123!"}
            ).status_code
            == 503
        )


def test_real_redis_export_lease_is_shared_and_expires_after_one_api_process_crashes(lab):
    url = os.getenv("DEPENDENCY_RESILIENCE_TEST_REDIS_URL")
    if not url:
        pytest.skip("DEPENDENCY_RESILIENCE_TEST_REDIS_URL must identify a disposable loopback Redis")
    from urllib.parse import urlsplit

    import redis

    if urlsplit(url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        pytest.fail("Dependency resilience Redis must be loopback")
    client = redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
    assert client.ping()
    first, second = lab.start(url)
    try:
        assert first.control("acquire")["admitted"]
        assert first.control("renew")["renewed"]
        assert second.control("acquire") == {"admitted": False, "active": 0, "reason": "capacity"}
        assert client.zcard(lab.namespace) == 1
        first.process.kill()
        first.process.join(timeout=5)
        assert not first.process.is_alive()
        assert second.control("acquire")["reason"] == "capacity"
        time.sleep(31)  # Actual Redis TIME-based 30s lease; no fake clock/score rewrite.
        assert second.control("acquire")["admitted"]
        assert client.zcard(lab.namespace) == 1
        assert second.control("release")["active"] == 0
        assert client.zcard(lab.namespace) == 0
        assert second.client.get("/projects", headers=lab.headers).status_code == 200
    finally:
        client.delete(lab.namespace)
        client.close()
