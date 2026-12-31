"""C-only retrieval gate. The original Flow15 message is never modified.

Assess structural support using serialized groups and indexed coordinates.
Actual line contents are checked later by the read-only source tool. Retries
are additional model turns, never replacements for prior observations.
"""
from collections import defaultdict, deque
from itertools import pairwise
import json
import math
from pathlib import PurePosixPath
from types import SimpleNamespace

from retrieval import context
from retrieval.planning.constraints import joins

LIMIT = 8
MAX_INPUT = 512
MIN_INPUT = 32
MAX_SEARCH = 256
MAX_HOPS = 5
NEAR_TIE = .15


def _site(loc):
    if not isinstance(loc, dict):
        return False
    name, line = loc.get('File'), loc.get('Line')
    if not isinstance(name, str) or not name or ':' in name or '\\' in name:
        return False
    p = PurePosixPath(name)
    return bool(p.parts and not p.is_absolute() and '..' not in p.parts
                and type(line) is int and line > 0)


def _pair(a, b):
    return tuple(sorted((a, b)))


def _traceable(bundle, proof):
    edges = bundle['extra'] if proof.source == 'extra' else bundle['graph'][proof.source]
    edge = edges[proof.position]
    if not _site(edge.get('Evidence')):
        return False
    for atom in [edge, *(edge.get('And') or [])]:
        if not all(_site(atom.get(side)) for side in ('From', 'To')):
            return False
        if atom.get('When') and not _site(atom['When'].get('Field')):
            return False
    return True


def _printed(record, allowed, question):
    """No partial conjunctions, missing guards, or detached provenance IDs."""
    if not record.get('messages'):
        return [], 0, False
    body = json.loads(record['messages'][-1]['content'])
    rows = body.get('relations') or []
    if (body.get('question') != question or list(body.get('entities', ())) != record['selected']
            or rows != record.get('relations', [])):
        raise ValueError('graph payload is inconsistent with its receipt')
    displayed, lost, cursor = [], 0, 0
    for pointer in record.get('sources', ()):
        if (not isinstance(pointer, (tuple, list)) or len(pointer) != 3
                or not isinstance(pointer[0], str) or type(pointer[1]) is not int
                or type(pointer[2]) is not int or pointer[2] <= 0):
            raise ValueError('invalid proof reference')
        ch, pos, n = pointer
        e = allowed.get((ch, pos))
        if (not e or list(e.rows) != rows[cursor:cursor+n] or len(e.rows) != n
                or {e.left, e.right} - set(record['selected'])):
            lost += 1
        else:
            displayed.append(e)
        cursor += n
    return displayed, lost + int(cursor != len(rows)), bool(body.get('partial'))


def _scores(record):
    evidence = record.get('audit', {}).get('evidence', {})
    return {k: float(row['score']) for k, row in evidence.items()
            if type(row.get('score')) in (float, int)
            and math.isfinite(row['score']) and row['score'] > 0}


def _margin(record):
    """Relative gap for competing entities, excluding distinct named endpoints."""
    evidence = record.get('audit', {}).get('evidence', {})
    scores = _scores(record)
    ranked = sorted(scores, key=lambda k: (-scores[k], k))
    if not ranked:
        return 0.
    leader = ranked[0]
    def terms(k):
        return {x[0] for x in evidence[k].get('terms', []) if x}
    top = terms(leader)
    rival = next((k for k in ranked[1:] if not top or not terms(k) or top & terms(k)), None)
    return round(1. - scores.get(rival, 0.) / scores[leader], 6)


def _tables(plan, record):
    """Untrusted model output cannot become an arbitrary retrieval seed."""
    if plan is None:
        return []
    if not isinstance(plan, dict) or set(plan) != {'tables'}:
        return None
    path = plan['tables']
    if not isinstance(path, list) or not 2 <= len(path) <= LIMIT:
        return None
    if any(type(k) is not str or k not in record['selected'] for k in path):
        return None
    if any(k in path[:i] and path[i-1] != k for i, k in enumerate(path)):
        return None
    return list(path)


def _index(bundle, record, question):
    valid = {(p.source, p.position):p for p in joins(bundle['graph'], bundle['extra'], question)
             if _traceable(bundle, p)}
    seen, lost, partial = _printed(record, valid, question)
    network = defaultdict(dict)
    present = defaultdict(list)
    for proof in seen:
        present[_pair(proof.left, proof.right)].append(proof)
    # Preserve every distinct compatible role. Never let iteration order pick
    # a single column or branch on a previously unobserved hop.
    for p in [*seen, *valid.values()]:
        for a, b in ((p.left,p.right),(p.right,p.left)):
            network[a].setdefault(b, {}).setdefault((p.rows,p.role), p)
    return network, present, lost, partial


def _goals(record, path):
    audit = record.get('audit', {})
    preferred = audit.get('anchors', []) or audit.get('lead', [])
    anchors = list(dict.fromkeys(k for k in preferred if k in record['selected']))[:4]
    return path or anchors[:2], anchors


