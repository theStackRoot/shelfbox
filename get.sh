#!/usr/bin/env bash
# Shelfbox release bootstrapper for Linux and macOS (Docker Desktop).
#
# Quick install from a published GitHub release:
#
#   curl -fsSL https://raw.githubusercontent.com/theStackRoot/shelfbox/main/get.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/theStackRoot/shelfbox/main/get.sh | bash -s -- --browser
#
# Environment:
#   SHELBOX_VERSION=0.1.0       Install a specific release (default: latest non-prerelease release)
#   SHELBOX_INSTALL_DIR=DIR     Install/upgrade directory (default: $HOME/shelfbox)
#   SHELBOX_RELEASE_BASE_URL    Release asset base URL (default: GitHub Releases)
#   SHELBOX_VERIFY_ATTESTATION  Set to 1 to require `gh attestation verify` before installing
#
# The script downloads and SHA-256 verifies the release archive, validates its
# contents, and then runs ./install.sh (or ./shelfbox release upgrade for an
# existing installation). It never installs host packages or Docker itself.

set -euo pipefail

REPO="theStackRoot/shelfbox"
BASE_URL="${SHELBOX_RELEASE_BASE_URL:-https://github.com/${REPO}/releases/download}"
VERSION="${SHELBOX_VERSION:-}"
INSTALL_DIR="${SHELBOX_INSTALL_DIR:-${HOME}/shelfbox}"

usage() {
  cat <<'EOF'
Install Shelfbox from a published release archive.

  curl -fsSL https://raw.githubusercontent.com/theStackRoot/shelfbox/main/get.sh | bash
  curl -fsSL https://raw.githubusercontent.com/theStackRoot/shelfbox/main/get.sh | bash -s -- --browser

Environment:
  SHELBOX_VERSION=0.1.0       Install a specific release (default: latest)
  SHELBOX_INSTALL_DIR=DIR     Install directory (default: $HOME/shelfbox)
  SHELBOX_VERIFY_ATTESTATION  Set to 1 to require gh attestation verification

All other arguments are passed to ./install.sh on a fresh installation.
EOF
}

die() {
  printf '[shelfbox] Error: %s\n' "$*" >&2
  exit 1
}

log() {
  printf '[shelfbox] %s\n' "$*"
}

for arg in "$@"; do
  case "$arg" in
    -h|--help)
      usage
      exit 0
      ;;
  esac
done

case "$(uname -s)" in
  Linux) ;;
  Darwin)
    for path_dir in /Applications/Docker.app/Contents/Resources/bin /opt/homebrew/bin /usr/local/bin; do
      if [ -d "$path_dir" ]; then
        PATH="${path_dir}:${PATH}"
      fi
    done
    export PATH
    ;;
  *) die "Unsupported operating system: $(uname -s). Use Linux or macOS with Docker Desktop." ;;
esac

[ -n "$INSTALL_DIR" ] || die "SHELBOX_INSTALL_DIR must not be empty."
command -v curl >/dev/null 2>&1 || die "curl is required."
command -v python3 >/dev/null 2>&1 || die "python3 3.10 or newer is required. Install Python first."
if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
  die "Python 3.10 or newer is required (found $(python3 --version 2>&1 || printf unknown))."
fi

TMP=""
cleanup() {
  if [ -n "$TMP" ] && [ -d "$TMP" ]; then
    rm -rf "$TMP"
  fi
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

TMP="$(mktemp -d "${TMPDIR:-/tmp}/shelfbox-bootstrap.XXXXXX")"
chmod 700 "$TMP"

if [ -z "$VERSION" ]; then
  log "Resolving latest Shelfbox release..."
  curl -fsSL --retry 3 --connect-timeout 15 --max-time 60 \
    "https://api.github.com/repos/${REPO}/releases/latest" \
    -o "$TMP/latest.json" || die "Could not read the latest release metadata. Set SHELBOX_VERSION to a released version and retry."
  VERSION=$(python3 - "$TMP/latest.json" <<'PY'
import json
import re
import sys

try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError) as exc:
    raise SystemExit(f"invalid release metadata: {exc}")
tag = payload.get("tag_name") if isinstance(payload, dict) else None
match = re.fullmatch(r"v([0-9]+\.[0-9]+\.[0-9]+)", tag or "")
if not match:
    raise SystemExit(f"latest release tag is not a stable Shelfbox version: {tag!r}")
print(match.group(1))
PY
  ) || die "Could not resolve the latest released Shelfbox version."
fi
VERSION="${VERSION#v}"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "SHELBOX_VERSION must be X.Y.Z or vX.Y.Z, got '$VERSION'."

ARCHIVE="$TMP/shelfbox-v${VERSION}.tar.gz"
SIDECAR="${ARCHIVE}.sha256"
RELEASE_URL="${BASE_URL}/v${VERSION}"
log "Downloading Shelfbox ${VERSION}..."
curl -fsSL --retry 3 --connect-timeout 15 --max-time 300 \
  "${RELEASE_URL}/shelfbox-v${VERSION}.tar.gz" -o "$ARCHIVE" \
  || die "Could not download Shelfbox ${VERSION} from ${RELEASE_URL}."
curl -fsSL --retry 3 --connect-timeout 15 --max-time 60 \
  "${RELEASE_URL}/shelfbox-v${VERSION}.tar.gz.sha256" -o "$SIDECAR" \
  || die "Could not download the checksum for Shelfbox ${VERSION}."

