"""Runtime subset of FieldTrace flow14.constraints."""
import re
from retrieval.context import _proofs
_LATEST = re.compile(r'(?:最新|最新发布|当前发布|当前生效|最新生效|当前)(?:的)?(?:版本|发布版|发布版本|修订版|线上版)|\b(?:current|latest)\s+(?:published\s+)?(?:version|revision|release)\b', re.I)
_HISTORY = re.compile(r'历史|任意版本|所有版本|各版本|不限版本|(?:不限定|不限制|不只|不限|不要求|排除)(?:为|是)?最新|(?:historical|all versions|any version|not the latest)', re.I)

def selector(graph, extra):
    """Compile by variant once per index, preserving original proof offsets."""
    def tag(e):
        return graph['Links'][e.position].get('Variant') if e.source=='Links' else None
    proofs=tuple(_proofs(graph,extra))
    def project(ignore):
        accepted = [e for e in proofs if tag(e)!=ignore]
        protected = {frozenset(row.partition(' if ')[0].split('='))
                     for e in accepted for row in e.rows if ' if ' in row}
        return tuple(e for e in accepted if ' if ' in e.rows[0] or
                     frozenset(e.rows[0].split('=')) not in protected)
    standard=project('latest')
    current=project('identity') if any(tag(e) for e in proofs) else standard
    def select(question=''):
        return current if _LATEST.search(question) and not _HISTORY.search(question) else standard
    return select

def joins(graph, extra, question=''):
    """Drop only mutually exclusive variants. Keep evidence offsets unchanged."""
    return selector(graph,extra)(question)
