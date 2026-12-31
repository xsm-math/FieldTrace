"""Runtime subset of FieldTrace flow5.agent."""
import re
from collections import defaultdict
from retrieval.network import bridge
from retrieval.network.retrieve import Options
from adapters.catalog import require
LINK=re.compile('串表|连接|哪[组两]字段|哪[两些]列|字段连|等式|路径呢|链路|相等|反向查')
ROOT=re.compile('根(?:节点|评论|记录|对象|行|帖|目录)')
PARENT=re.compile('直接父|父评|子评|被回复|直系父|直接子|上级|父节点|父级|父文件|父目录|上一级')
SCOPE={'site':r'同一?站点|本站|同站内','tenant':r'同一?租户|本租户','org':r'同一?组织|本组织'}

def direction(q):
    if PARENT.search(q):
        if re.search(r'被回复|父.{0,10}(?:子|跟帖)|查直接子',q):return 'parent',-1
        return 'parent',bridge.direction(q) or 1
    m=ROOT.search(re.sub('非根','',q))
    if m:
        return 'root',-1 if re.search('根.{0,16}(?:非根|下的|子孙|后代)',q) else 1
    return 'parent',bridge.direction(q)

def flipped(e,rev):
    if not rev:return dict(e)
    v=dict(e,From=e['To'],To=e['From'])
    if e.get('And'):v['And']=[flipped(t,True) for t in e['And']]
    return v

def bind(e,q):
    e=dict(e)
    conditions=e.get('And',[])
    if not conditions:return e
    if re.search('不同|跨站|跨租户|跨组织|不限|未限定|未过滤',q):return e
    for c in conditions:
        col=c['From']['Column']
        if col!=c['To']['Column'] or not re.search(SCOPE.get(col.split('_')[0],r'(?!)'),q):return e
    e['Bound']=e.pop('And')
    e['BoundBy']='explicit equal scope'
    return e

class Network(bridge.Net):
    def __init__(self,g,extras,catalog):
        super().__init__(g,options=Options(),**require(catalog))
        self.links=defaultdict(list)
        self.recursive=defaultdict(dict)
        self.edges=[]
        self.extra=extras
        for e in g['Links']+g.get('Conditional',[])+extras:
            a,b=e['From'],e['To']
            x,y=a['Entity'],b['Entity']
            if x==y:
                if e.get('Role') or e['Rule']=='parent-self':self.recursive[x][e.get('Role','parent')]=e
                continue
            self.links[x,y].append(e)
            self.links[y,x].append(flipped(e,True))
            self.edges.append(x+'.'+a['Column']+'='+y+'.'+b['Column']+(' [composite]' if e.get('And') else '')+(' [conditional]' if e.get('When') else ''))
            if e in extras and e.get('When'):self.conditions[x].append(e)
        self.enriched=bool(extras or self.restricted)

    def exact(self,x):
        if isinstance(x,str) and '.' in x and len(set(x.split('.')))==1:x=x.split('.')[0]
        return super().exact(x)

    def path(self,nodes,q):
        role,d=direction(q)
        out=[]
        for i,(x,y) in enumerate(zip(nodes,nodes[1:])):
            if x==y:
                e=self.recursive[x].get(role)
                if not e or not d:return [],'recursive_role'
                edge=dict(flipped(e,d<0),Aliases=[f't{i}',f't{i+1}'])
            else:
                choices=self.links.get((x,y),[])
                if len(choices)>1:
                    choices=[e for e in choices if any(e[k]['Column']!='id' and e[k]['Column'] in q for k in ('From','To'))]
                if len(choices)!=1:return [],'gap'
                edge=bind(choices[0],q)
                if edge.get('When'):
                    guard=edge['When']
                    owner=guard['Field']['Entity']
                    target=x if owner==y else y
                    other=nodes[i+2] if owner==x and i+2<len(nodes) else nodes[i-1] if owner==y and i else None
                    if 'In' in guard:
                        # A target must be named explicitly, not merely reachable via the actor.
                        words=self.words4[target]+[v.split('_')[0] for v in guard['In']]
                        names={v[:2] for v in words if len(v)>=2 and re.match('[一-鿿]',v)}
                        if not any(w in q for w in names.union(words) if len(w)>1):return [],'unnamed branch'
                    elif not self.branch_ok(owner,target,q,other):return [],'branch'
            out.append(edge)
        return out,'ok'

    def normalize5(self,route,q):
        if not isinstance(route,list) or len(route)>7:return []
        role,d=direction(q)
        seq=[]
        for item in route:
            k=self.exact(item)
            if not k:return []
            if seq and seq[-1]==k and not (d and role in self.recursive.get(k,{})):continue
            seq.append(k)
        targets=[k for k in dict.fromkeys(seq) if role in self.recursive.get(k,{})]
        if d and len(targets)==1 and seq.count(targets[0])==1:seq.insert(seq.index(targets[0]),targets[0])
        if len(seq)>7 or len(seq)<2:return []
        for k in set(seq):
            if seq.count(k)>1 and not (seq.count(k)==2 and seq[seq.index(k)+1]==k and d and k in targets):return []
        return seq

def verify(path,known):
    for e in path:
        for pair in [e]+e.get('And',[])+e.get('Bound',[]):
            for f in [pair['From'],pair['To']]:
                if f not in known.get(f['Entity'],[]):return False
        if e.get('When'):
            f=e['When']['Field']
            if f not in known.get(f['Entity'],[]):return False
    return True
