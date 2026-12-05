# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""Parse a program in segments cut only between two closed blocks, and cache each segment.

WHY. The Earley parse is the whole cost of a cold `mio check` on a large app (Dispatch, 5,447
lines: about 330 seconds, 98% of the check), and its rate is flat per line (EARLEY-PARSER-
MEASUREMENT.md), so splitting alone saves nothing. What a split buys is two things: segments that
did not change are not parsed again after an edit, and segments that did can be parsed on every
core at once.

WHERE A CUT IS ALLOWED, and why nowhere else. Only between two CLOSED BLOCKS: the segment before
ends with a column-0 named closer that closes its own column-0 opener, and the segment after
starts with a column-0 opener whose own named closer is the next column-0 line. A bare top-level
statement is never cut from its neighbours: parsed alone, `show name as.title` grouped differently
than in its file (measured 2026-10-11, the reason the statement-by-statement version was reverted),
so a bare statement always stays in the segment of the block next to it. Which block kinds may sit
on either side of a cut is SEGMENT_KINDS, and every kind in it is one tools/segment_diff.py found
zero tree differences for across every program we have.

THE TREE IS THE SAME. Each segment's tree is shifted to its place in the file and the segments
become the children of one `start` tree, exactly what the whole-file parse builds, every node and
every position (tools/segment_diff.py compares them).

FAILING IS NEVER DIFFERENT. If a segment does not parse alone, or leaves a closer standing on its
own at its top level, `parse_segmented` gives up and the caller parses the whole file as it always
has, so a syntax error is reported exactly as before. A cut in the wrong place can only cost speed.

INSIDE ONE BLOCK (T2-SEGMENT-INSIDE-A-BLOCK). A segment that is one large closed block (an
application written as one handler: Zork's is 4,146 lines) is cut inside it too, at three places and
nowhere else: between two closed blocks of a `listen`, `request` or `journey` body; between two closed
blocks of a `try` body, and before its handlers when a closed block comes right before them; and
between the arms of a `check` whose arms are every one a `when` but a last `otherwise`. Those are the
blocks whose grammar takes a free run of items between the opener and the closer, so pieces spliced in
order are always a tree the grammar builds (a `check` with an `otherwise` before a `when`, which the
file cannot have, is never cut, so it still fails as a syntax error). Each piece is parsed inside the
opener and closer lines of every block around it, character for character, and its positions moved
back line by line to where the file has them. The splice then checks the layout the lines promise:
every item starts on its own line, every opener and closer sits on its own line, every piece's opener
reads the same. Anything else refuses the splice and that segment parses whole. The proof is
tools/segment_diff.py, which cuts at every one of these places in every program we have and compares
the trees.
"""
import bisect
import hashlib
import os
import pickle
import re

# Every segment's tree is written through the tree pickler, which keeps every token position: plain
# pickle drops a token's end line, end column and end position, so a cached segment was not the tree
# a fresh parse built (found 2026-10-12, mohio_treepickle's docstring).
import mohio_treepickle as treepickle

from mohio_egress import gated_print as print  # noqa: A001,E402 -- every print through the egress gate

# The block kinds a cut may sit between, each proven by tools/segment_diff.py: every kind the harness
# cut, beside every other, across 731 programs (365 .mho files, Dispatch, Zork, the health and
# banking apps, and every mohio fence in a tracked doc), with zero tree differences (2026-10-11). A
# kind the corpus never cut is not here, so it is never cut: it keeps the whole-file parse.
SEGMENT_KINDS = frozenset({
    "ai.agent", "ai.connect", "ai.create", "ai.decide", "call", "check", "cm.purge", "create",
    "find", "it", "journey", "listen", "map", "meq", "mioconnect", "mioschedule", "modify", "muv",
    "new", "on.idle", "pattern", "remove", "remove.all", "render", "repeat", "replace", "request",
    "retrieve", "retrieve.one", "saga", "save", "shape", "sign", "split", "sql", "task", "timespan",
    "transaction", "update", "upsert", "verify",
})

# For tools/segment_diff.py only: cut between ANY two closed blocks, to find which kinds are safe.
ANY_CLOSED = "any closed block"

# A column-0 line that closes a block, and the kind it closes (`listen: done` -> listen).
_CLOSER = re.compile(r"^([A-Za-z_][\w.]*)[ \t]*:[ \t]*done[ \t]*(?://.*)?$")
_ANY_CLOSER = re.compile(r"^[A-Za-z_][\w.]*\s*:\s*done\b|^done\b")
# The kind a column-0 opener opens: its first word, or `ai.decide` and the like as written.
_OPENER = re.compile(r"^([A-Za-z_][\w.]*)")

# Uncached text below this is parsed in this process: starting workers costs more than it saves.
_PARALLEL_MIN_CHARS = 40000
_PARALLEL_MIN_SEGMENTS = 4

_SEGMENT_CACHE_SUFFIX = ".segments.mho.cache"   # *.mho.cache: ignored by git, purged by a deploy build, never served


def _line_end_state(line, state):
    """What a line leaves open for the next one: "code", "string" (a text literal that runs on, as a
    multi-line `give back "<h1>...` does) or "comment" (a /* comment not yet closed). A line comment
    `//` ends at the end of its line; a backslash in a string escapes the next character."""
    k, n = 0, len(line)
    while k < n:
        c = line[k]
        if state == "string":
            if c == "\\":
                k += 2
                continue
            if c == '"':
                state = "code"
        elif state == "comment":
            if line.startswith("*/", k):
                state, k = "code", k + 2
                continue
        else:
            if line.startswith("//", k):
                break
            if line.startswith("/*", k):
                state, k = "comment", k + 2
                continue
            if c == '"':
                state = "string"
        k += 1
    return state


def top_level_chunks(text):
    """[(first_line, last_code_line, opener_line)] for each top-level statement of `text`, by line
    index. A chunk starts at a column-0 code line that is not a closer (and not inside a /* */
    comment or a text literal running on from the line above); its last code line is its last line
    that is not blank or a comment. Blank and comment lines before a chunk belong to the chunk
    before it, or to the first chunk."""
    lines = text.split("\n")
    starts, last_code = [], []
    state = "code"
    for i, line in enumerate(lines):
        if state == "code":
            stripped = line.strip()
            is_code = bool(stripped) and not stripped.startswith("//") and not stripped.startswith("/*")
            if is_code and not line[0].isspace() and not _ANY_CLOSER.match(line):
                starts.append(i)
                last_code.append(i)
            elif is_code and starts:
                last_code[-1] = i
        state = _line_end_state(line, state)
    return [(s, lc) for s, lc in zip(starts, last_code)], lines


def _closed_kind(lines, first, last):
    """The kind of the closed block spanning lines[first..last], or None. Closed means: the opener
    is at column 0, its own named closer is the chunk's last code line at column 0, and no other
    line in between sits at column 0, so the block is delimited by its closer AND its indentation."""
    m = _OPENER.match(lines[first])
    c = _CLOSER.match(lines[last]) if last > first else None
    if not m or not c:
        return None
    kind = c.group(1)
    head = m.group(1)
    if head != kind and not (head.startswith(kind + ".") or kind.startswith(head + ".")):
        return None
    for line in lines[first + 1:last]:
        if line and not line[0].isspace() and line.strip() and not line.strip().startswith("//"):
            return None
    return kind


def closed_kinds(text):
    """The kind of each top-level statement of `text`, None where it is not a closed block."""
    chunks, lines = top_level_chunks(text)
    return [_closed_kind(lines, a, b) for a, b in chunks]


def segments(text, kinds=None):
    """[(line_offset, char_offset, segment_text)] covering `text` exactly, in order, cut only
    between two closed blocks whose kinds are both in `kinds` (default SEGMENT_KINDS). The segment
    texts concatenated are `text`, character for character."""
    kinds = SEGMENT_KINDS if kinds is None else kinds
    chunks, lines = top_level_chunks(text)
    if not chunks or not kinds:
        return [(0, 0, text)]
    closed = [_closed_kind(lines, a, b) for a, b in chunks]
    cut_at = [0]
    for i in range(1, len(chunks)):
        if kinds == ANY_CLOSED:
            allowed = bool(closed[i - 1]) and bool(closed[i])
        else:
            allowed = closed[i - 1] in kinds and closed[i] in kinds
        if allowed:
            # The cut sits right after the closer of the block before: the comment and blank lines
            # between belong to the segment that follows, as they do to the chunk below them.
            cut_at.append(chunks[i - 1][1] + 1)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line) + 1)
    bounds = cut_at + [len(lines)]
    out = []
    for a, b in zip(bounds, bounds[1:]):
        start, end = offsets[a], min(offsets[b], len(text))
        out.append((a, start, text[start:end]))
    return out


