"""Runtime subset of FieldTrace agent_tools."""

def schema(name, description, args, required):
    return dict(name=name,description=description,inputSchema={
        'type':'object','properties':{a:{'type':'string','minLength':1} for a in args},
        'required':required,'additionalProperties':False})
TOOLS=[
    schema('lookup','按 Go 字段、JSON 或数据库列名定位源码。clarify 时按 Ambiguous 请用户选择实体或具体字段后重试。',['query','entity'],['query']),
    schema('describe','查看指定 Go 实体的字段和源码位置。',['entity'],['entity']),
    schema('path','可用 via 指定中间实体，最多五条等长最短候选。And 中的列必须同时相等。declared 表示 ORM 声明，inferred 表示源码推断，均需核实。',['entity','target','via'],['entity','target'])]
