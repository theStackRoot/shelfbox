"""Unit tests for Phase 3 lifecycle correctness and bounded onboarding."""

from __future__ import annotations

import base64
import contextlib
import fcntl
import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "shelfbox"
LOADER = importlib.machinery.SourceFileLoader("shelfbox_cli_p3", str(SCRIPT))
SPEC = importlib.util.spec_from_loader("shelfbox_cli_p3", LOADER)
sb = importlib.util.module_from_spec(SPEC)
sys.modules["shelfbox_cli_p3"] = sb
LOADER.exec_module(sb)

OLD_REF = (
    "nousresearch/hermes-agent:v1.0.8@sha256:"
    "9e2becbb852d515be0261ae813bffbfc5bd0389446e90e7518f93b4d58be90a0"
)
NEW_DIGEST = "sha256:" + "d" * 64
NEW_REF = f"nousresearch/hermes-agent:v1.1.0@{NEW_DIGEST}"


def make_project(root: Path, extra_env: str = "") -> sb.Project:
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
        f"HERMES_IMAGE={OLD_REF}\nHERMES_WEBAPP_PORT=9120\n{extra_env}",
        encoding="utf-8",
    )
    os.chmod(project.env_file, 0o600)
    return project


def ok_proc(stdout: bytes = b"", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["docker"], returncode, stdout, b"")


def hermes_snapshot(
    config: bytes = b"webapp:\n  enabled: true\n",
    env: bytes | None = b"OTHER=keep\n",
    registration: bytes | None = None,
) -> dict:
    files = {}
    for name, data in (
        ("config.yaml", config),
        (".env", env),
        ("registration.json", registration),
    ):
        if data is None:
            files[name] = {"exists": False}
        else:
            files[name] = {
                "exists": True,
                "mode": 0o600,
                "data": base64.b64encode(data).decode("ascii"),
            }
    return {"files": files, "webapp_dir_exists": registration is not None}


def make_archive(
    directory: Path,
    members: list[tuple[tarfile.TarInfo, bytes | None]],
    *,
    manifest: dict | None = None,
    extra_members: list[tuple[tarfile.TarInfo, bytes | None]] | None = None,
) -> Path:
    archive = directory / "backup.tar.gz"
    if manifest is None:
        manifest = {
            "schema": 1,
            "product": "shelfbox",
            "kind": "backup",
            "created_at": "2026-01-01T00:00:00Z",
            "image_ref": OLD_REF,
            "note": "",
            "file_count": sum(
                1 for member, _ in members if member.isreg()
            ),
            "data_bytes": sum(
                len(data) for member, data in members if data is not None and member.isreg()
            ),
        }
    payload = (json.dumps(manifest) + "\n").encode("utf-8")
    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo("manifest.json")
        info.size = len(payload)
        info.mode = 0o600
        tar.addfile(info, io.BytesIO(payload))
        for member, data in (extra_members or []):
            if data is not None:
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
            else:
                tar.addfile(member)
        for member, data in members:
            if data is not None:
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
            else:
                tar.addfile(member)
    digest = sb.sha256_file(archive)
    (archive.with_name(archive.name + ".sha256")).write_text(
        f"{digest}  {archive.name}\n", encoding="utf-8"
    )
    return archive


def reg_file(name: str, data: bytes, mode: int = 0o644, kind: bytes = tarfile.REGTYPE) -> tarfile.TarInfo:
    member = tarfile.TarInfo(name)
    member.type = kind
    member.mode = mode
    return member


class MutationLockTests(unittest.TestCase):
    def test_os_lock_reports_running_operation_and_is_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            lock_path = project.root / sb.LOCK_FILE_NAME
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.write(fd, b"provider self-hosted\n")
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    with sb.mutation_lock(project, "backup"):
                        pass
                self.assertIn("provider self-hosted", str(caught.exception))
                self.assertIn("another Shelfbox operation is running", str(caught.exception))
                self.assertEqual(stat.S_IMODE(lock_path.stat().st_mode), 0o600)
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
            with sb.mutation_lock(project, "backup"):
                self.assertIn("backup", lock_path.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(lock_path.stat().st_mode), 0o600)

    def test_busy_mutation_fails_before_state_change_but_status_stays_available(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            fd = os.open(project.root / sb.LOCK_FILE_NAME, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.write(fd, b"update\n")
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr), mock.patch.object(
                    sb, "container_details"
                ) as details:
                    code = sb.main(["backup"], project=project)
                self.assertEqual(code, 1)
                self.assertIn("another Shelfbox operation is running", stderr.getvalue())
                details.assert_not_called()
                self.assertFalse(project.backups_dir.exists())

                stdout = io.StringIO()
                with mock.patch.object(
                    sb,
                    "container_details",
                    return_value={"status": "running", "health": "healthy", "running": True},
                ), mock.patch.object(sb, "hermes_config_state", return_value=None), mock.patch.object(
                    sb, "project_volume_name", return_value="test_volume"
                ), mock.patch.object(sb.shutil, "which", return_value="/usr/bin/docker"):
                    with contextlib.redirect_stdout(stdout):
                        code = sb.status(project)
                self.assertEqual(code, 0)
                self.assertIn("Shelfbox status", stdout.getvalue())
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)


