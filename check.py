"""Black box acceptance through the same loopback HTTP interface as the workbench."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import http.client
import json
from pathlib import Path
import secrets
import time
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parent
ENDPOINTS="只知道用户的 UserToken，怎么查出他所属的 UserGroup？"
PATH="从用户令牌 UserToken 通过用户 User、用户组成员 UserGroupMember 到用户组 UserGroup，如何连表？"
QUERY=[("night",PATH,"answer"),("night","User.last_active_time 是哪一列？","answer"),
       ("night","字段 username 在哪张表？","clarify"),("night","字段 unknown_business_flag 在哪张表？","missing")]
def need(condition,msg):
    if not condition: raise RuntimeError(msg)

def request(port,path,body=None,codes=(200,)):
    con=http.client.HTTPConnection("127.0.0.1",port,timeout=12)
    try:
        con.request("GET" if body is None else "POST",path,None if body is None else json.dumps(body).encode(),
                    headers={"Content-Type":"application/json"})
        r=con.getresponse()
        data=r.read(4<<20)
        need(r.status in codes,"unexpected HTTP "+str(r.status)+" "+path)
        return r.status,(data if path=="/" else json.loads(data) if r.status<400 and data else {})
    finally:con.close()

def wait(fn,seconds=120):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        value=fn()
        if value:return value
        time.sleep(.25)
    raise RuntimeError("timed out waiting for "+fn.__name__)

def ready(port,lab=False):
    def subscribed():
        try:h=request(port,"/health")[1]
        except (OSError,http.client.HTTPException):return
        need(h["lab"] is lab,"wrong fault profile")
        if h["ok"] and h["broker"] and len(set(h["ready_workers"] or []))==2:return h
    return wait(subscribed,90)

def proof(result):
    sites=result.get("evidence") or []
    filename,prefix={"night":("nightingale.zip",""),"lake":("incubator-devlake.zip","backend/"),
                     "coze":("coze-studio.zip","backend/")}[result["repo"]]
    if sites:
        with ZipFile(ROOT/".data/blind12"/filename) as z:
            base=z.namelist()[0].split("/")[0]+"/"+prefix
            for s in sites:
                line=z.read(base+s["File"]).splitlines()[s["Line"]-1]
                need(s["Line"]>0 and sha256(line).hexdigest()==s["SHA256"],"wrong evidence")
    return [{k:s[k] for k in ["File","Line","SHA256"]} for s in sites]

def payload(key,question,repo="night",mode="mock"):
    return dict(task_id=key,repo=repo,mode=mode,question=question,followup="",timeout_ms=180000)

def record(j):
    row=dict(task=j["task_id"],status=j["status"],worker=j["worker_id"],fence=j["fence"],
             effects=j["effect_count"],receipts=j["receipt_count"],checkpoints=j["checkpoint_count"],
             events=[{a:e[a] for a in ("at","kind","worker_id","fence")} for e in j["events"]])
    r=j.get("result")
    if r:
        row.update(repo=r["repo"],outcome=r["status"],sites=proof(r),
                  answer_sha256=sha256(json.dumps(r["answer"],sort_keys=True).encode()).hexdigest(),
                  tokens=r["tokens"],receipt_reuses=r["reuse"],mode=r["mode"])
    return row

def run(port,out,lab=False,controller=None,model=False):
    need(not out.exists(),"use a new evidence path")
    start=datetime.now(timezone.utc).isoformat()
    h=ready(port,lab)
    prefix="ft41-"+secrets.token_hex(6)
    rows={}
    report=dict(started=start,lab=lab,mode="qwen" if model else "mock",workers=sorted(h["ready_workers"]),
                prefix=prefix,http={},tasks=rows,passed=False)
    def submit(body):
        return request(port,"/tasks",body,(200,202))[0]
    def observe(key,match):
        def state():
            j=request(port,"/tasks/"+key)[1]
            if match(j) or j["status"] not in ("running","queued"):return j
        return wait(state,210)
    def done(body,expected):
        j=observe(body["task_id"],lambda _:False)
        row=record(j)
        rows[j["task_id"]]=row
        need(row["status"]=="succeeded" and row["effects"]==1 and row["checkpoints"]>0 and
             row["outcome"]==expected,"unverified result "+str(row.get("outcome")))
        if expected=="answer":need(row["sites"],"answer without evidence")
        if body["question"] in (PATH,ENDPOINTS):
            ans=j["result"]["answer"]
            need(ans["tables"]==["UserToken","User","UserGroupMember","UserGroup"] and
                 len(ans["hops"])==3 and all(hop["pairs"] for hop in ans["hops"]),"incorrect multi-hop path")
        return j
    try:
        page=request(port,"/")[1]
        need(page==(ROOT/"runtime/index.html").read_bytes(),"wrong workbench")
        report["workbench"]=sha256(page).hexdigest()
        for path in ("/live","/startup","/ready"):
            report["http"][path]=request(port,path)[0]
        normal=payload(prefix+"-0",PATH)
        if model and not lab:
            need(h["model"],"model adapter not enabled")
            normal["mode"]="qwen"
            # A contextual graph query goes through the planner. A per-run
            # reference keeps this physical-call probe out of the vote cache.
            normal["followup"]="请列出每一跳连接的列。查询批号 "+prefix
            submit(normal)
            j=done(normal,"answer")
            need(j["result"]["mode"]=="qwen" and j["result"]["tokens"]>0 and
                 any(e["kind"]=="model_return" for e in j["events"]),"no physical model result")
        elif lab:
            need(controller is not None,"isolated controller required")
            key=prefix+"-committed"
            if model:
                need(h["model"],"model adapter not enabled")
                normal.update(mode="qwen",question=ENDPOINTS)
            body=dict(normal,task_id=key,fault="committed")
            need(submit(body)==202,"lab admission")
            paused=observe(key,lambda j:any(e["kind"]=="paused" for e in j["events"]))
            need(paused["status"]=="running" and paused["receipt_count"]==1 and
                 paused["effect_count"]==0 and paused["fence"]==1,"wrong crash window")
            now=time.monotonic()
            controller.crash(paused["worker_id"])
            j=done(body,"answer")
            report["takeover_ms"]=round((time.monotonic()-now)*1000,2)
            need(j["worker_id"] in set(h["ready_workers"])-{paused["worker_id"]} and
                 j["fence"]==2 and j["receipt_count"]==j["result"]["reuse"]==1 and
                 sum(e["kind"]=="model_return" for e in j["events"])==1,"not recovered")
            kinds=[e["kind"] for e in j["events"]]
            need(all(k in kinds for k in ("worker_takeover","receipt_reused","lease_expired")),"missing transition")
            if model:
                need(j["result"]["tokens"]>0,"model not invoked")
            controller.call("up","-d","--no-deps","--scale","worker=2","worker")
            ready(port,True)
        else:
            for f in ("before","uncertain","committed","late","",None):
                report["http"]["fault="+repr(f)]=request(port,"/tasks",dict(normal,fault=f),(400,))[0]
            report["http"]["no_insert"]=request(port,"/tasks/"+normal["task_id"],codes=(404,))[0]
            if not h["model"]:
                report["http"]["disabled_model"]=request(port,"/tasks",dict(normal,mode="qwen"),(400,))[0]
            entries=[payload(prefix+"-"+str(i),q,r) for i,(r,q,_) in enumerate(QUERY)]
            with ThreadPoolExecutor(max_workers=5) as pool:
                statuses=list(pool.map(submit,entries+[entries[0]]))
            need(sorted(statuses)==[200,202,202,202,202],"idempotent requests")
            report["http"]["concurrent"]=statuses
            report["http"]["conflict"]=request(port,"/tasks",dict(normal,question="conflict"),(409,))[0]
            for body,(_,_,expected) in zip(entries,QUERY):
                done(body,expected)
            need({r["worker"] for r in rows.values()}==set(h["ready_workers"]),"both workers required")
            for suffix in ("release","duplicate"):
                path="/tasks/"+normal["task_id"]+"/"+suffix
                report["http"][suffix]=request(port,path,{},(404,))[0]
            need(submit(normal)==200,"idempotent reread")
            old=rows[normal["task_id"]]
            done(normal,"answer")
            need(old==rows[normal["task_id"]],"duplicate changed result")
        report["passed"]=True
    except Exception as e:
        report["failure"]=type(e).__name__
        raise
    finally:
        report["ended"]=datetime.now(timezone.utc).isoformat()
        out.parent.mkdir(parents=True,exist_ok=True)
        with out.open("x",encoding="utf8") as f:json.dump(report,f,ensure_ascii=False,indent=2)
        print("PASS" if report["passed"] else "FAIL",prefix,"tasks",len(rows),out,flush=True)

if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--port",type=int,default=18541)
    cli.add_argument("--out",type=Path,required=True)
    cli.add_argument("--model",action="store_true")
    a=cli.parse_args()
    run(a.port,a.out,model=a.model)
