"""Unit tests for production operations hardening."""

from __future__ import annotations

import argparse
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "shelfbox"
LOADER = importlib.machinery.SourceFileLoader("shelfbox_cli_prod", str(SCRIPT))
SPEC = importlib.util.spec_from_loader("shelfbox_cli_prod", LOADER)
sb = importlib.util.module_from_spec(SPEC)
sys.modules["shelfbox_cli_prod"] = sb
LOADER.exec_module(sb)

OLD_REF = (
    "nousresearch/hermes-agent:v1.0.8@sha256:"
    "9e2becbb852d515be0261ae813bffbfc5bd0389446e90e7518f93b4d58be90a0"
)
NEW_REF = (
    "nousresearch/hermes-agent:v1.1.2@sha256:"
    "9f8dd7b15c93167a77a9fc0b72eca822d1ff35c322f5cdd0381c3bb18ca3d312"
)


def make_project(root: Path) -> sb.Project:
    root.mkdir(parents=True, exist_ok=True)
    for name in (
        "compose.yaml",
        "compose.caddy.yaml",
        "compose.tailscale.yaml",
        ".env.example",
        "VERSION",
    ):
        (root / name).write_text(
            (PROJECT_ROOT / name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    project = sb.Project(root)
    project.env_file.write_text(
        f"HERMES_IMAGE={OLD_REF}\nHERMES_WEBAPP_PORT=9120\n",
        encoding="utf-8",
    )
    os.chmod(project.env_file, 0o600)
    return project


class InstallScriptTests(unittest.TestCase):
    def test_install_script_forwards_without_options_under_bin_bash(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            install_dir = root / "install"
            install_dir.mkdir()
            for name in (".env.example", "compose.yaml", "VERSION", "install.sh"):
                shutil.copy2(PROJECT_ROOT / name, install_dir / name)
            os.chmod(install_dir / "install.sh", 0o755)
            (install_dir / "shelfbox").write_text(
                "#!/bin/sh\n"
                "set -eu\n"
                "printf '%s\\n' \"$@\" > \"$(dirname \"$0\")/called.txt\"\n",
                encoding="utf-8",
            )
            os.chmod(install_dir / "shelfbox", 0o755)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            (bin_dir / "docker").write_text(
                "#!/bin/sh\n"
                "set -eu\n"
                "case \"${1:-}\" in\n"
                "  info) exit 0 ;;\n"
                "  version) printf '%s\\n' 29.10.2; exit 0 ;;\n"
                "  compose)\n"
                "    case \"${2:-}\" in version) printf '%s\\n' 2.24.0; exit 0 ;; esac ;;\n"
                "esac\n"
                "exit 0\n",
                encoding="utf-8",
            )
            os.chmod(bin_dir / "docker", 0o755)
            (bin_dir / "curl").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            os.chmod(bin_dir / "curl", 0o755)
            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
            proc = subprocess.run(
                ["/bin/bash", str(install_dir / "install.sh")],
                cwd=str(install_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=60,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            called = (install_dir / "called.txt").read_text(encoding="utf-8").splitlines()
            self.assertEqual(called, ["install"])


class ImageValidationTests(unittest.TestCase):
    def test_configured_image_requires_digest_pin(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(
                sb, "env_get", return_value="caddy:latest"
            ):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.configured_image(project, "SHELBOX_CADDY_IMAGE", sb.CADDY_IMAGE)
            self.assertIn("pinned by tag and digest", str(caught.exception))

    def test_configured_image_requires_tag_and_rejects_malformed_refs(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            digest = "sha256:" + "a" * 64
            for valid in (
                f"caddy:2.11.9-alpine@{digest}",
                f"localhost:5000/caddy:2.11.9-alpine@{digest}",
            ):
                with mock.patch.object(sb, "env_get", return_value=valid):
                    self.assertEqual(
                        sb.configured_image(
                            project, "SHELBOX_CADDY_IMAGE", sb.CADDY_IMAGE
                        ),
                        valid,
                    )
            for invalid in (
                f"caddy@{digest}",
                f"caddy:1:2@{digest}",
                f"caddy:1@{digest}@sha256:{'b' * 64}",
                f"caddy:1@sha1:{'a' * 64}",
            ):
                with self.subTest(invalid=invalid), mock.patch.object(
                    sb, "env_get", return_value=invalid
                ):
                    with self.assertRaises(sb.ShelfBoxError):
                        sb.configured_image(
                            project, "SHELBOX_CADDY_IMAGE", sb.CADDY_IMAGE
                        )

    def test_backup_refuses_unpinned_hermes_image_before_stopping(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.env_file.write_text(
                "HERMES_IMAGE=custom/hermes:latest\nHERMES_WEBAPP_PORT=9120\n",
                encoding="utf-8",
            )
            with mock.patch.object(sb, "container_details") as details, mock.patch.object(
                sb, "stop_service"
            ) as stop:
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.run_backup(project)
            self.assertIn("invalid image reference", str(caught.exception))
            details.assert_not_called()
            stop.assert_not_called()

    def test_hermes_volume_command_rejects_unpinned_image(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.env_file.write_text(
                "HERMES_IMAGE=nousresearch/hermes-agent:v1.1.2\n",
                encoding="utf-8",
            )
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb._hermes_volume_command(project, ["hermes", "--version"])
            self.assertIn("invalid image reference", str(caught.exception))


class LifecycleServiceCoverageTests(unittest.TestCase):
    SERVICES = {
        "local": ("hermes",),
        "caddy": ("hermes", "caddy"),
        "tailscale": ("hermes", "tailscale"),
    }

    def _project(self, root: Path, mode: str) -> sb.Project:
        project = make_project(root)
        extra = f"SHELBOX_REMOTE_MODE={mode}\n"
        if mode == "caddy":
            extra += "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n"
        elif mode == "tailscale":
            extra += "COMPOSE_FILE=compose.yaml:compose.tailscale.yaml\n"
        project.env_file.write_text(
            project.env_file.read_text(encoding="utf-8") + extra,
            encoding="utf-8",
        )
        return project

    def test_stop_service_stops_every_active_profile_service(self):
        for mode, expected in self.SERVICES.items():
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp_name:
                project = self._project(Path(tmp_name), mode)
                with mock.patch.object(
                    sb, "compose", return_value=subprocess.CompletedProcess(
                        ["docker"], 0, b"", b""
                    )
                ) as compose, mock.patch.object(
                    sb, "container_details", return_value={"running": False}
                ), mock.patch.object(
                    sb, "service_container_details", return_value={"running": False}
                ):
                    sb.stop_service(project)
                self.assertEqual(compose.call_args.args[1:], ("stop", *expected))

    def test_stop_service_reports_edge_service_that_stays_running(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = self._project(Path(tmp_name), "caddy")
            with mock.patch.object(
                sb, "compose", return_value=subprocess.CompletedProcess(
                    ["docker"], 0, b"", b""
                )
            ), mock.patch.object(
                sb, "container_details", return_value={"running": False}
            ), mock.patch.object(
                sb, "service_container_details", return_value={"running": True}
            ), mock.patch.object(sb.time, "monotonic", return_value=100.0):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.stop_service(project, timeout=0)
            self.assertIn("caddy", str(caught.exception))

    def test_cmd_stop_reports_every_active_profile_service(self):
        for mode, expected in self.SERVICES.items():
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp_name:
                project = self._project(Path(tmp_name), mode)
                output = io.StringIO()
                with mock.patch.object(sb, "stop_service") as stop, \
                        contextlib.redirect_stdout(output):
                    code = sb.cmd_stop(project, argparse.Namespace())
                self.assertEqual(code, 0)
                stop.assert_called_once_with(project)
                for service in expected:
                    self.assertIn(service, output.getvalue())

    def test_cmd_restart_restarts_and_checks_every_active_profile_service(self):
        for mode, expected in self.SERVICES.items():
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp_name:
                project = self._project(Path(tmp_name), mode)
                output = io.StringIO()
                with mock.patch.object(
                    sb,
                    "compose",
                    return_value=subprocess.CompletedProcess(["docker"], 0, b"", b""),
                ) as compose, mock.patch.object(
                    sb,
                    "verify_runtime",
                    return_value=[sb.Check("webapp health", True, "ok")],
                ), mock.patch.object(sb, "wait_service_running") as wait, \
                        contextlib.redirect_stdout(output):
                    code = sb.cmd_restart(project, argparse.Namespace())
                self.assertEqual(code, 0)
                self.assertEqual(compose.call_args.args[1:], ("restart", *expected))
                self.assertEqual(
                    [call.args[1] for call in wait.call_args_list],
                    list(expected[1:]),
                )
                for service in expected:
                    self.assertIn(service, output.getvalue())


class DoctorResilienceTests(unittest.TestCase):
    def test_doctor_returns_failed_checks_when_compose_and_container_inspect_fail(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(sb, "product_version", return_value="0.1.0"), \
                    mock.patch.object(sb, "hardening_problems", return_value=[]), \
                    mock.patch.object(
                        sb.shutil, "disk_usage", return_value=mock.Mock(free=50 * 1024**3)
                    ), \
                    mock.patch.object(
                        sb.shutil, "which", return_value="/usr/bin/docker"
                    ), \
                    mock.patch.object(
                        sb,
                        "docker",
                        return_value=subprocess.CompletedProcess(
                            ["docker"], 0, b"29.10.2\n", b""
                        ),
                    ), \
                    mock.patch.object(
                        sb, "compose", side_effect=sb.ShelfBoxError("docker not found")
                    ), \
                    mock.patch.object(
                        sb,
                        "hermes_config_state",
                        side_effect=sb.ShelfBoxError("config unavailable"),
                    ), \
                    mock.patch.object(
                        sb, "remote_access_checks", return_value=[]
                    ), \
                    mock.patch.object(
                        sb,
                        "container_details",
                        side_effect=sb.ShelfBoxError("docker not found"),
                    ):
                checks = sb.doctor(project)
            by_name = {item.name: item for item in checks}
            self.assertFalse(by_name["docker compose"].ok)
            self.assertIn("docker not found", by_name["docker compose"].detail)
            self.assertFalse(by_name["gateway container"].ok)
            self.assertIn("cannot inspect container", by_name["gateway container"].detail)
            self.assertFalse(by_name["webapp health"].ok)


    def test_doctor_reports_unreadable_compose_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.env_file.write_text(
                "SHELBOX_STATE_VERSION=1\nSHELBOX_REMOTE_MODE=local\n",
                encoding="utf-8",
            )
            project.compose_file.write_bytes(b"\xff\xfe")
            with mock.patch.object(sb, "product_version", return_value="0.1.0"), \
                    mock.patch.object(sb, "hardening_problems", return_value=[]), \
                    mock.patch.object(
                        sb.shutil, "disk_usage", return_value=mock.Mock(free=50 * 1024**3)
                    ), \
                    mock.patch.object(sb.shutil, "which", return_value=None), \
                    mock.patch.object(sb, "remote_access_checks", return_value=[]), \
                    mock.patch.object(
                        sb,
                        "container_details",
                        return_value={
                            "running": False,
                            "status": "exited",
                            "health": "",
                            "id": None,
                            "restarts": 0,
                        },
                    ), \
                    mock.patch.object(sb, "stopped_container_diagnosis", return_value=""):
                checks = sb.doctor(project)
            by_name = {item.name: item for item in checks}
            self.assertFalse(by_name["image pin"].ok)
            self.assertIn("cannot read", by_name["image pin"].detail)

    def test_status_and_json_report_unreadable_compose_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.env_file.write_text(
                "SHELBOX_STATE_VERSION=1\nSHELBOX_REMOTE_MODE=local\n",
                encoding="utf-8",
            )
            project.compose_file.write_bytes(b"\xff\xfe")
            output = io.StringIO()
            with mock.patch.object(
                sb,
                "container_details",
                return_value={"status": "unknown", "health": "", "running": False},
            ), mock.patch.object(sb.shutil, "which", return_value=None), \
                    mock.patch.object(
                        sb, "project_volume_name", return_value="shelfbox_hermes-data"
                    ), mock.patch.object(sb, "http_get", return_value=(0, "no answer")):
                with contextlib.redirect_stdout(output):
                    code = sb.status(project)
                data = sb.status_json_data(project)
            self.assertEqual(code, 0)
            self.assertIn("cannot read", output.getvalue())
            self.assertIn("image pin", output.getvalue())
            self.assertFalse(data["image_pin_valid"])
            self.assertIsNone(data["image_pin"])
            self.assertIn("cannot read", data["image_pin_error"])


class DiskPreflightTests(unittest.TestCase):
    def test_backup_refuses_low_disk_before_stopping_service(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(
                sb.shutil, "disk_usage", return_value=mock.Mock(free=1024)
            ), mock.patch.object(sb, "container_details") as details, mock.patch.object(
                sb, "stop_service"
            ) as stop:
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.run_backup(project)
            self.assertIn("not enough free disk space for backup", str(caught.exception))
            details.assert_not_called()
            stop.assert_not_called()

    def test_update_refuses_low_disk_before_network_or_stop(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(
                sb.shutil, "disk_usage", return_value=mock.Mock(free=1024)
            ), mock.patch.object(sb, "ensure_target_runs_here") as ensure_target, \
                    mock.patch.object(sb, "stop_service") as stop:
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.apply_update(project, NEW_REF)
            self.assertIn("not enough free disk space for update", str(caught.exception))
            ensure_target.assert_not_called()
            stop.assert_not_called()

    def test_restore_refuses_low_disk_before_service_changes(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            archive = project.root / "backup.tar.gz"
            archive.write_bytes(b"archive")

            @contextlib.contextmanager
            def fake_staged(_archive):
                yield archive, {"schema": 1}

            with mock.patch.object(sb, "staged_archive", fake_staged), mock.patch.object(
                sb.shutil, "disk_usage", return_value=mock.Mock(free=1024)
            ), mock.patch.object(sb, "probe_hermes_image") as probe, mock.patch.object(
                sb, "stop_service"
            ) as stop:
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.run_restore(project, archive)
            self.assertIn("not enough free disk space for restore", str(caught.exception))
            probe.assert_not_called()
            stop.assert_not_called()


class SafetyArchiveRetentionTests(unittest.TestCase):
    def test_prune_safety_archives_keeps_newest_per_kind_and_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.backups_dir.mkdir(mode=0o700)
            safety = []
            for day in range(1, 6):
                archive = (
                    project.backups_dir
                    / f"shelfbox-pre-update-2026010{day}T000000Z.tar.gz"
                )
                archive.write_bytes(b"archive")
                sb.write_checksum(archive)
                safety.append(archive)
            regular = project.backups_dir / "shelfbox-backup-20260101T000000Z.tar.gz"
            regular.write_bytes(b"backup")
            sb.write_checksum(regular)
            pre_restore = project.backups_dir / "shelfbox-pre-restore-20260101T000000Z.tar.gz"
            pre_restore.write_bytes(b"restore")

            removed = sb.prune_safety_archives(project, "pre-update", keep=3)

            self.assertEqual(removed, safety[:2])
            for archive in safety[:2]:
                self.assertFalse(archive.exists())
                self.assertFalse(sb.checksum_path(archive).exists())
            for archive in safety[2:]:
                self.assertTrue(archive.is_file())
                self.assertTrue(sb.checksum_path(archive).is_file())
            self.assertTrue(regular.is_file())
            self.assertTrue(pre_restore.is_file())
            self.assertEqual(sb.prune_safety_archives(project, "backup"), [])


class MonitoringTests(unittest.TestCase):
    def _hook(self, project: sb.Project, body: str) -> tuple[Path, Path]:
        output = project.root / "hook-output.txt"
        hook = project.root / "hooks" / "notify.sh"
        hook.parent.mkdir(mode=0o700)
        hook.write_text(
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            + body.replace("OUTPUT", str(output))
            + "\n",
            encoding="utf-8",
        )
        os.chmod(hook, 0o700)
        return hook, output

    def test_monitor_notifies_on_change_recovery_and_writes_private_state(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            secret = "MonitorSecret-XYZ-123"
            sb.add_redaction_secret(secret)
            hook, output = self._hook(project, 'printf "%s" "$1" > OUTPUT')
            failing = [
                sb.Check("service", False, f"down with {secret}"),
                sb.Check("disk", True, "ok"),
                sb.Check("advisory", True, "warning", warning=True),
            ]
            healthy = [sb.Check("service", True, "ok")]
            stdout = io.StringIO()
            with mock.patch.object(sb, "doctor", return_value=failing), contextlib.redirect_stdout(stdout):
                first = sb.monitor(project)
            self.assertTrue(first["changed"])
            self.assertFalse(first["healthy"])
            self.assertTrue(first["notified"])
            self.assertEqual(len(first["failures"]), 1)
            self.assertNotIn(secret, stdout.getvalue())
            self.assertIn("[REDACTED]", stdout.getvalue())
            self.assertNotIn(secret, output.read_text(encoding="utf-8"))
            state_path = project.root / sb.MONITOR_STATE_PATH
            self.assertEqual(stat.S_IMODE(state_path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(state_path.parent.stat().st_mode), 0o700)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["schema"], 1)
            self.assertEqual(len(state["failures"]), 1)

            stdout = io.StringIO()
            with mock.patch.object(sb, "doctor", return_value=failing), contextlib.redirect_stdout(stdout):
                second = sb.monitor(project)
            self.assertFalse(second["changed"])
            self.assertFalse(second["notified"])
            self.assertEqual(stdout.getvalue(), "")

            stdout = io.StringIO()
            with mock.patch.object(sb, "doctor", return_value=healthy), contextlib.redirect_stdout(stdout):
                recovered = sb.monitor(project)
            self.assertTrue(recovered["changed"])
            self.assertTrue(recovered["healthy"])
            self.assertTrue(recovered["notified"])
            self.assertIn("healthy again", stdout.getvalue())
            self.assertEqual(
                json.loads(state_path.read_text(encoding="utf-8"))["failures"], []
            )
            self.assertIn("healthy again", output.read_text(encoding="utf-8"))

    def test_monitor_hook_failure_does_not_fail_command(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            self._hook(project, "exit 7")
            stdout = io.StringIO()
            with mock.patch.object(
                sb, "doctor", return_value=[sb.Check("service", False, "down")]
            ), contextlib.redirect_stdout(stdout):
                result = sb.monitor(project)
                rc = sb.cmd_monitor(project, argparse.Namespace())
            self.assertEqual(rc, 0)
            self.assertTrue(result["changed"])
            self.assertFalse(result["notified"])
            self.assertIn("notify hook failed with exit status 7", stdout.getvalue())

    def test_monitor_command_is_registered(self):
        parser = sb.build_parser()
        args = parser.parse_args(["monitor"])
        self.assertIs(args.func, sb.cmd_monitor)

    def test_install_preflight_accepts_macos_docker_desktop(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.env_file.unlink()
            proc = subprocess.CompletedProcess(["docker"], 0, b"29.10.2\n", b"")
            with mock.patch.object(
                sb.os, "uname", return_value=mock.Mock(sysname="Darwin", machine="arm64")
            ), mock.patch.object(
                sb.shutil, "which", return_value="/usr/bin/tool"
            ), mock.patch.object(sb, "docker", return_value=proc), mock.patch.object(
                sb, "compose", return_value=subprocess.CompletedProcess(["docker"], 0, b"2.24.0\n", b"")
            ), mock.patch.object(
                sb, "compose_config", return_value={"services": {"hermes": {}}}
            ), mock.patch.object(sb, "semantic_compose_problems", return_value=[]), \
                    mock.patch.object(sb, "host_port_in_use", return_value=False):
                port, image = sb._install_preflight(project)
            self.assertEqual(port, 9120)
            self.assertEqual(image, NEW_REF)

    def test_doctor_rejects_malformed_latest_backup_checksum_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.backups_dir.mkdir(mode=0o700)
            archive = project.backups_dir / "shelfbox-backup-20260101T000000Z.tar.gz"
            archive.write_bytes(b"backup")
            sb.checksum_path(archive).write_text("not-a-digest\n", encoding="utf-8")
            with mock.patch.object(sb, "product_version", return_value="0.1.0"), \
                    mock.patch.object(sb, "deployment_state_version", return_value=1), \
                    mock.patch.object(sb, "current_image_ref", return_value=OLD_REF), \
                    mock.patch.object(sb, "hardening_problems", return_value=[]), \
                    mock.patch.object(sb.shutil, "disk_usage", return_value=mock.Mock(free=50 * 1024**3)), \
                    mock.patch.object(sb.shutil, "which", return_value=None), \
                    mock.patch.object(sb, "container_details", return_value={"running": False, "status": "exited", "health": "", "id": None, "restarts": 0}), \
                    mock.patch.object(sb, "stopped_container_diagnosis", return_value=""):
                checks = sb.doctor(project)
            checksum_checks = [c for c in checks if c.name == "latest backup checksum"]
            self.assertEqual(len(checksum_checks), 1)
            self.assertFalse(checksum_checks[0].ok)
            self.assertIn("invalid sidecar", checksum_checks[0].detail)


if __name__ == "__main__":
    unittest.main()
