"""Private project catalog. Display names never participate in filesystem lookups."""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import stat
import unicodedata
from contextlib import closing, contextmanager
from pathlib import Path

from pcp.desktop_data import DesktopData, _checked, _storage_identity

_UNAVAILABLE = "This project is unavailable or its storage location changed."
_KEY = re.compile(r"[a-f0-9]{32}")


def _name(value):
    if not isinstance(value, str) or not value.isprintable():
        raise ValueError("Enter a single-line project name.")
    name = unicodedata.normalize("NFC", value.strip())
    if not 1 <= len(name) <= 80 or name.startswith(".") or any(c in name for c in "/\\:<>"):
        raise ValueError("Enter a project name of up to 80 characters without paths or markup.")
    return name


def _check_key(value):
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise ValueError(_UNAVAILABLE)


class Projects:
    """One local catalog. Each launch starts in the owner's original workspace."""

    def __init__(self, home: Path, persistent: DesktopData):
        self._persistent = self._active = persistent
        self._key = None
        self._lock = persistent._lock
        self._home = Path(home).absolute()
        if self._home != persistent._home or ".." in self._home.parts:
            raise ValueError(_UNAVAILABLE)
        self._folder = self._home / "projects"
        try:
            persistent._check_storage()
            self._folder.mkdir(mode=0o700, exist_ok=True)
            _checked(self._folder, managed=True)
            self._identity = self._folder.lstat()
            if not stat.S_ISDIR(self._identity.st_mode):
                raise ValueError(_UNAVAILABLE)
        except OSError:
            raise ValueError(_UNAVAILABLE) from None
        with self._catalog(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_projects(
                id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL, folded TEXT NOT NULL UNIQUE,
                storage TEXT NOT NULL)""")

    @contextmanager
    def _catalog(self, *, write=False):
        with self._lock:
            try:
                self._persistent._check_storage()
                _checked(self._folder, managed=True)
                if not os.path.samestat(self._identity, self._folder.lstat()):
                    raise ValueError(_UNAVAILABLE)
                with closing(self._persistent._store._connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield db
            except sqlite3.IntegrityError:
                raise ValueError("Choose a different project name.") from None
            except (OSError, sqlite3.Error):
                raise ValueError(_UNAVAILABLE) from None

    def _lookup(self, db, key):
        _check_key(key)
        row = db.execute("SELECT id,name,storage FROM desktop_projects WHERE id=?", (key,)).fetchone()
        if not row or json.dumps(_storage_identity(self._folder / key)) != row["storage"]:
            raise ValueError(_UNAVAILABLE)
        return row

    @property
    def active(self) -> DesktopData:
        with self._lock:
            self._active._check_storage()
            return self._active

    @property
    def current(self) -> dict | None:
        with self._lock:
            if self._key is None:
                return None
            with self._catalog() as db:
                row = self._lookup(db, self._key)
                return {"id": self._key, "name": row["name"]}

    def list(self) -> list[dict]:
        with self._catalog() as db:
            return [dict(row) for row in db.execute("SELECT id,name FROM desktop_projects ORDER BY rowid")]

    def create(self, name: str) -> dict:
        name = _name(name)
        with self._lock:
            with self._catalog(write=True) as db:
                if db.execute("SELECT 1 FROM desktop_projects WHERE folded=?", (name.casefold(),)).fetchone():
                    raise ValueError("Choose a different project name.")
                key = secrets.token_hex(16)
                path = self._folder / key
                path.mkdir(mode=0o700)
                data = DesktopData(path, private_root=self._home)
                db.execute(
                    "INSERT INTO desktop_projects(id,name,folded,storage) VALUES(?,?,?,?)",
                    (key, name, name.casefold(), json.dumps(data._identity)),
                )
            self._key, self._active = key, data
            return {"id": key, "name": name}

    def select(self, key: str | None) -> dict | None:
        with self._lock:
            if key is None:
                self._key, self._active = None, self._persistent
                return None
            with self._catalog() as db:
                row = self._lookup(db, key)
                data = (
                    self._active
                    if key == self._key
                    else DesktopData(self._folder / key, private_root=self._home)
                )
                if json.dumps(data._identity) != row["storage"]:
                    raise ValueError(_UNAVAILABLE)
            self._key, self._active = key, data
            return {"id": key, "name": row["name"]}

    def rename(self, key: str, name: str) -> dict:
        name = _name(name)
        with self._catalog(write=True) as db:
            self._lookup(db, key)
            db.execute("UPDATE desktop_projects SET name=?,folded=? WHERE id=?", (name, name.casefold(), key))
            return {"id": key, "name": name}
