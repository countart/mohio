# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""The per-page check verdict cache: `mio check <folder>` reuses a page's verdict from the last run when
nothing that verdict was built from has changed (RULED by Ron 2026-11-30, the incremental recheck).

WHY PER PAGE, AND NEVER ONE KEY FOR THE WHOLE APPLICATION. A key over every file of the application
speeds only the recheck in which nothing changed: the moment one page is edited, every page is checked
again. The loop a developer actually runs is "edit one file, check the folder", and there the pages that
do not depend on the edit are the ones to skip. So each page is keyed on what ITS verdict was built from,
and only on that.

WHAT A PAGE'S KEY HOLDS. A stale clean verdict is a false clean, the worst answer a governance compiler can
give, so the key is not a list somebody wrote down. It is RECORDED while the verdict is built:
  - every file the check OPENED for reading, by content (the page, its journeys, every include and
    `{{ include }}` file, a sector profile, a langmap pack, a .mioconfig, whatever else it read);
  - every folder it LISTED, by the names in it, so a file appearing in a folder the check walked changes
    the key;
  - every file it asked about without opening (exists, is a file, is a folder) and the answer, so a file
    appearing where the check looked for one and found none changes the key;
  - every environment variable it read, by a hash of its value;
  - the compiler itself (every module, the grammar, mohio_data, the Python and Lark versions) and the
    options the check was run with.
A FACT ABOUT OTHER PAGES is recorded as the questions the page's scanners asked of it, not as the other
pages' text: "is `total` set on another page" and its answer, the journey spine's answers for the
decisions a journey declares, the application's connection lines. Reuse asks each question again of the
pages as they are now, so an edit elsewhere invalidates this page exactly when it changes an answer this
page's verdict used. Recording their text instead would put every page into every key, the whole-app key.

A MEMO IS NOT A WAY AROUND THE RECORD. The check computes some things once per run and hands them to every
page (a journey's assembled program, a shared segment's findings): a later page that took the memo read
nothing, so the reads the memo was built from are kept with it and added to every page that uses it.

WHAT IS NEVER REUSED. A verdict with an error (it is rebuilt every time, so a fixed program is never
refused from a stale record). A verdict whose check read today's date (the webhook secret rotation check),
because identical source can change its answer from one day to the next: such a page is checked in full
every run.