if [ "${SHELBOX_VERIFY_ATTESTATION:-0}" = "1" ]; then
  command -v gh >/dev/null 2>&1 || die "SHELBOX_VERIFY_ATTESTATION=1 requires the GitHub CLI 'gh'."
  gh attestation verify "$ARCHIVE" --repo "$REPO" \
    || die "Release attestation verification failed; refusing to install."
fi

EXTRACT="$TMP/extract"
mkdir -m 700 "$EXTRACT"
log "Verifying release archive..."
python3 - "$ARCHIVE" "$SIDECAR" "$EXTRACT" "shelfbox-v${VERSION}" "$VERSION" <<'PY'
import hashlib
import os
import pathlib
import re
import sys
import tarfile

archive = pathlib.Path(sys.argv[1])
sidecar = pathlib.Path(sys.argv[2])
destination = pathlib.Path(sys.argv[3])
root_name = sys.argv[4]
version = sys.argv[5]

parts = sidecar.read_text(encoding="utf-8").strip().split()
if len(parts) < 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0].lower()):
    raise SystemExit("invalid release checksum sidecar")
if parts[1].lstrip("*") != archive.name:
    raise SystemExit("release checksum sidecar names a different file")
expected = parts[0].lower()
digest = hashlib.sha256()
with archive.open("rb") as handle:
    for block in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(block)
if digest.hexdigest() != expected:
    raise SystemExit("release archive checksum mismatch")

seen = set()
def safe_relative(member_name):
    cleaned = member_name.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if cleaned.startswith("/"):
        raise SystemExit("release archive member escapes root")
    pieces = [piece for piece in cleaned.split("/") if piece not in ("", ".")]
    if not pieces or ".." in pieces:
        raise SystemExit("release archive member escapes root")
    if pieces[0] != root_name:
        raise SystemExit("release archive contains an unexpected top-level path")
    return pieces[1:]

with tarfile.open(archive, "r:gz") as tar:
    for member in tar:
        relative = safe_relative(member.name)
        if not (member.isdir() or member.isreg()):
            raise SystemExit("release archive contains an unsupported member type")
        if member.isdir():
            if relative:
                destination.joinpath(*relative).mkdir(parents=True, exist_ok=True)
            continue
        if not relative:
            raise SystemExit("release archive contains an invalid file member")
        key = "/".join(relative)
        if key in seen:
            raise SystemExit("release archive contains a duplicate member")
        seen.add(key)
        target = destination.joinpath(*relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        source = tar.extractfile(member)
        if source is None:
            raise SystemExit("cannot read release archive member")
        with target.open("wb") as output:
            while True:
                block = source.read(1024 * 1024)
                if not block:
                    break
                output.write(block)
        mode = member.mode & 0o777
        if mode & 0o6000:
            raise SystemExit("release archive contains unsafe file permissions")
        os.chmod(target, mode)

for required in ("shelfbox", "install.sh", "VERSION"):
    if not (destination / required).is_file():
        raise SystemExit(f"release archive is missing {required}")
if (destination / "VERSION").read_text(encoding="utf-8").strip() != version:
    raise SystemExit("release archive VERSION does not match the requested release")
PY

if [ -e "$INSTALL_DIR" ] && [ -L "$INSTALL_DIR" ]; then
  die "Install directory must not be a symlink: $INSTALL_DIR"
fi
if [ -e "$INSTALL_DIR" ] && [ ! -d "$INSTALL_DIR" ]; then
  die "Install path exists and is not a directory: $INSTALL_DIR"
fi

if [ -d "$INSTALL_DIR" ] && [ -f "$INSTALL_DIR/shelfbox" ] && [ -f "$INSTALL_DIR/.env" ]; then
  if [ "$#" -gt 0 ]; then
    die "Install options are only for a first installation; release upgrade accepts no install options."
  fi
  [ -x "$INSTALL_DIR/shelfbox" ] || die "Existing shelfbox CLI is not executable: $INSTALL_DIR/shelfbox"
  log "Upgrading existing Shelfbox installation in $INSTALL_DIR to ${VERSION}..."
  "$INSTALL_DIR/shelfbox" release upgrade "$ARCHIVE"
  log "Shelfbox ${VERSION} upgrade complete."
  exit 0
fi

if [ -d "$INSTALL_DIR" ] && [ -n "$(ls -A "$INSTALL_DIR")" ]; then
  die "Install directory is not empty and is not an existing Shelfbox installation: $INSTALL_DIR"
fi

log "Extracting Shelfbox ${VERSION} into ${INSTALL_DIR}..."
python3 - "$EXTRACT" "$INSTALL_DIR" <<'PY'
import pathlib
import shutil
import sys

source = pathlib.Path(sys.argv[1])
target = pathlib.Path(sys.argv[2])
target.mkdir(parents=True, exist_ok=True)
for item in sorted(source.iterdir()):
    destination = target / item.name
    if destination.exists() or destination.is_symlink():
        raise SystemExit(f"refusing to overwrite existing path: {destination}")
    if item.is_dir():
        shutil.copytree(item, destination)
    else:
        shutil.copy2(item, destination)
PY

cd "$INSTALL_DIR"
if [ -t 0 ]; then
  ./install.sh "$@"
elif ( : < /dev/tty ) 2>/dev/null; then
  ./install.sh "$@" < /dev/tty
else
  ./install.sh "$@"
fi
