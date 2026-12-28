# Compute Hub: design

2026-12-27. Status: approved by the user on 2026-12-27 and built. Points marked **(my call)** were not decided by the user.

## What it is for

Run tests, code and programs of any project on the other computers in the home network, spread automatically, and see on one local page how those computers are doing. The first real workload to have in mind is the game's test run: about 500 independent jobs, today spread by a script over this PC and the laptop.

**It would be a failure if** a job is silently lost, a password ends up in a file, this PC runs out of memory beside Roblox Studio, containers or copies pile up, or another program on the laptop is disturbed.

**Not part of it:** Windows or Mac computers, access from the internet, running models or chat, encrypting or tunnelling RPC traffic, jobs that wait for other jobs, a queue that survives a restart of the host, starting jobs from the page, moving the game's test run to the hub (a later step of its own, in the game's project).

## Decided by you

- Endpoints are Linux only. Every job runs in a container of its own, and each project picks its image. The endpoint controls Docker there, which is as good as admin rights on that computer.
- No SSH keys as a way in. One password per endpoint, entered on the host page once per session. A session lasts until the host stops, the PC restarts, or you press Lock.
- RPC: only show its state, start it and stop it.
- "Programs" on the page means jobs and downloaded images.
- This PC takes a share: at most 8 threads and 4 GB for all jobs together, and a new job starts here only while 3 GB stay free (how that is counted: see Distribution). It can be switched off on the page.
- Jobs may use the NVIDIA card only when they ask for it, one job per card at a time.

## Ways to build it

1. **Own small tool (your choice).** One Python program in one image, plus the `hub` command. We maintain the queue and the login ourselves.
2. **Nomad plus our own layer.** Queue and containers are ready-made, but passwords per session, snapshots, results, temperatures and RPC are still ours, and there is a second system to keep running.
3. **Docker's remote access over TLS.** Little code on the laptop, but access is a key file instead of a password.

## The parts

```
 this PC                                            laptop
 hub (command) ─┐
                ├─ http, 127.0.0.1:8470 ─ host ─── https, port 8471 ─── endpoint ─ Docker ─ one container per job
 page (browser)─┘                          │                               ├─ sensors, nvidia-smi
                                           │                               └─ llama-rpc.service: state, start, stop
                                           └─ https, 127.0.0.1:8471 ─── endpoint on this PC (with its limits)
```

- **Host:** container on this PC, without the Docker socket and without admin rights. Keeps the queue, the passwords (memory only) and the connections. Starts with `./hub up`.
- **Endpoint:** container on each computer that runs jobs. Starts with `./endpoint.sh`, which asks for a password the first time, prints the certificate's fingerprint, and comes back by itself after a reboot.
- **`hub`:** one Python file that needs nothing installed beyond Python 3.12.
- **Code:** Python with one library, `aiohttp`, pinned to a version. The page is plain HTML and JavaScript without a build step.

Both containers use the computer's own network, so the host really listens on 127.0.0.1 only, and the endpoint sees the true address of whoever connects. On this PC the endpoint also listens on 127.0.0.1 only.

## Using it

```
hub up                                      start the host and open the page
hub open | down | ps | stop JOB | logs JOB
hub run --image node:22 -- npm test         run here, in this folder
hub run -o report/ --cpus 4 --memory 4g --time 20m -- ./all.sh
hub run --gpu -- python train.py            or --vram 3g: needs that much free
hub batch jobs.txt                          one job per line: NAME COMMAND...
```

- **Project settings:** an optional `hub.toml` in the folder holds `image`, `cpus`, `memory`, `time`, `ignore` and `outputs`, so that `hub run -- npm test` is enough. Options on the command line win.
- **Defaults (my call):** 1 thread, 1 GB, 30 minutes.
- **`hub run`:** shows live output, with normal and error output kept apart, and ends with the job's own exit code. If the hub itself fails it says so and ends with 125; a job over its time ends with 124. Ctrl+C, or closing the terminal, ends the job.
- **`hub batch`:** prints one line per finished job and a summary, and writes each job's full output to `hub-out/NAME.log`. It ends with 1 if any job failed, and with 125 if only jobs are left that the hub itself could not do; their lines are in `hub-out/not-done`. A line can also be JSON (`{"name": …, "command": …, "cpus": 2, "on": "laptop"}`) for jobs with their own needs. The order of the file is the order of starting, so put the longest first.
- **`--on NAME`:** runs only on that computer.
- **Output files:** `-o PATH` (repeatable) brings files or folders back to `hub-out/JOB/`, also when the job failed. They never overwrite the project **(my call)**. A named output that does not exist gives a warning and leaves the exit code alone. At most 10 GB per job come back, and never so much that less than 5 GB of disk stay free here; otherwise the job is reported with 125 **(my call)**.

