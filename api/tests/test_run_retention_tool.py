from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.maintenance import prune_runs


def _candidate(
    *,
    run_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    source_id: uuid.UUID | None = None,
    status: str = "COMPLETE",
    created_at: datetime | None = None,
    artifact_key: str | None = "projects/p/runs/r/artifact.ndjson",
) -> prune_runs.RunCandidate:
    return prune_runs.RunCandidate(
        id=run_id or uuid.uuid4(),
        project_id=project_id or uuid.uuid4(),
        project_name="Security Operations",
        source_id=source_id,
        name="nightly collection",
        status=status,
        created_at=created_at or datetime.now(tz=UTC) - timedelta(days=120),
        artifact_key=artifact_key,
        artifact_size=123,
        project_rank=8,
        source_rank=4 if source_id else None,
    )


def _policy(**overrides) -> prune_runs.RetentionPolicy:
    values = {
        "cutoff": datetime.now(tz=UTC) - timedelta(days=90),
        "min_age_days": 90,
        "max_delete": 100,
        "preserve_newest_per_project": 5,
        "preserve_newest_per_source": 2,
        "project_id": None,
    }
    values.update(overrides)
    return prune_runs.RetentionPolicy(**values)


class _Result:
    def __init__(self, *, row=None, rows=None):
        self._row = row
        self._rows = list(rows or [])

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class _RevalidationConnection:
    def __init__(
        self,
        current: prune_runs.RunCandidate,
        *,
        advisory_lock: bool = True,
        protected_project: set[uuid.UUID] | None = None,
        protected_source: set[uuid.UUID] | None = None,
        source_last_run_id: uuid.UUID | None = None,
        source_last_comparison: bool = False,
        run_findings_state: str = "",
        direct_findings: list[tuple[uuid.UUID, str]] | None = None,
        comparisons: list[tuple[uuid.UUID, str, str]] | None = None,
        comparison_findings: list[tuple[uuid.UUID, str]] | None = None,
    ) -> None:
        self.current = current
        self.advisory_lock = advisory_lock
        self.protected_project = protected_project or set()
        self.protected_source = protected_source or set()
        self.source_last_run_id = source_last_run_id
        self.source_last_comparison = source_last_comparison
        self.run_findings_state = run_findings_state
        self.direct_findings = direct_findings or []
        self.comparisons = comparisons or []
        self.comparison_findings = comparison_findings or []
        self.queries: list[str] = []

    def execute(self, query, params=None):
        normalized = " ".join(str(query).split())
        self.queries.append(normalized)
        if "pg_try_advisory_xact_lock" in normalized:
            return _Result(row=(self.advisory_lock,))
        if "JOIN projects AS project" in normalized and "FOR UPDATE OF run" in normalized:
            current = self.current
            return _Result(
                row=(
                    current.id,
                    current.project_id,
                    current.project_name,
                    current.source_id,
                    current.name,
                    current.status,
                    current.created_at,
                    current.artifact_key,
                    current.artifact_size,
                    0,
                    None,
                )
            )
        if "FROM findings" in normalized and "latest_run_id" in normalized:
            return _Result(rows=self.direct_findings)
        if "SELECT ingest_progress" in normalized:
            return _Result(row=(self.run_findings_state,))
        if "FROM collection_sources" in normalized and "WHERE last_run_id = %s" in normalized:
            rows = [(uuid.uuid4(),)] if self.source_last_run_id == self.current.id else []
            return _Result(rows=rows)
        if "last_comparison_id = ANY" in normalized:
            return _Result(rows=[(uuid.uuid4(),)] if self.source_last_comparison else [])
        if "FROM run_comparisons" in normalized and "FOR UPDATE" in normalized:
            return _Result(rows=self.comparisons)
        if "FROM findings" in normalized and "latest_comparison_id" in normalized:
            return _Result(rows=self.comparison_findings)
        if "WHERE project_id = %s" in normalized:
            return _Result(rows=[(run_id,) for run_id in self.protected_project])
        if "WHERE source_id = %s" in normalized:
            return _Result(rows=[(run_id,) for run_id in self.protected_source])
        raise AssertionError(f"unexpected SQL: {normalized}")


