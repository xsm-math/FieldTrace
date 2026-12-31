"""Schema provenance, independently witnessed single joins and bounded role inference."""
import re
from collections import defaultdict,Counter
from retrieval.network.retrieve import Net as Parent
from retrieval.network.search import snake,chain,SELF
from retrieval.network.guard import key,pair,family
from retrieval.network.refine import IDENT,joins

WIRE=re.compile(r'(^|/)(client|clients|sdk|api/client|dto|transport|response|request|viewmodel)(/|$)',re.I)
VIEW=re.compile(r'客户端|接口返回|传输对象|DTO|SDK|返回结构|请求结构',re.I)
SCOPE=re.compile(r'同一?租户|租户隔离|同一?范围|租户过滤|按租户|租户条件|限定租户|跨租户|复合|联合键|tenant_id|scope|隔离条件',re.I)
def identity(g):
    groups=defaultdict(list)
    refs=Counter()
    for e in g['Links']:
        for side in ['From','To']:
            refs[e[side]['Entity']]+=2 if e['Kind']=='declared' else 1
    for m in g['Models']:groups[m['Name']].append(m)
    demote={}
    for members in groups.values():
        if len(members)<2:continue
        candidates=[m for m in members if not WIRE.search(m.get('Package','')) and
                    (m.get('Registrations') or m.get('Table') or refs[m['Key']]>=2)]
        if len(candidates)!=1:continue
        target=candidates[0]
        for m in members:
            if (WIRE.search(m.get('Package','')) and not m.get('Registrations') and not m.get('Table')
                    and not refs[m['Key']]):
                demote[m['Key']]=target['Key']
    return demote

def site(e):
    w=e.get('Evidence') or {}
    return w.get('File'),w.get('Line')

