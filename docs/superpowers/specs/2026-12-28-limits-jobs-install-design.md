# Limits per computer, job list tools, install and update scripts

2026-12-28. Approved by the user ("build it with your picks").

## Why

Set from the page how much of each computer the hub may use, keep the job list readable, and set up or update a computer with one command.

## Approaches (limits)

- **A, chosen:** caps kept by the host, at most the endpoint's own limits. No change to endpoints, the computer keeps the last word.
- B: the page changes the endpoint's own settings. Rejected: whoever gets the page can raise every computer, and endpoints need an update.

## Limits on the page

- Each computer card gets threads, memory and VRAM fields with the computer's own limit as the hint ("of 14"). Empty = the computer's own limit. Saved in `endpoints.json` next to `takes`; they survive a restart of the hub.
- What the queue sees is the smaller of cap and the endpoint's own limit; free room is cut to the cap minus what the hub's jobs there already take. Lowering a cap never ends running jobs.
- VRAM is not enforced by Docker: the cap only keeps jobs that ask for more `--vram` away. A VRAM cap of 0 means no GPU jobs there.
- Host: `POST /api/endpoints/{name}/caps {cpus, memory, vram}`, each null, a number, or a size like "4g". The rule is the pure function `rules.capped`.

## Job list

- Search box (name, command, ID), filter by state (running, waiting, done, failed) and by computer, sort by clicking a column header (again = reverse). All in the page.
- **Clear finished** removes the finished jobs that are shown (all of them without a filter) with their output; each finished row has **Remove**. Jobs whose `hub run`/`hub batch` is still going are kept, so a batch still gets its logs. Host: `POST /api/jobs/forget {ids}` → `{forgotten, kept}`.
- `hub-out/` in projects is not touched.

## install.sh

`./install.sh [--host] [--endpoint] [endpoint options]`, asks which role without options. Also works as `bash <(curl -fsSL …/install.sh)`: then it clones to `~/ComputeHub`.
Installs git and Docker if missing (apt, pacman or dnf, with sudo), enables `docker.service` so endpoints really come back at boot (socket activation alone starts Docker only on first use). Host: needs Python 3.12+, links `hub` into `~/.local/bin`, runs `hub up`. Endpoint: runs `endpoint.sh` with the options, with sudo if Docker needs it; the password stays manual.

## update.sh

On command only. Fetches `main` from GitHub over https (no keys). Stops on local changes or local commits; does nothing when up to date. Otherwise fast-forwards, then restarts what runs on this computer: first the endpoint, then the host (which forgets the passwords and opens the page). Waits until no job runs or waits, `--now` does not wait. Git runs as the owner of the folder, Docker with sudo only where needed. The body is parsed before it runs, so it can replace itself.

## Left to the builder

Look of the controls, messages, test placement.
