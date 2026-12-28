"""Which job starts where, and why one has to wait. Nothing here reads, writes or connects."""
import re

GB = 1 << 30
MIN_DISK = 5 * GB  # less free: no new jobs
PATIENCE = 300  # after so many seconds of being overtaken, a computer is kept free for a large job
SKIPPED = {"off": "off", "locked": "password needed", "changed": "certificate changed, see the page"}


def text(size):
    return f"{size / GB:.1f} GB" if size >= GB or not size else f"{size / (1 << 20):.0f} MB"


def _parse(value, units, what):
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*", str(value))
    if not m or m[2].lower() not in units:
        raise ValueError(f"{value!r} is not {what}")
    return int(float(m[1]) * units[m[2].lower()])


def parse_size(value):
    units = {"": 1, "b": 1}
    for i, letter in enumerate("kmgt", 1):
        units |= dict.fromkeys((letter, letter + "b", letter + "ib"), 1024 ** i)
    return _parse(value, units, "a size like 512m or 4g")


def parse_time(value):
    return _parse(value, {"": 1, "s": 1, "m": 60, "h": 3600}, "a time like 90s, 20m or 2h")


def room(threads, busy, limit_cpus, available, limit_memory, keep, jobs):
    """What is free for jobs. jobs = (cpus, memory, memory it uses now) of those that run."""
    cpus = limit_cpus - sum(j[0] for j in jobs)
    if busy is not None:
        cpus = min(cpus, round(threads * (1 - busy), 1))
    memory = 0
    if available is not None:  # what jobs may still take up to their limits is not free
        memory = min(limit_memory - sum(j[1] for j in jobs), available - sum(max(0, j[1] - j[2]) for j in jobs) - keep)
    return {"cpus": max(0, cpus), "memory": max(0, memory)}


def capped(limits, free, empty, caps, used=(0, 0)):
    """Limits, free and empty room as the queue sees them, with the caps set on the page: cpus, memory, vram, None = the computer's own.
    used = (cpus, memory) of the hub's jobs there. A cap never raises what the computer itself allows."""
    limits, free, empty = dict(limits), dict(free), dict(empty)
    for k, u in zip(("cpus", "memory"), used):
        if caps.get(k) is not None:
            limits[k] = min(limits[k], caps[k])
            free[k] = max(0, min(free[k], caps[k] - u))
            empty[k] = min(empty[k], caps[k])
    if caps.get("vram") is not None:  # Docker cannot hold a job to it: it only keeps larger asks away
        for d in (limits, free, empty):
            d["vram"] = min(d["vram"], caps["vram"])
            d["cards"] = d["cards"] if caps["vram"] else 0
    return limits, free, empty


def why_not(free, job):
    """Why this job cannot start with so much free, or None."""
    if free["disk"] is None or free["disk"] < MIN_DISK:
        return f"only {text(free['disk'] or 0)} of disk free"
    if job.cpus > free["cpus"]:
        return f"{free['cpus']:g} threads free, {job.cpus:g} needed"
    if job.memory > free["memory"]:
        return f"{text(free['memory'])} of memory free for jobs, {text(job.memory)} needed"
    if job.gpu:
        if free["gpu_why"]:
            return free["gpu_why"]
        if free["cards"] < 1:
            return "the graphics card is busy"
        if job.vram > free["vram"]:
            return f"{text(free['vram'])} of VRAM free, {text(job.vram)} needed"
    return None


def _never(run, job, link):
    if job.on and job.on != link.name:
        return "not asked for"
    state = run.ready.get(link.name, "")
    if state.startswith("failed: "):
        return state[8:]
    if link.limits is None:
        return None
    if job.cpus > link.limits["cpus"]:
        return f"has {link.limits['cpus']:g} threads for jobs"
    if job.memory > link.limits["memory"]:
        return f"has {text(link.limits['memory'])} for jobs"
    if job.gpu and not link.limits["cards"]:
        return "no graphics card for jobs"
    if job.gpu and job.vram > link.limits["vram"]:
        return f"its graphics card has {text(link.limits['vram'])}"
    return None


def never(run, job, links):
    """Why no computer can ever run this job, or None if one could."""
    if not links:
        return "no computer has been added yet, do that on the page: hub open"
    if job.on and job.on not in [l.name for l in links]:
        return f"there is no computer called {job.on}"
    links = [l for l in links if job.on in (None, l.name)]
    whys = [_never(run, job, l) for l in links]
    return None if None in whys else "; ".join(f"{l.name}: {why}" for l, why in zip(links, whys))


def _blocked(run, job, link, free):
    if link.state != "online":
        return SKIPPED.get(link.state, link.state)
    if not link.takes:
        return "switched off"
    return _never(run, job, link) or why_not(free, job)


def waiting_for(run, job, links):
    parts = []
    for l in links:
        if job.on in (None, l.name):
            parts.append(f"{l.name}: {_blocked(run, job, l, l.free) or 'getting the image and the snapshot'}")
    return "; ".join(parts)


def take(free, job):
    free["cpus"] -= job.cpus
    free["memory"] -= job.memory
    free["cards"] -= 1 if job.gpu else 0


def _kept_free(runs, links, now):
    """The computer that no other job may start on, and the job it is kept for."""
    late = [(job.passed, i, run, job) for i, run in enumerate(runs) for job in run.waiting if job.passed is not None and now - job.passed > PATIENCE]
    for _, _, run, job in sorted(late, key=lambda x: x[:2]):
        for l in links:
            if l.state == "online" and not _blocked(run, job, l, l.empty):
                return l, job
    return None, None


def plan(runs, links, now):
    """Returns the jobs that start now, [(job, link)], and what has to be prepared, [(run, link)].
    Takes the started jobs out of run.waiting and off link.free, and moves runs that got a turn to the end."""
    starts, prepare, hopeless, waiting = [], [], set(), []
    free = {l.name: dict(l.free) for l in links if l.state == "online"}  # also counts jobs that wait for a snapshot
    kept, kept_for = _kept_free(runs, links, now)
    turns, placed = list(runs), set()
    while turns:
        run = turns.pop(0)
        for job in run.waiting:
            need = (id(run), job.cpus, job.memory, job.gpu, job.vram, job.on, job is kept_for)
            if need in hopeless or id(job) in placed:
                continue
            fits = [l for l in links if l.name in free and not (l is kept and job is not kept_for) and not _blocked(run, job, l, free[l.name])]
            if not fits:
                hopeless.add(need)
                waiting.append(job)
                continue

            def order(l):
                share = min((free[l.name][k] - getattr(job, k)) / (l.limits[k] or 1) for k in ("cpus", "memory"))
                return {"ready": 2, "preparing": 1}.get(run.ready.get(l.name), 0), share
            # ponytail: one job alone waits for the computer that began to prepare, even if another could be faster
            best = max(fits, key=order)
            take(free[best.name], job)
            state = run.ready.get(best.name)
            if state == "ready":
                take(best.free, job)
                run.waiting.remove(job)
                starts.append((job, best))
                runs.remove(run)
                runs.append(run)
                for other in waiting:
                    other.passed = now if other.passed is None else other.passed
            else:
                placed.add(id(job))
                if state is None and (run, best) not in [p for p in prepare]:
                    prepare.append((run, best))
            turns.append(run)
            break
    return starts, prepare