def _shift(tree, dl, dc):
    """Move every line and character position in `tree` by (dl, dc). Columns stay: every segment
    starts at the beginning of a line."""
    from lark import Tree, Token
    stack = [tree]
    while stack:
        n = stack.pop()
        if isinstance(n, Token):
            for a in ("line", "end_line"):
                v = getattr(n, a, None)
                if v is not None:
                    setattr(n, a, v + dl)
            for a in ("start_pos", "end_pos"):
                v = getattr(n, a, None)
                if v is not None:
                    setattr(n, a, v + dc)
        elif isinstance(n, Tree):
            m = getattr(n, "_meta", None)
            if m is not None and not getattr(m, "empty", True):
                for a in ("line", "end_line", "container_line", "container_end_line"):
                    v = getattr(m, a, None)
                    if v is not None:
                        setattr(m, a, v + dl)
                for a in ("start_pos", "end_pos", "container_start_pos", "container_end_pos"):
                    v = getattr(m, a, None)
                    if v is not None:
                        setattr(m, a, v + dc)
            stack.extend(n.children)
    return tree


def _merge(roots):
    """One `start` tree whose children are every segment's statements, its span from the first
    segment's start to the last segment's end, as the whole-file parse sets it."""
    from lark import Tree
    children = []
    for r in roots:
        children.extend(r.children)
    merged = Tree(roots[0].data, children)
    first, last = roots[0].meta, roots[-1].meta
    m = merged.meta
    for a in ("line", "column", "start_pos", "container_line", "container_column",
              "container_start_pos"):
        if hasattr(first, a):
            setattr(m, a, getattr(first, a))
    for a in ("end_line", "end_column", "end_pos", "container_end_line", "container_end_column",
              "container_end_pos"):
        if hasattr(last, a):
            setattr(m, a, getattr(last, a))
    m.empty = getattr(first, "empty", False) and getattr(last, "empty", False)
    return merged


