"""Unit tests for the Phase 0 product and release foundation (no Docker needed)."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "shelfbox"
VERSION_FILE = PROJECT_ROOT / "VERSION"
OLD_REF = (
    "nousresearch/hermes-agent:v1.0.8@sha256:"
    "9e2becbb852d515be0261ae813bffbfc5bd0389446e90e7518f93b4d58be90a0"
)
NEW_REF = (
    "nousresearch/hermes-agent:v1.1.2@sha256:"
    "9f8dd7b15c93167a77a9fc0b72eca822d1ff35c322f5cdd0381c3bb18ca3d312"
)

LOADER = importlib.machinery.SourceFileLoader("shelfbox_cli_p0", str(SCRIPT))
SPEC = importlib.util.spec_from_loader("shelfbox_cli_p0", LOADER)
sb = importlib.util.module_from_spec(SPEC)
sys.modules["shelfbox_cli_p0"] = sb
LOADER.exec_module(sb)

RELEASE_SCRIPT = PROJECT_ROOT / "scripts" / "build-release.py"
RELEASE_LOADER = importlib.machinery.SourceFileLoader("shelfbox_release_p0", str(RELEASE_SCRIPT))
RELEASE_SPEC = importlib.util.spec_from_loader("shelfbox_release_p0", RELEASE_LOADER)
rb = importlib.util.module_from_spec(RELEASE_SPEC)
sys.modules["shelfbox_release_p0"] = rb
RELEASE_LOADER.exec_module(rb)


def make_project(tmp: Path, extra_env: str = "") -> sb.Project:
    (tmp / "compose.yaml").write_text(
        (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    project = sb.Project(tmp)
    (tmp / ".env").write_text(
        f"HERMES_IMAGE={OLD_REF}\nHERMES_WEBAPP_PORT=9120\n{extra_env}",
        encoding="utf-8",
    )
    os.chmod(tmp / ".env", 0o600)
    return project


def run(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    input_data: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        env=env,
        input=input_data,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
        check=False,
    )


def write_fake_host_tools(bin_dir: Path, *, engine: str, compose: str) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    docker = bin_dir / "docker"
    script = """#!/usr/bin/env bash
case "${1:-}" in
  info)
    exit 0
    ;;
  version)
    printf '%s\\n' '__ENGINE__'
    exit 0
    ;;
  compose)
    case "${2:-}" in
      version)
        if [ "${3:-}" = "--short" ]; then
          printf '%s\\n' '__COMPOSE__'
        else
          printf 'Docker Compose version v%s\\n' '__COMPOSE__'
        fi
        exit 0
        ;;
    esac
    ;;
