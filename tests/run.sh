#!/bin/bash
# All tests, or only the groups that are given. J of them run at the same time (more doesn't help, Docker is what they wait for),
# each with its own hub and endpoints on this PC. Needs Docker and about 1.5 GB of free memory.
cd "$(dirname "$(readlink -f "$0")")/.."
docker build -q -t compute-hub . > /dev/null || exit 1
docker image inspect python:3.14-slim > /dev/null 2>&1 || docker pull -q python:3.14-slim > /dev/null
group() {
 python=(python3); [[ $1 != test_failures* ]] || python=(docker run --rm --network none -v "$PWD:/src:ro" -w /src --entrypoint python compute-hub)
 if out=$("${python[@]}" -W ignore::ResourceWarning -m unittest "tests.$1" 2>&1); then echo "ok   $1: $(grep '^Ran' <<< "$out")"; else echo "BAD  $1"; echo "$out"; exit 1; fi
}; export -f group
[ $# -gt 0 ] || set -- test_jobs.One test_jobs.Two test_loss.One test_loss.Two test_security test_rules test_failures test_scripts
printf '%s\n' "$@" | xargs -P "${J:-3}" -I{} bash -c 'group {}'
