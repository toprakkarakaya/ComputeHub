#!/bin/bash
# Starts the hub and opens its page: ./hub up
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
exec python3 "$here/hub" up "$@"
