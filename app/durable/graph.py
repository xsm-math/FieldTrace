"""One JSONL stream per Go worker. No SQLite initialization and no queue ownership."""
import argparse
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
import json
import os
from pathlib import Path
import sys
import time
import traceback

from agent16.adapters import Bus
from agent16 import snapshots
from agent16.engine import EDGES, digest, elapsed, encode, unique
from agent16.ledger import Ledger
from workbench.business import BusinessRuntime, LocalBus
from workbench.planner import DemoRuntime, DemoBus
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from . import otel_graph as telemetry


class LostLease(RuntimeError):
    """The Go task owner changed or the owner's time window closed."""


class FencedSaver(AsyncPostgresSaver):
    """Use the official SQL, serde and lock. Every cursor is its own fenced transaction.

    Both aput and aput_writes in the pinned version use _cursor. Deliberately turn
    off pipeline mode to observe the row lock before issuing checkpoint writes.
    """
    def __init__(self, conn, job):
        super().__init__(conn)
        self.job = job

    @wraps(AsyncPostgresSaver.aget_tuple)
    async def aget_tuple(self, *args, **kwargs):
        with telemetry.span("checkpoint.get"):
            return await super().aget_tuple(*args, **kwargs)

    @wraps(AsyncPostgresSaver.aput)
    async def aput(self, *args, **kwargs):
        with telemetry.span("checkpoint.put"):
            return await super().aput(*args, **kwargs)

    # LangGraph inspects the signature before supplying the task_path argument.
    @wraps(AsyncPostgresSaver.aput_writes)
    async def aput_writes(self, *args, **kwargs):
        with telemetry.span("checkpoint.put_writes"):
            return await super().aput_writes(*args, **kwargs)

    async def assert_live(self, cur):
        j = self.job
        await cur.execute(
            """SELECT 1 FROM ft_tasks WHERE task_id=%s AND thread_id=%s
               AND worker_id=%s AND fence=%s AND status='running'
               AND lease_until>clock_timestamp() AND deadline>clock_timestamp()
               FOR UPDATE""",
            (j["task_id"], j["thread_id"], j["worker_id"], j["fence"]))
        if not await cur.fetchone():
            raise LostLease()

    @asynccontextmanager
    async def _cursor(self, *, pipeline=False):
        # The parent's per-connection lock must surround, not follow, BEGIN.
        async with super()._cursor(pipeline=False) as cur:
            async with cur.connection.transaction():
                await self.assert_live(cur)
                yield cur
                await self.assert_live(cur)

    def owner(self):
        return tuple(self.job[k] for k in ("task_id", "worker_id", "fence"))

    async def write_event(self, cur, kind, **detail):
        await cur.execute(
            """INSERT INTO ft_events(task_id,worker_id,fence,kind,detail)
               VALUES (%s,%s,%s,%s,%s)""", (*self.owner(), kind, Jsonb(detail)))

    async def event(self, kind, **detail):
        async with self._cursor() as cur:
            await self.write_event(cur, kind, **detail)

    async def pause(self, phase, call_id):
        if self.job["fence"] != 1 or self.job.get("fault") != phase:
            return
        # Publish the marker BEFORE blocking and never hold a lock while paused.
        await self.event("paused", phase=phase, node="plan", call_id=call_id)
        while True:
            await asyncio.sleep(.25)
            async with self._cursor():
                pass

    async def load_reply(self, uid):
        async with self._cursor() as cur:
            await cur.execute(
                "SELECT result FROM ft_receipts WHERE task_id=%s AND call_id=%s",
                (self.job["task_id"], uid))
            row = await cur.fetchone()
            if row:
                await self.write_event(cur, "receipt_reused", call_id=uid, node="plan")
                return row["result"]

    async def commit_reply(self, uid, result):
        async with self._cursor() as cur:
            await cur.execute(
                """INSERT INTO ft_receipts(task_id,worker_id,fence,call_id,result)
                   VALUES (%s,%s,%s,%s,%s)""", (*self.owner(), uid, Jsonb(result)))
            await self.write_event(cur, "receipt_committed", call_id=uid, node="plan")


def logical_call(state, record):
    # No attempt or worker in this key. Replays must reuse the exact prompt.
    request = record.get("planning", record["messages"]) if state["mode"] == "qwen" else record["messages"]
    return digest([state["thread_id"], state["mode"], len(state["turns"]), request])


