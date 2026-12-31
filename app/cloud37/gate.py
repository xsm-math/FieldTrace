"""Skip only the vote. MCP, source verification and the task receipt still run."""
import json
import re
from itertools import pairwise

from agent16.engine import digest, resources, unique, validated
from agent16.gate import _index, _pair, _site
from workbench.business import compact
from workbench.path19 import catalog, split_roles
from workbench.planner import _decide, _IDENT, _UNSUPPORTED


def _lookup(state, body):
    """A click or qualified reference must have passed the MCP ownership probe."""
    owner = state.get("owner")
    if (not owner or state.get("probe") != "clarify"
            or owner not in state.get("owner_candidates", ())
            or owner not in body["choices"]
            or body["column"] != state["lookup_query"]
            or body["clarification"] != owner):
        return None, "owner_not_bound"
    ref = owner + "." + body["column"]
    if state.get("followup") != owner and ref not in _IDENT.findall(state["question"]):
        return None, "no_owner_selection"
    return {"entity": owner}, "mcp_owner"


def _field(state, body):
    plan, reason = _decide(body)
    if not plan or reason not in ("qualified_field", "owner_and_column"):
        return None, "no_explicit_field"
    key, _, column = plan["field"].rpartition(".")
    ids = _IDENT.findall(state["question"])
    if ids != [plan["field"]] and not (len(ids) == 2 and set(ids) == {key, column}):
        return None, "multiple_references"
    bundle = resources(state["repo"])[0]
    matches = [f for m in bundle["graph"]["Models"] if m["Key"] == key
               for f in m["Fields"] if f.get("Column") == column and _site(f)]
    if len(matches) != 1:
        return None, "no_unique_column"
    return plan, "indexed_field"


def _titles(state, record, src, dst, via):
    """Only verbatim primary titles, globally unique even against other aliases."""
    text = state["question"]
    if (not src or not dst or _IDENT.search(text)
            or re.search(r"不|非|无须|或|其他|反查|逆查|相反|除了", text)):
        return None
    cards, _ = catalog(state["repo"])
    matches = []
    for key, aliases in cards.items():
        label = aliases[0]
        if not re.fullmatch(r"[\u3400-\u9fff]{2,}", label) or label not in text:
            continue
        if (key not in record["selected"] or text.find(label) != text.rfind(label)
                or any(label in others for k, others in cards.items() if k != key)):
            return None
        matches.append((text.index(label), key, label))
    matches.sort()
    if (len(matches) < 2 or matches[0][2] not in src or matches[-1][2] not in dst
            or bool(via) != (len(matches) > 2)
            or any(label not in via for _, _, label in matches[1:-1])
            or any(i + len(label) > j for (i, _, label), (j, _, _) in pairwise(matches))):
        return None
    return {"tables": [key for _, key, _ in matches]}


def _alternative(path, visible):
    """Check all serialized proofs, including those omitted from the final ballot."""
    neighbors = {}
    for (a, b), rows in visible.items():
        if rows:
            neighbors.setdefault(a, set()).add(b)
            neighbors.setdefault(b, set()).add(a)
    todo = [[path[0]]]
    while todo:
        current = todo.pop()
        if current[-1] == path[-1]:
            if current != path:
                return True
            continue
        todo.extend(current + [k] for k in neighbors.get(current[-1], ()) if k not in current)
    return False


def _path(state, record, body):
    """No inference of omitted bridges, self join roles or competing predicates."""
    src, dst, via = split_roles(state["question"])
    plan, reason = _decide(body)
    natural = reason != "explicit_keys"
    if natural:
        plan = _titles(state, record, src, dst, via)
        if not plan:
            return None, "unbound_titles"
    elif not plan or plan["tables"][0] not in _IDENT.findall(src) or plan["tables"][-1] not in _IDENT.findall(dst):
        return None, "unbound_direction"
    path = plan["tables"]
    if (len(set(path)) != len(path) or via and len(path) == 2):
        return None, "unbound_direction"
    others = [v["tables"] for v in record["planning"]["choices"].values()
              if v["tables"][0] == path[0] and v["tables"][-1] == path[-1]]
    if others != [path]:
        return None, "alternative_bridge"
    bundle = resources(state["repo"])[0]
    net, visible, lost, partial = _index(bundle, record, state["question"])
    if lost or partial or any(len(net.get(a, {}).get(b, {})) != 1 or not visible.get(_pair(a, b))
                   for a, b in pairwise(path)):
        return None, "incomplete_or_parallel"
    if _alternative(path, visible):
        return None, "alternative_bridge"
    return plan, "bound_titles" if natural else "witnessed_path"


def choose(state, record):
    """Return (choice, reason) or (None, reason) to defer to normal Qwen planning."""
    try:
        route = record["route"]
        body = json.loads(record["messages"][-1]["content"], object_pairs_hook=unique)
        choices = record["planning"]["choices"]
        if state["route"] != route or not choices or "?" in choices:
            return None, "unbound_vote"
        text = state["question"] + "\n" + state.get("followup", "")
        if _UNSUPPORTED.search(text) or re.search(r"无需|不经|不选|忽略|除去|或是|反向|逆向|反过来|\bwithout\b", text, re.I):
            return None, "qualifier"
        if route == "lookup":
            plan, reason = _lookup(state, body)
        elif state.get("followup") or body["question"] != state["question"]:
            return None, "context_mismatch"
        elif route == "column":
            plan, reason = _field(state, body)
        elif route == "graph":
            plan, reason = _path(state, record, body)
        else:
            return None, "unknown_route"
        if not plan:
            return None, reason
        matches = [k for k, v in choices.items() if v == plan]
        if len(matches) != 1:
            return None, "no_unique_vote"
        validated(compact(plan), record)
        return matches[0], reason
    except (KeyError, TypeError, IndexError, ValueError, AttributeError):
        return None, "invalid_projection"


def reply(record, letter):
    """Same contract as LocalBus.predict, with explicit zero-cost provenance."""
    view = record["planning"]
    choices = view["choices"]
    if letter == "?" or letter not in choices:
        raise ValueError("not_a_vote")
    raw = compact(choices[letter])
    validated(raw, record)
    rule = dict(type="object", properties={"choice": dict(type="string", enum=[*choices, "?"])},
                required=["choice"], additionalProperties=False)
    fmt = dict(type="json_schema", json_schema=dict(name="vote", strict=True, schema=rule))
    return dict(raw=raw, model_output=compact({"choice": letter}), planner="deterministic",
                prompt=0, completion=0, schema_hash=digest(fmt), ballot_hash=digest(view))
