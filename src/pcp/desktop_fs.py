"""One-level views, checked text updates and exclusive copies within local selections."""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import secrets
import stat
import struct
import sys
import unicodedata
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from threading import RLock

_UNAVAILABLE = "This item changed or is no longer available. Refresh its parent folder."
_WRITE_LOCK = RLock()
_TEXT_LIMIT = 1024 * 1024
_COPY_LIMIT = 32 * 1024 * 1024
# Separate work and output limits even if a directory consists mostly of excluded entries.
_MAX_VISIBLE = 4096
_MAX_VISITED = 8192
_SYSTEM = set(
    "applications bin boot cores dev etc lib lib32 lib64 lost+found media mnt net network nix "
    "private proc programdata recovery root run sbin snap sys system tmp usr var volumes windows "
    "windows.old wsl".split()
) | {"program files", "program files (x86)"}
_PRIVATE = set(
    "appdata library keychains keyrings $recycle.bin cx.pcp.desktop chrome chromium firefox mozilla "
    "brave-browser bravesoftware edge opera safari vivaldi cookies places.sqlite logins.json "
    "history sessions indexeddb mail outlook thunderbird 1password bitwarden keepass lastpass "
    "gnupg gpg ssh aws kube kubeconfig netrc shadow passwd known_hosts authorized_keys cloudstorage "
    "profiles keyring keychain sessionstore.jsonlz4 containerd dockerconfigjson".split()
) | {
    "application data",
    "application support",
    "local settings",
    "system volume information",
    "microsoft edge",
    "tor browser",
    "user data",
    "browser profiles",
    "browser profile",
    "firefox profiles",
    "login data",
    "web data",
    "local state",
    "session storage",
    "local storage",
    "google drive",
    "icloud drive",
}
_SECRET = re.compile(
    r"(?:^|[^a-z0-9])(?:secrets?|credentials?|creds?|pass(?:word|wd|phrase)s?|tokens?|"
    r"auth(?:entication)?|oauth|api[-_ ]?keys?|private[-_ ]?keys?|access[-_ ]?keys?|"
    r"client[-_ ]?secrets?|access[-_ ]?tokens?|refresh[-_ ]?tokens?|wallets?|cookies?|"
    r"id_(?:rsa|dsa|ecdsa|ed25519)|ssh_host|secrets?store|service[-_ ]?accounts?|"
    r"credential[-_ ]?store|keystore|auth[-_ ]?tokens?|ssh[-_ ]?keys?|recovery[-_ ]?codes?)(?:[^a-z0-9]|$)"
)
_STORE = re.compile(
    r"(?:^|\.)(?:env|key|pem|p8|p12|pfx|ppk|jks|keystore|keychain(?:-db)?|kdbx?|ovpn|rdp|"
    r"gpg|pgp|mobileprovision|tfstate|db[0-9]*|sqlite[0-9]*|mdb|pst|ost)(?:[.\-]|$)"
)
_WINDOWS_UNSAFE = (
    stat.FILE_ATTRIBUTE_REPARSE_POINT
    | stat.FILE_ATTRIBUTE_HIDDEN
    | stat.FILE_ATTRIBUTE_SYSTEM
    | stat.FILE_ATTRIBUTE_DEVICE
    | stat.FILE_ATTRIBUTE_OFFLINE
    | 0x00040000
    | 0x00400000  # RECALL_ON_OPEN / RECALL_ON_DATA_ACCESS
)
_MAC_UNSAFE = getattr(stat, "UF_HIDDEN", 0x8000) | 0x40000000  # SF_DATALESS


def _normal(name):
    return unicodedata.normalize("NFC", name).strip().casefold()


def _visible(name, top=False):
    key = _normal(name)
    return bool(key) and not (
        key.startswith((".", "~$", "onedrive"))
        or not name.isprintable()
        or any(c in name for c in "/\\:")
        or key in _PRIVATE
        or (top and key in _SYSTEM)
        or _SECRET.search(key)
        or _STORE.search(key)
    )


