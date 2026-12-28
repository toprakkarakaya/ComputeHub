# Compute Hub

Runs tests, code and programs of any project on the computers of your home network, each job in a Docker container of its own. A page on your PC shows how the computers are doing.

- **Host:** runs on your PC. Holds the queue and serves the page, on 127.0.0.1 only.
- **Endpoint:** runs on each computer that does the work, also on your PC if you like.
- **`hub`:** the command that starts jobs from any folder.

How it works and why is in [docs/design.md](docs/design.md).

## Start on this PC

Needs Docker and Python 3.12 or newer. Once, so that `hub` works in every folder:

```bash
ln -s "$PWD/hub" ~/.local/bin/hub
```

Start the host and open its page:

```bash
hub up
```

Let this PC take jobs too, here with at most 8 threads and 4 GB, and only while 3 GB stay free:

```bash
./endpoint.sh --name this-pc --listen 127.0.0.1 --cpus 8 --memory 4g --keep-free 3g
```

It asks for a new password (at least 12 characters) and prints an address and a fingerprint. Press **Add computer** on the page, enter the address, compare the fingerprint, and enter the password.

After that you enter each password once per session. A session ends with `hub down`, with **Lock** on the page, or when the PC restarts. Endpoints come back by themselves after a restart, the host does not.

## Set up another computer

It has to run Linux on an x86-64 processor. **An endpoint controls Docker, and that is as good as admin rights on that computer.** Choose a good password.

1. Install Docker there. On Ubuntu or Debian:

   ```text
   sudo apt install docker.io
   ```

2. Copy this folder there, and start the endpoint in it:

   ```text
   sudo ./endpoint.sh
   ```

   Without options, jobs may use all threads but 2, and 2 GB of memory stay free. `sudo ./endpoint.sh --help` shows how to change that. Settings stay until you change them.

3. If that computer has a firewall, let only your PC in. With `ufw`, and your PC's address in place of `PC`:

   ```text
   sudo ufw allow from PC to any port 8471 proto tcp
   ```

4. Press **Add computer** on the page, as above.

| On the endpoint | |
|---|---|
| `./endpoint.sh password` | set a new password |
| `./endpoint.sh fingerprint` | show the fingerprint again |
| `./endpoint.sh logs` | watch what it does |
| `./endpoint.sh stop` | stop it; `./endpoint.sh` starts it again |
| `./endpoint.sh remove` | stop it and delete its settings, password and certificate |

To update, replace the folder and run `./endpoint.sh` again.

## Run jobs

```bash
hub run --image node:22 -- npm test
```

The folder you are in is copied to a free computer and the command runs there in `/work`. You see its output live, and `hub run` ends with the command's own exit code. Nothing in your folder changes.

| Option | |
|---|---|
| `-o PATH` | bring a file or folder back, to `hub-out/JOB/` (also after a failure) |
| `--cpus 4 --memory 4g --time 20m` | what the job may use; without them 1 thread, 1 GB, 30 minutes |
| `--ignore PATTERN` | leave something out of the copy, like `node_modules` or `'*.png'` |
| `-e NAME=VALUE` | environment variable |
| `--on COMPUTER` | only there, for programs that exist only on one computer |
| `--gpu`, `--vram 3g` | needs an NVIDIA card, with so much of its memory free |
| `--offline` | without a network |
| `--no-retry` | if the computer is lost, report it instead of running the job again |
| `--give-up 30s` | for scripts that can go on without the hub: stop waiting (125) when no computer has been on for so long |
| `--send-image` | the image exists only on this PC, so send it |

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

It prints one line per finished job and writes all output to `hub-out/NAME.log`. It ends with 0 if every job did, with 1 if one failed, and with 125 if only jobs are left that the hub could not do. `hub-out/not-done` holds the lines of the jobs that the hub itself could not do, because it was off or lost its computers, so a script can run just these another way. Starting a container takes about half a second, so put many tiny checks into one job.

**Settings of a project** go into `hub.toml` in its folder:

```toml
image = "my-tests"
send_image = true
cpus = 2
memory = "2g"
time = "20m"
ignore = ["node_modules", "*.png", ".env"]
outputs = ["report/"]
```

**An image of your own:** write a `Dockerfile` with the programs your tests need, build it with `docker build -t my-tests .`, and use `send_image`. It is sent again only when it has changed.

**Order of output:** normal and error output come back complete, but lines of the two that are printed at the same moment may swap places, as always with Docker. Where the order matters, use `2>&1` in the command.

`hub ps` shows computers and jobs, `hub logs JOB` the output and `hub stop JOB` ends one. The hub's own errors have exit code 125, a job that took too long 124, a stopped one 130.

## Good to know

- **`.git` and `hub-out` never go along, everything else does**, also files like `.env`. List what a job doesn't need under `ignore`.
- **A lost computer:** after 40 seconds its jobs run elsewhere, at most twice more, and are then reported as lost. The old ones have ended by then.
- **Results:** at most 10 GB of files per job come back, and at least 5 GB of disk stay free here.
- **Short memory:** below 1 GB free, an endpoint ends its newest job, which then runs elsewhere or later.
- **Network:** jobs reach the internet and your home network unless you use `--offline`. Run only code that you would also run on your PC.
- **While the hub is unlocked,** any program that runs as you can use it, like you can.

## Llama RPC

If a llama.cpp RPC server runs as a systemd service of your user, the page can show, start and stop it:

```text
sudo ./endpoint.sh --rpc llama-rpc.service
```

Start this as the user the service belongs to, with `sudo`, not as root. Without `loginctl enable-linger`, the service can only be reached while that user is logged in. The hub never connects to the RPC port itself, because the server serves one client at a time.

The RPC server has no password and no encryption; anyone in your network can use it. A firewall that lets only your PC in costs no speed. `ufw` blocks everything you don't allow, so allow what else you need there first, such as SSH:

```text
sudo ufw allow OpenSSH
sudo ufw allow from PC to any port 50052 proto tcp
sudo ufw allow from PC to any port 8471 proto tcp
sudo ufw enable
```

## GPU jobs

They need the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) on that computer. While its RPC server runs, it takes no GPU jobs: press **Stop** first.

## Tests

```bash
tests/run.sh
```

Takes about four minutes and runs everything on this PC, with throwaway endpoints, passwords and ports.
