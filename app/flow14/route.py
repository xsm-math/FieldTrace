"""Bounded joint intent routing and one optional, query-local retrieval pass.

Retrieval uses an immutable schema, stored aliases and the user text. It sees no
labels, project identifiers, sample order or previous evaluation outcomes.
A/B/C use lexical retrieval only. D can traverse the verified schema graph.
"""
from collections import defaultdict
from copy import copy
from functools import lru_cache
import heapq
import re

from bridge4.agent import note, phrase
from compress9.index import Query, canon
from flow11 import context
from flow13.query import ARMS, CAP, LIMIT, catalog, view


# These are syntax and search operators, not business entity synonyms.
_PHYSICAL = re.compile(r'(?<![a-zA-Z_0-9])[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+(?![a-zA-Z_0-9])')
_SCHEMA = re.compile(
    r'(?:哪|什么).{0,6}?(?:列(?!表|出)|字段|属性|标识符)|'
    r'(?:字段|列).{0,5}?(?:名叫|叫什么|是哪|怎么写)|从字段(?:看|判断)|'
    r'(?:存|存放|保存|记录|写|放)在?哪|从哪里(?:读|取)|(?:哪个|哪张)表的|'
    r'\b(?:which|what)\s+(?:column|field|attribute)\b', re.I)
_EXPLICIT = re.compile(
    r'跨表|多表|自连接|连表|连接条件|关联路径|关联等式|外键关系|'
    r'哪(?:两|几|些|对)列|列对|(?:如何|怎么|怎样)(?:关联|连|接)|'
    r'(?:经过|经由|通过)哪(?:些|几|张|个).{0,4}(?:表|实体|记录|关系)|'
    r'\b(?:join|joined|joins|foreign key|join path)\b', re.I)
_HOW = re.compile(r'怎么|怎样|如何|怎么做|何以|(?:要|需|应)用何种方式|\bhow\b', re.I)
_TRAVEL = re.compile(
    r'反查|回查|追查|追溯|查回|回到|还原|对应到|归属|所属|匹配|映射到|'
    r'取回|取出|取到|获得|拿到|挂到|补出|找到|找出|查到|查出|定位|列出|'
    r'经由|经过|通过|出发|沿着|沿用|连到|关联到|中间表|隶属|属于|'
    r'\b(?:trace|connect|link|through|via|traverse)\b', re.I)
_ORIGIN = re.compile(r'从|给定|有了|已知|根据|基于|对于|手头|只有|出发|由|一[个条项份笔种张次枚]|相应|对应|配对|所属|其|它|同一|\b(?:from|given)\b', re.I)
_ACTION = re.compile(r'查|找|取|拿|列|追|连|获|统计|盘点|关联|定位|补|核实|核对|判断|匹配|\b(?:get|find|list|fetch)\b', re.I)
_SPLIT = re.compile(
    r'[,，。？?！!：:;；、\n]+|(?:如何|怎么|怎样|经过|通过|经由|出发|'
    r'回查|反查|查出|查到|找到|取到|找出|列出|追到|获取|查询|'
    r'再查|再到|定位|还原|对应的|所属的?|关联到?|连接到?|以及|然后|分别)|'
    r'\b(?:from|to|via|join|through|then|and|where)\b', re.I)
_NEGATE = re.compile(r'排除|不含|不是|不要|不查|不包括|不经过|不从|过滤掉')


def intent(text, original, followup='', missing_column=False):
    """Route by compositional syntax shared across views, with explicit column veto."""
    direct = bool(_EXPLICIT.search(text))
    attr = bool(_SCHEMA.search(text))
    how = bool(_HOW.search(text))
    travel = bool(_TRAVEL.search(text))
    source = bool(_ORIGIN.search(text))
    action = bool(_ACTION.search(text))
    physical = bool(_PHYSICAL.search(text))
    if followup and (original == 'lookup' or physical):
        return 'lookup', 'clarified_lookup'
    if direct:
        return 'graph', 'explicit_join'
    if physical and missing_column and not (how and travel):
        return 'lookup', 'missing_identifier'
    if attr:
        return ('column' if original == 'graph' else original), 'attribute_owner'
    if original == 'graph':
        return original, 'existing_path_intent'
    if how and (travel or (source and action)):
        return 'graph', 'traversal_request'
    if source and travel and action and not physical:
        return 'graph', 'source_and_target'
    return original, 'no_traversal'


