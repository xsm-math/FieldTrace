"""Runtime subset of FieldTrace agent16.prepared."""
import asyncio
from functools import lru_cache
import threading
from retrieval import context
from retrieval.catalog.deploy import public
from retrieval.planning import route, planner
from retrieval.hybrid.project import _graph, Lexicon, affinity
from .engine import Runtime, resources, tokenizer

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
