"""Immutable imports shared only by the worker and its read-only stdio child.

The durable copy lives in PostgreSQL. A worker runs a single attempt at a time.
The private tmpfs file is addressed by digest, never by a client-supplied path.
"""
from contextlib import contextmanager
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys

LIMIT = 12 << 20
PATTERN = re.compile(r"([a-z][a-z0-9_-]{0,39})@([a-f0-9]{64})")


def version(key):
    match = PATTERN.fullmatch(key)
    if not match:
        raise ValueError("invalid snapshot identity")
    return match[2]


def filename(key):
    return Path("/tmp") / ("fieldtrace-" + version(key) + ".snapshot")


def check(key, data):
    if len(data) > LIMIT or sha256(data).hexdigest() != version(key):
        raise ValueError("snapshot digest mismatch")


@lru_cache(maxsize=1)
def read(key):
    with filename(key).open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    check(key, raw)
    obj = json.loads(raw)
    if obj.get("format") != 1 or not obj["bundle"]["graph"]["Models"]:
        raise ValueError("invalid snapshot format")
    return obj


@contextmanager
def mounted(key, data):
    check(key, data)
    path = filename(key)
    # Isolated per-container tmpfs, one serial consumer. If a graph process was
    # killed midway, replace its stale file before the next MCP client starts.
    for old in path.parent.glob("fieldtrace-*.snapshot"):
        if re.fullmatch(r"fieldtrace-[a-f0-9]{64}\.snapshot", old.name):
            old.unlink(missing_ok=True)
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(data)
        yield
    finally:
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    from .prepared import prepared
    from .tools import _lines
    key = sys.argv[1]
    with mounted(key, sys.stdin.buffer.read(LIMIT + 1)):
        _lines(key)
        prepared(key)
