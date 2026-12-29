"""Unit tests for the get.sh release bootstrapper (no Docker needed)."""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GET_SCRIPT = PROJECT_ROOT / "get.sh"
VERSION = "0.0.1"


def make_release_fixture(root: Path, *, archive_member: str | None = None) -> tuple[Path, Path]:
    release_root = root / "releases" / f"v{VERSION}"
    release_root.mkdir(parents=True)
    archive = release_root / f"shelfbox-v{VERSION}.tar.gz"
    fake_install = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'printf "%s\\n" "$@" > installed-args.txt\n'
        'pwd > installed-dir.txt\n'
    )
    files = {
        "shelfbox": ("#!/usr/bin/env bash\nexit 0\n", 0o755),
        "install.sh": (fake_install, 0o755),
        "VERSION": (VERSION + "\n", 0o644),
        "compose.yaml": ("services: {}\n", 0o644),
    }
    if archive_member:
        files[archive_member] = ("data\n", 0o644)
    with tarfile.open(archive, "w:gz") as tar:
        for name, (content, mode) in sorted(files.items()):
            data = content.encode("utf-8")
            info = tarfile.TarInfo(f"shelfbox-v{VERSION}/{name}")
            info.size = len(data)
            info.mode = mode
            tar.addfile(info, io.BytesIO(data))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (archive.with_name(archive.name + ".sha256")).write_text(
        f"{digest}  {archive.name}\n", encoding="utf-8"
    )
    return root / "releases", archive


def run_get(args: list[str], *, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(GET_SCRIPT), *args],
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
        check=False,
    )


class GetScriptTests(unittest.TestCase):
    def _env(self, base: Path, target: Path) -> dict[str, str]:
        env = os.environ.copy()
        env.update(
            {
                "SHELBOX_VERSION": VERSION,
                "SHELBOX_INSTALL_DIR": str(target),
                "SHELBOX_RELEASE_BASE_URL": base.as_uri(),
            }
        )
        return env

    def test_fresh_install_verifies_extracts_and_passes_install_args(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            base, _archive = make_release_fixture(root)
            target = root / "home" / "shelfbox"
            proc = run_get(
                ["--webapp-username", "alice", "--browser"],
                env=self._env(base, target),
                cwd=root,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertTrue((target / "shelfbox").is_file())
            self.assertTrue(os.access(target / "shelfbox", os.X_OK))
            self.assertEqual((target / "VERSION").read_text().strip(), VERSION)
            args = (target / "installed-args.txt").read_text().splitlines()
            self.assertEqual(args, ["--webapp-username", "alice", "--browser"])
            self.assertEqual((target / "installed-dir.txt").read_text().strip(), str(target))

    def test_existing_installation_uses_release_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            base, _archive = make_release_fixture(root)
            target = root / "shelfbox"
            target.mkdir()
            (target / ".env").write_text("SHELBOX_STATE_VERSION=1\n", encoding="utf-8")
            (target / "shelfbox").write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                'printf "%s\\n" "$@" > "$(dirname "$0")/upgrade-args.txt"\n',
                encoding="utf-8",
            )
            os.chmod(target / "shelfbox", 0o755)
            proc = run_get([], env=self._env(base, target), cwd=root)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            args = (target / "upgrade-args.txt").read_text().splitlines()
            self.assertEqual(args[:2], ["release", "upgrade"])
            self.assertTrue(args[2].endswith(f"shelfbox-v{VERSION}.tar.gz"))
            self.assertIn(f"Shelfbox {VERSION} upgrade complete", proc.stdout)

    def test_checksum_mismatch_refuses_before_touching_target(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            base, archive = make_release_fixture(root)
            (archive.with_name(archive.name + ".sha256")).write_text(
                f"{'0' * 64}  {archive.name}\n", encoding="utf-8"
            )
            target = root / "shelfbox"
            proc = run_get([], env=self._env(base, target), cwd=root)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("checksum mismatch", proc.stderr)
            self.assertFalse(target.exists())

    def test_archive_path_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            base, _archive = make_release_fixture(root, archive_member="../escape.txt")
            target = root / "shelfbox"
            proc = run_get([], env=self._env(base, target), cwd=root)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("escapes root", proc.stderr)
            self.assertFalse(target.exists())

    def test_nonempty_non_shelfbox_directory_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            base, _archive = make_release_fixture(root)
            target = root / "existing"
            target.mkdir()
            (target / "notes.txt").write_text("keep me\n", encoding="utf-8")
            proc = run_get([], env=self._env(base, target), cwd=root)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("not empty", proc.stderr)
            self.assertEqual((target / "notes.txt").read_text(), "keep me\n")


if __name__ == "__main__":
    unittest.main()
