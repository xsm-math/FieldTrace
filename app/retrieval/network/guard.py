"""Runtime subset of FieldTrace guard27.agent."""
import re
from collections import defaultdict
from retrieval.protocol.llm import answer
from schema_agent import encode, joins, render
from resolver import IDENT, LINK
from retrieval.network.logic import unique

def key(f):return f['Entity']+'.'+f['Column']

def pair(a,b):return tuple(sorted((key(a),key(b))))

def family(f):
    t=f['Type'].lstrip('*')
    if re.fullmatch(r'u?int(8|16|32|64)?',t):return 'integer'
    if t in ('string','uuid.UUID','UUID'):return t
    return None

def notes(fields):
    # Never give one owner extra evidence when another owner lacks a field note.
    rows=[(key(f),' '.join((f.get('Note') or {}).get('Text','').split())[:80]) for f in fields]
    if rows and all(v for _,v in rows) and len(dict(rows))==len(rows) and len(encode(rows))<900:
        return dict(rows)
    return {}

class Net:
    def __init__(self,g,**cards):
        self.graph=g
        self.cards=cards
        self.models={m['Key']:m for m in g['Models']}
        self.columns=defaultdict(list)
        for m in self.models.values():
            for f in m['Fields']:self.columns[key(f)].append(f)
        self.size={k:sum(bool(f.get('Primary')) for f in m['Fields']) for k,m in self.models.items()}
        self.by_pair={}
        self.fixed=defaultdict(set)
        self.composite=set()
        for e in g['Links']:
            a,b=e['From'],e['To']
            if e.get('And'):
                for hop in [e]+e['And']:self.composite.add(pair(hop['From'],hop['To']))
                continue
            if e['Kind']=='declared':
                for f,t in [(a,b),(b,a)]:
                    if not f.get('Primary'):self.fixed[key(f)].add(key(t))
            if pair(a,b) not in self.by_pair or e['Kind']=='declared':self.by_pair[pair(a,b)]=e

    def edge(self,a,b):
        if any(self.columns.get(key(f))!=[f] for f in (a,b)):return None
        if key(a)==key(b) or pair(a,b) in self.composite:return None
        for f,t in [(a,b),(b,a)]:
            if self.fixed.get(key(f)) and key(t) not in self.fixed[key(f)]:return None
        known=self.by_pair.get(pair(a,b))
        if known:
            return dict(known,From=a,To=b,Validation='indexed')
        for fk,pk in [(a,b),(b,a)]:
            if not (pk.get('Primary') and self.size[pk['Entity']]==1 or unique(pk)):continue
            if not family(fk) or family(fk)!=family(pk):continue
            if not re.search(r'_(id|uid|uuid|key|code|no)$',fk['Column'],re.I):continue
            if pk['Column']!=fk['Column'] and not fk['Column'].endswith('_'+pk['Column']):continue
            return dict(From=a,To=b,Kind='inferred',Rule='typed-key-candidate',Validation='provisional',
                        Evidence=dict(File=fk['File'],Line=fk['Line']),
                        Support=[dict(File=f['File'],Line=f['Line'],Channel='schema',Rule='typed-key-candidate') for f in (fk,pk)])
        return None

    def validate(self,path):
        if not path or len(path)>6:return None
        seen=set()
        checked=[]
        for hop in path:
            a,b=hop['From'],hop['To']
            if checked and checked[-1]['To']['Entity']!=a['Entity']:return None
            edge=self.edge(a,b)
            if not edge or pair(a,b) in seen:return None
            seen.add(pair(a,b))
            checked.append(edge)
        if joins(checked)!=joins(path):raise ValueError('path mutated')
        return checked
