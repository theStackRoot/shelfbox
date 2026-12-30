"""Unit tests for Phase 4 upgrades, recovery safety, and secret boundaries."""

from __future__ import annotations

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
LOADER = importlib.machinery.SourceFileLoader("shelfbox_cli_p4", str(SCRIPT))
SPEC = importlib.util.spec_from_loader("shelfbox_cli_p4", LOADER)
sb = importlib.util.module_from_spec(SPEC)
sys.modules["shelfbox_cli_p4"] = sb
LOADER.exec_module(sb)

OLD_REF = (
    "nousresearch/hermes-agent:v1.0.8@sha256:"
    "9e2becbb852d515be0261ae813bffbfc5bd0389446e90e7518f93b4d58be90a0"
)
NEW_REF = (
    "nousresearch/hermes-agent:v1.1.2@sha256:"
    "9f8dd7b15c93167a77a9fc0b72eca822d1ff35c322f5cdd0381c3bb18ca3d312"
)
NEW_DIGEST = "sha256:" + "d" * 64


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


def ok_proc(stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0):
    return subprocess.CompletedProcess(["docker"], returncode, stdout, stderr)


def make_release_archive(
    directory: Path,
    *,
    version: str = "0.2.0",
    files: dict[str, bytes] | None = None,
    root_name: str | None = None,
    metadata_overrides: dict | None = None,
    include_sidecar: bool = True,
) -> Path:
    default_files: dict[str, bytes] = {
        "shelfbox": b"#!/usr/bin/env python3\nprint('new release')\n",
        "install.sh": b"#!/usr/bin/env bash\necho new\n",
        "compose.yaml": (PROJECT_ROOT / "compose.yaml").read_bytes(),
        "compose.caddy.yaml": (PROJECT_ROOT / "compose.caddy.yaml").read_bytes(),
        "compose.tailscale.yaml": (PROJECT_ROOT / "compose.tailscale.yaml").read_bytes(),
        ".env.example": (PROJECT_ROOT / ".env.example").read_bytes(),
        "VERSION": (version + "\n").encode(),
        "LICENSE": b"MIT\n",
        "README.md": b"# Shelfbox\n",
        "CHANGELOG.md": b"# Changelog\n",
        "SECURITY.md": b"# Security\n",
        "docs/product-contract.md": b"# Product contract\n",
    }
    if files:
        default_files.update(files)
    directory.mkdir(parents=True, exist_ok=True)
    root_name = root_name or f"shelfbox-v{version}"
    archive = directory / f"shelfbox-v{version}.tar.gz"
    metadata = {
        "schema": 1,
        "product": "shelfbox",
        "version": version,
        "tag": f"v{version}",
        "commit": "a" * 40,
        "source_date_epoch": 1700000000,
        "images": [{"role": "hermes", "image": OLD_REF, "digest": OLD_REF.split("@", 1)[1]}],
        "files": {
            name: hashlib.sha256(data).hexdigest()
            for name, data in sorted(default_files.items())
            if name not in ("RELEASE.json", "sbom.cdx.json")
        },
    }
    if metadata_overrides:
        metadata.update(metadata_overrides)
    all_files = dict(default_files)
    if "RELEASE.json" not in all_files:
        all_files["RELEASE.json"] = (
            json.dumps(metadata, indent=2, sort_keys=True) + "\n"
        ).encode()
    if "sbom.cdx.json" not in all_files:
        all_files["sbom.cdx.json"] = b'{"bomFormat":"CycloneDX"}\n'
    with tarfile.open(archive, "w:gz") as tar:
        root = tarfile.TarInfo(root_name)
        root.type = tarfile.DIRTYPE
        root.mode = 0o755
        tar.addfile(root)
        dirs: set[str] = set()
        for name in sorted(all_files):
            parts = name.split("/")[:-1]
            for index in range(1, len(parts) + 1):
                dirs.add(f"{root_name}/{'/'.join(parts[:index])}")
        for directory_name in sorted(dirs):
            info = tarfile.TarInfo(directory_name)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            tar.addfile(info)
        for name in sorted(all_files):
            data = all_files[name]
            info = tarfile.TarInfo(f"{root_name}/{name}")
            info.size = len(data)
            info.mode = 0o755 if name in ("shelfbox", "install.sh") else 0o644
            tar.addfile(info, io.BytesIO(data))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if include_sidecar:
        (archive.with_name(archive.name + ".sha256")).write_text(
            f"{digest}  {archive.name}\n", encoding="utf-8"
        )
    return archive


