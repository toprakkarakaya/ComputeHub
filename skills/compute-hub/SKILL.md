---
name: compute-hub
description: Use when tests, builds, simulations or any long or parallel command could run on the user's other computers instead of this PC, when this PC is short of memory or CPU (for example beside Roblox Studio), when a project's test script should use the Compute Hub, or when the user mentions the hub, "hub run", "hub batch", hub.toml, the laptop as a compute endpoint, or a hub error such as "password needed" or exit code 125.
---

# Compute Hub

`hub` runs commands in a copy of the current folder, each in a Docker container of its own, on whichever computer of the user's home network is free. Output and exit code come back exactly.

## First

```bash
hub ps    # which computers are on, what is free, what runs
```

| It says | Do |
|---|---|
| `on, 14 threads ...` | use it |
| `password needed` | ask the user to run `hub open` and log in there. They type the password, never you |
| `the hub is not running` | ask the user to run `hub up` and log in on the page |
| `off` | that computer is off, which is normal |

`hub down`, `hub up` and Lock end the session: everybody's jobs stop and the user has to type all passwords again. Leave these to the user. Other sessions use the same hub; runs take turns by themselves.

## What goes there

- **Good:** independent commands that need only files of the project and programs from an image.
- **Keep here:** anything with a screen, Roblox Studio, local servers or devices of this PC, questions to the user, or programs that no image can have.
- Starting a container costs 1 to 2 seconds. Put many tiny checks into one job.

## One command

```bash
hub run --image node:22 -- npm test
```

The folder is copied at the start (later edits don't matter) and lies in `/work`. Absolute paths of this PC don't exist there. For shell syntax: `-- sh -c '...'`. Run long ones in the background.

## A project: hub.toml, image, list of jobs

The example is a Python project whose tests write to `reports/`; put in the project's own name, commands and folders.

`hub.toml` in the project's folder. Options on the command line win; `hub run --help` lists all.

```toml
image = "PROJECT-tests"    # with the name of the project: another project with the same name would replace it
send_image = true          # it exists only on this PC; is sent only when its content changed
memory = "512m"            # per job, default 1g. Decides how many run side by side
cpus = 1                   # per job
time = "20m"               # per job, default 30m
outputs = ["reports/"]     # comes back to hub-out/JOB/reports/, also after a failure
ignore = [".env*", ".venv", "node_modules", "reports", "*.png"]
```

**Image:** a public one if it has everything. Otherwise a small `hub.Dockerfile` with the programs and libraries, but not the project itself, so that no job has to install anything:

```dockerfile
FROM python:3.14-slim
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
```

**Ignore:** only `.git` and `hub-out` are left out by themselves. List secrets, virtual environments, build results and pictures. The first line `hub` prints shows the size of the copy; more than some 50 MB means something is missing from the list.

**Memory:** measure, don't guess. Run the heaviest job once with `-- sh -c 'COMMAND; cat /sys/fs/cgroup/memory.peak'` and give it about twice as much.

**A test script that also works without the hub.** Each line of the list is `NAME COMMAND...`, the longest first. Results are in `hub-out/NAME.log`. What the hub cannot do runs here, in the same image, so this PC needs no libraries either:

```bash
#!/bin/bash
cd "$(dirname "$0")" || exit 1; mkdir -p reports; rm -rf hub-out; mkdir hub-out; bad=0
image=$(sed -n 's/^image *= *"\([^"]*\)".*/\1/p' hub.toml)
for t in tests/test_*.py; do n=$(basename "$t" .py); echo "$n python3 -m pytest -q $t --junitxml=reports/$n.xml"; done > hub-out/jobs
cp hub-out/jobs hub-out/not-done # all, in case hub ends before it begins; hub shortens it to what it could not do
docker build -q -t "$image" -f hub.Dockerfile . > /dev/null || exit 1
if [ "$HUB" != 0 ] && command -v hub > /dev/null; then
  hub batch --give-up 30s hub-out/jobs # stops waiting when no computer has been on for 30 s
  case $? in 0 | 125) ;; 130) exit 130 ;; *) bad=1 ;; esac # 125 = nothing failed, but the hub could not do all
  for f in hub-out/*/reports/*; do [ ! -e "$f" ] || cp "$f" reports/ || bad=1; done
fi
while read -r name command; do
  echo "here: $name"
  docker run --rm -v "$PWD:/work" -w /work -u "$(id -u):$(id -g)" "$image" sh -c "$command" < /dev/null || bad=1
done < hub-out/not-done
exit $bad
```

Add `hub-out/` to `.gitignore`. After the change, run it once with the hub and once with `HUB=0` and compare: the same tests must pass. Tell the user which computer ran them (it is in every line of the output).

## Exit codes

| Code | Meaning |
|---|---|
| the command's own | `hub run` passes it on |
| 1 | `hub batch`: at least one job failed |
| 125 | the hub, not the job: off, locked, computer lost, image not found, too much output. The reason is printed |
| 124 | longer than `time` |
| 137 | usually more than its `memory`; the reason is printed |
| 130 | stopped by somebody |

## Common mistakes

- **Installing libraries in every job.** Slow and needs the internet each time: use an image of its own.
- **Repeating a job that must run only once.** If a computer is lost, its jobs run again elsewhere. For uploads or migrations add `--no-retry`.
- **`--on NAME` out of habit.** Then nothing else can take the job. Only for programs or data that exist on one computer.
- **`--gpu` while the llama RPC server runs** on that computer: the job waits. The user can stop RPC on the page.
- **A job that waits for ever:** the reason is printed and stands in `hub ps`. In scripts always use `--give-up`.

More: `README.md` and `docs/design.md` in the hub's folder, `dirname "$(readlink -f "$(command -v hub)")"`.
