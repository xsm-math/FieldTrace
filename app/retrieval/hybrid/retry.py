"""Bounded second retrieval. A replacement must preserve all printed predicates."""
from collections import defaultdict
import json
from retrieval.compact.index import Query
from retrieval.planning.route import _fragments
from .rank import unique_cover


def reasons(plan,picked,partial):
    req=plan.req
    covered=unique_cover(req,picked)
    keep=set(picked)
    triggers=[]
    if partial:
        triggers.append('truncated')
    if len(plan.anchors)<2:
        triggers.append('weak_anchors')
    if any(not plan.adj[k]&keep for k in plan.anchors):
        triggers.append('isolated_anchor')
    # An unselected high-support mention or a runner-up with a different
    # interpretation constitutes evidence of uncertainty. Mere length does not.
    for k in req.lexical[:20]:
        if k in keep or plan.relevance[k]<.33:
            continue
        gain=sum(max(0,v-covered.get(i,0)) for i,(v,_,_) in req.evidence.get(k,{}).items())
        if gain>.11*plan.peak:
            triggers.append('uncovered_mention')
            break
        if plan.match[k]>=3.5 and not plan.adj[k].isdisjoint(keep):
            triggers.append('competing_name')
            break
    return triggers


def new_terms(req):
    """Retrieve columns separately per fragment. Never duplicate the full request."""
    parts=[]
    votes=defaultdict(float)
    for span in _fragments(req.question):
        probe=Query(req.index,'column',span,span,req.pool)
        ranked=sorted(((v,k) for k,v in probe.score.items() if v>0),key=lambda x:(-x[0],x[1]))
        if not ranked:
            continue
        parts.append(span)
        for i,(v,k) in enumerate(ranked[:8]):
            votes[k]+=(v/ranked[0][0])*4/(4+i)
    return votes,parts


def strict_gain(first,candidate,protected):
    """Check real serialized predicates after packing, including every guard."""
    return bool(candidate and set(first['relations'])<set(candidate['relations'])
                and set(protected)<=set(candidate['selected']))


def reconsider(plan,lead,record,pack,count):
    req=plan.req
    picked=record['selected']
    partial=bool(json.loads(record['messages'][-1]['content']).get('partial'))
    why=reasons(plan,picked,partial)
    trace=dict(retry=bool(why),accepted=False,triggers=why,probes=0,
               fragments=[],added=[],removed=[],extra_relations=[])
    if not why:
        return record,trace
    protected=set(lead)|set(plan.anchors)
    # A node referenced in even one printed group cannot be evicted.
    for expr in record['relations']:
        pair=expr.partition(' if ')[0]
        protected.update(side.rsplit('.',1)[0] for side in pair.split('=',1))
    protected.intersection_update(picked)
    spare=[k for k in reversed(picked) if k not in protected]
    if not spare:
        trace['retry']=False
        trace['stop']='all_slots_supported'
        return record,trace
    votes,parts=new_terms(req)
    trace['fragments']=parts
    # A new candidate has to attach to a supported node. Neighbors bridging
    # two different anchors can enter without a positive text score.
    keep=set(picked)
    def score(k):
        linked=sorted([plan.weights[k][t]*max(.15,plan.relevance[t])
                       for t in plan.adj[k]&protected],reverse=True)
        if not linked or req.scope[k]<.35:
            return 0.
        boundary=len(plan.adj[k]&set(plan.anchors))
        if not (req.score[k]>0 or votes.get(k) or boundary>=2):
            return 0.
        return (plan.relevance[k]+.43*votes.get(k,0)*req.scope[k]+
                .36*sum(linked[:2])+.37*(boundary>=2))
    options=sorted(((score(k),k) for k in req.pool if k not in keep),key=lambda x:(-x[0],x[1]))
    victim=min(spare,key=lambda k:(plan.relevance[k]+.28*votes.get(k,0),-picked.index(k)))
    minimum=plan.relevance[victim]+.28*votes.get(victim,0)
    proposals=[]
    for value,k in options[:4]:
        if value<=max(.28,minimum+.06):
            continue
        trial=[t for t in picked if t!=victim]+[k]
        proposals.append((value,trial))
    # Spend unused entity slots on visible predicates when the original payload
    # was truncated. Dropping an unsupported item alone is not a success.
    if partial and not req.score[victim]:
        proposals.append((.15,[t for t in picked if t!=victim]))
    choices=[]
    for strength,trial in proposals:
        packed=pack(req,trial,(),count)
        trace['probes']+=1
        if not strict_gain(record,packed,protected):
            continue
        diff=sorted(set(packed['relations'])-set(record['relations']))
        incoming=set(trial)-keep
        if incoming and not any(side.rsplit('.',1)[0] in incoming for eq in diff
                                for side in eq.partition(' if ')[0].split('=')):
            continue
        choices.append((strength+.025*len(diff),packed,diff))
    if not choices:
        trace['stop']='no_safe_gain'
        return record,trace
    _,answer,diff=max(choices,key=lambda x:x[0])
    trace.update(accepted=True,stop='strict_evidence_gain',extra_relations=diff,
                 added=sorted(set(answer['selected'])-keep),
                 removed=sorted(keep-set(answer['selected'])))
    return answer,trace