def _stands_alone(tree):
    """False when a segment's tree has a closer standing on its own among its top-level statements:
    the cut fell inside a block, and the whole-file parse must decide what that file means."""
    from lark import Tree
    for ch in getattr(tree, "children", []):
        node = ch
        while isinstance(node, Tree) and len(node.children) == 1 and isinstance(node.children[0], Tree) \
                and node.data in ("statement", "_statement", "stmt"):
            node = node.children[0]
        if isinstance(node, Tree) and ("closer" in str(node.data)):
            return False
    return True


# -- inside one block (T2-SEGMENT-INSIDE-A-BLOCK) ----------------------------------------------------

# The blocks whose body is a free run of items: listen_block (listener_body*), request_inbound_block and
# journey_decl (journey_body*), each `opener item* closer`. `check` (check_when* otherwise_clause?) and
# `try` (body_stmt* then its handlers) are cut by their own rules below. Nothing else is cut inside.
INNER_CONTAINERS = frozenset({"listen", "request", "journey"})
# The kinds of the closed blocks a body cut may sit between, each proven by tools/segment_diff.py
# (every inner cut of every program, zero tree differences, 2026-11-17).
INNER_BODY_KINDS = frozenset({
    "ai.create", "ai.decide", "call", "check", "create", "find", "listen", "loop", "new", "render",
    "repeat", "request", "retrieve", "retrieve.all", "retrieve.one", "save", "send", "task",
    "transaction", "try", "update",
})
_ARM_HEADS = ("when", "otherwise")
# What may follow a `try` body: try_block is TRY try_modifier* body_stmt* catch_clause? result_handlers
# always_clause? closer, and a result_handler is on.failure, on.success, on.error, their spaced forms,
# or a check_when or otherwise_clause, so any of those words at the body's own indent starts the tail.
_TRY_TAIL_HEADS = frozenset({"on.failure", "on.success", "on.error", "on", "when", "otherwise", "always",
                             "catch", "confidence", "above", "below", "is", "not", "contains"})
# A block smaller than this is parsed whole; consecutive items are kept together up to about this many
# lines a piece; and a cut goes no deeper than this many blocks.
# The grammar rule each kind of cut block must be. A block is planned from its lines, and a line can say
# `check` for another rule: `check count as n in db.x` closes with `check: done` and is
# check_mioql_block, whose arms are fixed handler slots, not a free run, so it is never spliced (found by
# tools/segment_diff.py on a guide's example, 2026-11-17); a browser `listen for click on #btn` is
# client_listen_block. Within check_block, what sits between the opener and the closer can only be arms.
_BLOCK_RULES = {"check": ("check_block",), "try": ("try_block",), "listen": ("listen_block",),
                "request": ("request_inbound_block",), "journey": ("journey_decl",)}
_INNER_MIN_LINES = 300
_INNER_PIECE_LINES = 120
_INNER_MAX_DEPTH = 3
_FIRST_WORD = re.compile(r"^\s*([A-Za-z_][\w.]*)")
_TRY_CLOSER = re.compile(r"^\s*try[ \t]*:[ \t]*done\b")


def _indent(line):
    return len(line) - len(line.lstrip(" \t"))


def _head(line):
    m = _FIRST_WORD.match(line)
    return m.group(1) if m else None


def _code_lines(lines):
    """For each line: True when it starts in code (not inside a text literal or a /* comment running on
    from above) and holds code (not blank, not a comment line)."""
    out, state = [], "code"
    for line in lines:
        s = line.strip()
        out.append(state == "code" and bool(s) and not s.startswith("//") and not s.startswith("/*"))
        state = _line_end_state(line, state)
    return out


def _try_end(lines, code, i, stop):
    """The line of the `try: done` that closes the `try` on line i, paired at its own indent (a `try`
    body may sit at the `try`'s own indent), or None."""
    w, depth = _indent(lines[i]), 1
    for j in range(i + 1, stop):
        if not code[j]:
            continue
        wj = _indent(lines[j])
        if wj < w:
            return None
        if wj != w:
            continue
        if _TRY_CLOSER.match(lines[j]):
            depth -= 1
            if depth == 0:
                return j
        elif _head(lines[j]) == "try":
            depth += 1
    return None


def _items_of(lines, code, first, last, flat_ok=False):
    """The items of the closed block lines[first..last], [[first line, last code line], ...], or None
    when its body is not laid out item by item: every item starts at one indent, right of the opener
    (or at it, for a `try`), and runs to the next; a `try` item runs to its own paired closer."""
    w0 = _indent(lines[first])
    iw, items = None, []
    i = first + 1
    while i < last:
        if not code[i]:
            i += 1
            continue
        w = _indent(lines[i])
        if iw is None:
            iw = w
            if w < w0 or (w == w0 and not flat_ok):
                return None
        if w < iw:
            return None
        if w == iw and not _ANY_CLOSER.match(lines[i].lstrip()):
            if _head(lines[i]) == "try":
                j = _try_end(lines, code, i, last)
                if j is None:
                    return None
                items.append([i, j])
                i = j + 1
                continue
            items.append([i, i])
        elif items:
            items[-1][1] = i
        else:
            return None  # SILENT-OK: a body that does not open with an item is not cut; the block parses whole
        i += 1
    return items or None


