#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
readonly SCRIPT_DIR
readonly ENV_EXAMPLE="$SCRIPT_DIR/.env.example"
readonly ENV_FILE="$SCRIPT_DIR/.env"
readonly COMPOSE_FILE="$SCRIPT_DIR/compose.yaml"
readonly VERSION_FILE="$SCRIPT_DIR/VERSION"
readonly MIN_DOCKER_VERSION="24.0.0"
readonly MIN_COMPOSE_VERSION="2.21.0"
readonly MIN_PYTHON_VERSION="3.10"

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Deploy or reconcile Shelfbox on this Linux or macOS host with Docker (Docker
Desktop on macOS). The installer performs host preflight checks and delegates
installation and reconciliation to the Shelfbox Python CLI. On first install it
asks for a Webapp username and a hidden password (minimum 12 characters).
Terminal setup is the default.

Options:
  --webapp-username USER     Webapp username for first-run setup (no whitespace).
  --webapp-password-stdin    Read the first-run password from the first line of stdin.
  --browser                  Use an optional one-time loopback browser handoff
                             for first-run credentials instead of terminal prompts.
  --browser-timeout SECONDS  Browser handoff timeout (default: 300).
  -V, --version              Show the Shelfbox release version.
  -h, --help                 Show this help.

The non-interactive flags supply first-run credentials only. If credentials are
already configured in the Hermes data volume, the installer preserves them and
does not prompt.
EOF
}

die() {
  printf '[shelfbox] Error: %s\n' "$*" >&2
  exit 1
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

preflight() {
  case "$(uname -s)" in
    Linux) ;;
    Darwin)
      local path_dir
      for path_dir in /Applications/Docker.app/Contents/Resources/bin /opt/homebrew/bin /usr/local/bin; do
        if [ -d "$path_dir" ]; then
          PATH="${path_dir}:${PATH}"
        fi
      done
      export PATH
      ;;
    *) die "Shelfbox supports Linux and macOS with Docker Desktop only." ;;
  esac
  case "$(uname -m)" in
    x86_64|amd64|aarch64|arm64) ;;
    *) die "Unsupported CPU architecture '$(uname -m)'. Supported: amd64 and arm64." ;;
  esac
  command -v docker >/dev/null 2>&1 || die "Docker CLI not found. Install Docker Engine $MIN_DOCKER_VERSION or newer with the Compose plugin (Docker Desktop on macOS)."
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
      for file in ${compose_files_list[@]+"${compose_files_list[@]}"}; do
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
  [ -f "$SCRIPT_DIR/shelfbox" ] || die "Missing shelfbox CLI next to install.sh."
}

validate_username_arg() {
  local value=$1
  [ -n "$value" ] || die "--webapp-username must be non-empty and contain no whitespace."
  [[ ! "$value" =~ [[:space:]] ]] || die "--webapp-username must be non-empty and contain no whitespace."
}

# --- Parse arguments -------------------------------------------------------

declare -a INSTALL_ARGS=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --webapp-username)
      [ "$#" -ge 2 ] || die "--webapp-username requires a value."
      validate_username_arg "$2"
      INSTALL_ARGS+=("$1" "$2")
      shift 2
      ;;
    --webapp-username=*)
      validate_username_arg "${1#*=}"
      INSTALL_ARGS+=("$1")
      shift
      ;;
    --webapp-password-stdin)
      INSTALL_ARGS+=("$1")
      shift
      ;;
    --browser|--browser-handoff)
      INSTALL_ARGS+=("$1")
      shift
      ;;
    --browser-timeout)
      [ "$#" -ge 2 ] || die "--browser-timeout requires a value."
      INSTALL_ARGS+=("$1" "$2")
      shift 2
      ;;
    --browser-timeout=*)
      INSTALL_ARGS+=("$1")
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

preflight

# --- Delegate installation and reconciliation ------------------------------

cd "$SCRIPT_DIR"
if [ -x "$SCRIPT_DIR/shelfbox" ]; then
  exec "$SCRIPT_DIR/shelfbox" install ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"}
fi
exec python3 "$SCRIPT_DIR/shelfbox" install ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"}