def test_parse_args_is_dry_run_with_conservative_safeguards() -> None:
    args = prune_runs.parse_args([])

    assert args.apply is False
    assert args.min_age_days == 90
    assert args.max_delete == 100
    assert args.preserve_newest_per_project == 5
    assert args.preserve_newest_per_source == 2


@pytest.mark.parametrize(
    "argv",
    [
        ["--apply"],
        ["--apply", "--confirm", "yes"],
        ["--confirm", prune_runs.APPLY_CONFIRMATION],
        ["--min-age-days", "0"],
        ["--max-delete", "1001"],
        ["--preserve-newest-per-project", "0"],
        ["--preserve-newest-per-source", "0"],
    ],
)
def test_parse_args_rejects_unsafe_deletion_inputs(argv) -> None:
    with pytest.raises(SystemExit):
        prune_runs.parse_args(argv)


def test_parse_args_requires_exact_apply_confirmation() -> None:
    args = prune_runs.parse_args(
        [
            "--apply",
            "--confirm",
            prune_runs.APPLY_CONFIRMATION,
            "--reviewed-plan-sha256",
            "a" * 64,
            "--project-id",
            "18a289ef-bfa1-4ac3-9d6b-5791f990c54e",
        ]
    )

    assert args.apply is True
    assert args.project_id == uuid.UUID("18a289ef-bfa1-4ac3-9d6b-5791f990c54e")


def test_apply_requires_reviewed_plan_and_explicit_global_scope() -> None:
    base = [
        "--apply",
        "--confirm",
        prune_runs.APPLY_CONFIRMATION,
        "--reviewed-plan-sha256",
        "a" * 64,
    ]
    with pytest.raises(SystemExit):
        prune_runs.parse_args(base)

    args = prune_runs.parse_args([*base, "--all-projects"])
    assert args.all_projects is True


def test_plan_fingerprint_binds_policy_and_exact_ordered_candidates() -> None:
    first = _candidate(run_id=uuid.UUID(int=1))
    second = _candidate(run_id=uuid.UUID(int=2), project_id=first.project_id)
    policy = _policy()
    plan = prune_runs.RetentionPlan((first, second), eligible_total=2, protected_counts={})

    fingerprint = prune_runs.plan_sha256(plan, policy)

    assert len(fingerprint) == 64
    assert prune_runs.plan_sha256(plan, policy) == fingerprint
    assert (
        prune_runs.plan_sha256(
            prune_runs.RetentionPlan((second, first), eligible_total=2, protected_counts={}),
            policy,
        )
        != fingerprint
    )
    assert prune_runs.plan_sha256(plan, _policy(max_delete=99)) != fingerprint


@pytest.mark.parametrize(
    ("project_id", "expected_scope"),
    [
        (uuid.UUID("18a289ef-bfa1-4ac3-9d6b-5791f990c54e"), "--project-id 18a289ef-bfa1-4ac3-9d6b-5791f990c54e"),
        (None, "--all-projects"),
    ],
)
def test_dry_run_follow_up_preserves_policy_and_explicit_scope(
    project_id: uuid.UUID | None,
    expected_scope: str,
    capsys,
) -> None:
    policy = _policy(
        min_age_days=181,
        max_delete=27,
        preserve_newest_per_project=11,
        preserve_newest_per_source=4,
        project_id=project_id,
    )
    candidate = _candidate(project_id=project_id or uuid.uuid4())
    plan = prune_runs.RetentionPlan((candidate,), eligible_total=1, protected_counts={})
    report = prune_runs._base_report(policy, plan, applied=False)

    prune_runs._print_report(report, json_output=False)

    output = capsys.readouterr().out
    assert "--min-age-days 181" in output
    assert "--max-delete 27" in output
    assert "--preserve-newest-per-project 11" in output
    assert "--preserve-newest-per-source 4" in output
    assert expected_scope in output
    assert f"--reviewed-plan-sha256 {report['plan_sha256']}" in output
    assert "--apply --confirm DELETE-ELIGIBLE-RUNS" in output
    assert output.rstrip().endswith("--json")