def _closed_kind_at(lines, code, a, b):
    """The kind of the closed block lines[a..b] at any indent, or None: its own named closer is its last
    code line, at its indent, and every code line between sits to its right (a `try`: its paired closer)."""
    head = _head(lines[a])
    c = _CLOSER.match(lines[b].strip()) if b > a else None
    if not head or not c or _indent(lines[b]) != _indent(lines[a]):
        return None
    kind = c.group(1)
    if head != kind and not (head.startswith(kind + ".") or kind.startswith(head + ".")):
        return None
    if kind == "try":
        return "try" if _try_end(lines, code, a, b + 1) == b else None
    w = _indent(lines[a])
    for i in range(a + 1, b):
        if code[i] and _indent(lines[i]) <= w:
            return None
    return kind


class _Plan:
    """A closed block cut into groups. `groups` holds [i0, i1, sub]: items i0..i1 in one piece, `sub`
    the _Plan of item i0 when that one item is itself cut; a `try`'s handlers are a last group
    [None, None, None] of no items, from line `tail`."""

    def __init__(self, first, last, kind, items, groups, tail):
        self.first, self.last, self.kind, self.items, self.groups, self.tail = first, last, kind, items, groups, tail


def _inner_plan(lines, code, first, last, kind, rules, depth=0):
    """How the closed block lines[first..last] of `kind` is cut, or None when it is not."""
    is_container = (lambda k: k in ("check", "try") or rules["containers"] == "any"
                    or k in rules["containers"])
    if depth > rules["max_depth"] or not is_container(kind):
        return None
    items = _items_of(lines, code, first, last, flat_ok=(kind == "try"))
    if items is None:
        return None
    heads = [_head(lines[a]) for a, _b in items]
    tail = None
    if kind == "try":
        t = next((k for k, h in enumerate(heads) if h in _TRY_TAIL_HEADS), None)
        if t is not None:
            tail = items[t][0]
            items, heads = items[:t], heads[:t]
        if not items:
            return None
    n = len(items)
    kinds = [_closed_kind_at(lines, code, a, b) for a, b in items]
    if kind == "check":
        # check_when* otherwise_clause?: every arm a `when` but a last `otherwise`, or no cut, so a
        # misplaced `otherwise` still fails in the whole-file parse rather than splicing piece by piece.
        if any(h != "when" for h in heads[:-1]) or heads[-1] not in _ARM_HEADS:
            return None
        ok = [False] + [True] * (n - 1)
    else:
        bk = rules["body_kinds"]
        ok = [False] + [(kinds[i - 1] is not None and kinds[i] is not None and
                         (bk == "any" or (kinds[i - 1] in bk and kinds[i] in bk))) for i in range(1, n)]
    end = tail if tail is not None else last
    size = [items[i + 1][0] - items[i][0] if i + 1 < n else end - items[i][0] for i in range(n)]

    def splittable(i):
        return kinds[i] is not None and is_container(kinds[i]) and size[i] >= rules["min_lines"]
    cuts, run = [0], 0
    for i in range(n):
        if i and ok[i]:
            if rules["every_cut"] or run >= rules["piece_lines"] or splittable(i) or splittable(i - 1):
                cuts.append(i)
                run = 0
        run += size[i]
    bounds = cuts + [n]
    groups = []
    for i0, i1 in zip(bounds, bounds[1:]):
        sub = None
        if i1 - i0 == 1 and splittable(i0):
            sub = _inner_plan(lines, code, items[i0][0], items[i0][1], kinds[i0], rules, depth + 1)
        groups.append([i0, i1 - 1, sub])
    # The handlers go in a piece of their own only right after a closed block, so no bare statement is
    # cut from the handler line below it; otherwise they stay in the last body piece.
    if tail is not None:
        if kinds[-1] is not None:
            groups.append([None, None, None])
        elif groups[-1][2] is not None:
            groups[-1][2] = None
    if len(groups) < 2 and not (groups and groups[0][2] is not None):
        return None
    return _Plan(first, last, kind, items, groups, tail)


_PROD_RULES = None


def _prod_rules():
    global _PROD_RULES
    if _PROD_RULES is None:
        _PROD_RULES = {"every_cut": False, "containers": INNER_CONTAINERS, "body_kinds": INNER_BODY_KINDS,
                       "min_lines": _INNER_MIN_LINES, "piece_lines": _INNER_PIECE_LINES,
                       "max_depth": _INNER_MAX_DEPTH}
    return _PROD_RULES


def inner_plan(segment_text, rules=None):
    """(lines, offsets, plan) for a segment that is one closed block cut inside, or None. `rules`
    defaults to production's; tools/segment_diff.py passes its own to cut at every allowed place."""
    rules = rules or _prod_rules()
    chunks, lines = top_level_chunks(segment_text)
    if len(chunks) != 1:
        return None
    a, b = chunks[0]
    kind = _closed_kind(lines, a, b)
    if kind is None or (not rules["every_cut"] and b - a + 1 < rules["min_lines"]):
        return None
    p = _inner_plan(lines, _code_lines(lines), a, b, kind, rules)
    if p is None:
        return None
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line) + 1)
    return lines, offsets, p


