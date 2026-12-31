"""FieldTrace MCP registry. Only pinned graphs and archived source coordinates."""
from collections import defaultdict, deque
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
import json
from types import MappingProxyType

from . import snapshots
from agent_tools import TOOLS as BASE_TOOLS
from retrieval.sources.sources import PINS
from retrieval.planning.constraints import selector
from retrieval.planning.run import OUT, hexdigest, load, path


TOOLS = deepcopy(BASE_TOOLS)
for entry in TOOLS:
    for attr in entry['inputSchema']['properties'].values():
        attr['maxLength'] = 512
    if entry['name'] == 'path':
        entry['inputSchema']['properties'].update(
            question=dict(type='string', minLength=1, maxLength=4096),
            direct=dict(type='boolean'), reverse=dict(type='boolean'))
        entry['description'] = ('按实体键查询至多五个最短路径，direct 限定一跳，via 指定中间实体。'
                                '自连用 reverse 反向。question 用于选择适用版本。And 与 When 必须同时满足。')
TOOLS.append(dict(name='source', description='核验本仓已登记的源码位置和整行摘要，不接受任意文件。',
    inputSchema=dict(type='object', additionalProperties=False, required=['sites'], properties=dict(
        sites=dict(type='array', minItems=1, maxItems=128, items=dict(
            type='object', additionalProperties=False, required=['File','Line'], properties=dict(
                File=dict(type='string', minLength=1, maxLength=512),
                Line=dict(type='integer', minimum=1, maximum=2147483647))))))))
_SPEC = {s['name']: deepcopy(s['inputSchema']) for s in TOOLS}


def _reject(msg='invalid tool arguments'):
    raise ValueError(msg)


def _validate(spec, value):
    kind = spec['type']
    if kind == 'object':
        if (type(value) is not dict or not set(spec['required']) <= value.keys()
                or not value.keys() <= spec['properties'].keys()):
            _reject()
        for name, arg in value.items():
            _validate(spec['properties'][name], arg)
    elif kind == 'array':
        if type(value) is not list or not spec['minItems'] <= len(value) <= spec['maxItems']:
            _reject()
        for arg in value:
            _validate(spec['items'], arg)
    elif kind == 'string':
        if (type(value) is not str or not value.strip() or '\0' in value
                or not spec['minLength'] <= len(value) <= spec['maxLength']):
            _reject()
    elif kind == 'boolean':
        if type(value) is not bool:
            _reject()
    elif kind == 'integer':
        if type(value) is not int or not spec['minimum'] <= value <= spec['maximum']:
            _reject()
    else:
        _reject('unsupported parameter type')


def validate_args(name, args):
    if type(name) is not str or name not in _SPEC:
        _reject('unknown read-only tool')
    _validate(_SPEC[name], args)
    if name == 'path':
        same = args['entity'] == args['target']
        if (('reverse' in args and not same) or
                ('via' in args and (args.get('direct') or same or
                                    args['via'] in (args['entity'],args['target'])))):
            _reject('incompatible path constraints')
    return True


def _equal(a,b):
    # Python treats 1 == True. Guards and line numbers must also match by type.
    def wire(x):
        return json.dumps(x, sort_keys=True, ensure_ascii=True, allow_nan=False)
    try:
        return wire(a) == wire(b)
    except (TypeError, ValueError):
        return False


def _site(obj):
    if not isinstance(obj,dict):
        _reject('missing source location')
    loc = {name:obj.get(name) for name in ('File','Line')}
    _validate(_SPEC['source']['properties']['sites']['items'],loc)
    return loc


def _ref(field):
    return {k:field[k] for k in ('Entity','Column','Field','JSON','Type','Primary','File','Line')
            if k in field}


def _fields(bundle):
    out = {}
    for m in bundle['graph']['Models']:
        for f in m['Fields']:
            k = (m['Key'], f['Column'])
            if k in out or f['Entity'] != k[0]:
                _reject('ambiguous indexed physical field')
            out[k] = f
    return out


def verify_field(bundle, f, entity, column):
    """Match physical owner, column, original Go name and source coordinates."""
    if type(entity) is not str or type(column) is not str:
        _reject('field identity')
    target = _fields(bundle).get((entity,column))
    if target is None or not _equal(f,_ref(target)):
        _reject('field or field coordinate mismatch')
    _site(target)
    return True


