#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$SCRIPT_DIR"

readonly ENV_EXAMPLE="$SCRIPT_DIR/.env.example"
readonly ENV_FILE="$SCRIPT_DIR/.env"
readonly COMPOSE_FILE="$SCRIPT_DIR/compose.yaml"
readonly VERSION_FILE="$SCRIPT_DIR/VERSION"
readonly DEFAULT_WEBAPP_PORT=9120
readonly MIN_PASSWORD_CHARS=12
readonly MAX_PASSWORD_BYTES=1024
readonly MIN_DOCKER_VERSION="24.0.0"
readonly MIN_COMPOSE_VERSION="2.21.0"
readonly MIN_PYTHON_VERSION="3.10"
readonly START_TIMEOUT=300

WEBAUTH_USERNAME=""
WEBAUTH_PASSWORD_STDIN=0
USERNAME=""
PASSWORD=""
PORT=""
IMAGE=""
TEMP_DIR=""
COMPOSE_STOPPED_BY_INSTALLER=0
CREDENTIALS_SET=0
ENABLED_OK=0
HOST_OK=0
PORT_OK=0
USERNAME_PRESENT=0
USERNAME_B64=""
HASH_OK=0
SECRET_OK=0
USERNAME_VALID=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Deploy or reconcile Shelfbox on this Linux host. On first install the script
asks for a Webapp username and a hidden password (minimum 12 characters).

Options:
  --webapp-username USER     Webapp username for first-run setup (no whitespace).
  --webapp-password-stdin    Read the first-run password from the first line of stdin.
  -V, --version              Show the Shelfbox release version.
  -h, --help                 Show this help.

The non-interactive flags supply first-run credentials only. If credentials are
already configured in the Hermes data volume, the installer preserves them and
does not prompt.

Environment:
  SHELFBOX_TEST_ROOT is only used by tests/smoke.sh.
EOF
}

print_version() {
  [ -f "$VERSION_FILE" ] || die "Missing VERSION file next to install.sh."
  local version
  version=$(tr -d '[:space:]' < "$VERSION_FILE")
  [ -n "$version" ] || die "VERSION file is empty."
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Invalid VERSION file: '$version'. Expected X.Y.Z."
  printf 'Shelfbox %s\n' "$version"
}

