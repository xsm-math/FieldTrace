"""Runtime subset of FieldTrace flow13.vocab."""
from hashlib import sha256
import json

def raw(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'),sort_keys=True,allow_nan=False).encode()

def digest(obj):
    return sha256(raw(obj)).hexdigest()
