"""The Docker Engine API over its socket, as far as it is needed here."""
import json

import aiohttp

NEWEST = (1, 52)  # what this was tested with; an older Docker gets its own version


class DockerError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Docker:
    async def open(self, socket="/var/run/docker.sock"):
        self.http = aiohttp.ClientSession(connector=aiohttp.UnixConnector(socket, limit=0), timeout=aiohttp.ClientTimeout(total=None))
        self.base = "http://docker"
        version = tuple(int(x) for x in (await self.call("GET", "/version"))["ApiVersion"].split("."))
        self.base += "/v%d.%d" % min(version, NEWEST)

    async def close(self):
        await self.http.close()

    async def stream(self, method, path, **kw):
        """The answer, still open. The caller closes it: async with await docker.stream(...)"""
        if "filters" in (params := kw.get("params") or {}):
            params["filters"] = json.dumps(params["filters"])
        r = await self.http.request(method, self.base + path, **kw)
        if r.status >= 400:
            async with r:
                body = await r.text()
            try:
                body = json.loads(body)["message"]
            except (ValueError, KeyError, TypeError):
                pass
            raise DockerError(r.status, body)
        return r

    async def call(self, method, path, missing_ok=False, **kw):
        try:
            async with await self.stream(method, path, **kw) as r:
                body = await r.read()
        except DockerError as e:
            if missing_ok and e.status in (304, 404, 409):
                return None
            raise
        return json.loads(body) if body and r.content_type == "application/json" else None

    async def progress(self, method, path, **kw):
        """For pull and load: they answer 200 and report errors in the stream."""
        async with await self.stream(method, path, **kw) as r:
            buffer = b""
            async for chunk in r.content.iter_any():
                buffer += chunk
                *lines, buffer = buffer.split(b"\n")
                for line in lines:
                    if line.strip() and "error" in (step := json.loads(line)):
                        raise DockerError(500, step["error"])
            if buffer.strip() and "error" in (step := json.loads(buffer)):
                raise DockerError(500, step["error"])
