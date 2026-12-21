"""PROTOTYPE (parser_proto/scan_store.patch): one scanner pass shared by `mio check` and `mio serve`.

WHY. A deploy that bakes its verdicts spends about four fifths of its time in the Layer-3 scanners
(enforce_scans), the same scanners `mio check` just ran over the same assembled program. This keeps
each run's findings, keyed on what the scanners were given and what they read, so the second command
reuses the first one's work. ON by default (RULED 2026-12-19), kept out of the tree at ~/.mohio/scanstore;
MOHIO_SCAN_STORE=off is the kill switch, and a path names an explicit folder.

THE KEY (content-addressed, like a build system's action cache):
  - the assembled program, written out in one fixed order (sets sorted), WITHOUT its journey word list;
  - the compiler's own files (mohio_verdict_cache._compiler_digest);
  - every file the scanners opened and every environment variable they read, each with its hash.
THE JOURNEY WORD LIST (the varmap) is not in the key. The yes-or-no questions the scanners asked of it
are kept with their answers; on reuse the same questions are asked again of today's list. Any different
answer means no reuse. Asking them again also lets whichever cache is recording note them as its own.

NEVER REUSED: when a scanner read the date (it calls mohio_check_cache.uncacheable), when the scanners
that read the moment or the deployment (mohio_verdict_cache.ALWAYS_RERUN) found anything, or while
`mio check`'s own cache is recording (it must see every read itself). A reuse runs ALWAYS_RERUN again and
falls back to a full run if they now find anything. Every doubt is a full run, never a guess.
"""
import hashlib
import os
import pickle
from mohio_egress import gated_print as print  # noqa: A001,E402 -- every print through the egress gate

_NONEMPTY = "\x00nonempty"
_STATS = {"reused": 0, "ran": 0, "stored": 0, "moved": 0, "why_not": {}}
import mohio_scan_shift as _shift


def _shift_on():
    """On unless MOHIO_SCAN_STORE_SHIFT=off (the whole-tree key, as before)."""
    return os.environ.get("MOHIO_SCAN_STORE_SHIFT", "on") != "off"



# DEFAULT-ON (RULED by Ron 2026-12-19): the store is ON unless MOHIO_SCAN_STORE is explicitly off, and it
# lives OUT OF THE TREE at ~/.mohio/scanstore by default, so a `.scans` file never lands under a repo or a
# served root (where it is not gitignored, dockerignored or serve-denied). The kill switch is
# MOHIO_SCAN_STORE=off; a path names an explicit folder that overrides the default location. Shipping
# default-on is safe because the key is content-addressed (the whole program tree + compiler + reads), so
# a store shared across applications and parallel runs never crosses a judgment, and `_keep` writes a
# per-pid temp then os.replace()s it atomically, so concurrent writers to one key cannot corrupt it.
_STORE_OFF = ("off", "0", "false", "no")
_STORE_ON_DEFAULT_FOLDER = ("", "on", "1", "true", "yes")


def _store_setting():
    import mohio_portable as _mp
    return (_mp.cache_setting("MOHIO_SCAN_STORE") or "").strip()


def enabled():
    return _store_setting().lower() not in _STORE_OFF


def _folder():
    v = _store_setting()
    if v.lower() in _STORE_ON_DEFAULT_FOLDER:
        d = os.path.join(os.path.expanduser("~"), ".mohio", "scanstore")
    else:
        d = os.path.abspath(v)        # an explicit path overrides the default out-of-tree location
    os.makedirs(d, exist_ok=True)
    return d


# ── the program in one fixed order ──────────────────────────────────────────────────────────────

class _NotStable(Exception):
    pass


def _program_digest(program):
    """The key's program part. PROTOTYPE (scan_store_fast_key.patch): the program pickled by the parse
    cache's own writer (mohio_treepickle: every node, every token with all six positions) and hashed;
    4 to 6 times faster than walking it in Python. Pickling is a full write-out, so two different
    programs never share a key. It can only miss when it need not (two equal programs whose sets came
    out in a different order); measured on Banking, two runs with different hash seeds gave the same
    keys. Anything that will not pickle falls back to the walk."""
    import mohio_treepickle as _tp
    try:
        with _Quiet():
            b = _tp.dumps(program)
    except Exception:  # SILENT-OK: the walk below is the same key's slower form
        return "w:" + _program_digest_walk(program)
    return "p:" + hashlib.sha256(b).hexdigest()


