"""Newline-delimited JSON-RPC 2.0 MCP server. Run with a pinned repository slug."""
import argparse
import json
import sys
from .tools import PINS, Registry, TOOLS

VERSIONS = ('2024-11-05','2025-03-26','2025-06-18','2025-11-25')
MAX_REQUEST = 256 * 1024


def _json(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def _err(code,message):
    return dict(error=dict(code=code,message=message))


def _unique(pairs):
    result = {}
    for key,value in pairs:
        if key in result:
            raise ValueError('duplicate JSON property')
        result[key] = value
    return result


def _bad_constant(_):
    raise ValueError('unsupported JSON constant')


class Session:
    def __init__(self,registry):
        self.registry=registry
        self.ready=False

    def dispatch(self,request):
        if (not isinstance(request,dict) or request.get('jsonrpc')!='2.0' or
                not isinstance(request.get('method'),str) or
                set(request)-{'jsonrpc','id','method','params'}):
            return dict(jsonrpc='2.0',id=None,**_err(-32600,'invalid request'))
        if 'id' not in request:
            # Notifications, including initialized and cancelled, never execute tools.
            return None
        ident=request['id']
        if type(ident) not in (int,str):
            return dict(jsonrpc='2.0',id=None,**_err(-32600,'invalid request id'))
        params=request.get('params',{})
        try:
            if type(params) is not dict:
                raise ValueError('invalid params')
            result=self.rpc(request['method'],params)
        except (TypeError,ValueError,KeyError):
            result=_err(-32602,'invalid params')
        return dict(jsonrpc='2.0',id=ident,**result)

    def rpc(self,method,params):
        if method=='initialize':
            requested=params.get('protocolVersion')
            version=requested if requested in VERSIONS else VERSIONS[-1]
            self.ready=True
            return dict(result=dict(protocolVersion=version,
                serverInfo=dict(name='FieldTrace',version='0.16.0'),capabilities=dict(tools={})))
        if method=='ping':
            return dict(result={})
        if not self.ready:
            return _err(-32002,'not initialized')
        if method=='tools/list':
            return dict(result=dict(tools=TOOLS))
        if method!='tools/call':
            return _err(-32601,'method not found')
        try:
            if set(params)-{'name','arguments','_meta'} or 'name' not in params:
                raise ValueError('unexpected call envelope')
            value=self.registry.call(params['name'],params.get('arguments',{}))
            failed=False
        except (ValueError,KeyError,TypeError):
            # Never echo arbitrary filesystem paths, tool arguments or raw exceptions.
            value=dict(Status='invalid',Error='invalid tool arguments or unregistered evidence')
            failed=True
        except (OSError,RuntimeError):
            value=dict(Status='unresolved',Error='source or index unavailable')
            failed=True
        return dict(result=dict(isError=failed,content=[dict(type='text',text=_json(value))]))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('slug',choices=list(PINS))
    args=parser.parse_args()
    session=Session(Registry(args.slug))
    stream=sys.stdin.buffer
    while True:
        line=stream.readline(MAX_REQUEST+1)
        if not line:
            break
        try:
            if len(line)>MAX_REQUEST:
                while line and not line.endswith(b'\n'):
                    line=stream.readline(MAX_REQUEST+1)
                raise ValueError('oversized request')
            request=json.loads(line.decode('utf8'),object_pairs_hook=_unique,parse_constant=_bad_constant)
            reply=session.dispatch(request)
            if reply is None:
                continue
            data=_json(reply).encode('utf8')
        except (ValueError,RecursionError):
            data=_json(dict(jsonrpc='2.0',id=None,**_err(-32700,'invalid JSON'))).encode('utf8')
        sys.stdout.buffer.write(data+b'\n')
        sys.stdout.buffer.flush()


if __name__=='__main__':
    main()
