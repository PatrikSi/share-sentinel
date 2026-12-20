"""Opt-in real SQL corpus for comparison extraction; owns one UUID schema/case.

This cross-component fixture uses the API model metadata and therefore requires
reviewed API+worker development locks, not the standalone worker runtime lock.
"""

import json
import os
import sys
import uuid
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from worker import main


def key(number):
    return f"{number:064x}"


def permissions(number=1):
    return {
        "evidence_available": True,
        "comparable": True,
        "scope_exact": True,
        "comparison_evidence_hash": key(number),
        "comparison_quality_hash": key(99),
    }


@pytest.fixture
def corpus():
    url = os.getenv("WORKER_CONTRACT_TEST_DATABASE_URL") or os.getenv("DEPENDENCY_RESILIENCE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("WORKER_CONTRACT_TEST_DATABASE_URL requires disposable PostgreSQL and union API/worker dev locks")
    sys.path.insert(0, str(Path(__file__).parents[2] / "api"))
    from app.db import Base
    from app.enums import AccessLevel, ResourceType, RunStatus
    from app.models import Endpoint, Item, Project, Resource, RunComparison, ScanRun
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    schema = "worker_contract_" + uuid.uuid4().hex
    with ExitStack() as cleanup:
        admin = create_engine(url, connect_args={"options": "-cstatement_timeout=10000 -clock_timeout=3000"})
        cleanup.callback(admin.dispose)
        with admin.begin() as db:
            db.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            db.execute(text(f'CREATE SCHEMA "{schema}"'))

        def drop():
            with admin.begin() as db:
                db.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))

        cleanup.callback(drop)
        engine = create_engine(
            url,
            connect_args={"options": f"-csearch_path={schema},public"},
            execution_options={"schema_translate_map": {None: schema}},
        )
        cleanup.callback(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine, expire_on_commit=False) as db:
            project = Project(name="Synthetic worker corpus")
            db.add(project)
            db.flush()
            before = ScanRun(project_id=project.id, name="Before", status=RunStatus.COMPLETE)
            after = ScanRun(project_id=project.id, name="After", status=RunStatus.COMPLETE)
            db.add_all([before, after])
            db.flush()
            comparison = RunComparison(
                project_id=project.id,
                baseline_run_id=before.id,
                current_run_id=after.id,
                algorithm_version="synthetic",
                options_hash=key(1),
            )
            db.add(comparison)
            db.flush()
            libraries = []
            for run, current in [(before, False), (after, True)]:
                endpoint = Endpoint(run_id=run.id, endpoint_key="synthetic.invalid")
                db.add(endpoint)
                db.flush()
                for number in [1, 3 if current else 2, 4]:
                    library = number == 4
                    resource = Resource(
                        run_id=run.id,
                        endpoint_id=endpoint.id,
                        resource_type=ResourceType.SHAREPOINT_LIBRARY if library else ResourceType.SMB_SHARE,
                        name=f"Resource{number}",
                        access_level=AccessLevel.READABLE,
                        provider="sharepoint" if library else "smb",
                        provider_resource_id=f"resource{number}",
                        identity_key=key(number),
                        permission_summary=permissions(2 if current and number == 1 else 1),
                    )
                    db.add(resource)
                    db.flush()
                    if library:
                        libraries.append(resource.id)
                        for ordinal in [11, 12, 13, 14, 16 if current else 15, 17]:
                            name = "new.txt" if ordinal == 12 and current else f"item{ordinal}.txt"
                            parent = "new-parent" if ordinal == 11 and current else "parent"
                            item = Item(
                                run_id=run.id,
                                resource_id=resource.id,
                                identity_key=key(ordinal),
                                path=f"/{parent}/{name}",
                                name=name,
                                is_dir=False,
                                deleted=ordinal == 17,
                                size_bytes=2 if ordinal == 13 and current else 1,
                                provider="sharepoint",
                                provider_item_id=f"item{ordinal}",
                                provider_parent_id=parent,
                                permission_summary=permissions(2 if ordinal == 14 and current else 1),
                            )
                            db.add(item)
            db.commit()
        connection = psycopg.connect(
            url.replace("postgresql+psycopg://", "postgresql://", 1),
            options=f"-csearch_path={schema},public -cstatement_timeout=10000 -clock_timeout=3000",
        )
        cleanup.callback(connection.close)
        yield SimpleNamespace(
            connection=connection,
            url=url.replace("postgresql+psycopg://", "postgresql://", 1),
            schema=schema,
            before=str(before.id),
            after=str(after.id),
            comparison=str(comparison.id),
            before_library=libraries[0],
            after_library=libraries[1],
        )


