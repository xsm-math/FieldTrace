"""Question-only retrieval with bounded path search."""
from collections import defaultdict
from math import log
from functools import cached_property
import re,unicodedata
from retrieval.joins.classify import classify
from .scoring import IndexedNetwork
from retrieval.protocol.mcp import Service

def canon(text):
    return unicodedata.normalize('NFKC',text or '').casefold()

def segments(text):
    for match in re.finditer(r'[a-z0-9]+|[\u3400-\u9fff]+',text):
        span=match[0]
        if span.isascii():
            if len(span)>=2:yield span,match.start()
        else:
            for i in range(len(span)-1):
                for n in range(2,min(len(span)-i,8)+1):yield span[i:i+n],match.start()+i

def note(obj):
    n=obj.get('Note') or {}
    s=n.get('Text','') if isinstance(n,dict) else str(n)
    return '' if '`' in s else s[:180]

def split(name):
    return re.sub(r'(?<=[a-z])(?=[A-Z])',' ',name or '').replace('_',' ')

class Index:
    def __init__(self,g,cat):
        self.net=net=IndexedNetwork(g,[],cat)
        self.svc=Service(g)
        self.post=defaultdict(dict)
        self.pool=tuple(sorted(net.models))
        self.graph=tuple(sorted(net.routes8))
        active=set(self.graph)
        self.adj={t:frozenset(net.adj.get(t,()))&active for t in self.graph}
        cards=cat['cards']
        def add(key,s,base,channel,exact=False):
            text=canon(s).strip()
            for term,pos in segments(text):
                ratio=len(term)/len(text)
                scale=1
                if exact:scale=1.4 if term==text else .58+.42*ratio+.18*(pos+len(term)==len(text))
                hit=(base*scale,channel)
                prev=self.post[term].get(key)
                if not prev or prev[0]<hit[0]:self.post[term][key]=hit
        for k,m in sorted(net.models.items()):
            action=cards.get('actions',{}).get(k)
            aliases=set(cards.get('words',{}).get(k,()))-{action}
            for s in sorted(aliases):add(k,s,1,'alias',True)
            for s in [k,m['Name'],m.get('Table'),split(m['Name'])]:add(k,s,1.2,'identifier',True)
            add(k,note(m),.8,'comment')
            add(k,net.names[k],.60,'description')
            for f in m['Fields']:
                for name in [f['Column'],split(f['Column']),f.get('Field')]:add(k,name,.65,'field',True)
                add(k,note(f),.4,'field_note')
        self.idf={t:1+.5*log((len(self.pool)+1)/(len(rows)+.5)) for t,rows in self.post.items()}

    def ask(self,question,followup=''):
        token=self.net.token(question)
        route=classify(question,token)
        query=question
        if route=='lookup':
            hits=self.svc.call('lookup',dict(query=token)).get('Fields',[])
            pool=tuple(sorted({f['Entity'] for f in hits}))
            if len(pool)>1 and followup:query+='\n用户澄清：'+followup
        else:pool=self.graph if route=='graph' else self.pool
        return Query(self,route,question,query,pool)

