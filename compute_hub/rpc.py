"""State, start and stop of one llama.cpp RPC server that runs as a systemd service of a user.
Never connects to its port: it serves one client at a time, so a check could block a running model."""
import asyncio
import re
import socket
from pathlib import Path


def clients(port, tables=("/proc/net/tcp", "/proc/net/tcp6")):
    """Addresses that are connected to this port of this computer."""
    found = set()
    for table in tables:
        try:
            lines = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            _, local, remote, state = line.split()[:4]
            if state == "01" and int(local.split(":")[1], 16) == port:
                raw = bytes.fromhex(remote.split(":")[0])
                raw = b"".join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4))
                address = socket.inet_ntop(socket.AF_INET if len(raw) == 4 else socket.AF_INET6, raw)
                found.add(address.removeprefix("::ffff:"))
    return sorted(found)


class Rpc:
    def __init__(self, unit, uid):
        self.unit, self.uid = unit, uid

    async def _systemctl(self, *args, patience=5):
        run = f"/run/user/{self.uid}"
        try:
            p = await asyncio.create_subprocess_exec(
                "systemctl", "--user", *args, user=self.uid, group=self.uid, extra_groups=[], stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env={"XDG_RUNTIME_DIR": run, "PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        except OSError as e:
            return 1, "", str(e)
        try:
            out, err = await asyncio.wait_for(p.communicate(), patience)
        except TimeoutError:
            p.kill()
            await p.wait()
            return 1, "", "systemd did not answer"
        return p.returncode, out.decode(errors="replace"), err.decode(errors="replace").strip()

    async def status(self):
        code, out, err = await self._systemctl("show", self.unit, "--timestamp=unix", "-p", "LoadState,ActiveState,Result,ExecStart,ActiveEnterTimestamp")
        s = {"unit": self.unit, "state": None, "build": None, "address": None, "since": None, "clients": [], "why": None}
        if code:
            return s | {"why": err or "systemd did not answer"}
        v = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        if v.get("LoadState") != "loaded":
            return s | {"why": f"there is no service {self.unit}"}
        command = re.search(r"argv\[\]=(.*?) ;", v.get("ExecStart", ""))
        command = command[1] if command else ""
        build = re.search(r"/(b\d+)/", command)
        host, port = (re.search(rf"\s(?:{a})[ =](\S+)", command) for a in ("-H|--host", "-p|--port"))
        port = int(port[1]) if port and port[1].isdigit() else 50052
        state = v.get("ActiveState")
        if v.get("ActiveEnterTimestamp", "").startswith("@") and state == "active":
            s["since"] = int(v["ActiveEnterTimestamp"][1:])
        if state == "failed":
            s["why"] = f"it ended by itself ({v.get('Result')})"
        return s | {"state": state, "build": build and build[1], "address": f"{host[1] if host else '127.0.0.1'}:{port}", "clients": clients(port)}

    async def do(self, action):
        """"start" or "stop". Returns None or what went wrong."""
        assert action in ("start", "stop")
        code, _, err = await self._systemctl(action, self.unit, patience=30)
        return (err or "systemd refused") if code else None
