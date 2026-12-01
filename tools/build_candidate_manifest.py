#!/usr/bin/env python3
"""Prepare or verify a Parallax release manifest without publishing it.

This script is intentionally offline and read-only. It uses the same canonical
allowlist as the shipping updater, so generated digests cannot accidentally
include a model weight, a secret, or an arbitrary working tree.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1] / "ios-companion"
sys.path.insert(0, str(ROOT))
import updater

VERSION = re.compile(r"0\.[0-9]+\.[0-9]+\Z")


def create(source: Path, version: str, sequence: int) -> dict:
    if not VERSION.fullmatch(version) or type(sequence) is not int or sequence < 1:
        raise ValueError("invalid candidate identity")
    source = source.resolve(strict=True)
    files = {}
    for name in updater.ALLOWED:
        path = source / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > updater.LIMITS[name]:
            raise ValueError("unsafe or missing allowlisted asset: " + name)
        files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"format": "seth-ios-release-v1", "sequence": sequence,
            "version": version, "files": files}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--version", default="0.7.3")
    parser.add_argument("--sequence", type=int, default=12)
    parser.add_argument("--verify", action="store_true",
                        help="Compare every digest with the checked-in release manifest")
    args = parser.parse_args()
    candidate = create(args.source, args.version, args.sequence)
    if args.verify:
        saved = updater.verify_manifest((args.source / updater.MANIFEST).read_bytes())
        if candidate != saved:
            print("MISMATCH: candidate manifest does not match source bytes", file=sys.stderr)
            return 1
        updater.verify_files(args.source, saved)
        print(f"VERIFIED: {len(saved['files'])} allowlisted files; version {saved['version']}; "
              f"sequence {saved['sequence']}")
        return 0
    print(json.dumps(candidate, indent=2) + "\n", end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
