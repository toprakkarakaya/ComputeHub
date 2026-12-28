"""What this computer is doing right now. Whatever cannot be read is None, never 0."""
import os
import shutil
import subprocess
from pathlib import Path

CPU_SENSORS = ("k10temp", "coretemp", "zenpower", "cpu_thermal")


def _text(path):
    try:
        return Path(path).read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None


def _number(text, factor=1):
    try:
        return float(text) * factor
    except (TypeError, ValueError):  # None, "[N/A]"
        return None


def memory():
    """Total and available bytes."""
    info = dict(line.split(":") for line in (_text("/proc/meminfo") or "").splitlines() if ":" in line)
    total, available = (_number(info.get(k, "").split(" kB")[0], 1024) for k in ("MemTotal", "MemAvailable"))
    return total, available


class Cpu:
    """Busy share since the last question."""
    def __init__(self):
        self.last = self._times()

    def _times(self):
        try:
            t = [int(x) for x in _text("/proc/stat").splitlines()[0].split()[1:9]]
            return sum(t), t[3] + t[4]
        except (AttributeError, ValueError, IndexError):
            return None

    def busy(self):
        old, new = self.last, self._times()
        if not old or not new or new[0] <= old[0]:
            return None
        self.last = new
        return 1 - (new[1] - old[1]) / (new[0] - old[0])


def temperatures():
    """(temperature of the processor, {name: degrees} of all sensors)"""
    cpu, whole, all_ = None, False, {}  # whole: the sensor of the whole processor, not of one core
    for chip in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        name = _text(chip / "name") or chip.name
        for f in sorted(chip.glob("temp*_input")):
            value = _number(_text(f), 0.001)
            label = _text(str(f)[:-5] + "label")
            key = base = f"{name} {label}" if label else name
            n = 2
            while key in all_:
                key, n = f"{base} ({n})", n + 1
            all_[key] = value
            if name in CPU_SENSORS and value is not None and not whole:
                whole = (label or "").startswith(("Package", "Tctl", "Tdie"))
                cpu = value if whole or cpu is None else cpu
    return cpu, all_


def nvidia():
    """The cards; None if there is a tool for them but it did not answer."""
    fields = "index,name,memory.used,memory.total,temperature.gpu,utilization.gpu"
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=" + fields, "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5)
    except OSError:
        return []
    except subprocess.TimeoutExpired:
        return None
    if out.returncode:
        return None
    cards = []
    for line in out.stdout.splitlines():
        v = [x.strip() for x in line.split(",")]
        if len(v) == 6:
            cards.append({"kind": "nvidia", "index": v[0], "name": v[1], "used": _number(v[2], 1 << 20), "total": _number(v[3], 1 << 20),
                          "temperature": _number(v[4]), "busy": _number(v[5], 0.01)})
    return cards


def amd():
    cards = []
    for d in sorted(Path("/sys/class/drm").glob("card[0-9]*/device")):
        if _text(d / "vendor") != "0x1002" or "-" in d.parent.name:
            continue
        sensor = next(iter(sorted(d.glob("hwmon/hwmon*/temp1_input"))), None)
        cards.append({"kind": "amd", "index": d.parent.name, "name": "AMD graphics", "used": _number(_text(d / "mem_info_vram_used")),
                      "total": _number(_text(d / "mem_info_vram_total")), "temperature": _number(_text(sensor), 0.001) if sensor else None,
                      "busy": _number(_text(d / "gpu_busy_percent"), 0.01)})
    return cards


def sample(cpu, folder):
    total, available = memory()
    temperature, sensors = temperatures()
    cards = nvidia()
    try:
        disk = shutil.disk_usage(folder).free
    except OSError:
        disk = None
    return {"threads": os.cpu_count(), "busy": cpu.busy(), "memory": total, "available": available, "disk": disk,
            "temperature": temperature, "sensors": sensors, "cards": None if cards is None else cards + amd()}


def make_nvidia_devices():
    """The computer makes these files only when something uses the card, which can be after the endpoint has started."""
    for minor in (255, 0, 1, 2, 3):
        path = "/dev/nvidiactl" if minor == 255 else f"/dev/nvidia{minor}"
        try:
            os.mknod(path, 0o666 | 0o020000, os.makedev(195, minor))
            os.chmod(path, 0o666)
        except OSError:
            pass
