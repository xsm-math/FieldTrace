"""Runtime subset of FieldTrace schema_agent."""
import json

def encode(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'))

def loc(row):
    return row['File']+':'+str(row['Line'])

def joins(path):
    groups=[]
    for edge in path:
        def side(k):
            return edge[k]['Entity']+'.'+','.join(x[k]['Column'] for x in [edge]+edge.get('And',[]))
        groups.append(side('From')+'='+side('To'))
    return ' '.join(groups)

def render(item):
    if not isinstance(item,list):
        return f"{item['Entity']}.{item['Field']} 对应列 {item['Column']}，见 {loc(item)}。"
    lines=['静态关联候选，需核对业务语义。']
    for edge in item:
        groups=[]
        for pair in [edge]+edge.get('And',[]):
            a,b=pair['From'],pair['To']
            groups.append(f"{a['Entity']}.{a['Column']} = {b['Entity']}.{b['Column']} ({loc(a)}, {loc(b)})")
        lines.append(' AND '.join(groups)+' ['+edge['Kind']+' / '+edge['Rule']+' '+loc(edge['Evidence'])+']')
    return '\n'.join(lines)