def _fixed(anchor):
    return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(anchor)) == 3  # DRIVE_FIXED


def local_roots() -> dict[str, Path]:
    """Describe candidates only. Neither enumerate directories nor follow links here."""
    result = {"Home": Path.home()}
    if os.name == "nt":
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for index in range(26):
            name = chr(65 + index) + ":"
            if mask & (1 << index) and _fixed(name + "\\"):
                result[name] = Path(name + "\\")
    else:
        result["/"] = Path("/")
    return result


def _linux_mounts(lines):
    # st_dev alone cannot detect bind mounts. Check the kernel's own mount table before lstat.
    local = {"ext2", "ext3", "ext4", "btrfs", "xfs", "zfs", "tmpfs", "overlay", "f2fs", "bcachefs", "rootfs"}
    mounts = {}
    for line in lines:
        before, _, after = line.partition(" - ")
        field = before.split()[4]
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)
        mounts[Path(path)] = after.split()[0] in local
    return mounts


def _mac_mounts():
    """Darwin statfs64 layout (sys/mount.h). MNT_NOWAIT avoids polling remote disks."""
    import ctypes as c

    class StatFS(c.Structure):
        _fields_ = [
            ("header", c.c_uint32 * 16),
            ("flags", c.c_uint32),
            ("subtype", c.c_uint32),
            ("type", c.c_char * 16),
            ("path", c.c_char * 1024),
            ("source", c.c_char * 1024),
            ("extra", c.c_uint32 * 8),
        ]

    libc = c.CDLL(None)
    get = getattr(libc, "getfsstat$INODE64", None) or libc.getfsstat
    get.argtypes = [c.POINTER(StatFS), c.c_int, c.c_int]
    get.restype = c.c_int
    count = get(None, 0, 2)
    if not 0 < count <= 65536:
        raise ValueError(_UNAVAILABLE)
    table = (StatFS * (count + 8))()
    count = get(table, c.sizeof(table), 2)
    if not 0 < count < len(table):
        raise ValueError(_UNAVAILABLE)
    return {
        Path(os.fsdecode(row.path)): bool(row.flags & 0x1000 and not row.flags & (0x200 | 0x00400000))
        for row in table[:count]
    }


def _mounts():
    if os.name == "nt":
        return {}
    if sys.platform == "darwin":
        table = _mac_mounts()
    else:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as stream:
            table = _linux_mounts(stream)
    if not table.get(Path("/")):
        raise ValueError(_UNAVAILABLE)
    return table


def _windows_fd(path, directory):
    """Hold directory handles without delete sharing so path-based scandir cannot be redirected."""
    import ctypes as c
    import msvcrt
    from ctypes import wintypes as w

    kernel = c.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    create.restype = w.HANDLE
    # OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT.
    access = 0x80 if directory else 0x80000000  # FILE_READ_ATTRIBUTES or GENERIC_READ
    handle = create(str(path), access, 1, None, 3, 0x02000000 | 0x00200000, None)
    if handle == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(w.HANDLE(handle))
        raise


def _flags_ok(info):
    return not (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & _WINDOWS_UNSAFE
        or getattr(info, "st_flags", 0) & _MAC_UNSAFE
    )


def _identity(info):
    return (info.st_dev, info.st_ino)


_STATX = getattr(ctypes.CDLL(None), "statx", None) if sys.platform == "linux" else None


def _birth(info, fd, name):
    if _STATX is not None:
        # Linux can immediately reuse a deleted directory's inode. statx exposes creation time
        # without invalidating the handle every time files are added to the same directory.
        buffer = ctypes.create_string_buffer(256)
        flags = 0x100 | 0x800 | 0x1000  # AT_SYMLINK_NOFOLLOW, AT_NO_AUTOMOUNT, AT_EMPTY_PATH
        mask = 0x800 | 0x1000  # STATX_BTIME and STATX_MNT_ID (also catches a bind mount swap)
        if _STATX(-100 if fd is None else fd, os.fsencode(name), flags, mask, buffer) == 0:
            fields = ctypes.c_uint32.from_buffer(buffer).value
            return (
                buffer.raw[80:92] if fields & 0x800 else None,
                buffer.raw[144:152] if fields & 0x1000 else None,
            )
    return getattr(info, "st_birthtime_ns", getattr(info, "st_birthtime", None))


