# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""The serve-startup ROUTE TABLE cache (item 3, the route-table half of the serve-verdict bake).

WHAT IT KEEPS. Starting `mio serve <dir>` discovers routes before it compiles anything: it walks the
directory, parses every page to read its declared `at /path`, and refuses two files that claim one route
or a page that collides with a runtime route. With the per-page verdict baked (mohio_verdict_cache) the
compile loop reuses each page and parses nothing, so this route-discovery parse is the last parse a cold
boot still pays. This keeps the discovered table -- the url->file routes and the journey spines -- in one
file at the application root (`.mio.routes`), so a boot whose files are unchanged reuses it and runs no
walk, no per-page parse and no clash check.

WHY A CLASH CHECK CAN BE SKIPPED ON REUSE, SAFELY. The table is written only AFTER the two clash checks
pass (a clash exits before the store), so a kept table is always one that passed them. Its key is EVERY
`.mho` under the root, by both NAME and CONTENT, plus the compiler: any edit, rename, move, appearance or
removal of a `.mho` changes the key, so a kept table is reused only when the files are byte-for-byte what
they were when it passed. A routing-affecting change can never be missed -- the table is refused and the
walk re-derives, the same governance gate the verdict cache uses. This is the one guard the C06 overlap
map warned an optimizer must not weaken: the key is the whole source tree, not a names-only digest.

MOHIO_ROUTE_CACHE=off turns it off; nothing is read or written.
"""
import hashlib
import os
import pickle

import mohio_verdict_cache as _vc           # reuse the verdict cache's content-key machinery

ROUTE_CACHE_VERSION = "1"
_NAME = ".mio.routes"


def enabled():
    return os.environ.get("MOHIO_ROUTE_CACHE", "").strip().lower() not in ("off", "0", "false", "no")


def _path_for(app_root):
    return os.path.join(os.path.abspath(app_root), _NAME)


def _key(app_root):
    """The key a kept table is reused only when it still matches: the compiler (grammar, modules, data,
    language versions) and EVERY `.mho` under the root, by name and by content. Walking the tree once here
    is the whole point -- it is cheaper than the per-page parse it replaces, and it is complete."""
    root = os.path.abspath(app_root)
    return {
        "version": ROUTE_CACHE_VERSION,
        "the compiler": _vc._compiler_digest(),
        "every .mho by name": _vc._tree_names_digest(root, recursive=True),
        "every .mho by content": _vc._tree_digest(root, lambda f: f.endswith(".mho"), True, "route-content"),
    }


def store(app_root, mho_files, journeys):
    """Keep the discovered table beside the application root. Paths are kept RELATIVE to the root so the
    same application in another folder (another machine, another container path) reuses it. Returns None,
    or a sentence saying why it could not be kept."""
    root = os.path.abspath(app_root)
    entry = {
        "key": _key(root),
        "mho_files": [(u, os.path.relpath(os.path.abspath(p), root).replace(os.sep, "/")) for u, p in mho_files],
        "journeys": [os.path.relpath(os.path.abspath(j), root).replace(os.sep, "/") for j in journeys],
    }
    path = _path_for(root)
    tmp = path + f".{os.getpid()}.tmp"
    try:
        with open(tmp, "wb") as fh:  # EGRESS-EXEMPT: the route table is kept on this machine at the app root; it is never served (mohio_server denies a dotfile)
            pickle.dump(entry, fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)
    except (OSError, pickle.PicklingError, TypeError) as e:
        try:
            os.remove(tmp)
        except OSError:  # SILENT-OK: the temporary file was never written
            pass
        return f"the route table could not be kept at the application root ({type(e).__name__}: {e})"
    return None


def load(app_root):
    """(table, None) for a table that still holds, where table is {"mho_files": [(url, abs_path)],
    "journeys": [abs_path]}; (None, why) when it was refused for a reason worth saying; (None, None) when
    there was none to reuse."""
    root = os.path.abspath(app_root)
    path = _path_for(root)
    try:
        with open(path, "rb") as fh:
            entry = pickle.load(fh)
    except FileNotFoundError:
        return None, None
    except Exception:  # SILENT-OK: an unreadable table is re-derived, and the reason is said
        return None, f"{_NAME} could not be read"
    if not isinstance(entry, dict) or not isinstance(entry.get("key"), dict):
        return None, "the route table was written by another build of the cache"
    now = _key(root)
    for name, digest in now.items():
        if entry["key"].get(name) != digest:
            return None, (f"{name} changed" if name != "version"
                          else "the route table was written by another build of the cache")
    table = {
        "mho_files": [(u, os.path.join(root, os.path.normpath(r))) for u, r in entry.get("mho_files", [])],
        "journeys": [os.path.join(root, os.path.normpath(r)) for r in entry.get("journeys", [])],
    }
    if not table["mho_files"]:
        return None, "the kept route table named no routes"
    return table, None
