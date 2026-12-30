#!/bin/bash
# Shows a job's output: ./hub logs JOB
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
exec python3 "$here/hub" logs "$@"
