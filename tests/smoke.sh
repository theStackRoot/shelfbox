#!/usr/bin/env bash
set -euo pipefail

TEST_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PROJECT_ROOT="$(cd -- "$TEST_DIR/.." && pwd -P)"
WORK_ROOT="${SHELFBOX_TEST_ROOT:-${TMPDIR:-/tmp}/shelfbox-tests}"
STAMP="$(date +%Y%m%d%H%M%S)-$$"
RUN_ID="smoke-$STAMP"
RUN_DIR="$WORK_ROOT/run-$RUN_ID"
PORT_FAIL_DIR="$WORK_ROOT/run-$RUN_ID-port"
MISSING_DIR="$WORK_ROOT/run-$RUN_ID-missing"
LOG_DIR="$WORK_ROOT/logs/$RUN_ID"

TEST_USER="smoke-user"
TEST_PASSWORD="Smoke\"Test\\Pass-${RUN_ID}!"
HTTP_PID=""
CURL_TMP=""

mkdir -p "$WORK_ROOT" "$LOG_DIR"
chmod 700 "$LOG_DIR"
CURL_TMP=$(mktemp -d "${TMPDIR:-/tmp}/shelfbox-smoke.XXXXXX")

fail() {
  printf '[smoke] FAIL: %s\n' "$*" >&2
  exit 1
}

pass() {
  printf '[smoke] PASS: %s\n' "$*"
}

assert_eq() {
  local actual=$1 expected=$2 message=$3
  if [ "$actual" != "$expected" ]; then
    fail "$message (expected '$expected', got '$actual')"
  fi
}

assert_not_empty() {
  local value=$1 message=$2
  if [ -z "$value" ]; then
    fail "$message"
  fi
}

secret_in_file() {
  local file=$1 secret=$2
  printf '%s\n' "$secret" | grep -Fq -f - -- "$file"
}

secret_in_tree() {
  local dir=$1 secret=$2
  printf '%s\n' "$secret" | grep -RFq -f - -- "$dir"
}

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

prepare_run() {
  local dir=$1 port=$2
  mkdir -p "$dir"
  cp "$PROJECT_ROOT/.env.example" "$dir/.env.example"
  cp "$PROJECT_ROOT/compose.yaml" "$dir/compose.yaml"
  cp "$PROJECT_ROOT/compose.caddy.yaml" "$dir/compose.caddy.yaml"
  cp "$PROJECT_ROOT/compose.tailscale.yaml" "$dir/compose.tailscale.yaml"
  cp "$PROJECT_ROOT/VERSION" "$dir/VERSION"
  cp "$PROJECT_ROOT/install.sh" "$dir/install.sh"
  cp "$PROJECT_ROOT/shelfbox" "$dir/shelfbox"
  chmod +x "$dir/install.sh" "$dir/shelfbox"
  sed -i "s/^HERMES_WEBAPP_PORT=.*/HERMES_WEBAPP_PORT=$port/" "$dir/.env.example"
}

dc() {
  (cd "$RUN_DIR" && docker compose "$@")
}

cleanup() {
  local rc=$?
  trap - EXIT

  if [ -n "$HTTP_PID" ] && kill -0 "$HTTP_PID" 2>/dev/null; then
    kill "$HTTP_PID" 2>/dev/null || true
    wait "$HTTP_PID" 2>/dev/null || true
  fi

  local dir
  for dir in "$RUN_DIR" "$PORT_FAIL_DIR"; do
    if [ -f "$dir/compose.yaml" ]; then
      (cd "$dir" && docker compose down -v --remove-orphans >/dev/null 2>&1) || true
    fi
  done

  if [ -n "$CURL_TMP" ] && [ -d "$CURL_TMP" ]; then
    rm -rf -- "$CURL_TMP" || true
  fi

  if [ "$rc" -eq 0 ]; then
    rm -rf -- "$RUN_DIR" "$PORT_FAIL_DIR" "$MISSING_DIR" || true
  else
    printf '[smoke] Logs retained at %s\n' "$LOG_DIR" >&2
    printf '[smoke] Run directories retained for debugging.\n' >&2
  fi
  exit "$rc"
}
trap cleanup EXIT

