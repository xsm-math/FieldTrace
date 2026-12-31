"""Compile a bounded plan to MCP calls, then replay the transcript locally.

The tools node stores *observations* only. The verify node reconstructs its
own requests from the plan and the visible Flow15 projection, checks the
entire response set against the pinned index (including alternatives) and
verifies cited source bytes independently of MCP. No model-generated SQL or
coordinates enter an answer.
"""
from itertools import pairwise
import json

from retrieval.joins.binding import direction
from retrieval.planning.constraints import joins

from .gate import LIMIT, MAX_INPUT, _printed, _tables
from .tools import _equal, _site, validate_args, verify_edge, verify_field, verify_sites


def _stop(reason, status='refused', options=None):
    out = dict(status=status, reason=reason, answer={}, evidence=[])
    if options:
        out['options'] = options
    return out


def _qualified(field):
    return field['Entity'] + '.' + field['Column']


def _projection(bundle, record, question):
    """Bind candidate keys and complete visible proof groups to their receipt."""
    route = record.get('route')
    names = {'graph':'entities', 'column':'columns', 'lookup':'choices'}
    selected = record.get('selected')
    tokens = record.get('tokens')
    known = {m['Key'] for m in bundle['graph']['Models']}
    if (route not in names or type(tokens) is not int or not 0 <= tokens <= MAX_INPUT
            or not isinstance(selected,list) or len(selected) > LIMIT
            or any(type(k) is not str or k not in known for k in selected)
            or len(set(selected)) != len(selected)):
        raise ValueError('invalid candidate receipt or budget')
    if not record.get('messages'):
        if (route != 'lookup' or tokens or len(selected)>1 or record.get('relations')
                or record.get('sources')):
            raise ValueError('invalid shortcut')
        return {}, set()
    body = json.loads(record['messages'][-1]['content'])
    if (not tokens or not isinstance(body,dict)
            or not isinstance(body.get(names[route]), (dict,list))
            or list(body[names[route]]) != selected
            or (route != 'lookup' and body.get('question') != question)):
        raise ValueError('prompt receipt mismatch')
    if route != 'graph':
        if record.get('relations') or record.get('sources') or body.get('relations'):
            raise ValueError('unexpected graph evidence')
        return body, set()
    allowed = {(p.source,p.position):p for p in joins(bundle['graph'],bundle['extra'],question)}
    shown, lost, _ = _printed(record,allowed,question)
    keys = {(p.source,p.position) for p in shown}
    recursive = sorted({p.left for p in shown if p.left==p.right})
    roles = {p.rows[0].partition('=')[0]:p.role for p in shown if p.left==p.right and p.role}
    if (lost or len(keys)!=len(shown) or body.get('roles',{})!=roles
            or body.get('recursive',[]) != recursive or record.get('recursive',[]) != recursive):
        raise ValueError('invalid predicates, roles or source pointers')
    return body, keys


def _field(bundle, record, body, plan, sites):
    if record['route']=='column':
        if set(plan)!={'field'} or type(plan['field']) is not str:
            return _stop('field_plan_required')
        owner, _, column = plan['field'].rpartition('.')
        if owner not in record['selected'] or not column:
            return _stop('field_outside_candidates')
        text = body['columns'][owner]
        if not isinstance(text,str) or column not in text.rsplit('|',1)[-1].split():
            return _stop('field_not_printed')
        reply = yield 'describe', {'entity':owner}
        matches = [f for f in reply.get('Fields',[]) if f['Column']==column]
    else:
        column = body.get('column',record.get('lookup_query'))
        if (type(column) is not str or not column or record.get('lookup_query',column)!=column):
            raise ValueError('lookup column mismatch')
        owner = plan.get('entity')
        if set(plan)=={'missing'} and plan['missing'] is True:
            reply = yield 'lookup', {'query':column}
            if reply['Status']=='missing':
                return _stop('no_indexed_field','missing')
            if reply['Status']=='clarify':
                return _stop('ambiguous_field','clarify',reply.get('Options'))
            return _stop('unsubstantiated_missing')
        if set(plan)!={'entity'} or type(owner) is not str or owner not in record['selected']:
            return _stop('entity_outside_candidates')
        if not body:
            # A model-free shortcut is safe only for a globally unique name.
            reply = yield 'lookup', {'query':column}
        else:
            reply = yield 'lookup', {'entity':owner,'query':column}
        matches = reply.get('Fields',[])
    if reply['Status']=='clarify':
        return _stop('ambiguous_field','clarify',reply.get('Options'))
    if reply['Status']!='ok' or len(matches)!=1 or matches[0]['Entity']!=owner:
        return _stop('field_not_verified')
    field, = matches
    verify_field(bundle,field,owner,field['Column'])
    sites.append(_site(field))
    return {'field':_qualified(field)}