def test_load_plan_preserves_database_order_and_reports_truncation() -> None:
    first = _candidate(created_at=datetime(2025, 1, 1, tzinfo=UTC))
    second = _candidate(created_at=datetime(2025, 1, 2, tzinfo=UTC))

    def row(candidate, eligible_total):
        return (
            candidate.id,
            candidate.project_id,
            candidate.project_name,
            candidate.source_id,
            candidate.name,
            candidate.status,
            candidate.created_at,
            candidate.artifact_key,
            candidate.artifact_size,
            candidate.project_rank,
            candidate.source_rank,
            eligible_total,
        )

    class _Connection:
        def __init__(self):
            self.params = None

        def execute(self, query, params):
            assert "ORDER BY selected.created_at ASC NULLS LAST" in query
            self.params = params
            return _Result(
                rows=[
                    (*row(first, 7), {"source_last_run": 2}),
                    (*row(second, 7), {"source_last_run": 2}),
                ]
            )

    connection = _Connection()
    policy = _policy(max_delete=2)
    plan = prune_runs.load_plan(connection, policy)

    assert plan.candidates == (first, second)
    assert plan.eligible_total == 7
    assert plan.truncated is True
    assert plan.protected_counts == {"source_last_run": 2}
    assert connection.params[-1] == 2
    assert connection.params[3] == list(prune_runs.ACTIVE_DERIVED_WORK_STATES)
    assert connection.params[4] == list(prune_runs.ACTIVE_DERIVED_WORK_STATES)


def test_load_plan_reports_protections_even_when_nothing_is_deletable() -> None:
    class _Connection:
        def execute(self, _query, _params):
            return _Result(
                rows=[
                    (
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        0,
                        {
                            "live_finding_latest_run": 3,
                            "preserve_newest_project": 4,
                        },
                    )
                ]
            )

    plan = prune_runs.load_plan(_Connection(), _policy())

    assert plan.candidates == ()
    assert plan.eligible_total == 0
    assert plan.protected_counts == {
        "live_finding_latest_run": 3,
        "preserve_newest_project": 4,
    }


def test_revalidation_rejects_busy_nonterminal_recent_and_wrong_project_runs() -> None:
    candidate = _candidate()
    current_policy = _policy(project_id=candidate.project_id)

    current, reason = prune_runs.lock_and_revalidate_candidate(
        _RevalidationConnection(candidate, advisory_lock=False),
        candidate,
        current_policy,
    )
    assert current is None and reason == "run_busy"

    for changed, expected in (
        (_candidate(run_id=candidate.id, project_id=candidate.project_id, status="INGESTING"), "status_changed"),
        (
            _candidate(
                run_id=candidate.id,
                project_id=candidate.project_id,
                created_at=datetime.now(tz=UTC),
            ),
            "age_changed",
        ),
        (_candidate(run_id=candidate.id), "project_changed"),
    ):
        current, reason = prune_runs.lock_and_revalidate_candidate(
            _RevalidationConnection(changed),
            candidate,
            current_policy,
        )
        assert current is None and reason == expected