def _program_digest_walk(program):
    """The program written out in a fixed order and hashed. PROTOTYPE (scan_store_fast_key.patch): the
    same information as before, written faster -- each type's slot names are worked out once, the
    common plain values take a short path, and the text is hashed once at the end rather than in
    millions of small pieces."""
    parts = []
    ap = parts.append
    seen = {}
    slots_of = {}
    PLAIN = (bool, int, float, complex, type(None))

    def enc(x):
        t = type(x)
        if t is str or t is bytes or t in PLAIN:
            ap(t.__name__); ap(":"); ap(repr(x)); ap(";")
            return
        if isinstance(x, PLAIN[:4]) or isinstance(x, (str, bytes)):
            ap(t.__name__); ap(":"); ap(repr(x)); ap(";")
            enc_attrs(x)          # a subclass: a Lark Token keeps its line and column here
            return
        i = id(x)
        n = seen.get(i)
        if n is not None:
            ap("@"); ap(str(n)); ap(";")
            return
        seen[i] = len(seen)
        if t is list or t is tuple or isinstance(x, (list, tuple)):
            ap(t.__name__); ap("["); ap(str(len(x)))
            for v in x:
                enc(v)
            ap("]")
        elif isinstance(x, (set, frozenset)):
            ap(t.__name__); ap("{"); ap(str(len(x)))
            # frozenset.__iter__ directly: a recorded set (mohio_check_cache.RecordedSet) must not note
            # this as a read of its whole value; the value is in the key either way.
            for v in sorted(frozenset.__iter__(x) if isinstance(x, frozenset) else set.__iter__(x), key=repr):
                enc(v)
            ap("}")
        elif isinstance(x, dict):
            ap("dict{"); ap(str(len(x)))
            for k in sorted(x, key=repr):
                enc(k)
                enc(x[k])
            ap("}")
        elif hasattr(x, "__dict__") or hasattr(x, "__slots__"):
            ap(t.__module__); ap("."); ap(t.__qualname__); ap("(")
            enc_attrs(x)
            ap(")")
        else:
            r = repr(x)
            if " at 0x" in r:
                raise _NotStable(t.__name__)
            ap(t.__name__); ap(":"); ap(r); ap(";")

    def enc_attrs(x):
        t = type(x)
        sl = slots_of.get(t)
        if sl is None:
            sl = set()
            for cls in t.__mro__:
                sl.update(a for a in (getattr(cls, "__slots__", ()) or ()) if isinstance(a, str))
            sl.discard("__weakref__"); sl.discard("__dict__")
            slots_of[t] = sl = frozenset(sl)
        d = getattr(x, "__dict__", None)
        names = sorted(sl.union(d) if d else sl)
        for n in names:
            if n == "__weakref__" or n == "__dict__":
                continue
            try:
                v = getattr(x, n)
            except AttributeError:  # SILENT-OK: a slot never set adds nothing, and its name is only written when set, so set and unset never share a key
                continue
            tv = type(v)
            if not (tv is str or tv in PLAIN) and callable(v) and not hasattr(v, "__dict__"):
                raise _NotStable(f"{t.__name__}.{n}")
            ap(n); ap("=")
            enc(v)

    enc(program)
    return hashlib.sha256("".join(parts).encode("utf-8", "surrogatepass")).hexdigest()


# ── the questions asked of the word list ────────────────────────────────────────────────────────

class _Asked(frozenset):
    """The journey word list, noting each question asked of it, and passing each question on to the
    set it wraps (which may itself be noting them for `mio check` or the serve verdict)."""

    def __new__(cls, inner, notes):
        self = super().__new__(cls, frozenset.__iter__(inner) if isinstance(inner, frozenset) else inner)
        self._inner, self._notes = inner, notes
        return self

    def __contains__(self, item):
        answer = item in self._inner
        self._notes["q"].setdefault(item, answer)
        return answer

    def __bool__(self):
        answer = bool(self._inner)
        self._notes["q"].setdefault(_NONEMPTY, answer)
        return answer

    def _whole(self):
        self._notes["whole"] = True

    def __iter__(self):
        self._whole()
        return iter(self._inner)

    def __len__(self):
        self._whole()
        return len(self._inner)


