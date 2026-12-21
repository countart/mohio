# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""The Earley core Mohio parses with: Lark's own, with two pieces of bookkeeping.

WHAT. `FastEarleyParser` is Lark 1.3.1's dynamic-lexer Earley parser (`xearley.Parser`) with ONE
method replaced, `predict_and_complete`, the predictor and completer. Two changes, nothing else:

  1. A PREDICTION MEMO PER COLUMN. Lark predicts, for every item expecting a nonterminal X, every
     rule in X's prediction closure, and builds a fresh item for each. Mohio's closures are large
     (a statement start predicts over a thousand rules), so the same items were built and thrown
     away as duplicates thousands of times per word. A rule already predicted in this column is
     skipped. Every item it would have built is ITEM-EQUAL to one already in the column or the
     scan set (same rule, position 0, same column), so the sets end up with exactly the same items.
  2. A COMPLETER INDEX BY SYMBOL. To complete an item, Lark scanned the WHOLE origin column for the
     items waiting on its symbol. An earlier column is closed by the time a later one completes
     into it, so it is indexed once per column by the symbol each item expects, in the column's own
     order. The originators come out in the same order the scan found them.

WHY. Parsing is most of `mio check` on a real app. Measured in the experiments lane on real apps,
trees identical: about 2.4x on the banking journey and 2.6x on Zork's index. The tree cannot change,
because the same items enter the same sets in the same order, so the shared forest is the same and
`ambiguity="resolve"` picks the same tree. That claim is not taken on trust: the tree-identity gate
(tests/test_battery_earley_core.py) compares every tree byte for byte against Lark's own core.

