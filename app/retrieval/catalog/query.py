"""Runtime subset of FieldTrace flow13.query."""
from copy import deepcopy
import re
from retrieval.compact.tokenizer import Counter
ARMS='ABCD'
CAP=512
LIMIT=8

def catalog(g,aliases):
    words={}
    for m in g['Models']:
        key=m['Key']
        words[key]=list(dict.fromkeys([*aliases.get(key,[]),m['Name']]))
    return dict(status=dict(missing=[],valid_heads=len(words)),
                cards=dict(words=words,phrases={},domain='',actions={},roles={}))

def view(graph,notes):
    if notes:
        return graph
    g=deepcopy(graph)
    for m in g['Models']:
        for item in (m,*m['Fields']):
            for k in ('Note','Context','UseHints','Description','Evidence'):
                item.pop(k,None)
            if 'Tag' in item:
                item['Tag']=re.sub(r'(?i)comment:[^;"]*','',item['Tag'])
    return g