def test_revalidation_locks_and_preserves_newest_project_and_source_runs() -> None:
    source_id = uuid.uuid4()
    candidate = _candidate(source_id=source_id)

    current, reason = prune_runs.lock_and_revalidate_candidate(
        _RevalidationConnection(candidate, protected_project={candidate.id}),
        candidate,
        _policy(),
    )
    assert current is None and reason == "protected_newest_project"

    current, reason = prune_runs.lock_and_revalidate_candidate(
        _RevalidationConnection(candidate, source_last_run_id=candidate.id),
        candidate,
        _policy(),
    )
    assert current is None and reason == "protected_source_last_run"

    current, reason = prune_runs.lock_and_revalidate_candidate(
        _RevalidationConnection(candidate, protected_source={candidate.id}),
        candidate,
        _policy(),
    )
    assert current is None and reason == "protected_newest_source"

    current, reason = prune_runs.lock_and_revalidate_candidate(
        _RevalidationConnection(candidate),
        candidate,
        _policy(),
    )
    assert current is not None
    assert current.id == candidate.id
    assert current.project_id == candidate.project_id
    assert current.source_id == candidate.source_id
    assert current.status == candidate.status
    assert reason is None


def test_revalidation_preserves_current_source_comparison_runs() -> None:
    candidate = _candidate()
    connection = _RevalidationConnection(
        candidate,
        source_last_comparison=True,
        comparisons=[(uuid.uuid4(), "complete", "")],
    )

    current, reason = prune_runs.lock_and_revalidate_candidate(
        connection,
        candidate,
        _policy(),
    )

    assert current is None
    assert reason == "protected_source_last_comparison"
    comparison_lock_index = next(
        index for index, query in enumerate(connection.queries)
        if "FROM run_comparisons" in query and "FOR UPDATE" in query
    )
    source_pointer_index = next(
        index for index, query in enumerate(connection.queries)
        if "last_comparison_id = ANY" in query
    )
    assert comparison_lock_index < source_pointer_index


@pytest.mark.parametrize("state", sorted(prune_runs.ACTIVE_DERIVED_WORK_STATES))
def test_revalidation_preserves_run_with_active_finding_evaluation(state: str) -> None:
    candidate = _candidate(source_id=uuid.uuid4())

    current, reason = prune_runs.lock_and_revalidate_candidate(
        _RevalidationConnection(candidate, run_findings_state=state),
        candidate,
        _policy(),
    )

    assert current is None
    assert reason == "active_run_findings_evaluation"


@pytest.mark.parametrize("state", sorted(prune_runs.ACTIVE_DERIVED_WORK_STATES))
def test_revalidation_preserves_comparison_with_active_finding_evaluation(state: str) -> None:
    candidate = _candidate()

    current, reason = prune_runs.lock_and_revalidate_candidate(
        _RevalidationConnection(
            candidate,
            comparisons=[(uuid.uuid4(), "complete", state)],
        ),
        candidate,
        _policy(),
    )

    assert current is None
    assert reason == "active_comparison_findings_evaluation"


def test_stale_derived_work_metadata_on_ineligible_workflows_does_not_retain_forever() -> None:
    failed_run = _candidate(status="FAILED", source_id=uuid.uuid4())
    current, reason = prune_runs.lock_and_revalidate_candidate(
        _RevalidationConnection(failed_run, run_findings_state="retrying"),
        failed_run,
        _policy(),
    )
    assert current is not None and reason is None

    complete_run = _candidate()
    current, reason = prune_runs.lock_and_revalidate_candidate(
        _RevalidationConnection(
            complete_run,
            comparisons=[(uuid.uuid4(), "failed", "retrying")],
        ),
        complete_run,
        _policy(),
    )
    assert current is not None and reason is None


