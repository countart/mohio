"""The scan store's position-free key, and moving kept findings to the lines they now sit on.

WHY (T1-SCAN-STORE-LINE-SHIFT). The scan store keyed each page on its whole program tree, and every
node and token in it carries its line. A comment or blank line added in the middle of the journey
moved every line below it, so every page's key changed (measured, Banking: 0 of 157 pages reused, 25.7 s;
the same comment at the end of the file: 157 of 157 reused, 9.7 s).

WHAT. The key is the program pickled with every source position taken out (each node's line and
column, `outcome_line`, a render's `body_lines`, every token's six position fields and every lark
`meta` position). The file a line belongs to, every type and every value stay in. The positions are
written down beside the key, in the order the pickle met them, each line with the file it is in:

  * columns are kept as one digest; a changed column is a miss (only whole lines may move);
  * character offsets (start_pos, end_pos) are left out entirely: no scanner reads them (checked:
    no scan module names them), and every line insertion moves them;
  * lines are kept as a list. Two programs with the same key met their positions in the same order,
    so the old and new lists pair up one to one.

ON REUSE with moved lines, each kept finding's line is moved by those pairs: the finding's line,
in its file (a page's own line is file None), must pair with exactly one new line. A finding is refused,
and the page runs, when
  * its line is not among the pairs but that number moved somewhere in the program, or
  * a line written in its message or hint cannot be moved for certain (below).

LINES IN THE TEXT (T1-SCAN-STORE-MESSAGE-LINES). About 1 finding in 5 prints a line in its text. The
scanners print a line only after the word `line` (`Line 19: ...`, `(line 98)`, `on line 12`, `lines 4
to 7`; audited over mohio_reachability.py: no line is printed as `file:12` or bare), so a number not
after `line`/`lines` is a count or a code (`4 database writes`, `[503]`, `p2p`) and is left alone. A
written line is moved when the move is certain:
  * `Line N:` opening the message, where N is the finding's own line: it moves with the finding;
  * any other written line N: every file the program has a line N in must move N to the same place
    (the text does not say which file it means). If they disagree, the finding is refused.
The code is never rewritten; a code holding a moved number after `line` is refused.
Anything not provably moved in step is a full run. MOHIO_SCAN_STORE_SHIFT_VERIFY=1 runs every
moved reuse fresh as well and stops on any difference.
"""
import array
import copyreg
import hashlib
import io
import pickle
import re
import zlib

from lark import Token

PROTOCOL = pickle.HIGHEST_PROTOCOL
_LINE_FIELDS = ("line", "outcome_line")
_DIGITS = re.compile(r"\d+")


def _gone(*_a):
    """Stands in for a removed position (the pickle is hashed, never read back)."""
    return None


class _FreePickler(pickle.Pickler):
    def __init__(self, fh, node_cls, sourceline_cls, meta_cls):
        super().__init__(fh, protocol=PROTOCOL)
        self.node_cls, self.sl_cls, self.meta_cls = node_cls, sourceline_cls, meta_cls
        self.file = None          # the file of the statement being written
        self.lines = []           # (file, line) in the order met
        self.cols = []

    def _line(self, v, placeholder_of):
        """Note line `v`; give what stays in the key: its kind and file, not its number."""
        if isinstance(v, self.sl_cls):
            f = v.file if v.file else self.file
            self.lines.append((f, int(v)))
            return ("SL", v.file)
        if type(v) is int:
            self.lines.append((self.file, v))
            return ("I",)
        return placeholder_of(v)

    def reducer_override(self, obj):
        t = type(obj)
        if t is Token:
            f = self.file
            self.lines.append((f, obj.line)); self.lines.append((f, obj.end_line))
            self.cols.append(obj.column); self.cols.append(obj.end_column)
            return _gone, (obj.type, str(obj), type(obj.line).__name__, type(obj.end_line).__name__)
        if t is self.sl_cls:
            self.lines.append((obj.file if obj.file else self.file, int(obj)))
            return _gone, ("SL", obj.file)
        if t is self.meta_cls:
            # lark's Meta holds positions only (line, column, start_pos, end_*, container_*), plus
            # `empty` and a few non-position fields, which stay in the key as they are.
            st = {}
            for k in sorted(getattr(obj, "__dict__", {})):
                v = obj.__dict__[k]
                st[k] = v                      # a field that is not a position stays in the key whole
                if k.endswith("line"):
                    st[k] = self._line(v, lambda v: v)
                if k.endswith("column"):
                    self.cols.append(v); st[k] = None
                if k.endswith("_pos"):
                    st[k] = None
            return _gone, (st,)
        if isinstance(obj, self.node_cls) and "__dict__" not in t.__dict__.get("__slots__", ()) \
                and not getattr(t, "__slots__", None) and t.__reduce_ex__ is object.__reduce_ex__ \
                and hasattr(obj, "__dict__"):
            st = dict(obj.__dict__)
            for k in _LINE_FIELDS:
                if k in st:
                    st[k] = self._line(st[k], lambda v: v)
            if "col" in st:
                self.cols.append(st["col"]); st["col"] = None
            bl = st.get("body_lines")
            if isinstance(bl, list):
                st["body_lines"] = [self._line(v, lambda v: v) for v in bl]
            return copyreg.__newobj__, (t,), st
        return NotImplemented


