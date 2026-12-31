"""Runtime subset of FieldTrace trial27.logic."""
import re

def unique(f):
    tag=f.get('Tag','')
    for kind,val in re.findall(r'(gorm|xorm):"([^"]*)"',tag.lower()):
        if kind=='xorm' and 'unique' in val.split():return True
        if kind=='gorm' and any(x.strip() in ('unique','uniqueindex','unique_index') for x in val.split(';')):return True
    return False