HOW. `install(parser)` points one Lark parser at the core this process runs, and every parser Mohio
builds goes through it. Nothing in Lark is patched: Lark's own classes are untouched, so a parser
built anywhere else is Lark's. `MOHIO_EARLEY_CORE=stock` runs Lark's own core instead (runtime
configuration, not language). On top of the fast core runs the word-cutter layer (below, and
mohio_expect_lexer.py), on by default; `MOHIO_WORD_CUTTER=off` turns it off. The override is a copy of Lark 1.3.1's method, so it is used only
while the installed Lark's method is that exact one (a fingerprint of its source); any other Lark
runs its own core and says so once, which gives the same trees, slower.
"""
import hashlib
import inspect
import os
import sys
from collections import deque

import lark
import lark.parsers.earley as _E
import lark.parsers.xearley as _X
from lark.parsers.earley_common import Item

from mohio_egress import gated_print as print  # noqa: A001,E402 -- every print through the egress gate

# sha256 of the source of `lark.parsers.earley.Parser.predict_and_complete` in Lark 1.3.1, the method
# `FastEarleyParser.predict_and_complete` is a copy of. A different source is a different core.
_BASE_FINGERPRINT = "80323b2611482a10cb9b42fbc9cc0a95a2df6edf2650f90ffb81a58d5bb7628d"

_CORES = ("fast", "stock")
_NOTED = []


class FastEarleyParser(_X.Parser):
    """Lark's dynamic-lexer Earley parser with the predictor and completer above. It adds no state
    of its own, so an existing `xearley.Parser` becomes one, and back, by its class alone."""

    def predict_and_complete(self, i, to_scan, columns, transitives, node_cache):
        # Lark 1.3.1's method line for line, except where marked (1) and (2).
        held_completions = {}
        column = columns[i]
        items = deque(column)
        predicted = set()      # (1) the rules already predicted in this column
        index = {}             # (2) origin column -> {expected symbol: originators, in column order}
        TERMINALS = self.TERMINALS
        NON_TERMINALS = self.NON_TERMINALS
        while items:
            item = items.pop()
            if item.is_complete:
                if item.node is None:
                    label = (item.s, item.start, i)
                    item.node = node_cache[label] if label in node_cache else node_cache.setdefault(label, self.SymbolNode(*label))
                    item.node.add_family(item.s, item.rule, item.start, None, None)
                if item.rule.origin in transitives[item.start]:
                    transitive = transitives[item.start][item.s]
                    if transitive.previous in transitives[transitive.column]:
                        root_transitive = transitives[transitive.column][transitive.previous]
                    else:
                        root_transitive = transitive   # SILENT-SHAPE-OK: Lark's own Leo completer; a transitive with no predecessor is its own root
                    new_item = Item(transitive.rule, transitive.ptr, transitive.start)
                    label = (root_transitive.s, root_transitive.start, i)
                    new_item.node = node_cache[label] if label in node_cache else node_cache.setdefault(label, self.SymbolNode(*label))
                    new_item.node.add_path(root_transitive, item.node)
                    if new_item.expect in TERMINALS:
                        to_scan.add(new_item)
                    elif new_item not in column:
                        column.add(new_item)
                        items.append(new_item)
                else:
                    is_empty_item = item.start == i
                    if is_empty_item:
                        held_completions[item.rule.origin] = item.node
                        # This column is still open, so it is scanned live, as Lark does.
                        originators = [o for o in columns[item.start] if o.expect is not None and o.expect == item.s]
                    else:
                        # (2) An earlier column is closed: index it once, in its own order.
                        by_expect = index.get(item.start)
                        if by_expect is None:
                            by_expect = {}
                            for o in columns[item.start]:
                                if o.expect is not None:
                                    by_expect.setdefault(o.expect, []).append(o)
                            index[item.start] = by_expect
                        originators = by_expect.get(item.s, ())
                    for originator in originators:
                        new_item = originator.advance()
                        label = (new_item.s, originator.start, i)
                        new_item.node = node_cache[label] if label in node_cache else node_cache.setdefault(label, self.SymbolNode(*label))
                        new_item.node.add_family(new_item.s, new_item.rule, i, originator.node, item.node)
                        if new_item.expect in TERMINALS:
                            to_scan.add(new_item)
                        elif new_item not in column:
                            column.add(new_item)
                            items.append(new_item)
            elif item.expect in NON_TERMINALS:
                new_items = []
                for rule in self.predictions[item.expect]:
                    if rule in predicted:        # (1) built once per column, not once per asker
                        continue
                    predicted.add(rule)
                    new_items.append(Item(rule, 0, i))
                if item.expect in held_completions:
                    new_item = item.advance()
                    label = (new_item.s, item.start, i)
                    new_item.node = node_cache[label] if label in node_cache else node_cache.setdefault(label, self.SymbolNode(*label))
                    new_item.node.add_family(new_item.s, new_item.rule, new_item.start, item.node, held_completions[item.expect])
                    new_items.append(new_item)
                for new_item in new_items:
                    if new_item.expect in TERMINALS:
                        to_scan.add(new_item)
                    elif new_item not in column:
                        column.add(new_item)
                        items.append(new_item)


def _record(folder, text, start):
    key = hashlib.sha256(("%s\0%s" % (start, text)).encode("utf-8")).hexdigest()[:32]
    path = os.path.join(folder, key + ".txt")
    if os.path.exists(path):
        return
    try:
        os.makedirs(folder, exist_ok=True)
        # EGRESS-EXEMPT: the parser's own input, written only when the gate's recorder is switched on
        with open(path, "x", encoding="utf-8", newline="") as fh:
            fh.write(str(start) + "\n" + text)
    except FileExistsError:   # SILENT-SHAPE-OK: another process recorded the same text first
        pass


def base_fingerprint():
    """The fingerprint of the installed Lark's own predictor and completer."""
    return hashlib.sha256(inspect.getsource(_E.Parser.predict_and_complete).encode()).hexdigest()


def core_wanted():
    """The core `MOHIO_EARLEY_CORE` asks for: `fast` (the default) or `stock`. Any other value is
    refused, since a typo would otherwise run a core nobody chose."""
    raw = os.environ.get("MOHIO_EARLEY_CORE")
    # Unset or empty is the documented default, the fast core; any value that is set is checked below.
    raw = raw.strip().lower() if raw else "fast"
    if raw not in _CORES:
        raise ValueError("MOHIO_EARLEY_CORE is %r. It takes `fast` (the default) or `stock` (Lark's own "
                         "Earley core). Set it to one of those, or unset it." % raw)
    return raw


