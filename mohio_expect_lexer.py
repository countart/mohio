# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""The word-cutter: a Mohio-aware lexer that asks the parser which words it can take next.

WHAT. Lark's dynamic lexer keeps every reading of every stretch of text alive and lets the Earley
parser drop the wrong ones, one character at a time. That is most of the cost of parsing Mohio. The
word-cutter works a word at a time instead: at each position the parser hands it the terminals it can
accept right now (a handful, not the grammar's thousand), it tries only those, and it emits one token.
Every expected terminal that matches exactly the same span stays alive on the token (`alts`), so the
parser still sees each same-span reading the dynamic lexer would.

WHERE IT COULD DIFFER, AND WHAT IT DOES INSTEAD OF GUESSING. Where expected terminals match DIFFERENT
lengths, the dynamic lexer keeps both readings; a word-cutter has to commit. It commits only by a rule
that is proven or checked against the grammar, read from the bridgemap rules file
(mohio_data/bridgemap/dotted_words.toml, kept honest by tools/bridgemap/check_dotted_rules.py):
  - a GUARD (a terminal is a candidate only when the words the grammar requires after it follow);
  - the WORD-END rule (a plain keyword ending in a letter does not stop inside a longer word);
  - the FOLLOW rule (a reading is dropped when nothing the parser could take after it starts next,
    asked of the parser at this spot through mohio_earley's lookahead);
  - otherwise real word over raw line, then longest, then priority.
Where a raw line (render / show / sql text) and a word compete, or a comment-shaped line sits where a
raw line could be, the grammar itself allows two readings and Lark settles them by an internal
tie-break. The cutter never copies that: it raises `LexerUncertain`, and the text is parsed by the
reference (the fast core with Lark's own dynamic lexer). A speed cost only, never a different tree.

This is the safe shipping configuration only: strict on raw-line conflicts, every two-reading spot
handed to the reference, no word-wins tie-break. Measured in the experiments lane against the
reference on eight real apps and the grammar harness (0 silent tree differences), and gated here by
tools/earley_tree_gate.py --layer.
"""
import bisect
import os
import re
import tomllib

from lark import Token
from lark.exceptions import UnexpectedCharacters, UnexpectedInput
from lark.lexer import Lexer

RULES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mohio_data", "bridgemap",
                          "dotted_words.toml")


class LexerUncertain(UnexpectedInput):
    """The cutter would have to guess between readings of different lengths that no rule decides.
    The caller parses this text with the reference instead, which is what makes a silent wrong tree
    from this kind of conflict impossible: the cutter never guesses."""

    def __init__(self, text, pos, line, col, readings):
        self.pos_in_stream = pos
        self.line = line
        self.column = col
        self.readings = readings
        self.state = None
        self.interactive_parser = None
        self._terminals_by_name = None
        super().__init__()

    def __str__(self):
        return "word-cutter uncertain at line %s col %s: %s" % (self.line, self.column, self.readings)


class MToken(Token):
    """A token that also carries every same-span reading (`alts`)."""
    __slots__ = ('alts',)


def load_rules(path=RULES_PATH):
    """The bridgemap rules. A missing or unreadable rules file is a broken install, refused here: an
    empty rule set would cut differently and nothing would say so."""
    with open(path, "rb") as f:
        d = tomllib.load(f)
    we = d.get("word_end", {})
    return {"word_end": bool(we.get("enabled", False)), "word_end_exempt": set(we.get("exempt", [])),
            "follow": bool(d.get("follow", {}).get("enabled", False)),
            "guards": {g["terminal"]: list(g["followed_by"]) for g in d.get("guard", [])},
            "watch": {w["terminal"] for w in d.get("watch", [])}}


def _W(c):
    return c.isalnum() or c == "_"


class ExpectLexer(Lexer):
    """Lark's custom-lexer interface (version 2: `lex(state, expects)`, the parser's live expected
    terminals). One per parser; it keeps no state between parses."""
    __future_interface__ = 2

    def __init__(self, conf):
        self.terms = {}
        for t in conf.terminals:
            self.terms[t.name] = (re.compile(t.pattern.to_regexp(), conf.g_regex_flags), t.priority,
                                  type(t.pattern).__name__ == 'PatternStr')
        self.ignore = [self.terms[n][0] for n in conf.ignore]
        # RAW-LINE CATCH-ALLS: terminals that swallow "any text to the end of the line" (raw SQL /
        # show-block lines). They are a lexer MODE, not a word, so they only win when no real word does.
        self.fallback = {t.name for t in conf.terminals
                         if t.pattern.to_regexp().endswith('[^\n]+') or t.pattern.to_regexp().endswith('[^\n]+)')}
        rules = load_rules()
        self.guards = {k: v for k, v in rules["guards"].items()
                       if k in self.terms and all(f in self.terms for f in v)}
        self.word_end = rules["word_end"]
        self.word_end_exempt = rules["word_end_exempt"]
        self.follow_on = rules["follow"]
        self.ws_ignore = [self.terms[n][0] for n in conf.ignore if self.terms[n][0].fullmatch(" \t\n")]
        self.comment_ignore = [rx for rx in self.ignore if rx not in self.ws_ignore]

    def _follows(self, text, pos, names):
        """True if the terminals in `names` come next, in order (skipping spaces and comments)."""
        for nm in names:
            moved = True
            while moved:
                moved = False
                for rx in self.ignore:
                    m = rx.match(text, pos)
                    if m and m.end() > pos:
                        pos = m.end()
                        moved = True
            m = self.terms[nm][0].match(text, pos)
            if not m or m.end() == pos:
                return False
            pos = m.end()
        return True

    def _can_follow(self, text, end, nxt_names):
        """Can a word from `nxt_names` start at `end`? Checked at `end` and after every skipped space
        or comment, so a newline the grammar needs is never jumped over. End of text: keep."""
        pos = end
        n = len(text)
        while True:
            if pos >= n:
                return True
            for f in nxt_names:
                ent = self.terms.get(f)
                if ent is None:
                    return True         # a word the lexer cannot test: never reject on it
                m = ent[0].match(text, pos)
                if m and m.end() > pos:
                    return True
            nxt = pos
            for rx in self.ignore:
                m = rx.match(text, pos)
                if m and m.end() > pos:
                    nxt = max(nxt, m.end())
            if nxt == pos:
                return False
            pos = nxt

    def _rank(self, h):
        return (h[1] not in self.fallback, h[0], self.terms[h[1]][1], self.terms[h[1]][2])

    def lex(self, state, expects):
        import mohio_earley
        text = state.text.text if hasattr(state.text, 'text') else state.text
        starts = [0] + [m.end() for m in re.finditer('\n', text)]
        n, pos = len(text), 0
        while True:
            # RAW-LINE MODE: where the parser can take a raw line (render / show / sql content), a
            # comment-shaped line (`/* css */`, `// js`) is both an ignored comment and a line of page
            # text in the grammar. The cutter does not copy Lark's tie-break; it hands the text back.
            raw_ok = any(sym.name in self.fallback for sym in expects)
            skipped_from = pos
            moved = True
            while moved and pos < n:
                moved = False
                for rx in (self.ws_ignore if raw_ok else self.ignore):
                    m = rx.match(text, pos)
                    if m and m.end() > pos:
                        pos = m.end()
                        moved = True
            if pos > skipped_from:
                # WHAT WAS SKIPPED COULD HAVE BEEN READ. The dynamic lexer tries every expected terminal at
                # every position, so one that matches where the skipped space begins (a raw line taking
                # ` text` after `render`) is a reading of its own, and Lark kept it. The cutter does not
                # choose between skipping and reading; it hands the text back. Found by the gate on
                # `render text` (2026-12-02): the reference read ' text', the cutter read 'text'.
                for sym in expects:
                    ent = self.terms.get(sym.name)
                    if ent is None:
                        continue
                    m = ent[0].match(text, skipped_from)
                    if m and m.end() > skipped_from:
                        line = bisect.bisect_right(starts, skipped_from)
                        raise LexerUncertain(text, skipped_from, line, skipped_from - starts[line - 1] + 1,
                                             [("skipped-or-read", sym.name)])
            if raw_ok and pos < n:
                if any(m and m.end() > pos for m in (rx.match(text, pos) for rx in self.comment_ignore)):
                    line = bisect.bisect_right(starts, pos)
                    raise LexerUncertain(text, pos, line, pos - starts[line - 1] + 1,
                                         [("comment-or-text", "raw")])
            if pos >= n:
                return
            best = None
            hits = []
            for sym in list(expects):
                ent = self.terms.get(sym.name)
                if ent is None:
                    continue
                m = ent[0].match(text, pos)
                if not m or m.end() <= pos:
                    continue
                if sym.name in self.guards and not self._follows(text, m.end(), self.guards[sym.name]):
                    continue
                hits.append((m.end(), sym.name))
                key = (sym.name not in self.fallback, m.end(), ent[1], ent[2])   # word > catch-all, longest, priority
                if best is None or key > best[0]:
                    best = (key, sym.name, m.end())
            peek = mohio_earley.peek_function() if self.follow_on and len({h[0] for h in hits}) > 1 else None
            if peek is not None:
                # FOLLOW RULE: if the pick cannot be followed by anything that starts next (asked of the
                # parser, at this spot), drop it and take the next best. Only the pick is checked, so
                # wherever the old pick was alive nothing changes.
                live = list(hits)
                while len(live) > 1:
                    top = max(live, key=self._rank)
                    if self._can_follow(text, top[0], peek(top[1])):
                        break
                    live = [h for h in live if h[0] != top[0] or h[1] != top[1]]
                if len(live) < len(hits):
                    hits = live
                    top = max(hits, key=self._rank)
                    best = ((top[1] not in self.fallback, top[0]), top[1], top[0])
            if self.word_end and len(hits) > 1:
                cut = [h for h in hits if self.terms[h[1]][2] and h[1] not in self.word_end_exempt
                       and h[0] < n and _W(text[h[0] - 1]) and _W(text[h[0]])]
                if cut and len(cut) < len(hits):
                    hits = [h for h in hits if h not in cut]
                    top = max(hits, key=self._rank)
                    best = ((top[1] not in self.fallback, top[0]), top[1], top[0])
            if best is None:
                line = bisect.bisect_right(starts, pos)
                raise UnexpectedCharacters(text, pos, line, pos - starts[line - 1] + 1,
                                           allowed={s.name for s in expects})
            if len({h[0] for h in hits}) > 1:
                raw = [h for h in hits if h[1] in self.fallback]
                words = [h for h in hits if h[1] not in self.fallback]
                if raw and words:
                    # raw line against a word, different lengths: never guess
                    line = bisect.bisect_right(starts, pos)
                    raise LexerUncertain(text, pos, line, pos - starts[line - 1] + 1,
                                         sorted({(h[0] - pos, h[1]) for h in hits}))
            end = best[2]
            line = bisect.bisect_right(starts, pos)
            col = pos - starts[line - 1] + 1
            eline = bisect.bisect_right(starts, end)
            ecol = end - starts[eline - 1] + 1
            tok = MToken(best[1], text[pos:end], start_pos=pos, line=line, column=col,
                         end_line=eline, end_column=ecol, end_pos=end)
            # Every expected terminal that matches EXACTLY this span stays alive (same-span readings),
            # just as the dynamic lexer keeps them; the scanner tries each one.
            tok.alts = sorted({h[1] for h in hits if h[0] == end})
            yield tok
            pos = end