json_escape() {
  local value=$1
  value=${value//\\/\\\\}
  value=${value//\"/\\\"}
  printf '%s' "$value"
}

login_request() {
  local password=$1 jar=$2 output=$3 base=$4
  local payload code
  payload=$(printf '{"provider":"basic","username":"%s","password":"%s"}' \
    "$(json_escape "$TEST_USER")" "$(json_escape "$password")")
  code=$(printf '%s' "$payload" | curl -sS --max-time 10 -o "$output" -w '%{http_code}' \
    -H 'Content-Type: application/json' --data-binary @- -c "$jar" \
    "$base/auth/password-login" 2>/dev/null || true)
  unset payload
  printf '%s' "$code"
}

wait_for_webapp() {
  local base=$1 deadline=$((SECONDS + 300)) code
  while [ "$SECONDS" -lt "$deadline" ]; do
    code=$(curl -sS --max-time 3 -o /dev/null -w '%{http_code}' "$base/api/health" 2>/dev/null || true)
    if [ "$code" = "200" ]; then
      return 0
    fi
    sleep 2
  done
  return 1
}

PORT=$(pick_port)
OCCUPIED_PORT=$(pick_port)
while [ "$OCCUPIED_PORT" = "$PORT" ]; do
  OCCUPIED_PORT=$(pick_port)
done

prepare_run "$RUN_DIR" "$PORT"
printf '[smoke] Run directory: %s\n' "$RUN_DIR"
printf '[smoke] Log directory: %s\n' "$LOG_DIR"
printf '[smoke] Loopback port: %s\n' "$PORT"

# --- Fresh install ---------------------------------------------------------

if ! (cd "$RUN_DIR" && printf '%s\n' "$TEST_PASSWORD" | ./install.sh \
      --webapp-username "$TEST_USER" --webapp-password-stdin) \
      >"$LOG_DIR/install-fresh.log" 2>&1; then
  cat "$LOG_DIR/install-fresh.log" >&2
  fail "Fresh install failed."
fi
grep -Fq 'Shelfbox is ready.' "$LOG_DIR/install-fresh.log" || fail "Installer did not report readiness."
assert_eq "$(stat -c '%a' "$RUN_DIR/.env")" "600" ".env mode is not 0600"
assert_eq "$(stat -c '%a' "$RUN_DIR/.shelfbox-release.json")" "600" ".shelfbox-release.json mode is not 0600"
pass "Fresh install completed"

CID=$(dc ps -q hermes | head -n 1)
assert_not_empty "$CID" "Hermes container was not created."
assert_eq "$(docker inspect --format '{{.State.Status}}' "$CID")" "running" "Container is not running."
assert_eq "$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CID")" "healthy" "Container is not healthy."
assert_eq "$(dc exec -T hermes stat -c '%a %U:%G' /opt/data/logs)" "700 hermes:hermes" "Hermes logs directory is not private (0700 hermes:hermes)."
pass "Container is running and healthy with a private 0700 logs directory"

mapfile -t PORT_LINES < <(docker port "$CID")
assert_eq "${#PORT_LINES[@]}" "1" "Expected exactly one published port."
assert_eq "${PORT_LINES[0]}" "9120/tcp -> 127.0.0.1:$PORT" "Unexpected published port mapping."
pass "Only loopback Webapp port is published"

BASE="http://127.0.0.1:$PORT"
code=$(curl -sS --max-time 10 -o "$LOG_DIR/health.json" -w '%{http_code}' "$BASE/api/health" || true)
assert_eq "$code" "200" "/api/health did not return 200."
grep -Eq '"ok"[[:space:]]*:[[:space:]]*true' "$LOG_DIR/health.json" || fail "/api/health response is not ok."

code=$(curl -sS --max-time 10 -o "$LOG_DIR/status.json" -w '%{http_code}' "$BASE/api/status" || true)
assert_eq "$code" "200" "/api/status did not return 200."
grep -Eq '"auth_required"[[:space:]]*:[[:space:]]*true' "$LOG_DIR/status.json" || fail "Auth gate is not active."
grep -Eq '"auth_providers"[[:space:]]*:[[:space:]]*\[[^]]*"basic"' "$LOG_DIR/status.json" || fail "Basic auth provider is not registered."

code=$(curl -sS --max-time 10 -o "$LOG_DIR/unauth.json" -w '%{http_code}' "$BASE/api/auth/me" || true)
assert_eq "$code" "401" "Unauthenticated /api/auth/me did not return 401."

code=$(login_request "wrong-password-for-check" "$CURL_TMP/bad-cookies.txt" "$LOG_DIR/bad-login.json" "$BASE")
assert_eq "$code" "401" "Wrong password did not return 401."

code=$(login_request "$TEST_PASSWORD" "$CURL_TMP/cookies.txt" "$LOG_DIR/login.json" "$BASE")
assert_eq "$code" "200" "Correct password login did not return 200."

code=$(curl -sS --max-time 10 -o "$LOG_DIR/me.json" -w '%{http_code}' -b "$CURL_TMP/cookies.txt" "$BASE/api/auth/me" || true)
assert_eq "$code" "200" "Authenticated session check did not return 200."
pass "Webapp health, auth gate, rejection, and sign-in verified"

# --- CLI status, doctor, backup, restore -----------------------------------

if ! (cd "$RUN_DIR" && ./shelfbox --version) >"$LOG_DIR/cli-version.log" 2>&1; then
  fail "shelfbox --version failed."
fi
grep -Eq '^Shelfbox [0-9]+\.[0-9]+\.[0-9]+$' "$LOG_DIR/cli-version.log" || fail "shelfbox --version output is invalid."

if ! (cd "$RUN_DIR" && ./shelfbox status) >"$LOG_DIR/cli-status.log" 2>&1; then
  cat "$LOG_DIR/cli-status.log" >&2
  fail "shelfbox status failed."
fi
grep -Fq 'version     :' "$LOG_DIR/cli-status.log" || fail "status did not show the Shelfbox version."
grep -Fq 'image pin' "$LOG_DIR/cli-status.log" || fail "status did not show the image pin."
grep -Fq 'container   : running' "$LOG_DIR/cli-status.log" || fail "status did not show running container."

if ! (cd "$RUN_DIR" && ./shelfbox doctor) >"$LOG_DIR/cli-doctor-fresh.log" 2>&1; then
  cat "$LOG_DIR/cli-doctor-fresh.log" >&2
  fail "shelfbox doctor failed after fresh install."
fi
grep -Fq '[PASS] container hardening' "$LOG_DIR/cli-doctor-fresh.log" || fail "doctor did not confirm container hardening."
grep -Fq '[PASS] gateway container' "$LOG_DIR/cli-doctor-fresh.log" || fail "doctor did not confirm container."
grep -Fq '0 failed' "$LOG_DIR/cli-doctor-fresh.log" || fail "doctor reported a failure after fresh install."
if ! (cd "$RUN_DIR" && ./shelfbox status --json) >"$LOG_DIR/cli-status-json.log" 2>&1; then
  cat "$LOG_DIR/cli-status-json.log" >&2
  fail "shelfbox status --json failed."
fi
python3 - "$LOG_DIR/cli-status-json.log" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1]))
assert payload.get("schema") == 1, payload
assert payload.get("product") == "shelfbox", payload
assert payload.get("image_pin"), payload
assert payload.get("provider") == "basic", payload
assert payload.get("webapp", {}).get("listener") == "ok", payload
assert payload.get("webapp", {}).get("auth_gate") == "active", payload
PY
if ! (cd "$RUN_DIR" && ./shelfbox doctor --json) >"$LOG_DIR/cli-doctor-json.log" 2>&1; then
  cat "$LOG_DIR/cli-doctor-json.log" >&2
  fail "shelfbox doctor --json failed after fresh install."
