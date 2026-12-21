"""Native gates reject unavailable coverage and never publish raw diagnostics."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    "native_contract_runner", Path(__file__).parents[2] / "scripts/run-native-contracts.py"
)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


@pytest.mark.parametrize("kind", ["file", "symlink", "dangling"])
def test_native_gate_refuses_dotenv_metadata_without_loading_or_modifying_it(tmp_path, kind):
    api = tmp_path / "api"
    api.mkdir()
    dotenv = api / ".env"
    if kind == "file":
        dotenv.write_text("SYNTHETIC_UNRELATED_PASSWORD")
    else:
        target = tmp_path / "synthetic-env"
        if kind == "symlink":
            target.write_text("SYNTHETIC_UNRELATED_PASSWORD")
        dotenv.symlink_to(target)
    before = dotenv.lstat()
    with pytest.raises(ValueError, match="isolated source copy without api/.env"):
        runner.require_clean_source(tmp_path)
    assert dotenv.lstat() == before


def test_native_gate_anchors_relative_output_before_changing_directory(tmp_path, monkeypatch):
    caller, api = tmp_path / "caller", tmp_path / "api"
    caller.mkdir()
    api.mkdir()
    monkeypatch.chdir(caller)
    output = runner.anchored_output(Path("summary.json"))
    monkeypatch.chdir(api)
    runner.write_summary(output, {"state": "passed"})
    assert (caller / "summary.json").exists()
    assert not (api / "summary.json").exists()


@pytest.mark.parametrize(
    "database",
    [
        "postgresql+psycopg://user:synthetic@vendor.invalid/share_sentinel_test",
        "postgresql+psycopg://user:synthetic@127.0.0.1/production",
        "postgresql+psycopg://user:synthetic@127.0.0.1/share_sentinel_test?options=unsafe",
        "postgresql+psycopg://user:synthetic@127.0.0.1/share_sentinel_test#fragment",
        "sqlite:///share_sentinel_test",
        "",
    ],
)
def test_native_gate_refuses_non_contract_or_remote_database(database):
    with pytest.raises(ValueError, match="disposable loopback contract database"):
        runner.configured_environment(database, "redis://127.0.0.1:6379/0", sys.executable)


@pytest.mark.parametrize("redis", ["redis://vendor.invalid/0", "https://127.0.0.1/0", "redis://127.0.0.1/0?x=y"])
def test_native_gate_refuses_out_of_scope_redis(redis):
    with pytest.raises(ValueError, match="disposable loopback Redis"):
        runner.configured_environment("postgresql+psycopg://127.0.0.1/ss_contract_review", redis, sys.executable)


def test_native_gate_isolates_inherited_deployment_configuration(monkeypatch):
    monkeypatch.setenv("NOTIFICATION_SMTP_PASSWORD", "SYNTHETIC_UNRELATED_PASSWORD")
    monkeypatch.setenv("OIDC_ENABLED", "true")
    monkeypatch.setenv("ARTIFACT_STORAGE_PATH", "/unrelated/deployment")
    monkeypatch.setenv("JWT_SECRET", "SYNTHETIC_UNRELATED_JWT_KEY")
    monkeypatch.setenv("TOKEN_PEPPER", "SYNTHETIC_UNRELATED_TOKEN_PEPPER")
    environment = runner.configured_environment(
        "postgresql+psycopg://127.0.0.1/ss_contract_review", "redis://127.0.0.1:6379/0", sys.executable
    )
    assert environment["APP_ENV"] == "development"
    assert all(environment[name] == environment["DATABASE_URL"] for name in runner.DATABASE_VARIABLES)
    assert (
        not {"NOTIFICATION_SMTP_PASSWORD", "OIDC_ENABLED", "ARTIFACT_STORAGE_PATH", "JWT_SECRET", "TOKEN_PEPPER"}
        & environment.keys()
    )
    assert environment["SECURITY_TEST_WORKER_PYTHON"] == sys.executable


@pytest.mark.parametrize(("kind", "exit_code"), [("skipped", 0), ("failed", 0), ("passed", 1), ("none", 0)])
def test_native_gate_cannot_turn_skipped_failed_or_empty_execution_into_a_pass(kind, exit_code):
    summary = runner.Summary()
    if kind != "none":
        summary.pytest_runtest_logreport(
            SimpleNamespace(
                when="call",
                passed=kind == "passed",
                outcome=kind,
                nodeid="tests/test_synthetic.py::case[private-input]",
            )
        )
    assert summary.result(exit_code, 1)["state"] == "failed"


def test_native_gate_publishes_only_safe_file_counts_and_bounded_summary(tmp_path):
    summary = runner.Summary()
    summary.pytest_runtest_logreport(
        SimpleNamespace(
            when="call",
            passed=True,
            outcome="passed",
            nodeid="tests/test_synthetic.py::case[SYNTHETIC_PASSWORD]",
            longrepr="SYNTHETIC_DRIVER_BIND",
        )
    )
    result = summary.result(0, 1.23456)
    assert result["state"] == "passed" and result["duration_seconds"] == 1.235
    path = tmp_path / "summary.json"
    runner.write_summary(path, result)
    assert "SYNTHETIC_" not in path.read_text()
    assert json.loads(path.read_text())["files"] == {"test_synthetic.py": {"passed": 1}}
    with pytest.raises(FileExistsError):
        runner.write_summary(path, result)


def test_native_gate_refuses_to_replace_a_summary_symlink(tmp_path):
    target = tmp_path / "existing"
    target.write_text("preserve")
    link = tmp_path / "summary.json"
    link.symlink_to(target)
    with pytest.raises(FileExistsError):
        runner.write_summary(link, {})
    assert target.read_text() == "preserve"


def test_native_summary_uses_source_location_for_cross_root_worker_reports():
    summary = runner.Summary()
    summary.pytest_runtest_logreport(
        SimpleNamespace(
            when="call", passed=True, outcome="passed", nodeid="::case[SYNTHETIC_PARAMETER]",
            location=("../worker/tests/test_comparison_recovery_postgres.py", 10, "private_context"),
        )
    )
    result = summary.result(0, 1)
    assert result["files"] == {"test_comparison_recovery_postgres.py": {"passed": 1}}
    assert result["file_reports_omitted"] == 0 and not result["file_coverage_truncated"]
    assert "SYNTHETIC_PARAMETER" not in json.dumps(result) and "private_context" not in json.dumps(result)


def test_native_summary_cap_keeps_existing_counts_and_discloses_omitted_file_reports():
    summary = runner.Summary()
    for ordinal in range(400):
        summary.pytest_runtest_logreport(
            SimpleNamespace(
                when="call", passed=True, outcome="passed", nodeid=f"tests/test_synthetic_{ordinal}.py::case"
            )
        )
    for ordinal in (0, 400):
        summary.pytest_runtest_logreport(
            SimpleNamespace(
                when="call", passed=True, outcome="passed", nodeid=f"tests/test_synthetic_{ordinal}.py::case"
            )
        )
    result = summary.result(0, 1)
    assert result["outcomes"] == {"passed": 402}
    assert len(result["files"]) == 400
    assert result["files"]["test_synthetic_0.py"] == {"passed": 2}
    assert result["file_reports_omitted"] == 1 and result["file_coverage_truncated"]
