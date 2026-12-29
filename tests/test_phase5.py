"""Unit tests for Phase 5 JSON checks and redacted diagnostics bundles."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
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
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "shelfbox"
LOADER = importlib.machinery.SourceFileLoader("shelfbox_cli_p5", str(SCRIPT))
SPEC = importlib.util.spec_from_loader("shelfbox_cli_p5", LOADER)
sb = importlib.util.module_from_spec(SPEC)
sys.modules["shelfbox_cli_p5"] = sb
LOADER.exec_module(sb)

OLD_REF = (
    "nousresearch/hermes-agent:v1.0.8@sha256:"
    "9e2becbb852d515be0261ae813bffbfc5bd0389446e90e7518f93b4d58be90a0"
)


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
        f"HERMES_IMAGE={OLD_REF}\nHERMES_WEBAPP_PORT=9120\n"
        f"SHELBOX_PROVIDER=basic\nSHELBOX_REMOTE_MODE=local\n{extra_env}",
        encoding="utf-8",
    )
    os.chmod(project.env_file, 0o600)
    return project


def ok_proc(stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0):
    return subprocess.CompletedProcess(["docker"], returncode, stdout, stderr)


class JsonOutputTests(unittest.TestCase):
    def _state(self):
        return {
            "webapp": {
                "enabled": True,
                "host": "0.0.0.0",
                "port": 9120,
                "public_url": "",
            },
            "trusted_proxies": [],
            "disabled_plugins": [],
            "basic_configured": True,
            "basic_complete": True,
            "basic_username": "alice",
            "oidc": {
                "issuer": "https://idp.example.com/realms/hermes",
                "client_id": "hermes-web",
                "scopes": "openid profile email",
                "secret_present": False,
            },
            "oauth": {"client_id": "", "portal_url": "", "config_client_id": ""},
            "registration": None,
            "env_auth_keys": [],
            "config_mode": 0o600,
            "env_mode": 0o600,
        }

    def test_status_json_contains_required_fields_and_is_redacted(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.backups_dir.mkdir(mode=0o700)
            archive = project.backups_dir / "shelfbox-backup-20260101T000000Z.tar.gz"
            archive.write_bytes(b"x")
            old = time.time() - 2 * 3600
            os.utime(archive, (old, old))

            def fake_http_get(port, path, timeout=5.0):
                if path == "/api/health":
                    return 200, '{"ok": true}'
                if path == "/api/status":
                    return 200, '{"auth_required": true, "auth_providers": ["basic"]}'
                if path == "/api/auth/me":
                    return 401, "{}"
                return 0, "no answer"

            with mock.patch.object(sb.shutil, "which", return_value="/usr/bin/docker"), \
                 mock.patch.object(sb, "container_details", return_value={"status": "running", "health": "healthy", "running": True, "restarts": 0}), \
                 mock.patch.object(sb, "hermes_config_state", return_value=self._state()), \
                 mock.patch.object(sb, "provider_config_problem", return_value="client_secret: should-not-leak"), \
                 mock.patch.object(sb, "project_volume_name", return_value="project_hermes-data"), \
                 mock.patch.object(sb, "http_get", side_effect=fake_http_get):
                data = sb.status_json_data(project)
            self.assertEqual(data["schema"], 1)
            self.assertEqual(data["schema_version"], 1)
            self.assertEqual(data["product"], "shelfbox")
            self.assertEqual(data["version"], sb.product_version())
            self.assertEqual(data["image_pin"], OLD_REF)
            self.assertTrue(data["image_pin_valid"])
            self.assertEqual(data["provider"], "basic")
            self.assertEqual(data["remote_mode"], "local")
            self.assertEqual(data["webapp"]["listener"], "ok")
            self.assertEqual(data["webapp"]["auth_gate"], "active")
            self.assertTrue(data["webapp"]["anonymous_rejected"])
            self.assertEqual(data["backups"]["count"], 1)
            self.assertAlmostEqual(data["backups"]["age_hours"], 2.0, delta=0.1)
            self.assertFalse(data["backups"]["stale"])
            dumped = json.dumps(data, sort_keys=True)
            self.assertNotIn("should-not-leak", dumped)
            self.assertIn("[REDACTED]", dumped)
            self.assertEqual(
                json.dumps(sb._redact_json_value(data), sort_keys=True),
                json.dumps(data, sort_keys=True),
            )

    def test_doctor_json_cli_exit_codes_and_redaction(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            results = [
                sb.Check("webapp health", True, "ok"),
                sb.Check("secret check", False, "password: hunter2"),
            ]
            stdout = io.StringIO()
            with mock.patch.object(sb, "doctor", return_value=results), \
                 mock.patch.object(
                     sb,
                     "status_json_data",
                     return_value={
                         "schema": 1,
                         "schema_version": 1,
                         "product": "shelfbox",
                         "version": sb.product_version(),
                         "image_pin": OLD_REF,
                         "provider": "basic",
                         "remote_mode": "local",
                         "backups": {"count": 0, "latest": None, "age_hours": None, "stale": None},
                         "webapp": {"listener": "ok", "auth_gate": "active"},
                     },
                 ), contextlib.redirect_stdout(stdout):
                code = sb.main(["doctor", "--json"], project=project)
            self.assertEqual(code, 1)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["schema"], 1)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["summary"]["failed"], 1)
            self.assertEqual(payload["checks"][0]["name"], "webapp health")
            self.assertNotIn("hunter2", stdout.getvalue())
            self.assertIn("[REDACTED]", payload["checks"][1]["detail"])

            stdout = io.StringIO()
            with mock.patch.object(sb, "doctor", return_value=[sb.Check("ok", True, "ok")]), \
                 mock.patch.object(
                     sb,
                     "status_json_data",
                     return_value={"schema": 1, "schema_version": 1, "product": "shelfbox", "version": sb.product_version()},
                 ), contextlib.redirect_stdout(stdout):
                code = sb.main(["doctor", "--json"], project=project)
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(stdout.getvalue())["ok"])

            status_stdout = io.StringIO()
            with mock.patch.object(
                sb,
                "status_json_data",
                return_value={"schema": 1, "schema_version": 1, "product": "shelfbox", "version": sb.product_version()},
            ), contextlib.redirect_stdout(status_stdout):
                code = sb.main(["status", "--json"], project=project)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(status_stdout.getvalue())["schema"], 1)

    def test_json_output_is_stably_sorted(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(sb.shutil, "which", return_value=None), \
                 mock.patch.object(sb, "container_details", return_value={"status": "exited", "health": "", "running": False}), \
                 mock.patch.object(sb, "http_get", return_value=(0, "refused")):
                data = sb.status_json_data(project)
            first = json.dumps(data, indent=2, sort_keys=True)
            second = json.dumps(data, indent=2, sort_keys=True)
            self.assertEqual(first, second)
            self.assertTrue(first.endswith("\n") or first.endswith("}"))


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class DiagnosticsBundleTests(unittest.TestCase):
    def test_default_bundle_is_private_redacted_and_excludes_secrets_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = make_project(
                root,
                "HOST_OIDC_SECRET=host-env-secret-value\n"
                "TS_AUTHKEY=tskey-auth-hostsecret12345\n",
            )
            project.backups_dir.mkdir(mode=0o700)
            (project.backups_dir / "shelfbox-backup-old.tar.gz").write_bytes(
                b"backup-secret-payload"
            )
            caddy_dir = project.root / ".shelbox" / "caddy" / "tls"
            caddy_dir.mkdir(parents=True)
            (caddy_dir / "key.pem").write_text(
                "-----BEGIN " + "PRIVATE KEY-----tls-secret-----END " + "PRIVATE KEY-----\n",
                encoding="utf-8",
            )
            (project.root / ".shelbox" / "tailscale").mkdir()
            (project.root / ".shelbox" / "tailscale" / "serve.json").write_text(
                '{"secret":"registration-secret"}\n', encoding="utf-8"
            )

            def fake_docker(proj, *args, **kwargs):
                if args[0] == "exec":
                    command = " ".join(args[2:])
                    if "hermes webapp --status" in command:
                        return ok_proc(
                            b"Webapp status\nclient_secret: yaml-hermes-secret\n"
                            b"HERMES_DASHBOARD_OIDC_CLIENT_SECRET=oidc-command-secret\n",
                            returncode=1,
                        )
                    if "hermes status --full" in command:
                        return ok_proc(
                            b"password_hash: scrypt$16384$8$1$abc$def\n"
                            b"tskey-auth-abcdef123456\n"
                        )
                    if "hermes doctor" in command:
                        return ok_proc(
                            b'{"password": "json-password-secret"}\n'
                            b"-----BEGIN " + b"PRIVATE KEY-----cmd-key-----END "
                            + b"PRIVATE KEY-----\n"
                        )
                    if "tail -n 200" in command:
                        return ok_proc(b"hermes-log-user-data\n")
                    return ok_proc(b"")
                if args[0] == "logs":
                    return ok_proc(b"", b"container-log-user-data\n")
                if args[0] == "inspect":
                    return ok_proc(
                        json.dumps(
                            [
                                {
                                    "State": {
                                        "Status": "running",
                                        "ExitCode": 0,
                                        "StartedAt": "2026-01-01T00:00:00Z",
                                        "FinishedAt": "0001-01-01T00:00:00Z",
                                    },
                                    "Config": {"Image": OLD_REF},
                                    "Mounts": [
                                        {
                                            "Type": "volume",
                                            "Name": "project_hermes-data",
                                            "Source": "/var/lib/docker/volumes/x",
                                            "Destination": "/opt/data",
                                            "RW": True,
                                        }
                                    ],
                                }
                            ]
                        ).encode()
                    )
                if args[0] == "version":
                    return ok_proc(b"29.10.2\n")
                if args[0] == "compose" and "version" in args:
                    return ok_proc(b"5.8.1\n")
                return ok_proc()

            status_data = {
                "schema": 1,
                "schema_version": 1,
                "product": "shelfbox",
                "version": sb.product_version(),
                "image_pin": OLD_REF,
                "provider": "basic",
                "remote_mode": "local",
                "backups": {"count": 1, "latest": "old", "age_hours": 2.0, "stale": False},
                "webapp": {"listener": "ok", "auth_gate": "active"},
                "detail": "tskey-auth-statussecret123",
            }
            compose_payload = {
                "services": {
                    "hermes": {
                        "image": OLD_REF,
                        "environment": {
                            "HERMES_DASHBOARD_OIDC_CLIENT_SECRET": "oidc-compose-secret",
                            "HERMES_YOLO_MODE": "0",
                        },
                    }
                }
            }
            results = [
                sb.Check("webapp health", True, "ok"),
                sb.Check(
                    "provider",
                    True,
                    "client_secret: doctor-secret-value",
                ),
            ]
            with mock.patch.object(sb, "status_json_data", return_value=status_data), \
                 mock.patch.object(sb, "doctor", return_value=results), \
                 mock.patch.object(sb, "_diagnostic_compose", return_value=sb._diagnostic_sanitize(compose_payload)), \
                 mock.patch.object(
                     sb,
                     "container_details",
                     return_value={
                         "id": "cid",
                         "status": "running",
                         "health": "healthy",
                         "running": True,
                         "restarts": 0,
                     },
                 ), \
                 mock.patch.object(sb, "docker", side_effect=fake_docker), \
                 mock.patch.object(sb.shutil, "which", return_value="/usr/bin/docker"):
                path = sb.create_diagnostics_bundle(project, include_logs=False)
            self.assertTrue(path.is_file())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            with tarfile.open(path, "r:gz") as tar:
                names = sorted(tar.getnames())
                self.assertIn("manifest.json", names)
                self.assertIn("status.json", names)
                self.assertIn("doctor.json", names)
                self.assertIn("host.json", names)
                self.assertIn("compose.sanitized.json", names)
                self.assertIn("hermes_commands.json", names)
                self.assertIn("container_state.json", names)
                self.assertIn("recovery.md", names)
                self.assertNotIn("logs/container.log", names)
                self.assertFalse(any(name.startswith("logs/") for name in names))
                self.assertFalse(
                    any(
                        part in ("backups", ".env", "tls", "volume", "registration.json")
                        for name in names
                        for part in name.split("/")
                    )
                )
                contents = {}
                for member in tar.getmembers():
                    if member.isfile():
                        handle = tar.extractfile(member)
                        assert handle is not None
                        contents[member.name] = handle.read()
                manifest = json.loads(contents["manifest.json"].decode())
                self.assertEqual(manifest["schema"], 1)
                self.assertEqual(manifest["product"], "shelfbox")
                self.assertFalse(manifest["logs_included"])
                for name, meta in manifest["files"].items():
                    self.assertIn(name, contents)
                    self.assertEqual(
                        hashlib.sha256(contents[name]).hexdigest(), meta["sha256"]
                    )
                combined = b"\n".join(contents.values()).decode("utf-8", "replace")
                for secret in (
                    "host-env-secret-value",
                    "tskey-auth-hostsecret12345",
                    "backup-secret-payload",
                    "tls-secret",
                    "registration-secret",
                    "yaml-hermes-secret",
                    "oidc-command-secret",
                    "scrypt$16384$8$1$abc$def",
                    "tskey-auth-abcdef123456",
                    "json-password-secret",
                    "cmd-key",
                    "oidc-compose-secret",
                    "doctor-secret-value",
                    "tskey-auth-statussecret123",
                    "hermes-log-user-data",
                    "container-log-user-data",
                ):
                    self.assertNotIn(secret, combined, secret)
                self.assertIn("HERMES_YOLO_MODE", contents["compose.sanitized.json"].decode())

    def test_logs_require_opt_in_and_warn(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            status_data = {
                "schema": 1,
                "schema_version": 1,
                "product": "shelfbox",
                "version": sb.product_version(),
            }
            results = [sb.Check("ok", True, "ok")]

            def fake_docker(proj, *args, **kwargs):
                if args[0] == "logs":
                    return ok_proc(b"", b"log line with tskey-auth-logsecret12345\n")
                if args[0] == "exec":
                    return ok_proc(b"hermes log line\n")
                return ok_proc()

            stderr = io.StringIO()
            stdout = io.StringIO()
            with mock.patch.object(sb, "status_json_data", return_value=status_data), \
                 mock.patch.object(sb, "doctor", return_value=results), \
                 mock.patch.object(sb, "compose_config", return_value={}), \
                 mock.patch.object(
                     sb,
                     "container_details",
                     return_value={"id": "cid", "status": "running", "running": True},
                 ), \
                 mock.patch.object(sb, "docker", side_effect=fake_docker), \
                 mock.patch.object(sb.shutil, "which", return_value="/usr/bin/docker"), \
                 contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = sb.cmd_diagnostics(
                    project, argparse.Namespace(include_logs=True, logs=True, output=None)
                )
            self.assertEqual(code, 0)
            self.assertIn("Warning", stderr.getvalue())
            self.assertIn("Diagnostics bundle written to", stdout.getvalue())
            path_line = stdout.getvalue().split("Diagnostics bundle written to ", 1)[1].splitlines()[0]
            path = Path(path_line)
            with tarfile.open(path, "r:gz") as tar:
                names = tar.getnames()
                self.assertIn("logs/container.log", names)
                manifest_handle = tar.extractfile("manifest.json")
                assert manifest_handle is not None
                manifest = json.loads(manifest_handle.read().decode())
                self.assertTrue(manifest["logs_included"])
                self.assertTrue(manifest["warnings"])
                log_handle = tar.extractfile("logs/container.log")
                assert log_handle is not None
                log_text = log_handle.read().decode()
                self.assertNotIn("tskey-auth-logsecret12345", log_text)
                self.assertIn("[REDACTED]", log_text)

    def test_diagnostics_cli_help_lists_logs_opt_in(self):
        proc = subprocess.run(
            [str(SCRIPT), "diagnostics", "--help"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--logs", proc.stdout)


if __name__ == "__main__":
    unittest.main()
