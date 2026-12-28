"""The host: knows the endpoints, holds the queue, and serves the page and the hub command on 127.0.0.1."""
import asyncio
import hashlib
import json
import math
import os
import re
import secrets
import shlex
import shutil
import ssl
import sys
import time
import traceback
from collections import deque
from pathlib import Path

import aiohttp
from aiohttp import web

from . import rules

PORT = int(os.environ.get("HUB_PORT", 8470))
LEASE = float(os.environ.get("HUB_LEASE", 20))  # the same as the endpoints'
POLL, GIVE_UP, SAFE = LEASE / 10, LEASE * 0.75, LEASE * 2
STATE, RUN = Path(os.environ.get("HUB_STATE", "/state")), Path(os.environ.get("HUB_RUN", "/run/hub"))
PAGE = Path(__file__).with_name("page")
REPEATS = 2  # how often a lost job is run again
KEEP_JOBS, KEEP_OUTPUT = 200, 2 << 30
MOST_OUTPUT = 1 << 30  # the endpoint ends a job long before; this is for one that does not
MOST_FILES = int(os.environ.get("HUB_MOST_FILES", 10 << 30))  # that a job brings back
FRAME = re.compile(rb"[\x01\x02]\0\0\0")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src data:; "
                               "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin", "Cache-Control": "no-store"}


def clock():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class Lost(Exception):
    """The endpoint went away, or its session ended."""


class Refused(Exception):
    def __init__(self, status, body):
        super().__init__(body.get("why") or f"error {status}")
        self.status, self.body = status, body


class Problem(Exception):
    """Something to tell the user."""


def put(f, chunk):
    try:
        f.write(chunk)
        f.flush()
    except OSError as e:  # not to be mistaken for a broken connection
        raise Problem(f"this computer cannot keep what came back: {e.strerror}")


async def small(r):
    """A JSON answer, but not one that fills the memory."""
    body = bytearray()
    async for chunk in r.content.iter_any():
        body += chunk
        if len(body) > 4 << 20:
            r.close()
            raise ValueError("too long")
    return json.loads(body)


def checked(s):
    """The part of a status that the rules count with. An endpoint that sends nonsense must not stop the queue for the others."""
    def number(x):
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
            raise ValueError(f"{x!r} is not a number")
        return x

    def part(p):
        return {k: number(p[k]) for k in ("cpus", "memory", "cards", "vram")}
    for k in ("free", "empty"):
        s[k] = part(s[k]) | {"disk": None if s[k]["disk"] is None else number(s[k]["disk"]), "gpu_why": s[k]["gpu_why"] and str(s[k]["gpu_why"])}
    s["limits"], s["clock"] = part(s["limits"]), number(s["clock"])
    s["jobs"] = {str(k): {"memory": number(v["memory"])} for k, v in s["jobs"].items()}
    return s


def last_part(f, keep):
    """Where the last frames of a job's output begin, not more than so many bytes before the end."""
    size = os.fstat(f.fileno()).st_size
    if size <= keep:
        return 0
    f.seek(size - keep)
    data = f.read(keep)
    for n, found in enumerate(FRAME.finditer(data)):
        at = found.start()
        while at + 8 <= len(data) and FRAME.match(data, at):  # a real frame is followed by frames up to the end
            at += 8 + int.from_bytes(data[at + 4:at + 8], "big")
        if at + 8 > len(data):
            return size - keep + found.start()
        if n > 1000:
            break
    return size


