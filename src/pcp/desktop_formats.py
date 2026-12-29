"""Bounded text-table and JSON views for the portable folder terminal.

The functions here receive text only. Paths and file access stay with SafeFS.
"""

from __future__ import annotations

import csv
import io
import json
import re
from decimal import Decimal, InvalidOperation, localcontext


class CommandError(ValueError):
    """Only these fixed messages may be shown to a remote user."""


def require(ok, message="Unsupported arguments. Run help for the command syntax."):
    if not ok:
        raise CommandError(message)


def _quoted(value):
    return json.dumps(value, ensure_ascii=False)


def _table(text, tab):
    # Choose from literal delimiters. A quoted comma in a semicolon-delimited
    # header must not make us silently interpret the whole file as one field.
    try:
        counts = {"\t": 0} if tab else {",": 0, ";": 0, "\t": 0}
        quoted = False
        for char in text:
            if char == '"':
                quoted = not quoted
            elif not quoted:
                if char in "\r\n":
                    break
                if char in counts:
                    counts[char] += 1
        delimiter = max(counts, key=counts.get)
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        header = next(reader, [])
        require(0 < len(header) <= 256, "A table needs a header of up to 256 columns.")
        rows = []
        for row in reader:
            if not row:
                continue
            require(len(row) == len(header), "Uneven CSV rows. Check the delimiter and quoting.")
            require(len(rows) < 50000 and (len(rows) + 1) * len(header) <= 150000, "Table too large.")
            rows.append(row)
    except csv.Error:
        raise CommandError("Invalid CSV quoting or a field is too long.") from None
    return header, rows


def _column(header, name):
    if re.fullmatch(r"[1-9][0-9]{0,2}", name):
        require(int(name) <= len(header), "Column number is outside this table.")
        return int(name) - 1
    match = [i for i, key in enumerate(header) if key.casefold() == name.casefold()]
    require(len(match) == 1, "Use a unique column name or a one-based column number.")
    return match[0]


def _stats(values):
    numbers = []
    for cell in values:
        value = cell.strip()
        if not value:
            continue
        require(
            re.fullmatch(r"[+-]?[0-9]{1,32}(?:[.][0-9]{1,18})?", value),
            "Expected decimal numbers with a point. Empty cells are skipped.",
        )
        numbers.append(Decimal(value))
    require(numbers, "No numeric cells.")
    with localcontext() as ctx:
        ctx.prec = 64
        total = sum(numbers, start=Decimal(0))
        return [
            f"COUNT {len(numbers)} · EMPTY {len(values) - len(numbers)}",
            f"SUM {total:f}",
            f"MIN {min(numbers):f} · MAX {max(numbers):f}",
            f"MEAN {total / len(numbers):.6f}",
        ]


def table_rows(text, action, field=None, *, tab=False):
    """The first record is always the header. Row counts exclude that record."""
    header, rows = _table(text, tab)
    if action == "columns":
        return [f"{i} │ {_quoted(name)}" for i, name in enumerate(header, 1)]
    if action == "count":
        return [str(len(rows))]
    if action == "preview":
        return [
            f"{len(rows)} data rows · {len(header)} columns · first 10 rows",
            " │ ".join(map(_quoted, header)),
            *(" │ ".join(map(_quoted, row)) for row in rows[:10]),
        ]
    require(action in ("column", "stats", "sum") and field is not None)
    pos = _column(header, field)
    values = [row[pos] for row in rows]
    if action == "column":
        # Keep each record on one line even when a quoted field spans lines.
        return [cell.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r") for cell in values]
    stats = _stats(values)
    if action == "sum":
        return [stats[1].removeprefix("SUM ")]
    return [f"COLUMN {pos + 1} │ {_quoted(header[pos])}", *stats]


def _object(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "Duplicate keys in JSON. No value selected.")
    return data


def _invalid_constant(_):
    raise CommandError("Expected finite JSON numbers.")


def _number(value):
    require(len(value) <= 256, "JSON number is too long.")
    return Decimal(value)


def _at(value, pointer):
    require(pointer.startswith("/"), "Use a JSON pointer, for example /items/0/name.")
    for component in pointer[1:].split("/"):
        require(not re.search(r"~(?![01])", component), "Use ~0 for ~ and ~1 for / in a key.")
        key = component.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]{0,5}", key) and int(key) < len(value):
            value = value[int(key)]
        else:
            raise CommandError("JSON pointer not found.")
    return value


def _pretty(value, indent=0):
    # Retain exact JSON numbers. Converting large IDs to binary floats would
    # silently change what a chat quotes from a file.
    require(indent <= 32, "JSON nesting exceeds 32 levels.")
    if isinstance(value, Decimal):
        return str(value)
    if not isinstance(value, (dict, list)) or not value:
        return _quoted(value)
    obj = isinstance(value, dict)
    start, end = ("{", "}") if obj else ("[", "]")
    items = value.items() if obj else enumerate(value)
    padding = "  " * indent
    rows = [
        padding + "  " + (_quoted(key) + ": " if obj else "") + _pretty(item, indent + 1)
        for key, item in items
    ]
    return start + "\n" + ",\n".join(rows) + "\n" + padding + end


def json_rows(text, action, pointer=None):
    require(len(text.encode()) <= 256 * 1024, "JSON input exceeds 256 KiB.")
    try:
        value = json.loads(
            text,
            object_pairs_hook=_object,
            parse_constant=_invalid_constant,
            parse_int=_number,
            parse_float=_number,
        )
        if pointer is not None:
            value = _at(value, pointer)
        if action == "keys":
            require(isinstance(value, dict), "JSON keys requires an object.")
            rows = [_quoted(key) for key in value]
        elif action == "length":
            require(isinstance(value, (str, list, dict)), "JSON length requires a string, array or object.")
            rows = [str(len(value))]
        else:
            require(action in ("get", "pretty"))
            rows = _pretty(value).split("\n")
        for row in rows:
            row.encode()
        return rows
    except (json.JSONDecodeError, InvalidOperation, UnicodeError, RecursionError):
        raise CommandError("Invalid or too deeply nested JSON.") from None