def file_stamp(info):
    # Windows 3.12 path stat reports creation time in ctime while fstat reports
    # change time. Use the explicit creation field to retain existing path stamps.
    timestamp = info.st_ctime_ns
    if os.name == "nt":
        timestamp = getattr(info, "st_birthtime_ns", timestamp)
    return _identity(info) + (info.st_size, info.st_mtime_ns, timestamp)


def _stamp(info, fd, name=""):
    if stat.S_ISDIR(info.st_mode):
        return _identity(info) + (_birth(info, fd, name),)
    return file_stamp(info)


def _require(ok):
    if not ok:
        raise ValueError(_UNAVAILABLE)


def _guard(method):
    @wraps(method)
    def checked(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError):
            raise ValueError(_UNAVAILABLE) from None

    return checked


@dataclass(frozen=True, slots=True)
class Entry:
    root: str
    parts: tuple[str, ...]
    directory: bool
    size: int
    version: str
    _trail: tuple[tuple, ...] = field(repr=False)

    @property
    def name(self):
        return self.parts[-1] if self.parts else self.root


def _validate_text(raw: bytes) -> str:
    _require(isinstance(raw, bytes) and len(raw) <= _TEXT_LIMIT)
    _require(not re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", raw))
    return raw.decode("utf-8")


def _windows_replace(target, source, backup):
    """Keep the original file available for checking and rollback."""
    from ctypes import wintypes as w

    replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
    replace.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.DWORD, w.LPVOID, w.LPVOID]
    replace.restype = w.BOOL
    if not replace(str(target), str(source), str(backup) if backup else None, 0, None, None):
        raise ctypes.WinError(ctypes.get_last_error())


def _windows_access(path):
    """Compare owner and DACL before putting any bytes in a staging file."""
    from ctypes import wintypes as w

    read = ctypes.WinDLL("advapi32", use_last_error=True).GetFileSecurityW
    read.argtypes = [w.LPCWSTR, w.DWORD, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD)]
    read.restype = w.BOOL
    buffer = ctypes.create_string_buffer(65536)
    needed = w.DWORD()
    # OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    _require(
        read(str(path), 5, buffer, len(buffer), ctypes.byref(needed)) and 0 < needed.value <= len(buffer)
    )
    return buffer.raw[: needed.value]


def _same_windows_access(staged: bytes, previous: bytes) -> bool:
    """Compare self-relative security descriptors of two ordinary files."""
    if staged == previous:
        return True
    # ReplaceFileW can mark every ACE as inherited and set SE_DACL_AUTO_INHERITED.
    # Accept only this transition. Keep the owner, ACE order, SIDs, rights and
    # all other flags byte-identical. Never write a modified security descriptor.
    if (
        len(staged) != len(previous)
        or len(previous) < 20
        or staged[2:4] != b"\x04\x80"
        or previous[2:4] != b"\x04\x84"
    ):
        return False
    acl = struct.unpack_from("<I", previous, 16)[0]
    if not 20 <= acl <= len(previous) - 8:
        return False
    size, count = struct.unpack_from("<HH", previous, acl + 2)
    if not count or acl + size > len(previous):
        return False
    normalized = bytearray(previous)
    normalized[3] = 0x80
    pos = acl + 8
    for _ in range(count):
        if pos + 4 > acl + size:
            return False
        kind, flags, length = struct.unpack_from("<BBH", previous, pos)
        if kind not in (0, 1) or flags != 0x10 or length < 16 or pos + length > acl + size:
            return False
        normalized[pos + 1] = 0
        pos += length
    return staged == normalized


