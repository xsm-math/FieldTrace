"""Opt-in node orchestrator. No evaluation inputs or answer keys in this module."""
import asyncio
import hashlib
import json
from contextlib import AsyncExitStack
from functools import lru_cache
from pathlib import Path
import sqlite3
import time
from weakref import WeakValueDictionary

from .adapters import Bus, LIMIT
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import StateGraph, START, END

from retrieval import context
from retrieval.catalog.deploy import public
from retrieval.catalog.query import catalog, view
from retrieval.planning import route
from retrieval.planning.run import Tokenizer, catalogs
from retrieval.hybrid.project import project
from . import gate
from .tools import Registry, _pinned, validate_args


class Conflict(ValueError):
    pass


class Transient(RuntimeError):
    pass


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',',':'))


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError('duplicate_output_key')
    return dict(pairs)


def elapsed(start):
    return round((time.perf_counter()-start)*1000,3)


@lru_cache(maxsize=3)
def resources(slug):
    bundle = _pinned(slug)
    words = {} if '@' in slug else catalogs()[slug]
    exposed = public(bundle)
    g = view(exposed['graph'], True)
    idx = context._index(g, catalog(g,words), context._joins(g,exposed['extra']))
    route._accelerate(idx)
    return bundle, words, Registry(slug), idx


@lru_cache(maxsize=1)
def tokenizer():
    return Tokenizer()


def validated(text, rec):
    plan = json.loads(text, object_pairs_hook=unique)
    if type(plan) is not dict or len(plan)!=1:
        raise ValueError('invalid_plan')
    kind = rec['route']
    body = json.loads(rec['messages'][-1]['content'])
    if kind == 'graph':
        if not gate._tables(plan,rec):
            raise ValueError('invalid_path_or_outside_candidates')
    elif kind == 'column':
        value = plan.get('field')
        if type(value) is not str:
            raise ValueError('no_confirmed_field')
        key, _, column = value.rpartition('.')
        if key not in body['columns'] or column not in body['columns'][key].split('|')[-1].split():
            raise ValueError('unseen_field')
    elif type(plan.get('entity')) is not str or plan['entity'] not in body['choices']:
        raise ValueError('unseen_owner')
    return plan


EDGES = dict(intent=['disambiguate'], disambiguate=['retrieve','answer'],
             retrieve=['plan','answer'], plan=['tools','answer'],
             tools=['verify'], verify=['gate','answer'],
             gate=['expand','answer'], expand=['plan','answer'], answer=[])


