"""A hub with its own port and folders, and endpoints on this PC, for tests. Passwords are made up on the spot."""
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMAGE = "python:3.14-slim"


def sh(*args, **kw):
    return subprocess.run([str(a) for a in args], capture_output=True, text=True, **kw)


class Proxy:
    """Stands between hub and endpoint. mode: "open", "cut" (nothing passes), "one way" (answers don't come back)."""
    def __init__(self, target):
        self.target, self.mode = target, "open"
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                a, _ = self.server.accept()
            except OSError:
                return
            try:
                b = socket.create_connection(("127.0.0.1", self.target))
            except OSError:
                a.close()
                continue
            for x, y, back in ((a, b, False), (b, a, True)):
                threading.Thread(target=self.pump, args=(x, y, back), daemon=True).start()

    def pump(self, x, y, back):
        try:
            while data := x.recv(1 << 16):
                while self.mode == "cut" or (self.mode == "one way" and back):
                    time.sleep(0.05)
                y.sendall(data)
        except OSError:
            pass
        for s in (x, y):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Endpoint:
    def __init__(self, lab, n, name, *options, env=None):
        self.id, self.name, self.port = f"test{lab.port}{name}", name, lab.port + 1 + n
        self.container = f"compute-hub-endpoint-{self.id}"
        self.password = secrets.token_urlsafe(16)
        self.env = lab.env | {"HUB_ENDPOINT_ID": self.id} | (env or {})
        self.options = ["--listen", "127.0.0.1", "--port", self.port, "--name", name, "--cpus", "4", "--memory", "1g", "--keep-free", "300m", *options]

    def script(self, *args, password=""):
        return sh(ROOT / "endpoint.sh", *args, env=self.env, input=password + "\n")

    def start(self):
        r = self.script(*self.options, password=self.password)
        assert r.returncode == 0, r.stdout + r.stderr
        self.fingerprint = next(l for l in r.stdout.splitlines() if "Fingerprint" in l).split(None, 1)[1].replace(" ", "")
        return self

    def containers(self, *more):
        """Containers of its jobs that run now."""
        i = json.loads(sh("docker", "exec", self.container, "cat", "/data/config.json").stdout)["instance"] if not hasattr(self, "instance") else self.instance
        self.instance = i
        return sh("docker", "ps", "-q", "--no-trunc", "--filter", f"label=compute-hub={i}", *more).stdout.split()


class Lab:
    def __init__(self, port, lease=None):
        self.port = port
        self.folder = Path(tempfile.mkdtemp(prefix="hub-test-"))
        for f in ("state", "run"):
            (self.folder / f).mkdir(mode=0o700)
        self.env = os.environ | {"HUB_PORT": str(port), "XDG_STATE_HOME": str(self.folder / "state"), "XDG_RUNTIME_DIR": str(self.folder / "run"), "HUB_MOST_FILES": str(200 << 20)}
        if lease:
            self.env["HUB_LEASE"] = str(lease)
        self.endpoints = []

    def hub(self, *args, cwd=None, text=True, **kw):
        kw.setdefault("env", self.env)
        return subprocess.run([ROOT / "hub", *map(str, args)], capture_output=True, text=text, cwd=cwd or self.folder, **kw)

    def popen(self, *args, cwd=None):
        return subprocess.Popen([ROOT / "hub", *map(str, args)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env, cwd=cwd or self.folder,
                                preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))  # run.sh starts the tests with "&", which switches Ctrl+C off

    def up(self):
        r = self.hub("up", "--no-page")
        assert r.returncode == 0, r.stderr
        return r

    def key(self):
        return next((self.folder / "run").glob("*/key")).read_text()

    def api(self, method, path, body=None, headers=None):
        """(status, answer)"""
        headers = {"Authorization": f"Bearer {self.key()}"} if headers is None else headers
        q = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", None if body is None else json.dumps(body).encode(), headers, method=method)
        try:
            with urllib.request.urlopen(q, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def add(self, endpoint, port=None, password=None):
        status, found = self.api("POST", "/api/look", {"address": f"127.0.0.1:{port or endpoint.port}"})
        assert status == 200 and found["fingerprint"] == endpoint.fingerprint, found
        return self.api("POST", "/api/endpoints", found | {"password": password or endpoint.password})

    def link(self, name):
        return next(l for l in self.api("GET", "/api/state")[1]["links"] if l["name"] == name)

    def wait(self, what, seconds=30, why=""):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if got := what():
                return got
            time.sleep(0.1)
        raise AssertionError(f"waited {seconds} s in vain {why}")

    def online(self, name, seconds=60):
        self.wait(lambda: self.link(name)["state"] == "online", seconds, f"for {name}")

    def project(self, **files):
        folder = Path(tempfile.mkdtemp(prefix="project-", dir=self.folder))
        for name, content in ({"hub.toml": f'image = "{IMAGE}"\nmemory = "64m"\n'} | {k.replace("__", "."): v for k, v in files.items()}).items():
            (folder / name).write_text(content)
        return folder

    def start(self, *endpoints):
        self.endpoints = list(endpoints)
        sh("docker", "build", "-q", "-t", "compute-hub", ROOT)
        with ThreadPoolExecutor() as pool:
            jobs = [pool.submit(self.up), *(pool.submit(e.start) for e in endpoints)]
            for j in jobs:
                j.result()

    def close(self):
        with ThreadPoolExecutor() as pool:
            list(pool.map(lambda e: e.script("remove"), self.endpoints))
        self.hub("down")
        shutil.rmtree(self.folder, ignore_errors=True)


class LabCase(unittest.TestCase):
    maxDiff = 2000
    PORT = LEASE = None

    @classmethod
    def setUpClass(cls):
        cls.lab = Lab(cls.PORT, cls.LEASE)
        cls.addClassCleanup(cls.lab.close)
        cls.prepare(cls.lab)


class TwoEndpoints(LabCase):
    @classmethod
    def prepare(cls, lab):
        cls.a, cls.b = Endpoint(lab, 0, "a"), Endpoint(lab, 1, "b")
        lab.start(cls.a, cls.b)
        for e in (cls.a, cls.b):
            assert lab.add(e)[0] == 200
            lab.online(e.name)

    def run_(self, *args, folder=None, **kw):
        return self.lab.hub("run", *args, cwd=folder or self.lab.project(), **kw)

    def nothing_left(self):
        self.lab.wait(lambda: not self.a.containers("-a") and not self.b.containers("-a"), 15)
        for e in (self.a, self.b):
            self.assertEqual(sh("docker", "images", "-aq", "--filter", f"label=compute-hub={e.instance}").stdout, "")
        left = [f.name for f in (self.lab.folder / "state").rglob("*") if f.is_file() and f.parent.name != "outputs"]
        self.assertEqual(left, ["endpoints.json"])