def _posix_metadata(source, dest, old):
    """Keep local permissions and metadata, or fail before publishing."""
    _require(old.st_uid == os.geteuid() and not old.st_mode & 0o7000)
    _require(_stamp(os.fstat(source), source) == _stamp(old, None))
    if sys.platform == "darwin":
        copy = ctypes.CDLL(None, use_errno=True).fcopyfile
        copy.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]
        copy.restype = ctypes.c_int
        _require(copy(source, dest, None, 7) == 0)  # COPYFILE_ACL | COPYFILE_STAT | COPYFILE_XATTR
    else:
        if os.fstat(dest).st_gid != old.st_gid:
            os.fchown(dest, -1, old.st_gid)
        # Remove inherited entries before setting the mode, so a group mask cannot
        # accidentally enable an unrelated ACL on the staging file.
        acl = "system.posix_acl_access"

        def attrs(fd):
            return {key: os.getxattr(fd, key) for key in os.listxattr(fd)}

        original = attrs(source)
        _require("security.capability" not in original)
        inherited = attrs(dest)
        if acl in inherited and acl not in original:
            os.removexattr(dest, acl)
        for key, value in original.items():
            if inherited.get(key) != value:
                _require(key == acl or key.startswith("user."))
                os.setxattr(dest, key, value)
        os.fchmod(dest, old.st_mode & 0o777)
        _require(attrs(dest) == original)
    staged = os.fstat(dest)
    _require((old.st_mode, old.st_uid, old.st_gid) == (staged.st_mode, staged.st_uid, staged.st_gid))


def _rename(fd, first, second, *, exchange):
    """Atomic swap or exclusive creation. Never fall back to unchecked replacement."""
    libc = ctypes.CDLL(None, use_errno=True)
    swap = getattr(libc, "renameatx_np" if sys.platform == "darwin" else "renameat2", None)
    _require(swap is not None)
    swap.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    swap.restype = ctypes.c_int
    # RENAME_SWAP and RENAME_EXCHANGE both use bit 1. RENAME_EXCL and RENAME_NOREPLACE differ.
    flags = 2 if exchange else (4 if sys.platform == "darwin" else 1)
    if swap(fd, os.fsencode(first), fd, os.fsencode(second), flags):
        raise OSError(ctypes.get_errno(), "Cannot publish this file.")


