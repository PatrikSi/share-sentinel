"""Real SQLAlchemy event failures and strict profile extensions, no services."""

import importlib.util
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import QueuePool

ROOT = Path(__file__).parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


metrics = load("profile_metrics")
profile = load("profile_format")


def test_failed_statement_is_counted_once_and_legacy_success_cost_is_preserved():
    engine = create_engine("sqlite://")
    calls = []
    metrics.install_sql_observers(engine, lambda statement, parameters, duration, stats: calls.append(duration))
    stats = metrics.new_stats()
    token = metrics.REQUEST_STATS.set(stats)
    try:
        with engine.connect() as db:
            assert db.execute(text("SELECT 1")).scalar_one() == 1
            with pytest.raises(OperationalError):
                db.execute(text("SELECT * FROM synthetic_missing_table"))
        assert stats["sql_queries"] == 1 and stats["sql_failed_queries"] == 1
        assert stats["sql_attempted_queries"] == 2 and len(calls) == 1
        assert stats["sql_attempted_total_ms"] == pytest.approx(stats["sql_total_ms"] + stats["sql_failed_total_ms"])
        assert stats["sql_failed_total_ms"] >= 0
        assert "synthetic_missing_table" not in json.dumps({k: v for k, v in stats.items() if k != "sql_fingerprints"})
    finally:
        metrics.REQUEST_STATS.reset(token)
        engine.dispose()


def test_failed_pool_acquisition_records_cost_without_relabelling_legacy_success():
    def fail():
        raise RuntimeError("synthetic credential must never enter metrics")

    pool = metrics.observed_pool(QueuePool)(creator=fail, pool_size=1, max_overflow=0)
    stats = metrics.new_stats()
    token = metrics.REQUEST_STATS.set(stats)
    try:
        with pytest.raises(RuntimeError):
            pool.connect()
        assert stats["connection_acquire_attempts"] == stats["connection_acquire_failures"] == 1
        assert stats["connection_acquire_ms"] == stats["connection_failed_acquire_ms"]
        assert stats["pool_wait_ms"] == 0
    finally:
        metrics.REQUEST_STATS.reset(token)
        pool.dispose()


def test_inactive_request_does_not_accumulate_metrics_or_prevent_normal_dialect_setup():
    engine = create_engine("sqlite://", poolclass=metrics.observed_pool(QueuePool))
    metrics.install_sql_observers(engine)
    with engine.connect() as db:
        assert db.execute(text("SELECT 1")).scalar_one() == 1
    assert metrics.REQUEST_STATS.get() is None
    engine.dispose()


def test_worker_metrics_are_bounded_allowlisted_and_not_http_statuses():
    sample = {
        "route_template": "worker:ingest",
        "method": "JOB",
        "outcome": "complete",
        "worker_peak_rss_bytes": 123456,
        "enqueued_to_dispatch_ms": 250,
        "secret": "synthetic-private",
    }
    safe = profile.sanitize_sample(sample)
    assert safe["worker_peak_rss_bytes"] == 123456 and "synthetic-private" not in json.dumps(safe)
    assert "status_code" not in safe
    for changes in (
        {"method": "GET"},
        {"outcome": "arbitrary exception"},
        {"worker_peak_rss_bytes": float("inf")},
        {"enqueued_to_dispatch_ms": -1},
    ):
        with pytest.raises(ValueError):
            profile.sanitize_sample({**sample, **changes})
    with pytest.raises(ValueError):
        profile.sanitize_sample({"route_template": "/healthz", "method": "JOB"})


def test_failed_sql_and_acquisition_dimensions_survive_profile_format_without_sensitive_values(tmp_path):
    writer = profile.ProfileWriter(tmp_path)
    stats = metrics.new_stats()
    stats["sql_fingerprints"] = []
    stats.update(sql_failed_queries=1, sql_attempted_queries=2, connection_acquire_failures=1)
    writer.write({"route_template": "/healthz", **stats, "error": "synthetic-private"})
    destination = writer.close(
        {
            "driver": "asgi-testclient",
            "workload": "dense-permission-history-v1",
            "fixture_counts": {"permission_entries": 100000, "secret": "synthetic-private"},
        }
    )
    sample = json.loads((destination / "samples.ndjson").read_text())
    manifest = json.loads((destination / "manifest.json").read_text())
    assert sample["sql_failed_queries"] == 1 and sample["connection_acquire_failures"] == 1
    assert "synthetic-private" not in json.dumps(manifest) + json.dumps(sample)
    assert "not isolated queue wait" in manifest["metadata"]["metric_semantics"]["connection_acquire_ms"]


