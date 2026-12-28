"""Who may not get in, what must not be written down, and the RPC service."""
import http.server
import json
import os
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from tests.common import Endpoint, LabCase, Proxy, sh


class Security(LabCase):
    PORT = 18560
    UNIT = "hub-test-rpc.service"

    @classmethod
    def prepare(cls, lab):
        # a stand-in for the RPC server, as a service of this user that is gone after a restart of the PC
        cls.units = Path(f"/run/user/{os.getuid()}/systemd/user")
        cls.units.mkdir(exist_ok=True)
        server = lab.folder / "b99999" / "ggml-rpc-server"
        server.parent.mkdir()
        server.write_text("#!/usr/bin/env python3\nimport socket,time\ns=socket.create_server(('127.0.0.1',18590))\nk=[]\nwhile True: k.append(s.accept())\n")
        server.chmod(0o755)
        (cls.units / cls.UNIT).write_text(f"[Service]\nExecStart={server} -H 127.0.0.1 -p 18590 -d Vulkan0 -c\n")
        sh("systemctl", "--user", "daemon-reload")
        cls.addClassCleanup(cls.forget_unit)
        cls.a, cls.b = Endpoint(lab, 0, "a", "--rpc", cls.UNIT), Endpoint(lab, 1, "b", "--rpc", "hub-no-such.service")
        cls.c = Endpoint(lab, 2, "c")
        lab.start(cls.a, cls.b, cls.c)
        cls.line = Proxy(cls.a.port)
        assert lab.add(cls.a, cls.line.port)[0] == 200
        lab.online("a")

    @classmethod
    def forget_unit(cls):
        sh("systemctl", "--user", "stop", cls.UNIT)
        (cls.units / cls.UNIT).unlink()
        sh("systemctl", "--user", "daemon-reload")

    def test_only_the_own_page_may_ask(self):
        key = {"Authorization": f"Bearer {self.lab.key()}"}
        own = f"http://127.0.0.1:{self.PORT}"
        for headers, status in (
                (key, 200), (key | {"Origin": own}, 200), (key | {"Origin": own, "Sec-Fetch-Site": "same-origin"}, 200),
                (key | {"Host": "evil.example"}, 403), (key | {"Host": f"evil.example:{self.PORT}"}, 403), (key | {"Host": "127.0.0.1"}, 403),
                (key | {"Origin": "http://evil.example"}, 403), (key | {"Origin": "null"}, 403), (key | {"Origin": "http://127.0.0.1:3000"}, 403),
                (key | {"Sec-Fetch-Site": "cross-site"}, 403), (key | {"Sec-Fetch-Site": "same-site"}, 403),
                ({}, 401), ({"Authorization": "Bearer x"}, 401), ({"Authorization": f"Basic {self.lab.key()}"}, 401)):
            self.assertEqual(self.lab.api("GET", "/api/state", headers=headers)[0], status, headers)
        for path in ("/api/lock", "/api/runs", "/api/page-code", "/api/endpoints", "/api/endpoints/a/rpc", "/api/look"):
            self.assertEqual(self.lab.api("POST", path, {}, headers={})[0], 401, path)
        self.assertEqual(self.lab.api("POST", "/api/page-key", {"code": "x"}, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.lab.link("a")["state"], "online")  # and nothing was locked

    def test_the_link_to_the_page_works_once(self):
        code = self.lab.api("POST", "/api/page-code", {})[1]["code"]
        self.assertEqual(self.lab.api("POST", "/api/page-key", {"code": code}, headers={}), (200, {"key": self.lab.key()}))
        self.assertEqual(self.lab.api("POST", "/api/page-key", {"code": code}, headers={})[0], 409)
        for bad in ("", None, "x"):
            self.assertEqual(self.lab.api("POST", "/api/page-key", {"code": bad}, headers={})[0], 409)

    def test_listens_only_on_this_computer(self):
        out = sh("ss", "-Hltn").stdout
        found = [l.split()[3] for l in out.splitlines() if l.split()[3].endswith((f":{self.PORT}", f":{self.a.port}"))]
        self.assertEqual(sorted(found), [f"127.0.0.1:{self.PORT}", f"127.0.0.1:{self.a.port}"])

    def test_endpoint_wants_a_login(self):
        context = ssl._create_unverified_context()
        for method, path in (("GET", "/status"), ("POST", "/jobs"), ("PUT", "/images?image=x&id=y"), ("PUT", "/runs/x?image=y"), ("POST", "/rpc"), ("GET", "/jobs/x/output"), ("GET", "/x")):
            with socket.create_connection(("127.0.0.1", self.a.port)) as s, context.wrap_socket(s) as t:
                self.assertEqual(t.version(), "TLSv1.3")
                t.sendall(f"{method} {path} HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}".encode())
                self.assertIn(b" 401 ", t.recv(100), path)

    def test_wrong_passwords(self):
        found = self.lab.api("POST", "/api/look", {"address": f"127.0.0.1:{self.b.port}"})[1]
        for n in range(5):
            status, r = self.lab.api("POST", "/api/endpoints", found | {"password": f"wrong password {n}"})
            self.assertEqual((status, "wrong password" in r["why"]), (409, True))
        self.assertIn("wait 60 s", r["why"])
        status, r = self.lab.api("POST", "/api/endpoints", found | {"password": self.b.password})  # the right one has to wait too
        self.assertEqual((status, "too many wrong passwords" in r["why"]), (409, True))
        self.assertEqual([l["name"] for l in self.lab.api("GET", "/api/state")[1]["links"]], ["a"])

    def test_many_wrong_passwords_at_once(self):
        """All connections are open and past the first check before the first password arrives."""
        context, lines = ssl._create_unverified_context(), []
        for n in range(30):
            t = context.wrap_socket(socket.create_connection(("127.0.0.1", self.c.port)))
            body = json.dumps({"password": self.c.password if n == 29 else f"wrong password {n}"}).encode()
            t.sendall(f"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode())
            lines.append((t, body))
        time.sleep(0.5)
        for t, body in lines:
            t.sendall(body)
            time.sleep(0.01)
        answers = [t.recv(100).split()[1] for t, _ in lines]
        self.assertEqual((answers.count(b"403"), answers.count(b"429")), (5, 25))

    def false_endpoint(self, answer):
        """Somebody's own program instead of ours. answer(method, path) gives status, headers, body."""
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                status, headers, body = answer(self.command, self.path.partition("?")[0])
                self.send_response(status)
                for k, v in ({"Content-Type": "application/json", "Content-Length": len(body)} | headers).items():
                    self.send_header(k, str(v))
                self.end_headers()
                self.wfile.write(body)
            do_GET = do_POST = do_DELETE = do_PUT = do

            def log_message(self, *a):
                pass
        folder = Path(tempfile.mkdtemp(dir=self.lab.folder))
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=x",
                        "-keyout", folder / "k", "-out", folder / "c"], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(folder / "c", folder / "k")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.handle_error = lambda *a: None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return self.lab.api("POST", "/api/look", {"address": f"127.0.0.1:{server.server_port}"})[1]

    def test_a_false_endpoint_cannot_send_the_hub_elsewhere(self):
        heard = []
        other = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=lambda: heard.append(other.accept()), daemon=True).start()
        found = self.false_endpoint(lambda m, p: (307, {"Location": f"http://127.0.0.1:{other.getsockname()[1]}/x"}, b"{}"))
        self.assertEqual(self.lab.api("POST", "/api/endpoints", found | {"password": "secret for a false one"})[0], 409)
        time.sleep(0.5)
        self.assertEqual(heard, [])

    def test_a_false_endpoint_cannot_fill_the_memory(self):
        flood = b"[" + b"1," * (150 << 20)
        pages = {"/login": json.dumps({"token": "t", "name": "false", "clock": 1}).encode(), "/status": flood}
        found = self.false_endpoint(lambda m, p: (200, {}, pages.get(p, b"{}")))
        self.assertEqual(self.lab.api("POST", "/api/endpoints", found | {"password": "secret for a false one"})[0], 200)
        time.sleep(4)
        used = sh("docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", f"compute-hub-{self.PORT}-host").stdout
        self.assertRegex(used, r"^\d\d(\.\d+)?MiB")
        self.assertNotEqual(self.lab.link("false")["state"], "online")
        pages["/status"] = json.dumps({"clock": 1, "limits": {"cpus": "many"}, "free": [], "empty": None, "jobs": 3}).encode()  # and nonsense
        time.sleep(3)
        self.assertEqual(self.lab.hub("run", "--image", "python:3.14-slim", "--on", "a", "--", "echo", "fine", cwd=self.lab.project()).stdout, "fine\n")
        self.assertEqual(self.lab.api("DELETE", "/api/endpoints/false")[0], 200)

    def test_addresses(self):
        for address, why in (("", "looks like"), ("http://x", "looks like"), ("127.0.0.1:0", "looks like"), ("127.0.0.1:99999", "looks like"), ("a b", "looks like"),
                             ("127.0.0.1:1", "no endpoint answers"), ("no-such-computer.invalid", "no endpoint answers"),
                             (f"127.0.0.1:{self.PORT}", "no endpoint answers"), (f" https://localhost:{self.a.port}/ ", "already here, as a")):
            status, r = self.lab.api("POST", "/api/look", {"address": address})
            self.assertEqual((status, why in r["why"]), (409, True), (address, r))

    def test_no_secret_is_written_down(self):
        self.lab.hub("run", "--image", "python:3.14-slim", "--", "true", cwd=self.lab.project())
        host = f"compute-hub-{self.PORT}-host"
        texts = {"logs": "".join(r.stdout + r.stderr for r in (sh("docker", "logs", host), sh("docker", "logs", self.a.container))),
                 "containers": sh("docker", "inspect", host, self.a.container).stdout,
                 "endpoint": sh("docker", "exec", self.a.container, "sh", "-c", "cat /data/*").stdout}
        for f in self.lab.folder.rglob("*"):
            if f.is_file():
                texts[str(f)] = f.read_text(errors="replace")
        self.assertGreater(len(texts), 5)
        for where, text in texts.items():
            self.assertNotIn(self.a.password, text, where)
            if not where.endswith("/key"):
                self.assertNotIn(self.lab.key(), text, where)
        self.assertEqual(oct((next((self.lab.folder / "run").glob("*/key"))).stat().st_mode & 0o777), "0o600")
        self.assertEqual(sh("docker", "exec", self.a.container, "sh", "-c", "stat -c %a /data/config.json /data/key.pem").stdout.split(), ["600", "600"])

    def test_z_another_certificate(self):
        """Somebody takes the place of the endpoint. They must not hear a password or a token."""
        folder, heard = self.lab.folder, []
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=compute-hub",
                        "-keyout", folder / "k", "-out", folder / "c"], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(folder / "c", folder / "k")
        false = socket.create_server(("127.0.0.1", 0))

        def listen():
            while True:
                try:
                    s = context.wrap_socket(false.accept()[0], server_side=True)
                    s.settimeout(3)
                    heard.append(s.recv(1000))
                except OSError:
                    pass
        threading.Thread(target=listen, daemon=True).start()
        real, self.line.target = self.line.target, false.getsockname()[1]
        self.line.mode = "cut"  # the old connection breaks
        self.lab.wait(lambda: self.lab.link("a")["state"] != "online", 30)
        self.line.mode = "open"
        self.lab.wait(lambda: self.lab.link("a")["state"] == "changed", 20)
        status, r = self.lab.api("POST", "/api/endpoints/a/login", {"password": self.a.password})
        self.assertEqual((status, "nothing was sent" in r["why"]), (409, True), r)
        self.assertEqual(self.lab.link("a")["state"], "changed")
        time.sleep(3.5)
        self.assertTrue(heard)
        self.assertEqual(set(heard), {b""})
        self.line.target = real
        self.lab.wait(lambda: self.lab.link("a")["state"] == "locked", 20)  # the real one is back, but wants the password again
        self.assertEqual(self.lab.api("POST", "/api/endpoints/a/login", {"password": self.a.password})[0], 200)

    def test_rpc(self):
        def rpc(action, **more):
            return self.lab.api("POST", "/api/endpoints/a/rpc", {"action": action} | more)
        r = self.lab.link("a")["status"]["rpc"]
        self.assertEqual((r["state"], r["build"], r["address"], r["clients"]), ("inactive", "b99999", "127.0.0.1:18590", []))
        self.assertEqual(rpc("start")[1]["rpc"]["state"], "active")
        self.lab.wait(lambda: self.lab.link("a")["status"]["rpc"]["since"], 5)
        with self.lab.wait(self.connect, 5) as s:
            status, r = rpc("stop")
            self.assertEqual((status, r["clients"]), (409, ["127.0.0.1"]))
            self.assertEqual(self.lab.link("a")["status"]["rpc"]["state"], "active")
            self.assertEqual(rpc("stop", force=True)[1]["rpc"]["state"], "inactive")
        for bad in ("restart", "enable", "", None):
            self.assertEqual(rpc(bad)[0], 409)
        self.assertEqual(sh("systemctl", "--user", "is-active", self.UNIT).stdout.strip(), "inactive")

    def connect(self):
        try:
            return socket.create_connection(("127.0.0.1", 18590))
        except OSError:
            return None

    def test_no_such_rpc_service(self):
        code = "import asyncio,json,os\nfrom compute_hub.rpc import Rpc\nprint(json.dumps(asyncio.run(Rpc('hub-no-such.service', %d).status())))" % os.getuid()
        r = json.loads(sh("docker", "exec", self.b.container, "python", "-c", code).stdout)
        self.assertEqual((r["state"], r["why"]), (None, "there is no service hub-no-such.service"))
