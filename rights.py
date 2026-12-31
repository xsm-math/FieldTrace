"""Offline release checks. Validate the declared license scope and data inputs."""
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import re

ROOT=Path(__file__).resolve().parent
APACHE="cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
QWEN_LICENSE="bbedc3fda3305820b977265f01b8619d87570a6739de3a5582c3464840f1e57a"

def require(ok,msg):
    if not ok:
        raise ValueError(msg)

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def walk(v):
    if isinstance(v,dict):
        yield v
        for item in v.values():
            yield from walk(item)
    if isinstance(v,list):
        for item in v:
            yield from walk(item)

def check(root=ROOT):
    def read(name):
        return json.loads((root/name).read_bytes())
    require(digest(root/"LICENSE")==APACHE,"unexpected project license")
    notice=(root/"NOTICE").read_text("utf8")
    for text in ("Copyright 2025 coze-dev Authors","Copyright CCF ODC.","Copyright 2026 Alibaba Cloud",
                 "Copyright 2022-2026 The Apache Software Foundation"):
        require(text in notice,"missing attribution")
    data=read("DATA.json")
    require(data["license"]=="Apache-2.0" and data["model"]["license_sha256"]==QWEN_LICENSE,
            "invalid data licensing metadata")
    inv=read("third_party/inventory.json")["components"]
    sources={c["name"]:c for c in inv if c["kind"]=="source"}
    for comp in inv:
        for item in comp["notices"]:
            path=root/"third_party"/item["file"]
            require(path.resolve().is_relative_to((root/"third_party").resolve()) and
                    digest(path)==item["sha256"],"third-party notice mismatch")
            if item["member"].endswith("devlake-1.0.3/NOTICE"):
                require(path.read_text("utf8").strip() in notice,"incomplete DevLake NOTICE")
    require(digest(root/"third_party/texts"/(QWEN_LICENSE+".txt"))==QWEN_LICENSE,"Qwen license")
    base=Path("app/reports")
    manifest=read(base/"flow14/manifest.json")
    words=read(base/"flow13/words.json")
    require(set(words)==set(data["sources"])=={"night","lake","coze"},"unexpected catalog")
    require(digest(root/base/"flow13/words.json")==data["catalog_sha256"],"catalog changed")
    total=Counter()
    for slug,info in data["sources"].items():
        origin=sources[info["repo"]]
        require(info["commit"]==origin["commit"] and info["sha256"]==origin["sha256"]
                and info["license"]==origin["spdx"]=="Apache-2.0","incorrect source attribution")
        file=root/base/"flow14"/(slug+"-graph.json.gz")
        require(info["projection"]==manifest["files"][file.name]==digest(file)
                and info["restored"]==manifest["original"][slug]
                and info["evidence"]==manifest["evidence"][slug],"unregistered graph")
        obj=json.loads(gzip.decompress(file.read_bytes()))
        keys={m["Key"] for m in obj["graph"]["Models"]}
        counts=Counter()
        files=set()
        for row in walk(obj):
            require(not ({"Text","Tag","Predicate"} & row.keys()),"unprojected upstream text")
            if "File" in row:
                files.add(row["File"])
                require(row["File"].endswith((".go",".sql")),"unexpected path type")
            for key in ("Text","Tag","Predicate"):
                if "_"+key+"Ref" in row:
                    counts[key]+=1
        counts.update(files=len(files),models=len(keys),cards=len(words[slug]),
                      aliases=sum(map(len,words[slug].values())))
        require(set(words[slug])<=keys and dict(counts)==info["counts"],"invalid data counts")
        for aliases in words[slug].values():
            require(1<=len(aliases)<=5 and len(aliases)==len(set(aliases)),"bad alias set")
            for alias in aliases:
                require(re.fullmatch(r"[\w\u3400-\u9fff+ .\-]{2,18}",alias)
                        and re.search(r"[\u3400-\u9fff]",alias)
                        and not re.search(r"\d{5}",alias),"invalid alias")
        total.update(counts)
    return dict(license="Apache-2.0",components=len(inv),data=dict(total))

if __name__=="__main__":
    print(json.dumps(check(),sort_keys=True))
