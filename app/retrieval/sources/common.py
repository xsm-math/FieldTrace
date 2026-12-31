"""Runtime subset of FieldTrace blind12.common."""
from hashlib import sha256

def hexdigest(p):
    return sha256(p.read_bytes()).hexdigest()
