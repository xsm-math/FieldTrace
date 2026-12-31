"""Infer a small *local* translation lexicon from repetitions across schema cards.

No query input. A card supplies at most one vote for any n-gram. A reference
to a name component in one isolated card cannot teach other entities a word.
The resulting suggestions are weak ranking signals, never edits to the cards.
"""
from collections import defaultdict
from math import sqrt
import re
import unicodedata


_PARTS = re.compile(r'[A-Z]+(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|[0-9]+')
_SPANS = re.compile(r'[\u3400-\u9fff]+|[a-z][a-z0-9]*')


def _text(s):
    return unicodedata.normalize('NFKC', s or '').casefold().strip()


def _tokens(name):
    parts = _PARTS.findall(unicodedata.normalize('NFKC', name or ''))
    return tuple(w.lower() for w in parts if w)


def _phrases(tokens):
    for i in range(len(tokens)):
        for n in range(1, min(4, len(tokens)-i)+1):
            part = tokens[i:i+n]
            if sum(map(len, part)) > 1:
                yield i, part


def _ngrams(card, boundary):
    hits = {}
    for rank, title in enumerate(card):
        # Later expressions tend to describe attributes rather than the entity.
        base = (1., .93, .80, .42)[min(rank,3)]
        for match in _SPANS.finditer(_text(title)):
            text = match[0]
            def add(term, strength):
                hits[term] = max(hits.get(term,0.), base * strength)
            if text.isascii():
                if 2 <= len(text) <= 24:
                    add(text, 1.)
                continue
            for i in range(len(text)-1):
                for n in range(2, min(8, len(text)-i)+1):
                    word = text[i:i+n]
                    if base >= .7:
                        boundary[word][0].add(text[i-1] if i else '')
                        boundary[word][1].add(text[i+n] if i+n<len(text) else '')
                    add(word, (.62, .84, 1.)[(i==0)+(i+n==len(text))])
    return hits


def _learn(names, words):
    boundaries = defaultdict(lambda: defaultdict(lambda: (set(),set())))
    members = defaultdict(set)
    documents = defaultdict(dict)
    hits = {}
    short = set()
    for k, name in names.items():
        hits[k] = _ngrams(words.get(k, ()), boundaries[k])
        for word, value in hits[k].items():
            documents[word][k] = value
            if word.isascii():
                short.add(word)
        for _, part in _phrases(name):
            members[part].add(k)
            if len(part)==1:
                short.add(part[0])

    # Resolve initials only when attested and unambiguous in this schema.
    spellings = defaultdict(set)
    for part, keys in members.items():
        if len(part) < 2 or len(keys)<2:
            continue
        initials = ''.join(p[0] for p in part)
        if initials in short and any(initials in hits[k] for k in keys):
            spellings[initials].add(part)

    raw = {}
    affinity = defaultdict(float)
    for part, group in sorted(members.items()):
        if len(group) < 2:
            continue
        candidates = {}
        # Both the English component and its translation may be polysemous.
        # Require reverse specificity or substantial coverage of this family.
        mass = sum(bool(hits[k]) for k in group)
        for word in sorted({w for k in group for w in hits[k]}):
            common = sorted(documents[word].keys() & group)
            n = len(common)
            if n < 2:
                continue
            if word.isascii() and word not in part and word != ''.join(p[0] for p in part):
                continue
            if not word.isascii() and len(word)>4*len(part):
                continue
            if not word.isascii():
                sides = [set().union(*(boundaries[k][word][i] for k in common)) for i in (0,1)]
                if any(len(side)<2 and '' not in side for side in sides):
                    continue
                if not any(word in _text(s) for k in common for s in words[k][:2]):
                    continue
            # If every use shares an additional qualifier, evidence belongs
            # to the larger expression, not to the subword in isolation.
            if not set.intersection(
                    *(set(names[k]) for k in common)) <= set(part):
                continue
            specificity = n / len(documents[word])
            coverage = n / mass
            if coverage < .12 or (coverage<.22 and specificity<.9):
                continue
            if (specificity < .23 and coverage < .52) or (specificity < .54 and coverage < .14):
                continue
            quality = sum(documents[word][k] for k in common) / n
            if quality < .5:
                continue
            reliability = sqrt(n/(n+1))
            score = quality * reliability * (.4 * specificity + .60 * sqrt(coverage))
            score *= 1 if word.isascii() else min(1., 2.65*len(part)/len(word))
            score *= 1 + min(len(word)-2,4)*.025
            if score >= .31:
                candidates[word] = min(score,.96)
                affinity[word] = max(affinity[word], score)
        raw[part]=candidates

    learned = {}
    for part,options in sorted(raw.items()):
        group = members[part]
        candidates = {w:v for w,v in options.items() if v >= .91*affinity[w]}
        # Longer phrases win correlated votes. Do not teach detached fragments
        # of a translation to every sibling sharing one subword.
        ranked = sorted(candidates,key=lambda w:(-candidates[w],-len(w),w))
        good = {}
        for w in ranked:
            if w.isascii() and (w in part or w == ''.join(part)):
                continue
            if any(w in v and w != v
                   and len(documents[v].keys() & group) >= .86*len(documents[w].keys() & group)
                   and affinity[v] >= .6*candidates[w] for v in raw[part]):
                continue
            if any(v in w and len(v)+1 == len(w) and candidates[v] > candidates[w]
                   for v in ranked):
                continue
            good[w] = candidates[w]
            if len(good)==3:
                break
        learned[part] = good
    for acronym, options in spellings.items():
        if len(options)==1:
            part = next(iter(options))
            learned.setdefault(part,{})[acronym] = .94
            for term, value in learned.get((acronym,),{}).items():
                learned[part].setdefault(term,value*.85)
            other = learned.setdefault((acronym,),{})
            for term, value in learned[part].items():
                if term != acronym:
                    other.setdefault(term,value*.85)
    return learned


def induce(models, words):
    """Return entity key -> normalized new term -> confidence (at most 24)."""
    names = {m['Key']:_tokens(m['Name']) for m in models}
    learned = _learn(names, words)
    result = {}
    for key, name in sorted(names.items()):
        known = {_text(s) for s in words.get(key,())}
        candidates = {}

        def add(term, value):
            if value < .17 or term in known or term == ''.join(name):
                return
            candidates[term] = max(candidates.get(term,0.), min(value,1.))

        for i, part in _phrases(name):
            fraction = len(part)/len(name)
            # Prefer the free-standing entity over its qualified names
            # when there is no evidence for the extra modifiers.
            scale = 1. if fraction==1 else .38 + .4*fraction + .08*(i+len(part)==len(name))
            for word, value in learned.get(part,{}).items():
                add(word,scale*value)
            # Compose adjacent expressions only from separate, well-supported
            # constituent translations. Limit the fanout to 2 x 2 per cut.
            if len(part) < 2:
                continue
            for pos in range(1,len(part)):
                left = list(learned.get(part[:pos],{}).items())[:2]
                right = list(learned.get(part[pos:],{}).items())[:2]
                for a,sa in left:
                    for b,sb in right:
                        if (min(sa,sb) >= .49 and len(a)+len(b)<=10 and a not in b and b not in a
                                and not any(a.endswith(b[:j]) for j in range(1, min(len(a), len(b))))):
                            add(a+b,.68 * scale * sqrt(sa*sb))
        ranking = sorted(candidates,key=lambda w:(-candidates[w],-len(w),w))
        result[key] = {w:round(candidates[w],5) for w in ranking[:24]}
    return result