for _op in ("__and__", "__or__", "__sub__", "__xor__", "__rand__", "__ror__", "__rsub__", "__rxor__",
            "union", "intersection", "difference", "symmetric_difference", "issubset", "issuperset",
            "isdisjoint", "__eq__", "__ne__", "__le__", "__lt__", "__ge__", "__gt__", "copy"):
    def _make(name):
        def method(self, *a, **k):
            self._whole()
            return getattr(self._inner, name)(*a, **k)
        method.__name__ = name
        return method
    setattr(_Asked, _op, _make(_op))
_Asked.__hash__ = frozenset.__hash__


# ── what the scanners read ──────────────────────────────────────────────────────────────────────

class _Tee(set):
    def __init__(self, *others):
        super().__init__()
        self._others = [o for o in others if o is not None]

    def add(self, x):
        set.add(self, x)
        for o in self._others:
            o.add(x)


class _Watch:
    """While open, the files the scanners open and the environment variables they read are noted here,
    and still noted in the serve verdict's recording when one is open."""

    def __init__(self):
        self.files, self.env, self.dated = set(), set(), []

    def __enter__(self):
        import mohio_verdict_cache as vc
        import mohio_check_cache as cc
        if not vc._hook_installed:
            import sys
            sys.addaudithook(vc._audit)
            vc._hook_installed = True
        self._outer = vc._recording
        outer_files = self._outer.get("files") if self._outer else None
        self.files = _Tee(outer_files)
        rec = dict(self._outer) if self._outer else {}
        rec["files"] = self.files
        vc._recording = rec
        outer_env = os.environ
        self.env = _Tee(getattr(outer_env, "_seen", None))
        self._real_env = outer_env
        os.environ = vc._RecordingEnviron(outer_env, self.env)
        self._uncacheable = cc.uncacheable
        watch = self

        def _noted(why):
            watch.dated.append(why)
            return watch._uncacheable(why)
        cc.uncacheable = _noted
        return self

    def __exit__(self, *exc):
        import mohio_verdict_cache as vc
        import mohio_check_cache as cc
        vc._recording = self._outer
        os.environ = self._real_env
        cc.uncacheable = self._uncacheable
        return False


class _Quiet:
    """The store's own reads (its entries, and hashing what the scanners read) are not the page's reads:
    neither `mio check`'s cache nor the serve verdict may note them."""
    def __enter__(self):
        import mohio_check_cache as cc
        import mohio_verdict_cache as vc
        self._a, self._b = cc.suspended(), vc.suspended()
        self._a.__enter__(); self._b.__enter__()
        return self

    def __exit__(self, *exc):
        self._b.__exit__(*exc); self._a.__exit__(*exc)
        return False


def _sha(path):
    import mohio_verdict_cache as vc
    with _Quiet():
        return vc._sha(path)


def _env_hash(name, root=None):
    import mohio_portable as _mp
    return _mp.env_digest(name, root)


# ── the door ────────────────────────────────────────────────────────────────────────────────────

def _why_not(why):
    _STATS["why_not"][why] = _STATS["why_not"].get(why, 0) + 1


