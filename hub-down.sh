#!/bin/bash
# Stops the hub and forgets its passwords: ./hub down
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
exec python3 "$here/hub" down "$@"