MOHIO_CHECK_CACHE=off reads and writes nothing; =verify checks every page in full and refuses if a verdict
the cache would have reused differs from the one just built.
"""
import hashlib
import os
import pickle
import sys

# Imported once, here, before any hook is installed: the hook below runs on every file opened, and an
# import made from inside it would open the module's own file and run the hook again.
from mohio_verdict_cache import (_compiler_digest, _derived_or_compiler, _sha as _vsha,
                                 _HERE as _COMPILER_DIR)

CACHE_VERSION = 1
SUFFIX = ".mho.checkcache"


def mode():
    v = os.environ.get("MOHIO_CHECK_CACHE", "").strip().lower()
    if v in ("off", "0", "false", "no"):
        return "off"
    if v == "verify":
        return "verify"
    return "on"


def path_for(page_path):
    return os.path.splitext(os.path.abspath(page_path))[0] + SUFFIX


# ── the record ──────────────────────────────────────────────────────────────────────────────────

class Deps:
    """What one verdict was built from. Plain data, so it pickles beside the verdict."""

    def __init__(self):
        self.files = set()        # opened for reading
        self.listings = set()     # folders listed
        self.probes = {}          # (kind, path) -> answer
        self.env = set()          # variable names read
        self.queries = {}         # (fact label) -> {question: answer}
        self.wholes = set()       # fact labels read whole
        self.uncacheable = None   # why this verdict may never be reused

    def merge(self, other):
        self.files |= other.files
        self.listings |= other.listings
        for k, v in other.probes.items():
            self.probes.setdefault(k, v)
        self.env |= other.env
        for label, qs in other.queries.items():
            mine = self.queries.setdefault(label, {})
            for q, a in qs.items():
                mine.setdefault(q, a)
        self.wholes |= other.wholes
        if other.uncacheable and not self.uncacheable:
            self.uncacheable = other.uncacheable


_STACK = []          # the open records, innermost last; every read lands in all of them
_SUSPENDED = [0]     # >0 while a fact recorded by its questions is being worked out


def recording():
    return bool(_STACK) and not _SUSPENDED[0]


def _note(fn):
    if _STACK and not _SUSPENDED[0]:
        for d in _STACK:
            fn(d)


class record:
    """`with record() as deps:` notes into `deps` (and every record open around it) what is read inside."""

    def __init__(self):
        self.deps = Deps()

    def __enter__(self):
        _install()
        _STACK.append(self.deps)
        return self.deps

    def __exit__(self, *exc):
        _STACK.remove(self.deps)
        return False


class suspended:
    """Inside, nothing is recorded: the fact being worked out is recorded by the questions asked of it.

    It counts only while a record is open, which only `mio check` opens, one page at a time. The facts
    it wraps are also worked out by `mio serve`, where requests run at once: an unlocked counter written
    there would be a race on process-wide state (tests/process_state_table.txt), so it is not written."""

    def __enter__(self):
        self.counted = bool(_STACK)
        if self.counted:
            _SUSPENDED[0] += 1

    def __exit__(self, *exc):
        if self.counted:
            _SUSPENDED[0] -= 1
        return False


class _NoRecord:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


def maybe_record():
    """A record for a memo being built, only while a verdict is being recorded: the hooks are never
    installed by a run that keeps no verdicts (the cache off, or `mio serve`)."""
    return record() if _STACK else _NoRecord()


def replay(deps):
    """A memo was used: what it was built from is part of this verdict too. A memo built while nothing
    was recording has no record of its reads, so a verdict that uses it is never kept: missing a
    dependency is a false clean, and refusing to keep the verdict costs one recheck."""
    if not _STACK or _SUSPENDED[0]:
        return
    if deps is None:
        uncacheable("it used a shared result built before its reads were recorded")
        return
    _note(lambda d: d.merge(deps))


def uncacheable(why):
    _note(lambda d: setattr(d, "uncacheable", d.uncacheable or why))


# A fact about other pages, recorded by the questions asked of it.
_FACTS = {}          # label kind -> function(*args) answering the fact as it is now


# How each fact reads in the reason a kept verdict was checked again.
_FACT_WORDS = {"other_page_sets": "set on another page",
               "spine": "written on a page under the journey",
               "connections": "the application's connection lines"}


def fact(kind, compute):
    _FACTS[kind] = compute


NONEMPTY = "\x00nonempty"     # the question "does this set hold anything"


class RecordedSet(frozenset):
    """A frozenset that notes each membership question asked of it, and notes the whole value if it is
    read any other way. Made only while a verdict is being recorded; otherwise the plain set is used."""

    def __new__(cls, items, label):
        self = super().__new__(cls, items)
        self._label = label
        return self

    def __contains__(self, item):
        answer = frozenset.__contains__(self, item)
        label = self._label
        _note(lambda d: d.queries.setdefault(label, {}).setdefault(item, answer))
        return answer

    def __bool__(self):
        # "is anything here at all" is its own question, so a scanner that tests the set before asking it
        # does not put the whole set into the key.
        answer = frozenset.__len__(self) > 0
        label = self._label
        _note(lambda d: d.queries.setdefault(label, {}).setdefault(NONEMPTY, answer))
        return answer

    def _whole(self):
        label = self._label
        _note(lambda d: d.wholes.add(label))

    def __iter__(self):
        self._whole()
        return frozenset.__iter__(self)

    def __len__(self):
        self._whole()
        return frozenset.__len__(self)

    def __reduce__(self):
        return (frozenset, (list(frozenset.__iter__(self)),))


for _op in ("__and__", "__or__", "__sub__", "__xor__", "__rand__", "__ror__", "__rsub__", "__rxor__",
            "union", "intersection", "difference", "symmetric_difference", "issubset", "issuperset",
            "isdisjoint", "__eq__", "__ne__", "__le__", "__lt__", "__ge__", "__gt__", "copy"):
    def _make(name):
        base = getattr(frozenset, name)

        def method(self, *a, **k):
            self._whole()
            return base(frozenset(frozenset.__iter__(self)), *a, **k)
        method.__name__ = name
        return method
    setattr(RecordedSet, _op, _make(_op))
RecordedSet.__hash__ = frozenset.__hash__


def recorded_set(items, kind, *args):
    """`items` as a RecordedSet when a verdict is being recorded, else unchanged."""
    if not _STACK:
        return items
    return RecordedSet(items, (kind,) + tuple(args))


def whole(kind, *args):
    """A fact read whole (every page's connection lines): its value is part of the key."""
    label = (kind,) + tuple(args)
    _note(lambda d: d.wholes.add(label))


# ── the hooks that see the reads ────────────────────────────────────────────────────────────────

_installed = [False]


def _is_compiler_or_derived(path):
    """A read whose content is already in the key another way: the compiler, its data, the parse caches,
    the interpreter's own library, and a kept check verdict."""
    return _derived_or_compiler(path) or path.endswith(SUFFIX)


def _audit(event, args):
    if not _STACK or _SUSPENDED[0]:
        return
    if event == "open":
        path, mode_, flags = (tuple(args) + (None, None, None))[:3]
        if isinstance(path, int) or path is None:
            return
        if mode_ is not None:
            if any(c in str(mode_) for c in "wax+"):
                return
        elif isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR):
            return
        try:
            p = os.path.abspath(os.fsdecode(path))
        except (TypeError, ValueError):  # SILENT-OK: not a filesystem path; nothing was read from disk
            return
        if not _is_compiler_or_derived(p):
            _note(lambda d: d.files.add(p))
    elif event in ("os.listdir", "os.scandir"):
        path = args[0] if args else None
        if isinstance(path, int):
            return
        try:
            p = os.path.abspath(os.fsdecode(path if path is not None else "."))
        except (TypeError, ValueError):  # SILENT-OK: not a folder path; nothing was listed
            return
        if (os.path.normcase(p) != os.path.normcase(_COMPILER_DIR)
                and not _is_compiler_or_derived(p + os.sep)):
            _note(lambda d: d.listings.add(p))