version_at_least() {
  local have=${1#v} need=${2#v}
  local IFS=.
  local -a h n
  read -r -a h <<<"${have%%[-+]*}"
  read -r -a n <<<"${need%%[-+]*}"
  local i hi ni
  for i in 0 1 2; do
    hi=${h[i]:-0}
    ni=${n[i]:-0}
    [[ "$hi" =~ ^[0-9]+$ ]] || return 1
    [[ "$ni" =~ ^[0-9]+$ ]] || return 1
    hi=$((10#$hi))
    ni=$((10#$ni))
    if ((hi > ni)); then
      return 0
    fi
    if ((hi < ni)); then
      return 1
    fi
  done
  return 0
}

info() {
  printf '[shelfbox] %s\n' "$*"
}

warn() {
  printf '[shelfbox] Warning: %s\n' "$*" >&2
}

die() {
  printf '[shelfbox] Error: %s\n' "$*" >&2
  exit 1
}

cleanup() {
  local rc=$?
  trap - EXIT
  if [ -n "$TEMP_DIR" ] && [ -d "$TEMP_DIR" ]; then
    rm -rf -- "$TEMP_DIR" || true
  fi
  if [ "$rc" -ne 0 ] && [ "$COMPOSE_STOPPED_BY_INSTALLER" -eq 1 ]; then
    printf '[shelfbox] Installation failed; restarting previously running Hermes service.\n' >&2
    docker compose start hermes >/dev/null 2>&1 || true
  fi
  exit "$rc"
}
trap cleanup EXIT

validate_username() {
  local value=$1
  [ -n "$value" ] || return 1
  [[ ! "$value" =~ [[:space:]] ]] || return 1
  return 0
}

validate_password() {
  local value=$1 bytes
  [ -n "$value" ] || return 1
  [ "${#value}" -ge "$MIN_PASSWORD_CHARS" ] || return 1
  if [[ "$value" =~ [[:cntrl:]] ]]; then
    return 1
  fi
  bytes=$(LC_ALL=C printf '%s' "$value" | wc -c | tr -d '[:space:]')
  [ "$bytes" -le "$MAX_PASSWORD_BYTES" ] || return 1
  return 0
}

json_escape() {
  local value=$1
  value=${value//\\/\\\\}
  value=${value//\"/\\\"}
  printf '%s' "$value"
}

env_value() {
  local file=$1 key=$2
  [ -f "$file" ] || return 0
  awk -v key="$key" '
    {
      line = $0
      sub(/^[[:space:]]+/, "", line)
      if (line ~ /^#/ || index(line, "=") == 0) next
      if (line ~ /^export[[:space:]]+/) {
        sub(/^export[[:space:]]+/, "", line)
      }
      if (line ~ "^" key "[[:space:]]*=") {
        sub("^" key "[[:space:]]*=", "", line)
        sub(/^[[:space:]]+/, "", line)
        sub(/[[:space:]]+$/, "", line)
        if ((line ~ /^".*"$/) || (line ~ /^\047.*\047$/)) {
          line = substr(line, 2, length(line) - 2)
        }
        value = line
        found = 1
      }
    }
    END { if (found) print value }
  ' "$file" | tail -n 1
}

effective_port() {
  local value=""
  if [ -n "${HERMES_WEBAPP_PORT:-}" ]; then
    value=$HERMES_WEBAPP_PORT
  elif [ -f "$ENV_FILE" ]; then
    value=$(env_value "$ENV_FILE" HERMES_WEBAPP_PORT)
  fi
  if [ -z "$value" ] && [ -f "$ENV_EXAMPLE" ]; then
    value=$(env_value "$ENV_EXAMPLE" HERMES_WEBAPP_PORT)
  fi
  printf '%s' "${value:-$DEFAULT_WEBAPP_PORT}"
}

validate_port() {
  local value=$1 number
  case "$value" in
    ''|*[!0-9]*) die "HERMES_WEBAPP_PORT must be a number from 1 to 65535 (got '$value')." ;;
  esac
  [ "${#value}" -le 5 ] || die "HERMES_WEBAPP_PORT must be a number from 1 to 65535 (got '$value')."
  number=$((10#$value))
  if [ "$number" -lt 1 ] || [ "$number" -gt 65535 ]; then
    die "HERMES_WEBAPP_PORT must be a number from 1 to 65535 (got '$value')."
  fi
  PORT=$number
}

port_is_in_use() {
  local port=$1
  (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null
}

compose_service_active() {
  local cid status
  cid=$(docker compose ps -q hermes 2>/dev/null | head -n 1 || true)
  [ -n "$cid" ] || return 1
  status=$(docker inspect --format '{{.State.Status}}' "$cid" 2>/dev/null || true)
  case "$status" in
    running|restarting) return 0 ;;
    *) return 1 ;;
  esac
}

preflight() {
  [ "$(uname -s)" = "Linux" ] || die "Shelfbox supports Linux only."
  case "$(uname -m)" in
    x86_64|amd64|aarch64|arm64) ;;
    *) die "Unsupported CPU architecture '$(uname -m)'. Supported: amd64 and arm64." ;;
  esac
  command -v docker >/dev/null 2>&1 || die "Docker CLI not found. Install Docker Engine $MIN_DOCKER_VERSION or newer with the Compose plugin."
  command -v curl >/dev/null 2>&1 || die "curl not found. Install curl."
  command -v python3 >/dev/null 2>&1 || die "python3 not found. Shelfbox requires Python $MIN_PYTHON_VERSION or newer."
  local tool
  for tool in awk base64 gzip mktemp sed tar tr wc; do
    command -v "$tool" >/dev/null 2>&1 || die "Required host tool '$tool' not found."
  done
  if ! python3 -c 'import sys; required = tuple(int(part) for part in sys.argv[1].split(".")); raise SystemExit(0 if sys.version_info[:2] >= required else 1)' "$MIN_PYTHON_VERSION" >/dev/null 2>&1; then
    die "Python $MIN_PYTHON_VERSION or newer is required (found $(python3 --version 2>&1 || printf 'unknown'))."
  fi
  [ -f "$COMPOSE_FILE" ] || die "Missing compose.yaml next to install.sh."
  [ -f "$ENV_EXAMPLE" ] || die "Missing .env.example next to install.sh."
  [ -f "$VERSION_FILE" ] || die "Missing VERSION file next to install.sh."
  local version
  version=$(tr -d '[:space:]' < "$VERSION_FILE")
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Invalid VERSION file: '$version'. Expected X.Y.Z."
  if [ -e "$ENV_FILE" ]; then
    [ -f "$ENV_FILE" ] || die ".env exists but is not a regular file."
    [ -r "$ENV_FILE" ] || die "Cannot read .env at $ENV_FILE. Fix permissions or restore a readable .env."
  fi
  if [ -f "$ENV_FILE" ]; then
    local compose_files file state_version
    state_version=$(env_value "$ENV_FILE" SHELBOX_STATE_VERSION || true)
    if [ -n "$state_version" ] && [ "$state_version" != "1" ]; then
      if [[ "$state_version" =~ ^[1-9][0-9]*$ ]]; then
        die "Unsupported SHELBOX_STATE_VERSION '$state_version' in .env. This Shelfbox release supports deployment state version 1; upgrade Shelfbox or restore a compatible .env."
      fi
      die "Invalid SHELBOX_STATE_VERSION '$state_version' in .env. This Shelfbox release supports deployment state version 1; restore a compatible .env or remove the key."
    fi
    compose_files=$(env_value "$ENV_FILE" COMPOSE_FILE || true)
    if [ -n "$compose_files" ]; then
      IFS=':' read -r -a compose_files_list <<<"$compose_files"
      for file in "${compose_files_list[@]}"; do
        [ -n "$file" ] || continue
        [ -f "$file" ] || [ -f "$SCRIPT_DIR/$file" ] || die "Missing compose file '$file' referenced by COMPOSE_FILE in .env."
      done
    fi
  fi
  docker info >/dev/null 2>&1 || die "Cannot connect to Docker daemon. Start Docker and ensure this user can run 'docker' (add the user to the docker group, then sign in again)."
  local engine_version compose_binary_version
  engine_version=$(docker version --format '{{.Server.Version}}' 2>/dev/null || true)
  if [ -z "$engine_version" ]; then
    die "Could not determine Docker Engine version. Ensure Docker Engine $MIN_DOCKER_VERSION or newer is installed and reachable."
  fi
  if ! version_at_least "$engine_version" "$MIN_DOCKER_VERSION"; then
    die "Docker Engine $engine_version is older than required $MIN_DOCKER_VERSION or newer. Upgrade Docker Engine before installing Shelfbox."
  fi
  docker compose version >/dev/null 2>&1 || die "Docker Compose plugin not found. Install the Docker Compose v$MIN_COMPOSE_VERSION+ plugin for 'docker compose'."
  compose_binary_version=$(docker compose version --short 2>/dev/null || true)
  if [ -z "$compose_binary_version" ]; then
    die "Could not determine Docker Compose version. Ensure Docker Compose v$MIN_COMPOSE_VERSION or newer is installed."
  fi
  if ! version_at_least "$compose_binary_version" "$MIN_COMPOSE_VERSION"; then
    die "Docker Compose $compose_binary_version is older than required v$MIN_COMPOSE_VERSION or newer. Upgrade the Docker Compose plugin."
  fi
}

show_diagnostics() {
  printf '\n--- docker compose ps ---\n' >&2
  docker compose ps >&2 || true
  printf '\n--- recent Hermes logs ---\n' >&2
  docker compose logs --tail=80 hermes >&2 || true
}

inspect_state() {
  local run_log="$TEMP_DIR/inspect.log"
  local state_line field

  if ! docker compose -f "$COMPOSE_FILE" run --rm --no-deps -T hermes sh -c '
      set -u
      mkdir -p /opt/data/logs
      chown hermes:hermes /opt/data/logs
      chmod 700 /opt/data/logs
      chmod 600 /opt/data/config.yaml /opt/data/.env 2>/dev/null || true
      get_raw() { hermes config get "$1" --raw 2>/dev/null | tail -n 1 || true; }
      get_json() { hermes config get "$1" --json 2>/dev/null | tail -n 1 || true; }
      enabled=$(get_json webapp.enabled)
      host=$(get_json webapp.host)
      port=$(get_json webapp.port)
      username=$(get_raw dashboard.basic_auth.username)
      hash=$(get_raw dashboard.basic_auth.password_hash)
      secret=$(get_raw dashboard.basic_auth.secret)
      case "$enabled" in true) enabled=1 ;; *) enabled=0 ;; esac
      case "$host" in \"0.0.0.0\") host=1 ;; *) host=0 ;; esac
      case "$port" in 9120) port=1 ;; *) port=0 ;; esac
      if [ -n "$username" ]; then username_present=1; else username_present=0; fi
      case "$hash" in scrypt\$*) hash_ok=1 ;; *) hash_ok=0 ;; esac
      if [ "${#secret}" -ge 16 ]; then secret_ok=1; else secret_ok=0; fi
      username_b64=$(printf "%s" "$username" | base64 | tr -d "\r\n")
      printf "SHELFBOX_STATE enabled=%s host=%s port=%s username_present=%s username_b64=%s hash=%s secret=%s\n" \
        "$enabled" "$host" "$port" "$username_present" "$username_b64" "$hash_ok" "$secret_ok"
    ' >"$run_log" 2>&1; then
    tail -n 80 "$run_log" >&2 || true
    die "Failed to inspect Hermes configuration in the data volume."
  fi

  state_line=$(grep '^SHELFBOX_STATE ' "$run_log" | tail -n 1 || true)
  if [ -z "$state_line" ]; then
    tail -n 80 "$run_log" >&2 || true
    die "Could not read Hermes configuration state from the data volume."
  fi

  for field in $state_line; do
    case "$field" in
      enabled=*) ENABLED_OK=${field#*=} ;;
      host=*) HOST_OK=${field#*=} ;;
      port=*) PORT_OK=${field#*=} ;;
      username_present=*) USERNAME_PRESENT=${field#*=} ;;
      username_b64=*) USERNAME_B64=${field#*=} ;;
      hash=*) HASH_OK=${field#*=} ;;
      secret=*) SECRET_OK=${field#*=} ;;
    esac
  done

  USERNAME=""
  if [ "$USERNAME_PRESENT" = "1" ] && [ -n "$USERNAME_B64" ]; then
    USERNAME=$(printf '%s' "$USERNAME_B64" | base64 -d 2>/dev/null || true)
  fi
  if [ "$USERNAME_PRESENT" = "1" ] && validate_username "$USERNAME"; then
    USERNAME_VALID=1
  else
    USERNAME_VALID=0
  fi
}

