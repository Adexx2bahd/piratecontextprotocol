"""Bounded read-only samples. No process objects or counter baselines survive a call."""

from __future__ import annotations

import math
import ntpath
import os
import platform
import re
import stat
import sys
import time
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path

import psutil

_INTERVAL = 0.2
_MAX_PIDS = 2048
_MAX_CORES = 256
_ERRORS = (psutil.Error, OSError, TypeError, ValueError, RuntimeError, OverflowError, AttributeError)
_STATUSES = frozenset(
    "running sleeping disk-sleep stopped tracing-stop zombie dead wake-kill waking idle locked "
    "waiting suspended parked".split()
)


@dataclass(frozen=True, slots=True)
class Drive:
    label: str
    total: int | None = None
    used: int | None = None
    free: int | None = None


@dataclass(frozen=True, slots=True)
class SystemSample:
    timestamp: float = 0
    interval: float = 0
    os_family: str | None = None
    os_release: str | None = None
    architecture: str | None = None
    uptime: float | None = None
    cpu_percent: float | None = None
    cpu_count: int | None = None
    per_cpu: tuple[float | None, ...] = ()
    ram_total: int | None = None
    ram_used: int | None = None
    ram_available: int | None = None
    swap_total: int | None = None
    swap_used: int | None = None
    swap_free: int | None = None
    drives: tuple[Drive, ...] = ()
    battery_percent: float | None = None
    charging: bool | None = None  # psutil power_plugged: external power, not a measured charge current.
    battery_seconds: int | None = None
    bytes_sent: int | None = None
    bytes_recv: int | None = None
    send_rate: float | None = None
    recv_rate: float | None = None


@dataclass(frozen=True, slots=True)
class ProcessInfo:
    pid: int = field(default=0, repr=False)
    created: float = field(default=0, repr=False)
    name: str = ""
    rss: int | None = None
    cpu_percent: float | None = None
    elapsed: float | None = None
    threads: int | None = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class ProcessSample:
    timestamp: float = 0
    interval: float = 0
    rows: tuple[ProcessInfo, ...] = ()
    skipped: int = 0
    truncated: bool = False
    available: bool = True


def _check(live):
    if live is not None and not live():
        raise ValueError("This device session is no longer available.")


def _call(source, method, *args, **kwargs):
    try:
        return getattr(source, method)(*args, **kwargs)
    except _ERRORS:
        return None


def _number(record, field):
    value = getattr(record, field, None)
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return value
    return None


def _os_info():
    family = {"darwin": "macOS", "win32": "Windows", "linux": "Linux"}.get(sys.platform)
    try:
        if sys.platform == "win32":
            version = sys.getwindowsversion()
            release = f"{version.major}.{version.minor}.{version.build}"
            machine = getattr(sys.implementation, "_multiarch", "").removeprefix("win-")
        elif sys.platform == "darwin":
            release, _, machine = platform.mac_ver()
        else:
            info = os.uname()
            release, machine = info.release, info.machine
        # Drop custom build suffixes. Never return the whole uname record.
        match = re.match(r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,2}", release)
        return (
            family,
            match[0] if match else None,
            machine if re.fullmatch("[a-zA-Z0-9_-]{1,24}", machine) else None,
        )
    except _ERRORS:
        return family, None, None


def _cpu(before, after):
    """Use only the two local readings. Guest time is already counted in user and nice."""
    if before is None or after is None:
        return None
    busy = total = 0.0
    for name in ("user", "system", "nice", "idle", "iowait", "irq", "softirq", "steal", "interrupt", "dpc"):
        a, b = _number(before, name), _number(after, name)
        if a is None or b is None:
            if name in ("user", "system", "idle"):
                return None
            continue
        delta = max(0, b - a)
        total += delta
        if name not in ("idle", "iowait"):
            busy += delta
    return 100 * busy / total if total else None


def _rate(first, last, interval):
    if first is not None and last is not None and last >= first and interval > 0:
        return (last - first) / interval
    return None


def _counters():
    cpu = _call(psutil, "cpu_times")
    cores = _call(psutil, "cpu_times", percpu=True) or ()
    network = _call(psutil, "net_io_counters", pernic=False, nowrap=False)
    return cpu, tuple(cores[:_MAX_CORES]), network


def _drives(roots, live):
    # SafeFS supplies the authorized local roots. Never enumerate partitions or report mount paths.
    seen = set()
    for label in ("/", *(chr(i) + ":" for i in range(65, 91)), "Home"):
        if label not in roots:
            continue
        _check(live)
        path = roots[label]
        if not path.is_absolute() or path.anchor.startswith(("//", "\\" * 2)):
            continue
        info = _call(os, "stat", path, follow_symlinks=False)
        if (
            info is None
            or not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or info.st_dev in seen
        ):
            continue
        usage = _call(psutil, "disk_usage", str(path))
        if usage is not None:
            seen.add(info.st_dev)
        yield Drive(label, _number(usage, "total"), _number(usage, "used"), _number(usage, "free"))


