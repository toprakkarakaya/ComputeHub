#!/bin/bash
# Runs a command on the hub: ./hub run [OPTIONS] -- COMMAND
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
exec python3 "$here/hub" run "$@"
