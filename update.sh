#!/bin/bash
# Brings this copy up to date from GitHub, then restarts what runs on this computer: the endpoint, then the host.
#   ./update.sh          first waits until no job runs or waits here
#   ./update.sh --now    does not wait: running jobs end, and the hub runs them again elsewhere or later
# A restarted host forgets the passwords: enter them again on the page.
main() { # all of it is read before it runs, so that it may replace itself
 set -euo pipefail
 cd "$(dirname "$(readlink -f "$0")")"
 local repo=${HUB_REPO:-https://github.com/toprakkarakaya/ComputeHub.git} port=${HUB_PORT:-8470} now= host= endpoint= owner
 case ${1:-} in
  --now) now=1;; "") ;;
  -h | --help) sed -n '2,5s/^# \?//p' "$0"; return;;
  *) echo "Unknown: $1 (--help shows what there is)"; return 1;;
 esac
 owner=$(stat -c %u .)
 as_owner() { if [ "$(id -u)" = "$owner" ]; then "$@"; else sudo -u "#$owner" env HUB_PORT="$port" "$@"; fi; } # git and hub belong to whoever has the folder
 local d=(docker); docker info > /dev/null 2>&1 || d=(sudo docker)

 if [ -n "$(as_owner git status --porcelain --untracked-files=no)" ]; then
  echo "This copy has changes of its own (git status shows them), so nothing was updated."; return 1
 fi
 as_owner git fetch -q "$repo" main
 local old new
 old=$(as_owner git rev-parse HEAD) new=$(as_owner git rev-parse FETCH_HEAD)
 if [ "$old" = "$new" ]; then echo "Up to date: $(as_owner git log -1 --format='%h %s')"; return; fi
 if ! as_owner git merge-base --is-ancestor HEAD FETCH_HEAD; then
  echo "This copy has commits that are not on GitHub, so nothing was updated."; return 1
 fi

 local name=compute-hub; [ "$port" = 8470 ] || name=compute-hub-$port # as hub calls it
 if command -v docker > /dev/null; then
  [ -z "$("${d[@]}" ps -q --filter "name=^$name-host\$")" ] || host=1
  [ -z "$("${d[@]}" ps -q --filter "name=^compute-hub-endpoint${HUB_ENDPOINT_ID:+-$HUB_ENDPOINT_ID}\$")" ] || endpoint=1
 fi
 busy() { # jobs that run in containers here, and jobs the host still has
  local n=0 r=0 w=0
  [ -z "$endpoint" ] || n=$("${d[@]}" ps -q --filter label=compute-hub | wc -l)
  [ -z "$host" ] || read -r r _ w _ < <(as_owner ./hub ps 2> /dev/null | grep -E '^[0-9]+ running, [0-9]+ waiting$' || echo "0 x 0")
  echo $((n + r + w))
 }
 if [ -z "$now" ] && [ -n "$host$endpoint" ] && [ "$(busy)" -gt 0 ]; then
  echo "Waiting until no job runs or waits here. Ctrl+C stops, ./update.sh --now does not wait."
  while [ "$(busy)" -gt 0 ]; do sleep 10; done
 fi

 as_owner git merge -q --ff-only FETCH_HEAD
 echo "Updated from $(as_owner git log -1 --format='%h %s' "$old")"
 echo "          to $(as_owner git log -1 --format='%h %s' "$new")"
 if [ -n "$endpoint" ]; then
  echo "Restarting the endpoint..."
  if [ "${d[0]}" = sudo ]; then sudo ./endpoint.sh; else ./endpoint.sh; fi
 fi
 if [ -n "$host" ]; then
  echo "Restarting the host. It forgets the passwords: enter them again on the page."
  as_owner ./hub down
  as_owner ./hub up
 fi
 [ -n "$host$endpoint" ] || echo "Nothing of the hub runs here, so nothing was restarted."
}
main "$@"
exit
