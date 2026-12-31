"""Multi-channel lexical evidence from immutable metadata and stored cards."""
from collections import Counter,defaultdict
from copy import copy
from math import log
import re
from retrieval.compact.index import canon
from .induce import induce, _tokens


_BUSINESS=re.compile(r'领域|业务层|统一|归一化|标准层|规范化|核心层|\b(?:domain|canonical|normalized)\b',re.I)
_SOURCE=re.compile(r'工具层|原始表|源表|采集层|接入层|原始层|\b(?:raw|staging|source table)\b',re.I)
_FORBID=re.compile(r'(?:排除|不含|不是|不要|不查|不包括|不经过|不用|跳过|不使用|\bexclude|\bwithout)\s*$',re.I)
_RUN=re.compile(r'[a-z0-9_]+|[\u3400-\u9fff]+')
_ALPHA=re.compile(r'[a-z0-9_]+')


def namespaces(models):
    """Require package, physical name and model prefix agreement across a family."""
    families=defaultdict(dict)
    free={canon(m['Name']) for m in models}
    for m in models:
        name=canon(m['Name'])
        tokens=canon(m.get('Table')).split('_')
        for word in canon(m.get('Package')).split('/'):
            tag=re.sub('[^a-z0-9]','',word)
            if len(tag)<2 or not name.startswith(tag) or name==tag or tag not in tokens:
                continue
            families[tag][m['Key']]=(name[len(tag):] in free,tokens.index(tag)>0)
    out={}
    for tag,family in sorted(families.items()):
        if len(family)>=3 and (sum(x for x,_ in family.values())>=2 or
                               sum(y for _,y in family.values())>=3):
            out.update({k:tag for k in family})
    return out


def _terms(text):
    """Join Latin and Han runs across whitespace, keeping real character offsets."""
    runs=list(_RUN.finditer(text))
    for i,m in enumerate(runs):
        start=m.start()
        if _FORBID.search(text[:start]):
            continue
        value=m.group()
        if value.isascii():
            yield value,tuple(range(start,m.end()))
        if i+1<len(runs):
            other=runs[i+1]
            sep=text[m.end():other.start()]
            if (value.isascii()!=other.group().isascii() and not sep.strip() and
                    len(sep)<=3 and not _FORBID.search(text[:other.start()])):
                if value.isascii():
                    for n in range(1,min(8,len(other.group()))+1):
                        yield value+other.group()[:n],(*range(start,m.end()),*range(other.start(),other.start()+n))
                else:
                    for n in range(1,min(8,len(value))+1):
                        yield value[-n:]+other.group(),(*range(m.end()-n,m.end()),*range(other.start(),other.end()))
        if not value.isascii():
            for j in range(len(value)-1):
                if _FORBID.search(text[:start+j]):
                    continue
                for n in range(2,min(10,len(value)-j)+1):
                    yield value[j:j+n],tuple(range(start+j,start+j+n))


class Lexicon:
    def __init__(self,models,words):
        self.models={m['Key']:m for m in models}
        self.family=namespaces(models)
        self.learned=induce(models,words) if words else {}
        self.post=defaultdict(dict)
        self.count=len(models)
        for k,model in sorted(self.models.items()):
            def add(phrase,strength,channel):
                term=''.join(_RUN.findall(canon(phrase)))
                if 2<=len(term)<=64 and not term.isdigit():
                    old=self.post[term].get(k)
                    if not old or old[0]<strength:
                        self.post[term][k]=(strength,channel)
            name=model['Name']
            add(name,2.45,'name')
            add(model.get('Table'),2.2,'table')
            bits=_tokens(name)
            if 2<=len(bits)<=5:
                abbr=''.join(w[0] for w in bits)
                if any(abbr in _ALPHA.findall(canon(t)) for t in words.get(k,())):
                    add(abbr,1.98,'initials')
            for i,word in enumerate(words.get(k,())):
                add(word,(1.95,1.78,1.62,1.34)[min(i,3)],'card')
            for term,w in self.learned.get(k,{}).items():
                add(term,.50+1.58*w,'induced')
            for f in model['Fields']:
                add(f['Column'],.91,'column')
                add(f.get('Field'),.78,'column')
        self.idf={t:1+.46*log((self.count+1)/(len(keys)+.5)) for t,keys in self.post.items()}

    def scopes(self,text):
        active=set(_ALPHA.findall(text))
        generic=bool(_BUSINESS.search(text))
        raw=bool(_SOURCE.search(text))
        scores={}
        for k in self.models:
            tag=self.family.get(k)
            if tag:
                if generic and not raw:
                    weight=.40 if tag in active else .18
                elif tag in active:
                    weight=1.36 if raw else 1.10
                else:
                    weight=.58 if raw else .30
            else:
                weight=1.10 if generic and not raw else .69 if raw and not generic else 1.
            scores[k]=weight
        return scores

    def refine(self,req):
        if req.kind!='graph':
            raise ValueError('only graph intents use the new candidate ranker')
        text=canon(req.question)
        eligible=set(req.pool)
        factors=self.scopes(text)
        # Keep existing lexical evidence including field/comment matches.
        grid=defaultdict(dict)
        for k,row in req.evidence.items():
            for i,(v,t,ch) in row.items():
                if any(_FORBID.search(text[:j]) for j in range(max(0,i-len(t)+1),i+1)
                       if text.startswith(t,j)):
                    continue
                v*=.72 if ch in ('alias','description') else .87
                grid[k][i]=(v*factors[k],t,ch)
        direct=defaultdict(dict)
        for term,positions in _terms(text):
            matches=self.post.get(term)
            if not matches:
                continue
            for k,(power,ch) in matches.items():
                if k not in eligible:
                    continue
                weight=1. if ch in ('name','table') else factors[k]
                unit=power*self.idf[term]*(1+.085*min(5,len(term)-2))*weight
                if ch!='column':
                    direct[k][term]=(ch,unit)
                for i in positions:
                    last=grid[k].get(i)
                    if not last or last[0]<unit:
                        grid[k][i]=(unit,term,ch)
        result=copy(req)
        result.evidence={k:dict(sorted(v.items())) for k,v in grid.items()}
        result.direct=dict(direct)
        result.scope=factors
        result.namespaces=self.family
        scores={}
        for k in req.pool:
            seen=Counter()
            total=0.
            for v,t,ch in result.evidence.get(k,{}).values():
                total+=v*(1. if seen[t]<len(t) else .25)
                seen[t]+=1
            total+=max((v for ch,v in direct.get(k,{}).values()),default=0)*.85
            scores[k]=round(total,7)
        prior={k:i for i,k in enumerate(req.legacy)}
        result.score=scores
        result.lexical=sorted(req.pool,key=lambda k:(-scores[k]-3/(prior[k]+2),prior[k],k))
        result.__dict__.pop('paths',None)
        return result
