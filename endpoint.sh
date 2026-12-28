#!/bin/bash
# Makes this computer an endpoint: it runs jobs for the Compute Hub, each in a container of its own.
#   ./endpoint.sh [OPTIONS]     start it, or change settings (--help shows them). Asks for a password the first time
#   ./endpoint.sh password      set a new password
#   ./endpoint.sh fingerprint | logs | stop
#   ./endpoint.sh remove        stop it and delete its settings, password and certificate
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
name=compute-hub-endpoint${HUB_ENDPOINT_ID:+-$HUB_ENDPOINT_ID} # another ID = another endpoint on the same computer

command -v docker > /dev/null || { echo "Docker is not installed on this computer."; exit 1; }
docker info > /dev/null 2>&1 || { echo "Docker is not running, or you may not use it. Try it with sudo."; exit 1; }
setup() { local t=-i; [ -t 0 ] && t=-it; docker run --rm $t --network none -v "$name:/data" compute-hub setup --own-name "$(uname -n)" --uid "${SUDO_UID:-$(id -u)}" "$@"; }
show() { setup --show < /dev/null; }
stop() { docker stop "$name" > /dev/null 2>&1 || true; docker rm -f "$name" > /dev/null 2>&1 || true; } # first asks it to end its jobs

case ${1:-} in
 logs) exec docker logs -f "$name";;
 stop) stop; echo "Stopped."; exit;;
 remove)
  read -r _ _ instance _ < <(show 2> /dev/null) || true
  stop; [ -z "${instance:-}" ] || docker network rm "compute-hub-$instance" > /dev/null 2>&1 || true
  docker volume rm -f "$name" > /dev/null; echo "Removed."; exit;;
 fingerprint) show | cut -d' ' -f4-; exit;;
esac

docker build -q -t compute-hub . > /dev/null
case ${1:-} in
 password) shift; set -- --password "$@";;
 -h | --help) sed -n '2,6s/^# \?//p' "$0"; echo; docker run --rm compute-hub setup --help; exit;;
esac
setup "$@"

run=(-d --name "$name" --restart unless-stopped --stop-timeout 30 --network host -v "$name:/data" -v /var/run/docker.sock:/var/run/docker.sock
 --read-only --tmpfs /tmp --memory 512m --security-opt no-new-privileges --cap-drop ALL --cap-add SETUID --cap-add SETGID)
[ -z "${HUB_LEASE:-}" ] || run+=(-e HUB_LEASE)
[ -z "${HUB_SHORT_MEMORY:-}" ] || run+=(-e HUB_SHORT_MEMORY)
docker info -f '{{.SecurityOptions}}' | grep apparmor > /dev/null && run+=(--security-opt apparmor=unconfined) # or it may not talk to systemd
[ ! -d /run/user ] || run+=(--pid host -v /run/user:/run/user:ro,rslave) # the user's systemd, for the RPC service; systemctl wants to see who answers
# NVIDIA's own tool and library, to read the values of the card. Works without the Container Toolkit.
library=$(ldconfig -p 2> /dev/null | awk '/libnvidia-ml\.so\.1 .*x86-64/ && !n++ {print $NF}')
if [ -n "$library" ] && tool=$(command -v nvidia-smi); then
 run+=(-v "$tool:/usr/bin/nvidia-smi:ro" -v "$library:/usr/lib/x86_64-linux-gnu/libnvidia-ml.so.1:ro" --cap-add MKNOD --device-cgroup-rule "c 195:* rw")
fi
stop
docker run "${run[@]}" compute-hub endpoint > /dev/null
for _ in {1..60}; do docker logs "$name" 2>&1 | grep '^ready on ' > /dev/null && ok=1 && break; sleep 0.5; done
[ -n "${ok:-}" ] || { echo "The endpoint did not start:"; docker logs --tail 20 "$name"; stop; exit 1; }

read -r listen port _ fingerprint < <(show)
[ "$listen" != 0.0.0.0 ] || listen=$(ip -4 -o route get 192.0.2.1 2> /dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')
cat << END
This computer is an endpoint now, also after a restart. Add it on the page of the hub:

  Address       ${listen:-the address of this computer}:$port
  Fingerprint   $fingerprint
END
