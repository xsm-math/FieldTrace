"""Runtime subset of FieldTrace stage5.mcp."""
from collections import defaultdict, deque
from agent_tools import TOOLS, schema
from schema_agent import joins
from semantic import reverse
SPECS=TOOLS+[schema('evidence','显示模型的注释、业务调用和连接证据',{'entity':'实体名'},['entity'])]

class Service:
    def __init__(self,data):
        self.models={m['Key']:m for m in data['Models']}
        self.calls=defaultdict(list)
        self.adj=defaultdict(list)
        self.fields=defaultdict(list)
        self.names=defaultdict(set)
        for m in data['Models']:
            for name in (m['Key'],m['Name'],m['Package']+'.'+m['Name']):
                self.names[name].add(m['Key'])
            for f in m['Fields']:
                for word in {f[k].casefold() for k in ('Column','JSON','Field') if f.get(k)}:
                    self.fields[word].append(f)
        for e in data['Links']:
            self.adj[e['From']['Entity']].append(e)
            self.adj[e['To']['Entity']].append(reverse(e))
        for v in self.adj.values():v.sort(key=lambda e:joins([e]))
        for call in data.get('Calls',[]):self.calls[call['Target']].append(call)

    def paths(self,a,b,via):
        if a==b or via in (a,b):return dict(Status='invalid')
        queue=deque([((a,),[])])
        paths=[]
        remaining=24000
        while queue:
            seen,path=queue.popleft()
            if len(path)>=6 or paths and len(path)>=len(paths[0]):continue
            for e in self.adj.get(seen[-1],()):
                remaining-=1
                if remaining<0:return dict(Status='unresolved',Truncated=True)
                end=e['To']['Entity']
                if end in seen:continue
                if end==b:
                    if not via or via in seen:
                        paths.append(path+[e])
                        if len(paths)>5:return dict(Status='candidate',Path=paths[0],Alternatives=paths[1:5],Truncated=True)
                else:queue.append((seen+(end,),path+[e]))
        if not paths:return dict(Status='missing')
        return dict(Status='candidate',Path=paths[0],Alternatives=paths[1:])

    def call(self,name,params):
        spec=next((t['inputSchema'] for t in SPECS if name==t['name']),None)
        if (not spec or not isinstance(params,dict) or not set(spec['required'])<=set(params)<=set(spec['properties'])
            or not all(type(v)==str and v.strip() and len(v)<=512 for v in params.values())):
            raise ValueError('invalid tool arguments')
        args=params.copy()
        for k in ('entity','target','via'):
            if k not in args:continue
            found=self.names.get(args[k],())
            if not found:return dict(Status='missing')
            if len(found)>1:return dict(Status='clarify',Options=sorted(found),Ambiguous=k)
            args[k]=next(iter(found))
        entity=args.get('entity')
        if name=='describe':return dict(Status='ok',Fields=self.models[entity]['Fields'])
        if name=='evidence':
            m=self.models[entity]
            return dict(Status='ok',Entity=entity,Note=m.get('Note'),Methods=m.get('Context',[]),
                        Calls=self.calls.get(entity,[])[:12],Edges=self.adj.get(entity,[]))
        if name=='path':return self.paths(entity,args['target'],args.get('via'))
        hits=[f for f in self.fields.get(args['query'].casefold(),()) if entity is None or f['Entity']==entity]
        if not hits:return dict(Status='missing')
        if len(hits)==1:return dict(Status='ok',Fields=hits)
        options=sorted({f['Entity'] for f in hits})
        return dict(Status='clarify',Fields=hits,Ambiguous='entity' if len(options)>1 else 'field',
                    Options=options if len(options)>1 else sorted(f['Field'] for f in hits))
