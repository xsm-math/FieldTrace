"""Runtime subset of FieldTrace refine27.agent."""
import re
from collections import defaultdict
from retrieval.network.guard import key, pair, family
from retrieval.network.route import Net as Previous, SELF, IDENT, answer, encode, joins, render, linked

def unique_columns(fields):
    """Resolve GORM index membership within a model. Composite/partial keys are not scalar unique keys."""
    unique=set()
    grouped=defaultdict(list)
    for f in fields:
        tag=re.search(r'(?:^|\s)gorm:"([^"]*)"',f.get('Tag',''))
        if not tag:continue
        for raw in tag[1].split(';'):
            k,_,v=raw.strip().partition(':')
            k=k.casefold()
            if k in ('unique','uniqueindex','unique_index') and not v:
                unique.add(key(f))
            if k not in ('uniqueindex','unique_index','index') or not v:continue
            parts=[x.strip().casefold() for x in v.split(',')]
            ok=(k!='index' or 'unique' in parts[1:]) and all(
                item=='unique' or re.fullmatch(r'priority:\d+|sort:(?:asc|desc)',item)
                for item in parts[1:])
            if parts[0]:grouped[parts[0]].append((f,ok))
    for members in grouped.values():
        if len(members)==1 and members[0][1]:unique.add(key(members[0][0]))
    return unique

def terms(name):
    return re.findall(r'[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z]+|[0-9]+',name)

def projection_hints(models):
    """Weak evidence only. Preserve explicit requests and fallback if the candidate list would be empty."""
    candidates={}
    if not models:return candidates
    tables=[m for m in models.values() if m.get('Table')]
    if len(tables)<len(models)/2:return candidates
    for k,m in models.items():
        if m.get('Registrations'):continue
        cols={f['Column'] for f in m['Fields']}
        primary=any(f.get('Primary')=='tag' for f in m['Fields'])
        if m.get('Table'):
            duplicates=[other for other in tables if other['Table']==m['Table'] and other['Key']!=k]
            if not primary and len(cols)<=4 and any(len(d['Fields'])>=2*len(cols) and
                    any(f.get('Primary')=='tag' for f in d['Fields']) for d in duplicates):
                candidates[k]='partial-table'
        elif re.search(r'(?:Info|Count|Summary|View|DTO|Result|Stats)$',m['Name']) or not primary:
            candidates[k]='unmapped-shape'
        elif len(cols)<=3 and any(cols<{f['Column'] for f in t['Fields']} for t in tables):
            candidates[k]='small-subset'
    return candidates

class Net(Previous):
    def __init__(self,g,**cards):
        super().__init__(g,**cards)
        self.weak=projection_hints(self.models)
        self.unique=set().union(*(unique_columns(m['Fields']) for m in self.models.values()))

    def prefer(self,names,q):
        original=list(names)
        explicit=set(IDENT.findall(q))
        if re.search(r'投影|查询结果|聚合结构|视图结构|返回结构',q):return original
        return [k for k in original if k not in self.weak or self.short[k] in explicit] or original

    def edge(self,a,b):
        old=super().edge(a,b)
        if old:return old
        if pair(a,b) in self.composite or key(a)==key(b):return
        if any(self.columns.get(key(f))!=[f] for f in (a,b)):return
        if any(self.fixed.get(key(f)) and key(t) not in self.fixed[key(f)] for f,t in [(a,b),(b,a)]):return
        if not family(a) or family(a)!=family(b):return
        for f,t in [(a,b),(b,a)]:
            if key(t) not in self.unique:continue
            if not self.matches(f,t):continue
            return dict(From=a,To=b,Validation='provisional',Kind='inferred',Rule='typed-unique-column',
                        Evidence=dict(File=t['File'],Line=t['Line']),
                        Support=[dict(File=x['File'],Line=x['Line'],Channel='schema',Rule='typed-unique-column') for x in (f,t)])

    def matches(self,f,t):
        col=f['Column']
        dest=t['Column']
        if col==dest:return bool(re.search(r'_(?:id|uid|uuid|key|code|no)$',col))
        if not col.endswith('_'+dest):return False
        prefix=col[:-len(dest)-1]
        pieces=[w.casefold() for w in terms(self.models[t['Entity']]['Name'])]
        if not pieces:return False
        return any(prefix=='_'.join(pieces[i:j]) for i in range(len(pieces)) for j in range(i+1,len(pieces)+1))

    def clues(self,x,y,known):
        """Rank directed key candidates only between consecutive fetched entities."""
        if x not in known or y not in known:return []
        hints={}
        for src,dst in [(x,y),(y,x)]:
            for fk in known[src]:
                for pk in known[dst]:
                    if not ((pk.get('Primary') and self.size[dst]==1) or key(pk) in self.unique):continue
                    if not self.matches(fk,pk) or not self.edge(fk,pk):continue
                    a,b=(fk,pk) if src==x else (pk,fk)
                    eq=self.short[x]+'.'+a['Column']+'='+self.short[y]+'.'+b['Column']
                    col,ref=fk['Column'],pk['Column']
                    stem=col[:-len(ref)-1]
                    owner='_'.join(w.casefold() for w in terms(self.models[dst]['Name']))
                    weight=100 if col==ref else 20*int(owner.endswith('_'+stem) or owner==stem)+len(stem)
                    hints[eq]=max(hints.get(eq,0),weight)
        return [eq for eq,w in hints.items() if w==max(hints.values())][:4]

    def decide(self,q,order,link):
        p=super().decide(q,order,link)
        p['prior_route']=p['route']
        p['pool']=self.prefer(p['pool'],q)
        strong=[a for a in p['anchors'] if a and a not in self.weak and a not in order]
        if link and order:
            if strong:p['route']='endpoint'
            elif len(order)==1 and not SELF.search(q):p['route']='gap'
            elif p['prior_route']=='via':p['route']='via'
            elif len(order)>=2 and len(set(order))==len(order):
                # Missing graph edges alone are not evidence of missing tables.
                p['route']='direct'
            elif SELF.search(q):p['route']='direct'
            elif p['route']=='endpoint':p['route']='direct'
        return p

    def constraints(self,q,order,known):
        if len(order)>1:return [order[0],order[-1]]
        if order and SELF.search(q):return [order[0],order[0]]
        return [x if x in known and x not in self.weak else None for x in self.endpoints(q)]