class UpdateSelectionAndIdentityTests(unittest.TestCase):
    def test_latest_stable_uses_semver_and_ignores_recency_preview_dates_and_platforms(self):
        payload = {
            "results": [
                {"name": "v1.10.0", "digest": NEW_DIGEST, "last_updated": "2026-01-01T00:00:00Z", "images": [{"os": "linux", "architecture": "amd64"}]},
                {"name": "v1.9.0", "digest": "sha256:" + "9" * 64, "last_updated": "2026-12-31T00:00:00Z", "images": [{"os": "linux", "architecture": "amd64"}]},
                {"name": "v1.11.0-pr1-abc", "digest": "sha256:" + "8" * 64, "last_updated": "2026-12-31T00:00:00Z", "images": [{"os": "linux", "architecture": "amd64"}]},
                {"name": "v1.11.0-desktop", "digest": "sha256:" + "7" * 64, "last_updated": "2026-12-31T00:00:00Z", "images": [{"os": "linux", "architecture": "amd64"}]},
                {"name": "latest", "digest": "sha256:" + "6" * 64, "images": [{"os": "linux", "architecture": "amd64"}]},
                {"name": "v2026.9.24", "digest": "sha256:" + "5" * 64, "last_updated": "2026-12-31T00:00:00Z", "images": [{"os": "linux", "architecture": "amd64"}]},
                {"name": "v1.12.0", "digest": "sha256:" + "4" * 64, "last_updated": "2027-01-01T00:00:00Z", "images": [{"os": "linux", "architecture": "arm64"}]},
            ]
        }
        with mock.patch.object(sb, "host_platform", return_value="linux/amd64"):
            selected = sb.select_latest_stable(payload)
        self.assertEqual(selected["tag"], "v1.10.0")
        self.assertEqual(selected["ref"], f"nousresearch/hermes-agent:v1.10.0@{NEW_DIGEST}")

    def test_pulled_image_identity_must_include_requested_digest(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            expected = f"{sb.IMAGE_REPO}@{sb.parse_ref(NEW_REF)['digest']}"
            with mock.patch.object(
                sb,
                "docker",
                return_value=ok_proc(f'["{expected}"]\n'.encode()),
            ):
                result = sb.verify_pulled_image(project, NEW_REF)
            self.assertEqual(result, expected)
            with mock.patch.object(
                sb,
                "docker",
                return_value=ok_proc(
                    f'["{sb.IMAGE_REPO}@sha256:{"e" * 64}"]\n'.encode()
                ),
            ):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.verify_pulled_image(project, NEW_REF)
            self.assertIn("identity mismatch", str(caught.exception))

    def test_platform_mismatch_refuses_before_stopping_service(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(
                sb, "host_platform", return_value="linux/amd64"
            ), mock.patch.object(
                sb, "remote_platforms", return_value={"linux/arm64"}
            ), mock.patch.object(sb, "stop_service") as stop, mock.patch.object(
                sb, "start_service"
            ) as start:
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.apply_update(project, NEW_REF)
            self.assertIn("does not serve linux/amd64", str(caught.exception))
            stop.assert_not_called()
            start.assert_not_called()

    def test_default_pins_are_v1_1_2_and_matching(self):
        env_text = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        compose_text = (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn(f"HERMES_IMAGE={NEW_REF}", env_text)
        self.assertIn(NEW_REF, compose_text)
        self.assertNotIn(OLD_REF, env_text)


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class ReleaseUpgradeTests(unittest.TestCase):
    def _old_project(self, root: Path) -> sb.Project:
        project = make_project(root)
        (project.root / "shelfbox").write_text("#!/usr/bin/env python3\n# old\n", encoding="utf-8")
        os.chmod(project.root / "shelfbox", 0o755)
        (project.root / "install.sh").write_text("#!/usr/bin/env bash\n# old\n", encoding="utf-8")
        os.chmod(project.root / "install.sh", 0o755)
        (project.root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        docs = project.root / "docs"
        docs.mkdir()
        (docs / "product-contract.md").write_text("old docs\n", encoding="utf-8")
        project.backups_dir.mkdir(mode=0o700)
        (project.backups_dir / "shelfbox-backup-old.tar.gz").write_bytes(b"backup")
        caddy = project.root / ".shelbox" / "caddy"
        caddy.mkdir(parents=True)
        (caddy / "Caddyfile").write_text("old caddy\n", encoding="utf-8")
        sb.write_release_manifest(project)
        return project

    def test_release_upgrade_replaces_managed_files_and_preserves_user_state(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = self._old_project(root / "project")
            env_before = project.env_file.read_bytes()
            archive = make_release_archive(root, version="0.2.0")
            with mock.patch.object(
                sb, "_install_preflight", return_value=(9120, OLD_REF)
            ), mock.patch.object(
                sb,
                "_install_locked",
                side_effect=lambda proj, **kwargs: sb.write_release_manifest(proj) or 0,
            ) as reconcile:
                result = sb.upgrade_release(project, archive)
            self.assertEqual(result["previous"], "0.1.0")
            self.assertEqual(result["version"], "0.2.0")
            reconcile.assert_called_once()
            self.assertEqual((project.root / "VERSION").read_text().strip(), "0.2.0")
            self.assertIn("new release", (project.root / "shelfbox").read_text())
            self.assertEqual(
                stat.S_IMODE((project.root / "shelfbox").stat().st_mode), 0o755
            )
            self.assertEqual(
                stat.S_IMODE((project.root / "install.sh").stat().st_mode), 0o755
            )
            self.assertEqual(project.env_file.read_bytes(), env_before)
            self.assertEqual(sb.env_get(project, "HERMES_IMAGE"), OLD_REF)
            self.assertTrue(
                (project.backups_dir / "shelfbox-backup-old.tar.gz").is_file()
            )
            self.assertEqual(
                (project.root / ".shelbox" / "caddy" / "Caddyfile").read_text(),
                "old caddy\n",
            )
            manifest = json.loads(
                (project.root / sb.RELEASE_MANIFEST_FILE).read_text()
            )
            self.assertEqual(manifest["version"], "0.2.0")
            self.assertIn("shelfbox", manifest["files"])

    def test_release_upgrade_rolls_back_code_and_config_on_reconcile_failure(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = self._old_project(root / "project")
            old_shelfbox = (project.root / "shelfbox").read_text()
            old_version = (project.root / "VERSION").read_text()
            old_compose = project.compose_file.read_text()
            old_manifest = (project.root / sb.RELEASE_MANIFEST_FILE).read_text()
            env_before = project.env_file.read_bytes()
            archive = make_release_archive(root, version="0.2.0")
            with mock.patch.object(
                sb, "_install_preflight", return_value=(9120, OLD_REF)
            ), mock.patch.object(
                sb,
                "_install_locked",
                side_effect=sb.ShelfBoxError("reconcile failed"),
            ), mock.patch.object(
                sb,
                "container_details",
                return_value={"running": False, "status": "exited"},
            ), mock.patch.object(sb, "_service_running", return_value=False), \
                 mock.patch.object(sb, "docker", return_value=ok_proc(returncode=1)):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.upgrade_release(project, archive)
            self.assertIn("reconcile failed", str(caught.exception))
            self.assertIn("previous release files and configuration restored", str(caught.exception))
            self.assertEqual((project.root / "shelfbox").read_text(), old_shelfbox)
            self.assertEqual((project.root / "VERSION").read_text(), old_version)
            self.assertEqual(project.compose_file.read_text(), old_compose)
            self.assertEqual(
                (project.root / sb.RELEASE_MANIFEST_FILE).read_text(), old_manifest
            )
            self.assertEqual(project.env_file.read_bytes(), env_before)

    def test_release_upgrade_preflight_failure_leaves_stack_untouched(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = self._old_project(root / "project")
            old_shelfbox = (project.root / "shelfbox").read_text()
            old_version = (project.root / "VERSION").read_text()
            archive = make_release_archive(root, version="0.2.0")
            with mock.patch.object(
                sb, "_install_preflight", side_effect=sb.ShelfBoxError("preflight failed")
            ), mock.patch.object(sb, "_install_locked") as install, mock.patch.object(
                sb, "project_volume_name", return_value="test-volume"
            ), mock.patch.object(
                sb,
                "container_details",
                return_value={"running": True, "status": "running"},
            ), mock.patch.object(sb, "_service_running", return_value=False), \
                 mock.patch.object(
                     sb, "docker", return_value=ok_proc(returncode=1)
                 ), mock.patch.object(sb, "compose") as compose, \
                 mock.patch.object(sb, "start_service") as start, \
                 mock.patch.object(
                     sb,
                     "verify_runtime",
                     return_value=[sb.Check("webapp health", True, "ok")],
                 ), mock.patch.object(sb, "wait_service_healthy"), \
                 mock.patch.object(sb, "seal_volume_permissions"):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.upgrade_release(project, archive)
            self.assertIn("preflight failed", str(caught.exception))
            self.assertIn(
                "previous release files and configuration restored",
                str(caught.exception),
            )
            install.assert_not_called()
            compose.assert_not_called()
            start.assert_not_called()
            self.assertEqual((project.root / "shelfbox").read_text(), old_shelfbox)
            self.assertEqual((project.root / "VERSION").read_text(), old_version)

    def test_release_upgrade_refuses_modified_managed_files(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = self._old_project(root / "project")
            project.compose_file.write_text("locally edited\n", encoding="utf-8")
            archive = make_release_archive(root, version="0.2.0")
            with mock.patch.object(sb, "begin_transaction") as begin:
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.upgrade_release(project, archive)
            self.assertIn("local modifications", str(caught.exception))
            self.assertIn("compose.yaml", str(caught.exception))
            begin.assert_not_called()
            self.assertEqual(project.compose_file.read_text(), "locally edited\n")

    def test_release_archive_tamper_and_unsafe_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = self._old_project(root / "project")
            archive = make_release_archive(root, version="0.2.0")
            raw = bytearray(archive.read_bytes())
            raw[-1] ^= 0xFF
            archive.write_bytes(bytes(raw))
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb.upgrade_release(project, archive)
            self.assertIn("checksum", str(caught.exception))

            env_archive = make_release_archive(
                root / "env", version="0.2.1", files={".env": b"SECRET=1\n"}
            )
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb.upgrade_release(project, env_archive)
            self.assertIn("unexpected path", str(caught.exception))

            bad_meta = make_release_archive(
                root / "meta", version="0.2.2", metadata_overrides={"tag": "v9.9.9"}
            )
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb.upgrade_release(project, bad_meta)
            self.assertIn("tag does not match", str(caught.exception))

    def test_release_archive_requires_complete_file_hashes(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            project = self._old_project(root / "project")
            missing = make_release_archive(
                root / "missing", version="0.2.3", metadata_overrides={"files": {}}
            )
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb.upgrade_release(project, missing)
            self.assertIn("missing file hashes", str(caught.exception))


class RedactionAndBackupVisibilityTests(unittest.TestCase):
    def test_redaction_masks_secret_values_and_patterns(self):
        sb.add_redaction_secret("ActiveSecretValue-42")
        text = "\n".join(
            [
                "echo ActiveSecretValue-42",
                "HERMES_DASHBOARD_OIDC_CLIENT_SECRET=oidc-secret-value",
                "password_hash: scrypt$16384$8$1$abc$def",
                "tskey-auth-abcdef123456",
                "-----BEGIN " + "PRIVATE KEY-----abc-----END " + "PRIVATE KEY-----",
                '"password": "hunter2"',
                '{"token": "json-token-value"}',
                '{"api_key": "json-api-key-value", "access_token": "json-access-value"}',
                "client_secret: yaml-secret",
                "https://user:url-secret@example.com/path",
            ]
        )
        redacted = sb.redact_secret_values(text)
        for secret in (
            "ActiveSecretValue-42",
            "oidc-secret-value",
            "scrypt$16384$8$1$abc$def",
            "tskey-auth-abcdef123456",
            "BEGIN PRIVATE KEY",
            "hunter2",
            "json-token-value",
            "json-api-key-value",
            "json-access-value",
            "yaml-secret",
            "url-secret",
        ):
            self.assertNotIn(secret, redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_main_redacts_active_secret_in_error_path(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            secret = "ProviderSecret-XYZ-987"
            sb.add_redaction_secret(secret)
            stderr = io.StringIO()
            with mock.patch.object(
                sb,
                "set_provider",
                side_effect=sb.ShelfBoxError(f"failure echoed {secret}"),
            ), contextlib.redirect_stderr(stderr):
                code = sb.main(
                    [
                        "provider",
                        "set",
                        "self-hosted",
                        "--issuer",
                        "https://idp.example.com/realms/hermes",
                        "--client-id",
                        "hermes-web",
                    ],
                    project=project,
                )
            self.assertEqual(code, 1)
            self.assertNotIn(secret, stderr.getvalue())
            self.assertIn("[REDACTED]", stderr.getvalue())

    def test_restored_provider_inference_handles_preserved_credentials_and_disabled_plugins(self):
        state = {
            "basic_configured": True,
            "disabled_plugins": ["dashboard_auth/basic", "dashboard_auth/nous"],
            "oidc": {
                "issuer": "https://idp.example.com/realms/hermes",
                "client_id": "hermes-web",
            },
            "oauth": {},
            "registration": None,
        }
        self.assertEqual(
            sb.infer_provider_from_state(state, "basic"), "self-hosted"
        )
        state_no_disabled = dict(state, disabled_plugins=[])
        self.assertEqual(
            sb.infer_provider_from_state(state_no_disabled, "basic"), "basic"
        )
        nous_state = {
            "basic_configured": True,
            "disabled_plugins": ["dashboard_auth/basic", "dashboard_auth/self_hosted"],
            "oidc": {},
            "oauth": {"client_id": "agent:abc"},
            "registration": {
                "own_client": True,
                "client_id": "agent:abc",
                "portal": "https://portal.nousresearch.com",
            },
        }
        self.assertEqual(sb.infer_provider_from_state(nous_state, "basic"), "nous")

    def test_status_text_includes_backup_age(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.backups_dir.mkdir(mode=0o700)
            archive = project.backups_dir / "shelfbox-backup-20260101T000000Z.tar.gz"
            archive.write_bytes(b"x")
            old = time.time() - 3 * 3600
            os.utime(archive, (old, old))
            output = io.StringIO()
            with mock.patch.object(
                sb,
                "container_details",
                return_value={"status": "running", "health": "healthy", "running": True},
            ), mock.patch.object(sb, "hermes_config_state", return_value=None), mock.patch.object(
                sb, "project_volume_name", return_value="test_volume"
            ), mock.patch.object(sb.shutil, "which", return_value="/usr/bin/docker"), \
                 contextlib.redirect_stdout(output):
                sb.status(project)
            text = output.getvalue()
            self.assertIn("backups     :", text)
            self.assertIn("age 3.0 h", text)
            self.assertIn("backup age  :", text)


if __name__ == "__main__":
    unittest.main()