async def certificate(host, port):
    """Fingerprint of the certificate that is served there now. Nothing is sent."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    _, writer = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=context), 8)
    try:
        return hashlib.sha256(writer.get_extra_info("ssl_object").getpeercert(True)).hexdigest()
    finally:
        writer.close()


class Contact:
    """One session with an endpoint, from the login until it is lost or ended."""
    def __init__(self, link, token, their_clock):
        self.link, self.token, self.their_clock = link, token, their_clock
        self.last = clock()
        self.lost, self.safe = asyncio.Event(), asyncio.Event()  # safe: its jobs have ended for sure
        self.jobs = {}

    async def race(self, coroutine):
        """Waits for it, but only as long as the contact lasts."""
        work, lost = asyncio.ensure_future(coroutine), asyncio.ensure_future(self.lost.wait())
        try:
            await asyncio.wait({work, lost}, return_when=asyncio.FIRST_COMPLETED)
            if self.lost.is_set():
                raise Lost
            return work.result()
        finally:
            for t in (work, lost):
                t.cancel()
            await asyncio.gather(work, lost, return_exceptions=True)

    async def _ask(self, method, path, use, file, **kw):
        body = open(file, "rb") if file else None
        try:
            async with self.link.http.request(method, self.link.url + path, data=body, headers={"Authorization": f"Bearer {self.token}"},
                                              allow_redirects=False, **kw) as r:
                if r.status != 200:
                    try:
                        why = await small(r)
                    except (ValueError, aiohttp.ClientError):
                        why = {}
                    raise Refused(r.status, why if isinstance(why, dict) else {})
                return await (use or small)(r)
        finally:
            if body:
                body.close()

    async def ask(self, method, path, use=None, file=None, **kw):
        """Asks until there is an answer or the contact is lost. All questions may be asked twice."""
        while True:
            try:
                return await self.race(self._ask(method, path, use, file, **kw))
            except Refused as e:
                if e.status != 401:
                    raise
            except FileNotFoundError:
                raise
            except (aiohttp.ClientError, OSError, TimeoutError):
                pass
            await self.race(asyncio.sleep(min(0.5, POLL)))


class Link:
    """One endpoint, as this host knows it."""
    def __init__(self, hub, name, address, fingerprint, takes=True, caps=None):
        self.hub, self.name, self.address, self.fingerprint, self.takes = hub, name, address, fingerprint, takes
        self.caps = caps or {}  # set on the page: cpus, memory, vram
        self.url = f"https://{address}"
        self.password = self.contact = self.old_token = self.old_contact = None
        self.state, self.why = "off", None  # off, locked, changed, online
        self.status = self.limits = self.free = self.empty = None
        self.wake, self.lock, self.http, self.left = asyncio.Event(), asyncio.Lock(), None, 0

    def connect(self):
        self.http = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=aiohttp.Fingerprint(bytes.fromhex(self.fingerprint)), limit=0),
                                          timeout=aiohttp.ClientTimeout(total=None, sock_connect=5), auto_decompress=False,
                                          headers={"Accept-Encoding": "identity"})

    async def follow(self):
        self.connect()
        while True:
            self.wake.clear()
            try:
                if self.contact:
                    await self.poll()
                    pause = POLL
                else:
                    if self.password is None:
                        await self.look()
                    else:
                        await self.login(self.password)
                    pause = POLL * 2.5
            except Exception:
                traceback.print_exc()
                pause = POLL
            try:
                await asyncio.wait_for(self.wake.wait(), 0 if self.contact and self.status is None else pause)
            except TimeoutError:
                pass

    def trouble(self, e):
        changed = isinstance(e, aiohttp.ServerFingerprintMismatch)
        if changed:
            self.password = None
        self.state, self.why = ("changed", "another certificate than before") if changed else ("off", None)

    async def look(self):
        try:
            async with self.http.get(self.url + "/", allow_redirects=False, timeout=aiohttp.ClientTimeout(total=8)):
                if self.password is None:
                    self.state = "locked"
        except (aiohttp.ClientError, OSError, TimeoutError) as e:
            self.trouble(e)

    async def login(self, password):
        """None if it worked, or what went wrong. The certificate is checked before anything is sent."""
        async with self.lock:
            if self.contact:
                return None
            left = self.left
            try:
                async with self.http.post(self.url + "/login", json={"password": password, "replaces": self.old_token},
                                          allow_redirects=False, timeout=aiohttp.ClientTimeout(total=60)) as r:
                    body = await small(r)
                if not isinstance(body, dict) or r.status == 200 and not (isinstance(body.get("token"), str) and isinstance(body.get("clock"), (int, float))):
                    raise ValueError("this is not an endpoint")
            except (aiohttp.ClientError, OSError, TimeoutError, ValueError) as e:
                self.trouble(e)
                return "its certificate has changed; nothing was sent" if self.state == "changed" else "it does not answer"
            if r.status != 200:
                self.state, self.password = "locked", self.password if r.status == 429 else None
                self.why = body.get("why", f"error {r.status}") + (f", wait {body['wait']} s" if body.get("wait") else "")
                return self.why
            self.password, self.why, self.status = password, None, None
            self.contact = Contact(self, body["token"], body["clock"])
            if left != self.left:  # somebody pressed Lock meanwhile
                self.hub.spawn(self.leave())
                return "the hub was locked"
            self.their_name = body["name"]
            if self.old_contact:  # the login has ended the old session with its jobs
                self.old_contact.safe.set()
            self.old_contact = self.old_token = None
            self.wake.set()
            return None

    async def poll(self):
        c = self.contact
        left = c.last + GIVE_UP - clock()
        try:
            if left <= 0:
                raise Lost
            async with self.http.get(self.url + "/status", params={"seen": repr(c.their_clock)}, headers={"Authorization": f"Bearer {c.token}"},
                                     allow_redirects=False, timeout=aiohttp.ClientTimeout(total=min(left, max(1, LEASE / 4)))) as r:
                if r.status == 401:
                    raise Lost
                if r.status != 200:
                    raise ValueError(f"status {r.status}")
                s = checked(await small(r))
        except Lost:
            return await self.lose()
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError, KeyError, TypeError, AttributeError) as e:
            if isinstance(e, aiohttp.ServerFingerprintMismatch):
                self.trouble(e)
                await self.lose(self.state, self.why)
            elif clock() > c.last + GIVE_UP:
                await self.lose()
            return
        if c is not self.contact:
            return
        c.last, c.their_clock = clock(), s["clock"]
        self.status, self.state, self.why = s, "online", None
        for key, job in c.jobs.items():
            if key in s["jobs"]:
                job.usage = s["jobs"][key]["memory"]
        self.apply()
        for key in s["jobs"]:
            if key not in c.jobs:
                self.hub.spawn(self.hub.quietly(c.ask("DELETE", f"/jobs/{key}")))
        self.hub.wake.set()

    def apply(self):
        """What the queue may use here: the last status, minus the jobs on their way there, within the caps."""
        s, jobs = self.status, self.contact.jobs.values()
        free = dict(s["free"])
        for key, job in self.contact.jobs.items():
            if key not in s["jobs"]:
                rules.take(free, job)  # on its way there
        used = (sum(j.cpus for j in jobs), sum(j.memory for j in jobs))
        self.limits, self.free, self.empty = rules.capped(s["limits"], free, s["empty"], self.caps, used)

    async def lose(self, state="off", why=None):
        """From here on nothing is sent in this session any more, so that it ends at the endpoint too."""
        c, self.contact = self.contact, None
        print(f"{self.name}: contact lost", flush=True)
        self.state, self.why, self.status, self.free, self.empty = state, why, None, None, None
        self.old_token, self.old_contact = c.token, c
        c.lost.set()
        for run in self.hub.runs:
            run.ready.pop(self.name, None)
        await self.http.close()
        self.connect()
        self.hub.spawn(self.make_safe(c))
        self.hub.wake.set()

    async def make_safe(self, c):
        await asyncio.sleep(max(0, c.last + SAFE - clock()))
        c.safe.set()

    async def leave(self):
        """Logs out and forgets the password."""
        self.password, self.left = None, self.left + 1
        if c := self.contact:
            try:
                await asyncio.wait_for(c.ask("POST", "/logout"), 5)
            except (Lost, Refused, TimeoutError):
                pass
            if self.contact is c:
                await self.lose("locked")
            c.safe.set()
        elif self.state == "off" and self.old_contact:
            self.old_token = self.old_contact = None
        self.wake.set()

    def view(self):
        return {"name": self.name, "address": self.address, "fingerprint": self.fingerprint, "takes": self.takes, "caps": self.caps,
                "state": self.state, "why": self.why, "status": self.status and {k: self.status[k] for k in ("values", "images", "rpc", "all_jobs")} | {
                    "limits": self.limits, "free": self.free, "ceiling": self.status["limits"]}}


class Job:
    def __init__(self, run, number, spec):
        self.run, self.id = run, f"{run.id}-{number}"
        self.name, self.command = spec["name"], spec["command"]
        self.cpus, self.memory, self.time = float(spec["cpus"]), int(spec["memory"]), int(spec["time"])
        self.vram, self.gpu, self.offline = int(spec.get("vram") or 0), bool(spec.get("gpu") or spec.get("vram")), bool(spec.get("offline"))
        self.env, self.on, self.outputs = dict(spec.get("env") or {}), spec.get("on"), list(spec.get("outputs") or [])
        if not (isinstance(self.name, str) and NAME.fullmatch(self.name)):
            raise ValueError(f"{self.name!r} is not a name for a job")
        if not (isinstance(self.command, list) and self.command and all(isinstance(x, str) for x in self.command)):
            raise ValueError("a command is a list of words")
        if self.cpus <= 0 or self.memory < 16 << 20 or not 1 <= self.time <= 7 * 86400:
            raise ValueError("a job needs some threads, at least 16 MB, and at most 7 days")
        self.state, self.passed, self.attempt, self.losses = "waiting", None, 0, 0  # waiting, running, lost, done
        self.link = self.contact = self.task = self.code = self.why = self.seconds = self.started = self.ended = None
        self.files, self.usage, self.read = [], 0, False

    def output(self, attempt=None):
        return self.run.hub.outputs / f"{self.id}.{attempt or self.attempt}"

    def key(self):
        return f"{self.id}.{self.attempt}"

    def view(self):
        return {"id": self.id, "name": self.name, "state": self.state, "on": self.link, "code": self.code, "why": self.why, "attempt": self.attempt,
                "seconds": self.seconds if self.state == "done" else self.started and clock() - self.started, "memory": self.usage,
                "limit": self.memory, "cpus": self.cpus, "gpu": self.gpu, "files": self.files, "command": shlex.join(self.command)}


class Run:
    def __init__(self, hub, number, body):
        self.hub, self.id, self.ready, self.events = hub, f"r{number}", {}, asyncio.Queue()
        self.image, self.image_id, self.no_retry = body["image"], body.get("image_id"), bool(body.get("no_retry"))
        self.snapshot = hub.snapshot(body["snapshot"])
        self.image_file, self.image_here, self.image_wanted = hub.temporary / f"{self.id}.image", asyncio.Event(), False
        self.jobs = [Job(self, i, spec) for i, spec in enumerate(body["jobs"], 1)]
        if not self.jobs or not isinstance(self.image, str):
            raise ValueError("a run needs an image and a job")
        self.waiting, self.over = list(self.jobs), False


class Hub:
    def __init__(self):
        self.key = secrets.token_urlsafe(32)
        self.codes, self.links, self.runs, self.finished = {}, [], [], deque()
        self.wake, self.tasks, self.count, self.watching = asyncio.Event(), set(), 0, {}
        self.temporary = STATE / "temporary"
        self.outputs = self.temporary / "outputs"
        self.book = STATE / "endpoints.json"

    def spawn(self, coroutine):
        t = asyncio.create_task(coroutine)
        self.tasks.add(t)

        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and t.exception():
                traceback.print_exception(t.exception())
        t.add_done_callback(done)
        return t

    async def quietly(self, coroutine):
        try:
            return await coroutine
        except (Lost, Refused):
            return None

    # --- start and end

    async def start(self, app):
        shutil.rmtree(self.temporary, ignore_errors=True)
        self.outputs.mkdir(parents=True)
        if self.book.exists():
            for e in json.loads(self.book.read_text()):
                self.follow(Link(self, **e))
        self.spawn(self.schedule())

    async def ready(self, app):
        path = RUN / "key"
        path.unlink(missing_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(self.key)
        print(f"ready on 127.0.0.1:{PORT}", flush=True)

    async def stop(self, app):
        (RUN / "key").unlink(missing_ok=True)
        await self.lock("the hub was stopped")
        shutil.rmtree(self.temporary, ignore_errors=True)

    def follow(self, link):
        self.links.append(link)
        self.watching[link] = self.spawn(link.follow())

    def save(self):
        new = self.book.with_suffix(".new")
        new.write_text(json.dumps([{"name": l.name, "address": l.address, "fingerprint": l.fingerprint, "takes": l.takes, "caps": l.caps}
                                  for l in self.links], indent=1))
        new.replace(self.book)

    def link(self, name):
        for l in self.links:
            if l.name == name:
                return l
        raise Problem(f"there is no computer called {name}")

    async def lock(self, why):
        await asyncio.gather(*(self.end_job(j, 125, why) for r in list(self.runs) for j in r.jobs))
        await asyncio.gather(*(l.leave() for l in self.links))

    # --- the queue

    async def schedule(self):
        while True:
            self.wake.clear()
            try:
                self.step()
            except Exception:
                traceback.print_exc()
            try:
                await asyncio.wait_for(self.wake.wait(), POLL)
            except TimeoutError:
                pass

    def step(self):
        for run in self.runs:
            known = {}
            for job in list(run.waiting):
                need = (job.cpus, job.memory, job.gpu, job.vram, job.on)
                if need not in known:
                    known[need] = rules.never(run, job, self.links)
                if known[need]:
                    run.waiting.remove(job)
                    self.finish(job, 125, f"no computer can run it: {known[need]}")
        starts, prepare = rules.plan(self.runs, self.links, clock())
        for run, link in prepare:
            run.ready[link.name] = "preparing"
            self.spawn(self.prepare(run, link, link.contact))
        for job, link in starts:
            job.attempt += 1
            job.state, job.link, job.contact, job.started = "running", link.name, link.contact, clock()
            link.contact.jobs[job.key()] = job
            job.task = self.spawn(self.work(job, link, link.contact))

    async def prepare(self, run, link, contact):
        """Brings image and snapshot of a run to an endpoint."""
        try:
            answer = await contact.ask("POST", "/images/ensure", json={"image": run.image, "id": run.image_id})
            if not answer["present"]:
                if not run.image_wanted:
                    run.image_wanted = True
                    run.events.put_nowait({"event": "image wanted"})
                await contact.race(run.image_here.wait())
                await contact.ask("PUT", "/images", file=run.image_file, params={"image": run.image, "id": run.image_id})
            await contact.ask("PUT", f"/runs/{run.id}", file=run.snapshot, params={"image": run.image})
            state = "ready"
        except Lost:
            return
        except Refused as e:
            state = f"failed: {e}"
        except FileNotFoundError:  # the run ended meanwhile
            state = "failed: over"
        if run.over:
            await self.quietly(contact.ask("DELETE", f"/runs/{run.id}"))
        elif link.contact is contact:
            run.ready[link.name] = state
            self.wake.set()

    async def work(self, job, link, contact):
        """One job on one endpoint, from start to end."""
        run, path = job.run, f"/jobs/{job.key()}"
        try:
            try:
                await contact.ask("POST", "/jobs", json={
                    "id": job.key(), "run": run.id, "command": job.command, "cpus": job.cpus, "memory": job.memory, "time": job.time,
                    "gpu": job.gpu, "vram": job.vram, "offline": job.offline, "env": job.env})
            except Refused as e:
                contact.jobs.pop(job.key(), None)
                if e.status != 409:
                    return self.finish(job, 125, str(e))
                if link.contact is contact and link.free:  # full after all: nothing more there until it says what is free
                    link.free["cpus"] = 0
                return self.again(job)
            run.events.put_nowait({"event": "start", "job": job.id, "on": link.name, "attempt": job.attempt})
            with open(job.output(), "wb") as f:
                async def copy(r):
                    async for chunk in r.content.iter_any():
                        put(f, chunk)
                        if f.tell() > MOST_OUTPUT:
                            raise Problem(f"{link.name} sent more than {rules.text(MOST_OUTPUT)} of output")
                try:
                    while True:
                        try:
                            await contact.race(contact._ask("GET", path + "/output", copy, None, params={"offset": f.tell()}))
                            break
                        except (aiohttp.ClientError, OSError, TimeoutError):
                            await contact.race(asyncio.sleep(0.2))
                    result = await contact.ask("GET", path + "/result")
                    while True:  # whatever was printed after the first answer ended
                        try:
                            await contact.race(contact._ask("GET", path + "/output", copy, None, params={"offset": f.tell()}))
                            break
                        except (aiohttp.ClientError, OSError, TimeoutError):
                            await contact.race(asyncio.sleep(0.2))
                except Refused as e:
                    if e.status == 401:
                        await contact.lost.wait()
                        raise Lost
                    raise
            again = result["evicted"] and not run.no_retry
            try:
                job.files = [] if again else await self.fetch(job, contact, path)
            except Problem as e:
                raise Problem(f"the job ended with {result['code']}, but {e}")
            await self.quietly(contact.ask("DELETE", path))  # if this fails, poll() asks again
            contact.jobs.pop(job.key(), None)
            link.wake.set()  # ask at once what is free now
            if again:
                run.events.put_nowait({"event": "again", "job": job.id, "why": f"{link.name}: {result['why']}"})
                return self.again(job)
            self.finish(job, result["code"], result["why"], result["seconds"])
        except Lost:
            job.state = "lost"
            job.losses += 1
            await contact.safe.wait()
            if run.no_retry or job.losses > REPEATS:
                return self.finish(job, 125, f"{link.name} was lost while it ran" + ("" if run.no_retry else f", for the {job.losses}. time"))
            run.events.put_nowait({"event": "again", "job": job.id, "why": f"{link.name} was lost while it ran"})
            self.again(job)
        except Refused as e:
            contact.jobs.pop(job.key(), None)
            self.finish(job, 125, f"{link.name}: {e}")
        except (OSError, Problem) as e:
            contact.jobs.pop(job.key(), None)
            self.spawn(self.quietly(contact.ask("DELETE", path)))
            self.finish(job, 125, str(e))

    async def fetch(self, job, contact, path):
        files, room = [], MOST_FILES
        for n, wanted in enumerate(job.outputs):
            target = self.temporary / f"{job.key()}.{n}.tar"

            async def save(r):
                checked_at = 0
                with open(target, "wb") as f:
                    async for chunk in r.content.iter_any():
                        put(f, chunk)
                        if f.tell() > room:
                            raise Problem(f"it brought back more than {rules.text(MOST_FILES)} of files")
                        if f.tell() - checked_at > 16 << 20:
                            checked_at = f.tell()
                            if shutil.disk_usage(self.temporary).free < rules.MIN_DISK:
                                raise Problem(f"there is no room for its files here: less than {rules.text(rules.MIN_DISK)} of disk free")
            try:
                try:
                    await contact.ask("GET", path + "/files", use=save, params={"path": wanted})
                except Problem:
                    for f in self.temporary.glob(f"{job.key()}.*.tar"):
                        f.unlink()
                    raise
                room -= target.stat().st_size
                files.append({"path": wanted, "there": True})
            except Refused as e:
                if e.status != 404:
                    raise
                files.append({"path": wanted, "there": False})
        return files

    def again(self, job):
        job.state, job.link, job.contact, job.task, job.started, job.usage = "waiting", None, None, None, None, 0
        if not job.run.over:
            job.run.waiting.insert(0, job)
            self.wake.set()

    def finish(self, job, code, why, seconds=None):
        if job.state == "done":
            return
        job.state, job.code, job.why, job.ended, job.usage = "done", code, why, clock(), 0
        job.seconds = seconds if seconds is not None else (clock() - job.started if job.started else 0)
        job.run.events.put_nowait({"event": "done", "job": job.id, "on": job.link, "code": code, "why": why, "seconds": job.seconds,
                                   "attempt": job.attempt, "files": job.files})
        self.finished.appendleft(job)
        self.forget_old()
        self.wake.set()

    def forget_old(self):
        size = 0
        for i, job in enumerate(list(self.finished)):
            try:
                size += job.output().stat().st_size
            except OSError:
                pass
            if (i >= KEEP_JOBS or size > KEEP_OUTPUT) and (job.read or job.run.over):
                self.drop(job)

    def drop(self, job):
        self.finished.remove(job)
        for n in range(1, job.attempt + 1):
            job.output(n).unlink(missing_ok=True)

    async def end_job(self, job, code, why):
        if job.state == "done":
            return
        if job in job.run.waiting:
            job.run.waiting.remove(job)
        contact, key = job.contact, job.key()
        if job.task:
            job.task.cancel()
            await asyncio.gather(job.task, return_exceptions=True)
        self.finish(job, code, why)
        if contact and contact.jobs.get(key):
            await self.quietly(contact.ask("DELETE", f"/jobs/{key}"))
            contact.jobs.pop(key, None)

    async def end_run(self, run):
        if run.over:
            return
        run.over = True
        await asyncio.gather(*(self.end_job(j, 130, "the hub command ended") for j in run.jobs))
        self.runs.remove(run)
        for f in (run.snapshot, run.image_file, *self.temporary.glob(f"{run.id}-*.tar")):
            f.unlink(missing_ok=True)
        run.image_here.set()  # whoever waits for it finds that it is gone
        await asyncio.gather(*(self.quietly(l.contact.ask("DELETE", f"/runs/{run.id}")) for l in self.links if l.contact and l.name in run.ready))
        self.forget_old()

    def snapshot(self, name):
        path = self.temporary / f"{name}.snapshot"
        if not re.fullmatch(r"[a-f0-9]{32}", str(name)) or not path.exists():
            raise ValueError("no such snapshot")
        return path

    # --- the interface for the page and the hub command

    @web.middleware
    async def guard(self, request, handler):
        own = (f"127.0.0.1:{PORT}", f"localhost:{PORT}")
        origin, site = request.headers.get("Origin"), request.headers.get("Sec-Fetch-Site")
        try:
            if request.headers.get("Host") not in own or origin not in (None, *(f"http://{o}" for o in own)) or site not in (None, "same-origin", "none"):
                r = web.json_response({"why": "only the hub's own page may ask this"}, status=403)
            elif request.path.startswith("/api/") and request.path != "/api/page-key" and not secrets.compare_digest(
                    request.headers.get("Authorization", "").encode(), f"Bearer {self.key}".encode()):
                r = web.json_response({"why": "the key is missing or old: hub open"}, status=401)
            else:
                r = await handler(request)
        except web.HTTPException as e:
            r = web.json_response({"why": e.reason}, status=e.status)
        except Problem as e:
            r = web.json_response({"why": str(e)}, status=409)
        except Refused as e:
            r = web.json_response(e.body | {"why": str(e)}, status=409)
        except Lost:
            r = web.json_response({"why": "the computer does not answer"}, status=409)
        except (ValueError, KeyError, TypeError, OverflowError) as e:
            r = web.json_response({"why": f"bad request: {e}"}, status=400)
        if not r.prepared:
            r.headers.update(HEADERS)
        return r

    async def page(self, request):
        return web.FileResponse(PAGE / {"/": "index.html"}.get(request.path, request.path[1:]))

    async def page_code(self, request):
        now = clock()
        self.codes = {c: t for c, t in self.codes.items() if t > now}
        code = secrets.token_urlsafe(32)
        self.codes[code] = now + 60
        return web.json_response({"code": code})

    async def page_key(self, request):
        if self.codes.pop(str((await request.json())["code"]), 0) < clock():
            raise Problem("this link has been used or is too old: hub open")
        return web.json_response({"key": self.key})

    async def state(self, request):
        jobs = [j for r in self.runs for j in r.jobs if j.state in ("running", "lost")]
        waiting = [(r, j) for r in self.runs for j in r.waiting]
        return web.json_response({
            "links": [l.view() for l in self.links], "running": [j.view() for j in jobs], "waiting_count": len(waiting),
            "waiting": [j.view() | {"why": rules.waiting_for(r, j, self.links)} for r, j in waiting[:50]],
            "finished": [j.view() for j in self.finished]})

    def address(self, text):
        m = re.fullmatch(r"(?:https://)?([A-Za-z0-9.-]+)(?::(\d{1,5}))?/?", str(text).strip())
        if not m or not 0 < int(m[2] or 8471) < 65536:
            raise Problem("an address looks like 192.168.1.4 or 192.168.1.4:8471")
        return m[1].lower(), int(m[2] or 8471)

    async def look(self, request):
        host, port = self.address((await request.json())["address"])
        try:
            found = await certificate(host, port)
        except (OSError, TimeoutError, ssl.SSLError):
            raise Problem(f"no endpoint answers at {host}:{port}")
        known = next((l.name for l in self.links if l.fingerprint == found), None)
        if known:
            raise Problem(f"this computer is already here, as {known}")
        return web.json_response({"address": f"{host}:{port}", "fingerprint": found})

    async def add(self, request):
        body = await request.json()
        host, port = self.address(body["address"])
        if not re.fullmatch(r"[a-f0-9]{64}", str(body["fingerprint"])) or any(l.fingerprint == body["fingerprint"] for l in self.links):
            raise ValueError("fingerprint")
        link = Link(self, "", f"{host}:{port}", body["fingerprint"])
        link.connect()
        why = await link.login(str(body["password"]))
        await link.http.close()
        if why:
            raise Problem(why)
        name = link.their_name if NAME.fullmatch(str(link.their_name)) else host
        n = 2
        while name in [l.name for l in self.links]:
            name, n = f"{link.their_name}-{n}", n + 1
        link.name = name
        self.follow(link)
        self.save()
        return web.json_response({"name": name})

    async def remove(self, request):
        link = self.link(request.match_info["name"])
        if link.contact and link.contact.jobs:
            raise Problem("jobs are running there, stop them first")
        await link.leave()
        self.watching.pop(link).cancel()
        await link.http.close()
        self.links.remove(link)
        self.save()
        return web.json_response({})

    async def login(self, request):
        link = self.link(request.match_info["name"])
        if why := await link.login(str((await request.json())["password"])):
            raise Problem(why)
        return web.json_response({})

    async def takes(self, request):
        link = self.link(request.match_info["name"])
        link.takes = bool((await request.json())["on"])
        self.save()
        self.wake.set()
        return web.json_response({})

    async def caps(self, request):
        link, body = self.link(request.match_info["name"]), await request.json()
        if not isinstance(body, dict):
            raise ValueError("caps")

        def value(k, parse):
            return None if body.get(k) in (None, "") else parse(body[k])
        caps = {"cpus": value("cpus", float), "memory": value("memory", rules.parse_size), "vram": value("vram", rules.parse_size)}
        if caps["cpus"] is not None and not 0 < caps["cpus"] <= 1024:
            raise Problem("threads: more than 0, like 4 or 0.5")
        if caps["memory"] is not None and caps["memory"] < 16 << 20:
            raise Problem("memory: at least 16 MB, like 4g")
        link.caps = caps
        self.save()
        if link.status and link.contact:
            link.apply()
        self.wake.set()
        return web.json_response({})

    async def rpc(self, request):
        link, body = self.link(request.match_info["name"]), await request.json()
        if not link.contact:
            raise Lost
        answer = await link.contact.ask("POST", "/rpc", json={"action": body["action"], "force": bool(body.get("force"))})
        if link.status:
            link.status["rpc"] = answer["rpc"]
        return web.json_response(answer)

    async def lock_all(self, request):
        await self.lock("the hub was locked")
        return web.json_response({})

    async def receive(self, request, path):
        try:
            with open(path, "xb") as f:
                async for chunk in request.content.iter_any():
                    f.write(chunk)
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    async def add_snapshot(self, request):
        name = secrets.token_hex(16)
        path = self.temporary / f"{name}.snapshot"
        await self.receive(request, path)
        self.spawn(self.forget_unclaimed(path))
        return web.json_response({"snapshot": name})

    async def forget_unclaimed(self, path):
        """The command may have ended between the snapshot and the run."""
        await asyncio.sleep(300)
        if path not in [r.snapshot for r in self.runs]:
            path.unlink(missing_ok=True)

    async def add_image(self, request):
        run = next((r for r in self.runs if r.id == request.match_info["run"]), None)
        if not run or not run.image_wanted or run.image_here.is_set():
            raise Problem("no image is needed")
        await self.receive(request, run.image_file)
        run.image_here.set()
        return web.json_response({})

    async def add_run(self, request):
        """Answers with one line of JSON per event until all jobs are done. The run ends when the caller goes away."""
        body = await request.json()
        self.count += 1
        try:
            run = Run(self, self.count, body)
        except (ValueError, KeyError, TypeError, OverflowError):
            if isinstance(body, dict) and re.fullmatch(r"[a-f0-9]{32}", str(body.get("snapshot"))):
                (self.temporary / f"{body['snapshot']}.snapshot").unlink(missing_ok=True)
            raise
        self.runs.append(run)
        self.wake.set()
        answer, said, open_ = web.StreamResponse(headers=HEADERS), None, len(run.jobs)
        try:
            await answer.prepare(request)
            await answer.write(json.dumps({"event": "run", "run": run.id, "jobs": {j.id: j.name for j in run.jobs}}).encode() + b"\n")
            while open_:
                try:
                    event = await asyncio.wait_for(run.events.get(), 1)
                except TimeoutError:
                    event = {}  # an empty line shows whether the caller is still there
                    if len(run.waiting) == open_ and (why := rules.waiting_for(run, run.waiting[0], self.links)) != said:
                        event, said = {"event": "waiting", "why": why}, why
                open_ -= event.get("event") == "done"
                await answer.write((json.dumps(event).encode() if event else b"") + b"\n")
            while request.transport and not request.transport.is_closing():  # it still fetches output and files
                await asyncio.sleep(0.05)
        except ConnectionError:
            pass
        finally:
            await asyncio.shield(self.spawn(self.end_run(run)))
        return answer

    def job(self, request):
        wanted = request.match_info["job"]
        jobs = [j for r in self.runs for j in r.jobs] + list(self.finished)
        for j in jobs:
            if j.id == wanted:
                return j
        named = {j.id: j for j in reversed(jobs) if j.name == wanted}
        if not named:
            raise Problem(f"there is no job {wanted}")
        return max(named.values(), key=lambda j: (j.state != "done", int(j.run.id[1:])))

    async def forget(self, request):
        """Takes finished jobs off the list, with their output. Those of a run that still goes stay: hub batch may still want them."""
        ids = (await request.json())["ids"]
        if not isinstance(ids, list):
            raise ValueError("ids")
        wanted, gone, kept = set(map(str, ids)), 0, 0
        for job in [j for j in self.finished if j.id in wanted]:
            if job.run.over:
                self.drop(job)
                gone += 1
            else:
                kept += 1
        return web.json_response({"forgotten": gone, "kept": kept})

    async def stop_job(self, request):
        job = self.job(request)
        await self.end_job(job, 130, "stopped")
        return web.json_response({})

    async def output(self, request):
        """What a job prints, until it ends: in Docker's framing, or with ?plain=1 as text, the last 1 MB."""
        job, plain = self.job(request), "plain" in request.query
        attempt = int(request.query.get("attempt") or 0)
        answer = web.StreamResponse(headers=HEADERS | {"Content-Type": "text/plain; charset=utf-8" if plain else "application/octet-stream"})
        await answer.prepare(request)
        while not attempt and not job.attempt and job.state != "done":
            await asyncio.sleep(0.2)
        attempt = attempt or job.attempt
        path = job.output(attempt)
        while not path.exists() and job.state != "done" and job.attempt <= attempt:
            await asyncio.sleep(0.1)
        if path.exists():
            with open(path, "rb") as f:
                f.seek(await asyncio.to_thread(last_part, f, 1 << 20) if plain else 0)
                while True:
                    ended = job.state == "done" or job.attempt != attempt or job.state == "waiting"
                    while chunk := self.frames(f) if plain else f.read(1 << 18):
                        await answer.write(chunk)
                        await asyncio.sleep(0)  # the others want to be heard too
                    if ended:
                        break
                    await asyncio.sleep(0.1)
        await answer.write_eof()
        if job.state == "done" and attempt == job.attempt and not plain:
            job.read = True
        return answer

    @staticmethod
    def frames(f):
        """The next whole frames without their framing; what is incomplete stays for later."""
        out, size = b"", os.fstat(f.fileno()).st_size
        while len(out) < 1 << 18 and size - f.tell() >= 8:
            head = f.read(8)
            n = int.from_bytes(head[4:], "big")
            if size - f.tell() < n:
                f.seek(-8, 1)
                break
            out += f.read(n)
        return out

    async def file(self, request):
        job = self.job(request)
        path = self.temporary / f"{job.key()}.{int(request.match_info['n'])}.tar"
        if not path.exists():
            raise Problem("this file is not here any more")
        return web.FileResponse(path)


