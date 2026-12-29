"""Read-only, link-composed diagnostics. No command strings or shell interpreter."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from pcp import desktop_metrics as metrics
from pcp.desktop_query import Query, choices

SECTIONS = {
    "OVERVIEW": "system summary",
    "CPU": "total and per-core usage",
    "MEMORY": "RAM and swap",
    "PROCESSES": "top · sort, filter and inspect",
    "STORAGE": "df · local disk space",
    "UPTIME": "time since boot",
    "BATTERY": "charge and power source",
    "NETWORK": "total traffic and current rates",
}
SORTS = {"CPU": "cpu_percent", "MEMORY": "rss", "NAME": "name", "RUNTIME": "elapsed"}
UNKNOWN = "unavailable"
PAGE_SIZE = 25
KEEP = 8


@dataclass(frozen=True, slots=True, repr=False)
class View:
    section: str = "TERMINAL"
    sample: int = 0
    baseline: int = 0
    after: int = 0
    order: str = "CPU"
    limit: int = 10
    page: int = 0
    term: str = ""
    edit: Query | None = None
    selected: tuple | None = None
    trail: tuple[int, ...] = ()


def _bytes(value):
    if value is None:
        return UNKNOWN
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(value) < 1024 or unit == "PiB":
            return f"{value:.0f} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024


def _percent(value):
    return UNKNOWN if value is None else f"{value:.1f}%"


def _duration(seconds):
    if seconds is None or seconds < 0:
        return UNKNOWN
    days, rest = divmod(int(seconds), 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    return (f"{days}d " if days else "") + f"{hours:02}:{minutes:02}:{seconds:02}"


def _rate(value):
    return UNKNOWN if value is None else _bytes(value) + "/s"


def _when(sample):
    return datetime.fromtimestamp(sample.timestamp, timezone.utc).isoformat(timespec="milliseconds")


def _difference(now, old, fmt):
    if now is None or old is None:
        return ""
    delta = now - old
    return " (" + ("+" if delta > 0 else "") + fmt(delta) + ")"


def _points(value):
    return f"{value:.1f} pp"


def _system(section, sample, previous):
    rows = []
    summary = section == "OVERVIEW"

    def show(label, key, fmt, diff=None):
        value = getattr(sample, key)
        change = _difference(value, getattr(previous, key), diff or fmt) if previous else ""
        rows.append(f"{label} · {fmt(value)}{change}")

    if summary:
        platform = " ".join(x for x in (sample.os_family, sample.os_release, sample.architecture) if x)
        rows.append("OS · " + (platform or UNKNOWN))
    if summary or section == "UPTIME":
        show("Uptime", "uptime", _duration, lambda n: f"{n:.0f} s")
    if summary or section == "CPU":
        show("CPU", "cpu_percent", _percent, _points)
        rows.append(f"Logical CPUs · {sample.cpu_count or UNKNOWN}")
        if section == "CPU":
            for i, value in enumerate(sample.per_cpu):
                old = previous.per_cpu[i] if previous and i < len(previous.per_cpu) else None
                rows.append(f"CPU {i + 1} · {_percent(value)}" + _difference(value, old, _points))
            if not sample.per_cpu:
                rows.append("Per-core readings unavailable.")
            elif sample.cpu_count and sample.cpu_count > len(sample.per_cpu):
                rows.append(f"COVERAGE PARTIAL · {len(sample.per_cpu)} logical CPUs shown.")
    if summary or section == "MEMORY":
        show("RAM total", "ram_total", _bytes)
        show("RAM used", "ram_used", _bytes)
        show("RAM available", "ram_available", _bytes)
        show("Swap used", "swap_used", _bytes)
        if section == "MEMORY":
            show("Swap total", "swap_total", _bytes)
            show("Swap free", "swap_free", _bytes)
    if summary or section == "STORAGE":
        drives = {d.label: d.free for d in previous.drives} if previous else {}
        for d in sample.drives:
            used = f" ({100 * d.used / d.total:.1f}%)" if d.total and d.used is not None else ""
            rows.append(
                f"Drive {d.label} · {_bytes(d.free)} free"
                + _difference(d.free, drives.get(d.label), _bytes)
                + f" · {_bytes(d.used)} used{used} · {_bytes(d.total)} total"
            )
        if not sample.drives:
            rows.append("Local disk usage unavailable.")
    if summary or section == "BATTERY":
        show("Battery", "battery_percent", _percent, _points)
        if section == "BATTERY":
            power = {True: "plugged in", False: "on battery", None: UNKNOWN}[sample.charging]
            rows.append("Power · " + power)
            show("Time remaining", "battery_seconds", _duration, lambda n: f"{n:.0f} s")
    if summary or section == "NETWORK":
        show("Received", "recv_rate", _rate)
        show("Sent", "send_rate", _rate)
        if section == "NETWORK":
            show("Received total", "bytes_recv", _bytes)
            show("Sent total", "bytes_sent", _bytes)
            rows.append("Aggregate local counters. These rates do not measure internet speed.")
    return rows


def _identity(row):
    # A recycled PID must never redirect an inspect link to a different process.
    return (row.pid, row.created, row.name) if row.created is not None else None


def _process_changes(sample, previous):
    if not (sample.available and previous.available):
        return ["Process changes unavailable."]
    old = {_identity(row): row for row in previous.rows if _identity(row)}
    now = {_identity(row): row for row in sample.rows if _identity(row)}
    rows = [
        f"Matched {len(old.keys() & now.keys())} processes · {len(now.keys() - old.keys())} newly observed · {len(old.keys() - now.keys())} no longer observed"
    ]
    if (
        len(now) != len(sample.rows)
        or len(old) != len(previous.rows)
        or sample.skipped
        or previous.skipped
        or sample.truncated
        or previous.truncated
    ):
        rows.append("COVERAGE PARTIAL · Missing identities and sampling gaps can affect this comparison.")
    for field, name, fmt in [("rss", "Memory increase", _bytes), ("cpu_percent", "CPU increase", _points)]:
        values = []
        for key, row in now.items():
            before = getattr(old[key], field) if key in old else None
            current = getattr(row, field)
            if before is not None and current is not None and current > before:
                values.append((current - before, row.name))
        values.sort(key=lambda pair: (-pair[0], pair[1]))
        for delta, label in values[:3]:
            rows.append(f"{name} · {label} · +{fmt(delta)}")
    return rows


def _processes(view, sample, previous):
    rows = ["CPU is measured per logical CPU and can exceed 100%. Memory is resident size (RSS)."]
    links = []
    if not sample.available:
        return ["Process information unavailable."], links
    if sample.skipped or sample.truncated:
        rows.append(
            f"COVERAGE PARTIAL · {sample.skipped} inaccessible, omitted or exited."
            + (" Sampling limit reached." if sample.truncated else "")
        )
    if previous and not view.term and view.selected is None and not view.page:
        rows.extend(_process_changes(sample, previous))
    before = {_identity(r): r for r in previous.rows if _identity(r)} if previous else {}
    if view.selected is not None:
        item = next((r for r in sample.rows if _identity(r) == view.selected), None)
        if item is None:
            rows.append("This process is no longer in the sample. It may have exited.")
        else:
            old = before.get(view.selected)
            rows.extend(
                [
                    f"Process · {item.name}",
                    f"Status · {item.status or UNKNOWN}",
                    "CPU · "
                    + _percent(item.cpu_percent)
                    + _difference(item.cpu_percent, old.cpu_percent if old else None, _points),
                    "Memory · " + _bytes(item.rss) + _difference(item.rss, old.rss if old else None, _bytes),
                    f"Runtime · {_duration(item.elapsed)}",
                    f"Threads · {item.threads if item.threads is not None else UNKNOWN}",
                ]
            )
        links.append(("BACK TO LIST", replace(view, selected=None)))
        return rows, links

    matched = [r for r in sample.rows if view.term.casefold() in r.name.casefold()]
    field = SORTS[view.order]

    def order(row):
        value = getattr(row, field)
        key = row.name.casefold() if field == "name" else -(value or 0)
        return value is None, key, row.name.casefold(), row.pid

    matched.sort(key=order)
    count = min(view.limit or len(matched), len(matched))
    offset = view.page * PAGE_SIZE
    if offset >= count:
        offset = 0
        view = replace(view, page=0)
    selection = matched[offset : min(offset + PAGE_SIZE, count)]
    mode = f"TOP {view.limit}" if view.limit else "SHOW ALL"
    rows.extend(
        [
            f"PROCESSES → SORT {view.order} → {mode} · FILTER [{view.term}]",
            f"{len(matched)} matching · {len(sample.rows)} sampled · page {view.page + 1}",
            "Rank │ Process │ CPU │ Memory │ Runtime",
        ]
    )
    for index, row in enumerate(selection, offset + 1):
        identity = _identity(row)
        old = before.get(identity)
        cpu = _percent(row.cpu_percent) + _difference(
            row.cpu_percent, old.cpu_percent if old else None, _points
        )
        rss = _bytes(row.rss) + _difference(row.rss, old.rss if old else None, _bytes)
        rows.append(f"{index} │ {row.name} │ {cpu} │ {rss} │ {_duration(row.elapsed)}")
        if identity:
            links.append((f"INSPECT {index} · {row.name}", replace(view, selected=identity)))
    if not selection:
        rows.append("No matching processes in this sample.")
    if offset:
        links.append(("PREV", replace(view, page=view.page - 1)))
    if offset + PAGE_SIZE < count:
        links.append(("NEXT", replace(view, page=view.page + 1)))
    links.extend(("SORT " + key, replace(view, order=key, page=0)) for key in SORTS)
    links.extend(
        (label, replace(view, limit=limit, page=0))
        for label, limit in (("TOP 10", 10), ("TOP 25", 25), ("SHOW ALL", 0))
    )
    links.append(("FILTER", replace(view, edit=Query(view.term))))
    if view.term:
        links.append(("CLEAR FILTER", replace(view, term="", page=0)))
    return rows, links


class Terminal:
    """Samples are private to one Terminal share and collected on demand."""

    def __init__(self, fs):
        self.fs = fs
        self._samples = OrderedDict()
        self._serial = 0

    def _take(self, view, live):
        if not live():
            raise ValueError
        # A prefetched or retried link observes the same measurement. A new measurement
        # is requested by SAMPLE AGAIN or COMPARE from the latest result.
        for key, (source, _) in self._samples.items():
            if source == view:
                return key
        if view.section in ("PROCESSES", "QUICK PROCESSES"):
            result = metrics.sample_processes(live=live)
        else:
            roots = {}
            for name, path in self.fs.roots.items():
                try:
                    self.fs.root(name)
                except (ValueError, OSError):
                    continue
                roots[name] = path
            result = metrics.sample_system(roots, live=live)
        if not live():
            raise ValueError
        self._serial += 1
        self._samples[self._serial] = (view, result)
        if len(self._samples) > KEEP:
            self._samples.popitem(last=False)
        return self._serial

    def _quick(self, view, live):
        """One link, two individually timestamped observations, no automatic polling."""
        # A pair is distinct from a standalone OVERVIEW or PROCESSES. Tie
        # the second half to the first, so an older click cannot mix samples.
        system_id = self._take(View("QUICK SYSTEM", after=view.after), live)
        proc_id = self._take(View("QUICK PROCESSES", after=system_id), live)
        system = self._samples[system_id][1]
        processes = self._samples[proc_id][1]
        rows = [
            f"SYSTEM SAMPLE {system_id} · {_when(system)}",
            *_system("OVERVIEW", system, None),
            f"PROCESS SAMPLE {proc_id} · {_when(processes)}",
            "Samples are taken separately. A short observation cannot establish a lasting cause.",
        ]
        if not processes.available:
            rows.append("Process information unavailable.")
        else:
            if processes.skipped or processes.truncated:
                rows.append("COVERAGE PARTIAL · Some processes are missing.")
            for label, field, fmt in [("CPU", "cpu_percent", _percent), ("RAM", "rss", _bytes)]:
                known = [
                    (getattr(item, field), item.name)
                    for item in processes.rows
                    if getattr(item, field) is not None
                ]
                known.sort(key=lambda x: (-x[0], x[1]))
                rows.append(
                    f"TOP {label} · "
                    + (" │ ".join(f"{name} {fmt(value)}" for value, name in known[:3]) or UNKNOWN)
                )
        return rows, [
            ("OVERVIEW", View("OVERVIEW", sample=system_id)),
            ("PROCESSES", View("PROCESSES", sample=proc_id)),
            ("COMPARE SYSTEM", View("OVERVIEW", baseline=system_id, after=system_id, trail=(system_id,))),
            ("COMPARE PROCESSES", View("PROCESSES", baseline=proc_id, after=proc_id)),
            ("SAMPLE AGAIN", View("QUICK CHECK", after=proc_id)),
        ]

    def _trend(self, view, live):
        ids = list(view.trail)
        # A report contains only the samples from this branch. Other readers'
        # requests cannot silently become the baseline of a comparison.
        for _ in range(3):
            ids.append(self._take(View("TREND", after=ids[-1] if ids else 0), live))
        current = ids[-KEEP:]
        rows = [
            "Recent system readings in this path · up to eight retained.",
            "Sample │ UTC │ CPU │ RAM available │ Swap used │ Received/s │ Sent/s",
        ]
        cpu = []
        for ident in current:
            record = self._samples.get(ident)
            if record is None:
                rows.append(f"SAMPLE {ident} · expired")
                continue
            sample = record[1]
            if sample.cpu_percent is not None:
                cpu.append(sample.cpu_percent)
            rows.append(
                f"SAMPLE {ident} │ {_when(sample)} │ {_percent(sample.cpu_percent)} │ {_bytes(sample.ram_available)} │ {_bytes(sample.swap_used)} │ {_bytes(sample.recv_rate)} │ {_bytes(sample.send_rate)}"
            )
        if cpu:
            rows.append(
                f"CPU · mean {_percent(sum(cpu) / len(cpu))} · peak {_percent(max(cpu))} over {len(cpu)} available readings."
            )
        rows.append("Short samples only. No process names are collected in this view.")
        return rows, [
            ("SAMPLE AGAIN", View("TREND", trail=tuple(current))),
            ("LATEST OVERVIEW", View("OVERVIEW", sample=current[-1], trail=tuple(current[:-1]))),
            (
                "COMPARE FIRST AND LAST",
                View("OVERVIEW", sample=current[-1], baseline=current[0], trail=tuple(current[:-1])),
            ),
        ]

    def view(self, view, live):
        lines = ["PCP TERMINAL · READ ONLY · " + view.section]
        if view.section == "TERMINAL":
            lines.extend(
                [
                    "Choose a diagnostic below. No shell, installation or external tool is needed.",
                    "QUICK CHECK shows system totals and the top CPU and memory process names. TREND takes three system samples.",
                    "For example, open PROCESSES → SORT MEMORY → TOP 10 → INSPECT 1.",
                    "Sort, filter and page within one sample. COMPARE takes a second measurement.",
                ]
            )
            return lines, [
                ("QUICK CHECK · system and top processes", View("QUICK CHECK")),
                ("TREND · three short system samples", View("TREND")),
                *((label + " · " + help_text, View(label)) for label, help_text in SECTIONS.items()),
            ]
        home = ("TERMINAL", View())
        if view.section in ("QUICK CHECK", "TREND"):
            details, links = (
                self._quick(view, live) if view.section == "QUICK CHECK" else self._trend(view, live)
            )
            return [*lines, *details], [*links, home]
        if view.edit is not None:
            query = view.edit
            lines += [
                f"PROCESS NAME FILTER [{query.text}]",
                "Literal substring, case-insensitive. Choose APPLY FILTER when ready.",
            ]
            links = [
                ("APPLY FILTER", replace(view, term=query.text, page=0, edit=None)),
                ("CLEAR FILTER", replace(view, term="", page=0, edit=None)),
            ]
            links.extend((label, replace(view, edit=q)) for label, q in choices(query))
            links.extend([("RESUME", view), ("BACK TO LIST", replace(view, edit=None)), home])
            return lines, links

        processes = view.section == "PROCESSES"
        if not view.sample:
            view = replace(view, sample=self._take(view, live))
        current = self._samples.get(view.sample, (None, None))[1]
        previous = self._samples.get(view.baseline, (None, None))[1]
        trail = (*view.trail, view.sample)[-KEEP:] if not processes else ()
        fresh = replace(view, sample=0, baseline=0, after=view.sample, page=0, trail=trail)
        links = [("SAMPLE AGAIN", fresh), home]
        if current is None:
            return [*lines, "Sample expired. Take a new sample."], links
        lines.append(f"SAMPLE {view.sample} · {_when(current)} · {current.interval:.2f} s interval")
        if previous:
            lines += [
                f"Compared with SAMPLE {view.baseline} · {_when(previous)}",
                "Changes in parentheses. pp = percentage points. Missing baselines have no delta.",
            ]
        elif view.baseline:
            lines.append("Earlier sample expired. Showing current values only.")
        links.insert(1, ("COMPARE", replace(fresh, baseline=view.sample)))
        if processes:
            rows, options = _processes(view, current, previous)
            lines.extend(rows)
            links = options + links
        else:
            lines.extend(_system(view.section, current, previous))
            links.insert(2, ("TREND", View("TREND", trail=trail)))
            for section in SECTIONS:
                if section != view.section:
                    links.append(
                        (section, View(section) if section == "PROCESSES" else replace(view, section=section))
                    )
        return lines, links