fi
python3 - "$LOG_DIR/cli-doctor-json.log" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1]))
assert payload.get("schema") == 1, payload
assert payload.get("ok") is True, payload
assert payload.get("summary", {}).get("failed") == 0, payload
PY
if ! (cd "$RUN_DIR" && ./shelfbox diagnostics) >"$LOG_DIR/cli-diagnostics.log" 2>&1; then
  cat "$LOG_DIR/cli-diagnostics.log" >&2
  fail "shelfbox diagnostics failed."
fi
DIAG=$(ls -1 "$RUN_DIR"/diagnostics/shelfbox-diagnostics-*.tar.gz | tail -n 1 || true)
assert_not_empty "$DIAG" "Diagnostics archive was not created."
assert_eq "$(stat -c '%a' "$RUN_DIR/diagnostics")" "700" "Diagnostics directory mode is not 0700."
assert_eq "$(stat -c '%a' "$DIAG")" "600" "Diagnostics archive mode is not 0600."
tar -tzf "$DIAG" >"$LOG_DIR/diagnostics-members.txt"
grep -Fq 'manifest.json' "$LOG_DIR/diagnostics-members.txt" || fail "Diagnostics archive has no manifest."
grep -Fq 'compose.sanitized.json' "$LOG_DIR/diagnostics-members.txt" || fail "Diagnostics archive has no sanitized Compose output."
if grep -Eq '(^|/)(\.env|backups|\.shelbox|tls|registration\.json)' "$LOG_DIR/diagnostics-members.txt"; then
  fail "Diagnostics archive includes a private file path."
fi
mkdir -p "$CURL_TMP/diagnostics"
tar -xzf "$DIAG" -C "$CURL_TMP/diagnostics"
if secret_in_tree "$CURL_TMP/diagnostics" "$TEST_PASSWORD"; then
  fail "Plaintext password found in diagnostics archive."
fi
pass "CLI status/doctor JSON and redacted diagnostics pass on fresh install"

if ! (cd "$RUN_DIR" && ./shelfbox stop) >"$LOG_DIR/cli-stop.log" 2>&1; then
  cat "$LOG_DIR/cli-stop.log" >&2
  fail "shelfbox stop failed."
fi
assert_eq "$(dc ps -q hermes)" "" "shelfbox stop left the Hermes container running."
if ! (cd "$RUN_DIR" && ./shelfbox start) >"$LOG_DIR/cli-start.log" 2>&1; then
  cat "$LOG_DIR/cli-start.log" >&2
  fail "shelfbox start failed."
fi
CID=$(dc ps -q hermes | head -n 1)
assert_not_empty "$CID" "shelfbox start did not create a running container."
assert_eq "$(docker inspect --format '{{.State.Status}}' "$CID")" "running" "Container is not running after shelfbox start."
if ! (cd "$RUN_DIR" && ./shelfbox restart) >"$LOG_DIR/cli-restart.log" 2>&1; then
  cat "$LOG_DIR/cli-restart.log" >&2
  fail "shelfbox restart failed."
fi
code=$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' "$BASE/api/health" || true)
assert_eq "$code" "200" "Webapp health failed after shelfbox restart."
pass "CLI stop, start, and restart preserve a healthy service"

dc exec -T hermes sh -c 'printf "smoke-marker" > /opt/data/smoke-marker.txt'
if ! (cd "$RUN_DIR" && ./shelfbox backup --note smoke) >"$LOG_DIR/cli-backup.log" 2>&1; then
  cat "$LOG_DIR/cli-backup.log" >&2
  fail "shelfbox backup failed."