def _group_range(p, g):
    i0, _i1, _sub = p.groups[g]
    if i0 is None:
        return p.tail, p.last
    s = p.first + 1 if g == 0 else p.items[i0][0]
    if g + 1 < len(p.groups):
        nxt = p.groups[g + 1][0]
        e = p.tail if nxt is None else p.items[nxt][0]
    else:
        e = p.last
    return s, e


def inner_pieces(lines, offsets, p, ancestors=()):
    """[(text, parts)] for every piece of plan `p`, in order: the piece's lines inside the opener and
    closer lines of every block around it, and for each run of its lines (first synthetic line, line
    shift, character shift) back to the segment."""
    chain = list(ancestors) + [(p.first, p.last)]
    out = []
    for g, (_i0, _i1, sub) in enumerate(p.groups):
        if sub is not None:
            out.extend(inner_pieces(lines, offsets, sub, chain))
            continue
        s, e = _group_range(p, g)
        ranges = [(o, o + 1) for o, _c in chain] + [(s, e)] + [(c, c + 1) for _o, c in reversed(chain)]
        parts, texts, syn_line, syn_char = [], [], 1, 0
        for a, b in ranges:
            t = "\n".join(lines[a:b])
            parts.append((syn_line, (a + 1) - syn_line, offsets[a] - syn_char))
            texts.append(t)
            syn_line += b - a
            syn_char += len(t) + 1
        out.append(("\n".join(texts) + "\n", parts))
    return out


_START_T, _END_T = ("line", "start_pos"), ("end_line", "end_pos")
_START_M, _END_M = ("line", "column", "start_pos"), ("end_line", "end_column", "end_pos")
_CSTART_M = ("container_line", "container_column", "container_start_pos")
_CEND_M = ("container_end_line", "container_end_column", "container_end_pos")


def _map_positions(tree, parts):
    """Move every position of a piece's tree from its synthetic text to the segment, line by line.
    Columns stay: every run starts at the beginning of a line and keeps its indentation."""
    from lark import Tree, Token
    starts = [s for s, _dl, _dc in parts]

    def move(obj, line_attr, attrs):
        ln = getattr(obj, line_attr, None)
        if ln is None:
            return
        _s, dl, dc = parts[bisect.bisect_right(starts, ln) - 1]
        for a in attrs:
            v = getattr(obj, a, None)
            if v is None:
                continue
            if a.endswith("line"):
                setattr(obj, a, v + dl)
            elif a.endswith("pos"):
                setattr(obj, a, v + dc)
    stack = [tree]
    while stack:
        n = stack.pop()
        if isinstance(n, Token):
            move(n, "end_line", _END_T)
            move(n, "line", _START_T)
        elif isinstance(n, Tree):
            m = getattr(n, "_meta", None)
            if m is not None and not getattr(m, "empty", True):
                move(m, "end_line", _END_M)
                move(m, "line", _START_M)
                move(m, "container_end_line", _CEND_M)
                move(m, "container_line", _CSTART_M)
            stack.extend(n.children)
    return tree


class SpliceRefused(Exception):
    """The pieces did not lay out as their lines say; the segment is parsed whole instead."""


def _start_line(node):
    from lark import Tree, Token
    if isinstance(node, Token):
        return node.line
    if isinstance(node, Tree):
        return getattr(node.meta, "line", None)
    return None


def _on_line(node, line):
    from lark import Tree, Token
    if isinstance(node, Token):
        return node.line == line and getattr(node, "end_line", line) == line
    if isinstance(node, Tree):
        return getattr(node.meta, "line", None) == line and getattr(node.meta, "end_line", None) == line
    return False


def _neutral(node):
    """What a piece before the last may carry and drop: an empty rule node (the empty handlers of a
    `try` body piece)."""
    from lark import Tree
    return isinstance(node, Tree) and not node.children


def _block(node):
    """(wrappers, block): the single-child wrappers from `node` down to the first node whose last child
    is a closer."""
    from lark import Tree
    chain = []
    while isinstance(node, Tree):
        ch = node.children
        if ch and isinstance(ch[-1], Tree) and ch[-1].data == "closer":
            return chain, node
        if len(ch) != 1:
            raise SpliceRefused("a wrapper with %d children" % len(ch))
        chain.append(node)
        node = ch[0]
    raise SpliceRefused("no block under the wrapper")


def _copy_end(dst, src):
    from lark import Tree
    if not (isinstance(dst, Tree) and isinstance(src, Tree)) or dst.data != src.data:
        raise SpliceRefused("the wrappers differ")
    for a in _END_M + _CEND_M:
        if hasattr(src.meta, a):
            setattr(dst.meta, a, getattr(src.meta, a))


def _split(blk, p):
    """(opener children, the rest, closer) of block node `blk` of plan `p`. The opener is every child on
    the opener's line, and the closer must sit on the closer's line."""
    if getattr(blk, "data", None) not in _BLOCK_RULES.get(p.kind, ()):
        raise SpliceRefused("a `%s` block parsed as %s" % (p.kind, getattr(blk, "data", None)))
    ch = blk.children
    j = 0
    while j < len(ch) - 1 and _start_line(ch[j]) == p.first + 1:
        if not _on_line(ch[j], p.first + 1):
            raise SpliceRefused("the opener runs past its own line")
        j += 1
    if j == 0:
        raise SpliceRefused("a block without its opener")
    if not _on_line(ch[-1], p.last + 1):
        raise SpliceRefused("the closer is not on its own line")
    return ch[:j], ch[j:-1], ch[-1]


