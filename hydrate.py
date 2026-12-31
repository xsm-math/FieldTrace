"""Recover annotated graphs and only registered MCP evidence from pinned ZIPs."""
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
from zipfile import ZipFile

GRAPH = Path("reports/flow14")


def canonical(o):
    return json.dumps(o,ensure_ascii=False,separators=(",",":"),sort_keys=True).encode()


def encode_text(lines, start, text):
    if text in lines[start]:
        return [[0, lines[start].index(text), len(text)]]
    if " ".join(text.split()) != text:
        raise ValueError("unmapped whitespace")
    k, pos, parts = start, 0, []
    for word in text.split():
        while k < len(lines) and lines[k].find(word,pos)<0:
            k+=1
            pos=0
        if k>=len(lines) or k-start>200:
            raise ValueError("source token missing")
        i=lines[k].index(word,pos)
        parts.append([k-start,i,len(word)])
        pos=i+len(word)
    return parts


def encode_field(lines, start, text, key):
    # SQL may span lines or start immediately after the registered call.
    for offset in (0,1):
        fragment="\n".join(lines[start+offset:start+offset+text.count("\n")+1])
        i=fragment.find(text)
        if i>=0:
            return [offset,i,len(text),text.count("\n")+1]
    # Equality normalized by the analyzer, explicitly distinct from quoted SQL.
    if key=="Predicate" and re.fullmatch(r"\w+\.\w+=\w+\.\w+",text):
        return {"columns":[part.split(".") for part in text.split("=")]}
    raise ValueError("unmapped "+key)


def transform(obj,archive,prefix,encode=False):
    cache={}
    def visit(v):
        if type(v)==list:
            for item in v:
                visit(item)
        if type(v)!=dict:
            return
        for key in ("Text","Tag","Predicate"):
            marker="_"+key+"Ref"
            if (key if encode else marker) not in v:
                continue
            name=prefix+v["File"]
            if name not in cache:
                cache[name]=archive.read(name).decode("utf8").splitlines()
            lines=cache[name]
            start=v["Line"]-1
            if not 0<=start<len(lines):
                raise ValueError("invalid source line")
            if encode:
                value=v.pop(key)
                v[marker]=(encode_text(lines,start,value) if key=="Text"
                           else encode_field(lines,start,value,key))
            else:
                ref=v.pop(marker)
                if key=="Text":
                    v[key]=" ".join(lines[start+d][i:i+n] for d,i,n in ref)
                elif key=="Predicate" and isinstance(ref,dict):
                    v[key]="=".join(".".join(pair) for pair in ref["columns"])
                else:
                    d,i,n,k=ref
                    v[key]="\n".join(lines[start+d:start+d+k])[i:i+n]
        for item in v.values():
            visit(item)
    visit(obj)


def registered(bundle):
    """Exactly the allowed sites of the read-only source tool."""
    graph=bundle["graph"]
    def locations():
        for model in graph["Models"]:
            yield model
            for field in model["Fields"]:
                yield field
                yield from field.get("EmbeddedVia",())
        for edge in [*graph["Links"],*graph.get("Conditional",[]),*bundle["extra"]]:
            for piece in (edge,*edge.get("And",())):
                yield piece["Evidence"]
                yield from piece.get("SourceLines",())
    return sorted({(row["File"],row["Line"]) for row in locations()})


def evidence(bundle,z,prefix):
    rows=[]
    last=None
    for path,n in registered(bundle):
        if last!=path:
            lines=z.read(prefix+path).splitlines()
            last=path
        if not 1<=n<=len(lines) or not lines[n-1].strip():
            raise ValueError("invalid registered evidence")
        rows.append([path,n,lines[n-1].decode("utf8")])
    return canonical(rows)


def restore(graph, slug, pin, raw):
    from io import BytesIO
    _,_,scope,_,commit,digest=pin
    if sha256(raw).hexdigest()!=digest:
        raise ValueError("source archive mismatch")
    manifest=json.loads((graph/"manifest.json").read_bytes())
    path=graph/(slug+"-graph.json.gz")
    data=path.read_bytes()
    if sha256(data).hexdigest()!=manifest["files"][path.name]:
        raise ValueError("projection mismatch")
    bundle=json.loads(gzip.decompress(data))
    with ZipFile(BytesIO(raw)) as z:
        if z.comment.decode()!=commit:
            raise ValueError("source commit mismatch")
        prefix=z.namelist()[0].split("/")[0]+"/"+("" if scope=="." else scope+"/")
        transform(bundle,z,prefix)
        sites=evidence(bundle,z,prefix)
    if sha256(canonical(bundle)).hexdigest()!=manifest["original"][slug]:
        raise ValueError("reconstruction mismatch")
    if sha256(sites).hexdigest()!=manifest["evidence"][slug]:
        raise ValueError("source evidence mismatch")
    return bundle,sites


if __name__=="__main__":
    from retrieval.sources.sources import PINS,archive
    manifest=json.loads((GRAPH/"manifest.json").read_bytes())
    for slug,pin in PINS.items():
        obj,sites=restore(GRAPH,slug,pin,archive(slug).read_bytes())
        path=GRAPH/(slug+"-graph.json.gz")
        data=gzip.compress(canonical(obj),mtime=0)
        path.write_bytes(data)
        (GRAPH/(slug+"-sites.json")).write_bytes(sites)
        manifest["files"][path.name]=sha256(data).hexdigest()
        print(slug,"verified graph",manifest["original"][slug],"evidence",len(json.loads(sites)))
    (GRAPH/"manifest.json").write_bytes(canonical(manifest))