def test_mounted_source_hash_rejects_mislabeled_source(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("skew", ROOT / "scripts/benchmark-skew.py")
    skew = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(skew)
    package = tmp_path / "worker"
    package.mkdir()
    (package / "main.py").write_text("VERSION=1\n")
    expected = skew.source_hash(tmp_path, "worker")
    assert skew.assert_source(tmp_path, "worker", expected) == expected
    (package / "main.py").write_text("VERSION=2\n")
    with pytest.raises(ValueError, match="mounted source"):
        skew.assert_source(tmp_path, "worker", expected)


def test_skew_cohort_is_fixed_and_preserves_search_path_without_arbitrary_queries(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("skew", ROOT / "scripts/benchmark-skew.py")
    skew = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(skew)
    dataset = {"project_id": "synthetic-project", "run_id": "synthetic-run", "resource_id": 1}
    rows = skew.operations(dataset, "search-aggregate")
    assert len(rows) == 3 and len(skew.operations(dataset)) == 6
    assert {row[0].rsplit("/", 1)[-1] for row in rows} == {"stats", "extensions", "search"}
    with pytest.raises(ValueError):
        skew.operations(dataset, "unreviewed arbitrary URL")


def test_worker_preflight_rejects_populated_or_unmigrated_database_before_work(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("skew", ROOT / "scripts/benchmark-skew.py")
    skew = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(skew)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE projects(id integer)")
        with pytest.raises(ValueError, match="requires current migrations"):
            skew.worker_preflight(connection)
        connection.exec_driver_sql("CREATE TABLE policy_configuration_runtime(singleton boolean)")
        with pytest.raises(ValueError, match="requires current migrations"):
            skew.worker_preflight(connection)
        connection.exec_driver_sql("INSERT INTO policy_configuration_runtime VALUES(true)")
        skew.worker_preflight(connection)
        connection.exec_driver_sql("INSERT INTO projects VALUES(1)")
        with pytest.raises(ValueError, match="fresh empty"):
            skew.worker_preflight(connection)
    engine.dispose()


def load_skew(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("skew", ROOT / "scripts/benchmark-skew.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def owned_environment():
    return {
        "PATH": "/synthetic/bin",
        "HOME": "/synthetic/home",
        "TMPDIR": "/synthetic/tmp",
        "BENCHMARK_DATABASE_URL": "postgresql+psycopg://synthetic:owned@127.0.0.1:12345/ss_benchmark_owned",
        "BENCHMARK_REDIS_URL": "redis://127.0.0.1:12346/0",
    }


def test_worker_environment_drops_operator_canaries_and_binds_owned_global_urls(monkeypatch):
    skew = load_skew(monkeypatch)
    parent = {
        **owned_environment(),
        **{
            key: "FOREIGN_OPERATOR_CANARY"
            for key in [
                "DATABASE_URL",
                "REDIS_URL",
                "SMTP_PASSWORD",
                "OIDC_CLIENT_SECRET",
                "NOTIFICATION_KEY",
                "LOG_LEVEL",
                "WORKER_INSTANCE_ID",
                "PYTHONPATH",
                "LD_PRELOAD",
                "HTTP_PROXY",
            ]
        },
    }
    safe = skew.worker_environment(parent)
    assert "FOREIGN_OPERATOR_CANARY" not in json.dumps(safe)
    assert set(safe) == {
        "PATH",
        "HOME",
        "TMPDIR",
        "BENCHMARK_DATABASE_URL",
        "BENCHMARK_REDIS_URL",
        "DATABASE_URL",
        "REDIS_URL",
        "PYTHONDONTWRITEBYTECODE",
    }
    assert safe["DATABASE_URL"] == "postgresql://synthetic:owned@127.0.0.1:12345/ss_benchmark_owned"
    assert safe["REDIS_URL"] == parent["BENCHMARK_REDIS_URL"]
    for key, value in [
        ("BENCHMARK_DATABASE_URL", "postgresql://synthetic:owned@foreign.invalid/deployment"),
        ("BENCHMARK_REDIS_URL", "redis://foreign.invalid/0"),
    ]:
        with pytest.raises(ValueError):
            skew.worker_environment({**parent, key: value})


def test_direct_worker_child_sanitizes_before_configuration_or_worker_import(monkeypatch, tmp_path):
    from types import SimpleNamespace

    skew = load_skew(monkeypatch)
    monkeypatch.setattr(
        skew.os,
        "environ",
        {
            **owned_environment(),
            "SMTP_PASSWORD": "FOREIGN_OPERATOR_CANARY",
            "DATABASE_URL": "foreign",
            "REDIS_URL": "foreign",
        },
    )
    arguments = SimpleNamespace(
        command="worker-child",
        revision="a" * 40,
        application_root=tmp_path,
        stream="ss:benchmark:" + "a" * 32,
        run_id="00000000-0000-0000-0000-000000000001",
    )
    monkeypatch.setattr(skew, "arguments", lambda: arguments)
    calls = []

    def safe(stage):
        assert "FOREIGN_OPERATOR_CANARY" not in json.dumps(dict(skew.os.environ))
        assert skew.os.environ["DATABASE_URL"].startswith("postgresql://synthetic:owned@127.0.0.1")
        assert skew.os.environ["REDIS_URL"] == owned_environment()["BENCHMARK_REDIS_URL"]
        calls.append(stage)

    monkeypatch.setattr(skew.benchmark, "configure", lambda root: safe("configuration"))
    monkeypatch.setattr(skew, "worker_child", lambda args: safe("worker import"))
    assert skew.main() == 0
    assert calls == ["configuration", "worker import"]


def test_failed_worker_start_closes_diagnostic_descriptor_and_only_passes_safe_env(monkeypatch, tmp_path):
    import os

    skew = load_skew(monkeypatch)
    monkeypatch.setattr(skew.os, "environ", {**owned_environment(), "SMTP_PASSWORD": "FOREIGN_OPERATOR_CANARY"})
    captured = {}

    def fail(*args, **kwargs):
        captured["stream"] = kwargs["stderr"]
        captured["descriptor"] = kwargs["stderr"].fileno()
        assert "FOREIGN_OPERATOR_CANARY" not in json.dumps(kwargs["env"])
        assert kwargs["env"]["REDIS_URL"] == owned_environment()["BENCHMARK_REDIS_URL"]
        raise OSError("synthetic process start failure")

    monkeypatch.setattr(skew.subprocess, "Popen", fail)
    with pytest.raises(OSError, match="synthetic process start failure"):
        skew.start_worker(["synthetic-executable"], tmp_path / "diagnostic.log")
    assert captured["stream"].closed
    with pytest.raises(OSError):
        os.fstat(captured["descriptor"])
    assert (tmp_path / "diagnostic.log").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "which, value",
    [
        (
            "BENCHMARK_DATABASE_URL",
            "postgresql+psycopg://user:synthetic@127.0.0.1/ss_benchmark_guard?host=unowned.invalid",
        ),
        ("BENCHMARK_DATABASE_URL", "postgresql+psycopg://user:synthetic@127.0.0.1/ss_benchmark_guard?dbname=unowned"),
        ("BENCHMARK_REDIS_URL", "redis://127.0.0.1:6379/0?host=unowned.invalid"),
        ("BENCHMARK_REDIS_URL", "redis://127.0.0.1:6379/0#unowned"),
    ],
)
def test_url_options_cannot_override_owned_database_or_redis_targets(monkeypatch, tmp_path, which, value):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    skew = load("benchmark-skew")
    environment = {
        "BENCHMARK_DATABASE_URL": "postgresql+psycopg://user:synthetic@127.0.0.1/ss_benchmark_guard",
        "BENCHMARK_REDIS_URL": "redis://127.0.0.1:6379/0",
        which: value,
    }
    with pytest.raises(ValueError):
        skew.worker_environment(environment)
    with monkeypatch.context() as context:
        for key, item in environment.items():
            context.setenv(key, item)
        with pytest.raises(ValueError):
            skew.benchmark.configure(tmp_path)


def test_parent_configuration_drops_libpq_and_application_environment_before_import(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from app import config

    # Register restoration before configure replaces this application seam.
    monkeypatch.setattr(config, "get_settings", config.get_settings)
    benchmark = load("benchmark-app")
    canaries = {
        key: "FOREIGN_OPERATOR_CANARY"
        for key in (
            "PGHOSTADDR",
            "PGSERVICE",
            "PGSERVICEFILE",
            "PGPASSFILE",
            "PGOPTIONS",
            "DATABASE_URL",
            "REDIS_URL",
            "SMTP_PASSWORD",
            "OIDC_CLIENT_SECRET",
            "JWT_SECRET",
            "TOKEN_PEPPER",
            "HTTP_PROXY",
            "LD_PRELOAD",
            "PYTHONPATH",
        )
    }
    monkeypatch.setattr(benchmark.os, "environ", {**owned_environment(), **canaries})
    settings = benchmark.configure(ROOT / "api")
    assert "FOREIGN_OPERATOR_CANARY" not in json.dumps(dict(benchmark.os.environ))
    assert settings.database_url == owned_environment()["BENCHMARK_DATABASE_URL"]
    assert settings.redis_url == owned_environment()["BENCHMARK_REDIS_URL"]
    assert config.get_settings() is settings
    assert set(benchmark.os.environ) == {
        "PATH",
        "HOME",
        "TMPDIR",
        "BENCHMARK_DATABASE_URL",
        "BENCHMARK_REDIS_URL",
        "PYTHONDONTWRITEBYTECODE",
    }