def test_native_recovery_claims_skip_locked_rows_and_preserve_durable_offsets(corpus, monkeypatch):
    db = corpus.connection

    def connect():
        return psycopg.connect(
            corpus.url, options=f"-csearch_path={corpus.schema},public -cstatement_timeout=10000 -clock_timeout=3000"
        )

    monkeypatch.setattr(main, "connect_database", connect)
    db.execute(
        "UPDATE scan_runs SET status='UPLOADED',artifact_key='synthetic/'||id::text,ingest_progress='{}' WHERE id=ANY(%s::uuid[])",
        ([corpus.before, corpus.after],),
    )
    db.commit()
    with connect() as locked:
        locked.execute("SELECT id FROM scan_runs WHERE id=%s FOR UPDATE", (corpus.before,))
        assert [row["run_id"] for row in main.discover_recoverable_runs(limit=1)] == [corpus.after]
        assert main.discover_recoverable_runs(limit=1) == []
    assert [row["run_id"] for row in main.discover_recoverable_runs(limit=1)] == [corpus.before]
    assert main.discover_recoverable_runs(limit=1) == []
    db.execute(
        "UPDATE scan_runs SET ingest_progress=%s::jsonb WHERE id=%s",
        (json.dumps({"heartbeat_at": "2000-01-01T00:00:00Z", "line_offset": 4}), corpus.before),
    )
    db.execute(
        "UPDATE scan_runs SET status='UPLOADED',ingest_progress=%s::jsonb WHERE id=%s",
        (json.dumps({"next_retry_at": "2999-01-01T00:00:00Z"}), corpus.after),
    )
    checkpoints = []
    monkeypatch.setattr(main, "_checkpoint_worker_activity", lambda **values: checkpoints.append(values))
    main._commit_worker_checkpoint(db, phase="synthetic_durable_boundary")
    assert checkpoints == [{"phase": "synthetic_durable_boundary", "progress": True}]
    assert [row["run_id"] for row in main.discover_recoverable_runs(limit=2)] == [corpus.before]
    with connect() as persisted:
        progress = persisted.execute("SELECT ingest_progress FROM scan_runs WHERE id=%s", (corpus.before,)).fetchone()[
            0
        ]
    assert main.parse_offset(progress) == 4 and progress["recovery_claimed_by"] == main.CONSUMER_NAME


def test_native_stream_reclaim_keeps_pending_work_until_acknowledgeable_result(monkeypatch):
    url = os.getenv("WORKER_CONTRACT_TEST_REDIS_URL") or os.getenv("DEPENDENCY_RESILIENCE_TEST_REDIS_URL")
    if not url:
        pytest.skip("WORKER_CONTRACT_TEST_REDIS_URL requires an explicitly owned synthetic Redis")
    import redis

    client = redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
    stream = "worker-contract:" + uuid.uuid4().hex
    monkeypatch.setattr(main, "redis_client", client)
    monkeypatch.setattr(main, "STREAM_NAME", stream)
    monkeypatch.setattr(main, "GROUP_NAME", "synthetic-group")
    monkeypatch.setattr(main, "CONSUMER_NAME", "synthetic-new-worker")
    monkeypatch.setattr(main, "PENDING_IDLE_MS", 0)
    owned = False
    try:
        assert not client.exists(stream)
        main.ensure_group()
        owned = True
        ids = [client.xadd(stream, {"run_id": str(uuid.uuid4())}) for _ in range(12)]
        assert len(client.xreadgroup(main.GROUP_NAME, "synthetic-old-worker", {stream: ">"}, count=12)[0][1]) == 12
        cursor, first = main.claim_stale_messages()
        assert len(first) == 10 and not main.should_ack_stream_result("busy")
        _, second = main.claim_stale_messages(cursor)
        assert len(second) == 2 and {message[0] for message in first + second} == set(ids)
        assert client.xpending(stream, main.GROUP_NAME)["pending"] == 12
        assert main.should_ack_stream_result("complete")
        assert client.xack(stream, main.GROUP_NAME, *ids) == 12
        assert client.xpending(stream, main.GROUP_NAME)["pending"] == 0
        assert main.claim_stale_messages()[1] == []
    finally:
        if owned:
            client.delete(stream)
        client.close()


