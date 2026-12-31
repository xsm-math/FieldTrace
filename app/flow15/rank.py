"""Bounded path proposals, complementary anchors and diverse neighboring roles."""
from collections import defaultdict
from math import sqrt,log1p
import re


def affinity(g,joins):
    """Weak transfers through audit columns should not act as free shortcuts."""
    weights=defaultdict(dict)
    for j in joins:
        left,right=j.left,j.right
        if left==right:
            continue
        q=1.
        if j.source!='extra':
            e=g[j.source][j.position]
            rule=e.get('Rule','')
            fields=[e['From']['Column'],e['To']['Column']]
            if 'package-' in rule or 'shared-argument' in rule:
                q=.70
            if any(re.match(r'^(?:create|update|modify|delete)(?:d)?_by$',c) for c in fields):
                q*=.45
            if rule.startswith('flow14-sql') or e.get('Kind')=='declared':
                q+=.12
        weights[left][right]=weights[right][left]=max(q,weights[left].get(right,0))
    return {k:dict(sorted(v.items())) for k,v in weights.items()}


def unique_cover(req,keys):
    spans={}
    for k in keys:
        for pos,(v,t,ch) in req.evidence.get(k,{}).items():
            spans[pos]=max(spans.get(pos,0.),v)
    return spans


class Planner:
    """One state per question. No knowledge of answer length or endpoints."""
    def __init__(self,req,weights):
        self.req=req
        self.weights=weights
        self.order={k:i for i,k in enumerate(req.lexical)}
        self.adj=req.index.adj
        self.peak=max(14.,max(req.score.values(),default=0))
        self.signal={k:sqrt(v/self.peak) for k,v in req.score.items()}
        self.match={k:max([v for ch,v in req.direct.get(k,{}).values()]+[0.])
                    for k in req.pool}
        self.relevance={k:.78*self.signal[k]+.22*min(1,self.match[k]/5)
                          +.14/(1+self.order[k]) for k in req.pool}
        self.spans={k:{p:v/self.peak for p,(v,_,_) in row.items()}
                    for k,row in req.evidence.items()}
        self.graph=self._neighbors()
        self.anchors=self._anchors()

    def _neighbors(self):
        # Include zero-score intermediate tables reached from more than one seed.
        reach=defaultdict(float)
        for t in self.req.lexical[:12]:
            for k in self.adj.get(t,()):
                reach[k]+=self.relevance[t]*self.weights[t][k]
        def neighbors(k):
            def value(t):
                return (self.relevance[t]+.38*min(2.,reach[t])+.34*self.weights[k][t]
                        +.11*min(1.,self.req.scope[t])-.02*log1p(len(self.adj[t])))
            return sorted(self.adj.get(k,()),key=lambda t:(-value(t),t))[:24]
        return {k:neighbors(k) for k in self.req.pool}

    def _anchors(self):
        seen={}
        selected=[]
        for k in self.req.lexical[:18]:
            cells=self.spans.get(k,{})
            gain=sum(max(0,v-seen.get(i,0)) for i,v in cells.items())
            if not cells or (selected and gain<.085 and self.match[k]<4.3):
                continue
            if any(cells.keys()==self.spans.get(p,{}).keys() for p in selected):
                continue
            if selected and self.relevance[k]<.25:
                continue
            selected.append(k)
            for i,v in cells.items():
                seen[i]=max(seen.get(i,0),v)
            if len(selected)>=4:
                break
        return tuple(selected)

    def path_score(self,path):
        cover={}
        score=0.
        for i,k in enumerate(path):
            for pos,v in self.spans.get(k,{}).items():
                if cover.get(pos,0)<v:
                    cover[pos]=v
            score+=.23*self.relevance[k]+.14*(k in self.anchors)
            if i:
                strength=self.weights[path[i-1]][k]
                score-=.26+.23*(1-strength)
            if 0<i<len(path)-1:
                score-=.030*log1p(len(self.adj[k]))
            if self.req.scope[k]<.55:
                score-=.12
        return round(sum(cover.values())+score+.16*(self.relevance[path[0]]+
                                                      self.relevance[path[-1]]),7)

    def paths(self,limit):
        states=[(k,) for k in self.req.lexical[:16] if self.req.score[k]>0]
        results=[]
        for n in range(2,min(6,limit)+1):
            cand=set()
            for path in states:
                for seq in (path,path[::-1]):
                    for k in self.graph[seq[-1]]:
                        if k not in seq:
                            ex=(*seq,k)
                            cand.add(min(ex,ex[::-1]))
            if not cand:
                break
            ranked=sorted(((self.path_score(p),p) for p in cand),key=lambda x:(-x[0],x[1]))
            states=[p for _,p in ranked[:32]]
            valid=[(v,p) for v,p in ranked[:56] if self.signal[p[0]]>.12 and self.signal[p[-1]]>.12]
            results.extend(valid[:14])
        return sorted(results,key=lambda x:(-x[0],len(x[1]),x[1]))

    def select(self,limit):
        if not limit:
            return [],[]
        routes=self.paths(limit)
        seed=self.req.lexical[:1]
        floor=self.path_score(seed) if seed else 0
        lead=list(routes[0][1]) if routes and routes[0][0]>=floor-.22 else seed
        if len(lead)>1 and self.order[lead[-1]]<self.order[lead[0]]:
            lead.reverse()
        chosen=list(lead)
        for k in self.anchors:
            if k not in chosen and len(chosen)<limit:
                chosen.append(k)
        bridge=defaultdict(float)
        for i,(value,path) in enumerate(routes[:20]):
            if value<floor-.34:
                continue
            for k in path[1:-1]:
                bridge[k]=max(bridge[k],1/(1+i*.20))
        # Prefer coverage of fresh text plus attachment to the supported
        # subgraph. Extra hypotheses need not displace a hard anchor.
        prior={k:i for i,k in enumerate(self.req.legacy)}
        while len(chosen)<limit:
            covered=unique_cover(self.req,chosen)
            def utility(k):
                extra=sum(max(0,v-covered.get(i,0)) for i,(v,_,_) in self.req.evidence.get(k,{}).items())
                edges=sorted((self.weights[k][t] for t in chosen if t in self.adj[k]),reverse=True)
                attach=(.23*edges[0] if edges else 0)+(.27*edges[1] if len(edges)>1 else 0)
                scale=min(1.,self.req.scope[k])
                # Avoid treating every unrelated neighbor of a hub as plausible.
                return (1.28*extra/self.peak+self.relevance[k]+.31*bridge.get(k,0)
                        +attach*scale+.10/(1+prior[k])+.07/(1+self.order[k])
                        -.019*log1p(len(self.adj[k])))
            chosen.append(max((k for k in self.req.lexical if k not in chosen),key=utility))
        return chosen,lead
