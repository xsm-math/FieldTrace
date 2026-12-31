"""Runtime subset of FieldTrace adapters.catalog."""

def require(result):
    stats=result['status']
    if stats['missing'] or not stats['valid_heads']:
        raise ValueError('incomplete catalog after retries, see status.missing. Refusing silent degradation.')
    return result['cards']
