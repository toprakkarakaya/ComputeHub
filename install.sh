#!/bin/bash
# Sets this computer up for the Compute Hub: Docker, this repository, and the host, an endpoint or both.
#   ./install.sh [--host] [--endpoint] [ENDPOINT OPTIONS]    without --host or --endpoint it asks
#   bash <(curl -fsSL https://raw.githubusercontent.com/toprakkarakaya/ComputeHub/main/install.sh) --endpoint
# ENDPOINT OPTIONS go to endpoint.sh, like --cpus 8 --memory 4g (./endpoint.sh --help). Run it again to change nothing but those.
set -euo pipefail
REPO=${HUB_REPO:-https://github.com/toprakkarakaya/ComputeHub.git}
host= endpoint= options=()
for a in "$@"; do
 case $a in
  --host) host=1;; --endpoint) endpoint=1;;
  -h | --help) sed -n '2,5s/^# \?//p' "$0"; exit;;
  *) options+=("$a");;
 esac
done
if [ -z "$host$endpoint" ]; then
 echo "The host keeps the queue and the page (one computer, usually yours). An endpoint runs jobs."
 read -rp "Set up this computer as [h]ost, [e]ndpoint or [b]oth? " answer < /dev/tty
 case $answer in h*) host=1;; e*) endpoint=1;; b*) host=1 endpoint=1;; *) echo "Nothing done."; exit 1;; esac
fi
sudo=(); [ "$(id -u)" = 0 ] || sudo=(sudo)

install() { # the packages, by their names on apt, pacman and dnf
 if command -v apt-get > /dev/null; then "${sudo[@]}" apt-get update -q && "${sudo[@]}" apt-get install -yq "$1"
 elif command -v pacman > /dev/null; then "${sudo[@]}" pacman -S --needed --noconfirm "$2"
 elif command -v dnf > /dev/null; then "${sudo[@]}" dnf install -y "$3"
 else echo "Install $1 yourself, then run this again."; exit 1; fi
}
command -v git > /dev/null || install git git git
command -v docker > /dev/null || install docker.io docker moby-engine
# Socket activation alone starts Docker only when something asks, so endpoints would not come back after a restart
if command -v systemctl > /dev/null && [ "$(systemctl is-enabled docker.service 2> /dev/null)" != enabled ]; then
 echo "Docker should start with the computer, so that endpoints come back by themselves."
 "${sudo[@]}" systemctl enable --now docker.service
fi

# the repository: the one this script is in, or a copy in ~/ComputeHub
here=$(dirname "$(readlink -f "$0")")
if [ -f "$here/hub" ] && [ -f "$here/endpoint.sh" ]; then cd "$here"
elif [ -d ~/ComputeHub/.git ]; then cd ~/ComputeHub && echo "Using ~/ComputeHub. ./update.sh there brings it up to date."
else git clone -q "$REPO" ~/ComputeHub && cd ~/ComputeHub && echo "Downloaded to ~/ComputeHub."; fi

if [ -n "$endpoint" ]; then
 if docker info > /dev/null 2>&1; then ./endpoint.sh "${options[@]}"; else "${sudo[@]}" ./endpoint.sh "${options[@]}"; fi
fi
if [ -n "$host" ]; then
 python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2> /dev/null || { echo "The hub command needs Python 3.12 or newer. Install it, then run this again."; exit 1; }
 if ! docker info > /dev/null 2>&1; then
  "${sudo[@]}" usermod -aG docker "$(id -un)"
  echo "You may use Docker now, but only after you log out and in again. Then run this again."; exit 1
 fi
 mkdir -p ~/.local/bin
 ln -sf "$PWD/hub" ~/.local/bin/hub
 case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Add ~/.local/bin to your PATH, so that 'hub' works everywhere.";; esac
 ./hub up
fi
