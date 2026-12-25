#!/bin/sh
# Starts the built image against a fake dongle and checks that it reads, answers and stops cleanly.
# Usage: packaging/docker/smoke.sh      (needs docker, and python with gateway/requirements.txt installed)
set -eu
cd "$(dirname "$0")/../.."
export COMPOSE_PROJECT_NAME=lux-smoke
C="docker compose -f packaging/docker/compose.yaml"
LOG=$(mktemp)
python gateway/tests/fake_dongle.py 18000 > "$LOG" &
FAKE=$!
finish() { $C logs --tail 30 || true; $C down -v || true; kill $FAKE || true; }
trap finish EXIT
wait_for() {      # wait_for "what" command...
  what=$1; shift
  for _ in $(seq 60); do "$@" && return 0; sleep 1; done
  echo "FAILED: $what"; exit 1
}
wait_for "fake dongle" grep -q port "$LOG"

$C up -d --no-build                          # a new owner: https for the home network and a one-time code in the log
wait_for "https page" sh -c 'curl -fsSk https://127.0.0.1:48891/login > /dev/null'
$C logs | grep -q "one-time code"
$C exec -T lux-local test -s /data/data/setup.code
$C stop
$C run --rm --no-deps -T lux-local sh -c 'cat > /data/config.json' <<'J'
{"dongle_host": "127.0.0.1", "dongle_port": 18000, "dongle_serial": "XX00000000", "inverter_serial": "0000A00000"}
J
$C up -d --no-build
wait_for "dongle session" grep -q open "$LOG"
wait_for "web page" sh -c 'curl -fsS http://127.0.0.1:48890/login > /dev/null'
wait_for "healthy" sh -c "docker inspect -f '{{.State.Health.Status}}' lux-smoke-lux-local-1 | grep -qx healthy"
$C stop
test "$(docker inspect -f '{{.State.ExitCode}}' lux-smoke-lux-local-1)" = 0
$C logs | grep -q "dongle link closed"
wait_for "dongle freed" grep -q closed "$LOG"

$C up -d --no-build --force-recreate         # as after an update: the settings are still there
wait_for "second dongle session" sh -c "test \$(grep -c open '$LOG') = 2"
echo "docker image: all good"