def run_scans(program):
    """mohio_reachability.run_scans(program), reusing a kept run when everything it depended on holds."""
    from mohio_reachability import run_scans as _real
    if not enabled():
        return _real(program)
    import mohio_verdict_cache as vc
    import mohio_check_cache as cc
    import mohio_portable as _mp
    had_spine = hasattr(program, "spine_names")
    spine = getattr(program, "spine_names", None)
    # FOLDER-SCOPED KEY (verified 2026-12-19): the key derives from the per-folder check-cache deps and the
    # program's own place, so the SAME application in a DIFFERENT folder produces a DIFFERENT key and the
    # shared store does not reuse entries across locations. Safety-positive -- two apps in different
    # locations can never collide on a key. Cross-folder sharing (one app reusing another location's kept
    # run) is a separate optimization tracked for 6.0.6. Within one folder the iterative check loop reuses
    # correctly, which is the measured win. The files a run read are kept named from the root.
    had_origin = "include_origin" in getattr(program, "__dict__", {})
    origin = getattr(program, "include_origin", None)
    _o_root = origin[1] if isinstance(origin, tuple) and len(origin) == 2 and origin[1] else None
    root = os.path.abspath(_o_root) if _o_root else os.getcwd()
    # EDIT CUTOFF (T1-SCAN-STORE-EDIT-CUTOFF): each statement from a shared file is stamped with that
    # file's path and the digest of its whole text, for the in-check segment cache. The key leaves the
    # digest out: the tree itself is in the key, so an edit that leaves the tree as it was (a comment,
    # a blank line) keeps every page's kept run. Any file a scanner reads is still checked by its content.
    stamped = [(st, st.__dict__["_segment"]) for st in (getattr(program, "statements", None) or [])
               if isinstance(getattr(st, "__dict__", None), dict) and isinstance(st.__dict__.get("_segment"), tuple)
               and len(st.__dict__["_segment"]) == 2]
    try:
        for st, seg in stamped:
            st._segment = (seg[0], None)
        if had_spine:
            program.spine_names = None
        if had_origin:
            program.include_origin = _mp.portable(origin, root)
        _t0 = time.perf_counter()
        # LINE SHIFT (T1-SCAN-STORE-LINE-SHIFT, mohio_scan_shift): the key is the tree with its source
        # positions taken out; the positions are kept beside it, and a reuse with moved lines moves
        # the kept findings with them, or runs. A tree that will not pickle keys on its whole form.
        free = _shift.free_digest(program) if _shift_on() else None
        key = hashlib.sha256(((("f:" + free[0]) if free else _program_digest(program)) + vc._compiler_digest()
                              + "|" + _mp.relative_place(os.getcwd(), root)).encode()).hexdigest()
        _T["digest"] += time.perf_counter() - _t0
    except _NotStable as e:
        _why_not(f"the program holds something with no fixed form ({e})")
        key = None
    finally:
        for st, seg in stamped:
            st._segment = seg
        if had_spine:
            program.spine_names = spine
        if had_origin:
            program.include_origin = origin
    with _Quiet():
        path = os.path.join(_folder(), key + ".scans") if key else None

    # REUSE, when nothing it depended on has changed.
    with _Quiet():
        _there = bool(path) and os.path.isfile(path)
    # UNDER A CHECK VERDICT (T1-SCAN-STORE-UNDER-CHECK): while `mio check` records a page's verdict, a
    # kept run is used only when it was kept with its reads in the verdict's own form (every file,
    # folder listing, probe, variable and fact it read); they must all hold now, and they are replayed
    # into the page's verdict, so the verdict depends on what the kept run read exactly as if it had run.
    recording = cc.recording()
    if path and _there and (recording or not cc._STACK):
        try:
            with _Quiet(), open(path, "rb") as fh:
                entry = pickle.load(fh)
        except Exception:  # SILENT-OK: an unreadable entry is a full run
            entry = None
        held = entry is not None
        if held:
            entry["files"] = _mp.local(entry["files"], root)
            held = all(_sha(f) == d for f, d in entry["files"].items()) and \
                all(_env_hash(n, root) == d for n, d in entry["env"].items())
        if held and recording:
            ck = entry.get("cc_key")
            held = ck is not None
            if held:
                ck = _mp.local(ck, cc._ROOT[0])
                held = cc.stale_part(ck) is None
        if held and entry["spine_q"]:
            s = spine if spine is not None else set()
            held = all(((bool(s)) if item == _NONEMPTY else (item in s)) == ans
                       for item, ans in entry["spine_q"].items())
        moved_to = None
        if held and free:
            kept_pos = entry.get("pos")
            if kept_pos is None or entry.get("cols") != free[2]:
                _why_not("a column moved") if kept_pos is not None else None
                held = False
            elif kept_pos["digest"] != _shift.pack(free[1])["digest"]:
                import mohio_ast as _ast
                kept = list(entry["errors"]) + list(entry["warnings"])
                got, why = _shift.move(kept, _shift.unpack(kept_pos), free[1], _ast.SourceLine)
                if got is None:
                    _why_not(why)
                    held = False
                else:
                    ne = len(entry["errors"])
                    moved_to = (got[:ne], got[ne:])
        if held:
            fresh_e, fresh_w = _real(program, only=vc.ALWAYS_RERUN)
            if fresh_e or fresh_w:
                held = False
        if held:
            rec = vc._recording
            if rec is not None:          # the serve verdict depends on what the kept run read
                rec["files"].update(entry["files"])
            seen_env = getattr(os.environ, "_seen", None)
            if seen_env is not None:
                seen_env.update(entry["env"])
            if recording:
                d = cc.Deps()
                d.files, d.listings, d.probes = set(ck["files"]), set(ck["listings"]), dict(ck["probes"])
                d.env, d.wholes = set(ck["env"]), set(ck["wholes"])
                d.queries = {label: dict(qs) for label, qs in ck["queries"].items()}
                cc.replay(d)
            _STATS["reused"] += 1
            if moved_to is None:
                return list(entry["errors"]), list(entry["warnings"])
            _STATS["moved"] += 1
            if os.environ.get("MOHIO_SCAN_STORE_SHIFT_VERIFY") == "1":
                fe, fw = _real(program)
                if not (_shift.same(fe, moved_to[0]) and _shift.same(fw, moved_to[1])):
                    raise AssertionError("scan store line shift: the moved findings differ from a fresh run "
                                         f"({[str(x) for x in moved_to[0] + moved_to[1]][:3]} vs "
                                         f"{[str(x) for x in fe + fw][:3]})")
            # kept again at the lines it now has, so the next check is a plain reuse
            entry["errors"], entry["warnings"] = list(moved_to[0]), list(moved_to[1])
            entry["pos"] = _shift.pack(free[1])
            entry["files"] = _mp.portable(entry["files"], root)
            _keep(path, entry, count=False)
            return list(moved_to[0]), list(moved_to[1])

    # A FULL RUN, kept for next time when it may be.
    notes = {"q": {}, "whole": False}
    if spine is not None:
        program.spine_names = _Asked(spine, notes)
    try:
        _t0 = time.perf_counter()
        with _Watch() as w, (cc.record() if recording else cc._NoRecord()) as cc_deps:
            errors, warnings = _real(program)
        _T["watched_run"] += time.perf_counter() - _t0
    finally:
        if had_spine:
            program.spine_names = spine
    _STATS["ran"] += 1
    if not path:
        return errors, warnings
    if w.dated:
        _why_not("a scanner read today's date")
        return errors, warnings
    if notes["whole"]:
        _why_not("a scanner read the whole journey word list")
        return errors, warnings
    _t0 = time.perf_counter()
    try:
        again_e, again_w = _real(program, only=vc.ALWAYS_RERUN)
        _T["again"] += time.perf_counter() - _t0
    except Exception:  # SILENT-OK: not kept; the full run's findings stand
        return errors, warnings
    if again_e or again_w:
        _why_not("a scanner that reads the moment or the deployment found something")
        return errors, warnings
    _t0 = time.perf_counter()
    entry = {"files": _mp.portable({f: _sha(f) for f in sorted(w.files)}, root),
             "env": {n: _env_hash(n, root) for n in sorted(w.env)},
             "spine_q": dict(notes["q"]), "errors": list(errors), "warnings": list(warnings)}
    if cc_deps is not None and not cc_deps.uncacheable:
        entry["cc_key"] = _mp.portable(cc.seal(cc_deps), cc._ROOT[0])
    if free:
        entry["pos"], entry["cols"] = _shift.pack(free[1]), free[2]
    _keep(path, entry, _t0)
    return errors, warnings


