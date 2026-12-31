"""Runtime subset of FieldTrace recall27.agent."""
from collections import Counter, defaultdict
from math import log
from retrieval.network.guard import Net as Base, IDENT, LINK, answer, encode, joins, render

def grams(s):
    return {s[i:i+n] for n in (2,3) for i in range(len(s)-n+1)}

class Net(Base):
    def __init__(self,g,**cards):
        super().__init__(g,**cards)
        self.adj=defaultdict(set)
        for e in self.by_pair.values():
            a,b=e['From']['Entity'],e['To']['Entity']
            if a!=b and a in self.models and b in self.models:
                self.adj[a].add(b)
                self.adj[b].add(a)
        self.index={}
        self.freq=Counter()
        for k,m in self.models.items():
            terms=[w for w in cards['words'].get(k,[]) if w and w!=cards['actions'].get(k)]
            desc=cards['phrases'].get(k,'')
            text=' '.join((f.get('Note') or {}).get('Text','')[:60] for f in m['Fields'])
            tokens=grams(' '.join(terms))
            support=grams(desc+' '+text)
            self.freq.update(tokens|support)
            self.index[k]=(terms,desc,tokens,support)

    def expand(self,q,first,link):
        tokens=grams(q)
        score={}
        anchors=set(first)
        exact={}
        connectors=[]
        for k,(terms,desc,words,support) in self.index.items():
            matches=[w for w in terms if w in q]
            exact[k]=max(map(len,matches),default=0)
            def weight(t):return (len(t)-1)*log((len(self.models)+1)/self.freq[t])
            # Sort before floating point accumulation: replay must not depend on PYTHONHASHSEED.
            lexical=sum(weight(t) for t in sorted(words & tokens))
            evidence=sum(weight(t) for t in sorted((support-words)&tokens))
            near=self.adj[k]&anchors if link else set()
            bridge=any(a!=b and b not in self.adj[a] for a in near for b in near)
            if bridge and k not in anchors:connectors.append(k)
            score[k]=round(lexical+0.42*evidence+4*exact[k]+(8 if bridge else 2 if near else 0),4)
        rank=sorted(set(self.models)-anchors,key=lambda k:(-score[k],k))
        top=rank[0] if rank else None
        gap=not first or (link and (len(first)<2 or any(not self.adj[k]&anchors for k in first)))
        rival=bool(top and score[top]>0 and
                   (exact[top] or score[top]>=0.36*max([score[k] for k in first]+[1])))
        heads={w for k in first for w in self.index[k][0][:1] if w in q}
        specialized=any(w!=head and w.endswith(head) for k in rank[:5]
                        for w in self.index[k][0][:1] for head in heads)
        certain=first and all(exact[k] for k in first) and not specialized
        route=('repair' if gap else 'bridge' if link and connectors else 'compete' if rival
               else 'verify' if not certain or len(first)>2 else 'direct')
        bridges=sorted(connectors,key=lambda k:(-score[k],k))
        # Reserve candidates for connectors even when lexical scores are small.
        pool=list(dict.fromkeys(bridges[:4]+rank))
        return dict(route=route,first=first,bridges=bridges[:4],pool=pool[:32],
                    ranks=[[k,score[k]] for k in rank[:8]],added=[],reviewed=[])

    def menu(self,q,plan,known):
        menu={}
        for k in plan['first']+plan['pool']:
            terms,desc,_,_=self.index[k]
            cols=[f['Column'] for f in self.models[k]['Fields'] if f['Column'] not in ('id','created_at','updated_at','deleted_at')]
            keys=[s for s in cols if s.endswith(('_id','_key','_uuid'))]
            row=['/'.join(terms[:2]),desc,','.join(dict.fromkeys(keys[:4]+cols[:5]))[:90],
                 sorted(self.adj[k]&set(known))[:4]]
            if len(encode(menu))+len(encode(row))+len(k)>2950:break
            menu[k]=row
        return dict(question=q,fetched=list(known),options=menu)