fi
ARCHIVE=$(ls -1 "$RUN_DIR"/backups/shelfbox-backup-*.tar.gz | tail -n 1)
assert_not_empty "$ARCHIVE" "Backup archive was not created."
assert_eq "$(stat -c '%a' "$RUN_DIR/backups")" "700" "Backups directory mode is not 0700."
assert_eq "$(stat -c '%a' "$ARCHIVE")" "600" "Backup archive mode is not 0600."
assert_eq "$(stat -c '%a' "$ARCHIVE.sha256")" "600" "Backup checksum mode is not 0600."
grep -Fq 'service restarted after the backup' "$LOG_DIR/cli-backup.log" || fail "Backup did not restart the service."
if ! (cd "$RUN_DIR" && ./shelfbox status) >"$LOG_DIR/cli-status-backup.log" 2>&1; then
  cat "$LOG_DIR/cli-status-backup.log" >&2
  fail "shelfbox status failed after backup."
fi
grep -Fq 'backup age  :' "$LOG_DIR/cli-status-backup.log" || fail "status did not show backup age."

dc exec -T hermes rm -f /opt/data/smoke-marker.txt
if ! (cd "$RUN_DIR" && ./shelfbox restore "$ARCHIVE") >"$LOG_DIR/cli-restore.log" 2>&1; then
  cat "$LOG_DIR/cli-restore.log" >&2
  fail "shelfbox restore failed."
fi
MARKER=$(dc exec -T hermes cat /opt/data/smoke-marker.txt | tr -d '\r\n')
assert_eq "$MARKER" "smoke-marker" "Restore did not bring the marker file back."
code=$(curl -sS --max-time 10 -o "$LOG_DIR/cli-restore-health.json" -w '%{http_code}' "$BASE/api/health" || true)
assert_eq "$code" "200" "Webapp health failed after restore."
code=$(login_request "$TEST_PASSWORD" "$CURL_TMP/cookies-restore.txt" "$LOG_DIR/cli-restore-login.json" "$BASE")
assert_eq "$code" "200" "Existing password did not work after restore."

TAMPERED="$CURL_TMP/tampered.tar.gz"
cp "$ARCHIVE" "$TAMPERED"
printf '\377' | dd of="$TAMPERED" bs=1 seek=10 conv=notrunc status=none
cp "$ARCHIVE.sha256" "$TAMPERED.sha256"
dc exec -T hermes sh -c 'printf "must-survive" > /opt/data/tamper-sentinel.txt'
if (cd "$RUN_DIR" && ./shelfbox restore "$TAMPERED") >"$LOG_DIR/cli-restore-tampered.log" 2>&1; then
  fail "shelfbox restore accepted a tampered archive."
fi
grep -Fqi 'checksum' "$LOG_DIR/cli-restore-tampered.log" || fail "Tampered restore error was not a checksum error."
SENTINEL=$(dc exec -T hermes cat /opt/data/tamper-sentinel.txt | tr -d '\r\n')
assert_eq "$SENTINEL" "must-survive" "Tampered restore changed live data."
dc exec -T hermes rm -f /opt/data/tamper-sentinel.txt
pass "CLI backup/restore preserves data, modes, health, credentials, and refuses tamper"

CURRENT_REF=$(sed -n 's/^HERMES_IMAGE=//p' "$RUN_DIR/.env" | tail -n 1)
if ! (cd "$RUN_DIR" && ./shelfbox update --check --ref "$CURRENT_REF") >"$LOG_DIR/cli-update-check.log" 2>&1; then
  cat "$LOG_DIR/cli-update-check.log" >&2
  fail "shelfbox update --check failed."
fi
grep -Fq 'State       : current' "$LOG_DIR/cli-update-check.log" || fail "update --check did not report current pinned ref."
if ! (cd "$RUN_DIR" && ./shelfbox update --apply "$CURRENT_REF") >"$LOG_DIR/cli-update-current.log" 2>&1; then
  cat "$LOG_DIR/cli-update-current.log" >&2
  fail "shelfbox update --apply failed for the current pin."
fi
grep -Fq "Already pinned to $CURRENT_REF" "$LOG_DIR/cli-update-current.log" || fail "update --apply did not report the current pin as already applied."
cp "$RUN_DIR/.env" "$CURL_TMP/env-before-update"
if (cd "$RUN_DIR" && ./shelfbox update --apply "nousresearch/hermes-agent:v1.0.8") >"$LOG_DIR/cli-update-fail.log" 2>&1; then
  fail "shelfbox update accepted an unpinned image ref."
fi
grep -Fqi 'digest' "$LOG_DIR/cli-update-fail.log" || fail "failed update error did not require a digest pin."
cmp -s "$RUN_DIR/.env" "$CURL_TMP/env-before-update" || fail "Failed update changed .env."
MARKER=$(dc exec -T hermes cat /opt/data/smoke-marker.txt | tr -d '\r\n')
assert_eq "$MARKER" "smoke-marker" "Failed update changed Hermes data."
CID=$(dc ps -q hermes | head -n 1)
assert_eq "$(docker inspect --format '{{.State.Status}}' "$CID")" "running" "Failed update left the previous container stopped."
code=$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' "$BASE/api/health" || true)
assert_eq "$code" "200" "Failed update left the previous service unhealthy."
pass "CLI update check and failed-update path preserve pin, data, and service"