def free_digest(program):
    """(key part, lines, columns digest) for `program`, or None when it will not pickle.
    Statements are written first, each under its own file, then the rest of the program, so a node
    met through both is noted under the statement's file."""
    import mohio_ast as _ast
    from lark.tree import Meta
    buf = io.BytesIO()
    p = _FreePickler(buf, _ast.Node, _ast.SourceLine, Meta)
    sts = getattr(program, "statements", None)
    try:
        if isinstance(sts, list):
            for st in sts:
                seg = getattr(st, "__dict__", {}).get("_segment")
                p.file = seg[0] if isinstance(seg, tuple) and len(seg) == 2 else None
                p.dump(st)
            p.file = None
            program.statements = None
            try:
                p.dump(program)
            finally:
                program.statements = sts
            buf.write(b"|n=%d" % len(sts))
        else:
            p.dump(program)
    except Exception:  # SILENT-OK: the caller keys on the whole tree instead, as before
        return None
    cols = hashlib.sha256(repr(p.cols).encode()).hexdigest()
    return hashlib.sha256(buf.getvalue()).hexdigest(), p.lines, cols


def pack(lines):
    """Lines as kept in an entry: the files once, then (file index, line) as two small int arrays."""
    files, idx = [], {}
    fi, ln = array.array("l"), array.array("l")
    for f, v in lines:
        i = idx.get(f)
        if i is None:
            i = idx[f] = len(files); files.append(f)
        fi.append(i); ln.append(v if isinstance(v, int) else -1)
    return {"files": files, "fi": zlib.compress(fi.tobytes(), 1), "ln": zlib.compress(ln.tobytes(), 1),
            "n": len(lines), "digest": hashlib.sha256(repr(lines).encode()).hexdigest()}


def unpack(kept):
    fi, ln = array.array("l"), array.array("l")
    fi.frombytes(zlib.decompress(kept["fi"])); ln.frombytes(zlib.decompress(kept["ln"]))
    files = kept["files"]
    return [(files[a], b) for a, b in zip(fi, ln)]


def _norm(f):
    return f


def move(findings, old, new, sourceline_cls):
    """`findings` with each line moved from `old` to `new` (paired lists), or (None, why)."""
    if len(old) != len(new):
        return None, "the positions did not pair up"
    to, moved = {}, set()
    for (fo, lo), (fn, ln_) in zip(old, new):
        if fo != fn:
            return None, "a position changed file"
        if lo != ln_:
            moved.add(lo)
        s = to.setdefault((fo, lo), set())
        s.add(ln_)
    if not moved:
        return list(findings), None
    by_num = {}
    for (fo, lo), s in to.items():
        by_num.setdefault(lo, set()).update(s)
    out = []
    for x in findings:
        line = getattr(x, "line", None)
        nl = None
        if isinstance(line, int) and not isinstance(line, bool):
            f = line.file if isinstance(line, sourceline_cls) else None
            cand = to.get((f, int(line)))
            if cand is None:
                if int(line) in moved:
                    return None, "a finding's line is not a program line, and that number moved"
            elif len(cand) != 1:
                return None, "a finding's line moved to more than one place"
            else:
                nl = next(iter(cand))
        own = (int(line), nl) if nl is not None else None
        code = str(getattr(x, "code", "") or "")
        if any(int(d) in moved for d in _written_lines(code)):
            return None, "a finding's code writes a line that moved"
        texts = {}
        for a in ("message", "hint"):
            t = getattr(x, a, None)
            if isinstance(t, str) and t:
                nt, why = _move_text(t, moved, by_num, own if a == "message" else None)
                if why:
                    return None, why
                if nt != t:
                    texts[a] = nt
        if not texts and (nl is None or nl == int(line)):
            out.append(x); continue
        y = __import__("copy").copy(x)
        if nl is not None and nl != int(line):
            y.line = sourceline_cls(nl, line.file) if isinstance(line, sourceline_cls) else type(line)(nl)
        for a, t in texts.items():
            setattr(y, a, t)
        out.append(y)
    return out, None


# a written line: `line 12`, `Line 12`, `lines 4 to 7`, `lines 3 and 9`, `lines 3, 5 and 9`
_WRITTEN = re.compile(r"\b([Ll]ines?) (\d+)((?:(?:, | and | to | or )\d+)*)")
_MORE = re.compile(r"(, | and | to | or )(\d+)")
_OPENING = re.compile(r"\ALine (\d+):")


def _written_lines(t):
    for m in _WRITTEN.finditer(t):
        yield m.group(2)
        for mm in _MORE.finditer(m.group(3) or ""):
            yield mm.group(2)


def _move_text(t, moved, by_num, own):
    """`t` with each written line moved, or (t, why) when one cannot be moved for certain."""
    def to_new(n):
        if n not in moved:        # no file moved line n (a file that moves it puts it in `moved`)
            return n
        ends = by_num[n]          # where line n went, in every file that has one
        return next(iter(ends)) if len(ends) == 1 else None
    opening = _OPENING.match(t)
    start = 0
    head = ""
    if opening and own is not None and int(opening.group(1)) == own[0]:
        head = f"Line {own[1]}:"
        start = opening.end()
    body, bad = t[start:], []
    def one(m):
        nums = [m.group(2)] + [mm.group(2) for mm in _MORE.finditer(m.group(3) or "")]
        new = []
        for d in nums:
            v = to_new(int(d))
            if v is None:
                bad.append(d); return m.group(0)
            new.append(v)
        rest = iter(new[1:])
        tail = _MORE.sub(lambda mm: mm.group(1) + str(next(rest)), m.group(3) or "")
        return f"{m.group(1)} {new[0]}{tail}"
    body = _WRITTEN.sub(one, body)
    if bad:
        return t, "a finding writes a line that moved, and which file it means is not certain"
    return (head or t[:start]) + body, None


def same(a, b):
    def k(x):
        ln = getattr(x, "line", None)
        return (type(x).__name__, getattr(x, "message", None), int(ln) if isinstance(ln, int) else ln,
                getattr(ln, "file", None), getattr(x, "hint", None), getattr(x, "code", None))
    return [k(x) for x in a] == [k(x) for x in b]