obtain_username() {
  local default_user input
  if [ -n "$WEBAUTH_USERNAME" ]; then
    USERNAME=$WEBAUTH_USERNAME
    return 0
  fi

  if [ "$USERNAME_VALID" = "1" ]; then
    default_user=$USERNAME
  else
    default_user="admin"
  fi

  if [ "$WEBAUTH_PASSWORD_STDIN" -eq 1 ]; then
    if [ "$USERNAME_VALID" = "1" ]; then
      USERNAME=$default_user
      return 0
    fi
    die "--webapp-username is required with --webapp-password-stdin on first install."
  fi

  if [ ! -t 0 ]; then
    if [ "$USERNAME_VALID" = "1" ]; then
      USERNAME=$default_user
      return 0
    fi
    die "No terminal available for Webapp username. Pass --webapp-username and --webapp-password-stdin."
  fi

  printf 'Webapp username [%s]: ' "$default_user" >&2
  if ! IFS= read -r input; then
    die "Cancelled."
  fi
  USERNAME=${input:-$default_user}
  if ! validate_username "$USERNAME"; then
    die "Webapp username must be non-empty and contain no whitespace."
  fi
}

obtain_password() {
  local confirm
  if [ "$WEBAUTH_PASSWORD_STDIN" -eq 1 ]; then
    if ! validate_password "$PASSWORD"; then
      die "Webapp password must be 12-1024 characters (at most 1024 bytes) and contain no control characters."
    fi
    return 0
  fi

  if [ ! -t 0 ] || [ ! -t 1 ]; then
    die "No terminal available for Webapp password. Pass --webapp-password-stdin with the password on stdin."
  fi

  printf 'Webapp password (min %s characters): ' "$MIN_PASSWORD_CHARS" >&2
  if ! IFS= read -r -s PASSWORD; then
    printf '\n' >&2
    die "Cancelled."
  fi
  printf '\n' >&2

  printf 'Confirm password: ' >&2
  if ! IFS= read -r -s confirm; then
    printf '\n' >&2
    die "Cancelled."
  fi
  printf '\n' >&2

  if [ "$PASSWORD" != "$confirm" ]; then
    die "Passwords do not match."
  fi
  unset confirm

  if ! validate_password "$PASSWORD"; then
    die "Webapp password must be 12-1024 characters (at most 1024 bytes) and contain no control characters."
  fi
}

