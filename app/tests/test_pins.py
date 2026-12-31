"""Use an unrelated synthetic schema to exercise version and role boundaries."""
import unittest
from hashlib import sha256
from agent16 import snapshots
from workbench.path19 import order_paths
from durable import policy


class VersionedIndexTests(unittest.TestCase):
    def test_cross_version_key_and_integrity(self):
        one = "shop@" + sha256(b"first").hexdigest()
        two = "shop@" + sha256(b"second").hexdigest()
        snapshots.check(one, b"first")
        self.assertNotEqual(policy.revision(one), policy.revision(two))
        for bad in [two, "../" + one, "shop@abc", one + "/more"]:
            with self.assertRaises(ValueError):
                snapshots.check(bad, b"first")

    def test_shared_prefix_with_competing_predicates(self):
        names = ["Order", "Client", "Contract", "Ledger"]
        record = {"selected": names, "audit": {}, "planner_version": "bridges-v2",
                  "sources": [["Links", i, 1] for i in range(5)]}
        body = {"question": "从 Order 怎么查到 Ledger？", "entities": dict(zip(names, names)),
                "relations": ["Order.client_id=Client.id", "Ledger.creator=Client.id",
                              "Ledger.editor=Client.id", "Contract.client_id=Client.id",
                              "Contract.ledger=Ledger.id"]}
        paths, _, _ = order_paths(record, body)
        self.assertEqual(paths[0], tuple(names))
        self.assertIn(("Order","Client","Ledger"), paths)
        # A multi-column conjunction isn't a parallel path.
        record["sources"] = [["Links", i, n] for i, n in enumerate([1,2,1,1])]
        paths, _, _ = order_paths(record, body)
        self.assertEqual(paths[0], ("Order","Client","Ledger"))
        legacy = order_paths(dict(record, planner_version="v19"), body)
        self.assertEqual(paths, legacy[0])
        self.assertFalse(order_paths(record, body)[2]["protected_last_hop"])
