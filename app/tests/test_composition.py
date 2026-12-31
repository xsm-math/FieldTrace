"""Worker factories, per-attempt progress and durable reply identity."""
import os
from pathlib import Path
import secrets
import unittest
from unittest.mock import AsyncMock, patch

from agent16 import adapters
from durable import entry, graph
from retrieval.compact import tokenizer
from retrieval.sources import archive


class CompositionTests(unittest.IsolatedAsyncioTestCase):
    def test_profiles_leave_no_global_overrides(self):
        baseline = graph.Components()
        with patch.dict(os.environ, {"FT37_KEY": secrets.token_hex(32),
                                     "FT38_MODEL_URL": "http://ft38-model:18376/v1"}):
            pod = entry.components()
        self.assertEqual(graph.Components(), baseline)
        self.assertIs(graph.MockGraph, baseline.mock_graph)
        self.assertIs(graph.QwenGraph, baseline.qwen_graph)
        self.assertIs(graph.FencedSaver, baseline.saver)
        self.assertIs(graph.LocalBus, baseline.qwen_bus)
        self.assertIs(graph.DemoBus, baseline.mock_bus)
        self.assertIs(pod.saver, entry.PodSaver)
        self.assertEqual(pod.select("mock"), (entry.DelayedDemo, entry.PodMock))
        self.assertIs(pod.select("qwen")[1], entry.PodQwen)
        self.assertEqual(pod.qwen_bus("qwen").endpoint, "http://ft38-model:18376/v1")
        self.assertEqual(baseline.qwen_bus("qwen").endpoint, "http://127.0.0.1:18376/v1")
        with self.assertRaises(ValueError):
            pod.select("other")
        with self.assertRaises(ValueError):
            adapters.Bus("qwen", endpoint="http://example.invalid/v1")
        with patch.dict(os.environ, {"FT37_KEY": ""}), self.assertRaises(ValueError):
            entry.components()

    async def test_node_events_keep_only_timing_and_status(self):
        class Probe(graph.MockGraph):
            async def _intent(self, state, detail):
                detail["input"] = state["question"]
                if state["refuse"]:
                    raise ValueError("rejected")
                return "answer"

        for refuse in (False, True):
            runtime = Probe(Path("."))
            runtime.store = AsyncMock()
            result = await runtime.handler("intent")(
                dict(calls=[], turns=[], trace=[], question="sensitive", refuse=refuse)
            )
            runtime.store.event.assert_awaited_once_with(
                "node_completed", node="intent", step=1, ms=result["trace"][0]["ms"],
                success=not refuse,
            )

    def test_logical_call_survives_takeover_only_for_same_plan(self):
        state = dict(thread_id="t", mode="qwen", turns=[{}], worker_id="a", fence=1)
        record = dict(messages=[], planning={"choices": {"A": "left", "B": "right"}})
        uid = graph.logical_call(state, record)
        state.update(worker_id="b", fence=2)
        self.assertEqual(graph.logical_call(state, record), uid)
        record["planning"]["choices"]["A"] = "other"
        self.assertNotEqual(graph.logical_call(state, record), uid)

    def test_catalog_and_tokenizer_root_preserved(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(archive.ROOT, root)
        self.assertEqual(tokenizer.ASSETS, root / ".data" / "c9-tok")
