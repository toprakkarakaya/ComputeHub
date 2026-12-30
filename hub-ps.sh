#!/bin/bash
# Shows computers and jobs: ./hub ps
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
exec python3 "$here/hub" ps "$@"
