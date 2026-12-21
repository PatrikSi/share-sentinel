"""Atomic private heartbeat publication must never follow a planted temp link."""

import json
import stat
from pathlib import Path

import pytest

from worker import main


@pytest.mark.parametrize("planted", ["temporary", "destination"])
def test_heartbeat_does_not_follow_planted_leaf_symlinks(tmp_path, monkeypatch, planted):
    target = tmp_path / "heartbeat.json"
    victim = tmp_path / "preserve.txt"
    victim.write_text("owned victim must remain unchanged")
    link = target.with_suffix(".json.tmp") if planted == "temporary" else target
    link.symlink_to(victim)
    monkeypatch.setattr(main, "WORKER_HEARTBEAT_PATH", str(target))
    payload = {"ts": "synthetic", "process_status": "alive"}
    main._persist_worker_heartbeat(payload)
    assert victim.read_text() == "owned victim must remain unchanged"
    assert target.is_file() and not target.is_symlink() and json.loads(target.read_text()) == payload
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    if planted == "temporary":
        assert link.is_symlink()
    assert not list(tmp_path.glob(".heartbeat.json.*.tmp"))


def test_failed_heartbeat_replace_preserves_previous_snapshot_and_cleans_owned_temp(tmp_path, monkeypatch):
    target = tmp_path / "heartbeat.json"
    target.write_text("previous snapshot")
    monkeypatch.setattr(main, "WORKER_HEARTBEAT_PATH", str(target))
    monkeypatch.setattr(main, "_heartbeat_last_error_log_at", float("-inf"))

    def fail(_path, _target):
        raise OSError("synthetic replace refusal")

    monkeypatch.setattr(Path, "replace", fail)
    main._persist_worker_heartbeat({"ts": "new snapshot"})
    assert target.read_text() == "previous snapshot"
    assert {path.name for path in tmp_path.iterdir()} == {"heartbeat.json"}


def test_serialization_failure_still_closes_and_removes_new_heartbeat_temp(tmp_path, monkeypatch):
    target = tmp_path / "heartbeat.json"
    target.write_text("previous snapshot")
    monkeypatch.setattr(main, "WORKER_HEARTBEAT_PATH", str(target))
    with pytest.raises(TypeError):
        main._persist_worker_heartbeat({"unexpected": object()})
    assert target.read_text() == "previous snapshot"
    assert {path.name for path in tmp_path.iterdir()} == {"heartbeat.json"}