def _keep(path, entry, _t0=None, count=True):
    _t0 = time.perf_counter() if _t0 is None else _t0
    tmp = path + f".{os.getpid()}.tmp"
    try:
        with _Quiet(), open(tmp, "wb") as fh:  # EGRESS-EXEMPT: kept on this machine in the build's own folder
            pickle.dump(entry, fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)
        _STATS["stored"] += count
        _T["write"] += time.perf_counter() - _t0
    except Exception as e:  # SILENT-OK: not kept; said in the summary
        _why_not(f"could not be kept ({type(e).__name__})")
        try:
            os.remove(tmp)
        except OSError:  # SILENT-OK
            pass


def summary():
    s = _STATS
    # Said only when asked (MOHIO_SCAN_STORE_SAY=1), so a check's output is the same with the store on or off.
    if not enabled() or not os.environ.get("MOHIO_SCAN_STORE_SAY") or not (s["reused"] or s["ran"]):
        return None
    why = "; ".join(f"{k} ({v})" for k, v in sorted(s["why_not"].items()))
    return (f"Scan store: {s['reused']} reused, {s['ran']} run, {s['stored']} kept"
            + (f"; {s['moved']} of the reused with lines moved" if s["moved"] else "")
            + (f"; not kept: {why}" if why else ""))


import time, collections
_T = collections.defaultdict(float)


def _say_at_exit():
    if os.environ.get("MOHIO_SCAN_STORE_TIMES"):
        import sys
        print("  scan store times: " + ", ".join(f"{k} {v:.2f}s" for k, v in sorted(_T.items())), file=sys.stderr)
    line = summary()
    if line:
        import sys
        print("  " + line, file=sys.stderr)


import atexit as _atexit
_atexit.register(_say_at_exit)
