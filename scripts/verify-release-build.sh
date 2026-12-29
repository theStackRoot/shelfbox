#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/shelfbox-release-check.XXXXXX")"
trap 'rm -rf -- "$WORK"' EXIT

cp -a "$ROOT/." "$WORK/source"
rm -rf "$WORK/source/.git" "$WORK/source/dist" "$WORK/source/.shelbox" "$WORK/source/backups"
find "$WORK/source" -type d -name '__pycache__' -prune -exec rm -rf {} +

cd "$WORK/source"
git init -q
git config user.name "Shelfbox Release Check"
git config user.email "release-check@example.invalid"
git add -A
git commit -q -m "release check"
VERSION=$(tr -d '[:space:]' < VERSION)
git tag "v$VERSION"

python3 scripts/build-release.py --output "$WORK/source/dist"

cd "$WORK/source/dist"
sha256sum -c "shelfbox-v$VERSION.tar.gz.sha256" >/dev/null
sha256sum -c SHA256SUMS >/dev/null

mkdir "$WORK/extract"
tar -xzf "shelfbox-v$VERSION.tar.gz" -C "$WORK/extract"
RELEASE_DIR="$WORK/extract/shelfbox-v$VERSION"
for required in shelfbox install.sh VERSION LICENSE README.md CHANGELOG.md SECURITY.md \
  compose.yaml compose.caddy.yaml compose.tailscale.yaml .env.example RELEASE.json \
  sbom.cdx.json; do
  [ -f "$RELEASE_DIR/$required" ] || { printf 'missing release file: %s\n' "$required" >&2; exit 1; }
done
[ -x "$RELEASE_DIR/shelfbox" ] || { printf 'shelfbox is not executable\n' >&2; exit 1; }
[ -x "$RELEASE_DIR/install.sh" ] || { printf 'install.sh is not executable\n' >&2; exit 1; }
[ "$("$RELEASE_DIR/shelfbox" --version)" = "Shelfbox $VERSION" ]
[ "$("$RELEASE_DIR/install.sh" --version)" = "Shelfbox $VERSION" ]

python3 - "$WORK/source/dist/shelfbox-v$VERSION.sbom.cdx.json" <<'PY'
import json
import sys
from pathlib import Path

sbom = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
components = sbom.get("components", [])
roles = {item.get("properties", [{}])[0].get("value") for item in components}
if roles != {"hermes", "caddy", "tailscale"}:
    raise SystemExit(f"unexpected SBOM image roles: {roles}")
if not all(item.get("hashes") for item in components):
    raise SystemExit("SBOM is missing image digests")
PY

printf '[release-check] PASS: built and verified Shelfbox %s\n' "$VERSION"