class ComposeHelperTests(unittest.TestCase):
    def test_compose_helper_resolves_effective_compose_file_entries(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_REMOTE_MODE=caddy\n"
                "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n",
            )
            captured = {}

            def fake_run(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["cwd"] = kwargs.get("cwd")
                return ok_proc()

            with mock.patch.object(sb, "run_cmd", side_effect=fake_run):
                sb.compose(project, "config", "--format", "json")
            cmd = captured["cmd"]
            self.assertEqual(cmd[:3], ["docker", "compose", "-f"])
            self.assertIn(str(project.root / "compose.yaml"), cmd)
            self.assertIn(str(project.root / "compose.caddy.yaml"), cmd)
            config_index = cmd.index("config")
            self.assertLess(
                max(cmd.index(str(project.root / "compose.yaml")), cmd.index(str(project.root / "compose.caddy.yaml"))),
                config_index,
            )

    def test_compose_helper_rejects_missing_override_file(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "COMPOSE_FILE=compose.yaml:compose.missing.yaml\n",
            )
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb.effective_compose_files(project)
            self.assertIn("missing Compose file", str(caught.exception))


class TransactionTests(unittest.TestCase):
    def _patch_begin(self, snapshot):
        return [
            mock.patch.object(sb, "project_volume_name", return_value="test-volume"),
            mock.patch.object(sb, "docker", return_value=ok_proc()),
            mock.patch.object(sb, "container_details", return_value={"running": False, "status": "exited"}),
            mock.patch.object(sb, "remote_mode", return_value="local"),
            mock.patch.object(sb, "_service_running", return_value=False),
            mock.patch.object(sb, "hermes_snapshot_volume", return_value=snapshot),
        ]

    def test_rollback_restores_env_generated_and_hermes_state(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            root = project.root / ".shelbox" / "caddy"
            root.mkdir(parents=True)
            (root / "Caddyfile").write_text("old\n", encoding="utf-8")
            os.chmod(root / "Caddyfile", 0o600)
            env_before = project.env_file.read_bytes()
            snapshot = hermes_snapshot()
            patches = self._patch_begin(snapshot)
            with contextlib.ExitStack() as stack:
                for patcher in patches:
                    stack.enter_context(patcher)
                stack.enter_context(
                    mock.patch.object(sb, "hermes_snapshot_volume", side_effect=[snapshot, snapshot])
                )
                restore = stack.enter_context(
                    mock.patch.object(sb, "hermes_restore_volume")
                )
                tx = sb.begin_transaction(project, "test")
                tx.stack_touched = False
                project.env_file.write_text("CHANGED=1\n", encoding="utf-8")
                (root / "Caddyfile").write_text("new\n", encoding="utf-8")
                result = sb.rollback_transaction(project, tx)
            self.assertTrue(result["ok"], result)
            self.assertEqual(project.env_file.read_bytes(), env_before)
            self.assertEqual((root / "Caddyfile").read_text(encoding="utf-8"), "old\n")
            restore.assert_called_once()
            payload = restore.call_args.args[1]
            self.assertTrue(payload["files"]["config.yaml"]["exists"])
            self.assertFalse(tx.directory.exists())
            self.assertFalse((project.root / ".shelbox" / "transactions").exists())
            self.assertTrue(root.is_dir())

    def test_incomplete_rollback_retains_private_recovery_artifacts_and_reports_checks(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            snapshot = hermes_snapshot()
            patches = self._patch_begin(snapshot)
            with contextlib.ExitStack() as stack:
                for patcher in patches:
                    stack.enter_context(patcher)
                stack.enter_context(
                    mock.patch.object(sb, "hermes_snapshot_volume", side_effect=[snapshot, snapshot])
                )
                stack.enter_context(
                    mock.patch.object(
                        sb,
                        "hermes_restore_volume",
                        side_effect=sb.ShelfBoxError("restore helper failed"),
                    )
                )
                tx = sb.begin_transaction(project, "test-failure")
                result = sb.rollback_transaction(project, tx)
            self.assertFalse(result["ok"])
            self.assertIsNotNone(result["recovery_path"])
            recovery = Path(result["recovery_path"])
            self.assertTrue(recovery.is_dir())
            self.assertEqual(stat.S_IMODE(recovery.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((recovery / "manifest.json").stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((recovery / "host.env").stat().st_mode), 0o600)
            self.assertTrue((recovery / "rollback-result.json").is_file())
            suffix = sb.rollback_error_suffix(result)
            self.assertIn("rollback incomplete", suffix)
            self.assertIn(str(recovery), suffix)
            self.assertIn("restore Hermes state", suffix)
            self.assertNotIn("previous configuration restored", suffix)
            self.assertFalse(result["checks"]["restore Hermes state"])

    def test_rollback_restarts_previous_stack_and_verifies_it(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_REMOTE_MODE=caddy\nCOMPOSE_FILE=compose.yaml:compose.caddy.yaml\n",
            )
            snapshot = hermes_snapshot()
            with mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(sb, "docker", return_value=ok_proc(stdout=b"[]")), \
                 mock.patch.object(
                     sb,
                     "container_details",
                     return_value={"running": True, "status": "running", "id": "cid"},
                 ), \
                 mock.patch.object(sb, "_service_running", side_effect=[True, False]), \
                 mock.patch.object(sb, "remote_mode", return_value="caddy"), \
                 mock.patch.object(sb, "hermes_snapshot_volume", side_effect=[snapshot, snapshot]), \
                 mock.patch.object(sb, "hermes_restore_volume"), \
                 mock.patch.object(sb, "compose", return_value=ok_proc()), \
                 mock.patch.object(sb, "start_service") as start, \
                 mock.patch.object(sb, "wait_service_running") as wait, \
                 mock.patch.object(
                     sb, "verify_runtime", return_value=[sb.Check("ok", True, "ok")]
                 ) as verify:
                tx = sb.begin_transaction(project, "remote-test")
                tx.stack_touched = True
                result = sb.rollback_transaction(project, tx)
            self.assertTrue(result["ok"], result)
            start.assert_called_once_with(project, recreate=True)
            wait.assert_called_once()
            verify.assert_called_once()

    def test_rollback_stops_before_restore_when_current_stack_cannot_stop(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            snapshot = hermes_snapshot()
            patches = self._patch_begin(snapshot)
            with contextlib.ExitStack() as stack:
                for patcher in patches:
                    stack.enter_context(patcher)
                stack.enter_context(
                    mock.patch.object(
                        sb,
                        "compose",
                        return_value=ok_proc(returncode=1),
                    )
                )
                restore = stack.enter_context(
                    mock.patch.object(sb, "hermes_restore_volume")
                )
                start = stack.enter_context(mock.patch.object(sb, "start_service"))
                tx = sb.begin_transaction(project, "test-stop-failure")
                tx.stack_touched = True
                project.env_file.write_text("CHANGED=1\n", encoding="utf-8")
                result = sb.rollback_transaction(project, tx)
            self.assertFalse(result["ok"])
            self.assertFalse(result["checks"]["stop current stack"])
            self.assertIsNotNone(result["recovery_path"])
            self.assertTrue(Path(result["recovery_path"]).is_dir())
            self.assertIn("could not be stopped", " ".join(result["errors"]))
            restore.assert_not_called()
            start.assert_not_called()
            self.assertEqual(project.env_file.read_text(encoding="utf-8"), "CHANGED=1\n")

    def test_provider_failure_restarts_previous_stack_and_reports_verified_rollback(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            env_before = project.env_file.read_bytes()
            state = {
                "webapp": {"enabled": True, "host": "0.0.0.0", "port": 9120, "public_url": ""},
                "trusted_proxies": [],
                "disabled_plugins": [],
                "basic_configured": True,
                "oidc": {
                    "issuer": "https://idp.example.com/realms/hermes",
                    "client_id": "hermes-web",
                    "scopes": "openid profile email",
                    "secret_present": False,
                },
                "oauth": {"client_id": "", "portal_url": "", "config_client_id": ""},
                "registration": None,
                "config_mode": 0o600,
                "env_mode": 0o600,
                "env_auth_keys": [],
            }
            with mock.patch.object(sb, "probe_hermes_image"), \
                 mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(sb, "docker", return_value=ok_proc(returncode=1)), \
                 mock.patch.object(
                     sb,
                     "container_details",
                     return_value={"running": True, "status": "running", "id": "cid"},
                 ), \
                 mock.patch.object(sb, "_service_running", return_value=False), \
                 mock.patch.object(sb, "hermes_snapshot_volume", return_value=hermes_snapshot()), \
                 mock.patch.object(sb, "hermes_restore_volume"), \
                 mock.patch.object(sb, "stop_service") as stop, \
                 mock.patch.object(sb, "compose", return_value=ok_proc()), \
                 mock.patch.object(sb, "hermes_apply", return_value=state), \
                 mock.patch.object(sb, "hermes_config_state", return_value=state), \
                 mock.patch.object(
                     sb,
                     "start_service",
                     side_effect=[sb.ShelfBoxError("start failed"), None],
                 ) as start, \
                 mock.patch.object(
                     sb, "verify_runtime", return_value=[sb.Check("ok", True, "ok")]
                 ):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.set_provider(
                        project,
                        "self-hosted",
                        issuer="https://idp.example.com/realms/hermes",
                        client_id="hermes-web",
                    )
            self.assertIn("start failed", str(caught.exception))
            self.assertIn("previous configuration restored", str(caught.exception))
            self.assertEqual(project.env_file.read_bytes(), env_before)
            stop.assert_called_once()
            self.assertEqual(start.call_count, 2)


class PublicHermesInterfaceTests(unittest.TestCase):
    def test_no_private_hermes_module_imports_or_private_config_helpers(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("hermes" + "_cli", text)
        self.assertNotIn("atomic_" + "config_replace", text)
        self.assertNotIn("read_" + "user_config_raw", text)
        self.assertIn("hermes webapp password", text)
        self.assertIn("webapp\", \"register\"", text)

    def test_basic_credentials_use_public_password_stdin_command(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(
                sb, "hermes_command", return_value=ok_proc()
            ) as command, mock.patch.object(sb, "hermes_prepare_volume") as prepare:
                sb.set_basic_credentials(project, "alice", "CorrectHorseBattery1!")
            args = command.call_args.args[1]
            self.assertEqual(args[:3], ["webapp", "password", "--username"])
            self.assertIn("--password-stdin", args)
            self.assertNotIn("CorrectHorseBattery1!", args)
            self.assertEqual(command.call_args.kwargs["input_data"], b"CorrectHorseBattery1!\n")
            prepare.assert_called_once()
            with mock.patch.object(sb, "hermes_command") as command2:
                with self.assertRaises(sb.ShelfBoxError):
                    sb.set_basic_credentials(project, "alice", "short")
            command2.assert_not_called()

    def test_probe_failure_blocks_provider_change_before_transaction(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            before = project.env_file.read_bytes()
            with mock.patch.object(
                sb,
                "probe_hermes_image",
                side_effect=sb.ShelfBoxError("required public command missing"),
            ), mock.patch.object(sb, "begin_transaction") as begin:
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.set_provider(
                        project,
                        "self-hosted",
                        issuer="https://idp.example.com/realms/hermes",
                        client_id="hermes-web",
                    )
            self.assertIn("required public command missing", str(caught.exception))
            begin.assert_not_called()
            self.assertEqual(project.env_file.read_bytes(), before)
            self.assertFalse((project.root / ".shelbox").exists())

    def test_probe_image_checks_public_commands_without_network_or_volume(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(sb, "docker", return_value=ok_proc()) as docker_mock:
                sb.probe_hermes_image(project, OLD_REF)
            args = docker_mock.call_args.args
            self.assertIn("--network", args)
            self.assertEqual(args[args.index("--network") + 1], "none")
            self.assertIn("--tmpfs", args)
            script = args[-1]
            self.assertIn("hermes config --help", script)
            self.assertIn("hermes config set --help", script)
            self.assertIn("hermes config get webapp.enabled", script)
            self.assertIn("hermes webapp password --help", script)
            self.assertIn("hermes webapp register --help", script)
            self.assertIn("hermes webapp --status", script)
            self.assertIn("--status", script)


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class SemanticComposeCheckTests(unittest.TestCase):
    def _compose_payload(self, project):
        return sb.compose_config(project)

    def test_valid_profiles_pass_semantic_hardening(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            for mode, extra in (
                ("local", ""),
                (
                    "caddy",
                    "SHELBOX_REMOTE_MODE=caddy\n"
                    "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n"
                    "SHELBOX_PROVIDER=self-hosted\n"
                    "SHELBOX_PUBLIC_URL=https://hermes.example.com\n"
                    "SHELBOX_EDGE_SUBNET=172.30.0.0/24\n"
                    "SHELBOX_CADDY_DOMAIN=hermes.example.com\n"
                    "SHELBOX_HOST_UID=1000\nSHELBOX_HOST_GID=1000\n",
                ),
                (
                    "tailscale",
                    "SHELBOX_REMOTE_MODE=tailscale\n"
                    "COMPOSE_FILE=compose.yaml:compose.tailscale.yaml\n"
                    "SHELBOX_PROVIDER=self-hosted\n"
                    "SHELBOX_PUBLIC_URL=https://hermes.tailnet.ts.net\n"
                    "SHELBOX_EDGE_SUBNET=172.30.0.0/24\n"
                    "SHELBOX_TAILSCALE_HOSTNAME=hermes\n",
                ),
            ):
                with self.subTest(mode=mode):
                    mode_root = root / mode
                    project = make_project(mode_root, extra)
                    self.assertEqual(sb.semantic_compose_problems(project, mode), [])

    def test_semantic_checks_reject_tampered_security_configuration(self):
        cases = [
            ("entrypoint", "    command: [\"gateway\", \"run\"]", "    entrypoint: [\"/bin/sh\"]\n    command: [\"gateway\", \"run\"]", "entrypoint"),
            ("privileged", "    restart: unless-stopped", "    restart: unless-stopped\n    privileged: true", "privileged"),
            ("network mode", "    restart: unless-stopped", "    restart: unless-stopped\n    network_mode: host", "network_mode"),
            ("cap drop", "    cap_drop:\n      - ALL\n", "", "cap_drop"),
            ("floating image", "image: ${HERMES_IMAGE:-nousresearch/hermes-agent:v1.1.2@sha256:9f8dd7b15c93167a77a9fc0b72eca822d1ff35c322f5cdd0381c3bb18ca3d312}", "image: nousresearch/hermes-agent:v1.1.2", "digest"),
            ("yolo", '      HERMES_YOLO_MODE: "0"', '      HERMES_YOLO_MODE: "1"', "HERMES_YOLO_MODE"),
            ("write safe root", '      HERMES_WRITE_SAFE_ROOT: "/opt/data"', '      HERMES_WRITE_SAFE_ROOT: "/"', "HERMES_WRITE_SAFE_ROOT"),
            ("healthcheck", "    healthcheck:\n      test: [\"CMD\", \"curl\", \"-fsS\", \"http://127.0.0.1:9120/api/health\"]\n      interval: 15s\n      timeout: 5s\n      retries: 12\n      start_period: 60s\n", "", "healthcheck"),
            ("logging", "    logging:\n      driver: json-file\n      options:\n        max-size: \"10m\"\n        max-file: \"3\"\n", "", "logging"),
            ("bind mount", "      - hermes-data:/opt/data", "      - /var/lib/hostdata:/opt/data", "host bind mount"),
            ("docker socket", "      - hermes-data:/opt/data", "      - /var/run/docker.sock:/var/run/docker.sock", "Docker socket"),
            ("named volume", "      - hermes-data:/opt/data", "      - /tmp:/opt/data", "named hermes-data volume"),
            ("port exposure", '      - "127.0.0.1:${HERMES_WEBAPP_PORT:-9120}:9120"', '      - "0.0.0.0:${HERMES_WEBAPP_PORT:-9120}:9120"', "loopback"),
        ]
        for label, old, new, expected in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp_name:
                project = make_project(Path(tmp_name))
                compose = project.compose_file
                text = compose.read_text(encoding="utf-8")
                self.assertIn(old, text)
                compose.write_text(text.replace(old, new), encoding="utf-8")
                problems = sb.hardening_problems(project)
                self.assertTrue(problems, f"{label}: expected problems")
                self.assertTrue(
                    any(expected.lower() in item.lower() for item in problems),
                    f"{label}: {problems}",
                )

    def test_active_edge_override_checks_are_semantic(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_REMOTE_MODE=caddy\n"
                "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n",
            )
            override = project.root / "compose.caddy.yaml"
            override.write_text(
                override.read_text(encoding="utf-8").replace(
                    "no-new-privileges:true", "no-new-privileges:false"
                ),
                encoding="utf-8",
            )
            problems = sb.hardening_problems(project)
            self.assertTrue(any("compose.caddy.yaml" in item for item in problems), problems)
            self.assertTrue(any("no-new-privileges" in item for item in problems), problems)

    def test_remote_access_checks_reject_stale_overrides_legacy_keys_and_wide_trusted_proxies(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_PROVIDER=self-hosted\n"
                "SHELBOX_REMOTE_MODE=caddy\n"
                "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n"
                "SHELBOX_PUBLIC_URL=https://hermes.example.com\n"
                "SHELBOX_EDGE_SUBNET=172.30.0.0/24\n",
            )
            state = {
                "webapp": {
                    "enabled": True,
                    "host": "0.0.0.0",
                    "port": 9120,
                    "public_url": "https://hermes.example.com",
                },
                "trusted_proxies": ["172.30.0.0/24", "10.0.0.0/24"],
                "disabled_plugins": ["dashboard_auth/basic", "dashboard_auth/nous"],
                "basic_configured": True,
                "oidc": {
                    "issuer": "https://idp.example.com/realms/hermes",
                    "client_id": "hermes-web",
                    "scopes": "openid profile email",
                    "secret_present": False,
                    "config_secret_present": True,
                },
                "oauth": {"client_id": "", "portal_url": "", "config_client_id": ""},
                "registration": None,
                "legacy_dashboard_enabled": True,
                "legacy_dashboard_public_url": "https://legacy.example.com",
                "env_auth_keys": [
                    "HERMES_DASHBOARD_OIDC_ISSUER",
                    "HERMES_DASHBOARD_OAUTH_CLIENT_ID",
                ],
                "config_mode": 0o600,
                "env_mode": 0o600,
            }
            with mock.patch.object(
                sb, "remote_mode_config_problems", return_value=[]
            ), mock.patch.object(sb, "public_listener_problems", return_value=[]):
                checks = {
                    item.name: item
                    for item in sb.remote_access_checks(project, state, None)
                }
            self.assertFalse(checks["trusted proxies"].ok)
            self.assertIn("outside the dedicated edge subnet", checks["trusted proxies"].detail)
            self.assertFalse(checks["Hermes auth compatibility"].ok)
            detail = checks["Hermes auth compatibility"].detail
            self.assertIn("legacy dashboard", detail)
            self.assertIn("HERMES_DASHBOARD_OAUTH_CLIENT_ID", detail)
            self.assertIn("client secret", detail)

    def test_local_mode_rejects_trusted_proxies(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            state = {
                "webapp": {
                    "enabled": True,
                    "host": "0.0.0.0",
                    "port": 9120,
                    "public_url": "",
                },
                "trusted_proxies": ["172.30.0.0/24"],
                "disabled_plugins": [],
                "basic_configured": True,
                "oidc": {},
                "oauth": {},
                "registration": None,
                "config_mode": 0o600,
                "env_mode": 0o600,
            }
            with mock.patch.object(
                sb, "remote_mode_config_problems", return_value=[]
            ), mock.patch.object(sb, "public_listener_problems", return_value=[]):
                checks = {
                    item.name: item
                    for item in sb.remote_access_checks(project, state, None)
                }
            self.assertFalse(checks["trusted proxies"].ok)
            self.assertIn("empty in local mode", checks["trusted proxies"].detail)

    def test_fail_closed_webapp_listener_diagnosis_uses_status_and_exit_78(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            docker_calls = []

            def fake_docker(proj, *args, **kwargs):
                docker_calls.append(args)
                if args[0] == "exec":
                    return subprocess.CompletedProcess(
                        ["docker"], 1, b"", b"Webapp listener disabled by auth gate"
                    )
                if args[0] == "inspect":
                    return ok_proc(b"running|78|3\n")
                if args[0] == "logs":
                    return ok_proc(b"", b"gateway exited with code 78 (fail-closed)\n")
                return ok_proc()

            with mock.patch.object(sb, "http_get", return_value=(0, "connection refused")), \
                 mock.patch.object(
                     sb,
                     "container_details",
                     return_value={
                         "running": True,
                         "status": "running",
                         "health": "",
                         "id": "cid",
                         "restarts": 3,
                     },
                 ), \
                 mock.patch.object(sb, "expected_provider", return_value="basic"), \
                 mock.patch.object(sb, "docker", side_effect=fake_docker):
                checks = {item.name: item for item in sb.runtime_checks_once(project)}
            detail = checks["webapp health"].detail
            self.assertIn("refused", detail)
            self.assertIn("hermes webapp --status", detail)
            self.assertIn("exit=78", detail)
            self.assertIn("failed closed with exit 78", detail)
            self.assertTrue(any(call[0] == "exec" and "webapp" in call for call in docker_calls))

    def test_stopped_container_diagnosis_reports_exit_78(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(
                sb,
                "docker",
                side_effect=[
                    ok_proc(b"exited|78|2\n"),
                    ok_proc(b"", b"fail-closed exit 78\n"),
                ],
            ):
                detail = sb.stopped_container_diagnosis(
                    project, {"id": "cid", "status": "exited"}
                )
            self.assertIn("exit=78", detail)
            self.assertIn("failed closed with exit 78", detail)


class ArchiveIntegrityTests(unittest.TestCase):
    def test_manifest_fields_and_types_are_validated_before_use(self):
        base_members = [(reg_file("data/keep.txt", b"payload"), b"payload")]
        bad_manifests = []
        good = {
            "schema": 1,
            "product": "shelfbox",
            "kind": "backup",
            "created_at": "2026-01-01T00:00:00Z",
            "image_ref": OLD_REF,
            "note": "",
            "file_count": 1,
            "data_bytes": 7,
        }
        for field, value in (
            ("schema", True),
            ("schema", 2),
            ("product", "other"),
            ("kind", 1),
            ("created_at", None),
            ("image_ref", 123),
            ("note", []),
            ("file_count", "1"),
            ("file_count", -1),
            ("file_count", True),
            ("data_bytes", "7"),
            ("data_bytes", -1),
        ):
            manifest = dict(good)
            manifest[field] = value
            bad_manifests.append((f"{field}={value!r}", manifest))
        missing = dict(good)
        missing.pop("file_count")
        bad_manifests.append(("missing file_count", missing))
        for label, manifest in bad_manifests:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp_name:
                archive = make_archive(Path(tmp_name), base_members, manifest=manifest)
                with self.assertRaises(sb.ShelfBoxError):
                    sb.verify_archive(archive)

    def test_duplicate_manifest_and_unsupported_member_types_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            member = reg_file("data/a.txt", b"a")
            archive = make_archive(
                root,
                [(member, b"a")],
                extra_members=[(reg_file("manifest.json", b"{}"), b"{}")],
            )
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb.verify_archive(archive)
            self.assertIn("more than once", str(caught.exception).lower())

        for kind, label in ((tarfile.CHRTYPE, "character device"), (tarfile.FIFOTYPE, "fifo")):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp_name:
                root = Path(tmp_name)
                member = reg_file("data/odd", b"", kind=kind)
                archive = make_archive(root, [(member, None)])
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.verify_archive(archive)
                self.assertIn("unsupported type", str(caught.exception))

    def test_restore_uses_private_staged_copy_and_rejects_tamper_before_volume_change(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = make_project(root / "project")
            archive = make_archive(root, [(reg_file("data/keep.txt", b"payload"), b"payload")])
            raw = bytearray(archive.read_bytes())
            raw[-1] ^= 0xFF
            archive.write_bytes(bytes(raw))
            with mock.patch.object(sb, "_load_staged_volume_data") as load, \
                 mock.patch.object(sb, "begin_transaction") as begin, \
                 mock.patch.object(sb, "create_archive") as safety:
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.run_restore(project, archive)
            self.assertIn("checksum", str(caught.exception))
            load.assert_not_called()
            begin.assert_not_called()
            safety.assert_not_called()

        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            archive = make_archive(root, [(reg_file("data/keep.txt", b"payload"), b"payload")])
            with sb.staged_archive(archive) as (staged, manifest):
                self.assertNotEqual(staged.resolve(), archive.resolve())
                self.assertEqual(stat.S_IMODE(staged.parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
                self.assertEqual(manifest["file_count"], 1)
                archive.write_bytes(b"swapped after staging")
                data_root, _ = sb.extract_archive(staged, root / "out")
                self.assertEqual((data_root / "keep.txt").read_bytes(), b"payload")
            self.assertFalse(staged.exists())

    def test_restore_rollback_incomplete_keeps_safety_archive_and_recovery_files(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = make_project(root / "project")
            archive = make_archive(root, [(reg_file("data/keep.txt", b"payload"), b"payload")])
            safety = project.root / "backups" / "shelfbox-pre-restore-test.tar.gz"
            safety.parent.mkdir(parents=True)
            safety.write_bytes(b"bad")
            env_before = project.env_file.read_bytes()
            with mock.patch.object(sb, "probe_hermes_image"), \
                 mock.patch.object(sb, "container_details", return_value={"running": False, "status": "exited"}), \
                 mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(sb, "docker", return_value=ok_proc(returncode=1)), \
                 mock.patch.object(sb, "_service_running", return_value=False), \
                 mock.patch.object(sb, "hermes_snapshot_volume", return_value=hermes_snapshot()), \
                 mock.patch.object(sb, "_load_staged_volume_data", side_effect=sb.ShelfBoxError("load failed")), \
                 mock.patch.object(sb, "create_archive", return_value=safety), \
                 mock.patch.object(sb, "compose", return_value=ok_proc()), \
                 mock.patch.object(sb, "stop_service"), \
                 mock.patch.object(
                     sb,
                     "start_service",
                     return_value=None,
                 ):
                # Force rollback's data restore to fail as well.
                with mock.patch.object(
                    sb, "load_volume_data", side_effect=sb.ShelfBoxError("safety load failed")
                ):
                    with self.assertRaises(sb.ShelfBoxError) as caught:
                        sb.run_restore(project, archive)
            text = str(caught.exception)
            self.assertIn("restore failed", text)
            self.assertIn("rollback incomplete", text)
            self.assertIn("recovery files retained at", text)
            self.assertNotIn("previous configuration restored", text)
            self.assertIn(str(safety), text)
            self.assertEqual(project.env_file.read_bytes(), env_before)


class BrowserHandoffTests(unittest.TestCase):
    def _free_request(self, port: int, method: str, path: str, body: bytes = b"", headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            data = response.read(65536).decode("utf-8", "replace")
            return response.status, dict(response.getheaders()), data
        finally:
            conn.close()

    def test_browser_handoff_rejects_token_origin_and_csrf_then_redirects(self):
        handoff = sb.FirstRunBrowserHandoff(
            webapp_port=9120, default_username="alice", timeout=5
        )
        url = handoff.start()
        port = handoff.port
        self.assertTrue(url.startswith(f"http://127.0.0.1:{port}/onboard?token="))
        self.assertIsNotNone(port)
        result: dict = {}

        def serve():
            try:
                result["credentials"] = handoff.wait()
            except BaseException as exc:  # pragma: no cover - surfaced below
                result["error"] = exc

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            status, headers, _ = self._free_request(
                port, "GET", "/onboard?token=wrong"
            )
            self.assertEqual(status, 403)
            self.assertNotIn("Access-Control-Allow-Origin", headers)
            status, _, _ = self._free_request(
                port, "GET", f"/onboard?token={handoff.token}"
            )
            self.assertEqual(status, 200)
            form_body = (
                f"csrf={handoff.csrf_token}&username=alice&password=CorrectHorseBattery1!"
            ).encode()
            common = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(form_body)),
            }
            status, _, _ = self._free_request(
                port,
                "POST",
                f"/onboard?token={handoff.token}",
                form_body,
                {"Origin": "http://evil.example", **common},
            )
            self.assertEqual(status, 403)
            bad_csrf = (
                "csrf=wrong&username=alice&password=CorrectHorseBattery1!"
            ).encode()
            status, _, _ = self._free_request(
                port,
                "POST",
                f"/onboard?token={handoff.token}",
                bad_csrf,
                {
                    "Origin": handoff.origin,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Content-Length": str(len(bad_csrf)),
                },
            )
            self.assertEqual(status, 403)
            status, headers, body = self._free_request(
                port,
                "POST",
                f"/onboard?token={handoff.token}",
                form_body,
                {"Origin": handoff.origin, **common},
            )
            self.assertEqual(status, 303)
            self.assertEqual(headers.get("Location"), "http://127.0.0.1:9120/")
            self.assertNotIn("CorrectHorseBattery1!", body)
            self.assertNotIn("Access-Control-Allow-Origin", headers)
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(
                result.get("credentials"), ("alice", "CorrectHorseBattery1!")
            )
            with self.assertRaises(OSError):
                self._free_request(port, "GET", f"/onboard?token={handoff.token}")
        finally:
            handoff.close()

    def test_browser_handoff_times_out_and_writes_no_secret_files_or_logs(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            before = sorted(str(path.relative_to(root)) for path in root.rglob("*"))
            handoff = sb.FirstRunBrowserHandoff(webapp_port=9120, timeout=0.4)
            handoff.start()
            stdout = io.StringIO()
            stderr = io.StringIO()
            start = time.monotonic()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    handoff.wait()
            elapsed = time.monotonic() - start
            self.assertIn("timed out", str(caught.exception))
            self.assertLess(elapsed, 3)
            after = sorted(str(path.relative_to(root)) for path in root.rglob("*"))
            self.assertEqual(before, after)
            self.assertNotIn("CorrectHorseBattery1!", stdout.getvalue())
            self.assertNotIn("CorrectHorseBattery1!", stderr.getvalue())
            self.assertIsNone(handoff.credentials)


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class InstallerTests(unittest.TestCase):
    def test_installer_is_thin_delegation_to_python_cli(self):
        text = (PROJECT_ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn('"$SCRIPT_DIR/shelfbox" install', text)
        self.assertIn("exec", text)
        self.assertNotIn("run_bootstrap_with_credentials", text)
        self.assertNotIn("verify_deployment", text)
        self.assertNotIn("docker compose -f", text)
        self.assertIn("--browser", text)

    def test_cli_install_help_advertises_browser_and_stdin_options(self):
        proc = subprocess.run(
            [str(SCRIPT), "install", "--help"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--webapp-username", proc.stdout)
        self.assertIn("--webapp-password-stdin", proc.stdout)
        self.assertIn("--browser", proc.stdout)

    def test_install_preflight_uses_env_example_port_and_image_for_fresh_install(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = make_project(root)
            project.env_file.unlink()
            example = project.root / ".env.example"
            example.write_text(
                example.read_text(encoding="utf-8")
                .replace("HERMES_WEBAPP_PORT=9120", "HERMES_WEBAPP_PORT=19999")
                .replace(
                    "nousresearch/hermes-agent:v1.1.2@sha256:9f8dd7b15c93167a77a9fc0b72eca822d1ff35c322f5cdd0381c3bb18ca3d312",
                    OLD_REF,
                ),
                encoding="utf-8",
            )
            with mock.patch.object(sb, "host_port_in_use", return_value=False), \
                 mock.patch.object(
                     sb,
                     "docker",
                     return_value=ok_proc(b"29.10.2\n"),
                 ):
                port, image = sb._install_preflight(project)
            self.assertEqual(port, 19999)
            self.assertEqual(image, OLD_REF)
            self.assertFalse(project.env_file.exists())

    def test_installer_preflight_failure_creates_no_deployment_resources(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = make_project(root)
            project.env_file.unlink()
            with mock.patch.object(sb, "host_port_in_use", return_value=True), \
                 mock.patch.object(
                     sb,
                     "service_container_details",
                     return_value={"status": "missing", "running": False},
                 ), \
                 mock.patch.object(sb, "probe_hermes_image") as probe, \
                 mock.patch.object(sb, "_pull_image") as pull, \
                 mock.patch.object(sb, "mutation_lock") as lock:
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.install_project(
                        project,
                        webapp_username="alice",
                        webapp_password_stdin=False,
                    )
            self.assertIn("is already in use", str(caught.exception))
            self.assertFalse(project.env_file.exists())
            self.assertFalse((project.root / ".shelbox").exists())
            probe.assert_not_called()
            pull.assert_not_called()
            lock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
