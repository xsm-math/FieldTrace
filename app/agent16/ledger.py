"""Post-pilot protection for a second graph turn.

The visible set is a union of verified proof *identities*, never a new
concatenated prompt. Candidate membership still comes from the last plan.
"""
from . import proof
from .engine import resources
from .gate import _tables
from .tools import _equal, validate_args, verify_sites


def program(bundle, turns, question, plan):
    if len(turns)!=2 or any(r['route']!='graph' for r in turns):
        raise ValueError('invalid supplemental history')
    receipts = [proof._projection(bundle,r,question)[1] for r in turns]
    sites = []
    answer = yield from proof._graph(bundle,turns[-1],question,plan,set.union(*receipts),sites)
    if 'status' in answer:
        return answer
    unique = {(loc['File'],loc['Line']):loc for loc in sites}
    if not 1<=len(unique)<=128:
        return proof._stop('source_budget')
    source = yield 'source',dict(sites=list(unique.values()))
    return dict(status='answer',reason='verified_history',answer=answer,evidence=source['Sites'])


def verify_history(registry,bundle,turns,question,plan,events):
    sequence = program(bundle,turns,question,plan)
    value = None
    for event in events:
        try:
            name,args = sequence.send(value)
        except StopIteration:
            raise ValueError('unexpected supplemental observation') from None
        if event.get('name')!=name or not _equal(args,event.get('args')):
            raise ValueError('supplemental call mismatch')
        value = event.get('result')
        if name=='source':
            verify_sites(registry,args['sites'],value)
        elif not _equal(registry.call(name,args),value):
            raise ValueError('supplemental result mismatch')
    try:
        sequence.send(value)
    except StopIteration as result:
        return result.value
    raise ValueError('incomplete supplemental transcript')


class Ledger:
    async def _expand(self,state,detail):
        before = len(state['turns'])
        step = await super()._expand(state,detail)
        if step=='plan':
            rec = state['turns'][-1]
            if not _tables({'tables':rec['audit']['lead']},rec):
                del state['turns'][before:]
                detail.update(reason='invalid_expansion_path',discarded=True)
                return 'answer'
        return step

    async def _tools(self,s,d):
        if len(s['turns'])==1:
            return await super()._tools(s,d)
        bundle,*_ = resources(s['repo'])
        sequence = program(bundle,s['turns'],s['question'],s['plan'])
        offset = len(s['calls'])
        value = None
        s['collected'] = []
        while True:
            try:
                name,args = sequence.send(value)
            except StopIteration:
                break
            validate_args(name,args)
            value = await self._call(s,name,args)
            s['collected'].append(dict(name=name,args=args,result=value))
        d.update(ids=[c['id'] for c in s['calls'][offset:]],history=len(s['turns']))
        return 'verify'

    async def _verify(self,s,d):
        if len(s['turns'])==1:
            return await super()._verify(s,d)
        bundle,_,registry,_ = resources(s['repo'])
        result = verify_history(registry,bundle,s['turns'],s['question'],s['plan'],s.pop('collected'))
        s.update(result)
        d.update(status=s['status'],reason=s['reason'],sites=len(s['evidence']),history=len(s['turns']))
        return 'answer'