def install(parser):
    """Point one Lark parser at the core this process runs, and return that core's name.

    `parser` is a `Lark(..., parser="earley")` with the dynamic lexer, which is how Mohio builds
    every parser; anything else is refused rather than left running a core nobody checked. Called
    on every parser Mohio hands out, fresh or loaded from the parser cache, so a cache written by a
    process on one core is right in a process on the other."""
    inner = getattr(getattr(parser, "parser", None), "parser", None)
    if not isinstance(inner, _X.Parser):
        raise TypeError("mohio_earley.install takes a Lark Earley parser with the dynamic lexer; got %s"
                        % type(inner).__name__)
    core = core_wanted()
    layer = layer_wanted()
    if layer == "stock":
        core = "stock"
    if core == "fast" and base_fingerprint() != _BASE_FINGERPRINT:
        if not _NOTED:
            _NOTED.append(True)
            print("  [parser] NOTE: Lark %s has a different Earley core from the one Mohio's fast core is "
                  "built on (Lark 1.3.1), so Mohio parses with Lark's own core: the same trees, about 2.5x "
                  "slower. Install lark==1.3.1 for the fast core." % getattr(lark, "__version__", "?"),
                  file=sys.stderr)
        core = "stock"
    inner.__class__ = FastEarleyParser if core == "fast" else _X.Parser
    # The word-cutter layer runs on the fast core only, and only on the Lark its scan loop was written
    # against; any other Lark parses with the fast core alone (the reference: the same trees, slower).
    on = core == "fast" and layer == "on"
    if on and scan_fingerprint() != _SCAN_FINGERPRINT:
        if not _LAYER_NOTED:
            _LAYER_NOTED.append(True)
            print("  [parser] NOTE: Lark %s has a different Earley scan loop from the one Mohio's "
                  "word-cutter is built on (Lark 1.3.1), so the word-cutter is off and Mohio parses with "
                  "the fast core alone: the same trees, slower. Install lark==1.3.1 for the word-cutter."
                  % getattr(lark, "__version__", "?"), file=sys.stderr)
        on = False
    fe = _frontend(parser)
    fe.on = on
    return core


def core_of(parser):
    """The core one Lark parser runs: `fast` or `stock`."""
    inner = getattr(getattr(parser, "parser", None), "parser", None)
    return "fast" if type(inner) is FastEarleyParser else "stock"


# ─────────────────────────────────────────────────────────────────────────────────────────────────────
# THE WORD-CUTTER LAYER (0z35, RULED by Ron 2026-12-02, default on).
#
# WHAT. On top of the fast core, a parser that reads a word at a time: mohio_expect_lexer.ExpectLexer
# cuts the next word from the terminals the parser can take right now, and `WordCutterParser` runs the
# Earley steps with that word known. Two things change, and neither can change the tree:
#   1. THE SCANNER takes a token carrying every same-span reading (`alts`), and lets each waiting item
#      accept it under the reading it expects, with that terminal's own priority: what the dynamic lexer
#      does, so `ambiguity="resolve"` picks alike.
#   2. LOOKAHEAD, ORDER-PRESERVING. Each column is closed in three steps: a dry pass (no forest nodes)
#      learns which terminals can come next; the lexer cuts the next word with that set; then the stock
#      step runs in the stock order, skipping only predicted rules that cannot start with that word. A
#      skipped rule never advances and never completes, so it adds nothing to the forest; every other
#      step happens in the same order, so Lark's tie-breaks come out the same.
#
# WHERE THE CUTTER WILL NOT GUESS it raises, and the text is parsed by the REFERENCE: the fast core with
# Lark's own dynamic lexer, the path proven tree-identical to Lark on 9,257 texts. So is any text the
# cutter cannot parse, which is how a real syntax error reaches the coder with the reference's own
# message. A speed cost only, never a different tree.
#
# HOW. `install(parser)` puts a `_WordCutterFrontend` in front of the parser's own frontend (instance
# level; nothing in Lark is patched). `MOHIO_WORD_CUTTER` chooses the layer: `on` (the default), `off`
# (the fast core alone, the reference path), or `stock` (Lark's own core and lexer, for parser
# debugging; the same as `MOHIO_EARLEY_CORE=stock`). The layer runs only on the Lark it was written
# against (fingerprints of the two Lark methods it re-implements); any other Lark parses with the
# reference and says so once.
# ─────────────────────────────────────────────────────────────────────────────────────────────────────
import copy as _copy
import threading as _threading

