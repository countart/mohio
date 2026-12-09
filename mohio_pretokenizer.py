# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""
mohio_pretokenizer.py -- Pre-tokenizer for Mohio source code

Runs between symbol table extraction and Lark parsing.
Marks user variable dotted accesses so Earley never branches on them.

Performance impact:
    Before: O(n) parse time per dotted expression (linear but slow)
    After:  O(1) per marked dotted expression (constant, no branching)
    
    100 dotted expressions: 5.4s -> ~0.2s
    Zork (200 dotted expressions): ~10s -> ~0.5s
"""

import re
from typing import Optional, Set

# Marker prefix -- chosen to be invalid Mohio syntax so no collision
USERVAR_MARKER = "__USERVAR__"

# Pattern: word followed by dot followed by word (and optionally more)
# Captures: group(1) = left side, group(2) = rest
_DOTTED_PATTERN = re.compile(
    # A segment is a word OR a bare number, so `colors.position.2` / `colors.pos.2` keep the
    # numeric index instead of dropping it (which made numeric position a silent no-op on plain
    # lists). Word segments still start with a letter/underscore; number segments are all digits.
    # The root may begin with a capital: a handler's request data is read by the shape's name exactly
    # as declared (RULED by Ron 2026-10-10), so `Msg.text` must be marked the way `msg.text` was, or
    # the type word `text` breaks the parse. Only a declared user name is ever marked, and never one
    # that follows a dot: `Order` in `sh.Order.qty` is the middle of a chain, not its root.
    r'(?<!["\'\w.])([A-Za-z_][a-zA-Z0-9_]*)((?:\.(?:[a-zA-Z_][a-zA-Z0-9_]*|[0-9]+))+)'
)

# Runtime variable shapes -- always field access even if not explicitly declared
_RUNTIME_SHAPES = {
    'session', 'request', 'response', 'member', 'user',
    'item', 'room', 'player', 'transaction', 'record',
    'result', 'data', 'event', 'ctx', 'config',
}


# A DOTTED KEYWORD IS NEVER A USER VARIABLE (found 2026-11-27). The symbol table reads a word that
# opens a line as a name being set, so the `as r` capture line of a miohttp block registered `as`, and
# `rec as.json` anywhere in that file was then marked `rec __USERVAR__as.json`: the cast read as a
# field of a variable named `as`. Measured through `mio check`: the line after it failed with "No
# terminal matches 's'", and with a declared shape around it `mio run` reported the variable the cast
# assigned as undeclared. The same held for every dotted keyword whose first word can open a line
# (`match.any` after `match id to 1`, `on.failure`, `is.empty`, `show.<x>`). A dotted keyword the
# grammar spells (`as.json`, `match.any`, `order.by`) is left for the grammar, so a missed mark costs
# speed and never the tree; a real field of a real variable (`order.total`) is still marked.
_GRAMMAR_DOTTED = None


def _grammar_dotted_words():
    """Every `word.word` literal the grammar spells, as (head, member) pairs, read once."""
    global _GRAMMAR_DOTTED
    if _GRAMMAR_DOTTED is None:
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(here, 'mohio_data', 'mohio.lark')
        if not os.path.exists(path):
            path = os.path.join(here, 'mohio.lark')
        with open(path, encoding='utf-8') as fh:
            grammar = fh.read()
        _GRAMMAR_DOTTED = frozenset((h.lower(), m.lower()) for h, m in
                                    re.findall(r'"([A-Za-z][A-Za-z_]*)\.([A-Za-z][A-Za-z_0-9]*)"', grammar))
    return _GRAMMAR_DOTTED


_GRAMMAR_DOTTED_PATTERNS = None


def _grammar_dotted_patterns():
    """Every terminal the grammar spells as a REGEX that opens with `word.` (`AS_STRING: /as\\.text\\b/`,
    `/as\\.(?:boolean|bool)\\b/`, `/as\\.[a-zA-Z_]...`), compiled, read once. The literal reading above
    saw only quoted words, so `as.int` and `as.json` were left for the grammar while `as.text`, `as.bool`,
    `as.dec` and `as.usd` were still marked as a field of a variable named `as` (found 2026-12-07: after a
    miohttp block's `as sent`, `note (amount as.text)` failed with "No terminal matches '_'")."""
    global _GRAMMAR_DOTTED_PATTERNS
    if _GRAMMAR_DOTTED_PATTERNS is None:
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(here, 'mohio_data', 'mohio.lark')
        if not os.path.exists(path):
            path = os.path.join(here, 'mohio.lark')
        with open(path, encoding='utf-8') as fh:
            grammar = fh.read()
        found = []
        for pat in re.findall(r'^[A-Z_][A-Z0-9_]*(?:\.\d+)?\s*:\s*/(.+?)/[a-z]*\s*(?://.*)?$', grammar, re.M):
            # ONLY the `as.` family: the casts and formats. Other patterned heads (`result.`, `db.`, `sh.`,
            # `env.`) name things a program reads as variables, and how those are marked is unchanged.
            if pat.startswith('as\\.'):
                try:
                    found.append(re.compile(pat))
                except re.error:  # SILENT-OK: a pattern Python cannot compile is no evidence either way; the literal check still runs
                    continue
        _GRAMMAR_DOTTED_PATTERNS = tuple(found)
    return _GRAMMAR_DOTTED_PATTERNS


def _is_grammar_dotted(left: str, rest: str) -> bool:
    """True when `left` + its first `.member` is a dotted keyword of the grammar, spelled as a quoted word
    or as a pattern."""
    member = rest[1:].split('.', 1)[0].lower()
    if (left, member) in _grammar_dotted_words():
        return True
    word = left + '.' + member
    return any(p.match(word) and p.match(word).end() == len(word) for p in _grammar_dotted_patterns())


def pretokenize(source: str, user_symbols: Set[str],
                builtin_names: Set[str]) -> str:
    """
    Mark user variable dotted accesses in source before Lark parses it.
    
    "session.id"     -> "__USERVAR__session.id"     (user var)
    "miocookie.set"  -> "miocookie.set"              (builtin, unchanged)
    "player.score"   -> "__USERVAR__player.score"    (user var)
    "ai.decide"      -> "ai.decide"                  (builtin, unchanged)
    
    Lark sees USERVAR_DOTTED terminal for user vars -- no branching.
    Built-in terminals match as before -- no change.
    """
    all_user = {s.lower() for s in user_symbols} | _RUNTIME_SHAPES
    all_builtins = {b.lower() for b in builtin_names}
    
    # Remove comments before processing (don't mark inside comments)
    lines = []
    for line in source.split('\n'):
        comment_pos = line.find('/' + '/')
        if comment_pos >= 0:
            code_part = line[:comment_pos]
            comment_part = line[comment_pos:]
            lines.append(_mark_line(code_part, all_user, all_builtins) + comment_part)
        else:
            lines.append(_mark_line(line, all_user, all_builtins))
    
    return '\n'.join(lines)


def _mark_line(line: str, all_user: Set[str], all_builtins: Set[str]) -> str:
    """Mark user variable dotted accesses in a single line."""
    # Determine if this line starts with a dotted name (LHS position)
    # LHS dotted names (field assignments in upsert/save/update) must NOT be marked
    # Only RHS dotted names (values) should be marked
    stripped = line.lstrip()
    first_token_match = _DOTTED_PATTERN.match(stripped)
    lhs_end = 0
    if first_token_match:
        # This dotted name is at line start -- it's an LHS field name
        # Don't mark it. Record where it ends so we don't re-process it.
        lhs_end = len(line) - len(stripped) + first_token_match.end()
    
    result = []
    i = 0
    in_string = False
    string_char = None
    
    while i < len(line):
        char = line[i]
        
        # Skip LHS dotted name -- copy verbatim
        if i < lhs_end:
            result.append(char)
            i += 1
            continue
        
        # Track string boundaries
        if not in_string and char in ('"', "'"):
            in_string = True
            string_char = char
            result.append(char)
            i += 1
            continue
        
        if in_string:
            if char == string_char:
                in_string = False
            result.append(char)
            i += 1
            continue
        
        # Check for dotted expression starting here (RHS position)
        m = _DOTTED_PATTERN.match(line, i)
        if m:
            left = m.group(1).lower()
            rest = m.group(2)
            
            if left in all_user and left not in all_builtins and not _is_grammar_dotted(left, rest):
                # User variable in RHS position -- mark it
                result.append(USERVAR_MARKER + m.group(1) + rest)
                i = m.end()
                continue
        
        result.append(char)
        i += 1
    
    return ''.join(result)


def unmark(token_value: str) -> str:
    """Remove USERVAR_MARKER prefix from a token value."""
    if token_value.startswith(USERVAR_MARKER):
        return token_value[len(USERVAR_MARKER):]
    return token_value


def unmark_text(text: str) -> str:
    """Strip EVERY marker occurrence from a run of raw text. For captured block bodies.

    `unmark` strips a LEADING marker, which is right for a single token. A raw block body is not
    a token: `render` and `sql` capture whole lines verbatim (`raw_show_line` / `raw_sql_line`
    are `/[^
]+/`), and the marker sits in the MIDDLE of them, so `unmark` slides straight past
    it. That is how `<h1>Thanks, {{ __USERVAR__contact.name }}</h1>` reached the interpolator and
    made `examples/contact.mho` -- a copyable reference example -- answer a real POST with
    "unknown variable '__USERVAR__contact'".

    It lives HERE, beside `unmark` and `unmark_dotted`, rather than as a `.replace()` at each
    capture site, because the marker is this module's invention and knowledge of its spelling
    should not spread. Two call sites already need it; a third stripper written by hand at the
    next one is how a mechanism becomes a habit.

    The pretokenizer is LINE-BASED and block-unaware -- it skips comments and quoted strings and
    nothing else -- so it cannot tell a markup line from a code line and cannot stop marking at
    the source. Undoing it at capture is the available fix. The real repair is a resolution layer
    that decodes a name once instead of every consumer stripping a prefix, which is spine-era
    work and deliberately not attempted here.
    """
    return text.replace(USERVAR_MARKER, '') if text else text


def unmark_dotted(token_value: str):
    """
    Convert a marked token back to (left, right) parts.
    "__USERVAR__session.id" -> ("session", ["id"])
    """
    clean = unmark(token_value)
    parts = clean.split('.')
    return parts[0], parts[1:]
