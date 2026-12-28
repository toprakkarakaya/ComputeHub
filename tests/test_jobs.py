"""Jobs from start to end, with a hub and two endpoints on this PC. In two groups that can run at the same time: tests/run.sh"""
import hashlib
import json
import os
import secrets
import socket
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tests.common import IMAGE, TwoEndpoints, sh


class One(TwoEndpoints):
    PORT = 18500

    def test_output_and_exit_code_come_back_exactly(self):
        code = "import os,sys;[(os.write(1,bytes(range(256))*50),os.write(2,b'e\\xff\\r\\n')) for _ in range(100)];os.write(1,b'no newline');sys.exit(7)"
        r = self.run_("--", "python", "-c", code, text=False)
        self.assertEqual(r.returncode, 7)
        self.assertEqual(r.stdout, bytes(range(256)) * 5000 + b"no newline")
        self.assertEqual(b"".join(l for l in r.stderr.splitlines(True) if not l.startswith(b"hub:")), b"e\xff\r\n" * 100)

    def test_much_output(self):
        r = self.run_("--", "python", "-c", "import os\nfor i in range(3000): os.write(1, i.to_bytes(4)*2500)", text=False)
        want = b"".join(i.to_bytes(4) * 2500 for i in range(3000))
        self.assertEqual((len(r.stdout), hashlib.sha256(r.stdout).digest()), (len(want), hashlib.sha256(want).digest()))

    def test_output_is_live(self):
        p = self.lab.popen("run", "--", "sh", "-c", "echo first; sleep 6; echo second", cwd=self.lab.project())
        began = time.monotonic()
        self.assertEqual(p.stdout.readline(), "first\n")
        first = time.monotonic() - began
        self.assertEqual(p.stdout.readline(), "second\n")
        self.assertGreater(time.monotonic() - began - first, 4)
        p.communicate()

    def test_limits(self):
        r = self.run_("--time", "2", "--", "sleep", "60")
        self.assertEqual((r.returncode, "after its time of 2 s" in r.stderr), (124, True), r.stderr)
        r = self.run_("--memory", "50m", "--", "python", "-c", "x = bytearray(200 << 20)")
        self.assertEqual((r.returncode, "more than its 50 MB of memory" in r.stderr), (137, True), r.stderr)
        r = self.run_("--cpus", "1", "--", "sh", "-c", "cat /sys/fs/cgroup/cpu.max /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.swap.max /sys/fs/cgroup/pids.max")
        self.assertEqual(r.stdout.split(), ["100000", "100000", str(64 << 20), "0", "4096"])

    def test_switched_off(self):
        self.lab.api("POST", "/api/endpoints/a/takes", {"on": False})
        try:
            p = self.lab.project(jobs="".join(f"j{i} true\n" for i in range(8)))
            self.assertNotIn(", a)", self.lab.hub("batch", "jobs", cwd=p).stdout)
        finally:
            self.lab.api("POST", "/api/endpoints/a/takes", {"on": True})

    def test_an_image_that_exists_only_here(self):
        """The endpoints share Docker with this PC, so a stand-in for docker says that the image is another one, and hands out a file."""
        name, bin_ = f"hub-test-{self.PORT}", self.lab.folder / "bin"
        bin_.mkdir()
        for version in ("one", "two"):
            sh("docker", "build", "-q", "-t", name, "-", input=f'FROM {IMAGE}\nRUN echo {version} > /version\nUSER nobody\nENTRYPOINT ["env", "VIA=entry"]\n')
            sh("docker", "save", "-o", self.lab.folder / f"{version}.tar", name)
            sh("docker", "rmi", "-f", name)
        env = self.lab.env | {"PATH": f"{bin_}:{os.environ['PATH']}"}
        for n, (version, sent) in enumerate((("one", True), ("one", False), ("two", True))):  # every build has another Id, also without a change
            about = json.dumps([{"Id": f"sha256:{n}", "RootFS": {"Layers": [version]}, "Config": {"User": "nobody"}}])
            (bin_ / "docker").write_text(f"#!/bin/sh\n[ \"$1\" = save ] && exec cat {self.lab.folder}/{version}.tar\necho '{about}'\n")
            (bin_ / "docker").chmod(0o755)
            r = self.run_("--send-image", "--image", name, "--on", "a", "--", "sh", "-c", "cat /version; echo $VIA; id -u; touch new", env=env)
            self.assertEqual((r.returncode, r.stdout), (0, f"{version}\nentry\n0\n"), r.stderr)
            self.assertEqual("sending the image" in r.stderr, sent, r.stderr)
        self.assertEqual(sh("docker", "images", "-q", name).stdout.count("\n"), 1)
        sent = json.loads(sh("docker", "exec", self.a.container, "cat", "/data/sent.json").stdout)
        self.assertEqual((sent[""], list(sent)), ([], ["", name + ":latest"]))
        r = self.run_("--send-image", "--image", name, "--on", "b", "--", "true")  # b shares Docker with this PC, so it has the image already
        self.assertEqual((r.returncode, "sending the image" in r.stderr), (0, False), r.stderr)
        sh("docker", "rmi", "-f", name)

    def test_port_in_use(self):
        r = self.lab.hub("up", "--no-page")
        self.assertIn("running already", r.stderr)
        with socket.create_server(("127.0.0.1", self.PORT + 9)):
            r = self.lab.hub("up", "--no-page", env=self.lab.env | {"HUB_PORT": str(self.PORT + 9)})
        self.assertEqual((r.returncode, "address already in use" in r.stderr), (125, True), r.stderr)

    def test_zz_nothing_is_left(self):
        self.nothing_left()