from lark.exceptions import UnexpectedInput as _UnexpectedInput
from lark.exceptions import UnexpectedToken as _UnexpectedToken
from lark.lexer import LexerThread as _LexerThread
from lark.lexer import Token as _Token
from lark.parsers.earley_forest import TokenNode as _TokenNode

# sha256 of the source of `lark.parsers.earley.Parser._parse` in Lark 1.3.1, which
# `WordCutterParser._parse` re-implements (its scanner and its loop).
_SCAN_FINGERPRINT = "59b855c8cc367aab1efa17991c69a2ed11a38ddd94fa86e07f720610378ffbb4"

_LAYERS = ("on", "off", "stock")
_TLS = _threading.local()
_LAYER_NOTED = []
_HANDBACKS = [0]


def handbacks():
    """How many texts the word-cutter handed to the reference in this process (for the gate)."""
    return _HANDBACKS[0]


def scan_fingerprint():
    """The fingerprint of the installed Lark's own Earley scan loop."""
    return hashlib.sha256(inspect.getsource(_E.Parser._parse).encode()).hexdigest()


def layer_wanted():
    """The layer `MOHIO_WORD_CUTTER` asks for: `on` (the default), `off` or `stock`. Any other value is
    refused, since a typo would otherwise run a parser nobody chose."""
    raw = os.environ.get("MOHIO_WORD_CUTTER")
    raw = raw.strip().lower() if raw else "on"
    if raw not in _LAYERS:
        raise ValueError("MOHIO_WORD_CUTTER is %r. It takes `on` (the default: the word-cutter on the fast "
                         "core), `off` (the fast core alone) or `stock` (Lark's own core and lexer). Set it "
                         "to one of those, or unset it." % raw)
    return raw


def peek_function():
    """While the word-cutter parser runs on this thread: a function naming the words the parser could
    take right after a given terminal at the current column (the bridgemap FOLLOW rule asks it). None
    otherwise."""
    return getattr(_TLS, "peek", None)


class _LA:
    pass


def _la_tables(self):
    """Per parser, once: for every predicted rule, the terminals it can start with, and which rules can
    start empty (those are never skipped)."""
    t = self.__dict__.get("_la")
    if t is not None:
        return t
    t = self._la = _LA()
    rules = [r for rs in self.predictions.values() for r in rs]
    rules = list({id(r): r for r in rules}.values())
    NT = self.NON_TERMINALS
    nullable = set()
    changed = True
    while changed:
        changed = False
        for r in rules:
            if r.origin not in nullable and all(s in nullable for s in r.expansion):
                nullable.add(r.origin)
                changed = True
    first = {}
    changed = True
    while changed:
        changed = False
        for r in rules:
            f = first.setdefault(r.origin, set())
            n0 = len(f)
            for s in r.expansion:
                if s in NT:
                    f |= first.get(s, set())
                    if s not in nullable:
                        break
                else:
                    f.add(s.name)
                    break
            if len(f) != n0:
                changed = True

    def rule_first(r):
        f = set()
        for s in r.expansion:
            if s in NT:
                f |= first.get(s, set())
                if s not in nullable:
                    return f, False
            else:
                f.add(s.name)
                return f, False
        return f, True
    t.rfirst = {}
    t.eager = {}
    t.exp_terms = {}
    t.keep = {}
    for X, rs in self.predictions.items():
        eager = []
        terms = set()
        for r in rs:
            f, can_empty = t.rfirst.get(r) or t.rfirst.setdefault(r, rule_first(r))
            if can_empty or any(s in nullable for s in r.expansion[:1]):
                eager.append(r)
            if r.expansion and r.expansion[0] not in NT:
                terms.add(r.expansion[0])
        t.eager[X] = eager
        t.exp_terms[X] = terms
    t.eager_ids = {X: {id(r) for r in v} for X, v in t.eager.items()}
    return t


