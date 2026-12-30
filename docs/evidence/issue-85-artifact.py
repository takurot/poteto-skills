"""Compare a Noodle executable with a digest obtained from trusted release metadata."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat


def match_artifact(path: Path, expected: str) -> bool:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or not before.st_mode & 0o111:
            raise ValueError("candidate must be a regular executable file")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size, after.st_mtime_ns, after.st_ctime_ns
        ):
            raise ValueError("candidate changed during verification")
        return digest == expected


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("expected_sha256", help="digest from verified metadata outside the project")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-fA-F]{64}", args.expected_sha256):
        parser.error("expected a 64-character SHA-256 digest")
    try:
        matches = match_artifact(args.candidate, args.expected_sha256.lower())
    except OSError:
        parser.exit(1, "could not read a regular executable without following symlinks\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    if not matches:
        parser.exit(1, "artifact digest mismatch\n")
    print("artifact digest matched")


if __name__ == "__main__":
    main()