class Net(Parent):
    def __init__(self,g,**kw):
        self.redirect=identity(g)
        self.scope=defaultdict(list)
        self.single={}
        for e in g['Links']:
            if e.get('And'):
                for part in [e]+e['And']:
                    self.scope[pair(part['From'],part['To'])].append(e)
        for e in g['Links']:
            k=pair(e['From'],e['To'])
            if k not in self.scope or e.get('And') or e.get('Rule')!='sql-equality':continue
            if all(site(e)) and all(site(e)!=site(comp) for comp in self.scope[k]):
                self.single[k]=e
        super().__init__(g,**kw)
        self.weak.update({k:'transport-copy' for k in self.redirect})
        # Consider a qualified role prefix only when the target type is unambiguous.
        owners=defaultdict(list)
        for k,m in self.models.items():
            if k in self.weak:continue
            for f in m['Fields']:
                if f.get('Primary') and self.size[k]==1 and f['Column']=='id':
                    owners[snake(m['Name'])+'_id'].append(f)
        for x,m in self.models.items():
            if x in self.weak:continue
            for f in m['Fields']:
                tokens=f['Column'].split('_')
                targets=[owners['_'.join(tokens[i:])] for i in range(1,len(tokens)-1)
                         if '_'.join(tokens[i:]) in owners]
                if not targets or len(targets[0])!=1:continue
                t=targets[0][0]
                edge=self.edge(f,t)
                if not edge:continue
                for a,b in ((f,t),(t,f)):
                    u,v=a['Entity'],b['Entity']
                    self.arcs[u][key(a),key(b)]=dict(edge,From=a,To=b)
                    if u!=v:self.relations[u].add(v)
        self.parallel=Counter((x,e['To']['Entity']) for x,entries in self.arcs.items()
                              for e in entries.values() if x!=e['To']['Entity'])

    def prefer(self,names,q):
        names=list(names)
        if VIEW.search(q):
            explicit=[k for k in names if k in self.redirect]
            if explicit:return [k for k in names if k not in {self.redirect[x] for x in explicit}]
        return super().prefer(names,q)

    def edge(self,a,b):
        k=pair(a,b)
        if any(f['Entity'] in self.redirect for f in (a,b)):return None
        if any(self.columns.get(key(f))!=[f] for f in (a,b)):return None
        if any(self.fixed.get(key(f)) and key(t) not in self.fixed[key(f)] for f,t in [(a,b),(b,a)]):return None
        if k in self.single:
            if family(a)!=family(b):return None
            return dict(self.single[k],From=a,To=b,Validation='indexed',
                        AlternateScopes=[dict(site=e['Evidence'],conditions=joins([e]+e['And'])) for e in self.scope[k]])
        old=super().edge(a,b)
        if old or k in self.composite:return old
        if not family(a) or family(a)!=family(b):return None
        for f,t in [(a,b),(b,a)]:
            if not t.get('Primary') or self.size[t['Entity']]!=1 or t['Column']!='id':continue
            name=self.models[t['Entity']]['Name']
            suffix='_'+snake(name)+'_id'
            c=f['Column']
            if not c.endswith(suffix) or f.get('Primary'):continue
            prefix=c[:-len(suffix)]
            if f['Entity']==t['Entity']:
                if prefix!='parent':continue
            elif not (prefix.endswith('_by') or (f.get('Note') and re.search(r'\b'+re.escape(name)+r'\b',f['Note']['Text'],re.I))):
                continue
            if len([x for x in self.owners[name] if x not in self.redirect])!=1:continue
            loc=dict(File=f['File'],Line=f['Line'])
            return dict(From=a,To=b,Kind='inferred',Rule='qualified-role-key',Validation='provisional',
                        Evidence=loc,Support=[dict(loc,Channel='schema',Rule='qualified-role-key')])

    def validate_intent(self,path,q,ends):
        checked,why=super().validate_intent(path,q,ends)
        if checked and SCOPE.search(q):
            nodes=set(chain(checked))
            if any({e['From']['Entity'],e['To']['Entity']}<=nodes
                   for group in self.scope.values() for e in group):return None,'scope'
        return checked,why

    def owner_hint(self,part,allowed,partial=False):
        hits=[]
        for k in allowed:
            for label in self.index[k][0]:
                if len(label)<2:continue
                if part==label:hits.append((3,k))
                elif partial and len(part)>=2 and label.endswith(part):hits.append((1,k))
        if not hits:return None
        best=max(x for x,k in hits)
        keys={k for x,k in hits if x==best}
        return next(iter(keys)) if len(keys)==1 else None

    def ground(self,q,order,link,names):
        """Bind explicit noun phrases to catalog labels; do not infer an owner from a mere prefix."""
        route=list(order)
        text=re.sub(r'^(?:从|由|在|请问|一个|某个)+','',q.split('，')[0])
        if link:
            head=re.split(r'反查|查到|找到|经过|通过|经由|经|借助|追溯到',text)[0]
            head=re.sub(r'(?:记录|直接)$','',head)
            lead=self.owner_hint(head,names)
            if lead and route and lead not in route[1:]:route[0]=lead
            tail=re.split(r'查到|找到|反查|关联到|追溯到',text)[-1]
            if len(route)==1 and not SELF.search(q) and tail!=text:
                options={k for k in self.relations[route[0]] if k in names and
                         any(len(w)>=2 and tail.endswith(w) for w in self.index[k][0])}
                if len(options)==1:route+=sorted(options)
        else:
            match=re.match('(.{2,8}?)(?:中|里|对|自身|本身|最多|已经)',text)
            if match:
                lead=self.owner_hint(match[1],names,True)
                if lead:route=[lead]
        return route

    def risk(self,path):
        return any(self.parallel[e['From']['Entity'],e['To']['Entity']]>1 for e in path)

    def role_notes(self,found):
        hints={}
        for _,path in found:
            for e in path:
                if not self.risk([e]):continue
                a,b=e['From'],e['To']
                if a.get('Primary'):a,b=b,a
                label=self.short[a['Entity']]+'.'+a['Column']
                names=self.cards.get('roles',{}).get(key(a)+'='+key(b),[])
                hints[label]=[names,(a.get('Note') or {}).get('Text','')[:90]]
        return hints