@pytest.mark.parametrize(
    ("connection", "expected"),
    [
        (
            lambda candidate: _RevalidationConnection(
                candidate,
                direct_findings=[(uuid.uuid4(), "open")],
            ),
            "live_finding_latest_run",
        ),
        (
            lambda candidate: _RevalidationConnection(
                candidate,
                comparisons=[(uuid.uuid4(), "running", "")],
            ),
            "active_comparison",
        ),
        (
            lambda candidate: _RevalidationConnection(
                candidate,
                comparisons=[(uuid.uuid4(), "complete", "")],
                comparison_findings=[(uuid.uuid4(), "acknowledged")],
            ),
            "live_finding_latest_comparison",
        ),
    ],
)
def test_revalidation_protects_live_finding_and_comparison_evidence(connection, expected) -> None:
    candidate = _candidate()

    current, reason = prune_runs.lock_and_revalidate_candidate(
        connection(candidate),
        candidate,
        _policy(),
    )

    assert current is None
    assert reason == expected


def test_resolved_finding_does_not_retain_run_forever() -> None:
    candidate = _candidate()
    connection = _RevalidationConnection(
        candidate,
        direct_findings=[(uuid.uuid4(), "resolved")],
        comparisons=[(uuid.uuid4(), "complete", "")],
        comparison_findings=[(uuid.uuid4(), "resolved")],
    )

    current, reason = prune_runs.lock_and_revalidate_candidate(connection, candidate, _policy())

    assert current is not None
    assert reason is None


def test_cleanup_artifact_deletes_regular_file_and_prunes_empty_parents(tmp_path) -> None:
    run_id = uuid.uuid4()
    artifact = tmp_path / "projects" / "p" / "runs" / "r" / "artifact.ndjson"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"artifact")

    result = prune_runs.cleanup_artifact(
        tmp_path,
        run_id,
        "projects/p/runs/r/artifact.ndjson",
    )

    assert result.outcome == "deleted"
    assert not artifact.exists()
    assert not artifact.parent.exists()


def test_cleanup_artifact_never_follows_symlinked_parent(tmp_path) -> None:
    root = tmp_path / "artifacts"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "artifact.ndjson"
    outside_file.write_bytes(b"must survive")
    (root / "linked").symlink_to(outside, target_is_directory=True)

    result = prune_runs.cleanup_artifact(root, uuid.uuid4(), "linked/artifact.ndjson")

    assert result.outcome == "failed"
    assert outside_file.read_bytes() == b"must survive"


def test_cleanup_artifact_reports_replaced_file_without_removing_it(tmp_path, monkeypatch) -> None:
    artifact = tmp_path / "artifact.ndjson"
    artifact.write_bytes(b"original")

    def replace_then_reject(root, candidate):
        artifact.unlink()
        artifact.write_bytes(b"replacement")
        raise prune_runs.CandidateChangedError("candidate changed after scan")

    monkeypatch.setattr(prune_runs, "_unlink_candidate", replace_then_reject)
    result = prune_runs.cleanup_artifact(tmp_path, uuid.uuid4(), "artifact.ndjson")

    assert result.outcome == "changed"
    assert artifact.read_bytes() == b"replacement"


def test_cleanup_artifact_reports_symlink_replacement_as_changed(tmp_path, monkeypatch) -> None:
    artifact = tmp_path / "artifact.ndjson"
    artifact.write_bytes(b"original")
    outside = tmp_path / "outside.ndjson"
    outside.write_bytes(b"outside")

    def replace_with_symlink_then_reject(root, candidate):
        artifact.unlink()
        artifact.symlink_to(outside)
        raise prune_runs.CandidateChangedError("candidate changed after scan")

    monkeypatch.setattr(prune_runs, "_unlink_candidate", replace_with_symlink_then_reject)
    result = prune_runs.cleanup_artifact(tmp_path, uuid.uuid4(), "artifact.ndjson")

    assert result.outcome == "changed"
    assert artifact.is_symlink()
    assert outside.read_bytes() == b"outside"


def test_cleanup_artifact_preserves_duplicate_database_reference(tmp_path) -> None:
    artifact = tmp_path / "artifact.ndjson"
    artifact.write_bytes(b"shared")
    checked: list[str] = []

    result = prune_runs.cleanup_artifact(
        tmp_path,
        uuid.uuid4(),
        "artifact.ndjson",
        lambda key: checked.append(key) or True,
    )

    assert result.outcome == "referenced"
    assert checked == ["artifact.ndjson"]
    assert artifact.read_bytes() == b"shared"


