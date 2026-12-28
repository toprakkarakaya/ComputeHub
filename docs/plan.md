# Compute Hub: build plan

> Built inline by the session that wrote it, task by task, without stops (the user's wish). No commits: the folder is not a git repository and the user commits when they want to.

**Goal:** the tool described in [design.md](design.md). **Stack:** Python 3.14 in `python:3.14-slim`, `aiohttp==3.14.5`, Docker Engine API over its socket, plain HTML/JS. `hub` needs only Python 3.12+.

## Fixed values

Host 127.0.0.1:8470, endpoint port 8471. Lease 20 s (`HUB_LEASE`, for tests); poll = lease/10, give up = lease·¾, run elsewhere = lease·2. Hub errors 125, time limit 124, stopped 130. Defaults 1 thread, 1 GB, 30 min. Output limit 256 MB. Reserve: 2 threads, 2 GB; this PC 8 threads, 4 GB, 3 GB free. Guards: 1 GB memory, 5 GB / 2 GB disk. Password ≥ 12 characters, scrypt n=2^15 r=8; 5 tries, then 60 s doubling to 1 h.

## Files

| File | Does |
|---|---|
| `compute_hub/values.py` | `sample() -> dict`: CPU, memory, disk, temperatures, cards; missing = `None` |
| `compute_hub/rpc.py` | `Rpc(unit, uid)`: `status()`, `start()`, `stop()` through the user's systemd |
| `compute_hub/dockerapi.py` | `Docker`: the few Engine API calls needed |
| `compute_hub/endpoint.py` | setup, login, sessions with a lease, jobs, limits, guards |
| `compute_hub/rules.py` | pure rules: `why_not(free, job)`, `never(link, job)`, `plan(runs, links, now)` |
| `compute_hub/host.py` | links to endpoints, runs, page API |
| `compute_hub/page/` | the page |
| `hub`, `endpoint.sh`, `Dockerfile` | command, endpoint start, image for both roles |
| `tests/` | `test_rules.py` (no Docker), `test_jobs.py`, `test_loss.py`, `test_security.py`, `test_failures.py` (Docker and sensors that misbehave) (two or three endpoints each, own ports, can run side by side) |

## How no job runs twice

The endpoint sends its clock (`CLOCK_BOOTTIME`, also counts sleep) with every status. The host sends the last one it received back. The session ends 20 s after that value, so late or one-way packets cannot keep it alive. The host starts jobs elsewhere after 40 s, or at once after a successful new login, which first ends the old session.

## Endpoint interface (https, `Authorization: Bearer`)

`GET /` (no login, empty) · `POST /login {password, replaces}` → `{token, name}` · `POST /logout` · `GET /status?seen=` · `POST /images/ensure {image, id}` → `{present}` · `PUT /images?image=&id=` · `PUT /runs/{run}?image=` (tar.gz) · `DELETE /runs/{run}` · `POST /jobs` → 200, or 409 `{why}` · `GET /jobs/{id}/output?offset=` (Docker's framing) · `GET /jobs/{id}/result` · `GET /jobs/{id}/files?path=` · `DELETE /jobs/{id}` · `POST /rpc {action, force}`

## Host interface (http, key needed for `/api/`)

`POST /api/page-code`, `POST /api/page-key {code}` (once, no key) · `GET /api/state` · `POST /api/look {address}` → `{fingerprint}` · `POST /api/endpoints`, `DELETE /api/endpoints/{name}`, `POST …/login`, `…/takes`, `…/rpc` · `POST /api/lock` · `PUT /api/snapshots` · `POST /api/runs` (answers with a line of JSON per event; closing it ends the run) · `PUT /api/runs/{run}/image` · `GET /api/jobs/{id}/output`, `…/files/{n}` · `POST /api/jobs/{id}/stop`

## Tasks

- [x] **1. Endpoint**: values, rpc, dockerapi, endpoint, `Dockerfile`, `endpoint.sh`. Proof: starts, prints a fingerprint, login and status with real values, one job by hand.
- [x] **2. Queue rules**, test first (`test_rules.py`): strict memory; largest free share; runs take turns; small overtakes large, after 5 min a computer is kept free; GPU only without RPC; never-fits fails; waiting reasons.
- [x] **3. Host and `hub`**: test first (`test_jobs.py`): exact output, exit code, files; batch over both; limits; own copy per job; no socket, folders or rights; `--send-image`; nothing left behind.
- [x] **4. Loss** (`test_loss.py`): endpoint killed, `--no-retry`, host stopped, `hub` killed, endpoint back again, guard for short memory.
- [x] **5. Security** (`test_security.py`): wrong password, too many tries, changed certificate, foreign Host and Origin, no key, page code only once, no password in files or logs; RPC with a throwaway user service.
- [x] **6. Page**, checked in the browser.
- [x] **7. README**, review by a fresh reader, fixes.

## Likely to bite, so tested too

Odd file names, links, empty folders and executable files in a snapshot (3) · unknown command or image gives a clear message (3) · batch file with comments, blank lines, Windows line ends, double names (3) · endpoint address as name, with port, added twice (5) · port already in use or Docker not running (3)
