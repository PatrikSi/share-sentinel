"""The destructive test harness must clean only its own synthetic resources."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    "service_persistence", Path(__file__).parents[2] / "scripts/check-service-persistence.py"
)
module = importlib.util.module_from_spec(spec)
with pytest.MonkeyPatch.context() as patch:
    patch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    spec.loader.exec_module(module)


def test_target_images_are_exactly_the_public_compose_pins():
    images = module.target_images(Path(__file__).parents[2] / "docker-compose.yml")
    assert set(images) == {"postgres", "redis"}
    assert all("@sha256:" in image for image in images.values())


@pytest.mark.parametrize("kind", ["container", "volume"])
def test_cleanup_rejects_another_owners_resource_without_mutation(monkeypatch, kind):
    rehearsal = module.Rehearsal()
    calls = []

    def command(arguments, **kwargs):
        calls.append(arguments)
        row = (
            {"Config": {"Labels": {module.LABEL: "someone-else"}}}
            if kind == "container"
            else {"Labels": {module.LABEL: "someone-else"}}
        )
        return SimpleNamespace(returncode=0, stdout=json.dumps([row]).encode(), stderr=b"")

    monkeypatch.setattr(module, "command", command)
    with pytest.raises(RuntimeError, match="OWNERSHIP_MISMATCH"):
        rehearsal.remove(kind, "candidate")
    assert calls == [[kind, "inspect", "candidate"]]


def test_cleanup_cannot_misreport_a_daemon_outage_as_success(monkeypatch):
    monkeypatch.setattr(
        module,
        "command",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout=b"", stderr=b"Cannot connect to Docker daemon"),
    )
    with pytest.raises(RuntimeError, match="CLEANUP_INSPECTION_FAILED"):
        module.Rehearsal().remove("volume", "candidate")


def test_lost_volume_create_acknowledgement_still_records_unique_cleanup_target(monkeypatch):
    rehearsal = module.Rehearsal()

    def lost(arguments, **kwargs):
        if arguments[:2] == ["volume", "inspect"]:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"No such volume")
        raise RuntimeError("synthetic lost acknowledgement")

    monkeypatch.setattr(module, "command", lost)
    with pytest.raises(RuntimeError):
        rehearsal.volume("pg")
    assert rehearsal.resources["volume"] == [rehearsal.prefix + "-pg"]


def test_existing_volume_is_rejected_before_create_mount_or_cleanup(monkeypatch):
    calls = []

    def existing(arguments, **kwargs):
        calls.append(arguments)
        return SimpleNamespace(returncode=0, stdout=b"[]", stderr=b"")

    monkeypatch.setattr(module, "command", existing)
    rehearsal = module.Rehearsal()
    with pytest.raises(RuntimeError, match="TARGET_ALREADY_EXISTS"):
        rehearsal.volume("pg")
    assert len(calls) == 1 and calls[0][:2] == ["volume", "inspect"]
    assert rehearsal.resources["volume"] == []


def test_create_race_cannot_mount_someone_elses_existing_volume(monkeypatch):
    rehearsal = module.Rehearsal()
    calls = []

    def collision(arguments, **kwargs):
        calls.append(arguments)
        if len(calls) == 1:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"No such volume")
        if arguments[:2] == ["volume", "create"]:
            return SimpleNamespace(returncode=0, stdout=b"existing-volume", stderr=b"")
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps([{"Name": rehearsal.prefix + "-pg", "Labels": {module.LABEL: "someone-else"}}]).encode(),
            stderr=b"",
        )

    monkeypatch.setattr(module, "command", collision)
    with pytest.raises(RuntimeError, match="OWNERSHIP_MISMATCH"):
        rehearsal.volume("pg")
    assert all(arguments[0] == "volume" for arguments in calls)


def test_docker_cli_output_is_kernel_bounded_before_it_is_read_into_memory(monkeypatch):
    original = subprocess.Popen

    def noisy(arguments, **kwargs):
        assert arguments == ["docker", "synthetic-noisy-cli"]
        return original([sys.executable, "-c", "import sys;sys.stdout.write('x'*1000000)"], **kwargs)

    monkeypatch.setattr(module.subprocess, "Popen", noisy)
    with pytest.raises(RuntimeError, match="COMMAND_OUTPUT_LIMIT"):
        module.command(["synthetic-noisy-cli"])


def test_cleanup_attempts_remaining_owned_resources_after_an_ownership_failure(monkeypatch):
    rehearsal = module.Rehearsal()
    rehearsal.resources["volume"] = ["owned", "collision"]
    checked = []

    def remove(kind, name):
        checked.append((kind, name))
        if name == "collision":
            raise RuntimeError("PERSISTENCE_RESOURCE_OWNERSHIP_MISMATCH")

    monkeypatch.setattr(rehearsal, "remove", remove)
    with pytest.raises(RuntimeError, match="CLEANUP_INCOMPLETE"):
        rehearsal.cleanup()
    assert checked == [("volume", "collision"), ("volume", "owned")]
