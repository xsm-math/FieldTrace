"""Evidence-bounded retrieval with stable field and relation directories."""
import re,time
from retrieval.network import bridge
from . import binding
from . import canonical
from retrieval.joins.grounding import Network as Parent, direction

JOIN=re.compile(r'连表|自连接|关联路径|逐表|哪(?:两|几|些|对)列|列对|连接条件|关联等式|反向查|匹配条件|如何连|怎么连|怎样连|经.{1,24}(?:找到|定位|列出|查到|反查|取得)|(?:join|foreign key)\b',re.I)
COLUMN=re.compile(r'(?:哪(?:一|个|张)?|什么)(?:字段|列)|字段名|哪个表的|哪张表|存在哪|存放在|在哪(?:里|儿)|在哪里|取哪|哪里(?:读|取|查)|读哪|是否(?:存在|保存)|哪[一张个]*实体|归哪|应(?:该)?取')
TRAVERSE=re.compile(r'(?:如何|怎样|怎么).{0,14}?(?:找回|找出|找到|定位|查出|查到|连到|连接|连上|取回|匹配|查询|追到|关联)|(?:由|从).{1,40}(?:反查|追溯到|查出|查到|定位|找到)|直接(?:查到|定位|找出)|沿.{1,16}关系|对应的.{1,20}如何查|关联条件')
CURRENT=re.compile(r'当前|最新|正在|此刻|现用|正在使用|最近一次|目前')
HISTORY=re.compile(r'历史|历次|所有|累计|全部|所属|所涉|各次|每次|曾经')
SCOPED=re.compile(r'^(?:current|active|latest|last|primary|default)_',re.I)

FIELD=bridge.FIELD+' 问某种属性的名称、编号、容量或状态时优先匹配该属性本身。name、id 等通用列指实体自身。先根据业务范围选实体，再按语义选择列。'
OWNER=bridge.OWNER+' 选择要读取或统计的记录类型。注意一个外键字段在使用它的多张表中出现时，应选要查询的那类明细记录，结合其相邻字段判断。'
ROUTE=bridge.ROUTE+' 连接列等式双向有效。按查询语义区分关系行本身、当前状态和历史批次。问绑定记录或明细记录时以该记录为终点，要求经过绑定再查其他对象时保留完整路径。区分汇总、每个对象和单项资源三个层级。勿漏掉开头或结尾的业务对象。'

def classify(q,token):
    """Strong join syntax wins, except for a named attribute's ownership."""
    if JOIN.search(q):return 'graph'
    if token and (COLUMN.search(q) or not TRAVERSE.search(q)):return 'lookup'
    if COLUMN.search(q) and not re.search(r'反查|连到|逐步|关联条件|跨表|连接到',q):return 'column'
    if TRAVERSE.search(q) or bridge.link_intent(q) or binding.LINK.search(q):return 'graph'
    return 'lookup' if token else 'column'

def bounded(d,n):
    # Payload has mixed languages; charge a conservative additional cost for non-ASCII.
    raw=bridge.encode(d)
    return len(raw)+sum(ord(c)>127 for c in raw)<=n

