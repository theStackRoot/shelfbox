"""Unit tests for the Shelfbox day-2 CLI helpers (no Docker needed)."""

from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "shelfbox"
LOADER = importlib.machinery.SourceFileLoader("shelfbox_cli", str(SCRIPT))
SPEC = importlib.util.spec_from_loader("shelfbox_cli", LOADER)
sb = importlib.util.module_from_spec(SPEC)
import sys as _sys

_sys.modules["shelfbox_cli"] = sb
LOADER.exec_module(sb)

OLD_REF = (
    "nousresearch/hermes-agent:v1.0.8@sha256:"
    "9e2becbb852d515be0261ae813bffbfc5bd0389446e90e7518f93b4d58be90a0"
)
NEW_DIGEST = "sha256:" + "d" * 64
NEW_REF = f"nousresearch/hermes-agent:v1.1.0@{NEW_DIGEST}"


def make_project(tmp: Path) -> sb.Project:
    project = sb.Project(tmp)
    (tmp / "compose.yaml").write_text(
        (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (tmp / ".env").write_text(
        f"# keep comment\nHERMES_IMAGE={OLD_REF}\nHERMES_WEBAPP_PORT=9120\n",
        encoding="utf-8",
    )
    os.chmod(tmp / ".env", 0o600)
    return project


def make_archive(directory: Path, members: list[tuple[str, bytes]]) -> Path:
    archive = directory / "test.tar.gz"
    manifest = {
        "schema": 1,
        "product": "shelfbox",
        "kind": "backup",
        "created_at": "2026-01-01T00:00:00Z",
        "image_ref": OLD_REF,
        "note": "",
        "file_count": len(members),
        "data_bytes": sum(len(data) for _, data in members),
    }
    payload = (json.dumps(manifest) + "\n").encode()
    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo("manifest.json")
        info.size = len(payload)
        info.mode = 0o600
        tar.addfile(info, io.BytesIO(payload))
        root = tarfile.TarInfo("data")
        root.type = tarfile.DIRTYPE
        root.mode = 0o755
        tar.addfile(root)
        for name, data in members:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o644
            tar.addfile(member, io.BytesIO(data))
    digest = sb.sha256_file(archive)
    (archive.with_name(archive.name + ".sha256")).write_text(
        f"{digest}  {archive.name}\n", encoding="utf-8"
    )
    return archive


def make_custom_archive(
    directory: Path,
    members: list[tuple[tarfile.TarInfo, bytes | None]],
    *,
    file_count: int,
    data_bytes: int,
) -> Path:
    archive = directory / "custom.tar.gz"
    manifest = {
        "schema": 1,
        "product": "shelfbox",
        "kind": "backup",
        "created_at": "2026-01-01T00:00:00Z",
        "image_ref": OLD_REF,
        "note": "",
        "file_count": file_count,
        "data_bytes": data_bytes,
    }
    payload = (json.dumps(manifest) + "\n").encode()
    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo("manifest.json")
        info.size = len(payload)
        info.mode = 0o600
        tar.addfile(info, io.BytesIO(payload))
        root = tarfile.TarInfo("data")
        root.type = tarfile.DIRTYPE
        root.mode = 0o755
        tar.addfile(root)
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


class RefAndUpdateSelectionTests(unittest.TestCase):
    def test_parse_ref_accepts_official_digest_and_rejects_floating(self):
        parsed = sb.parse_ref(OLD_REF)
        self.assertEqual(parsed["tag"], "v1.0.8")
        with self.assertRaises(sb.ShelfBoxError):
            sb.parse_ref("nousresearch/hermes-agent:stable")
        with self.assertRaises(sb.ShelfBoxError):
            sb.parse_ref("someone/hermes-agent@sha256:" + "a" * 64)
        with self.assertRaises(sb.ShelfBoxError):
            sb.parse_ref("nousresearch/hermes-agent@sha256:" + "a" * 64)

    def test_select_latest_stable_filters_moving_prerelease_and_desktop(self):
        payload = {
            "results": [
                {"name": "latest", "digest": "sha256:" + "1" * 64},
                {"name": "main", "digest": "sha256:" + "2" * 64},
                {"name": "canary.20261224-v9.9.9", "digest": "sha256:" + "3" * 64},
                {"name": "v1.2.0-desktop", "digest": "sha256:" + "4" * 64},
                {"name": "v1.3.0-rc1", "digest": "sha256:" + "5" * 64},
                {"name": "v1.2.0", "digest": "not-a-digest"},
                {
                    "name": "v1.1.0",
                    "digest": NEW_DIGEST,
                    "images": [
                        {"os": "linux", "architecture": "amd64"},
                        {"os": "linux", "architecture": "arm64"},
                    ],
                },
            ]
        }
        latest = sb.select_latest_stable(payload)
        self.assertEqual(latest["tag"], "v1.1.0")
        self.assertEqual(latest["ref"], NEW_REF)
        self.assertEqual(latest["platforms"], ["linux/amd64", "linux/arm64"])

    def test_select_latest_stable_rejects_no_candidates(self):
        with self.assertRaises(sb.ShelfBoxError):
            sb.select_latest_stable({"results": [{"name": "canary"}]})

    def test_registry_pagination_follows_next_to_later_stable_tag(self):
        pages = [
            {
                "results": [
                    {
                        "name": "v2026.9.24",
                        "digest": "sha256:" + "7" * 64,
                        "last_updated": "2026-09-24T10:18:08.966841Z",
                    },
                    {
                        "name": "v1.0.8",
                        "digest": "sha256:" + "8" * 64,
                        "last_updated": "2026-12-20T08:08:11.826117Z",
                    },
                ],
                "next": "https://hub.docker.com/v2/repositories/nousresearch/hermes-agent/tags?page=2",
            },
            {
                "results": [
                    {
                        "name": "v1.1.0",
                        "digest": NEW_DIGEST,
                        "last_updated": "2026-12-23T20:37:42.581496Z",
                        "images": [
                            {"os": "linux", "architecture": "amd64"},
                            {"os": "linux", "architecture": "arm64"},
                        ],
                    }
                ],
                "next": None,
            },
        ]
        with mock.patch.object(sb, "_fetch_registry_page", side_effect=pages) as fetch:
            latest = sb.latest_stable_release()
        self.assertEqual(latest["tag"], "v1.1.0")
        self.assertEqual(latest["ref"], NEW_REF)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(fetch.call_args_list[0].args[0], sb.REGISTRY_TAGS_URL)
        self.assertIn("page=2", fetch.call_args_list[1].args[0])

    def test_update_check_latest_is_read_only_and_reports_target(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            env_before = project.env_file.read_bytes()
            with mock.patch.object(
                sb, "latest_stable_release", return_value={"ref": NEW_REF}
            ), mock.patch.object(sb, "_image_present", return_value=True), mock.patch.object(
                sb, "remote_platforms",
                return_value={"linux/amd64", "linux/arm64"},
            ):
                result = sb.update_check(project)
            self.assertEqual(result["target"], NEW_REF)
            self.assertEqual(result["state"], "available")
            self.assertEqual(project.env_file.read_bytes(), env_before)

    def test_update_check_handles_registry_failure(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            env_before = project.env_file.read_bytes()
            with mock.patch.object(
                sb, "latest_stable_release", side_effect=sb.ShelfBoxError("offline")
            ), mock.patch.object(sb, "_image_present", return_value=True):
                result = sb.update_check(project)
            self.assertEqual(result["state"], "unavailable")
            self.assertIn("offline", result["detail"])
            self.assertEqual(project.env_file.read_bytes(), env_before)


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class EnvAndHardeningTests(unittest.TestCase):
    def test_write_env_value_preserves_lines_and_mode(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            sb.write_env_value(project, "HERMES_IMAGE", NEW_REF)
            text = project.env_file.read_text(encoding="utf-8")
            self.assertIn("# keep comment", text)
            self.assertIn(f"HERMES_IMAGE={NEW_REF}", text)
            self.assertNotIn(OLD_REF, text)
            self.assertIn("HERMES_WEBAPP_PORT=9120", text)
            self.assertEqual(stat.S_IMODE(project.env_file.stat().st_mode), 0o600)

    def test_hardening_problems_on_repo_compose_and_edit(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            self.assertEqual(sb.hardening_problems(project), [])
            compose = project.compose_file
            compose.write_text(
                compose.read_text(encoding="utf-8").replace(
                    "no-new-privileges:true", "no-new-privileges:false"
                ),
                encoding="utf-8",
            )
            problems = sb.hardening_problems(project)
            self.assertTrue(any("no-new-privileges" in item for item in problems), problems)


class ArchiveGuardTests(unittest.TestCase):
    def test_verify_and_extract_valid_archive(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            archive = make_archive(root, [("data/keep.txt", b"payload")])
            manifest = sb.verify_archive(archive)
            self.assertEqual(manifest["file_count"], 1)
            data_root, _ = sb.extract_archive(archive, root / "out")
            self.assertEqual((data_root / "keep.txt").read_text(encoding="utf-8"), "payload")

    def test_missing_checksum_and_tamper_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            archive = make_archive(root, [("data/keep.txt", b"payload")])
            (archive.with_name(archive.name + ".sha256")).unlink()
            with self.assertRaises(sb.ShelfBoxError):
                sb.verify_archive(archive)

            archive = make_archive(root, [("data/keep.txt", b"payload")])
            raw = bytearray(archive.read_bytes())
            raw[-1] ^= 0xFF
            archive.write_bytes(bytes(raw))
            with self.assertRaises(sb.ShelfBoxError):
                sb.verify_archive(archive)

    def test_extract_rejects_traversal_absolute_and_duplicate(self):
        for bad_name in ("data/../escape", "/abs/escape", "outside.txt"):
            with self.subTest(name=bad_name), tempfile.TemporaryDirectory() as tmp_name:
                root = Path(tmp_name)
                archive = make_archive(root, [(bad_name, b"evil")])
                with self.assertRaises(sb.ShelfBoxError):
                    sb.extract_archive(archive, root / "out")
                self.assertFalse((root / "escape").exists())

        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            archive = make_archive(root, [("data/dup", b"one"), ("data/dup", b"two")])
            with self.assertRaises(sb.ShelfBoxError):
                sb.extract_archive(archive, root / "out")

    def test_extract_accepts_root_relative_hardlink_target(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            base = tarfile.TarInfo("data/base.txt")
            base.type = tarfile.REGTYPE
            base.mode = 0o644
            link = tarfile.TarInfo("data/sub/link.txt")
            link.type = tarfile.LNKTYPE
            link.linkname = "data/base.txt"
            link.mode = 0o644
            archive = make_custom_archive(
                root, [(base, b"shared"), (link, None)], file_count=1, data_bytes=6
            )
            data_root, _ = sb.extract_archive(archive, root / "out")
            extracted_base = data_root / "base.txt"
            extracted_link = data_root / "sub" / "link.txt"
            self.assertEqual(extracted_link.read_text(encoding="utf-8"), "shared")
            self.assertEqual(
                os.stat(extracted_base).st_ino, os.stat(extracted_link).st_ino
            )

    def test_rejects_crafted_hardlink_escaping_extraction_directory(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            outside = root / "outside.txt"
            outside.write_text("outside", encoding="utf-8")
            link = tarfile.TarInfo("data/sub/link.txt")
            link.type = tarfile.LNKTYPE
            link.linkname = "../outside.txt"
            link.mode = 0o644
            archive = make_custom_archive(root, [(link, None)], file_count=0, data_bytes=0)
            with self.assertRaises(sb.ShelfBoxError):
                sb.verify_archive(archive)
            destination = root / "out"
            with self.assertRaises(sb.ShelfBoxError):
                sb.extract_archive(archive, destination)
            self.assertFalse((destination / "data" / "sub" / "link.txt").exists())
            self.assertEqual(outside.read_text(encoding="utf-8"), "outside")

    def test_prune_backups_keeps_newest_and_safety_archives(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            project.backups_dir.mkdir(mode=0o700)
            for stamp in ("20260101T000000Z", "20260102T000000Z", "20260103T000000Z"):
                archive = project.backups_dir / f"shelfbox-backup-{stamp}.tar.gz"
                archive.write_bytes(b"x")
                sb.checksum_path(archive).write_text("x", encoding="utf-8")
            safety = project.backups_dir / "shelfbox-pre-update-20260101T000000Z.tar.gz"
            safety.write_bytes(b"keep")
            removed = sb.prune_backups(project, 2)
            self.assertEqual(len(removed), 1)
            names = [path.name for path in sb.list_backup_archives(project)]
            self.assertEqual(
                names,
                [
                    "shelfbox-backup-20260102T000000Z.tar.gz",
                    "shelfbox-backup-20260103T000000Z.tar.gz",
                ],
            )
            self.assertTrue(safety.is_file())


class UninstallFailureTests(unittest.TestCase):
    def _project_with_backup(self, root: Path) -> sb.Project:
        project = make_project(root)
        project.backups_dir.mkdir(mode=0o700)
        (project.backups_dir / "shelfbox-backup-test.tar.gz").write_bytes(b"backup")
        return project

    def test_compose_down_failure_reports_error_and_keeps_backups(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = self._project_with_backup(Path(tmp_name))
            failed = subprocess.CompletedProcess(
                ["docker", "compose", "down"], 1, b"", b"compose down failed"
            )
            with mock.patch.object(sb, "compose", return_value=failed), mock.patch.object(
                sb, "docker"
            ) as docker_mock:
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.cmd_uninstall(
                        project, argparse.Namespace(purge=True, yes=True)
                    )
            self.assertIn("cannot remove Shelfbox containers", str(caught.exception))
            self.assertIn("compose down failed", str(caught.exception))
            self.assertTrue((project.backups_dir / "shelfbox-backup-test.tar.gz").is_file())
            docker_mock.assert_not_called()

    def test_volume_resolution_failure_reports_error_and_keeps_backups(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = self._project_with_backup(Path(tmp_name))
            ok = subprocess.CompletedProcess(["docker", "compose", "down"], 0, b"", b"")
            with mock.patch.object(sb, "compose", return_value=ok), mock.patch.object(
                sb, "project_volume_name", side_effect=sb.ShelfBoxError("bad compose")
            ):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.cmd_uninstall(
                        project, argparse.Namespace(purge=True, yes=True)
                    )
            self.assertIn("cannot resolve data volume for purge", str(caught.exception))
            self.assertTrue((project.backups_dir / "shelfbox-backup-test.tar.gz").is_file())

    def test_volume_remove_failure_reports_error_and_keeps_backups(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = self._project_with_backup(Path(tmp_name))
            ok = subprocess.CompletedProcess(["docker", "compose", "down"], 0, b"", b"")
            failed_rm = subprocess.CompletedProcess(
                ["docker", "volume", "rm"], 1, b"", b"volume is in use"
            )
            with mock.patch.object(sb, "compose", return_value=ok), mock.patch.object(
                sb, "project_volume_name", return_value="test_volume"
            ), mock.patch.object(sb, "docker", return_value=failed_rm):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.cmd_uninstall(
                        project, argparse.Namespace(purge=True, yes=True)
                    )
            self.assertIn("cannot remove volume test_volume", str(caught.exception))
            self.assertIn("volume is in use", str(caught.exception))
            self.assertTrue((project.backups_dir / "shelfbox-backup-test.tar.gz").is_file())


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class UpdateApplyAndRollbackTests(unittest.TestCase):
    def test_apply_update_writes_new_pin_after_health(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            ok = [sb.Check("webapp health", True, "ok")]
            with mock.patch.object(sb, "_image_present", return_value=True), \
                 mock.patch.object(sb, "ensure_target_runs_here", return_value=None), \
                 mock.patch.object(sb, "_pull_image"), \
                 mock.patch.object(sb, "verify_pulled_image"), \
                 mock.patch.object(sb, "probe_hermes_image"), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(sb, "stop_service"), \
                 mock.patch.object(
                     sb, "create_archive",
                     return_value=project.backups_dir / "pre.tar.gz",
                 ), \
                 mock.patch.object(sb, "start_service"), \
                 mock.patch.object(sb, "verify_runtime", return_value=ok):
                result = sb.apply_update(project, NEW_REF)
            self.assertTrue(result["changed"])
            self.assertEqual(sb.env_get(project, "HERMES_IMAGE"), NEW_REF)
            self.assertEqual(result["previous"], OLD_REF)

    def test_failed_apply_rolls_back_env_and_data(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            env_before = project.env_file.read_bytes()
            bad = [sb.Check("webapp health", False, "broken")]
            ok = [sb.Check("webapp health", True, "ok")]
            restored: list[Path] = []
            ok_proc = subprocess.CompletedProcess(["compose"], 0, b"", b"")
            with mock.patch.object(sb, "_image_present", return_value=True), \
                 mock.patch.object(sb, "ensure_target_runs_here", return_value=None), \
                 mock.patch.object(sb, "_pull_image"), \
                 mock.patch.object(sb, "verify_pulled_image"), \
                 mock.patch.object(sb, "probe_hermes_image"), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(sb, "stop_service"), \
                 mock.patch.object(
                     sb, "create_archive",
                     return_value=project.backups_dir / "pre-update.tar.gz",
                 ), \
                 mock.patch.object(sb, "start_service"), \
                 mock.patch.object(sb, "compose", return_value=ok_proc), \
                 mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(
                     sb, "load_volume_data", side_effect=lambda proj, path: restored.append(Path(path))
                 ), \
                 mock.patch.object(sb, "verify_runtime", side_effect=[bad, ok]):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.apply_update(project, NEW_REF)
            message = str(caught.exception)
            self.assertIn("rolled back", message)
            self.assertIn(OLD_REF, message)
            self.assertEqual(project.env_file.read_bytes(), env_before)
            self.assertEqual(len(restored), 1)

    def test_restore_failure_puts_previous_data_back(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            archive = make_archive(Path(tmp_name), [("data/keep.txt", b"payload")])
            safety = project.backups_dir / "safety.tar.gz"
            loaded: list[Path] = []
            main_loaded: list[Path] = []
            bad = [sb.Check("webapp health", False, "broken")]
            ok_proc = subprocess.CompletedProcess(["compose"], 0, b"", b"")
            with mock.patch.object(sb, "probe_hermes_image"), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(sb, "stop_service"), \
                 mock.patch.object(sb, "create_archive", return_value=safety), \
                 mock.patch.object(
                     sb,
                     "_load_staged_volume_data",
                     side_effect=lambda proj, path, manifest: main_loaded.append(Path(path)),
                 ), \
                 mock.patch.object(sb, "load_volume_data", side_effect=lambda proj, path: loaded.append(Path(path))), \
                 mock.patch.object(sb, "start_service"), \
                 mock.patch.object(sb, "compose", return_value=ok_proc), \
                 mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(sb, "verify_runtime", side_effect=[bad, [sb.Check("ok", True, "")]]):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.run_restore(project, archive)
            self.assertIn("restore failed", str(caught.exception))
            self.assertIn("previous data put back", str(caught.exception))
            self.assertEqual(len(main_loaded), 1)
            self.assertEqual(loaded, [safety])


if __name__ == "__main__":
    unittest.main()
