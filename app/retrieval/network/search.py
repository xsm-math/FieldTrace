"""Bounded, schema-backed retrieval. This module has no benchmark or model dependency."""
from collections import defaultdict
import re
from retrieval.network.refine import Net as Base, SELF, terms, key, pair, family, joins
from retrieval.network.recall import grams

VIA=re.compile(r'经过|通过|经由|经.+(?:到|查|找)|借助')
BEAM=48
LIMIT=6
TOP=5

def snake(name):
    return '_'.join(w.lower() for w in terms(name))

def chain(path):
    return [path[0]['From']['Entity']]+[e['To']['Entity'] for e in path]

def in_sequence(wanted,actual):
    it=iter(actual)
    return all(k in it for k in wanted)

def ungrounded_bridge(path,order):
    # Joining two fact tables on a shared dimension alone creates a fan-out.
    return any(key(a['To'])==key(b['From']) and a['To'].get('Primary')
               and a['To']['Entity'] not in order for a,b in zip(path,path[1:]))

def evidence(e):
    return sorted(set(x['Channel'] for x in e.get('Support',[])))

class Net(Base):
    def __init__(self,g,**cards):
        super().__init__(g,**cards)
        self.arcs=defaultdict(dict)
        self.signals=defaultdict(set)
        self.lex={}
        self.relations=defaultdict(set)
        owners=defaultdict(list)
        unique=defaultdict(list)
        for x,m in self.models.items():
            cols=[f['Column'] for f in m['Fields']]
            self.lex[x]={self.short[x].lower(),snake(m['Name']),*cols}
            ctx=m.get('Context',[])
            text=' '.join(v.get('Method','')+' '+(v.get('Note') or {}).get('Text','')[:120] for v in ctx[:24])
            self.signals[x].update(grams(text.lower()))
            for f in m['Fields']:
                if key(f) in self.unique:unique[f['Column']].append(f)
                if f.get('Primary') and self.size[x]==1 or key(f) in self.unique:
                    words=snake(m['Name']).split('_')
                    for j in range(len(words)):
                        owners['_'.join(words[j:])+'_'+f['Column']].append(f)
                    if len(words)>1 and f['Column']!='id':
                        owners[words[0]+'_'+f['Column']].append(f)
        for v in g.get('Calls',[]):
            self.signals[v['Target']].update(grams((v['Caller']+' '+v['Callee']).lower()))
        def insert(a,b):
            edge=self.edge(a,b)
            if not edge:return
            for f,t in ((a,b),(b,a)):
                x,y=f['Entity'],t['Entity']
                self.arcs[x][(key(f),key(t))]=dict(edge,From=f,To=t)
                if x!=y:self.relations[x].add(y)
        for e in self.by_pair.values():insert(e['From'],e['To'])
        # Join on an exact unique business key or a qualified scalar key. No Cartesian field scan.
        hierarchies=[t for m in self.models.values() if any(f['Column']=='parent_id' for f in m['Fields'])
                     for t in m['Fields'] if t.get('Primary') and t['Column']=='id']
        for x,m in self.models.items():
            for f in m['Fields']:
                c=f['Column']
                for t in owners[c]+unique[c]:
                    if x!=t['Entity'] and self.matches(f,t):insert(f,t)
                if c=='parent_id':
                    for t in hierarchies:
                        if x==t['Entity'] or (len(hierarchies)<=12 and t['Entity'] not in self.weak):
                            insert(f,t)
        for x,edges in self.arcs.items():
            for e in edges.values():
                if 'sql' in evidence(e):
                    self.signals[x].update(grams(' '.join(s.get('Method','') for s in e['Support']).lower()))

    def edge(self,a,b):
        e=super().edge(a,b)
        if not e or e['Kind']=='declared':return e
        if family(a) and family(b) and family(a)!=family(b):return None
        if e['Validation']=='indexed':return e
        for f,t in ((a,b),(b,a)):
            if not (key(t) in self.unique or t.get('Primary') and self.size[t['Entity']]==1):continue
            if f['Column']=='parent_id' and t['Column']=='id' and 'parent_id' in {
                    c['Column'] for c in self.models[t['Entity']]['Fields']}:return e
            if self.matches(f,t):
                dest=snake(self.models[t['Entity']]['Name'])
                stem=f['Column'][:-len(t['Column'])-1]
                if f['Column']==t['Column'] or dest==stem or dest.endswith('_'+stem):return e
                if t['Column']!='id' and dest.startswith(stem+'_'):return e
        return None

    def decide(self,q,order,link):
        p=super().decide(q,order,link)
        first=p['first']
        tokens=grams(q.lower())
        ids=set(re.findall('[a-z0-9_]+',q.lower()))
        features={}
        for k in self.models:
            labels,_,words,support=self.index[k]
            parts=dict(name=10*len(ids & self.lex[k]),label=max([len(w) for w in labels if w in q]+[0])*3,
                       text=min(10,len(words & tokens)),comment=min(6,len(tokens & support)),
                       usage=min(5,len(tokens & self.signals[k])),
                       graph=min(2,len(set(first)&self.relations[k]))*3 if link else 0)
            features[k]=parts
        ranked=sorted((k for k in self.models if k not in first and k not in self.weak),
                      key=lambda k:(-sum(features[k].values()),k))
        p['signals']={k:features[k] for k in first+ranked[:6]}
        gaps=[(x,y) for x,y in zip(order,order[1:]) if x!=y and y not in self.relations[x]]
        bridge={k for x,y in gaps for k in self.relations[x]&self.relations[y] if k not in first}
        bridges=[k for k in ranked if k in bridge][:4]
        outside=[k for k in p['anchors'] if k and k not in self.weak and k not in first]
        if link:
            if any(k in self.weak for k in first) and not any(self.short[k] in q for k in self.weak):
                p['route']='shape'
            elif gaps and p['route']=='direct':
                p['route']='bridge' if bridges else 'gap'
            elif len(order)>1 and p['route']=='direct' and not SELF.search(q):
                # A relation row as destination may be missing a final object.
                end=order[-1]
                tail=re.split('查到|找到|关联到|追溯到|连接到|反查到',q)[-1].split('，')[0]
                if tail!=q.split('，')[0] and len(self.relations[end])>=2:
                    if any(k in self.relations[end] and any(w in tail and len(w)>=2 for w in self.index[k][0])
                           for k in ranked[:8]) and not any(w in tail for w in self.index[end][0]):
                        p['route']='rival'
        if link and SELF.search(q) and len(set(order))==1 and not any(
                e['To']['Entity']==order[0] for e in self.arcs[order[0]].values()):
            p['route']='gap'
        p['gaps']=[list(v) for v in gaps]
        p['bridges']=bridges
        p['pool']=list(dict.fromkeys(outside+bridges+ranked[:6]+p['pool']+ranked))[:32]
        return p

    def assess(self,path,order,q):
        nodes=chain(path)
        role=0
        source=0
        keyscore=0
        lexical=0
        terms_q=grams(q)
        for x in set(nodes):
            lexical+=min(4,len(self.index[x][2]&terms_q))+min(2,len(self.signals[x]&terms_q))
        for e in path:
            a,b=e['From'],e['To']
            ch=evidence(e)
            source+=9 if e['Kind']=='declared' else 6 if 'sql' in ch else 4 if 'call' in ch else 2 if e['Validation']=='indexed' else 0
            keyscore+=3 if family(a) and family(a)==family(b) else 0
            for f,t in [(a,b),(b,a)]:
                if t.get('Primary') or key(t) in self.unique:
                    if f['Column']==t['Column']:role+=7
                    elif self.matches(f,t):
                        stem=f['Column'][:-len(t['Column'])-1]
                        role+=min(9,3+len(stem)//2)
                    elif f['Column']=='parent_id':
                        role+=3
                        if re.search('所在|所属|归属|查到父',q):role+=4 if f==a else -4
            descriptors=self.cards.get('roles',{}).get(joins([e]),[])
            role+=min(3,sum(len(grams(w)&terms_q) for w in descriptors))
        n=len(path)
        parts=dict(semantic=min(12,lexical),schema=round(keyscore/n,3),evidence=round(source/n,3),
                   column_role=round(role/n,3),intent=24 if nodes==order else 12 if in_sequence(order,nodes) else 0,
                   penalty=-4*n-9*len(set(order)-set(nodes))-5*len(set(nodes)-set(order)))
        return dict(score=round(sum(parts.values()),3),parts=parts,entities=nodes,joins=joins(path),
                    sources=[dict(kind=e['Kind'],rule=e['Rule'],channels=evidence(e),site=e['Evidence']) for e in path])

    def search(self,q,order,known,ends):
        """Enumerate parallel columns, longer bridges and both self directions. Use only observed fields."""
        if not all(k in known for k in ends):return [],False
        start,goal=ends
        seen=set()
        found=[]
        frontier=[([start],[])]
        truncated=False
        via=bool(VIA.search(q))
        for _ in range(LIMIT):
            pending=[]
            for nodes,path in frontier:
                for edge in self.arcs[nodes[-1]].values():
                    a,b=edge['From'],edge['To']
                    x,y=a['Entity'],b['Entity']
                    if a not in known[x] or b not in known.get(y,[]):continue
                    if edge['Validation']=='provisional' and 'parent_id' in (a['Column'],b['Column']):
                        if x!=y and (x,y) not in zip(order,order[1:]):continue
                        if x!=y and not re.search('父|层级|目录|归属|树|节点|parent',q,re.I):continue
                    if y in nodes and not (not path and start==goal==y and SELF.search(q)):continue
                    nxt=path+[edge]
                    route=nodes+[y]
                    if y!=goal:
                        if start!=goal:pending.append((route,nxt))
                        continue
                    if via and len(order)>2 and not in_sequence(order,route):continue
                    if ungrounded_bridge(nxt,order):continue
                    checked,_=self.validate_intent(nxt,q,ends)
                    if not checked or joins(checked) in seen:continue
                    seen.add(joins(checked))
                    found.append((self.assess(checked,order,q),checked))
            if not pending:break
            if len(pending)>BEAM:
                truncated=True
                pending.sort(key=lambda v:(-self.assess(v[1],order[:len(v[0])],q)['score'],joins(v[1])))
            frontier=pending[:BEAM]
        found.sort(key=lambda v:(-v[0]['score'],v[0]['joins']))
        return found[:TOP],truncated or len(found)>TOP
