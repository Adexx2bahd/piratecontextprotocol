"""Sign, notarize and check the macOS disk image. Never triggered by a normal test build."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from build import ROOT, WORK, desktop_config, smoke


def check(*args):
    subprocess.run(args, check=True)


def signature(path: Path, *, executable=True) -> str:
    """Fail closed for ad hoc, unsigned, untimestamped or mixed-team distributions."""
    check("codesign", "--verify", "--strict", path)
    info = subprocess.check_output(
        ["codesign", "--display", "--verbose=4", path], stderr=subprocess.STDOUT, text=True
    )
    team = re.search(r"^TeamIdentifier=([A-Z0-9]{10})$", info, re.M)
    if not team or not re.search(r"^Authority=Developer ID Application: ", info, re.M):
        raise SystemExit(f"Developer ID Application required on {path.name}.")
    if not re.search(r"^Timestamp=.+$", info, re.M):
        raise SystemExit(f"Missing secure timestamp on {path.name}.")
    if executable and not re.search(r"^CodeDirectory .*\([^)]*runtime", info, re.M):
        raise SystemExit(f"Hardened runtime missing on {path.name}.")
    return team[1]


def verify_app(app: Path):
    config = desktop_config()
    contents = app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    if (
        info["CFBundleIdentifier"] != config["identifier"]
        or info["CFBundleShortVersionString"] != config["version"]
    ):
        raise SystemExit("Incorrect application identifier or version.")
    check("codesign", "--verify", "--deep", "--strict", app)
    team = signature(app)
    if (contents / "MacOS/pcp-window").exists() or not info.get("NSScreenCaptureUsageDescription"):
        raise SystemExit("Obsolete capture helper or missing screen sharing description.")
    if (contents / "Resources/LICENSE.txt").read_bytes() != (ROOT / "LICENSE").read_bytes():
        raise SystemExit("Missing or incorrect MIT License.")
    if (contents / "Resources/blink.q4").read_bytes() != (ROOT / "desktop/models/blink.q4").read_bytes():
        raise SystemExit("Incorrect multilingual memory table.")
    if (contents / "Resources/Memory-Model-LICENSE.txt").read_bytes() != (
        ROOT / "desktop/legal/memory-model.txt"
    ).read_bytes():
        raise SystemExit("Missing or incorrect memory model license.")
    for name in (info["CFBundleExecutable"], "pcp-owner"):
        if signature(contents / "MacOS" / name) != team:
            raise SystemExit("The app and its bundled executables must use one Developer ID team.")
    return team


def notary_access(profile):
    if profile:
        return ["--keychain-profile", profile]
    if not all(os.getenv(k) for k in ("ASC_KEY_PATH", "ASC_KEY_ID", "ASC_ISSUER_ID")):
        raise SystemExit("Provide --profile or set ASC_KEY_PATH, ASC_KEY_ID and ASC_ISSUER_ID.")
    return [
        "--key",
        Path(os.environ["ASC_KEY_PATH"]).expanduser().resolve(strict=True),
        "--key-id",
        os.environ["ASC_KEY_ID"],
        "--issuer",
        os.environ["ASC_ISSUER_ID"],
    ]


def submit(image, profile, *, staple_to=None):
    # Pass a path or a Keychain profile, never a password or key material.
    submitted = subprocess.run(
        [
            "xcrun",
            "notarytool",
            "submit",
            image,
            *notary_access(profile),
            "--wait",
            "--timeout",
            "20m",
            "--output-format",
            "json",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    if submitted.stdout.strip():
        result = json.loads(submitted.stdout)
        print("Apple submission", result.get("id"), result.get("status"), flush=True)
    else:
        result = {}
    if submitted.returncode or result.get("status") != "Accepted":
        raise SystemExit(
            "Apple acceptance has not been verified. Keep the image private and check its submission."
        )
    check("xcrun", "stapler", "staple", staple_to or image)


def verify_ticket(app):
    check("xcrun", "stapler", "validate", app)
    check("syspolicy_check", "distribution", app)


def verify_image(image: Path):
    from macos_dmg import mounted, verify

    check("hdiutil", "verify", image)
    team = signature(image, executable=False)
    check("xcrun", "stapler", "validate", image)
    check(
        "spctl", "--assess", "--type", "open", "--context", "context:primary-signature", "--verbose=2", image
    )
    WORK.mkdir(exist_ok=True, parents=True)
    # A private copy avoids mounting over a path in the user's download folder.
    with tempfile.TemporaryDirectory(dir=WORK) as tmp:
        copy = Path(tmp) / image.name
        check("ditto", image, copy)
        with mounted(copy, readonly=True) as volume:
            verify(volume)
            app = volume / "Freebotter.app"
            if verify_app(app) != team:
                raise SystemExit("The DMG publisher differs from the app publisher.")
            verify_ticket(app)
            check("spctl", "--assess", "--type", "execute", "--verbose=2", app)
            smoke(app / "Contents/MacOS/pcp-owner")
    with image.open("rb") as stream:
        print(hashlib.file_digest(stream, "sha256").hexdigest(), image.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--notarize-app", type=Path, metavar="APP", help="Submit the signed app to Apple before packaging"
    )
    action.add_argument(
        "--sign-app-image", type=Path, metavar="APP", help="Package a Developer ID app and sign its DMG"
    )
    action.add_argument(
        "--notarize", action="store_true", help="Upload this signed DMG to Apple and staple its ticket"
    )
    action.add_argument(
        "--verify", action="store_true", help="Validate the stapled DMG and its installed contents"
    )
    parser.add_argument("--image", type=Path)
    parser.add_argument("--profile", help="notarytool Keychain profile")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("Run this on the Mac build host.")
    if args.notarize_app:
        if args.image:
            parser.error("--notarize-app takes an app bundle only")
        app = args.notarize_app.resolve(strict=True)
        verify_app(app)
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "Freebotter.zip"
            check("ditto", "-c", "-k", "--keepParent", app, archive)
            submit(archive, args.profile, staple_to=app)
        verify_ticket(app)
        return
    if not args.image or args.image.suffix != ".dmg":
        parser.error("Provide --image with a .dmg path.")
    image = args.image.resolve()
    if args.sign_app_image:
        from macos_dmg import build

        app = args.sign_app_image.resolve(strict=True)
        identity = os.getenv("APPLE_SIGNING_IDENTITY", "")
        if identity in ("", "-"):
            raise SystemExit("A Developer ID Application identity is required.")
        team = verify_app(app)
        verify_ticket(app)
        build(app, image)
        check("codesign", "--sign", identity, "--timestamp", image)
        if signature(image, executable=False) != team:
            raise SystemExit("The signed image has a different publisher.")
        print("Disk image signed. Notarization still required.")
        return
    if args.notarize:
        signature(image, executable=False)
        submit(image, args.profile)
    verify_image(image)


if __name__ == "__main__":
    main()