# Restore recreates the container, so refresh the ID before the next checks.
CID=$(dc ps -q hermes | head -n 1)
assert_not_empty "$CID" "Hermes container missing after CLI checks."
assert_eq "$(docker inspect --format '{{.State.Status}}' "$CID")" "running" "Container is not running after CLI checks."
assert_eq "$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CID")" "healthy" "Container is not healthy after CLI checks."

# --- Secret leakage checks -------------------------------------------------

if secret_in_tree "$RUN_DIR" "$TEST_PASSWORD"; then fail "Plaintext password found in deployment files."; fi
(cd "$RUN_DIR" && docker compose config) >"$LOG_DIR/compose-config.yaml" 2>&1
if secret_in_file "$LOG_DIR/compose-config.yaml" "$TEST_PASSWORD"; then fail "Plaintext password found in compose config."; fi
docker inspect "$CID" >"$LOG_DIR/container-inspect.json"
if secret_in_file "$LOG_DIR/container-inspect.json" "$TEST_PASSWORD"; then fail "Plaintext password found in container inspect output."; fi
dc logs --no-color hermes >"$LOG_DIR/container.log" 2>&1
if secret_in_file "$LOG_DIR/container.log" "$TEST_PASSWORD"; then fail "Plaintext password found in container logs."; fi
if secret_in_file "$LOG_DIR/install-fresh.log" "$TEST_PASSWORD"; then fail "Plaintext password found in installer output."; fi
dc exec -T hermes cat /opt/data/config.yaml >"$CURL_TMP/config.yaml"
if secret_in_file "$CURL_TMP/config.yaml" "$TEST_PASSWORD"; then fail "Plaintext password found in Hermes config."; fi
grep -Fq 'password_hash: scrypt$' "$CURL_TMP/config.yaml" || fail "Hermes config does not contain an scrypt password hash."
rm -f "$CURL_TMP/config.yaml"
pass "Plaintext password absent from files, config, inspect output, and logs"

VOLUME_NAME=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/opt/data"}}{{.Name}}{{end}}{{end}}' "$CID")
assert_not_empty "$VOLUME_NAME" "Could not determine Hermes data volume."
pass "Hermes data volume: $VOLUME_NAME"

# --- Restart and Compose recreation persistence ---------------------------

dc restart hermes >/dev/null
wait_for_webapp "$BASE" || fail "Webapp did not return after container restart."
code=$(curl -sS --max-time 10 -o "$LOG_DIR/me-after-restart.json" -w '%{http_code}' -b "$CURL_TMP/cookies.txt" "$BASE/api/auth/me" || true)
assert_eq "$code" "200" "Session did not survive container restart."
pass "Session survives container restart"

dc down >/dev/null
[ -z "$(dc ps -aq)" ] || fail "Compose container still exists after down."
docker volume inspect "$VOLUME_NAME" >/dev/null
dc up -d >/dev/null
wait_for_webapp "$BASE" || fail "Webapp did not return after Compose recreation."
CID=$(dc ps -q hermes | head -n 1)
assert_not_empty "$CID" "Container missing after Compose recreation."
code=$(curl -sS --max-time 10 -o "$LOG_DIR/me-after-recreate.json" -w '%{http_code}' -b "$CURL_TMP/cookies.txt" "$BASE/api/auth/me" || true)
assert_eq "$code" "200" "Session did not survive Compose recreation."
assert_eq "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/opt/data"}}{{.Name}}{{end}}{{end}}' "$CID")" "$VOLUME_NAME" "Data volume changed after recreation."
assert_eq "$(dc exec -T hermes stat -c '%a' /opt/data/logs)" "700" "Logs directory mode was not preserved across Compose recreation."
pass "Session, data volume, and private logs directory survive Compose down/up"

# --- Rerun installer preserves state --------------------------------------

dc exec -T hermes chmod 755 /opt/data/logs
if ! (cd "$RUN_DIR" && ./install.sh) </dev/null >"$LOG_DIR/install-rerun.log" 2>&1; then
  cat "$LOG_DIR/install-rerun.log" >&2
  fail "Installer rerun failed."
fi
grep -Fq 'preserving them' "$LOG_DIR/install-rerun.log" || fail "Rerun did not report preserving existing configuration."
CID=$(dc ps -q hermes | head -n 1)
assert_eq "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/opt/data"}}{{.Name}}{{end}}{{end}}' "$CID")" "$VOLUME_NAME" "Data volume changed after installer rerun."
assert_eq "$(dc exec -T hermes stat -c '%a %U:%G' /opt/data/logs)" "700 hermes:hermes" "Installer rerun did not enforce 0700 hermes:hermes on the logs directory."
code=$(curl -sS --max-time 10 -o "$LOG_DIR/me-after-rerun.json" -w '%{http_code}' -b "$CURL_TMP/cookies.txt" "$BASE/api/auth/me" || true)
assert_eq "$code" "200" "Existing session did not survive installer rerun."
code=$(login_request "$TEST_PASSWORD" "$CURL_TMP/cookies-rerun.txt" "$LOG_DIR/login-rerun.json" "$BASE")
assert_eq "$code" "200" "Existing password did not work after installer rerun."
if secret_in_tree "$RUN_DIR" "$TEST_PASSWORD"; then fail "Plaintext password found in deployment files after rerun."; fi
docker inspect "$CID" >"$LOG_DIR/container-inspect-rerun.json"
if secret_in_file "$LOG_DIR/container-inspect-rerun.json" "$TEST_PASSWORD"; then fail "Plaintext password found in container inspect output after rerun."; fi
if secret_in_file "$LOG_DIR/install-rerun.log" "$TEST_PASSWORD"; then fail "Plaintext password found in rerun output."; fi
pass "Installer rerun preserves data, password, and session without prompting"

