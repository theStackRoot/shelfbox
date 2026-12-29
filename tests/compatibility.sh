#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 1 ]; then
  printf 'Usage: %s <digest-pinned-hermes-image-ref> [...]\n' "$0" >&2
  exit 2
fi

declare -a VOLUMES=()
REF=""

cleanup() {
  local volume
  for volume in "${VOLUMES[@]}"; do
    docker volume rm "$volume" >/dev/null 2>&1 || true
  done
}
trap cleanup EXIT

fail() {
  printf '[compatibility] FAIL: %s\n' "$*" >&2
  exit 1
}

run_hermes() {
  docker run --rm --init --network none -i \
    --entrypoint /opt/hermes/docker/main-wrapper.sh \
    -v "$CURRENT_VOLUME:/opt/data" \
    "$REF" "$@"
}

run_checked() {
  local description=$1
  shift
  local output
  if ! output=$(run_hermes "$@" 2>&1); then
    printf '%s\n' "$output" >&2
    fail "$description failed on $REF"
  fi
  printf '%s' "$output"
}

for REF in "$@"; do
  CURRENT_VOLUME="shelfbox-compat-$$-$RANDOM"
  VOLUMES+=("$CURRENT_VOLUME")
  docker volume create "$CURRENT_VOLUME" >/dev/null

  printf '[compatibility] Checking %s\n' "$REF"

  version_output=$(run_checked "hermes --version" hermes --version)
  grep -q 'Hermes Agent' <<<"$version_output" || fail "hermes --version output is unexpected"

  webapp_help=$(run_checked "hermes webapp --help" hermes webapp --help)
  grep -q 'register,password' <<<"$webapp_help" || fail "hermes webapp does not expose register/password"
  password_help=$(run_checked "hermes webapp password --help" hermes webapp password --help)
  grep -q -- '--password-stdin' <<<"$password_help" || fail "hermes webapp password lacks --password-stdin"
  register_help=$(run_checked "hermes webapp register --help" hermes webapp register --help)
  grep -q -- '--public-url' <<<"$register_help" || fail "hermes webapp register lacks --public-url"

  for action in get set unset; do
    config_help=$(run_checked "hermes config $action --help" hermes config "$action" --help)
    grep -q 'usage: hermes config' <<<"$config_help" || fail "hermes config $action is unavailable"
  done

  run_checked "hermes config set webapp.enabled true" hermes config set webapp.enabled true >/dev/null
  enabled=$(run_checked "hermes config get webapp.enabled" hermes config get webapp.enabled --json)
  [ "$enabled" = "true" ] || fail "hermes config get did not return the written value"

  password="Shelfbox-Compat-Password-9f3a7c!"
  if ! password_output=$(printf '%s\n' "$password" | run_hermes \
      hermes webapp password --username compat --password-stdin 2>&1); then
    printf '%s\n' "$password_output" >&2
    fail "hermes webapp password failed on $REF"
  fi
  if [[ "$password_output" == *"$password"* ]]; then
    fail "hermes webapp password echoed the password"
  fi
  username=$(run_checked "read configured username" hermes config get dashboard.basic_auth.username --raw)
  [ "$username" = "compat" ] || fail "hermes webapp password did not set the username"
  password_hash=$(run_checked "read password hash" hermes config get dashboard.basic_auth.password_hash --raw)
  [[ "$password_hash" == scrypt\$* ]] || fail "hermes webapp password did not store a scrypt hash"
  [ "$password_hash" != "$password" ] || fail "password was stored in plaintext"
  run_checked "read signing secret" hermes config get dashboard.basic_auth.secret --raw >/dev/null

  run_checked "hermes config unset webapp.enabled" hermes config unset webapp.enabled >/dev/null
  disabled=$(run_checked "hermes config get after unset" hermes config get webapp.enabled --json)
  [ "$disabled" = "false" ] || fail "hermes config unset did not remove the value"

  # Full registration needs an authenticated Nous Portal login. Offline, verify
  # the public command and flag contract plus the fail-closed unauthenticated path.
  set +e
  register_output=$(run_hermes hermes webapp register --public-url https://hermes.example.com 2>&1)
  register_rc=$?
  set -e
  [ "$register_rc" -ne 0 ] || fail "hermes webapp register succeeded without a Nous Portal login"
  grep -Eqi 'not logged into Nous Portal|hermes auth add nous|hermes setup' <<<"$register_output" || fail "hermes webapp register did not report the missing Nous Portal login"
  disabled=$(run_checked "hermes config get after failed register" hermes config get webapp.enabled --json)
  [ "$disabled" = "false" ] || fail "failed hermes webapp register changed webapp.enabled"

  set +e
  status_output=$(run_hermes hermes webapp --status 2>&1)
  status_rc=$?
  set -e
  [ "$status_rc" -ne 0 ] || fail "hermes webapp --status unexpectedly succeeded while Webapp was off"
  grep -Eqi 'webapp|gateway' <<<"$status_output" || fail "hermes webapp --status lacked a useful status message"

  docker volume rm "$CURRENT_VOLUME" >/dev/null
  printf '[compatibility] PASS: %s\n' "$REF"
done