@dataclass(frozen=True)
class _Parent:
    """Use a pinned POSIX directory or the chain of non-delete-shared Windows handles."""

    path: Path
    fd: int

    @property
    def relative(self):
        return None if os.name == "nt" else self.fd

    def ref(self, name):
        return self.path / name if os.name == "nt" else name

    def info(self, name):
        return os.stat(self.ref(name), dir_fd=self.relative, follow_symlinks=False)

    def discard(self, name, identity, *, directory=False):
        try:
            if _identity(self.info(name)) == identity:
                remove = os.rmdir if directory else os.unlink
                remove(self.ref(name), dir_fd=self.relative)
        except FileNotFoundError:
            pass

    @contextmanager
    def stage(self, raw, leaf, old):
        name = ".pcp-" + secrets.token_hex(16)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(self.ref(name), flags, 0o600, dir_fd=self.relative)
        identity = _identity(os.fstat(fd))
        try:
            try:
                if old and os.name == "nt":
                    _require(
                        _same_windows_access(_windows_access(self.ref(name)), _windows_access(self.ref(leaf)))
                    )
                remaining = memoryview(raw)
                while remaining:
                    count = os.write(fd, remaining)
                    _require(count > 0)
                    remaining = remaining[count:]
                if old and os.name != "nt":
                    source = os.open(leaf, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
                    try:
                        _posix_metadata(source, fd, old)
                    finally:
                        os.close(source)
                os.fsync(fd)
                staged = os.fstat(fd)
                _require(staged.st_nlink == 1 and staged.st_size == len(raw))
            finally:
                os.close(fd)
            _require(_identity(self.info(name)) == identity)
            yield name, identity
        finally:
            # After an exchange the staging name may hold another writer's data.
            self.discard(name, identity)

    def install(self, temp, name, replace):
        if os.name != "nt":
            _rename(self.fd, temp, name, exchange=replace)
            return temp if replace else None
        if not replace:
            os.rename(self.ref(temp), self.ref(name))  # Windows refuses existing targets.
            return None
        backup = ".pcp-" + secrets.token_hex(16)
        try:
            _windows_replace(self.ref(name), self.ref(temp), self.ref(backup))
        except OSError:
            # ReplaceFile can fail after moving the original to its backup name.
            if not os.path.lexists(self.ref(name)) and os.path.lexists(self.ref(backup)):
                os.rename(self.ref(backup), self.ref(name))
            raise
        return backup

    def rollback(self, name, identity, backup):
        if not backup:
            self.discard(name, identity)
        elif _identity(self.info(name)) == identity:
            if os.name == "nt":
                _windows_replace(self.ref(name), self.ref(backup), None)
            else:
                _rename(self.fd, name, backup, exchange=True)

    def verify_original(self, backup, previous, raw):
        # A rename may alter ctime. Compare the displaced inode, contents and mtime
        # to catch a change even between the last check and the atomic swap.
        info = self.info(backup)
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and _flags_ok(info))
        _require(_stamp(info, None)[:-1] == _stamp(previous, None)[:-1])
        _require(
            (info.st_mode, info.st_uid, info.st_gid) == (previous.st_mode, previous.st_uid, previous.st_gid)
        )
        fd = (
            _windows_fd(self.ref(backup), False)
            if os.name == "nt"
            else os.open(backup, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        )
        with os.fdopen(fd, "rb") as stream:
            _require(_identity(os.fstat(fd)) == _identity(info))
            _require(stream.read(len(raw) + 1) == raw)
            _require(_stamp(os.fstat(fd), fd) == _stamp(info, None))


class SafeFS:
    """A local selection. Each call reopens and checks the entire chain from the volume root."""

    def __init__(self, roots: dict[str, Path], private: Path | None, *, _scope_base: Path | None = None):
        self._key = secrets.token_bytes(32)
        # A reviewed subfolder must still enforce the original volume boundary at every open.
        self._scope_base = _scope_base
        self._roots = {}
        self._entries = {}
        self._private = tuple(map(_normal, Path(private).absolute().parts)) if private is not None else None
        try:
            self._private_id = _identity(Path(private).lstat()) if private is not None else None
        except FileNotFoundError:
            self._private_id = None
        self.excluded = [
            "Hidden items, system folders, links and special files",
            "Network locations, mounted folders and cloud placeholders",
            "PCP app data, browser profiles and common credential or secret files",
            "Other files may still contain private information. Contents are not scanned for secrets.",
        ]
        for label, root in roots.items():
            try:
                root = Path(root)
                _require(isinstance(label, str) and label and label.isprintable())
                _require(root.is_absolute() and not root.anchor.startswith(("\\\\", "//")))
                if os.name == "nt":
                    _require(_fixed(root.anchor))
                with self._open(root, (), True) as (_, trail):
                    entry = self._entry(label, (), True, 0, trail)
                self._roots[label] = root
                self._entries[label] = entry
            except (OSError, ValueError, IndexError):
                continue

    @property
    def roots(self) -> dict[str, Path]:
        return self._roots.copy()

    def _entry(self, label, parts, directory, size, trail):
        # Bind the complete relative path and all identities to this instance before any path lookup.
        payload = repr((label, parts, directory, size, trail)).encode()
        version = hashlib.blake2b(payload, key=self._key, digest_size=16).hexdigest()
        return Entry(label, parts, directory, size, version, trail)

    def _trusted(self, entry):
        _require(type(entry) is Entry)
        expected = self._entry(entry.root, entry.parts, entry.directory, entry.size, entry._trail)
        _require(entry == expected)
        return self._roots[entry.root]

    def _permitted(self, path, info, *, anchor=False):
        if not anchor:
            _require(_flags_ok(info))
        _require(info.st_ino and _identity(info) != self._private_id)
        _require(tuple(map(_normal, path.parts)) != self._private)
        _require(stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1))

    @staticmethod
    def _boundary(path, parent, info):
        # macOS exposes the local Data volume through a firmlink at /Users.
        if sys.platform != "darwin" or path != Path("/Users"):
            _require(info.st_dev == parent[0])

    @contextmanager
    def _open(self, root, parts, directory, expected=None, mounts=None):
        target = root.joinpath(*parts)
        if mounts is None:
            mounts = _mounts()
        trail = []
        checks = []
        fd = None
        with ExitStack() as stack:
            for index, path in enumerate((*reversed(target.parents), target)):
                anchor = index == 0
                descend = index >= len((self._scope_base or root).parts)
                folder = path != target or directory
                if not anchor:
                    _require(_visible(path.name))
                if index == 1 and _normal(path.name) in {
                    "dev",
                    "proc",
                    "sys",
                    "etc",
                    "run",
                    "volumes",
                    "mnt",
                    "media",
                }:
                    raise ValueError(_UNAVAILABLE)
                if path in mounts:
                    _require(mounts[path] and not descend)
                parent_fd = fd
                name = str(path) if anchor or os.name == "nt" else path.name

                def inspect(name=name, parent_fd=parent_fd, path=path, anchor=anchor):
                    info = os.stat(name, dir_fd=parent_fd if os.name != "nt" else None, follow_symlinks=False)
                    self._permitted(path, info, anchor=anchor)
                    return info

                before = inspect()
                _require(stat.S_ISDIR(before.st_mode) == folder)
                if descend:
                    self._boundary(path, trail[-1], before)
                stamp = _stamp(before, parent_fd, name)
                if expected is not None:
                    _require(stamp == expected[index])
                if os.name == "nt":
                    fd = _windows_fd(path, folder)
                else:
                    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_NOCTTY", 0)
                    fd = os.open(name, flags | (os.O_DIRECTORY if folder else 0), dir_fd=parent_fd)
                stack.callback(os.close, fd)
                opened = os.fstat(fd)
                self._permitted(path, opened, anchor=anchor)
                _require(_stamp(opened, fd) == stamp)
                trail.append(stamp)
                checks.append((fd, inspect, stamp, parent_fd, name))
            yield fd, tuple(trail)
            # Do not release bytes or directory entries if a component moved during the operation.
            for handle, inspect, stamp, parent_fd, name in reversed(checks):
                opened = os.fstat(handle)
                _require(_stamp(opened, handle) == _stamp(inspect(), parent_fd, name) == stamp)
                if stat.S_ISREG(opened.st_mode):
                    _require(opened.st_nlink == 1)

    @_guard
    def root(self, label: str) -> Entry:
        entry = self._entries[label]
        self.check(entry)
        return entry

    @_guard
    def parent(self, entry: Entry) -> Entry | None:
        self._trusted(entry)
        if not entry.parts:
            self.check(entry)
            return None
        parent = self._entry(entry.root, entry.parts[:-1], True, 0, entry._trail[:-1])
        self.check(parent)
        return parent

    @_guard
    def check(self, entry: Entry) -> None:
        root = self._trusted(entry)
        with self._open(root, entry.parts, entry.directory, entry._trail):
            pass

    @_guard
    def modified(self, entry: Entry) -> int:
        """Return the checked item's modification time, in nanoseconds since the epoch."""
        root = self._trusted(entry)
        with self._open(root, entry.parts, entry.directory, entry._trail) as (fd, trail):
            # Directory identities deliberately survive edits to children. File stamps
            # already include (device, inode, size, mtime_ns, ctime_ns).
            return os.fstat(fd).st_mtime_ns if entry.directory else trail[-1][3]

    @_guard
    def children(self, entry: Entry, *, limit: int) -> tuple[list[Entry], bool]:
        root = self._trusted(entry)
        _require(entry.directory and type(limit) is int and limit >= 0)
        path = root.joinpath(*entry.parts)
        top = path == Path(path.anchor) or (not entry.parts and entry.root == "/")
        mounts = _mounts()
        visible = []
        truncated = False
        with self._open(root, entry.parts, True, entry._trail, mounts) as (fd, trail):
            with os.scandir(path if os.name == "nt" else fd) as listing:
                for index, row in enumerate(listing):
                    if index >= _MAX_VISITED:
                        truncated = True
                        break
                    if not _visible(row.name, top):
                        continue
                    child = path / row.name
                    if child in mounts:
                        continue
                    try:
                        # Windows DirEntry.stat() may return zero for the volume and file ID.
                        info = child.lstat() if os.name == "nt" else row.stat(follow_symlinks=False)
                        self._permitted(child, info)
                        self._boundary(child, trail[-1], info)
                    except (OSError, ValueError):
                        continue
                    if len(visible) >= min(limit, _MAX_VISIBLE):
                        truncated = True
                        break
                    folder = stat.S_ISDIR(info.st_mode)
                    visible.append(
                        self._entry(
                            entry.root,
                            entry.parts + (row.name,),
                            folder,
                            0 if folder else info.st_size,
                            trail + (_stamp(info, fd, row.name),),
                        )
                    )
        visible.sort(key=lambda item: (not item.directory, item.name.casefold(), item.name))
        return visible, truncated

    @_guard
    def read(self, entry: Entry, *, limit: int) -> bytes:
        root = self._trusted(entry)
        _require(not entry.directory and type(limit) is int and 0 <= entry.size <= limit)
        with self._open(root, entry.parts, False, entry._trail) as (fd, _):
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(entry.size + 1)
            _require(len(data) == entry.size)
        return data

    @contextmanager
    def _destination(self, folder, name):
        root = self._trusted(folder)
        path = root.joinpath(*folder.parts)
        top = path == Path(path.anchor) or (not folder.parts and folder.root == "/")
        _require(folder.directory and isinstance(name, str) and _visible(name, top))
        _require(name == name.strip() and not name.endswith(".") and len(name.encode()) <= 255)
        if os.name == "nt":
            _require(not re.search(r'[<>"|?*]', name))
            _require(
                not re.fullmatch(
                    r"(?i)(?:con|nul|aux|prn|conin\$|conout\$|(?:com|lpt)[1-9¹²³])",
                    name.split(".", 1)[0].strip(),
                )
            )
        target = path / name
        _require(tuple(map(_normal, target.parts)) != self._private and target not in _mounts())
        with self._open(root, folder.parts, True, folder._trail) as (fd, _):
            yield _Parent(path, fd)

    def _created(self, folder, parent, name, info):
        path = parent.path / name
        self._permitted(path, info)
        self._boundary(path, folder._trail[-1], info)
        stamp = _stamp(info, parent.relative, parent.ref(name))
        directory = stat.S_ISDIR(info.st_mode)
        return self._entry(
            folder.root,
            (*folder.parts, name),
            directory,
            0 if directory else info.st_size,
            (*folder._trail, stamp),
        )

    @_guard
    def check_destination(self, folder: Entry, name: str) -> None:
        """Check a preview without creating a reservation. Publication remains exclusive."""
        with self._destination(folder, name) as parent:
            try:
                parent.info(name)
            except FileNotFoundError:
                return
            raise ValueError(_UNAVAILABLE)

    @_guard
    def mkdir(self, entry: Entry, name: str) -> Entry:
        with _WRITE_LOCK, self._destination(entry, name) as parent:
            os.mkdir(parent.ref(name), 0o700, dir_fd=parent.relative)
            info = parent.info(name)
            try:
                created = self._created(entry, parent, name, info)
                _require(created.directory)
                self.check(created)
                return created
            except BaseException:
                parent.discard(name, _identity(info), directory=True)
                raise

    @_guard
    def copy(self, source: Entry, folder: Entry, *, name: str | None = None, live=lambda: True) -> Entry:
        """Copy regular file bytes to a new child, never overwriting an existing object."""
        self._trusted(source)
        self._trusted(folder)
        _require(not source.directory and source.size <= _COPY_LIMIT and folder.directory and live())
        leaf = source.name if name is None else name
        with _WRITE_LOCK, self._destination(folder, leaf) as parent:
            _require(live())
            raw = self.read(source, limit=_COPY_LIMIT)
            _require(live())
            with parent.stage(raw, leaf, None) as (temp, identity):
                self.check(source)
                self.check(folder)
                _require(live())
                parent.install(temp, leaf, False)
                try:
                    info = parent.info(leaf)
                    _require(_identity(info) == identity and live())
                    created = self._created(folder, parent, leaf, info)
                    _require(self.read(created, limit=_COPY_LIMIT) == raw)
                    self.check(source)
                    _require(live())
                    return created
                except BaseException:
                    parent.rollback(leaf, identity, None)
                    raise

    @_guard
    def write(self, entry: Entry, text: str, *, name: str | None = None) -> Entry:
        """Create a new direct child, or replace the exact checked text file."""
        self._trusted(entry)
        _require(isinstance(text, str) and entry.directory == (name is not None))
        raw = text.encode("utf-8")
        _validate_text(raw)
        folder = entry if entry.directory else self.parent(entry)
        leaf = name if entry.directory else entry.name
        with _WRITE_LOCK, self._destination(folder, leaf) as parent:
            old = None
            if not entry.directory:
                original = self.read(entry, limit=_TEXT_LIMIT)
                _validate_text(original)
                old = parent.info(leaf)
                _require(_stamp(old, None) == entry._trail[-1] and old.st_mode & 0o222)
            with parent.stage(raw, leaf, old) as (temp, identity):
                self.check(entry)
                backup = parent.install(temp, leaf, not entry.directory)
                try:
                    info = parent.info(leaf)
                    _require(_identity(info) == identity)
                    if backup:
                        parent.verify_original(backup, old, original)
                    created = self._created(folder, parent, leaf, info)
                    _require(self.read(created, limit=_TEXT_LIMIT) == raw)
                except BaseException:
                    parent.rollback(leaf, identity, backup)
                    raise
                if backup:
                    parent.discard(backup, _identity(old))
                return created


