"""Opt-in process-crash and actual filesystem-permission recovery contracts.

Every case owns one UUID schema and a private temporary artifact directory.
Only the fixture's child process is killed; shared services are never stopped.
"""

import multiprocessing
import os
import time
import uuid
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest


def _retention_until_first_commit(url, schema, policy, storage, pipe):
    from app.maintenance import prune_runs

    with psycopg.connect(url, options=f"-csearch_path={schema},public") as connection:
        assert prune_runs.acquire_global_lock(connection)
        connection.commit()
        plan = prune_runs.load_plan(connection, policy)
        connection.commit()
        original = prune_runs._delete_run_transaction

        def pause_after_durable_delete(*args):
            result = original(*args)
            if result[0] is not None:
                # The real deletion and its audit are already committed. This
                # barrier merely identifies the precise owned crash point.
                pipe.send(("committed", str(result[0].id)))
                pipe.recv()
            return result

        prune_runs._delete_run_transaction = pause_after_durable_delete
        prune_runs.apply_plan(connection, plan, policy, storage_root=Path(storage), project_name="Synthetic recovery")


@pytest.fixture
def recovery_lab(tmp_path):
    url = os.getenv("DEPENDENCY_RESILIENCE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("DEPENDENCY_RESILIENCE_TEST_DATABASE_URL must identify a disposable PostgreSQL database")
    from app.db import Base
    from app.enums import RunStatus
    from app.maintenance.prune_runs import RetentionPolicy
    from app.models import Project, ScanRun
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    schema = "work_recovery_" + uuid.uuid4().hex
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
        storage = tmp_path / "artifacts"
        storage.mkdir(mode=0o700)
        processes = []
        files = {}

        def restore_permissions():
            with ExitStack() as permissions:
                for artifact in files.values():
                    if artifact.parent.exists():
                        permissions.callback(artifact.parent.chmod, 0o700)

        def stop_processes():
            with ExitStack() as children:
                for process in processes:
                    children.callback(stop_process, process)

        def stop_process(process):
            if process.pid is None:
                return
            if process.is_alive():
                process.kill()
            process.join(timeout=5)
            assert not process.is_alive()

        cleanup.callback(restore_permissions)
        cleanup.callback(stop_processes)
        Base.metadata.create_all(engine)
        now = datetime.now(UTC)
        with Session(engine, expire_on_commit=False) as db:
            project = Project(name="Synthetic recovery " + uuid.uuid4().hex)
            foreign = Project(name="Synthetic protected " + uuid.uuid4().hex)
            db.add_all([project, foreign])
            db.flush()
            runs = []
            for scope in (project, foreign):
                for ordinal in range(4):
                    run = ScanRun(
                        project_id=scope.id,
                        name=f"Synthetic run {ordinal}",
                        status=RunStatus.COMPLETE,
                        created_at=now - timedelta(days=120 - ordinal if ordinal < 3 else 1),
                    )
                    db.add(run)
                    db.flush()
                    run.artifact_key = f"projects/{scope.id}/runs/{run.id}/artifact.ndjson"
                    artifact = storage.joinpath(*run.artifact_key.split("/"))
                    artifact.parent.mkdir(parents=True, mode=0o700)
                    artifact.write_bytes(b"synthetic retained artifact\n")
                    run.artifact_size = artifact.stat().st_size
                    old = (now - timedelta(days=10)).timestamp()
                    os.utime(artifact, (old, old))
                    files[str(run.id)] = artifact
                    runs.append(run)
            db.commit()
        policy = RetentionPolicy(
            cutoff=now - timedelta(days=90),
            min_age_days=90,
            max_delete=10,
            preserve_newest_per_project=1,
            preserve_newest_per_source=1,
            project_id=project.id,
        )
        yield SimpleNamespace(
            url=url.replace("postgresql+psycopg://", "postgresql://", 1),
            schema=schema,
            storage=storage,
            policy=policy,
            project=project.id,
            foreign=foreign.id,
            files=files,
            eligible={str(run.id) for run in runs[:3]},
            preserved={str(run.id) for run in runs[3:]},
            processes=processes,
        )


def _connection(lab):
    return psycopg.connect(
        lab.url, options=f"-csearch_path={lab.schema},public -cstatement_timeout=5000 -clock_timeout=3000"
    )


def _reconcile_owned_orphans(connection, lab):
    from app.maintenance import reconcile_artifacts

    references = {
        row[0] for row in connection.execute("SELECT artifact_key FROM scan_runs WHERE artifact_key IS NOT NULL")
    }
    connection.commit()
    orphans, multipart, missing, recent = reconcile_artifacts.scan_candidates(
        lab.storage, references, cutoff=datetime.now(UTC) - timedelta(days=1), max_entries=100
    )
    assert not multipart and not missing and not recent
    expected = {lab.files[run_id].relative_to(lab.storage).as_posix() for run_id in lab.eligible}
    assert {candidate.key for candidate in orphans} <= expected
    deleted, skipped = reconcile_artifacts.delete_candidates(connection, orphans, root=lab.storage, limit=10)
    assert not skipped
    return deleted


def test_sigkill_after_retention_commit_preserves_audited_progress_and_new_plan_recovers_orphan(recovery_lab):
    from app.maintenance import prune_runs

    lab = recovery_lab
    context = multiprocessing.get_context("spawn")
    with ExitStack() as handles:
        parent, child = context.Pipe()
        handles.callback(parent.close)
        handles.callback(child.close)
        process = context.Process(
            target=_retention_until_first_commit,
            args=(lab.url, lab.schema, lab.policy, str(lab.storage), child),
            daemon=True,
        )
        lab.processes.append(process)
        process.start()
        child.close()
        assert parent.poll(15), "owned retention child did not reach its durable deletion"
        kind, deleted_id = parent.recv()
        assert kind == "committed" and deleted_id in lab.eligible
        process.kill()
        process.join(timeout=5)
        assert not process.is_alive() and process.exitcode < 0
    assert lab.files[deleted_id].exists()  # No filesystem cleanup occurred before the crash.
    with _connection(lab) as connection:
        deadline = time.monotonic() + 5
        while not prune_runs.acquire_global_lock(connection):
            connection.rollback()
            assert time.monotonic() < deadline, "crashed process retained its database session lock"
            time.sleep(0.02)
        connection.commit()
        remaining = {str(row[0]) for row in connection.execute("SELECT id FROM scan_runs")}
        assert remaining == (lab.eligible | lab.preserved) - {deleted_id}
        assert (
            connection.execute("SELECT count(*) FROM audit_events WHERE action='RUN_RETENTION_DELETED'").fetchone()[0]
            == 1
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM audit_events WHERE action='RUN_RETENTION_BATCH_COMPLETED'"
            ).fetchone()[0]
            == 0
        )
        plan = prune_runs.load_plan(connection, lab.policy)
        connection.commit()
        assert {str(candidate.id) for candidate in plan.candidates} == lab.eligible - {deleted_id}
        result = prune_runs.apply_plan(
            connection, plan, lab.policy, storage_root=lab.storage, project_name="Synthetic recovery"
        )
        assert result["deleted_count"] == 2 and not result["reconcile_required"]
        assert len(_reconcile_owned_orphans(connection, lab)) == 1
        assert (
            connection.execute("SELECT count(*) FROM audit_events WHERE action='RUN_RETENTION_DELETED'").fetchone()[0]
            == 3
        )
        assert {str(row[0]) for row in connection.execute("SELECT id FROM scan_runs")} == lab.preserved
        prune_runs.release_global_lock(connection)
        connection.commit()
    assert all(not lab.files[identity].exists() for identity in lab.eligible)
    assert all(lab.files[identity].exists() for identity in lab.preserved)


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory permissions are required for an actual unlink failure")
def test_actual_unlink_permission_failure_is_reported_and_reconciliation_converges(recovery_lab):
    from app.maintenance import prune_runs

    if os.geteuid() == 0:
        pytest.skip("Run this native filesystem contract as a non-root user")
    lab = recovery_lab
    for identity in lab.eligible:
        lab.files[identity].parent.chmod(0o500)
    with _connection(lab) as connection:
        assert prune_runs.acquire_global_lock(connection)
        connection.commit()
        plan = prune_runs.load_plan(connection, lab.policy)
        connection.commit()
        result = prune_runs.apply_plan(
            connection, plan, lab.policy, storage_root=lab.storage, project_name="Synthetic recovery"
        )
        assert result["deleted_count"] == 3 and result["reconcile_required"]
        assert result["artifact_cleanup"]["failed"] == 3
        assert all("PermissionError" in failure["error"] for failure in result["artifact_cleanup_failures"])
        assert all(lab.files[identity].exists() for identity in lab.eligible)
        assert (
            connection.execute(
                "SELECT count(*) FROM audit_events WHERE action='RUN_RETENTION_ARTIFACT_CLEANUP' AND metadata->>'outcome'='failed'"
            ).fetchone()[0]
            == 3
        )
        for identity in lab.eligible:
            lab.files[identity].parent.chmod(0o700)
        assert len(_reconcile_owned_orphans(connection, lab)) == 3
        assert {str(row[0]) for row in connection.execute("SELECT id FROM scan_runs")} == lab.preserved
        prune_runs.release_global_lock(connection)
        connection.commit()
    assert all(not lab.files[identity].exists() for identity in lab.eligible)
    assert all(lab.files[identity].exists() for identity in lab.preserved)
