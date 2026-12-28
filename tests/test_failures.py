"""An endpoint whose Docker or sensors misbehave, and a hub command that hears odd things. Needs aiohttp, so it runs in the image: tests/run.sh"""
import asyncio
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from compute_hub import endpoint, host, values
from compute_hub.dockerapi import DockerError
from compute_hub.rules import GB

CARD = {"kind": "nvidia", "index": "0", "name": "x", "used": 1.0 * GB, "total": 4.0 * GB, "temperature": 50, "busy": 0}
NOW = {"threads": 8, "busy": 0.1, "memory": 16 * GB, "available": 12 * GB, "disk": 50 * GB, "temperature": None, "sensors": {}, "cards": [CARD]}
SPEC = {"id": "j", "run": "r", "command": ["true"], "cpus": 1, "memory": GB, "time": 60}


class FakeDocker:
    def __init__(self, **answers):
        self.answers, self.asked = answers, []

    async def call(self, method, path, missing_ok=False, **kw):
        self.asked.append(f"{method} {path}")
        for part, answer in self.answers.items():
            if part in f"{method} {path}":
                answer = answer() if callable(answer) else answer
                if asyncio.iscoroutine(answer):
                    answer = await answer
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return {"Id": "c1", "Runtimes": {"nvidia": {}}} if "images/json" not in path and "containers/json" not in path else []


class Request(dict):
    def __init__(self, session, body=None, **query):
        super().__init__(session=session)
        self.body, self.query, self.match_info = body, query, {}

    async def json(self):
        return self.body


class Endpoint(unittest.IsolatedAsyncioTestCase):
    def make(self, **answers):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with mock.patch.object(endpoint, "DATA", Path(folder.name)):
            e = endpoint.Endpoint({"instance": "i", "rpc": None, "uid": 0, "cpus": None, "memory": None, "keep_free": 2 * GB, "name": "n", "password": None})
        e.docker, e.now, e.sampled, e.toolkit = FakeDocker(**answers), dict(NOW), time.monotonic(), True
        s = endpoint.Session(b"k")
        s.runs["r"] = "image"
        e.sessions[b"k"] = s
        e.all.add(s)
        return e, s

    async def test_a_failed_start_blocks_nothing(self):
        for error in (DockerError(500, "no"), ConnectionResetError("gone")):
            e, s = self.make(**{"/start": error, "DELETE": DockerError(500, "busy")})
            with self.assertRaises(DockerError):
                await e.add_job(Request(s, SPEC))
            self.assertEqual(e.jobs(), [])
            await asyncio.wait_for(e.end(s), 10)
            self.assertEqual(e.all, set())

    async def test_a_session_ends_even_if_docker_refuses(self):
        e, s = self.make(**{"DELETE": DockerError(500, "busy"), "/wait": asyncio.Event().wait, "/logs": DockerError(500, "x")})
        with mock.patch.object(e, "count_output", lambda job: asyncio.sleep(0)):
            await e.add_job(Request(s, SPEC))
            self.assertEqual(len(e.jobs()), 1)
            await asyncio.wait_for(e.end(s), 10)
        self.assertEqual(e.all, set())

    async def test_what_nobody_knows_is_swept_away(self):
        old, new = {"Id": "old", "Created": time.time() - 3600}, {"Id": "new", "Created": time.time()}
        e, s = self.make(**{"/containers/json": [old, new], "/images/json": [old | {"RepoTags": []}, new | {"RepoTags": []}, old | {"Id": "used", "RepoTags": ["image"]}]})
        await e.sweep()
        self.assertEqual([a for a in e.docker.asked if a.startswith("DELETE")], ["DELETE /containers/old", "DELETE /images/old"])

    async def test_status_does_not_wait_for_slow_sensors(self):
        e, s = self.make(**{"/info": asyncio.Event().wait})
        e.sampled = time.monotonic() - 5
        began = time.monotonic()
        r = json.loads((await e.status(Request(s, seen="0"))).body)
        self.assertLess(time.monotonic() - began, endpoint.LEASE / 4)
        self.assertEqual(r["free"]["memory"], 10 * GB)  # a little old is good enough
        e.sampled = time.monotonic() - 3600
        r = json.loads((await e.status(Request(s, seen="0"))).body)
        self.assertEqual((r["free"]["memory"], r["values"]["available"], r["values"]["busy"]), (0, None, None))  # very old is unknown

    async def test_a_silent_card_is_still_a_card(self):
        e, s = self.make()
        with mock.patch.object(values, "sample", lambda *a: NOW | {"cards": None}):
            e.sampled = 0
            await e.sample()
        self.assertEqual((e.limits()["cards"], e.room()["vram"], e.now["cards"][0]["used"]), (1, 0, None))

    def test_nvidia_smi_that_hangs_or_is_missing(self):
        with mock.patch.object(values.subprocess, "run", side_effect=values.subprocess.TimeoutExpired("x", 5)):
            self.assertIsNone(values.nvidia())
        with mock.patch.object(values.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(values.nvidia(), [])


class HubCommand(unittest.TestCase):
    def test_lost_before_it_started(self):
        loader = importlib.machinery.SourceFileLoader("hub", str(Path(__file__).parent.parent / "hub"))
        hub = importlib.util.module_from_spec(importlib.util.spec_from_loader("hub", loader))
        loader.exec_module(hub)
        done = {"event": "done", "job": "r1-1", "why": None, "files": [], "code": 7, "attempt": 2}
        events = [{"event": "again", "job": "r1-1", "why": "a was lost"}, {"event": "start", "job": "r1-1", "on": "b", "attempt": 2}, done]
        with mock.patch.object(hub, "start", lambda s, jobs: iter(events)), mock.patch.object(hub, "show", lambda *a: None), \
                contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as end:
            hub.run(["--image", "x", "--", "true"])
        self.assertEqual((end.exception.code, "a was lost" in err.getvalue()), (7, True))


class LastPart(unittest.TestCase):
    def test_the_end_of_a_long_output_is_found_quickly(self):
        def frame(data, kind=1):
            return bytes([kind, 0, 0, 0]) + len(data).to_bytes(4) + data
        for body in (b"y\n", b"\x01\x00\x00\x00\x00\x00\x00\x05", bytes(range(256)) * 60):
            n = max(3 << 20, 1) // (len(body) + 8)
            with tempfile.TemporaryFile() as f:
                f.write(frame(body) * n + frame(b"end", 2) + b"\x01\x00\x00")  # the last frame has not arrived in full yet
                began = time.monotonic()
                at = host.last_part(f, 1 << 20)
                self.assertLess(time.monotonic() - began, 3)
                self.assertGreater(at, f.seek(0, 2) - (1 << 20) - 1)
                f.seek(at)
                out = b""
                while chunk := host.Hub.frames(f):
                    out += chunk
                self.assertTrue(out.endswith(body + b"end"))
                self.assertEqual(out, (body * n)[-(len(out) - 3):] + b"end")
        with tempfile.TemporaryFile() as f:
            f.write(frame(b"short"))
            self.assertEqual(host.last_part(f, 1 << 20), 0)


if __name__ == "__main__":
    unittest.main()