def _la_keep(self, t, X, names):
    """The rules X predicts that can start with a terminal in `names` (or start empty), in the stock
    prediction order."""
    key = (X, names)
    v = t.keep.get(key)
    if v is None:
        eg = t.eager_ids[X]
        v = t.keep[key] = tuple(r for r in self.predictions[X]
                               if id(r) in eg or not names.isdisjoint(t.rfirst[r][0]))
    return v


def _dry_expects(self, i, to_scan, columns, transitives):
    """The terminals that can come next at column i: the stock step's answer, worked out without
    building any forest node."""
    t = _la_tables(self)
    TERMINALS = self.TERMINALS
    NON_TERMINALS = self.NON_TERMINALS
    column = columns[i]
    exp = {it.expect for it in to_scan}
    seen = set(column)
    items = deque(column)
    held = set()
    held_done = set()
    by_expect_here = {}
    for it in column:
        if it.expect is not None:
            by_expect_here.setdefault(it.expect, []).append(it)
    index = {}

    def push(ni):
        if ni.expect in TERMINALS:
            exp.add(ni.expect)
        elif ni not in seen:
            seen.add(ni)
            items.append(ni)
            if ni.expect is not None:
                by_expect_here.setdefault(ni.expect, []).append(ni)
    while items:
        item = items.pop()
        if item.is_complete:
            if item.rule.origin in transitives[item.start]:
                tr = transitives[item.start][item.s]
                push(Item(tr.rule, tr.ptr, tr.start))
            elif item.start == i:
                held_done.add(item.rule.origin)
                for o in list(by_expect_here.get(item.s, ())):
                    push(o.advance())
            else:
                be = index.get(item.start)
                if be is None:
                    be = {}
                    for o in columns[item.start]:
                        if o.expect is not None:
                            be.setdefault(o.expect, []).append(o)
                    index[item.start] = be
                for o in be.get(item.s, ()):
                    push(o.advance())
        elif item.expect in NON_TERMINALS:
            X = item.expect
            if X not in held:
                held.add(X)
                exp |= t.exp_terms[X]
                for r in t.eager[X]:
                    push(Item(r, 0, i))
            if X in held_done:
                push(item.advance())
    return exp


def _dry_closure(self, i, to_scan, columns, transitives, names=None):
    """Like _dry_expects, but predicts every rule explicitly and returns the items (the closure of
    column i, and the items waiting on a terminal). Used only by the FOLLOW rule's peek, at the rare
    spots where readings of different lengths compete. No forest nodes, no side effects."""
    t = _la_tables(self)
    TERMINALS = self.TERMINALS
    NON_TERMINALS = self.NON_TERMINALS
    column = columns[i]
    term_items = set(to_scan)
    seen = set(column)
    items = deque(column)
    held = set()
    held_done = set()
    by_expect_here = {}
    for it in column:
        if it.expect is not None:
            by_expect_here.setdefault(it.expect, []).append(it)
    index = {}

    def push(ni):
        if ni.expect in TERMINALS:
            term_items.add(ni)
        elif ni not in seen:
            seen.add(ni)
            items.append(ni)
            if ni.expect is not None:
                by_expect_here.setdefault(ni.expect, []).append(ni)
    while items:
        item = items.pop()
        if item.is_complete:
            if item.rule.origin in transitives[item.start]:
                tr = transitives[item.start][item.s]
                push(Item(tr.rule, tr.ptr, tr.start))
            elif item.start == i:
                held_done.add(item.rule.origin)
                for o in list(by_expect_here.get(item.s, ())):
                    push(o.advance())
            else:
                be = index.get(item.start)
                if be is None:
                    be = {}
                    for o in columns[item.start]:
                        if o.expect is not None:
                            be.setdefault(o.expect, []).append(o)
                    index[item.start] = be
                for o in be.get(item.s, ()):
                    push(o.advance())
        elif item.expect in NON_TERMINALS:
            X = item.expect
            if X not in held:
                held.add(X)
                for r in (self.predictions[X] if names is None else _la_keep(self, t, X, names)):
                    push(Item(r, 0, i))
            if X in held_done:
                push(item.advance())
    return seen, term_items


