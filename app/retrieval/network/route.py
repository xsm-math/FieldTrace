"""Runtime subset of FieldTrace route27.agent."""
import re
from collections import defaultdict
from retrieval.network.recall import Net as Base, answer, IDENT, LINK, encode, joins, render
SELF=re.compile(r'子.{0,10}(?:到|查|连|找).{0,4}父|父.{0,10}(?:到|查|连|找).{0,4}子')
FROM=re.compile(r'^(?:请问|请|如何)?(?:从|由|以)?(.{2,22}?)(?:通过|经过|经由|经|沿|借助|直接|查到|找到|追溯到|连接到|关联到|怎么连|如何连|怎么关联|如何关联)')
TO=re.compile(r'(?:查到|找到|追溯到|反查到|关联到|连接到|查出|反查|查找|追到)([^，。？,]{2,28})')
END=re.compile(r'(?:本身|为止|就停|应该|如何|怎么|需要|用什么|具体用|该用|做关联).*')

def aliases(models):
    result={}
    occupied={k.casefold() for k in models}
    for k,m in sorted(models.items()):
        name=m['Name']
        if k==name and IDENT.fullmatch(k):
            result[k]=k
            continue
        parts=[x for x in m['Package'].split('/') if IDENT.fullmatch(x)]
        stem=name
        for part in reversed(parts):
            if part.lower() in ('domain','models','model','entity','entities','internal'):continue
            stem=part[:1].upper()+part[1:]+'_'+stem
            # Use only a package suffix unique across all owners, not insertion order.
            if sum(t['Name']==name and part in t['Package'].split('/') for t in models.values())==1:break
        candidate=stem
        i=1
        while candidate.casefold() in occupied:
            i+=1
            candidate=stem+'_'+str(i)
        result[k]=candidate
        occupied.add(candidate.casefold())
    return result

def linked(q):
    text=q.replace('已经','').replace('曾经','')
    if re.search(r'(?:哪(?:个|一)?列|什么列|什么字段|哪个字段|多少次)',text) and not re.search(r'连表|连接|关联到|联表|怎么连|如何连',text):
        return False
    return bool(LINK.search(text) or re.search(r'连到|联到|联表|联接|连起来|关联起来|关联列|相联|相接',text))

class Net(Base):
    def __init__(self,g,**cards):
        super().__init__(g,**cards)
        self.short=aliases(self.models)
        self.long={v:k for k,v in self.short.items()}
        self.owners=defaultdict(set)
        for k,m in self.models.items():
            self.owners[m['Name']].add(k)
        self.labels=defaultdict(set)
        for k,(terms,_,_,_) in self.index.items():
            for term in terms:
                if len(term)>=2:self.labels[term].add(k)

    def resolve(self,value,allowed,col=None):
        if not isinstance(value,str):return
        value=value.strip()
        k=self.long.get(value,value)
        if k in allowed:return k
        matches=[x for x in self.owners.get(value,()) if x in allowed and
                 (col is None or len(self.columns.get(x+'.'+col,[]))==1)]
        if len(matches)==1:return matches[0]

    def ordered(self,values,allowed):
        if not isinstance(values,list):return []
        return [k for v in values[:10] if (k:=self.resolve(v,allowed))]

    def anchor(self,text):
        text=re.sub(r'^(?:对应的|所属的|具体的|一个|该|它的|其|实际的|本地的)+','',text)
        hits=self.labels.get(text,())
        if len(hits)==1:return next(iter(hits))

    def endpoints(self,q):
        a=FROM.search(q)
        b=TO.findall(q)
        return [self.anchor(a[1]) if a else None,self.anchor(END.sub('',b[-1])) if b else None]

    def decide(self,q,order,link):
        first=list(dict.fromkeys(order))
        p=self.expand(q,first,link)
        anchors=self.endpoints(q) if link else [None,None]
        reason='direct'
        if not order:reason='empty'
        elif link:
            if any(x and x!=y for x,y in zip(anchors,[order[0],order[-1]])):reason='endpoint'
            elif len(first)<2 and not SELF.search(q):reason='gap'
            elif re.search(r'经过|通过|经由|经.+(?:到|查|找)',q) and len(order)<3:reason='via'
            elif any(a!=b and b not in self.adj[a] for a,b in zip(order,order[1:])):reason='gap'
            elif p['ranks'] and p['ranks'][0][1]>=12:
                phrases={w for k in first for w in self.index[k][2]}
                if any(len(w)==3 and w in q and w not in phrases for w in self.index[p['ranks'][0][0]][2]):
                    reason='rival'
        else:
            lead=first[0]
            best=next((k for k,_ in p['ranks'] if any(w in q for w in self.index[k][0])),None)
            match=lambda k:max([len(w) for w in self.index[k][0] if w in q]+[0])
            if best and match(best)>match(lead):reason='rival'
            elif not match(lead) and (len(first)>1 or p['route']=='compete'):reason='uncertain'
        p['pool']=list(dict.fromkeys([x for x in anchors if x and x not in first]+p['pool']))[:32]
        p.update(route=reason,anchors=anchors,order=order,initial_route=p['route'],retry=False)
        return p

    def decode(self,obj,known):
        def column(s):
            if not isinstance(s,str):return
            owner,sep,col=s.strip().rpartition('.')
            if not sep:return
            k=self.resolve(owner,known,col)
            fs=[f for f in known.get(k,[]) if f['Column']==col]
            if len(fs)==1:return fs[0]
        if set(obj)=={'field'}:return column(obj['field'])
        if set(obj)!={'joins'} or not isinstance(obj['joins'],list) or not 1<=len(obj['joins'])<=6:return
        path=[]
        for s in obj['joins']:
            if not isinstance(s,str) or s.count('=')!=1:return
            a,b=map(column,s.split('='))
            if not a or not b:return
            path.append(dict(From=a,To=b))
        return path

    def validate_intent(self,path,q,ends):
        checked=self.validate(path)
        if not checked:return None,'edge'
        a,b=checked[0]['From'],checked[-1]['To']
        if (ends[0] and ends[0]!=a['Entity']) or (ends[1] and ends[1]!=b['Entity']):
            return None,'endpoint'
        if len(checked)==1 and a['Entity']==b['Entity'] and SELF.search(q):
            parent_first=SELF.search(q)[0].startswith('父')
            if bool(a.get('Primary'))!=parent_first:return None,'self_direction'
        return checked,'ok'
