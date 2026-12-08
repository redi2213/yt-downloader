"""Registry of the file-host adapters (lab/hosts/*.py).

An adapter is any module of the labx package that has matches(url) and extract(dump); there is no list to edit:
add the file to the "modules" of the dlpsgame_links entry in lab/index.json and it is found here.
"""
import sys
import types


def adapters():
    pkg = sys.modules.get("labx")
    out = []
    for mod in list(vars(pkg).values()) if pkg is not None else []:
        if isinstance(mod, types.ModuleType) and callable(getattr(mod, "matches", None)) \
                and callable(getattr(mod, "extract", None)) and getattr(mod, "NAME", ""):
            out.append(mod)
    return out


def find(url):
    for mod in adapters():
        try:
            if mod.matches(url):
                return mod
        except Exception:
            continue
    return None
