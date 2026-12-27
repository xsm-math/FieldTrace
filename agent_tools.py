"""FieldTrace MCP stdio adapter. Python 3.10+, no third-party dependencies."""
import json
from pathlib import Path
import subprocess
import sys

def schema(name, description, args, required):
    return dict(name=name,description=description,inputSchema={
        'type':'object','properties':{a:{'type':'string','minLength':1} for a in args},
        'required':required,'additionalProperties':False})

TOOLS=[
    schema('lookup','按 Go 字段、JSON 或数据库列名定位源码。clarify 时按 Ambiguous 请用户选择实体或具体字段后重试。',['query','entity'],['query']),
    schema('describe','查看指定 Go 实体的字段和源码位置。',['entity'],['entity']),
    schema('path','可用 via 指定中间实体，最多五条等长最短候选。And 中的列必须同时相等。declared 表示 ORM 声明，inferred 表示源码推断，均需核实。',['entity','target','via'],['entity','target'])]

def invoke(proc,params):
    name=params['name']
    spec=next((x['inputSchema'] for x in TOOLS if x['name']==name),None)
    args=params.get('arguments',{})
    if not spec or not isinstance(args,dict) or set(args)-set(spec['properties']) or set(spec['required'])-set(args):
        raise ValueError('不支持的工具或参数')
    if not all(isinstance(x,str) and 0<len(x.strip()) and len(x)<=512 for x in args.values()):
        raise ValueError('参数必须为 1 到 512 个字符')
    proc.stdin.write(json.dumps(dict(tool=name,**args))+'\n')
    proc.stdin.flush()
    response=proc.stdout.readline()
    if not response:
        raise RuntimeError('索引进程已退出')
    return {'content':[{'type':'text','text':response.strip()}],
            'isError':json.loads(response)['Status'] in ('invalid','unsupported','missing')}

def run(proc):
    for line in sys.stdin:
        req_id=None
        try:
            req=json.loads(line)
            if not isinstance(req,dict): raise ValueError('请求必须为对象')
            if 'id' not in req: continue
            req_id=req['id']
            method=req['method']
            if method=='initialize':
                result=dict(protocolVersion='2024-11-05',capabilities={'tools':{}},
                            serverInfo=dict(name='fieldtrace',version='0.2.0'))
            elif method=='tools/list':result={'tools':TOOLS}
            elif method=='tools/call':result=invoke(proc,req['params'])
            elif method=='ping':result={}
            else:raise NotImplementedError('未知方法')
            out={'result':result}
        except (KeyError,TypeError,ValueError,RuntimeError,NotImplementedError) as exc:
            out={'error':{'code':-32601 if isinstance(exc,NotImplementedError) else -32602,'message':str(exc)}}
        print(json.dumps(dict(jsonrpc='2.0',id=req_id,**out)),flush=True)

if __name__=='__main__':
    sys.stdin.reconfigure(encoding='utf-8')
    binary=Path(__file__).resolve().with_name('fieldtrace.exe' if sys.platform=='win32' else 'fieldtrace')
    with subprocess.Popen([str(binary),sys.argv[1]],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          text=True,encoding='utf-8') as proc:
        try:run(proc)
        finally:proc.stdin.close()

