"""One bounded cache per schema index, shared by read-only projections."""
from collections import defaultdict
from dataclasses import dataclass
from collections.abc import Callable
from functools import lru_cache
import re

from retrieval.network.bridge import note, phrase
from retrieval.joins.classify import Network


@dataclass(frozen=True, slots=True)
class _Search:
    mentions: Callable
    ranked: Callable


def _prepare(net, rank):
    # Compile literals once. Each cache contains only tuples so callers may
    # safely trim, reorder or discard the lists returned by IndexedNetwork.
    patterns = []
    for k, terms in net.words4.items():
        model = net.models[k]
        primary = {model['Name'], phrase(note(model))}
        for term in terms:
            if len(term) >= 2:
                patterns.append((re.compile(re.escape(term), re.I), k, term in primary))

    @lru_cache(maxsize=128)
    def mentions(text):
        spans = defaultdict(set)
        for regex, key, priority in patterns:
            for m in regex.finditer(text):
                if not text[:m.start()].endswith(('非', '不是', '排除')):
                    spans[m.start()-m.end(), -int(priority), m.start(), m.end()].add(key)
        chosen = []
        for (_, _, i, j), keys in sorted(spans.items()):
            if len(keys) == 1 and not any(a < j and i < b for a, b, _ in chosen):
                chosen.append((i, j, next(iter(keys))))
        return tuple(dict.fromkeys(k for _, _, k in sorted(chosen)))

    @lru_cache(maxsize=128)
    def ranked(text, pool):
        return tuple(rank(text, pool))

    return _Search(mentions, ranked)


class IndexedNetwork(Network):
    _search = None
    visible = None

    def prepare_search(self):
        if self._search is None:
            self._search = _prepare(self, super().ranked)

    def mentions(self, text):
        if self._search is None:
            return super().mentions(text)
        return list(self._search.mentions(text))

    def ranked(self, text, pool):
        if self._search is None:
            order = super().ranked(text, pool)
        else:
            order = self._search.ranked(text, tuple(sorted(pool)))
        if self.visible is None:
            return list(order)
        return [item for item in order if item in self.visible]
