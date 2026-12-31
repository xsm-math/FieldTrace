"""Runtime subset of FieldTrace semantic."""

def reverse(edge):
    out=dict(edge,From=edge['To'],To=edge['From'])
    if edge.get('And'):
        out['And']=[dict(From=p['To'],To=p['From']) for p in edge['And']]
    return out
