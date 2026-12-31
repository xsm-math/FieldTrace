"""Single-node kind demo for Linux. Run from a prepared release directory.

With Docker, kubectl and kind available, build the release image first. Use a
dedicated KUBECONFIG for both kind and this script. Example:

    export KUBECONFIG="$PWD/.data/demo.kubeconfig"
    kind create cluster --name ft40
    python3 kube.py up
    python3 kube.py status
    python3 kube.py stop

Open http://127.0.0.1:18540/ for Mock mode. Optional 'keda' assumes the operator
and CRDs already exist and enables 1-2 workers. 'stop' retains volumes and
credentials. Deleting a disposable cluster separately erases its data.
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess as sp
import sys
import time
from urllib.parse import urlunsplit

ROOT = Path(__file__).resolve().parent
NS = "fieldtrace"
PORT = 18540
RUNTIME = "fieldtrace/runtime:release41"

# Run inside the API container. The password never leaves its environment.
QUEUE = """import base64, http.client, json, os, urllib.parse
c = http.client.HTTPConnection("ft38-mq", 15672, timeout=4)
u = urllib.parse.urlsplit(os.environ["FT_AMQP_URL"])
value = base64.b64encode((u.username + ":" + u.password).encode()).decode()
c.request("GET", "/api/queues/fieldtrace/" + os.environ["FT_QUEUE"],
          headers={"Authorization": "Basic " + value})
r = c.getresponse()
if r.status == 200:
    d = json.loads(r.read())
    print(d.get("consumers", -1))
else:
    print(-1)
