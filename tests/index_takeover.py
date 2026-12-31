"""Black-box lab test. Stop a worker only after V2 is active and V1 has a receipt."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from check import need, payload, ready, request, wait
from ft import Compose

MODEL = """package sample

type Account struct {
    ID uint64 `gorm:"primaryKey"`
    Contact string `gorm:"column:contact;size:80"`
}
type Ticket struct {
    ID uint64 `gorm:"primaryKey"`
    AccountID uint64 `gorm:"column:account_id;index"`
    Account *Account `gorm:"foreignKey:AccountID"`
}
"""


def run(out):
    c = Compose(True)
    ready(c.port, True)
    prefix = "switch-" + secrets.token_hex(6)
    slug = "fixture_" + secrets.token_hex(4)
    report = {"prefix": prefix, "repo": slug, "tasks": [], "passed": False}
    need(not out.exists(), "use a fresh output file")

    def publish(*options):
        line = subprocess.check_output([sys.executable, "-B", "ft.py", "index", "--lab",
                                        "--repo", slug, *options], cwd=ROOT, timeout=160)
        version = json.loads(line.splitlines()[-1])["version"]
        repos = request(c.port, "/repositories")[1]["repositories"]
        need(any(r["id"] == slug and r["version"] == version for r in repos), "pointer not active")
        return version

    def observe(body, pause=False):
        def poll():
            j = request(c.port, "/tasks/" + body["task_id"])[1]
            if pause and any(e["kind"] == "paused" for e in j["events"]):
                return j
            if j["status"] not in ("running", "queued"):
                return j
        return wait(poll, 185)

    def verify(body, version, source):
        j = observe(body)
        r = j.get("result") or {}
        row = dict(task_id=j["task_id"], trace=j["trace_id"], version=j["index_version"],
                   status=j["status"], fence=j["fence"], reuse=r.get("reuse"),
                   result_writes=j["effect_count"], receipts=j["receipt_count"],
                   events=[e["kind"] for e in j["events"]])
        report["tasks"].append(row)
        need(j["status"] == "succeeded" and j["index_version"] == r["index_version"] == version,
             "incorrect version")
        need(j["effect_count"] == j["receipt_count"] == 1 and r["status"] == "answer",
             "expected exactly one answer and planning receipt")
        need(r["answer"].get("tables") == ["Ticket","Account"] and
             r["answer"]["hops"][0]["pairs"] == [["Ticket.account_id","Account.id"]], "wrong edge")
        site, = [s for s in r["evidence"] if "AccountID uint64" in s["Text"]]
        n = site["Line"]
        line = source.splitlines()[n-1]
        need(n >= 1 and site["File"] == "model.go" and site["Text"] == line and
             sha256(line.encode()).hexdigest() == site["SHA256"], "source coordinate mismatch")
        row.update(line=n, digest=site["SHA256"])
        return j

    try:
        # Docker bind mounts resolve on the engine host. Use the project's
        # private data folder and only this test's generated Go fixture.
        with tempfile.TemporaryDirectory(dir=c.base) as tmp:
            directory = Path(tmp)
            directory.chmod(0o755)
            src = directory / "model.go"
            src.write_text(MODEL, encoding="utf8")
            src.chmod(0o644)
            first = publish("--source", tmp)
            need(publish("--source", tmp) == first, "non-deterministic digest")
            body = dict(payload(prefix+"-a", "从 Ticket 如何关联到 Account？", slug), fault="committed")
            request(c.port, "/tasks", body, (202,))
            paused = observe(body, True)
            need(paused["status"] == "running" and paused["receipt_count"] == 1
                 and paused["effect_count"] == 0 and paused["fence"] == 1, "missing pause")
            second_source = "// next revision\n" + MODEL.replace("account_id;index", "account_id;not null;index")
            src.write_text(second_source, encoding="utf8")
            second = publish("--source", tmp)
            need(first != second, "version unchanged")
            request(c.port, "/tasks", body, (200,))
            started = time.monotonic()
            c.crash(paused["worker_id"])
            try:
                winner = verify(body, first, MODEL)
                report["takeover_ms"] = round((time.monotonic()-started)*1000, 2)
                need(winner["fence"] == 2 and winner["worker_id"] != paused["worker_id"] and
                     winner["result"]["reuse"] == 1 and
                     any(e["kind"] == "graph_resume" and e["fence"] == 2 and
                         e["detail"]["checkpoint_id"] for e in winner["events"]), "wrong recovery")
            finally:
                c.call("up","-d","--no-deps","--scale","worker=2","worker")
            ready(c.port, True)
            new = payload(prefix+"-b", body["question"], slug)
            request(c.port, "/tasks", new, (202,))
            verify(new, second, second_source)
            need(publish("--version",first) == first, "rollback failed")
            old = dict(new, task_id=prefix+"-c")
            request(c.port, "/tasks", old, (202,))
            verify(old, first, MODEL)
            a,b,d = report["tasks"]
            need(a["digest"] == d["digest"] != b["digest"] and a["line"]+1 == b["line"],
                 "old MCP session or stale source coordinates")
            report["passed"] = True
    finally:
        with out.open("x",encoding="utf8") as stream:
            json.dump(report, stream, indent=2)
        print("PASS" if report["passed"] else "FAIL",prefix,out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    run(args.out or ROOT / ".data/lab" / f"switch-{time.time_ns()}.json")
