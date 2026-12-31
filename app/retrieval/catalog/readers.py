"""Runtime subset of FieldTrace flow13.readers."""
import gzip, json
from retrieval.sources.sources import ROOT, PINS
OUT=ROOT/'reports/flow13'

def load(p):
    return json.loads(gzip.decompress(p.read_bytes()) if p.suffix=='.gz' else p.read_bytes())
