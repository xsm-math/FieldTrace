"""Private graph entry for the Cloud37 worker. All other nodes and saves are Cloud35's."""
import asyncio
import os
import time

from psycopg.types.json import Jsonb
from cloud35 import graph as base
from . import gate,policy


class SharedGraph(base.QwenGraph):
    async def _predict(self,s,record,detail):
        scope=os.environ["FT37_SCOPE"]
        async with self.store._cursor() as cur:
            await cur.execute("SELECT warmup FROM ft37_control WHERE scope=%s",(scope,))
            passthrough=(await cur.fetchone())["warmup"]
        if passthrough:
            return await super()._predict(s,record,detail)
        uid=base.logical_call(s,record)
        start=time.perf_counter()
        call=dict(id=uid,tool="model",args=dict(turn=len(s["turns"]),digest=base.digest(record["messages"])),
                  ok=False,attempt=self.store.job["fence"])
        try:
            result=await self.store.load_reply(uid)
            if result is None:
                await self.store.pause("before",uid)
                # A separate session owns advisory locks. The checkpointer's concurrent
                # _cursor() must never share its transaction with admission or lookup.
                async with await base.AsyncConnection.connect(os.environ["FT_DATABASE_URL"],
                        autocommit=True, row_factory=base.dict_row, connect_timeout=4) as session:
                    result=await self.route(session,uid,s,record)
            else:
                with base.telemetry.span("receipt.reused",call_id=uid,tokens=0,reused=True):
                    s["reuse"]+=1
                    call["receipt"]=True
                    result.setdefault("dispatch",dict(route="model",reason="legacy_receipt"))
            # A cache hit saves physical tokens. Do not turn that into a larger planning budget.
            if result["dispatch"]["route"] in ("hit","merged"):
                s["reserved"]+=max(0,result["original_input"]-record["tokens"])+result["original_output"]
            call.update(ok=True,**result)
            detail.update(result["dispatch"])
            detail.update(planner=result["planner"])
            return result
        finally:
            s["calls"].append(dict(call,ms=base.elapsed(start)))
            detail["call_id"]=uid

    async def route(self,db,uid,s,record):
        scope=os.environ["FT37_SCOPE"]
        secret=bytes.fromhex(os.environ["FT37_KEY"])
        cfg=await policy.getone(db,"SELECT epoch,force_model FROM ft37_control WHERE scope=%s",scope)
        letter,reason=(None,"require_inference") if cfg["force_model"] else gate.choose(s,record)
        info=dict(reason=reason,limit=None,wait_ms=0.0)
        if letter:
            with base.telemetry.span("model.gate",call_id=uid,tokens=0):
                result=dict(gate.reply(record,letter),dispatch=dict(info,route="gate"))
                await self.store.commit_reply(uid,result)
                return result
        key=policy.fingerprint(secret,scope,cfg["epoch"],s,record)
        task=s["task_id"]
        since=time.perf_counter()
        async with policy.singleflight(db,key) as contended:
            result,row,pending=await policy.lookup(db,secret,scope,key,record,task)
            info.update(flight_ms=base.elapsed(since),contended=contended or pending)
            if result is not None:
                kind="merged" if info["contended"] else "hit"
                with base.telemetry.span("model."+kind,call_id=uid,tokens=0,reused=True):
                    result.update(dispatch=dict(info,route=kind),original_input=row["in_tokens"],
                                  original_output=row["out_tokens"])
                    await self.store.commit_reply(uid,result)
                    return result
            info["route"]="model"
            async with policy.admission(db,scope,info):
                # Reject a dead lease before paying for a physical call.
                await self.store.event("model_start",call_id=uid,node="plan",mode=self.mode)
                start=time.perf_counter()
                with base.telemetry.span("model.predict",call_id=uid) as usage:
                    result=await self.bus.predict(record,False)
                    usage.update(tokens=result["prompt"]+result["completion"],
                                 input_tokens=result["prompt"],output_tokens=result["completion"])
                await self.store.event("model_return",call_id=uid,node="plan",mode=self.mode,
                                       prompt=result["prompt"],completion=result["completion"],
                                       tokens=usage["tokens"],ms=base.elapsed(start))
            await self.store.pause("uncertain",uid)
            letter=policy.checked_letter(result,record)
            result.update(dispatch=info)
            if letter:
                async with self.store._cursor() as cur:
                    await cur.execute("""INSERT INTO ft_receipts(task_id,worker_id,fence,call_id,result)
                                         VALUES (%s,%s,%s,%s,%s)""",(*self.store.owner(),uid,Jsonb(result)))
                    await policy.publish(cur,secret,scope,key,task,letter,result)
                    await self.store.write_event(cur,"receipt_committed",call_id=uid,node="plan")
            else:
                await self.store.commit_reply(uid,result)
            await self.store.pause("committed",uid)
            return result


if __name__=="__main__":
    # Bound only in this worker subprocess. No edits to the frozen graph module on disk.
    base.QwenGraph=SharedGraph
    asyncio.run(base.serve())
