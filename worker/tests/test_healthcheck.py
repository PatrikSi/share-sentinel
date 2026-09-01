import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from worker import healthcheck


def test_read_timeout_falls_back_for_non_finite_values(monkeypatch) -> None:
    for non_finite in ("nan", "inf", "-inf"):
        monkeypatch.setenv("TEST_TIMEOUT", non_finite)
        assert healthcheck._read_timeout("TEST_TIMEOUT", 5.0) == 5.0


def test_read_non_negative_accepts_zero_and_rejects_negative(monkeypatch) -> None:
    monkeypatch.setenv("TEST_THRESHOLD", "0")
    assert healthcheck._read_non_negative("TEST_THRESHOLD", 5.0) == 0
    monkeypatch.setenv("TEST_THRESHOLD", "-1")
    assert healthcheck._read_non_negative("TEST_THRESHOLD", 5.0) == 5.0


def test_check_redis_uses_bounded_socket_timeouts(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _Client:
        def ping(self):
            captured["ping"] = True

    def _from_url(url: str, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return _Client()

    monkeypatch.setattr(healthcheck.redis.Redis, "from_url", _from_url)

    healthcheck.check_redis("redis://cache:6379/0")

    assert captured["ping"] is True
    assert captured["url"] == "redis://cache:6379/0"
    assert captured["kwargs"] == {
        "decode_responses": True,
        "socket_connect_timeout": healthcheck.REDIS_CONNECT_TIMEOUT_SECONDS,
        "socket_timeout": healthcheck.REDIS_SOCKET_TIMEOUT_SECONDS,
    }


def test_check_database_uses_bounded_connect_timeout(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _Result:
        def fetchone(self):
            return (1,)

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query: str):
            captured["query"] = query
            return _Result()

    def _connect(url: str, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return _Conn()

    monkeypatch.setattr(healthcheck.psycopg, "connect", _connect)

    healthcheck.check_database("postgresql+psycopg://db/share_sentinel")

    assert captured == {
        "url": "postgresql://db/share_sentinel",
        "kwargs": {
            "connect_timeout": healthcheck.WORKER_DATABASE_CONNECT_TIMEOUT_SECONDS,
            "options": f"-c statement_timeout={healthcheck.WORKER_DATABASE_STATEMENT_TIMEOUT_MS}",
        },
        "query": "SELECT 1",
    }


def test_run_healthcheck_reports_all_checks_ok(tmp_path: Path, monkeypatch) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    heartbeat_path.write_text(json.dumps({"ts": datetime.now(tz=UTC).isoformat()}), encoding="utf-8")

    monkeypatch.setattr(healthcheck, "check_database", lambda _database_url: None)
    monkeypatch.setattr(healthcheck, "check_redis", lambda _redis_url: None)
    monkeypatch.setattr(healthcheck, "check_artifact_storage", lambda _artifact_storage_path: None)

    ok, checks = healthcheck.run_healthcheck("postgresql://db", "redis://redis", str(tmp_path), str(heartbeat_path), timeout_seconds=45)

    assert ok is True
    assert checks == {"heartbeat": "ok", "database": "ok", "redis": "ok", "artifact_storage": "ok"}


def test_run_healthcheck_reports_stale_heartbeat(tmp_path: Path, monkeypatch) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    heartbeat_path.write_text(json.dumps({"ts": (datetime.now(tz=UTC) - timedelta(seconds=60)).isoformat()}), encoding="utf-8")

    monkeypatch.setattr(healthcheck, "check_database", lambda _database_url: None)
    monkeypatch.setattr(healthcheck, "check_redis", lambda _redis_url: None)
    monkeypatch.setattr(healthcheck, "check_artifact_storage", lambda _artifact_storage_path: None)

    ok, checks = healthcheck.run_healthcheck("postgresql://db", "redis://redis", str(tmp_path), str(heartbeat_path), timeout_seconds=45)

    assert ok is False
    assert checks["heartbeat"] == "error"
    assert "heartbeat is stale" in checks["heartbeat_detail"]
    assert checks["database"] == "ok"
    assert checks["redis"] == "ok"
    assert checks["artifact_storage"] == "ok"


def test_check_heartbeat_prefers_independent_process_liveness_timestamp(tmp_path: Path) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    current_time = datetime.now(tz=UTC)
    heartbeat_path.write_text(
        json.dumps(
            {
                "heartbeat_schema_version": 2,
                "ts": (current_time - timedelta(minutes=5)).isoformat(),
                "process_heartbeat_at": current_time.isoformat(),
                "process_status": "alive",
                "main_checkpoint_at": current_time.isoformat(),
                "main_checkpoint_phase": "processing",
                "instance_id": healthcheck.WORKER_INSTANCE_ID,
                "job_progress_at": (current_time - timedelta(minutes=5)).isoformat(),
            }
        ),
        encoding="utf-8",
    )

    healthcheck.check_heartbeat(heartbeat_path, timeout_seconds=45, now=current_time)


def test_check_heartbeat_rejects_stalled_main_loop_despite_fresh_process_liveness(
    tmp_path: Path,
    monkeypatch,
) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    current_time = datetime.now(tz=UTC)
    monkeypatch.setattr(healthcheck, "WORKER_MAIN_LOOP_STALL_TIMEOUT_SECONDS", 120.0)
    heartbeat_path.write_text(
        json.dumps(
            {
                "heartbeat_schema_version": 2,
                "process_heartbeat_at": current_time.isoformat(),
                "process_status": "alive",
                "main_checkpoint_at": (current_time - timedelta(seconds=121)).isoformat(),
                "main_checkpoint_phase": "processing",
                "instance_id": healthcheck.WORKER_INSTANCE_ID,
            }
        ),
        encoding="utf-8",
    )

    try:
        healthcheck.check_heartbeat(heartbeat_path, timeout_seconds=45, now=current_time)
    except RuntimeError as exc:
        assert "main loop is stalled" in str(exc)
        assert "phase=processing" in str(exc)
    else:
        raise AssertionError("fresh daemon liveness masked a stalled main worker")


def test_check_heartbeat_rejects_another_worker_instance(tmp_path: Path, monkeypatch) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    current_time = datetime.now(tz=UTC)
    monkeypatch.setattr(healthcheck, "WORKER_INSTANCE_ID", "worker-a")
    heartbeat_path.write_text(
        json.dumps(
            {
                "heartbeat_schema_version": 2,
                "process_heartbeat_at": current_time.isoformat(),
                "process_status": "alive",
                "main_checkpoint_at": current_time.isoformat(),
                "instance_id": "worker-b",
            }
        ),
        encoding="utf-8",
    )

    try:
        healthcheck.check_heartbeat(heartbeat_path, timeout_seconds=45, now=current_time)
    except RuntimeError as exc:
        assert "belongs to another instance" in str(exc)
    else:
        raise AssertionError("shared heartbeat from another worker instance was accepted")


def test_check_heartbeat_requires_instance_binding_for_schema_v2(tmp_path: Path) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    current_time = datetime.now(tz=UTC)
    heartbeat_path.write_text(
        json.dumps(
            {
                "heartbeat_schema_version": 2,
                "process_heartbeat_at": current_time.isoformat(),
                "process_status": "alive",
                "main_checkpoint_at": current_time.isoformat(),
            }
        ),
        encoding="utf-8",
    )

    try:
        healthcheck.check_heartbeat(heartbeat_path, timeout_seconds=45, now=current_time)
    except RuntimeError as exc:
        assert "instance id is missing" in str(exc)
    else:
        raise AssertionError("schema-v2 heartbeat without instance binding was accepted")


def test_check_heartbeat_keeps_legacy_payload_compatible(tmp_path: Path) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    current_time = datetime.now(tz=UTC)
    heartbeat_path.write_text(
        json.dumps({"ts": current_time.isoformat()}),
        encoding="utf-8",
    )

    healthcheck.check_heartbeat(heartbeat_path, timeout_seconds=45, now=current_time)


def test_check_heartbeat_rejects_invalid_explicit_schema_version(tmp_path: Path) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    current_time = datetime.now(tz=UTC)
    for schema_version in (0, -1, "invalid", True, 2.5, [], {}):
        heartbeat_path.write_text(
            json.dumps(
                {
                    "heartbeat_schema_version": schema_version,
                    "process_heartbeat_at": current_time.isoformat(),
                }
            ),
            encoding="utf-8",
        )

        try:
            healthcheck.check_heartbeat(heartbeat_path, timeout_seconds=45, now=current_time)
        except RuntimeError as exc:
            assert "schema version is invalid" in str(exc)
        else:
            raise AssertionError(f"invalid heartbeat schema version was accepted: {schema_version!r}")


def test_check_heartbeat_rejects_explicitly_stopped_process(tmp_path: Path) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    heartbeat_path.write_text(
        json.dumps(
            {
                "ts": datetime.now(tz=UTC).isoformat(),
                "process_heartbeat_at": datetime.now(tz=UTC).isoformat(),
                "process_status": "stopped",
            }
        ),
        encoding="utf-8",
    )

    try:
        healthcheck.check_heartbeat(heartbeat_path, timeout_seconds=45)
    except RuntimeError as exc:
        assert "reported stopped" in str(exc)
    else:
        raise AssertionError("stopped worker heartbeat was accepted")


def test_run_healthcheck_reports_dependency_failures(tmp_path: Path, monkeypatch) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    heartbeat_path.write_text(json.dumps({"ts": datetime.now(tz=UTC).isoformat()}), encoding="utf-8")

    monkeypatch.setattr(healthcheck, "check_database", lambda _database_url: (_ for _ in ()).throw(RuntimeError("db down")))
    monkeypatch.setattr(healthcheck, "check_redis", lambda _redis_url: (_ for _ in ()).throw(RuntimeError("redis down")))
    monkeypatch.setattr(healthcheck, "check_artifact_storage", lambda _artifact_storage_path: (_ for _ in ()).throw(RuntimeError("storage missing")))

    ok, checks = healthcheck.run_healthcheck("postgresql://db", "redis://redis", str(tmp_path), str(heartbeat_path), timeout_seconds=45)

    assert ok is False
    assert checks["heartbeat"] == "ok"
    assert checks["database"] == "error"
    assert checks["redis"] == "degraded"
    assert checks["artifact_storage"] == "error"


def test_run_healthcheck_stays_available_during_redis_degradation(tmp_path: Path, monkeypatch) -> None:
    heartbeat_path = tmp_path / "worker-heartbeat.json"
    heartbeat_path.write_text(json.dumps({"ts": datetime.now(tz=UTC).isoformat()}), encoding="utf-8")
    monkeypatch.setattr(healthcheck, "check_database", lambda _database_url: None)
    monkeypatch.setattr(
        healthcheck,
        "check_redis",
        lambda _redis_url: (_ for _ in ()).throw(RuntimeError("redis down")),
    )
    monkeypatch.setattr(healthcheck, "check_artifact_storage", lambda _artifact_storage_path: None)

    ok, checks = healthcheck.run_healthcheck(
        "postgresql://db", "redis://redis", str(tmp_path), str(heartbeat_path), timeout_seconds=45
    )

    assert ok is True
    assert checks["redis"] == "degraded"


def test_main_uses_bounded_fallback_for_malformed_health_timeout(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def _run_healthcheck(_database_url, _redis_url, _storage_path, _heartbeat_path, timeout_seconds):
        captured["timeout_seconds"] = timeout_seconds
        return True, {}

    monkeypatch.setenv("WORKER_HEALTH_TIMEOUT_SECONDS", "not-a-number")
    monkeypatch.setattr(healthcheck, "run_healthcheck", _run_healthcheck)

    assert healthcheck.main() == 0
    assert captured["timeout_seconds"] == 45.0
