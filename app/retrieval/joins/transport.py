"""Runtime subset of FieldTrace flow8.transport."""
from retrieval.joins.adapter import Next
from .classify import run

def plan(net,b):
    job=b['Input']
    invoke,network=run,net
    replay=iter(b.get('Journal') or [])
    def take(kind,args):
        item=next(replay,None)
        if item is None:raise Next(dict(Kind=kind,Args=args))
        if (kind,args)!=(item['Kind'],item['Args']):raise ValueError('checkpoint drift')
        return item['Data']
    try:
        result=invoke(network,(None,lambda name,a:take(name,{k.capitalize():v for k,v in a.items()})),
                   job['Question'],lambda _:job['Followup'] or '\n'.join(job.get('History') or []),
                   lambda msgs,n:take('model',dict(Messages=msgs,Limit=n))['response'])
        if next(replay,None) is not None:raise ValueError('unused checkpoint')
        result.pop('seconds',None)
        for step in result['steps']:step.pop('model_ms',None)
        return dict(Kind='done',Args=result)
    except Next as e:return e.args[0]