class WordCutterParser(_E.Parser):
    """Lark's Earley parser for a lexer that hands it words (`earley.Parser`), with the multi-reading
    scanner and the order-preserving lookahead above, and the fast core's prediction memo and completer
    index. Built from the reference parser's own tables, so it predicts from exactly the same rules."""

    def predict_and_complete_filtered(self, i, to_scan, columns, transitives, node_cache, names):
        """The fast core's predictor and completer, skipping predicted rules that cannot start with any
        terminal in `names` (None at the end of the input: nothing is skipped)."""
        t = _la_tables(self)
        held_completions = {}
        column = columns[i]
        items = deque(column)
        predicted = set()
        index = {}
        TERMINALS = self.TERMINALS
        NON_TERMINALS = self.NON_TERMINALS
        while items:
            item = items.pop()
            if item.is_complete:
                if item.node is None:
                    label = (item.s, item.start, i)
                    item.node = node_cache[label] if label in node_cache else node_cache.setdefault(label, self.SymbolNode(*label))
                    item.node.add_family(item.s, item.rule, item.start, None, None)
                if item.rule.origin in transitives[item.start]:
                    transitive = transitives[item.start][item.s]
                    if transitive.previous in transitives[transitive.column]:
                        root_transitive = transitives[transitive.column][transitive.previous]
                    else:
                        root_transitive = transitive   # SILENT-SHAPE-OK: Lark's own Leo completer; a transitive with no predecessor is its own root
                    new_item = Item(transitive.rule, transitive.ptr, transitive.start)
                    label = (root_transitive.s, root_transitive.start, i)
                    new_item.node = node_cache[label] if label in node_cache else node_cache.setdefault(label, self.SymbolNode(*label))
                    new_item.node.add_path(root_transitive, item.node)
                    if new_item.expect in TERMINALS:
                        to_scan.add(new_item)
                    elif new_item not in column:
                        column.add(new_item)
                        items.append(new_item)
                else:
                    if item.start == i:
                        held_completions[item.rule.origin] = item.node
                        originators = [o for o in columns[item.start] if o.expect is not None and o.expect == item.s]
                    else:
                        by_expect = index.get(item.start)
                        if by_expect is None:
                            by_expect = {}
                            for o in columns[item.start]:
                                if o.expect is not None:
                                    by_expect.setdefault(o.expect, []).append(o)
                            index[item.start] = by_expect
                        originators = by_expect.get(item.s) or ()
                    for originator in originators:
                        new_item = originator.advance()
                        label = (new_item.s, originator.start, i)
                        new_item.node = node_cache[label] if label in node_cache else node_cache.setdefault(label, self.SymbolNode(*label))
                        new_item.node.add_family(new_item.s, new_item.rule, i, originator.node, item.node)
                        if new_item.expect in TERMINALS:
                            to_scan.add(new_item)
                        elif new_item not in column:
                            column.add(new_item)
                            items.append(new_item)
            elif item.expect in NON_TERMINALS:
                new_items = []
                X = item.expect
                for rule in (self.predictions[X] if names is None else _la_keep(self, t, X, names)):
                    rid = id(rule)
                    if rid in predicted:
                        continue
                    predicted.add(rid)
                    new_items.append(Item(rule, 0, i))
                if X in held_completions:
                    new_item = item.advance()
                    label = (new_item.s, item.start, i)
                    new_item.node = node_cache[label] if label in node_cache else node_cache.setdefault(label, self.SymbolNode(*label))
                    new_item.node.add_family(new_item.s, new_item.rule, new_item.start, item.node, held_completions[X])
                    new_items.append(new_item)
                for new_item in new_items:
                    if new_item.expect in TERMINALS:
                        to_scan.add(new_item)
                    elif new_item not in column:
                        column.add(new_item)
                        items.append(new_item)

    def _parse(self, lexer, columns, to_scan, start_symbol=None):
        _la_tables(self)
        terminals = self.lexer_conf.terminals_by_name
        transitives = [{}]

        def scan(i, token, to_scan):
            next_to_scan = self.Set()
            next_set = self.Set()
            columns.append(next_set)
            transitives.append({})
            node_cache = {}
            alts = getattr(token, 'alts', None)
            typed = {}
            for item in self.Set(to_scan):
                if alts is not None:
                    name = item.expect.name
                    if name not in alts:
                        continue
                    tok = typed.get(name)
                    if tok is None:
                        tok = typed[name] = _Token.new_borrow_pos(name, str(token), token)
                    token_node = _TokenNode(tok, terminals.get(name))
                else:
                    if not self.term_matcher(item.expect, token):
                        continue
                    term = terminals.get(token.type) if isinstance(token, _Token) else None
                    token_node = _TokenNode(token, term, priority=0)
                new_item = item.advance()
                label = (new_item.s, new_item.start, i + 1)
                new_item.node = node_cache[label] if label in node_cache else node_cache.setdefault(label, self.SymbolNode(*label))
                new_item.node.add_family(new_item.s, item.rule, new_item.start, item.node, token_node)
                if new_item.expect in self.TERMINALS:
                    next_to_scan.add(new_item)
                else:
                    next_set.add(new_item)
            if not next_set and not next_to_scan:
                expect = {i.expect.name for i in to_scan}
                raise _UnexpectedToken(token, expect, considered_rules=set(to_scan),
                                       state=frozenset(i.s for i in to_scan))
            return next_to_scan, node_cache

        i = 0
        node_cache = {}
        expects = _dry_expects(self, i, to_scan, columns, transitives)
        cur = {"i": 0, "to_scan": to_scan}
        peek_cache = {}

        def peek(name):
            """Words the parser could take right after scanning terminal `name` at the current column.
            Dry: column i is closed in a scratch copy, the advanced items form a scratch column i+1, and
            its expected words are returned. Nothing in the real chart changes."""
            ci = cur["i"]
            key = (ci, name)
            hit = peek_cache.get(key)
            if hit is not None:
                return hit
            closure, term_items = _dry_closure(self, ci, cur["to_scan"], columns, transitives, frozenset((name,)))
            adv = [it.advance() for it in term_items if it.expect.name == name]
            col = {a for a in adv if a.expect not in self.TERMINALS}
            ts = {a for a in adv if a.expect in self.TERMINALS}
            real_col = columns[ci]
            columns[ci] = closure | term_items
            columns.append(col)
            transitives.append({})
            try:
                out = frozenset(t.name for t in _dry_expects(self, ci + 1, ts, columns, transitives))
            finally:
                columns.pop()
                transitives.pop()
                columns[ci] = real_col
            peek_cache[key] = out
            return out

        outer = getattr(_TLS, "peek", None)
        _TLS.peek = peek
        try:
            for token in lexer.lex(expects):
                names = frozenset(getattr(token, "alts", None) or (token.type,))
                self.predict_and_complete_filtered(i, to_scan, columns, transitives, node_cache, names)
                to_scan, node_cache = scan(i, token, to_scan)
                i += 1
                cur["i"] = i
                cur["to_scan"] = to_scan
                expects.clear()
                expects |= _dry_expects(self, i, to_scan, columns, transitives)
            # the last column: the stock step, unfiltered (completions finish the parse)
            self.predict_and_complete_filtered(i, to_scan, columns, transitives, node_cache, None)
        finally:
            _TLS.peek = outer
        assert i == len(columns) - 1
        return to_scan


