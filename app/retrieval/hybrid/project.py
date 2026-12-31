"""Shared first-turn projection. Route and proof representation stay frozen."""
from retrieval import context
from retrieval.catalog.query import ARMS,LIMIT,CAP,catalog,view
from retrieval.catalog.deploy import public
from retrieval.planning import route,planner
from .recall import Lexicon
from .rank import Planner,affinity
from .retry import reconsider


def _graph(req,arm,mode,pack,count,weights,audit):
    limit=min(LIMIT,len(req.pool))
    chosen=list(req.lexical[:limit])
    initial=chosen[:]
    lead=[]
    plan=None
    if arm=='D':
        if mode=='recall':
            chosen=req.select(limit,'graph')
        else:
            plan=Planner(req,weights)
            chosen,lead=plan.select(limit)
    while True:
        item=pack(req,chosen,(),count)
        if item is not None:
            break
        if not chosen:
            raise ValueError('question alone exceeds token limit')
        chosen.pop()
    audit.update(lexical=initial,lead=lead,anchors=list(plan.anchors) if plan else [],
                 retry=False,accepted=False,added=[],removed=[],triggers=[],fragments=[])
    if plan and mode=='full':
        item,trace=reconsider(plan,lead,item,pack,count)
        audit.update(trace)
    audit['evidence']={k:dict(score=req.score[k],scale=req.scope[k],
                              terms=[list(x) for x in req.reasons(k)],
                              family=req.namespaces.get(k,''))
                       for k in dict.fromkeys(initial+item['selected'])}
    assert 0<=item['tokens']<=CAP and len(item['selected'])<=limit
    return dict(item,route='graph',limit=limit,audit=audit)


def project(bundle,qs,words,arm,count,mode='full'):
    if arm not in list(ARMS) or mode not in ('recall','single','full') or (arm!='D' and mode!='full'):
        raise ValueError('unsupported intervention')
    raw=public(bundle)
    g=view(raw['graph'],arm!='A')
    used=words if arm in 'CD' else {}
    joins=context._joins(g,raw['extra'])
    index=context._index(g,catalog(g,used),joins)
    route._accelerate(index)
    pack=planner.packer(bundle)
    lex=Lexicon(g['Models'],used)
    weights=affinity(g,joins) if arm=='D' else {}
    records={}
    for q in qs:
        if set(q)!={'id','question','followup'} or q['id'] in records:
            raise ValueError('invalid query shape or duplicate ID')
        req,audit=route._resolve(index,q['question'],q['followup'])
        if req.kind=='graph':
            result=_graph(lex.refine(req),arm,mode,pack,count,weights,audit)
        else:
            result=route._answer(req,audit,arm,count,joins,pack,q['followup'],retry=False)
            result['audit']['accepted']=False
        records[q['id']]=result
    return records
