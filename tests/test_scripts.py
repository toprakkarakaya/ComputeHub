"""update.sh against a stand-in for GitHub, with a hub and an endpoint of its own: python3 -m unittest tests.test_scripts"""
import shutil
import unittest
from pathlib import Path

from tests.common import ROOT, Endpoint, Lab, sh


class Update(unittest.TestCase):
    PORT = 18600

    def setUp(self):
        self.lab = Lab(self.PORT)
        self.addCleanup(self.lab.close)
        f = self.lab.folder
        shutil.copytree(ROOT, f / "work", ignore=shutil.ignore_patterns(".git", "__pycache__", "hub-out"))
        self.git(f / "work", "init", "-q", "-b", "main")
        self.git(f / "work", "add", "-A")
        self.git(f / "work", "commit", "-qm", "first")
        sh("git", "clone", "-q", "--bare", f / "work", f / "github.git", check=True)
        sh("git", "clone", "-q", f / "github.git", f / "copy", check=True)
        self.env = self.lab.env | {"HUB_REPO": str(f / "github.git"), "HUB_ENDPOINT_ID": f"test{self.PORT}u", "DISPLAY": "", "WAYLAND_DISPLAY": ""}

    def git(self, folder, *args):
        return sh("git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@t", *args, check=True).stdout

    def update(self, *args):
        return sh(self.lab.folder / "copy/update.sh", *args, env=self.env)

    def publish(self, change):
        """A new commit on the stand-in, that also changes update.sh itself at its top."""
        work = self.lab.folder / "work"
        script = (work / "update.sh").read_text().split("\n", 1)
        (work / "update.sh").write_text(script[0] + "\n" + "# a longer comment that moves everything below\n" * 50 + script[1])
        (work / "new").write_text(change)
        self.git(work, "add", "-A")
        self.git(work, "commit", "-qm", change)
        self.git(work, "push", "-q", self.lab.folder / "github.git", "main")

    def test_up_to_date_changes_and_commits_of_its_own(self):
        r = self.update()
        self.assertEqual((r.returncode, r.stdout.startswith("Up to date: ")), (0, True), r.stdout + r.stderr)
        self.publish("second")
        copy = self.lab.folder / "copy"
        (copy / "hub").write_text((copy / "hub").read_text() + "\n")
        r = self.update()
        self.assertEqual((r.returncode, "changes of its own" in r.stdout, (copy / "new").exists()), (1, True, False), r.stdout)
        self.git(copy, "commit", "-qam", "own")
        r = self.update()
        self.assertEqual((r.returncode, "commits that are not on GitHub" in r.stdout), (1, True), r.stdout)

    def test_update_restarts_what_runs_here(self):
        r = self.update()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.publish("second")
        r = self.update()
        self.assertEqual((r.returncode, "to " in r.stdout, "nothing was restarted" in r.stdout), (0, True, True), r.stdout + r.stderr)
        self.assertEqual((self.lab.folder / "copy/new").read_text(), "second")

        e = Endpoint(self.lab, 0, "u")
        e.env["HUB_ENDPOINT_ID"] = self.env["HUB_ENDPOINT_ID"]
        e.container = f"compute-hub-endpoint-{e.env['HUB_ENDPOINT_ID']}"
        self.lab.start(e)
        old_key = self.lab.key()
        started = lambda name: sh("docker", "inspect", "-f", "{{.State.StartedAt}}", name).stdout
        before = started(e.container)
        self.publish("third")
        r = self.update("--now")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Restarting the endpoint", r.stdout)
        self.assertIn("Restarting the host", r.stdout)
        self.assertNotEqual(started(e.container), before)
        self.assertNotEqual(self.lab.key(), old_key)
        self.assertEqual(self.lab.hub("ps").returncode, 0)


class Install(unittest.TestCase):
    PORT = 18620

    def test_host_and_endpoint_in_a_new_home(self):
        lab = Lab(self.PORT)
        self.addCleanup(lab.close)
        home, stubs = lab.folder / "home", lab.folder / "stubs"
        home.mkdir()
        stubs.mkdir()
        (stubs / "systemctl").write_text("#!/bin/sh\necho enabled\n")  # Docker starts with this computer already
        (stubs / "systemctl").chmod(0o755)
        e = Endpoint(lab, 0, "i")
        lab.endpoints = [e]
        env = lab.env | e.env | {"HOME": str(home), "PATH": f"{stubs}:{lab.env['PATH']}", "DISPLAY": "", "WAYLAND_DISPLAY": "",
                                 "HUB_REPO": str(ROOT)}
        # from a folder without the repository: it is downloaded to ~/ComputeHub
        shutil.copy(ROOT / "install.sh", lab.folder / "install.sh")
        r = sh(lab.folder / "install.sh", "--host", "--endpoint", *e.options, env=env, input=e.password + "\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Downloaded to ~/ComputeHub", r.stdout)
        self.assertIn("This computer is an endpoint now", r.stdout)
        self.assertEqual((home / ".local/bin/hub").resolve(), home / "ComputeHub/hub")
        self.assertIn("started", r.stderr)
        e.fingerprint = next(l for l in r.stdout.splitlines() if "Fingerprint" in l).split(None, 1)[1].replace(" ", "")
        self.assertEqual(lab.add(e)[0], 200)


if __name__ == "__main__":
    unittest.main()
