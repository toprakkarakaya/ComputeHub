#!/bin/bash
# Opens the hub page: ./hub open
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
exec python3 "$here/hub" open "$@"