## Snapshot and image

- At the start of a run, `hub` packs the folder once. `.git`, `hub-out` and the `ignore` list are left out, and it prints the number of files and the size. Later edits by other sessions do not reach the run.
- Everything else in the folder goes along, including files like `.env`. Put them in `ignore` if a job doesn't need them.
- Each endpoint gets the snapshot once and makes a temporary image from it. Each job starts from its own fresh copy in `/work`. No folder of the computer is shared with a job.
- Endpoints download public images themselves. `--send-image` sends an image that exists only on this PC, and sends it again only when it changed.
- After the run, containers and snapshots are deleted. Downloaded images stay, and the page lists them. Of a sent image only the newest version stays **(my call)**. On start and every minute, an endpoint deletes whatever was left behind, but only its own things.

## Distribution

- Every 2 seconds the host asks each endpoint for its state. A job goes to a computer that has enough free threads and memory for it, both by the endpoint's limits and by what is really free. If several fit, the one with the largest free share gets it.
- **Free memory is counted strictly:** what is really free, minus what running jobs may still take up to their limits, minus the new job's limit, must leave the reserve. Beside Roblox Studio this PC will therefore often take one job or none.
- **Limits of other computers (my call):** all threads but 2, and 2 GB of memory stay free. `endpoint.sh` can set other values.
- **If memory gets short later (my call):** below 1 GB free, the endpoint ends its newest job, which then runs elsewhere or later. With `--no-retry` it is reported instead.
- **Several runs at once** take turns, so a short run does not wait for a batch of 500. Within a run the order of the file counts. A small job may overtake a large one that does not fit yet; after 5 minutes of waiting, a computer is kept free for the large one.
- The endpoint has the last word: if it is full after all, it refuses, and the job goes back to the queue.
- A job that has to wait says why ("laptop: password needed", "this PC: only 2.1 GB free"). A job that no known computer could ever run fails at once.
- An endpoint takes no new jobs with less than 5 GB of free disk space. Below 2 GB it ends the job that wrote the most, and that job is reported as failed **(my call)**. Docker itself cannot limit this here.
- **Lost endpoint:** an endpoint that hears nothing from the host for 20 seconds ends its jobs itself. The host gives up after 15 seconds without an answer, stops contacting it, and runs the jobs elsewhere after 40 seconds in total. That way no job runs twice at the same time, also when a computer slept in between. The one exception: if the endpoint program itself is killed, its jobs run on until Docker has restarted it, normally within seconds, and it has cleaned up. After two repeats a job is reported as lost. `--no-retry` reports at once, for jobs that must not run twice.
- An endpoint that is off is shown grey as "off", not as an error. When it is back, the host logs in again by itself with the password it still has in memory.
- If the host stops, endpoints end their jobs within 20 seconds, and every waiting `hub` command says so and ends with 125.

## Security

- **Host page:** only 127.0.0.1. Requests with a foreign `Host` or `Origin` are refused. Every request also needs a page key that other websites cannot get, so neither cross-site requests nor DNS rebinding work. `hub open` hands the key to the browser through a link that works once. A strict content policy applies, and job output is only ever shown as text.
- **The page key is the one secret in a file:** `hub` finds it in `/run/user/1000/compute-hub/`, which is in memory, readable only by you, and new at every start of the host. It is not an endpoint password. Any program running as you could use the hub while it is unlocked.
- **Certificate:** each endpoint makes its own. When you add a computer, the page shows the fingerprint, and you compare it with the one on that computer's screen. From then on, only that certificate is accepted. If it changes, the host refuses before sending the password.
- **Password:** at least 12 characters, stored on the endpoint only as a salted scrypt hash. After 5 wrong tries from an address, it waits 1 minute, then twice as long each time up to 1 hour. The host keeps passwords in memory only and never logs them.
- **Jobs:** no Docker socket, no privileged mode, no host folders, reduced rights, and no way to gain more. Limits for threads, memory (no swap), number of processes and time. A job that prints more than 256 MB is ended and reported with 125, never quietly cut off.
- **What this does not stop:** jobs run as root inside their container and can reach the internet and your home network, because tests often download things. `--offline` turns the network off. Containers are a good wall, not a perfect one, so run only code you would also run here.
- **Lock:** ends running and waiting jobs (the page asks first), logs out everywhere and forgets all passwords **(my call)**.