class Durable:
    """Replace only the persistence and model boundaries of the workbench."""
    def handler(self, name):
        handle = super().handler(name)

        async def observed(state):
            with telemetry.span("node."+name) as outcome:
                result = await handle(state)
                row = result["trace"][-1]
                success = "error" not in row["detail"]
                if not success:
                    outcome.update(success=False, **{"error.type": "ValidationError"})
                # The node has returned, but LangGraph may still have to write
                # its checkpoint. A replay can legitimately repeat this event.
                await self.store.event("node_completed", node=name, step=row["step"],
                                       ms=row["ms"], success=success)
                return result
        return observed

    async def _predict(self, s, record, detail):
        uid = logical_call(s, record)
        call = dict(id=uid, tool="model", args=dict(turn=len(s["turns"]),
                    digest=digest(record["messages"])), ok=False, attempt=self.store.job["fence"])
        start = time.perf_counter()
        try:
            result = await self.store.load_reply(uid)
            if result is None:
                await self.store.pause("before", uid)
                await self.store.event("model_start", call_id=uid, node="plan", mode=self.mode)
                with telemetry.span("model.predict", call_id=uid) as usage:
                    result = await self.bus.predict(record, False)
                    usage.update(tokens=result["prompt"]+result["completion"],
                                 input_tokens=result["prompt"], output_tokens=result["completion"])
                await self.store.event("model_return", call_id=uid, node="plan",
                                       mode=self.mode, prompt=result["prompt"],
                                       completion=result["completion"],
                                       tokens=result["prompt"]+result["completion"],
                                       ms=elapsed(start))
                await self.store.pause("uncertain", uid)
                await self.store.commit_reply(uid, result)
                await self.store.pause("committed", uid)
            else:
                with telemetry.span("receipt.reused", call_id=uid, tokens=0, reused=True):
                    s["reuse"] += 1
                    call["receipt"] = True
            call.update(ok=True, **result)
            return result
        finally:
            s["calls"].append(dict(call, ms=elapsed(start)))
            detail["call_id"] = uid

    async def execute(self, store):
        self.store = store
        job = store.job
        graph = StateGraph(dict)
        graph.add_edge(START, "intent")
        for name, dest in EDGES.items():
            graph.add_node(name, self.handler(name))
            if dest:
                graph.add_conditional_edges(name, lambda s: s["next"],
                                            {k: k for k in [*dest, "answer"]})
            else:
                graph.add_edge(name, END)
        app = graph.compile(checkpointer=store)
        cfg = dict(configurable=dict(thread_id=job["thread_id"]), recursion_limit=24)
        original = {k: job[k] for k in ("task_id", "repo", "question", "followup",
                                        "budget", "thread_id", "mode")}
        start = time.perf_counter()
        snap = await app.aget_state(cfg)
        if snap.values and any(snap.values.get(k) != v for k, v in original.items()):
            raise RuntimeError("checkpoint identity mismatch")
        resume = dict(checkpoint_id=(snap.config or {}).get("configurable", {}).get("checkpoint_id"),
                      next=list(snap.next), completed_nodes=[s["node"] for s in
                      (snap.values or {}).get("trace", [])])
        await store.event("graph_resume", **resume)
        initial = dict(original, deadline_ms=job["deadline_ms"], arm=self.arm, next="intent",
                       turns=[], calls=[], trace=[], tokens=0, prompt_tokens=0, completion_tokens=0,
                       reserved=0, status="refused", reason="no_verified_evidence",
                       answer={}, evidence=[], reuse=0)
        if snap.values and not snap.next:
            state = snap.values
        else:
            state = await app.ainvoke(None if snap.next else initial, config=cfg, durability="sync")
        return dict(state, elapsed_ms=elapsed(start), graph_resume=resume)


class MockGraph(Durable, Ledger, DemoRuntime):
    pass


class QwenGraph(Durable, Ledger, BusinessRuntime):
    pass