esac
exit 0
"""
    docker.write_text(
        script.replace("__ENGINE__", engine).replace("__COMPOSE__", compose),
        encoding="utf-8",
    )
    os.chmod(docker, 0o755)
    curl = bin_dir / "curl"
    curl.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    os.chmod(curl, 0o755)


def make_installer_dir(root: Path, env_text: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for source, name in (
        (PROJECT_ROOT / ".env.example", ".env.example"),
        (PROJECT_ROOT / "compose.yaml", "compose.yaml"),
        (PROJECT_ROOT / "VERSION", "VERSION"),
        (PROJECT_ROOT / "install.sh", "install.sh"),
    ):
        shutil.copy2(source, root / name)
    env_file = root / ".env"
    env_file.write_text(env_text, encoding="utf-8")
    os.chmod(env_file, 0o600)
    return root


def git(root: Path, *args: str) -> str:
    proc = run(["git", *args], cwd=root)
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc.stdout.strip()


def make_release_repo(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    for relative in rb.INCLUDE_FILES:
        shutil.copy2(PROJECT_ROOT / relative, root / relative)
    shutil.copytree(PROJECT_ROOT / "docs", root / "docs")
    (root / ".gitignore").write_text("dist/\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "config", "user.name", "Shelfbox Tests")
    git(root, "config", "user.email", "tests@example.invalid")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "test release")
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    git(root, "tag", f"v{version}")
    return version


class VersionAndNamingTests(unittest.TestCase):
    def test_version_file_is_the_single_product_version(self):
        version = sb.product_version()
        self.assertEqual(version, VERSION_FILE.read_text(encoding="utf-8").strip())
        self.assertRegex(version, r"^[0-9]+\.[0-9]+\.[0-9]+$")

    def test_cli_and_installer_report_the_release_version(self):
        version = sb.product_version()
        cli = run([str(SCRIPT), "--version"])
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertEqual(cli.stdout.strip(), f"Shelfbox {version}")

        installer = run([str(PROJECT_ROOT / "install.sh"), "--version"])
        self.assertEqual(installer.returncode, 0, installer.stderr)
        self.assertEqual(installer.stdout.strip(), f"Shelfbox {version}")

        help_text = run([str(PROJECT_ROOT / "install.sh"), "--help"]).stdout
        self.assertIn("--version", help_text)
        self.assertNotIn("Phase", help_text)
        self.assertNotIn("Shelfbox v0", help_text)

        cli_help = run([str(SCRIPT), "--help"]).stdout
        self.assertIn("Shelfbox", cli_help)
        self.assertNotIn("ShelfBox", cli_help)
        self.assertNotIn("Phase", cli_help)

    def test_user_facing_docs_contain_no_phase_or_legacy_naming(self):
        checked = [
            PROJECT_ROOT / "README.md",
            PROJECT_ROOT / "SECURITY.md",
            PROJECT_ROOT / "CHANGELOG.md",
            PROJECT_ROOT / ".env.example",
            PROJECT_ROOT / "install.sh",
            PROJECT_ROOT / "get.sh",
            PROJECT_ROOT / "compose.yaml",
            PROJECT_ROOT / "compose.caddy.yaml",
            PROJECT_ROOT / "compose.tailscale.yaml",
        ]
        checked.extend(sorted((PROJECT_ROOT / "docs").glob("*.md")))
        for path in checked:
            text = path.read_text(encoding="utf-8")
            for forbidden in ("ShelfBox", "Shelfbox v0", "Phase 0", "Phase 1", "Phase 2"):
                self.assertNotIn(forbidden, text, f"{forbidden!r} found in {path}")

    def test_status_shows_product_version_and_image_pin_separately(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            output = io.StringIO()
            with mock.patch.object(
                sb,
                "container_details",
                return_value={"status": "running", "health": "healthy", "running": True},
            ), mock.patch.object(sb, "hermes_config_state", return_value=None), mock.patch.object(
                sb, "project_volume_name", return_value="shelfbox_hermes-data"
            ):
                with contextlib.redirect_stdout(output):
                    code = sb.status(project)
            text = output.getvalue()
            self.assertEqual(code, 0)
            self.assertIn(f"version     : {sb.product_version()}", text)
            self.assertIn("state schema: 1", text)
            self.assertIn(f"image pin   : {OLD_REF}", text)


class DeploymentStateCompatibilityTests(unittest.TestCase):
    def test_missing_state_version_is_legacy_version_one(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            self.assertIsNone(sb.env_get(project, "SHELBOX_STATE_VERSION"))
            self.assertEqual(sb.deployment_state_version(project), 1)

    def test_current_state_version_accepts_and_preserves_unknown_settings(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_STATE_VERSION=1\nUNRELATED_SETTING=keep-me\n",
            )
            self.assertEqual(sb.deployment_state_version(project), 1)
            sb.write_env_value(project, "HERMES_IMAGE", OLD_REF)
            text = project.env_file.read_text(encoding="utf-8")
            self.assertIn("SHELBOX_STATE_VERSION=1", text)
            self.assertIn("UNRELATED_SETTING=keep-me", text)

    def test_future_and_invalid_state_versions_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name), "SHELBOX_STATE_VERSION=2\n")
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb.deployment_state_version(project)
            self.assertIn("unsupported deployment state version", str(caught.exception))
            self.assertIn("Upgrade Shelfbox", str(caught.exception))

        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name), "SHELBOX_STATE_VERSION=abc\n")
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb.deployment_state_version(project)
            self.assertIn("invalid SHELBOX_STATE_VERSION", str(caught.exception))

    def test_noncanonical_state_versions_are_invalid(self):
        for value in ("0", "01", "+1"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp_name:
                project = make_project(
                    Path(tmp_name), f"SHELBOX_STATE_VERSION={value}\n"
                )
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.deployment_state_version(project)
                self.assertIn("invalid SHELBOX_STATE_VERSION", str(caught.exception))

    def test_unreadable_env_is_reported_clearly(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(Path, "read_text", side_effect=PermissionError("denied")):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.deployment_state_version(project)
            self.assertIn("cannot read", str(caught.exception))
            self.assertIn(".env", str(caught.exception))

    def test_non_regular_env_is_rejected_as_unreadable_state(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.env_file.unlink()
            project.env_file.mkdir()
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb.deployment_state_version(project)
            self.assertIn("cannot read", str(caught.exception))
            self.assertIn("not a regular file", str(caught.exception))

    def test_cli_rejects_future_state_before_running_command(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name), "SHELBOX_STATE_VERSION=2\n")
            before = project.env_file.read_bytes()
            stderr = io.StringIO()
            with mock.patch.object(sb, "cmd_status") as command:
                with contextlib.redirect_stderr(stderr):
                    code = sb.main(["status"], project=project)
            self.assertEqual(code, 1)
            self.assertIn("unsupported deployment state version", stderr.getvalue())
            command.assert_not_called()
            self.assertEqual(project.env_file.read_bytes(), before)

    def test_cli_version_works_even_with_future_state(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name), "SHELBOX_STATE_VERSION=2\n")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout), self.assertRaises(SystemExit) as caught:
                sb.main(["--version"], project=project)
            self.assertEqual(caught.exception.code, 0)
            self.assertEqual(stdout.getvalue().strip(), f"Shelfbox {sb.product_version()}")


class SupportMatrixTests(unittest.TestCase):
    def test_version_parser_accepts_docker_compose_formats(self):
        self.assertEqual(sb.parse_version("29.10.2"), (29, 10, 2))
        self.assertEqual(sb.parse_version("v5.8.1"), (5, 8, 1))
        self.assertEqual(sb.parse_version("2.21.0-desktop.1"), (2, 21, 0))
        self.assertEqual(sb.parse_version("24.0.0+dfsg1"), (24, 0, 0))
        self.assertIsNone(sb.parse_version("unknown"))

    def test_doctor_reports_unsupported_docker_and_compose_versions(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            docker_proc = mock.Mock(returncode=0, stdout=b"23.12.0\n", stderr=b"")
            compose_proc = mock.Mock(returncode=0, stdout=b"2.20.1\n", stderr=b"")
            with mock.patch.object(sb.shutil, "which", return_value="/usr/bin/docker"), \
                 mock.patch.object(sb, "docker", return_value=docker_proc), \
                 mock.patch.object(sb, "compose", return_value=compose_proc), \
                 mock.patch.object(sb, "hardening_problems", return_value=[]), \
                 mock.patch.object(sb, "hermes_config_state", return_value={}), \
                 mock.patch.object(sb, "remote_access_checks", return_value=[]), \
                 mock.patch.object(
                     sb,
                     "container_details",
                     return_value={"running": False, "status": "exited", "health": ""},
                 ), \
                 mock.patch.object(
                     sb.shutil, "disk_usage", return_value=mock.Mock(free=50 * 1024**3)
                 ):
                checks = {item.name: item for item in sb.doctor(project)}
            self.assertTrue(checks["shelfbox version"].ok)
            self.assertTrue(checks["python"].ok)
            self.assertFalse(checks["docker engine"].ok)
            self.assertIn("older than required 24.0.0", checks["docker engine"].detail)
            self.assertFalse(checks["docker compose"].ok)
            self.assertIn("older than required v2.21.0", checks["docker compose"].detail)

    def test_doctor_accepts_supported_docker_and_compose_versions(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            docker_proc = mock.Mock(returncode=0, stdout=b"24.0.0\n", stderr=b"")
            compose_proc = mock.Mock(returncode=0, stdout=b"2.21.0\n", stderr=b"")
            with mock.patch.object(sb.shutil, "which", return_value="/usr/bin/docker"), \
                 mock.patch.object(sb, "docker", return_value=docker_proc), \
                 mock.patch.object(sb, "compose", return_value=compose_proc), \
                 mock.patch.object(sb, "hardening_problems", return_value=[]), \
                 mock.patch.object(sb, "hermes_config_state", return_value={}), \
                 mock.patch.object(sb, "remote_access_checks", return_value=[]), \
                 mock.patch.object(
                     sb,
                     "container_details",
                     return_value={"running": False, "status": "exited", "health": ""},
                 ), \
                 mock.patch.object(
                     sb.shutil, "disk_usage", return_value=mock.Mock(free=50 * 1024**3)
                 ):
                checks = {item.name: item for item in sb.doctor(project)}
            self.assertTrue(checks["docker engine"].ok)
            self.assertEqual(checks["docker engine"].detail, "24.0.0")
            self.assertTrue(checks["docker compose"].ok)
            self.assertEqual(checks["docker compose"].detail, "2.21.0")

    def _run_installer_preflight(
        self, env_text: str, *, engine: str = "29.10.2", compose: str = "5.8.1"
    ) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            install_dir = make_installer_dir(root / "install", env_text)
            bin_dir = root / "bin"
            write_fake_host_tools(bin_dir, engine=engine, compose=compose)
            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
            return run([str(install_dir / "install.sh")], cwd=install_dir, env=env)

    def test_installer_preflight_rejects_future_state_version(self):
        proc = self._run_installer_preflight("SHELBOX_STATE_VERSION=2\n")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Unsupported SHELBOX_STATE_VERSION", proc.stderr)
        self.assertIn("state version 1", proc.stderr)

    def test_installer_preflight_rejects_exported_future_state_version(self):
        proc = self._run_installer_preflight("export SHELBOX_STATE_VERSION=2\n")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Unsupported SHELBOX_STATE_VERSION", proc.stderr)
        self.assertIn("state version 1", proc.stderr)

    def test_installer_preflight_rejects_invalid_state_version(self):
        for value in ("abc", "0", "01"):
            with self.subTest(value=value):
                proc = self._run_installer_preflight(
                    f"SHELBOX_STATE_VERSION={value}\n"
                )
                self.assertEqual(proc.returncode, 1)
                self.assertIn("Invalid SHELBOX_STATE_VERSION", proc.stderr)
                self.assertIn("state version 1", proc.stderr)

    def test_installer_preflight_accepts_legacy_env_without_state_version(self):
        proc = self._run_installer_preflight("HERMES_WEBAPP_PORT=9120\n")
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("SHELBOX_STATE_VERSION", proc.stderr)
        self.assertNotIn("Unsupported", proc.stderr)

    def test_installer_preflight_rejects_old_docker_engine(self):
        proc = self._run_installer_preflight(
            "SHELBOX_STATE_VERSION=1\n", engine="23.0.0", compose="5.8.1"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Docker Engine 23.0.0 is older than required 24.0.0", proc.stderr)

    def test_installer_preflight_rejects_old_docker_compose(self):
        proc = self._run_installer_preflight(
            "SHELBOX_STATE_VERSION=1\n", engine="29.10.2", compose="2.20.0"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Docker Compose 2.20.0 is older than required v2.21.0", proc.stderr)


class ReleaseBuilderTests(unittest.TestCase):
    def test_release_build_produces_complete_deterministic_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name) / "repo"
            version = make_release_repo(root)
            first = rb.build_release(root, root / "dist", run_tests=False)

            archive = Path(first["archive"])
            archive_name = archive.name
            self.assertEqual(archive_name, f"shelfbox-v{version}.tar.gz")
            self.assertTrue(archive.is_file())

            sums = (root / "dist" / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
            listed = {}
            for line in sums:
                digest, name = line.split("  ", 1)
                listed[name] = digest
                self.assertEqual(
                    hashlib.sha256((root / "dist" / name).read_bytes()).hexdigest(),
                    digest,
                )
            self.assertIn(archive_name, listed)
            self.assertIn(f"shelfbox-v{version}.release-notes.md", listed)
            self.assertIn(f"shelfbox-v{version}.sbom.cdx.json", listed)
            self.assertIn(f"shelfbox-v{version}.release.json", listed)
            sidecar = (root / "dist" / f"{archive_name}.sha256").read_text(encoding="utf-8")
            self.assertEqual(sidecar.strip(), f"{first['sha256']}  {archive_name}")

            with tarfile.open(archive, "r:gz") as tar:
                members = {item.name: item for item in tar.getmembers()}
                prefix = f"shelfbox-v{version}"
                required = {
                    f"{prefix}/shelfbox",
                    f"{prefix}/install.sh",
                    f"{prefix}/VERSION",
                    f"{prefix}/LICENSE",
                    f"{prefix}/README.md",
                    f"{prefix}/CHANGELOG.md",
                    f"{prefix}/SECURITY.md",
                    f"{prefix}/.env.example",
                    f"{prefix}/compose.yaml",
                    f"{prefix}/compose.caddy.yaml",
                    f"{prefix}/compose.tailscale.yaml",
                    f"{prefix}/RELEASE.json",
                    f"{prefix}/sbom.cdx.json",
                    f"{prefix}/docs/product-contract.md",
                    f"{prefix}/docs/support-matrix.md",
                    f"{prefix}/docs/release-checklist.md",
                }
                self.assertTrue(required.issubset(members))
                self.assertEqual(members[f"{prefix}/shelfbox"].mode & 0o777, 0o755)
                self.assertEqual(members[f"{prefix}/install.sh"].mode & 0o777, 0o755)
                metadata = json.loads(tar.extractfile(f"{prefix}/RELEASE.json").read())
                sbom = json.loads(tar.extractfile(f"{prefix}/sbom.cdx.json").read())

            self.assertEqual(metadata["version"], version)
            self.assertEqual(metadata["tag"], f"v{version}")
            self.assertEqual(
                {item["role"] for item in metadata["images"]},
                {"hermes", "caddy", "tailscale"},
            )
            self.assertEqual(sbom["bomFormat"], "CycloneDX")
            self.assertEqual(len(sbom["components"]), 3)
            self.assertTrue(all(item.get("hashes") for item in sbom["components"]))

            second = rb.build_release(root, root / "dist", run_tests=False)
            self.assertEqual(second["sha256"], first["sha256"])

    def test_release_archive_uses_tracked_docs_only_and_rejects_symlink_docs(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name) / "repo"
            version = make_release_repo(root)
            exclude = root / ".git" / "info" / "exclude"
            exclude.write_text(
                exclude.read_text(encoding="utf-8") + "docs/ignored.secret\n",
                encoding="utf-8",
            )
            (root / "docs" / "ignored.secret").write_text(
                "SECRET=not-in-release\n", encoding="utf-8"
            )
            result = rb.build_release(root, root / "dist", run_tests=False)
            with tarfile.open(result["archive"], "r:gz") as tar:
                names = {item.name for item in tar.getmembers()}
            prefix = f"shelfbox-v{version}"
            self.assertNotIn(f"{prefix}/docs/ignored.secret", names)
            metadata = json.loads(
                (root / "dist" / f"shelfbox-v{version}.release.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertNotIn("docs/ignored.secret", metadata["files"])

            outside = Path(tmp_name) / "outside-docs"
            outside.mkdir()
            (outside / "other.md").write_text("outside\n", encoding="utf-8")
            shutil.rmtree(root / "docs")
            (root / "docs").symlink_to(outside, target_is_directory=True)
            with self.assertRaises(rb.ReleaseError) as caught:
                rb.archive_files(root)
            self.assertIn("directory must not be a symlink", str(caught.exception))

    def test_release_build_rejects_dirty_tree_missing_tag_and_secret(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name) / "repo"
            version = make_release_repo(root)
            tag = f"v{version}"

            readme = root / "README.md"
            original = readme.read_text(encoding="utf-8")
            readme.write_text(original + "\ndirty\n", encoding="utf-8")
            with self.assertRaises(rb.ReleaseError) as caught:
                rb.build_release(root, root / "dist-dirty", run_tests=False)
            self.assertIn("not clean", str(caught.exception))

            readme.write_text(original, encoding="utf-8")
            git(root, "tag", "-d", tag)
            with self.assertRaises(rb.ReleaseError) as caught:
                rb.build_release(root, root / "dist-tag", run_tests=False)
            self.assertIn(f"release tag {tag} is missing", str(caught.exception))

            secret = "ghp_" + "A" * 36
            readme.write_text(original + "\n" + secret + "\n", encoding="utf-8")
            git(root, "add", "README.md")
            git(root, "commit", "-q", "-m", "inject test token")
            git(root, "tag", tag)
            with self.assertRaises(rb.ReleaseError) as caught:
                rb.build_release(root, root / "dist-secret", run_tests=False)
            self.assertIn("possible GitHub token", str(caught.exception))
            self.assertNotIn(secret, str(caught.exception))

            api_key = "sk-" + "b" * 32
            readme.write_text(original + "\n" + api_key + "\n", encoding="utf-8")
            git(root, "add", "README.md")
            git(root, "commit", "-q", "-m", "inject test api key")
            git(root, "tag", "-f", tag)
            with self.assertRaises(rb.ReleaseError) as caught:
                rb.build_release(root, root / "dist-api-key", run_tests=False)
            self.assertIn("possible OpenAI or Anthropic API key", str(caught.exception))
            self.assertNotIn(api_key, str(caught.exception))

    def test_release_build_rejects_tag_behind_head_and_unpinned_image(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name) / "repo"
            make_release_repo(root)
            readme = root / "README.md"
            readme.write_text(readme.read_text(encoding="utf-8") + "\nnew commit\n", encoding="utf-8")
            git(root, "add", "README.md")
            git(root, "commit", "-q", "-m", "move past tag")
            with self.assertRaises(rb.ReleaseError) as caught:
                rb.build_release(root, root / "dist-behind", run_tests=False)
            self.assertIn("does not point at HEAD", str(caught.exception))

        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name) / "repo"
            version = make_release_repo(root)
            caddy = root / "compose.caddy.yaml"
            caddy.write_text(
                caddy.read_text(encoding="utf-8").replace(
                    "caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0",
                    "caddy:2.11.9-alpine",
                ),
                encoding="utf-8",
            )
            git(root, "add", "compose.caddy.yaml")
            git(root, "commit", "-q", "-m", "unpin caddy")
            git(root, "tag", "-f", f"v{version}")
            with self.assertRaises(rb.ReleaseError) as caught:
                rb.build_release(root, root / "dist-unpinned", run_tests=False)
            self.assertIn("must be tag and digest pinned", str(caught.exception))


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class RollbackReportingTests(unittest.TestCase):
    def test_failed_update_rollback_reports_incomplete_rollback_and_keeps_archive(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            archive = project.backups_dir / "pre-update.tar.gz"
            archive.parent.mkdir(parents=True, exist_ok=True)
            archive.write_bytes(b"archive")
            bad = [sb.Check("webapp health", False, "broken")]
            ok_proc = subprocess.CompletedProcess(["compose"], 0, b"", b"")
            with mock.patch.object(sb, "_image_present", return_value=True), \
                 mock.patch.object(sb, "ensure_target_runs_here", return_value=None), \
                 mock.patch.object(sb, "_pull_image"), \
                 mock.patch.object(sb, "verify_pulled_image"), \
                 mock.patch.object(sb, "probe_hermes_image"), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(sb, "stop_service"), \
                 mock.patch.object(sb, "create_archive", return_value=archive), \
                 mock.patch.object(sb, "start_service"), \
                 mock.patch.object(sb, "compose", return_value=ok_proc), \
                 mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(
                     sb, "load_volume_data", side_effect=RuntimeError("disk full")
                 ), \
                 mock.patch.object(sb, "verify_runtime", return_value=bad):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.apply_update(project, NEW_REF)
            message = str(caught.exception)
            self.assertIn(f"rollback to {OLD_REF} failed", message)
            self.assertIn("disk full", message)
            self.assertIn(f"pre-update archive: {archive}", message)
            self.assertNotIn("rolled back to", message)
            self.assertEqual(sb.env_get(project, "HERMES_IMAGE"), OLD_REF)
            self.assertTrue(archive.is_file())


if __name__ == "__main__":
    unittest.main()
