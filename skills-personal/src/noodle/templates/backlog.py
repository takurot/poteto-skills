"""Store the local Noodle backlog and serialize updates across all callers."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile


def valid_task_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", value) is not None


def valid_title(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 1000


def regular_bytes(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f"expected a regular file: {path.name}")
        return stream.read()


def write_atomic(path, data):
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def file_lock(path, *, wait=True):
    fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR, 0o600)
    with os.fdopen(fd, "rb+") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f"expected a regular lock file: {path.name}")
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


def load(path):
    items = json.loads(regular_bytes(path))
    if not isinstance(items, list):
        raise ValueError("backlog must be a JSON array")
    ids = set()
    for item in items:
        if (not isinstance(item, dict) or set(item) != {"id", "title", "status"}
                or not valid_task_id(item["id"])
                or item["id"] in ids or not valid_title(item["title"])
                or item["status"] not in ("open", "done")):
            raise ValueError("invalid backlog item")
        ids.add(item["id"])
    return items


def change(state, action, item_id, title=None):
    if state.is_symlink() or not state.is_dir():
        raise ValueError("project must be initialized with a real .noodle directory")
    if not valid_task_id(item_id):
        raise ValueError("task ID must be 1–48 lowercase letters, digits or hyphens")
    if action == "add" and not valid_title(title):
        raise ValueError("task text must contain 1–1000 characters")
    path = state / "backlog.json"
    with file_lock(state / "backlog.lock"):
        items = load(path)
        current = next((item for item in items if item["id"] == item_id), None)
        if action == "add":
            if current is not None:
                if current["title"] != title:
                    raise ValueError("task ID conflicts with an existing task")
                return current
            item = {"id": item_id, "title": title, "status": "open"}
            updated = [*items, item]
        elif action == "done":
            if current is None or current["status"] == "done":
                return current
            item = {**current, "status": "done"}
            updated = [item if row["id"] == item_id else row for row in items]
        else:
            raise ValueError("unsupported backlog operation")
        write_atomic(path, (json.dumps(updated, indent=2, ensure_ascii=False) + "\n").encode())
        return item


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("sync", "done"))
    parser.add_argument("id", nargs="?")
    args = parser.parse_args()
    state = Path.cwd() / ".noodle"
    try:
        if state.is_symlink() or not state.is_dir():
            raise ValueError("project must be initialized with a real .noodle directory")
        if args.action == "sync":
            for item in load(state / "backlog.json"):
                print(json.dumps(item))
        elif args.id is None:
            raise ValueError("done requires a task ID")
        else:
            change(state, "done", args.id)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
