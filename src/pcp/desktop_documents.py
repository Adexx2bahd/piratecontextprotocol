"""Read bounded Office Open XML previews from bytes the user has already shared.

Only named document parts are parsed. Never extract archives, run macros, follow
external relationships, evaluate formulas or use an operating system application.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from dataclasses import dataclass

EXTENSIONS = {".docx", ".pptx", ".xlsx"}
MAX_RAW = 12 * 1024**2
MAX_XML = 4 * 1024**2
MAX_EXPANDED = 12 * 1024**2
MAX_PREVIEW = 1024**2
MAX_SHEETS = 64
MAX_SLIDES = 240
MAX_SLOTS = 150000
MAX_COL = 256
UNAVAILABLE = "Office preview unavailable. The file may be protected, damaged or too large."
_FORMULA = "[formula omitted]"
_ERROR = "[error cell]"
_REF = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
_OFF = {"0", "false", "off", "no"}


def _require(condition):
    if not condition:
        raise ValueError(UNAVAILABLE)


def _tag(node):
    return node.tag.rsplit("}", 1)[-1]


def _attr(node, key, default=""):
    return next((v for k, v in node.attrib.items() if k.rsplit("}", 1)[-1] == key), default)


def _hidden(element):
    return _attr(element, "hidden", "0").lower() not in _OFF


@dataclass(frozen=True, slots=True, repr=False)
class Sheet:
    name: str
    rows: tuple[tuple[str, ...], ...]

    def csv_text(self):
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer, lineterminator="\r\n")
        writer.writerows(self.rows)
        return buffer.getvalue()


@dataclass(frozen=True, slots=True, repr=False)
class Document:
    text: str
    sheets: tuple[Sheet, ...] = ()


class _Book:
    def __init__(self, archive):
        self.archive = archive
        names = archive.namelist()
        _require(len(names) <= 2048 and len(set(names)) == len(names))
        self.remaining = MAX_EXPANDED
        self.room = MAX_PREVIEW
        self.nodes = 160000
        self.slots = MAX_SLOTS
        self.lines = []

    def add(self, text):
        self.room -= len(text.encode()) + 1
        _require(self.room >= 0)
        self.lines.append(text)

    def xml(self, name):
        from defusedxml import ElementTree as xml

        info = self.archive.getinfo(name)
        _require(
            info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            and not info.flag_bits & 1
            and 0 < info.file_size <= min(MAX_XML, self.remaining)
        )
        self.remaining -= info.file_size
        with self.archive.open(info) as stream:
            events = xml.iterparse(
                stream, events=("start", "end"), forbid_dtd=True, forbid_entities=True, forbid_external=True
            )
            depth = 0
            for event, _ in events:
                if event == "start":
                    depth += 1
                    self.nodes -= 1
                    _require(depth <= 64 and self.nodes >= 0)
                else:
                    depth -= 1
        return events.root

    def parts(self, folder, document, kind):
        # Resolve only conventional local slide or worksheet package names.
        # ZIP member names never become filesystem paths.
        rels = self.xml(f"{folder}/_rels/{document}.xml.rels")
        matched = {}
        for rel in rels:
            if _tag(rel) != "Relationship" or not rel.get("Type", "").endswith("/" + kind):
                continue
            if rel.get("TargetMode", "Internal") != "Internal":
                continue
            dest = rel.get("Target", "").removeprefix("/" + folder + "/")
            _require(
                re.fullmatch(rf"{kind}s/{'sheet' if kind == 'worksheet' else 'slide'}[1-9][0-9]*\.xml", dest)
            )
            key = rel.get("Id")
            _require(key and key not in matched)
            matched[key] = f"{folder}/{dest}"
        return matched

    def word(self):
        root = self.xml("word/document.xml")
        _require(_tag(root) == "document")

        # A text box can itself contain a paragraph inside another paragraph.
        # Remove excluded subtrees before collecting visible runs.
        def filter_content(node):
            for child in list(node):
                if _tag(child) in ("del", "moveFrom", "drawing", "object", "pict", "txbxContent"):
                    node.remove(child)
                else:
                    filter_content(child)

        filter_content(root)
        self.add("DOCX · Main document paragraphs. Layout, comments, drawings and embedded objects excluded.")
        number = 0

        def walk(node):
            nonlocal number
            if _tag(node) == "p":
                number += 1
                chunks = []
                for run in node.iter():
                    if _tag(run) != "r":
                        continue
                    if any(
                        _tag(p) in ("vanish", "webHidden") and _attr(p, "val", "true") not in _OFF
                        for p in run.iter()
                    ):
                        continue
                    for part in run:
                        if _tag(part) == "t":
                            chunks.append(part.text or "")
                        elif _tag(part) in ("tab", "br", "cr"):
                            chunks.append(" ")
                text = "".join(chunks).strip()
                if text:
                    self.add(f"Paragraph {number} · {text}")
                return
            for child in node:
                walk(child)

        walk(root)

    def slides(self):
        root = self.xml("ppt/presentation.xml")
        _require(_tag(root) == "presentation")
        files = self.parts("ppt", "presentation", "slide")
        slides = [node for node in root.iter() if _tag(node) == "sldId"]
        _require(0 < len(slides) <= MAX_SLIDES)
        self.add(
            "PPTX · Slide text in presentation order. Hidden slides, notes and embedded objects excluded."
        )
        for i, node in enumerate(slides, 1):
            ident = next(v for k, v in node.attrib.items() if k.endswith("}id"))
            slide = self.xml(files[ident])
            _require(_tag(slide) == "sld")
            if slide.get("show", "1").lower() in _OFF:
                continue
            self.add(f"Slide {i}")
            for shape in slide.iter():
                if _tag(shape) != "sp" or any(_tag(p) == "cNvPr" and _hidden(p) for p in shape.iter()):
                    continue
                for para in shape.iter():
                    if _tag(para) == "p":
                        text = "".join(e.text or "" for e in para.iter() if _tag(e) == "t").strip()
                        if text:
                            self.add(text)

    def _value(self, cell, strings):
        if any(_tag(n) == "f" for n in cell):
            return _FORMULA
        kind = cell.get("t", "n")
        if kind == "inlineStr":
            return _joined_text(cell)
        value = next((x.text or "" for x in cell if _tag(x) == "v"), "")
        if kind == "s":
            _require(value.isascii() and value.isdigit() and len(value) <= 6)
            return strings[int(value)]
        if kind == "b":
            _require(value in ("0", "1"))
            return "TRUE" if value == "1" else "FALSE"
        if kind == "e":
            return _ERROR
        _require(kind in ("n", "d", "str"))
        return value

    def _sheet(self, name, part, strings):
        sheet = self.xml(part)
        _require(_tag(sheet) == "worksheet")
        hidden = set()
        for element in sheet.iter():
            if _tag(element) == "col" and _hidden(element):
                start, end = int(element.get("min")), int(element.get("max"))
                _require(1 <= start <= end <= 16384)
                hidden.update(range(start, min(MAX_COL, end) + 1))
        rows = []
        width = 0
        previous = 0
        for row in sheet.iter():
            if _tag(row) != "row" or _hidden(row):
                continue
            number = int(row.get("r", previous + 1))
            _require(previous < number <= 1048576)
            previous = number
            cells = {}
            previous_col = 0
            descriptions = []
            for cell in row:
                if _tag(cell) != "c":
                    continue
                m = _REF.fullmatch(cell.get("r", ""))
                _require(m and int(m[2]) == number)
                col = 0
                for char in m[1]:
                    col = col * 26 + ord(char) - 64
                _require(previous_col < col <= MAX_COL)
                previous_col = col
                if col in hidden:
                    continue
                value = self._value(cell, strings)
                _require(len(value) <= 16384)
                if value:
                    cells[col] = value
                    descriptions.append(f"{m[1]}={json.dumps(value, ensure_ascii=False)}")
            if cells:
                width = max(width, max(cells))
                self.add(f"Row {number} · " + " │ ".join(descriptions))
                rows.append(cells)
        columns = [i for i in range(1, width + 1) if i not in hidden]
        self.slots -= len(rows) * len(columns)
        _require(self.slots >= 0)
        return Sheet(name, tuple(tuple(row.get(i, "") for i in columns) for row in rows))

    def workbook(self):
        root = self.xml("xl/workbook.xml")
        _require(_tag(root) == "workbook")
        files = self.parts("xl", "workbook", "worksheet")
        strings = []
        if "xl/sharedStrings.xml" in self.archive.NameToInfo:
            strings = [_joined_text(item) for item in self.xml("xl/sharedStrings.xml") if _tag(item) == "si"]
        self.add(
            "XLSX · Visible sheets and rows. Raw cell values. Hidden columns, formulas, formatting and charts excluded."
        )
        sheets = []
        for item in root.iter():
            if _tag(item) != "sheet" or item.get("state", "visible") != "visible":
                continue
            title = item.get("name")
            _require(title and len(title) <= 128 and title.isprintable() and len(sheets) < MAX_SHEETS)
            self.add(f"Sheet {len(sheets) + 1} · {title}")
            sheets.append(self._sheet(title, files[_attr(item, "id")], strings))
        return tuple(sheets)


def _joined_text(element):
    return "".join(node.text or "" for node in element.iter() if _tag(node) == "t")


def extract(raw, name):
    """Return one bounded text projection for browse, search and Terminal."""
    suffix = name[name.rfind(".") :].lower()
    _require(suffix in EXTENSIONS and 0 < len(raw) <= MAX_RAW)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            book = _Book(archive)
            sheets = ()
            if suffix == ".docx":
                book.word()
            elif suffix == ".pptx":
                book.slides()
            else:
                sheets = book.workbook()
            if len(book.lines) == 1:
                book.add("No visible text in supported elements.")
            return Document("\n".join(book.lines), sheets)
    except Exception:
        # Never surface ZIP members, XML diagnostics, paths or stack traces to a reader.
        raise ValueError(UNAVAILABLE) from None