class Runtime:
    pause_file = None

    def __init__(self, base:Path, mode='mock', arm='C', bus=None):
        if mode not in ('mock','qwen') or arm not in ('A','B','C'):
            raise ValueError('unsupported run')
        self.base, self.mode, self.arm = Path(base), mode, arm
        self.bus = bus
        self.locks = WeakValueDictionary()
        self.stack = AsyncExitStack()

    async def __aenter__(self):
        self.base.mkdir(exist_ok=True, parents=True)
        self.db = sqlite3.connect(self.base/'receipts.sqlite', isolation_level=None)
        self.stack.callback(self.db.close)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS requests (thread TEXT PRIMARY KEY, signature TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS replies (id TEXT PRIMARY KEY, result TEXT);
        """)
        if not self.bus:
            self.bus = await self.stack.enter_async_context(Bus(self.mode))
        if self.arm!='A':
            saver = await self.stack.enter_async_context(
                AsyncSqliteSaver.from_conn_string(str(self.base/'nodes.sqlite')))
            graph = StateGraph(dict)
            graph.add_edge(START,'intent')
            for name, dest in EDGES.items():
                graph.add_node(name,self.handler(name))
                if dest:
                    graph.add_conditional_edges(name, lambda s:s['next'],
                                                {k:k for k in [*dest,'answer']})
                else:
                    graph.add_edge(name,END)
            self.graph = graph.compile(checkpointer=saver)
        return self

    async def __aexit__(self,*exc):
        return await self.stack.__aexit__(*exc)

    async def run(self, payload):
        remaining = payload['deadline_ms']/1000-time.time()
        if remaining<=0:
            raise TimeoutError('expired')
        thread = f"{self.mode}:{self.arm}:{payload['task_id']}"
        async with asyncio.timeout(remaining), self.locks.setdefault(thread,asyncio.Lock()):
            started = time.perf_counter()
            sig = digest({k:v for k,v in payload.items() if k!='deadline_ms'})
            self.db.execute("INSERT OR IGNORE INTO requests VALUES (?,?)",(thread,sig))
            if self.db.execute("SELECT signature FROM requests WHERE thread=?",(thread,)).fetchone()!=(sig,):
                raise Conflict(thread)
            state = dict(**payload,thread_id=thread,arm=self.arm,mode=self.mode,next='intent',
                turns=[],calls=[],trace=[],tokens=0,prompt_tokens=0,completion_tokens=0,
                reserved=0,status='refused',reason='no_verified_evidence',answer={},evidence=[],reuse=0)
            if self.arm=='A':
                while state['next']:
                    state = await self.handler(state['next'])(state)
            else:
                cfg = dict(configurable=dict(thread_id=thread),recursion_limit=24)
                snap = await self.graph.aget_state(cfg)
                if snap.values and not snap.next:
                    state = snap.values
                else:
                    state = await self.graph.ainvoke(None if snap.next else state,
                                config=cfg,durability='sync')
            if time.time()*1000 >= payload['deadline_ms']:
                raise TimeoutError('expired')
            return dict(state,elapsed_ms=elapsed(started))

    def handler(self,name):
        async def step(prev):
            start = time.perf_counter()
            s = dict(prev,calls=list(prev['calls']),turns=list(prev['turns']))
            info = {}
            try:
                s['next'] = await getattr(self,'_'+name)(s,info)
            except ValueError as exc:
                s.update(status='refused',reason=str(exc)[:180],answer={},evidence=[],next='answer')
                info['error'] = s['reason']
            if s['next'] not in (EDGES[name]+['answer',None]):
                raise RuntimeError('illegal transition')
            s['trace'] = [*prev['trace'],dict(node=name,step=len(prev['trace'])+1,
                              ms=elapsed(start),next=s['next'],detail=info)]
            return s
        return step

    async def _call(self,s,name,args):
        validate_args(name,args)
        uid = digest([s['thread_id'],len(s['turns']),name,args])[:32]
        for attempt in (1,2):
            start = time.perf_counter()
            item = dict(id=uid,tool=name,args=args,attempt=attempt,ok=False)
            try:
                async with asyncio.timeout(15):
                    out = await self.bus.tool(s['repo'],name,args,uid,self.arm=='A')
                item.update(ok=True,result=out.get('Status'))
                return out
            except (TimeoutError,OSError) as exc:
                item.update(error=type(exc).__name__)
                if attempt==2:
                    raise Transient('read-only tool unavailable') from exc
            finally:
                s['calls'].append(dict(item,ms=elapsed(start)))

    async def _predict(self,s,record,detail):
        uid = digest([s['thread_id'],len(s['turns']),record['messages']])
        call = dict(id=uid,tool='model',args=dict(turn=len(s['turns']),digest=digest(record['messages'])),
                    ok=False,attempt=1)
        start = time.perf_counter()
        try:
            fresh = self.db.execute('INSERT OR IGNORE INTO replies VALUES (?,NULL)',(uid,)).rowcount
            if not fresh:
                stored, = self.db.execute('SELECT result FROM replies WHERE id=?',(uid,)).fetchone()
                if stored is None:
                    raise ValueError('unknown_model_outcome')
                result = json.loads(stored)
                s['reuse'] += 1
                call['receipt'] = True
            else:
                try:
                    result = await self.bus.predict(record,self.arm=='A')
                except Exception as exc:
                    call['error'] = type(exc).__name__
                    raise ValueError('unknown_model_outcome') from exc
                self.db.execute('UPDATE replies SET result=? WHERE id=?',(encode(result),uid))
                if self.mode=='mock' and self.pause_file:
                    self.pause_file.write_text(uid,encoding='utf8')
                    while self.pause_file.exists():
                        await asyncio.sleep(.03)
            call.update(ok=True,**result)
            return result
        finally:
            s['calls'].append(dict(call,ms=elapsed(start)))
            detail['call_id'] = uid

    async def _intent(self,s,d):
        *_,idx = resources(s['repo'])
        req,audit = route._resolve(idx,s['question'],s['followup'])
        s['route'] = req.kind
        if req.kind=='lookup':
            s['lookup_query'] = audit['column'] or idx.net.token(s['question'])
        d.update(route=req.kind,reason=audit['reason'],original=audit['original'])
        return 'disambiguate'

    async def _disambiguate(self,s,d):
        d.update(followup=bool(s['followup']))
        if s['route']=='lookup':
            probe = await self._call(s,'lookup',dict(query=s['lookup_query']))
            d.update(status=probe['Status'],options=probe.get('Options',[]))
            if probe['Status']=='clarify' and not s['followup']:
                s.update(status='clarify',reason='need_owner',options=d['options'])
                return 'answer'
            s['probe'] = probe['Status']
        return 'retrieve'

    async def _retrieve(self,s,d):
        bundle,words,*_ = resources(s['repo'])
        q = dict(id='interactive',question=s['question'],followup=s['followup'])
        rec = project(bundle,[q],words,'D',tokenizer().count)['interactive']
        if rec['route']!=s['route']:
            raise ValueError('inconsistent_route')
        if s.get('lookup_query'):
            rec['lookup_query'] = s['lookup_query']
        s['turns'].append(rec)
        d.update(selected=rec['selected'],tokens=rec['tokens'],route=rec['route'])
        return 'plan'

    async def _plan(self,s,d):
        rec = s['turns'][-1]
        if not rec['messages']:
            if s.get('probe')=='missing' and not rec['selected']:
                plan = dict(missing=True)
            elif s.get('probe')=='ok' and len(rec['selected'])==1:
                plan = dict(entity=rec['selected'][0])
            else:
                raise ValueError('unconfirmed_shortcut')
            d['shortcut'] = True
        else:
            if rec['tokens']+LIMIT > s['budget']-s['reserved']:
                raise ValueError('insufficient_budget')
            result = await self._predict(s,rec,d)
            s['prompt_tokens'] += result['prompt']
            s['completion_tokens'] += result['completion']
            s['tokens'] = s['prompt_tokens']+s['completion_tokens']
            s['reserved'] += max(result['prompt'],rec['tokens'])+result['completion']
            if s['reserved']>s['budget']:
                raise ValueError('budget_overrun')
            plan = validated(result['raw'],rec)
        s['plan'] = plan
        d.update(plan=plan,tokens=s['tokens'],remaining=s['budget']-s['reserved'])
        return 'tools'

    async def _tools(self,s,d):
        from .proof import collect
        bundle,*_ = resources(s['repo'])
        offset = len(s['calls'])
        s['collected'] = await collect(bundle,s['turns'][-1],s['question'],s['plan'],
                                       lambda name,args:self._call(s,name,args))
        d['ids'] = [c['id'] for c in s['calls'][offset:]]
        return 'verify'

    async def _verify(self,s,d):
        from .proof import verify
        bundle,_,registry,_ = resources(s['repo'])
        result = verify(registry,bundle,s['turns'][-1],s['question'],s['plan'],s.pop('collected'))
        s.update(result)
        d.update(status=s['status'],reason=s['reason'],sites=len(s['evidence']))
        if self.arm=='C' and s['status'] not in ('missing','clarify'):
            return 'gate'
        return 'answer'

    async def _gate(self,s,d):
        bundle,*_ = resources(s['repo'])
        d.update(gate.assess(bundle,s['turns'][-1],s['question'],s['plan'],
                            remaining=s['budget']-s['reserved'],attempt=len(s['turns'])-1))
        # A verified answer is terminal, even on low margin.
        if s['status']=='answer':
            d.update(expand=False,blocked=True,reason='verified_first')
        return 'expand' if d['expand'] else 'answer'

    async def _expand(self,s,d):
        bundle,words,*_ = resources(s['repo'])
        rec = gate.expand(bundle,s['turns'][0],s['question'],words,tokenizer().count,
                          s['plan'],remaining=s['budget']-s['reserved'])
        if rec is None:
            d.update(reason='no_new_safe_predicates')
            return 'answer'
        s['turns'].append(rec)
        d.update(selected=rec['selected'],tokens=rec['tokens'],**rec['audit'])
        return 'plan'

    async def _answer(self,s,d):
        d.update(status=s['status'],reason=s['reason'],tokens=s['tokens'])
        return None
