"""Runtime subset of FieldTrace flow13.deploy."""

def public(b):
    g=b['graph']
    def field(f):
        return {k:v for k,v in f.items() if k in (
            'Entity','Column','Field','ColumnSource','Primary','Tag','Type','File','Line','JSON','Note','EmbeddedVia')}
    def model(m):
        obj={k:v for k,v in m.items() if k in ('Name','Table','Key','File','Package','Line','ORM','Note')}
        return dict(obj,Fields=[field(f) for f in m['Fields']])
    def edge(e):
        out={k:e[k] for k in ('Kind','Rule','Evidence','When','Role') if k in e}
        for side in ('From','To'):
            out[side]=field(e[side])
        if e.get('And'):
            out['And']=list(map(edge,e['And']))
        return out
    return dict(graph=dict(Models=list(map(model,g['Models'])),Links=list(map(edge,g['Links'])),
                           Conditional=list(map(edge,g.get('Conditional',[])))),extra=list(map(edge,b['extra'])))
