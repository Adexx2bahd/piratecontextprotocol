"""Synthetic clocks, OS data, process handles and psutil counters only."""

from dataclasses import FrozenInstanceError
from pathlib import PurePosixPath, PureWindowsPath
from types import SimpleNamespace as Record
from unittest.mock import Mock, call

import pytest

from pcp import desktop_metrics as metrics


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def time(self):
        return 2000.0 + self.now

    def sleep(self, duration):
        self.sleeps.append(duration)
        self.now += duration


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    ps = Record()
    clock = Clock()
    kernel = Record(machine="x86_64", release="6.8.0-123-private", nodename="never-report")
    monkeypatch.setattr(metrics, "sys", Record(platform="linux"))
    monkeypatch.setattr(metrics, "os", Record(uname=lambda: kernel))
    monkeypatch.setattr(metrics, "platform", Record())
    monkeypatch.setattr(metrics, "psutil", ps)
    monkeypatch.setattr(metrics, "time", clock)
    return ps, clock


def test_local_counter_deltas_memory_battery_and_privacy(fake):
    ps, clock = fake
    a = Record(user=2, system=1, idle=10, guest=8, iowait=2)
    b = Record(user=3, system=2, idle=15, guest=9, iowait=3)
    ps.cpu_times = Mock(side_effect=[a, [a, a], b, [b, a]])
    ps.cpu_count = Mock(return_value=2)
    ps.virtual_memory = lambda: Record(total=8000, used=4200, available=3700)
    ps.swap_memory = lambda: Record(total=2000, used=500, free=1500)
    ps.boot_time = lambda: 1700.0
    ps.sensors_battery = lambda: Record(percent=78.5, power_plugged=False, secsleft=7200)
    ps.net_io_counters = Mock(
        side_effect=[Record(bytes_sent=2000, bytes_recv=5000), Record(bytes_sent=2100, bytes_recv=5400)]
    )
    sample = metrics.sample_system({})
    assert clock.sleeps == [sample.interval] and 0 < sample.interval < 1
    assert (sample.os_family, sample.os_release, sample.architecture) == ("Linux", "6.8.0", "x86_64")
    assert "private" not in repr(sample) and "never-report" not in repr(sample)
    assert sample.uptime == pytest.approx(300 + sample.interval)
    assert sample.cpu_count == 2 and sample.cpu_percent == 25.0
    assert sample.per_cpu == (25.0, None)
    assert (sample.ram_total, sample.ram_used, sample.ram_available) == (8000, 4200, 3700)
    assert (sample.swap_total, sample.swap_used, sample.swap_free) == (2000, 500, 1500)
    assert (sample.battery_percent, sample.charging, sample.battery_seconds) == (78.5, False, 7200)
    assert (sample.bytes_sent, sample.bytes_recv) == (2100, 5400)
    assert sample.send_rate == pytest.approx(100 / sample.interval)
    assert sample.recv_rate == pytest.approx(400 / sample.interval)
    assert ps.net_io_counters.call_args_list == [call(pernic=False, nowrap=False)] * 2
    with pytest.raises(FrozenInstanceError):
        sample.recv_rate = 0


def test_missing_values_and_counter_reset_do_not_reuse_an_old_sample(fake):
    ps, _ = fake
    ps.cpu_times = Mock(side_effect=OSError("private"))
    ps.boot_time = lambda: 9999
    ps.virtual_memory = Mock(side_effect=PermissionError("private"))
    ps.swap_memory = lambda: Record(used=0)
    ps.sensors_battery = lambda: Record(percent=101, power_plugged=True, secsleft=-2)
    ps.net_io_counters = Mock(
        side_effect=[
            Record(bytes_sent=3000, bytes_recv=140),
            Record(bytes_sent=10, bytes_recv=170),
            None,
            Record(bytes_sent=200, bytes_recv=600),
        ]
    )
    first = metrics.sample_system({})
    assert first.cpu_percent is first.cpu_count is first.uptime is None and not first.per_cpu
    assert first.ram_total is None and first.swap_used == 0
    assert first.battery_seconds is first.battery_percent is None and first.charging is True
    assert first.send_rate is None and first.recv_rate == pytest.approx(30 / first.interval)
    assert first.bytes_sent == 10 and "private" not in repr(first)
    second = metrics.sample_system({})
    assert second.send_rate is second.recv_rate is None and second.bytes_recv == 600


def test_authorized_drives_only_with_no_reported_paths(fake):
    ps, _ = fake
    disk = PureWindowsPath("C:/")
    user = disk / "Users" / "Example"
    inaccessible = PureWindowsPath("D:/")
    other = PureWindowsPath("E:/")
    metrics.os.stat = Mock(
        side_effect=[
            Record(st_mode=0o040000, st_dev=11),
            Record(st_mode=0o040000, st_dev=12),
            Record(st_mode=0o120000, st_dev=15),
            Record(st_mode=0o040000, st_dev=11),
        ]
    )
    ps.disk_usage = Mock(side_effect=[Record(total=100, used=25, free=75), PermissionError("hidden")])
    sample = metrics.sample_system(
        {
            "Home": user,
            "C:": disk,
            "D:": inaccessible,
            "E:": other,
            "F:": PureWindowsPath("//example.invalid/share"),
            "private-name": PurePosixPath("/other"),
        }
    )
    assert ps.disk_usage.call_args_list == [call(str(disk)), call(str(inaccessible))]
    assert sample.drives == (metrics.Drive("C:", 100, 25, 75), metrics.Drive("D:"))
    assert "Example" not in repr(sample) and "private-name" not in repr(sample)