run_bootstrap_with_credentials() {
  local preserve_secret=$1
  info "Saving Webapp authentication configuration in the Hermes data volume."
  if ! printf '%s\n' "$PASSWORD" | docker compose -f "$COMPOSE_FILE" run --rm --no-deps -T hermes sh -c '
      set -eu
      hermes config set webapp.enabled true >/dev/null
      hermes config set webapp.host 0.0.0.0 >/dev/null
      hermes config set webapp.port 9120 >/dev/null
      if [ "$2" != "1" ]; then
        hermes config unset dashboard.basic_auth.secret >/dev/null 2>&1 || true
      fi
      hermes webapp password --username="$1" --password-stdin
      chmod 600 /opt/data/config.yaml /opt/data/.env 2>/dev/null || true
    ' shelfbox "$USERNAME" "$preserve_secret"; then
    die "Failed to store Webapp credentials in the Hermes data volume."
  fi
  CREDENTIALS_SET=1
}

run_bootstrap_config_only() {
  info "Updating Webapp configuration in the Hermes data volume."
  if ! docker compose -f "$COMPOSE_FILE" run --rm --no-deps -T hermes sh -c '
      set -eu
      hermes config set webapp.enabled true >/dev/null
      hermes config set webapp.host 0.0.0.0 >/dev/null
      hermes config set webapp.port 9120 >/dev/null
      chmod 600 /opt/data/config.yaml /opt/data/.env 2>/dev/null || true
    ' </dev/null; then
    die "Failed to update Webapp configuration in the Hermes data volume."
  fi
}

