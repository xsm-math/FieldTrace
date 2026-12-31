"""Use the shared, prebuilt Flow15 lexicon for owner candidates as well as walks."""
from collections import defaultdict
import json

from retrieval.hybrid.recall import _terms, _FORBID
from retrieval.compact.index import canon
from agent16.engine import tokenizer
from agent16.prepared import prepared


def relevance(lex,text,pool):
    """Only entity terms compete for an owner, not the sought column itself."""
    text=canon(text)
    scope=lex.scopes(text)
    matched=defaultdict(dict)
    for word,where in _terms(text):
        if _FORBID.search(text[:where[0]]):
            continue
        for key,(strength,source) in lex.post.get(word,{}).items():
            if key not in pool or source=='column':
                continue
            factor=1 if source in ('name','table') else scope[key]
            matched[key][word]=strength*len(word)*lex.idf[word]*factor
    return {k:round(max(v.values())*.9+.1*sum(v.values()),4) for k,v in matched.items()}


def shortlist(scores):
    if not scores:
        return []
    top=max(scores.values())
    return [k for k in sorted(scores,key=lambda k:(-scores[k],k))
            if scores[k]>=.70*top][:8]


def refine(record,state):
    """Reproject field metadata only. Exact MCP selections always take priority."""
    if record['route'] not in ('lookup','column') or not record['messages']:
        return record
    index=prepared(state['repo'])
    lookup=record['route']=='lookup'
    body=json.loads(record['messages'][-1]['content'])
    pool=set(state.get('owner_candidates',())) if lookup else set(index.lexicon.models)
    query=state['followup'] if lookup else state['question']
    scores=relevance(index.lexicon,query,pool)
    keys=shortlist(scores)
    if keys and sum(v>=.70*scores[keys[0]] for v in scores.values())>len(keys):
        return record
    if not keys or (not lookup and len(keys)>4):
        return record
    # A tied choice must remain a choice. Never drop a strong alternative to
    # fit this compact view; fall back to the intact retrieval receipt.
    name='choices' if lookup else 'columns'
    if lookup:
        if any(k not in index.idx.net.choices for k in keys):
            return record
        data={k:index.idx.net.choices[k] for k in keys}
        view=dict(column=state['lookup_query'],choices=data,clarification=query)
    else:
        data={}
        for k in keys:
            if k in body['columns']:
                data[k]=body['columns'][k]
                continue
            obj=index.lexicon.models[k]
            cols=[f['Column'] for f in obj['Fields'] if f.get('Column')]
            if not cols:
                return record
            title=index.idx.net.choices.get(k,[obj['Name']])[0]
            data[k]=title+' | '+' '.join(cols)
        view=dict(question=query,columns=data)
    messages=[dict(role='user',content=json.dumps(view,ensure_ascii=False,separators=(',',':')))]
    n=tokenizer().count(messages)
    if n>415:
        return record
    audit=dict(record.get('audit',{}),owner_scores={k:scores[k] for k in keys},
               original_selected=record['selected'],projection=name)
    return dict(record,messages=messages,tokens=n,selected=keys,audit=audit)