def _wrap_probe(kind, real):
    def probe(path, *a, **k):
        answer = real(path, *a, **k)
        if _STACK and not _SUSPENDED[0]:
            try:
                p = os.path.abspath(os.fsdecode(path))
            except (TypeError, ValueError):  # SILENT-OK: not a filesystem path; nothing was asked of the disk
                return answer
            if not _is_compiler_or_derived(p):
                _note(lambda d: d.probes.setdefault((kind, p), bool(answer)))
        return answer
    probe.__wrapped__ = real
    return probe


def _wrap_path_probe(kind, real):
    def probe(self, *a, **k):
        answer = real(self, *a, **k)
        if _STACK and not _SUSPENDED[0]:
            p = os.path.abspath(str(self))
            if not _is_compiler_or_derived(p):
                _note(lambda d: d.probes.setdefault((kind, p), bool(answer)))
        return answer
    probe.__wrapped__ = real
    return probe


class _RecordingEnviron(type(os.environ)):
    """os.environ itself, sharing its storage, that notes the name of every variable read while a verdict
    is being recorded."""

    def __init__(self, real):
        super().__init__(real._data, real.encodekey, real.decodekey, real.encodevalue, real.decodevalue)

    def __getitem__(self, key):
        _note(lambda d: d.env.add(key))
        return super().__getitem__(key)


