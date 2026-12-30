#!/bin/bash
# Runs a list of jobs: ./hub batch [OPTIONS] FILE
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
exec python3 "$here/hub" batch "$@"