def test_cleanup_artifact_fails_closed_when_reference_check_is_unavailable(tmp_path) -> None:
    artifact = tmp_path / "artifact.ndjson"
    artifact.write_bytes(b"must survive")

    def unavailable(_key: str) -> bool:
        raise TimeoutError("database response deadline exceeded")

    result = prune_runs.cleanup_artifact(
        tmp_path,
        uuid.uuid4(),
        "artifact.ndjson",
        unavailable,
    )

    assert result.outcome == "failed"
    assert "reference check failed" in str(result.error)
    assert artifact.read_bytes() == b"must survive"


def test_retention_run_lock_key_matches_worker_lock_contract() -> None:
    from app.locking import lock_worker_job

    run_id = uuid.UUID("ffffffff-ffff-4fff-8fff-ffffffffffff")

    class _LockConnection:
        def __init__(self):
            self.keys = []

        def execute(self, _query, params):
            self.keys.append(params["key"] if isinstance(params, dict) else params[0])
            return _Result(row=(True,))

    worker_connection = _LockConnection()
    retention_connection = _LockConnection()
    lock_worker_job(worker_connection, run_id)
    assert prune_runs._try_lock_run(retention_connection, run_id)

    expected = run_id.int % (2**63 - 1)
    assert worker_connection.keys == [expected]
    assert retention_connection.keys == [expected]


def test_per_run_lock_contention_is_skipped_without_aborting_batch(monkeypatch) -> None:
    candidate = _candidate()

    class _LockBusy(Exception):
        sqlstate = "55P03"

    class _Connection:
        def __init__(self):
            self.rollbacks = 0

        def execute(self, _query, _params):
            return _Result(row=(None,))

        def rollback(self):
            self.rollbacks += 1

    connection = _Connection()
    monkeypatch.setattr(
        prune_runs,
        "lock_and_revalidate_candidate",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(_LockBusy()),
    )

    current, reason = prune_runs._delete_run_transaction(
        connection,
        candidate,
        _policy(),
        uuid.uuid4(),
    )

    assert current is None
    assert reason == "database_lock_busy"
    assert connection.rollbacks == 1


def test_audit_summaries_are_deterministic_and_bounded() -> None:
    values = [uuid.UUID(int=value) for value in range(1, 80)]
    first = prune_runs._bounded_id_summary(reversed(values))
    second = prune_runs._bounded_id_summary(values)

    assert first == second
    assert first["count"] == 79
    assert len(first["sample"]) == prune_runs.AUDIT_RUN_ID_SAMPLE_LIMIT
    assert first["sample_truncated"] is True
    assert len(first["sha256"]) == 64