def _locate(root, chain):
    """The block node of the last plan in `chain` in a piece's tree, through the one item each block
    around it holds there."""
    node = root
    for d, p in enumerate(chain):
        _wraps, blk = _block(node)
        if d == len(chain) - 1:
            return blk
        _h, rest, _c = _split(blk, p)
        hits = [x for x in rest if _start_line(x) == chain[d + 1].first + 1]
        if len(hits) != 1 or any(x is not hits[0] and not _neutral(x) for x in rest):
            raise SpliceRefused("a block around a piece holds more than its one item")
        node = hits[0]
    raise SpliceRefused("no plan")


def _same_opener(a, b):
    return len(a) == len(b) and repr(a) == repr(b) and \
        all(_start_line(x) == _start_line(y) for x, y in zip(a, b))


def _assemble(chain, trees):
    """Splice the last plan of `chain` from its pieces' trees (an iterator, consumed in order). Returns
    (first piece's tree, last piece's tree, the spliced block's children)."""
    p = chain[-1]
    first_tree = last_tree = header = closer = None
    body, trailer = [], []
    for g, (i0, i1, sub) in enumerate(p.groups):
        final = g == len(p.groups) - 1
        if sub is not None:
            s_first, s_last, s_children = _assemble(chain + [sub], trees)
            h, rest, _c = _split(_locate(s_first, chain), p)
            _h2, rest_l, c = _split(_locate(s_last, chain), p)
            item = next((x for x in rest if _start_line(x) == sub.first + 1), None)
            item_l = next((x for x in rest_l if _start_line(x) == sub.first + 1), None)
            if item is None or item_l is None:
                raise SpliceRefused("a cut block is not where its lines are")
            wraps, iblk = _block(item)
            wraps_l, iblk_l = _block(item_l)
            if len(wraps) != len(wraps_l):
                raise SpliceRefused("the wrappers of a cut block differ")
            iblk.children = s_children
            for d_, s_ in zip(wraps + [iblk], wraps_l + [iblk_l]):
                _copy_end(d_, s_)
            got, tr = [item], [x for x in rest_l if x is not item_l]
            leaf_first, leaf_last = s_first, s_last
        else:
            t = next(trees)
            h, rest, c = _split(_locate(t, chain), p)
            want = 0 if i0 is None else i1 - i0 + 1
            got, tr = rest[:want], rest[want:]
            for k, node in enumerate(got):
                if _start_line(node) != p.items[i0 + k][0] + 1:
                    raise SpliceRefused("item %d does not start on its own line" % (i0 + k))
            leaf_first = leaf_last = t
        if header is None:
            header, first_tree = h, leaf_first
        elif not _same_opener(h, header):
            raise SpliceRefused("the opener reads differently in two pieces")
        if not final and not all(_neutral(x) for x in tr):
            raise SpliceRefused("a piece before the last carries more than its items")
        body.extend(got)
        if final:
            trailer = list(tr)
        closer, last_tree = c, leaf_last
    return first_tree, last_tree, header + body + trailer + [closer]


def splice_inner(p, trees):
    """The segment's tree from its pieces' trees (positions already mapped), in order, or SpliceRefused."""
    first_tree, last_tree, children = _assemble([p], iter(trees))
    wraps, blk = _block(first_tree)
    wraps_l, blk_l = _block(last_tree)
    if len(wraps) != len(wraps_l):
        raise SpliceRefused("the wrappers of the block differ")
    blk.children = children
    for d_, s_ in zip(wraps + [blk], wraps_l + [blk_l]):
        _copy_end(d_, s_)
    return first_tree


# -- the per-segment cache -------------------------------------------------------------------------

def _segment_key(segment_text):
    return hashlib.sha256(segment_text.encode("utf-8")).hexdigest()[:24]


def _cache_path(source_path):
    return os.path.splitext(source_path)[0] + _SEGMENT_CACHE_SUFFIX


def _load_cache(source_path, fingerprint):
    path = _cache_path(source_path)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "rb") as fh:
            cached = pickle.load(fh)
    except Exception:  # SILENT-OK: a corrupt or unreadable cache is a miss; every segment re-parses
        return {}
    if not isinstance(cached, dict) or cached.get("parse") != fingerprint:
        return {}
    return cached.get("segments") or {}


def _save_cache(source_path, fingerprint, kept):
    path = _cache_path(source_path)
    try:
        # EGRESS-EXEMPT: the compiler's own parse cache; no program value
        with open(path, "wb") as fh:
            pickle.dump({"parse": fingerprint, "segments": kept}, fh,
                        protocol=pickle.HIGHEST_PROTOCOL)
    except Exception as e:
        # Not fatal (the next check re-parses), and never silent: say why it did not save.
        print(f"  [cache] could not save the segment parse cache {path}: {e}")


# -- parallel workers --------------------------------------------------------------------------------
# Plain subprocesses running this file, never a multiprocessing pool: a pool on Windows re-runs the
# CALLER's main script in every worker, so a program that called the compiler without a __main__
# guard would start workers that start workers. Each worker reads its segments from a file and
# writes their trees to another, so nothing it or `mio` prints can mix into the result.

