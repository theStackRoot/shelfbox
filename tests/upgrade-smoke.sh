#!/usr/bin/env bash
set -euo pipefail

TEST_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PROJECT_ROOT="$(cd -- "$TEST_DIR/.." && pwd -P)"
WORK_ROOT="${SHELFBOX_TEST_ROOT:-${TMPDIR:-/tmp}/shelfbox-tests}"
STAMP="$(date +%Y%m%d%H%M%S)-$$"
RUN_DIR="$WORK_ROOT/upgrade-$STAMP"
LOG_DIR="$WORK_ROOT/logs/upgrade-$STAMP"
OLD_REF="nousresearch/hermes-agent:v1.0.8@sha256:9e2becbb852d515be0261ae813bffbfc5bd0389446e90e7518f93b4d58be90a0"
NEW_REF="nousresearch/hermes-agent:v1.1.2@sha256:9f8dd7b15c93167a77a9fc0b72eca822d1ff35c322f5cdd0381c3bb18ca3d312"
TEST_USER="upgrade-user"
TEST_PASSWORD="Upgrade-Test-Pass-${STAMP}!"

mkdir -p "$WORK_ROOT" "$LOG_DIR"
chmod 700 "$LOG_DIR"

fail() {
  printf '[upgrade-smoke] FAIL: %s\n' "$*" >&2
  exit 1
}

pass() {
  printf '[upgrade-smoke] PASS: %s\n' "$*"
}

cleanup() {
  local rc=$?
  trap - EXIT
  if [ -f "$RUN_DIR/compose.yaml" ]; then
    (cd "$RUN_DIR" && docker compose down -v --remove-orphans >/dev/null 2>&1) || true
  fi
  if [ "$rc" -eq 0 ]; then
    rm -rf -- "$RUN_DIR" || true
  else
    printf '[upgrade-smoke] Logs retained at %s\n' "$LOG_DIR" >&2
    printf '[upgrade-smoke] Run directory retained at %s\n' "$RUN_DIR" >&2
  fi
  exit "$rc"
}
trap cleanup EXIT

port_is_in_use() {
  local port=$1
  (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null
}

pick_port() {
  local attempt port
  for attempt in $(seq 1 200); do
    port=$((18000 + (RANDOM % 12000)))
    if ! port_is_in_use "$port"; then
      printf '%s' "$port"
      return 0
    fi
  done
  fail "Could not find a free loopback port."
}

PORT=$(pick_port)
mkdir -p "$RUN_DIR"
for file in .env.example compose.yaml compose.caddy.yaml compose.tailscale.yaml VERSION install.sh shelfbox; do
  cp "$PROJECT_ROOT/$file" "$RUN_DIR/$file"
done
chmod +x "$RUN_DIR/install.sh" "$RUN_DIR/shelfbox"
sed -i "s|^HERMES_IMAGE=.*|HERMES_IMAGE=$OLD_REF|" "$RUN_DIR/.env.example"
sed -i "s|^HERMES_WEBAPP_PORT=.*|HERMES_WEBAPP_PORT=$PORT|" "$RUN_DIR/.env.example"

if ! (cd "$RUN_DIR" && printf '%s\n' "$TEST_PASSWORD" | ./install.sh \
      --webapp-username "$TEST_USER" --webapp-password-stdin) \
      >"$LOG_DIR/install-old.log" 2>&1; then
  cat "$LOG_DIR/install-old.log" >&2
  fail "Fresh v1.0.8 install failed."
fi

BASE="http://127.0.0.1:$PORT"
wait_for_webapp() {
  local deadline=$((SECONDS + 300)) code
  while [ "$SECONDS" -lt "$deadline" ]; do
    code=$(curl -sS --max-time 3 -o /dev/null -w '%{http_code}' "$BASE/api/health" 2>/dev/null || true)
    if [ "$code" = "200" ]; then
      return 0
    fi
    sleep 2
  done
  return 1
}
wait_for_webapp || fail "v1.0.8 Webapp did not become healthy."

CID=$(cd "$RUN_DIR" && docker compose ps -q hermes | head -n 1)
[ -n "$CID" ] || fail "Hermes v1.0.8 container missing."
docker exec "$CID" sh -c 'mkdir -p /opt/data/skills/upgrade-check /opt/data/sessions && printf "upgrade-marker" > /opt/data/upgrade-marker.txt && printf "skill" > /opt/data/skills/upgrade-check/SKILL.md && printf "session" > /opt/data/sessions/upgrade-session.txt'

if ! (cd "$RUN_DIR" && ./shelfbox provider set self-hosted \
      --issuer https://idp.example.invalid/realms/hermes --client-id upgrade-client) \
      >"$LOG_DIR/provider.log" 2>&1; then
  cat "$LOG_DIR/provider.log" >&2
  fail "Could not select self-hosted provider before upgrade."
fi
code=$(curl -sS --max-time 10 -o "$LOG_DIR/status-before.json" -w '%{http_code}' "$BASE/api/status" || true)
[ "$code" = "200" ] || fail "/api/status failed before upgrade."
python3 - "$LOG_DIR/status-before.json" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1]))
assert payload.get("auth_required") is True, payload
assert payload.get("auth_providers") == ["self-hosted"], payload
PY