def _install():
    if _installed[0]:
        return
    _installed[0] = True
    sys.addaudithook(_audit)
    import pathlib
    for kind in ("exists", "isfile", "isdir"):
        setattr(os.path, kind, _wrap_probe(kind, getattr(os.path, kind)))
    for kind, attr in (("exists", "exists"), ("isfile", "is_file"), ("isdir", "is_dir")):
        setattr(pathlib.Path, attr, _wrap_path_probe(kind, getattr(pathlib.Path, attr)))
    if not isinstance(os.environ, _RecordingEnviron):
        os.environ = _RecordingEnviron(os.environ)


# ── the key and the check of it ─────────────────────────────────────────────────────────────────

def _sha(path):
    return _vsha(path)


def _listing(path):
    try:
        names = sorted(os.listdir(path))
    except FileNotFoundError:  # SILENT-OK: absence is its own state, and a folder appearing changes it
        return "absent"
    except NotADirectoryError:
        return "file"
    except PermissionError:
        return "unreadable"
    return hashlib.sha256("\0".join(names).encode("utf-8", "surrogatepass")).hexdigest()


def _probe(kind, path):
    fn = getattr(os.path, kind)
    fn = getattr(fn, "__wrapped__", fn)
    return bool(fn(path))


def _env_hash(name, root=None):
    import mohio_portable as _mp
    return _mp.env_digest(name, root)


_FACT_MEMO = {}


def _fact_now(label):
    if label not in _FACT_MEMO:
        compute = _FACTS.get(label[0])
        if compute is None:
            raise KeyError(label[0])
        with suspended():
            _FACT_MEMO[label] = compute(*label[1:])
    return _FACT_MEMO[label]


def fact_value(label):
    """A fact as it is now, worked out once per run (one fact may be built from another)."""
    return _fact_now(label)


def _whole_digest(label):
    return hashlib.sha256(repr(_canonical(_fact_now(label))).encode()).hexdigest()


def _canonical(v):
    if isinstance(v, (set, frozenset)):
        return sorted(_canonical(x) for x in v)
    if isinstance(v, dict):
        return sorted((repr(k), _canonical(x)) for k, x in v.items())
    if isinstance(v, (list, tuple)):
        return [_canonical(x) for x in v]
    return repr(v)


_ROOT = [None]      # the folder this check is of; a key names the paths inside it from here (mohio_portable)


def set_root(target):
    """The folder a key's paths are named from: the folder checked, or the folder of the file checked."""
    t = os.path.abspath(target)
    _ROOT[0] = t if os.path.isdir(t) else os.path.dirname(t)


def options_digest(args, target):
    """The options a folder check was run with that change what it prints, and where it was run from.
    PORTABLE KEYS: where it was run from is said from the folder checked (the printed names are relative
    to it), so the same check of the same application in another folder has the same options."""
    import mohio_portable as _mp
    set_root(target)
    keep = {k: repr(getattr(args, k, None)) for k in sorted(vars(args)) if not k.startswith("_")
            and k not in ("file", "all")}
    return hashlib.sha256(repr((sorted(keep.items()),
                                _mp.relative_place(os.getcwd(), _ROOT[0]))).encode()).hexdigest()


def seal(deps):
    """The key, as kept: every recorded read with its state now."""
    return {
        "compiler": _compiler_digest(),
        "files": {f: _sha(f) for f in sorted(deps.files)},
        "listings": {p: _listing(p) for p in sorted(deps.listings)},
        "probes": dict(deps.probes),
        "env": {n: _env_hash(n, _ROOT[0]) for n in sorted(deps.env)},
        "queries": {label: dict(qs) for label, qs in deps.queries.items()},
        "wholes": {label: _whole_digest(label) for label in sorted(deps.wholes, key=repr)},
    }


def _shown(path):
    try:
        return os.path.relpath(path).replace(os.sep, "/")
    except ValueError:   # another drive on Windows: the full path is the honest name
        return path


