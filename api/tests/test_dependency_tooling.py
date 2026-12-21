import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _lock(digest="a" * 64):
    return f"# manifest-sha256: {digest}\nexample==1.0 \\\n    --hash=sha256:{'b' * 64}\n"


def test_dependency_lock_fingerprint_covers_runtime_and_development(tmp_path, monkeypatch):
    module = _load("dependencies")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    component = tmp_path / "api"
    component.mkdir()
    (component / "requirements.txt").write_text("example==1.0\n")
    (component / "requirements-dev.txt").write_text("-r requirements.txt\npytest==9.2.0\n")
    before = module.input_digest("api", True)
    (component / "requirements.txt").write_bytes(b"example==1.0\r\n")
    assert module.input_digest("api", True) == before
    path = component / "requirements-dev-linux-py315.lock"
    path.write_text(_lock(before))
    module.check_lock(path, before)
    (component / "requirements.txt").write_text("example==2.0\n")
    with pytest.raises(ValueError, match="manifests changed"):
        module.check_lock(path, module.input_digest("api", True))


@pytest.mark.parametrize("body", [
    "example>=1.0\n", "example @ https://example.invalid/pkg.whl\n",
    "example==1.0\n", "example==1.0 \\\n    --hash=sha1:abc\n",
    f"    --hash=sha256:{'b' * 64}\nexample==1.0 \\\n    --hash=sha256:{'c' * 64}\n",
    f"example==1.0 \\\nanother==1.0 \\\n    --hash=sha256:{'c' * 64}\n",
])
def test_dependency_lock_rejects_unpinned_unhashed_or_external_inputs(tmp_path, body):
    module = _load("dependencies")
    path = tmp_path / "bad.lock"
    path.write_text("# manifest-sha256: " + "a" * 64 + "\n" + body)
    with pytest.raises(ValueError):
        module.check_lock(path, "a" * 64)


def test_service_audit_accepts_only_the_three_digest_pinned_families(tmp_path):
    module = _load("audit-images")
    path = tmp_path / "compose.yml"
    digest = "a" * 64
    path.write_text("".join(f"    image: {name}:1@sha256:{digest}\n" for name in ["traefik", "postgres", "redis"]))
    assert set(module.service_images(path)) == {"traefik", "postgres", "redis"}
    path.write_text(path.read_text().replace("redis:1@sha256:" + digest, "redis:latest"))
    with pytest.raises(ValueError, match="digest-pinned"):
        module.service_images(path)


@pytest.mark.parametrize("summary, failed", [
    ({"database_download_exit": 1, "images": []}, True),
    ({"database_download_exit": 0, "images": [{"error": "registry unavailable"}]}, True),
    ({"database_download_exit": 0, "images": [{"scans": {"gate": {"exit": 1}}}]}, True),
    ({"database_download_exit": 0, "images": [{"scans": {"gate": {"exit": 0}, "unfiltered": {"error": "missing report"}}}]}, True),
    ({"database_download_exit": 0, "images": [{"scans": {"gate": {"exit": 0}, "unfiltered": {"exit": 1}}}]}, False),
])
def test_advisory_gate_distinguishes_findings_from_missing_evidence(summary, failed):
    assert _load("audit-images").audit_failed(summary) is failed


def test_scanner_timeout_removes_only_its_named_container(tmp_path, monkeypatch):
    module = _load("audit-images")
    calls = []

    def run(command, **kwargs):
        calls.append(command.copy())
        if command[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(command, 1)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", run)
    command = ["docker", "run", "--rm", module.SCANNER, "--version"]
    assert module.run(command, tmp_path / "timeout.log", timeout=1) == 124
    name = command[command.index("--name") + 1]
    assert name.startswith("share-sentinel-advisory-")
    assert calls[1] == ["docker", "rm", "--force", name]


def test_exact_image_audit_rejects_mutable_latest_before_docker(tmp_path, monkeypatch):
    module = _load("audit-images")
    monkeypatch.setattr("sys.argv", ["audit-images.py", "--application-tag", "latest", "--output-dir", str(tmp_path)])
    monkeypatch.setattr(module.subprocess, "run", lambda *_a, **_kw: pytest.fail("mutable tag reached Docker"))
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2


def test_extra_lock_compilation_anchors_nested_security_manifest_to_its_directory(tmp_path, monkeypatch):
    module = _load("dependencies")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module.importlib.metadata, "version", lambda _: module.UV_VERSION)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "security").mkdir()
    for name in ["requirements-tools.txt", "requirements-build.txt", "security/requirements.txt"]:
        (scripts / name).write_text("example==1.0\n")
    for component in ["api", "worker", "collector"]:
        (tmp_path / component).mkdir()
    compiled = []

    def compile_lock(command, *, cwd, check):
        assert (cwd / command[5]).is_file()
        output = cwd / command[command.index("--output-file") + 1]
        assert output.parent == cwd
        compiled.append(output)
        output.write_text(_lock().split("\n", 1)[1])

    monkeypatch.setattr(module.subprocess, "run", compile_lock)
    module.extra_locks("compile", False)
    assert scripts / "security/requirements-linux-py315.lock" in compiled
    module.extra_locks("check", False)