# --- Partial state repair preserves credentials ---------------------------

dc stop hermes >/dev/null
dc run --rm --no-deps -T hermes sh -c 'hermes config set webapp.enabled false' >/dev/null 2>&1
if ! (cd "$RUN_DIR" && ./install.sh) </dev/null >"$LOG_DIR/install-partial.log" 2>&1; then
  cat "$LOG_DIR/install-partial.log" >&2
  fail "Installer failed to repair partial Webapp configuration."
fi
grep -Fq 'Updating Webapp configuration' "$LOG_DIR/install-partial.log" || fail "Installer did not detect incomplete Webapp configuration."
CID=$(dc ps -q hermes | head -n 1)
assert_eq "$(docker inspect --format '{{.State.Health.Status}}' "$CID")" "healthy" "Repaired container is not healthy."
code=$(curl -sS --max-time 10 -o "$LOG_DIR/status-partial.json" -w '%{http_code}' "$BASE/api/status" || true)
assert_eq "$code" "200" "/api/status failed after partial repair."
grep -Eq '"auth_required"[[:space:]]*:[[:space:]]*true' "$LOG_DIR/status-partial.json" || fail "Auth gate inactive after partial repair."
code=$(curl -sS --max-time 10 -o "$LOG_DIR/me-after-partial.json" -w '%{http_code}' -b "$CURL_TMP/cookies.txt" "$BASE/api/auth/me" || true)
assert_eq "$code" "200" "Existing session did not survive partial config repair."
code=$(login_request "$TEST_PASSWORD" "$CURL_TMP/cookies-partial.txt" "$LOG_DIR/login-partial.json" "$BASE")
assert_eq "$code" "200" "Existing password did not work after partial config repair."
assert_eq "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/opt/data"}}{{.Name}}{{end}}{{end}}' "$CID")" "$VOLUME_NAME" "Data volume changed after partial repair."
assert_eq "$(dc exec -T hermes stat -c '%a %U:%G' /opt/data/logs)" "700 hermes:hermes" "Logs directory permissions changed after partial repair."
pass "Partial configuration repair preserves credentials, session, and data volume"

# --- Provider switching, secret non-leakage, optional remote --------------

OIDC_SECRET="OidcSmokeSecret-${RUN_ID}!"
if ! (cd "$RUN_DIR" && printf '%s\n' "$OIDC_SECRET" | ./shelfbox provider set self-hosted \
      --issuer https://idp.example.invalid/realms/hermes --client-id smoke-client \
      --client-secret-stdin) >"$LOG_DIR/provider-selfhosted.log" 2>&1; then
  cat "$LOG_DIR/provider-selfhosted.log" >&2
  fail "provider set self-hosted failed."
fi
grep -Fq 'Provider set to self-hosted.' "$LOG_DIR/provider-selfhosted.log" || fail "Provider switch did not report self-hosted."
code=$(curl -sS --max-time 10 -o "$LOG_DIR/status-selfhosted.json" -w '%{http_code}' "$BASE/api/status" || true)
assert_eq "$code" "200" "/api/status failed after provider switch."
python3 - "$LOG_DIR/status-selfhosted.json" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1]))
assert payload.get("auth_required") is True, payload
assert payload.get("auth_providers") == ["self-hosted"], payload
PY
code=$(curl -sS --max-time 10 -o "$LOG_DIR/unauth-selfhosted.json" -w '%{http_code}' "$BASE/api/auth/me" || true)
assert_eq "$code" "401" "Unauthenticated /api/auth/me did not return 401 with self-hosted OIDC."
code=$(login_request "$TEST_PASSWORD" "$CURL_TMP/cookies-basic-disabled.txt" "$LOG_DIR/login-basic-disabled.json" "$BASE")
[ "$code" != "200" ] || fail "Basic password login still succeeded after switching to self-hosted."
if ! (cd "$RUN_DIR" && ./shelfbox doctor) >"$LOG_DIR/cli-doctor-selfhosted.log" 2>&1; then
  cat "$LOG_DIR/cli-doctor-selfhosted.log" >&2
  fail "shelfbox doctor failed with self-hosted provider."
