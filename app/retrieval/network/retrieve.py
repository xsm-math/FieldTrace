"""A local index over frozen schema cards. No benchmark-specific terms or labels."""
import re,math
from collections import Counter,defaultdict
from dataclasses import dataclass,asdict
from hashlib import sha256
from retrieval.network.search import Net as Ranked,SELF
from retrieval.network.refine import IDENT,encode

@dataclass(frozen=True)
class Options:
    prune:bool=True
    compact:bool=True
    prefix:bool=True
    review:bool=True
    hybrid:bool=True

def grams(text):
    for block in re.findall(r'[\u4e00-\u9fff]+|[a-z0-9_]+',text.lower()):
        if block.isascii():
            yield block
        else:
            for size in (2,3):
                for i in range(len(block)-size+1):yield block[i:i+size]

def norm(v):
    return math.sqrt(sum(x*x for x in v.values())) or 1

class Index:
    def __init__(self,n):
        self.net=n
        self.docs={}
        self.labels={}
        self.vectors={}
        self.post=defaultdict(list)
        self.df=Counter()
        for k in sorted(n.models):
            m=n.models[k]
            labels=list(dict.fromkeys([n.short[k]]+n.index[k][0]))
            self.labels[k]=labels
            context=[n.index[k][1]]+[(f.get('Note') or {}).get('Text','')[:64] for f in m['Fields']]
            words=Counter(grams(' '.join(labels*3+context+sorted(n.lex[k]))))
            self.docs[k]=words
            self.df.update(words.keys())
            for t in words:self.post[t].append(k)
        size=max(1,len(self.docs))
        self.avg=sum(map(lambda c:sum(c.values()),self.docs.values()))/size or 1
        self.idf={t:math.log(1+(size-f+.5)/(f+.5)) for t,f in self.df.items()}
        self.length={k:sum(v.values()) for k,v in self.docs.items()}
        for k,v in self.docs.items():
            weighted={t:self.idf[t]*(1+math.log(f)) for t,f in v.items()}
            length=norm(weighted)
            self.vectors[k]={t:x/length for t,x in weighted.items()}

    def rank(self,text,allowed,anchors=()):
        allowed=set(allowed)
        ids=set(IDENT.findall(text))
        q={t:self.idf[t] for t in sorted(set(grams(text))) if t in self.idf}
        length=norm(q)
        hits=sorted({k for t in q for k in self.post[t]}&allowed)
        scored=[]
        for k in hits:
            words=self.docs[k]
            bm=cos=0
            for t,weight in q.items():
                tf=words[t]
                bm+=weight*tf*2.2/(tf+1.2*(.55+.45*self.length[k]/self.avg))
                cos+=weight*self.vectors[k].get(t,0)/length
            # Matched aliases share the owner's semantic dimension. A common
            # suffix alone is weak, especially on relation and history tables.
            explicit=self.net.short[k] in ids
            aliases=[a for a in self.labels[k][1:] if len(a)>1]
            exact=max([len(a) for a in aliases if a in text]+[0])
            suffix=sum(1 for a in aliases if len(a)>=3 and a[-2:] in text)
            overlap=max((len(set(grams(a))&q.keys()) for a in aliases),default=0)
            signal=12*explicit+3*min(6,exact)+min(4,2*suffix)+min(4,overlap)
            graph=2*min(2,len(set(anchors)&self.net.relations[k]))
            score=signal+min(10,bm*.55)+cos*8+graph
            scored.append(dict(key=k,score=round(score,4),bm25=round(bm,4),cos=round(cos,4),
                               exact=exact,suffix=suffix,explicit=explicit,graph=graph))
        return sorted(scored,key=lambda r:(-r['score'],r['key']))

    def propose(self,q,allowed,link):
        short=q.split('，')[0]
        if link and SELF.search(q):
            parts=[short,short]
        elif link:
            parts=re.split(r'反查到|反查|查到|找到|追溯到|关联到|连接到|连到|查出|追到',short)
            if len(parts)!=2:return [],[]
            left=re.split('经过|经由|通过|借助|经',parts[0])
            parts=left[:1]+[s for v in left[1:] for s in re.split('、|和|与',v)]+parts[1:]
        else:parts=[q]
        if len(parts)>7:return [],[]
        order=[]
        audit=[]
        for pos,part in enumerate(parts):
            if link and pos==len(parts)-1 and not SELF.search(q):
                # Prefer the head noun after a possessive clause. Keep both if not confident.
                tail=re.split('的|归属|所属|所在',part)[-1]
                if len(tail)>=2 and tail!=part and any(a in tail or a[-2:] in tail
                        for k in allowed for a in self.labels[k][1:] if len(a)>=2):
                    part=tail
            ranks=self.rank(part,allowed,order[-1:])
            audit.append(ranks[:3])
            if not ranks:return [],audit
            a=ranks[0]
            margin=a['score']-(ranks[1]['score'] if len(ranks)>1 else 0)
            if not a['explicit']:
                if not link:
                    if not ((a['exact']>=3 and margin>=4) or (a['exact']==2 and margin>=8)):return [],audit
                elif not ((a['exact']>=2 and margin>=1.6) or
                          (a['suffix']>=1 and a['score']>=6 and margin>=2.2)):return [],audit
            order.append(a['key'])
        if link:
            if SELF.search(q):
                if len(set(order))!=1 or order[0] not in [e['To']['Entity'] for e in self.net.arcs[order[0]].values()]:return [],audit
            elif len(set(order))!=len(order) or any(y not in self.net.relations[x] for x,y in zip(order,order[1:])):
                return [],audit
        return order,audit

class Net(Ranked):
    def __init__(self,g,options=None,**cards):
        super().__init__(g,**cards)
        self.options=options or Options()
        self.hybrid=Index(self) if self.options.hybrid else None
        self._prefixes={}
        self.version=sha256(encode([g,cards,asdict(self.options)]).encode()).hexdigest()

    def catalog(self,names):
        key=(self.version,tuple(names))
        if self.options.prefix and key in self._prefixes:return self._prefixes[key]
        titles={self.short[k]:self.cards['words'][k][0] for k in names}
        body=encode(titles)
        if len(body)>=4300:body='、'.join(titles)
        if self.options.prefix:
            if len(self._prefixes)>=16:self._prefixes.clear()
            self._prefixes[key]=body
        return body

    def benefit(self,q,plan,link,names):
        if plan['route']=='direct' or not plan['pool']:return 'none',[]
        if not self.options.review:return 'full',plan['pool']
        first=plan['first']
        if not first:return 'empty',plan['pool'][:10]
        ranks=self.hybrid.rank(q,names,first) if self.hybrid else []
        rivals=[x['key'] for x in ranks if x['key'] not in first and x['exact']>=2]
        if not link and len(first)==1 and not rivals and plan['route']=='uncertain':
            return 'no_new_evidence',[]
        if link and not plan['gaps'] and len(first)>1 and plan['route']=='via' and not re.search(r'(?<!不)经过|通过|借助',q):
            return 'connected',[]
        if link and len(first)>1 and plan['route']=='rival' and not rivals:return 'no_rival',[]
        keys=[x for x in plan['anchors'] if x]+plan['bridges']+rivals+plan['pool']
        return 'focused',[x for x in dict.fromkeys(keys) if x not in first and x in names][:7]
