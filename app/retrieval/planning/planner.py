"""Choose only auditable, query-compatible predicates under a single message budget."""
from retrieval import context
from . import constraints


def packer(bundle):
    choose=constraints.selector(bundle['graph'],bundle['extra'])

    def pack(req,picked,joins,count):
        # Index offsets always refer to the unfiltered graph, not a sorted copy.
        allowed=choose(req.question)
        record=context._graph(req,picked,allowed,count)
        if not record:
            return record
        ordered=context._ordered(req,picked,allowed)
        size=len(record['sources'])
        if size==len(ordered):
            return record
        # Preserve highest-priority witnesses. Use leftover space for smaller
        # complete alternatives if the next long composite was too expensive.
        chosen=list(ordered[:size])
        for edge in ordered[size+1:]:
            candidate=chosen+[edge]
            trial=context._graph(req,picked,candidate,count)
            if trial is not None and len(trial['sources'])==len(candidate):
                # The original set had omitted alternatives. Keep that signal.
                from json import loads
                body=loads(trial['messages'][-1]['content'])
                del body['question']
                updated=context._request(req,dict(body,partial=True),count)
                if updated is not None:
                    chosen=candidate
                    record=dict(updated,sources=trial['sources'])
        return record
    return pack