@dataclass(frozen=True, slots=True)
class Components:
    """Factories scoped to one JSONL server. Requests can select a mode only."""
    mock_bus: Callable[[str], Bus] = DemoBus
    qwen_bus: Callable[[str], Bus] = LocalBus
    mock_graph: type[MockGraph] = MockGraph
    qwen_graph: type[QwenGraph] = QwenGraph
    saver: type[FencedSaver] = FencedSaver

    def select(self, mode):
        if mode == "mock":
            return self.mock_bus, self.mock_graph
        if mode == "qwen":
            return self.qwen_bus, self.qwen_graph
        raise ValueError("unsupported mode")


class Transport:
    """Use the MCP subprocess loop from the database's selector loop."""
    def __init__(self, bus):
        self.loop = asyncio.get_running_loop()
        self.bus = bus

    async def tool(self, *args):
        # Every physical read-only attempt gets a span, including retries.
        labels = dict(tool=args[1], call_id=args[3]) if len(args) == 5 else {}
        with telemetry.span("mcp.tool", **labels):
            task = asyncio.run_coroutine_threadsafe(self.bus.tool(*args), self.loop)
            return await asyncio.wrap_future(task)

    async def predict(self, *args):
        task = asyncio.run_coroutine_threadsafe(self.bus.predict(*args), self.loop)
        return await asyncio.wrap_future(task)


async def run_graph(job, bus, components):
    with telemetry.attempt(job):
        _, graph = components.select(job["mode"])
        runtime = graph(base=Path("."), mode=job["mode"], arm="C", bus=bus)
        async with asyncio.timeout(job["deadline_ms"]/1000-time.time()):
            async with await AsyncConnection.connect(os.environ["FT_DATABASE_URL"],
                    autocommit=True, prepare_threshold=0, row_factory=dict_row, connect_timeout=5) as conn:
                version = job.get("index_version", "builtin-v1")
                if version == "builtin-v1":
                    return await runtime.execute(components.saver(conn, job))
                # Do not look up the active pointer again. The versioned key is
                # part of checkpoint identity, every retrieval LRU and the vote.
                key = job["repo"] + "@" + version
                snapshots.version(key)
                async with conn.cursor() as cursor:
                    await cursor.execute("SELECT payload FROM ft_snapshots WHERE repo=%s AND version=%s",
                                         (job["repo"], version))
                    row = await cursor.fetchone()
                if not row:
                    raise ValueError("missing pinned index")
                with snapshots.mounted(key, row["payload"]):
                    result = await runtime.execute(components.saver(conn, dict(job, repo=key)))
                    return dict(result, repo=job["repo"], index_version=version)


async def setup():
    async with AsyncPostgresSaver.from_conn_string(os.environ["FT_DATABASE_URL"]) as saver:
        await saver.setup()


def on_selector(coro):
    # Psycopg async needs a selector. Windows stdio MCP needs a proactor.
    return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)


def error_code(exc):
    if isinstance(exc, BaseExceptionGroup):
        return error_code(exc.exceptions[0])
    return type(exc).__name__


async def serve(components=Components()):
    buses = {}
    async with AsyncExitStack() as stack:
        print(encode({"ready": True}), flush=True)
        while line := await asyncio.to_thread(sys.stdin.buffer.readline):
            try:
                job = json.loads(line, object_pairs_hook=unique)
                mode = job["mode"]
                # Imported versions get a bounded, attempt-scoped stdio client;
                # no database credentials or repository mount reach the child.
                if job.get("index_version", "builtin-v1") != "builtin-v1":
                    factory, _ = components.select(mode)
                    async with factory(mode) as transport:
                        result = await asyncio.to_thread(on_selector, run_graph(job, Transport(transport), components))
                else:
                    if mode not in buses:
                        factory, _ = components.select(mode)
                        transport = factory(mode)
                        buses[mode] = Transport(await stack.enter_async_context(transport))
                    result = await asyncio.to_thread(on_selector, run_graph(job, buses[mode], components))
                reply = encode(dict(ok=True, result=result))
            except Exception as exc:
                # Never expose DSNs, prompts, raw model responses or SQL parameters.
                sites = [f"{Path(f.filename).name}:{f.lineno}"
                         for f in traceback.extract_tb(exc.__traceback__)[-6:]]
                print(error_code(exc), *sites, file=sys.stderr, flush=True)
                reply = encode(dict(ok=False, error=error_code(exc)))
            print(reply, flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--setup", action="store_true", help="run once before starting workers")
    if cli.parse_args().setup:
        on_selector(setup())
    else:
        asyncio.run(serve())