class Query:
    def __init__(self,index,kind,question,query,pool):
        self.index=index
        self.pool=pool
        self.kind=kind
        self.question=question
        self.query=query

    @cached_property
    def legacy(self):
        return self.index.net.ranked(self.query,self.pool)

    @cached_property
    def evidence(self):
        text=canon(self.query)
        eligible=set(self.pool)
        grid=defaultdict(dict)
        for word,pos in segments(text):
            if word not in self.index.post or text[:pos].endswith(('排除','不含','不是','不要','不查','不包括')):continue
            for k,(weight,channel) in self.index.post[word].items():
                if k not in eligible:continue
                # A span shared by several channels contributes only once.
                v=weight*self.index.idf[word]*(1+.10*(min(6,len(word))-2))
                if self.kind=='graph' and channel.startswith('field'):v*=.4
                if self.kind=='lookup' and pos<len(self.question):v*=.23
                for i in range(pos,pos+len(word)):
                    prev=grid[k].get(i)
                    if not prev or prev[0]<v:grid[k][i]=(v,word,channel)
        return grid

    @cached_property
    def score(self):
        out={}
        for k in self.pool:
            counts=defaultdict(int)
            val=0
            for v,w,_ in self.evidence.get(k,{}).values():
                val+=v*(1. if counts[w]<len(w) else .35)
                counts[w]+=1
            out[k]=val
        return out

    @cached_property
    def lexical(self):
        prior={k:i for i,k in enumerate(self.legacy)}
        return sorted(self.pool,key=lambda k:(-self.score[k]-9/(prior[k]+3),prior[k],k))

    def reasons(self,key):
        return sorted({(term,src) for _,term,src in self.evidence.get(key,{}).values()})

    @cached_property
    def paths(self):
        """Search from both ends. Reward coverage of distinct parts of the request."""
        if self.kind!='graph' or not self.pool:return {}
        rank={k:i for i,k in enumerate(self.lexical)}
        neighbors={k:sorted(nb,key=rank.get)[:28] for k,nb in self.index.adj.items()}
        def value(path):
            cover={}
            for k in path:
                for pos,(weight,_,_) in self.evidence.get(k,{}).items():
                    if cover.get(pos,0)<weight:cover[pos]=weight
            support=sum(.13*self.score[k]+1.2/(2+rank[k]) for k in path)
            ends=.05*(self.score[path[0]]+self.score[path[-1]])
            return round(sum(cover.values())+support+ends-1.55*len(path),7)
        states=[(k,) for k in self.lexical[:14]]
        levels={}
        for depth in range(2,8):
            expanded=set()
            for path in states:
                for p in [path,path[::-1]]:
                    for v in neighbors[p[-1]]:
                        if v in p:continue
                        seq=(*p,v)
                        expanded.add(min(seq,seq[::-1]))
            if not expanded:break
            ordered=sorted(((value(p),p) for p in expanded),key=lambda x:(-x[0],x[1]))
            levels[depth]=ordered[:56]
            states=[p for _,p in levels[depth]]
        return levels

    def select(self,count,method='graph'):
        if type(count)!=int or count<0:raise ValueError('invalid table budget')
        cap=min(len(self.pool),count)
        if method=='legacy':return self.legacy[:cap]
        if method=='lexical' or self.kind!='graph' or cap<2:return self.lexical[:cap]
        if method!='graph':raise ValueError(method)
        choices=[pair for size,paths in self.paths.items() if size<=cap for pair in paths]
        if not choices:return self.lexical[:cap]
        best=sorted(choices,key=lambda item:(-item[0],len(item[1]),item[1]))
        chosen=list(best[0][1])
        for score,path in best[1:15]:
            extra=[k for k in path if k not in chosen]
            if not extra or len(chosen)+len(extra)>cap:continue
            if score<best[0][0]-.8 or any(not self.score[k] for k in extra):continue
            chosen.extend(extra)
        # Backfill diverse interpretations. Do not spend every remaining slot on
        # the same noun when the old ranker found a different possible endpoint.
        coverage={}
        for k in chosen:
            for i,(v,_,_) in self.evidence.get(k,{}).items():
                coverage[i]=max(coverage.get(i,0),v)
        prior={k:i for i,k in enumerate(self.legacy)}
        while len(chosen)<cap:
            def residual(k):
                gain=sum(max(0,v-coverage.get(i,0)) for i,(v,_,_) in self.evidence.get(k,{}).items())
                return gain*2+self.score[k]*.10+5/(1+prior[k])
            key=max((k for k in self.lexical if k not in chosen),key=residual)
            chosen.append(key)
            for i,(v,_,_) in self.evidence.get(key,{}).items():
                coverage[i]=max(coverage.get(i,0),v)
        return chosen

    def automatic(self):
        if not self.pool:return 0
        values=[self.score[k] for k in self.lexical]
        clustered=sum(v>=.33*max(values[0],.00001) for v in values)
        if self.kind=='lookup':return min(len(values),8)
        if self.kind=='graph':return min(len(values),max(8,min(16,clustered+5)))
        return min(len(values),4 if values[0]>0 and clustered<=2 else 8)