@pytest.mark.skipif(
    not os.getenv("RUN_RETENTION_TEST_DATABASE_URL"),
    reason="set RUN_RETENTION_TEST_DATABASE_URL to exercise PostgreSQL locking and cascades",
)
def test_postgresql_retention_deletes_only_old_unprotected_terminal_run(tmp_path) -> None:
    import psycopg

    database_url = prune_runs._database_url(os.environ["RUN_RETENTION_TEST_DATABASE_URL"])
    schema = f"run_retention_test_{uuid.uuid4().hex}"
    project_id = uuid.uuid4()
    source_id = uuid.uuid4()
    now = datetime.now(tz=UTC)
    newest_id = uuid.uuid4()
    eligible_id = uuid.uuid4()
    active_id = uuid.uuid4()
    shared_reference_id = uuid.uuid4()
    finding_run_id = uuid.uuid4()
    comparison_run_id = uuid.uuid4()
    source_comparison_run_id = uuid.uuid4()
    artifact_key = f"projects/{project_id}/runs/{eligible_id}/artifact.ndjson"
    artifact = tmp_path.joinpath(*Path(artifact_key).parts)
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"artifact")

    connection = psycopg.connect(database_url)
    try:
        connection.execute(f'CREATE SCHEMA "{schema}"')
        connection.execute(f'SET search_path TO "{schema}"')
        connection.execute("CREATE TABLE projects (id uuid PRIMARY KEY, name varchar(255) NOT NULL)")
        connection.execute(
            """
            CREATE TABLE scan_runs (
                id uuid PRIMARY KEY,
                project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                source_id uuid,
                name varchar(255) NOT NULL,
                status varchar(32) NOT NULL,
                created_at timestamptz NOT NULL,
                artifact_key varchar(512),
                artifact_size bigint,
                ingest_progress jsonb NOT NULL DEFAULT '{}'::jsonb
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE collection_sources (
                id uuid PRIMARY KEY,
                last_run_id uuid REFERENCES scan_runs(id) ON DELETE SET NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE run_comparisons (
                id uuid PRIMARY KEY,
                baseline_run_id uuid NOT NULL REFERENCES scan_runs(id) ON DELETE CASCADE,
                current_run_id uuid NOT NULL REFERENCES scan_runs(id) ON DELETE CASCADE,
                state varchar(24) NOT NULL,
                summary jsonb NOT NULL DEFAULT '{}'::jsonb
            )
            """
        )
        connection.execute(
            """
            ALTER TABLE collection_sources
            ADD COLUMN last_comparison_id uuid
            REFERENCES run_comparisons(id) ON DELETE SET NULL
            """
        )
        connection.execute(
            """
            CREATE TABLE findings (
                id uuid PRIMARY KEY,
                status varchar(24) NOT NULL,
                latest_run_id uuid REFERENCES scan_runs(id) ON DELETE SET NULL,
                latest_comparison_id uuid REFERENCES run_comparisons(id) ON DELETE SET NULL
            )
            """
        )
        connection.execute(
            "CREATE TABLE run_children (id bigint PRIMARY KEY, run_id uuid REFERENCES scan_runs(id) ON DELETE CASCADE)"
        )
        connection.execute(
            """
            CREATE TABLE audit_events (
                id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                project_id uuid,
                project_ref uuid,
                project_name_snapshot varchar(255),
                action varchar(120) NOT NULL,
                object_type varchar(80) NOT NULL,
                object_id varchar(255) NOT NULL,
                metadata jsonb NOT NULL
            )
            """
        )
        connection.execute("INSERT INTO projects (id, name) VALUES (%s, 'SOC')", (project_id,))
        run_rows = [
            (newest_id, project_id, source_id, "newest", "COMPLETE", now - timedelta(days=5), None, None),
            (
                eligible_id,
                project_id,
                source_id,
                "old terminal",
                "FAILED",
                now - timedelta(days=120),
                artifact_key,
                len(b"artifact"),
            ),
            (active_id, project_id, source_id, "active", "INGESTING", now - timedelta(days=130), None, None),
            (
                shared_reference_id,
                project_id,
                None,
                "corrupt duplicate pointer",
                "PENDING_UPLOAD",
                now,
                artifact_key,
                len(b"artifact"),
            ),
            (
                finding_run_id,
                project_id,
                source_id,
                "live finding evidence",
                "COMPLETE",
                now - timedelta(days=140),
                None,
                None,
            ),
            (
                comparison_run_id,
                project_id,
                source_id,
                "live comparison evidence",
                "COMPLETE",
                now - timedelta(days=150),
                None,
                None,
            ),
            (
                source_comparison_run_id,
                project_id,
                source_id,
                "current source comparison evidence",
                "COMPLETE",
                now - timedelta(days=160),
                None,
                None,
            ),
        ]
        with connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO scan_runs (
                    id, project_id, source_id, name, status, created_at, artifact_key, artifact_size
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                run_rows,
            )
        connection.execute("INSERT INTO run_children (id, run_id) VALUES (1, %s)", (eligible_id,))
        connection.execute(
            "INSERT INTO collection_sources (id, last_run_id) VALUES (%s, %s)",
            (source_id, newest_id),
        )
        comparison_id = uuid.uuid4()
        source_comparison_id = uuid.uuid4()
        connection.execute(
            """
            INSERT INTO run_comparisons (id, baseline_run_id, current_run_id, state)
            VALUES (%s, %s, %s, 'complete')
            """,
            (comparison_id, comparison_run_id, newest_id),
        )
        connection.execute(
            """
            INSERT INTO run_comparisons (id, baseline_run_id, current_run_id, state)
            VALUES (%s, %s, %s, 'complete')
            """,
            (source_comparison_id, source_comparison_run_id, newest_id),
        )
        connection.execute(
            "UPDATE collection_sources SET last_comparison_id = %s WHERE id = %s",
            (source_comparison_id, source_id),
        )
        connection.execute(
            """
            INSERT INTO findings (id, status, latest_run_id, latest_comparison_id)
            VALUES
                (%s, 'open', %s, NULL),
                (%s, 'acknowledged', NULL, %s),
                (%s, 'resolved', %s, NULL)
            """,
            (
                uuid.uuid4(),
                finding_run_id,
                uuid.uuid4(),
                comparison_id,
                uuid.uuid4(),
                eligible_id,
            ),
        )
        connection.commit()

        assert prune_runs.acquire_global_lock(connection)
        connection.commit()
        contender = psycopg.connect(database_url)
        try:
            assert not prune_runs.acquire_global_lock(contender)
            contender.rollback()
        finally:
            contender.close()
        policy = _policy(
            cutoff=now - timedelta(days=90),
            max_delete=10,
            preserve_newest_per_project=1,
            preserve_newest_per_source=1,
            project_id=project_id,
        )
        plan = prune_runs.load_plan(connection, policy)
        connection.commit()
        assert [candidate.id for candidate in plan.candidates] == [eligible_id]
        assert plan.protected_counts["live_finding_latest_run"] == 1
        assert plan.protected_counts["live_finding_latest_comparison"] == 1
        assert plan.protected_counts["source_last_comparison"] == 1

        result = prune_runs.apply_plan(
            connection,
            plan,
            policy,
            storage_root=tmp_path,
            project_name="SOC",
        )

        assert result["deleted_run_ids"] == [str(eligible_id)]
        assert result["artifact_cleanup"] == {
            "deleted": 0,
            "missing": 0,
            "referenced": 1,
            "changed": 0,
            "failed": 0,
        }
        assert artifact.read_bytes() == b"artifact"
        assert connection.execute("SELECT count(*) FROM scan_runs WHERE id = %s", (eligible_id,)).fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM run_children").fetchone()[0] == 0
        assert connection.execute(
            "SELECT count(*) FROM findings WHERE status = 'resolved' AND latest_run_id IS NULL"
        ).fetchone()[0] == 1
        assert connection.execute("SELECT status FROM scan_runs WHERE id = %s", (active_id,)).fetchone()[0] == "INGESTING"
        actions = [row[0] for row in connection.execute("SELECT action FROM audit_events ORDER BY id").fetchall()]
        assert actions == [
            "RUN_RETENTION_BATCH_STARTED",
            "RUN_RETENTION_DELETED",
            "RUN_RETENTION_ARTIFACT_CLEANUP",
            "RUN_RETENTION_BATCH_COMPLETED",
        ]
    finally:
        try:
            prune_runs.release_global_lock(connection)
            connection.commit()
        except Exception:
            connection.rollback()
        try:
            connection.execute("SET search_path TO public")
            connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            connection.commit()
        except Exception:
            connection.rollback()
        connection.close()
