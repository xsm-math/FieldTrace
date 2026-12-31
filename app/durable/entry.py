"""Linux JSONL graph subprocess for one Go pod. No queue or task lifecycle here."""
import argparse
import asyncio
from functools import partial
from hashlib import sha256
import os
from pathlib import Path
import re

from langgraph.checkpoint.base import empty_checkpoint

from durable import graph as base
from durable.shared import SharedGraph


def model_endpoint():
    # Only the operator can select the local CPU service. Nothing in a task can
    # redirect the OpenAI client, and the inherited httpx client ignores proxies.
    endpoint = os.getenv("FT38_MODEL_URL", "http://127.0.0.1:18376/v1")
    if endpoint not in {"http://127.0.0.1:18376/v1", "http://ft38-model:18376/v1"}:
        raise ValueError("unsupported local model endpoint")
    return endpoint


def scope():
    value = os.getenv("FT37_SCOPE", "cloud38")
    if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", value):
        raise ValueError("invalid cache scope")
    return value


async def authorize(request):
    if request.method != "POST" or str(request.url) != "http://ft38-model:18376/v1/chat/completions":
        raise ValueError("unexpected model link destination")
    key = os.environ.get("FT38_LINK_KEY", "")
    if not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("missing model link token")
    request.headers["Authorization"] = "Bearer " + key


class LinkedModel(base.LocalBus):
    async def __aenter__(self):
        bus = await super().__aenter__()
        if self.endpoint == "http://ft38-model:18376/v1":
            self.http.event_hooks["request"].append(authorize)
        return bus


async def setup():
    """One migration job, after the Go schema migration. No Windows controller."""
    await base.setup()
    schema = Path(__file__).with_name("schema.sql")
    epoch = sha256(Path(__file__).read_bytes() + model_endpoint().encode()).hexdigest()
    async with await base.AsyncConnection.connect(os.environ["FT_DATABASE_URL"], connect_timeout=5) as db:
        await db.execute(schema.read_text("utf8"))
        await db.execute("""INSERT INTO ft37_control(scope,epoch,force_model,admission,streak)
            VALUES (%s,%s,false,2,0)
            ON CONFLICT(scope) DO UPDATE SET epoch=excluded.epoch,force_model=false,
            warmup=false,admission=2,streak=0,refreshed=clock_timestamp()""", (scope(), epoch))


class DelayedDemo(base.DemoBus):
    """Only the fake model is delayed. Tools and the durable graph are real."""
    def __init__(self, mode):
        super().__init__(mode)
        self.delay = int(os.getenv("FT38_MOCK_MS", "0"))
        if not 0 <= self.delay <= 30000:
            raise ValueError("invalid synthetic model delay")

    async def predict(self, *args):
        if self.delay:
            await asyncio.sleep(self.delay / 1000)
        return await super().predict(*args)


class PodSaver(base.FencedSaver):
    """Observe a real stale owner without weakening any protected cursor."""
    winner = None
    stale_proved = False

    async def pause(self, phase, call_id):
        j = self.job
        if phase != "uncertain" or j.get("fault") != "late" or j["fence"] != 1:
            return await super().pause(phase, call_id)
        # This is still a fenced event from the current lease holder. Go stops
        # renewing only after observing this marker. Hold no transaction waiting.
        await self.event("paused", phase="late", node="plan", call_id=call_id)
        while True:
            # Autocommit read only. Bind the actual recovery checkpoint, the
            # logical call and the winner to the SAME completed attempt.
            async with self.conn.cursor() as cur:
                await cur.execute("""SELECT t.fence AS winner_fence,
                            e.detail->>'checkpoint_id' AS checkpoint_id
                        FROM ft_tasks t
                        JOIN ft_effects b USING(task_id,fence,worker_id)
                        JOIN ft_events e USING(task_id,fence,worker_id)
                        JOIN ft_receipts r USING(task_id,fence,worker_id)
                        JOIN checkpoints c ON c.thread_id=t.thread_id AND c.checkpoint_ns=''
                            AND c.checkpoint_id=(e.detail->>'checkpoint_id')
                        WHERE t.task_id=%s AND t.thread_id=%s AND t.fence>%s
                          AND t.worker_id<>%s AND t.status='succeeded' AND r.call_id=%s
                          AND e.kind='graph_resume' AND EXISTS (
                            SELECT 1 FROM ft_events a WHERE a.task_id=t.task_id
                            AND a.kind='late_release')""",
                    (j["task_id"], j["thread_id"], j["fence"], j["worker_id"], call_id))
                self.winner = await cur.fetchone()
            if self.winner:
                return
            await asyncio.sleep(.15)

    async def commit_reply(self, uid, result):
        if self.winner is None:
            return await super().commit_reply(uid, result)
        # Use the actual physical return. A unique-constraint violation, timeout
        # or connection error is NOT evidence of a successful fence check.
        try:
            await super().commit_reply(uid, result)
        except base.LostLease:
            pass
        else:
            raise RuntimeError("late receipt accepted")
        cfg = dict(configurable=dict(thread_id=self.job["thread_id"], checkpoint_ns=""))
        attempted = empty_checkpoint()
        attempted["id"] = self.winner["checkpoint_id"]
        try:
            # The pinned official saver normally UPSERTs the specified checkpoint.
            await self.aput(cfg, attempted, {"source": "update", "step": -1}, {})
        except base.LostLease:
            pass
        else:
            raise RuntimeError("late checkpoint accepted")
        # The ONLY unfenced write is append-only fault telemetry. The old
        # worker has no authority to change receipt, graph or business state.
        async with self.conn.transaction(), self.conn.cursor() as cur:
            # Allocate event IDs under the same task lock as all SSE writers.
            await cur.execute("SELECT 1 FROM ft_tasks WHERE task_id=%s FOR UPDATE",
                              (self.job["task_id"],))
            await self.write_event(cur, "late_rejected", receipt=True, checkpoint=True,
                                   call_id=uid, **self.winner)
        self.stale_proved = True
        raise base.LostLease()


class LateProof:
    async def execute(self, store):
        try:
            return await super().execute(store)
        except* base.LostLease:
            if not store.stale_proved:
                raise
        # An identity-valid, deliberately distinct success candidate must still
        # go through the original Go settle transaction. No direct effect write.
        job = store.job
        return dict(task_id=job["task_id"], thread_id=job["thread_id"],
                    status="answer", answer={"probe": "late"})


class PodMock(LateProof, base.MockGraph):
    pass


class PodQwen(LateProof, SharedGraph):
    async def _predict(self, state, record, detail):
        # A lab crash at a physical model boundary must actually exercise that
        # call. Do not let a prior cache hit, gate or advisory lock mask it.
        if self.store.job.get("fault"):
            return await base.Durable._predict(self, state, record, detail)
        return await super()._predict(state, record, detail)


def components():
    scope()
    if not re.fullmatch("[a-fA-F0-9]{64}", os.environ.get("FT37_KEY", "")):
        raise ValueError("missing or invalid cache signing key")
    return base.Components(
        mock_bus=DelayedDemo,
        qwen_bus=partial(LinkedModel, endpoint=model_endpoint()),
        mock_graph=PodMock,
        qwen_graph=PodQwen,
        saver=PodSaver,
    )


async def serve():
    await base.serve(components())


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--setup", action="store_true")
    if cli.parse_args().setup:
        base.on_selector(setup())
    else:
        asyncio.run(serve())
