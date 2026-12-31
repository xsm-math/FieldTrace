"""Acquire exactly three source ZIPs and four tokenizer assets. Standard library only.

Run from the distribution root with --root . and optionally --offline --cache DIR.
DIR may contain .data/ or be the data directory itself. The cache is read only.
Neither archives nor remote code are extracted or executed by this script.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

REVISION = "c93e56b88723044caa5fb44d752795e41f7a0cc8"
TOKENIZER = "https://huggingface.co/Qwen/Qwen4-35B-A3B/resolve/" + REVISION + "/"
GITHUB = "https://codeload.github.com/"


@dataclass(frozen=True)
class Resource:
    path: str
    url: str
    size: int
    commit: str = ""


SOURCES = (
    Resource(".data/blind12/coze-studio.zip",
             GITHUB + "coze-dev/coze-studio/zip/refs/tags/v0.5.1",
             34324775, "72cecff858a5a18662c5d9d1a4764c53ebc98317"),
    Resource(".data/blind12/incubator-devlake.zip",
             GITHUB + "apache/incubator-devlake/zip/refs/tags/v1.0.3",
             12032954, "6282a4229b045c53584e19c2ab3489c778f0bcfa"),
    Resource(".data/blind12/nightingale.zip",
             GITHUB + "ccfos/nightingale/zip/refs/tags/v9.4.1",
             33154004, "d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c"),
    Resource(".data/c9-tok/LICENSE", TOKENIZER + "LICENSE", 11544),
    Resource(".data/c9-tok/chat_template.jinja",
             TOKENIZER + "tokenizer-compat/chat_template.jinja", 11897),
    Resource(".data/c9-tok/tiktoken.model", TOKENIZER + "tiktoken.model", 4827458),
    Resource(".data/c9-tok/tokenizer_config.json", TOKENIZER + "tokenizer_config.json", 7334),
)


def read_pins(manifest: Path) -> dict[str, str]:
    pins = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        checksum, _, name = line.partition("  ")
        if not name.startswith(".data/"):
            continue
        if name in pins or not re.fullmatch(r"[0-9a-f]{64}", checksum):
            raise ValueError(f"bad digest or duplicate input for {name}")
        pins[name] = checksum
    if set(pins) != {s.path for s in SOURCES}:
        raise ValueError("expected exactly seven external input pins")
    return pins


class UpstreamOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        host = dest.hostname or ""
        if (dest.scheme != "https" or dest.port not in (None, 443)
                or dest.username is not None or dest.password is not None
                or not (host in {"codeload.github.com", "huggingface.co"}
                        or host.endswith((".hf.co", ".huggingface.co")))):
            raise ValueError("unexpected upstream redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(item: Resource) -> bytes:
    request = Request(item.url, headers={"User-Agent": "FieldTrace-Inputs/1"})
    try:
        with build_opener(UpstreamOnly()).open(request, timeout=120) as response:
            if response.status != 200:
                raise ValueError("unexpected status")
            return response.read(item.size + 1)
    except (OSError, ValueError) as exc:
        # Redirects can carry short-lived authorization parameters.
        raise RuntimeError(f"cannot retrieve {item.path} ({getattr(exc,'code',type(exc).__name__)})"
                           " from the pinned upstream. Supply a verified --cache.") from None


def safe_path(root: Path, relative: str) -> Path:
    path = root
    for part in Path(relative).parts:
        path /= part
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError(f"linked input component in {relative}")
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"input outside root in {relative}")
    return path


def validate(item: Resource, data: bytes, expected: str) -> None:
    if len(data) != item.size or sha256(data).hexdigest() != expected:
        raise ValueError(f"size or SHA256 mismatch for {item.path}. Existing files are never replaced.")
    if item.commit:
        with ZipFile(BytesIO(data)) as archive:
            if archive.comment != item.commit.encode("ascii"):
                raise ValueError(f"source commit mismatch for {item.path}")


def publish(path: Path, data: bytes) -> None:
    """Create without overwriting existing files, even when two restorers run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".restore-", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            tmp_path.unlink(missing_ok=True)
            raise
    try:
        # Public upstream assets must be readable by a non-root container user.
        tmp_path.chmod(0o644)
        os.link(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def restore(root: Path, cache: Path | None = None, offline: bool = False,
            manifest: Path | None = None) -> int:
    root = root.resolve()
    pins = read_pins(manifest or safe_path(root, "deploy/runtime.sha256"))
    if cache is not None:
        cache = cache.resolve(strict=True)
        if not cache.is_dir():
            raise ValueError("cache must be a directory")
    downloaded = 0
    for item in SOURCES:
        dest = safe_path(root, item.path)
        source = dest if dest.exists() else None
        if source is None and cache is not None:
            for name in (item.path, item.path.removeprefix(".data/")):
                candidate = safe_path(cache, name)
                if candidate.exists():
                    source = candidate
                    break
        if source is not None:
            if not source.is_file():
                raise ValueError(f"not a regular file for {item.path}")
            with source.open("rb") as stream:
                data = stream.read(item.size + 1)
            method = "verified" if source == dest else "copied"
        elif offline:
            raise FileNotFoundError(f"missing {item.path} in offline mode")
        else:
            data = fetch(item)
            downloaded += len(data)
            method = "downloaded"
        validate(item, data, pins[item.path])
        if source != dest:
            publish(dest, data)
        print(method, item.path, len(data), pins[item.path], flush=True)
    print("verified", len(SOURCES), "files, downloaded bytes", downloaded)
    return downloaded


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--offline", action="store_true")
    restore(**vars(parser.parse_args()))