def _match_word(term, token):
    return term.name == token.type


class _WordCutterFrontend:
    """Stands in front of a Lark parser's own frontend (`parser.parser`). A parse goes to the word-cutter
    first when the layer is on; a text it hands back, or cannot parse, goes to the reference frontend,
    whose answer (a tree, or the coder's syntax error) is the answer. Everything else is the reference
    frontend's. Pickled as the reference alone: the cutter is rebuilt from it in each process."""

    def __init__(self, reference):
        self.reference = reference
        self.on = False
        self._cutter = None

    def __getstate__(self):
        return {"reference": self.reference}

    def __setstate__(self, state):
        self.reference = state["reference"]
        self.on = False
        self._cutter = None

    def __getattr__(self, name):
        if name in ("reference", "on", "_cutter"):
            raise AttributeError(name)
        return getattr(self.reference, name)

    def cutter(self):
        """(parser, lexer) for the word-cutter, built once from the reference parser's own tables."""
        if self._cutter is None:
            from mohio_expect_lexer import ExpectLexer
            ref = self.reference.parser
            lc = _copy.copy(self.reference.lexer_conf)
            lc.lexer_type = ExpectLexer
            p = WordCutterParser.__new__(WordCutterParser)
            p.__dict__.update({k: v for k, v in ref.__dict__.items() if k != "_la"})
            p.lexer_conf = lc
            p.term_matcher = _match_word
            lx = ExpectLexer(lc)
            lx.set_grammar_rules(self.reference.parser_conf.rules)   # the raw-block family, from the grammar
            self._cutter = (p, lx)
        return self._cutter

    def parse_cut(self, text, start=None):
        """The word-cutter alone: its tree, or the exception that would hand the text back."""
        p, lexer = self.cutter()
        chosen = self.reference._verify_start(start)
        return p.parse(_LexerThread.from_text(lexer, text), chosen)

    def parse(self, text, start=None, on_error=None):
        # THE TREE-IDENTITY GATE'S RECORDER. With `MOHIO_EARLEY_RECORD` naming a folder, each text Mohio
        # parses is kept there once (by its hash), so the gate can parse every program a real run parsed
        # with each core and layer afterwards. Off unless set; it changes nothing about the parse.
        # INVISIBLE TO THE CHECK CACHE: a kept verdict is keyed on every variable and file its check
        # touched, so the recorder's own read and its own files are kept out of that key. Without this,
        # a check run with the recorder on saw its record files "appear" and threw every verdict away.
        import mohio_check_cache
        with mohio_check_cache.suspended():
            folder = os.environ.get("MOHIO_EARLEY_RECORD")
            if folder and isinstance(text, str):
                _record(folder, text, self.reference._verify_start(start))
        if self.on and on_error is None and isinstance(text, str):
            try:
                return self.parse_cut(text, start)
            except _UnexpectedInput:   # SILENT-SHAPE-OK: handed back; the reference below answers, tree or error
                _HANDBACKS[0] += 1
        return self.reference.parse(text, start=start, on_error=on_error)


