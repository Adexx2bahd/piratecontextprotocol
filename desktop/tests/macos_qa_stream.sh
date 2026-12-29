#!/bin/bash
# Run from a checkout on macOS 14+ with the command line tools. No user selection is made.
# --long also waits for the real picker and preview deadlines. --full adds the live deadline.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
source_file="$here/../native/PCPWindow.swift"
work=$(mktemp -d "${TMPDIR:-/tmp}/freebotter-stream.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir home tmp cache
export HOME="$PWD/home" CFFIXED_USER_HOME="$PWD/home" TMPDIR="$PWD/tmp/"
export CLANG_MODULE_CACHE_PATH="$PWD/cache" SWIFT_MODULECACHE_PATH="$PWD/cache"
{ cat "$source_file"; printf '\n'; cat "$here/macos_qa_stream.swift"; } > Test.swift
arch=$(uname -m)
xcrun swiftc -parse-as-library -O -target "$arch-apple-macos14.0" Test.swift -o check
# Refuse to run if the production code ever resolves to a real picker or capture source.
xcrun nm -um check > imports
if grep -E '(_NSApp|NSApplication|CGWindow|CGDisplay|CGScreen|ScreenCapture|AVCapture|NSWorkspace|AXUIElement)' imports |
    grep -vE 'external _SCStream(FrameInfoStatus|ErrorDomain) \(from ScreenCaptureKit\)$'; then
    echo "Unexpected capture or UI import" >&2
    exit 1
fi
./check "$@"
