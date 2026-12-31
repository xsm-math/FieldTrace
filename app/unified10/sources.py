"""Runtime subset of FieldTrace unified10.sources."""
from pathlib import Path
import re
import stat
ROOT = Path(__file__).resolve().parents[1]
_DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])', re.I)

def _unsafe(part):
    return (not part or part.endswith((' ', '.')) or _DEVICE.fullmatch(part.split('.')[0].rstrip())
            or any(ord(c) < 32 or c in '<>:"\\|?*' for c in part))

def _layout(z):
    """Strip exactly one top directory and reject aliases, traversal and special files."""
    top = None
    files, dirs, aliases, seen = {}, set(), {}, set()
    for item in z.infolist():
        name = item.orig_filename
        parts = name.removesuffix('/').split('/')
        top = top or parts[0]
        kind = stat.S_IFMT(item.external_attr >> 16)
        if (parts[0] != top or any(_unsafe(p) for p in parts) or name in seen
                or kind not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)
                or (len(parts) == 1 and not item.is_dir())):
            raise ValueError(f'unsafe archive entry: {name!r}')
        seen.add(name)
        for i in range(1, len(parts)):
            path = '/'.join(parts[1:i+1])
            directory = item.is_dir() or i < len(parts)-1
            key = (path, directory)
            if aliases.setdefault(path.casefold(), key) != key:
                raise ValueError(f'conflicting archive entry: {name!r}')
            if directory:
                dirs.add(path)
            else:
                files[path] = item
    if not files:
        raise ValueError('empty archive')
    return files, dirs