@_guard
def scoped_folder(path: Path, private: Path) -> SafeFS:
    """Rebase an explicit local selection without granting its parent or resolving links."""
    path = Path(path)
    _require(path.is_absolute() and path.name and ".." not in path.parts and private is not None)
    candidates = [(label, root) for label, root in local_roots().items() if path.is_relative_to(root)]
    label, base = max(candidates, key=lambda match: len(match[1].parts))
    parts = path.relative_to(base).parts
    if label == "/" or base == Path(base.anchor):
        _require(parts and _visible(parts[0], top=True))
    scope = SafeFS({"Folder": path}, private, _scope_base=base)
    scope.root("Folder")
    if os.name == "nt":
        # Reject DOS short-name aliases for excluded ancestors, after the no-follow checks.
        _require(Path(os.path.realpath(path, strict=True)) == path)
    return scope


@_guard
def replace_selected(path: Path, stamp: tuple, raw: bytes, *, private: Path | None = None) -> tuple:
    """Update an ordinary Desktop selection with exactly its existing five-field stamp."""
    path = Path(path)
    _require(path.is_absolute() and ".." not in path.parts and path.name)
    _require(isinstance(stamp, tuple) and len(stamp) == 5 and all(type(n) is int for n in stamp))
    text = _validate_text(raw)
    fs = SafeFS({"Selection": path.parent}, private)
    parent = fs.root("Selection")
    item = fs._entry(parent.root, (path.name,), False, stamp[2], (*parent._trail, stamp))
    return fs.write(item, text)._trail[-1]
