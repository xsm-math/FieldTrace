"""Runtime subset of FieldTrace compress9.select."""
from copy import copy
import json
from flow8.transport import plan
CAP=512

def project(net,chosen):
    names=set(chosen)
    if not names.issubset(net.models):raise ValueError('unindexed table')
    n=copy(net)
    n.all_edges=n.small=True
    n.columns={k:v for k,v in net.columns.items() if k in names}
    n.routes8={k:v for k,v in net.routes8.items() if k in names}
    n.equalities=[s for s in net.equalities if all(x.rpartition('.')[0] in names
                         for x in s.split(' if ')[0].split('='))]
    n.self4={k:v for k,v in net.self4.items() if k in names} if isinstance(net.self4,dict) else sorted(set(net.self4)&names)
    n.ranked=lambda text,pool:[k for k in net.ranked(text,pool) if k in names]
    return n

def first(net,svc,question,followup):
    req=dict(Input=dict(ID='probe',Question=question,Followup=followup),Journal=[])
    for _ in range(10):
        cmd=plan(net,req)
        if cmd['Kind']=='done':
            fields=cmd['Args'].get('selected')
            return [],[fields['Entity']] if isinstance(fields,dict) else []
        if cmd['Kind']=='model':
            messages=cmd['Args']['Messages']
            payload=json.loads(messages[-1]['content'])
            keys=next(payload[k] for k in ('choices','entities','columns') if k in payload)
            return messages,list(keys)
        result=svc.call(cmd['Kind'],{k.lower():v for k,v in cmd['Args'].items()})
        req['Journal'].append(dict(cmd,Data=result))
    raise ValueError('unexpected model-free tool loop')
