# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""Cache keys that hold on another machine or in another folder (PORTABLE KEYS, 2026-12-07).

A kept verdict, check verdict or scan run is keyed on what it read: files by path and content, folders,
questions about the application. The paths in it were absolute, so the same application in another
folder (another clone, the CI machine, the server it ships to) matched nothing and every cache started
again from empty.

Here a key is written with its paths named from two fixed places instead:
  - a path inside the application's root is written from the root ("<root>/api/accounts.mho");
  - a path inside the compiler's own folder is written from the compiler folder;
  - any other path is written as it is, so it holds only where that same path holds.
Reading a key turns those names back into paths under the root and compiler folder of THIS run, and
everything a key checks (the content of each file, each folder's listing, each question) is checked
again against those files now. Nothing is trusted because it was written somewhere else: a moved
application reuses a verdict only when every file it read has the same content in its new place.

Only keys pass through here. The verdicts themselves (findings, printed output, the program) name no
absolute path; that was measured on Banking before this was written (parser_proto/timings).
"""
import os

_ROOT = "\x00root"
_COMPILER = "\x00compiler"


def _compiler_dir():
    return os.path.dirname(os.path.abspath(__file__))


def _bases(root):
    bases = []
    if root:
        bases.append((_ROOT, os.path.abspath(root)))
    bases.append((_COMPILER, _compiler_dir()))
    # The longer base first: an application kept inside the compiler's folder is named from its root.
    bases.sort(key=lambda tb: len(tb[1]), reverse=True)
    return bases


def _out(s, bases):
    for tok, base in bases:
        if s == base:
            return tok
        if s.startswith(base + os.sep):
            return tok + "/" + s[len(base) + 1:].replace(os.sep, "/")
    return s


def _in(s, bases):
    for tok, base in bases:
        if s == tok:
            return base
        if s.startswith(tok + "/"):
            return os.path.join(base, *s[len(tok) + 1:].split("/"))
    return s


def _map(obj, fn):
    t = type(obj)
    if t is str:
        return fn(obj)
    if t is dict:
        return {_map(k, fn): _map(v, fn) for k, v in obj.items()}
    if t is list:
        return [_map(x, fn) for x in obj]
    if t is tuple:
        return tuple(_map(x, fn) for x in obj)
    if t is set:
        return {_map(x, fn) for x in obj}
    if t is frozenset:
        return frozenset(_map(x, fn) for x in obj)
    return obj


def portable(obj, root):
    """`obj` with every path inside `root` or the compiler folder named from there."""
    b = _bases(root)
    return _map(obj, lambda s: _out(s, b))


def local(obj, root):
    """`obj` as written by `portable`, with its names turned back into paths under this run's `root`."""
    b = _bases(root)
    return _map(obj, lambda s: _in(s, b))


def env_digest(name, root):
    """An environment variable's value in a key: a path inside the application or the compiler is said
    from there (MOHIO_SCAN_STORE=<app>/.scanstore is the same setting in any folder), any other value as
    it is."""
    import hashlib
    v = os.environ.get(name)
    if v is None:
        return None
    return hashlib.sha256(f"{name}={portable(v, root)}".encode()).hexdigest()


def relative_place(path, root):
    """Where `path` is, said from `root`: the same answer for the same layout in any folder."""
    try:
        return os.path.relpath(os.path.abspath(path), os.path.abspath(root)).replace(os.sep, "/")
    except ValueError:   # another drive on Windows: there is no relative way to say it
        return os.path.abspath(path)


# ── a cache folder shared between machines (MOHIO_SHARED_CACHE) ─────────────────────────────────
#
# MOHIO_SHARED_CACHE=<folder> names a folder one application's builds share (a network drive, or a
# folder synced from object storage). A page whose own kept verdict is missing or stale is looked up
# there, by its place in the application; a verdict found there is checked like any other (every file
# it read, by content, in this run's folder) and used only if it holds. MOHIO_SHARED_CACHE_PUSH=1 also
# writes each verdict kept into the shared folder (the build machine sets it; the others read).

def cache_setting(name):
    """A setting that says only WHERE a cache is kept (MOHIO_SCAN_STORE, MOHIO_SHARED_CACHE,
    MOHIO_SHARED_CACHE_PUSH), read without being noted as something a verdict was built from. Every
    kept result is keyed by the content it was built from, so where it is kept cannot change a finding;
    noting it would make a build that keeps its store in another folder rebuild everything."""
    env = os.environ
    data = getattr(env, "_data", None)
    if data is None:
        return env.get(name)
    raw = data.get(env.encodekey(name))
    return None if raw is None else env.decodevalue(raw)


def shared_folder():
    v = (cache_setting("MOHIO_SHARED_CACHE") or "").strip()
    return os.path.abspath(v) if v else None


def shared_push():
    return bool(shared_folder()) and (cache_setting("MOHIO_SHARED_CACHE_PUSH") or "").strip().lower() in (
        "1", "on", "yes", "true")


def shared_path(kind, local_path, root):
    """The shared folder's copy of a kept file, or None when there is no shared folder or the file is
    not inside the application's root (it has no place that means the same on another machine)."""
    folder = shared_folder()
    if not folder or not root:
        return None
    rel = relative_place(local_path, root)
    if rel.startswith("../") or rel == ".." or os.path.isabs(rel):
        return None
    return os.path.join(folder, kind, *rel.split("/"))