def test_platform_descriptions_do_not_need_host_or_environment(fake):
    metrics.sys.platform = "win32"
    metrics.sys.getwindowsversion = lambda: Record(major=10, minor=0, build=22000)
    metrics.sys.implementation = Record(_multiarch="win-amd64")
    assert metrics._os_info() == ("Windows", "10.0.22000", "amd64")
    metrics.sys.platform = "darwin"
    metrics.platform.mac_ver = lambda: ("15.2.1", (), "arm64")
    assert metrics._os_info() == ("macOS", "15.2.1", "arm64")


def proc(name="Editor", *, created=1700, cpu=1.0, rss=200, status="running"):
    # The high-level name() method can consult argv. Only the native short name is allowed.
    forbidden = Mock(side_effect=AssertionError("unexpected sensitive accessor"))
    return Record(
        _proc=Record(name=lambda: name),
        create_time=lambda: created,
        cpu_times=lambda: Record(user=cpu, system=1.0, children_user=200),
        memory_info=lambda: Record(rss=rss),
        status=lambda: status,
        num_threads=lambda: 3,
        name=forbidden,
        exe=forbidden,
        cmdline=forbidden,
        environ=forbidden,
        username=forbidden,
        cwd=forbidden,
    )


def test_one_wait_for_all_processes_identity_validation_and_private_names(fake):
    ps, clock = fake
    snapshots = {
        11: iter([proc(), proc("/example/private/Slow", cpu=1.1, rss=400), proc()]),
        12: iter([proc(), proc(r"C:\private\Fast.exe", cpu=1.4), proc()]),
        13: iter([proc(), proc(created=1800)]),
        14: iter([proc(), proc(), proc(created=1800)]),
        15: iter([proc(), proc("tool --key private")]),
    }
    ps.pids = lambda: [0, 11, 12, 13, 14, 15, 16]

    def process(pid):
        if pid == 16:
            raise PermissionError("private")
        return next(snapshots[pid])

    ps.Process = process
    sample = metrics.sample_processes()
    assert sample.available and not sample.truncated and sample.skipped == 4
    assert clock.sleeps == [sample.interval]
    fast, slow = sample.rows
    assert (fast.name, fast.rss, fast.threads, fast.status) == ("Fast.exe", 200, 3, "running")
    assert (fast.pid, fast.created) == (12, 1700)
    assert fast.elapsed == pytest.approx(300 + sample.interval)
    assert fast.cpu_percent == pytest.approx(200)
    assert slow.name == "Slow" and slow.rss == 400 and slow.cpu_percent == pytest.approx(50)
    assert all(text not in repr(sample) for text in ("private", "pid=", "created="))


@pytest.mark.parametrize(
    "name",
    [
        "<script>",
        "test\nvalue",
        "name@example.invalid",
        "10.0.0.1",
        "https://invalid/name",
        "host.example.invalid",
        "name=/tmp/secret",
    ],
)
def test_untrusted_or_identifying_names_are_omitted(name):
    assert metrics._basename(proc(name)) is None


def test_partial_per_process_values_and_work_limit(fake, monkeypatch):
    ps, clock = fake
    monkeypatch.setattr(metrics, "_MAX_PIDS", 2)
    ps.pids = lambda: [1, 2, 3]
    task = proc("a" * 150, status="private")
    task.cpu_times = Mock(side_effect=PermissionError)
    task.memory_info = Mock(side_effect=OSError)
    task.num_threads = Mock(side_effect=NotImplementedError)
    ps.Process = Mock(return_value=task)
    sample = metrics.sample_processes()
    assert sample.truncated and len(clock.sleeps) == 1
    assert all(row.pid in {1, 2} and len(row.name) <= 48 for row in sample.rows)
    one, two = sample.rows
    assert one.cpu_percent is one.rss is one.status is one.threads is None
    assert two.cpu_percent is None


def test_slow_provider_ends_a_partial_sample_without_further_reads(fake):
    ps, clock = fake
    ps.pids = lambda: [1, 2, 3]

    def delayed(pid):
        clock.now += 3
        return proc()

    ps.Process = Mock(side_effect=delayed)
    sample = metrics.sample_processes()
    assert sample.truncated and not sample.rows
    ps.Process.assert_called_once_with(1)


def test_revocation_and_unavailable_process_table(fake):
    ps, clock = fake
    ps.pids = Mock(side_effect=OSError)
    assert not metrics.sample_processes().available
    assert not clock.sleeps
    ps.pids = lambda: [1, 2]
    ps.Process = Mock(return_value=proc())
    with pytest.raises(ValueError):
        metrics.sample_processes(lambda: clock.now == 0)
    assert ps.Process.call_count == 2
    with pytest.raises(ValueError):
        metrics.sample_system({}, live=lambda: False)
    assert len(clock.sleeps) == 1
