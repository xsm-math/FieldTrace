"""Compare first-turn requests with release cdf05e2 in the hydrated worker.

These are developer-written smoke inputs, not evaluation labels. The digest
covers the whole projection including candidate order, messages, token counts
and retrieval audit. No model call, reference answer or upstream source here.
"""
import unittest

from agent16.tools import _pinned
from retrieval.catalog.vocab import digest
from retrieval.hybrid.project import project
from retrieval.planning.run import Tokenizer, catalogs


EXPECTED = {
    "night": "7a9ecfbf5c91feed58046ec25216fe7916ea8caef05ea0415db24bd9d2e98ce3",
    "coze": "ffed412712167d08087e14cb1c2be56e4ecf9f32e8cdbe59e55d04c89d7a82ed",
    "lake": "96668fb5a2f7aaf94b2fc1e22d775e99e53941f3f38896d977de81c396fe01a8",
}


def prompts(repo, bundle):
    edge = next(e for e in bundle["graph"]["Links"]
                if e["From"]["Entity"] != e["To"]["Entity"])
    a, b, field = edge["From"]["Entity"], edge["To"]["Entity"], edge["From"]["Column"]
    texts = [
        f"从 {a} 怎么关联到 {b}？",
        f"哪个表的字段叫 {field}？",
        field,
        f"从 {b} 反查 {a} 如何连表？",
        f"{a} 保存创建时间的字段是什么？",
        f"{b} 的名称保存在哪一列？",
    ]
    if repo == "night":
        texts.extend([
            "只知道用户的 UserToken，怎么查出他所属的 UserGroup？",
            "从用户令牌 UserToken 通过用户 User、用户组成员 UserGroupMember 到用户组 UserGroup，如何连表？",
        ])
    return [dict(id=str(i), question=text, followup="") for i, text in enumerate(texts)]


class ProjectionTests(unittest.TestCase):
    def test_first_turn_matches_published_release(self):
        count = Tokenizer().count
        words = catalogs()
        for repo, expected in EXPECTED.items():
            with self.subTest(repo=repo):
                bundle = _pinned(repo)
                queries = prompts(repo, bundle)
                records = project(bundle, queries, words[repo], "D", count)
                self.assertEqual(set(records), {q["id"] for q in queries})
                self.assertEqual({r["route"] for r in records.values()}, {"column", "lookup", "graph"})
                self.assertEqual(digest(records), expected)