def _raw(bundle, channel, i):
    if channel not in ('Links','Conditional','extra') or type(i) is not int:
        _reject('invalid proof address')
    rows = bundle['extra'] if channel=='extra' else bundle['graph'].get(channel,[])
    if not 0 <= i < len(rows):
        _reject('unknown proof address')
    return rows[i]


def _edge(bundle, fields, proof, start, end, reverse=False):
    """Keep every conjunct and discriminator, including reverse traversals."""
    if type(reverse) is not bool or (start != end and reverse):
        _reject('invalid reverse flag')
    raw = _raw(bundle,proof.source,proof.position)
    if (proof.left,proof.right) not in ((start,end),(end,start)):
        _reject('wrong path endpoints')

    def column(f):
        target = fields.get((f['Entity'],f['Column']))
        if target is None or any(t in f and not _equal(f[t],target.get(t))
                                 for t in ('Field','File','Line')):
            _reject('unknown or inconsistent endpoint')
        return _ref(target)

    def oriented(part):
        left, right = column(part['From']),column(part['To'])
        if (left['Entity'],right['Entity']) == (start,end):
            if reverse:
                left,right = right,left
        elif (left['Entity'],right['Entity']) == (end,start):
            left,right = right,left
        else:
            _reject('composite term outside endpoints')
        item = {'From':left, 'To':right, 'Evidence':_site(part['Evidence'])}
        if part.get('When'):
            guard = deepcopy(part['When'])
            guard['Field'] = column(guard['Field'])
            item['When'] = guard
        return item

    item = oriented(raw)
    item.update(And=[oriented(p) for p in raw.get('And') or ()], Rule=raw['Rule'],
                Kind=raw['Kind'], Role=proof.role, Channel=proof.source, Position=proof.position,
                Reverse=reverse if start == end else proof.left != start,
                Relations=list(proof.rows))
    if len(item['Relations']) != 1 + len(item['And']):
        _reject('unsupported nested terms')
    return item


def verify_edge(bundle, edge, entity, target, question='', *, reverse=False):
    """Recompute the proof from the graph, validating every term and direction.

    Relations uses Flow14's rendering to match the first prompt. From/To,
    including every And term, follows traversal order. Only self relations
    require an explicit reverse argument.
    """
    if (type(edge) is not dict or type(entity) is not str or type(target) is not str
            or type(question) is not str):
        _reject('invalid proof')
    channel, position = edge.get('Channel'),edge.get('Position')
    _raw(bundle,channel,position)
    available = selector(bundle['graph'],bundle['extra'])(question)
    proof = next((p for p in available if (p.source,p.position)==(channel,position)),None)
    if not proof:
        _reject('predicate unavailable in this question scope')
    expected = _edge(bundle,_fields(bundle),proof,entity,target,reverse)
    if not _equal(edge,expected):
        _reject('proof mismatch')
    return True


@lru_cache(maxsize=3)
def _pinned(slug):
    if type(slug) is str and snapshots.PATTERN.fullmatch(slug):
        return snapshots.read(slug)["bundle"]
    if type(slug) is not str or slug not in PINS:
        _reject('unknown source pin')
    file = path(slug)
    if hexdigest(file) != load(OUT/'manifest.json')['files'][file.name]:
        _reject('index integrity check failed')
    return load(file)


@lru_cache(maxsize=3)
def _lines(slug):
    """Read exactly the registered, build-verified coordinates."""
    bundle = _pinned(slug)
    by_file = defaultdict(set)

    def register(loc):
        site = _site(loc)
        by_file[site['File']].add(site['Line'])

    for m in bundle['graph']['Models']:
        register(m)
        for f in m['Fields']:
            register(f)
            for site in f.get('EmbeddedVia',()):
                register(site)
    for edge in [*bundle['graph']['Links'], *bundle['graph'].get('Conditional',[]), *bundle['extra']]:
        for part in (edge, *edge.get('And',())):
            register(part['Evidence'])
            for site in part.get('SourceLines',()):
                register(site)
    expected={(file,n) for file,nums in by_file.items() for n in nums}
    if slug in PINS:
        raw=(OUT/(slug+"-sites.json")).read_bytes()
        if sha256(raw).hexdigest()!=load(OUT/"manifest.json")["evidence"][slug]:
            _reject("source projection hash mismatch")
        rows=json.loads(raw)
    else:
        rows=snapshots.read(slug)["sites"]
    items={(f,n):(line,sha256(line.encode("utf8")).hexdigest()) for f,n,line in rows}
    if len(items)!=len(rows) or expected!=items.keys():
        _reject("evidence set mismatch")
    return MappingProxyType(items)