def _accelerate(index):
    """Avoid recompiling escaped literal patterns on every ranking/trimming step.

    Keep the same tie, overlap and negation policy as bridge4.Net.mentions.
    Both the regex list and the memoized query results belong to this index.
    """
    net = index.net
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

    rank = net.ranked

    @lru_cache(maxsize=128)
    def ranked(text, pool):
        return tuple(rank(text, pool))

    net.mentions = lambda text: list(mentions(text))
    net.ranked = lambda text, pool: list(ranked(text, tuple(sorted(pool))))


def _fragments(text):
    """Keep different spans of a cross-entity query. Never retry unchanged text."""
    segments = []
    for part in _SPLIT.split(text):
        term = part.strip(' 的了着从和到与')
        if len(term) < 2 or _NEGATE.search(term) or term == text.strip():
            continue
        if term not in segments:
            segments.append(term)
    return segments[:4] + segments[4:][-2:]


def _triggers(req, initial, original):
    why = []
    if req.kind != original:
        why.append('intent_conflict')
    supported = [k for k in initial if req.score[k] > 0]
    if len(supported) < 2:
        why.append('sparse_evidence')
    positive = [req.score[k] for k in req.lexical if req.score[k] > 0]
    if len(positive) > len(initial) and positive[len(initial)] >= .75 * positive[len(initial)-1]:
        why.append('competition')
    spans = {pos for k in supported for pos in req.evidence.get(k, {})}
    if any(any(pos not in spans for pos in grid) for grid in req.evidence.values()):
        why.append('uncovered_span')
    if len(supported) >= 2 and not set(req.evidence[supported[1]]).difference(req.evidence[supported[0]]):
        why.append('redundant_matches')
    return why


def _second(req, fragments):
    """Weighted reciprocal ranks across full text and nonredundant fragments."""
    prior = {k: i for i, k in enumerate(req.lexical)}
    votes = defaultdict(float)
    peak = max(req.score.values(), default=0)
    used = []
    for text in fragments:
        # A literal substring of a negation must not re-introduce excluded entities.
        start = req.question.find(text)
        if start < 0 or any(req.question[:start].endswith(term)
                            for term in ('排除', '不含', '不是', '不要', '不查', '不包括', '不从', '不经过')):
            continue
        part = Query(req.index, 'graph', text, text, req.pool)
        ranking = sorted((k for k, v in part.score.items() if v > 0),
                         key=lambda k: (-part.score[k], prior[k], k))
        if not ranking:
            continue
        used.append(text)
        top = part.score[ranking[0]]
        for i, key in enumerate(ranking[:LIMIT]):
            # Downweight partial span matches and generic, single-word clues.
            strength = part.score[key] / max(top, 1.)
            votes[key] += strength / (4 + i)
    if not votes:
        return req, used
    score = {k: req.score[k] + max(peak, 1.) * votes.get(k, 0.) for k in req.pool}
    mixed = {k: 1 / (4+i) + votes.get(k, 0.) for k, i in prior.items()}
    refined = Query(req.index, req.kind, req.question, req.query, req.pool)
    refined.legacy = req.legacy
    refined.evidence = req.evidence
    refined.score = score
    refined.lexical = sorted(req.pool, key=lambda k: (
        -score[k] - peak * mixed[k] - 9 / (3 + prior[k]), prior[k], k))
    return refined, used


def _shortest(req, source, targets):
    """Bounded search over indexed neighbors, cheaper through supported vertices."""
    peak = max(req.score.values(), default=0) or 1.
    frontier = [(0., (source,))]
    found = set()
    while frontier and len(found) < 256:
        cost, path = heapq.heappop(frontier)
        key = path[-1]
        if key in found:
            continue
        found.add(key)
        if key in targets:
            yield path
        if len(path) >= 6:
            continue
        for nxt in sorted(req.index.adj.get(key, ())):
            if nxt in found:
                continue
            degree = len(req.index.adj.get(nxt, ()))
            extra = 1 + min(degree, 40) / 100 - .45 * req.score[nxt] / peak
            heapq.heappush(frontier, (cost + extra, (*path, nxt)))


def _bridge(req, proposed, limit):
    """Preserve high confidence anchors even when the beam omitted a connector."""
    anchors = []
    coverage = set()
    for k in req.lexical[:LIMIT]:
        evidence = set(req.evidence.get(k, {}))
        if evidence - coverage:
            anchors.append(k)
            coverage.update(evidence)
            if len(anchors) == 4:
                break
    if len(anchors) < 2 or limit < 3:
        return proposed, []
    chosen = []
    # Recruit a missing bridge only if the initial subgraph can't connect the
    # two anchors. Never admit an invented edge or truncate a long path.
    for path in _shortest(req, anchors[0], set(anchors[1:])):
        if all(k in proposed for k in path):
            continue
        if len(path) > limit or len(path) > len(anchors) + 2:
            continue
        if len(set(path) - set(proposed)) > 2:
            continue
        chosen = list(path)
        break
    if not chosen:
        return proposed, []
    # Keep the primary evidence order for packing. Only spend the last
    # available slots on alternatives after the anchor path is preserved.
    keep = set(chosen)
    for key in proposed:
        if len(keep) == limit:
            break
        keep.add(key)
    merged = [k for k in proposed if k in keep]
    merged.extend(k for k in chosen if k not in merged)
    return merged, chosen