"""


def run(*argv, data=None, timeout=240):
    p = sp.run(argv, input=data, stdout=sp.PIPE, stderr=sp.PIPE, timeout=timeout)
    if p.returncode:
        # Do not echo objects submitted via stdin or their validation errors.
        err = "private input" if data else p.stderr.decode(errors="replace")[-700:]
        raise RuntimeError(f"{argv[0]} {argv[1]} failed: {err}")
    return p.stdout.decode().strip()


def pause_until(check, timeout, reason):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(1)
    raise RuntimeError(reason)


class Demo:
    def __init__(self, name):
        if not re.fullmatch("ft40(?:-[a-z0-9][a-z0-9-]{0,25})?", name) or name.endswith("-"):
            raise ValueError("use ft40 or ft40-<suffix>")
        self.name = name
        self.home = ROOT / ".data" / "kube" / name
        if self.home.resolve() != self.home:
            raise ValueError("linked state directory")
        self.base = ("kubectl", "--context", "kind-" + name)
        self.args = (*self.base, "-n", NS)

    def k(self, *args, **kw):
        return run(*self.args, *args, **kw)

    def own(self, create):
        # A context label alone is not proof we are targeting the local node.
        target = self.name + "-control-plane"
        if run("kind", "get", "nodes", "--name", self.name).split() != [target]:
            raise RuntimeError("expected a dedicated single-node kind cluster")
        port = run("docker", "port", target, "6443/tcp")
        api = run(*self.base, "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}")
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", port) or api != "https://" + port:
            raise RuntimeError("refusing non-local or mismatched Kubernetes context")
        if run(*self.base, "get", "nodes", "-o", "name") != "node/" + target:
            raise RuntimeError("unexpected Kubernetes node")
        owner = self.home / "owner"
        live = run(*self.base, "get", "namespace", NS, "--ignore-not-found", "-o", "json")
        if create and not live:
            self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
            value = secrets.token_hex(16)
            if owner.is_symlink():
                raise RuntimeError("linked ownership file")
            owner.write_text(value, "ascii")
            obj = dict(apiVersion="v1", kind="Namespace",
                       metadata=dict(name=NS, labels={"fieldtrace-owner": value}))
            run(*self.base, "create", "-f", "-", data=json.dumps(obj).encode())
        elif (not live or owner.is_symlink() or not owner.is_file() or
              json.loads(live)["metadata"].get("labels", {}).get("fieldtrace-owner") != owner.read_text("ascii")):
            raise RuntimeError("refusing a missing or unowned namespace")

    def provision(self):
        names = {"ft38-db", "ft38-mq", "ft38-app", "ft38-keda"}
        present = {s.split("/")[-1] for s in self.k("get", "secrets", "-o", "name").splitlines()}
        if names <= present:
            return
        if present & names or self.k("get", "pvc", "-o", "name"):
            raise RuntimeError("incomplete secret set or pre-existing volume")
        user, admin, mq, signing = [secrets.token_hex(32) for _ in range(4)]

        def url(proto, password, host, port, path, query=""):
            return urlunsplit((proto, f"fieldtrace:{password}@{host}:{port}", path, query, ""))

        values = {
            "ft38-db": dict(POSTGRES_PASSWORD=admin, FT38_DB_APP=user),
            "ft38-mq": dict(RABBITMQ_DEFAULT_PASS=mq),
            "ft38-keda": dict(host=url("http", mq, f"ft38-mq.{NS}.svc.cluster.local", 15672, "")),
            "ft38-app": dict(FT37_KEY=signing,
                             FT_DATABASE_URL=url("postgresql", user, "ft38-pg", 5432, "/fieldtrace", "sslmode=disable"),
                             FT_AMQP_URL=url("amqp", mq, "ft38-mq", 5672, "/fieldtrace")),
        }
        objects = [dict(apiVersion="v1", kind="Secret", metadata=dict(name=name, namespace=NS), stringData=data)
                   for name, data in values.items()]
        self.k("create", "-f", "-", data=json.dumps(dict(apiVersion="v1", kind="List", items=objects)).encode())

    def listener(self, start):
        forward = (*self.args, "port-forward", "--address", "127.0.0.1", "service/ft38-api", f"{PORT}:18535")
        pidfile = self.home / "api.pid"
        logfile = self.home / "forward.log"
        if pidfile.is_symlink() or logfile.is_symlink():
            raise RuntimeError("unexpected state link")
        if pidfile.exists():
            pid = int(pidfile.read_text("ascii"))
            if pid <= 1:
                raise ValueError("invalid PID")
            path = Path("/proc") / str(pid) / "cmdline"
            if path.is_file() and path.read_bytes().split(b"\x00")[:-1] == [os.fsencode(a) for a in forward]:
                os.kill(pid, signal.SIGTERM)
            pidfile.unlink()
        if not start:
            return
        with logfile.open("wb") as out:
            p = sp.Popen(forward, stdin=sp.DEVNULL, stdout=out, stderr=out, start_new_session=True)
        pidfile.write_text(str(p.pid), "ascii")
        for _ in range(80):
            if p.poll() is not None:
                break
            if b"Forwarding from 127.0.0.1:" in logfile.read_bytes():
                return
            time.sleep(.25)
        if p.poll() is None:
            p.terminate()
        raise RuntimeError("API port-forward failed, check port 18540")

    def apply(self, name):
        print(self.k("apply", "-f", str(ROOT / "k8s" / (name + ".yaml"))), flush=True)

    def ready(self):
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=4)
        try:
            c.request("GET", "/health")
            r = c.getresponse()
            if r.status != 200:
                return False
            h = json.loads(r.read())
            pods = self.k("get", "pod", "-l", "app=ft38-worker", "-o", "json")
            ready = {p["metadata"]["name"] for p in json.loads(pods)["items"]
                     if not p["metadata"].get("deletionTimestamp")
                     and any(x["type"] == "Ready" and x["status"] == "True"
                             for x in p["status"].get("conditions", []))}
            reported = set(h["ready_workers"] or [])
            if not (h["ok"] and h["broker"] and h["lab"] is False and len(ready) == 2 and reported == ready):
                return False
            return self.k("exec", "-i", "deployment/ft38-api", "--", "python", "-B", "-",
                          data=QUEUE.encode(), timeout=15) == "2"
        except (OSError, RuntimeError, http.client.HTTPException, json.JSONDecodeError):
            return False
        finally:
            c.close()

    def keda_installed(self):
        return bool(run(*self.base, "get", "crd", "scaledobjects.keda.sh", "--ignore-not-found", "-o", "name"))

    def up(self):
        if self.k("get", "pods", "--field-selector=status.phase=Running", "-o", "name"):
            raise RuntimeError("already running, use status or stop before up")
        images = json.loads((ROOT / "images.json").read_bytes())
        tags = [images[n]["local"] for n in ("postgres", "rabbitmq")]
        print(run("kind", "load", "docker-image", *tags, RUNTIME, "--name", self.name, timeout=600), flush=True)
        self.provision()
        self.apply("data")
        for s in ("pg", "mq"):
            print(self.k("rollout", "status", "statefulset/ft38-" + s, "--timeout=200s"), flush=True)
        self.k("delete", "job", "ft38-migrate", "--ignore-not-found", "--wait=true")
        self.apply("migrate")
        print(self.k("wait", "--for=condition=complete", "job/ft38-migrate", "--timeout=185s"), flush=True)
        self.apply("runtime")
        for s in ("api", "worker"):
            print(self.k("rollout", "status", "deployment/ft38-" + s, "--timeout=200s"), flush=True)
        self.listener(True)
        pause_until(self.ready, 90, "two healthy subscriptions were not confirmed")
        print("http://127.0.0.1:18540/  2 consumers  lab=false")

    def status(self):
        print(self.k("get", "pods,deployments,statefulsets,pvc,hpa"))

    def keda(self):
        if not self.keda_installed():
            raise RuntimeError("KEDA is optional. Install it in this dedicated cluster first.")
        self.apply("keda")
        print(self.k("wait", "--for=condition=Ready", "scaledobject/ft38-jobs", "--timeout=100s"))

    def stop(self):
        if self.k("get", "pod", "ft38-pg-0", "--ignore-not-found", "-o", "name"):
            count = self.k("exec", "ft38-pg-0", "--", "psql", "-X", "-qAt", "-U", "postgres",
                           "-d", "fieldtrace", "-c",
                           "SELECT to_regclass('public.ft_tasks') IS NOT NULL")
            if count == "t":
                pending = self.k("exec", "ft38-pg-0", "--", "psql", "-X", "-qAt", "-U", "postgres",
                                 "-d", "fieldtrace", "-c",
                                 "SELECT count(*) FROM ft_tasks WHERE status IN ('queued','running')")
                if pending != "0":
                    raise RuntimeError("tasks still pending; retry stop after completion")
        self.listener(False)
        if self.keda_installed():
            self.k("delete", "scaledobject", "ft38-jobs", "--ignore-not-found", "--wait=true")
            self.k("delete", "triggerauthentication", "ft38-auth", "--ignore-not-found")
        for selector, kind in (("ft38-worker", "deployment"), ("ft38-api", "deployment"),
                               ("ft38-mq", "statefulset"), ("ft38-pg", "statefulset")):
            if self.k("get", kind, selector, "--ignore-not-found", "-o", "name"):
                self.k("scale", kind + "/" + selector, "--replicas=0")
                self.k("wait", "--for=delete", "pod", "-l", "app=" + selector, "--timeout=90s")
        self.status()


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("action", choices=("up", "status", "stop", "keda"))
    cli.add_argument("--cluster", default="ft40")
    args = cli.parse_args()
    if sys.platform != "linux":
        cli.error("use Linux or WSL with Linux-side Docker, kind and kubectl")
    os.umask(0o077)
    if args.action in ("up","keda"):
        from ft import verify
        verify()
    demo = Demo(args.cluster)
    demo.own(args.action == "up")
    getattr(demo, args.action)()


if __name__ == "__main__":
    main()
