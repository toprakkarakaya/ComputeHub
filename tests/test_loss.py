"""Computers, hub and command that go away in the middle of a job. Times are a quarter of the real ones."""
import time

from tests.common import Endpoint, LabCase, Proxy, sh

LEASE = 5


class Loss(LabCase):
    LEASE = LEASE

    @classmethod
    def prepare(cls, lab):
        cls.a, cls.b, cls.c = Endpoint(lab, 0, "a"), Endpoint(lab, 1, "b"), Endpoint(lab, 2, "c", env={"HUB_SHORT_MEMORY": "1e15"})
        lab.start(cls.a, cls.b, cls.c)
        cls.line = Proxy(cls.a.port)
        for e, port in ((cls.a, cls.line.port), (cls.b, None), (cls.c, None)):
            assert lab.add(e, port)[0] == 200
        for name in "abc":
            lab.online(name)
        lab.api("POST", "/api/endpoints/c/takes", {"on": False})

    def setUp(self):
        if "test_zz" in self.id():  # starts with a stopped hub
            return
        self.lab.online("a")
        self.lab.wait(lambda: not self.a.containers("-a") and not self.b.containers("-a"), 20)

    def on_a(self, *options, seconds=4):
        """A job that starts on a and may go on elsewhere: b is switched off until it runs."""
        self.lab.api("POST", "/api/endpoints/b/takes", {"on": False})
        p = self.lab.popen("run", *options, "--", "sh", "-c", f"echo begin; sleep {seconds}; echo end", cwd=self.lab.project())
        try:
            self.lab.wait(self.a.containers, why="for the job")
        finally:
            self.lab.api("POST", "/api/endpoints/b/takes", {"on": True})
        return p


class One(Loss):
    PORT = 18540

    def gone_and_again(self, mode):
        p = self.on_a(seconds=30)
        self.addCleanup(p.communicate)
        self.addCleanup(p.kill)
        self.line.mode, cut = mode, time.monotonic()
        try:
            self.lab.wait(lambda: not self.a.containers(), LEASE + 4, "for the old job to end by itself")
            ended = time.monotonic() - cut
            self.assertFalse(self.b.containers())  # not yet
            self.lab.wait(self.b.containers, 2 * LEASE + 40, "for the job on b")
            again = time.monotonic() - cut
        finally:
            self.line.mode = "open"
        print(f"\n{mode}: ended after {ended:.1f} s, again after {again:.1f} s", flush=True)
        self.assertGreater(again, ended)
        self.assertGreater(again, 2 * LEASE - 1)  # the last word from a was up to a second before
        self.lab.online("a")  # logs in again by itself

    def test_cable_out(self):
        self.gone_and_again("cut")

    def test_only_the_answers_are_lost(self):
        self.gone_and_again("one way")

    def test_short_break_is_no_loss(self):
        p = self.on_a(seconds=4)
        self.line.mode = "cut"
        time.sleep(LEASE / 2)
        self.line.mode = "open"
        out, err = p.communicate()
        self.assertEqual((p.returncode, out, "lost" in err), (0, "begin\nend\n", False), err)

    def test_the_job_ends_well_elsewhere(self):
        p = self.on_a(seconds=8)
        self.line.mode = "cut"
        try:
            out, err = p.communicate(timeout=60)
        finally:
            self.line.mode = "open"
        self.assertEqual((p.returncode, out), (0, "begin\nbegin\nend\n"), err)
        self.assertIn("a was lost while it ran. It runs again from the start", err)
        self.assertIn("running on b", err)