def _resolve(index, question, followup):
    req = index.ask(question, followup)
    previous = req.kind
    named = _PHYSICAL.findall(question)
    probe = index.svc.call('lookup', {'query': named[0]}) if len(named) == 1 else {}
    absent = probe.get('Status') == 'missing'
    selected, reason = intent(question, previous, followup, absent)
    column = None
    if selected == 'lookup' and selected != previous:
        if len(named) != 1 or probe.get('Status') not in ('ok', 'clarify', 'missing'):
            selected, reason = previous, 'ambiguous_identifier'
        else:
            column = named[0]
    if selected != previous:
        owners = tuple(sorted({f['Entity'] for f in probe.get('Fields', ())}))
        pools = {'column': index.pool, 'graph': index.graph, 'lookup': owners}
        text = question
        if selected == 'lookup' and len(owners) > 1 and followup:
            text += '\n用户澄清：' + followup
        req = Query(index, selected, question, text, pools[selected])
    return req, dict(original=previous, reason=reason, column=column, retry=False, triggers=[],
                     fragments=[], changed=False, added=[], removed=[], bridge=[])


def _answer(req, audit, arm, count, joins, packer, followup, retry=True):
    limit = min(LIMIT, len(req.pool))
    clarification = followup if req.question != req.query else ''
    if retry and req.kind == 'graph':
        first = req.select(limit, 'lexical')
        audit['triggers'] = _triggers(req, first, audit['original'])
        if audit['triggers'] and req.evidence:
            parts = _fragments(req.question)
            if parts:
                audit['retry'] = True
                req, used = _second(req, parts)
                audit['fragments'] = used
                revised = req.select(limit, 'lexical')
                audit.update(changed=first != revised,
                             added=[k for k in revised if k not in first],
                             removed=[k for k in first if k not in revised])
    for size in range(limit, -1, -1):
        picked = req.select(size, 'graph' if arm == 'D' else 'lexical')
        if req.kind == 'graph':
            if arm == 'D' and audit['retry']:
                picked, audit['bridge'] = _bridge(req, picked, size)
            out = packer(req, picked, joins, count)
        elif req.kind == audit['original']:
            out = context._fields(req, picked, count, clarification)
        elif req.kind == 'lookup':
            if len(req.pool) <= 1:
                out = dict(messages=[], selected=list(req.pool), relations=[], recursive=[], tokens=0)
            else:
                choices = {k:req.index.net.choices[k] for k in picked}
                out = context._request(req, dict(column=audit['column'], choices=choices,
                                                 clarification=clarification), count)
        else:
            columns = {k:req.index.net.columns[k] for k in picked}
            out = context._request(req, dict(columns=columns), count)
        if out is not None:
            assert len(out['selected']) <= limit and set(out['selected']) <= set(req.pool)
            assert 0 <= out['tokens'] <= CAP
            return dict(out, route=req.kind, limit=limit, audit=audit)
    raise ValueError('question exceeds first-turn budget')


def project(bundle, qs, words, arm, count, packer=None, *, retry=True, reroute=True):
    """Make the first model request after up to two local retrieval passes."""
    if arm not in ARMS or len(arm) != 1:
        raise ValueError('unknown arm')
    g = view(bundle['graph'], arm != 'A')
    joins = context._joins(g, bundle['extra'])
    idx = context._index(g, catalog(g, words if arm in 'CD' else {}), joins)
    _accelerate(idx)
    out = {}
    for q in qs:
        if set(q) != {'id', 'question', 'followup'} or q['id'] in out:
            raise ValueError('unexpected question shape or duplicate identifier')
        if reroute:
            req, audit = _resolve(idx, q['question'], q['followup'])
        else:
            req = idx.ask(q['question'], q['followup'])
            audit = dict(original=req.kind, reason='legacy', retry=False, bridge=[])
        out[q['id']] = _answer(req, audit, arm, count, joins,
                                packer or context._graph, q['followup'], retry)
    return out
