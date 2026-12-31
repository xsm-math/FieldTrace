"""Runtime subset of FieldTrace compress9.tokenizer."""
from base64 import b64decode
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata
ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / '.data' / 'c9-tok'
REV = 'c93e56b88723044caa5fb44d752795e41f7a0cc8'
FILES = {
    'tiktoken.model': '0962a705e31bbe4a227efd28017240ad97378a5aeb16ea0fa0b818048dda7315',
    'tokenizer_config.json': '905ca410d792e6ac350c8b3047f49ea51ab5e9a2e83f054226a68cf458112d15',
    'chat_template.jinja': '33d8fe1cbc49b3320af4afe54b00b9cb14dbf26745e2284fa601bbf46eb958e0',
    'LICENSE': 'bbedc3fda3305820b977265f01b8619d87570a6739de3a5582c3464840f1e57a',
}

def _read(name):
    data = (ASSETS / name).read_bytes()
    if sha256(data).hexdigest() != FILES[name]:
        raise ValueError('Qwen4 tokenizer asset drift: ' + name)
    return data

@lru_cache(maxsize=1)
def _assets():
    config = json.loads(_read('tokenizer_config.json'))
    _read('chat_template.jinja')
    _read('LICENSE')
    ranks = {b64decode(token): int(rank)
             for token, rank in (line.split() for line in _read('tiktoken.model').splitlines())}
    if len(ranks) != 248044:
        raise ValueError('unexpected Qwen4 BPE vocabulary')
    specials = [v['content'] for v in config['added_tokens_decoder'].values()]
    special = re.compile('|'.join(map(re.escape, sorted(specials, key=len, reverse=True))))
    # Keep offsets and contractions intact; run Python re on one codepoint per category.
    pattern = (config['pretokenize_regex']
               .replace(r'\p{L}', 'a-zA-Z').replace(r'\p{M}', '\x01').replace(r'\p{N}', '0-9'))
    pattern = pattern.replace('|0-9|', '|[0-9]|')
    return ranks, special, re.compile(pattern)

@lru_cache(maxsize=8192)
def _category(ch):
    if ch.isascii():
        return ch if ch != '\x01' else '!'
    typ = unicodedata.category(ch)[0]
    if typ == 'L':
        return 'X'
    if typ == 'M':
        return '\x01'
    if typ == 'N':
        return '0'
    return '\t' if ch.isspace() else '!'

@lru_cache(maxsize=65536)
def _piece(text):
    data = text.encode('utf8')
    ranks = _assets()[0]
    if data in ranks:
        return 1
    # Merge the adjacent pair with smallest rank. Equal ranks use the leftmost pair.
    parts = [data[i:i+1] for i in range(len(data))]
    while len(parts) > 1:
        first = len(ranks)
        for i in range(len(parts)-1):
            rank = ranks.get(parts[i] + parts[i+1])
            if rank is not None and rank < first:
                first, at = rank, i
        if first == len(ranks):
            break
        parts[at:at+2] = [parts[at] + parts[at+1]]
    return len(parts)

@lru_cache(maxsize=256)
def _ordinary(text):
    pattern = _assets()[2]
    mapped = ''.join(map(_category, text))
    total = last = 0
    for m in pattern.finditer(mapped):
        if last != m.start():
            raise ValueError('unhandled pretoken')
        total += _piece(text[last:m.end()])
        last = m.end()
    if last != len(text):
        raise ValueError('incomplete pretokenization')
    return total

def _count(text):
    special = _assets()[1]
    total = start = 0
    for match in special.finditer(text):
        total += _ordinary(text[start:match.start()]) + 1
        start = match.end()
    return total + _ordinary(text[start:])

class Counter:
    """Count messages sent to llama.cpp b13418 with thinking disabled, without tools."""
    exact = True

    def __init__(self):
        _assets()

    def count(self, messages):
        if not isinstance(messages, (list, tuple)) or not messages:
            raise ValueError('expected nonempty messages')
        pieces = ['<|im_start|>system\nReasoning effort is set to off.<|im_end|>\n']
        for message in messages:
            if (not isinstance(message, dict) or set(message) != {'role', 'content'}
                    or message['role'] not in ('system', 'user') or not isinstance(message['content'], str)):
                raise ValueError('supported only for text system/user messages')
            pieces.extend(('<|im_start|>', message['role'], '\n', message['content'], '<|im_end|>\n'))
        pieces.append('<|im_start|>assistant\n<think></think>')
        return _count(''.join(pieces))
