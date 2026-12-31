"""Runtime subset of FieldTrace flow7.agent."""
import re
from collections import defaultdict
from retrieval.network import bridge
from . import binding
from . import canonical
EXACT=re.compile(r'直接(?:定位|关联|连表|连接)|不经过|不从|不用|排除|跳过|不要经过')

def direction(q):
    role,d=binding.direction(q)
    if re.search(r'父.{0,12}(?:子|下级)|查直接子',q):return 'parent',-1
    if re.search(r'父|上一级|上级',q):return 'parent',1
    return role,d

def clean(txt):
    return re.sub(r'\s+',' ',txt).strip()[:24]

class Network(canonical.Network):
    def __init__(self,g,extras,catalog):
        super().__init__(g,extras,catalog)
        # The comparison arm uses the same immutable snapshot and generated catalog.
        self.legacy=canonical.Network(g,extras,catalog)
        self.adj=defaultdict(set)
        self.deferred=defaultdict(list)
        for a,b in self.links:
            self.adj[a].add(b)
            for e in self.links[a,b]:
                if e.get('SourceLines') and e['Kind']=='inferred':
                    self.deferred[a,b].append(e)
        self.bridges=set()
        self.names={}
        for k,m in self.models.items():
            info=self.cards['phrases'].get(k) or self.cards['words'][k][0] or self.menu[k]
            cols=[f['Column'] for f in m['Fields'] if f['Column'] not in ('created_at','updated_at','deleted_at','id')]
            if len(self.adj[k])==2 and len(cols)==2 and all(c.endswith('_id') for c in cols):
                self.bridges.add(k)
                info='多对多绑定行 '+info
            self.names[k]=clean(info)
        # Stable order allows llama.cpp to reuse the common prefix across route queries.
        self.routes={}
        for k in sorted(self.models):
            links=sorted(self.adj[k])
            if self.recursive.get(k):links.append(k)
            if self.adj[k] or self.recursive.get(k):
                self.routes[k]=self.names[k]+(' ↔ '+','.join(links) if links else '')
        self.field_cards={}
        for k,m in self.models.items():
            self.field_cards[k]=' '.join(f['Column']+('('+bridge.note(f)[:22]+')' if bridge.note(f) else '')
                for f in m['Fields'] if not f.get('EmbeddedVia') or f['Column'] not in ('id','created_at','updated_at','deleted_at'))
        self.roles={k:self.names[k] for k in sorted(self.models)}

    def ranked(self,q,pool):
        anchors=[k for k in self.mentions(q) if k in pool]
        ranks=[v['key'] for v in self.hybrid.rank(q,self.models,anchors) if v['key'] in pool]
        return list(dict.fromkeys(anchors+ranks+sorted(pool)))

    def directory(self,q):
        keys=self.ranked(q,self.models)
        result={}
        budget=2650
        for k in keys:
            s=self.field_cards[k]
            if len(k)+len(s)>budget and len(result)>=4:continue
            result[k]=s[:900]
            budget-=len(k)+len(result[k])+len(self.names[k])
            if len(result)>=9:break
        return result

    def resolve(self,nodes,q):
        edges=[]
        for i,(a,b) in enumerate(zip(nodes,nodes[1:])):
            if a==b:
                role,d=direction(q)
                e=self.recursive.get(a,{}).get(role)
                if not e or not d:return [],'recursive_role'
                edges.append(dict(binding.flipped(e,d<0),Aliases=[f't{i}',f't{i+1}']))
            else:
                e,why=super().path([a,b],q)
                if not e:
                    opts=self.deferred.get((a,b),[])
                    if (why!='gap' or len(opts)<2 or len(opts)!=len(self.links[a,b]) or
                        any(x.get('When') or x.get('And') for x in opts)):return [],why
                    e=[dict(opts[0],Pending=True)]
                edges.extend(e)
        return edges,'ok'

    def confirm(self,edges,ask,p):
        """Use the column-level evidence store only for business-code links.
        A single corroborated pair needs no second call. If several candidates
        survive, accept only a proposal supported by a matching source site."""
        for i,e in enumerate(edges):
            a,b=e['From']['Entity'],e['To']['Entity']
            candidates=self.deferred.get((a,b),[])
            if not candidates:continue
            valid={(v['From']['Column'],v['To']['Column']):v for v in candidates
                   if any(x.get('Text') and x.get('Line',0)>0 and x.get('File') for x in v['SourceLines'])}
            p.setdefault('evidence_queries',[]).append([a,b,len(valid)])
            key=(e['From']['Column'],e['To']['Column'])
            if key not in valid:return False
            if len(valid)>1:
                if p['retry']:return False
                p['retry']=True
                result=ask('根据问题与代码证据选择一对物理列，仅返回 {"from":"起点列","to":"终点列"}，无依据返回空对象。',
                         dict(question=p['question'],endpoints=[a,b],proof=[(pair,v['SourceLines']) for pair,v in valid.items()]))
                proposed=(result.get('from'),result.get('to'))
                if not all(isinstance(x,str) for x in proposed) or proposed not in valid:return False
                if not e.get('Pending') and proposed!=key:return False
                edges[i]=valid[proposed]
            elif e.get('Pending'):return False
        return True

    def expansion(self,a,b,blocked,q):
        """Resolve only a unique, witnessed bridge. Never manufacture a column pair."""
        if a==b or (a,b) in self.links or EXACT.search(q):return []
        near=sorted((self.adj.get(a,set()) & self.adj.get(b,set()))-blocked)
        possible=[]
        anchors=self.mentions(q)
        for x in near:
            if x not in self.bridges and x not in anchors:continue
            if self.resolve([a,x,b],q)[0]:possible.append(x)
        return possible if len(possible)==1 else []

    def route(self,raw,q,meta):
        if not isinstance(raw,list) or len(raw)>7:return []
        seq=[self.exact(k) for k in raw]
        if not all(seq):return []
        if not seq:return []
        role,d=direction(q)
        if not d:
            seq=[x for i,x in enumerate(seq) if not i or x!=seq[i-1]]
        elif not any(a==b for a,b in zip(seq,seq[1:])):
            found=[k for k in seq if role in self.recursive.get(k,{})]
            if len(found)==1:seq.insert(seq.index(found[0]),found[0])
        if len(seq)<2 or len(seq)>7:return []
        if any(seq.count(k)>1 and not (d and seq.count(k)==2 and seq[seq.index(k)+1]==k) for k in set(seq)):return []
        if not d:
            grounded=self.normalize5(seq,q)
            if grounded:seq=grounded
        out=[seq[0]]
        for a,b in zip(seq,seq[1:]):
            middle=self.expansion(a,b,set(seq)|set(out),q)
            if middle:
                meta.setdefault('expanded',[]).extend(middle)
                out.extend(middle)
            out.append(b)
        if len(out)>7:return []
        return out