start_service() {
  if ! docker compose up -d; then
    die "Failed to start Hermes with Docker Compose."
  fi
  COMPOSE_STOPPED_BY_INSTALLER=0

  local cid health deadline=$((SECONDS + START_TIMEOUT))
  cid=$(docker compose ps -q hermes | head -n 1 || true)
  if [ -z "$cid" ]; then
    show_diagnostics
    die "Hermes container was not created."
  fi

  info "Waiting for Hermes Webapp to become healthy (timeout: ${START_TIMEOUT}s)."
  while :; do
    health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2>/dev/null || true)
    case "$health" in
      healthy)
        return 0
        ;;
      exited|dead|unhealthy)
        show_diagnostics
        die "Hermes container became ${health} before becoming healthy."
        ;;
      running)
        if curl -fsS --max-time 2 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
          return 0
        fi
        ;;
    esac
    if [ "$SECONDS" -ge "$deadline" ]; then
      show_diagnostics
      die "Timed out waiting for Hermes Webapp after ${START_TIMEOUT}s."
    fi
    sleep 2
  done
}

fetch_code() {
  local url=$1 output=$2
  shift 2
  curl -sS --max-time 10 -o "$output" -w '%{http_code}' "$@" "$url" 2>/dev/null || true
}

verify_login() {
  local base=$1
  local jar="$TEMP_DIR/cookies.txt"
  local payload code

  payload=$(printf '{"provider":"basic","username":"%s","password":"%s"}' \
    "$(json_escape "$USERNAME")" "$(json_escape "$PASSWORD")")
  code=$(printf '%s' "$payload" | fetch_code "$base/auth/password-login" "$TEMP_DIR/login.json" \
    -H 'Content-Type: application/json' --data-binary @- -c "$jar")
  unset payload
  [ "$code" = "200" ] || die "Webapp login failed with the configured credentials (HTTP ${code:-000})."

  code=$(fetch_code "$base/api/auth/me" "$TEMP_DIR/me.json" -b "$jar")
  [ "$code" = "200" ] || die "Authenticated Webapp session check failed (HTTP ${code:-000})."
}

