#!/usr/bin/env python3
"""Add sha256 hashes to requirements.lock for the image target (CPython 3.14 on ubuntu@26.04, x86_64) and 3.12, 3.13 for development.

Usage: python3 tools/gen_lock_hashes.py   (downloads wheels with pip into a temp dir, rewrites the lock)
Install with: pip install --require-hashes -r requirements.lock
"""
import hashlib
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements.lock"
PYTHONS = ("3.12", "3.13", "3.14")
PLATFORMS = ("manylinux2014_x86_64", "manylinux_2_28_x86_64", "any")


def main() -> int:
    pins = [l.split("\\")[0].strip() for l in LOCK.read_text().splitlines()
            if l.strip() and not l.startswith(("#", " ")) and "==" in l]
    hashes: dict[str, set[str]] = {p: set() for p in pins}
    with tempfile.TemporaryDirectory() as d:
        for py in PYTHONS:
            for pin in pins:
                out = Path(d) / py / re.sub(r"[^A-Za-z0-9]", "_", pin)
                cmd = [sys.executable, "-m", "pip", "download", "--no-deps", "-q", "-d", str(out), pin,
                       "--only-binary=:all:", "--python-version", py]
                for p in PLATFORMS:
                    cmd += ["--platform", p]
                subprocess.run(cmd, check=True)
                for f in out.iterdir():
                    hashes[pin].add(hashlib.sha256(f.read_bytes()).hexdigest())
    head = [l for l in LOCK.read_text().splitlines() if l.startswith("#")]
    head = [h for h in head if "Hashes" not in h] + [
        "# Hashes: CPython " + " and ".join(PYTHONS) + " wheels for x86_64 (tools/gen_lock_hashes.py)."]
    body = []
    for pin in pins:
        hs = sorted(hashes[pin])
        body.append(pin + " \\")
        body += [f"    --hash=sha256:{h}" + (" \\" if i < len(hs) - 1 else "") for i, h in enumerate(hs)]
    LOCK.write_text("\n".join(head + body) + "\n")
    print(f"{len(pins)} pins, {sum(len(v) for v in hashes.values())} hashes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
