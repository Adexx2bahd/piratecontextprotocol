"""Verify our NSIS build and exercise its exact sidecar without running the installer."""

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from xml.etree import ElementTree

from build import ROOT, TAURI, WORK, desktop_config, smoke

RELEASE = TAURI / "target/release"
HOST, OWNER = "Freebotter.exe", "pcp-owner.exe"
LICENSE = "LICENSE.txt"
MODEL = "Memory-Model-LICENSE.txt"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_user_manifest(installer):
    import pefile

    levels = []
    with pefile.PE(str(installer), fast_load=True) as image:
        image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        for resource in image.DIRECTORY_ENTRY_RESOURCE.entries:
            if resource.id != pefile.RESOURCE_TYPE["RT_MANIFEST"]:
                continue
            for entry in resource.directory.entries:
                for language in entry.directory.entries:
                    data = language.data.struct
                    manifest = ElementTree.fromstring(image.get_data(data.OffsetToData, data.Size))
                    levels.extend(manifest.findall(".//{*}requestedExecutionLevel"))
    if not levels or any(
        level.get("level") != "asInvoker" or level.get("uiAccess", "false") != "false" for level in levels
    ):
        raise SystemExit("The installer must run with ordinary user permissions.")


def check_pe(path, subsystem):
    import pefile  # Installed with PyInstaller on Windows.

    config = desktop_config()
    with pefile.PE(str(path), fast_load=True) as image:
        if image.FILE_HEADER.Machine != 0x8664 or image.OPTIONAL_HEADER.Subsystem != subsystem:
            raise SystemExit(f"Unexpected architecture or subsystem in {path.name}.")
        image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        for group in image.FileInfo:
            for block in group:
                for table in getattr(block, "StringTable", []):
                    fields = {k.decode(): v.decode() for k, v in table.entries.items()}
                    if (
                        fields.get("CompanyName") == config["bundle"]["publisher"]
                        and fields.get("ProductName") == config["productName"]
                        and fields.get("ProductVersion") in (config["version"], config["version"] + ".0")
                    ):
                        return
    raise SystemExit(f"Missing publisher, product name or version in {path.name}.")


def verify_payload(folder):
    license_path = folder / LICENSE
    model = folder / "blink.q4"
    if not model.is_file() or model.is_symlink() or digest(model) != digest(ROOT / "desktop/models/blink.q4"):
        raise SystemExit("Incorrect multilingual memory table in the installer.")
    if not (folder / MODEL).is_file() or digest(folder / MODEL) != digest(
        ROOT / "desktop/legal/memory-model.txt"
    ):
        raise SystemExit("Installer is missing the memory model license.")
    if (
        not license_path.is_file()
        or license_path.is_symlink()
        or digest(license_path) != digest(ROOT / "LICENSE")
    ):
        raise SystemExit("Installer must include the complete LICENSE.txt beside Freebotter.exe.")
    for name, subsystem in [(HOST, 2), (OWNER, 3)]:
        binary = folder / name
        release = RELEASE / name
        if not binary.is_file() or binary.is_symlink():
            raise SystemExit(f"Missing regular file in the installer: {name}.")
        if name == HOST:
            # Tauri embeds the bundle type for NSIS and restores the original
            # executable after packaging. Permit only that exact substitution.
            marker = b"__TAURI_BUNDLE_TYPE_VAR_"
            original = release.read_bytes()
            expected = original.replace(marker + b"UNK", marker + b"NSS", 1)
            matches = expected.count(marker + b"NSS") == 1 and binary.read_bytes() == expected
            for doc in ("LICENSE", "desktop/legal/relay-terms.txt", "desktop/legal/relay-regeln.txt"):
                text = (ROOT / doc).read_bytes()
                if not text.decode("utf-8").strip() or b"\r" in text or text not in expected:
                    raise SystemExit(f"Freebotter.exe must embed the exact LF text from {doc}.")
        else:
            matches = digest(binary) == digest(release)
        if not matches:
            raise SystemExit(f"{name} in the installer does not match the release binary.")
        check_pe(binary, subsystem)
    smoke(folder / OWNER)


def main():
    if os.name != "nt":
        raise SystemExit("Run this check on the Windows build host.")
    version = desktop_config()["version"]
    installer = RELEASE / "bundle/nsis" / f"Freebotter_{version}_x64-setup.exe"
    check_user_manifest(installer)
    seven_zip = shutil.which("7z.exe") or Path(os.environ["ProgramFiles"]) / "7-Zip/7z.exe"
    if not Path(seven_zip).is_file():
        raise SystemExit("Install 7-Zip or put 7z.exe on PATH to inspect the Windows installer.")
    with tempfile.TemporaryDirectory(dir=WORK) as tmp:
        # Preserve paths so a file under a plugin or temporary directory cannot
        # satisfy checks for the installed application's root directory.
        subprocess.run(
            [seven_zip, "x", "-y", "-tNSIS", installer, HOST, OWNER, LICENSE, MODEL, "blink.q4"],
            cwd=tmp,
            check=True,
        )
        verify_payload(Path(tmp))
    print(f"NSIS payload OK · Windows x64 · {installer.name} · SHA256 {digest(installer)}")


if __name__ == "__main__":
    main()
