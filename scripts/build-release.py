#!/usr/bin/env python3
"""Build a deterministic, verified Shelfbox release archive.

The release archive is built from a clean, tagged checkout. It contains the
managed runtime files, documentation, release metadata, and a CycloneDX SBOM
recording the pinned container image digests. Checksums, release notes, and a
release metadata asset are written beside the archive.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

PRODUCT = "Shelfbox"
SLUG = "shelfbox"
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
PINNED_REF_RE = re.compile(
    r"^(?P<repo>[a-z0-9][a-z0-9._/-]*):"
    r"(?P<tag>[A-Za-z0-9._-]+)@"
    r"(?P<digest>sha256:[0-9a-f]{64})$"
)
INCLUDE_FILES = (
    ".env.example",
    "CHANGELOG.md",
    "LICENSE",
    "README.md",
    "SECURITY.md",
    "VERSION",
    "compose.caddy.yaml",
    "compose.tailscale.yaml",
    "compose.yaml",
    "install.sh",
    "shelfbox",
)
INCLUDE_DIRS = ("docs",)
EXECUTABLE_PATHS = {"shelfbox", "install.sh"}
SECRET_PATTERNS = (
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("GitHub fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("Tailscale auth key", re.compile(r"\btskey-auth-[A-Za-z0-9_-]{12,}\b")),
    ("OpenAI or Anthropic API key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("Stripe live key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b")),
    ("GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
)


class ReleaseError(Exception):
    """Release build failure with an actionable message."""


def run(
    args: list[str],
    *,
    cwd: Path,
    input_data: bytes | None = None,
    capture: bool = True,
) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        args,
        cwd=str(cwd),
        input=input_data,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        check=False,
    )
    if proc.returncode != 0:
        detail = ""
        if capture:
            raw = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace").strip()
            detail = f": {raw.splitlines()[-1]}" if raw else ""
        raise ReleaseError(f"command failed ({' '.join(args[:3])}){detail}")
    return proc


def git_output(root: Path, *args: str) -> str:
    proc = run(["git", *args], cwd=root)
    return proc.stdout.decode("utf-8", "replace").strip()


def read_version(root: Path) -> str:
    path = root / "VERSION"
    try:
        version = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ReleaseError(f"cannot read VERSION: {exc}") from exc
    if not SEMVER_RE.fullmatch(version):
        raise ReleaseError(f"VERSION must be strict X.Y.Z semantic version, got {version!r}")
    return version


def verify_tagged_checkout(root: Path, version: str) -> tuple[str, int]:
    status = git_output(root, "status", "--porcelain")
    if status:
        raise ReleaseError("working tree is not clean; commit or remove changes before release build")
    tag = f"v{version}"
    try:
        tag_commit = git_output(root, "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}")
        head = git_output(root, "rev-parse", "HEAD")
    except ReleaseError as exc:
        raise ReleaseError(f"release tag {tag} is missing; tag the release commit first") from exc
    if tag_commit != head:
        raise ReleaseError(f"release tag {tag} does not point at HEAD ({head[:12]})")
    epoch_text = git_output(root, "show", "-s", "--format=%ct", "HEAD")
    try:
        epoch = int(epoch_text)
    except ValueError as exc:
        raise ReleaseError(f"cannot read commit timestamp: {epoch_text!r}") from exc
    return tag, epoch


def collect_image_pins(root: Path) -> list[dict[str, str]]:
    definitions = (
        ("hermes", "Hermes Agent", ".env.example", r"^HERMES_IMAGE=(\S+)\s*$"),
        ("caddy", "Caddy edge proxy", "compose.caddy.yaml", r"\$\{SHELBOX_CADDY_IMAGE:-([^}]+)\}"),
        ("tailscale", "Tailscale edge", "compose.tailscale.yaml", r"\$\{SHELBOX_TAILSCALE_IMAGE:-([^}]+)\}"),
    )
    pins: list[dict[str, str]] = []
    for role, name, relative, pattern in definitions:
        try:
            text = (root / relative).read_text(encoding="utf-8")
        except OSError as exc:
            raise ReleaseError(f"cannot read {relative}: {exc}") from exc
        matches = re.findall(pattern, text, flags=re.MULTILINE)
        if not matches:
            raise ReleaseError(f"cannot find pinned {role} image in {relative}")
        if len(set(matches)) != 1:
            raise ReleaseError(f"{relative}: conflicting {role} image pins")
        ref = matches[0]
        parsed = PINNED_REF_RE.fullmatch(ref)
        if not parsed:
            raise ReleaseError(f"{relative}: {role} image must be tag and digest pinned, got {ref!r}")
        pins.append(
            {
                "role": role,
                "name": name,
                "image": ref,
                "repository": parsed.group("repo"),
                "tag": parsed.group("tag"),
                "digest": parsed.group("digest"),
                "source": relative,
            }
        )
    hermes = pins[0]["image"]
    try:
        compose_text = (root / "compose.yaml").read_text(encoding="utf-8")
    except OSError as exc:
        raise ReleaseError(f"cannot read compose.yaml: {exc}") from exc
    compose_match = re.search(r"\$\{HERMES_IMAGE:-([^}]+)\}", compose_text)
    if not compose_match or compose_match.group(1) != hermes:
        raise ReleaseError("compose.yaml Hermes image fallback differs from .env.example")
    return pins


def extract_changelog_notes(root: Path, version: str) -> str:
    try:
        text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError as exc:
        raise ReleaseError(f"cannot read CHANGELOG.md: {exc}") from exc
    header = re.compile(rf"^## \[?{re.escape(version)}\]?(?:\s+-\s+.*)?$", flags=re.MULTILINE)
    match = header.search(text)
    if not match:
        raise ReleaseError(f"CHANGELOG.md has no section for {version}")
    rest = text[match.end() :]
    next_header = re.search(r"^(?:## |\[[^\]]+\]: )", rest, flags=re.MULTILINE)
    body = rest[: next_header.start()] if next_header else rest
    body = body.strip()
    if not body:
        raise ReleaseError(f"CHANGELOG.md section for {version} is empty")
    return f"# {PRODUCT} {version} release notes\n\n{body}\n"


def build_sbom(version: str, pins: list[dict[str, str]], epoch: int) -> dict[str, Any]:
    timestamp = dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    components = []
    for pin in pins:
        digest_hex = pin["digest"].split(":", 1)[1]
        components.append(
            {
                "type": "container",
                "bom-ref": f"container:{pin['role']}",
                "name": pin["repository"],
                "version": pin["tag"],
                "purl": (
                    f"pkg:docker/{pin['repository']}@{pin['tag']}"
                    f"?digest={pin['digest']}"
                ),
                "hashes": [{"alg": "SHA-256", "content": digest_hex}],
                "properties": [
                    {"name": "shelfbox:role", "value": pin["role"]},
                    {"name": "shelfbox:image", "value": pin["image"]},
                    {"name": "shelfbox:digest", "value": pin["digest"]},
                    {"name": "shelfbox:source", "value": pin["source"]},
                ],
            }
        )
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "timestamp": timestamp,
            "tools": {
                "components": [
                    {
                        "type": "application",
                        "name": "shelfbox-release-builder",
                        "version": version,
                    }
                ]
            },
            "component": {
                "type": "application",
                "bom-ref": f"pkg:generic/{SLUG}@{version}",
                "name": SLUG,
                "version": version,
                "licenses": [{"license": {"id": "MIT"}}],
            },
        },
        "components": components,
    }


def release_metadata(
    version: str, tag: str, commit: str, epoch: int, pins: list[dict[str, str]]
) -> dict[str, Any]:
    return {
        "schema": 1,
        "product": SLUG,
        "version": version,
        "tag": tag,
        "commit": commit,
        "source_date_epoch": epoch,
        "images": [
            {
                "role": pin["role"],
                "image": pin["image"],
                "digest": pin["digest"],
                "source": pin["source"],
            }
            for pin in pins
        ],
    }


def scan_for_secrets(files: dict[str, bytes]) -> None:
    for name, data in files.items():
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                raise ReleaseError(f"possible {label} found in release input {name}")


def tracked_files(root: Path, pathspecs: list[str]) -> list[str]:
    proc = run(["git", "ls-files", "-z", "--", *pathspecs], cwd=root)
    result: list[str] = []
    for raw in proc.stdout.split(b"\0"):
        if not raw:
            continue
        try:
            result.append(raw.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise ReleaseError("tracked release path is not valid UTF-8") from exc
    return result


def archive_files(root: Path) -> list[tuple[str, Path]]:
    entries: list[tuple[str, Path]] = []
    tracked_root = set(tracked_files(root, list(INCLUDE_FILES)))
    for relative in INCLUDE_FILES:
        if relative not in tracked_root:
            raise ReleaseError(f"required release file is not tracked by git: {relative}")
        path = root / relative
        if path.is_symlink():
            raise ReleaseError(f"release input must not be a symlink: {relative}")
        if not path.is_file():
            raise ReleaseError(f"required release file is missing: {relative}")
        entries.append((relative, path))
    for directory in INCLUDE_DIRS:
        base = root / directory
        if base.is_symlink():
            raise ReleaseError(f"release input directory must not be a symlink: {directory}")
        if not base.is_dir():
            raise ReleaseError(f"required release directory is missing: {directory}")
        for relative in sorted(tracked_files(root, [directory])):
            parts = relative.split("/")
            if (
                not relative.startswith(directory + "/")
                or relative.startswith("/")
                or ".." in parts
            ):
                raise ReleaseError(f"tracked release path is unsafe: {relative}")
            path = root / relative
            current = base
            for part in parts[1:-1]:
                current = current / part
                if current.is_symlink():
                    raise ReleaseError(f"release input must not contain symlinks: {current}")
            if path.is_symlink():
                raise ReleaseError(f"release input must not contain symlinks: {relative}")
            if not path.is_file():
                raise ReleaseError(f"tracked release file is missing: {relative}")
            entries.append((relative, path))
    entries.sort(key=lambda item: item[0])
    return entries


def write_deterministic_archive(
    destination: Path,
    archive_root: str,
    files: dict[str, bytes],
    epoch: int,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=destination.parent, prefix=f".{destination.name}.", delete=False
    ) as handle:
        temp_path = Path(handle.name)
    try:
        with open(temp_path, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
                with tarfile.open(fileobj=gz, mode="w") as tar:
                    directories = {archive_root}
                    for name in files:
                        parts = name.split("/")[:-1]
                        for index in range(1, len(parts) + 1):
                            directories.add(f"{archive_root}/{'/'.join(parts[:index])}")
                    for directory in sorted(directories):
                        info = tarfile.TarInfo(directory)
                        info.type = tarfile.DIRTYPE
                        info.mode = 0o755
                        info.mtime = epoch
                        info.uid = 0
                        info.gid = 0
                        info.uname = ""
                        info.gname = ""
                        tar.addfile(info)
                    for name in sorted(files):
                        data = files[name]
                        info = tarfile.TarInfo(f"{archive_root}/{name}")
                        info.size = len(data)
                        info.mode = 0o755 if name in EXECUTABLE_PATHS else 0o644
                        info.mtime = epoch
                        info.uid = 0
                        info.gid = 0
                        info.uname = ""
                        info.gname = ""
                        tar.addfile(info, io.BytesIO(data))
        os.chmod(temp_path, 0o644)
        os.replace(temp_path, destination)
    finally:
        try:
            temp_path.unlink()
        except OSError:
            pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_bytes(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def verify_archive(destination: Path, expected_paths: set[str], archive_root: str) -> None:
    try:
        with tarfile.open(destination, "r:gz") as tar:
            names = set()
            for member in tar.getmembers():
                if member.name == archive_root and member.isdir():
                    continue
                if not member.name.startswith(f"{archive_root}/"):
                    raise ReleaseError(f"archive member escaped release root: {member.name}")
                if member.isfile():
                    names.add(member.name[len(archive_root) + 1 :])
                elif not member.isdir():
                    raise ReleaseError(f"unexpected archive member type: {member.name}")
    except (OSError, tarfile.TarError) as exc:
        raise ReleaseError(f"cannot verify built archive: {exc}") from exc
    if names != expected_paths:
        missing = sorted(expected_paths - names)
        extra = sorted(names - expected_paths)
        raise ReleaseError(f"archive content mismatch (missing={missing}, extra={extra})")


def run_unit_tests(root: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
        cwd=str(root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if proc.returncode != 0:
        output = proc.stdout.decode("utf-8", "replace")
        print(output, file=sys.stderr)
        raise ReleaseError("unit tests failed; release build stopped")


def build_release(root: Path, output: Path, *, run_tests: bool = True) -> dict[str, Any]:
    version = read_version(root)
    tag, epoch = verify_tagged_checkout(root, version)
    if run_tests:
        run_unit_tests(root)
        if git_output(root, "status", "--porcelain"):
            raise ReleaseError("working tree changed while tests ran; release build stopped")
    pins = collect_image_pins(root)
    release_notes = extract_changelog_notes(root, version)
    commit = git_output(root, "rev-parse", "HEAD")

    files: dict[str, bytes] = {}
    for relative, path in archive_files(root):
        files[relative] = path.read_bytes()
    metadata = release_metadata(version, tag, commit, epoch, pins)
    metadata["files"] = {
        name: sha256_bytes(data) for name, data in sorted(files.items())
    }
    sbom = build_sbom(version, pins, epoch)
    files["RELEASE.json"] = (
        json.dumps(metadata, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    files["sbom.cdx.json"] = (
        json.dumps(sbom, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    scan_for_secrets(files)

    archive_root = f"{SLUG}-v{version}"
    archive_name = f"{archive_root}.tar.gz"
    archive_path = output / archive_name
    output.mkdir(parents=True, exist_ok=True)
    write_deterministic_archive(archive_path, archive_root, files, epoch)
    verify_archive(archive_path, set(files), archive_root)

    archive_digest = sha256_bytes(archive_path.read_bytes())
    notes_name = f"{SLUG}-v{version}.release-notes.md"
    sbom_name = f"{SLUG}-v{version}.sbom.cdx.json"
    metadata_name = f"{SLUG}-v{version}.release.json"
    write_file(output / notes_name, release_notes.encode("utf-8"))
    write_file(
        output / sbom_name,
        (json.dumps(sbom, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )
    write_file(
        output / metadata_name,
        (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )
    write_file(
        output / f"{archive_name}.sha256",
        f"{archive_digest}  {archive_name}\n".encode("utf-8"),
    )
    checksum_entries = [
        (archive_digest, archive_name),
        (sha256_bytes((output / notes_name).read_bytes()), notes_name),
        (sha256_bytes((output / sbom_name).read_bytes()), sbom_name),
        (sha256_bytes((output / metadata_name).read_bytes()), metadata_name),
    ]
    write_file(
        output / "SHA256SUMS",
        "".join(f"{digest}  {name}\n" for digest, name in checksum_entries).encode("utf-8"),
    )
    return {
        "version": version,
        "tag": tag,
        "archive": str(archive_path),
        "sha256": archive_digest,
        "files": [
            archive_path.name,
            f"{archive_path.name}.sha256",
            notes_name,
            sbom_name,
            metadata_name,
            "SHA256SUMS",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a verified Shelfbox release archive.")
    parser.add_argument(
        "--output",
        default="dist",
        help="output directory relative to the repository root (default: dist)",
    )
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parent.parent
    output = Path(args.output)
    if not output.is_absolute():
        output = root / output
    try:
        result = build_release(root, output)
    except (ReleaseError, OSError) as exc:
        print(f"release: error: {exc}", file=sys.stderr)
        return 1
    print(f"Built Shelfbox {result['version']} ({result['tag']})")
    print(f"  archive: {result['archive']}")
    print(f"  sha256 : {result['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
