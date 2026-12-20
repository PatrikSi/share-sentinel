"""Owned comparison worker SIGKILL/resume proof, separate from happy SQL corpus."""

import json
import multiprocessing
import os
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

import psycopg
import pytest
import test_comparison_batches_postgres as corpus_support

from worker import main

corpus = corpus_support.corpus


def _comparison_child(url, schema, comparison_id, heartbeat, barrier_phase, pipe):
    def connect():
        return psycopg.connect(
            url, options=f"-csearch_path={schema},public -cstatement_timeout=10000 -clock_timeout=3000"
        )

    main.connect_database = connect
    main.WORKER_HEARTBEAT_PATH = heartbeat
    main.CONSUMER_NAME = "synthetic-comparison-" + str(os.getpid())
    main.COMPARISON_ITEM_BATCH_SIZE = 2
    main.COMPARISON_WORK_QUANTUM_BATCHES = 100
    real_checkpoint = main._commit_worker_checkpoint
    sent = False

    def checkpoint(connection, *, phase, progress=True):
        nonlocal sent
        real_checkpoint(connection, phase=phase, progress=progress)
        if barrier_phase == phase and not sent:
            sent = True
            pipe.send({"state": "committed", "phase": phase})
            pipe.recv()  # Parent kills only this owned process after real commit.

    main._commit_worker_checkpoint = checkpoint
    try:
        for _ in range(10):
            result = main.process_comparison_job({"comparison_id": comparison_id})
            if result == "yielded":
                continue
            pipe.send({"state": "result", "result": result})
            return
        raise AssertionError("owned comparison exceeded bounded dispatch count")
    finally:
        pipe.close()


def stop(process):
    if process.pid is None:
        return
    if process.is_alive():
        process.kill()
    process.join(timeout=5)
    assert not process.is_alive()


def spawn(cleanup, data, comparison_id, tmp_path, barrier=None):
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    cleanup.callback(parent.close)
    cleanup.callback(child.close)
    process = context.Process(
        target=_comparison_child,
        args=(
            data.url,
            data.schema,
            comparison_id,
            str(tmp_path / ("heartbeat-" + uuid.uuid4().hex + ".json")),
            barrier,
            child,
        ),
        daemon=True,
    )
    cleanup.callback(stop, process)
    process.start()
    child.close()
    return process, parent


def terminal(pipe, process):
    assert pipe.poll(20), "owned comparison worker did not report within its deadline"
    result = pipe.recv()
    process.join(timeout=5)
    assert not process.is_alive() and process.exitcode == 0
    assert result == {"state": "result", "result": "complete"}


def rows(connection, identifier):
    resources = connection.execute(
        """SELECT identity_key,change_type,change_categories,structural_state,access_state,content_state,
        before_snapshot,after_snapshot,item_count_before,item_count_after FROM comparison_resource_changes
        WHERE comparison_id=%s ORDER BY identity_key""",
        (identifier,),
    ).fetchall()
    items = connection.execute(
        """SELECT resource.identity_key,item.identity_key,item.change_type,item.evidence_state,
        item.change_categories,item.before_snapshot,item.after_snapshot FROM comparison_item_changes AS item
        JOIN comparison_resource_changes AS resource ON resource.id=item.resource_change_id
        WHERE item.comparison_id=%s ORDER BY resource.identity_key,item.identity_key""",
        (identifier,),
    ).fetchall()
    state = connection.execute(
        "SELECT state,summary,attempt_count FROM run_comparisons WHERE id=%s", (identifier,)
    ).fetchone()
    policy = connection.execute(
        """SELECT id::text,configuration_revision,configuration_hash,configuration,legacy_default
        FROM policy_evaluation_snapshots WHERE comparison_id=%s""",
        (identifier,),
    ).fetchall()
    audits = connection.execute(
        "SELECT action,count(*) FROM audit_events WHERE object_type='run_comparison' AND object_id=%s GROUP BY action ORDER BY action",
        (identifier,),
    ).fetchall()
    return {"resources": resources, "items": items, "state": state, "policy": policy, "audits": audits}