if [ "${SHELFBOX_SMOKE_REMOTE:-0}" = "1" ]; then
  CADDY_HTTP_PORT=$(pick_port)
  CADDY_HTTPS_PORT=$(pick_port)
  while [ "$CADDY_HTTPS_PORT" = "$CADDY_HTTP_PORT" ]; do
    CADDY_HTTPS_PORT=$(pick_port)
  done
  if ! (cd "$RUN_DIR" && ./shelfbox remote caddy --domain upgrade.test --tls internal \
        --http-port "$CADDY_HTTP_PORT" --https-port "$CADDY_HTTPS_PORT") \
        >"$LOG_DIR/remote-before.log" 2>&1; then
    cat "$LOG_DIR/remote-before.log" >&2
    fail "Could not enable Caddy before upgrade."
  fi
  code=$(curl -ksS --max-time 10 --resolve "upgrade.test:$CADDY_HTTPS_PORT:127.0.0.1" \
    -o /dev/null -w '%{http_code}' "https://upgrade.test:$CADDY_HTTPS_PORT/api/health" || true)
  [ "$code" = "200" ] || fail "Caddy health failed before upgrade."
fi

if ! (cd "$RUN_DIR" && ./shelfbox update --apply "$NEW_REF") >"$LOG_DIR/update.log" 2>&1; then
  cat "$LOG_DIR/update.log" >&2
  fail "Upgrade from v1.0.8 to v1.1.2 failed."
fi
grep -Fq "Updated to $NEW_REF" "$LOG_DIR/update.log" || fail "Update did not report the new pin."
wait_for_webapp || fail "v1.1.2 Webapp did not become healthy."
CID=$(cd "$RUN_DIR" && docker compose ps -q hermes | head -n 1)
[ -n "$CID" ] || fail "Hermes v1.1.2 container missing."
[ "$(docker inspect --format '{{.Config.Image}}' "$CID")" = "$NEW_REF" ] || fail "Container is not using v1.1.2."
marker=$(docker exec "$CID" cat /opt/data/upgrade-marker.txt | tr -d '\r\n')
[ "$marker" = "upgrade-marker" ] || fail "Data marker did not survive the upgrade."
skill=$(docker exec "$CID" cat /opt/data/skills/upgrade-check/SKILL.md | tr -d '\r\n')
[ "$skill" = "skill" ] || fail "Skills data did not survive the upgrade."
session=$(docker exec "$CID" cat /opt/data/sessions/upgrade-session.txt | tr -d '\r\n')
[ "$session" = "session" ] || fail "Sessions data did not survive the upgrade."
code=$(curl -sS --max-time 10 -o "$LOG_DIR/status-after.json" -w '%{http_code}' "$BASE/api/status" || true)
[ "$code" = "200" ] || fail "/api/status failed after upgrade."
python3 - "$LOG_DIR/status-after.json" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1]))
assert payload.get("auth_required") is True, payload
assert payload.get("auth_providers") == ["self-hosted"], payload
PY
code=$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' "$BASE/api/auth/me" || true)
[ "$code" = "401" ] || fail "Anonymous access was not rejected after upgrade."
if [ "${SHELFBOX_SMOKE_REMOTE:-0}" = "1" ]; then
  grep -Fq 'COMPOSE_FILE=compose.yaml:compose.caddy.yaml' "$RUN_DIR/.env" || fail "Remote profile setting did not survive the upgrade."
  code=$(curl -ksS --max-time 10 --resolve "upgrade.test:$CADDY_HTTPS_PORT:127.0.0.1" \
    -o "$LOG_DIR/caddy-status-after.json" -w '%{http_code}' \
    "https://upgrade.test:$CADDY_HTTPS_PORT/api/status" || true)
  [ "$code" = "200" ] || fail "Caddy status failed after upgrade."
  python3 - "$LOG_DIR/caddy-status-after.json" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1]))
assert payload.get("auth_required") is True, payload
assert payload.get("auth_providers") == ["self-hosted"], payload
PY
fi
if ! (cd "$RUN_DIR" && ./shelfbox doctor --json) >"$LOG_DIR/doctor-after.json" 2>&1; then
  cat "$LOG_DIR/doctor-after.json" >&2
  fail "doctor --json failed after upgrade."
fi
pass "Hermes v1.0.8 to v1.1.2 upgrade preserved provider, data, skills, sessions, and health"
printf '[upgrade-smoke] Logs: %s\n' "$LOG_DIR"
