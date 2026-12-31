"""Runtime subset of FieldTrace agent16.prepared."""
import asyncio
from functools import lru_cache
import json
import math
import threading
import time
from flow11 import context
from flow13.deploy import public
from flow14 import route, planner
from flow15.project import _graph, Lexicon, affinity
from .engine import Runtime, resources, tokenizer, digest, elapsed

class Prepared:
    def __init__(self, slug):
        bundle,words,_,self.idx = resources(slug)
        raw = public(bundle)
        g = raw['graph']
        self.joins = context._joins(g,raw['extra'])
        self.pack = planner.packer(bundle)
        self.lexicon = Lexicon(g['Models'],words)
        self.weights = affinity(g,self.joins)
        self.lock = threading.Lock()

    def project(self, question, followup):
        with self.lock:
            req,audit = route._resolve(self.idx,question,followup)
            count = tokenizer().count
            if req.kind=='graph':
                return _graph(self.lexicon.refine(req),'D','full',self.pack,count,self.weights,audit)
            rec = route._answer(req,audit,'D',count,self.joins,self.pack,followup,retry=False)
            rec['audit']['accepted'] = False
            return rec

@lru_cache(maxsize=3)
def prepared(slug):
    return Prepared(slug)

class PreparedRuntime(Runtime):
    """Use a dedicated service and store. Pre-warm before HTTP readiness."""
    async def __aenter__(self):
        from .tools import PINS
        for slug in sorted(PINS):
            await asyncio.to_thread(prepared,slug)
        return await super().__aenter__()

    async def _retrieve(self,s,d):
        rec = await asyncio.to_thread(prepared(s['repo']).project,s['question'],s['followup'])
        if rec['route']!=s['route']:
            raise ValueError('inconsistent_route')
        if s.get('lookup_query'):
            rec['lookup_query'] = s['lookup_query']
        s['turns'].append(rec)
        d.update(selected=rec['selected'],tokens=rec['tokens'],route=rec['route'],prepared=True)
        return 'plan'

def audit(path):
    from blind12.common import questions, hexdigest
    from flow15 import run
    from flow14.run import load
    run.run(verify=True)
    manifest = load(run.OUT/'manifest.json')
    rows = []
    summary = {}
    for slug in sorted(run.PINS):
        src = run.path(slug)
        if hexdigest(src)!=manifest['files'][src.name]:
            raise ValueError('historical projection mismatch')
        ref = load(src)['D']
        start = time.perf_counter()
        index = prepared(slug)
        cold = elapsed(start)
        times = []
        for q in questions(slug):
            start = time.perf_counter()
            rec = index.project(q['question'],q['followup'])
            times.append(elapsed(start))
            if digest(rec)!=digest(ref[q['id']]):
                raise ValueError(f"{slug} {q['id']} changed projection")
            rows.append(dict(repo=slug, qid=q['id'], ms=times[-1],sha256=digest(rec)))
        n = len(times)
        summary[slug] = dict(exact=n, cold_ms=cold, total_ms=round(sum(times),3),
                             p95_ms=sorted(times)[math.ceil(.95*n)-1])
        print(slug,summary[slug],flush=True)
    with path.open('x',encoding='utf8') as out:
        json.dump(dict(unit='Flow15 projection only',summary=summary,rows=rows),out,indent=2)
