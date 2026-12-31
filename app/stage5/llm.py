"""Runtime subset of FieldTrace stage5.llm."""
import json
from time import monotonic

def answer(messages,trace,model,limit=128):
    started=monotonic()
    raw=model(messages,limit)
    trace.append(dict(raw,messages=messages,actor='model',limit=limit,
                 model_ms=round((monotonic()-started)*1000,2)))
    try:
        result=json.loads(raw['text'])
        return result if isinstance(result,dict) else {}
    except (ValueError,TypeError):
        return {}
