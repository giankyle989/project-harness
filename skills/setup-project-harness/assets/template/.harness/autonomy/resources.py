"""Lightweight host admission estimates. Thresholds are MiB per worker."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from .state import StateError

LIMIT_KEYS = {"min_ram_mib", "min_disk_mib", "min_vram_mib", "max_cpu_percent"}
_MIB = 1024 ** 2


def validate(limits):
    for key in LIMIT_KEYS.intersection(limits):
        if type(limits[key]) is not int or limits[key] <= 0:
            raise StateError(f"{key} must be a positive integer")
    if limits.get("max_cpu_percent", 100) > 100:
        raise StateError("max_cpu_percent cannot exceed 100")


def _cpu_times():
    """Read cumulative (idle, total) counters in platform ticks."""
    if sys.platform == "win32":
        import ctypes

        idle, kernel, user = (ctypes.c_uint64() for _ in range(3))
        if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            raise OSError("CPU counters unavailable")
        # The Windows kernel counter already includes idle.
        return idle.value, kernel.value + user.value
    if sys.platform == "linux":
        with Path("/proc/stat").open(encoding="ascii") as info:
            fields = info.readline().split()
        if len(fields) >= 9 and fields[0] == "cpu":
            ticks = list(map(int, fields[1:9]))  # Exclude duplicate guest counters.
            return ticks[3] + ticks[4], sum(ticks)
    raise OSError("CPU counters unavailable")


def _cpu_percent():
    idle, total = _cpu_times()
    time.sleep(0.05)
    end_idle, end_total = _cpu_times()
    elapsed = end_total - total
    busy = elapsed - (end_idle - idle)
    if elapsed <= 0 or not 0 <= busy <= elapsed:
        return None
    return (100 * busy + elapsed - 1) // elapsed


def _ram_mib():
    if sys.platform == "win32":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            # MEMORYSTATUSEX has five more 64-bit counters after available RAM.
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                        ("unused", ctypes.c_uint64 * 5)]

        status = MemoryStatus(ctypes.sizeof(MemoryStatus))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.available // _MIB
    elif sys.platform == "linux":
        with Path("/proc/meminfo").open(encoding="ascii") as info:
            for line in info:
                if line.startswith("MemAvailable:"):
                    _, kib, unit = line.split()
                    if unit == "kB":
                        return int(kib) // 1024
    return None


def _vram_mib():
    # Never resolve a command from the objective's directory or a custom PATH.
    if sys.platform == "win32":
        executable = Path(os.environ["SystemRoot"]) / "System32" / "nvidia-smi.exe"
    elif sys.platform == "linux":
        executable = Path("/usr/bin/nvidia-smi")
    else:
        return None
    result = subprocess.run(
        [str(executable), "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=True, timeout=2,
    )
    # Jobs have no adapter affinity. Require headroom on every visible GPU.
    return min(int(line) for line in result.stdout.splitlines())


def _measure(probe):
    try:
        return probe()
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        return None


def snapshot(root, *, gpu=False, cpu=False):
    """Return logical cores, CPU utilization and free MiB. None means unknown or unrequested."""
    return {
        "cpu_count": _measure(getattr(os, "process_cpu_count", os.cpu_count)),
        "cpu_percent": _measure(_cpu_percent) if cpu else None,
        "ram_mib": _measure(_ram_mib),
        "disk_mib": _measure(lambda: shutil.disk_usage(root).free // _MIB),
        "vram_mib": _measure(_vram_mib) if gpu else None,
    }


def capacity(root, requested, limits=None):
    """Cap a batch by observed headroom. An explicit requirement must be measurable."""
    limits = {} if limits is None else limits
    validate(limits)
    ceiling = limits.get("max_cpu_percent")
    metrics = snapshot(root, gpu="min_vram_mib" in limits, cpu=ceiling is not None)
    if ceiling is not None:
        load = metrics["cpu_percent"]
        if load is None:
            return 0, "cpu_percent unavailable"
        if load > ceiling:
            return 0, f"cpu_percent pressure ({load}% busy, {ceiling}% maximum)"
    slots = min(requested, metrics["cpu_count"] or 1)
    for metric, default in (("ram_mib", 256), ("disk_mib", 64), ("vram_mib", 0)):
        key = "min_" + metric
        available = metrics[metric]
        if available is None:
            if key in limits:
                return 0, f"{metric} unavailable"
            continue
        required = limits.get(key, default)
        if required:
            if available < required:
                return 0, f"{metric} pressure ({available} available, {required} required)"
            slots = min(slots, available // required)
    return slots, ""
