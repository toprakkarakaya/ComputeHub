"""An endpoint: runs jobs for a host that knows the password, each in a container of its own."""
import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import ssl
import time
import traceback
from pathlib import Path

from aiohttp import ClientError, web

from . import rules, setup, values
from .dockerapi import Docker, DockerError
from .rpc import Rpc
from .rules import GB

LEASE = float(os.environ.get("HUB_LEASE", 20))  # seconds without word from the host, then its jobs end
SHORT_MEMORY = float(os.environ.get("HUB_SHORT_MEMORY", GB))  # less available: the newest job ends
SHORT_DISK = 2 * GB  # less free: the job that wrote the most ends
MOST_OUTPUT = 256 << 20
DATA = Path("/data")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
IMAGE = re.compile(r"[a-z0-9][A-Za-z0-9._/:@-]{0,254}")
RIGHTS = ["CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "SETGID", "SETUID", "NET_BIND_SERVICE"]


def clock():
    return time.clock_gettime(time.CLOCK_BOOTTIME)  # goes on while the computer sleeps


class Limiter:
    """5 tries per address, then 1 minute of waiting, then twice as long each time, up to 1 hour."""
    def __init__(self):
        self.tries = {}  # address: (wrong tries, no more until)

    def wait(self, address):
        return max(0, self.tries.get(address, (0, 0))[1] - clock())

    def count(self, address):  # before the check, so that many tries at once don't get around it
        n = self.tries.get(address, (0, 0))[0] + 1
        self.tries[address] = n, clock() + min(3600, 60 * 2 ** min(n - 5, 10)) if n >= 5 else 0
        if len(self.tries) > 1000:
            now = clock()
            self.tries = {a: t for a, t in self.tries.items() if t[1] > now or a == address}

    def clear(self, address):
        self.tries.pop(address, None)


class Job:
    def __init__(self, spec):
        if not isinstance(spec, dict):
            raise ValueError("a job is an object")
        self.id, self.run, self.command = spec["id"], spec["run"], spec["command"]
        self.cpus, self.memory, self.time = float(spec["cpus"]), int(spec["memory"]), int(spec["time"])
        self.gpu, self.vram, self.offline, self.env = bool(spec.get("gpu")), int(spec.get("vram") or 0), bool(spec.get("offline")), spec.get("env") or {}
        if not (isinstance(self.id, str) and ID.fullmatch(self.id)):
            raise ValueError("bad id")
        if not (isinstance(self.command, list) and self.command and all(isinstance(x, str) for x in self.command)):
            raise ValueError("the command is a list of words")
        if not (isinstance(self.env, dict) and all(isinstance(x, str) for kv in self.env.items() for x in kv)):
            raise ValueError("env has names and values")
        if not (0.01 <= self.cpus <= 1024 and 16 << 20 <= self.memory <= 1 << 50 and 1 <= self.time <= 7 * 86400):
            raise ValueError("a job needs at least 0.01 threads, 16 MB and 1 second, and at most 7 days")
        self.container = self.card = self.code = self.why = self.watcher = None
        self.usage, self.evicted, self.started, self.seconds = 0, False, None, None
        self.ready, self.ended, self.removing = asyncio.Event(), asyncio.Event(), asyncio.Lock()

    def verdict(self, code, why, evicted=False):
        """The first reason counts."""
        if self.code is None:
            self.code, self.why, self.evicted = code, why, evicted


class Session:
    def __init__(self, key):
        self.key = key
        self.name = secrets.token_hex(4)
        self.seen = clock()  # the host was there at this time for sure
        self.jobs, self.runs = {}, {}  # runs: {run: image with the snapshot}
        self.over, self.gone = False, asyncio.Event()


class Endpoint:
    def __init__(self, config):
        self.c = config
        self.label = f"compute-hub={config['instance']}"
        self.network = f"compute-hub-{config['instance']}"
        self.docker, self.cpu, self.limiter = Docker(), values.Cpu(), Limiter()
        self.sessions, self.all = {}, set()  # all: also those whose containers are still being removed
        self.hashing, self.image_locks = asyncio.Semaphore(1), {}
        self.card_lock = asyncio.Lock()  # a GPU job and the RPC server must not both find the card free
        self.now, self.sampled, self.sampler = None, 0, None
        self.making, self.swept = set(), time.monotonic()  # containers in which a snapshot is being made
        self.rpc = Rpc(config["rpc"], config["uid"]) if config["rpc"] else None
        self.rpc_status, self.toolkit, self.images = None, False, []
        self.sent_path = DATA / "sent.json"  # images that came from the host: {name: {"id": theirs, "here": ours}, "": [old ones to delete]}
        self.sent = json.loads(self.sent_path.read_text()) if self.sent_path.exists() else {"": []}

    # --- start and end

    async def start(self, app):
        await self.docker.open()
        await self.tidy()
        if await self.docker.call("GET", f"/networks/{self.network}", missing_ok=True) is None:
            await self.docker.call("POST", "/networks/create", json={
                "Name": self.network, "Driver": "bridge", "Labels": dict([self.label.split("=")]),
                "Options": {"com.docker.network.bridge.enable_icc": "false"}})  # jobs don't see each other
        values.make_nvidia_devices()
        await self.measure()
        self.ticking = asyncio.create_task(self.tick_forever())
        print(f"ready on {self.c['listen']}:{self.c['port']} as {self.c['name']}", flush=True)

    async def tidy(self):
        """What a crash left behind. The label is only on things of this endpoint."""
        only = {"filters": {"label": [self.label]}}
        for c in await self.docker.call("GET", "/containers/json", params={"all": "1", **only}):
            await self.docker.call("DELETE", f"/containers/{c['Id']}", params={"force": "1", "v": "1"}, missing_ok=True)
        for i in await self.docker.call("GET", "/images/json", params={"all": "1", "filters": {"label": [self.label]}}):
            await self.docker.call("DELETE", f"/images/{i['Id']}", params={"force": "1"}, missing_ok=True)

    async def stop(self, app):
        self.ticking.cancel()
        await asyncio.gather(*(self.end(s) for s in list(self.all)))

    async def tick_forever(self):
        while True:
            await asyncio.sleep(min(1, LEASE / 10))
            try:
                await self.tick()
            except Exception:
                traceback.print_exc()

    async def tick(self):
        for s in list(self.sessions.values()):
            if clock() > s.seen + LEASE:
                print("no word from the host: ending its jobs", flush=True)
                asyncio.create_task(self.end(s))
        if time.monotonic() - self.swept > 60:
            self.swept = time.monotonic()
            await self.sweep()
        running = sorted((j for j in self.jobs() if j.started and not j.ended.is_set()), key=lambda j: j.started)
        if not running or any(j.code is not None for j in running):  # one is ending already, that frees something
            return
        available, disk = values.memory()[1], values.shutil.disk_usage(DATA).free
        if available is not None and available < SHORT_MEMORY:
            await self.kill(running[-1], 125, "ended because this computer ran short of memory", evicted=True)
        elif disk < SHORT_DISK:
            sizes = await self.docker.call("GET", "/containers/json", params={"size": "1", "filters": {"label": [self.label]}})
            sizes = {c["Id"]: c.get("SizeRw") or 0 for c in sizes}
            worst = max(running, key=lambda j: sizes.get(j.container, 0))
            await self.kill(worst, 125, f"ended because the disk is nearly full; it had written {rules.text(sizes.get(worst.container, 0))}")

    async def end(self, s):
        """Ends a session with everything in it. Returns when its containers are gone."""
        if s.over:
            return await s.gone.wait()
        s.over = True
        self.sessions = {k: v for k, v in self.sessions.items() if v is not s}
        try:
            for _ in range(5):
                await asyncio.gather(*(self.remove(s, j) for j in list(s.jobs.values())), return_exceptions=True)
                if not s.jobs:
                    break
                print("Docker did not remove all containers, trying again", flush=True)
                await asyncio.sleep(1)
            for run in list(s.runs):
                with contextlib.suppress(DockerError, ClientError, OSError):
                    await self.forget_run(s, run)
        finally:  # what is still there is swept away later
            self.all.discard(s)
            s.gone.set()

    async def sweep(self):
        """Removes what no session knows, for example because Docker refused before. Young things may still be on their way."""
        containers, images = {j.container for j in self.jobs()} | self.making, {i for s in self.all for i in s.runs.values()}
        for c in await self.docker.call("GET", "/containers/json", params={"all": "1", "filters": {"label": [self.label]}}):
            if c["Id"] not in containers and time.time() - c["Created"] > 120:
                await self.docker.call("DELETE", f"/containers/{c['Id']}", params={"force": "1", "v": "1"}, missing_ok=True)
        for i in await self.docker.call("GET", "/images/json", params={"filters": {"label": [self.label]}}):
            if not images & set(i.get("RepoTags") or []) and time.time() - i["Created"] > 1200:
                await self.docker.call("DELETE", f"/images/{i['Id']}", params={"force": "1"}, missing_ok=True)

    # --- what is free

    def jobs(self):
        return [j for s in self.all for j in s.jobs.values()]

    async def sample(self):
        """Brings self.now up to date, but does not wait long: a stuck sensor must not look like a lost computer."""
        if time.monotonic() - self.sampled < LEASE / 12:
            return
        if not self.sampler or self.sampler.done():
            self.sampler = asyncio.create_task(self.measure())
        await asyncio.wait({self.sampler}, timeout=LEASE / 8)

    async def measure(self):
        began = time.monotonic()
        try:
            now, info, images, self.rpc_status, _ = await asyncio.gather(
                asyncio.to_thread(values.sample, self.cpu, DATA), self.docker.call("GET", "/info"), self.docker.call("GET", "/images/json"),
                self.rpc.status() if self.rpc else asyncio.sleep(0), asyncio.gather(*(self.measure_job(j) for j in self.jobs())))
        except (DockerError, ClientError, OSError) as e:
            return print(f"cannot read what this computer does: {e}", flush=True)
        self.toolkit = "nvidia" in (info.get("Runtimes") or {}) or any("nvidia.com/gpu" in str(d) for d in info.get("DiscoveredDevices") or [])
        self.images = sorted({t for i in images for t in i.get("RepoTags") or [] if not t.startswith(("compute-hub", "<none>"))})
        if now["cards"] is None:  # the cards are still there, only what they do is not known
            now["cards"] = [c | {"used": None, "temperature": None, "busy": None} for c in (self.now or {}).get("cards", [])]
        self.now, self.sampled = now, began

    def latest(self):
        """The last values, or unknown ones if these are too old."""
        if time.monotonic() - self.sampled < LEASE:
            return self.now
        return self.now | {"busy": None, "available": None, "temperature": None, "sensors": dict.fromkeys(self.now["sensors"]),
                           "cards": [c | {"used": None, "temperature": None, "busy": None} for c in self.now["cards"]]}

    async def measure_job(self, job):
        if job.started and not job.ended.is_set():
            try:
                m = (await self.docker.call("GET", f"/containers/{job.container}/stats", params={"stream": "false", "one-shot": "true"}))["memory_stats"]
                job.usage = max(0, m["usage"] - m.get("stats", {}).get("inactive_file", 0))
            except (DockerError, ClientError, KeyError, TypeError):
                pass

    def limits(self):
        n, cards = self.now, self.job_cards()
        total = max(0, (n["memory"] or 0) - self.c["keep_free"])
        return {"cpus": min(self.c["cpus"] or max(1, n["threads"] - 2), n["threads"]), "memory": min(self.c["memory"] or total, total),
                "cards": len(cards), "vram": max((c["total"] or 0 for c in cards), default=0)}

    def job_cards(self):
        return [c for c in self.latest()["cards"] if c["kind"] == "nvidia"] if self.toolkit else []

    def gpu_why(self):
        r = self.rpc_status
        if self.rpc and (r is None or r["state"] not in ("inactive", "failed")):
            return "the RPC server is using the card" if r and r["state"] else "it is not known whether the RPC server is using the card"

    def free_cards(self):
        used = {j.card for j in self.jobs()}
        return sorted((c for c in self.job_cards() if c["index"] not in used), key=lambda c: (c["used"] or 0) - (c["total"] or 0))

    def room(self, empty=False):
        """What is free for jobs; empty = what would be if none ran."""
        n, limits, jobs = self.latest(), self.limits(), self.jobs()
        busy, available = n["busy"], n["available"]
        if empty:
            busy = busy and max(0, busy - sum(j.cpus for j in jobs) / n["threads"])
            available = available and available + sum(j.usage for j in jobs)
        cards = self.job_cards() if empty else self.free_cards()
        return rules.room(n["threads"], busy, limits["cpus"], available, limits["memory"], self.c["keep_free"],
                          [] if empty else [(j.cpus, j.memory, j.usage) for j in jobs]) | {
            "disk": n["disk"], "cards": len(cards), "vram": max((c["total"] - c["used"] for c in cards if None not in (c["total"], c["used"])), default=0), "gpu_why": self.gpu_why()}

    # --- login

    @web.middleware
    async def guard(self, request, handler):
        try:
            if request.path not in ("/", "/login"):
                key = request.headers.get("Authorization", "").removeprefix("Bearer ")
                s = self.sessions.get(hashlib.sha256(key.encode()).digest())
                if s is None or clock() > s.seen + LEASE:
                    return web.json_response({"why": "not logged in"}, status=401)
                request["session"] = s
            return await handler(request)
        except (ValueError, KeyError, TypeError, OverflowError) as e:
            return web.json_response({"why": f"bad request: {e}"}, status=400)
        except DockerError as e:
            return web.json_response({"why": str(e)}, status=422)

    async def hello(self, request):
        return web.Response(status=204)

    async def login(self, request):
        address, body = request.remote, await request.json()
        # from here to count() nothing may wait, or many tries at once get past the limit
        if wait := self.limiter.wait(address):
            return web.json_response({"why": "too many wrong passwords", "wait": round(wait)}, status=429)
        password = body["password"]
        if not isinstance(password, str) or len(password) > 1000:
            raise ValueError("password")
        self.limiter.count(address)
        async with self.hashing:
            good = await asyncio.to_thread(setup.check, password, self.c["password"])
        if not good:
            print(f"wrong password from {address}", flush=True)
            return web.json_response({"why": "wrong password", "wait": round(self.limiter.wait(address))}, status=403)
        self.limiter.clear(address)
        old = hashlib.sha256(str(body.get("replaces")).encode()).digest()
        await asyncio.gather(*(self.end(s) for s in list(self.all) if s.key == old))
        token = secrets.token_urlsafe(32)
        s = Session(hashlib.sha256(token.encode()).digest())
        self.sessions[s.key] = s
        self.all.add(s)
        print(f"a host logged in from {address}", flush=True)
        return web.json_response({"token": token, "name": self.c["name"], "clock": clock()})

    async def logout(self, request):
        await self.end(request["session"])
        return web.json_response({})

    async def status(self, request):
        s = request["session"]
        s.seen = max(s.seen, min(float(request.query.get("seen", 0)), clock()))
        await self.sample()
        return web.json_response({
            "clock": clock(), "values": self.latest(), "limits": self.limits(), "free": self.room(), "empty": self.room(empty=True),
            "images": self.images, "rpc": self.rpc_status, "jobs": {j.id: {"memory": j.usage} for j in s.jobs.values()}, "all_jobs": len(self.jobs())})

    # --- images and snapshots

    def image_lock(self, image):
        return self.image_locks.setdefault(image, asyncio.Lock())

    async def image_id(self, image):
        found = await self.docker.call("GET", f"/images/{image}/json", missing_ok=True)
        return found and found["Id"]

    async def content(self, image):
        """What tells an image from another. The same as in the hub command."""
        about = await self.docker.call("GET", f"/images/{image}/json")
        return hashlib.sha256(json.dumps([about["RootFS"]["Layers"], about["Config"]], sort_keys=True).encode()).hexdigest()

    def image_name(self, name):
        if not isinstance(name, str) or not IMAGE.fullmatch(name) or ".." in name:
            raise ValueError(f"{name!r} is not the name of an image")
        return name if "@" in name or ":" in name.rsplit("/", 1)[-1] else name + ":latest"

    async def ensure_image(self, request):
        body = await request.json()
        image, theirs = self.image_name(body["image"]), body.get("id")
        async with self.image_lock(image):
            here = await self.image_id(image)
            if theirs:  # the host has it and wants exactly that one
                sent = self.sent.get(image, {})
                return web.json_response({"present": here is not None and (sent == {"id": theirs, "here": here} or await self.content(image) == theirs)})
            if not here:
                print(f"downloading {image}", flush=True)
                await self.docker.progress("POST", "/images/create", params={"fromImage": image})
            return web.json_response({"present": True})

    async def load_image(self, request):
        image, theirs = self.image_name(request.query["image"]), request.query["id"]
        async with self.image_lock(image):
            before = await self.image_id(image)
            await self.docker.progress("POST", "/images/load", data=request.content, headers={"Content-Type": "application/x-tar"})
            here = await self.image_id(image)
            if not here:
                raise ValueError(f"what was sent is not {image}")
            old = self.sent.get(image, {}).get("here")
            if old and old == before and old != here:
                self.sent[""].append(old)
            self.sent[image] = {"id": theirs, "here": here}
            await self.forget_old_images()
        return web.json_response({})

    async def forget_old_images(self):
        """Older versions of sent images, as soon as no snapshot is built on them."""
        left = []
        for i in self.sent[""]:
            try:
                await self.docker.call("DELETE", f"/images/{i}")
            except DockerError as e:
                if e.status == 409:
                    left.append(i)
        self.sent[""] = left
        self.sent_path.write_text(json.dumps(self.sent))

    async def add_run(self, request):
        s, run, image = request["session"], request.match_info["run"], self.image_name(request.query["image"])
        if not ID.fullmatch(run):
            raise ValueError("bad id")
        tag = f"{s.name}-{run}".lower()
        made = await self.docker.call("POST", "/containers/create", json={"Image": image, "Cmd": ["true"], "Labels": dict([self.label.split("=")])})
        self.making.add(made["Id"])
        try:
            await self.docker.call("PUT", f"/containers/{made['Id']}/archive", params={"path": "/"}, data=request.content,
                                   headers={"Content-Type": "application/x-tar"})
            await self.docker.call("POST", "/commit", params={"container": made["Id"], "repo": self.network, "tag": tag}, json={"WorkingDir": "/work"})
            s.runs[run] = f"{self.network}:{tag}"
        finally:
            self.making.discard(made["Id"])
            await self.docker.call("DELETE", f"/containers/{made['Id']}", params={"force": "1", "v": "1"}, missing_ok=True)
            if s.over and run in s.runs:
                await self.forget_run(s, run)
        return web.json_response({})

    async def forget_run(self, s, run):
        if image := s.runs.pop(run, None):
            await self.docker.call("DELETE", f"/images/{image}", params={"force": "1"}, missing_ok=True)
            if self.sent[""]:
                await self.forget_old_images()

    async def delete_run(self, request):
        s, run = request["session"], request.match_info["run"]
        await asyncio.gather(*(self.remove(s, j) for j in list(s.jobs.values()) if j.run == run))
        await self.forget_run(s, run)
        return web.json_response({})

    # --- jobs

    async def add_job(self, request):
        s, job = request["session"], Job(await request.json())
        if job.run not in s.runs:
            raise ValueError("this run has no snapshot here")
        await self.sample()
        async with self.card_lock if job.gpu else contextlib.nullcontext():
            if job.gpu and self.rpc:
                self.rpc_status = await self.rpc.status()
            if known := s.jobs.get(job.id):  # the host asks again after a broken connection
                await known.ready.wait()
                if known.container:
                    return web.json_response({})
                raise DockerError(500, known.why)
            if s.over:
                return web.json_response({"why": "not logged in"}, status=401)
            if why := rules.why_not(self.room(), job):
                return web.json_response({"why": why}, status=409)
            if job.gpu:
                job.card = self.free_cards()[0]["index"]
            s.jobs[job.id] = job  # from here on it counts
        try:
            await self.launch(s, job)
        except (DockerError, ClientError, OSError) as e:
            job.why = str(e) or repr(e)
            if job.container:
                with contextlib.suppress(DockerError, ClientError, OSError):  # if this fails too, sweep() gets it
                    await self.docker.call("DELETE", f"/containers/{job.container}", params={"force": "1", "v": "1"}, missing_ok=True)
            raise DockerError(500, job.why)
        finally:
            if not job.watcher:  # it never ran
                job.container = None
                s.jobs.pop(job.id, None)
                job.ended.set()
            job.ready.set()
        return web.json_response({})

    async def launch(self, s, job):
        config = {
            "Image": s.runs[job.run], "Cmd": job.command, "WorkingDir": "/work", "User": "0:0", "Env": [f"{k}={v}" for k, v in job.env.items()],
            "Labels": dict([self.label.split("=")]), "Healthcheck": {"Test": ["NONE"]},
            "HostConfig": {
                "NetworkMode": "none" if job.offline else self.network, "Init": True, "Privileged": False,
                "NanoCpus": int(job.cpus * 1e9), "Memory": job.memory, "MemorySwap": job.memory, "PidsLimit": 4096, "ShmSize": job.memory // 2,
                "OomScoreAdj": 500,  # if the whole computer runs out of memory, jobs go first
                "CapDrop": ["ALL"], "CapAdd": RIGHTS, "SecurityOpt": ["no-new-privileges"],
                # "local" keeps every byte as it is, json-file does not. Larger than MOST_OUTPUT, so that nothing is ever dropped
                "LogConfig": {"Type": "local", "Config": {"max-size": "2g", "max-file": "1", "compress": "false"}}}}
        if job.gpu:
            config["HostConfig"]["DeviceRequests"] = [{"DeviceIDs": [job.card], "Capabilities": [["gpu"]]}]
        job.container = (await self.docker.call("POST", "/containers/create", json=config))["Id"]
        await self.docker.call("POST", f"/containers/{job.container}/start")
        job.started = time.monotonic()
        job.watcher = asyncio.create_task(self.watch(job))

    async def watch(self, job):
        counter = asyncio.create_task(self.count_output(job))
        try:
            wait = asyncio.create_task(self.docker.call("POST", f"/containers/{job.container}/wait"))
            done, _ = await asyncio.wait({wait}, timeout=job.time)
            if not done:
                await self.kill(job, 124, f"ended after its time of {job.time:g} s")
            await wait
            state = (await self.docker.call("GET", f"/containers/{job.container}/json"))["State"]
            await counter
            code = state["ExitCode"]
            job.verdict(code, f"it needed more than its {rules.text(job.memory)} of memory" if state["OOMKilled"] and code else None)
        except DockerError as e:
            job.verdict(125, f"Docker: {e}")
        except Exception as e:  # Docker itself went away
            job.verdict(125, f"lost sight of the container: {e!r}")
        finally:
            counter.cancel()
            job.seconds = time.monotonic() - job.started
            job.usage = 0
            job.ended.set()

    async def logs(self, job):
        return await self.docker.stream("GET", f"/containers/{job.container}/logs", params={"follow": "1", "stdout": "1", "stderr": "1"})

    async def count_output(self, job):
        n = 0
        async with await self.logs(job) as r:
            async for chunk in r.content.iter_any():
                n += len(chunk)
                if n > MOST_OUTPUT:
                    return await self.kill(job, 125, f"ended because it printed more than {MOST_OUTPUT >> 20} MB")

    async def kill(self, job, code, why, evicted=False):
        job.verdict(code, why, evicted)
        await self.docker.call("POST", f"/containers/{job.container}/kill", missing_ok=True)

    async def remove(self, s, job):
        await job.ready.wait()
        async with job.removing:  # whoever comes second waits until it is gone, or the snapshot could not be deleted
            if job.container and job.id in s.jobs:
                await self.docker.call("DELETE", f"/containers/{job.container}", params={"force": "1", "v": "1"}, missing_ok=True)
                await job.ended.wait()
            s.jobs.pop(job.id, None)

    def job(self, request):
        job = request["session"].jobs.get(request.match_info["job"])
        if not job:
            raise web.HTTPNotFound(text="no such job")
        return job

    async def output(self, request):
        """Everything the job prints from this byte on, in Docker's framing, until it ends."""
        job, skip = self.job(request), int(request.query.get("offset", 0))
        await job.ready.wait()
        answer = web.StreamResponse()
        async with await self.logs(job) as r:
            await answer.prepare(request)
            async for chunk in r.content.iter_any():
                if skip:
                    chunk, skip = chunk[skip:], max(0, skip - len(chunk))
                if chunk:
                    await answer.write(chunk)
        await answer.write_eof()
        return answer

    async def result(self, request):
        job = self.job(request)
        await job.ended.wait()
        return web.json_response({"code": job.code, "why": job.why, "evicted": job.evicted, "seconds": job.seconds})

    async def files(self, request):
        """A file or folder of the job as a tar file."""
        job, path = self.job(request), request.query["path"]
        await job.ended.wait()
        try:
            r = await self.docker.stream("GET", f"/containers/{job.container}/archive", params={"path": os.path.join("/work", path)})
        except DockerError as e:
            if e.status == 404:
                return web.json_response({"why": "not there"}, status=404)
            raise
        async with r:
            answer = web.StreamResponse()
            await answer.prepare(request)
            async for chunk in r.content.iter_any():
                await answer.write(chunk)
            await answer.write_eof()
        return answer

    async def delete_job(self, request):
        s = request["session"]
        if job := s.jobs.get(request.match_info["job"]):
            await self.remove(s, job)
        return web.json_response({})

    # --- llama RPC

    async def do_rpc(self, request):
        body = await request.json()
        action = body["action"]
        if not self.rpc or action not in ("start", "stop"):
            raise ValueError("RPC is not set up here" if not self.rpc else "start or stop")
        async with self.card_lock:
            status = await self.rpc.status()
            if action == "start" and any(j.gpu for j in self.jobs()):
                return web.json_response({"why": "a job is using the graphics card"}, status=409)
            if action == "stop" and status["clients"] and not body.get("force"):
                return web.json_response({"why": "in use", "clients": status["clients"]}, status=409)
            why = await self.rpc.do(action)
            print(f"RPC {action}: {why or 'done'}", flush=True)
            self.rpc_status = await self.rpc.status()
        return web.json_response({"why": why, "rpc": self.rpc_status}, status=422 if why else 200)


def main():
    config = json.loads((DATA / "config.json").read_text())
    os.umask(0o077)

    async def app():
        e = Endpoint(config)
        a = web.Application(middlewares=[e.guard])
        a.on_startup.append(e.start)
        a.on_shutdown.append(e.stop)
        a.add_routes([
            web.get("/", e.hello), web.post("/login", e.login), web.post("/logout", e.logout), web.get("/status", e.status),
            web.post("/images/ensure", e.ensure_image), web.put("/images", e.load_image),
            web.put("/runs/{run}", e.add_run), web.delete("/runs/{run}", e.delete_run),
            web.post("/jobs", e.add_job), web.get("/jobs/{job}/output", e.output), web.get("/jobs/{job}/result", e.result),
            web.get("/jobs/{job}/files", e.files), web.delete("/jobs/{job}", e.delete_job), web.post("/rpc", e.do_rpc)])
        return a

    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_3
    tls.load_cert_chain(DATA / "cert.pem", DATA / "key.pem")
    web.run_app(app(), host=config["listen"], port=config["port"], ssl_context=tls, access_log=None, shutdown_timeout=2, print=None)