## Values on the page

```
 Compute Hub                                                    [Add computer]  [Lock]

 ● this PC   takes jobs [on]              ● laptop   takes jobs [on]
   CPU   ███░░░░░░░  31 %   58 °C           CPU   ████████░░  82 %   71 °C
   RAM   ███████░░░  11.4 of 15.2 GB        RAM   ████░░░░░░  5.9 of 14.5 GB
   VRAM  █░░░░░░░░░  0.6 of 8.0 GB  52 °C   VRAM  ░░░░░░░░░░  0.1 of 4.0 GB  44 °C
   Jobs  2 · 4 of 8 threads, 2 of 4 GB      Jobs  9 · 12 of 14 threads
   Images  node:22, farm-tests              Images  node:22, farm-tests
   Llama RPC  not set up                    Llama RPC  running · b13526 · nobody connected  [Stop]

 Jobs     waiting 41 · running 11 · done 210 · failed 1
 fight-boss1        laptop    running  0:42                                  [Output] [Stop]
 town-record        laptop    failed (1)  3:10                               [Output]
```

- CPU, memory and temperatures come from `/proc` and `/sys/class/hwmon`, NVIDIA from `nvidia-smi`, AMD from `/sys/class/drm`. Other sensors and free disk space are under "Details". A value that cannot be read shows "unavailable", never 0.
- The page keeps the last 200 finished jobs. Their output lies on this PC's disk, readable only by you, at most 2 GB in total (oldest deleted first), and is deleted when the host stops.

## Llama RPC

- The endpoint controls the existing `llama-rpc.service` of your user through systemd. The name is set once with `./endpoint.sh --rpc llama-rpc.service`. The host can only say "start" or "stop", never name another service.
- State, build (from the service's path) and connected clients are read from the system. The hub never connects to the RPC port, because the server handles one client at a time and a check could block a running model.
- Stopping while a client is connected asks first and says who is connected.
- Your user's systemd runs on the laptop from boot ("linger" is on there), so this works without anyone logged in. On a computer without it, the page shows "unavailable" until login.
- A model needs an RPC server of the matching llama.cpp version; the page shows the build so that you can compare.

## GPU jobs

They need the NVIDIA Container Toolkit on that computer. Without it everything else works, the page still shows VRAM and temperature, and the computer simply gets no GPU jobs. `--vram` checks what is free at the start; Docker cannot limit it afterwards.

**GPU jobs and RPC never share a card (my call):** while the RPC server runs, that computer takes no GPU jobs, and while a GPU job runs, RPC cannot be started. Otherwise a job could take the memory a model needs. As your RPC server always runs today, the laptop takes GPU jobs only after you press Stop.

## Tests

Automatic, with two endpoints in containers on this PC, generated passwords and a throwaway systemd service in place of the real RPC:

- output (also binary), exit code and output files come back exactly; time, memory and output limits
- a batch spreads over both endpoints; a full endpoint makes jobs wait; two runs take turns; short memory ends the newest job
- an endpoint killed in the middle: jobs run elsewhere, or are reported with `--no-retry`; host stopped in the middle; nothing left behind afterwards
- refused: wrong password, too many tries, changed certificate, foreign Host, foreign Origin, missing key
- a job has no socket, no host folders and no extra rights
- RPC state, start and stop; values that cannot be read

Not testable from here, so the README will say it: the endpoint on the real laptop, its sensors, and GPU jobs (this PC has no Container Toolkit either).

## Left to the builder

File layout, names inside the code, exact messages, how the endpoint reaches systemd, how `nvidia-smi` gets into the container, and the look of the page beyond the sketch.
