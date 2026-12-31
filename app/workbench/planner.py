"""Local rule planner for an explicitly labelled demo, with real Agent16 MCP.

This module only proposes entity keys or a physical field visible in a Flow15
message. The original graph, tool calls and evidence verifier are authoritative.
"""
from collections import defaultdict
import json
import re

from agent16.adapters import Bus
from agent16.prepared import PreparedRuntime


EXAMPLES = [
    dict(repo='night', title='从令牌追溯用户组', kind='path', followup='',
         question='从用户令牌 UserToken 通过用户 User、用户组成员 UserGroupMember 到用户组 UserGroup，如何连表？'),
    dict(repo='night', title='定位最后活跃时间', kind='field', followup='',
         question='User.last_active_time 是哪一列？'),
    dict(repo='night', title='区分同名字段', kind='clarify', followup='',
         question='字段 username 在哪张表？'),
    dict(repo='night', title='核对不存在的字段', kind='missing', followup='',
         question='字段 unknown_business_flag 在哪张表？'),
]


# A key may contain the package path. Never match "User" inside "UserToken".
_IDENT = re.compile(r'(?<![A-Za-z0-9_./])[A-Za-z_][A-Za-z0-9_./-]*[A-Za-z0-9_]|'
                    r'(?<![A-Za-z0-9_./])[A-Za-z_](?![A-Za-z0-9_./])')
_UNSUPPORTED = re.compile(r'不是|排除|不要|不经过|跳过|不含|除外|或者|还是|←|<-|\b(?:except|not|or)\b', re.I)
_GLUE = set('from to through via how do i join joins link with and field column table is the which'.split())


def _labels(values, text):
    """Longest non-overlapping printed labels only, refusing shared names."""
    owners = defaultdict(set)
    for key, value in values.items():
        label = value[0] if isinstance(value,list) and value else value
        if not isinstance(label,str):
            continue
        # Prefixes describing a row's role precede the title in Flow15.
        title = label.partition('|')[0].strip().split()
        if title and len(title[-1])>=2 and re.search('[一-鿿]',title[-1]):
            owners[title[-1]].add(key)
    if not owners:
        return []
    pattern = '|'.join(map(re.escape,sorted(owners,key=len,reverse=True)))
    result = []
    for title in re.findall(pattern,text):
        if len(owners[title])!=1:
            return []
        result.append(next(iter(owners[title])))
    return result


def _decide(body):
    """Return an extractive proposal and a reason for the execution trace."""
    name, = [k for k in ('entities','columns','choices') if k in body]
    visible = body[name]
    text = body['clarification'] if name=='choices' else body['question']
    if _UNSUPPORTED.search(text):
        return None,'unsupported_qualifier'
    tokens = _IDENT.findall(text)
    named = [k for k in tokens if k in visible]
    qualified = [x for x in tokens if '.' in x and x not in visible]
    if qualified:
        if len(qualified)!=1 or named:
            return None,'multiple_references'
        owner, _, column = qualified[0].rpartition('.')
        if owner not in visible:
            return None,'outside_candidates'
        if name=='columns' and column in visible[owner].rsplit('|',1)[-1].split():
            return dict(field=qualified[0]),'qualified_field'
        if name=='choices' and body.get('column')==column:
            return dict(entity=owner),'qualified_owner'
        return None,'unprinted_field'
    if name=='columns':
        # A bare column is admissible only with a single explicit printed owner.
        owners = named or _labels(visible,text)
        if len(owners)==1:
            owner, = owners
            found = set(visible[owner].rsplit('|',1)[-1].split()).intersection(tokens)
            if len(found)==1:
                return dict(field=owner+'.'+next(iter(found))),'owner_and_column'
        return None,'need_qualified_field'
    if any(k not in visible and k.lower() not in _GLUE and k!=body.get('column') for k in tokens):
        return None,'unknown_key'
    rule = 'explicit_keys' if named else 'printed_titles'
    if not named and isinstance(visible,dict):
        named = _labels(visible,text)
    if name=='choices':
        if len(named)==1:
            return dict(entity=named[0]),rule
        return None,'need_one_owner'
    if (not 2<=len(named)<=8 or any(x in named[:i] and named[i-1]!=x for i,x in enumerate(named))):
        return None,'need_ordered_endpoints'
    # Never invent an omitted bridge or choose among competing column predicates.
    # The graph gate and proof layer decide what this proposal can support.
    return dict(tables=named),rule


class DemoBus(Bus):
    """No model requests. Inherit the actual MCP stdio client and its lifecycle."""
    def __init__(self,mode='mock'):
        if mode!='mock':
            raise ValueError('demo requires mock mode')
        super().__init__(mode)

    async def predict(self,record,native):
        try:
            body = json.loads(record['messages'][-1]['content'])
            plan,reason = _decide(body)
        except (KeyError,TypeError,ValueError,IndexError,AttributeError):
            plan,reason = None,'invalid_projection'
        return dict(raw=json.dumps(plan or {'abstain':True},ensure_ascii=False),
                    prompt=0,completion=0,planner='demo',rule=reason)


class DemoRuntime(PreparedRuntime):
    """Supply as runtime_factory. Agent16 server applies the Ledger mixin."""
    async def __aenter__(self):
        if self.mode!='mock':
            raise ValueError('demo requires mock mode')
        if self.bus is None:
            self.bus = await self.stack.enter_async_context(DemoBus(self.mode))
        return await super().__aenter__()

    async def _disambiguate(self,s,d):
        if s['route']=='lookup':
            refs = [k for k in _IDENT.findall(s['question']) if '.' in k]
            if refs:
                if len(refs)!=1 or _UNSUPPORTED.search(s['question']):
                    raise ValueError('demo_ambiguous_reference')
                owner,_,column = refs[0].rpartition('.')
                if column!=s['lookup_query']:
                    raise ValueError('demo_column_mismatch')
                s['demo_owner'] = owner
                d.update(explicit_owner=owner)
                # The question already supplies an owner. Use it as a clarification
                # without changing the submitted question or followup in the trace.
                local = dict(s,followup=s['followup'] or owner)
                step = await super()._disambiguate(local,d)
                s['probe'] = local['probe']
                return step
        return await super()._disambiguate(s,d)

    async def _retrieve(self,s,d):
        if s.get('demo_owner') and s.get('probe')=='clarify':
            # A qualified name alone may collapse Flow15 to a one-row shortcut,
            # which is invalid for a globally ambiguous field. Project the exact
            # two supplied components through the original Flow15 lookup instead.
            local = dict(s,question=s['lookup_query'],followup=s['followup'] or s['demo_owner'])
            d.update(lookup_column=local['question'],owner_hint=local['followup'])
            step = await super()._retrieve(local,d)
            s['turns'] = local['turns']
            return step
        return await super()._retrieve(s,d)

    async def _plan(self,s,d):
        d['planner'] = 'demo'
        offset = len(s['calls'])
        try:
            step = await super()._plan(s,d)
        finally:
            if len(s['calls'])>offset:
                d['rule'] = s['calls'][-1].get('rule')
            elif d.get('shortcut'):
                d['rule'] = 'indexed_lookup'
        if s.get('demo_owner') and s['plan'].get('entity')!=s['demo_owner']:
            raise ValueError('demo_owner_mismatch')
        return step