def main():
    os.umask(0o077)

    async def app():
        hub = Hub()
        a = web.Application(middlewares=[hub.guard], client_max_size=64 << 20)
        a.on_startup.append(hub.start)
        a.on_startup.append(hub.ready)
        a.on_shutdown.append(hub.stop)
        a.add_routes([web.get(p, hub.page) for p in ("/", "/page.js", "/page.css")])
        a.add_routes([
            web.post("/api/page-code", hub.page_code), web.post("/api/page-key", hub.page_key), web.get("/api/state", hub.state),
            web.post("/api/look", hub.look), web.post("/api/endpoints", hub.add), web.delete("/api/endpoints/{name}", hub.remove),
            web.post("/api/endpoints/{name}/login", hub.login), web.post("/api/endpoints/{name}/takes", hub.takes),
            web.post("/api/endpoints/{name}/caps", hub.caps), web.post("/api/jobs/forget", hub.forget),
            web.post("/api/endpoints/{name}/rpc", hub.rpc), web.post("/api/lock", hub.lock_all),
            web.put("/api/snapshots", hub.add_snapshot), web.post("/api/runs", hub.add_run), web.put("/api/runs/{run}/image", hub.add_image),
            web.get("/api/jobs/{job}/output", hub.output), web.get("/api/jobs/{job}/files/{n}", hub.file), web.post("/api/jobs/{job}/stop", hub.stop_job)])
        return a

    try:
        web.run_app(app(), host="127.0.0.1", port=PORT, access_log=None, shutdown_timeout=2, print=None)
    except OSError as e:
        sys.exit(f"cannot start: {e.strerror}")
