# /// script
# requires-python = ">=3.10"
# dependencies = ["ds-store==1.3.4", "mac-alias==2.2.4"]
# ///
"""Package an already signed Freebotter.app without starting Finder or changing its signature."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

try:
    from ds_store import DSStore
    from mac_alias import Alias
except ModuleNotFoundError as error:
    raise SystemExit(
        "Install the two pinned dependencies or run uv run --script desktop/tools/macos_dmg.py."
    ) from error

ASSETS = Path(__file__).resolve().parents[1] / "installer"
VOLUME = "Freebotter"
WINDOW = {
    "WindowBounds": "{{125, 100}, {672, 396}}",
    "ContainerShowSidebar": False,
    "PreviewPaneVisibility": False,
    "ShowPathbar": False,
    "ShowSidebar": False,
    "ShowStatusBar": False,
    "ShowTabView": False,
    "ShowToolbar": False,
    "SidebarWidth": 0,
}
VIEW = {
    "viewOptionsVersion": 1,
    "backgroundType": 2,
    "arrangeBy": "none",
    "gridOffsetX": 0.0,
    "gridOffsetY": 0.0,
    "gridSpacing": 100.0,
    "scrollPositionX": 0.0,
    "scrollPositionY": 0.0,
    "showIconPreview": False,
    "showItemInfo": False,
    "labelOnBottom": True,
    "textSize": 13.0,
    "iconSize": 120.0,
}
ICONS = {"Freebotter.app": (166, 242), "Applications": (506, 242)}


def run(tool, *args):
    subprocess.run(["/usr/bin/" + tool, *args], check=True)


@contextmanager
def mounted(image, *, readonly=False):
    """Only attach images created in this build's private temporary directory."""
    volume = image.parent / VOLUME
    volume.mkdir(exist_ok=True)
    flags = ["-readonly"] if readonly else []
    try:
        run("hdiutil", "attach", "-nobrowse", "-noautoopen", "-mountpoint", volume, *flags, image)
        if not volume.is_mount():
            raise SystemExit("The installer volume did not mount at the requested location.")
        yield volume
    finally:
        # A newly closed handle can leave a volume busy briefly. Never force-eject a disk.
        for attempt in range(5):
            if not volume.is_mount():
                break
            try:
                run("hdiutil", "detach", volume)
                break
            except subprocess.CalledProcessError:
                if attempt == 4:
                    raise
                time.sleep(1)


def arrange(volume, app):
    # Keep executable modes, resource forks, symlinks, extended attributes and the original seal.
    run("ditto", app, volume / "Freebotter.app")
    (volume / "Applications").symlink_to("/Applications")
    shutil.copyfile(app / "Contents/Resources/icon.icns", volume / ".VolumeIcon.icns")
    run("SetFile", "-a", "C", volume)
    background = volume / ".background.tiff"
    run("tiffutil", "-cathidpicheck", ASSETS / "macos.png", ASSETS / "macos@2x.png", "-out", background)
    alias = Alias.for_file(str(background))
    # Keep the HFS+ volume and file identifiers, never the build machine's temporary mount path.
    alias.volume.posix_path = f"/Volumes/{VOLUME}"
    with DSStore.open(str(volume / ".DS_Store"), "w+") as store:
        store["."]["vSrn"] = ("long", 1)
        store["."]["bwsp"] = WINDOW
        store["."]["icvl"] = ("type", b"icnv")
        store["."]["icvp"] = dict(VIEW, backgroundImageAlias=alias.to_bytes())
        for name, position in ICONS.items():
            store[name]["Iloc"] = position
    # A release runner can use umask 077. Keep Finder metadata readable by the recipient.
    for filename in (".DS_Store", ".background.tiff", ".VolumeIcon.icns"):
        (volume / filename).chmod(0o644)
    os.lchmod(volume / "Applications", 0o755)


def verify(volume):
    """Read back the compressed image, including the alias and both actual Finder positions."""
    run("codesign", "--verify", "--deep", "--strict", volume / "Freebotter.app")
    visible = {p.name for p in volume.iterdir() if not p.name.startswith(".")}
    if visible != set(ICONS) or os.readlink(volume / "Applications") != "/Applications":
        raise SystemExit("Unexpected installer contents or Applications link.")
    icon = subprocess.check_output(["/usr/bin/GetFileInfo", "-aC", volume]).strip()
    if icon != b"1" or not (volume / ".VolumeIcon.icns").is_file():
        raise SystemExit("The disk image is missing its volume icon.")
    with DSStore.open(str(volume / ".DS_Store"), "r") as store:
        view = store["."]["icvp"]
        alias = Alias.from_bytes(view.pop("backgroundImageAlias"))
        if (
            view != VIEW
            or store["."]["bwsp"] != WINDOW
            or store["."]["icvl"] != (b"type", b"icnv")
            or any(store[name]["Iloc"] != pos for name, pos in ICONS.items())
            or alias.volume.name != VOLUME
            or alias.volume.posix_path != f"/Volumes/{VOLUME}"
            or alias.target.posix_path != "/.background.tiff"
            or alias.target.cnid != (volume / ".background.tiff").stat().st_ino
        ):
            raise SystemExit("Installer layout or background alias did not survive compression.")


def build(app, output):
    if sys.platform != "darwin" or not app.is_dir() or app.name != "Freebotter.app":
        raise SystemExit("Run on macOS with an existing Freebotter.app bundle.")
    if output.suffix != ".dmg" or output.exists() or output.is_relative_to(app):
        raise SystemExit("Choose a new .dmg path outside the app bundle.")
    run("codesign", "--verify", "--deep", "--strict", app)
    output.parent.mkdir(exist_ok=True, parents=True)
    work = Path(tempfile.mkdtemp(prefix=".freebotter-dmg-", dir=output.parent))
    try:
        source, compressed = work / "work.dmg", work / "ready.dmg"
        size = sum(path.lstat().st_size for path in app.rglob("*"))
        run(
            "hdiutil",
            "create",
            "-size",
            f"{128 + size // 1024**2}m",
            "-layout",
            "NONE",
            "-fs",
            "HFS+",
            "-volname",
            VOLUME,
            "-nospotlight",
            source,
        )
        with mounted(source) as volume:
            arrange(volume, app)
        run("hdiutil", "convert", source, "-format", "UDZO", "-o", compressed)
        run("hdiutil", "verify", compressed)
        with mounted(compressed, readonly=True) as volume:
            verify(volume)
        # Publish only a fully checked image, without replacing an earlier artifact.
        os.link(compressed, output)
    finally:
        if not (work / VOLUME).is_mount():
            shutil.rmtree(work)
    print(f"Verified Freebotter installer layout and app signature in {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.app.resolve(), args.output.resolve())