def _serve_worker(in_path, out_path):
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import mio
    parser = mio._make_parser_cached(mio._load_grammar())
    with open(in_path, "rb") as fh:
        texts = pickle.load(fh)
    out = []
    for t in texts:
        try:
            out.append(treepickle.dumps(parser.parse(t)))
        except Exception:  # SILENT-OK: a segment that does not parse alone sends the caller to the whole-file parse
            out.append(None)
    # EGRESS-EXEMPT: parse trees of the compiler's own segments, handed back to the parent process
    with open(out_path, "wb") as fh:
        pickle.dump(out, fh, protocol=pickle.HIGHEST_PROTOCOL)


def _workers(n_segments):
    raw = os.environ.get("MOHIO_PARSE_WORKERS", "").strip()
    if raw:
        if not raw.isdigit() or int(raw) < 1:
            raise ValueError(
                f"MOHIO_PARSE_WORKERS must be a whole number, 1 or more; it is {raw!r}. It sets how many "
                f"processes parse a large file at once. Write a number, for example "
                f"MOHIO_PARSE_WORKERS=4, or unset it to use this machine's cores.")
        return min(int(raw), n_segments)
    return max(1, min(n_segments, (os.cpu_count() or 2) - 1, 12))


def _balance(sizes, n):
    """The indexes of `sizes` split into `n` buckets of near-equal total: largest first, each onto
    the lightest bucket so far."""
    buckets, loads = [[] for _ in range(n)], [0] * n
    for i in sorted(range(len(sizes)), key=lambda i: -sizes[i]):
        k = loads.index(min(loads))
        buckets[k].append(i)
        loads[k] += sizes[i]
    return buckets


def _parse_in_workers(texts, n):
    """Parse `texts` across `n` worker processes; a list of pickled trees, None where one failed."""
    import shutil
    import subprocess
    import sys
    import tempfile
    buckets = _balance([len(t) for t in texts], n)
    tmp = tempfile.mkdtemp(prefix="mohio_parse_")
    procs = []
    try:
        for k, idx in enumerate(buckets):
            if not idx:
                continue
            ip, op = os.path.join(tmp, f"in{k}.pkl"), os.path.join(tmp, f"out{k}.pkl")
            # EGRESS-EXEMPT: the source segments a worker parses, in a private temporary folder
            with open(ip, "wb") as fh:
                pickle.dump([texts[i] for i in idx], fh, protocol=pickle.HIGHEST_PROTOCOL)
            procs.append((idx, op, subprocess.Popen(
                [sys.executable, os.path.abspath(__file__), "--worker", ip, op],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)))
        results = [None] * len(texts)
        for idx, op, proc in procs:
            proc.wait()
            if proc.returncode == 0 and os.path.exists(op):
                with open(op, "rb") as fh:
                    for i, data in zip(idx, pickle.load(fh)):
                        results[i] = data
        return results
    finally:
        for _idx, _op, proc in procs:
            if proc.poll() is None:
                proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


# -- many files at once ------------------------------------------------------------------------------
# WHY. A cold check of a large app parsed its files one after another on one core: R58 (156 files)
# spent 941 of its 1,048 seconds in the parse with 15 of 16 cores idle, because only the three files
# over _PARALLEL_MIN_CHARS ever reached the segment pool above. So the files whose parse cache misses
# are parsed first, spread across workers, and each worker runs the caller's own parse function on
# them, which writes the same parse cache. The caller then walks the files exactly as before and reads
# every tree from that cache. Nothing the caller checks or reports changes: only where the parse ran.

def _file_worker(list_path):
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import mio
    with open(list_path, "rb") as fh:
        work = pickle.load(fh)
    for p, whole in work:
        try:
            with open(p, encoding="utf-8-sig") as fh:
                source = fh.read()
            if whole:
                mio._cached_parse_tree(source, p)
            else:
                mio._parse_and_validate(source, p, verbose=False)
        except (SystemExit, Exception):  # SILENT-OK: nothing is cached for this file, so the caller parses it again in its own loop and reports its error there, exactly as before
            pass


