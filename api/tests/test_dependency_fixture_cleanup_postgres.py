"""Native fixture failures must release every owned process, schema and handle."""

import importlib
import os
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, text

fixtures = importlib.import_module("test_dependency_resilience_postgres")


@pytest.fixture(autouse=True)
def require_disposable_database():
    if not os.getenv("DEPENDENCY_RESILIENCE_TEST_DATABASE_URL"):
        pytest.skip("DEPENDENCY_RESILIENCE_TEST_DATABASE_URL must identify a disposable PostgreSQL database")


class InjectedFailure(RuntimeError):
    pass


def instrument(monkeypatch):
    import sqlalchemy

    created, disposed, identifiers = [], [], []
    original = sqlalchemy.create_engine

    def engine(*args, **kwargs):
        result = original(*args, **kwargs)
        created.append(result)
        event.listen(result, "engine_disposed", lambda item: disposed.append(item))
        return result

    def identifier():
        result = uuid.uuid4()
        identifiers.append(result)
        return result

    monkeypatch.setattr(sqlalchemy, "create_engine", engine)
    monkeypatch.setattr(fixtures, "uuid", SimpleNamespace(uuid4=identifier))
    return created, disposed, identifiers


def assert_schema_gone(url, identifiers):
    assert identifiers
    schema = "resilience_" + identifiers[0].hex
    admin = create_engine(url)
    try:
        with admin.connect() as connection:
            assert (
                connection.execute(text("SELECT 1 FROM pg_namespace WHERE nspname=:name"), {"name": schema}).first()
                is None
            )
    finally:
        admin.dispose()


@pytest.mark.parametrize("stage", ["create_all", "seed"])
def test_owned_setup_failure_cleans_schema_and_both_engines(tmp_path, monkeypatch, stage):
    import sqlalchemy.orm
    from app.db import Base

    url = os.environ["DEPENDENCY_RESILIENCE_TEST_DATABASE_URL"]
    created, disposed, identifiers = instrument(monkeypatch)
    if stage == "create_all":

        def fail(*args, **kwargs):
            raise InjectedFailure("controlled_create_all")

        monkeypatch.setattr(Base.metadata, "create_all", fail)
    else:

        class SeedFailure:
            def begin(self):
                raise InjectedFailure("controlled_seed")

        monkeypatch.setattr(sqlalchemy.orm, "sessionmaker", lambda **kwargs: SeedFailure())
    fixture = fixtures.lab.__wrapped__(tmp_path, monkeypatch)
    with pytest.raises(InjectedFailure, match="controlled_"):
        next(fixture)
    fixture.close()
    assert len(created) == 2 and set(created) <= set(disposed)
    assert_schema_gone(url, identifiers)


def test_one_instance_close_failure_still_stops_all_owned_processes_and_drops_schema(tmp_path, monkeypatch):
    url = os.environ["DEPENDENCY_RESILIENCE_TEST_DATABASE_URL"]
    created, disposed, identifiers = instrument(monkeypatch)
    original = fixtures.ApiProcess.close
    closed = []

    def fail_one(instance):
        original(instance)
        closed.append(instance.process.pid)
        if len(closed) == 1:
            raise InjectedFailure("controlled_instance_close")

    monkeypatch.setattr(fixtures.ApiProcess, "close", fail_one)
    fixture = fixtures.lab.__wrapped__(tmp_path, monkeypatch)
    lab = next(fixture)
    processes = []
    try:
        with fixtures.unavailable_redis() as redis_url:
            processes = lab.start(redis_url)
    finally:
        with pytest.raises(InjectedFailure, match="controlled_instance_close"):
            fixture.close()
    assert len(processes) == 2 and len(closed) == 2
    assert all(not instance.process.is_alive() for instance in processes)
    assert set(created) <= set(disposed)
    assert_schema_gone(url, identifiers)


def test_owned_retention_start_failure_closes_both_real_pipe_endpoints(tmp_path, monkeypatch):
    import multiprocessing

    recovery = importlib.import_module("test_dependency_work_recovery_postgres")
    fixture = recovery.recovery_lab.__wrapped__(tmp_path)
    lab = next(fixture)
    real = multiprocessing.get_context("spawn")
    endpoints = []

    class FailedProcess:
        pid = None

        def start(self):
            raise InjectedFailure("controlled_child_start")

    class Context:
        def Pipe(self):
            pair = real.Pipe()
            endpoints.extend(pair)
            return pair

        def Process(self, **kwargs):
            return FailedProcess()

    monkeypatch.setattr(recovery, "multiprocessing", SimpleNamespace(get_context=lambda mode: Context()))
    try:
        with pytest.raises(InjectedFailure, match="controlled_child_start"):
            recovery.test_sigkill_after_retention_commit_preserves_audited_progress_and_new_plan_recovers_orphan(lab)
        assert len(endpoints) == 2 and all(endpoint.closed for endpoint in endpoints)
    finally:
        for endpoint in endpoints:
            endpoint.close()
        fixture.close()
