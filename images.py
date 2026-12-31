"""Pin independent official Linux/amd64 images. A different image at our alias is an error."""
from pathlib import Path
import json
import subprocess as sp

def cmd(*args):
    return sp.check_output(["docker",*args],text=True,timeout=420).strip()

def inspect(name):
    p=sp.run(["docker","image","inspect",name,"-f","{{.Id}} {{.Os}}/{{.Architecture}}"],
             text=True,capture_output=True,timeout=25)
    return p.stdout.strip() if not p.returncode else ""

def prepare(offline=False):
    for name,desc in json.loads(Path("images.json").read_bytes()).items():
        ref="docker.io/library/"+name+"@"+desc["digest"]
        want=desc["config"]+" linux/amd64"
        tag=desc["local"]
        alias=inspect(tag)
        if alias and alias!=want:
            raise ValueError("unexpected cached image "+name)
        if not alias:
            if inspect(desc["config"])!=want:
                if offline:raise ValueError("offline cache missing "+ref)
                cmd("pull","--platform=linux/amd64",ref)
                if inspect(ref)!=want:raise ValueError("unexpected fetched image "+name)
            cmd("tag",desc["config"],tag)
        if inspect(tag)!=want:raise ValueError("image pin mismatch "+name)
        print("image",name,desc["tag"],desc["config"],flush=True)

if __name__=="__main__":
    import sys
    prepare("--offline" in sys.argv)
