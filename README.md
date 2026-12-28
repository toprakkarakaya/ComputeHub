# Compute Hub

Run tests, builds, and other commands from any project across the computers on your home network. Each job runs in its own Docker container, and a local web page shows what every computer is doing.

- **Host:** runs on your main computer. It holds the queue and serves the dashboard on `127.0.0.1` only.
- **Endpoint:** runs on each computer that executes jobs, including the host if you want it to take a share.
- **`hub`:** the command that starts jobs from any project folder.

See [docs/design.md](docs/design.md) for the architecture, scheduling rules, and security model.

> [!WARNING]
> An endpoint controls Docker on its computer, which is effectively administrator access. Only connect computers you trust, use a strong endpoint password, and restrict port `8471` to your host with a firewall.

## Requirements

- **Host:** Linux with Docker and Python 3.12 or newer (for the `hub` command).
- **Endpoints:** Linux on x86-64 with Docker.
- Windows and macOS are not supported.

## Quick start

### Install with one command

On each computer, with your user (it asks for `sudo` where needed):

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/toprakkarakaya/ComputeHub/main/install.sh)
```

It asks whether this computer is the host, an endpoint, or both, installs git and Docker if they are missing (apt, pacman or dnf), makes Docker start with the computer, downloads this repository to `~/ComputeHub`, and starts what you chose. Options skip the question and go to the endpoint, for example `--endpoint --cpus 8 --memory 4g`. From a copy you already have, run `./install.sh` in it. The steps below do the same by hand.

### Set up the host

Clone the repository and make `hub` available on your `PATH`:

```bash
git clone https://github.com/toprakkarakaya/ComputeHub.git
cd ComputeHub
mkdir -p ~/.local/bin
ln -sf "$PWD/hub" ~/.local/bin/hub
```

Make sure `~/.local/bin` is on your `PATH`.

Start the host and open its page:

```bash
hub up
```

### Let the host run jobs too (optional)

For example, with at most 8 threads and 4 GB for jobs, while keeping 3 GB free:

```bash
./endpoint.sh --name this-pc --listen 127.0.0.1 --cpus 8 --memory 4g --keep-free 3g
```

It asks for a new password (at least 12 characters) and prints an address and a fingerprint. Press **Add computer** on the page, enter the address, compare the fingerprint, and enter the password.

After that, you enter each endpoint password once per session. A session ends with `hub down`, with **Lock** on the page, or when the host computer restarts. Endpoints come back by themselves after a restart; the host does not.

### Add another computer

**An endpoint controls Docker, and that is as good as admin rights on that computer. Choose a strong password.**

1. Install Docker there. On Ubuntu or Debian:

   ```bash
   sudo apt install docker.io
   ```

2. Clone this repository (or copy this folder) there, and start the endpoint in it:

   ```bash
   git clone https://github.com/toprakkarakaya/ComputeHub.git
   cd ComputeHub
   sudo ./endpoint.sh
   ```

   Without options, jobs may use all threads but 2, and 2 GB of memory stay free. `sudo ./endpoint.sh --help` shows how to change that. Settings stay until you change them.

3. If that computer has a firewall, let only your host in. With `ufw`, and your host's address in place of `PC`:

   ```bash
   sudo ufw allow from PC to any port 8471 proto tcp
   ```

4. Press **Add computer** on the page, as above.

| On the endpoint | |
|---|---|
| `./endpoint.sh password` | set a new password |
| `./endpoint.sh fingerprint` | show the fingerprint again |
| `./endpoint.sh logs` | watch what it does |
| `./endpoint.sh stop` | stop it; `./endpoint.sh` starts it again |
| `./endpoint.sh remove` | stop it and delete its settings, password, and certificate |

### Update

```bash
./update.sh
```

In the repository folder on each computer. It gets the latest version from GitHub and restarts whatever runs on that computer, endpoint and host, but first waits until no job runs or waits there (`./update.sh --now` does not wait). It changes nothing if the copy has changes or commits of its own, or is already up to date. A restarted host forgets the passwords, so enter them again on the page.

### Limits on the page

Each computer on the page has **Limits**: how many threads, how much memory and, with an NVIDIA card, how much VRAM the hub may give jobs there. Empty means all that the computer allows; the hint shows that (`of 14`). The page can only lower what `endpoint.sh` allows on that computer, never raise it. Limits are kept when the host restarts, and lowering one ends no running job.

Docker cannot hold a job to an amount of VRAM: the VRAM limit only keeps jobs away that ask for more with `--vram`. `0` means no GPU jobs there.

### The job list

Search by name, command or ID, filter by state or computer, and click a column title to sort (again to reverse). **Clear finished** removes the finished jobs that are shown, with their output; **Remove** does that for one. Jobs of a `hub run` or `hub batch` that is still going stay until it ends, so it still gets their output. The list lives in the host's memory and is empty after a restart; `hub-out/` in your projects is never touched.

## Run jobs

```bash
hub run --image node:22 -- npm test
```

The current folder is snapshotted and copied to a free computer, and the command runs there in `/work`. You see its output live, and `hub run` ends with the command's own exit code. Nothing in your folder changes.

| Option | |
|---|---|
| `--image IMAGE` | container image the job runs in |
| `-o, --output PATH` | bring a file or folder back, to `hub-out/JOB/` (also after a failure) |
| `--cpus 4 --memory 4g --time 20m` | what the job may use; without them: 1 thread, 1 GB, 30 minutes |
| `--ignore PATTERN` | leave something out of the copy, like `node_modules` or `'*.png'` |
| `-e, --env NAME=VALUE` | environment variable |
| `--on COMPUTER` | run only there, for programs that exist on one computer only |
| `--gpu`, `--vram 3g` | needs an NVIDIA card; optionally require that much of its memory to be free at the start |
| `--offline` | without a network |
| `--no-retry` | if the computer is lost, report the job instead of running it again |
| `--give-up 30s` | for scripts that can go on without the hub: stop waiting (125) when no computer has been online for that long |
| `--send-image` | the image exists only on the host, so send it |
| `--name NAME` | job name (default: `run`) |

**A list of jobs** is spread over all computers:

```bash
hub batch jobs.txt
```

```text
# NAME COMMAND..., the longest first
record    ./test.sh record
units     npm test
{"name": "big", "command": "./all.sh", "cpus": 4, "memory": "3g", "outputs": ["report/"]}
```

It prints one line per finished job and writes all output to `hub-out/NAME.log`. It exits with 0 if every job succeeded, 1 if one failed, and 125 if only jobs remain that the hub itself could not run. `hub-out/not-done` holds the original lines of those jobs, so a script can run just them another way. Starting a container takes about half a second, so put many tiny checks into one job.

### Project settings

Put `hub.toml` in the project folder:

```toml
image = "my-tests"
send_image = true
cpus = 2
memory = "2g"
time = "20m"
ignore = ["node_modules", "*.png", ".env"]
outputs = ["report/"]
```

Command-line options override `hub.toml`.

### Custom images

Write a `Dockerfile` with the programs your tests need, build it with `docker build -t my-tests .`, and use `send_image = true` (or `--send-image`). The image is sent again only when it has changed.

### Output order

Normal and error output come back complete, but lines from the two printed at the same moment may swap places, as with Docker in general. Where the order matters, use `2>&1` in the command.

### Managing jobs and exit codes

`hub ps` shows computers and jobs, `hub logs JOB` shows the output of a job, and `hub stop JOB` ends one. `hub open` reopens the page, and `hub down` stops the host and forgets all passwords.

`hub run` exits with the job's own exit code. The hub itself exits with 125 on its own errors, 124 when a job runs past its time limit, and 130 when a job is stopped. `hub batch` exits with 0 when every job succeeds, 1 when any fails, and 125 when only jobs the hub could not run remain.

## GPU jobs

GPU jobs need the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) on that computer. While its RPC server is running, that computer takes no GPU jobs: press **Stop** first.

## Llama RPC

If a llama.cpp RPC server runs as a systemd service of your user, the page can show, start, and stop it:

```text
sudo ./endpoint.sh --rpc llama-rpc.service
```

Run this as the user that owns the service, using `sudo`, not as root. Without `loginctl enable-linger`, the service can only be reached while that user is logged in. The hub never connects to the RPC port itself, because the server serves one client at a time.

The RPC server has no password and no encryption; anyone on your network can use it. A firewall that lets only your host in costs no speed. `ufw` blocks everything you do not allow, so allow what else you need there first, such as SSH (replace `PC` with your host's address):

```text
sudo ufw allow OpenSSH
sudo ufw allow from PC to any port 50052 proto tcp
sudo ufw allow from PC to any port 8471 proto tcp
sudo ufw enable
```

## Security and limitations

Compute Hub is intended for a trusted home network, not for exposure to the internet.

- **Snapshots:** `.git` and `hub-out` never go along; everything else does, including files such as `.env`. List what a job does not need under `ignore`.
- **Host access:** while the hub is unlocked, any program that runs as your user can use it, just like you can.
- **Endpoint privileges:** an endpoint controls Docker on its computer, which is as good as admin rights there. Restrict port `8471` to your host.
- **Job network access:** jobs reach the internet and your home network unless you use `--offline`. Run only code that you would also run on your own computer; containers are a strong boundary, but not a perfect one.
- **Lost computer:** after 40 seconds, its jobs run elsewhere, at most twice more, and are then reported as lost. The old ones have ended by then.
- **Results:** at most 10 GB of files per job come back, and at least 5 GB of disk stay free on the host.
- **Short memory:** below 1 GB free, an endpoint ends its newest job, which then runs elsewhere or later.

## Tests

```bash
tests/run.sh
```

Takes about four minutes and runs everything locally, with throwaway endpoints, passwords, and ports. Docker is required.