def paired_column(value,entity,model):
    if not isinstance(value,str) or not 0<len(value)<240:return
    parts=value.strip().split('.')
    if any(not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*',x) for x in parts):return
    if len(parts)==2 and parts[0] not in (entity,model.get('Table')):return
    if len(parts)>2:return
    f=canonical.canonical_column(entity,parts[-1],model['Fields'])
    if f:return f['Column']

def scoped_choice(q,edges):
    """Select only when two opposite foreign keys separate current from history."""
    if len(edges)!=2:return
    def scope(e):return any(SCOPED.search(e[s]['Column']) for s in ('From','To'))
    if sum(map(scope,edges))!=1:return
    scoped=next(e for e in edges if scope(e))
    other=next(e for e in edges if not scope(e))
    side='From' if SCOPED.search(scoped['From']['Column']) else 'To'
    if not other[side].get('Primary') or scoped[side].get('Primary'):return
    if re.search(r'不(?:含|用|按|是|从|查).{0,4}(?:当前|最新|正在)',q):return
    if CURRENT.search(q):return scoped
    if HISTORY.search(q):return other


class Network(Parent):
    def __init__(self,g,extras,catalog):
        super().__init__(g,extras,catalog)
        self.previous=Parent(g,extras,catalog)
        self.gaps=g.get('UnindexedColumns',{})
        self.columns={}
        self.choices={}
        self.topics={}
        for k,m in self.models.items():
            title=self.names[k]
            cols=[f['Column'] for f in m['Fields']]
            self.columns[k]=title+' | '+' '.join(cols)
            self.choices[k]=[title,' '.join(c for c in cols if c not in ('id','created_at','updated_at','deleted_at'))[:290]]
            self.topics[k]=self.choices[k] if len(cols)<=10 else [title,self.choices[k][1][:120]]
        self.small=bounded(self.columns,11500)
        # Keep related objects adjacent in the shared prefix.
        self.routes8={k:self.names[k] for k in self.connected}
        self.equalities=list(dict.fromkeys(self.eq4+self.edges)) if extras else self.eq4
        self.all_edges=bounded([self.routes8,self.equalities],10400)

    def propose(self,q,ask):
        if not self.all_edges:return super().propose(q,ask)
        return ask(ROUTE,dict(entities=self.routes8,relations=self.equalities,
                   recursive=list(self.self4),question=q)).get('tables')

    def field_request(self,q):
        if self.small:return dict(columns=self.columns,question=q)
        directory=self.directory(q)
        return dict(meaning={k:self.names[k] for k in directory},columns=directory,question=q)

    def resolve(self,nodes,q):
        edges,reason=super().resolve(nodes,q)
        if not edges:return edges,reason
        for i,edge in enumerate(edges):
            if not edge.get('Pending'):continue
            pair=edge['From']['Entity'],edge['To']['Entity']
            winner=scoped_choice(q,self.deferred[pair])
            if winner:edges[i]=dict(winner,Scoped=True)
        return edges,reason

    def confirm(self,edges,ask,p):
        for i,e in enumerate(edges):
            a,b=e['From']['Entity'],e['To']['Entity']
            group=self.deferred.get((a,b),[])
            if not group:continue
            supported=[v for v in group if any(x.get('Text') and x.get('Line',0)>0 and x.get('File') for x in v['SourceLines'])]
            valid={(x['From']['Column'],x['To']['Column']):x for x in supported}
            key=e['From']['Column'],e['To']['Column']
            p.setdefault('evidence_queries',[]).append([a,b,len(valid)])
            if key not in valid or len(valid)!=len(group):return False
            if len(valid)==1:
                if e.get('Pending'):return False
                continue
            if e.get('Scoped'):
                p.setdefault('scope_pairs',[]).append([a,b,*key])
                edges[i]=valid[key]
                continue
            if not e.get('Pending'):
                # path() has already found the sole explicitly named column.
                if not any(c!='id' and c in p['question'] for c in key):return False
                continue
            if p['retry']:return False
            p['retry']=True
            choices=[dict(pair=list(k),proof=[j['Text'][:120] for j in x['SourceLines'][:2]]) for k,x in valid.items()]
            pred=ask('按提问方向和证据选择候选列对，返回 {"from":"起点列名","to":"终点列名"}。不能返回表名或调换列方向。不明确则返回空对象。',
                dict(start=a,end=b,choices=choices,question=p['question']))
            proposed=(paired_column(pred.get('from'),a,self.models[a]),paired_column(pred.get('to'),b,self.models[b]))
            if proposed not in valid:return False
            edges[i]=valid[proposed]
        return True


def run(net,tools,q,reply,model):
    trace=[]
    start=time.monotonic()
    p=dict(decision='none',retry=False,mentions=net.mentions(q),question=q)
    def tool(name,**kw):
        result=tools[1](name,kw)
        trace.append(dict(actor='mcp',text=bridge.encode(dict(tool=name,**kw)),observation=result))
        return result.get('Fields',[])
    def ask(sys,obj):
        return bridge.answer([dict(role='system',content=sys),dict(role='user',content=bridge.encode(obj))],trace,model,96)
    def done(obj=None,status='unresolved'):
        r=dict(status='answer' if obj else status,selected=obj,steps=trace,retrieval=p,seconds=round(time.monotonic()-start,5))
        if obj:
            r['answer']=bridge.render(obj)
            if isinstance(obj,list):
                for e in obj:
                    if e.get('When') or e.get('Bound') or e.get('Aliases'):
                        r['answer']+='\n'+bridge.encode({k:e[k] for k in ['When','Bound','Aliases'] if k in e})
        return r
    token=net.token(q)
    kind=classify(q,token)
    link=kind=='graph'
    if kind=='lookup':
        hits=tool('lookup',query=token)
        p.update(route='lookup',decision='exact')
        gaps=net.gaps.get(token,[])
        if gaps:p.update(unverified=gaps)
        if not hits:return done(None,'unresolved' if gaps else 'missing')
        if len(hits)==1 and not gaps:return done(hits[0])
        names=sorted({f['Entity'] for f in hits})
        explicit={net.exact(s) for s in bridge.IDENT.findall(q)}&set(names)
        if len(explicit)==1:owner=next(iter(explicit))
        else:
            question='请说明字段所属业务对象或查询场景。已匹配 '+str(len(names))+' 个实体。'
            if gaps:question+='另有未完成映射的表，需要说明查询范围。'
            extra=reply(question)
            trace.append(dict(actor='user',text=question,user=extra))
            if not extra:return done()
            ordered=net.ranked(extra,names)
            choices={k:net.choices[k] for k in ordered[:36]}
            if not bounded(choices,9500):choices={k:net.topics[k] for k in ordered[:36]}
            if not bounded(choices,9500):choices={k:net.names[k][:70] for k in ordered[:36]}
            p.update(decision='clarified',total=len(names),projected=list(choices))
            obj=ask(OWNER,dict(column=token,choices=choices,unverified_tables=gaps,clarification=extra))
            owner=net.exact(obj.get('entity'))
            exact={net.exact(w) for w in bridge.IDENT.findall(extra)}&set(names)
            if len(exact)==1:owner=next(iter(exact))
            elif gaps:return done()
        if owner not in names:return done()
        found=[f for f in tool('lookup',query=token,entity=owner) if f in hits]
        return done(found[0] if len(found)==1 else None)
    if not link:
        payload=net.field_request(q)
        p.update(route='column',decision='field',projected=list(payload['columns']))
        obj=ask(FIELD,payload)
        raw=obj.get('field')
        if not isinstance(raw,str):return done(None,'missing' if obj.get('missing') else 'unresolved')
        key,_,name=raw.rpartition('.')
        owner=net.owner(key)
        if not owner:return done()
        obs=tool('describe',entity=owner)
        field=canonical.canonical_column(owner,name,obs)
        if field and field in net.models[owner]['Fields']:return done(field)
        return done()
    p['route']='graph'
    raw=net.propose(q,ask)
    nodes=net.route(raw,q,p)
    path,reason=net.resolve(nodes,q) if nodes else ([], 'invalid_route')
    p.update(predicted=raw,intent=nodes,decision=reason,final=list(dict.fromkeys(nodes)))
    known={k:tool('describe',entity=k) for k in p['final']}
    if not path:return done()
    if not net.confirm(path,ask,p) or not binding.verify(path,known):
        p['decision']='column'
        return done()
    return done(path)
