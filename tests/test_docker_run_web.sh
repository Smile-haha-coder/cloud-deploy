#!/usr/bin/env bash
# Offline CLI regression: replace the host path, daemon and clock before sourcing.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
sed 's|^DATA_ROOT=.*|DATA_ROOT="$root/data"|' docker_run_web.sh > "$root/run"
export CDP_MYSQL_DSN=mock
flock() { :; }
sleep() { SECONDS=$((SECONDS + 21)); }
docker() {
  echo "$*" >> "$root/events"
  case "$1" in
    info|network|pull) return 0 ;;
    image) echo web ;;
    container) [[ -f "$root/$3" ]] ;;
    inspect)
      [[ -f "$root/$4" ]] || return 1
      if [[ "$3" == *Labels* ]]; then
        cat "$root/$4"
      elif [[ -f "$root/$4.off" || "$4" == "${FAIL_SLOT:-}" ]]; then echo exited
      else echo running; fi ;;
    run)
      if [[ "$4" == cloud-deploy-edge ]]; then
        [[ -z "${FAIL_EDGE:-}" ]] || return 1
        echo edge > "$root/$4"
      else echo slot > "$root/$4"; fi ;;
    exec)
      if [[ "$3" == wget ]]; then
        echo "  X-CDP-Slot: $(awk 'NR==1{print $3}' "$root/data/routes/default.conf")"
      elif [[ "$3" == nginx && "$4" == -s && -n "${FAIL_RELOAD:-}" ]] &&
           grep -q '^# active cloud-deploy-green' "$root/data/routes/default.conf"; then return 1; fi ;;
    stop) touch "$root/$4.off" ;;
    start) rm -f "$root/$2.off" ;;
    rename) mv "$root/$2" "$root/$3" ;;
    rm) local name="${!#}"; rm -f "$root/$name" "$root/$name.off" ;;
    *) echo "unexpected: $*" >&2; return 1 ;;
  esac
}
deploy() (
  trap - EXIT
  set -e
  source "$root/run" --version v1 "$@"
)
expect_failure() {
  set +e
  deploy "$@"
  local result=$?
  set -e
  [[ $result -ne 0 ]]
}
echo legacy > "$root/cloud-deploy"
expect_failure --rolling
! grep -q '^stop ' "$root/events" || exit 1
FAIL_EDGE=1 expect_failure --migrate-rolling
[[ ! -f "$root/cloud-deploy.off" && ! -f "$root/cloud-deploy-blue" ]]
deploy --migrate-rolling --drain-seconds 1
FAIL_SLOT=cloud-deploy-green expect_failure --rolling
[[ ! -f "$root/cloud-deploy-blue.off" && ! -f "$root/cloud-deploy-green" ]]
FAIL_RELOAD=1 expect_failure --rolling
grep -q '^# active cloud-deploy-blue' "$root/data/routes/default.conf"
[[ ! -f "$root/cloud-deploy-blue.off" && ! -f "$root/cloud-deploy-green" ]]
deploy --rolling --drain-seconds 1
[[ -f "$root/cloud-deploy-blue.off" && -f "$root/cloud-deploy-green" ]]
deploy
[[ -f "$root/cloud-deploy-green.off" && -f "$root/cloud-deploy-blue" ]]
echo 'rolling CLI tests passed'

