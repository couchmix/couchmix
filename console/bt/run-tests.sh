#!/bin/sh
# Run the Bluetooth manager's tests in Docker, against python-dbusmock's
# bluez5 template on a private system bus. From console/:
#
#   bt/run-tests.sh                                  all of them
#   bt/run-tests.sh BluezTest.test_repair_after_already_exists
#   CMBT_VERBOSE=1 bt/run-tests.sh ...               with the manager's logs
#
# The bus is a dbus-daemon the tests start; no Bluetooth hardware, no /dev.
set -e
cd "$(dirname "$0")/../.."
docker build -q -t cmbt-test -f console/bt/Dockerfile.test console/bt > /dev/null
exec docker run --rm -v "$PWD":/repo:ro -e PYTHONDONTWRITEBYTECODE=1 -e CMBT_VERBOSE \
  cmbt-test python3 /repo/console/bt/test_couchmix_bt.py -v "$@"
