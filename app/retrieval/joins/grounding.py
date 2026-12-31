"""Runtime subset of FieldTrace flow7r.agent."""
import re
from retrieval.network import bridge
from retrieval.joins.direction import Network as Base, direction
SINGLE=re.compile(r'当前|默认|单个|首选|正在使用')
DIRECT=re.compile(r'直接(?:定位|关联|连接|连表)')
ROW=re.compile(r'(?:绑定|授权|映射|关联)(?:关系)?(?:行|记录|数据)')
VIA=re.compile(r'(?<!不)经|通过|借助|再(?:查|到|列|找)|中间表')

class Network(Base):
    def __init__(self,g,extras,catalog):
        super().__init__(g,extras,catalog)
        self.binding_rows=set(self.bridges)
        for k,m in self.models.items():
            fields=m['Fields']
            if (len(self.adj[k])>=2 and not any(x.get('Primary') for x in fields)
                and all(x['Column'].endswith('_id') for x in fields)):
                self.binding_rows.add(k)
        self.connected={k:self.menu[k] for k in self.menu if k in self.routes}

    def directory(self,q):
        brief=super().directory(q)
        for k in list(brief)[:4]:
            vals=[f['Field']+'='+f['Column']+('('+bridge.note(f)[:22]+')' if bridge.note(f) else '')
                  for f in self.models[k]['Fields'] if not f.get('EmbeddedVia') or f['Column'] in q]
            if vals and len(' '.join(vals))<=900:brief[k]=' '.join(vals)
        return brief

    def owner(self,key):
        k=self.exact(key)
        if not k and key.count('.')==1:
            label,table=key.split('.')
            k=self.exact(label)
            if not k or not re.fullmatch(r'[A-Za-z_]\w*',table):return None
            if (table!=self.models[k].get('Table') and
                table.replace('_','').casefold()!=self.models[k]['Name'].casefold()):return None
        return k

    def direct(self,a,b,q):
        if a==b or len(self.links.get((a,b),[]))!=1:return False
        edge=self.links[a,b][0]
        return not (edge.get('When') or edge.get('And')) and bool(self.resolve([a,b],q)[0])

    def constrain(self,seq,q,meta):
        def record(reason):
            meta.setdefault('constraints',[]).append(reason)
        role,d=direction(q)
        anchors=self.mentions(q)
        if (len(seq)>=3 and len(anchors)>=3 and anchors[1:3]==seq[1:3]
            and seq[0] in self.binding_rows and anchors[0] not in seq
            and re.match('^(从|由)',q) and not re.search('排除|不从|不经',q)
            and self.direct(anchors[0],seq[1],q)):
            record('explicit_start')
            seq=[anchors[0],*seq[1:]]
        if d and '自连接' in q and not VIA.search(q):
            targets=[k for k in anchors if role in self.recursive.get(k,{})]
            if len(targets)==1 and targets[0] in seq:
                record('recursive_owner')
                return targets*2
        row=ROW.search(q)
        if (len(seq)==3 and seq[1] in self.binding_rows and row and not VIA.search(q)
            and not re.search(r'出发|(?:反?查|找到|连接到|对应的|加载|定位|列出)',q[row.end():])
            and self.direct(seq[0],seq[1],q)):
            record('binding_target')
            return seq[:2]
        if (len(seq)>2 and not d and DIRECT.search(q) and not VIA.search(q)
            and not row and self.direct(seq[0],seq[-1],q)):
            record('direct_pair')
            seq=[seq[0],seq[-1]]
        if SINGLE.search(q) and not re.search(r'(?:全部|所有|多个)|(?:经|通过).{0,6}(?:绑定|中间表)',q):
            out=[]
            for i,k in enumerate(seq):
                if (0<i<len(seq)-1 and k in self.bridges and k not in anchors
                    and self.direct(seq[i-1],seq[i+1],q)):
                    record('single_fk')
                    continue
                out.append(k)
            seq=out
        if (len(seq)==2 and anchors==seq[::-1] and '反查' in q and not VIA.search(q)
            and not re.search('不经|不用|排除',q) and self.direct(*anchors,q)):
            record('explicit_order')
            seq=anchors
        return seq

    def route(self,raw,q,meta):
        if not isinstance(raw,list) or not 1<=len(raw)<=7:return []
        seq=[self.exact(k) if isinstance(k,str) else None for k in raw]
        if not all(seq):return []
        return super().route(self.constrain(seq,q,meta),q,meta)

    def propose(self,q,ask):
        entities=self.connected
        relations=self.eq4
        if len(bridge.encode([entities,relations]))>6900:
            keys=self.ranked(q,entities)[:26]
            entities={k:entities[k][:80] for k in keys}
            relations=[s for s in relations if all(x.partition('.')[0] in entities for x in s.split(' if ')[0].split('='))][:44]
        return ask(bridge.ROUTE,dict(entities=entities,relations=relations,
                    recursive=[k for k in self.self4 if k in entities],question=q)).get('tables')
