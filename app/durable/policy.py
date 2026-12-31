"""One trusted local workspace. Reuse a signed ballot choice, never a completed answer."""
import asyncio
from contextlib import asynccontextmanager
from functools import lru_cache
import hashlib
import hmac
import json
import time
from pathlib import Path

from agent16.engine import unique
from agent16.adapters import PARAMS
from agent16.tools import PINS, path, hexdigest
from workbench import local
from . import gate

TTL = 900
MAX_KEYS = 256
ADMISSION_GROUP = 370153
POLICY = "cloud37-v1"


def sign(secret,*parts):
    payload=json.dumps(parts,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
    return hmac.digest(secret,payload,"sha256").hex()


@lru_cache(maxsize=3)
def revision(repo):
    from agent16.snapshots import version
    source = [PINS[repo][4:],hexdigest(path(repo))] if repo in PINS else ["snapshot-v1",version(repo)]
    pins = [*source,local.PIN,local.LLAMA_PIN]
    for name in ("agent16/adapters.py","workbench/business.py","workbench/path19.py",
                 "workbench/field19.py","durable/gate.py","durable/policy.py","durable/shared.py"):
        pins.append(hashlib.sha256(Path(name).read_bytes()).hexdigest())
    return pins


def fingerprint(secret,scope,epoch,state,record):
    # Preserve option order; changing any mapping or rendered message invalidates a vote.
    return sign(secret,POLICY,scope,epoch,state["mode"],state["repo"],revision(state["repo"]),
                state["question"],state["followup"],state["budget"],record["route"],
                record.get("planner_version"),record["messages"],record["planning"],PARAMS)


def checked_letter(result,record):
    try:
        obj=json.loads(result["model_output"],object_pairs_hook=unique)
        if type(obj)!=dict or set(obj)!={"choice"} or not isinstance(obj["choice"],str):
            return None
        letter=obj["choice"]
        if letter=="?" or len(letter)>256 or result["planner"]!="qwen":
            return None
        expected=gate.reply(record,letter)
        if any(expected[k]!=result[k] for k in ("raw","schema_hash","ballot_hash")):
            return None
        if any(type(result[k])!=int or result[k]<=0 for k in ("prompt","completion")):
            return None
        return letter
    except (ValueError,TypeError,KeyError):
        return None


def load_vote(secret,key,row,record):
    if not row or row["status"]!="succeeded" or row["outcome"]!="answer":
        return None
    parts=[row[k] for k in ("source_task","letter","in_tokens","out_tokens","expiry")]
    signature=row["signature"]
    if (not isinstance(signature,str) or not signature.isascii() or len(signature)!=64
            or not hmac.compare_digest(sign(secret,key,*parts),signature)):
        return None
    try:
        return dict(gate.reply(record,row["letter"]),planner="reused_vote")
    except (KeyError,ValueError,TypeError):
        return None


def feedback(window,streak,ms):
    # Soft service-time target, exclusive of admission wait. Hysteresis limits flapping.
    if ms>=10000:
        return 1,0
    if window==1 and ms<=8000:
        return (2,0) if streak>=1 else (1,streak+1)
    return window,0


async def getone(db,sql,*params):
    return await (await db.execute(sql,params)).fetchone()


@asynccontextmanager
async def singleflight(db,key):
    """Session locks disappear on worker death. A collision only serializes unrelated work."""
    number=int.from_bytes(bytes.fromhex(key)[:8],signed=True)
    blocked=False
    while not (await getone(db,"SELECT pg_try_advisory_lock(%s::bigint) AS ok",number))["ok"]:
        blocked=True
        await asyncio.sleep(.05)
    try:
        yield blocked
    finally:
        await db.execute("SELECT pg_advisory_unlock(%s::bigint)",(number,))


async def lookup(db,secret,scope,key,record,task):
    # A physical return is only a pending vote. Wait for final MCP validation and Go commit.
    end=time.monotonic()+4
    pending=False
    while True:
        row=await getone(db,"""SELECT v.source_task,v.letter,v.in_tokens,v.out_tokens,v.signature,
            extract(epoch from v.expires)::bigint AS expiry,t.status,e.result->>'status' AS outcome
            FROM ft37_votes v JOIN ft_tasks t ON t.task_id=v.source_task
            LEFT JOIN ft_effects e ON e.task_id=t.task_id
            WHERE v.scope=%s AND v.fingerprint=%s AND v.expires>clock_timestamp()
            AND v.source_task<>%s
            AND (SELECT count(*) FROM ft_receipts r WHERE r.task_id=v.source_task)=1""",scope,key,task)
        if not row or row["status"]!="running" or time.monotonic()>=end:
            return load_vote(secret,key,row,record),row,pending
        pending=True
        await asyncio.sleep(.04)


async def publish(cur,secret,scope,key,task,letter,result):
    # Called in the SAME fenced transaction as the source receipt.
    await cur.execute("SELECT floor(extract(epoch from clock_timestamp()))::bigint AS ts")
    expiry=(await cur.fetchone())["ts"]+TTL
    parts=[task,letter,result["prompt"],result["completion"],expiry]
    await cur.execute("""INSERT INTO ft37_votes(scope,fingerprint,source_task,letter,in_tokens,out_tokens,signature,expires)
        VALUES (%s,%s,%s,%s,%s,%s,%s,to_timestamp(%s))
        ON CONFLICT(scope,fingerprint) DO UPDATE SET source_task=excluded.source_task,letter=excluded.letter,
        in_tokens=excluded.in_tokens,out_tokens=excluded.out_tokens,signature=excluded.signature,expires=excluded.expires""",
        (scope,key,*parts[:4],sign(secret,key,*parts),expiry))
    await cur.execute("""DELETE FROM ft37_votes WHERE scope=%s AND (expires<=clock_timestamp()
        OR fingerprint IN (SELECT fingerprint FROM ft37_votes WHERE scope=%s
        ORDER BY expires DESC,fingerprint OFFSET %s))""",(scope,scope,MAX_KEYS))


@asynccontextmanager
async def admission(db,scope,detail):
    """At most two requests outstanding against ONE CPU slot. No transaction over inference."""
    start=time.monotonic()
    slots=[]
    try:
        while not slots:
            async with db.transaction():
                row=await getone(db,"SELECT admission FROM ft37_control WHERE scope=%s FOR UPDATE",scope)
                window=row["admission"]
                # At window one, hold BOTH permits to drain any in-flight second call first.
                for i in (1,2):
                    granted=await getone(db,"SELECT pg_try_advisory_lock(%s,%s) AS ok",ADMISSION_GROUP,i)
                    if granted["ok"]:
                        slots.append(i)
                        if window==2:
                            break
                if window==1 and len(slots)<2:
                    await release(db,slots)
            if not slots:
                await asyncio.sleep(.04)
        detail.update(limit=window,wait_ms=round(1000*(time.monotonic()-start),3))
        begin=time.monotonic()
        success=False
        try:
            yield
            success=True
        finally:
            ms=1000*(time.monotonic()-begin)
            async with db.transaction():
                row=await getone(db,"SELECT admission,streak FROM ft37_control WHERE scope=%s FOR UPDATE",scope)
                new,streak=feedback(row["admission"],row["streak"],ms) if success else (1,0)
                await db.execute("""UPDATE ft37_control SET admission=%s,streak=%s,
                                    refreshed=clock_timestamp() WHERE scope=%s""",(new,streak,scope))
                detail.update(previous=row["admission"],next_limit=new,service_ms=round(ms,3))
    finally:
        await release(db,slots)


async def release(db,slots):
    while slots:
        await db.execute("SELECT pg_advisory_unlock(%s,%s)",(ADMISSION_GROUP,slots.pop()))
