"""Regression checks for indexed ranking, planning budgets and trusted evidence."""
from pathlib import Path
import secrets
import unittest
from unittest.mock import AsyncMock

from agent16.adapters import LIMIT
from agent16.engine import Runtime
from agent16.tools import validate_args
from durable import gate, policy
from retrieval.catalog.query import catalog
from retrieval.compact.index import Index
from retrieval.compact.select import project


class GuardTests(unittest.IsolatedAsyncioTestCase):
    def test_scoring_and_views_preserve_uncached_rank(self):
        schema = dict(Models=[
            dict(Key=k, Name=k, Table=k.lower(), Package="entity",
                 Fields=[dict(Entity=k, Field="ID", Column="id", Type="int", Primary=True)])
            for k in ("Account", "Grant", "AccountGrant")
        ], Links=[], Conditional=[])
        idx = Index(schema, catalog(schema, {"Grant": ["role"], "Account": ["member"]}))
        net = idx.net
        queries = ("member to Grant", "AccountGrant", "排除Account 查role", "unknown")
        expected = {q: (net.mentions(q), net.ranked(q, idx.pool)) for q in queries}
        net.prepare_search()
        scoped = project(net, ["Account"])
        for q, (mentions, order) in expected.items():
            with self.subTest(question=q):
                self.assertEqual(net.mentions(q), mentions)
                self.assertEqual(net.ranked(q, idx.pool), order)
                scoped.ranked(q, idx.pool).clear()
                self.assertEqual(scoped.ranked(q, idx.pool), ["Account"])
                self.assertEqual(net.ranked(q, idx.pool), order)
        for candidate in (net, scoped):
            self.assertTrue({"ranked", "mentions"}.isdisjoint(vars(candidate)))

    def test_mcp_validates_types_and_rejects_contradictory_paths(self):
        for name, args in [
            ("source", {"sites": [{"File": "entity.go", "Line": True}]}),
            ("source", {"sites": [{"File": "entity.go", "Line": 0}]}),
            ("path", dict(entity="A", target="B", direct=True, via="C")),
            ("path", dict(entity="A", target="B", reverse=True)),
            ("lookup", dict(query="key", scope="everything")),
            ("execute", {}),
        ]:
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                validate_args(name, args)
        self.assertTrue(validate_args("path", dict(entity="A", target="B", via="C")))

    async def test_budget_reserved_before_call_and_verified_after(self):
        class Metered(Runtime):
            _predict = AsyncMock(return_value=dict(prompt=512, completion=LIMIT + 1))

        runtime = Metered(Path("."))
        state = dict(turns=[dict(tokens=512, messages=[{}])], budget=512 + LIMIT,
                     prompt_tokens=0, completion_tokens=0, reserved=1)
        with self.assertRaisesRegex(ValueError, "insufficient_budget"):
            await runtime._plan(state, {})
        runtime._predict.assert_not_awaited()
        state["reserved"] = 0
        with self.assertRaisesRegex(ValueError, "budget_overrun"):
            await runtime._plan(state, {})
        runtime._predict.assert_awaited_once()

    def test_vote_requires_signed_success_and_registered_choice(self):
        record = dict(route="lookup", messages=[dict(content='{"choices":{"Owner":[]}}')],
                      planning={"choices": {"A": {"entity": "Owner"}}})
        key = secrets.token_hex(32)
        signing = secrets.token_bytes(32)
        row = dict(status="succeeded", outcome="answer", source_task="t", letter="A",
                   in_tokens=324, out_tokens=13, expiry=1024)
        row["signature"] = policy.sign(signing, key, "t", "A", 324, 13, 1024)
        vote = policy.load_vote(signing, key, row, record)
        self.assertEqual((vote["planner"], vote["prompt"]), ("reused_vote", 0))
        for changed in (dict(letter="B"), dict(outcome="refused"), dict(status="failed"),
                        dict(expiry=2048), dict(in_tokens=325)):
            self.assertIsNone(policy.load_vote(signing, key, {**row, **changed}, record))
        self.assertIsNone(policy.load_vote(signing, key, row, {**record, "planning": {"choices": {}}}))
        with self.assertRaises(ValueError):
            gate.reply(record, "?")
