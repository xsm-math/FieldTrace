"""Runtime subset of FieldTrace flow6.agent."""
from copy import copy
import re
from . import binding
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z_0-9]*')
END = re.compile(r'(?:表|记录|对象)?(?:怎么连(?:表|接)?|怎么关联|如何关联|呢)?[？?。！!\s]*$')
EXCLUDE = re.compile('排除|不经|不经过|跳过|除了|反之|并非|不是|不要')

def canonical_column(owner, reference, fields):
    """Accept a unique declared Go/physical name or a corroborated Field=column."""
    if not isinstance(reference, str) or not 0 < len(reference) <= 256:
        return
    components = [s.strip() for s in reference.split('=')]
    if not 1 <= len(components) <= 2 or not all(IDENTIFIER.fullmatch(s) for s in components):
        return
    scoped = [f for f in fields if f.get('Entity') == owner]
    if len(components) == 1:
        literal = components[0].casefold()
        hits = [f for f in scoped if literal in {f[k].casefold() for k in ('Field', 'Column')}]
    else:
        hits = [f for f in scoped if [f['Field'], f['Column']] == components]
    if len(hits) == 1 and sum(f['Column'] == hits[0]['Column'] for f in scoped) == 1:
        return hits[0]

class Network(binding.Network):
    def __init__(self, g, extras, catalog):
        super().__init__(g, extras, catalog)
        self.large6 = not self.compact4
        # Use our bounded view for large catalogs too. Never enter a legacy
        # planner which needs an additional tool outside the Go allowlist.
        self.compact4 = True
        self.notes6 = {}
        for k, m in self.models.items():
            terms = [w for w in self.words4[k] if len(w) >= 2]
            self.notes6[k] = tuple(dict.fromkeys(terms))

    def terminal(self, k, q):
        for w in self.notes6[k]:
            for hit in re.finditer(re.escape(w), q, re.I):
                if END.fullmatch(q[hit.end():]):
                    return True
        return False

    def normalize5(self, route, q):
        nodes = super().normalize5(route, q)
        if not nodes or binding.direction(q)[1] or EXCLUDE.search(q):
            return nodes
        explicit = self.mentions(q)
        if not (2 <= len(explicit) <= 7 and self.terminal(explicit[-1], q)):
            return nodes
        grounded, _ = self.path(explicit, q)
        if not grounded:
            return nodes
        # Stop on the requested resource only when it is the explicit target
        # of a guarded association. Never remove a requested via or alias.
        if (nodes[:len(explicit)] == explicit and len(nodes) > len(explicit)
                and grounded[-1].get('When') and re.search(r'关联|连到|连接|查到|找到', q)
                and not any(w in q for k in nodes[len(explicit):] for w in self.notes6[k])):
            return explicit
        # An unsupported first node may be a lexical distractor. Replacement
        # requires agreement on the whole suffix and a unique evidenced path.
        if (len(nodes) == len(explicit) and nodes[1:] == explicit[1:]
                and nodes[0] not in explicit and self.path(nodes, q)[1] == 'gap'
                and not any(w in q for w in self.notes6[nodes[0]])):
            return explicit
        return nodes

    def project(self, q, link):
        """Shortlist oversized schemas by hybrid ranking, retaining common neighbors."""
        if not self.large6:
            return self
        explicit = self.mentions(q)
        scores = self.hybrid.rank(q, self.models, explicit)
        ranked = [s['key'] for s in scores]
        via = []
        if link:
            for x, y in zip(explicit, explicit[1:]):
                via.extend(sorted(self.relations[x] & self.relations[y])[:3])
        keys = list(dict.fromkeys(explicit + via + ranked + list(self.models)))
        view = copy(self)
        budget = 4500
        selected = {}
        cols = {}
        for k in keys:
            label = self.menu[k][:78] or self.cards['words'][k][0]
            text = self.columns4[k]
            if len(text) > 950:
                text = ' '.join(f['Column'] for f in self.models[k]['Fields'])
            cost = len(k)*2 + len(label) + (0 if link else len(text)) + 12
            if selected and (cost > budget or (link and budget < 1500)):
                continue
            selected[k] = label
            if not link:
                cols[k] = text[:max(320, budget)]
            budget -= cost
            if len(selected) >= (32 if link else 16):
                break
        view.menu = selected
        if link:
            def limited(lines):
                remaining = max(1100, budget)
                result = []
                for line in lines:
                    pair = line.split(' ', 1)[0].split('=')
                    if not all(v.rpartition('.')[0] in selected for v in pair):
                        continue
                    if len(line) + 4 > remaining:
                        break
                    result.append(line)
                    remaining -= len(line) + 4
                return result
            view.edges = limited(self.edges)
            view.eq4 = limited(self.eq4)
        else:
            view.columns4 = cols
        return view