verify_deployment() {
  local base="http://127.0.0.1:${PORT}"
  local output code payload expected_provider basic_active

  output="$TEMP_DIR/health.json"
  code=$(fetch_code "$base/api/health" "$output")
  [ "$code" = "200" ] || die "Health check failed at $base/api/health (HTTP ${code:-000})."
  grep -Eq '"ok"[[:space:]]*:[[:space:]]*true' "$output" || die "Unexpected response from /api/health."

  output="$TEMP_DIR/status.json"
  code=$(fetch_code "$base/api/status" "$output")
  [ "$code" = "200" ] || die "Status check failed at $base/api/status (HTTP ${code:-000})."
  grep -Eq '"auth_required"[[:space:]]*:[[:space:]]*true' "$output" || die "Webapp auth gate is not active."
  grep -Eq '"auth_providers"[[:space:]]*:[[:space:]]*\[[^]]*"' "$output" || die "Webapp has no auth provider registered."

  expected_provider=$(env_value "$ENV_FILE" SHELBOX_PROVIDER || true)
  expected_provider=${expected_provider:-basic}
  grep -Eq "\"auth_providers\"[[:space:]]*:[[:space:]]*\\[[^]]*\"${expected_provider}\"" "$output" || die "Webapp provider '${expected_provider}' is not registered."

  output="$TEMP_DIR/unauth.json"
  code=$(fetch_code "$base/api/auth/me" "$output")
  [ "$code" = "401" ] || die "Expected unauthenticated /api/auth/me to return 401, got HTTP ${code:-000}."

  basic_active=0
  if grep -Eq '"auth_providers"[[:space:]]*:[[:space:]]*\[[^]]*"basic"' "$TEMP_DIR/status.json"; then
    basic_active=1
  fi
  if [ "$basic_active" -eq 1 ]; then
    payload=$(printf '{"provider":"basic","username":"%s","password":"wrong-password-for-check"}' \
      "$(json_escape "$USERNAME")")
    output="$TEMP_DIR/bad-login.json"
    code=$(printf '%s' "$payload" | fetch_code "$base/auth/password-login" "$output" \
      -H 'Content-Type: application/json' --data-binary @-)
    unset payload
    [ "$code" = "401" ] || die "Expected wrong Webapp password to return 401, got HTTP ${code:-000}."
  fi

  if [ "$CREDENTIALS_SET" -eq 1 ]; then
    verify_login "$base"
  fi
}

# --- Parse arguments -------------------------------------------------------

while [ "$#" -gt 0 ]; do
  case "$1" in
    --webapp-username)
      [ "$#" -ge 2 ] || die "--webapp-username requires a value."
      WEBAUTH_USERNAME=$2
      shift 2
      ;;
    --webapp-username=*)
      WEBAUTH_USERNAME=${1#*=}
      shift
      ;;
    --webapp-password-stdin)
      WEBAUTH_PASSWORD_STDIN=1
      shift
      ;;
    -V|--version)
      print_version
      exit 0
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "Unknown argument '$1'. Run ./install.sh --help."
      ;;
  esac
done

if [ -n "$WEBAUTH_USERNAME" ] && ! validate_username "$WEBAUTH_USERNAME"; then
  die "--webapp-username must be non-empty and contain no whitespace."
fi

# --- Preflight -------------------------------------------------------------

preflight

PORT=$(effective_port)
validate_port "$PORT"

