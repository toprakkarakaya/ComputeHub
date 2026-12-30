#!/bin/bash
# Stops a job: ./hub stop JOB
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
exec python3 "$here/hub" stop "$@"