class Two(TwoEndpoints):
    PORT = 18520

    def test_caps_from_the_page(self):
        self.assertEqual(self.lab.api("POST", "/api/endpoints/a/caps", {"cpus": 1, "memory": "100m", "vram": None})[0], 200)
        try:
            s = self.lab.link("a")["status"]
            self.assertEqual((s["limits"]["cpus"], s["ceiling"]["cpus"], s["limits"]["memory"], s["free"]["cpus"]), (1, 4, 100 << 20, 1))
            r = self.run_("--on", "a", "--cpus", "2", "--", "true")
            self.assertEqual((r.returncode, "a: has 1 threads for jobs" in r.stderr), (125, True), r.stderr)
            self.assertEqual(self.run_("--on", "a", "--", "true").returncode, 0)
            saved = json.loads(next((self.lab.folder / "state").glob("*/endpoints.json")).read_text())
            self.assertEqual(next(e for e in saved if e["name"] == "a")["caps"], {"cpus": 1, "memory": 100 << 20, "vram": None})
            self.assertEqual(self.lab.api("POST", "/api/endpoints/a/caps", {"cpus": 0})[0], 409)
            self.assertEqual(self.lab.api("POST", "/api/endpoints/a/caps", {"memory": "lots"})[0], 400)
        finally:
            self.assertEqual(self.lab.api("POST", "/api/endpoints/a/caps", {})[0], 200)
        self.assertEqual(self.lab.link("a")["status"]["limits"]["cpus"], 4)

    def test_finished_jobs_can_be_removed(self):
        self.assertEqual(self.run_("--name", "gone", "--", "echo", "x").returncode, 0)
        p = self.lab.project(jobs="quick echo y\nslow sleep 30\n")
        batch = self.lab.popen("batch", "jobs", cwd=p)
        try:
            finished = lambda name: next((j for j in self.lab.api("GET", "/api/state")[1]["finished"] if j["name"] == name), None)
            gone, quick = finished("gone"), self.lab.wait(lambda: finished("quick"))
            self.assertEqual(gone["command"], "echo x")
            output = next((self.lab.folder / "state").glob(f"*/temporary/outputs/{gone['id']}.1"))
            self.assertEqual(self.lab.api("POST", "/api/jobs/forget", {"ids": [gone["id"], quick["id"], "nope"]}), (200, {"forgotten": 1, "kept": 1}))
            self.assertEqual((finished("gone"), output.exists(), finished("quick")["id"]), (None, False, quick["id"]))
        finally:
            self.lab.hub("stop", "slow")
            batch.communicate()

    def test_runs_that_start_together(self):
        def begin(_):
            name = secrets.token_hex(16)
            (next((self.lab.folder / "state").glob("*/temporary")) / f"{name}.snapshot").write_bytes(b"x")
            job = {"command": ["x" * 2000], "cpus": 99, "memory": 1 << 30, "time": 9}
            q = urllib.request.Request(f"http://127.0.0.1:{self.PORT}/api/runs", json.dumps(
                {"image": "x", "snapshot": name, "jobs": [job | {"name": f"j{i}"} for i in range(500)]}).encode(), {"Authorization": f"Bearer {self.lab.key()}"})
            with urllib.request.urlopen(q) as r:
                events = [json.loads(l) for l in [r.readline() for _ in range(501)] if l.strip()]
            return events[0]["run"], sum(e["event"] == "done" for e in events)
        with ThreadPoolExecutor(6) as pool:
            runs = list(pool.map(begin, range(6)))
        self.assertEqual((len({r for r, _ in runs}), {n for _, n in runs}), (6, {500}))

    def test_a_refused_run_leaves_no_snapshot(self):
        r = self.run_("--memory", "8m", "--", "true")
        self.assertEqual((r.returncode, "at least 16 MB" in r.stderr), (125, True), r.stderr)
        self.assertEqual(list((self.lab.folder / "state").rglob("*.snapshot")), [])

    def test_too_many_files(self):
        """Holes in a file cost nothing there, but would fill the disk here."""
        r = self.run_("-o", "big", "--time", "3m", "--", "truncate", "-s", "1T", "big", env=self.lab.env)
        self.assertEqual((r.returncode, "more than 200 MB of files" in r.stderr), (125, True), r.stderr)
        self.assertEqual(list((self.lab.folder / "state").rglob("*.tar")), [])

    def test_files_come_back_and_overwrite_nothing(self):
        p = self.lab.project(result__txt="mine")
        r = self.run_("-o", "result.txt", "-o", "report/", "-o", "deep/er/x", "-o", "/tmp/y", "-o", "nothing", "--", "sh", "-c",
                      "echo new > result.txt; mkdir -p report/sub deep/er; echo 1 > report/sub/one; ln -s /etc/passwd report/link; echo x > deep/er/x; echo y > /tmp/y; exit 3", folder=p)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("there is no nothing to bring back", r.stderr)
        out = p / "hub-out/run"
        self.assertEqual([(out / f).read_text() for f in ("result.txt", "report/sub/one", "deep/er/x", "tmp/y")], ["new\n", "1\n", "x\n", "y\n"])
        self.assertFalse(os.path.lexists(out / "report/link"))  # points out of the folder
        self.assertEqual((p / "result.txt").read_text(), "mine")
        self.assertEqual(self.run_("-o", "../x", "--", "true", folder=p).returncode, 125)

    def test_snapshot(self):
        p = self.lab.project(a__png="", keep__txt="k")
        odd = ["with space", "ünï-日本", "new\nline", "quote'\"$x", "-dash", os.fsdecode(b"not-utf8-\xff"), "l" * 200]
        for name in odd:
            (p / name).write_text(name[:3])
        (p / "empty").mkdir()
        (p / "run.sh").write_text("#!/bin/sh\necho ran")
        (p / "run.sh").chmod(0o755)
        (p / "link").symlink_to("keep.txt")
        (p / "broken").symlink_to("nowhere")
        for d in (".git", "hub-out", "node_modules", "sub/node_modules", "sub/hub-out", "d" * 90 + "/" + "e" * 90):
            (p / d).mkdir(parents=True)
            (p / d / "f").write_text("f")
        s = socket.socket(socket.AF_UNIX)
        os.chdir(p)
        s.bind("socket")
        code = "import os,json;print(json.dumps(sorted(os.fsencode(os.path.relpath(os.path.join(d,x),'.')).hex() for d,ds,fs in os.walk('.') for x in ds+fs)))"
        r = self.run_("--ignore", "*.png", "--ignore", "node_modules", "--", "python", "-c", code, folder=p)
        s.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        want = odd + ["hub.toml", "keep.txt", "empty", "run.sh", "link", "broken", "sub", "sub/hub-out", "sub/hub-out/f", "d" * 90, "d" * 90 + "/" + "e" * 90, "d" * 90 + "/" + "e" * 90 + "/f"]
        self.assertEqual({bytes.fromhex(x) for x in json.loads(r.stdout)}, {os.fsencode(x) for x in want})
        r = self.run_("--", "sh", "-c", "./run.sh; cat link; readlink broken; id -u", folder=p)
        self.assertEqual(r.stdout, "ran\nknowhere\n0\n")

    def test_every_job_has_its_own_copy_of_the_start(self):
        p = self.lab.project(f="start\n", jobs="".join(f"j{i} cat f; echo changed > f; sleep 1\n" for i in range(10)))
        run = self.lab.popen("batch", "--cpus", "1", "jobs", cwd=p)
        self.lab.wait(lambda: self.a.containers() or self.b.containers())
        (p / "f").write_text("edited meanwhile\n")
        out, err = run.communicate()
        self.assertEqual(run.returncode, 0, out + err)
        self.assertEqual({(p / f"hub-out/j{i}.log").read_text() for i in range(10)}, {"start\n"})
        self.assertIn("10 ok, 0 failed", out)
        self.assertTrue(", a)" in out and ", b)" in out, out)  # both helped

    def test_a_list_of_jobs(self):
        lines = ["# comment", "", "good echo hi; sleep 0.5; echo err >&2", "bad echo reason; exit 4\r", '{"name": "json", "command": ["printf", "%s", "a  b"], "on": "b", "env": {"X": "1"}}',
                 '{"name": "shell", "command": "echo $X$Y", "env": {"X": "1"}, "outputs": ["hub.toml"]}']
        p = self.lab.project()
        (p / "jobs").write_bytes("\n".join(lines).encode())
        r = self.lab.hub("batch", "-e", "Y=2", "jobs", cwd=p)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertRegex(r.stdout, r"(?m)^ok   good \(\d+ s, [ab]\)$")
        self.assertRegex(r.stdout, r"(?m)^BAD  bad \(exit 4, \d+ s, [ab]\)\n     reason$")
        self.assertRegex(r.stdout, r"(?m)^ok   json \(\d+ s, b\)$")
        self.assertIn("3 ok, 1 failed", r.stdout)
        self.assertEqual((p / "hub-out/not-done").read_text(), "")  # "bad" failed, but it was done
        self.assertEqual([(p / f"hub-out/{n}.log").read_text() for n in ("good", "json", "shell")], ["hi\nerr\n", "a  b", "12\n"])
        self.assertTrue((p / "hub-out/shell/hub.toml").exists())
        for text, why in (("x true\nx true", "two jobs are called x"), ("x", "line 1: a name and a command"), ("a/b true", "is not a name"),
                          ('{"name": "x"}', "line 1"), ('{"name": "x", "command": "y", "cpu": 1}', "'cpu' is not a setting"), ("", "no job in it")):
            (p / "jobs").write_text(text)
            r = self.lab.hub("batch", "jobs", cwd=p)
            self.assertEqual((r.returncode, why in r.stderr), (125, True), r.stderr)

    def test_too_much_output(self):
        r = self.run_("--", "python", "-c", "import os\nwhile True: os.write(1, b'x' * 65536)", text=False)
        self.assertEqual((r.returncode, b"printed more than 256 MB" in r.stderr), (125, True), r.stderr)
        self.assertGreater(len(r.stdout), 250 << 20)

    def test_a_job_is_locked_in(self):
        p = self.lab.popen("run", "--name", "locked", "--", "sh", "-c", "grep -E 'CapEff|CapBnd|NoNewPrivs|Seccomp:' /proc/self/status; ls /var/run/docker.sock /run/user; mount | grep -c /home; sleep 5", cwd=self.lab.project())
        i = self.lab.wait(lambda: self.a.containers() + self.b.containers())[0]
        about = json.loads(sh("docker", "inspect", i).stdout)[0]
        out, err = p.communicate()
        status = dict(l.split(":\t") for l in out.splitlines() if ":\t" in l)
        self.assertEqual((status["NoNewPrivs"], status["Seccomp"], status["CapEff"]), ("1", "2", "00000000000004fb"))
        self.assertEqual(err.count("No such file"), 2, err)
        h = about["HostConfig"]
        self.assertEqual((h["Privileged"], h["Binds"], about["Mounts"], h["PidMode"], h["IpcMode"], h["CapDrop"], h["Devices"]), (False, None, [], "", "private", ["ALL"], None))
        self.assertTrue(h["NetworkMode"].startswith("compute-hub-"))
        r = self.run_("--offline", "--", "python", "-c", "import socket; socket.create_connection(('1.1.1.1', 53), 3)")
        self.assertIn("Network is unreachable", r.stderr)

    def test_what_cannot_work_says_so(self):
        r = self.run_("--", "no-such-command")
        self.assertEqual((r.returncode, "no-such-command" in r.stderr), (127, True), r.stderr)
        r = self.run_("--image", "localhost:1/no/image", "--", "true")
        self.assertEqual((r.returncode, "no computer can run it" in r.stderr), (125, True), r.stderr)
        r = self.run_("--image", "Bad Name", "--", "true")
        self.assertEqual((r.returncode, "not the name of an image" in r.stderr), (125, True), r.stderr)
        r = self.run_("--cpus", "5", "--", "true")
        self.assertEqual((r.returncode, "a: has 4 threads for jobs; b: has 4 threads for jobs" in r.stderr), (125, True), r.stderr)
        r = self.run_("--on", "c", "--", "true")
        self.assertEqual((r.returncode, "there is no computer called c" in r.stderr), (125, True), r.stderr)
        r = self.run_("--gpu", "--on", "a", "--", "true")
        self.assertEqual((r.returncode, "no graphics card for jobs" in r.stderr), (125, True), r.stderr)
        r = self.run_("--send-image", "--image", "not/here", "--", "true")
        self.assertEqual((r.returncode, "no image not/here on this computer" in r.stderr), (125, True), r.stderr)
        for toml, why in (("imag = 'x'", "'imag' is not a setting"), ("image = 3", "image cannot be 3"), ("image =", "hub.toml"), ("cpus = 1", "which image?")):
            r = self.run_("--", "true", folder=self.lab.project(hub__toml=toml))
            self.assertEqual((r.returncode, why in r.stderr), (125, True), r.stderr)

    def test_waiting_and_stopping(self):
        p = self.lab.project()
        first = self.lab.popen("run", "--on", "a", "--cpus", "4", "--name", "first", "--", "sleep", "60", cwd=p)
        self.lab.wait(self.a.containers)
        second = self.lab.popen("run", "--on", "a", "--cpus", "4", "--name", "second", "--", "echo", "done", cwd=p)
        self.lab.wait(lambda: "a: 0 threads free, 4 needed" in second.stderr.readline(), why="for the reason")
        self.assertRegex(self.lab.hub("ps").stdout, r"(?s)a +on, 0 threads.*1 running, 1 waiting.*first +running +a")
        self.assertEqual(self.lab.hub("stop", "first").returncode, 0)
        self.assertIn("stopped", first.communicate()[1])
        self.assertEqual((first.returncode, second.communicate()[0], second.returncode), (130, "done\n", 0))
        self.assertEqual(self.lab.hub("logs", "second").stdout, "done\n")
        self.assertIn("there is no job x", self.lab.hub("logs", "x").stderr)

    def test_zz_nothing_is_left(self):
        self.nothing_left()