@pytest.mark.parametrize("interpretable", [True, False])
def test_native_resource_item_batches_resume_deduplicate_and_preserve_evidence_states(corpus, interpretable):
    db = corpus.connection
    compatibility = {
        name: interpretable
        for name in [
            "structural_interpretable",
            "content_interpretable",
            "capability_interpretable",
            "direct_permissions_interpretable",
            "identity_scope_exact",
        ]
    }
    cursor = None
    keys = []
    while True:
        batch = main._comparison_batch_keys(db, corpus.before, corpus.after, cursor, 2)
        if not batch:
            break
        assert len(batch) <= 2 and (cursor is None or min(batch) > cursor)
        main._materialize_comparison_batch(db, corpus.comparison, corpus.before, corpus.after, batch, compatibility)
        assert (
            main._materialize_comparison_batch(db, corpus.comparison, corpus.before, corpus.after, batch, compatibility)
            == 0
        )
        keys.extend(batch)
        cursor = batch[-1]
        progress = {"last_identity_key": cursor, "processed": len(keys), "changes_emitted": len(keys)}
        db.execute(
            "UPDATE run_comparisons SET progress=%s::jsonb WHERE id=%s", (json.dumps(progress), corpus.comparison)
        )
        db.commit()  # A real durable page boundary; reload the stored cursor.
        persisted = db.execute("SELECT progress FROM run_comparisons WHERE id=%s", (corpus.comparison,)).fetchone()[0]
        cursor, processed, emitted = main._comparison_resource_resume_state(persisted, resource_phase_complete=False)
        assert processed == emitted == len(keys)
    assert keys == [key(number) for number in [1, 2, 3, 4]]
    main._ensure_item_candidate_resource_changes(
        db,
        comparison_id=corpus.comparison,
        baseline_run_id=corpus.before,
        current_run_id=corpus.after,
        identity_keys=[key(4)],
    )
    resource_change = db.execute(
        "SELECT id FROM comparison_resource_changes WHERE comparison_id=%s AND identity_key=%s",
        (corpus.comparison, key(4)),
    ).fetchone()[0]
    assert not main._item_identity_is_ambiguous(db, corpus.before_library, corpus.after_library)
    item_cursor = None
    while True:
        batch = main._item_change_batch_keys(db, corpus.before_library, corpus.after_library, item_cursor, 2)
        if not batch:
            break
        assert len(batch) <= 2 and key(17) not in batch
        arguments = {
            "comparison_id": corpus.comparison,
            "resource_change_id": resource_change,
            "before_resource_id": corpus.before_library,
            "after_resource_id": corpus.after_library,
            "provider": "sharepoint",
            "identity_keys": batch,
            "direct_permissions_comparable": interpretable,
        }
        main._materialize_item_change_batch(db, **arguments)
        assert main._materialize_item_change_batch(db, **arguments) == 0
        item_cursor = batch[-1]
        db.commit()
    main._finalize_item_candidate_resources(db, corpus.comparison)
    resources = db.execute(
        """SELECT identity_key,change_type,change_categories,structural_state,access_state,content_state,
        before_snapshot,after_snapshot FROM comparison_resource_changes WHERE comparison_id=%s ORDER BY identity_key""",
        (corpus.comparison,),
    ).fetchall()
    items = db.execute(
        """SELECT identity_key,change_type,evidence_state,change_categories,before_snapshot,after_snapshot
        FROM comparison_item_changes WHERE comparison_id=%s ORDER BY identity_key""",
        (corpus.comparison,),
    ).fetchall()
    kinds = {row[0]: row[1] for row in items}
    assert kinds == {
        key(11): "moved",
        key(12): "renamed",
        key(13): "metadata_changed",
        key(14): "permission_changed" if interpretable else "indeterminate",
        key(15): "removed",
        key(16): "added",
    }
    resource_kinds = {row[0]: row[1] for row in resources}
    assert resource_kinds[key(2)] == ("disappeared" if interpretable else "indeterminate")
    assert resource_kinds[key(3)] == ("appeared" if interpretable else "indeterminate")
    summary = main._item_change_summary(db, corpus.comparison, computed=True, limitations=[])
    assert summary["item_changes"]["total"] == 6 and summary["item_summary_exact"] is interpretable
    output = os.getenv("D1_CORPUS_OUTPUT")
    if output:
        folder = Path(output)
        folder.mkdir(mode=0o700, exist_ok=True)
        (folder / f"comparison-{interpretable}.json").write_text(
            json.dumps(
                {"resources": resources, "items": items, "summary": summary}, sort_keys=True, separators=(",", ":")
            )
            + "\n"
        )
