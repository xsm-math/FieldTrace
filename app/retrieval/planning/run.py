"""Runtime subset of FieldTrace flow14.run."""
from retrieval.sources.common import hexdigest
from retrieval.catalog.readers import load, ROOT, PINS, OUT as BASE
from retrieval.catalog.vocab import digest
from retrieval.catalog.query import Counter as Tokenizer
OUT=ROOT/'reports/flow14'
CATALOG='a74e4ebfe9af0304689feafcba088dc22de37eba370f6b9cdf8fc3334c53a1c6'

def catalogs():
    words=load(BASE/'words.json')
    if digest(words)!=CATALOG or set(words)!=set(PINS):
        raise ValueError('catalog digest mismatch')
    return words

def path(slug,stage='graph'):
    return OUT/f'{slug}-{stage}.json.gz'