def _frontend(parser):
    fe = getattr(parser, "parser", None)
    if isinstance(fe, _WordCutterFrontend):
        return fe
    fe = _WordCutterFrontend(fe)
    parser.parser = fe
    return fe


def layer_of(parser):
    """The layer one Lark parser runs: `on` (the word-cutter), `off` (the fast core alone) or `stock`."""
    fe = getattr(parser, "parser", None)
    if isinstance(fe, _WordCutterFrontend) and fe.on:
        return "on"
    return "off" if core_of(parser) == "fast" else "stock"


def parse_with_cutter(parser, text, start=None):
    """Parse with the word-cutter alone, nothing handed back: for the gates, which must see a hand-back
    as a hand-back."""
    return _frontend(parser).parse_cut(text, start)


def parse_reference(parser, text, start=None):
    """Parse with the reference (the fast core and Lark's dynamic lexer), whatever the layer."""
    fe = _frontend(parser)
    inner = fe.reference.parser
    was = type(inner)
    inner.__class__ = FastEarleyParser
    try:
        return fe.reference.parse(text, start=start)
    finally:
        inner.__class__ = was


def tree_dump(node):
    """The whole tree as text: rules, tokens, and every position Lark carries."""
    from lark import Tree
    out = []

    def walk(n, depth):
        pad = " " * depth
        if isinstance(n, _Token):
            out.append("%sK %s %r %s %s %s %s %s %s" % (pad, n.type, str(n), n.line, n.column, n.end_line,
                                                       n.end_column, n.start_pos, n.end_pos))
        elif isinstance(n, Tree):
            m = n.meta
            pos = ("-" if getattr(m, "empty", True) else
                   "%s %s %s %s %s %s" % (m.line, m.column, m.end_line, m.end_column, m.start_pos, m.end_pos))
            out.append("%sT %s %s %d" % (pad, n.data, pos, len(n.children)))
            for c in n.children:
                walk(c, depth + 1)
        else:
            out.append("%sV %r" % (pad, n))
    walk(node, 0)
    return "\n".join(out)
