"""Build the locked Linux CPython wheelhouse and read-only file:// Go proxy.

No package code executes here. Docker installs the wheels with pip --require-hashes
and resolves Go modules against go.sum via GOPROXY=file:///goproxy.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from inputs import publish, safe_path

GO_PROXY = "https://proxy.golang.org/"
WHEEL = re.compile(r"[-a-zA-Z0-9_.+]+\.whl")
LIMIT = 60_000_000


@dataclass(frozen=True)
class Artifact:
    path: str
    url: str
    checksum: str
    size: int


def wheel_pins(path):
    result = {}
    for line in path.read_text("ascii").splitlines():
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"([-a-zA-Z0-9_.]+)==([\w.]+) --hash=sha256:([0-9a-f]{64})", line)
        if not m or m[3] in result:
            raise ValueError("unexpected Linux requirements format")
        result[m[3]] = m[1].lower().replace("-", "_") + "-" + m[2] + "-"
    return result


def go_files(mod, sums):
    modules = set()
    for line in mod.read_text("utf-8").splitlines():
        line = line.partition("//")[0].strip()
        if not line or line in ("require (", ")") or line.startswith(("module ", "go ")):
            continue
        m = re.fullmatch(r"([a-z0-9.\-/]+)\s+(v[0-9a-z.\-]+)", line)
        if not m or not all(re.fullmatch("[a-z0-9][a-z0-9.-]*", p) for p in m[1].split("/")):
            raise ValueError("unsupported Go module directive")
        modules.add((m[1], m[2]))
    checked = {(name, version) for name, version, checksum in
               (row.split() for row in sums.read_text("ascii").splitlines() if row)
               if re.fullmatch(r"h1:[A-Za-z0-9+/]{43}=", checksum)}
    if any((name, version + kind) not in checked for name, version in modules for kind in ("", "/go.mod")):
        raise ValueError("incomplete go.sum")
    files = {f"{name}/@v/{version}.{ext}" for name, version in modules for ext in ("zip","mod","info")}
    # go mod verify walks historical module metadata as well. Keep go.sum's
    # additional .mod records, without fetching their source archives.
    for name, version in checked:
        if not version.endswith("/go.mod"):
            continue
        version = version.removesuffix("/go.mod")
        if (not re.fullmatch(r"v[0-9a-z.\-]+", version)
                or not all(re.fullmatch("[a-z0-9][a-z0-9.-]*", p) for p in name.split("/"))):
            raise ValueError("unsupported Go metadata path")
        files.add(f"{name}/@v/{version}.mod")
    return files


def plan(lock: Path, requirements: Path, mod: Path, sums: Path):
    data = json.loads(lock.read_bytes())
    wh = wheel_pins(requirements)
    files = go_files(mod, sums)
    if set(data["files"]) != files or len(files) != 68 or len(wh) != 76:
        raise ValueError("unexpected module or wheel set")
    rows = []
    for name, item in data["wheels"].items():
        digest = item["sha256"]
        prefix = wh.pop(digest)
        url = item["url"]
        if (not WHEEL.fullmatch(name) or not name.lower().startswith(prefix)
                or not re.fullmatch(r"https://files\.pythonhosted\.org/packages/[a-f0-9/]+/" +
                                    re.escape(name), url)):
            raise ValueError("wheel name or download location mismatch")
        rows.append(Artifact("wheels/" + name, url, digest, item["size"]))
    if wh:
        raise ValueError("missing wheel")
    for name, item in data["files"].items():
        rows.append(Artifact("goproxy/" + name, GO_PROXY + name, item["sha256"], item["size"]))
    if any(not re.fullmatch("[a-f0-9]{64}", a.checksum) or type(a.size) is not int
           or a.size <= 0 for a in rows) or sum(a.size for a in rows) > LIMIT:
        raise ValueError("bad artifact digest or download size")
    return rows


class GoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlsplit(newurl)
        if (not req.full_url.startswith(GO_PROXY) or u.scheme != "https" or
                u.netloc != "storage.googleapis.com"):
            raise ValueError("unexpected repository redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def go_info(raw):
    # Some proxy mirrors put Ref before Hash. Match the Go cache's JSON field
    # order, keeping every field and value covered by the pinned byte digest.
    order = ("Version", "Time", "Origin", "VCS", "URL", "Subdir", "Hash", "Ref")

    def ordered(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate Go metadata key")
        return dict(sorted(pairs, key=lambda pair: order.index(pair[0])))

    return json.dumps(json.loads(raw, object_pairs_hook=ordered), separators=(",", ":")).encode()


def fetch(row):
    for attempt in range(3):
        try:
            request = Request(row.url, headers={"User-Agent": "FieldTrace-Deps/1"})
            with build_opener(GoRedirect()).open(request, timeout=45) as resp:
                if resp.status != 200:
                    raise ValueError("unexpected HTTP status")
                raw = resp.read(row.size + 1)
                return go_info(raw) if row.path.endswith(".info") else raw
        except (OSError, HTTPException) as exc:
            if attempt == 2:
                raise RuntimeError(f"cannot fetch {row.path} ({type(exc).__name__})") from None
            time.sleep(1 + attempt)


def restore(rows, root: Path, cache: Path | None = None, offline: bool = False):
    root = root.resolve()
    if cache is not None:
        cache = cache.resolve(strict=True)
        if not cache.is_dir():
            raise ValueError("--cache must be a directory")
    expected = {".data/" + a.path for a in rows}

    def check_tree():
        seen = set()
        for name in (".data/wheels", ".data/goproxy"):
            folder = safe_path(root, name)
            if folder.exists() and not folder.is_dir():
                raise ValueError(f"not a directory: {name}")
            for p in folder.rglob("*"):
                rel = p.relative_to(root).as_posix()
                safe_path(root, rel)
                if not p.is_dir():
                    if rel not in expected or not p.is_file():
                        raise ValueError(f"unlisted build input in {name}")
                    seen.add(rel)
        return seen

    def stage(row):
        rel = ".data/" + row.path
        dest = safe_path(root, rel)
        source = dest if dest.exists() else None
        if source is None and cache is not None:
            for name in (rel, row.path):
                candidate = safe_path(cache, name)
                if candidate.exists():
                    source = candidate
                    break
        if source is not None:
            if not source.is_file():
                raise ValueError(f"not a regular file: {row.path}")
            with source.open("rb") as f:
                raw = f.read(row.size + 1)
        elif offline:
            raise FileNotFoundError(f"offline dependency missing: {row.path}")
        else:
            raw = fetch(row)
        if len(raw) != row.size or sha256(raw).hexdigest() != row.checksum:
            raise ValueError(f"dependency integrity check failed for {row.path}")
        if source != dest:
            publish(dest, raw)
        return len(raw) if source is None else 0

    seen = check_tree()
    print("Locked build artifacts", len(rows), "present", len(seen), flush=True)
    # Resolve and create shared parent directories before parallel I/O. Windows
    # path canonicalization can race another thread creating an ancestor.
    for row in rows:
        safe_path(root, ".data/" + row.path).parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=5) as pool:
        sizes = list(pool.map(stage, rows))
    if check_tree() != expected:
        raise ValueError("incomplete dependency cache")
    print("Verified", len(rows), "artifacts, downloaded", sum(bool(n) for n in sizes),
          "files,", sum(sizes), "bytes")
    return sum(sizes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    rows = plan(root/"deps.lock.json", root/"requirements-linux.lock",
                root/"runtime/go.mod", root/"runtime/go.sum")
    restore(rows, root, args.cache, args.offline)


if __name__ == "__main__":
    main()