def assess(bundle, record, question, plan=None, remaining=0, attempt=0, *, max_output=128):
    """Decide if one additional bounded retrieval would have a structural goal."""
    margin = _margin(record)
    out = dict(margin=margin, low_margin=margin < NEAR_TIE, complete=False,
               missing_hops=[], missing_sources=0, missing_anchors=[],
               partial=False, remaining=remaining, attempt=attempt)
    def decide(reason, yes=False):
        return dict(out, reason=reason, expand=yes, blocked=not yes)
    if record.get('route') != 'graph':
        # Missing/ambiguous columns are handled by lookup/clarification, never
        # by graph expansion on an invented entity.
        kind = 'field' if record.get('route') == 'column' else 'entity'
        if isinstance(plan, dict) and set(plan) == {kind} and type(plan[kind]) is str:
            key, _, column = plan[kind].rpartition('.') if kind == 'field' else (plan[kind], '', '')
            out['complete'] = key in record.get('selected', []) and any(
                m['Key'] == key and any(_site(f) and (kind != 'field' or f['Column'] == column)
                                        for f in m['Fields']) for m in bundle['graph']['Models'])
        return decide('field_or_clarification')
    path = _tables(plan, record)
    if path is None:
        return decide('invalid_or_outside_plan')
    _, present, lost, partial = _index(bundle, record, question)
    goals, anchors = _goals(record, path)
    gap = [[a,b] for a,b in pairwise(goals) if _pair(a,b) not in present]
    excluded = [k for k in anchors if k not in goals]
    out.update(complete=len(goals)>=2 and not gap, missing_sources=lost, partial=partial,
               missing_hops=gap, missing_anchors=excluded)
    if attempt or record.get('audit', {}).get('agent16_pass'):
        return decide('attempt_limit')
    if (type(remaining) is not int or type(max_output) is not int or max_output < 1
            or remaining < max_output + MIN_INPUT):
        return decide('insufficient_budget')
    if len(goals)<2:
        return decide('insufficient_endpoints')
    if lost and gap:
        return decide('source_gap', True)
    if gap:
        return decide('missing_visible_hop', True)
    if excluded and (partial or out['low_margin']):
        return decide('competing_anchor', True)
    return decide('supported_plan')


def _walk(network, a, b, scores, avoid):
    """Shortest supported route in either direction. Keep SQL equalities intact."""
    if b in network[a]:
        return [a, b]
    if a == b:
        return None
    frontier = deque([[a]])
    visited = {a}
    while frontier and len(visited) <= MAX_SEARCH:
        path = frontier.popleft()
        if len(path)-1 >= MAX_HOPS:
            continue
        for nxt in sorted(network[path[-1]], key=lambda k:(-scores.get(k,0.), k)):
            if nxt == b:
                return path + [nxt]
            if nxt not in visited and nxt not in avoid:
                if len(visited) >= MAX_SEARCH:
                    return None
                visited.add(nxt)
                frontier.append(path+[nxt])
    return None


def _proposals(network, present, path, excluded, scores):
    # First repair every broken adjacency of the model's path. Do not emit a
    # plausible partial path if even one requested segment is impossible.
    sequence=[path[0]]
    for a,b in pairwise(path):
        route = _walk(network, a, b, scores, set(path) | set(sequence))
        if not route:
            return
        sequence.extend(route[1:])
    if len(sequence)>LIMIT:
        return
    if any(_pair(a,b) not in present for a,b in pairwise(sequence)):
        yield sequence
        return
    # Competing anchors may be attached to an endpoint, but a merely
    # different permutation of the same printed predicates buys no evidence.
    for anchor in excluded:
        for target in (sequence[0], sequence[-1]):
            route = _walk(network, anchor, target, scores, set(sequence))
            if not route:
                continue
            choice = (route[:-1]+sequence if target==sequence[0]
                      else sequence+route[-2::-1])
            if len(choice)<=LIMIT and any(_pair(a,b) not in present for a,b in pairwise(choice)):
                yield choice


def expand(bundle, record, question, words, count, plan=None, *, remaining=None, max_output=128):
    """Produce one additional path view, or None if it cannot be justified.

    The caller retains the first record unchanged. Only this second view is
    serialized here. Every already proven hop of the proposed route remains
    visible, including multiple guarded alternatives. No top-k re-ranking can
    remove a first-turn observation from the cumulative evidence ledger.
    """
    budget = MAX_INPUT + max_output if remaining is None else remaining
    gate = assess(bundle,record,question,plan,remaining=budget,max_output=max_output)
    if not gate['expand']:
        return None
    path,_ = _goals(record,_tables(plan,record))
    network,present,_,_ = _index(bundle,record,question)
    scores = _scores(record)
    names = {m['Key']:(words.get(m['Key']) or [m['Name']])[0] for m in bundle['graph']['Models']}
    req = SimpleNamespace(kind='graph', question=question,
                          index=SimpleNamespace(net=SimpleNamespace(names=names)))
    visible = {row for proofs in present.values() for proof in proofs for row in proof.rows}
    for seq in _proposals(network,present,path,gate['missing_anchors'],scores):
        entities = list(dict.fromkeys(seq))
        required = {}
        for a,b in pairwise(seq):
            # Do not silently swap between competing roles on an old hop.
            for proof in present.get(_pair(a,b)) or network[a][b].values():
                required[proof.source,proof.position]=proof
        added = sorted({row for p in required.values() for row in p.rows} - visible)
        if not added:
            continue
        cap = min(MAX_INPUT,budget-max_output)
        def bounded(messages):
            tokens=count(messages)
            return tokens if tokens<=cap else MAX_INPUT+1
        out=context._graph(req,entities,tuple(required.values()),bounded)
        if not out or {(ch,i) for ch,i,n in out['sources']} != set(required):
            continue
        if not 0<out['tokens']<=cap or len(out['selected'])>LIMIT:
            continue
        audit=dict(agent16_pass=1, reason=gate['reason'], lead=seq,
                   candidate_margin=gate['margin'], added_relations=added,
                   original_sources=len(record.get('sources',[])),
                   added=[k for k in entities if k not in record['selected']])
        return dict(out,route='graph',limit=LIMIT,audit=audit)
    return None
