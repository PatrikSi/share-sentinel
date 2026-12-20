"""Local-only admission/ownership/retention contracts; these do not run browsers."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("browser_profile_runner", Path(__file__).with_name("run.py"))
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
VARIANT = {"label": "candidate", "image_id": "sha256:" + "a" * 64, "source_revision": "b" * 40}


class BrowserRunnerTests(unittest.TestCase):
    def test_owned_launch_keeps_internal_scope_no_logs_and_overrides_client_proxy_credentials(self):
        resources = runner.OwnedResources()
        with patch.object(runner, "docker", return_value="synthetic-id") as docker:
            name = resources.start("api", "sha256:" + "a" * 64, "node", "fixture-api.mjs")
        args = docker.call_args.args
        self.assertIn(resources.network, args)
        self.assertIn("--log-driver=none", args)
        self.assertIn("--platform=linux/amd64", args)
        self.assertIn("HTTP_PROXY=", args)
        self.assertIn("http_proxy=", args)
        self.assertIn("NO_PROXY=*", args)
        self.assertIn(name, resources.containers)

    def test_variant_file_requires_exact_local_images_and_no_external_target_fields(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "variants.json"
            for value in (
                [],
                [VARIANT, VARIANT],
                [{**VARIANT, "url": "https://synthetic.invalid"}],
                [{**VARIANT, "image_id": "remote/image:latest"}],
                [{**VARIANT, "source_revision": "main"}],
                [{**VARIANT, "label": "../other"}],
                [None],
            ):
                path.write_text(json.dumps(value))
                with self.subTest(value=value), self.assertRaises(ValueError):
                    runner.variants_from(path)
            path.write_text(json.dumps([VARIANT]))
            self.assertEqual(runner.variants_from(path), [VARIANT])
            path.write_text(" " * (16 * 1024 + 1))
            with self.assertRaises(ValueError):
                runner.variants_from(path)

    def test_preview_has_no_filesystem_docker_or_container_side_effects(self):
        with tempfile.TemporaryDirectory() as temporary:
            variants, output = Path(temporary) / "variants.json", Path(temporary) / "new-parent"
            variants.write_text(json.dumps([VARIANT]))
            with patch.object(runner, "docker") as docker, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(runner.main(["--variants", str(variants), "--output-parent", str(output)]), 0)
            docker.assert_not_called()
            self.assertFalse(output.exists())

    def test_output_parent_requires_private_ownership_and_no_symlink_traversal(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "private"
            self.assertEqual(runner.private_parent(path), path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            path.chmod(0o755)
            with self.assertRaises(ValueError):
                runner.private_parent(path)
            link = Path(temporary) / "link"
            link.symlink_to(path, target_is_directory=True)
            with self.assertRaises(ValueError):
                runner.private_parent(link / "child")
            self.assertFalse((path / "child").exists())

    def test_cleanup_selects_only_generated_owned_label_ids_even_after_lost_launch_ack(self):
        resources = runner.OwnedResources()
        resources.containers.append("pre-existing-name-must-not-be-removed")
        calls = []

        def fake(*args, **kwargs):
            calls.append(args)
            if args[:4] == ("ps", "--all", "--quiet", "--filter"):
                return "a" * 12 if len([item for item in calls if item[:1] == ("ps",)]) == 1 else ""
            if args[:3] == ("network", "ls", "--quiet"):
                return "b" * 12 if len([item for item in calls if item[:2] == ("network", "ls")]) == 1 else ""
            return ""

        with patch.object(runner, "docker", fake):
            self.assertTrue(resources.cleanup())
        self.assertIn(("rm", "--force", "a" * 12), calls)
        self.assertIn(("network", "rm", "b" * 12), calls)
        self.assertNotIn(("rm", "--force", "pre-existing-name-must-not-be-removed"), calls)
        self.assertTrue(any("label=share-sentinel.browser-profile=" + resources.prefix in call for call in calls))

    def test_cleanup_cannot_report_success_if_owned_resources_remain_or_scope_is_malformed(self):
        resources = runner.OwnedResources()
        for result in ("a" * 12, "../../unowned"):
            with patch.object(runner, "docker", return_value=result):
                self.assertFalse(resources.cleanup())

    def test_early_failure_and_forced_kill_have_expiring_interrupted_profiles_without_invented_counts(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            runner.mark_interrupted(path)
            value = json.loads((path / "manifest.json").read_text())
            self.assertEqual(value["status"], "interrupted")
            self.assertIsNone(value["samples"])
            self.assertEqual(
                datetime.fromisoformat(value["expires_at"]) - datetime.fromisoformat(value["created_at"]),
                timedelta(days=7),
            )
            self.assertEqual((path / "samples.ndjson").stat().st_size, 0)
            self.assertEqual((path / "manifest.json").stat().st_mode & 0o777, 0o600)
            value["status"] = "in_progress"
            value["samples"] = {"rows": 5}
            (path / "manifest.json").write_text(json.dumps(value))
            (path / "manifest.pending").write_text("{}")
            runner.mark_interrupted(path)
            self.assertIsNone(json.loads((path / "manifest.json").read_text())["samples"])

    def test_completed_profile_and_symlink_targets_are_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            manifest = path / "manifest.json"
            value = {"kind": "share-sentinel-private-profile", "status": "complete", "samples": {"rows": 2}}
            manifest.write_text(json.dumps(value))
            before = manifest.read_bytes()
            runner.mark_interrupted(path)
            self.assertEqual(manifest.read_bytes(), before)
            manifest.unlink()
            target = path / "keep"
            target.write_text("preserve")
            manifest.symlink_to(target)
            runner.mark_interrupted(path)
            self.assertEqual(target.read_text(), "preserve")

    def test_pruning_removes_only_expired_managed_pairs_and_keeps_unrelated_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            for ordinal in ("a", "b"):
                path = parent / ("profile-" + ordinal * 32)
                path.mkdir()
                (path / "manifest.json").write_text(
                    json.dumps(
                        {
                            "kind": "share-sentinel-private-profile",
                            "expires_at": (datetime.now(tz=UTC) - timedelta(days=1)).isoformat(),
                        }
                    )
                )
                (path / "samples.ndjson").write_text("")
                if ordinal == "b":
                    (path / "unrelated").write_text("preserve")
            self.assertEqual(runner.prune(parent), 1)
            self.assertTrue((parent / ("profile-" + "b" * 32) / "unrelated").exists())

    def test_docker_output_budget_and_timeout_do_not_emit_raw_canaries(self):
        with tempfile.TemporaryDirectory() as temporary:
            fake = Path(temporary) / "docker"
            fake.write_text("#!/usr/bin/env python3\nimport sys\nsys.stderr.write('SYNTHETIC_SECRET' * 10000)\n")
            fake.chmod(0o700)
            with patch.dict(os.environ, {"PATH": str(fake.parent) + os.pathsep + os.environ["PATH"]}):
                with self.assertRaises(RuntimeError) as caught:
                    runner.docker("info")
                self.assertNotIn("SYNTHETIC_SECRET", str(caught.exception))
                fake.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(5)\n")
                with self.assertRaises(subprocess.TimeoutExpired):
                    runner.docker("info", timeout=0.05)

    def test_local_image_inspection_never_pulls_a_missing_or_moving_reference(self):
        with patch.object(runner, "docker", return_value="sha256:" + "c" * 64) as docker:
            with self.assertRaises(ValueError):
                runner.local_image(VARIANT["image_id"])
        self.assertEqual(docker.call_args.args[:2], ("image", "inspect"))

    def test_remote_docker_host_is_refused_before_any_daemon_request(self):
        with (
            patch.dict(os.environ, {"DOCKER_HOST": "tcp://synthetic.invalid:2375"}, clear=True),
            patch.object(runner, "docker") as docker,
        ):
            with self.assertRaises(ValueError):
                runner.require_local_docker()
        docker.assert_not_called()

    def test_remote_context_takes_precedence_over_a_local_host_variable_and_is_refused(self):
        with (
            patch.dict(
                os.environ, {"DOCKER_CONTEXT": "synthetic", "DOCKER_HOST": "unix:///var/run/docker.sock"}, clear=True
            ),
            patch.object(runner, "docker", return_value="ssh://synthetic.invalid") as docker,
        ):
            with self.assertRaises(ValueError):
                runner.require_local_docker()
        self.assertEqual(docker.call_args.args[:2], ("context", "inspect"))


if __name__ == "__main__":
    unittest.main()
