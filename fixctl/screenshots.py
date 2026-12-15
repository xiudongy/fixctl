"""Only share exact, reviewed pairs. Never enumerate or send arbitrary ticket artifacts."""

from __future__ import annotations

import hashlib
import re
import shlex
import subprocess
import zlib
from collections.abc import Callable

from fixctl.store import Record, Ticket, require


def check_png(data: bytes) -> None:
    """A capture for publication must have complete chunks and no private metadata."""
    require(data.startswith(b"\x89PNG\r\n\x1a\n"), "Invalid PNG")
    offset = 8
    seen = []
    while offset + 12 <= len(data):
        end = offset + 8 + int.from_bytes(data[offset : offset + 4], "big")
        kind = data[offset + 4 : offset + 8]
        require(
            kind in (b"IHDR", b"PLTE", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"pHYs", b"IDAT", b"IEND"),
            "Remove PNG metadata during capture, then verify and review again",
        )
        require(
            end + 4 <= len(data)
            and zlib.crc32(data[offset + 4 : end]) == int.from_bytes(data[end : end + 4], "big"),
            "PNG chunk changed or truncated",
        )
        seen.append(kind)
        offset = end + 4
        if kind == b"IEND":
            break
    require(
        offset == len(data) and seen and seen[0] == b"IHDR" and seen[-1] == b"IEND" and b"IDAT" in seen,
        "Incomplete PNG",
    )


def comparison_table(t: Ticket, now: Record, before_upload: Callable[[], None] | None = None) -> str:
    """Local paths for previews. Re-check both sides before any bytes leave the machine."""
    visuals = t.load("review").get("visuals", {})
    approved = [k for k, v in visuals.items() if v == "share"]
    require(approved, "No reviewed screenshot pairs approved for sharing")
    proof = t.load("evidence")
    private = {
        proof[side]["captures"][k]["sha256"]
        for k, v in visuals.items()
        if v == "private"
        for side in ("base", "fix")
    }
    images: dict[str, bytes] = {}
    pairs = {}
    for key in approved:
        pair = {}
        for side in ("base", "fix"):
            rel = now["comparisons"][key][side]
            path = t.path / rel
            require(
                path.resolve() == path and path.is_file() and path.stat().st_size <= 10 * 1024 * 1024,
                "Missing, linked or oversized PNG",
            )
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            require(digest == proof[side]["captures"][key]["sha256"], "Unreviewed image bytes")
            require(
                digest not in private, "A private AC uses this capture. Recapture separately before sharing"
            )
            check_png(data)
            images[digest] = data
            require(sum(map(len, images.values())) <= 32 * 1024 * 1024, "Approved captures exceed 32 MiB")
            pair[side] = digest if before_upload else rel
        pairs[key] = pair

    urls = {}
    if before_upload:
        command = t.uploader()
        require(
            command and hashlib.sha256(command.encode()).hexdigest() == t.load("issue").get("uploader"),
            "Configure fixctl.imageUploader before start, or inspect and refresh",
        )
        argv = shlex.split(command)
        require(argv, "Missing image uploader")
        for digest, data in images.items():
            before_upload()
            result = subprocess.run(
                [*argv, digest + ".png"], cwd=t.root, input=data, capture_output=True, timeout=120
            )
            require(result.returncode == 0, "Screenshot upload failed. The draft has not been edited")
            url = result.stdout.strip()
            require(
                re.fullmatch(rb"https://[a-zA-Z0-9.-]+/[a-zA-Z0-9_./~-]+", url),
                "Expected a permanent HTTPS image URL without credentials or query",
            )
            require(url.decode() not in urls.values(), "Uploader reused the same URL for different captures")
            urls[digest] = url.decode()
    lines = ["", "## UI comparison", "", "| AC | Before | After |", "| --- | --- | --- |"]
    for key, pair in pairs.items():
        before, after = [urls.get(pair[side], pair[side]) for side in ("base", "fix")]
        lines.append(f"| {key} | ![{key} Before]({before}) | ![{key} After]({after}) |")
    return "\n".join(lines) + "\n"
