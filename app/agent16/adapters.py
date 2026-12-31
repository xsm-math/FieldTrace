"""Loopback-only OpenAI-compatible model and long-lived stdio MCP sessions."""
import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack

for key in ("LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING", "LANGCHAIN_TRACING"):
    os.environ[key] = "false"
import httpx
from langchain_mcp_adapters.tools import load_mcp_tools
from langchain_openai import ChatOpenAI
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from . import ROOT
from .snapshots import PATTERN
from .tools import validate_args, PINS

LIMIT = 128
BASE = "http://127.0.0.1:18376/v1"
PARAMS = dict(model="fieldtrace-qwen", temperature=0, seed=42, max_tokens=LIMIT)
FORMAT = dict(type="json_object")


def mock_reply(record):
    """Exercise JSON and tool contracts, with no labels or semantic claims."""
    body = json.loads(record['messages'][-1]['content'])
    keys = record['selected']
    if not keys:
        return dict(missing=True)
    if 'choices' in body:
        return dict(entity=keys[0])
    if 'columns' in body:
        parts = body['columns'][keys[0]].split('|')[-1].split()
        return dict(field=keys[0]+'.'+parts[0]) if parts else dict(missing=True)
    if body['relations']:
        return dict(tables=[p.rsplit('.',1)[0] for p in body['relations'][0].split(' if ')[0].split('=')])
    return dict(tables=keys[:2])


class Bus:
    def __init__(self, mode, *, endpoint=BASE):
        # Instance-scoped so a linked worker never redirects a local one.
        if endpoint not in {BASE, "http://ft38-model:18376/v1"}:
            raise ValueError("unsupported local model endpoint")
        self.endpoint = endpoint
        self.mode = mode
        self.services = {}
        self.shutdown = asyncio.Event()

    async def __aenter__(self):
        self.http = httpx.AsyncClient(trust_env=False, timeout=120)
        self.sync = httpx.Client(trust_env=False, timeout=120)
        if self.mode == 'qwen':
            self.model = ChatOpenAI(base_url=self.endpoint, api_key="local", max_retries=0,
                http_async_client=self.http, http_client=self.sync, timeout=120,
                use_responses_api=False, extra_body={'cache_prompt': True},
                **PARAMS).bind(response_format=FORMAT)
        return self

    async def __aexit__(self, *exc):
        self.shutdown.set()
        try:
            await asyncio.gather(*(item[1] for item in self.services.values()))
        finally:
            await self.http.aclose()
            self.sync.close()

    async def _serve(self, slug, ready):
        params = StdioServerParameters(command=sys.executable, cwd=str(ROOT),
            args=['-B','-m','agent16.mcpserver',slug], env={'PYTHONUTF8':'1'})
        try:
            # anyio cancel scopes must be opened and closed by this same task.
            async with stdio_client(params) as (reader,writer):
                async with ClientSession(reader,writer) as session:
                    await session.initialize()
                    tools = await load_mcp_tools(session, handle_tool_errors=False)
                    ready.set_result((session, {tool.name:tool for tool in tools}))
                    await self.shutdown.wait()
        except Exception as exc:
            if not ready.done():
                ready.set_exception(exc)
            else:
                raise

    async def ready(self, slug):
        if slug not in PINS and not PATTERN.fullmatch(slug):
            raise ValueError("unknown index")
        if slug not in self.services:
            ready = asyncio.get_running_loop().create_future()
            self.services[slug] = (ready, asyncio.create_task(self._serve(slug, ready)))
        return await asyncio.shield(self.services[slug][0])

    async def tool(self, slug, name, args, uid, native):
        validate_args(name,args)
        session, tools = await self.ready(slug)
        if native:
            result = await session.call_tool(name,args)
            if result.isError:
                raise ValueError('tool failed')
            text = result.content[0].text
        else:
            message = await tools[name].ainvoke(dict(type="tool_call", name=name, args=args, id=uid))
            if message.tool_call_id != uid or message.status == 'error':
                raise ValueError('tool result correlation failed')
            content = message.content
            text = content if isinstance(content,str) else content[0]['text']
        return json.loads(text)

    async def predict(self, record, native):
        if self.mode == 'mock':
            return dict(raw=json.dumps(mock_reply(record)), prompt=0, completion=0)
        messages = record['messages']
        if native:
            response = await self.http.post(self.endpoint+'/chat/completions',
                json=dict(**PARAMS, messages=messages, stream=False, cache_prompt=True,
                          response_format=FORMAT))
            data = response.raise_for_status().json()
            raw = data['choices'][0]['message']['content']
            usage = data['usage']
            return dict(raw=raw, prompt=usage['prompt_tokens'],completion=usage['completion_tokens'])
        message = await self.model.ainvoke(messages)
        usage = message.usage_metadata
        return dict(raw=message.content, prompt=usage['input_tokens'],completion=usage['output_tokens'])