def warm_files_in_workers(paths, is_cached, label, whole=()):
    """Parse each file in `paths` whose parse cache misses (`is_cached(path, text)` is False) across
    worker processes, filling that cache, before the caller reads it file by file. Returns the paths
    sent to workers; none when too few or too little text to repay starting them.

    Each file is parsed by the function its caller would have parsed it with, so the cache a worker
    writes is the one the caller writes, byte for byte: `mio._parse_and_validate` by default, and
    `mio._cached_parse_tree` (one whole-file parse) for a path in `whole`, which is how serve's route
    discovery reads a page. The two give equal trees, but a whole-file parse and a segmented one
    share rule-name objects differently, so their pickled bytes differ."""
    whole = {os.path.realpath(p) for p in whole}
    import shutil
    import subprocess
    import sys
    import tempfile
    todo, seen = [], set()
    for p in paths:
        real = os.path.realpath(p)
        if real in seen:
            continue
        seen.add(real)
        try:
            with open(p, encoding="utf-8-sig") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):  # SILENT-OK: the caller reads this file itself and reports why it cannot
            continue
        if not is_cached(p, text):
            todo.append((p, len(text)))
    n = _workers(len(todo))
    if len(todo) < 2 or n < 2 or sum(size for _p, size in todo) < _PARALLEL_MIN_CHARS:
        return []
    print(f"  {label} parsing {len(todo)} files on {n} cores first", flush=True)
    # Each worker parses its files one at a time: a file big enough for the segment pool does not
    # start a pool of its own inside a worker, which would put n x n processes on n cores.
    env = dict(os.environ, MOHIO_PARSE_WORKERS="1")
    tmp = tempfile.mkdtemp(prefix="mohio_files_")
    procs = []
    try:
        for k, idx in enumerate(_balance([size for _p, size in todo], n)):
            lp = os.path.join(tmp, f"files{k}.pkl")
            # EGRESS-EXEMPT: the source paths a worker parses, in a private temporary folder
            with open(lp, "wb") as fh:
                pickle.dump([(todo[i][0], os.path.realpath(todo[i][0]) in whole) for i in idx], fh,
                            protocol=pickle.HIGHEST_PROTOCOL)
            procs.append(subprocess.Popen(
                [sys.executable, os.path.abspath(__file__), "--file-worker", lp],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        for proc in procs:
            proc.wait()
            if proc.returncode != 0:
                # Not fatal: the files it did not finish parse in the caller's loop. Said, never silent.
                print(f"  {label} a parse worker stopped early (exit {proc.returncode}); "
                      f"its remaining files parse one by one instead", flush=True)
        return [p for p, _size in todo]
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


def parse_segmented(parser, text, source_path=None, fingerprint=None, kinds=None):
    """The parse tree of `text` (pretokenized source), built segment by segment, with a
    per-segment cache when `source_path` is given, or None. None means: parse the whole file, which
    reports any error exactly as it always has. A file with one segment that is not cut inside
    (inner_plan) returns None too, so it takes the whole-file path it always took."""
    _workers(1)                      # a bad MOHIO_PARSE_WORKERS refuses on every parse, not only a big one
    segs = segments(text, kinds)
    # A segment that is one large closed block is parsed as the pieces inside it (inner_plan); every
    # other segment as itself. Pieces and segments share the cache, each keyed by the text parsed.
    plans = [inner_plan(s[2]) for s in segs]
    if len(segs) < 2 and plans[0] is None:
        return None
    work = []                        # per segment: [(key, text, parts or None)]
    for (_dl, _dc, stext), sp in zip(segs, plans):
        if sp is None:
            work.append([(_segment_key(stext), stext, None)])
        else:
            work.append([(_segment_key(t), t, parts) for t, parts in inner_pieces(*sp)])
    cache = _load_cache(source_path, fingerprint) if source_path else {}
    texts = {}
    for job in work:
        for k, t, _parts in job:
            texts.setdefault(k, t)
    keys = list(texts)
    fresh = {}

    def parse_all(miss_keys):
        if not miss_keys:
            return
        miss_chars = sum(len(texts[k]) for k in miss_keys)
        if len(miss_keys) >= _PARALLEL_MIN_SEGMENTS and miss_chars >= _PARALLEL_MIN_CHARS \
                and _workers(len(miss_keys)) > 1:
            results = _parse_in_workers([texts[k] for k in miss_keys], _workers(len(miss_keys)))
            for k, data in zip(miss_keys, results):
                if data is not None:
                    fresh[k] = data
        else:
            for k in miss_keys:
                try:
                    fresh[k] = treepickle.dumps(parser.parse(texts[k]))
                except Exception:  # SILENT-OK: this piece does not parse alone; the whole-file parse runs
                    pass
    parse_all([k for k in keys if k not in cache])
    kept = {k: cache[k] for k in keys if k in cache}
    kept.update(fresh)
    if any(k not in kept for k in keys):
        if source_path and (fresh or len(kept) != len(cache)):
            _save_cache(source_path, fingerprint, kept)
        return None
    roots = []
    for (dl, dc, stext), sp, job in zip(segs, plans, work):
        if sp is None:
            root = pickle.loads(kept[job[0][0]])
        else:
            try:
                root = splice_inner(sp[2], [_map_positions(pickle.loads(kept[k]), parts)
                                            for k, _t, parts in job])
            except SpliceRefused:
                # The pieces parsed but did not lay out as their lines say: this segment parses whole,
                # as it did before inner cuts, and is cached so.
                k = _segment_key(stext)
                if k not in kept and k in cache:
                    kept[k] = cache[k]
                if k not in kept:
                    texts[k] = stext
                    parse_all([k])
                    if k not in fresh:
                        if source_path:
                            _save_cache(source_path, fingerprint, kept)
                        return None
                    kept[k] = fresh[k]
                root = pickle.loads(kept[k])
        if not _stands_alone(root):
            if source_path:
                _save_cache(source_path, fingerprint, kept)
            return None
        roots.append(_shift(root, dl, dc))
    if source_path and (fresh or set(kept) != set(cache)):
        _save_cache(source_path, fingerprint, kept)
    return _merge(roots)


if __name__ == "__main__":
    import sys as _sys
    if len(_sys.argv) == 4 and _sys.argv[1] == "--worker":
        _serve_worker(_sys.argv[2], _sys.argv[3])
    elif len(_sys.argv) == 3 and _sys.argv[1] == "--file-worker":
        _file_worker(_sys.argv[2])