class Two(Loss):
    PORT = 18550

    def test_no_retry(self):
        p = self.on_a("--no-retry", seconds=30)
        self.line.mode = "cut"
        try:
            _, err = p.communicate(timeout=60)
        finally:
            self.line.mode = "open"
        self.assertEqual((p.returncode, "a was lost while it ran" in err), (125, True), err)

    def test_the_endpoint_is_killed(self):
        p = self.on_a(seconds=5)
        sh("docker", "kill", self.a.container)
        out, err = p.communicate(timeout=60)
        self.assertEqual((p.returncode, out), (0, "begin\nbegin\nend\n"), err)
        self.assertEqual(self.lab.link("a")["state"], "off")
        sh("docker", "start", self.a.container)
        self.lab.online("a")
        self.assertFalse(self.a.containers("-a"))

    def test_the_command_is_killed(self):
        p = self.on_a(seconds=60)
        p.kill()
        p.communicate()
        self.lab.wait(lambda: not self.a.containers("-a"), 5)

    def test_ctrl_c(self):
        p = self.on_a(seconds=60)
        p.send_signal(2)
        p.communicate()
        self.assertEqual(p.returncode, 130)
        self.lab.wait(lambda: not self.a.containers("-a"), 5)

    def test_short_memory_ends_the_newest_job(self):
        self.lab.api("POST", "/api/endpoints/c/takes", {"on": True})
        r = self.lab.hub("run", "--on", "c", "--no-retry", "--", "sleep", "30", cwd=self.lab.project())
        self.lab.api("POST", "/api/endpoints/c/takes", {"on": False})
        self.assertEqual((r.returncode, "ran short of memory" in r.stderr), (125, True), r.stderr)

    def test_y_lock(self):
        p = self.on_a(seconds=60)
        self.assertEqual(self.lab.api("POST", "/api/lock", {})[0], 200)
        _, err = p.communicate(timeout=10)
        self.assertEqual((p.returncode, "the hub was locked" in err), (125, True), err)
        self.assertFalse(self.a.containers("-a"))
        self.lab.wait(lambda: self.lab.link("a")["state"] == "locked", 5)
        began, folder = time.monotonic(), self.lab.project(jobs="x true\ny true\n")
        r = self.lab.hub("batch", "--give-up", "3s", "jobs", cwd=folder)
        self.assertEqual((r.returncode, r.stdout.count("(exit 125, never started): no computer was on for 3 s")), (125, 2), r.stdout + r.stderr)
        self.assertLess(time.monotonic() - began, 12)
        self.assertEqual((folder / "hub-out/not-done").read_text(), "x true\ny true\n")
        waiting = self.lab.popen("run", "--give-up", "60s", "--on", "a", "--", "echo", "after all", cwd=self.lab.project())
        self.lab.wait(lambda: "a: password needed" in waiting.stderr.readline())
        for e in (self.a, self.b):
            self.assertEqual(self.lab.api("POST", f"/api/endpoints/{e.name}/login", {"password": e.password})[0], 200)
        self.assertEqual(waiting.communicate(timeout=20)[0], "after all\n")

    def test_z_the_hub_stops(self):
        p = self.on_a(seconds=60)
        self.assertEqual(self.lab.hub("down").returncode, 0)
        _, err = p.communicate(timeout=10)
        self.assertEqual((p.returncode, "the hub was stopped" in err), (125, True), err)
        self.assertFalse(self.a.containers("-a"))
        self.assertIn("hub is not running", self.lab.hub("ps").stderr)
        folder = self.lab.project(jobs="# all\nx true\n")
        r = self.lab.hub("batch", "jobs", cwd=folder)
        self.assertEqual((r.returncode, (folder / "hub-out/not-done").read_text()), (125, "x true\n"), r.stderr)

    def test_zz_the_hub_is_killed(self):
        self.lab.up()
        for e in (self.a, self.b):
            self.lab.wait(lambda: self.lab.link(e.name)["state"] == "locked")  # it knows the computers, but no password
            self.assertEqual(self.lab.api("POST", f"/api/endpoints/{e.name}/login", {"password": e.password})[0], 200)
        self.lab.online("a")
        p = self.on_a(seconds=60)
        sh("docker", "kill", f"compute-hub-{self.PORT}-host")
        _, err = p.communicate(timeout=10)
        self.assertEqual((p.returncode, "the hub went away" in err), (125, True), err)
        self.lab.wait(lambda: not self.a.containers("-a"), LEASE + 4)
        self.lab.up()