def _hop(edge):
    # One discriminator per hop is expressible in the answer contract.
    if any(t.get('When') for t in edge['And']):
        raise ValueError('unsupported nested guard')
    pairs = [[_qualified(atom[k]) for k in ('From','To')] for atom in [edge,*edge['And']]]
    return dict(pairs=sorted(pairs),guard=edge.get('When'))


def _graph(bundle, record, question, plan, shown, sites):
    tables = _tables(plan,record)
    if not tables:
        return _stop('invalid_or_outside_plan')
    hops = []
    for a,b in pairwise(tables):
        args = dict(entity=a,target=b,direct=True,question=question)
        if a==b:
            role, sign = direction(question)
            if not sign:
                return _stop('ambiguous_self_direction','clarify',['forward','reverse'])
            args['reverse'] = sign<0
        reply = yield 'path', args
        if reply['Status']=='clarify':
            return _stop('ambiguous_entity','clarify',reply.get('Options'))
        if reply['Status']!='candidate':
            return _stop('no_direct_predicate')
        if reply['Truncated']:
            return _stop('predicate_search_truncated','clarify')
        predicates, visible = {}, []
        for path in [reply['Path'],*reply['Alternatives']]:
            edge, = path
            verify_edge(bundle,edge,a,b,question,reverse=args.get('reverse',False))
            hop = _hop(edge)
            predicates[json.dumps(hop,sort_keys=True)] = hop
            if (edge['Channel'],edge['Position']) in shown:
                visible.append(edge)
        if len(predicates)>1:
            return _stop('ambiguous_predicate','clarify',list(predicates.values()))
        if not visible:
            return _stop('predicate_not_printed')
        edge = visible[0]  # All witnesses proved exactly the same directed conjunction.
        if a==b and edge['Role'] and edge['Role']!=role:
            return _stop('ambiguous_self_role','clarify')
        for atom in [edge,*edge['And']]:
            sites.extend(_site(atom[k]) for k in ('From','To','Evidence'))
        if edge.get('When'):
            sites.append(_site(edge['When']['Field']))
        hops.append(_hop(edge))
    return dict(tables=tables,hops=hops)


def _requests(bundle, record, question, plan):
    """Single deterministic request sequence for async I/O and sync verification."""
    if not isinstance(plan,dict):
        return _stop('invalid_plan')
    body, shown = _projection(bundle,record,question)
    sites = []
    if record['route']=='graph':
        answer = yield from _graph(bundle,record,question,plan,shown,sites)
    else:
        answer = yield from _field(bundle,record,body,plan,sites)
    if 'status' in answer:
        return answer
    unique = {(s['File'],s['Line']):s for s in sites}
    if not 1 <= len(unique) <= 128:
        return _stop('source_budget')
    source = yield 'source', dict(sites=list(unique.values()))
    return dict(status='answer',reason='verified',answer=answer,evidence=source['Sites'])


def _advance(program, response):
    # Malformed external data must result in a closed refusal, never a worker crash.
    try:
        return program.send(response)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError('invalid MCP observation or projection') from exc


async def collect(bundle, record, question, plan, call):
    program = _requests(bundle,record,question,plan)
    transcript = []
    response = None
    while True:
        try:
            name,args = _advance(program,response)
        except StopIteration:
            return {'calls':transcript}
        validate_args(name,args)
        response = await call(name,args)
        transcript.append(dict(name=name,args=args,result=response))


def verify(registry,bundle,record,question,plan,collected):
    """Reject dropped, injected, tampered or reordered observations on resume."""
    if not isinstance(collected,dict) or not isinstance(collected.get('calls'),list):
        raise ValueError('invalid MCP transcript')
    program = _requests(bundle,record,question,plan)
    response = None
    for event in collected['calls']:
        try:
            name,args = _advance(program,response)
        except StopIteration:
            raise ValueError('unexpected MCP observation') from None
        if (not isinstance(event,dict) or event.get('name')!=name
                or not _equal(args,event.get('args'))):
            raise ValueError('MCP call mismatch')
        response = event.get('result')
        if name=='source':
            verify_sites(registry,args['sites'],response)
        elif not _equal(registry.call(name,args),response):
            raise ValueError('MCP result or alternatives mismatch')
    try:
        _advance(program,response)
    except StopIteration as done:
        return done.value
    raise ValueError('incomplete MCP transcript')