@pytest.mark.skipif(os.name != "posix", reason="Actual owned SIGKILL proof requires POSIX")
@pytest.mark.parametrize("phase", ["comparison_resource_batch", "comparison_item_batch"])
def test_actual_comparison_worker_recovers_committed_resource_and_item_batches_without_duplicates(
    corpus, tmp_path, phase
):
    data = corpus
    db = data.connection
    # Keep this crash proof Graph-only so absent SMB-server attestation cannot
    # intentionally disable item history. Happy corpus separately covers SMB.
    db.execute("UPDATE resources SET provider='sharepoint',resource_type='sharepoint_library'")
    compatibility = {
        "status": "compatible",
        "structural_interpretable": True,
        "content_interpretable": True,
        "access_interpretable": False,
        "capability_interpretable": False,
        "direct_permissions_interpretable": True,
        "smb_identity_required": False,
        "reasons": [],
    }
    db.execute(
        "UPDATE run_comparisons SET algorithm_version=%s,compatibility=%s::jsonb WHERE id=%s",
        (main.COMPARISON_ALGORITHM_VERSION, json.dumps(compatibility), data.comparison),
    )
    crash_id = str(uuid.uuid4())
    db.execute(
        """INSERT INTO run_comparisons(id,project_id,baseline_run_id,current_run_id,algorithm_version,options_hash,compatibility)
        SELECT %s,project_id,baseline_run_id,current_run_id,algorithm_version,%s,compatibility FROM run_comparisons WHERE id=%s""",
        (crash_id, "2" * 64, data.comparison),
    )
    db.execute(
        "INSERT INTO policy_configuration_runtime(singleton,cutover_at) VALUES(true,now()-interval '1 day') ON CONFLICT(singleton) DO NOTHING"
    )
    db.commit()
    with ExitStack() as cleanup:
        control, control_pipe = spawn(cleanup, data, data.comparison, tmp_path)
        terminal(control_pipe, control)
        expected = rows(db, data.comparison)
        assert expected["state"][0] == "complete" and len(expected["items"]) == 6
        assert expected["state"][2] == 1 and len(expected["policy"]) == 1 and expected["policy"][0][4] is False
        worker, pipe = spawn(cleanup, data, crash_id, tmp_path, phase)
        assert pipe.poll(20), "owned comparison worker did not reach committed barrier"
        assert pipe.recv() == {"state": "committed", "phase": phase}
        before = rows(db, crash_id)
        assert before["state"][0] == "running" and len(before["policy"]) == 1
        assert before["resources"] and (
            len(before["items"]) == 2 if phase == "comparison_item_batch" else not before["items"]
        )
        progress = db.execute("SELECT progress FROM run_comparisons WHERE id=%s", (crash_id,)).fetchone()[0]
        if phase == "comparison_item_batch":
            assert progress["last_item_identity_key"] and progress["item_changes_emitted"] == 2
        else:
            assert progress["last_identity_key"] and progress["processed"] == 4
        worker.kill()
        worker.join(timeout=5)
        assert not worker.is_alive() and worker.exitcode < 0
        deadline = time.monotonic() + 5
        while True:
            with psycopg.connect(data.url, options=f"-csearch_path={data.schema},public") as lock:
                available = lock.execute(
                    "SELECT pg_try_advisory_lock(%s)", (main.advisory_lock_key(crash_id),)
                ).fetchone()[0]
                if available:
                    lock.execute("SELECT pg_advisory_unlock(%s)", (main.advisory_lock_key(crash_id),))
                    break
            assert time.monotonic() < deadline
            time.sleep(0.02)
        resumed, resumed_pipe = spawn(cleanup, data, crash_id, tmp_path)
        terminal(resumed_pipe, resumed)
        actual = rows(db, crash_id)
        assert actual["resources"] == expected["resources"] and actual["items"] == expected["items"]
        assert actual["state"] == expected["state"] and actual["audits"] == expected["audits"] == [
            ("COMPARISON_COMPLETED", 1)
        ]
        assert actual["policy"] == before["policy"] and actual["policy"][0][1:] == expected["policy"][0][1:]
        assert len(actual["resources"]) == len({row[0] for row in actual["resources"]})
        assert len(actual["items"]) == len({row[0:2] for row in actual["items"]})
        duplicate, duplicate_pipe = spawn(cleanup, data, crash_id, tmp_path)
        assert duplicate_pipe.poll(20) and duplicate_pipe.recv() == {"state": "result", "result": "ignored"}
        duplicate.join(timeout=5)
        assert not duplicate.is_alive() and duplicate.exitcode == 0
        assert rows(db, crash_id) == actual
    output = os.getenv("D1_RECOVERY_OUTPUT")
    if output:
        folder = Path(output)
        folder.mkdir(mode=0o700, exist_ok=True)
        (folder / (phase + ".json")).write_text(
            json.dumps(
                {
                    "phase": phase,
                    "policy_snapshot_preserved": True,
                    "resource_rows": len(actual["resources"]),
                    "item_rows": len(actual["items"]),
                    "attempt_count": actual["state"][2],
                    "completion_audits": 1,
                    "actual_sigkill": True,
                    "duplicate_dispatch_ignored": True,
                },
                sort_keys=True,
            )
            + "\n"
        )