fi
grep -Fq '0 failed' "$LOG_DIR/cli-doctor-selfhosted.log" || fail "doctor reported a failure with self-hosted provider."
(cd "$RUN_DIR" && ./shelfbox status) >"$LOG_DIR/cli-status-selfhosted.log" 2>&1
grep -Fq 'provider    : self-hosted' "$LOG_DIR/cli-status-selfhosted.log" || fail "status did not show self-hosted provider."
if secret_in_tree "$RUN_DIR" "$OIDC_SECRET"; then fail "OIDC client secret found in deployment files."; fi
(cd "$RUN_DIR" && docker compose config) >"$LOG_DIR/compose-config-selfhosted.yaml" 2>&1
if secret_in_file "$LOG_DIR/compose-config-selfhosted.yaml" "$OIDC_SECRET"; then fail "OIDC client secret found in compose config."; fi
CID=$(dc ps -q hermes | head -n 1)
docker inspect "$CID" >"$LOG_DIR/container-inspect-selfhosted.json"
if secret_in_file "$LOG_DIR/container-inspect-selfhosted.json" "$OIDC_SECRET"; then fail "OIDC client secret found in container inspect output."; fi
dc logs --no-color hermes >"$LOG_DIR/container-selfhosted.log" 2>&1
if secret_in_file "$LOG_DIR/container-selfhosted.log" "$OIDC_SECRET"; then fail "OIDC client secret found in container logs."; fi
secret_state=$(printf '%s\n' "$OIDC_SECRET" | dc exec -T hermes python3 -c \
  'import pathlib,stat,sys; s=sys.stdin.readline().rstrip("\n"); p=pathlib.Path("/opt/data/.env"); print("present" if s in p.read_text(encoding="utf-8") else "missing", oct(stat.S_IMODE(p.stat().st_mode)))' | tr -d '\r')
assert_eq "$secret_state" "present 0o600" "OIDC secret was not stored privately in Hermes volume .env."
pass "Self-hosted OIDC provider active; secret stored 0600 in volume and absent from files, compose, inspect, logs"

if ! (cd "$RUN_DIR" && ./shelfbox provider set basic) >"$LOG_DIR/provider-basic.log" 2>&1; then
  cat "$LOG_DIR/provider-basic.log" >&2
  fail "Switching back to basic provider failed."
fi
code=$(curl -sS --max-time 10 -o "$LOG_DIR/status-basic-again.json" -w '%{http_code}' "$BASE/api/status" || true)
assert_eq "$code" "200" "/api/status failed after restoring basic provider."
python3 - "$LOG_DIR/status-basic-again.json" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1]))
assert payload.get("auth_required") is True, payload
assert payload.get("auth_providers") == ["basic"], payload
PY
code=$(login_request "$TEST_PASSWORD" "$CURL_TMP/cookies-basic-again.txt" "$LOG_DIR/login-basic-again.json" "$BASE")
assert_eq "$code" "200" "Existing basic password no longer works after restoring basic provider."
secret_after=$(printf '%s\n' "$OIDC_SECRET" | dc exec -T hermes python3 -c \
  'import pathlib,sys; s=sys.stdin.readline().rstrip("\n"); p=pathlib.Path("/opt/data/.env"); print("present" if p.is_file() and s in p.read_text(encoding="utf-8") else "missing")' | tr -d '\r')
assert_eq "$secret_after" "missing" "OIDC secret was not removed when switching back to basic."
if ! (cd "$RUN_DIR" && ./shelfbox doctor) >"$LOG_DIR/cli-doctor-basic-again.log" 2>&1; then
  cat "$LOG_DIR/cli-doctor-basic-again.log" >&2
  fail "shelfbox doctor failed after restoring basic provider."
fi
pass "Basic provider restored, OIDC secret cleared, existing password preserved"

if [ "${SHELFBOX_SMOKE_REMOTE:-0}" = "1" ]; then
  CADDY_HTTP_PORT=$(pick_port)
  CADDY_HTTPS_PORT=$(pick_port)
  while [ "$CADDY_HTTPS_PORT" = "$CADDY_HTTP_PORT" ]; do
    CADDY_HTTPS_PORT=$(pick_port)
  done
  if ! (cd "$RUN_DIR" && ./shelfbox provider set self-hosted \
        --issuer https://idp.example.invalid/realms/hermes --client-id smoke-client) \
        >"$LOG_DIR/provider-remote.log" 2>&1; then
    cat "$LOG_DIR/provider-remote.log" >&2
    fail "Could not configure provider for remote smoke test."
  fi
  if ! (cd "$RUN_DIR" && ./shelfbox remote caddy --domain shelfbox.test --tls internal \
        --http-port "$CADDY_HTTP_PORT" --https-port "$CADDY_HTTPS_PORT") \
        >"$LOG_DIR/remote-caddy.log" 2>&1; then
    cat "$LOG_DIR/remote-caddy.log" >&2
    fail "remote caddy setup failed."
  fi
  code=$(curl -ksS --max-time 10 \
    --resolve "shelfbox.test:$CADDY_HTTPS_PORT:127.0.0.1" \
    -o "$LOG_DIR/caddy-health.json" -w '%{http_code}' \
    "https://shelfbox.test:$CADDY_HTTPS_PORT/api/health" || true)
  assert_eq "$code" "200" "Caddy HTTPS health check failed."
  code=$(curl -ksS --max-time 10 \
    --resolve "shelfbox.test:$CADDY_HTTPS_PORT:127.0.0.1" \
    -o "$LOG_DIR/caddy-status.json" -w '%{http_code}' \
    "https://shelfbox.test:$CADDY_HTTPS_PORT/api/status" || true)
  assert_eq "$code" "200" "Caddy HTTPS status check failed."
  python3 - "$LOG_DIR/caddy-status.json" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1]))
