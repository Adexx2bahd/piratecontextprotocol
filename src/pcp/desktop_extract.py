"""Read bounded PDF text and visible ZIP members of a single selected file.

No filenames go to an operating system parser. No archive member is unpacked
to disk. Archive links refer to an ordinal in a filtered immutable listing.
"""

from __future__ import annotations

import io
import json
import stat
import zipfile
from collections import Counter
from pathlib import PurePosixPath

from pcp.desktop_data import MAX_RAW, MAX_TEXT, TEXT_TYPES
from pcp.desktop_formats import CommandError, require
from pcp.desktop_fs import _normal, _visible

PDF_BATCH = 8
ZIP_LIMIT = 4096


def _member(item):
    raw = item.orig_filename
    parts = raw.split("/")
    mode = item.external_attr >> 16
    return (
        raw == item.filename
        and not item.is_dir()
        and len(raw.encode()) <= 1024
        and len(parts) <= 16
        and all(part == part.strip() and _visible(part) for part in parts)
        and stat.S_IFMT(mode) in (0, stat.S_IFREG)
        and not item.external_attr & (0x2 | 0x4 | 0x400)
        and not item.flag_bits & 1
    )


def _readable(item):
    return (
        item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
        and item.file_size <= MAX_TEXT
        and PurePosixPath(item.filename).suffix.casefold() in TEXT_TYPES | {".tsv"}
    )


def zip_rows(raw, index=None):
    """List regular members or read one UTF-8 member, never recurse."""
    try:
        require(0 < len(raw) <= MAX_RAW and raw.count(b"PK\x01\x02") <= ZIP_LIMIT)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            require(len(archive.infolist()) <= ZIP_LIMIT)
            entries = [item for item in archive.infolist() if _member(item)]
            counts = Counter(_normal(entry.filename) for entry in entries)
            entries = [entry for entry in entries if counts[_normal(entry.filename)] == 1]
            if index is None:
                rows = ["ZIP · Visible regular files only. Read a TEXT item with ziptext NUMBER archive.zip."]
                for i, item in enumerate(entries, 1):
                    kind = "TEXT" if _readable(item) else "FILE"
                    name = json.dumps(item.filename, ensure_ascii=False)
                    rows.append(f"{i} │ {kind} │ {item.file_size} B │ {name}")
                return rows
            require(1 <= index <= len(entries))
            item = entries[index - 1]
            require(_readable(item))
            with archive.open(item) as source:
                data = source.read(MAX_TEXT + 1)
                require(len(data) == item.file_size and not source.read(1) and b"\x00" not in data)
                return data.decode("utf-8-sig").splitlines()
    except Exception:
        raise CommandError(
            "ZIP or member unavailable. Choose a visible, unencrypted UTF-8 text member up to 1 MiB."
        ) from None


def pdf_rows(raw, active, *, first=None, last=None):
    """Report the document length or a bounded range. Keep page/line labels."""
    from pypdf import PdfReader

    require(0 < len(raw) <= MAX_RAW and raw.startswith(b"%PDF-"), "Choose a PDF up to 12 MiB.")
    try:
        active()
        with PdfReader(io.BytesIO(raw), strict=True) as pdf:
            require(not pdf.is_encrypted, "Protected PDF. Text unavailable.")
            count = len(pdf.pages)
            require(count > 0, "No readable PDF pages.")
            if first is None:
                return [f"PDF · {count} pages · {len(raw)} bytes"], None, False
            if last is None:
                last = min(count, first + PDF_BATCH - 1)
            require(
                1 <= first <= last <= count and last - first < PDF_BATCH,
                "Choose up to eight consecutive pages within the PDF.",
            )
            rows = []
            partial = False
            for number in range(first, last + 1):
                active()
                text = pdf.pages[number - 1].extract_text() or ""
                if not text.strip():
                    rows.append(f"PDF {number}/{count} │ No extractable text.")
                    partial = True
                    continue
                require(
                    len(text) <= 65536 and "\0" not in text,
                    "This PDF page is too large or contains invalid text.",
                )
                for line, value in enumerate(text.splitlines(), 1):
                    rows.append(f"PDF {number}/{count} · {line} │ {value}")
                    require(len(rows) <= 50000, "Too many PDF rows. Request fewer pages.")
            return rows, last + 1 if last < count else None, partial or first > 1 or last < count
    except CommandError:
        raise
    except Exception:
        raise CommandError("Could not read the PDF.") from None