if port_is_in_use "$PORT"; then
  if compose_service_active; then
    info "Loopback port 127.0.0.1:$PORT is used by the current Shelfbox service; it will be restarted."
  else
    die "Loopback port 127.0.0.1:$PORT is already in use. Set HERMES_WEBAPP_PORT in .env to a free port and rerun."
  fi
fi

if [ "$WEBAUTH_PASSWORD_STDIN" -eq 1 ]; then
  IFS= read -r PASSWORD || true
  if ! validate_password "$PASSWORD"; then
    die "Webapp password must be 12-1024 characters (at most 1024 bytes) and contain no control characters."
  fi
fi

# --- Prepare configuration and image --------------------------------------

if [ ! -e "$ENV_FILE" ]; then
  cp -- "$ENV_EXAMPLE" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  info "Created .env from .env.example (mode 0600)."
else
  [ -f "$ENV_FILE" ] || die ".env exists but is not a regular file."
  chmod 600 "$ENV_FILE" 2>/dev/null || true
fi

TEMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/shelfbox.XXXXXX")

IMAGE_OUTPUT=$(docker compose -f "$COMPOSE_FILE" config --images) || die "Could not read Docker Compose configuration."
IMAGE=$(printf '%s\n' "$IMAGE_OUTPUT" | sed '/^[[:space:]]*$/d' | head -n 1)
[ -n "$IMAGE" ] || die "Could not determine the Hermes image from compose.yaml."

info "Pulling Hermes image: $IMAGE"
if ! docker compose -f "$COMPOSE_FILE" pull hermes; then
  die "Failed to pull $IMAGE. Check network access and HERMES_IMAGE in .env."
fi

# --- Stop existing service before touching the data volume ----------------

existing_cid=$(docker compose ps -q hermes 2>/dev/null | head -n 1 || true)
if [ -n "$existing_cid" ]; then
  existing_status=$(docker inspect --format '{{.State.Status}}' "$existing_cid" 2>/dev/null || true)
  case "$existing_status" in
    running|restarting)
      info "Stopping running Hermes service before configuration check."
      if ! docker compose stop hermes >/dev/null; then
        die "Failed to stop the existing Hermes service."
      fi
      COMPOSE_STOPPED_BY_INSTALLER=1
      ;;
  esac
fi

# --- Inspect and reconcile Hermes volume state ----------------------------

inspect_state

CREDS_COMPLETE=0
if [ "$USERNAME_VALID" = "1" ] && [ "$HASH_OK" = "1" ] && [ "$SECRET_OK" = "1" ]; then
  CREDS_COMPLETE=1
fi
CONFIG_COMPLETE=0
if [ "$ENABLED_OK" = "1" ] && [ "$HOST_OK" = "1" ] && [ "$PORT_OK" = "1" ]; then
  CONFIG_COMPLETE=1
fi

if [ "$CREDS_COMPLETE" -eq 1 ] && [ "$CONFIG_COMPLETE" -eq 1 ]; then
  info "Existing Hermes Webapp configuration and credentials found; preserving them."
elif [ "$CREDS_COMPLETE" -eq 0 ]; then
  info "Webapp credentials are not configured; setting them up."
  obtain_username
  obtain_password
  run_bootstrap_with_credentials "$SECRET_OK"
else
  run_bootstrap_config_only
fi

# --- Start and verify -----------------------------------------------------

start_service
verify_deployment

printf '\nShelfbox is ready.\n'
printf '  URL:      http://127.0.0.1:%s\n' "$PORT"
printf '  Username: %s\n\n' "$USERNAME"
printf 'Next steps:\n'
printf '  1. Open the URL and sign in with your Webapp credentials.\n'
printf '  2. Configure a model provider and model in the Webapp.\n\n'
printf 'Lifecycle commands (run from %s):\n' "$SCRIPT_DIR"
printf '  docker compose logs -f hermes\n'
printf '  docker compose stop hermes\n'
printf '  docker compose start hermes\n'
printf '  docker compose down\n'
printf '  docker compose down -v   # destructive: deletes Hermes data and credentials\n'
