"""Standalone FieldTrace driver. The default instance cannot execute lab commands."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import sys
import time

ROOT=Path(__file__).resolve().parent

def require(ok,error):
    if not ok:raise RuntimeError(error)

def verify():
    files=set()
    for row in (ROOT/"SHA256SUMS").read_text("utf8").splitlines():
        sha,rel=row.split("  ",1)
        p=ROOT/rel
        require(rel not in files and p.resolve()==p and p.is_relative_to(ROOT) and p.is_file() and
                hashlib.sha256(p.read_bytes()).hexdigest()==sha,"source hash mismatch: "+rel)
        files.add(rel)
    require({"LICENSE","NOTICE","NOTICE.md","rights.py","DATA_PROVENANCE.md","DATA.json","ft.py","Dockerfile",".dockerignore","runtime/go.mod","app/durable/entry.py"}<=files,
            "incomplete release manifest")
    for name in ("runtime","app","k8s","third_party"):
        for p in (ROOT/name).rglob("*"):
            require(p.resolve()==p and (p.is_dir() or p.relative_to(ROOT).as_posix() in files),
                    "unexpected build input: "+p.relative_to(ROOT).as_posix())

def prepare(args):
    verify()
    import inputs, deps, images, rights
    print("rights",rights.check(),flush=True)
    print("source hashes verified", flush=True)
    inputs.restore(ROOT,args.cache,args.offline)
    rows=deps.plan(ROOT/"deps.lock.json",ROOT/"requirements-linux.lock",ROOT/"runtime/go.mod",ROOT/"runtime/go.sum")
    deps.restore(rows,ROOT,args.cache,args.offline)
    images.prepare(args.offline)

def build(args):
    prepare(args)
    profile="lab" if args.lab else "release"
    flags=["--no-cache"] if args.fresh else []
    sp.run(["docker","build","--network=none","--pull=false","--progress=plain",*flags,
            "--build-arg","PROFILE="+profile,"-t","fieldtrace/runtime:"+profile+"41","."],check=True)

def instance(lab,create=False):
    base=ROOT/".data"/("lab" if lab else "default")
    require(base.resolve()==base,"linked state directory")
    if create:base.mkdir(parents=True,exist_ok=True,mode=0o700)
    path=base/"state.json"
    require(not path.is_symlink(),"linked state file")
    if create and not path.exists():
        new={k:secrets.token_hex(32) for k in ("app","db","mq","vote","master","id")}
        with path.open("x",encoding="utf8") as out:json.dump(new,out)
    if not path.is_file():raise RuntimeError("no initialized instance in this directory")
    d=json.loads(path.read_bytes())
    require(all(re.fullmatch("[0-9a-f]{64}",d[k]) for k in ("app","db","mq","vote","master","id")),
            "invalid local instance")
    return d

class Compose:
    def __init__(self,lab,model=False,create=False):
        self.lab=lab
        self.port=18542 if lab else 18541
        self.base=ROOT/".data"/("lab" if lab else "default")
        d=instance(lab,create)
        self.project=("ft41-lab-" if lab else "ft41-")+d["id"][:12]
        self.env={k:v for k,v in os.environ.items() if not k.startswith(("FT_","COMPOSE_"))}
        self.env.update(FT_IMAGE="fieldtrace/runtime:"+("lab" if lab else "release")+"41",
             FT_INIT_SQL=(ROOT/"init.sql").read_text("utf8"),
             FT_OTLP_TRACES_ENDPOINT=os.getenv("FT_OTLP_TRACES_ENDPOINT",""),FT_PORT=str(self.port),FT_MQ_PW=d["mq"],FT_ROOT_PW=d["db"],FT_APP_PW=d["app"],
             FT_TEST_SWITCH=str(int(lab)),FT_VOTE_KEY=secrets.token_hex(32) if model else d["vote"],
             FT_MODEL=str(int(model)),FT_MASTER=d["master"],
             FT_WORKER_KEY=hmac.digest(bytes.fromhex(d["master"]),b"fieldtrace/cloud38/worker","sha256").hex())
        self.model=model
        self.cmd=["docker","compose","--env-file",os.devnull,"-f","compose.yaml","-p",self.project]

    def call(self,*args,read=False):
        proc=sp.run([*self.cmd,*args],env=self.env,check=True,stdout=sp.PIPE if read else None,timeout=300)
        if read:return proc.stdout.decode().strip()

    def up(self):
        import check
        # A retained volume is scoped by this checkout's random installation id.
        self.call("up","-d","--wait","--wait-timeout","160","pg","mq")
        self.call("run","--rm","--no-deps","-T","migrate")
        features=["ft38-model"] if self.model else []
        self.call("up","-d","--wait","--wait-timeout","190","--scale","worker=2","api","worker",*features)
        check.ready(self.port,self.lab)
        print(f"Ready http://127.0.0.1:{self.port}/  lab={self.lab}",flush=True)

    def stop(self,purge=False):
        self.call("--profile","local-model","--profile","setup","down","--timeout","38",
                  *(["--volumes"] if purge else []))

    def crash(self,worker):
        require(self.lab,"lab required")
        target=worker.removeprefix("w-")
        require(re.fullmatch("[0-9a-f]{12}",target),"unknown identity")
        ids=self.call("ps","-q","worker",read=True).split()
        victim,=[cid for cid in ids if cid.startswith(target)]
        require(len(ids)==2 and len(victim)==64,"invalid replica set")
        sp.run(["docker","kill","--signal","KILL",victim],check=True,timeout=30,stdout=sp.DEVNULL)

def main():
    os.chdir(ROOT)
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action",choices="prepare build up check reproduce status stop purge index model-bridge".split())
    cli.add_argument("--cache",type=Path)
    cli.add_argument("--offline",action="store_true")
    cli.add_argument("--fresh",action="store_true",help="ignore the Docker layer cache")
    cli.add_argument("--lab",action="store_true",help="independent lab image + instance and destructive Worker test")
    cli.add_argument("--model",action="store_true",help="opt in to a local model bridge")
    cli.add_argument("--repo",help="new or existing local repository slug")
    cli.add_argument("--source",type=Path,help="trusted local Go source directory")
    cli.add_argument("--version",help="reactivate a retained snapshot by full digest")
    cli.add_argument("--out",type=Path)
    cli.add_argument("--confirm",action="store_true",help="confirm deletion of this installation's Compose data")
    args=cli.parse_args()
    if args.lab and args.model and args.action not in ("up","check","model-bridge"):
        cli.error("start the model bridge explicitly for a physical lab call")
    if args.model and args.action not in ("up","check","model-bridge"):
        cli.error("run up --model, model-bridge in another terminal, then check --model")
    if args.action=="model-bridge":
        sys.dont_write_bytecode=True
        verify()
        sys.path.insert(0,str(ROOT/"app"))
        from durable import model_link as link
        os.environ["FT38_LINK_KEY"]=instance(args.lab)["master"]
        return link.runner(link.Event())
    if args.action=="prepare":return prepare(args)
    if args.action=="build":return build(args)
    if args.action in ("up","reproduce"):
        build(args)
    c=Compose(args.lab,args.model,args.action in ("up","reproduce"))
    if args.action=="index":
        if not re.fullmatch("[a-z][a-z0-9_-]{0,39}",args.repo or "") or args.repo in {"night","lake","coze"}:
            cli.error("provide a non-reserved --repo slug")
        if bool(args.source)==bool(args.version):
            cli.error("provide exactly one --source or --version")
        flags=["-e","FT_INDEX_REPO="+args.repo]
        if args.source:
            path=args.source.absolute()
            require(path.resolve()==path and path.is_dir() and path!=path.parent
                    and not any(ch in str(path) for ch in (":",",","\\n","\\r")),"invalid source directory")
            flags+=["-v",str(path)+":/input:ro"]
        else:
            require(re.fullmatch("[0-9a-f]{64}",args.version),"invalid version")
            flags+=["-e","FT_INDEX_VERSION="+args.version]
        return c.call("run","--rm","--no-deps","-T",*flags,"migrate","ft38","index")
    if args.action=="stop":return c.stop()
    if args.action=="purge":
        require(args.confirm,"pass --confirm to delete this installation's volumes")
        return c.stop(True)
    if args.action=="status":return c.call("--profile","local-model","ps")
    if args.action=="up":return c.up()
    import check
    output=args.out or c.base/("check-"+str(time.time_ns())+".json")
    if args.action=="check":
        return check.run(c.port,output,c.lab,c if c.lab else None,model=args.model)
    try:
        c.up()
        check.run(c.port,output,c.lab,c if c.lab else None)
    finally:
        c.stop()

if __name__=="__main__":main()