def _source(slug,sites):
    validate_args('source',{'sites':sites})
    allowed = _lines(slug)
    out = []
    for loc in sites:
        item = allowed.get((loc['File'],loc['Line']))
        if item is None:
            _reject('unregistered source coordinate')
        out.append(dict(**loc,Text=item[0],SHA256=item[1]))
    if slug in PINS:
        return dict(Status='ok', Commit=PINS[slug][4], Sites=out)
    return dict(Status='ok', IndexVersion=snapshots.version(slug), Sites=out)


def verify_source(slug,sites,answer):
    if not _equal(answer,_source(slug,sites)):
        _reject('source text or digest mismatch')
    return True


def verify_sites(registry,sites,returned):
    return verify_source(registry.slug,sites,returned)


class Registry:
    """Read-only adaptation of the existing lookup/describe/path tool contracts."""

    def __init__(self,slug,bundle=None):
        pinned = _pinned(slug)
        if bundle is not None and not _equal(bundle,pinned):
            _reject('bundle does not match pinned index')
        self.slug = slug
        self._bundle = pinned
        graph = pinned['graph']
        self._models = {m['Key']:m for m in graph['Models']}
        self._fields = _fields(pinned)
        self._names = defaultdict(set)
        self._words = defaultdict(list)
        self._select = selector(graph,pinned['extra'])
        for m in graph['Models']:
            for name in (m['Key'],m['Name'],m['Package']+'.'+m['Name']):
                self._names[name].add(m['Key'])
            for f in m['Fields']:
                for term in {f[x].casefold() for x in ('JSON','Column','Field') if f.get(x)}:
                    self._words[term].append(f)

    def _paths(self,start,end,question,via,direct,reverse):
        adj = defaultdict(list)
        for proof in self._select(question):
            a,b = proof.left,proof.right
            adj[a].append((b,proof))
            if a!=b:
                adj[b].append((a,proof))
        max_depth = 1 if direct or start==end else 6
        queue = deque([((start,),())])
        remaining = 24000
        choices = []
        truncated = False
        while queue:
            seq,steps = queue.popleft()
            if len(steps)>=max_depth:
                break
            for endpoint,proof in adj[seq[-1]]:
                remaining -= 1
                if remaining<0:
                    truncated = True
                    break
                if endpoint in seq and start!=end:
                    continue
                trial = steps+((seq[-1],endpoint,proof),)
                if endpoint==end:
                    if via and via not in seq:
                        continue
                    if len(choices)==5:
                        truncated = True
                        break
                    choices.append([_edge(self._bundle,self._fields,p,a,b,reverse)
                                    for a,b,p in trial])
                    max_depth = len(trial)
                elif len(trial)<max_depth:
                    queue.append(((*seq,endpoint),trial))
            if truncated:
                break
        if not choices:
            return dict(Status='unresolved' if truncated else 'missing',Truncated=truncated)
        return dict(Status='candidate',Path=choices[0],Alternatives=choices[1:],Truncated=truncated)

    def call(self,name,args):
        validate_args(name,args)
        if name=='source':
            return _source(self.slug,args['sites'])
        args = dict(args)
        for key in ('entity','target','via'):
            if key not in args:
                continue
            choices = self._names.get(args[key],())
            if not choices:
                return dict(Status='missing')
            if len(choices)>1:
                return dict(Status='clarify',Ambiguous=key,Options=sorted(choices))
            args[key] = next(iter(choices))
        entity = args.get('entity')
        if name=='describe':
            return dict(Status='ok',Fields=[_ref(f) for f in self._models[entity]['Fields']])
        if name=='path':
            validate_args(name,args)
            return self._paths(entity,args['target'],args.get('question',''),args.get('via'),
                               args.get('direct',False),args.get('reverse',False))
        matches = [_ref(f) for f in self._words.get(args['query'].casefold(),())
                   if not entity or f['Entity']==entity]
        if not matches:
            return dict(Status='missing')
        if len(matches)==1:
            return dict(Status='ok',Fields=matches)
        owners = sorted({f['Entity'] for f in matches})
        return dict(Status='clarify',Fields=matches,Ambiguous='entity' if len(owners)>1 else 'field',
                    Options=owners if len(owners)>1 else sorted(f['Field'] for f in matches))