def stale_part(key):
    """None when every part of the key holds now; else a sentence naming the first part that changed."""
    if key.get("compiler") != _compiler_digest():
        return "the compiler changed"
    for f, digest in key["files"].items():
        if _sha(f) != digest:
            return f"{_shown(f)} changed"
    for p, digest in key["listings"].items():
        if _listing(p) != digest:
            return f"the files in {_shown(p)} changed"
    for (kind, p), answer in key["probes"].items():
        if _probe(kind, p) != answer:
            return f"{_shown(p)} {'appeared' if not answer else 'went away'}"
    for name, digest in key["env"].items():
        if _env_hash(name, _ROOT[0]) != digest:
            return f"the environment variable {name} changed"
    for label, qs in key["queries"].items():
        try:
            now = _fact_now(label)
        except KeyError:
            return f"the fact {label[0]} is no longer known"
        for q, answer in qs.items():
            if ((len(now) > 0) if q == NONEMPTY else (q in now)) != answer:
                what = _FACT_WORDS.get(label[0], label[0])
                return (f"another page changed whether anything is {what}" if q == NONEMPTY
                        else f"another page changed whether `{q}` is {what}")
    for label, digest in key["wholes"].items():
        try:
            if _whole_digest(label) != digest:
                return f"{_FACT_WORDS.get(label[0], label[0])} changed on another page"
        except KeyError:
            return f"the fact {label[0]} is no longer known"
    return None


def forget_run():
    """Facts are worked out once per run; a new run asks again."""
    _FACT_MEMO.clear()


def _load_from(path, options):
    import mohio_portable as _mp
    try:
        with open(path, "rb") as fh:
            entry = pickle.load(fh)
    except FileNotFoundError:
        return None, None
    except Exception:  # SILENT-OK: an unreadable verdict is rebuilt, and the reason is said
        return None, "the kept verdict could not be read"
    if not isinstance(entry, dict) or entry.get("version") != CACHE_VERSION:
        return None, "the kept verdict was written by another build of the cache"
    if entry.get("options") != options:
        return None, "the check was run with other options"
    entry["key"] = _mp.local(entry["key"], _ROOT[0])
    why = stale_part(entry["key"])
    if why:
        return None, why
    return entry, None


def load(page_path, options):
    """(entry, None) for a verdict that still holds; (None, why) when there was one and it is stale.
    With MOHIO_SHARED_CACHE, a page whose own verdict is missing or stale is looked up there too; the
    reason said is the page's own when neither holds."""
    import mohio_portable as _mp
    entry, why = _load_from(path_for(page_path), options)
    if entry is not None:
        return entry, None
    shared = _mp.shared_path("check", path_for(page_path), _ROOT[0])
    if shared:
        s_entry, _s_why = _load_from(shared, options)
        if s_entry is not None:
            _SHARED_STATS["reused"] += 1
            return s_entry, None
    return None, why


_SHARED_STATS = {"reused": 0}


def _write(path, entry):
    tmp = path + f".{os.getpid()}.tmp"
    with open(tmp, "wb") as fh:  # EGRESS-EXEMPT: the verdict is kept on this machine, beside the page, or in the build's own shared cache folder; it is never served (mohio_server denies it)
        pickle.dump(entry, fh, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, path)


def store(page_path, options, deps, payload):
    """Keep a verdict. Returns None, or a sentence saying why it could not be kept."""
    import mohio_portable as _mp
    entry = {"version": CACHE_VERSION, "options": options, "key": _mp.portable(seal(deps), _ROOT[0])}
    entry.update(payload)
    path = path_for(page_path)
    try:
        _write(path, entry)
    except (OSError, pickle.PicklingError, TypeError, AttributeError) as e:
        try:
            os.remove(path + f".{os.getpid()}.tmp")
        except OSError:  # SILENT-OK: the temporary file was never written
            pass
        return f"the verdict could not be kept beside the page ({type(e).__name__}: {e})"
    if _mp.shared_push():
        shared = _mp.shared_path("check", path, _ROOT[0])
        if shared:
            try:
                os.makedirs(os.path.dirname(shared), exist_ok=True)
                _write(shared, entry)
            except (OSError, pickle.PicklingError, TypeError, AttributeError):  # SILENT-OK: the page's own verdict is kept; the shared copy is a convenience for other machines
                pass
    return None
