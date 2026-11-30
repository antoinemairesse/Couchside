"""How hard the server is working, next to the free disk space: processor, memory and disks, and a level for it
("ok", "busy", "high"; the apps word it).

Read from /proc, which in the container is the host's for these files (/proc/stat, /proc/meminfo, /proc/diskstats).
Processor and disks are a rate: two readings are compared. The previous reading of an earlier call is used when it is
recent enough, else two readings half a second apart; the result is kept 5 s, whoever asks.
"""
from __future__ import annotations

import asyncio
import os
import re
import time

WHOLE_DISK = re.compile(r"^(sd[a-z]+|nvme\d+n\d+|vd[a-z]+|mmcblk\d+)$")
_last: tuple[float, tuple[int, int], dict[str, int]] | None = None     # (time, (busy, total) cpu ticks, disk io ms)
_cached: tuple[float, dict] | None = None
_lock = asyncio.Lock()


def _cpu() -> tuple[int, int]:
    with open("/proc/stat") as f:
        parts = [int(x) for x in f.readline().split()[1:]]
    idle = parts[3] + (parts[4] if len(parts) > 4 else 0)        # idle + iowait
    total = sum(parts[:8])                                         # guest time is already counted in user
    return total - idle, total


def _disks() -> dict[str, int]:
    """Milliseconds spent doing I/O, per whole disk (not partitions, loops or mergerfs)."""
    out = {}
    with open("/proc/diskstats") as f:
        for line in f:
            p = line.split()
            if len(p) > 12 and WHOLE_DISK.match(p[2]):
                out[p[2]] = int(p[12])
    return out


def _memory() -> float:
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0])
    total = info.get("MemTotal") or 1
    return 1 - info.get("MemAvailable", total) / total


def _reading() -> tuple[float, tuple[int, int], dict[str, int]]:
    return time.monotonic(), _cpu(), _disks()


def _rates(a: tuple, b: tuple) -> tuple[float, float]:
    """(processor busy 0..1, busiest disk busy 0..1) between two readings."""
    (t0, (b0, n0), d0), (t1, (b1, n1), d1) = a, b
    cpu = (b1 - b0) / (n1 - n0) if n1 > n0 else 0.0
    ms = max(t1 - t0, 0.001) * 1000
    disk = max(((d1[k] - d0[k]) / ms for k in d1 if k in d0), default=0.0)
    return min(max(cpu, 0.0), 1.0), min(max(disk, 0.0), 1.0)


def level(cpu: float, ram: float, disk: float) -> str:
    """"ok", "busy" or "high": the worst of the three."""
    worst = max(cpu, disk, (ram - 0.1) if ram > 0.8 else 0.0)
    return "high" if worst >= 0.85 else "busy" if worst >= 0.6 else "ok"


async def now() -> dict:
    global _last, _cached
    async with _lock:
        if _cached and time.monotonic() - _cached[0] < 5:
            return _cached[1]
        if _last is None or not 1 <= time.monotonic() - _last[0] <= 120:
            _last = _reading()
            await asyncio.sleep(0.5)
        cur = _reading()
        cpu, disk = _rates(_last, cur)
        _last = cur
        ram = _memory()
        with open("/proc/loadavg") as f:
            load1 = float(f.read().split()[0])
        out = {"cpu": round(cpu, 3), "ram": round(ram, 3), "disk": round(disk, 3), "load": load1,
               "cores": os.cpu_count() or 1, "level": level(cpu, ram, disk)}
        _cached = (time.monotonic(), out)
        return out