assert payload.get("auth_required") is True, payload
assert payload.get("auth_providers") == ["self-hosted"], payload
PY
  code=$(curl -ksS --max-time 10 \
    --resolve "shelfbox.test:$CADDY_HTTPS_PORT:127.0.0.1" \
    -o /dev/null -w '%{http_code}' \
    "https://shelfbox.test:$CADDY_HTTPS_PORT/api/auth/me" || true)
  assert_eq "$code" "401" "Caddy HTTPS did not reject anonymous /api/auth/me."
  if ! (cd "$RUN_DIR" && ./shelfbox doctor) >"$LOG_DIR/cli-doctor-caddy.log" 2>&1; then
    cat "$LOG_DIR/cli-doctor-caddy.log" >&2
    fail "doctor failed in Caddy mode."
  fi
  grep -Fq '0 failed' "$LOG_DIR/cli-doctor-caddy.log" || fail "doctor reported a failure in Caddy mode."
  assert_eq "$(stat -c '%a' "$RUN_DIR/.shelbox")" "700" ".shelbox directory mode is not 0700."
  assert_eq "$(stat -c '%a' "$RUN_DIR/.shelbox/caddy/Caddyfile")" "600" "Caddyfile mode is not 0600."
  grep -Fq 'reverse_proxy hermes-edge:9120' "$RUN_DIR/.shelbox/caddy/Caddyfile" || fail "Caddyfile does not target the edge-only alias."
  ! grep -Fq 'reverse_proxy hermes:9120' "$RUN_DIR/.shelbox/caddy/Caddyfile" || fail "Caddyfile targets the default-network service name."
  if ! (cd "$RUN_DIR" && ./shelfbox remote local) >"$LOG_DIR/remote-local.log" 2>&1; then
    cat "$LOG_DIR/remote-local.log" >&2
    fail "remote local failed after Caddy smoke test."
  fi
  [ ! -e "$RUN_DIR/.shelbox" ] || fail "Generated remote files remain after remote local."
  if ! (cd "$RUN_DIR" && ./shelfbox provider set basic) >"$LOG_DIR/provider-basic-after-remote.log" 2>&1; then
    cat "$LOG_DIR/provider-basic-after-remote.log" >&2
    fail "Could not restore basic provider after remote smoke test."
  fi
  pass "Optional Caddy internal-TLS remote smoke passed and returned to local mode"
fi

# --- Preflight: occupied port creates no resources ------------------------

prepare_run "$PORT_FAIL_DIR" "$OCCUPIED_PORT"
python3 -m http.server "$OCCUPIED_PORT" --bind 127.0.0.1 >"$LOG_DIR/port-holder.log" 2>&1 &
HTTP_PID=$!
for _attempt in $(seq 1 50); do
  if port_is_in_use "$OCCUPIED_PORT"; then
    break
  fi
  sleep 0.1
done
port_is_in_use "$OCCUPIED_PORT" || fail "Could not start occupied-port test listener."

if (cd "$PORT_FAIL_DIR" && printf '%s\n' "$TEST_PASSWORD" | ./install.sh \
      --webapp-username "$TEST_USER" --webapp-password-stdin) \
      >"$LOG_DIR/install-port-fail.log" 2>&1; then
  fail "Installer succeeded despite an occupied port."
fi
grep -Fq "127.0.0.1:$OCCUPIED_PORT is already in use" "$LOG_DIR/install-port-fail.log" || fail "Occupied-port error was not actionable."
[ ! -e "$PORT_FAIL_DIR/.env" ] || fail "Preflight failure created .env."
PORT_FAIL_PROJECT=$(basename "$PORT_FAIL_DIR")
assert_eq "$(docker ps -aq --filter "label=com.docker.compose.project=$PORT_FAIL_PROJECT")" "" "Preflight failure created a container."
assert_eq "$(docker volume ls -q --filter "label=com.docker.compose.project=$PORT_FAIL_PROJECT")" "" "Preflight failure created a volume."

kill "$HTTP_PID" 2>/dev/null || true
wait "$HTTP_PID" 2>/dev/null || true
HTTP_PID=""
pass "Occupied-port preflight failure exits non-zero and creates no resources"

# --- Preflight: missing compose file --------------------------------------

mkdir -p "$MISSING_DIR"
cp "$PROJECT_ROOT/install.sh" "$MISSING_DIR/install.sh"
chmod +x "$MISSING_DIR/install.sh"
if (cd "$MISSING_DIR" && printf '%s\n' "$TEST_PASSWORD" | ./install.sh \
      --webapp-username "$TEST_USER" --webapp-password-stdin) \
      >"$LOG_DIR/install-missing-file.log" 2>&1; then
  fail "Installer succeeded without compose.yaml."
fi
grep -Fq 'Missing compose.yaml' "$LOG_DIR/install-missing-file.log" || fail "Missing-file error was not actionable."
[ ! -e "$MISSING_DIR/.env" ] || fail "Missing-file preflight failure created .env."
pass "Missing-file preflight failure exits non-zero and creates no resources"

printf '[smoke] All checks passed. Logs: %s\n' "$LOG_DIR"