def sample_system(roots: dict[str, Path], live=None) -> SystemSample:
    _check(live)
    first, first_cores, first_net = _counters()
    begin = time.monotonic()
    time.sleep(_INTERVAL)
    _check(live)
    second, cores, network = _counters()
    interval = time.monotonic() - begin
    timestamp = time.time()
    family, release, arch = _os_info()
    boot = _call(psutil, "boot_time")
    count = _call(psutil, "cpu_count", logical=True)
    ram = _call(psutil, "virtual_memory")
    swap = _call(psutil, "swap_memory")
    battery = _call(psutil, "sensors_battery")
    plugged = getattr(battery, "power_plugged", None)
    percent = _number(battery, "percent")
    sent, received = _number(network, "bytes_sent"), _number(network, "bytes_recv")
    drives = tuple(_drives(roots, live))
    _check(live)
    return SystemSample(
        timestamp=timestamp,
        interval=interval,
        os_family=family,
        os_release=release,
        architecture=arch,
        uptime=timestamp - boot if type(boot) in (float, int) and 0 < boot <= timestamp else None,
        cpu_percent=_cpu(first, second),
        cpu_count=count if type(count) is int and count > 0 else None,
        per_cpu=tuple(_cpu(a, b) for a, b in zip(first_cores, cores))
        if len(first_cores) == len(cores)
        else (),
        ram_total=_number(ram, "total"),
        ram_used=_number(ram, "used"),
        ram_available=_number(ram, "available"),
        swap_total=_number(swap, "total"),
        swap_used=_number(swap, "used"),
        swap_free=_number(swap, "free"),
        drives=drives,
        battery_percent=percent if percent is not None and percent <= 100 else None,
        charging=plugged if isinstance(plugged, bool) else None,
        battery_seconds=_number(battery, "secsleft"),
        bytes_sent=sent,
        bytes_recv=received,
        send_rate=_rate(_number(first_net, "bytes_sent"), sent, interval),
        recv_rate=_rate(_number(first_net, "bytes_recv"), received, interval),
    )


def _basename(process):
    # psutil 7.2's public name() expands truncated POSIX names using argv. Keep the kernel name.
    raw = _call(getattr(process, "_proc", None), "name")
    if not isinstance(raw, str) or not raw.isprintable() or " --" in raw or "://" in raw or "=" in raw:
        return None
    name = ntpath.basename(raw).strip()
    if not re.fullmatch(r"\w[\w .()+-]*", name) or re.search(r"\d+(?:\.\d+){3}", name):
        return None
    if re.search(r"\.[a-zA-Z]{2,}$", name) and not name.lower().endswith(
        (".exe", ".app", ".bin", ".py", ".sh")
    ):
        return None
    return name[:48]


def _seconds(process):
    times = _call(process, "cpu_times")
    user, system = _number(times, "user"), _number(times, "system")
    return user + system if user is not None and system is not None else None


def sample_processes(live=None) -> ProcessSample:
    """One shared wait for all processes. A process using two cores can exceed 100%."""
    _check(live)
    started = time.monotonic()
    pids = _call(psutil, "pids")
    if pids is None:
        _check(live)
        return ProcessSample(timestamp=time.time(), available=False)
    baseline = {}
    skipped = 0
    truncated = len(pids) > _MAX_PIDS
    for pid in islice(pids, _MAX_PIDS):
        _check(live)
        if time.monotonic() - started > 0.6:
            truncated = True
            break
        if pid <= 0:
            continue
        process = _call(psutil, "Process", pid)
        created = _call(process, "create_time")
        if type(created) not in (int, float) or not math.isfinite(created) or created <= 0:
            skipped += 1
            continue
        baseline[pid] = (created, _seconds(process), time.monotonic())
    if baseline:
        time.sleep(_INTERVAL)
    interval = time.monotonic() - started
    rows = []
    for pid, (created, cpu, observed) in baseline.items():
        _check(live)
        if time.monotonic() - started > 2:
            truncated = True
            break
        process = _call(psutil, "Process", pid)
        if _call(process, "create_time") != created:
            skipped += 1
            continue
        current = _seconds(process)
        rate = _rate(cpu, current, time.monotonic() - observed)
        name = _basename(process)
        if name is None:
            skipped += 1
            continue
        rss = _number(_call(process, "memory_info"), "rss")
        threads = _call(process, "num_threads")
        status = _call(process, "status")
        # A fresh object bypasses psutil's cached creation time and detects PID reuse mid-sample.
        if _call(_call(psutil, "Process", pid), "create_time") != created:
            skipped += 1
            continue
        rows.append(
            ProcessInfo(
                pid=pid,
                created=created,
                name=name,
                rss=rss,
                cpu_percent=100 * rate if rate is not None else None,
                elapsed=max(0.0, time.time() - created),
                threads=threads if type(threads) is int and threads >= 0 else None,
                status=status if isinstance(status, str) and status in _STATUSES else None,
            )
        )
    _check(live)
    rows.sort(
        key=lambda row: (row.cpu_percent is None, -(row.cpu_percent or 0), -(row.rss or 0), row.name, row.pid)
    )
    return ProcessSample(time.time(), interval, tuple(rows), skipped, truncated, True)
