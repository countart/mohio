# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""
mohio_transformer.py
Mohio Language -- Parse Tree -> AST Transformer
Version: 0.1.0 | April 2026 | Particular LLC

Walks the Lark parse tree produced by mohio.lark and emits
AST nodes defined in mohio_ast.py.

Three things happen here that can't happen in the grammar:
  1. Closer validation -- strict, Option A. blockname: done must
     match the block it closes. Mismatch = MohioCloserError.
  2. Zone ordering -- Declarations / Logic / Output. Validated
     at the program level. Violation = MohioZoneError.
  3. Type coercion -- lexer tokens become Python values.
     "0.85" -> float, "true" -> True, NUMBER -> int or float.
"""

from __future__ import annotations


# ============================================================================
# RULE CHANGES REQUIRE RONNIE'S APPROVAL. NO EXCEPTIONS.
#
# Enforcement rules and grammar are the language. A wrong rule does not fail
# loud - it BECOMES the truth and everything drifts to match it.
#
# Before you add, change, or retire a rule you must CITE a source: Ronnie's
# explicit ruling, a design decision found via conversation_search, or a working
# .mho in the repo that you RAN. If you cannot cite one, you are writing from
# memory. Stop, say "unverified", and ask Ronnie.
#
# Go through the door: mohio_enforce.enforce(). See TESTING.md and DRIFT.md.
# ============================================================================

# ================================================================================
#   DO NOT CALL THIS FILE DIRECTLY. GO THROUGH THE DOOR: mohio_enforce.enforce()
# ================================================================================
#   This file is transform()
#   LAYER 2 of 3 -- BUILDING THE AST.
#
#   Rules that can only be seen while assembling a construct (a closer that names a result).
#
#   Mohio enforces rules in THREE layers. They cannot be merged -- each needs data the others
#   do not have. But there is exactly ONE DOOR into them:
#
#       from mohio_enforce import enforce
#       ctx, program = enforce(tree, source=src)     # runs ALL THREE, returns every error
#
#   WHY THIS EXISTS: `mio check` ran all three layers. The GATE ran only validate(). So the gate
#   -- the thing we treat as sacred -- was blind to 25 transformer guards and 7 scanners. Real
#   bugs lived in main for months (two `list` fields in one shape; `get ... from cache.settings`;
#   a gate test asserting a RETIRED ai.connect form). The first run through the single door found
#   all three. That was not a bug in any layer. It was a bug in having three front doors.
#
#   IF YOU ARE WRITING A TEST (unit, regression, gate, or in another chat):
#       Call enforce(), or shell out to `mio check`. Never import a single layer and call it --
#       you will be testing a third of the compiler and believing it is the whole thing.
#
#   IF YOU ARE ADDING A RULE:
#       Put it in the layer that has the data you need (see the three above), then make sure a
#       test drives it through enforce(). A rule only one layer knows about is a rule that drifts.
# ================================================================================

import sys
import copy as _copy
from lark import Transformer, Token, Tree, v_args
from lark.exceptions import VisitError

from mohio_ast import (
    Program, Node,
    ApplangBlock,
    MatchBlock, MatchAnyBlock, NoMatchBlock,
    ViewCallStmt, RespondAsStmt, TitleDecl, DescribeDecl, ImageDecl,
    DebugDecl, DebugLogStmt, DebugCheckpoint,
    # Declarations
    SectorDecl, FrameworkDecl, ConnectDecl, ShapeDecl, ShapeField, ShapeFieldModifier,
    TaskDecl, TaskParam, HoldDecl, LockDecl, ReleaseStmt, VarStateStmt, ComplianceDecl, SecurityDecl,
    JourneyDecl, JourneyMeta, SagaDecl, StepBlock, MioconnectDecl, IncludeDecl, RequireRoleDecl, GrantRoleDecl,
    RateLimitDecl, TimespanDecl, TimespanAnchor,
    # Closers
    Closer, PurposeBlock,
    # Routing blocks
    ListenBlock, NewBlock, RequestBlock, ChangeBlock,
    ConnectionBlock, WhileActiveBlock, OnOpen, OnClose,
    # Flow control
    OrIfClause, OtherwiseClause,
    CheckBlock, CheckWhen,
    EachBlock, RepeatBlock, WhileBlock, SectionBlock,
    # Data operations
    RetrieveBlock, FindBlock, SaveBlock, UpdateBlock, UpdateWhereEmpty, RemoveBlock,
    UpdateGuard, UpdateDecrease, UpdateWhereOther, WhenNothingChanged,
    FieldValue, MatchClause, WhereClause, AndClause, ReturnClause,
    OrderClause, LimitClause, CacheClause,
    # Result handlers
    OnFailure, OnSuccess, OnError,
    # AI
    AiDecideBlock, AiDecideInvoke, ConfidenceCheck, UsingChain, WeighClause,
    AiRankBlock, RankOption,
    NotConfidentBlock, AiAuditStmt, AiExplainStmt, AiExplainBlock,
    AiCreateStmt, AiOverrideStmt, RunBlock,
    # Try/catch
    TryBlock, CatchClause, AlwaysClause,
    TransactionBlock,
    # Actions
    GiveBackStmt, JumpToStmt, HaltStmt, StopStmt, SkipStmt,
    ShowStmt, RaiseStmt, SendStmt, BroadcastStmt, StreamStmt,
    NotifyStmt, ServiceCallStmt,
    # Assignment
    Assignment,
    # Conditions
    Condition, NotCondition, AndCondition, OrCondition, DotStateCheck,
    # Values
    Literal, DottedName, EnvRef, SecretRef, DbRef, ShRef,
    FuncCall, MathExpr, TemplateString, ListLiteral, MapLiteral,
    # Time
    TimeExpr, DatetimeExpr, DurationExpr, SinceExpr,
    # Design literals (v3.8) -- for mioimage and ai.generate. NEVER IMPORTED, so even
    # though the grammar defines color_lit/percent_lit/dimension_lit and the interpreter
    # has evaluators, nothing could build the nodes and every literal resolved to None.
    ColorLit, PercentLit, DimensionLit,
    # uuid() -- NEVER IMPORTED, which is precisely why nothing could ever build one and
    # `uuid()` silently fell through to TimeExpr and returned the current timestamp.
    UuidCall,
)


# --------------------------------------------------------------
# ERRORS
# --------------------------------------------------------------

class MohioError(Exception):
    """Base for all Mohio compile-time errors."""
    pass


class MohioCloserError(MohioError):
    """Raised when a named closer doesn't match its opening block."""

    def __init__(self, expected: str, found: str, open_line: int, close_line: int):
        self.expected = expected
        self.found = found
        self.open_line = open_line
        self.close_line = close_line

    def __str__(self):
        return (
            f"\nLine {self.close_line} -- closer mismatch.\n"
            f"Expected: {self.expected}: done\n"
            f"Found:     {self.found}: done\n"
            f"\nThe {self.expected} block opened on line {self.open_line} is not closed.\n"
            f"Add '{self.expected}: done' before '{self.found}: done'."
        )


class MohioZoneError(MohioError):
    """Raised when a statement appears in the wrong zone."""

    def __init__(self, stmt_type: str, found_zone: str, expected_zone: str, line: int):
        self.stmt_type = stmt_type
        self.found_zone = found_zone
        self.expected_zone = expected_zone
        self.line = line

    def __str__(self):
        return (
            f"\nLine {self.line} -- zone ordering violation.\n"
            f"'{self.stmt_type}' is a {self.expected_zone} statement.\n"
            f"Found in {self.found_zone} zone.\n"
            f"\nMohio files are structured: Declarations / Logic / Output.\n"
            f"Move this statement to the {self.expected_zone} zone."
        )


class MohioCompileError(MohioError):
    """General compile-time error."""

    def __init__(self, message: str, line: int = 0, code: str = ""):
        self.message = message
        self.line = line
        self.code = code
        # Matches CompileError's own default (mohio_transformer.py) -- a caller sets this
        # afterward (`err.hint = "..."`) when it has one; without this default, a caller that
        # does not (confirmed live: mio.py's _scan_incomplete_warn) crashes _print_compile_error
        # with an AttributeError the moment the error is ever printed, turning an advisory scan
        # crash into an unrelated, worse crash.
        self.hint = ""

    def __str__(self):
        prefix = f"\nLine {self.line} -- " if self.line else "\n"
        return f"{prefix}{self.message}"


# --------------------------------------------------------------
# CLOSER STACK
# Tracks open named blocks and validates closer names match.
# --------------------------------------------------------------

class CloserStack:
    """
    Tracks open named blocks and validates that closer names match.

    Usage:
        stack.push("ai.decide", line=18)
        ...
        stack.pop("retrieve", close_line=24)  # raises MohioCloserError

    Blocks that use optional closers (if, each, repeat, while, check)
    are NOT pushed -- they dedent-close, not name-close.
    """

    OPTIONAL_CLOSER_BLOCKS = {
        'each_block', 'repeat_block', 'while_block',
        'check_block', 'or_if_clause', 'otherwise_clause', 'when_clause',
    }

    def __init__(self):
        self._stack: list[tuple[str, int]] = []  # (block_name, open_line)

    def push(self, block_name: str, line: int = 0):
        self._stack.append((block_name, line))

    def pop(self, closer_name: str, close_line: int = 0) -> str:
        """
        Validate closer_name matches the top of the stack.
        Returns the block_name on success.
        Raises MohioCloserError on mismatch.
        Raises MohioCompileError if stack is empty.
        """
        if not self._stack:
            # Bare 'done' with empty stack -- tolerate (forgiving parser)
            if closer_name is None:
                return None
            raise MohioCompileError(
                f"'{closer_name}: done' found but no open block to close.",
                line=close_line
            )

        expected_name, open_line = self._stack[-1]

        if closer_name is None:
            # Bare 'done' -- pop whatever is on top
            self._stack.pop()
            return expected_name

        if closer_name != expected_name:
            raise MohioCloserError(
                expected=expected_name,
                found=closer_name,
                open_line=open_line,
                close_line=close_line,
            )

        self._stack.pop()
        return expected_name

    def is_empty(self) -> bool:
        return len(self._stack) == 0

    def peek(self) -> tuple[str, int] | None:
        return self._stack[-1] if self._stack else None


# --------------------------------------------------------------
# HELPERS
# --------------------------------------------------------------

def _timespan_bound_text(v):
    """A timespan bound as the developer wrote it, for a message: a bare date, or a value's own text."""
    if getattr(v, 'date', None):
        return str(v.date) + ('T' + str(v.time) if getattr(v, 'time', None) else '')
    if getattr(v, 'parts', None):                    # a bare date here arrives as a dotted name
        return '.'.join(str(p) for p in v.parts)
    if hasattr(v, 'value'):
        return str(v.value)
    return _token_str(v) if isinstance(v, Token) else str(v)


def _timespan_bound_order_key(v, end):
    """A literal timespan bound as text that sorts in time order, or None when it is known only at run (`now`,
    `today`). A date-only LOW bound is its first moment and a date-only HIGH bound its last, so one day written
    twice (`between 2026-01-31 and 2026-01-31`) is in order. Times are fixed width (`09:00`, `09:00:30`)."""
    date = getattr(v, 'date', None)
    if not date:
        return None
    time = getattr(v, 'time', None)
    return f"{date}T{time or ('00:00' if end == 'low' else '99:99')}"


# Timespan body words the grammar accepts and nothing runs yet (T1-TIMESPAN-BODY-WORDS-NOT-BUILT): the word,
# and what a developer writing it expected, for the refusal.
_TIMESPAN_WORDS_NOT_BUILT = {
    'timezone': "a zone of the timespan's own",
    'precision': 'a grain to round the window to',
    'every': 'a repeat on chosen days',
    'exclude': 'the days it names to leave out',
}


def _line(tree_or_token) -> int:
    """Extract line number from a Lark tree or token, return 0 if unavailable."""
    if isinstance(tree_or_token, Token):
        return tree_or_token.line or 0
    if hasattr(tree_or_token, 'meta') and hasattr(tree_or_token.meta, 'line'):
        return tree_or_token.meta.line or 0
    return 0


def _refuse_duplicate_headers(owner, entries, example):
    """ONE HEADER, ONE LINE. `entries` is (header name, the line as written, line number) for every
    header an outbound call declares. Different headers all go on the request; the same header
    twice (names compared without case, every `auth` form being Authorization) has no right answer,
    and the last line used to win without a word: a bearer beside an Idempotency-Key reached the
    provider as an unauthorized request while `mio check` passed. It refuses here, at transform, so
    `mio check` and `mio run` both say so before anything is sent."""
    seen = {}
    for hname, written, line in entries:
        key = str(hname).strip().lower()
        if key in seen:
            first_name, first_written, first_line = seen[key]
            raise MohioCompileError(
                f"Line {line or '?'}: {owner} declares the `{first_name}` header twice, on line "
                f"{first_line or '?'} (`{first_written}`) and line {line or '?'} (`{written}`). A request "
                f"carries one value per header, so one of these would be dropped without a word, and a "
                f"dropped credential reaches the provider as an unauthorized request. Keep the line the "
                f"provider expects and remove the other; different headers sit side by side:\n"
                f"        {example}",
                line=line or 0)
        seen[key] = (hname, written, line)


class _AiOpt(tuple):
    """An AI block option, ('ai_opt', KEY, value), that also knows the line it was written on, so a
    repeated option can be refused by line. Still a 3-tuple everywhere it is read."""
    line = 0


def _ai_opt(children, key, val):
    opt = _AiOpt(('ai_opt', key, val))
    for c in children or []:
        ln = _line(c) if isinstance(c, Token) else (getattr(c, 'line', 0) or 0)
        if ln:
            opt.line = ln
            break
    return opt


def _refuse_repeated_line(owner, entries):
    """ONE VALUE, ONE LINE. `entries` is (what the line sets, line number) for each line of a
    declaration that holds one value: a connector's address, timeout, retry, an operation of one
    name, on.failure, on.success; an operation's path, method, timeout, sends, returns. Written twice,
    one of them used to win without a word (a second address sent the payment elsewhere, a second
    operation of one name made the first unreachable, a second on.failure never ran)."""
    first_at = {}
    for what, line in entries:
        if what in first_at:
            raise MohioCompileError(
                f"Line {line or '?'}: {owner} writes `{what}` twice, on line {first_at[what] or '?'} and "
                f"line {line or '?'}. It holds one `{what}`, so one of these lines would win and the "
                f"other would be ignored without a word. Keep the line you mean and remove the other.",
                line=line or 0)
        first_at[what] = line


_ONE_VALUE_MODIFIERS = ('default', 'range', 'format', 'label', 'threshold', 'min', 'max')

_LABEL_NOT_BUILT = ('sector:',)


def _journey_line_label(children, written, line):
    """The trailing label on a journey (or sector) line: True for `[important]` where it has a job,
    False for none. `[important]` (RULED by Ron 2026-10-22) makes the journey's value win over a page's
    own for that line: on `timezone`, and on the four classification lines as a FLOOR, a page below it
    refused when the page is checked with its journeys (mio.py, on the shared _CLASS_RANK). It is not
    built for `sector:`, a different axis from the class order, so it refuses there. Any other label
    refuses: only `[important]` has a job in that slot."""
    tag = next((c for c in children if isinstance(c, Token) and c.type == 'TAG_REF'), None)
    if tag is None:
        return False
    label = str(tag).strip()[1:-1].strip()
    where = line or _line(tag) or '?'  # SILENT-SHAPE-OK: the line a refusal names when none is known; the refusal is raised either way
    if label.lower() != 'important':
        raise MohioCompileError(
            f"Line {where}: `{tag}` cannot trail `{written}`. The only label a journey line takes is "
            f"`[important]`, the journey-override marker (`timezone \"Asia/Tokyo\" [important]` makes "
            f"the journey's zone win over a page's own). Remove `{tag}`; to protect a field, tag the "
            f"field in its shape.", line=_line(tag) or 0)
    if written in _LABEL_NOT_BUILT:
        raise MohioCompileError(
            f"Line {where}: `[important]` cannot trail `{written}`. It trails `timezone` and the four "
            f"page classes (public:, unlisted:, hidden:, authorize:), where it makes the journey's value "
            f"win over a page's own; it is not built for `{written}`, whose own rule already holds (a "
            f"nearer journey may only add levels to the sector). Remove `[important]`; the line "
            f"applies as written.", line=_line(tag) or 0)
    return True


def _whole_number(tok, phrase: str, example: str) -> int:
    """A NUMBER token in a place that counts whole things (characters, rows, pages, retries,
    tokens, seconds). The grammar's NUMBER admits a fraction, and `int()` of one raised a bare
    Python error out of the transform with no line and no fix; where the call sat in a
    try/except it was worse, and a fallback number took its place with nothing said."""
    text = str(tok)
    try:
        return int(text)
    except ValueError:
        raise MohioCompileError(
            f"`{phrase} {text}` needs a whole number, and {text} is not one. Nothing is rounded "
            f"for you, because rounding would change what the line asks for. Write a whole "
            f"number, as in `{example}`.",
            line=_line(tok))


_SECONDS_PER_UNIT = {
    'millisecond': 0.001, 'milliseconds': 0.001, 'ms': 0.001,
    'second': 1, 'seconds': 1, 'minute': 60, 'minutes': 60, 'hour': 3600, 'hours': 3600,
}


def _miohttp_timeout_seconds(toks, vals):
    """`timeout N <unit>` on a miohttp call, in seconds. The unit was dropped, so `timeout 2
    minutes` waited two seconds; and a number that did not convert became 30 with nothing said."""
    num = toks[1] if len(toks) > 1 else None
    if num is None:
        return 30
    unit_tree = next((v for v in vals if _is_tree(v, 'time_unit')), None)
    unit = (str(unit_tree.children[0]).lower()
            if unit_tree is not None and unit_tree.children else 'seconds')
    if unit not in _SECONDS_PER_UNIT:
        raise MohioCompileError(
            f"`timeout {num} {unit}` is longer than any outbound call should wait. Write the "
            f"timeout in milliseconds, seconds, minutes or hours, as in `timeout 10 seconds`.",
            line=_line(num))
    from decimal import Decimal, InvalidOperation
    try:
        amount = Decimal(str(num))
    except InvalidOperation:  # SILENT-OK: refused as a teaching compile error just below
        amount = None
    if amount is None or amount <= 0:
        raise MohioCompileError(
            f"`timeout {num} {unit}` needs a number above zero. Write one, as in "
            f"`timeout 10 seconds`.", line=_line(num))
    seconds = float(amount) * _SECONDS_PER_UNIT[unit]
    return int(seconds) if seconds == int(seconds) else seconds


def _unquote(s: str) -> str:
    """Strip surrounding double quotes from a STRING token's text."""
    s = str(s)
    return s[1:-1] if len(s) >= 2 and s[0] == s[-1] == '"' else s


def _seltext(tok) -> str:
    """Selector text from a SELECTOR (bare #id) or STRING (quoted) token."""
    return str(tok) if getattr(tok, 'type', '') == 'SELECTOR' else _unquote(str(tok))


def _duration_ms(dur) -> int:
    """Convert a DurationExpr to milliseconds, for the three constructs that run in a browser:
    `on.pause`, `after`, and `on.idle`.

    A UNIT THIS TABLE DOES NOT KNOW USED TO BECOME SECONDS, SILENTLY. The grammar accepts day,
    week, month and year as time units, and this table stopped at hours, so `after 2 days`
    compiled to a two SECOND timer and `on.idle 1 day` to a one second one: a plausible number,
    no error, off by a factor of 86400. Found 2026-09-10 while building `on.idle`, whose own
    test asked for `1 day` and got 1000.

    Every unit the grammar accepts is now in the table, including months and years.

    A MONTH AND A YEAR ARE APPROXIMATE HERE, ON PURPOSE. This asks HOW LONG TO WAIT, which is
    not the same question as what date it will be in two months. A timer wants a length, and
    the ordinary length of a month is 30 days and of a year 365, which is what every other
    duration API means by them. Calendar arithmetic, where the difference between March 31 and
    "one month later" actually matters, is a different construct and does not come through here.

    An earlier pass made those two REFUSE rather than approximate. That was wrong: `after 2
    months` is a perfectly reasonable thing to write, and refusing a reasonable input is its own
    bug, traded for the one being fixed. Corrected 2026-09-10.

    The unknown-unit refusal below is what stays, and it is the actual fix: the grammar and this
    table can drift apart again the moment a unit is added to one and not the other, and a
    silent fall-through to seconds is how that drift stayed invisible for as long as it did.
    """
    _DAY = 86400000
    _mult = {'millisecond': 1, 'milliseconds': 1, 'ms': 1,
             'second': 1000, 'seconds': 1000, 'minute': 60000, 'minutes': 60000,
             'hour': 3600000, 'hours': 3600000,
             'day': _DAY, 'days': _DAY,
             'week': 7 * _DAY, 'weeks': 7 * _DAY,
             'month': 30 * _DAY, 'months': 30 * _DAY,     # a timer's month: 30 days
             'year': 365 * _DAY, 'years': 365 * _DAY}     # a timer's year: 365 days
    if dur is None or getattr(dur, 'count', None) is None:
        return 0
    unit = (dur.unit or '').strip().lower()
    if not unit:
        return int(float(dur.count) * 1000)      # no unit written at all: seconds, as documented
    if unit not in _mult:
        raise MohioCompileError(
            f"'{dur.count} {unit}' is not a length of time this knows how to wait.\n"
            f"The lengths it understands are milliseconds, seconds, minutes, hours, days, "
            f"weeks, months and years.\n"
            f"If '{unit}' is meant to be one of them, it needs adding here as well as to the "
            f"grammar: a unit known to only one of the two used to be read as seconds, which "
            f"made a wait of two days a wait of two seconds with nothing said about it.")
    return int(float(dur.count) * _mult[unit])


def _token_str(t) -> str:
    """Safely get string value of a token or tree."""
    if isinstance(t, Token):
        return str(t)
    if isinstance(t, Tree):
        # For single-child trees like type_name, value_expr -- return the child
        if len(t.children) == 1:
            return _token_str(t.children[0])
    return str(t)


def _is_tree(node, rule_name: str) -> bool:
    return isinstance(node, Tree) and node.data == rule_name


def _is_token(node, token_type: str) -> bool:
    return isinstance(node, Token) and node.type == token_type


def _filter_trees(children, rule_name: str) -> list:
    return [c for c in children if _is_tree(c, rule_name)]


def _filter_type(children, cls) -> list:
    return [c for c in children if isinstance(c, cls)]


def _first_tree(children, rule_name: str):
    for c in children:
        if _is_tree(c, rule_name):
            return c
    return None


def _write_alias(children):
    """The `as NAME` capture on a write block (update / upsert / remove), or None.

    The bare AS token comes only from the block's own optional `(AS NAME)?`: field values and
    match clauses are already transformed to nodes by now, and a dotted cast (`as.int`) is a
    different token, so the first bare AS token here is the capture and the next NAME is its name.
    """
    for i, c in enumerate(children):
        if isinstance(c, Token) and c.type == 'AS':
            return next((str(c2) for c2 in children[i + 1:]
                         if isinstance(c2, Token) and c2.type == 'NAME'), None)
    return None



def _mohio_unescape(s):
    """Decode the supported escape sequences in a string literal body.
    Targeted (not codecs.unicode_escape) so UTF-8 in strings is never corrupted."""
    out = []; i = 0; n = len(s)
    _map = {'n': '\n', 't': '\t', 'r': '\r', '"': '"', '\\': '\\', '/': '/', '0': '\0'}
    while i < n:
        c = s[i]
        if c == '\\' and i + 1 < n:
            nxt = s[i + 1]
            if nxt in _map:
                out.append(_map[nxt]); i += 2; continue
            if nxt == 'u' and i + 6 <= n and all(h in '0123456789abcdefABCDEF' for h in s[i + 2:i + 6]):
                out.append(chr(int(s[i + 2:i + 6], 16))); i += 6; continue
            out.append(c); out.append(nxt); i += 2; continue   # unknown escape: keep literal
        out.append(c); i += 1
    return ''.join(out)


def _mohio_decode_string(raw):
    """Strip the surrounding double quotes from a STRING token and decode escapes."""
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        inner = raw[1:-1]
    else:
        inner = raw.strip('"')
    return _mohio_unescape(inner)


def _coerce_number(token_str: str):
    """'0.85' -> Decimal('0.85')  |  '10' -> 10

    EVERY NUMBER IS BORN EXACT (RULED by Ron, 2026-10-05). A decimal literal becomes the exact
    Decimal of the digits written, never a binary float, so 0.1 + 0.2 is 0.3 and a 29-digit
    literal keeps every digit. An integer stays an int."""
    from decimal import Decimal, InvalidOperation
    try:
        if '.' in token_str:
            return Decimal(token_str)
        return int(token_str)
    except (ValueError, InvalidOperation):
        return token_str


import re as _re_codes
_LEADING_ZERO_CODE = _re_codes.compile(r'^-?0\d+$')   # 001, 007, 0042 (no decimal point)

def _number_or_code(token_str: str):
    """Decide how a NUMBER literal in value position should be typed.

    A leading-zero integer (001, 007, 0042) is a zero-padded *code*: keep it as a
    string so the zeros survive for storage, display, and equality matching.
    Numeric comparisons (above/below/between) coerce it back to a number, and
    `as int` converts it explicitly when a real number is wanted. Plain numbers
    (5, 10, 0, 0.5, 0.85) stay numeric — a decimal point means it's not a code.

    Returns (value, literal_type).
    """
    s = str(token_str)
    if _LEADING_ZERO_CODE.match(s):
        return (s, 'string')          # preserve leading zeros as a code
    return (_coerce_number(s), 'number')


# --------------------------------------------------------------
# TRANSFORMER
# --------------------------------------------------------------

# T1-TYPEWORD-FIELD-NAMES (2026-08-23). A field/member may be spelled the same as a type word:
# `text as text`, `save ... text "v"`, `match text to ...`. The grammar accepts (NAME | TYPE_NAME)
# in those slots, so the transformer must read BOTH -- filtering on `c.type == 'NAME'` alone was
# the gap that let the grammar parse a type-word field while the extraction found no token, built
# an AST with name='' and no value, and died at runtime on "_eval was asked to evaluate nothing".
# One helper rather than the same isinstance test written out in five places.
_FIELD_NAME_TOKENS = ('NAME', 'TYPE_NAME')

_REDIRECT_NO_TYPE = (
    "a redirect must declare its type: add `as permanent` or `as temporary`. "
    "Mohio will not guess it. A permanent redirect (301) is cached aggressively by browsers, "
    "sometimes indefinitely, so guessing wrong is a costly mistake that is very hard to undo "
    "once it is out. `as 301` and `as 302` work too if you prefer the numbers. A mount needs no "
    "such marker -- its default is safe -- which is why only redirects are asked for this.")


def _field_name_token(children):
    """The token naming a field, whether it tokenized as NAME or as a type word."""
    return next((c for c in children
                 if isinstance(c, Token) and c.type in _FIELD_NAME_TOKENS), None)


# ── match_clause products: ONE place that knows every shape they can take ──────────────
#
# `match_clause` yields a BARE MatchClause for a single pair and a PYTHON LIST of them for
# the comma-separated composite form (`match a to X, b to Y`). Every consumer used to
# re-implement the unwrapping, and five of them only ever tested `isinstance(c, MatchClause)`
# -- so the list fell straight through the allowlist and the ENTIRE filter was discarded with
# no error: `find` returned the whole table, `check exists` answered true for a row that does
# not exist. The same defect had already been found and patched one-verb-at-a-time at
# retrieve, get/grab, remove, update, upsert and check unique; this is the shared
# implementation those six patches should have been, so the seventh consumer cannot repeat it.
#
# It also refuses, LOUDLY, rather than dropping: a block form (`match.any` / `match.none`)
# reaching a verb that cannot express OR/NOT is a compile error, never a silently unfiltered
# query. Dropping a NOT-filter on `remove` would delete the whole table.
_MATCH_NODE_NAMES = ('MatchClause', 'MatchBlock', 'MatchAnyBlock', 'NoMatchBlock')


def _flatten_match(item):
    """Every match node reachable from a match_clause product, as a flat list."""
    if isinstance(item, (list, tuple)):
        out = []
        for x in item:
            out.extend(_flatten_match(x))
        return out
    if type(item).__name__ in _MATCH_NODE_NAMES:
        return [item]
    return []


_LIMITS_FORMS = (
    (r'max\s+requests\s+\d+(\.\d+)?\s+per\s+second', 'max requests N per second'),
    (r'max\s+steps\s+\d+', 'max steps N'),
    (r'max\s+tokens\s+\d+', 'max tokens N'),
    (r'max\s+calls\s+\d+', 'max calls N'),
    (r'cost\s+ceiling\s+\d+(\.\d+)?', 'cost ceiling N'),
    (r'timeout\s+\d+(\.\d+)?\s+\w+', 'timeout N <unit>'),
)


_SHAPE_FIELD_BETWEEN = _re_codes.compile(
    r'^\s+([A-Za-z_]\w*)\s+as\s+([A-Za-z_][\w.]*)\b.*?\bbetween\s+(\S+)\s+and\s+(\S+)')


def _shape_field_between(lines, closer_line):
    """(line, field, type, low, high) for the first field of the shape closed at `closer_line` that writes
    `between A and B`, or None. Read from the source lines between the shape's opener and its closer."""
    if not closer_line or closer_line > len(lines):
        return None
    indent = len(lines[closer_line - 1]) - len(lines[closer_line - 1].lstrip())
    for i in range(closer_line - 2, -1, -1):
        text = lines[i]
        if text.strip() and len(text) - len(text.lstrip()) <= indent:
            if not _re_codes.match(r'\s*shape\s+\w', text):
                return None
            for j in range(i + 1, closer_line - 1):
                m = _SHAPE_FIELD_BETWEEN.match(lines[j])
                if m:
                    return (j + 1,) + m.groups()
            return None
    return None


def limits_line_not_taken(source):
    """(line, message) for the first line inside a `limits` block that is none of the forms it takes, or None
    (T1-LIMITS-UNKNOWN-WORD-MESSAGE). Such a line breaks the block, so the parser stops on `limits: done` and
    names the closer; this names the line. The forms are `limits_body` in mohio.lark."""
    import re as _re
    inside, depth_indent = False, None
    for n, raw in enumerate((source or '').splitlines(), 1):
        code = raw.split('//', 1)[0].rstrip()
        text = code.strip()
        if not text:
            continue
        if text == 'limits':
            inside, depth_indent = True, len(code) - len(code.lstrip())
            continue
        if not inside:
            continue
        if text == 'limits: done' or (len(code) - len(code.lstrip())) <= depth_indent:
            inside = False
            continue
        if not any(_re.fullmatch(p, text) for p, _ in _LIMITS_FORMS):
            forms = ', '.join(f for _, f in _LIMITS_FORMS)
            return n, (f"Line {n}: `{text}` is not a line `limits` takes, so the block ends there and the "
                       f"error lands on its closer.\n    `limits` takes: {forms}.\n"
                       f"    For a spending cap, for example:  cost ceiling 0.50")
    return None


def _refuse_adjust_outside_update(children, verb):
    """`balance.decrease 30` / `balance.increase 5` written inside a save or an upsert (reported by Ron
    2026-11-21). The grammar takes the line there only so it can be refused here, at transform, where check,
    run and serve all meet it: before, a save gave a raw parse error and an upsert misparsed into a dead
    store and a closer mismatch. A save makes a new row, so there is no stored value to add to, and an upsert
    refuses too (RULED by Ron 2026-11-23, 0z14): a new row's value is written on insert, not added to."""
    adj = next((c for c in children if isinstance(c, UpdateDecrease)), None)
    if adj is None:
        return
    src = next((c for c in children if isinstance(c, (DbRef, DottedName))), None)
    if isinstance(src, DottedName):
        table = src.parts[-1] if len(src.parts) >= 2 and src.parts[0] == 'db' else None
    else:
        table = getattr(src, 'table', None)
    # A placeholder in a teaching example, never a value written anywhere: a block with no db source names
    # none, and the example still shows the update form to write.
    table = table or '<table>'
    if any(isinstance(c, Token) and c.type == 'UPSERT' for c in children):
        verb = 'upsert'
    spelled = f"{adj.field}.{adj.op}"
    amount = _adjust_amount_text(adj.value)
    sign = 'adds to' if adj.op == 'increase' else 'subtracts from'
    why = ("a save writes a new row, so there is no stored value to change"
           if verb == 'save' else
           f"{'an' if verb[:1] in 'aeiou' else 'a'} {verb} may create the row, whose value is written, not added to")
    raise MohioCompileError(
        f"Line {adj.line}: `{spelled}` {sign} the value already stored in `{adj.field}`, and {why}.\n"
        f"Change a stored row with an update:\n"
        f"    update db.{table}\n        match id to <the row's id>\n        {spelled} {amount}\n    update: done\n"
        f"Or write the value itself:  {adj.field} <value>",
        line=adj.line, code='adjust_outside_update')


def _refuse_verb_first_adjust(name, value, line, where):
    """`decrease balance by 50` / `increase balance by 50`, the spoken spelling of `balance.decrease 50`
    (found by the langref sweep, INCREASE-DECREASE-CONTEXT-SWEEP 2026-11-22). It checked clean and read as
    a line named `decrease` holding `balance by 50`, which is `balance` repeated 50 times: inside an update,
    a save or an upsert it wrote a column named `decrease` (a shapeless table takes every column its writes
    name, HC-122) and left `balance` as it was; on its own line it made a variable named `decrease`. Both
    silent. Refused here, at transform, wherever a field line or a plain line is built."""
    if str(name) not in ('decrease', 'increase') or type(value).__name__ != 'StringOpExpr' \
            or getattr(value, 'operation', None) != 'by' or type(value.operand).__name__ != 'DottedName':
        return
    from mohio_pretokenizer import unmark
    target = unmark('.'.join(str(p) for p in value.operand.parts))
    amount = _adjust_amount_text(value.arg)
    sign = 'subtracts' if name == 'decrease' else 'adds'
    raise MohioCompileError(
        f"Line {line}: `{name} {target} by {amount}` reads as a "
        f"{'field' if where == 'field' else 'value'} named `{name}` holding `{target}` repeated {amount} times, "
        f"so `{target}` would not change. Mohio {sign} with the dotted form, the name first:\n"
        f"    {target}.{name} {amount}",
        line=line, code='adjust_verb_first')


def _adjust_amount_text(value):
    """How the amount of `.decrease` / `.increase` reads in a message: a literal or a name as written."""
    if isinstance(value, Literal):
        return str(value.value)
    if isinstance(value, DottedName):
        from mohio_pretokenizer import unmark
        return unmark('.'.join(str(p) for p in value.parts))
    return '<amount>'


def _take_match(items, verb, allow_blocks=()):
    """Collect every match node from `items`, refusing block forms `verb` cannot apply.

    `allow_blocks` names the block node types this verb really evaluates at runtime.
    Anything else fails loud here instead of reaching the executor as no filter at all.
    """
    found = []
    for it in items:
        found.extend(_flatten_match(it))
    for node in found:
        tn = type(node).__name__
        if tn != 'MatchClause' and tn not in allow_blocks:
            spelling = {'MatchAnyBlock': 'match.any', 'NoMatchBlock': 'match.none',
                        'MatchBlock': 'a match block'}.get(tn, tn)
            raise MohioCompileError(
                f"{verb}: `{spelling}` is not supported here -- {verb} can only apply a plain "
                f"`match field to value` (or the comma-separated composite form, "
                f"`match a to X, b to Y`, which is AND-ed). Rewrite the condition, or use "
                f"`find`/`retrieve`, which do evaluate it.")
    return found


def _refuse_outcome_handlers_on_check(variant, handlers, line=None):
    """`check exists` / `check unique` answer a QUESTION, so they have no outcome channel.

    MIOQL-1/2 (2026-08-31). `on.success` ran on BOTH outcomes and `on.failure` never ran on a
    miss, so the shipped guide's signup example reported "taken" for EVERY email -- present or
    absent -- and an authorization gate written that way NEVER denied. `check unique` reported
    the OPPOSITE of the truth, so duplicates were always permitted. The bound boolean was
    correct in both; only the routing was wrong.

    Per T1-OUTCOME-STRUCTURE (ruled 2026-08-11) the answer branches on `when empty` /
    `otherwise`. `on.success` / `on.failure` are the OPERATIONAL channel -- did the query
    break -- and a row count that came back is not a failure whichever number it is. Rather
    than silently misroute a handler the developer reasonably expects to mean "found", this
    refuses it and names the branch form that does work. A genuine operational error still
    fails loud: it is raised, and a connection-level `on.failure` still catches it.
    """
    from mohio_ast import OnSuccess, OnFailure
    bad = sorted({'on.success' if isinstance(h, OnSuccess) else 'on.failure'
                  for h in (handlers or [])
                  if isinstance(h, (OnSuccess, OnFailure))})
    if not bad:
        return
    word = 'check ' + variant
    # The opener as each form is really written: exists names its answer, count names it with
    # `as`, unique names nothing (the example used `check unique found in`, which does not parse).
    opener = {'exists': word + ' found in db.users', 'count': word + ' as found in db.users'}.get(
        variant, word + ' in db.users')
    raise MohioCompileError(
        (('Line ' + str(line) + ' -- ') if line else '') +
        '`' + ', '.join(bad) + '` on a `' + word + '` does not mean what it looks like.\n'
        '    `' + word + '` asks a question, so its answer is a ROW COUNT, not an outcome: '
        'on.success used to run whichever way the answer came out, and on.failure never ran '
        'on a miss at all.\n'
        '    Branch on the answer instead:\n'
        '        ' + opener + '\n'
        '            match email to request.email\n'
        '            when empty\n'
        '                ... no row matched\n'
        '            otherwise\n'
        '                ... a row matched\n'
        '        check: done')


def _match_condition(children, verb):
    """The single `condition` slot shared by check exists / check count / the bare check form.

    Returns one MatchClause, or a LIST of them for a composite match (the interpreter ANDs
    every clause in the list -- it has always handled the list shape; only the transformer
    dropped it). Falls back to a WhereClause. The point is that a composite match can no
    longer resolve to None, which is what made `check exists` answer true for a row that
    matches neither field.
    """
    found = _take_match(children, verb)
    if found:
        return found[0] if len(found) == 1 else found
    return next((c for c in children if isinstance(c, WhereClause)), None)



class MohioTransformer(Transformer):
    """
    Transforms the Lark parse tree into Mohio AST nodes.

    Closer validation is enforced inline as each block is built --
    the closer is the last child of every named block, and we
    validate it matches the block name before returning the node.
    """

    def __init__(self):
        super().__init__()
        # Closer stack is used during transformation of nested blocks
        # We don't use it as a persistent stack across the whole tree
        # because Lark transforms bottom-up. Instead, each block rule
        # validates its own closer inline.
        self._source_lines: list[str] = []

    def set_source(self, source: str):
        self._source_lines = source.splitlines()

    def _block_is_actually_closed(self, kind, opener_line):
        """Is the block opened by `kind` on `opener_line` closed further down?

        Returns the body lines between the opener and its closer when it IS closed, and None
        when it is not. A closed block whose opener was read as an assignment means the opener
        was fine and something INSIDE it could not be read -- which is a completely different
        thing to say, and the only one of the two that points at the mistake.

        Reads the source rather than the tree on purpose: the tree is what went wrong. The
        parse already failed to see a block here, so there is no block node to ask.
        """
        lines = getattr(self, '_source_lines', None)
        if not lines or not opener_line or opener_line > len(lines):
            return None
        raw_open = lines[opener_line - 1]
        indent = len(raw_open) - len(raw_open.lstrip())
        body = []
        for i in range(opener_line, len(lines)):
            raw = lines[i]
            stripped = raw.strip()
            if not stripped or stripped.startswith('//'):
                continue
            here = len(raw) - len(raw.lstrip())
            if stripped in (kind + ': done', 'done') and here == indent:
                return body or None
            if here <= indent:
                return None             # a new statement at the opener's level: never closed
            body.append((i + 1, stripped))
        return None

    def _call_userfunc(self, tree, *args, **kwargs):
        """Generic line propagation (2026-07-31): after each rule builds its node, stamp the source
        line from the Lark tree meta onto any AST Node that doesn't already carry one. Nodes defaulted
        to line 0, so runtime errors could not point at a line. Single point -- no per-rule change."""
        node = super()._call_userfunc(tree, *args, **kwargs)
        if isinstance(node, Node) and not getattr(node, 'line', 0):
            try:
                _m = getattr(tree, 'meta', None)
                _ln = getattr(_m, 'line', 0) if _m is not None else 0
                if _ln:
                    node.line = _ln
            except Exception:
                pass
        return node

    # -- PROGRAM ROOT ------------------------------------------

    # Blocks that pair their closer as a sibling rather than nesting it
    # (verified empirically: only `connect` today). Allow-listed everywhere.
    _SIBLING_CLOSER_BLOCKS = {'connect'}

    def _scan_stray_closer(self, node):
        """Return the first stray Closer anywhere in the tree, or None.

        Every block transformer strips its closer from its body (via
        _body_without_closer or an explicit Closer filter), so a Closer that
        survives as an element of any body list means the block it should have
        closed did not parse and Earley fell back to loose statements (the
        silent-decomposition class). Walks the whole tree, so nested malformed
        blocks (inside task/journey/check/step) are caught too, not run silently.

        Skips raw Lark Tree nodes: a construct that parsed but has no transformer
        method stays a Tree (an unwired stub). Its closer is not a stray from
        decomposition -- that is a separate 'not wired' concern, surfaced at the
        interpreter, not here.
        """
        if isinstance(node, Tree):
            return None
        d = getattr(node, '__dict__', None)
        if not d:
            return None
        for v in d.values():
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, Closer):
                        bn = getattr(item, 'block_name', None) or ''
                        if bn not in self._SIBLING_CLOSER_BLOCKS:
                            return item
                    elif isinstance(item, Tree):
                        continue
                    elif hasattr(item, '__dict__'):
                        found = self._scan_stray_closer(item)
                        if found is not None:
                            return found
            elif isinstance(v, Tree):
                continue
            elif hasattr(v, '__dict__') and not isinstance(v, (str, int, float, bool)):
                found = self._scan_stray_closer(v)
                if found is not None:
                    return found
        return None

    def _call_block_carries_failure(self, closer_line):
        """A `call ... on.failure ... call: done` degrades to a STRAY `call` closer, because the
        call body does not accept `on.failure` -- so `on.failure` parses as a loose service call
        and the closer is left with nothing to close. That is DELIBERATE (ruled 2026-09-26: a task
        owns what failure means for it), but it reads as a bare "Unmatched block closer" syntax
        error. Detect the shape from the source so the refusal can name the rule instead. Scan up
        from the closer to the `call` opener it belongs to; True if an `on.failure`/`on.success`
        line sits between them. Best-effort for the MESSAGE only -- the refusal itself is unchanged.
        """
        lines = self._source_lines
        if not closer_line or closer_line > len(lines):
            return False
        found_failure = False
        for i in range(closer_line - 2, -1, -1):        # closer_line is 1-based; start above it
            low = lines[i].strip().lower()
            if low.startswith('on.failure') or low.startswith('on.success'):
                found_failure = True
            elif low.startswith('call ') or low.rstrip() == 'call':
                return found_failure
        return False

    _HANDLER_LINE = None

    @staticmethod
    def _gather_bare_classification(stmts):
        """T1-CLASSIFICATION-WRAPPER-ONLY: a page-classification line written at a file's top level (the
        canonical folder journey.mho has no `journey ... journey: done` wrapper) means what it means inside
        one. The lines join the file's journey when it has one (a file has one journey), or become a
        journey of their own at the first line's place, so the serve gate, the cascade and the
        `[important]` floor read them exactly as they read the wrapped form. T1-JOURNEY-LINES-WRAPPER-ONLY:
        the journey's other one-line settings (`suppress`, `timezone`, `flow:`, `serves:`) join the same way."""
        from mohio_ast import JourneyDecl
        bare = [s for s in stmts if isinstance(s, JourneyMeta)
                and s.kind in ('public', 'unlisted', 'hidden', 'authorize',
                               'suppress', 'timezone', 'flow', 'serves')]
        if not bare:
            return stmts
        rest = [s for s in stmts if not any(s is b for b in bare)]
        journey = next((s for s in rest if isinstance(s, JourneyDecl)), None)
        if journey is not None:
            journey.body = list(bare) + list(journey.body)
            return rest
        at = next(i for i, s in enumerate(stmts) if s is bare[0])
        before = sum(1 for s in stmts[:at] if not any(s is b for b in bare))
        rest.insert(before, JourneyDecl(name=None, body=list(bare), line=getattr(bare[0], 'line', 0) or 0))
        return rest

    @staticmethod
    def _refuse_second_journey(program):
        """A file has one journey (T1-ROUTE-CLASS-PER-JOURNEY, RULED by Ron 2026-10-22). A journey is the
        scope every handler in its file is served under; two in one file split that scope, and a handler
        held by one was not gated by the other's page classes while the check read both (measured over
        HTTP: served to anyone, no warning). Counted in this file's own source, so a folder journey.mho
        over a page with a journey of its own is two files and stays legal."""
        from mohio_ast import JourneyDecl
        found = []

        def walk(node):
            if isinstance(node, (list, tuple)):
                for c in node:
                    walk(c)
                return
            if isinstance(node, JourneyDecl):
                found.append(node)
            for c in (getattr(node, 'body', None) or []) if isinstance(node, JourneyDecl) else ():
                walk(c)
        walk(program.statements)
        if len(found) < 2:
            return
        first, second = found[0], found[1]
        raise MohioCompileError(
            f"Line {getattr(second, 'line', 0) or '?'}: this file declares a second journey, "
            f"`journey {getattr(second, 'name', '') or ''}`, and `journey {getattr(first, 'name', '') or ''}` "
            f"is declared at line {getattr(first, 'line', 0) or '?'}. A file has one journey: it is the scope "
            f"every handler in the file is served under, and a second one would split it, so a handler in "
            f"one would not be gated by the other's page classes.\n"
            f"Put the page classes and handlers in one journey, or move the second into its own folder's "
            f"journey.mho.")

    def _refuse_app_config_assignment(self, program):
        """`app config` / `config` read as a variable (Ron, 2026-10-13): refused here, at the line that
        made it, before a stranded `app config: done` closer is reported as a malformed body above it."""
        from mohio_ast import Assignment, DottedName, JourneyDecl
        from mohio_reachability import app_config_refusal, APP_CONFIG_FIX

        # ONLY WHERE SETTINGS ARE WRITTEN (BS-005, Summit R35): a file's top level and a journey's
        # own body, the positions the ruling measured. This walked every statement at every depth,
        # so `config as list text` inside a handler's `on.failure`, a local variable, refused at
        # check and at run as if it were application settings.
        def refuse_if_settings(node):
            if not isinstance(node, Assignment):
                return
            val = node.value
            word = (val.parts[0] if isinstance(val, DottedName) and val.parts
                    else getattr(val, 'name', None))
            if node.name == 'config' or (node.name == 'app' and str(word or '') == 'config'):
                ln = getattr(node, 'line', 0) or 0
                raise MohioCompileError(
                    app_config_refusal(ln, 'app config' if node.name == 'app' else 'config')
                    + ".\n" + APP_CONFIG_FIX, line=ln)

        for st in (program.statements or []):
            refuse_if_settings(st)
            if isinstance(st, JourneyDecl):
                for inner in (st.body or []):
                    refuse_if_settings(inner)

    def _refuse_swallowed_handlers(self, program):
        """A handler the source declares at the top of the file is a handler in the program, or the
        program refuses (HC-120, HC-124, HC-128). Raw text (a `render`, a `show` block, `sql`) takes
        any line, and when it ran on past its own closer every handler after it became page text:
        `mio check` validated that tree and found nothing wrong, because there was nothing left to
        validate, and serve answered 404 for routes the file plainly declares. The grammar no longer
        lets a raw block run past its closer; this is the net for any other way a top-level handler
        can stop being one, and it runs in the one place check, run and serve all pass through.

        A handler written at column 0 is a top-level declaration by construction (a nested handler
        is indented), so its line must be the line of a top-level handler node."""
        import re as _re
        if MohioTransformer._HANDLER_LINE is None:
            MohioTransformer._HANDLER_LINE = _re.compile(r'^(listen|request)[ \t]+for[ \t]+sh\.\w+')
        lines = self._source_lines or []
        declared, in_block = [], False
        for i, raw in enumerate(lines, 1):
            line = raw.rstrip('\r')
            if in_block:
                if '*/' in line:
                    in_block = False
                continue
            if line.lstrip().startswith('/*') and '*/' not in line:
                in_block = True
                continue
            if MohioTransformer._HANDLER_LINE.match(line):
                declared.append((i, line.strip()))
        if not declared:
            return
        from mohio_ast import top_handlers as _top
        have = {getattr(h, 'line', None) for h in _top(program.statements)}
        missing = [(i, text) for i, text in declared if i not in have]
        # A HANDLER LINE A RENDER DISPLAYS IS PAGE TEXT (RULED by Ron 2026-10-09). A render ends only
        # on its own `render: done` in the grammar, and a render that takes a later one is refused
        # before the parse (mio.py _check_render_closers), so a handler line inside a render's text
        # is a page showing Mohio source, not a route that vanished. `show` and `sql` keep the net,
        # and so does a render whose text holds a `render: done` line: that render ran past its own
        # closer, which a correct parse never does, so the net is exactly for the runaway.
        _ran_on = _re.compile(r'(?m)^[ \t]*render[ \t]*:[ \t]*done(?![A-Za-z0-9_])')

        def _displayed(text):
            owner = self._raw_block_holding(program, text)
            return bool(owner) and owner[0] == 'render' and not _ran_on.search(owner[2] or '')
        missing = [(i, text) for i, text in missing if not _displayed(text)]
        if not missing:
            return
        ln, text = missing[0]
        # A TRAILING `unless` / `if` ON THE CLOSER wraps the whole handler in a guard, so it is no
        # longer a handler at the top: serve never routed it and check said nothing (found with the
        # HC-120 sweep). A handler's condition lives inside it.
        for _s in program.statements:
            _inner = getattr(_s, 'stmt', None)
            if type(_s).__name__ in ('UnlessGuard', 'IfGuard') and getattr(_inner, 'line', None) == ln:
                _word = 'unless' if type(_s).__name__ == 'UnlessGuard' else 'if'
                raise MohioCompileError(
                    f"Line {ln}: `{text}` ends with a trailing `{_word}` on its closer, which makes the "
                    f"whole handler conditional, so it is never a route: a request for it would answer "
                    f"404.\n  A handler always exists; put the condition inside it:\n"
                    f"    {text}\n        check ...\n            when ...\n                give back [403] "
                    f"\"closed for now\"\n        check: done\n        ...")
        owner = self._raw_block_holding(program, text)
        if owner and owner[1] is not None:
            where = (f"as text inside the `{owner[0]}` that opens on line {owner[1]}, which runs on "
                     f"past its own closer")
        elif owner:
            where = f"as text inside a `{owner[0]}` above it, which runs on past its own closer"
        else:
            where = "into the statement above it"
        raise MohioCompileError(
            f"Line {ln}: `{text}` is declared here but was read {where}, so it would never be a "
            f"route: a request for it would answer 404 while this file says it exists"
            + (f" ({len(missing)} handlers in this file are affected)" if len(missing) > 1 else "")
            + ".\n  This happens when something just before it does not parse as written (often a "
            "query clause), and the reader finds another way to read the lines. Fix the lines above "
            f"line {ln}; `mio check` on a smaller copy of that handler shows the real error.")

    def _raw_block_holding(self, program, text):
        """(kind, line) of the raw block whose text holds `text`, or None."""
        from mohio_dc import is_dataclass, fields as _f
        stack = list(program.statements)
        while stack:
            n = stack.pop()
            if isinstance(n, (list, tuple)):
                stack.extend(n)
                continue
            if not is_dataclass(n):
                continue
            k = type(n).__name__
            body = getattr(n, 'html', None) if k == 'ShowBlock' else (
                getattr(n, 'sql', None) if k == 'SqlBlock' else None)
            if isinstance(body, str) and text in body:
                kind = ('render' if getattr(n, 'escape', False) else 'show') if k == 'ShowBlock' else 'sql'
                return (kind, getattr(n, 'line', None), body)
            for f in _f(n):
                stack.append(getattr(n, f.name, None))
        return None

    def start(self, children):
        # Batch 16: top-level handlers are LEFT LOOSE in the statement list. Each stands alone and
        # registers itself as an independent route at run time (see _build_route_registry / top_handlers
        # in mohio_interpreter and the lock at mohio.lark's block_stmt). Batch 15 gathered them into one
        # synthetic ListenBlock here, which bound every handler to every other and made a `listen for`
        # wrapper look required; that container is gone. Do NOT reintroduce it -- the router matches a
        # request against the registry of standalone handlers directly.
        stmts = self._gather_bare_classification([c for c in children if c is not None])
        program = Program(statements=stmts)
        # Fail loud on a stray block closer ANYWHERE -- top level or nested.
        # A closer (`X: done`) is normally consumed by its block; if one leaks
        # into a statement list, the block it should close did not parse and
        # Earley fell back to loose statements. Surface it instead of running
        # the broken decomposition.
        self._refuse_swallowed_handlers(program)
        self._refuse_app_config_assignment(program)
        self._refuse_second_journey(program)
        stray = self._scan_stray_closer(program)
        if stray is not None:
            bn = getattr(stray, 'block_name', None) or '?'
            ln = getattr(stray, 'line', None)
            # A RETIRED word opens a block that cannot parse, so its closer is left stranded and
            # the report blamed "the lines above it" -- which are fine. The word on the closer is
            # the word the person typed, so name it and its replacement instead of sending them
            # to hunt through correct code. (`delete from db.items ... delete: done` arrived here
            # rather than at the parse-error reporter, so it was the one retired word with no
            # named message.)
            _RETIRED_BLOCKS = {
                'delete':   "Use `remove`:  remove from db.items / match id to 1 / remove: done",
                'route':    "A web address is declared by a handler on its own: `request for sh.X at /path` (or `listen for sh.X at /path` for a write).",
                'consider': "Use `check`:  check score / when ... / otherwise ... / check: done",
                'make':     "Use `create`:  create list colors ... create: done",
                'catch':    "Use `on.failure` for the failure branch, and `on.success` for the other.",
            }
            if bn in _RETIRED_BLOCKS:
                raise MohioCompileError(
                    f"'{bn}' is not a Mohio word any more, so the block it opened was never "
                    f"understood and '{bn}: done'"
                    + (f" on line {ln}" if ln else "")
                    + " has nothing to close.\n"
                    + _RETIRED_BLOCKS[bn])
            if bn == 'area':
                # `area` was never a Mohio block (RULED by Ron 2026-10-09, from the langref run):
                # the reader means a named part of a page, which is a `section`. Name it, rather
                # than send them to look for a malformed body that is not there.
                raise MohioCompileError(
                    (f"Line {ln}: " if ln else "")
                    + "`area` is not a Mohio block, so 'area: done' has nothing to close.\n"
                    "  A named part of a page is a `section`:\n"
                    "      section main\n"
                    "          show \"hi\"\n"
                    "      section: done")
            if bn == 'call' and self._call_block_carries_failure(ln):
                # T1-CALL-SITE-FAILURE-MESSAGE: the refusal is correct, the message was not. Say
                # the rule (a task owns its own failure) and point at doing it, so a developer does
                # not read a mistyped-closer syntax error and go hunting the closer.
                raise MohioCompileError(
                    (f"Line {ln}: " if ln else "")
                    + "a `call` cannot carry `on.failure` -- a task owns what failure means for "
                    "it, so failure is handled INSIDE the task and the caller reads the outcome "
                    "(ruled 2026-09-26, deliberate, not a missing feature). Handle it in the task, "
                    "`give back` a value that says what happened, and branch on it at the call:\n"
                    "    task total\n"
                    "        // ...\n"
                    "        on.failure\n"
                    "            give back \"failed\"\n"
                    "    task: done\n"
                    "    call total ... call: done\n"
                    "    check it\n"
                    "        when it is \"failed\"\n"
                    "            show \"could not total\"\n"
                    "    check: done")
            if bn in ('find', 'retrieve', 'grab', 'check'):
                hint = (". The block it should close did not parse -- a condition above is "
                        "likely non-canonical. Valid comparisons: is above / is more than, "
                        "is below / is less than, is between A and B, contains, starts.with, "
                        "is empty, is not.")
            elif bn == 'shape' and _shape_field_between(getattr(self, '_source_lines', None) or [], ln):
                # `between` ON A SHAPE FIELD (found 2026-11-27): a word a `where` and a `when` take, written where
                # a field's bounds go. The field line does not parse, and the closer was blamed instead.
                _bl, _bname, _btype, _blo, _bhi = _shape_field_between(self._source_lines, ln)
                raise MohioCompileError(
                    f"Line {_bl}: `between` is not a rule a shape field takes, so the shape around it could not "
                    f"be read. A shape bounds a field with `min` and `max`, or with `range`:\n"
                    f"    {_bname} as {_btype} min {_blo} max {_bhi}\n"
                    f"    {_bname} as {_btype} range {_blo} {_bhi}\n"
                    f"  On a text field `min` and `max` count its characters. `between A and B` is the "
                    f"comparison a `where` or a `when` asks.", line=_bl, code='shape_field_between')
            elif bn == 'limits' and limits_line_not_taken('\n'.join(getattr(self, '_source_lines', None) or [])):
                raise MohioCompileError(
                    limits_line_not_taken('\n'.join(self._source_lines))[1],
                    line=limits_line_not_taken('\n'.join(self._source_lines))[0])
            elif bn == 'operation':
                # `operation` exists only inside a connector (RULED by Ron 2026-10-29), so one written
                # on its own is not a malformed body: it is in the wrong place, and the fix is the home.
                hint = (". An `operation` is declared inside a `mioconnect` connector, never on its "
                        "own, because it names a call that connector makes. Put it in its connector:\n"
                        "    mioconnect Payments\n"
                        "        address env.PAYMENTS_URL\n"
                        "        operation charge\n"
                        "            path \"/charges\"\n"
                        "            method POST\n"
                        "        operation: done\n"
                        "    mioconnect: done")
            else:
                hint = (". The block it should close did not parse -- check the lines "
                        "above it for a malformed or non-canonical block body.")
            raise MohioCompileError(
                f"Unmatched block closer '{bn}: done'"
                + (f" (line {ln})" if ln else "")
                + hint)
        return program

    def statement(self, children):
        if not children:
            return None
        stmt = children[0]
        # A trailing `unless <condition>` guards the statement.
        unless_idx = next((i for i, c in enumerate(children)
                           if isinstance(c, Token) and c.type == 'UNLESS'), None)
        if unless_idx is not None and unless_idx + 1 < len(children):
            from mohio_ast import UnlessGuard
            return UnlessGuard(stmt=stmt, condition=children[unless_idx + 1])
        # A trailing `if <condition>` guards the statement -- the positive counterpart.
        if_idx = next((i for i, c in enumerate(children)
                       if isinstance(c, Token) and c.type == 'IF_KW'), None)
        if if_idx is not None and if_idx + 1 < len(children):
            from mohio_ast import IfGuard
            if_line   = getattr(children[if_idx], 'line', 0) or 0
            stmt_line = getattr(stmt, 'line', 0) or 0
            if stmt_line and if_line and if_line != stmt_line:
                raise MohioCompileError(
                    "`if` is a trailing guard: it goes on the SAME line as the statement it "
                    "guards, and it never opens a block. "
                    "Trailing: `show \"big\" if x is more than 3`. "
                    "To branch, use check/when: `check x / when x is more than 3 / ... / "
                    "check: done`.")
            return IfGuard(stmt=stmt, condition=children[if_idx + 1])
        return stmt

    # -- CLOSER -----------------------------------------------
    # Returns a Closer node. Block rules extract and validate it.

    def closer(self, children):
        # Grammar: DOTTED_CLOSER ":" DONE ("as" NAME)?
        # "as" is a grammar literal -- not in children as a Token
        # Children: [DOTTED_CLOSER, DONE, NAME(as_name)] or [DOTTED_CLOSER, DONE] or [DONE]
        block_name = None
        as_name    = None
        for tok in children:
            if not isinstance(tok, Token): continue
            if tok.type == 'DONE':          continue
            if tok.type == 'DOTTED_CLOSER': block_name = str(tok); continue
            if tok.type == 'NAME':
                val = str(tok).lower()
                if val not in ('done', 'as'):
                    as_name = str(tok)   # any NAME that isn't 'done' is the as_name
        line = _line(children[0]) if children and isinstance(children[0], Token) else 0
        return Closer(block_name=block_name, as_name=as_name, line=line)

    def _validate_closer(self, block_name: str, children: list, open_line: int = 0) -> Closer:
        """
        Find the Closer node in children, validate it matches block_name.
        Returns the Closer. Raises MohioCloserError on mismatch.

        Closer rule (canonical is 'verb: done'): a block opened by a verb is
        closed by that verb. The optional dot-modifier is sugar -- 'remove: done',
        'remove.all: done', and a bare 'done' all close a 'remove.all' block. Only
        the leading verb segment must match, so a leaked closer from a different
        verb (e.g. 'no.match' inside 'find') is still caught as a mismatch.
        """
        def _verb(name):
            return name.split('.')[0] if name else name

        target_verb = _verb(block_name)

        closer_nodes = [c for c in children if isinstance(c, Closer)]
        if not closer_nodes:
            # No closer found -- grammar required one, so this is a parse gap
            # Treat as a compile error
            raise MohioCompileError(
                f"'{block_name}: done' is missing.\n"
                f"Every {block_name} block must end with '{block_name}: done'.",
                line=open_line
            )

        closer_node = closer_nodes[-1]  # default: last closer in children
        # If a nested block's closer (e.g. 'no.match') leaked up via grammar
        # ambiguity, prefer the closer that actually matches this block's verb
        # (or a bare 'done').
        matching = [c for c in closer_nodes
                    if c.block_name is None or _verb(c.block_name) == target_verb]
        if matching:
            closer_node = matching[-1]

        if closer_node.block_name is None:
            # bare 'done' -- accept it (forgiving) but note the block name
            closer_node.block_name = block_name
            return closer_node

        if _verb(closer_node.block_name) != target_verb:
            raise MohioCloserError(
                expected=block_name,
                found=closer_node.block_name,
                open_line=open_line,
                close_line=closer_node.line,
            )

        return closer_node

    def _body_without_closer(self, children: list) -> list:
        """Return children with Closer nodes removed."""
        return [c for c in children if not isinstance(c, Closer)]

    # Which AI blocks actually produce a confidence number, MEASURED by running each one
    # (2026-09-02), not by reading:
    #
    #   block       real confidence?                      gate fires?  not confident fires?
    #   ai.decide   YES  provider returns 0.91            YES          YES, below the gate
    #   ai.rank     YES  computed, winner share of weight YES          YES, below the gate
    #   ai.compare  no   returns winner/margin, ungated   no           never
    #   ai.respond  no   returns text                     no           never
    #   ai.create   no   returns generated text           no           never
    #   ai.agent    no   nothing computes confidence      no           fires, but on FAILURE
    #
    # `not confident` is the COMPLEMENT OF A GATE: it is meaningful only where the block
    # produces a real confidence number to be below. A decision has one. A generation has
    # quality, not decision confidence. Where the number is not real the GATE is decorative: it
    # parsed, checked clean, and could never change what the block did, which is the same class
    # as a decorative shape constraint and worse here, because this is the AI guardrail path.
    # The gate is refused on those blocks.
    # The FALLBACK is a different story, and the first reading of it was wrong. On ai.create and
    # ai.agent `not confident` is genuinely WIRED -- to provider failure, not to confidence
    # (tests/test_ai_create.py drives a failing provider and asserts the block runs). So it is
    # not decoration to delete, it is a second word for `on.failure`: one job, two words, which
    # is the opposite of the house rule. Refusing it would remove working behaviour, so it
    # stays and the naming is reported for a ruling instead.
    # Corpus blast radius before this landed: ZERO files declared a confidence gate on any of
    # these blocks.
    _NO_REAL_CONFIDENCE = {
        'ai.compare': 'it returns a winner and a margin, which is a comparison, not a gated decision',
        'ai.respond': 'it returns generated text, which has quality, not decision confidence',
        'ai.create':  'it generates content, which has quality, not decision confidence',
    }

    @staticmethod
    def _scan_members(members):
        """Members, with single-child body wrappers opened up.

        Each AI body alternative arrives wrapped (`ai_create_full_body` holding one
        NotConfidentBlock, and so on), so a scan over the raw children sees the wrapper and
        not the node. Missing that made the ai.create refusal silently never fire -- the exact
        shape of bug these refusals exist to remove, one layer up.
        """
        out = []
        for m in members or []:
            if isinstance(m, Tree) and len(getattr(m, 'children', [])) == 1:
                out.append(m.children[0])
            else:
                out.append(m)
        return out

    def _refuse_decorative_confidence(self, verb, members, line, gate_only=False):
        """Refuse a confidence gate / fallback on a block that produces no confidence."""
        members = self._scan_members(members)
        why = self._NO_REAL_CONFIDENCE.get(verb, 'it produces no confidence value')
        gate = next((m for m in members if isinstance(m, ConfidenceCheck)), None)
        if gate is not None:
            raise MohioCompileError(
                f"`confidence above` is not available on {verb}: {why}. It was accepted here "
                f"and never consulted -- the number you wrote could not change what the block "
                f"did. A confidence gate belongs on ai.decide or ai.rank, which produce a real "
                f"confidence value.",
                line=getattr(gate, 'line', None) or line)
        if gate_only:
            return
        nc = next((m for m in members if isinstance(m, NotConfidentBlock)), None)
        if nc is not None:
            raise MohioCompileError(
                f"`not confident` is not available on {verb}: {why}, so there is no confidence "
                f"to fall short of and this block could never run. It is the complement of a "
                f"confidence gate, and belongs on ai.decide or ai.rank. To handle {verb} "
                f"failing, use `on.failure`.",
                line=getattr(nc, 'line', None) or line)

    def _refuse_when_on_ai_block(self, verb, members, line):
        """`when` on an AI block. The shared result_handlers spec says a block carries exactly
        ONE conditional set (`when* otherwise?`). On an AI block that set is already spoken
        for: the condition IS confidence, so `not confident` is the case that matched and
        `otherwise` is its fallback. A user-written `when` would be a second conditional set in
        a stage that already has one, and it parsed while never running -- measured 2026-09-02,
        `when true` printed nothing while `otherwise` fired. Refuse it and name the form that
        works, verified by running: `check <name>` after the block."""
        members = self._scan_members(members)
        w = next((m for m in members if type(m).__name__ == 'CheckWhen'), None)
        if w is None:
            return
        # A confidence gate written AFTER the handlers lands here rather than as a gate,
        # because handlers are structurally last now. Saying "`when` is not available" to
        # someone who wrote `check confidence above` would be a true statement about the wrong
        # thing -- name the real cause and the fix instead.
        # Detected by SHAPE, not by the word: `check confidence above 0.85` in this position
        # parses with `confidence` absorbed by the CHECK and only `above 0.85` reaching the
        # handler, so the word is not in the node to look for. What is left is the bare
        # `above <value>` form of check_when, in a block that has no confidence gate -- which
        # together is the misplaced gate and nothing else.
        # CheckWhen.condition is one of "when" | "above" | "below" | ... and is always set by
        # the transformer, so it is read directly rather than through a defaulted getattr --
        # a `getattr(..., '')` here was flagged by the silent-shape ratchet as a silent default,
        # correctly: it would have hidden a renamed field instead of failing.
        _bare_above = str(w.condition).lower() in ('above', 'below')
        _has_gate = any(isinstance(m, ConfidenceCheck) for m in members)
        if _bare_above and not _has_gate:
            raise MohioCompileError(
                f"The confidence gate is written `confidence above <n>` (no `check`) and must "
                f"come BEFORE the handlers in {verb}, with the "
                f"block's other clauses (weigh, ai.audit). Written after `not confident` / "
                f"`on.failure` it is no longer read as the confidence gate at all, because "
                f"handlers close the block -- the same ordering every other verb block "
                f"already uses. Move the line up with the rest of the clauses.",
                line=getattr(w, 'line', None) or line)
        raise MohioCompileError(
            f"`when` is not available inside {verb}. The condition stage of an AI block is "
            f"confidence itself: `not confident` is the case that fires below the gate, and "
            f"`otherwise` is the confident path. To branch on the RESULT, run the block and "
            f"test the value it binds -- run the block, then `check <name>` with its own "
            f"`when` / `otherwise`, which is the documented form and does work.",
            line=getattr(w, 'line', None) or line)

    def _split_shape_tables(self, fields):
        """Turn a flat field list into a real table/field HIERARCHY, by SOURCE ORDER.

        PHASE 2 of the recovered shape model, and its single most important structural
        requirement: `users as table` must open a GENUINE field scope, not decorate a flat list.
        `db.users.email` and `db.orders.email` are two different fields that share a name, and
        the hierarchy is the only thing keeping them distinct. Flat here means the collision bug.

        DONE IN THE TRANSFORMER, NOT THE GRAMMAR, and that is the design decision worth keeping.
        The grammar is newline-blind and has no indentation tokens, so expressing "these fields
        belong to that table" as a nested grammar rule (`table_decl: NAME AS TABLE shape_field*`)
        would make every field after a table line parseable BOTH as the table's and as the
        shape's own -- the unbounded-body ambiguity that has produced silent mis-grouping three
        times in this codebase already. Earley would pick one on grounds unrelated to intent.
        Source ORDER carries the answer unambiguously and the AST has it: a field belongs to the
        most recent table line above it. No ambiguity to resolve, so none can be resolved wrongly.

        ADDITIVE BY CONSTRUCTION: a shape with no `as table` line returns its fields untouched
        and an empty table map, which is byte-identical to what every existing program gets. The
        MVP is the minimum valid expression of this model, not a legacy form.
        """
        from mohio_ast import ShapeTable
        loose, tables, current = [], {}, None
        for f in fields:
            if str(getattr(f, 'type_name', '') or '').lower() == 'table':
                name = str(getattr(f, 'name', '') or '')
                # A table declared twice in ONE shape is the same collision as two shapes
                # declaring it, caught here because this is where both names are in hand.
                if name in tables:
                    raise MohioCompileError(
                        f"This shape declares the table `{name}` twice. A table name is "
                        f"declared once; the second line silently replaced the first, so every "
                        f"field under the first was lost. Keep one `{name} as table` and put "
                        f"its fields under it.",
                        line=getattr(f, 'line', None))
                current = ShapeTable(name=name, fields=[],
                                     line=getattr(f, 'line', 0) or 0)
                tables[name] = current
                continue
            if current is not None:
                current.fields.append(f)
            else:
                loose.append(f)
        # ONE FIELD, ONE LINE, within its scope (T1-SHAPE-MOD-SILENT, RULED by Ron 2026-10-23). Two lines
        # declaring one field in one scope kept the first type and dropped the second without a word.
        # Two tables may each have their own `id`; that is two scopes, so it is not this.
        for scope, members in [("this shape", loose)] + [(f"table `{t}`", tb.fields) for t, tb in tables.items()]:
            first = {}
            for f in members:
                written = str(getattr(f, 'name', '') or '')
                if written in first:
                    raise MohioCompileError(
                        f"Line {getattr(f, 'line', 0) or '?'}: {scope} declares the field `{written}` twice, on "
                        f"line {first[written] or '?'} and line {getattr(f, 'line', 0) or '?'}. A field is "
                        f"declared once, so one of the two would be used and the other ignored without a word "
                        f"(a field declared `as int` and then `as text` kept `int`). Keep the line you mean and "
                        f"remove the other.",
                        line=getattr(f, 'line', 0) or 0)
                first[written] = getattr(f, 'line', 0) or 0
        return loose, tables

    def _refuse_two_shape_fields_on_one_line(self, fields):
        """A shape line declares ONE field, so a modifier cannot attach to a phantom.

        Q459 / FORK-6 / Q308, and it silently disarmed the strongest claim in the product.
        `shape_field` is `(NAME | TYPE_NAME) ("." NAME)? (AS type_name)? shape_field_mod*` and the
        grammar is NEWLINE-BLIND, so a bare word becomes a SECOND field and every modifier after
        it attaches to that second field instead of the one the author meant. AST-dumped before
        fixing, 2026-09-03:

            email as text [pii] purpose "billing"   ->  1 field: email  [tag, purpose]   CORRECT
            email [pii] purpose "billing"           ->  1 field: email  [tag, purpose]   CORRECT
            email text [pii] purpose "billing"      ->  2 fields: email []  +  text [tag, purpose]
            email text pii purpose "billing"        ->  3 fields: email []  +  text []  +  pii [purpose]
            foo bar baz            (control)        ->  3 fields

        In the third and fourth spellings `email` carries NO tag and NO purpose. Purpose
        limitation is enforced at runtime with taint propagation and it is the strongest claim
        this project makes; it worked in one spelling and vanished in the others, with `mio check`
        reporting no errors for all four. That is the claim failing in front of the person testing
        it, which is why this refuses rather than warns.

        REFUSED BY LINE, NOT BY WORD, the same discriminator the save_field fix uses. Refusing the
        bare words would be a false-refusal machine, because `text`, `pii`, `method` and their
        kin are all legitimate FIELD NAMES on their own line. The signal is that one line declared
        more than one field, which the grammar cannot see and every AST node carries.

        ZERO corpus files declare two fields on one shape line (measured before landing). The one
        place in the repo that did was the grammar gate's own `shape InvoiceDownload / method GET`
        -- and a shape field named `method` is consumed by NOTHING, so that line enforced nothing
        either. It is now a refusal case in the gate rather than a passing one.
        """
        by_line = {}
        for f in fields:
            # A COMMA GROUP IS THE ONE LEGITIMATE WAY to put several fields on one line, and
            # it is the form this guard was written before there was one. Skipped by the flag
            # the transformer sets, not by re-reading the source: by the time the guard runs,
            # `a, b, c as text` and `a b c as text` are the same three fields on the same line,
            # and only the flag still knows which was written.
            if getattr(f, 'grouped', False):
                continue
            ln = getattr(f, 'line', None)
            if ln:
                by_line.setdefault(ln, []).append(f)
        for ln, group in sorted(by_line.items()):
            if len(group) < 2:
                continue
            names = [str(getattr(g, 'name', '?')) for g in group]
            # A LINE THAT STARTS WITH `as` IS NOT A TWO-FIELD LINE, it is a shape that was
            # written without a name. `shape / email as text` parses as a shape NAMED `email`
            # whose first body line is `as text`, so this guard fires and, left alone, reports
            # "declares 2 fields at once: `as`, `text`" -- true of the parse tree and useless to
            # the person reading it. An unnamed shape is legal only when its content is all
            # tables (they are reached through `db.`); anything else needs a name to be reached
            # through `sh.` at all, so that is what the message says.
            if names and names[0] == 'as':
                raise MohioCompileError(
                    f"Line {ln} begins with `as`, which means the shape above it has no name. A "
                    f"shape can go unnamed only when everything in it is a table, because a "
                    f"table is reached through `db.<table>` and the shape's own name is never "
                    f"used. This one declares an ordinary field, which is reached through "
                    f"`sh.<Name>`: give the shape a name.",
                    line=ln)
            carriers = [n for n, g in zip(names, group)
                        if (getattr(g, 'modifiers', None) or [])]
            lost = names[0]
            detail = ""
            if carriers and carriers[0] != lost:
                detail = (f" Everything after `{names[1]}` attached to `{carriers[0]}`, so "
                          f"`{lost}` was left with none of it.")
            # NEVER POINT AT A FORM THAT DOES NOT WORK. `method GET` splits the same way as
            # `email text`, but `GET` is not a type, so suggesting `method as GET` would hand
            # the reader a line that fails on the next run. The `as` repair is offered ONLY when
            # the second word really is a type.
            from mohio_reachability import _KNOWN_TYPES as _TYPES
            _second = names[1]
            _fix = ""
            if _second.lower() in _TYPES:
                _fix = (f" If `{_second}` was meant as the TYPE of `{lost}`, write "
                        f"`{lost} as {_second}` -- the type needs `as`.")
            raise MohioCompileError(
                f"Line {ln} declares {len(group)} fields at once: "
                + ", ".join(f"`{n}`" for n in names)
                + f". A shape line declares ONE field." + detail + _fix
                + f" If `{_second}` was meant as a tag, write it in brackets (`[{_second}]`). "
                + f"If they are genuinely separate fields, put them on separate lines.",
                line=ln)

    def _refuse_two_fields_on_one_line(self, fields, verb):
        """Two fields on ONE line is never a thing anyone meant to write.

        THE BOGUS-COLUMN CLASS (FORK-6 / Q308 root). `save_field` is
        `(NAME | TYPE_NAME) value_expr` and the grammar is NEWLINE-BLIND, so two fields on one
        line are indistinguishable from two fields on two lines. AST-dumped 2026-09-03:

            st "ZZZ" allowed "c"   ->  save_field[st, "ZZZ"]  +  save_field[allowed, "c"]
            age 15 min 13          ->  save_field[age, 15]    +  save_field[min, 13]

        Both wrote REAL GARBAGE COLUMNS to a real database, silently: a developer reaching for
        a shape modifier on a write got a column called `allowed` or `min` instead, and nothing
        said so. Same root as `save ... as sh.X` producing a column called `as` (fixed run 4)
        and the shape-body `email text [pii]` case.

        REFUSED BY LINE, NOT BY NAME, and that distinction is the whole design. Refusing the
        modifier WORDS would be a false-refusal machine: `status`, `format`, `label`, `range`,
        `default` and `pattern` are all ordinary, legitimate column names, and a language that
        refused `status "shipped"` on a write would be broken in a more annoying way than the
        bug it fixed. The real signal is the LINE, which the grammar cannot see and the AST can:
        every node carries one. A field on its own line is always fine, whatever it is called.

        This does NOT close the general newline-blindness of block bodies -- a bare `foo bar
        baz` still breaks its enclosing block (loudly, with an unmatched-closer error). That is
        a grammar-level change with a large blast radius and it is named as a queued item, not
        built mid-run.
        """
        by_line = {}
        for f in fields:
            # A COMMA GROUP IS THE ONE LEGITIMATE WAY to put several fields on one line, and
            # it is the form this guard was written before there was one. Skipped by the flag
            # the transformer sets, not by re-reading the source: by the time the guard runs,
            # `a, b, c as text` and `a b c as text` are the same three fields on the same line,
            # and only the flag still knows which was written.
            if getattr(f, 'grouped', False):
                continue
            ln = getattr(f, 'line', None)
            if ln:
                by_line.setdefault(ln, []).append(f)
        for ln, group in sorted(by_line.items()):
            if len(group) < 2:
                continue
            names = [str(getattr(g, 'name', '?')) for g in group]
            raise MohioCompileError(
                f"Line {ln} sets {len(group)} fields at once: "
                + ", ".join(f"`{n}`" for n in names)
                + f". {'An' if verb[0] in 'aeiou' else 'A'} `{verb}` takes ONE field per "
                + f"line, so this wrote "
                + f"`{names[1]}` as a column of its own rather than doing what it looks like "
                + f"it does. If `{names[1]}` was meant as a rule about `{names[0]}`, that "
                + f"belongs on the shape that declares the field, not on the write. If both "
                + f"are genuinely fields, put them on separate lines.",
                line=ln)

    def _refuse_repeated_field(self, fields, verb):
        """ONE FIELD, ONE LINE, in a write or a call (the last-wins sweep, 2026-11-17). Measured through
        `mio run`: a `save`, `update`, `save or update` or `upsert` naming one field twice stored the
        last value, and a `call` naming one argument twice passed the last, each without a word. A
        write's `match` is not a field line, so matching a field and setting it is unaffected."""
        _refuse_repeated_line(f"this `{verb}`",
                              [(str(getattr(f, 'name', '') or ''), getattr(f, 'line', 0) or 0)
                               for f in fields if str(getattr(f, 'name', '') or '')])

    def _flatten_result_handlers(self, body: list) -> list:
        """Replace a `result_handlers` wrapper in an AI block's body with its handlers.

        The AI blocks took their handlers from the shared `result_handlers` rule on
        2026-09-02, so that `on.failure` sits in the same place and means the same thing on an
        ai.decide as on a save (Ron's ruling: one word, one job, different context). That put a
        wrapper Tree where the interpreter expects handler nodes in `body` -- every AI lookup
        is `next(b for b in node.body if isinstance(b, NotConfidentBlock))` and the same for
        OnFailure. Flattening here keeps the AST shape exactly as it was, so the migration is
        grammar-only and no interpreter path changes.

        Found by the silent-no-op lint, which reported the raw Tree surviving into
        AiAgentBlock.body[0] -- the gate catching an unconverted node is precisely the class it
        exists for, and it caught this one the same hour it was introduced.
        """
        out = []
        for c in body:
            if _is_tree(c, 'result_handlers'):
                out.extend(c.children)
            else:
                out.append(c)
        return out

    # -- DECLARATIONS -----------------------------------------

    def declaration(self, children):
        return children[0]

    def respond_as_stmt(self, children):
        # respond as "json" | "xml" | "html" | "application/xml"  -- document-level
        # default response format. A per-response `give back X as Y` overrides it.
        from mohio_ast import RespondAsStmt
        raw = next((str(c).strip('"').strip() for c in children
                    if isinstance(c, Token) and c.type == 'STRING'), 'text/html')
        ct = {'json': 'application/json', 'xml': 'application/xml',
              'html': 'text/html', 'text': 'text/plain', 'csv': 'text/csv'}.get(raw.lower(), raw)
        return RespondAsStmt(content_type=ct)

    # The units `keep for` can be held in seconds. A month or a year has no fixed length and a
    # millisecond keeps nothing worth replaying, so those leave keep_seconds None and check refuses.
    _KEEP_FOR_SECONDS = {'second': 1, 'seconds': 1, 'minute': 60, 'minutes': 60, 'hour': 3600,
                         'hours': 3600, 'day': 86400, 'days': 86400, 'week': 604800, 'weeks': 604800}

    @v_args(meta=True)
    def idempotent_decl(self, meta, children):
        # once per request.header "Idempotency-Key" (keep for N unit)?  (T1-ROUTE-IDEMPOTENCY)
        from mohio_ast import IdempotentDecl
        source, header = None, ""
        src = next((c for c in children if isinstance(c, Tree) and c.data == 'verify_source'), None)
        for cc in (src.children if src is not None else ()):
            if isinstance(cc, Token) and cc.type == 'STRING':
                header = str(cc).strip('"')
            elif not isinstance(cc, Token):
                source = cc
        dur = next((c for c in children if isinstance(c, DurationExpr)), None)
        decl = IdempotentDecl(source=source, header=header, line=getattr(meta, 'line', 0) or 0)
        if dur is not None:
            unit = str(dur.unit or '').strip().lower()
            decl.keep_count = dur.count
            decl.keep_unit = unit
            decl.keep_written = " ".join(str(p) for p in (dur.count, dur.unit) if p not in (None, ""))
            per = self._KEEP_FOR_SECONDS.get(unit)
            if per is not None and isinstance(dur.count, (int, float)):
                decl.keep_seconds = int(dur.count * per)
        return decl

    @v_args(meta=True)
    def not_idempotent_decl(self, meta, children):
        # not idempotent reason "<why>"  (sector-automatic idempotency's opt-out)
        from mohio_ast import NotIdempotentDecl
        why = next((str(c)[1:-1] for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        return NotIdempotentDecl(reason=why, line=getattr(meta, 'line', 0) or 0)

    def sector_decl(self, children):
        # children: [SECTOR, sector_name]. sector_name is SECTOR_SEG ("." SECTOR_SEG)*
        # -- join the segments into a dotted string (e.g. financial.banking.retail)
        # rather than leaving an unresolved Tree, which broke the warning and any
        # logic that reads the sector name.
        # The name is the sector_name tree, found by what it is: a trailing label (TAG_REF) can now
        # follow it, and it refuses (`[important]` on a security line, or any other label).
        _journey_line_label(children, 'sector:', _line(children[0]) if children else 0)
        type_node = next((c for c in children if isinstance(c, Tree)
                          and str(getattr(c, 'data', '')) == 'sector_name'), children[-1])
        if isinstance(type_node, Tree) and str(getattr(type_node, 'data', '')) == 'sector_name':
            segs = [str(t) for t in type_node.children
                    if isinstance(t, Token) and t.type == 'SECTOR_SEG']
            sector = '.'.join(segs)
        elif isinstance(type_node, str):
            sector = type_node
        else:
            sector = _token_str(type_node)
        return SectorDecl(sector=sector)

    def framework_decl(self, children):
        # children: [FRAMEWORK, framework_name]. Same segment-joining as sector_decl above --
        # framework_name reuses SECTOR_SEG, so a dotted sub-profile (`mobile.ios`) arrives as
        # separate tokens and must be rejoined here. Leaving it as an unresolved Tree is exactly
        # what broke sector's warning path once; do not repeat it.
        node = children[-1]
        if isinstance(node, Tree) and str(getattr(node, 'data', '')) == 'framework_name':
            segs = [str(t) for t in node.children
                    if isinstance(t, Token) and t.type == 'SECTOR_SEG']
            framework = '.'.join(segs)
        elif isinstance(node, str):
            framework = node
        else:
            framework = _token_str(node)
        # An unknown value is refused HERE, at transform time, so `mio check` reports it
        # instead of the first request discovering it. A declared-but-unbuilt framework
        # (mobile/desktop/...) is deliberately NOT refused here -- it is valid to declare and
        # fails loud at serve time, which is a different situation and must read differently.
        from mohio_framework import is_known, unknown_value_message
        if framework and not is_known(framework):
            raise MohioCompileError(unknown_value_message(framework))
        return FrameworkDecl(framework=framework)

    def connect_decl(self, children):
        # CONNECT NAME AS conn_access? NAME FROM (ENV_REF | SECRET_REF)
        # The grammar embeds ENV_REF/SECRET_REF as raw terminals directly in this rule
        # rather than routing through the separate env_ref/secret_ref sub-rules (which
        # DO build a real EnvRef/SecretRef below) -- so both arrive here as plain Lark
        # Tokens, not transformed nodes. `value = [c for c in children if not
        # isinstance(c, Token)]` was therefore always empty and `source` was always
        # None, for every connect declaration ever parsed, regardless of driver.
        # Verified live: node.source was None even for `connect db as sqlite from
        # env.DATABASE_URL`, the canonical example. Build the same EnvRef/SecretRef
        # shape env_ref/secret_ref build, from the raw token, so source is finally real.
        tokens = [c for c in children if isinstance(c, Token)]
        name_tokens = [t for t in tokens if t.type == 'NAME']
        alias = str(name_tokens[0]) if len(name_tokens) > 0 else ""
        driver = str(name_tokens[1]) if len(name_tokens) > 1 else ""
        # The access mode was parsed and then dropped on the floor -- ConnectDecl had no field
        # for it. Carry it so the enforcement the design locked can actually see it.
        # `conn_access` is a RULE, so its token arrives nested in that subtree rather than as
        # a direct child -- reading only the direct tokens found nothing and quietly left the
        # mode empty, which is how this stayed invisible.
        _acc = ""
        for _c in children:
            for _t in ([_c] if isinstance(_c, Token) else
                       (getattr(_c, 'children', []) if _is_tree(_c, 'conn_access') else [])):
                if isinstance(_t, Token) and _t.type in (
                        'CONN_READONLY', 'CONN_WRITEONLY', 'CONN_READWRITE'):
                    _acc = str(_t)
        env_tok = next((t for t in tokens if t.type == 'ENV_REF'), None)
        secret_tok = next((t for t in tokens if t.type == 'SECRET_REF'), None)
        if env_tok is not None:
            source = EnvRef(key=str(env_tok).replace('env.', ''))
        elif secret_tok is not None:
            source = SecretRef(key=str(secret_tok).replace('secret.', ''))
        else:
            # Defensive only -- FROM (ENV_REF | SECRET_REF) is not optional in the
            # grammar, so this should be unreachable from any real parse.
            source = None
        # T1-RUN3-CONNECTION-HANDLER (2026-08-19): additive `(result_handlers closer)?`,
        # same shared choke point every verb block uses (see result_handlers's own
        # transformer method). A bare one-liner (no handlers_node) is untouched.
        _open_tok = next((c for c in children if isinstance(c, Token) and c.type == 'CONNECT'), None)
        _open_line = _line(_open_tok)
        handlers_node = next((c for c in children
                              if _is_tree(c, 'result_handlers')), None)
        handlers = []
        if handlers_node is not None:
            handlers = [c for c in handlers_node.children
                        if isinstance(c, (OnFailure, OnSuccess))]
            # connect has a STATE (on.failure/on.success -- did the connection succeed) but
            # no CONDITION (a connection isn't "found" or "empty"), unlike a query verb --
            # so when/otherwise have nothing to branch on here. Rather than silently
            # accepting and never dispatching them (the exact disease this session's other
            # fixes close), fail loud at check-time, naming the real reason.
            _bad = next((c for c in handlers_node.children
                        if isinstance(c, (CheckWhen, OtherwiseClause))), None)
            if _bad is not None:
                raise MohioCompileError(
                    "connect only has on.failure/on.success (a connection either succeeds or "
                    "it doesn't) -- when/otherwise have no result to branch on here, unlike a "
                    "query verb's found/empty. Use on.failure for a connection error.",
                    line=_open_line)
            self._validate_closer('connect', children, _open_line)
        _def_tok = next((t for t in tokens if t.type == 'STRING'), None)
        return ConnectDecl(name=alias, driver=driver, source=source, handlers=handlers,
                           access=_acc, line=_open_line,
                           default=(_mohio_decode_string(str(_def_tok)) if _def_tok is not None
                                    else None))

    # ── mioconnect declaration ──────────────────────────────────
    # Each body/op-body alias returns a tagged tuple; the parent decl /
    # operation collects them. Keeps dispatch unambiguous after Lark
    # filters the keyword literals ("address", "auth", "path", ...).
    def mc_address(self, children):
        val = next((c for c in children if not isinstance(c, Token)), None)
        return ('address', val, self._first_line(children))

    # Each `auth` line is ('auth', kind, header name, value, second value, line): the header it sets,
    # so the declaration can hold every line and refuse one header named twice.
    @staticmethod
    def _first_line(children):
        for c in children:
            ln = c.line if isinstance(c, Token) else getattr(c, 'line', None)
            if ln:
                return ln
        return 0

    def mc_auth_key(self, children):
        val = next((c for c in children if not isinstance(c, Token)), None)
        return ('auth', 'key', 'Authorization', val, None, self._first_line(children))

    def mc_auth_bearer(self, children):
        val = next((c for c in children if not isinstance(c, Token)), None)
        return ('auth', 'bearer', 'Authorization', val, None, self._first_line(children))

    def mc_auth_basic(self, children):
        vals = [c for c in children if not isinstance(c, Token)]
        return ('auth', 'basic', 'Authorization', vals[0] if vals else None,
                vals[1] if len(vals) > 1 else None, self._first_line(children))

    def mc_auth_header(self, children):
        name_tok = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        val = next((c for c in children if not isinstance(c, Token)), None)
        hname = str(name_tok).strip('"') if name_tok else ""
        return ('auth', 'header', hname, val, None, self._first_line(children))

    def mc_header(self, children):
        # header "Name" value  (T1-HEADER-SURFACE-UNIFY): the name is the first child, the value the last
        name_tok = children[0] if children else None
        hname = str(name_tok).strip('"') if name_tok is not None else ""
        val = children[-1] if len(children) > 1 else None
        return ('header', hname, val, self._first_line(children))

    def mc_webhook(self, children):
        # ACCEPTED BUT NEVER EXECUTED, so refused rather than warned (RULED by Ron, 2026-10-05):
        # nothing stores or uses a mioconnect `webhook` line, so a program that declares one
        # believes a receiver exists when it does not.
        val = next((c for c in children if not isinstance(c, Token)), None)
        raise MohioCompileError(
            f"line {getattr(val, 'line', None) or '?'}: `webhook` inside a mioconnect is declared "
            f"in the grammar but not built in this release; nothing would receive the provider's "
            f"calls. Receive them with a handler that verifies the sender instead, for example "
            f"`listen for sh.Event at /webhooks/stripe` with `verify signature using env.STRIPE_SECRET`.",
            line=getattr(val, 'line', None))

    _MC_UNIT_SECONDS = {'millisecond': 0.001, 'milliseconds': 0.001, 'ms': 0.001,
                        'second': 1, 'seconds': 1, 'minute': 60, 'minutes': 60,
                        'hour': 3600, 'hours': 3600, 'day': 86400, 'days': 86400,
                        'week': 604800, 'weeks': 604800}

    def _mc_seconds(self, children):
        """`timeout 10 seconds` as a number of seconds, so the runtime has a real value to pass to
        every outbound call (it used to keep the raw parse tree, which nothing could run)."""
        num = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        unit_tree = next((c for c in children if _is_tree(c, 'time_unit')), None)
        unit = ''
        if unit_tree is not None:
            unit = ' '.join(str(t) for t in unit_tree.children).strip().lower()
        mult = self._MC_UNIT_SECONDS.get(unit)
        if num is None or mult is None:
            raise MohioCompileError(
                f"line {_line(num) if num is not None else '?'}: a mioconnect `timeout` needs a "
                f"number and a unit of seconds, minutes or hours, for example `timeout 10 seconds`; "
                f"`{unit}` is not one Mohio can wait for.", line=_line(num) if num is not None else None)
        secs = float(str(num)) * mult
        if secs <= 0:
            raise MohioCompileError(
                f"line {_line(num)}: a mioconnect `timeout` must be longer than zero; write how long "
                f"to wait, for example `timeout 10 seconds`.", line=_line(num))
        return secs

    def mc_timeout(self, children):
        return ('timeout', self._mc_seconds(children), self._first_line(children))

    def mc_retry(self, children):
        num = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        return ('retry', _whole_number(num, 'retry', 'retry 3') if num else None, self._first_line(children))

    def mc_op_path(self, children):
        s = next((c for c in children if isinstance(c, Token)), None)
        return ('path', str(s).strip('"') if s else "", self._first_line(children))

    def mc_op_sends(self, children):
        s = next((c for c in children if isinstance(c, Token)), None)
        return ('sends', str(s) if s else None, self._first_line(children))

    def mc_op_returns(self, children):
        s = next((c for c in children if isinstance(c, Token)), None)
        return ('returns', str(s) if s else None, self._first_line(children))

    def mc_op_method(self, children):
        s = next((c for c in children if isinstance(c, Token)), None)
        return ('method', str(s).upper() if s else "POST", self._first_line(children))

    def mc_op_timeout(self, children):
        return ('timeout', self._mc_seconds(children), self._first_line(children))

    def mc_op_outcome_from(self, children):
        # outcome from findCharge: the lookup the reconciler asks about a call left unknown
        s = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        return ('outcome_from', str(s) if s else None, self._first_line(children))

    def mioconnect_body(self, children):
        # Unwraps the unaliased alternatives (operation, on_failure_handler)
        # so they reach mioconnect_decl directly.
        return children[0] if children else None

    def mioconnect_operation(self, children):
        from mohio_ast import MioconnectOperation
        name_tok = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        op = MioconnectOperation(name=str(name_tok) if name_tok else "", line=_line(name_tok) if name_tok else 0)
        for c in children:
            if isinstance(c, tuple):
                tag = c[0]
                if   tag == 'path':    op.path = c[1]
                elif tag == 'method':  op.method = c[1]
                elif tag == 'sends':   op.sends_shape = c[1]
                elif tag == 'returns': op.returns_shape = c[1]
                elif tag == 'timeout': op.timeout = c[1]
                elif tag == 'outcome_from':
                    op.outcome_from, op.outcome_line = c[1], c[2] or 0
        _refuse_repeated_line(f"operation `{op.name}`", [(c[0], c[2]) for c in children if isinstance(c, tuple)])
        return op

    def mioconnect_decl(self, children):
        from mohio_ast import MioconnectDecl, MioconnectOperation
        has_as   = any(isinstance(c, Token) and c.type == 'AS'   for c in children)
        has_from = any(isinstance(c, Token) and c.type == 'FROM' for c in children)
        name_toks = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        name  = str(name_toks[0]) if name_toks else ""
        alias = str(name_toks[1]) if (has_as and len(name_toks) > 1) else None
        decl  = MioconnectDecl(name=name, alias=alias)
        children = self._flatten_result_handlers(children)
        if has_from:
            # shorthand: mioconnect Name from value_expr  (source is the lone value node)
            src = next((c for c in children
                        if not isinstance(c, (Token, Closer, tuple, MioconnectOperation))), None)
            decl.source = src
            return decl
        for c in children:
            if isinstance(c, MioconnectOperation):
                decl.operations.append(c)
            elif isinstance(c, (OnFailure, OnSuccess)):
                # T1-RUN3-CONNECTION-HANDLER (2026-08-19): route through the real shared
                # mechanism -- these used to be pure syntax noise here (no dataclass field
                # to hold them), silently discarded. See _exec_MioconnectCall for where
                # they're actually dispatched now.
                decl.handlers.append(c)
            elif isinstance(c, tuple):
                tag = c[0]
                if   tag == 'address':  decl.address = c[1]
                elif tag == 'auth':
                    decl.auth.append(c[1:])
                elif tag == 'header':
                    decl.headers.append(c[1:])
                elif tag == 'timeout':  decl.timeout = c[1]
                elif tag == 'retry':    decl.retry = c[1]
                # webhook: parsed and accepted; no node field in MVP (unrelated to the
                # STATE-channel facade this run closes -- webhook signature verification is
                # its own separate, already-shipped feature elsewhere).
        # ONE HEADER, ONE LINE across the `auth` and the `header` lines alike, in the order written.
        _refuse_duplicate_headers(
            f"connector `{name}`",
            sorted([(hname, ('auth header "%s"' % hname) if kind == 'header' else 'auth ' + kind, line)
                    for kind, hname, _v, _v2, line in decl.auth]
                   + [(hname, 'header "%s"' % hname, line) for hname, _v, line in decl.headers],
                   key=lambda e: e[2] or 0),
            'auth bearer env.PAY_KEY\n        header "Idempotency-Key" env.ORDER_KEY')
        _refuse_repeated_line(
            f"connector `{name}`",
            [(c[0], c[2]) for c in children if isinstance(c, tuple) and c[0] in ('address', 'timeout', 'retry')]
            + [("operation %s" % o.name, o.line) for o in decl.operations]
            + [("on.failure" if isinstance(h, OnFailure) else "on.success", h.line) for h in decl.handlers])
        return decl

    def mioconnect_call(self, children):
        # dotted_name WITH value_expr (AS NAME)?
        from mohio_ast import MioconnectCall, DottedName
        dn = next((c for c in children if isinstance(c, DottedName)), None)
        parts = dn.parts if dn else []
        connector = parts[0] if parts else ""
        operation = ".".join(parts[1:]) if len(parts) > 1 else ""
        payload = None
        result = ""
        phase = 'pre'
        for c in children:
            if isinstance(c, Token) and c.type == 'WITH':
                phase = 'payload'; continue
            if isinstance(c, Token) and c.type == 'AS':
                phase = 'result'; continue
            if c is dn:
                continue
            if phase == 'payload' and payload is None:
                payload = c                      # value_expr — Token (bare NAME) or node
            elif phase == 'result' and isinstance(c, Token) and c.type == 'NAME':
                result = str(c)
        return MioconnectCall(connector=connector, operation=operation,
                              payload=payload, result=result)

    def shape_decl(self, children):
        # SHAPE NAME shape_field* closer
        name_token = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        return self._build_shape(children, str(name_token) if name_token else "",
                                 _line(name_token))

    def shape_decl_unnamed(self, children):
        """`shape / users as table / ...` -- an all-table shape needs no name.

        PHASE 2 ITEM 3. A shape whose content is entirely tables is reached through `db.` in
        every case, so its own name is never written anywhere and requiring one is ceremony.

        The grammar rule swallows the FIRST table line into its own head (`SHAPE NAME AS
        TABLE_KW`) because that is what makes it unambiguous against the named form under a
        newline-blind Earley parser -- see the disambiguator note in mohio.lark. So the first
        table has to be handed back to the field list here before the shared builder runs, and
        the ordinary `<name> as table` path in `_split_shape_tables` takes it from there.
        Rebuilding it rather than special-casing it downstream keeps ONE table-scope mechanism:
        a named and an unnamed shape produce the same node, differing only in the name.
        """
        name_token = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        first = ShapeField(name=str(name_token) if name_token else "",
                           type_name='table', line=_line(name_token))
        return self._build_shape(children, "", _line(name_token), lead=[first])

    def _build_shape(self, children, name, open_line, lead=None):
        # FLATTENED HERE, once. A comma group is a list of ShapeFields and must end up
        # indistinguishable from the same fields written on separate lines, so every consumer
        # downstream keeps working without knowing groups exist.
        fields = list(lead or [])
        for c in children:
            if isinstance(c, ShapeField):
                fields.append(c)
            elif isinstance(c, list) and c and all(isinstance(x, ShapeField) for x in c):
                fields.extend(c)
        self._refuse_two_shape_fields_on_one_line(fields)
        fields, tables = self._split_shape_tables(fields)
        zone_tok = next((c for c in children if isinstance(c, Token) and c.type == 'TAG_REF'), None)
        zone_tag = str(zone_tok).strip('[]').strip() if zone_tok is not None else None
        if zone_tag is None and any(isinstance(c, Token) and c.type == 'SEC_ENCRYPT' for c in children):
            zone_tag = 'encrypt'   # generic zone seal: shape X sec.encrypt
        self._validate_closer('shape', children, open_line)
        if not name and not tables:
            # An unnamed shape is only legal because everything in it is reached through `db.`.
            # Loose fields have no `db.` path, so an unnamed shape holding them would declare
            # something that can never be referred to -- silently, and forever.
            raise MohioCompileError(
                "This shape has no name and declares no table. A shape can go unnamed only when "
                "everything in it is a table, because a table is reached through `db.<table>` "
                "and the shape's own name is never used. Anything else is reached through "
                "`sh.<Name>`, so it needs one: give this shape a name.",
                line=open_line)
        return ShapeDecl(
            name=name,
            fields=fields,
            tables=tables,
            zone_tag=zone_tag,
            line=open_line,
        )

    def shape_body(self, children):
        # shape_body: shape_field | "retain" FOR duration_expr
        # The grammar wraps every field in a shape_body node. Without this
        # passthrough the ShapeField stays nested one level deep and
        # shape_decl's field filter never sees it (fields come out empty).
        # Bubble the ShapeField up; a non-field body (retain) passes through
        # untouched and is ignored by shape_decl's field filter.
        for c in children:
            if isinstance(c, ShapeField):
                return c
            # A comma group arrives as a LIST of ShapeFields. Passed straight through; the
            # flattening happens once, in _build_shape.
            if isinstance(c, list) and c and all(isinstance(x, ShapeField) for x in c):
                return c
        return children[0] if len(children) == 1 else children

    def _shape_field_parts(self, children):
        """The pieces every shape field is built from, however many names it carries."""
        name_tokens = [c for c in children
                       if isinstance(c, Token) and c.type in _FIELD_NAME_TOKENS]
        type_node = _first_tree(children, 'type_name')
        type_name = _token_str(type_node) if type_node else None
        self._field_element_type = (getattr(getattr(type_node, 'meta', None), 'element_type', None)
                                    if type_node is not None else None)
        # FLATTENED, because a multi-tag `[phi, pci]` arrives as a LIST of modifiers. A filter
        # that only accepted single modifiers would drop that list on the floor without a word,
        # which for a classification is the silent compliance leak this file warns about a few
        # lines down: the field would read as classified and carry nothing.
        mods = []
        for c in children:
            if isinstance(c, ShapeFieldModifier):
                mods.append(c)
            elif isinstance(c, list) and c and all(isinstance(x, ShapeFieldModifier) for x in c):
                mods.extend(c)
        # ONE VALUE, ONE MODIFIER (T1-SHAPE-MOD-SILENT, RULED by Ron 2026-10-23 for 6.0.1). A field has
        # one default, one range, one format: written twice, one silently won (two defaults kept the
        # last, two ranges dropped the first). A tag or a purpose may be written more than once and
        # each one counts, so those are not here.
        seen = set()
        for m in mods:
            kind = m.modifier_type
            if kind not in _ONE_VALUE_MODIFIERS:
                continue
            if kind in seen:
                line = _line(name_tokens[0]) if name_tokens else 0
                field = str(name_tokens[0]) if name_tokens else "this field"
                raise MohioCompileError(
                    f"Line {line or '?'}: field `{field}` has `{kind}` twice. A field holds one `{kind}`, so "
                    f"one of the two would be used and the other ignored without a word. Keep the one you mean, "
                    f"for example:\n        {field} as {type_name or 'text'} {kind} ...",
                    line=line or 0)
            seen.add(kind)
        return name_tokens, type_name, mods

    def _make_shape_field(self, tok, type_name, mods, grouped):
        # A FRESH COPY OF EVERY MODIFIER PER FIELD. Sharing one list would make two fields
        # point at the same objects, so anything that later annotated a modifier in place
        # would silently annotate its siblings too.
        return ShapeField(
            name=str(tok) if tok is not None else "",
            type_name=type_name,
            element_type=getattr(self, '_field_element_type', None),
            modifiers=[_copy.copy(m) for m in mods],
            grouped=grouped,
            line=_line(tok),
        )

    def shape_field(self, children):
        """ONE field. A dotted name (`mfa.verified`) is still one field, named by its first part.

        This is the rule a comma group is deliberately NOT folded into. A dotted name also puts
        two NAME tokens on this line, so a version of this method that counted tokens to decide
        "is this a group" read `mfa.verified as boolean` as two fields and, because a group is
        exempt from the two-fields-on-one-line guard, let it through. Measured against HEAD,
        which returns exactly one field here. The comma form has its own grammar alternative
        and its own method below, so nothing has to be inferred from a count.
        """
        name_tokens, type_name, mods = self._shape_field_parts(children)
        # A DOTTED NAME IS REFUSED (0z32, RULED by Ron 2026-12-01). It declared a field named by its
        # first part and dropped the rest without a word, so a request sending `mfa.verified` never
        # reached it. What a dotted name should mean is not designed; until it is, it is refused.
        if len(name_tokens) > 1:
            self._refuse_dotted_field(name_tokens, type_name)
        # `color.allowed red, blue` with no field of its own declared an EMPTY field and dropped the
        # values (0z32, the sibling). The values belong on the field's own line.
        if any(isinstance(c, Token) and c.type == 'ALLOWED' for c in children):
            self._refuse_allowed_without_field(name_tokens, children)
        field = str(name_tokens[0]) if name_tokens else ''
        for m in mods:
            if getattr(m, '_status_line', None) and field != 'status':
                vals = ", ".join(str(v) for v in (m.value or []))
                raise MohioCompileError(
                    f"Line {m._status_line}: `status.allowed` gives allowed values to the field `status`, but the "
                    f"field it follows is `{field}`, so the values would land on `{field}` without a word. Write "
                    f"the values on the field they belong to, after its type:\n"
                    f"        status as text allowed {vals}",
                    line=m._status_line, code='shape_status_allowed_misplaced')
        return self._make_shape_field(name_tokens[0] if name_tokens else None, type_name, mods, False)

    def _refuse_dotted_field(self, name_tokens, type_name):
        written = ".".join(str(t) for t in name_tokens)
        joined = str(name_tokens[0]) + "".join(str(t)[:1].upper() + str(t)[1:] for t in name_tokens[1:])
        line = _line(name_tokens[0]) or 0
        raise MohioCompileError(
            f"Line {line or '?'}: the shape field `{written}` has a dot in its name. A shape field name is one "
            f"word, and a dot does not declare a nested field: this line would declare a field named "
            f"`{name_tokens[0]}` and drop `.{'.'.join(str(t) for t in name_tokens[1:])}` without a word. Name "
            f"the field as one word:\n"
            f"        {joined} as {type_name or 'text'}",
            line=line, code='shape_field_dotted_name')

    def _refuse_allowed_without_field(self, name_tokens, children):
        name = str(name_tokens[0]) if name_tokens else 'field'
        tree = _first_tree(children, 'allowed_list')
        vals = ", ".join(str(t) for t in (tree.children if tree is not None else []) if isinstance(t, Token))
        line = _line(name_tokens[0]) if name_tokens else 0
        raise MohioCompileError(
            f"Line {line or '?'}: `{name}.allowed {vals}` declares no field. A field takes its allowed values on "
            f"its own line, after its type, and this line would declare an empty `{name}` and drop the values "
            f"without a word. Write:\n"
            f"        {name} as text allowed {vals}",
            line=line or 0, code='shape_allowed_without_field')

    def field_status_allowed_mod(self, children):
        """`status.allowed a, b` on the line under a `status` field: that field's allowed values.

        Its own name, so the field above can tell it from a bare `allowed` (the `status.` is dropped
        from the tree). `shape_field` refuses it under any field not named `status`, and a bare `as`
        as its first value is a dotted field name in disguise (`status.allowed as boolean`), which it
        never meant."""
        tree = _first_tree(children, 'allowed_list')
        toks = [t for t in (tree.children if tree is not None else []) if isinstance(t, Token)]
        kw = next((c for c in children if isinstance(c, Token) and c.type == 'ALLOWED'), None)
        line = _line(kw) or 0
        if toks and toks[0].type == 'NAME' and str(toks[0]) == 'as':
            raise MohioCompileError(
                f"Line {line or '?'}: the shape field `status.allowed` has a dot in its name. A shape field name "
                f"is one word, and `status.allowed` is the line that gives a `status` field its allowed values, "
                f"so this line would hand the word `as` to the field above as an allowed value. Name the field "
                f"as one word:\n"
                f"        statusAllowed as <type>",
                line=line, code='shape_field_dotted_name')
        mod = self.shape_field_mod(children)
        mod._status_line = line
        return mod

    def shape_field_group(self, children):
        """Several fields sharing everything written after them.

        `a, b, c as text [phi]` declares three fields, all text, ALL classified. The modifiers
        are COPIED onto each field rather than shared, and that is the load-bearing part: a
        modifier that bound to the last name only would be a silent compliance leak for every
        safety-carrying modifier there is, since `never store`, `sec.encrypt` and a class tag
        would silently protect one field out of three while reading as though they protected all
        of them.

        Returns a LIST. `shape_body` passes it through and `_build_shape` flattens, so a group
        is exactly the same downstream as the same fields written on separate lines.
        """
        name_tokens, type_name, mods = self._shape_field_parts(children)
        # The `status.allowed` line names ONE field; under a group it would copy the values onto every
        # name in it (0z32's sibling, refused rather than guessed).
        for m in mods:
            if getattr(m, '_status_line', None):
                names = ", ".join(str(t) for t in name_tokens)
                vals = ", ".join(str(v) for v in (m.value or []))
                raise MohioCompileError(
                    f"Line {m._status_line}: `status.allowed` gives allowed values to one field, `status`, but the "
                    f"line above it declares {names} together, so the values would land on every one of them "
                    f"without a word. Declare `status` on its own line, with its values after its type:\n"
                    f"        status as text allowed {vals}",
                    line=m._status_line, code='shape_status_allowed_misplaced')
        return [self._make_shape_field(t, type_name, mods, True) for t in name_tokens]

    def field_pad_left(self, children):
        return self._field_pad('pad.left', children)

    def field_pad_right(self, children):
        return self._field_pad('pad.right', children)

    def _field_pad(self, which, children):
        """`value as text pad.left to 5 with "0"` -- an EXISTING transform verb, declared as
        part of the field's description. Carried as (width, fill) so the runtime applies the
        same pad the language already has rather than a second implementation of it."""
        toks = [c for c in children if isinstance(c, Token)]
        num = next((t for t in toks if t.type == 'NUMBER'), None)
        fill_tok = next((t for t in toks if t.type == 'STRING'), None)
        fill = _mohio_decode_string(str(fill_tok)) if fill_tok is not None else (
            str(next((t for t in toks if t.type == 'NUMBER' and t is not num), ' ')))
        return ShapeFieldModifier(modifier_type=which,
                                  value=(_whole_number(num, which, which + ' 10')
                                         if num is not None else 0, fill))

    def shape_field_mod(self, children):
        # Identify the modifier by its leading keyword token and capture its
        # value. The earlier version joined the first two tokens into the key,
        # which swallowed the value of single-keyword modifiers like
        # `label "..."`, `format "..."`, and `default ...`.
        def _clean(tok):
            s = str(tok)
            return s[1:-1] if len(s) >= 2 and s[0] == s[-1] == '"' else s

        toks = [c for c in children if isinstance(c, Token)]
        head = str(toks[0]).lower() if toks else ''

        # two-keyword flags: never store / never log
        if head == 'never' and len(toks) >= 2:
            return ShapeFieldModifier(modifier_type=f"never_{str(toks[1]).lower()}", value=None)

        # allowed <list>: the options live in an allowed_list tree
        allowed_tree = _first_tree(children, 'allowed_list')
        if allowed_tree is not None:
            opts = [_clean(t) for t in allowed_tree.children if isinstance(t, Token)]
            return ShapeFieldModifier(modifier_type='allowed', value=opts)

        # bare flags: required / optional / unique / multiline / multiple
        if head in ('required', 'optional', 'unique', 'multiline', 'multiple'):
            return ShapeFieldModifier(modifier_type=head, value=None)

        # keyword + value(s): label, format, default, threshold, range, ...
        key = 'format' if head in ('format', 'format_kw') else head
        rest = [c for i, c in enumerate(children) if not (i == 0 and isinstance(c, Token))]
        vals = []
        for c in rest:
            if isinstance(c, Token):
                vals.append(_clean(c))
            elif isinstance(c, Literal):
                vals.append(c.value)
            else:
                vals.append(c)
        value = vals[0] if len(vals) == 1 else (vals or None)
        return ShapeFieldModifier(modifier_type=key, value=value)

    def _field_num(self, tok, which):
        s = str(tok).strip()
        try:
            if '.' in s or 'e' in s.lower():
                from decimal import Decimal
                return Decimal(s)                          # exact, like every literal
            return int(s)
        except (ValueError, ArithmeticError):
            raise MohioCompileError(
                f"'{which} {s}' needs a number (for example {which} 5 or {which} 0.01).")

    def field_encrypt_mod(self, children):
        return ShapeFieldModifier(modifier_type='encrypt', value=None)

    def field_no_symbol(self, children):
        """`amount as USD no.symbol` -- the one display choice a money field gets: render the
        bare number and drop the currency symbol. Separators and decimal places stay table-driven
        off the currency code, and the value keeps its code and scale, so a locale service can
        still re-render it later. It is a display directive, not a change to what is stored."""
        return ShapeFieldModifier(modifier_type='no_symbol', value=None)

    def field_tag_mod(self, children):
        """One modifier PER TAG, so `[phi, pci]` is two classifications and not one odd string.

        A field can be genuinely both: an account number is payment data and personal data at the
        same time, and a profile has always been able to say so. Splitting here rather than
        widening what a `tag` modifier means is what keeps every reader of these modifiers
        working unchanged -- each one still asks whether a single modifier names a single
        classification, which is the question all five of them were written to ask.

        The spacing is absorbed by the terminal and stripped again per name, so `[phi,pci]`,
        `[phi, pci]` and `[ phi , pci ]` produce the same two modifiers.
        """
        tok = next((c for c in children if isinstance(c, Token)), None)
        if tok is None:
            return ShapeFieldModifier(modifier_type='tag', value=None)
        inner = str(tok).strip().strip('[]')
        tags = [t.strip() for t in inner.split(',') if t.strip()]
        if len(tags) == 1:
            return ShapeFieldModifier(modifier_type='tag', value=tags[0])
        return [ShapeFieldModifier(modifier_type='tag', value=t) for t in tags]

    def field_purpose_mod(self, children):
        tok = next((c for c in children
                    if isinstance(c, Token) and getattr(c, 'type', None) == 'STRING'), None)
        val = str(tok).strip('"') if tok is not None else None
        return ShapeFieldModifier(modifier_type='purpose', value=val)

    def field_min_mod(self, children):
        n = next(c for c in children if isinstance(c, Token))
        return ShapeFieldModifier(modifier_type='min', value=self._field_num(n, 'min'))

    def field_max_mod(self, children):
        n = next(c for c in children if isinstance(c, Token))
        return ShapeFieldModifier(modifier_type='max', value=self._field_num(n, 'max'))

    def field_minmax_mod(self, children):
        nums = [_whole_number(c, 'between', 'between 1 and 10') for c in children
                if isinstance(c, Token)]
        return ShapeFieldModifier(modifier_type='minmax', value=tuple(nums[:2]))

    def field_matches_mod(self, children):
        # MATCHES is now a named terminal, so it appears as a token in children;
        # take the field NAME it references, not the keyword itself.
        n = next(c for c in children if isinstance(c, Token) and c.type == 'NAME')
        return ShapeFieldModifier(modifier_type='matches', value=str(n))

    def field_pattern_mod(self, children):
        s = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        raw = str(s) if s is not None else '""'
        val = raw[1:-1] if len(raw) >= 2 and raw[0] == raw[-1] == '"' else raw
        return ShapeFieldModifier(modifier_type='pattern', value=val)

    def field_timezone_mod(self, children):
        # T1-DB-TYPED-STORAGE (RULED by Ron, 2026-10-05): `created as datetime timezone
        # "Zone/Name"` -- a per-field override of the journey default. Validated here, same
        # source and same refusal as the journey-level declaration, so a typo reads the same
        # wherever it is written.
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        line = getattr(tok, 'line', None) if tok is not None else None
        raw = str(tok) if tok is not None else '""'
        name = raw[1:-1] if len(raw) >= 2 and raw[0] == raw[-1] == '"' else raw
        from mohio_timezones import is_valid_timezone_name, timezone_refusal_message
        if not is_valid_timezone_name(name):
            raise MohioCompileError(
                f"line {line}: {timezone_refusal_message(name)} "
                f"Use one of the names listed in tools/timezone-names-reference.md.", line=line)
        return ShapeFieldModifier(modifier_type='timezone', value=name)

    def field_accept_mod(self, children):
        exts = []
        for c in children:
            if hasattr(c, 'children'):  # the allowed_list tree
                for t in c.children:
                    if isinstance(t, Token):
                        s = str(t)
                        s = s[1:-1] if len(s) >= 2 and s[0] == s[-1] == '"' else s
                        exts.append(s.strip().lstrip('.').lower())
        return ShapeFieldModifier(modifier_type='accept', value=exts)

    def field_maxsize_mod(self, children):
        toks = [c for c in children if isinstance(c, Token)]
        num = next((t for t in toks if str(t).replace('.', '', 1).isdigit()), None)
        unit = next((t for t in toks if not str(t).replace('.', '', 1).isdigit()), None)
        mult = {'b': 1, 'kb': 1024, 'mb': 1024**2, 'gb': 1024**3}
        u = str(unit).strip().lower() if unit is not None else 'mb'
        n = float(str(num)) if num is not None else 0
        return ShapeFieldModifier(modifier_type='maxsize',
                                  value=int(n * mult.get(u, 1024**2)))

    def task_decl(self, children):
        name_token = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        open_line = _line(name_token)
        name = str(name_token) if name_token else ""
        # Params come from `take` statements. A take_stmt handler returns a LIST of
        # TaskParam; collect and flatten them (also accept bare TaskParam for safety).
        params = []
        for c in children:
            if isinstance(c, TaskParam):
                params.append(c)
            elif isinstance(c, list) and c and all(isinstance(p, TaskParam) for p in c):
                params.extend(c)
        # AN INPUT IS TAKEN ONCE (the last-wins sweep, 2026-11-17): `take a` twice checked clean, and
        # with two different types one of them was simply not the one the task used.
        _refuse_repeated_line(f"task `{name}`",
                              [(f"take {p.name}", getattr(p, 'line', 0) or open_line) for p in params])
        type_node = _first_tree(children, 'type_name')
        return_type = _token_str(type_node) if type_node else None
        # v3.8: canonical task closer is 'task: done' not 'taskName: done'
        # Accept either form -- transformer warns on old form, doesn't error.
        closer_node = next((c for c in children if _is_tree(c, 'closer')), None)
        if closer_node:
            from lark import Token as _Token
            closer_name = next((str(t) for t in closer_node.scan_values(lambda v: True)
                               if isinstance(t, _Token) and t.type == 'DOTTED_CLOSER'), None)
            # Only validate if closer is not 'task' (the canonical v3.8 form)
            if closer_name and closer_name != 'task':
                self._validate_closer(name, children, open_line)
            # else: 'task: done' is always valid -- no check needed
        body = self._body_without_closer(
            [c for c in children if not isinstance(c, Token)
             and not isinstance(c, TaskParam)
             and not (isinstance(c, list) and c and all(isinstance(p, TaskParam) for p in c))
             and not _is_tree(c, 'type_name')]
        )
        return TaskDecl(name=name, params=params, return_type=return_type,
                        body=body, line=open_line)

    def _extract_task_params(self, params_node) -> list:
        if not params_node:
            return []
        param_list = _first_tree(params_node.children, 'param_list')
        if not param_list:
            return []
        return [c for c in param_list.children if isinstance(c, TaskParam)]

    def param(self, children):
        tokens = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        name = str(tokens[0]) if tokens else ""
        type_node = _first_tree(children, 'type_name')
        type_name = _token_str(type_node) if type_node else "any"
        default = next((c for c in children
                       if not isinstance(c, Token)
                       and not _is_tree(c, 'type_name')), None)
        return TaskParam(name=name, type_name=type_name, default=default)

    def call_body(self, children):
        """A named call argument: NAME value_expr  (e.g. `name "Bo"`)."""
        from mohio_ast import FieldValue
        name_tok = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_tok) if name_tok else ""
        if name == 'as':
            # `code 5 as date` in a call: `code 5`, then an argument named `as` that the task does
            # not take. A type after a value (RULED by Ron 2026-10-11).
            from mohio_ast import type_after_value_message
            _tav = type_after_value_message(self._source_lines, _line(name_tok))
            if _tav:
                raise MohioCompileError(_tav, line=_line(name_tok))
        value = next((c for c in children if not isinstance(c, Token)), None)
        return FieldValue(name=name, value=value, line=_line(name_tok) if name_tok else 0)

    def task_param(self, children):
        """name [as type] [required|optional|default <value>] -- one task parameter.
        Grammar: task_param: (NAME|TRANSACTION) AS? type_name (REQUIRED|OPTIONAL|DEFAULT value_expr)?"""
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type in ('NAME', 'TRANSACTION')), None)
        name = str(name_tok) if name_tok else ""
        type_node = _first_tree(children, 'type_name')
        type_name = _token_str(type_node) if type_node else "any"
        default = None
        if any(isinstance(c, Token) and c.type == 'DEFAULT' for c in children):
            default = next((c for c in children
                            if not isinstance(c, Token) and not _is_tree(c, 'type_name')), None)
        return TaskParam(name=name, type_name=type_name, default=default)

    def take_name(self, children):
        """take_name: NAME | TRANSACTION -- one parameter name, as a string."""
        tok = next((c for c in children if isinstance(c, Token)), None)
        return str(tok) if tok is not None else ""

    # A CLASS TAG IS THE ONE MODIFIER FAMILY A TAKE PARAM CAN HONOUR. Classification is bound
    # to the value, not to the name it was read through -- that is the standing rule the whole
    # value-bound work rests on -- and a take param is precisely where a value arrives. So
    # `take ssn, dob as text [phi]` classifies what comes in, and the tag travels from there
    # exactly as it does from a field read.
    _TAKE_MOD_KEPT = ('tag',)

    # Everything else describes STORAGE, DISPLAY or VALIDATION, which is a shape's job. Each is
    # refused by name rather than accepted and ignored: `take a as text required` used to parse,
    # set nothing, and leave `required` behind as a junk assignment in the task body.
    _TAKE_MOD_REFUSED = {
        'required': "a take param with no `default` is already required, and one with a default "
                    "is already optional -- optionality on a take is the default, not a word",
        'optional': "a take param with no `default` is already required, and one with a default "
                    "is already optional -- optionality on a take is the default, not a word",
    }

    def take_group(self, children):
        """take_group: take_name ("," take_name)* (AS type_name)? (DEFAULT value_expr)? mods*
        One comma group shares a type, an optional default, and its modifiers across ALL its
        names. Returns a list of TaskParam (one per name)."""
        # NOTE: Lark's Token is a str subclass, so filter on `type(c) is str` to pick
        # ONLY the plain-string results of take_name (never the AS/DEFAULT tokens).
        names = [c for c in children if type(c) is str]
        type_node = _first_tree(children, 'type_name')
        type_name = _token_str(type_node) if type_node else "any"
        mods = [c for c in children if isinstance(c, ShapeFieldModifier)]
        default = None
        if any(isinstance(c, Token) and c.type == 'DEFAULT' for c in children):
            default = next((c for c in children
                            if type(c) is not str and not isinstance(c, Token)
                            and not _is_tree(c, 'type_name')
                            and not isinstance(c, ShapeFieldModifier)), None)

        # REFUSE BY NAME, and name every parameter it was written across, because a group is
        # the case where "which field did this apply to" is the question being asked.
        _who = ", ".join(f"`{n}`" for n in names) if names else "the parameter"
        for m in mods:
            kind = str(getattr(m, 'modifier_type', '') or '')
            if kind in self._TAKE_MOD_KEPT:
                continue
            why = self._TAKE_MOD_REFUSED.get(
                kind,
                "it describes how a value is stored, shown or validated, which is a shape's "
                "job -- a task is not a shape")
            raise MohioCompileError(
                f"`{kind.replace('_', ' ')}` cannot be written on a `take` ({_who}): {why}. "
                f"Declare a shape with that field and take the shape, or drop the word.")

        # A FRESH COPY PER NAME, for the reason a shape field copies: sharing one list would
        # make the params of a group point at the same objects.
        return [TaskParam(name=n, type_name=type_name, default=default,
                          modifiers=[_copy.copy(m) for m in mods]) for n in names]

    def take_stmt(self, children):
        """take_stmt: TAKE take_group (_AND take_group)* -- flat list of TaskParam."""
        params = []
        for c in children:
            if isinstance(c, list):
                params.extend(c)
        _take = next((c for c in children if isinstance(c, Token)), None)
        for p in params:
            if not getattr(p, 'line', 0):
                p.line = _line(_take) if _take is not None else 0
        return params

    def retired_typed_decl(self, children):
        """`x as int 5` -- the type sits BEFORE the value. Backwards (a modifier follows what
        it modifies) and redundant (5 is already an integer). It used to degrade into two junk
        assignments (`x = as`, `int = 5`) and run."""
        name = next((str(c) for c in children
                     if isinstance(c, Token) and c.type == 'NAME'), 'x')
        raise MohioCompileError(
            f"`{name} as <type> <value>` is retired: the type is written before the value, "
            f"and the value already carries its type. Write `{name} <value>`.")

    def empty_typed_decl(self, children):
        """`x as int` (no value) -> declare an empty typed variable. Emits
        Assignment(value=None, type_name=<type>). The executor records the type contract on the
        name and leaves the value at its type-zero (0 / 0.0 / "" / false) until first assignment;
        every later assignment must satisfy the contract or fail loud. This is the standalone
        equivalent of a shape field `age as int`, and it removes the pull toward the retired
        `x as int 5` form (whose error message -- "expected a value" -- used to guide people into
        the backwards syntax)."""
        from mohio_ast import Assignment
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        type_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'TYPE_NAME'), None)
        return Assignment(name=str(name_token) if name_token else 'x',
                          type_name=str(type_token).lower() if type_token else None,
                          value=None,
                          line=_line(name_token) if name_token else 0)

    def retired_if_block(self, children):
        """`if x is more than 3 / ... / if: done` -- the #1 drift. Every other language opens a
        block with `if`; Mohio does not. This parses ONLY so we can say why."""
        raise MohioCompileError(
            "`if` is a trailing guard: it goes on the SAME line as the statement it guards, "
            "and it never opens a block. "
            "Trailing: `show \"big\" if x is more than 3`. "
            "To branch, use check/when: `check x / when x is more than 3 / ... / check: done`.")

    def retired_unless_block(self, children):
        """`unless x is more than 3 / ... / unless: done` -- the same drift as leading `if`.

        This one was worse than the `if` case because it did not fail. The line parsed as an
        UnlessGuard attached to nothing, the body became separate statements, and the guard did
        not guard -- so the body ran whatever the condition said. It only errored when the body
        happened not to form a valid standalone construct, which made it look intermittent
        rather than broken.
        """
        raise MohioCompileError(
            "`unless` is a trailing guard: it goes on the SAME line as the statement it guards, "
            "and it never opens a block. "
            "Trailing: `show \"small\" unless x is more than 3`. "
            "To branch, use check/when: `check x / when x is more than 3 / ... / check: done`.")

    def miotest_block(self, children):
        """`miotest "suite" / ... / miotest: done`

        The grammar rule for this existed and was referenced by NOTHING -- an orphan. So the
        block could never match, and `miotest "suite"` fell through to a declaration, silently
        creating a VARIABLE named miotest. Wired now; the runtime handler is still to come, so
        it fails LOUD at run rather than doing nothing.
        """
        from mohio_ast import MiotestDecl
        open_token = next((c for c in children if isinstance(c, Token)
                           and c.type.startswith('MIOTEST')), None)
        self._validate_closer('miotest', children, _line(open_token))
        name = next((str(c).strip('"') for c in children
                     if isinstance(c, Token) and c.type == 'STRING'), "")
        # The closer is a Closer NODE by now, not a Tree -- filter it by type or it leaks into
        # the body and trips the stray-closer scanner.
        body = [c for c in children
                if not isinstance(c, Token)
                and type(c).__name__ != 'Closer'
                and not _is_tree(c, 'closer')]
        return MiotestDecl(name=name, body=body)

    def miotest_unit(self, children):
        return self.miotest_block(children)

    def miotest_ai(self, children):
        return self.miotest_block(children)

    def retired_on_error(self, children):
        """`on.error` is retired. It said the same thing as `on.failure` -- the operation broke."""
        raise MohioCompileError(
            "`on.error` is retired: it means the same thing as `on.failure` (the operation "
            "broke), and one job takes one word. Use `on.failure`. For a result that came back "
            "empty, that is a CONDITION -- use `when` / `otherwise`.")

    def cond_is_atleast(self, children):
        """`x is at least 5` on the server, in a while, a trailing guard or check/when: x >= 5
        (RULED by Ron 2026-10-11, superseding the client-only ruling of 2026-08-19). A query's
        `where` reads the same words as `is not below`, in the grammar."""
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='>=',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def cond_is_atmost(self, children):
        """`x is at most 5`: x <= 5. See cond_is_atleast."""
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='<=',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def cond_is_atleast_chars(self, children):
        """`password is at least 8 characters` in a while or a trailing guard: the text has at
        least 8 characters (RULED by Ron 2026-10-11, superseding the refusal that taught
        `.length`). The same words in a check/when or a query's where are `wc_minlen`."""
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='minlen',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def cond_is_atmost_chars(self, children):
        """`is at most N characters`: at most N characters. See cond_is_atleast_chars."""
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='maxlen',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def retired_typed_hold(self, children):
        """`hold x as int 5` -- the same backwards form wearing a `hold`."""
        name = next((str(c) for c in children
                     if isinstance(c, Token) and c.type == 'NAME'), 'x')
        raise MohioCompileError(
            f"`hold {name} as <type> <value>` is retired: the type is written before the "
            f"value, and the value already carries its type. Write `hold {name} <value>` to "
            f"freeze it until released, or just `{name} <value>` for an ordinary variable.")


    def hold_decl(self, children):
        name_token = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_token) if name_token else ""
        # `hold x as int 5` -- the declared type was being DISCARDED, so `hold x as banana 5`
        # checked clean and `as int` enforced nothing. Capture it so the type scanner sees it.
        _tn = _first_tree(children, 'type_name')
        _held_type = ""
        if _tn is not None:
            _held_type = ' '.join(str(t) for t in getattr(_tn, 'children', []) or []).strip()
        elif len(children) > 1:
            _t2 = next((c for c in children[1:]
                        if isinstance(c, Token) and c.type == 'TYPE_NAME'), None)
            if _t2 is not None:
                _held_type = str(_t2)
        # Reserved word check -- import here to avoid circular import
        from mohio_transformer import MOHIO_RESERVED_EXACT, MOHIO_RESERVED_WHAT
        if name.lower() in MOHIO_RESERVED_EXACT:
            what = MOHIO_RESERVED_WHAT.get(name.lower(), "a Mohio built-in namespace")
            raise ValueError(f"Reserved word '{name}' used as variable name. "
                           f"'{name}' is {what}.")

        # RETIRED (B6, 2026-08-01): the `hold` LIST form (`hold name / "a" / "b" / hold: done`).
        # `hold` freezes ONE scalar value and nothing else. This form was fully wired but never
        # retired in code (grammar productions + this transformer + _exec_HoldDecl all still ran
        # it); it also parsed ambiguously. Fail loud, pointing at the ratified list replacement.
        # The grammar production is kept so the message is precise instead of a raw parse error.
        list_items = [c for c in children if _is_tree(c, 'hold_list_item')]
        if list_items:
            raise MohioCompileError(
                f"`hold {name}` as a LIST (indented items under it) is retired: `hold` freezes a "
                f"single scalar value, nothing else. Build a list with `create list {name}` "
                f"(items indented, one per line, then `create: done`), or inline with "
                f"`{name} as list \"a\", \"b\", \"c\"`.")

        # RETIRED (B6, 2026-08-01): the `hold` PROFILE/DICT block form (`hold name / field value
        # / ...`). Same story as the list form -- wired, never retired, and worse: it could
        # SILENTLY DROP its last field depending on surrounding statements. Retired in favour of
        # `create`, which builds the same structured value reliably in any program position.
        body_items = [c for c in children if _is_tree(c, 'hold_body')]
        if body_items:
            raise MohioCompileError(
                f"`hold {name}` as a structured value (indented `field value` lines) is retired: "
                f"`hold` freezes a single scalar value, nothing else. Build a structured value "
                f"with `create {name}` (fields indented, then `create: done`), optionally typed "
                f"as `create {name} as sh.YourShape`.")

        # Simple form: hold NAME value [default fallback]
        value_exprs = [c for c in children if not isinstance(c, Token)
                       and not _is_tree(c, 'closer')
                       and not _is_tree(c, 'type_name')]
        has_default = any(isinstance(c, Token) and c.type == 'DEFAULT' for c in children)
        value   = value_exprs[0] if value_exprs else None
        default = value_exprs[1] if (has_default and len(value_exprs) > 1) else None
        return HoldDecl(type_name=_held_type, name=name, value=value, default=default,
                        line=_line(name_token))

    def lock_decl(self, children):
        name_token = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        value = next((c for c in children if not isinstance(c, Token)), None)
        return LockDecl(
            name=str(name_token) if name_token else "",
            value=value,
            line=_line(name_token),
        )

    def lock_existing(self, children):
        # `lock x` (no value): seal an already-existing variable in place. LockDecl with value=None
        # tells the executor to lock the current value rather than assign a new one.
        name_token = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        return LockDecl(name=str(name_token) if name_token else "",
                        value=None,
                        line=_line(name_token))

    def compliance_decl(self, children):
        name = next((str(c) for c in children if isinstance(c, Token) and c.type == 'NAME'), "")
        return ComplianceDecl(framework=name)

    def sec_level_off(self, children):
        return ("level", "off")

    def sec_level_standard(self, children):
        return ("level", "standard")

    def security_reason(self, children):
        s = next((c for c in children if isinstance(c, (str, Token))), "")
        return ("reason", _mohio_decode_string(str(s)))

    def security_expires(self, children):
        s = next((c for c in children if isinstance(c, (str, Token))), "")
        return ("expires", _mohio_decode_string(str(s)))

    def security_decl(self, children):
        # children: [("level", ...)] then zero+ [("reason"/"expires", ...)]
        level, reason, expires = "standard", "", ""
        for c in children:
            if isinstance(c, tuple) and len(c) == 2:
                key, val = c
                if key == "level":     level = val
                elif key == "reason":  reason = val
                elif key == "expires": expires = val
        return SecurityDecl(level=level, reason=reason, expires=expires)

    def include_decl(self, children):
        path = next((str(c).strip('"') for c in children if isinstance(c, Token)
                     and c.type == 'STRING'), "")
        return IncludeDecl(path=path)

    def require_role_decl(self, children):
        role_list_node = _first_tree(children, 'role_list')
        roles = []
        if role_list_node:
            from lark import Tree as _Tree
            for child in role_list_node.children:
                if isinstance(child, Token) and child.type == 'STRING':
                    roles.append(str(child).strip('"'))
                elif isinstance(child, Token) and child.type == 'NAME':
                    roles.append(str(child))
                elif isinstance(child, _Tree) and child.data == 'role_val':
                    # New grammar wraps roles in role_val subtrees
                    for tok in child.children:
                        if isinstance(tok, Token):
                            roles.append(str(tok).strip('"'))
        return RequireRoleDecl(roles=roles)

    def require_person_decl(self, children):
        # `require person`: someone is signed in, whoever they are (RULED by Ron 2026-10-08).
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        word = str(tok) if tok is not None else ''
        _ln = getattr(tok, 'line', 0) or 0
        # The device permissions are a coming feature, not a mistake: the same deferral the orphan
        # vocabulary scan gave them while `require <word>` still parsed as an assignment.
        _device = {'camera': 'the camera', 'location': 'device location',
                   'biometric': 'biometric authentication', 'push': 'push notifications'}
        if word in _device:
            raise MohioCompileError(
                f"`require {word}` is declared but NOT built yet -- {_device[word]} arrives with "
                f"the mobile surface, so it is a coming feature, not a mistake.\n"
                f"    For server-side access control today, gate the handler with "
                f"`require role \"...\"` and assign roles with `grant role`.", line=_ln,
                code="require_device_permission")
        if word != 'person':
            raise MohioCompileError(
                f"`require {word}` is not something a handler can require. A handler requires a "
                f"role, or that someone is signed in:\n"
                f"    require role \"manager\"     // the caller holds this role\n"
                f"    require person             // anyone signed in",
                line=_ln, code="require_unknown_subject")
        return RequireRoleDecl(roles=[], person=True)

    def verify_signature_decl(self, children):
        # verify signature using <value_expr> [header STRING] [within duration_expr]
        # The secret slot must be env.X (an EnvRef). A string literal is refused here, at the line
        # that wrote it, with a teaching message -- a slot rule, stronger than the entropy heuristic
        # the credential scan uses, because a webhook secret in source is forgeable by anyone with
        # the code. `header` names a non-default signature header; `within` adds a freshness bound.
        from mohio_ast import VerifySignatureDecl, EnvRef, Literal
        line = next((c.line for c in children if isinstance(c, Token)), 0)
        secret = None
        header = None
        within_seconds = None
        last_kw = None
        for c in children:
            if isinstance(c, Token):
                if c.type in ('USING', 'HEADER', 'WITHIN', 'VERIFY', 'SIGNATURE'):
                    last_kw = c.type
                elif c.type == 'STRING' and last_kw == 'HEADER':
                    header = str(c).strip('"')
                continue
            if last_kw == 'USING' and secret is None:
                secret = c
            elif last_kw == 'WITHIN':
                within_seconds = _duration_ms(c) // 1000
        if isinstance(secret, Literal) and getattr(secret, 'literal_type', None) == 'string':
            raise MohioCompileError(
                f"Line {line}: `verify signature` needs its secret from the environment, not written "
                f"in the page. A secret in source is committed to git and shipped in the build, where "
                f"anyone with the code can forge a signature. Move it to an environment variable and "
                f"name it here:\n"
                f"        verify signature using env.YOUR_WEBHOOK_SECRET")
        if not isinstance(secret, EnvRef):
            raise MohioCompileError(
                f"Line {line}: `verify signature using ...` takes the secret from the environment. "
                f"Write it as `env.NAME`:\n"
                f"        verify signature using env.STRIPE_WEBHOOK_SECRET")
        if within_seconds is not None and within_seconds <= 0:
            raise MohioCompileError(
                f"Line {line}: `verify signature ... within ...` needs a positive freshness window, "
                f"for example `within 5 minutes`.")
        return VerifySignatureDecl(secret_env=secret.key, header=header, within_seconds=within_seconds,
                                   line=line)

    def grant_role_decl(self, children):
        # GRANT ROLE value_expr (FOR NAME value_expr)? -- the value nodes are the non-token
        # children: the first is the role, the second (if present) is the `for person <who>` value.
        vals = [c for c in children if not isinstance(c, Token)]
        role_value = vals[0] if vals else None
        person_value = vals[1] if len(vals) > 1 else None
        if person_value is not None:
            # The subject word after `for` is `person` (T1-DURABLE-PRINCIPAL). NAME is used rather
            # than a reserved terminal so session.person still reads as an ordinary dotted name, so
            # the word is checked here: anything else is refused, naming the one form that works.
            _for_word = next((str(c) for c in children
                              if isinstance(c, Token) and c.type == 'NAME'), '')
            if _for_word != 'person':
                raise MohioCompileError(
                    f"grant role: the only subject you can set at the auth boundary is the person, "
                    f"so write `for person <who>`, not `for {_for_word} <who>`.\n"
                    f"    grant role \"manager\" for person user.id\n"
                    f"sets session.person to the human the application asserts is here.",
                    line=_line(next((c for c in children if isinstance(c, Token)), None)))
        return GrantRoleDecl(value=role_value, person=person_value)

    def end_session_stmt(self, children):
        # END _SESSION -- logout. No operand; the current session is the target.
        from mohio_ast import EndSessionStmt
        tok = next((c for c in children if isinstance(c, Token)), None)
        return EndSessionStmt(line=_line(tok) if tok is not None else 0)

    def end_person_sessions_stmt(self, children):
        # END EVERY _SESSION FOR NAME value_expr. As in `grant role ... for person`, the subject is
        # a NAME so session.person stays an ordinary dotted name, and is checked here.
        from mohio_ast import EndPersonSessionsStmt
        tok = next((c for c in children if isinstance(c, Token)), None)
        _for_word = next((str(c) for c in children if isinstance(c, Token) and c.type == 'NAME'), '')
        if _for_word != 'person':
            raise MohioCompileError(
                f"end every session: sessions are held by a person, so write `for person <who>`, "
                f"not `for {_for_word} <who>`.\n"
                f"    end every session for person user.id\n"
                f"ends every session that person holds, on every server.",
                line=_line(tok))
        vals = [c for c in children if not isinstance(c, Token)]
        return EndPersonSessionsStmt(person=vals[0] if vals else None, line=_line(tok))

    def rate_limit_decl(self, children):
        number = next((c for c in children if isinstance(c, Token)
                       and c.type == 'NUMBER'), None)
        unit_node = _first_tree(children, 'time_unit')
        unit = _token_str(unit_node) if unit_node else ""
        per_name = next((str(c) for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        count = _coerce_number(str(number)) if number else None
        return RateLimitDecl(count=count, unit=unit, per=per_name)

    def timespan_decl(self, children):
        name_token = next((c for c in children if isinstance(c, Token)
                           and c.type == 'NAME'), None)
        open_line = _line(name_token)
        body = []
        for c in children:
            if isinstance(c, list):                  # `between` is two anchors, its low end and its high end
                body.extend(c)
            elif not isinstance(c, Token) and not isinstance(c, Closer):
                body.append(c)
        self._validate_closer('timespan', children, open_line)
        _anchors = [a for a in body if isinstance(a, TimespanAnchor)]
        # `between` answers both bounds, so a `start`, `end` or `until` beside it is a second answer for one.
        _bw = next((a for a in _anchors if a.anchor_type == 'between'), None)
        _beside = next((a for a in _anchors if a.anchor_type in ('start', 'end', 'until')), None)
        if _bw is not None and _beside is not None:
            raise MohioCompileError(
                f"Line {_beside.line or open_line}: timespan `{name_token}` has a `between` on line "
                f"{_bw.line or '?'}, which gives it both its ends, and a `{_beside.anchor_type}` on line "
                f"{_beside.line or '?'}, a second answer for one of them; one would be ignored without a word. "
                f"Keep the `between` line, or write `start` and `end` (or `until`) instead.",
                line=_beside.line or open_line, code='timespan_bound_twice')
        # ONE START, ONE END (the last-wins sweep, 2026-11-17): the window read every anchor in turn
        # and kept the last, so a second `start`, or an `end` beside an `until` (the same bound),
        # moved the window without a word. A `between`'s high end is counted with its low end.
        _refuse_repeated_line(f"timespan `{name_token}`",
                              [("end" if a.anchor_type in ('end', 'until') else a.anchor_type,
                                getattr(a, 'line', 0) or open_line)
                               for a in _anchors if a.anchor_type != 'through'])
        return TimespanDecl(
            name=str(name_token) if name_token else "",
            body=body,
            line=open_line,
        )

    def view_call_stmt(self, children):
        # view "home" [param value ...] -- build ViewCallStmt so the (already
        # functional) executor runs; without this the raw tree hit "no executor".
        from mohio_ast import ViewCallStmt
        name_tok = next((c for c in children if isinstance(c, Token)
                         and c.type in ('STRING', 'NAME')), None)
        if name_tok is not None and name_tok.type == 'STRING':
            template_name = _mohio_decode_string(str(name_tok))
        else:
            template_name = str(name_tok) if name_tok is not None else ""
        params = []
        for c in children:
            if _is_tree(c, 'view_call_pair') and len(c.children) >= 2:
                params.append((str(c.children[0]), c.children[1]))
        return ViewCallStmt(template_name=template_name, params=params)

    def compare_block(self, children):
        # compare A to B [return ...] : done -- build CompareBlock so the
        # executor runs (was a raw tree -> "no executor").
        from mohio_ast import CompareBlock
        names = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        open_line = _line(names[0]) if names else 0
        self._validate_closer('compare', children, open_line)
        # `compare_body*` is a repeated wrapper rule (mohio.lark) with no transformer method of
        # its own, so each repetition survives here as a raw, UNFLATTENED `Tree('compare_body',
        # [...])` -- found while wiring the lone-otherwise check below (its members were
        # invisible to isinstance() checks until unwrapped). Real, separate, pre-existing bug
        # this incidentally also fixes: `_exec_CompareBlock`'s `for stmt in node.body:
        # self._exec(stmt, ctx)` was iterating raw Tree objects, not real statement nodes --
        # every `compare_body` item (return_clause/calculate_block/handlers alike) was silently
        # inert. Not the focus of this fix, but leaving it unflattened here would have made this
        # fix's own check blind in exactly the same way -- unwrap it properly instead of adding
        # a Tree-aware special case to the shared validator.
        body = []
        for c in children:
            if isinstance(c, Token) or isinstance(c, Closer):
                continue
            if _is_tree(c, 'compare_body'):
                body.extend(c.children)
            else:
                body.append(c)
        # T1-COMPARE-HANDLER-DISPATCH (2026-08-20): compare's handlers arrive via a bare
        # `result_handler` embedded directly in compare_body (mohio.lark:1634), never through
        # the shared result_handlers wrapper -- the same shape `find_body` uses. They used to
        # be left mixed into `body`, where `_exec_CompareBlock` blindly `_exec`'d each one and
        # died on "No executor for 'OnSuccess'". Partition them out here exactly the way
        # `find_block` already does, so compare rides the SAME shared dispatch
        # (`_handle_success`/`_handle_failure`) every other verb block uses rather than a
        # compare-specific parallel path.
        _HANDLERS = (OnFailure, OnSuccess, OnError, OtherwiseClause, CheckWhen)
        handlers = [c for c in body if isinstance(c, _HANDLERS)]
        body     = [c for c in body if not isinstance(c, _HANDLERS)]
        # Validate against the handler list itself: identical members to what this check saw
        # before (it only ever looks for otherwise/when/on.failure/on.success), now separated.
        self._validate_lone_otherwise(handlers, open_line)
        return CompareBlock(
            name_a=str(names[0]) if len(names) > 0 else "",
            name_b=str(names[1]) if len(names) > 1 else "",
            body=body, handlers=handlers, line=open_line)

    def timespan_body(self, children):
        keyword = next((str(c) for c in children if isinstance(c, Token)
                        and c.type in ('START', 'END', 'UNTIL', 'PRECISION',
                                       'TIMEZONE', 'EVERY', 'EXCLUDE', 'BETWEEN')), "")
        values = [c for c in children if not isinstance(c, Token)]
        keyword_lower = keyword.lower()
        _kw_tok = next((c for c in children if isinstance(c, Token) and c.type == keyword), None)
        _ln = _line(_kw_tok) if _kw_tok is not None else 0
        # A WORD THAT WAS ACCEPTED AND IGNORED REFUSES AS NOT BUILT (found 2026-11-20 building `between`):
        # each of these made a node nothing reads, so `exclude weekends` checked clean and kept the weekend
        # rows. Each needs its own design before it can mean something.
        if keyword_lower in _TIMESPAN_WORDS_NOT_BUILT:
            raise MohioCompileError(  # T1-TIMESPAN-BODY-WORDS-NOT-BUILT
                f"Line {_ln}: `{keyword_lower}` in a timespan is not built in this release. It used to be "
                f"accepted and ignored, so {_TIMESPAN_WORDS_NOT_BUILT[keyword_lower]} was never applied. "
                f"Remove the line; the window's `start` and `end` (or `between`) still run.",
                line=_ln, code='timespan_word_not_built')
        # A zone written after a time is the same unbuilt design, a window in a zone of its own: the zone was
        # dropped with nothing said. A timespan reads the app zone, the journey's `timezone`.
        for _v in values:
            if type(_v).__name__ == 'DatetimeExpr' and getattr(_v, 'timezone', None):
                raise MohioCompileError(  # T1-TIMESPAN-BODY-WORDS-NOT-BUILT
                    f"Line {_ln}: a zone after a time in a timespan (`at {_v.time} {_v.timezone}`) is not built "
                    f"in this release, and the zone was dropped with nothing said. A timespan reads the app "
                    f"zone, the journey's `timezone`. Write the time alone: `at {_v.time}`.",
                    line=_ln, code='timespan_word_not_built')
        # `between A and B` IS BOTH ENDS, INCLUDED (RULED by Ron 2026-11-20, uniform with `is between`): a
        # date-only B covers its whole day, a B with a time covers that moment. It used to reach the
        # `return Node()` below and vanish. Its low end is marked `between` and its high end `through`, so
        # the declaration can name `between` when a `start` or an `end` beside it answers the same bound.
        if keyword_lower == 'between':
            _lo, _hi = _timespan_bound_order_key(values[0], 'low'), _timespan_bound_order_key(values[1], 'high')
            if _lo and _hi and _hi < _lo:
                _lo_t, _hi_t = _timespan_bound_text(values[0]), _timespan_bound_text(values[1])
                raise MohioCompileError(
                    f"Line {_ln}: `between {_lo_t} and {_hi_t}` ends before it starts, so the window would "
                    f"hold nothing. Write the earlier one first:\n"
                    f"        between {_hi_t} and {_lo_t}", line=_ln, code='between_bounds_reversed')
            return [TimespanAnchor(anchor_type='between', datetime_expr=values[0], line=_ln),
                    TimespanAnchor(anchor_type='through', datetime_expr=values[1], line=_ln)]
        if keyword_lower in ('start', 'end', 'until'):
            _kw = next((c for c in children if isinstance(c, Token)
                        and c.type in ('START', 'END', 'UNTIL')), None)
            return TimespanAnchor(anchor_type=keyword_lower,
                                  datetime_expr=values[0] if values else None,
                                  line=_line(_kw) if _kw is not None else 0)
        # A TIMESPAN ANCHORED TO A TIME OF DAY IS DECLARED AND NOT BUILT, and it used to
        # reach the `return Node()` below and vanish. `_START value_expr _AT TIME_LIT` and
        # its `_END` twin are grammar forms whose keyword terminals are FILTERED, so the
        # lookup above found no keyword, no branch matched, and an empty node went back in
        # place of the anchor. The declaration then checked CLEAN with both of its bounds
        # silently missing, and only said so later, when something tried to use the window.
        #
        # Detected by SHAPE rather than by the word, because the word is exactly what the
        # parser threw away: a TIME_LIT in this body can only have come from those two
        # branches. TimespanAnchor carries an anchor_type and a datetime_expr and has
        # nowhere to put a clock time, so wiring it would mean inventing what a daily
        # window means, which is a design ruling and not a fix.
        # T1-TIMESPAN-TIME-OF-DAY
        if any(isinstance(c, Token) and c.type == 'TIME_LIT' for c in children):
            raise MohioCompileError(
                "A timespan anchored to a time of day is not built in this release. "
                "`start <name> at 09:00` parses, and nothing runs it, so the window would "
                "be left with no bounds at all. Anchor the timespan to DATES instead, "
                "which is the form that runs:\n"
                "        timespan first_quarter\n"
                "            start 2026-01-01\n"
                "            end 2026-04-01\n"
                "        timespan: done")
        return Node()

    # -- BLOCK STATEMENTS -------------------------------------

    def block_stmt(self, children):
        return children[0]

    def listen_block(self, children):
        self._reject_quoted_path(children, 'listen for')
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'LISTEN'), None)
        open_line = _line(open_token)
        self._validate_closer('listen', children, open_line)
        _body_items = [c for c in children if not isinstance(c, Token)]
        self._refuse_method_first_route(_body_items, open_line)
        # Shape-on-listener: `listen for sh.X [at /path]` binds the shape directly
        # and the body IS the handler (no `new` wrapper). A SH_REF token sitting
        # directly on the listen (nested new/request blocks keep their SH_REF
        # inside their own node) means the single-shape form. Synthesize a
        # NewBlock so the existing path/shape dispatch routes it unchanged.
        sh_token = next((c for c in children
                         if isinstance(c, Token) and c.type == 'SH_REF'), None)
        if sh_token is not None:
            shape_name = str(sh_token).replace('sh.', '')
            path_token = next((c for c in children
                               if isinstance(c, Token) and c.type == 'PATH_LIT'), None)
            path = str(path_token) if path_token else None
            body = self._body_without_closer(
                [c for c in children if not isinstance(c, Token)]
            )
            self._refuse_path_on_listener_with_handlers(body, path, shape_name, open_line)
            self._refuse_repeated_route_clause(body)
            # A STANDALONE HANDLER, exactly the node the old `new sh.X` produced (RULED 2026-10-07:
            # `listen for sh.X` replaces it with the same behaviour). It joins the per-handler
            # registry like any other top-level handler; wrapping it in a ListenBlock made each one
            # its own container, which the no-container rule and the route registry both read
            # differently from the handler it replaced.
            return NewBlock(shape=shape_name, path=path, body=body, line=open_line)
        # Multi-handler form: new/request/connection/change/from blocks inside.
        body = self._body_without_closer(
            [c for c in children if not isinstance(c, Token)]
        )
        # NOTHING TO LISTEN FOR. The rule makes both the shape and the body optional, so
        # `listen for` followed straight by its closer parsed, checked clean, and mounted no
        # route: a program whose whole job is to answer requests answered none, and nothing
        # anywhere said so.
        if sh_token is None and not body:
            raise MohioCompileError(
                "`listen for` here has nothing to listen for.\n"
                "It opens with the thing being listened for: arriving data, written as a shape on the "
                "listener (`listen for sh.Order at /order`), a request (`request for sh.Page at "
                "/path`), or a browser event (`listen for click on #buy`).\n"
                "As written it mounts nothing, so the program would start and answer no "
                "requests at all.",
                line=open_line)
        # RETIRED (Batch 16): a bare `listen for` (no subject) WRAPPING HTTP HANDLERS. Every handler
        # stands on its own -- it already names what it listens for -- so the wrapper added nothing and
        # made each handler depend on it. This is a MISTAKE to fix, not an unbuilt feature to wait on.
        # SCOPED to server route handlers: a bare `listen for` wrapping only mioscript CLIENT listeners
        # (`listen for change on #inp`, ClientListener nodes) is a different construct -- a browser
        # event group that never mounts a server route -- and is left alone, same as the
        # scan_listener_with_no_handler scanner scopes around it. The with-subject `listen for sh.X`
        # (handled above) is also NOT this. See the lock at mohio.lark's block_stmt rule.
        from mohio_ast import (NewBlock as _NB, RequestInboundBlock as _RB, ConnectionBlock as _CB,
                               ChangeBlock as _ChB, FromConnectorBlock as _FB)
        _HTTP_HANDLERS = (_NB, _RB, _CB, _ChB, _FB)
        if any(isinstance(b, _HTTP_HANDLERS) for b in body):
            raise MohioCompileError(
                "A bare `listen for` wrapper around handlers is retired. Each handler already says "
                "what it listens for, so it stands on its own -- no wrapper, and nothing for one "
                "handler to depend on. Write each on its own line:\n"
                "    request for sh.Page at /home\n"
                "        ...\n"
                "    request: done\n"
                "    listen for sh.Order at /order\n"
                "        ...\n"
                "    listen: done\n"
                "`mio fmt --write FILE.mho` makes this change for you.",
                line=open_line)
        # Body is client listeners (or other non-handler statements): keep the pre-Batch-16 behavior.
        return ListenBlock(listeners=body, line=open_line)

    # The HTTP methods, for the method-first misread below. Not a routing vocabulary: the
    # language has never had a method-first form, which is exactly the problem -- the line
    # parsed as something else entirely instead of being refused.
    _HTTP_METHODS = ('get', 'post', 'put', 'patch', 'delete', 'head', 'options', 'trace')

    def _refuse_method_first_route(self, body_items, open_line):
        """`listen for POST "/path"` is not a route. It is an assignment, and it 404s in silence.

        MEASURED, not read. The AST for `listen for POST "/submit" / give back 200 "ok"`:

            ListenBlock(listeners=[
                Assignment(name='POST', value=Literal('/submit')),
                GiveBackStmt(status=200, ...)])

        A variable named `POST` holding the string "/submit", sitting inside the listener.
        `_exec_ListenBlock` filters its candidates to NewBlock and RequestInboundBlock, so an
        Assignment is never a routing candidate: nothing mounts, nothing errors, and a real POST
        to that path comes back `No route matches POST /submit` -- verified over real HTTP.
        `mio check` reported no errors the whole time, which is why four separate lanes could
        look at routing and disagree about what worked.

        This is the silent-misparse class CLAUDE.md already names for the two-word verb-modifier
        forms: a sequence of known words groups a second way, the wrong grouping wins quietly,
        and the failure surfaces somewhere that describes a different problem.

        SWEPT BEFORE LANDING, and the sweep covered `.mho` files AND `.mho` source embedded in
        Python tests, because a `.mho`-only sweep is what under-counted the last one:
          * 1 `.mho` file -- tests/boundary_gate_demo.mho, migrated to `new sh.X at /path`.
          * 5 uses in 2 test files (test_cast_canon, test_strings_status), all of them a wrapper
            hosting a `give back` line whose subject is the give-back, not the route; migrated.
        """
        from mohio_ast import Assignment, Literal
        for item in (body_items or []):
            if not isinstance(item, Assignment):
                continue
            name = str(getattr(item, 'name', '') or '')
            val = getattr(item, 'value', None)
            # UPPERCASE, and that is the false-refusal guard rather than a stylistic choice.
            # `get`, `post` and `delete` are ordinary English words and perfectly good variable
            # names -- `post "hello"` inside a listener is somebody's data, not a broken route.
            # The misread form is written the way HTTP writes methods, and Mohio names are
            # lowercase by convention (the pretokenizer's own user-name pattern starts
            # `[a-z_]`), so the capital letters are what separate the two.
            if name != name.upper() or name.lower() not in self._HTTP_METHODS:
                continue
            if not (isinstance(val, Literal)
                    and str(getattr(val, 'literal_type', '')) == 'string'):
                continue
            path = str(getattr(val, 'value', '') or '')
            shown = path if path.startswith('/') else '/' + path
            raise MohioCompileError(
                f"`{name} \"{path}\"` is not a route. There is no method-first routing form, so "
                f"this line was read as a variable called `{name}` holding the text "
                f"\"{path}\" -- it registers nothing, and a real {name.upper()} to {shown} comes "
                f"back with no route matching. The handler carries the path, and the path is "
                f"unquoted: write `listen for sh.<Shape> at {shown}` for a write, or "
                f"`request for sh.<Shape> at {shown}` for a read. "
                f"The method follows from which handler you use.",
                line=getattr(item, 'line', None) or open_line)

    def _refuse_path_on_listener_with_handlers(self, body, path, shape_name, open_line):
        """A path on `listen for` SWALLOWS the handlers inside it. Refuse rather than discard.

        `listen for` is a container: it groups handlers, and the HANDLER carries the path
        (ruled 2026-09-04). When a shape sits on the `listen for` line, this transformer
        synthesizes a single NewBlock and folds the ENTIRE listener body into it -- so an inner
        `new` or `request for` stops being a route and becomes a body statement of the outer one.
        Measured over real HTTP, every case silent, `mio check` clean throughout:

            listen for sh.X at /outer + request for sh.X at /inner   -> BOTH 404
            listen for sh.X at /outer + request for sh.X (no at)     -> /outer 404
            listen for sh.X at /outer + new sh.X (no at)             -> 500, and the message
                misdescribed the problem as the handler's placement

        That last one is the worst: it describes a different problem than the one the developer
        has. The middle one is the second worst: a correctly written inner handler, with a
        correct unquoted path, disabled by the line above it.

        SCOPED DELIBERATELY NARROW, and this is a departure from the brief that the measurement
        forced. The brief asked for `at` to be removed from `listen for` outright. It cannot be,
        additively: `listen for sh.X at /path` with a DIRECT `give back` body genuinely mounts
        and serves -- `POST /contact -> 200` over real HTTP -- and that form is asserted by
        tests/test_shape_on_listener.py (whose entire subject it is), by four assertions in
        tests/test_framework_serve_by_default.py, and is named in PRODUCTION-BUILD-PLAN.md as
        the shape-on-listener form. Removing it wholesale breaks six working assertions, so it
        stops here as a fork for Ron rather than being done quietly.

        What this closes is every case where the path on `listen for` SWALLOWS something, which
        is the entire silent set. What it leaves alone is the one shape that works.
        """
        from mohio_ast import NewBlock, RequestInboundBlock
        inner = [b for b in (body or [])
                 if isinstance(b, (NewBlock, RequestInboundBlock))]
        if not inner:
            return
        kinds = ", ".join(sorted({('new' if isinstance(b, NewBlock) else 'request for')
                                  for b in inner}))
        where = f" at {path}" if path else ""
        raise MohioCompileError(
            f"`listen for sh.{shape_name}{where}` has {len(inner)} handler(s) inside it "
            f"({kinds}), and it swallows them: the shape on the `listen for` line makes the "
            f"whole block one handler, so nothing inside it is routed and those paths answer "
            f"nothing. The handler carries the path, unquoted. Write each handler on its own: "
            f"`listen for sh.{shape_name} at /your/path` for a write, `request for sh.{shape_name} at "
            f"/your/path` for a read.",
            line=open_line)

    def listener_body(self, children):
        return children[0] if children else None

    # ── MioScript: browser-event listener and client statements ──
    def client_listen_block(self, children):
        from mohio_ast import ClientListener, DurationExpr
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'LISTEN'), None)
        open_line = _line(open_token)
        self._validate_closer('listen', children, open_line)
        toks = [c for c in children if isinstance(c, Token)]
        event = next((str(t) for t in toks if t.type == 'NAME'), '')
        sel_tok = next((t for t in toks if t.type in ('STRING', 'SELECTOR')), None)
        selector = _seltext(sel_tok) if sel_tok is not None else ''
        dur = next((c for c in children if isinstance(c, DurationExpr)), None)
        debounce_ms = _duration_ms(dur)
        body = [c for c in children
                if not isinstance(c, Token)
                and type(c).__name__ not in ('Closer', 'DurationExpr')]
        return ClientListener(event=event, selector=selector, body=body,
                              debounce_ms=debounce_ms, line=open_line)

    def client_every(self, children):
        from mohio_ast import ClientEvery, DurationExpr
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'EVERY'), None)
        open_line = _line(open_token)
        self._validate_closer('every', children, open_line)
        dur = next((c for c in children if isinstance(c, DurationExpr)), None)
        ms = _duration_ms(dur)
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        body = [c for c in children
                if not isinstance(c, Token)
                and type(c).__name__ not in ('Closer', 'DurationExpr')]
        return ClientEvery(ms=ms, name=str(name_tok) if name_tok is not None else '',
                           body=body, line=open_line)

    def client_stop_interval(self, children):
        from mohio_ast import ClientStopInterval
        stop_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'STOP'), None)
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        return ClientStopInterval(name=str(name_tok) if name_tok is not None else '',
                                  line=_line(stop_tok))

    def client_idle_block(self, children):
        from mohio_ast import ClientIdle, DurationExpr
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'ON_IDLE'), None)
        open_line = _line(open_token)
        self._validate_closer('on.idle', children, open_line)
        dur = next((c for c in children if isinstance(c, DurationExpr)), None)
        ms = _duration_ms(dur)
        body = [c for c in children
                if not isinstance(c, Token)
                and type(c).__name__ not in ('Closer', 'DurationExpr')]
        return ClientIdle(ms=ms, body=body, line=open_line)

    def client_listen_key(self, children):
        """`listen for key.press "escape"` (page-wide) or `... on #sel` (keys pressed inside that
        element). The key name is kept as written; mohio_mioscript resolves it and refuses one that is
        not a key, at check and at run alike."""
        from mohio_ast import ClientListener
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'LISTEN'), None)
        open_line = _line(open_token)
        self._validate_closer('listen', children, open_line)
        toks = [c for c in children if isinstance(c, Token)]
        event = next(str(t) for t in toks if t.type in ('KEY_HOLD', 'KEY_RELEASE', 'KEY_PRESS'))
        named = [t for t in toks if t.type in ('STRING', 'SELECTOR')]
        key = _unquote(str(named[0]))
        selector = _seltext(named[1]) if len(named) > 1 else ''
        body = [c for c in children
                if not isinstance(c, Token) and type(c).__name__ != 'Closer']
        return ClientListener(event=event, selector=selector, body=body, key=key, line=open_line)

    def client_listen_change(self, children):
        from mohio_ast import ClientListener
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'LISTEN'), None)
        open_line = _line(open_token)
        self._validate_closer('listen', children, open_line)
        sel_tok = next((c for c in children
                        if isinstance(c, Token) and c.type in ('STRING', 'SELECTOR')), None)
        selector = _seltext(sel_tok) if sel_tok is not None else ''
        body = [c for c in children
                if not isinstance(c, Token) and type(c).__name__ != 'Closer']
        return ClientListener(event='change', selector=selector, body=body, line=open_line)

    def client_listen_end(self, children):
        from mohio_ast import ClientListener
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'LISTEN'), None)
        open_line = _line(open_token)
        self._validate_closer('listen', children, open_line)
        sel_tok = next((c for c in children
                        if isinstance(c, Token) and c.type in ('STRING', 'SELECTOR')), None)
        selector = _seltext(sel_tok) if sel_tok is not None else ''
        body = [c for c in children if not isinstance(c, Token) and type(c).__name__ != 'Closer']
        # 'ended' is the real DOM media event name -- the one a <video>/<audio> element fires
        # when playback reaches its end. No intent mapping needed; it passes straight through.
        return ClientListener(event='ended', selector=selector, body=body, line=open_line)

    def client_put(self, children):
        from mohio_ast import ClientPut
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        sels = [c for c in children if isinstance(c, Token) and c.type in ('STRING', 'SELECTOR')]
        target = _seltext(sels[-1]) if sels else ''
        return ClientPut(source_kind=val[0], source=val[1], target=target)

    def client_inject(self, children):
        from mohio_ast import ClientInject
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        sels = [c for c in children if isinstance(c, Token) and c.type in ('STRING', 'SELECTOR')]
        target = _seltext(sels[-1]) if sels else ''
        # ONLY a Mohio-rendered fragment may be injected as markup, and that fragment arrives as
        # `result` -- the response of the enclosing `send`, which the server marks as rendered. A
        # value, a field, or a string built in the browser is NOT markup and must never become it, so
        # inject REFUSES it rather than silently escaping it: if a developer has asked for markup and
        # cannot have it, the honest answer is a refusal, not a quiet downgrade.
        if val != ('the', 'result'):
            shown = '"..."' if val[0] == 'literal' else str(val[1])
            raise MohioCompileError(
                "inject places a Mohio-rendered fragment as markup, so its source must be `result` -- "
                "the response of the enclosing `send`, which the server marks as rendered. `%s` is a "
                "value, not a fragment, and a value never becomes markup. To place text use "
                "`put %s into %s`; to place markup, return it from a `render fragment` handler and "
                "inject that." % (shown, shown, target),
                code="inject_non_fragment")
        return ClientInject(target=target)

    def client_toggle(self, children):
        from mohio_ast import ClientToggle
        toks = [c for c in children if isinstance(c, Token)]
        attr = next((str(t) for t in toks if t.type == 'NAME'), 'type')
        sel_tok = next((t for t in toks if t.type in ('STRING', 'SELECTOR')), None)
        selector = _seltext(sel_tok) if sel_tok is not None else ''
        betweens = [t for t in toks if t.type == 'STRING' and t is not sel_tok]
        a = _unquote(str(betweens[0])) if len(betweens) > 0 else ''
        b = _unquote(str(betweens[1])) if len(betweens) > 1 else ''
        return ClientToggle(attr=attr, selector=selector, state_a=a, state_b=b)

    def client_literal(self, children):
        s = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        return ('literal', _unquote(str(s)) if s is not None else '')

    def client_the(self, children):
        n = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        return ('the', str(n) if n is not None else 'value')

    def client_subject(self, children):
        n = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        return ('subject', str(n) if n is not None else 'value')

    def cond_valid(self, children):
        n = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        return ('cond', ('valid', str(n) if n is not None else 'email'))

    def cond_matches(self, children):
        s = next((c for c in children if isinstance(c, Token) and c.type in ('STRING', 'SELECTOR')), None)
        return ('cond', ('matches', _seltext(s) if s is not None else ''))

    def cond_empty(self, children):
        return ('cond', ('empty',))

    def cond_notempty(self, children):
        return ('cond', ('notempty',))

    def client_when(self, children):
        cond = next((c[1] for c in children
                     if isinstance(c, tuple) and c and c[0] == 'cond'), ('empty',))
        stmts = [c for c in children if hasattr(c, '__dict__')]
        # An optional repeated subject (`when status is "yes"`), for a shape that matches the
        # server. It is carried up and validated against the check subject in `client_check` --
        # a DIFFERENT name there is a mistake, refused loud rather than silently branching on the
        # real subject regardless of what the author wrote.
        wsubj = next((str(c) for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        wline = next((_line(c) for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        return ('when', cond, stmts, wsubj, wline)

    def client_otherwise(self, children):
        return ('otherwise', [c for c in children if hasattr(c, '__dict__')])

    def client_check(self, children):
        from mohio_ast import ClientCheck
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'CHECK'), None)
        open_line = _line(open_token)
        self._validate_closer('check', children, open_line)
        subject = next((c[1] for c in children
                        if isinstance(c, tuple) and c and c[0] == 'subject'), 'value')
        # A `when <subject> <cond>` whose subject is not the check's subject is a mistake: it
        # reads as branching on that other value but would branch on the check subject, a silent
        # wrong answer. Refuse it, naming both, before it becomes JS.
        for c in children:
            if isinstance(c, tuple) and c and c[0] == 'when' and len(c) > 3 and c[3] is not None:
                if c[3] != subject:
                    raise MohioCompileError(
                        f"`when {c[3]} ...` names a different value than `check {subject}`. A client "
                        f"`check` branches on its own subject, so a `when` either repeats it "
                        f"(`when {subject} is ...`) or drops it (`when is ...`). Use `{subject}`:\n"
                        f"        check {subject}\n            when {subject} is \"...\"",
                        line=c[4] if len(c) > 4 else open_line,
                        code="client_check_subject_mismatch")
        branches = [(c[1], c[2]) for c in children
                    if isinstance(c, tuple) and c and c[0] == 'when']
        otherwise = next((c[1] for c in children
                          if isinstance(c, tuple) and c and c[0] == 'otherwise'), [])
        return ClientCheck(subject=subject, branches=branches,
                           otherwise=otherwise, line=open_line)

    def _client_dom(self, op, children, two=False):
        from mohio_ast import ClientDomOp
        sels = [_seltext(c) for c in children
                if isinstance(c, Token) and c.type in ('STRING', 'SELECTOR')]
        if two:
            return ClientDomOp(op=op, arg=sels[0] if sels else '',
                               selector=sels[1] if len(sels) > 1 else '')
        return ClientDomOp(op=op, selector=sels[0] if sels else '')

    def client_show(self, children):    return self._client_dom('show', children)
    def client_hide(self, children):    return self._client_dom('hide', children)
    def client_enable(self, children):  return self._client_dom('enable', children)
    def client_disable(self, children): return self._client_dom('disable', children)
    def client_reset(self, children):    return self._client_dom('reset', children)
    def client_clear(self, children):    return self._client_dom('clear', children)
    def client_focus(self, children):    return self._client_dom('focus', children)
    def client_scrollto(self, children): return self._client_dom('scrollto', children)
    def client_removeelem(self, children): return self._client_dom('removeelem', children)
    def client_selecttext(self, children): return self._client_dom('selecttext', children)
    def client_togglevis(self, children):  return self._client_dom('togglevis', children)
    def client_play(self, children):       return self._client_dom('play', children)
    def client_pause(self, children):      return self._client_dom('pause', children)
    def client_stopmedia(self, children):  return self._client_dom('stopmedia', children)

    def _client_state(self, children, op):
        from mohio_ast import ClientState
        sel = next((_seltext(c) for c in children
                    if isinstance(c, Token) and c.type in ('STRING', 'SELECTOR')), '')
        state = next((str(c) for c in children
                      if isinstance(c, Token) and c.type in ('STATE_NAME', 'NAME')), '')
        return ClientState(selector=sel, state=state, op=op)

    def client_mark(self, children):      return self._client_state(children, 'add')
    def client_unmark(self, children):    return self._client_state(children, 'remove')
    def client_markstate(self, children): return self._client_state(children, 'toggle')

    def client_validate(self, children):
        from mohio_ast import ClientValidate
        vt = next((str(c) for c in children
                   if isinstance(c, Token) and c.type == 'NAME'), '')
        return ClientValidate(vtype=vt)

    def client_append(self, children):
        from mohio_ast import ClientAppend
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        sels = [c for c in children if isinstance(c, Token) and c.type in ('STRING', 'SELECTOR')]
        target = _seltext(sels[-1]) if sels else ''
        return ClientAppend(source_kind=val[0], source=val[1], target=target)

    def cond_atleastnum(self, children):
        n = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        return ('cond', ('atleastnum', float(str(n)) if n is not None else 0))

    def cond_atmostnum(self, children):
        n = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        return ('cond', ('atmostnum', float(str(n)) if n is not None else 0))

    def cond_all(self, children):
        inner = [c[1] for c in children if isinstance(c, tuple) and c and c[0] == 'cond']
        return ('cond', ('all', inner))

    def cond_any(self, children):
        inner = [c[1] for c in children if isinstance(c, tuple) and c and c[0] == 'cond']
        return ('cond', ('any', inner))

    def client_request(self, children):
        from mohio_ast import ClientRequest
        open_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'REQUEST'), None)
        ordered = [c for c in children
                   if isinstance(c, Token) and c.type in ('STRING', 'SELECTOR')]
        url = _unquote(str(ordered[0])) if ordered else ''
        target = _seltext(ordered[1]) if len(ordered) > 1 else ''
        success, failure = [], []
        for c in children:
            if isinstance(c, tuple) and c and c[0] == '__on_success__':
                success = c[1]
            elif isinstance(c, tuple) and c and c[0] == '__on_failure__':
                failure = c[1]
        return ClientRequest(url=url, target=target,
                             success=success, failure=failure, line=_line(open_tok))

    def _cond_str_op(self, children, opname):
        # Two shapes reach here: the explicit-subject form
        # (value_expr OP value_expr) and the implicit form (`OP STRING`, subject
        # is the check value). Explicit -> a real Condition carrying the subject;
        # implicit -> the subject-less tuple applied to the check value.
        non_tokens = [c for c in children if not isinstance(c, Token)]
        if len(non_tokens) >= 2:
            return Condition(left=non_tokens[0], op=opname, right=non_tokens[1])
        s = next((c for c in children
                  if isinstance(c, Token) and c.type == 'STRING'), None)
        return ('cond', (opname, _unquote(str(s)) if s is not None else ''))

    def cond_contains(self, children):
        return self._cond_str_op(children, 'contains')

    def cond_starts(self, children):
        return self._cond_str_op(children, 'starts')

    def cond_ends(self, children):
        return self._cond_str_op(children, 'ends')

    def cond_minlen(self, children):
        n = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        return ('cond', ('minlen', _whole_number(n, 'at least', 'at least 8 characters')
                         if n is not None else 0))

    def cond_maxlen(self, children):
        n = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        return ('cond', ('maxlen', _whole_number(n, 'at most', 'at most 20 characters')
                         if n is not None else 0))

    def cond_checked(self, children):
        return ('cond', ('checked',))

    def cond_morethan(self, children):
        n = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        return ('cond', ('morethan', _coerce_number(str(n)) if n is not None else 0))

    def cond_lessthan(self, children):
        n = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        return ('cond', ('lessthan', _coerce_number(str(n)) if n is not None else 0))

    def cond_equals(self, children):
        s = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        return ('cond', ('equals', _unquote(str(s)) if s is not None else ''))

    def client_notify(self, children):
        from mohio_ast import ClientNotify
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        return ClientNotify(source_kind=val[0], source=val[1])

    def client_alert(self, children):
        from mohio_ast import ClientAlert
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        return ClientAlert(source_kind=val[0], source=val[1])

    def client_copy_elem(self, children):
        from mohio_ast import ClientCopy
        tok = next((c for c in children
                    if isinstance(c, Token) and c.type == 'SELECTOR'), None)
        return ClientCopy(source_kind='elem', source=str(tok) if tok is not None else '')

    def client_copy_value(self, children):
        from mohio_ast import ClientCopy
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        return ClientCopy(source_kind=val[0], source=val[1])

    def client_share(self, children):
        from mohio_ast import ClientShare
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        return ClientShare(source_kind=val[0], source=val[1])

    def client_share_to(self, children):
        from mohio_ast import ClientShare
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        return ClientShare(source_kind=val[0], source=val[1],
                           destination=str(name_tok) if name_tok is not None else '')

    # `share` with no value shares the CURRENT PAGE (ruled by Ron, 2026-10-03). source is ""
    # (unused for 'page'); _emit_stmt reads window.location.href, never s.source.
    def client_share_page(self, children):
        from mohio_ast import ClientShare
        return ClientShare(source_kind='page', source='')

    def client_share_page_to(self, children):
        from mohio_ast import ClientShare
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        return ClientShare(source_kind='page', source='',
                           destination=str(name_tok) if name_tok is not None else '')

    # `share #element` shares that element's LINK (ruled by Ron, 2026-10-03) -- same SELECTOR
    # token extraction client_copy_elem already uses.
    def client_share_elem(self, children):
        from mohio_ast import ClientShare
        tok = next((c for c in children
                   if isinstance(c, Token) and c.type == 'SELECTOR'), None)
        return ClientShare(source_kind='elem', source=str(tok) if tok is not None else '')

    def client_share_elem_to(self, children):
        from mohio_ast import ClientShare
        tok = next((c for c in children
                   if isinstance(c, Token) and c.type == 'SELECTOR'), None)
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        return ClientShare(source_kind='elem', source=str(tok) if tok is not None else '',
                           destination=str(name_tok) if name_tok is not None else '')

    def client_confirm(self, children):
        from mohio_ast import ClientConfirm
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        return ClientConfirm(source_kind=val[0], source=val[1])

    def client_hold(self, children):
        from mohio_ast import ClientHold
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        return ClientHold(name=str(name_tok) if name_tok is not None else '',
                          source_kind=val[0], source=val[1])

    def client_assign(self, children):
        from mohio_ast import ClientAssign
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        return ClientAssign(name=str(name_tok) if name_tok is not None else '',
                            source_kind=val[0], source=val[1])

    def client_release(self, children):
        from mohio_ast import ClientRelease
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        return ClientRelease(name=str(name_tok) if name_tok is not None else '')

    def client_clear_var(self, children):
        from mohio_ast import ClientClearVar
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        return ClientClearVar(name=str(name_tok) if name_tok is not None else '')

    def client_forget_var(self, children):
        from mohio_ast import ClientForgetVar
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        return ClientForgetVar(name=str(name_tok) if name_tok is not None else '')

    def client_rename(self, children):
        from mohio_ast import ClientRename
        name_toks = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        return ClientRename(name=str(name_toks[0]) if name_toks else '',
                            target=str(name_toks[1]) if len(name_toks) > 1 else '')

    def client_replace_var(self, children):
        from mohio_ast import ClientReplaceVar
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        return ClientReplaceVar(name=str(name_tok) if name_tok is not None else '',
                                source_kind=val[0], source=val[1])

    def client_replace_in(self, children):
        from mohio_ast import ClientReplaceIn
        str_tok = next((c for c in children
                        if isinstance(c, Token) and c.type == 'STRING'), None)
        old = _unquote(str(str_tok)) if str_tok is not None else ''
        val = next((c for c in children if isinstance(c, tuple)), ('literal', ''))
        name_toks = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        target = str(name_toks[0]) if name_toks else ''
        alias = str(name_toks[1]) if len(name_toks) > 1 else ''
        return ClientReplaceIn(old=old, source_kind=val[0], source=val[1],
                               target=target, alias=alias)

    def client_result(self, children):
        tok = next((c for c in children
                    if isinstance(c, Token) and c.type == 'RESULT_REF'), None)
        return ('result', str(tok) if tok is not None else 'result')

    def client_marked(self, children):
        # FAC-03: a runtime-provided root accessed dotted in a client value position (`result.message`
        # inside a client `on.success`) is marked by the pretokenizer as `__USERVAR__result.message`
        # -- NEXT 2 widened that marking across the whole app -- which PREEMPTS the RESULT_REF token,
        # so `client_value` never saw `result.message` and the client statement failed to parse. The
        # marked form is accepted here, unmarked back to the plain dotted access, and emitted as the
        # same raw dotted JS the `result` kind already produces (mohio_mioscript.py). This protects
        # EVERY marked root the same way (result/request/session/... and a user variable named
        # `result` alike): whatever the author dotted through is emitted as its own dotted expression.
        from mohio_pretokenizer import unmark
        tok = next((c for c in children
                    if isinstance(c, Token) and c.type == 'USERVAR_DOTTED'), None)
        expr = unmark(str(tok)) if tok is not None else 'result'
        return ('result', expr)

    def client_on_success(self, children):
        body = [c for c in children if not isinstance(c, Token)]
        return ('__on_success__', body)

    def client_on_failure(self, children):
        body = [c for c in children if not isinstance(c, Token)]
        return ('__on_failure__', body)

    def client_send(self, children):
        from mohio_ast import ClientSend
        open_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'SEND'), None)
        to_idx = next((i for i, c in enumerate(children)
                       if isinstance(c, Token) and c.type == 'TO'), -1)
        before = children[:to_idx] if to_idx >= 0 else children
        after = children[to_idx + 1:] if to_idx >= 0 else []
        form_tok = next((c for c in before
                         if isinstance(c, Token) and c.type in ('SELECTOR', 'STRING')), None)
        url_tok = next((c for c in after
                        if isinstance(c, Token) and c.type == 'STRING'), None)
        success, failure = [], []
        for c in children:
            if isinstance(c, tuple) and c and c[0] == '__on_success__':
                success = c[1]
            elif isinstance(c, tuple) and c and c[0] == '__on_failure__':
                failure = c[1]
        return ClientSend(
            form_selector=_seltext(form_tok) if form_tok is not None else '',
            url=_unquote(str(url_tok)) if url_tok is not None else '',
            success=success, failure=failure, line=_line(open_tok))

    def client_after(self, children):
        from mohio_ast import ClientAfter
        from mohio_ast import DurationExpr
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'STR_AFTER'), None)
        open_line = _line(open_token)
        self._validate_closer('after', children, open_line)
        dur = next((c for c in children if isinstance(c, DurationExpr)), None)
        ms = _duration_ms(dur)
        body = [c for c in children
                if hasattr(c, '__dict__') and type(c).__name__ not in ('Closer', 'DurationExpr')]
        return ClientAfter(ms=ms, body=body, line=open_line)

    def client_goto(self, children):
        from mohio_ast import ClientNav
        s = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        return ClientNav(op='goto', url=_unquote(str(s)) if s is not None else '')

    def client_goback(self, children):
        from mohio_ast import ClientNav
        return ClientNav(op='back')

    def client_reload(self, children):
        from mohio_ast import ClientNav
        return ClientNav(op='reload')

    def new_block(self, children):
        self._reject_quoted_path(children, 'new')
        sh_token = next((c for c in children
                         if isinstance(c, Token) and c.type == 'SH_REF'), None)
        open_line = _line(sh_token)
        shape_name = str(sh_token).replace('sh.', '') if sh_token else ""
        path_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'PATH_LIT'), None)
        path = str(path_token) if path_token else None
        # `new` IS NOT A HANDLER (RULED by Ron, 2026-10-07). `mio check`/`run`/`serve` refuse every
        # `new sh.` line before the parse (mio._check_new_handlers, which lists them all); this is
        # the same refusal for anything that transforms a program without that step. `new` parses
        # only far enough to say so; it is reserved for an arrival condition that is not
        # built yet (T1-NEW-ARRIVAL-CONDITION). `listen for sh.X` builds the handler node itself.
        _at = f" at {path}" if path else ""
        raise MohioCompileError(
            f"Line {open_line}: `new sh.{shape_name}{_at}` is not a handler. A handler for arriving "
            f"data is written `listen for sh.{shape_name}{_at}` and closed with `listen: done`; it "
            f"behaves exactly as `new` did. `mio fmt --write` makes the swap.",
            line=open_line)

    def request_inbound_block(self, children):
        self._reject_quoted_path(children, 'request for')
        """v3.8 grammar renamed request_block -> request_inbound_block"""
        return self.request_block(children)

    def request_block(self, children):
        sh_token = next((c for c in children
                         if isinstance(c, Token) and c.type == 'SH_REF'), None)
        open_line = _line(sh_token)
        shape_name = str(sh_token).replace('sh.', '') if sh_token else ""
        path_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'PATH_LIT'), None)
        self._validate_closer('request', children, open_line)
        body = self._body_without_closer(
            [c for c in children if not isinstance(c, Token)]
        )
        self._refuse_repeated_route_clause(body)
        return RequestBlock(shape=shape_name,
                            path=str(path_token) if path_token else None,
                            body=body, line=open_line)

    def _refuse_repeated_route_clause(self, body):
        """A route verifies its signature ONCE (the last-wins sweep, 2026-11-17). The run reads the
        first `verify signature` line of a route and nothing after it, so a second one, a different
        secret or a tighter `within`, was ignored without a word."""
        from mohio_ast import VerifySignatureDecl
        _refuse_repeated_line("this route", [("verify signature", getattr(b, 'line', 0) or 0)
                                             for b in (body or []) if isinstance(b, VerifySignatureDecl)])

    def change_block(self, children):
        sh_token = next((c for c in children
                         if isinstance(c, Token) and c.type == 'SH_REF'), None)
        open_line = _line(sh_token)
        shape_name = str(sh_token).replace('sh.', '') if sh_token else ""
        self._validate_closer('change', children, open_line)
        body = self._body_without_closer(
            [c for c in children if not isinstance(c, Token)]
        )
        return ChangeBlock(shape=shape_name, body=body, line=open_line)

    def from_connector_block(self, children):
        # Build the real FromConnectorBlock node so the construct is recognized BY NAME. Without this
        # method the AST transformer produced a raw tree, so the deferred-construct check could not
        # see it: `from <connector>` only drew a generic no-wiring WARNING at check and reached its
        # run refusal by fallback, while its sibling handler `change to sh.X` already ERRORS at check.
        # Naming the node makes the two match -- scan_deferred_constructs refuses it at check
        # (declared-not-built) and the interpreter's _exec_FromConnectorBlock refuses it at run. The
        # block is declared-not-built, so the node carries its name and line; the bodies never run.
        from mohio_ast import FromConnectorBlock
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        open_line = _line(name_token)
        return FromConnectorBlock(
            connector=str(name_token) if name_token else "",
            line=open_line,
        )

    def connection_block(self, children):
        self._reject_quoted_path(children, 'connection')
        path_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'PATH_LIT'), None)
        open_line = _line(path_token)
        self._validate_closer('connection', children, open_line)
        body = self._body_without_closer(
            [c for c in children if not isinstance(c, Token)]
        )
        return ConnectionBlock(
            path=str(path_token) if path_token else "",
            body=body, line=open_line,
        )

    def connection_body(self, children):
        return children[0] if children else None

    def on_open_stmt(self, children):
        action = next((c for c in children if not isinstance(c, Token)), None)
        return OnOpen(action=action)

    def on_close_stmt(self, children):
        action = next((c for c in children if not isinstance(c, Token)), None)
        return OnClose(action=action)

    def while_active_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'WHILE_ACTIVE'), None)
        open_line = _line(open_token)
        self._validate_closer('while', children, open_line)
        body = self._body_without_closer(
            [c for c in children if not isinstance(c, Token)]
        )
        return WhileActiveBlock(body=body, line=open_line)

    # -- JOURNEY / PAGE (multi-page model) ---------------------
    # journey = the app's root scope + routing container. Its body holds scope
    # declarations (connect/hold/task/shape/ai.decide/security/...), pages
    # (`page N at /path` = GET routes), an optional `listen for` block, and
    # config/metadata. Pages run in a child of the journey scope, so they inherit
    # everything the journey declared. See Docs/journey-page-design-2026-06-17.md.

    def path_list(self, children):
        # Just the raw path strings. Which keyword (public:/private:/flow:) this
        # list belongs to is now told apart at the journey_body alias level (each
        # of the three got its own -> alias, 2026-08-06) -- path_list itself no
        # longer needs to guess, it only ever builds the list.
        return [str(c) for c in children
                if isinstance(c, Token) and c.type in ('PATH_LIT', 'STRING')]

    # journey-level access-control metadata (2026-08-06). Each of the now-seven aliased
    # journey_body alternatives produces a correctly-tagged JourneyMeta -- never
    # silently collapsed into the same 'path_list' kind the way all three used to be,
    # and never dropped to None the way serves: used to be. private:/public: are read
    # and enforced by _exec_JourneyDecl (real, server-verified-session-based) -- that
    # enforcement is the PRE-EXISTING 403-block mechanism, not yet reconciled to the
    # LOCKED page-classification meaning below (served-but-unlisted, not blocked); see
    # the grammar's journey_body comment. flow: is captured but still not interpreted --
    # no documented source of truth for its intended behavior exists anywhere in this
    # repo (the design doc _exec_JourneyDecl itself cites,
    # Docs/journey-page-design-2026-06-17.md, has never existed in git history), so
    # building a guessed runtime meaning for it was deliberately not done here; only
    # "no longer indistinguishable from public:/private:" was in scope.
    # serves: is captured with its real declared value but likewise not yet enforced --
    # real tenant isolation needs a way to establish a request's tenant identity that
    # does not exist anywhere in the language today (no grant-tenant-shaped primitive),
    # which is new grammar, not a wiring fix, so it stops here pending that ruling.
    #
    # hidden:/authorize: (T1-PAGE-CLASSIFICATION-MODEL, design-locked 2026-08-15) joined
    # the family here: grammar + AST only, same as this comment's flow:/serves: note --
    # _exec_JourneyDecl does not read kind='hidden'/'authorize' at all (ZERO runtime
    # effect, not a silent bug -- serve-layer enforcement is next session's build,
    # tracked in PRODUCTION-BUILD-PLAN.md, not guessed at here).
    # The four classifications carry their own line (from the parse tree's position: path_list has
    # already turned its tokens into plain strings), so a check can name the line a path was declared on.
    @v_args(meta=True)
    def journey_public(self, meta, children):
        paths = next((c for c in children if isinstance(c, list)), [])
        return JourneyMeta(kind='public', value=paths, line=getattr(meta, 'line', 0) or 0,
                           important=_journey_line_label(children, 'public:', getattr(meta, 'line', 0)))

    @v_args(meta=True)
    def journey_unlisted(self, meta, children):
        paths = next((c for c in children if isinstance(c, list)), [])
        return JourneyMeta(kind='unlisted', value=paths, line=getattr(meta, 'line', 0) or 0,
                           important=_journey_line_label(children, 'unlisted:', getattr(meta, 'line', 0)))

    # `private:` IS `unlisted:` UNDER ITS OLD NAME (RULED by Ron 2026-11-14). The same class, so the serve
    # gate, the cascade and the `[important]` floor read one kind; `spelled` lets check warn on the word.
    @v_args(meta=True)
    def journey_private(self, meta, children):
        paths = next((c for c in children if isinstance(c, list)), [])
        return JourneyMeta(kind='unlisted', value=paths, line=getattr(meta, 'line', 0) or 0,
                           important=_journey_line_label(children, 'private:', getattr(meta, 'line', 0)),
                           spelled='private')

    @v_args(meta=True)
    def journey_hidden(self, meta, children):
        paths = next((c for c in children if isinstance(c, list)), [])
        return JourneyMeta(kind='hidden', value=paths, line=getattr(meta, 'line', 0) or 0,
                           important=_journey_line_label(children, 'hidden:', getattr(meta, 'line', 0)))

    @v_args(meta=True)
    def journey_authorize(self, meta, children):
        paths = next((c for c in children if isinstance(c, list)), [])
        return JourneyMeta(kind='authorize', value=paths, line=getattr(meta, 'line', 0) or 0,
                           important=_journey_line_label(children, 'authorize:', getattr(meta, 'line', 0)))

    @v_args(meta=True)
    def journey_suppress(self, meta, children):
        # suppress <code> reason "<why>": value is (code, reason); reason None when not written (check refuses)
        code = next((str(c) for c in children if isinstance(c, Token) and c.type == 'NAME'), "")
        why = next((str(c)[1:-1] for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        return JourneyMeta(kind='suppress', value=(code, why), line=getattr(meta, 'line', 0) or 0)

    def journey_flow(self, children):
        paths = next((c for c in children if isinstance(c, list)), [])
        return JourneyMeta(kind='flow', value=paths)

    def journey_timezone(self, children):
        # T1-DB-TYPED-STORAGE (RULED by Ron, 2026-10-05): the app-wide default zone a datetime
        # with no explicit offset is read in, when its field carries no override of its own.
        # Validated here, at check time, against the one source (mohio_timezones), so a typo'd
        # zone name is caught before it ever reaches a save -- never guessed, never silently
        # accepted.
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        line = getattr(tok, 'line', None) if tok is not None else None
        raw = str(tok) if tok is not None else '""'
        name = raw[1:-1] if len(raw) >= 2 and raw[0] == raw[-1] == '"' else raw
        from mohio_timezones import is_valid_timezone_name, timezone_refusal_message
        if not is_valid_timezone_name(name):
            raise MohioCompileError(
                f"line {line}: {timezone_refusal_message(name)} "
                f"Use one of the names listed in tools/timezone-names-reference.md.", line=line)
        return JourneyMeta(kind='timezone', value=name,
                           important=_journey_line_label(children, 'timezone', line))

    def journey_serves_single(self, children):
        return JourneyMeta(kind='serves', value='single tenant')

    def journey_serves_multiple(self, children):
        return JourneyMeta(kind='serves', value='multiple tenants')

    def journey_body(self, children):
        # Each journey_body wraps exactly one item (declaration / statement /
        # JourneyMeta) already transformed by the time we get here. Historical note:
        # serves:/public:/private:/flow: used to drop to empty -> None here (serves:)
        # or collapse into an indistinguishable generic 'path_list' kind (the other
        # three) -- fixed 2026-08-06 via the five journey_body aliases above, which
        # now each produce their own correctly-tagged JourneyMeta before reaching
        # this generic wrapper.
        return children[0] if children else None

    def journey_decl(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'JOURNEY'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_token) if name_token else None
        self._validate_closer('journey', children, open_line)
        body = [c for c in children
                if not isinstance(c, Token)
                and not isinstance(c, Closer)
                and c is not None]
        # ONE TIMEZONE, ONE TENANCY (the last-wins sweep, 2026-11-17): a journey kept the last of each.
        _refuse_repeated_line(f"journey `{name}`",
                              [(b.kind, getattr(b, 'line', 0) or open_line) for b in body
                               if isinstance(b, JourneyMeta) and b.kind in ('timezone', 'serves')])
        return JourneyDecl(name=name, body=body, line=open_line)

    def _reject_quoted_path(self, children, construct):
        """The path after `at` is an unquoted literal (`at /about`). A quoted string
        there is a common mistake: it used to parse into a stray assignment and serve
        nothing. It is now captured by the grammar and rejected here with the exact
        fix. A direct STRING child of these path-taking rules can only be that
        mis-quoted path slot (body statements arrive as transformed AST nodes)."""
        str_tok = next((c for c in children
                        if isinstance(c, Token) and c.type == 'STRING'), None)
        if str_tok is not None:
            raw = str(str_tok)
            unq = raw[1:-1] if len(raw) >= 2 and raw[0] in '"\'' else raw
            raise MohioCompileError(
                f"paths after `at` are unquoted -- write `at {unq}`, not `at {raw}`. "
                f"A quoted path in this {construct} does not register and the route "
                f"will not serve. Run `mio fmt --write` to fix it automatically.",
                line=_line(str_tok))

    def step_handler(self, children):
        comp = next((c for c in children if isinstance(c, Token) and c.type == 'COMPENSATE'), None)
        undo = next((c for c in children if isinstance(c, Token) and c.type == 'UNDO'), None)
        best = next((c for c in children if isinstance(c, Token) and c.type == 'BEST_EFFORT'), None)
        stmts = [c for c in children if not isinstance(c, Token)]
        if comp is not None:
            return ('compensate', stmts)
        if undo is not None:
            return ('undo', stmts)
        if best is not None:
            return ('best_effort', None)
        # on_failure_handler / on_success_handler already transformed to OnFailure/OnSuccess
        return children[0] if children else None

    def step_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'STEP'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_token) if name_token else ""
        self._validate_closer('step', children, open_line)
        body, undo_body, best_effort, handlers = [], [], False, []
        for c in children:
            if isinstance(c, (Token, Closer)) or c is None:
                continue
            if isinstance(c, tuple):
                kind, payload = c
                if kind in ('compensate', 'undo'):
                    undo_body = payload or []   # both populate the compensation body
                elif kind == 'best_effort':
                    best_effort = True
                continue
            if isinstance(c, (OnFailure, OnSuccess)):
                handlers.append(c)
                continue
            if isinstance(c, Closer):
                continue   # structural terminator, not a body statement
            body.append(c)   # ordinary step body statement
        return StepBlock(name=name, body=body, undo=undo_body,
                         best_effort=best_effort, handlers=handlers, line=open_line)

    def saga_body(self, children):
        return children[0] if children else None

    def saga_decl(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'SAGA'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_token) if name_token else ""
        self._validate_closer('saga', children, open_line)
        steps = [c for c in children if isinstance(c, StepBlock)]
        # SAGA-LEVEL HANDLERS. This used to keep only the StepBlocks and drop every other
        # child on the floor, so a saga-level `on.failure` parsed and then did not exist: the
        # exact silent-drop shape a declaration must never have.
        handlers = [c for c in children if isinstance(c, (OnFailure, OnSuccess))]
        return SagaDecl(name=name, steps=steps, body=handlers, line=open_line)

    # -- FLOW CONTROL ------------------------------------------

    # if_block transformer REMOVED (A6): block-`if` was retired in the No-If canon.
    # `if` is trailing-inline only; multi-branch logic is `check / when / otherwise`.
    # There is no `if_block` grammar rule, so this method was dead drift from v0.1.

    def or_if_clause(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        cond = non_tokens[0] if non_tokens else None
        body = non_tokens[1:]
        return OrIfClause(condition=cond, body=body)

    def otherwise_clause(self, children):
        body = [c for c in children if not isinstance(c, Token)]
        return OtherwiseClause(body=body)

    @staticmethod
    def _validate_lone_otherwise(members, line):
        """T1-OTHERWISE-HARDENING (2026-08-19, Ronnie's FINAL ruling). `otherwise` means "the
        other case" -- with no preceding when/on.failure/on.success declared in the SAME block,
        there is no first case for it to be the OTHER one of, so it is meaningless and fires
        unconditionally, silently, every single time the block runs (a typo'd/deleted `when` --
        or `on.failure`/`on.success` -- degrades into an always-on branch, not a loud error).
        `on.failure`/`on.success` count as a legitimate preceding case, NOT just `when`: a real,
        useful, pre-existing pattern is `on.failure show "broke" / otherwise show "empty"` with
        no `when` at all (find/save/retrieve's own conditional-set fallback after ruling out an
        operational break) -- `tests/test_otherwise_spec.py`'s own "find, otherwise ALONE is the
        fallback" case is exactly this shape, and must keep working. The FIRST version of this
        check (2026-08-19, RUN 2 C1) only checked for `when` and wrongly rejected that pattern on
        every `result_handlers`-based verb (retrieve/save/update/... -- it merely went unnoticed
        because `find` itself routed around the check entirely, see below) -- corrected here,
        not just widened to new sites, when this ruling landed.
        No verb is exempt: this same check is called from every site that assembles a handler
        list, whether it arrives via the shared `result_handlers` wrapper (retrieve/grab/save/
        update/remove/pull/save-or-update/connect/check_mioql/...) or via a bare `result_handler`
        embedded directly in a block's own body grammar (`find_body`/`compare_body` -- the two
        sites RUN 2's C1 missed, since they never pass through `result_handlers` at all) or via
        `check_block`'s own dedicated `check_when*/otherwise_clause?` shape (which structurally
        can never carry on.failure/on.success at all, so the `when`-only condition was always
        already correct there -- this generalized check still reduces to it via the same
        false-if-absent logic)."""
        has_otherwise = any(isinstance(c, OtherwiseClause) for c in members)
        if not has_otherwise:
            return
        has_case = any(isinstance(c, (CheckWhen, OnFailure, OnSuccess)) for c in members)
        if not has_case:
            raise MohioCompileError(
                "otherwise requires a when, on.failure, or on.success -- a lone `otherwise` "
                "with none of those declared in the same block would fire unconditionally "
                "every time, silently, instead of actually being a fallback.",
                line=line)

    def check_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'CHECK'), None)
        open_line = _line(open_token)
        closer_node = next((c for c in children if isinstance(c, Closer)), None)
        # Naming goes on the ACTION: `check score as grade`. The old `check: done as grade`
        # put the name on the closer, which is drift -- accepted for now, action wins.
        name_toks = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        as_name = str(name_toks[0]) if name_toks else None
        if not as_name and closer_node:
            as_name = getattr(closer_node, 'as_name', None)
        non_tokens = [c for c in children
                      if not isinstance(c, (Token, Closer))]
        value = non_tokens[0] if non_tokens else None
        whens = [c for c in non_tokens[1:] if isinstance(c, CheckWhen)]
        otherwise = next((c for c in non_tokens if isinstance(c, OtherwiseClause)), None)
        # T1-OTHERWISE-HARDENING (2026-08-19, Ronnie's FINAL ruling): see
        # _validate_lone_otherwise's own docstring for the full rule. check_block's grammar
        # never carries on.failure/on.success (they are not alternatives in check_when*), so
        # this reduces to "otherwise requires a when" here specifically -- not a special case,
        # the same shared check, just nothing else it could possibly find in this block shape.
        self._validate_lone_otherwise(whens + ([otherwise] if otherwise else []), _line(open_token))
        # THE SAME `when` TWICE (the last-wins sweep, 2026-11-17): a `check` answers from the first
        # arm that matches, so a second arm testing exactly what the first tests can never run.
        # Compared by the arm's own written line, so only a repeat a reader would call the same
        # test is refused.
        _seen_when = {}
        for w in whens:
            key = getattr(w, '_written_test', None)
            if not key:
                continue
            wl = getattr(w, 'line', 0) or 0
            # Two arms from ONE line are one line read as two (`when x is.in colors`), which the split
            # check refuses with its own message; a repeat is two lines.
            if key in _seen_when and _seen_when[key] != wl:
                raise MohioCompileError(
                    f"Line {wl or '?'}: `{key}` is written twice in this `check`, on line "
                    f"{_seen_when[key] or '?'} and line {wl or '?'}. A `check` answers from the first "
                    f"arm that matches, so the arm on line {wl or '?'} can never run. Keep one, or "
                    f"change one test so the two ask different things.",
                    line=wl or 0, code="check_when_twice")
            _seen_when[key] = getattr(w, 'line', 0) or 0
        return CheckBlock(value=value, when_clauses=whens,
                          otherwise=otherwise, as_name=as_name, line=open_line)

    def check_when(self, children):
        # Map condition tokens to canonical condition strings
        condition_map = {
            'WHEN':     'when',
            'ABOVE':    'above',
            'BELOW':    'below',
            'CONTAINS': 'contains',
            'IS_IN':    'is_in',
            'NOT':      'not',
        }
        # Find the condition token -- first Token that maps to a condition
        condition = 'when'
        for c in children:
            if isinstance(c, Token) and c.type in condition_map:
                condition = condition_map[c.type]
                break
        non_tokens = [c for c in children if not isinstance(c, Token)]
        value = non_tokens[0] if non_tokens else None
        body  = non_tokens[1:]
        return self._when_with_test(CheckWhen(value=value, condition=condition, body=body), children)

    def _when_with_test(self, when, children):
        """Give an arm its line and the test it writes, as written (`when x is more than 1`), so a
        `check` can refuse the same test twice. The text is the arm's own line up to an arrow or a
        comment, whitespace collapsed; an arm whose test runs onto a second line carries none."""
        tok = next((c for c in children if isinstance(c, Token)), None)
        ln = _line(tok) if tok is not None else 0
        when.line = ln
        lines = getattr(self, '_source_lines', None) or []
        if ln and ln <= len(lines):
            raw = lines[ln - 1]
            for cut in ('->', '//', '/*'):
                if cut in raw:
                    raw = raw[:raw.index(cut)]
            text = ' '.join(raw.split())
            first_word = text.split(' ', 1)[0].lower() if text else ''
            if first_word in ('when', 'is', 'above', 'below', 'not', 'contains', 'is_in', 'in'):
                when._written_test = text
        return when

    def check_morethan(self, children):
        # `check x / is more than n` -- same comparison as `is above n` (>).
        non_tokens = [c for c in children if not isinstance(c, Token)]
        value = non_tokens[0] if non_tokens else None
        body  = non_tokens[1:]
        return self._when_with_test(CheckWhen(value=value, condition='above', body=body), children)

    def check_lessthan(self, children):
        # `check x / is less than n` -- same comparison as `is below n` (<).
        non_tokens = [c for c in children if not isinstance(c, Token)]
        value = non_tokens[0] if non_tokens else None
        body  = non_tokens[1:]
        return self._when_with_test(CheckWhen(value=value, condition='below', body=body), children)

    def check_mioql_block(self, children):
        # A1 MioQL: check exists / check count / check unique.
        from mohio_ast import CheckMioqlBlock, MatchClause, WhereClause
        toks = [c for c in children if isinstance(c, Token)]
        variant_tok = toks[0].type if toks else ''
        variant = {'CHECK_EXISTS': 'exists', 'CHECK_COUNT': 'count',
                   'CHECK_UNIQUE': 'unique'}.get(variant_tok, '')
        source = next((c for c in children
                       if type(c).__name__ in ('DbRef', 'DottedName')), None)
        rh = next((c for c in children
                   if isinstance(c, Tree) and getattr(c, 'data', '') == 'result_handlers'),
                  None)
        handlers = list(rh.children) if rh is not None else []
        name = ''
        condition = None
        if variant == 'exists':
            # CHECK_EXISTS NAME IN source match_clause handlers closer. The grammar only lists
            # match_clause here (not where_clause -- unlike CHECK_COUNT below), so this form was
            # never actually reachable with a where. WhereClause is captured anyway to match
            # check_exists_bare_block's pattern and stay correct if the grammar ever adds it.
            name_tok = next((c for c in children
                             if isinstance(c, Token) and c.type == 'NAME'), None)
            name = str(name_tok) if name_tok else ''
            condition = _match_condition(children, 'check exists')
        elif variant == 'count':
            # CHECK_COUNT (AS NAME)? IN source (where|match)? handlers closer. The grammar
            # accepts EITHER a where_clause or a match_clause here, but this only ever looked
            # for MatchClause -- a `where` condition parsed fine and was then silently dropped,
            # so `check count as n / where grp is "a"` counted the WHOLE table, not the filtered
            # rows. check_exists_bare_block already had the correct (MatchClause, WhereClause)
            # pattern; mirrored here.
            name_tok = next((c for c in children
                             if isinstance(c, Token) and c.type == 'NAME'), None)
            name = str(name_tok) if name_tok else ''
            condition = _match_condition(children, 'check count')
        elif variant == 'unique':
            # CHECK_UNIQUE IN source_ref match_clause handlers closer (redesigned
            # 2026-08-11, T1-CHECK-UNIQUE-REDESIGN) -- routed through the shared match_clause
            # like exists/count above, same typed extraction they use. This replaces the old
            # bespoke `MATCH_MOD NAME TO value_expr` inline rule, whose overly-broad
            # `type(c).__name__ in ('Literal', 'DottedName')` scan for the value grabbed
            # whichever Literal/DottedName child came first in `children` -- including
            # `source` itself once the pretokenizer turned `db.<table>` into a DottedName
            # (whenever `db` was also a declared connection name), silently binding the
            # WHERE filter to the table reference instead of the intended value. Fix the
            # class (typed, positional extraction via the proven match_pair mechanism), not
            # the instance. match_clause returns a LIST when the source has more than one
            # comma-separated pair -- a composite key (`match a to X, b to Y`); a single
            # MatchClause otherwise.
            # match_clause's block shapes (match any / no.match) parse here structurally
            # (same shared rule as exists/count) but are not wired for a count-based
            # uniqueness check -- silently falling through to "no filter" would count the
            # WHOLE table and report a false "available". _match_condition fails loud on
            # them, the same refusal this branch already carried, now shared with its
            # siblings so all four check forms behave identically.
            condition = _match_condition(children, 'check unique')
        if variant in ('exists', 'unique'):
            _refuse_outcome_handlers_on_check(variant, handlers)
        return CheckMioqlBlock(variant=variant, name=name, source=source,
                              condition=condition, handlers=handlers)

    def check_exists_bare_block(self, children):
        # `check found in db.users / match email to "x" / check: done`
        # Same node as `check exists` — variant 'exists', binds NAME to a boolean.
        from mohio_ast import CheckMioqlBlock, MatchClause, WhereClause
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_tok) if name_tok else ''
        source = next((c for c in children
                       if type(c).__name__ in ('DbRef', 'DottedName')), None)
        condition = _match_condition(children, 'check')
        rh = next((c for c in children
                   if isinstance(c, Tree) and getattr(c, 'data', '') == 'result_handlers'),
                  None)
        handlers = list(rh.children) if rh is not None else []
        _refuse_outcome_handlers_on_check('exists', handlers)
        return CheckMioqlBlock(variant='exists', name=name, source=source,
                               condition=condition, handlers=handlers)

    def each_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'EACH'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        non_tokens = [c for c in children
                      if not isinstance(c, (Token, Closer))]
        collection = non_tokens[0] if non_tokens else None
        body = non_tokens[1:]
        # `take N` bounds the traversal, reusing the word the language already uses for
        # bounding. The NUMBER is the only bare numeric token on the header, so it cannot be
        # confused with anything in the body.
        _take = next((_whole_number(c, 'take', 'take 10') for c in children
                      if isinstance(c, Token) and c.type == 'NUMBER'), None)
        return EachBlock(
            take_n=_take,
            item=str(name_token) if name_token else "",
            collection=collection,
            body=body, line=open_line,
        )

    def repeat_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'REPEAT'), None)
        open_line = _line(open_token)
        non_tokens = [c for c in children
                      if not isinstance(c, (Token, Closer))]
        count = non_tokens[0] if non_tokens else None
        body = non_tokens[1:]
        return RepeatBlock(count=count, body=body, line=open_line)

    def repeat_each(self, children):
        # `repeat each <item> in <collection>` -- canonical collection loop.
        # `repeat` is the verb; `each` is the constraint. Builds the same
        # EachBlock the interpreter already executes, so no interpreter change.
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'REPEAT'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        non_tokens = [c for c in children
                      if not isinstance(c, (Token, Closer))]
        collection = non_tokens[0] if non_tokens else None
        body = non_tokens[1:]
        # `take N` bounds the traversal, reusing the word the language already uses for
        # bounding. The NUMBER is the only bare numeric token on the header, so it cannot be
        # confused with anything in the body.
        _take = next((_whole_number(c, 'take', 'take 10') for c in children
                      if isinstance(c, Token) and c.type == 'NUMBER'), None)
        return EachBlock(
            take_n=_take,
            item=str(name_token) if name_token else "",
            collection=collection,
            body=body, line=open_line,
        )

    def while_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'WHILE'), None)
        open_line = _line(open_token)
        non_tokens = [c for c in children
                      if not isinstance(c, (Token, Closer))]
        cond = non_tokens[0] if non_tokens else None
        body = non_tokens[1:]
        return WhileBlock(condition=cond, body=body, line=open_line)

    def section_block(self, children):
        path_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'PATH_LIT'), None)
        open_line = _line(path_token)
        self._validate_closer('section', children, open_line)
        body = self._body_without_closer(
            [c for c in children if not isinstance(c, Token)]
        )
        return SectionBlock(
            path=str(path_token) if path_token else "",
            body=body, line=open_line,
        )

    # -- DATA OPERATIONS ---------------------------------------

    def retrieve_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'RETRIEVE'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        source = next((c for c in children if isinstance(c, (DbRef, DottedName))), _first_tree(children, 'source_ref'))
        if source is None:
            source = next((c for c in children if isinstance(c, (DottedName, DbRef))), None)
        self._validate_closer('retrieve', children, open_line)
        # Unwrap retrieve_body subtrees -- MatchClause etc. live inside them
        from mohio_ast import MatchBlock, MatchAnyBlock, NoMatchBlock, SqlBlock
        # SqlBlock is a first-class member of the query block: the raw-SQL escape hatch
        # nests inside `retrieve`, and the enclosing retrieve names the result.
        _body_types = (MatchClause, MatchBlock, MatchAnyBlock, NoMatchBlock,
                       WhereClause, AndClause, OrderClause, LimitClause, CacheClause,
                       SqlBlock)
        # retrieve evaluates all three block forms at runtime (see _exec_RetrieveBlock's
        # and/or/not spec builder), so none of them are refused here.
        _RETR_BLOCKS = ('MatchBlock', 'MatchAnyBlock', 'NoMatchBlock')
        body_items = []
        for c in children:
            if _is_tree(c, 'retrieve_body'):
                for item in c.children:
                    if isinstance(item, list):          # comma match -> list of MatchClause
                        body_items.extend(_take_match([item], 'retrieve', _RETR_BLOCKS))
                    elif isinstance(item, Node):
                        # DERIVE, do not enumerate: collect EVERY clause node the grammar put in a
                        # retrieve_body, never a hand-kept allowlist. An allowlist here silently
                        # DROPPED any clause not on it -- `export`, `return`, `inject`, `summarize`,
                        # `calculate`, `join`, `since`, `timespan` -- so a retrieve with one of them
                        # ran, wrote nothing, and reported no error, while the same clause under
                        # `find` worked. Collecting them all lets the deferred-construct check refuse
                        # the not-yet-built ones by name (as it already does for `where`/`order`),
                        # instead of the silent drop. (A retrieve_body child is always a clause node
                        # or a composite-match list; the source and handlers are separate children.)
                        body_items.append(item)
            elif isinstance(c, list):
                body_items.extend(_take_match([c], 'retrieve', _RETR_BLOCKS))
            elif isinstance(c, _body_types):
                body_items.append(c)
        handlers_node = next((c for c in children
                              if _is_tree(c, 'result_handlers')), None)
        handlers = []
        if handlers_node:
            handlers = [c for c in handlers_node.children
                        if isinstance(c, (OnFailure, OnSuccess, OnError, CheckWhen, OtherwiseClause))]
        return RetrieveBlock(
            name=str(name_token) if name_token else "",
            source=source,
            body=body_items,
            handlers=handlers,
            line=open_line,
        )

    def retrieve_mod_block(self, children):
        # retrieve.all/.every/.one/.first/.last/.count NAME (as NAME)? from src ...
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'RETRIEVE_MOD'), None)
        open_line = _line(open_token)
        modifier = None
        if open_token is not None:
            _ot = str(open_token)
            modifier = _ot.split('.', 1)[1] if '.' in _ot else None
        # The RETRIEVE_MOD terminal now matches any `retrieve.<word>` (so an invalid
        # modifier is caught HERE as one unambiguous token, instead of silently
        # leaking to the generic dotted service-call path). Validity is a semantic
        # rule, not a grammar enumeration -- reject anything outside the closed set.
        _VALID_RETRIEVE_MODS = {'one', 'first', 'last', 'all', 'every', 'count'}
        if modifier is not None and modifier not in _VALID_RETRIEVE_MODS:
            raise MohioCompileError(
                f"Unknown retrieve modifier 'retrieve.{modifier}'.\n"
                f"Valid modifiers are: "
                f"{', '.join('retrieve.' + m for m in ['one','first','last','all','every','count'])}.\n"
                f"Use plain 'retrieve' for a single record, or one of the modifiers above.",
                line=open_line)
        name_tokens = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        name_token = name_tokens[0] if name_tokens else None
        alias = str(name_tokens[1]) if len(name_tokens) > 1 else None
        source = next((c for c in children if isinstance(c, (DbRef, DottedName))), _first_tree(children, 'source_ref'))
        if source is None:
            source = next((c for c in children if isinstance(c, (DottedName, DbRef))), None)
        # Forgiving closer: accept either `retrieve: done` or the modifier form
        # `retrieve.all: done` (normalize the latter to the base before validating).
        for _c in children:
            if isinstance(_c, Closer) and getattr(_c, 'block_name', None) \
                    and str(_c.block_name).startswith('retrieve.'):
                _c.block_name = 'retrieve'
        self._validate_closer('retrieve', children, open_line)
        from mohio_ast import MatchBlock, MatchAnyBlock, NoMatchBlock, SqlBlock
        _RETR_MOD_BLOCKS = ('MatchBlock', 'MatchAnyBlock', 'NoMatchBlock')
        # Only a clause genuinely wrapped in a retrieve_body subtree is ever collected by the
        # DERIVE branch below; a bare Node at this top level is the source/closer/handlers --
        # never a clause -- so the OUTER branch stays restricted to real top-level clause
        # siblings, same as retrieve_block just above.
        _body_types = (MatchClause, MatchBlock, MatchAnyBlock, NoMatchBlock,
                       WhereClause, AndClause, OrderClause, LimitClause, CacheClause, SqlBlock)
        # DERIVE, do not enumerate (same fix, same rationale, as retrieve_block just above):
        # a hand-kept allowlist here silently DROPPED any clause not on it -- confirmed live,
        # `retrieve.all rows from db.x / with ... with: done` ran, returned every row of the
        # OUTER table unjoined, and reported no error, the exact class this method's sibling
        # was already fixed for. `join_block` (JOINS UNIT 6) was the clause that surfaced it,
        # but the allowlist was also missing export/return/inject/summarize/calculate/since/
        # timespan -- every one of those silently dropped on a `.all`/`.count`/`.first`/
        # `.last`/`.every` retrieve while working on the bare `retrieve one` form right above.
        # Collecting every clause node lets the deferred-construct check refuse the unbuilt
        # ones by name, instead of the silent drop.
        body_items = []
        for c in children:
            if _is_tree(c, 'retrieve_body'):
                for item in c.children:
                    if isinstance(item, list):
                        body_items.extend(_take_match([item], 'retrieve', _RETR_MOD_BLOCKS))
                    elif isinstance(item, Node):
                        body_items.append(item)
            elif isinstance(c, list):
                body_items.extend(_take_match([c], 'retrieve', _RETR_MOD_BLOCKS))
            elif isinstance(c, _body_types):
                body_items.append(c)
        handlers_node = next((c for c in children
                              if _is_tree(c, 'result_handlers')), None)
        handlers = []
        if handlers_node:
            handlers = [c for c in handlers_node.children
                        if isinstance(c, (OnFailure, OnSuccess, OnError, CheckWhen, OtherwiseClause))]
        return RetrieveBlock(
            name=str(name_token) if name_token else "",
            alias=alias,
            modifier=modifier,
            source=source,
            body=body_items,
            handlers=handlers,
            line=open_line,
        )

    def pull_block(self, children):
        from mohio_ast import PullBlock
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'PULL'), None)
        open_line = _line(open_token)
        # result name — a NAME immediately after the PULL verb: `pull picks up to N from ...`
        # (mirrors `retrieve NAME from ...`). up/to are keyword tokens, so the only bare NAME on
        # the head is the result binding. Absent = an unnamed pull (side-effect / handler-consumed).
        result_name = next((c for c in children
                            if isinstance(c, Token) and c.type == 'NAME'), None)
        # limit — NUMBER after "up to" (absent for the bare `pull from` form)
        num_tok = next((c for c in children
                        if isinstance(c, Token) and c.type == 'NUMBER'), None)
        limit = _whole_number(num_tok, 'up to', 'pull up to 5 from') if num_tok else None
        # random flag — `pull up to N random from`
        is_random = any(isinstance(c, Token) and c.type == 'RANDOM_KW'
                        for c in children)
        # source — db table (held-list / find-result sources are a pending design item)
        source = next((c for c in children if isinstance(c, (DbRef, DottedName))), None)
        if source is None:
            sr = _first_tree(children, 'source_ref')
            if sr is not None:
                source = next((cc for cc in sr.children
                               if isinstance(cc, (DbRef, DottedName))), None)

        # body (where / order / match) — used when pulling straight from a db table
        _body_types = (MatchClause, WhereClause, AndClause, OrderClause, LimitClause)
        body_items = []
        for c in children:
            if _is_tree(c, 'pull_body'):
                for item in c.children:
                    if isinstance(item, list) or type(item).__name__ in _MATCH_NODE_NAMES:
                        body_items.extend(_flatten_match(item))
                    elif isinstance(item, _body_types):
                        body_items.append(item)
            elif isinstance(c, list) or type(c).__name__ in _MATCH_NODE_NAMES:
                body_items.extend(_flatten_match(c))
            elif isinstance(c, _body_types):
                body_items.append(c)
        # T1-PULL-FILTER-UNBUILT (2026-08-24): a `match`/`where` here is carried into node.body
        # but the EXECUTOR never reads it (see _exec_PullBlock). The refusal lives there, at the
        # layer that actually cannot do the work -- `pull ... where ...` is a grammar-valid form
        # the language accepts (mohio_test_grammar.py's `pull_bounded` asserts exactly that), so
        # refusing it at transform time would shrink the accepted surface rather than report a
        # missing capability.
        # handlers
        handlers_node = next((c for c in children
                              if _is_tree(c, 'result_handlers')), None)
        handlers = []
        if handlers_node:
            handlers = [c for c in handlers_node.children
                        if isinstance(c, (OnFailure, OnSuccess, OnError, CheckWhen, OtherwiseClause))]
        # result binding: the name on the OPENER (`pull picks up to N from ...`), mirroring
        # `retrieve NAME from ...`. The retired closer form `pull: done as NAME` no longer binds
        # (naming goes on the action head, never on a closer).
        as_name = str(result_name) if result_name else None
        return PullBlock(limit=limit, source=source, random=is_random,
                         body=body_items, handlers=handlers,
                         as_name=as_name, line=open_line)

    def _create_field(self, create_body_tree, line):
        """Build a FieldValue from a create_body subtree (NAME + value). Nested
        create fields are not executable yet -> fail loud rather than drop."""
        from mohio_ast import FieldValue
        fname = next((str(k) for k in create_body_tree.children
                      if isinstance(k, Token) and k.type == 'NAME'), None)
        if fname is None:
            return None
        value = None
        for k in create_body_tree.children:
            if isinstance(k, Token):
                continue
            if _is_tree(k, 'create_field_body'):
                for vk in k.children:
                    if _is_tree(vk, 'create_body'):
                        raise MohioCompileError(
                            f"nested 'create' fields are not executable yet "
                            f"(field '{fname}').\nUse flat fields for now: "
                            f"'create Report' then 'name value' lines, one per field.",
                            line=line)
                    value = vk
                    break
            elif _is_tree(k, 'create_body'):
                raise MohioCompileError(
                    f"nested 'create' fields are not executable yet (field '{fname}').\n"
                    f"Use flat fields for now: 'create Report' then 'name value' lines.",
                    line=line)
            else:
                value = k
            if value is not None:
                break
        return FieldValue(name=fname, value=value)

    def then_chain(self, children):
        """head then step then step... -> ThenChain(steps=[...]).
        THEN tokens are separators; each remaining child is a chain step
        (already-transformed action/assignment/value node)."""
        from mohio_ast import ThenChain
        steps = [c for c in children
                 if not (isinstance(c, Token) and c.type == 'THEN')]
        return ThenChain(steps=steps,
                         line=_line(children[0]) if children else 0)

    def chain_unit(self, children):
        # chain_unit wraps a single action/assignment/value node -- unwrap it.
        return children[0] if children else None

    def run_async_block(self, children):
        # 'run async' parses + validates today but has no real async runtime and
        # the executor ignores the task -- a fail-late trap (dies at runtime as a
        # generic "No executor", or silently runs nothing). Fail loud at compile
        # instead, pointing to the working synchronous path. Reverse this (wire a
        # real transformer + executor) when async lands.
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'RUN'), None)
        raise MohioCompileError(
            "'run async' isn't implemented yet -- async execution is a future "
            "release.\n"
            "  Run the task synchronously for now (drop 'async'), or sequence work "
            "with a 'then' pipeline.\n"
            "  (Failing at compile so it can't silently run nothing or mislead you "
            "into thinking it ran concurrently.)",
            line=_line(open_token))

    def wait_for_stmt(self, children):
        # 'wait for' is a pure no-op today (async coordination is Phase 2). Fail
        # loud at compile rather than silently doing nothing.
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'WAIT'), None)
        raise MohioCompileError(
            "'wait for' isn't implemented yet -- async coordination is a future "
            "release.\n"
            "  It currently has no effect; run work in order (synchronously) until "
            "async lands.",
            line=_line(open_token))

    def empty_list_decl(self, children):
        """NAME as list TYPE  (no value) -> empty growable list of TYPE.
        Emits Assignment(value=None, type_name='list <elem>') which the executor
        initializes to an empty list. Distinct from `hold` (fixed)."""
        from mohio_ast import Assignment
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        # element type is the last token (TYPE_NAME / NAME / SH_REF) after LIST_KW
        elem = None
        for c in children:
            if isinstance(c, Token) and c.type in ('TYPE_NAME', 'SH_REF'):
                elem = str(c)
            elif isinstance(c, Token) and c.type == 'NAME' and c is not name_token:
                elem = str(c)
        return Assignment(name=str(name_token) if name_token else "",
                          type_name=f"list {elem}" if elem else "list",
                          value=None,
                          line=_line(name_token))

    def create_list_block(self, children):
        """create list NAME / value / ... / create: done  -> a populated list, block form.
        Same target as the inline form: Assignment(value=ListLiteral(items)). Items are the
        value_expr children; the Closer and the CREATE/LIST/NAME tokens are excluded."""
        from mohio_ast import Assignment, ListLiteral, Closer
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'CREATE'), None)
        self._validate_closer('create', children, _line(open_token))
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        items = [c for c in children
                 if not isinstance(c, Token) and not isinstance(c, Closer)]
        return Assignment(name=str(name_token) if name_token else "",
                          type_name="list",
                          value=ListLiteral(items=items),
                          line=_line(name_token))

    def list_lit_decl(self, children):
        """NAME as list VALUE, VALUE, ...  -> a list declared with its items inline.
        Reuses the proven ListLiteral evaluator: Assignment(value=ListLiteral(items)) which the
        executor evaluates to MohioValue([...], 'list'). The empty-typed form (`as list text`) is
        empty_list_decl; this one carries literal values."""
        from mohio_ast import Assignment, ListLiteral
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        items = [c for c in children if not isinstance(c, Token)]
        return Assignment(name=str(name_token) if name_token else "",
                          type_name="list",
                          value=ListLiteral(items=items),
                          line=_line(name_token))

    def create_block(self, children):
        """create NAME (as sh.Shape)? (from <src>)? / field value... / create: done
        Emits a CreateBlock node matching _exec_CreateBlock (name, shape,
        from_source, body[FieldValue]). (Was 'make' -- retired to 'create'.)"""
        from mohio_ast import CreateBlock
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'CREATE'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_token) if name_token else ''
        sh_token = next((c for c in children
                         if isinstance(c, Token) and c.type == 'SH_REF'), None)
        shape = str(sh_token) if sh_token else None
        # from_source: first non-token child following a FROM token
        from_source = None
        from_idx = next((i for i, c in enumerate(children)
                         if isinstance(c, Token) and c.type == 'FROM'), None)
        if from_idx is not None:
            for c in children[from_idx + 1:]:
                if not isinstance(c, Token):
                    from_source = c
                    break
        self._validate_closer('create', children, open_line)
        body = []
        for c in children:
            if _is_tree(c, 'create_body'):
                fv = self._create_field(c, open_line)
                if fv is not None:
                    body.append(fv)
        return CreateBlock(name=name, shape=shape, from_source=from_source,
                           body=body, line=open_line)

    def make_retired_block(self, children):
        """'make' is retired -> 'create'. Fail loud (with a precise pointer)
        instead of letting `make X` silently parse as an assignment."""
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'MAKE'), None)
        raise MohioCompileError(
            "'make' is retired -- use 'create'.\n"
            "  'create' builds an object from pieces (create Report / name value / "
            "create: done).\n"
            "  'ai.create' builds one from nothing using AI.\n"
            "  Rename 'make' to 'create' (and 'make: done' to 'create: done').",
            line=_line(open_token))

    def join_block(self, children):
        # Native JOIN: `with <alias> from db.inner / match <inner_field> to <outer_ref> / with: done`,
        # nested inside a find (or retrieve). `with` = LEFT JOIN, `with.required` = INNER, `with.all`
        # = FULL OUTER. Builds the JoinBlock; the find executor pushes it down to one query per engine
        # and nests the children on each parent. Forms not yet built (with.all, a per-parent `up to`,
        # an outer page combined with a join, a join on retrieve or on Mongo) are refused at run with
        # a pointer to the unit that adds them -- the grammar accepts them so the message can teach.
        from mohio_ast import JoinBlock
        variant_tok = next((c for c in children if isinstance(c, Token)
                            and c.type in ('WITH', 'WITH_REQUIRED', 'WITH_ALL')), None)
        variant = {'WITH': 'with', 'WITH_REQUIRED': 'with.required',
                   'WITH_ALL': 'with.all'}[variant_tok.type]
        name_tok = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_tok) if name_tok is not None else ''
        source = next((c for c in children if isinstance(c, (DbRef, DottedName))),
                      _first_tree(children, 'source_ref'))
        self._validate_closer('with', children, _line(variant_tok))
        body = []
        for c in children:
            if _is_tree(c, 'join_body'):
                for item in c.children:
                    if isinstance(item, list):          # composite `match a to X, b to Y`
                        body.extend(item)
                    elif item is not None and not isinstance(item, Token):
                        body.append(item)
            elif isinstance(c, list):
                body.extend(c)
        return JoinBlock(variant=variant, name=name, source=source, body=body,
                         line=_line(variant_tok))

    # THE ARGUMENTS THE WRONG WAY ROUND, for all three grow verbs. They share one shape
    # (`<verb> <value> to <name>`), so they shared one failure: with the target written as a
    # string the line matched no rule at all, fell apart into two junk assignments, and CHECKED
    # CLEAN while doing nothing. Measured before this: `add colors to "green"` left the list at
    # two items and `append name to "-x"` left the text unchanged, and the only signal was a
    # pair of warnings about variables named `add` and `to` being set and never used, which
    # names neither the verb nor the mistake.
    _REVERSED_GROW = {
        'add':     ("add grows a list",
                    "add <value> to <list-name>",
                    'add "green" to colors'),
        'append':  ("append puts a value on the end",
                    "append <value> to <name>",
                    'append "-2026" to filename'),
        'prepend': ("prepend puts a value on the front",
                    "prepend <value> to <name>",
                    'prepend "TXN-" to reference_number'),
    }

    def _refuse_reversed_grow(self, verb, children):
        what, form, example = self._REVERSED_GROW[verb]
        tok = next((c for c in children if isinstance(c, Token)), None)
        raise MohioCompileError(
            "`" + verb + "` has its two parts the wrong way round here.\n"
            + what + ", and the thing being grown is named LAST: " + form + ".\n"
            "The target is a name, never a piece of text, so a quoted value on the right of "
            "`to` is the giveaway.\n"
            "Write it as:  " + example,
            line=_line(tok))

    def add_reversed(self, children):
        self._refuse_reversed_grow('add', children)

    def append_reversed(self, children):
        self._refuse_reversed_grow('append', children)

    def prepend_reversed(self, children):
        self._refuse_reversed_grow('prepend', children)

    def find_block(self, children):
        from mohio_ast import (SummarizeBlock, CalculateBlock,
                               PaginateClause, CursorClause, SkipClause,
                               MatchBlock, MatchAnyBlock, NoMatchBlock, ExportClause,
                               TimespanRef, SqlBlock, JoinBlock)
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'FIND'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        source = next((c for c in children if isinstance(c, (DbRef, DottedName))), _first_tree(children, 'source_ref'))
        self._validate_closer('find', children, open_line)
        # group_by: find <name> by <groupby_expr> in db.X
        gb_tree = _first_tree(children, 'groupby_expr')
        group_by = None
        if gb_tree is not None:
            group_by = next((str(c) for c in gb_tree.children), None)
        # Unwrap find_body subtrees
        _BODY = (WhereClause, AndClause, MatchClause, OrderClause, LimitClause, CacheClause,
                 ReturnClause, SummarizeBlock, CalculateBlock,
                 PaginateClause, CursorClause, SkipClause,
                 MatchBlock, MatchAnyBlock, NoMatchBlock, ExportClause, TimespanRef,
                 # A nested `sql` block was NOT in this allowlist, so it fell straight through
                 # and was dropped: `find x in db.t / sql / UPDATE ... / sql: done` reached the
                 # interpreter with an EMPTY body, the executor was never called, and the write
                 # vanished with nothing said. The identical block under `retrieve` persisted, so
                 # the same program did two different things depending on which read verb
                 # enclosed it. Same shape as the composite-match drop described just above,
                 # one item over.
                 SqlBlock,
                 # A native join block (with / with.required / with.all). Not in this allowlist
                 # before native joins were built, so it would have fallen through and been dropped.
                 JoinBlock)
        # A composite `match a to X, b to Y` arrives as a LIST of MatchClause, which is not an
        # instance of anything in _BODY -- it used to fall straight through this allowlist and
        # find silently returned the WHOLE table (`match location to "hall", status to "NOPE"`
        # answered every row instead of none). Collect match nodes through the shared helper;
        # find evaluates all three block forms at runtime, so none of them are refused here.
        _FIND_BLOCKS = ('MatchBlock', 'MatchAnyBlock', 'NoMatchBlock')
        body_items = []
        for c in children:
            if _is_tree(c, 'find_body'):
                for item in c.children:
                    if isinstance(item, list):
                        body_items.extend(_take_match([item], 'find', _FIND_BLOCKS))
                    elif isinstance(item, _BODY):
                        body_items.append(item)
            elif isinstance(c, list):
                body_items.extend(_take_match([c], 'find', _FIND_BLOCKS))
            elif isinstance(c, _BODY):
                body_items.append(c)
        # A SINGULAR clause written twice used to silently keep the LAST one. Found while
        # fixing the multi-key sort (2026-09-02): `up to 3` then `up to 1` returned one row,
        # and `skip 1` then `skip 3` skipped three -- the earlier line discarded, no error,
        # `mio check` clean. `order.` is the ONE clause that legitimately repeats (that is the
        # multi-key form), so it is not in this list. Refused at compile time because the
        # duplicate is visible in the source, and the message names which line lost.
        _ONCE_ONLY = {
            'LimitClause':    'up to',
            'SkipClause':     'skip',
            'PaginateClause': 'paginate by',
            'CursorClause':   'cursor',
            'ExportClause':   'export',
        }
        _seen = {}
        for _item in body_items:
            _kind = type(_item).__name__
            _word = _ONCE_ONLY.get(_kind)
            if _word is None:
                continue
            if _kind in _seen:
                raise MohioCompileError(
                    f"`{_word}` is written twice in this find. Only one is used and the other "
                    f"is discarded, which is why this is refused rather than guessed at: there "
                    f"is no reading of two `{_word}` lines that is obviously right. Keep the "
                    f"one you meant and delete the other. (`order.up` / `order.down` is the "
                    f"exception -- those DO repeat, and sort by each key in the order written.)",
                    line=getattr(_item, 'line', None) or open_line)
            _seen[_kind] = _item

        # find ... random.N  — RANDOM_N token lands inside a find_body wrapper;
        # extract the integer (random.3 -> 3) so the executor can sample.
        random_n = None
        for c in children:
            toks = c.children if _is_tree(c, 'find_body') else ([c] if isinstance(c, Token) else [])
            for tk in toks:
                if isinstance(tk, Token) and tk.type == 'RANDOM_N':
                    try:
                        random_n = int(str(tk).split('.', 1)[1])
                    except (IndexError, ValueError):
                        random_n = None
        # find_block has no `result_handlers` in the grammar -- its handlers arrive inside
        # find_body wrappers. The _BODY allowlist above did not list them, so on.failure,
        # on.success and otherwise were SILENTLY DROPPED: they parsed, checked clean, and
        # never ran. Collect them from both places, and include OtherwiseClause (design spec:
        # otherwise is the final fallback of any verb block when no handler fired).
        from mohio_ast import OtherwiseClause as _Otherwise
        _HANDLERS = (OnFailure, OnSuccess, OnError, _Otherwise, CheckWhen)
        handlers = []
        for c in children:
            if _is_tree(c, 'result_handlers') or _is_tree(c, 'find_body'):
                handlers.extend(h for h in c.children if isinstance(h, _HANDLERS))
            elif isinstance(c, _HANDLERS):
                handlers.append(c)
        # `by day` / `by merchant by day` -- the time bucket arrives as a tagged tuple from
        # time_group_clause. It used to be discarded entirely, so every bucket compiled the same.
        time_bucket = None
        for _c in children:
            _cands = (_c.children if _is_tree(_c, 'find_body') else [_c])
            for _it in _cands:
                if isinstance(_it, tuple) and len(_it) == 3 and _it[0] == '__time_group__':
                    if _it[2]:
                        time_bucket = _it[2]
                    if _it[1] and group_by is None:
                        group_by = _it[1]
        # T1-OTHERWISE-HARDENING (2026-08-19, Ronnie's FINAL ruling): find's handlers arrive via
        # a bare `result_handler` embedded directly in find_body, never through the shared
        # result_handlers wrapper -- so RUN 2's C1 fix (in that wrapper's transformer) never
        # reached find at all. Same shared check as every other block now.
        self._validate_lone_otherwise(handlers, open_line)
        # `find ... by <field>` GROUPS, but the interpreter only ever reads `group_by` when a
        # `summarize` block is present -- so without one it was set and silently dropped, and
        # `find totals by status in db.orders` returned every row ungrouped (3 rows for 2
        # statuses) with no error. The shipped mioql-user-guide taught exactly that form, under
        # the heading "Group with `by`".
        #
        # CORRECTED 2026-09-01, and the correction is the point. The first version of this
        # message said grouping was "not built in this release" and that `summarize` "does not
        # parse in this build". BOTH WERE FALSE. `_apply_summarize` groups correctly and has
        # all along; summarize parses fine. What was actually broken was the pretokenizer
        # folding `amount.sum` into a single token whenever `amount` was also a declared name --
        # and saving a field is what declares it, so every realistic program failed at the
        # summarize closer with an error naming nothing. One broken form was read as three
        # missing features, and the fix shipped a message telling developers a working feature
        # did not exist. Verified before rewriting this: grouping returns
        # [{'status': 'open', 'total': 30}, {'status': 'shut', 'total': 5}].
        #
        # The refusal itself stays. `by` alone still groups nothing, and with no aggregates
        # there is no answer to what each group's row should CONTAIN -- inventing one would be
        # a second guess on top of the first. What changes is that the message can now point at
        # the form that fixes it, because that form works.
        if group_by and not any(type(b).__name__ == 'SummarizeBlock' for b in body_items):
            _g = str(group_by)
            _nl = chr(10)
            raise MohioCompileError(
                (f"Line {open_line} -- " if open_line else "") +
                "`find ... by " + _g + "` groups the rows, but nothing here says what each "
                "group should come back AS, so the grouping would be dropped and every row "
                "handed back as though it had been applied." + _nl +
                "    Add a `summarize` block naming the totals you want:" + _nl +
                "        find totals by " + _g + " in db.<table>" + _nl +
                "            summarize" + _nl +
                "                total <field>.sum" + _nl +
                "            summarize: done" + _nl +
                "        find: done" + _nl +
                "    Or drop the `by " + _g + "` to read the rows as they are.")
        return FindBlock(
            name=str(name_token) if name_token else "",
            group_by=group_by,
            time_bucket=time_bucket,
            source=source,
            body=body_items,
            handlers=handlers,
            random_n=random_n,
            line=open_line,
        )

    def save_block(self, children):
        _refuse_adjust_outside_update(children, 'save')
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'SAVE'), None)
        open_line = _line(open_token)
        # source_ref is transformed bottom-up to DbRef/DottedName before save_block runs
        source = next((c for c in children
                       if isinstance(c, (DbRef, DottedName, ShRef))), None)
        if source is None:
            source = next((c for c in children if isinstance(c, (DbRef, DottedName))), _first_tree(children, 'source_ref'))
        self._validate_closer('save', children, open_line)
        # Every field line is a FieldValue: `name to value` names its field literally (save_field),
        # so there is no other kind of field line to collect.
        fields = [c for c in children if isinstance(c, FieldValue)]
        self._refuse_two_fields_on_one_line(fields, 'save')
        self._refuse_repeated_field(fields, 'save')
        handlers_node = next((c for c in children
                              if _is_tree(c, 'result_handlers')), None)
        handlers = []
        if handlers_node:
            handlers = [c for c in handlers_node.children
                        if isinstance(c, (OnFailure, OnSuccess, OnError, CheckWhen, OtherwiseClause))]
        # optional `save ... as NAME` capture: the NAME token right after AS
        alias = None
        dedupe_fields = []
        for i, c in enumerate(children):
            if isinstance(c, Token) and c.type == 'AS':
                alias = next((str(c2) for c2 in children[i + 1:]
                              if isinstance(c2, Token) and c2.type == 'NAME'), None)
            elif isinstance(c, Token) and c.type == 'UNLESS':
                # `unless a, b exists` -> name_list subtree of NAME tokens. Collect ALL of
                # them: together they identify one logical row (composite dedupe key). A
                # single field is just a one-element list, so that path is unchanged.
                nl = next((c2 for c2 in children[i + 1:] if _is_tree(c2, 'name_list')), None)
                if nl is not None:
                    dedupe_fields = [str(t) for t in nl.children if isinstance(t, Token)]
                else:
                    one = next((str(c2) for c2 in children[i + 1:]
                                if isinstance(c2, Token) and c2.type == 'NAME'), None)
                    dedupe_fields = [one] if one else []
        return SaveBlock(target=source, fields=fields, handlers=handlers,
                         alias=alias, dedupe_fields=dedupe_fields, line=open_line)

    def save_all_block(self, children):
        # Build SaveAllBlock so it reaches _exec_SaveAllBlock instead of staying a
        # raw Tree (which made the executor dead code -- same bug class as cm.purge).
        # Grammar: SAVE ALL? TO <target source_ref> FROM <source value_expr>
        #          result_handlers closer  -- TO/FROM tokens survive, so extract by
        #          position (target = child after TO, source = child after FROM).
        from mohio_ast import SaveAllBlock
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'SAVE'), None)
        open_line = _line(open_token)
        self._validate_closer('save', children, open_line)
        target = source = None
        for i, c in enumerate(children):
            if isinstance(c, Token) and c.type == 'TO' and i + 1 < len(children):
                target = children[i + 1]
            elif isinstance(c, Token) and c.type == 'FROM' and i + 1 < len(children):
                source = children[i + 1]
        handlers = []
        rh = _first_tree(children, 'result_handlers')
        if rh is not None:
            # This list said only (OnSuccess, OnFailure). `when` and `otherwise` PARSED,
            # `mio check` reported no errors, and the transformer threw them away without
            # a word -- so a conditional set on a `save all` did nothing at all. Every
            # other verb block was widened for the two-stage model; this one was missed.
            # The allowlist disease: a list that does not name a thing does not fail, it
            # silently substitutes nothing.
            handlers = [h for h in rh.children
                        if isinstance(h, (OnSuccess, OnFailure, CheckWhen, OtherwiseClause))]
        return SaveAllBlock(target=target, source=source, handlers=handlers, line=open_line)

    def remove_all_spaced(self, children):
        # `remove all from db.x` (spaced) -- not valid. Fail loud rather than let
        # it silently no-op. Point to the dotted, destructive-explicit form.
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'REMOVE'), None)
        raise MohioCompileError(
            "'remove all' (with a space) isn't valid -- it would silently delete "
            "nothing.\n"
            "  To clear an entire table, use the dotted form: "
            "'remove.all from db.<table>'.\n"
            "  To delete specific rows, use 'remove from db.<table> where "
            "<field> is <value>'.")

    def on_failure_spaced(self, children):
        # `on failure` (spaced) -- not valid. Without this guard it silently misparses
        # into stray bare assignments (on = failure) and the enclosing block collapses
        # around it with no loud error at the mistake -- measured 2026-08-10,
        # PARSE-COST-MEASUREMENT.md. Fail loud instead, pointing to the dotted form.
        raise MohioCompileError(
            "on failure (two words) isn't available yet. Use the dot form: on.failure. "
            "The dot joins the words into one unit so the grouping is unambiguous. The "
            "two-word form is coming in the Rust conversion.")

    def on_success_spaced(self, children):
        # Same guard as on_failure_spaced, mirrored for `on success` (spaced).
        raise MohioCompileError(
            "on success (two words) isn't available yet. Use the dot form: on.success. "
            "The dot joins the words into one unit so the grouping is unambiguous. The "
            "two-word form is coming in the Rust conversion.")

    def modify_as_spaced(self, children):
        # `modify as X` (spaced) -- not valid. Without this guard it silently misparses into
        # an unrelated statement (confirmed live: a mioconnect_call aliasing "modify" as X)
        # with no error at the mistake -- measured 2026-08-10, PARSE-COST-MEASUREMENT.md. Fail
        # loud instead, pointing to the dotted form.
        raise MohioCompileError(
            "modify as (two words) isn't available yet. Use the dot form: modify.as. "
            "The dot joins the words into one unit so the grouping is unambiguous. The "
            "two-word form is coming in the Rust conversion.")

    def ai_decide_sec_bare(self, children):
        # `sec.<word>` used bare inside ai.decide (no trailing `NAME value`, e.g. bare
        # `sec.non_critical` with no `reason "..."`). None of the six real sec.* constructs are
        # wired as ai.decide clauses -- fail loud and name the word, pointing at where sec.*
        # actually lives, rather than let it fall through to the generic statement catch-all
        # and corrupt the next body line's parse.
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'SEC_DOTTED_ANY'), None)
        word = str(tok) if tok is not None else 'sec.<word>'
        raise MohioCompileError(
            f"`{word}` is not a recognized ai.decide clause -- ai.decide's body is `check "
            f"confidence above`, `weigh`, `ai.audit to`, `not confident`, `on.failure`/"
            f"`on.success`, or a prompt option. sec.* security declarations (sec.classify, "
            f"sec.validate, sec.audit, sec.nohardcode, sec.headers, sec.encrypt) live outside "
            f"ai.decide, not inside it. If you meant `sec.non_critical` as an audit-exemption "
            f"marker, give it a reason: `{word} reason \"why this decision is non-regulatory\"`.",
            line=_line(tok) if tok is not None else 0)

    def cond_is_empty_spaced(self, children):
        # `X is empty` (spaced) inside a general condition (while/if/unless/check) -- not
        # valid. Without this guard it silently misparses via cond_is, reading "empty" as an
        # ordinary bareword value (equality against a variable literally named "empty")
        # instead of an emptiness predicate -- measured 2026-08-10,
        # PARSE-COST-MEASUREMENT.md. Fail loud instead, pointing to the dotted form. Does NOT
        # touch where_condition's `IS EMPTY -> wc_is_empty` (query context), which works today.
        raise MohioCompileError(
            "is empty (two words) isn't available yet here. Use the dot form: is.empty. "
            "The dot joins the words into one unit so the grouping is unambiguous. The "
            "two-word form is coming in the Rust conversion.")

    def remove_all_block(self, children):
        # REMOVE_ALL FROM <source_ref> (result_handlers closer)? -- destructive
        # table clear. Bare one-liner needs NO closer. Optional block form adds
        # on.success / on.failure (which self-delimit -- handlers never take their
        # own closer) and ONE block closer (canonical 'remove: done'; 'remove.all:
        # done' and bare 'done' also accepted via the verb-prefix rule). Build the
        # node so it reaches the real _exec_RemoveAllBlock (was a raw Tree = dead
        # code, and the previously-mandatory closer made the one-liner fall back
        # to a service call).
        from mohio_ast import RemoveAllBlock
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'REMOVE_ALL'), None)
        source = None
        for i, c in enumerate(children):
            if isinstance(c, Token) and c.type == 'FROM' and i + 1 < len(children):
                source = children[i + 1]; break
        if source is None:
            source = next((c for c in children if isinstance(c, (DbRef, DottedName))), None)
        handlers_node = next((c for c in children
                              if _is_tree(c, 'result_handlers')), None)
        handlers = []
        if handlers_node is not None:
            handlers = [c for c in handlers_node.children
                        if isinstance(c, (OnFailure, OnSuccess, OnError, CheckWhen, OtherwiseClause))]
            # block form -> exactly one block closer is present; validate it
            self._validate_closer('remove.all', children, _line(open_token))
        return RemoveAllBlock(source=source, handlers=handlers, alias=_write_alias(children),
                              line=_line(open_token))

    def miomap_decl(self, children):
        # Phase-2 no-op (Zork uses miomap). Build the node so it reaches the `pass`
        # _exec_MiomapDecl instead of failing loud as a raw Tree. Full field capture
        # (from/to/fields) waits until miomap is actually wired.
        from mohio_ast import MiomapDecl
        name_tok = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        return MiomapDecl(name=str(name_tok) if name_tok else "")

    def pattern_decl(self, children):
        # Phase-2 no-op (Zork uses pattern). Build the node so it reaches the `pass`
        # _exec_PatternDecl instead of failing loud as a raw Tree.
        from mohio_ast import PatternDecl
        name_tok = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        return PatternDecl(name=str(name_tok) if name_tok else "")

    def update_body(self, children):
        """Unwrap update_body wrapper -- pass through contents."""
        return children[0] if len(children) == 1 else children

    def update_where_empty(self, children):
        """`where site_id is empty` (or `is.empty`) inside an update (MIOQL-EMPTY-UPDATE-01)."""
        name = next((c for c in children if isinstance(c, (DottedName, Token)) and not
                     (isinstance(c, Token) and c.type in ('WHERE', 'IS', 'IS_EMPTY', 'EMPTY'))), None)
        parts = [str(p) for p in getattr(name, 'parts', None) or []] or [str(name)]
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'WHERE'), None)
        return UpdateWhereEmpty(field=parts[-1], line=_line(tok))

    # The comparisons an `only when` guard runs in the update's own statement (T1-CAS-INEQUALITY-GUARD):
    # the ruled vocabulary (is above / is below / is not below / is not above / is between / is / is not,
    # their spoken aliases and the symbols in ( )), the empty tests, and the text words contains / starts
    # with / ends with (T1-UPDATE-GUARD-MORE-FORMS, a LIKE or a $regex in the same statement). The rest of
    # a `where`'s words (the moment forms, a list, a length) are not built in a guard yet and refuse at check.
    # The moment words (is after, is before, is not after, is not before, is newer than, is older than) join them
    # on a declared datetime (0z4 slice 4, 2026-11-27): the same byte-order comparison a pushed find runs.
    _GUARD_CONDITIONS = frozenset(('is', 'is_not', '==', '!=', 'above', 'below', 'not_above', 'not_below',
                                   'between', '>', '<', '>=', '<=', 'empty', 'not_empty',
                                   'contains', 'starts', 'starts_with', 'ends', 'ends_with',
                                   'before', 'after', 'older', 'newer', 'not_after', 'not_before'))

    def update_only_when(self, children):
        """`only when <comparison>` inside an update: the value guard, in the update's own WHERE."""
        return self._update_guard(children, 'WHEN', 'only when')

    def _update_guard(self, children, tok_type, word):
        """The value guard of an update, written `only when <comparison>` or `where <comparison>` (RULED by
        Ron 2026-11-23: `where` is the same guard, through the same allow-list and the same statement)."""
        tok = next((c for c in children if isinstance(c, Token) and c.type == tok_type), None)
        line = _line(tok)
        clause = self._build_where(children, WhereClause)
        if clause.condition not in self._GUARD_CONDITIONS:
            words = self._source_line_text(line) or clause.condition
            # DEFER-CHECK-MIRRORED: refused here, at transform, so check and run refuse it alike.
            raise MohioCompileError(
                f"Line {line}: `{words}` is a comparison an update guard does not run yet. `{word}` "
                f"takes is above, is below, is not below, is not above, is between, is, is not, "
                f"is empty, contains, starts with and ends with, and on a date and time is after, is "
                f"before, is not after and is not before, and joins them to the update's own "
                f"statement so the test and the write are "
                f"one step. Its other words are not built in a guard yet (T1-UPDATE-GUARD-MORE-FORMS).\n"
                f"Write the guard with one of those, for example:\n"
                f"    {word} {(clause.field or 'balance').split('.')[-1]} is <value>", line=line,
                code='update_guard_form_not_built')
        return UpdateGuard(clause=clause, line=line, word=word)

    def _source_line_text(self, line):
        lines = getattr(self, '_source_lines', None) or []
        return ' '.join(lines[line - 1].split()) if line and line <= len(lines) else ''

    def save_adjust(self, children):
        """`.decrease` / `.increase` inside a save or an upsert: passed up so the block refuses it by name."""
        return children[0]

    def update_decrease(self, children):
        """`balance.decrease amount` inside an update: balance = balance - amount, in one statement."""
        return self._update_adjust(children, 'decrease')

    def update_increase(self, children):
        """`balance.increase amount` (Q7, RULED 2026-11-18): balance = balance + amount, in one statement."""
        return self._update_adjust(children, 'increase')

    def _update_adjust(self, children, op):
        tok = next((c for c in children if isinstance(c, Token)), None)
        line = _line(tok)
        if tok is not None and tok.type in ('UPDATE_DECREASE_UV', 'UPDATE_INCREASE_UV'):
            from mohio_pretokenizer import unmark_dotted
            left, _rest = unmark_dotted(str(tok))
            field = str(left)
        else:
            field = str(next(c for c in children if isinstance(c, Token) and c.type == 'NAME'))
        value = next((c for c in children if not isinstance(c, Token)), None)
        return UpdateDecrease(field=field, value=value, line=line, op=op)

    def update_where_other(self, children):
        """`where <comparison>` in an update (RULED by Ron 2026-11-23): the value guard, the same one `only
        when` writes, joined to the update's own statement. `match` stays the row's equality key.
        `where <field> is empty` keeps its own rule (update_where_empty), which also picks the row."""
        return self._update_guard(children, 'WHERE', 'where')

    def when_nothing_changed(self, children):
        """`when nothing changed`: the update's affected-row count was 0."""
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'WHEN'), None)
        body = [c for c in children if not isinstance(c, Token)]
        return WhenNothingChanged(value=None, condition='nothing_changed', body=body, line=_line(tok))

    def update_field(self, children):
        """v3.8 grammar: field value inside update block."""
        return self.save_field(children)

    def update_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'UPDATE'), None)
        open_line = _line(open_token)
        source = next((c for c in children if isinstance(c, (DbRef, DottedName))), None) or _first_tree(children, 'source_ref')
        self._validate_closer('update', children, open_line)
        body = []
        for c in children:
            if isinstance(c, list):                 # comma match -> list of MatchClause
                body.extend(_take_match([c], 'update'))
                body.extend(x for x in c
                            if isinstance(x, FieldValue))
            elif type(c).__name__ in _MATCH_NODE_NAMES:
                body.extend(_take_match([c], 'update'))
            elif isinstance(c, (FieldValue, UpdateWhereEmpty, UpdateGuard, UpdateDecrease)):
                body.append(c)
        # SIBLING of the save case: `update` collects the same FieldValue nodes from the same
        # newline-blind grammar, so `set st "ZZZ" allowed "c"` splits the same way and writes
        # the same garbage column. Swept and closed with the save fix rather than left to be
        # found separately.
        self._refuse_two_fields_on_one_line(
            [c for c in body if isinstance(c, FieldValue)], 'update')
        self._refuse_repeated_field([c for c in body if isinstance(c, FieldValue)], 'update')
        # A field written AND decreased in one update, or decreased twice, has two answers for one
        # column in one statement; refused, naming the line, rather than one silently winning.
        _set = {str(c.name) for c in body if isinstance(c, FieldValue)}
        _seen = set()
        for d in (c for c in body if isinstance(c, UpdateDecrease)):
            if d.field in _set or d.field in _seen:
                raise MohioCompileError(
                    f"Line {d.line}: `{d.field}` is changed twice in this update ({'written and ' + d.op + 'd' if d.field in _set else 'adjusted twice'}), "
                    f"and one statement can give a column only one new value. Keep one line for it, "
                    f"for example:\n    {d.field}.{d.op} amount", line=d.line, code='update_field_twice')
            _seen.add(d.field)
        handlers_node = next((c for c in children
                              if _is_tree(c, 'result_handlers')), None)
        handlers = []
        if handlers_node:
            handlers = [c for c in handlers_node.children
                        if isinstance(c, (OnFailure, OnSuccess, OnError, CheckWhen, OtherwiseClause))]
        alias = _write_alias(children)
        return UpdateBlock(source=source, body=body,
                           handlers=handlers, alias=alias, line=open_line)

    def remove_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'REMOVE'), None)
        open_line = _line(open_token)
        source = next((c for c in children if isinstance(c, (DbRef, DottedName))), None) or _first_tree(children, 'source_ref')
        # remove_condition is a match_clause OR a where_clause. Capture whichever
        # is present as the deletion condition. (Previously this only looked for a
        # MatchClause and never set `condition`, while the executor reads
        # `condition` — so every remove silently deleted nothing.)
        # remove_condition is its own subtree wrapping a match_clause or a
        # where_clause (or two where_clauses joined by AND). Its inner clauses
        # are already transformed to nodes, so look one level inside it.
        cond_items = []
        for c in children:
            if _is_tree(c, 'remove_condition'):
                cond_items.extend(c.children)
            else:
                cond_items.append(c)
        # Same list-vs-single fix as get/grab above: match_clause returns a LIST for a
        # composite match, which `isinstance(c, MatchClause)` alone never matches.
        matches = []
        for c in cond_items:
            if isinstance(c, MatchClause):
                matches.append(c)
            elif isinstance(c, list) or type(c).__name__ in _MATCH_NODE_NAMES:
                matches.extend(_take_match([c], 'remove'))
        match  = matches[0] if len(matches) == 1 else (matches if matches else None)
        wheres = [c for c in cond_items if isinstance(c, WhereClause)]
        if len(wheres) > 1:
            raise MohioCompileError(
                "remove with multiple conditions isn't supported yet.\n"
                "  Use a single condition: 'where <field> is <value>' or "
                "'match <field> to <value>'.")
        condition = match or (wheres[0] if wheres else None)
        self._validate_closer('remove', children, open_line)
        handlers_node = next((c for c in children
                              if _is_tree(c, 'result_handlers')), None)
        handlers = []
        if handlers_node:
            handlers = [c for c in handlers_node.children
                        if isinstance(c, (OnFailure, OnSuccess, OnError, CheckWhen, OtherwiseClause))]
        return RemoveBlock(source=source, match=match, condition=condition,
                           handlers=handlers, alias=_write_alias(children), line=open_line)

    def _single_fetch_block(self, children, open_type, node_cls):
        """Shared builder for get/grab — fetch one record by an optional match.
        Both were dropping to raw Trees (no transformer), leaving their
        executors dead. Grammar: (GET|GRAB) NAME FROM source_ref match_clause?
        result_handlers closer.
        """
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == open_type), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        source = next((c for c in children if isinstance(c, (DbRef, DottedName))),
                      _first_tree(children, 'source_ref'))
        # match_clause returns a LIST of MatchClause for multiple comma-separated pairs (a
        # composite match) -- collecting only `isinstance(c, MatchClause)` missed that list
        # entirely, so a composite `match a to X, b to Y` on get/grab silently dropped the
        # WHOLE condition to None (worse than "first field only": get/grab then treats "no
        # match" as "bind nothing", so the query silently returned nothing with no error).
        matches = _take_match(children, open_type.lower())
        match = matches[0] if len(matches) == 1 else (matches if matches else None)
        self._validate_closer(open_type.lower(), children, open_line)
        handlers_node = next((c for c in children
                              if _is_tree(c, 'result_handlers')), None)
        handlers = []
        if handlers_node:
            handlers = [c for c in handlers_node.children
                        if isinstance(c, (OnFailure, OnSuccess, OnError, CheckWhen, OtherwiseClause))]
        return node_cls(name=str(name_token) if name_token else "",
                        source=source, match=match,
                        handlers=handlers, line=open_line)

    def get_block(self, children):
        from mohio_ast import GetBlock
        return self._single_fetch_block(children, 'GET', GetBlock)

    def grab_block(self, children):
        from mohio_ast import GrabBlock
        return self._single_fetch_block(children, 'GRAB', GrabBlock)

    def grab_inline(self, children):
        # grab x from t where field is value  -> GrabBlock, no handlers/closer.
        # grab is the quick one-liner retrieval verb: it works WITHOUT a closer, which is what
        # makes it a distinct verb rather than an alias of the block-form get. Uses `is` (not `to`)
        # so it reads as plain English -- `grab m from db.members where id is 5` passes the walk-by
        # test. A single equality condition; the runtime binds one record.
        from mohio_ast import GrabBlock
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'GRAB'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        source = next((c for c in children if isinstance(c, (DbRef, DottedName))),
                      _first_tree(children, 'source_ref'))
        # `WHERE dotted_name IS value_expr` -- the grammar's own token order settles what's
        # the field and what's the value: the IS token is the anchor. The field DottedName is
        # whatever DottedName comes BEFORE it (excluding `source`, which can itself be a bare
        # DottedName and sits even earlier); the value is whatever comes AFTER. A prior
        # version picked the LAST DottedName found anywhere in `children` as the field, which
        # silently swapped field and value whenever the value_expr was ITSELF a dotted-name
        # reference (verified live: `grab m from db.members where id is other.ref` bound
        # field='other.ref', value=DottedName(['id']) -- exactly backwards, and the wrong
        # column got queried with the wrong value, no error at the mistake).
        is_token = next((c for c in children
                         if isinstance(c, Token) and c.type == 'IS'), None)
        is_idx = children.index(is_token) if is_token is not None else len(children)
        field_node = next((c for c in children[:is_idx]
                           if isinstance(c, DottedName) and c is not source), None)
        field = '.'.join(field_node.parts) if field_node else ""
        value = next((c for c in children[is_idx + 1:] if not isinstance(c, Token)), None)
        match = MatchClause(field=field, value=value) if field else None
        return GrabBlock(
            name=str(name_token) if name_token else "",
            source=source,
            match=match,
            handlers=[],
            line=open_line,
        )

    def transaction_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'TRANSACTION'), None)
        open_line = _line(open_token)
        self._validate_closer('transaction', children, open_line)
        body = self._body_without_closer(
            [c for c in children if not isinstance(c, Token)]
        )
        return TransactionBlock(body=body, line=open_line)

    # DATA CLAUSES

    def field_value(self, children):
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        value = next((c for c in children if not isinstance(c, Token)), None)
        return FieldValue(
            name=str(name_token) if name_token else "",
            value=value,
        )

    def retrieve_inline(self, children):
        # retrieve x from t where a to 1, b to 2  -> RetrieveBlock with one
        # MatchClause per pair (AND-ed by the interpreter), no handlers/closer.
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'RETRIEVE'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        source = next((c for c in children if isinstance(c, (DbRef, DottedName))),
                      _first_tree(children, 'source_ref'))
        pairs = [c for c in children
                 if isinstance(c, tuple) and len(c) == 3 and c[0] == '__pair__']
        body = [MatchClause(field=name, value=value) for (_t, name, value) in pairs]
        return RetrieveBlock(
            name=str(name_token) if name_token else "",
            source=source,
            body=body,
            handlers=[],
            line=open_line,
        )

    def match_clause(self, children):
        from mohio_ast import MatchBlock, MatchAnyBlock, NoMatchBlock
        # Block forms (match / match any / no.match) arrive as a single AST node.
        for c in children:
            if isinstance(c, (MatchBlock, MatchAnyBlock, NoMatchBlock)):
                return c
        # Inline form: one or more comma-separated match_pair tuples.
        # ('__pair__', name, value).  Emit one MatchClause per pair; the
        # interpreter ANDs every MatchClause in the body, so comma-separated
        # and stacked `match` lines produce the identical multi-field WHERE.
        pairs = [c for c in children
                 if isinstance(c, tuple) and len(c) == 3 and c[0] == '__pair__']
        if pairs:
            # The MATCH_MOD token (`match.any` / `match.none` / `match.all` / `match.unique`)
            # used to be read off the tree and then THROWN AWAY: every modifier collapsed to a
            # plain AND-equality filter, so `match.none location to "hall"` returned exactly the
            # hall rows -- the precise inverse of what it says. The block spellings
            # (`no.match ... no.match: done`) were correct all along because they are separate
            # grammar rules with their own transformers; only the inline dotted form was silently
            # reinterpreted. Route each modifier to the node that already carries its meaning.
            mod_tok = next((c for c in children
                            if isinstance(c, Token) and c.type == 'MATCH_MOD'), None)
            mod = str(mod_tok).strip().lower() if mod_tok is not None else 'match'
            if mod == 'match.any':
                return MatchAnyBlock(pairs=[(n, v) for (_t, n, v) in pairs])
            if mod == 'match.none':
                return NoMatchBlock(pairs=[(n, v) for (_t, n, v) in pairs])
            # `match`, `match.all` and `match.unique` are all AND across the pairs.
            clauses = [MatchClause(field=name, value=value)
                       for (_tag, name, value) in pairs]
            return clauses if len(clauses) > 1 else clauses[0]
        # Defensive fallback for any raw NAME TO value shape.
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        non_tokens = [c for c in children if not isinstance(c, Token)]
        value = non_tokens[1] if len(non_tokens) > 1 else (non_tokens[0] if non_tokens else None)
        return MatchClause(field=str(name_token) if name_token else "", value=value)

    def match_pair(self, children):
        _nt = _field_name_token(children)
        name = str(_nt) if _nt is not None else ""
        value = next((c for c in children if not isinstance(c, Token)), None)
        return ('__pair__', name, value)

    def where_is_pair(self, children):
        # `where field is value` in an inline retrieval -> same pair shape as match_pair, but read
        # with `is` (equality/state) because a WHERE filter is a condition, not a correspondence
        # mapping. `match ... to` stays for block-form joins/mappings; `where ... is` is the filter.
        field_node = next((c for c in children if isinstance(c, DottedName)), None)
        name = '.'.join(field_node.parts) if field_node else ""
        value = next((c for c in reversed(children)
                      if not isinstance(c, Token) and c is not field_node), None)
        return ('__pair__', name, value)

    def _collect_pairs(self, children):
        return [(p[1], p[2]) for p in children
                if isinstance(p, tuple) and len(p) == 3 and p[0] == '__pair__']

    def match_block(self, children):
        from mohio_ast import MatchBlock
        return MatchBlock(pairs=self._collect_pairs(children))

    def match_any_block(self, children):
        from mohio_ast import MatchAnyBlock
        return MatchAnyBlock(pairs=self._collect_pairs(children))

    def no_match_block(self, children):
        from mohio_ast import NoMatchBlock
        return NoMatchBlock(pairs=self._collect_pairs(children))

    # Condition aliases (wc_<x>) -> canonical condition string used by the interpreter
    _WC_COND = {
        'is': 'is', 'not_is': 'is_not', 'above': 'above', 'below': 'below',
        'between': 'between', 'not_above': 'not_above', 'not_below': 'not_below',
        'contains': 'contains', 'starts': 'starts', 'starts_with': 'starts',
        'is_name': 'is', 'in_list': 'is_in', 'not_in_list': 'not_in',
        'empty': 'empty', 'not_empty': 'not_empty', 'is_empty': 'empty',
        'is_not_empty': 'not_empty',
        'older': 'older', 'newer': 'newer', 'time_in': 'is_in',
        'after': 'after', 'before': 'before',
        'not_after': 'not_after', 'not_before': 'not_before',
        'above_avg': 'above_avg', 'pattern': 'pattern',
    }
    # ENDS_WITH / ENDS were MISSING from this set while CONTAINS, STARTS and STARTS_WITH were
    # present, so `where name ends.with "v"` collected the KEYWORD as its value and compared
    # every row against the literal text "ends.with". It matched nothing, ever, in either case
    # -- a silent wrong answer, `mio check` clean (measured 2026-09-02). Same incomplete-list
    # shape as the find-clause allowlist: the sibling that was simply never added.
    _WC_SKIP = {'IS', 'IS_NOT', 'ABOVE', 'BELOW', 'BETWEEN', 'AND', 'CONTAINS',
                'STARTS', 'STARTS_WITH', 'ENDS', 'ENDS_WITH', 'NOT', 'THAN',
                'OLDER', 'NEWER', 'EMPTY',
                'OF', 'SINCE', 'STR_AFTER', 'STR_BEFORE', 'IS_IN'}
    # STR_AFTER/STR_BEFORE are the `after`/`before` tokens; in a `<field> is after <value>`
    # datetime comparison they are OPERATOR keywords (aliases for above/below), not values, so
    # they must be skipped when collecting the comparison value -- exactly like ABOVE/BELOW.
    # (Their string-slice meaning `text after "x"` lives in a different rule, not where_condition.)

    def _build_where(self, children, cls):
        # children: [WHERE token, wc_* subtree]. The wc_* subtree is not itself
        # transformed (no per-alias method), so unwrap it here to get field +
        # condition + value(s). Its dotted_name/value_expr children ARE transformed.
        wc = next((c for c in children
                   if isinstance(c, Tree) and str(c.data).startswith('wc_')), None)
        if wc is None:
            # Fallback: direct children (older grammar shapes)
            non_tokens = [c for c in children if not isinstance(c, Token)]
            fd = next((c for c in non_tokens if isinstance(c, DottedName)), None)
            return cls(field='.'.join(fd.parts) if fd else "",
                       value=non_tokens[1] if len(non_tokens) > 1 else None)
        rule = str(wc.data)[3:]
        if rule == 'cmp':
            # `dotted_name CMP_OP value_expr -> wc_cmp` (the raw symbolic form: score >= 80).
            # Unlike every other wc_* alias, the condition here is not implied by the rule name
            # -- it IS the CMP_OP token (>=, <=, >, <, ==, !=). The generic path below has no
            # slot for that: it fell through _WC_COND (nothing maps 'cmp' -> anything real, so
            # `condition` stayed the literal string 'cmp'), and because CMP_OP isn't in
            # _WC_SKIP, the operator token itself rode along into `values[0]`, bumping the real
            # right-hand value into `value2`. Handle it here explicitly: read the operator out
            # of the token and use it directly as `condition`, the same symbol cond_cmp already
            # uses for control-flow (`_eval_condition`) -- one op-leaf, same meaning everywhere.
            # The ( ) form carries MATH_CMP_OP, where a single `=` is equality (RULED by Ron
            # 2026-10-10); it reaches every engine as `==`, the one equality the query layer knows.
            op_tok = next((c for c in wc.children
                           if isinstance(c, Token) and c.type in ('CMP_OP', 'MATH_CMP_OP')), None)
            field_dotted = next((c for c in wc.children if isinstance(c, DottedName)), None)
            field = '.'.join(field_dotted.parts) if field_dotted else ""
            value = next((c for c in wc.children
                          if c is not field_dotted and c is not op_tok
                          and not (isinstance(c, Token) and str(c) in ('(', ')'))), None)
            _op = str(op_tok) if op_tok is not None else 'cmp'
            return cls(field=field, condition='==' if _op == '=' else _op,
                       value=value, value2=None)
        condition = self._WC_COND.get(rule, rule)
        field_dotted = next((c for c in wc.children if isinstance(c, DottedName)), None)
        field = '.'.join(field_dotted.parts) if field_dotted else ""
        values = []
        for c in wc.children:
            if c is field_dotted:
                continue
            if isinstance(c, Token):
                if c.type in self._WC_SKIP:
                    continue
                values.append(c)          # STRING / NAME literal etc.
            else:
                values.append(c)          # value_expr / value_list node
        return cls(field=field, condition=condition,
                   value=values[0] if values else None,
                   value2=values[1] if len(values) > 1 else None)

    def value_list(self, children):
        """`where status active, pending` -- the values a field may be one of. A bare word is the
        word itself, the same as a single `where status active`; a quoted string is unquoted; a
        number stays a number. Without this the list stayed a raw tree and every in-list filter
        failed at run with an internal error."""
        from mohio_ast import ListLiteral, Literal
        items = []
        for c in children:
            # A DOTTED NAME or a {{ value }} is a value here as everywhere else (RULED 2026-10-15).
            if isinstance(c, DottedName):
                items.append(c)
                continue
            if isinstance(c, Token) and c.type == 'USERVAR_DOTTED':
                from mohio_pretokenizer import unmark_dotted
                left, rest = unmark_dotted(str(c))
                items.append(DottedName(parts=[left] + list(rest)))
                continue
            if isinstance(c, Token) and c.type == 'TEMPLATE_STR':
                items.append(TemplateString(template=str(c)))
                continue
            if c.type == 'NUMBER':
                s = str(c)
                items.append(Literal(value=float(s) if '.' in s else int(s), literal_type='number'))
            else:
                _lit = Literal(value=str(c).strip('"'), literal_type='string')
                # a bare word, not a quoted string: check refuses one that names a declared value
                _lit.bare_word = c.type == 'NAME'
                _lit.line = _line(c)
                items.append(_lit)
        return ListLiteral(items=items, line=_line(children[0]))

    def where_clause(self, children):
        return self._build_where(children, WhereClause)

    def and_clause(self, children):
        return self._build_where(children, AndClause)

    # dt_point -- the one resolvable time operand. Each alias builds a node the interpreter's
    # _eval_time / datetime resolver already understands (TimeExpr for now()/anchors with an
    # optional offset; DatetimeExpr for a literal date).
    def dt_anchor_word(self, children):
        tok = next((c for c in children if isinstance(c, Token)), None)
        return str(tok).lower() if tok is not None else 'now()'

    def dt_now_offset(self, children):
        dur = next((c for c in children if not isinstance(c, Token)), None)
        return TimeExpr(base='now()', offset_op='-', offset=dur)

    def dt_now_bare(self, children):
        # Bare `now` (or `now()`) as a datetime anchor after a temporal introducer -- since / from /
        # after / before / older than / newer than. It names the current moment, no offset. This is
        # the REPRESENTING form, admitted only here (a temporal position), never as a bare value.
        return TimeExpr(base='now()')

    def datetime_now_bare(self, children):
        # Bare `now` after until / start / end (timespan). Same current-moment anchor as dt_now_bare;
        # `until now()` and `until now - 2 days` already reach here through time_expr.
        return TimeExpr(base='now()')

    def dt_anchor_offset(self, children):
        # dt_anchor_word already reduced to a lowercase string; the duration is the DurationExpr.
        word = next((c for c in children if isinstance(c, str)), None)
        dur = next((c for c in children if not isinstance(c, (str, Token))), None)
        return TimeExpr(base=word or 'now()', offset_op='-', offset=dur)

    def dt_anchor_bare(self, children):
        word = next((c for c in children if isinstance(c, str)), None)
        return TimeExpr(base=word or 'now()')

    def dt_date_lit(self, children):
        date_tok = next((c for c in children if isinstance(c, Token)), None)
        return DatetimeExpr(date=str(date_tok), time=None)

    def dt_bare_duration(self, children):
        # A bare duration in a datetime comparison means "<duration> ago" == now() - duration.
        dur = next((c for c in children if not isinstance(c, Token)), None)
        return TimeExpr(base='now()', offset_op='-', offset=dur)

    def since_anchor(self, children):
        # since_anchor now just wraps a single dt_point result.
        return children[0] if children else TimeExpr(base='now()')

    def from_anchor(self, children):
        return children[0] if children else TimeExpr(base='now()')

    def dt_value(self, children):
        """A moment held in a value (Q3, RULED 2026-11-18): `when due is after start`. The name is
        evaluated at the comparison, where a date is the whole day as written in place. A bare `now`,
        `today` or `yesterday` here is the anchor word, so the two readings of it agree."""
        d = children[0] if children else None
        parts = [str(p) for p in (getattr(d, 'parts', None) or [])]
        if len(parts) == 1 and parts[0].lower() == 'now':
            return TimeExpr(base='now()')
        if len(parts) == 1 and parts[0].lower() in ('today', 'yesterday'):
            return TimeExpr(base=parts[0].lower())
        return d

    def time_constant(self, children):
        """A calendar time_constant token (TODAY/YESTERDAY/LAST_WEEK/THIS_MONTH/...) -> a
        calendar TimePeriod, used by `is.in <period>`. (Section 2, 2026-08-01: before this,
        time_period_expr/time_constant had NO transformer, so `is.in <period>` parsed and then
        failed at runtime -- 'no rule to compute its value'.)"""
        from mohio_ast import TimePeriod
        tok = next((c for c in children if isinstance(c, Token)), None)
        return TimePeriod(calendar=str(tok).lower() if tok else None,
                          line=_line(tok) if tok else 0)

    def time_period_expr(self, children):
        """Resolve a time_period_expr to a TimePeriod. `last N <unit>` -> rolling; a time_constant
        (already a TimePeriod) passes through; `this <name>` / `last <name>` -> calendar with the
        <name> validated -- an unrecognized period FAILS LOUD, never silently guesses."""
        from mohio_ast import TimePeriod, DurationExpr
        tp = next((c for c in children if type(c).__name__ == 'TimePeriod'), None)
        if tp is not None:
            return tp
        dur = next((c for c in children if isinstance(c, DurationExpr)), None)
        if dur is not None:
            return TimePeriod(rolling=dur)
        toks = [c for c in children if isinstance(c, Token)]
        this_tok = next((t for t in toks if t.type == 'THIS' or str(t).lower() == 'this'), None)
        name_tok = next((t for t in toks if t.type == 'NAME'), None)
        name = str(name_tok).lower() if name_tok else ''
        prefix = 'this' if this_tok is not None else 'last'
        if name not in ('week', 'month', 'quarter', 'year'):
            raise MohioCompileError(
                f"`is.in {prefix} {name}` is not a valid time period. After `{prefix}` use one of "
                f"week, month, quarter, year (e.g. `is.in {prefix} month`), or a rolling window "
                f"`is.in last N hours/days/...`.")
        return TimePeriod(calendar=f"{prefix}_{name}",
                          line=_line(name_tok) if name_tok else 0)

    def since_clause(self, children):
        return self._time_clause(children, 'since')

    def from_clause(self, children):
        return self._time_clause(children, 'from')

    def _time_clause(self, children, condition):
        # `<field> since|from <point>` -> WhereClause(condition): keep rows whose field is at or
        # after the resolved point, up to now. Inclusive (>=). Explicit field, no column guessing.
        field_dotted = next((c for c in children if isinstance(c, DottedName)), None)
        field = '.'.join(field_dotted.parts) if field_dotted else ""
        anchor = next((c for c in children
                       if c is not field_dotted and not isinstance(c, Token)), None)
        return WhereClause(field=field, condition=condition, value=anchor, value2=None)

    # Each `and ...` condition is its own aliased rule (and_above, and_is, ...)
    # with no wrapping node, so build AndClause directly from the alias children.
    def _and_cond(self, children, condition):
        fd = next((c for c in children if isinstance(c, DottedName)), None)
        field = '.'.join(fd.parts) if fd else ""
        values = [c for c in children
                  if c is not fd and not (isinstance(c, Token) and c.type in self._WC_SKIP)]
        return AndClause(field=field, condition=condition,
                         value=values[0] if values else None,
                         value2=values[1] if len(values) > 1 else None)

    def and_above(self, c):       return self._and_cond(c, 'above')
    def and_below(self, c):       return self._and_cond(c, 'below')
    def and_between(self, c):     return self._and_cond(c, 'between')
    def and_time_in(self, c):     return self._and_cond(c, 'is_in')
    def and_older(self, c):       return self._and_cond(c, 'older')
    def and_newer(self, c):       return self._and_cond(c, 'newer')
    def _and_temporal(self, c, condition):
        """`and x is after now`: bare `now` is the current moment here, exactly as it is after
        `where x is after now` (HC-012). The `where` form reads its operand as a temporal anchor
        (since_anchor, so `now` becomes a TimeExpr); the `and` form reads a plain value, so the same
        `now` arrived as a bare name and a compound condition that is valid as a single one was
        refused at check as "not a value". Same anchor in both positions, so check and run agree."""
        node = self._and_cond(c, condition)
        v = node.value
        if isinstance(v, DottedName) and [str(x) for x in (v.parts or [])] == ['now']:
            node.value = TimeExpr(base='now()', line=getattr(v, 'line', None))
        return node

    def and_after(self, c):       return self._and_temporal(c, 'after')
    def and_before(self, c):      return self._and_temporal(c, 'before')
    def and_empty(self, c):       return self._and_cond(c, 'empty')
    def and_not_empty(self, c):   return self._and_cond(c, 'not_empty')
    def and_contains(self, c):    return self._and_cond(c, 'contains')
    def and_starts(self, c):      return self._and_cond(c, 'starts')
    def and_is(self, c):          return self._and_cond(c, 'is')
    def and_is_not(self, c):      return self._and_cond(c, 'is_not')
    def and_in_list(self, c):     return self._and_cond(c, 'is_in')
    def and_not_in_list(self, c): return self._and_cond(c, 'not_in')
    def and_since(self, c):       return self._and_cond(c, 'since')

    def order_clause(self, children):
        dotted = next((c for c in children if isinstance(c, DottedName)), None)
        direction = None
        for c in children:
            if isinstance(c, Token):
                if c.type == 'ORDER_DOWN':
                    direction = 'down'
                elif c.type == 'ORDER_UP':
                    direction = 'up'
        if direction is None:
            # Q18 (2026-08-31): the grammar carries a third alternative,
            # `"order.{{ direction }}" BY dotted_name` -- a LITERAL STRING, not an
            # interpolation. It matches those exact characters and nothing else: any real
            # variable (`order.{{ dir }}`) fails to parse. It also produces neither
            # ORDER_UP nor ORDER_DOWN, so `direction` defaulted to 'up' and the form that
            # LOOKS parameterised was permanently ascending -- decorative, and silent about it.
            raise MohioCompileError(
                "`order.{{ direction }}` is not a real setting -- it is a literal in the "
                "grammar, so it always sorted ascending no matter what you meant.\n"
                "    A dynamic sort direction is not built. Say which way you want:\n"
                "        order.up by <field>      -- smallest first\n"
                "        order.down by <field>    -- largest first\n"
                "    To choose at runtime, branch on the value and use the one you want.")
        return OrderClause(
            field='.'.join(dotted.parts) if dotted else "",
            direction=direction,
        )

    # A COUNT OUTSIDE ITS RANGE USED TO BE QUIETLY CHANGED INTO A WORKING ONE. Each of the
    # three counting clauses reached the query layer with the number the author wrote and was
    # then clamped or ignored: `paginate by 0` and `paginate by -5` both became page 1 through
    # `max(1, ...)`, `skip -3` became 0, and `up to 0` and `up to -2` were treated as no limit
    # at all, so a query asking for nothing returned everything. All five checked clean and ran.
    #
    # Refused HERE, at check time, rather than at the query layer, because the grammar requires a
    # literal NUMBER: the value is visible while the file is being read, so the author can be
    # told before the program runs. A non-numeric page cannot be written at all (`paginate by
    # "abc"` is a parse error), so nothing is validated for it -- this file's own LimitClause
    # comment records an unreachable check being added and reverted once already.
    _COUNT_RANGES = {
        'up to':       (1, "how many rows to return, so it starts at 1. `up to 0` returns "
                           "nothing, which is what leaving the clause out already does."),
        'paginate by': (1, "which page to return, and pages are counted from 1."),
        'skip':        (0, "how many rows to pass over before returning any, so the smallest "
                           "it can be is 0, meaning skip none."),
    }

    def _check_count_range(self, phrase, value, tok):
        floor, why = self._COUNT_RANGES[phrase]
        if value is None or value >= floor:
            return
        raise MohioCompileError(
            "`" + phrase + " " + str(value) + "` is not a number this can use.\n"
            + phrase + " says " + why + "\n"
            "Write a number of " + str(floor) + " or more, or leave the clause out entirely.",
            line=_line(tok))

    def limit_clause(self, children):
        num = next((c for c in children
                    if isinstance(c, Token) and c.type == 'NUMBER'), None)
        count = _coerce_number(str(num)) if num else None
        self._check_count_range('up to', count, num)
        return LimitClause(count=count)

    def cache_clause(self, children):
        dur = next((c for c in children if isinstance(c, DurationExpr)), None)
        return CacheClause(duration=dur)

    def paginate_clause(self, children):
        # `paginate by <value>` (FAC-22): a literal page number keeps its check-time range check; a
        # variable/expression is stored as an AST node and validated when it runs.
        from mohio_ast import PaginateClause
        num = next((c for c in children
                    if isinstance(c, Token) and c.type == 'NUMBER'), None)
        if num is not None:
            count = _whole_number(num, 'paginate by', 'paginate by 2')
            self._check_count_range('paginate by', count, num)
            return PaginateClause(count=count)
        # The variable/expression form: the value node (Literal / NameRef / ...) for runtime eval,
        # and the optional `default <value>` a MISSING value takes (ruled 2026-09-22).
        vals = [c for c in children
                if not (isinstance(c, Token) and c.type in ('PAGINATE', 'BY', 'DEFAULT'))]
        _dflt = vals[1] if len(vals) > 1 else None
        if isinstance(_dflt, Literal) and isinstance(_dflt.value, int):
            # a literal default is held to the page rule at check, like a literal page number
            self._check_count_range('paginate by', _dflt.value, _dflt)
        return PaginateClause(count=vals[0] if vals else None,
                              default=vals[1] if len(vals) > 1 else None)

    def skip_clause(self, children):
        # skip NUMBER  — leading offset (skip the first N rows)
        from mohio_ast import SkipClause
        num = next((c for c in children
                    if isinstance(c, Token) and c.type == 'NUMBER'), None)
        count = _whole_number(num, 'skip', 'skip 10') if num is not None else 0
        self._check_count_range('skip', count, num)
        return SkipClause(count=count)

    def export_clause(self, children):
        # export as.csv | as.json | as.pdf | as.xlsx to "path"
        from mohio_ast import ExportClause
        fmt = 'csv'
        for c in children:
            if isinstance(c, Token):
                if   c.type == 'AS_CSV':  fmt = 'csv'
                elif c.type == 'AS_JSON': fmt = 'json'
                elif c.type == 'AS_PDF':  fmt = 'pdf'
                elif c.type == 'AS_XLSX': fmt = 'xlsx'
        target = next((c for c in children if not isinstance(c, Token)), None)
        return ExportClause(format=fmt, target=target)

    def cursor_clause(self, children):
        # cursor from <dotted_name>  — source is an evaluable reference
        from mohio_ast import CursorClause
        src = next((c for c in children if isinstance(c, DottedName)), None)
        return CursorClause(source=src)

    def timespan_ref_clause(self, children):
        from mohio_ast import TimespanRef
        name = next((str(c) for c in children
                     if isinstance(c, Token) and c.type == 'NAME'), "")
        return TimespanRef(name=name)

    def source_ref(self, children):
        token = children[0] if children else None
        if isinstance(token, Token):
            if token.type == 'DB_REF':
                table = str(token).replace('db.', '')
                return DbRef(table=table)
            return DottedName(parts=[str(token)])
        return token  # already transformed

    def result_handlers(self, children):
        # T1-OTHERWISE-HARDENING (2026-08-19, Ronnie's FINAL ruling): see
        # _validate_lone_otherwise's own docstring for the full rule (on.failure/on.success also
        # legitimize an otherwise here, not just when -- corrected from the first version of
        # this check). Checked HERE, once, at the shared choke point every result-handler-
        # bearing block passes through (retrieve/grab/save/update/remove/pull/save-or-update/
        # connect/check_mioql/...) -- not duplicated per block.
        _line_no = next((getattr(c, 'line', None) for c in children
                         if getattr(c, 'line', None)), 0)
        self._validate_lone_otherwise(children, _line_no)
        # Return as a tree for the parent to extract
        return Tree('result_handlers', children)

    def result_handler(self, children):
        return children[0] if children else None

    def on_failure_handler(self, children):
        # Every non-Token child is part of the handler body: the optional
        # inline_action (give_back/show/jump) AND any statement* that follows
        # (e.g. a nested retrieve). The previous "inline" heuristic mistook the
        # first nested statement for an inline action and silently dropped it,
        # which made a retrieve nested inside on.failure vanish from the AST.
        body = [c for c in children if not isinstance(c, Token)]
        return OnFailure(body=body, line=_line(children[0]) if children else 0)

    def on_success_handler(self, children):
        body = [c for c in children if not isinstance(c, Token)]
        return OnSuccess(body=body, line=_line(children[0]) if children else 0)

    def on_error_handler(self, children):
        body = [c for c in children if not isinstance(c, Token)]
        return OnError(body=body)

    # -- VALIDATION (miovalidate rule sets + validate application) --------
    def miovalidate_decl(self, children):
        from mohio_ast import MiovalidateDecl, MiovalidateRule
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        rules = [c for c in children if isinstance(c, MiovalidateRule)]
        return MiovalidateDecl(name=str(name_tok) if name_tok else "",
                               rules=rules, line=_line(name_tok))

    def miovalidate_rule(self, children):
        from mohio_ast import MiovalidateRule
        field_name = ""
        type_name  = ""
        modifiers  = []
        for c in children:
            if isinstance(c, Token):
                if c.type == 'NAME' and not field_name:
                    field_name = str(c)
            elif isinstance(c, str):
                if not type_name:
                    type_name = c
            elif _is_tree(c, 'type_name'):
                type_name = " ".join(str(t) for t in c.children
                                     if isinstance(t, Token)) or type_name
            elif isinstance(c, dict):
                modifiers.append(c)
        _first = next((c for c in children if isinstance(c, Token)), None)
        return MiovalidateRule(field_name=field_name,
                               type_name=type_name, modifiers=modifiers,
                               line=_line(_first) if _first is not None else 0)

    def miovalidate_mod(self, children):
        toks = [c for c in children if isinstance(c, Token)]
        types = {t.type for t in toks}
        nums  = [_whole_number(t, 'length', 'min 3') for t in toks if t.type == 'NUMBER']
        if 'OPTIONAL' in types: return {'kind': 'optional'}
        if 'REQUIRED' in types: return {'kind': 'required'}
        if 'UNIQUE'   in types: return {'kind': 'unique'}
        name_tok = next((t for t in toks if t.type == 'NAME'), None)
        if name_tok and not nums:
            return {'kind': 'scheme', 'name': str(name_tok)}
        if len(nums) >= 2:
            if 'AND' in types:                 # between MIN and MAX  (value range)
                return {'kind': 'between', 'min': nums[0], 'max': nums[1]}
            return {'kind': 'length', 'min': nums[0], 'max': nums[1]}  # length MIN to MAX
        return {'kind': 'unknown'}

    def validate_stmt(self, children):
        from mohio_ast import ValidateStmt
        name_toks = [c for c in children
                     if isinstance(c, Token) and c.type == 'NAME']
        handlers  = [c for c in children if isinstance(c, (OnFailure, OnSuccess))]
        # An 'against' source is any AST node that isn't a handler/closer.
        source_expr = next((c for c in children
                            if not isinstance(c, Token)
                            and not isinstance(c, (OnFailure, OnSuccess, Closer))), None)
        first_line = _line(name_toks[0]) if name_toks else 0
        if source_expr is not None:                       # validate <rules> against <data>
            return ValidateStmt(variant='against',
                                rules_name=str(name_toks[0]) if name_toks else "",
                                source=source_expr, handlers=handlers, line=first_line)
        if len(name_toks) >= 2:                            # validate <data> using <rules>
            return ValidateStmt(variant='using', rules_name=str(name_toks[1]),
                                source=str(name_toks[0]), handlers=handlers, line=first_line)
        return ValidateStmt(variant='using',              # validate using <rules>  (source = request)
                            rules_name=str(name_toks[0]) if name_toks else "",
                            source=None, handlers=handlers, line=first_line)

    def validate_handler(self, children):
        return next((c for c in children
                     if isinstance(c, (OnFailure, OnSuccess))), None)

    # -- RETURN CLAUSE (field projection + aggregates) -------------------
    def return_clause(self, children):
        from mohio_ast import ReturnClause
        fields = [c for c in children if isinstance(c, dict)]
        return ReturnClause(fields=fields)

    def inject_clause(self, children):
        # `inject into NAME` inside a find/retrieve body. Without this method the rule stayed a raw
        # Lark Tree, so it was neither a clause Node the retrieve derive-collector picks up nor one the
        # find allowlist lists -- it was silently DROPPED on both, and on retrieve that let it check
        # clean and do nothing (the alias never set), the exact silent-drop class the retrieve fix
        # closed for the other clauses. As a proper InjectClause it now reaches the deferred-construct
        # gate, which refuses it on retrieve by name (InjectClause has no executor -- it is unbuilt);
        # find is unchanged, because its body allowlist does not list InjectClause, so find drops it
        # exactly as before.
        from mohio_ast import InjectClause
        name = next((str(c) for c in children if isinstance(c, Token) and c.type == 'NAME'), '')
        return InjectClause(target=name)

    def _return_field_agg(self, children, func):
        """`return amount.sum as grand` where the field name is NOT a declared variable.

        _SUM/_COUNT/_MAX/_MIN are filtered terminals, so they never reached `return_field` and
        the line was read as the plain projection `return amount as grand` -- the alias was
        bound to a column, no total was computed, and nothing said so. The same line worked
        when the field name happened to also be declared, because the pretokenizer folds
        `amount.sum` into one token that `return_field` already splits correctly. The grammar
        now names which function it matched, so both spellings reach the same place.
        """
        dn = next((c for c in children if isinstance(c, DottedName)), None)
        parts = dn.parts if dn else []
        alias_tok = next((c for c in children
                          if isinstance(c, Token) and c.type == 'NAME'), None)
        field = ".".join(parts)
        return {'kind': 'agg', 'func': func, 'field': field or None,
                'alias': str(alias_tok) if alias_tok else (
                    "_".join(parts + [func]) if parts else func)}

    def return_field_sum(self, c):      return self._return_field_agg(c, 'sum')
    def return_field_count(self, c):    return self._return_field_agg(c, 'count')
    def return_field_average(self, c):  return self._return_field_agg(c, 'average')
    def return_field_max(self, c):      return self._return_field_agg(c, 'max')
    def return_field_min(self, c):      return self._return_field_agg(c, 'min')

    def return_field(self, children):
        # dotted_name is already a DottedName; the loose NAME token is the alias.
        dn    = next((c for c in children if isinstance(c, DottedName)), None)
        parts = dn.parts if dn else []
        # 'average' is a reserved terminal (AVERAGE), so it does not fold into the
        # dotted_name like sum/count/max/min do — catch it as a trailing token.
        avg_tok = next((c for c in children
                        if isinstance(c, Token) and c.type == 'AVERAGE'), None)
        alias_tok = next((c for c in children
                          if isinstance(c, Token) and c.type == 'NAME'), None)
        alias = str(alias_tok) if alias_tok else None
        AGG = {'sum', 'count', 'average', 'max', 'min'}
        if avg_tok is not None:                           # field.average
            return {'kind': 'agg', 'func': 'average',
                    'field': ".".join(parts) or None,
                    'alias': alias or ("_".join(parts + ['average']) if parts else 'average')}
        if len(parts) == 1 and parts[0] in AGG:           # bare: count
            return {'kind': 'agg', 'func': parts[0], 'field': None,
                    'alias': alias or parts[0]}
        if len(parts) >= 2 and parts[-1] in AGG:          # field.sum / field.max
            return {'kind': 'agg', 'func': parts[-1], 'field': ".".join(parts[:-1]),
                    'alias': alias or "_".join(parts)}
        return {'kind': 'field', 'field': ".".join(parts),  # plain projection: id, name
                'alias': alias or (parts[-1] if parts else "")}

    # -- AGGREGATE FUNCTIONS (summarize / calculate) --------------------
    def _af(self, children, func):
        names  = [str(c) for c in children if isinstance(c, Token) and c.type == 'NAME']
        nums   = [str(c) for c in children if isinstance(c, Token) and c.type == 'NUMBER']
        dotted = next((c for c in children if isinstance(c, DottedName)), None)
        spec = {'func': func,
                'source': names[0] if names else ('.'.join(dotted.parts) if dotted else None)}
        if func == 'rank' and len(names) >= 2:
            spec['partition'] = names[1]
        if func == 'moving_average':
            spec['window'] = int(nums[0]) if nums else None
            if len(names) >= 2:
                spec['window_unit'] = names[1]
        if func == 'percentile' and nums:
            spec['p'] = float(nums[0])
        if func == 'percentage_of' and dotted:
            spec['source'] = '.'.join(dotted.parts)
        return spec

    def af_sum(self, c):            return self._af(c, 'sum')
    def af_count(self, c):          return self._af(c, 'count')
    def af_average(self, c):        return self._af(c, 'average')
    def af_max(self, c):            return self._af(c, 'max')
    def af_min(self, c):            return self._af(c, 'min')
    def af_running_sum(self, c):    return self._af(c, 'running_sum')
    def af_moving_average(self, c): return self._af(c, 'moving_average')
    def af_rank(self, c):           return self._af(c, 'rank')
    def af_std_deviation(self, c):  return self._af(c, 'std_deviation')
    def af_variance(self, c):       return self._af(c, 'variance')
    def af_percentile(self, c):     return self._af(c, 'percentile')
    def af_p_value(self, c):        return self._af(c, 'p_value')
    def af_cohens_d(self, c):       return self._af(c, 'cohens_d')
    def af_percentage_of(self, c):  return self._af(c, 'percentage_of')

    # The aggregate functions a summarize/calculate block can name. Kept beside the af_*
    # methods above so the two lists cannot drift apart: every name here has an af_ method,
    # and the runtime (_apply_summarize / _apply_calculate) refuses the ones it has not built.
    _MARKED_AGG_FUNCS = ('sum', 'count', 'average', 'max', 'min', 'running_sum',
                         'moving_average', 'rank', 'std_deviation', 'variance', 'percentile')

    def af_marked(self, children):
        """`amt.sum` after the pretokenizer folded it into ONE token.

        The pretokenizer marks a dotted name by its ROOT, so any aggregate over a field that is
        also a declared name (which a saved field always is) reached the grammar as
        `__USERVAR__amt.sum` and matched none of the NAME "." FUNC alternatives -- summarize
        and calculate then failed at their own closer, naming nothing. Split it back here: the
        token carries both halves unambiguously, so nothing is guessed.
        """
        from mohio_pretokenizer import unmark
        tok = next((c for c in children
                    if isinstance(c, Token) and c.type == 'USERVAR_DOTTED'), None)
        raw = unmark(str(tok)) if tok is not None else ''
        source, _, func = raw.rpartition('.')
        if not source or func not in self._MARKED_AGG_FUNCS:
            # Refuse rather than guess. Without this a mistyped or unsupported suffix would
            # fall through as func='' and summarize would report the empty string as an
            # "analytic function", which explains nothing about the line that caused it.
            raise MohioCompileError(
                "'" + raw + "' is not an aggregate. A summarize or calculate line reads "
                "`<result name> <field>.<function>`, and the function must be one of: "
                + ", ".join(self._MARKED_AGG_FUNCS) + ".",
                line=getattr(tok, 'line', None))

        names = [str(c) for c in children if isinstance(c, Token) and c.type == 'NAME']
        nums  = [str(c) for c in children if isinstance(c, Token) and c.type == 'NUMBER']
        spec = {'func': func, 'source': source}
        # The trailing operands, read the same way _af reads them -- except that here the
        # source came from the token, so names[0] is the operand, not the field.
        if func == 'rank' and names:
            spec['partition'] = names[0]
        if func == 'moving_average':
            spec['window'] = int(nums[0]) if nums else None
            if names:
                spec['window_unit'] = names[0]
        if func == 'percentile' and nums:
            spec['p'] = float(nums[0])
        return spec

    def agg_field(self, children):
        from mohio_ast import AggField
        result_name = next((str(c) for c in children
                            if isinstance(c, Token) and c.type == 'NAME'), "")
        spec = next((c for c in children if isinstance(c, dict)), {})
        return AggField(name=result_name, function=spec.get('func', ''), arg=spec)

    def summarize_block(self, children):
        from mohio_ast import SummarizeBlock, AggField
        fields = [c for c in children if isinstance(c, AggField)]
        return SummarizeBlock(fields=fields)

    def calc_field(self, children):
        from mohio_ast import AggField
        result_name = next((str(c) for c in children
                            if isinstance(c, Token) and c.type == 'NAME'), "")
        spec = next((c for c in children if isinstance(c, dict)), None)
        if spec is not None:                          # NAME agg_func
            return AggField(name=result_name, function=spec.get('func', ''), arg=spec)
        operands = [c for c in children                # NAME value_expr MINUS value_expr
                    if not isinstance(c, (Token, dict))]
        return AggField(name=result_name, function='difference',
                        arg={'left': operands[0] if operands else None,
                             'right': operands[1] if len(operands) > 1 else None})

    def calculate_block(self, children):
        from mohio_ast import CalculateBlock, AggField
        fields = [c for c in children if isinstance(c, AggField)]
        return CalculateBlock(fields=fields)

    # -- AI PRIMITIVES -----------------------------------------

    def ai_decide_block(self, children):
        # Handlers now arrive wrapped by the shared `result_handlers` rule (2026-09-02).
        # Flatten first so every lookup below sees handler nodes as direct children,
        # exactly as it did when this block hand-listed them.
        children = self._flatten_result_handlers(children)
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'AI_DECIDE'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_token) if name_token else ""
        type_node = _first_tree(children, 'type_name')
        return_type = _token_str(type_node) if type_node else "any"
        self._validate_closer('ai.decide', children, open_line)

        # Extract ai_prompt_opts (goal/persona/context/temperature/model)
        # before building body so they don't fall through to statement parsing
        all_body = [c for c in children
                    if not isinstance(c, Token)
                    and not _is_tree(c, 'type_name')]
        ai_opts, remaining = self._extract_ai_opts(all_body, verb='ai.decide')
        body = self._body_without_closer(remaining)

        # THE ONE GATE IS `confidence above N` (RULED by Ron 2026-10-10). `check confidence above`
        # read like a second statement inside the block; it refuses with the form to write, and
        # `mio fmt --write` drops the `check` for you.
        for b in body:
            _cl = getattr(b, '_check_spelling_line', None)
            if isinstance(b, ConfidenceCheck) and _cl is not None:
                shown = getattr(b.threshold, 'value', None)
                n = shown if shown is not None and not isinstance(shown, (dict, list)) else '<n>'
                raise MohioCompileError(
                    f"Line {_cl}: the confidence gate is written `confidence above {n}`, with no "
                    f"`check`. Write:  confidence above {n}\n"
                    f"    `mio fmt --write` rewrites it for you.",
                    line=_cl)

        # `threshold N` was invented by a Jun 30 compiler chat to replace a form it wrongly
        # believed retired. It was never designed. `threshold` is a SHAPE field modifier
        # (like min/max), not a confidence form. It matches no ai.decide rule, so it fell
        # through to `statement` and became a VARIABLE named `threshold` -- while the real
        # threshold silently stayed at the hardcoded 0.85. A fraud model asking for 0.99
        # got 0.85 and was told nothing.
        for b in body:
            if type(b).__name__ == 'Assignment' and str(getattr(b, 'name', '')) in (
                    'threshold', 'confidence'):
                raise MohioCompileError(
                    f'Line {getattr(b, "line", 0) or open_line} -- `{b.name}` is not a '
                    f'confidence form inside ai.decide.\n'
                    f'    It declared a VARIABLE called `{b.name}`, and the real gate '
                    f'silently stayed at its default.\n'
                    f'    The form is:  confidence above 0.99')

        self._refuse_when_on_ai_block('ai.decide', body, open_line)
        self._refuse_repeated_ai_clause('ai.decide', body, open_line)
        self._refuse_weigh_shapes('ai.decide', body)

        has_not_confident = any(isinstance(b, NotConfidentBlock) for b in body)
        if not has_not_confident:
            # The same finding, and the same code, as the check-time validator's: check reports it once
            # (T2-NOT-CONFIDENT-DOUBLE-MESSAGE); run and serve, which stop at this layer, still meet it.
            raise MohioCompileError(
                f"ai.decide '{name}' is missing a 'not confident' block.\n"
                f"Every ai.decide must define what happens when confidence falls below threshold.\n"
                f"Add 'not confident' inside 'ai.decide {name}'.",
                line=open_line, code='ai_decide_no_not_confident'
            )

        return AiDecideBlock(
            name=name, return_type=return_type, body=body, line=open_line,
            goal=ai_opts['goal'], persona=ai_opts['persona'],
            context=ai_opts['context'], temperature=ai_opts['temperature'],
            model=ai_opts['model'],
        )

    def _refuse_weigh_shapes(self, verb, body):
        """`weigh txn.card mask.all except last 4` was read as a variable named `weigh` holding the masked
        value, so the block weighed nothing on that line, and it checked clean (found 2026-11-22 testing
        T1-AI-AUDIT-DOTTED-WEIGH-LABEL). (A second `weigh` line, found the same day, is additive: the run
        reads every one, `_collect_weigh_inputs`.)"""
        for b in body or []:
            if type(b).__name__ == 'Assignment' and str(getattr(b, 'name', '')) == 'weigh':
                raise MohioCompileError(
                    f"Line {getattr(b, 'line', 0) or '?'}: this line was read as a variable named `weigh`, "
                    f"not as an input to this `{verb}`, so the block weighs nothing on it. A value that is "
                    f"changed first (masked, for example) is named on its own line above the block, and "
                    f"the name is weighed:\n    card_last4 txn.card mask.all except last 4\n"
                    f"    ...\n        weigh card_last4",
                    line=getattr(b, 'line', 0) or 0, code='ai_weigh_not_an_input')

    def _refuse_repeated_ai_clause(self, verb, body, open_line):
        """ONE GATE, ONE FALLBACK, ONE TRAIL (the last-wins sweep, 2026-11-17). The run reads the first
        `confidence above`, `not confident`, `on.failure`, `on.success` and `ai.audit to` of the
        block, so a second one of any (a stricter gate, another fallback, a second trail) checked
        clean and was ignored."""
        from mohio_ast import AiAuditStmt
        names = ((ConfidenceCheck, "confidence above"), (NotConfidentBlock, "not confident"),
                 (OnFailure, "on.failure"), (OnSuccess, "on.success"), (AiAuditStmt, "ai.audit to"))
        entries = []
        for b in body or []:
            for cls, written in names:
                if isinstance(b, cls):
                    entries.append((written, getattr(b, 'line', 0) or 0))
        _refuse_repeated_line(f"this `{verb}`", entries)

    def ai_compare_block(self, children):
        # ai.compare <name> ... ai.compare: done
        # Relational judgment. Shares ai_decide_body, so the same goal/persona/context/
        # temperature/model options apply. Binds { winner, margin, explanation } to <name>.
        from mohio_ast import AiCompareBlock
        return self._ai_decide_shaped_block(children, 'AI_COMPARE', 'ai.compare',
                                            AiCompareBlock)

    def ai_respond_block(self, children):
        # ai.respond <name> ... ai.respond: done
        # Interaction response (support, chat, narration). Shares ai_decide_body.
        from mohio_ast import AiRespondBlock
        return self._ai_decide_shaped_block(children, 'AI_RESPOND', 'ai.respond',
                                            AiRespondBlock)

    def _ai_decide_shaped_block(self, children, token_type, verb, node_cls):
        """Shared build for the ai.* blocks that reuse ai_decide_body (compare, respond).

        Same head shape as ai.decide (NAME + optional return type + prompt options + body),
        without ai.decide's threshold/not-confident requirements: neither compare nor respond
        is a gated decision, so demanding a confidence gate on them would be enforcement
        theatre rather than a real guarantee.
        """
        # Handlers now arrive wrapped by the shared `result_handlers` rule (2026-09-02).
        # Flatten first so every lookup below sees handler nodes as direct children,
        # exactly as it did when this block hand-listed them.
        children = self._flatten_result_handlers(children)
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == token_type), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_token) if name_token else ""
        type_node = _first_tree(children, 'type_name')
        return_type = _token_str(type_node) if type_node else "text"
        self._validate_closer(verb, children, open_line)

        all_body = [c for c in children
                    if not isinstance(c, Token)
                    and not _is_tree(c, 'type_name')]
        ai_opts, remaining = self._extract_ai_opts(all_body, verb=verb)
        body = self._body_without_closer(remaining)
        self._refuse_decorative_confidence(verb, body, open_line, gate_only=True)
        self._refuse_when_on_ai_block(verb, body, open_line)
        self._refuse_weigh_shapes(verb, body)

        return node_cls(
            name=name, return_type=return_type, body=body, line=open_line,
            goal=ai_opts['goal'], persona=ai_opts['persona'],
            context=ai_opts['context'], temperature=ai_opts['temperature'],
            model=ai_opts['model'],
        )

    def rank_weight(self, children):
        vals = [c for c in children if not isinstance(c, Token)]
        return ('__weight__', vals[-1] if vals else None)

    def rank_opt(self, children):
        weight = None
        condition = None
        rest = []
        for c in children:
            if isinstance(c, tuple) and len(c) == 2 and c[0] == '__weight__':
                weight = c[1]
            elif isinstance(c, (Condition, NotCondition, AndCondition, OrCondition)):
                condition = c
            elif isinstance(c, Token):
                continue
            else:
                rest.append(c)
        return RankOption(value=(rest[0] if rest else None),
                          condition=condition, weight=weight, is_default=False)

    def rank_default(self, children):
        weight = None
        rest = []
        for c in children:
            if isinstance(c, tuple) and len(c) == 2 and c[0] == '__weight__':
                weight = c[1]
            elif isinstance(c, Token):
                continue
            else:
                rest.append(c)
        return RankOption(value=(rest[0] if rest else None),
                          weight=weight, is_default=True)

    def rank_confidence(self, children):
        vals = [c for c in children if not isinstance(c, Token)]
        return ('__confidence__', vals[-1] if vals else None)

    def ai_rank_block(self, children):
        # Handlers now arrive wrapped by the shared `result_handlers` rule (2026-09-02).
        # Flatten first so every lookup below sees handler nodes as direct children,
        # exactly as it did when this block hand-listed them.
        children = self._flatten_result_handlers(children)
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'AI_RANK'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_token) if name_token else ""
        type_node = _first_tree(children, 'type_name')
        return_type = _token_str(type_node) if type_node else "text"
        self._validate_closer('ai.rank', children, open_line)
        options = [c for c in children if isinstance(c, RankOption)]
        confidence = next((c[1] for c in children
                           if isinstance(c, tuple) and len(c) == 2
                           and c[0] == '__confidence__'), None)
        not_confident = next((c for c in children
                              if isinstance(c, NotConfidentBlock)), None)
        audit = next((c for c in children if isinstance(c, AiAuditStmt)), None)
        explain = next((c for c in children if isinstance(c, AiExplainBlock)), None)
        # ai.rank's confidence is REAL (the winner's share of matched weight, computed in
        # _exec_AiRankBlock), so the gate and the fallback both stay. Only `when` is refused.
        self._refuse_when_on_ai_block('ai.rank', children, open_line)
        # The FOR subject is the leftover value node (not a token, not a body piece).
        known = (RankOption, NotConfidentBlock, AiAuditStmt, AiExplainBlock, Closer)
        subject = next((c for c in children
                        if not isinstance(c, Token)
                        and not _is_tree(c, 'type_name')
                        and not isinstance(c, known)
                        and not isinstance(c, tuple)), None)
        return AiRankBlock(name=name, subject=subject, options=options,
                           return_type=return_type,
                           confidence=confidence, not_confident=not_confident,
                           audit=audit, explain=explain, line=open_line)

    def ai_decide_invoke(self, children):
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'AI_DECIDE'), None)
        return AiDecideInvoke(name=str(name_token) if name_token else "",
                              line=_line(open_token))

    # -- Shared ai.* option extractor ----------------------------

    # WHERE A TOKEN CEILING GOES, for each block whose inline `max tokens N` used to be read and
    # dropped (measured 2026-12-06: every one of these sent the default max_tokens whatever the line
    # said). ai.create carries the value and refuses through ai_create_unapplied instead.
    _MAX_TOKENS_HOME = {
        'ai.decide': "journey", 'ai.compare': "journey", 'ai.respond': "journey",
        'ai.agent': "agent", 'ai.resolve': "resolve", 'ai.explain': "none",
    }

    def _refuse_inline_max_tokens(self, verb, n, line):
        home = self._MAX_TOKENS_HOME.get(verb, "none")
        block = f"\n        limits\n            max tokens {n}\n        limits: done"
        if home == "journey":
            fix = (f"{verb} cannot declare its own `limits`; it takes the token ceiling of the "
                   f"page or journey it is in. Write once, at the top:" + block)
        elif home == "agent":
            fix = "write it in the agent's own `limits` block:" + block
        elif home == "resolve":
            fix = ("ai.resolve calls the ai.decide its `live` line names, and that decision takes "
                   "the token ceiling of the page or journey it is in. Write once, at the top:" + block)
        else:
            fix = f"{verb} takes no token ceiling, so remove the line"
        raise MohioCompileError(
            f"Line {line}: `max tokens {n}` written on its own line in {verb} is not read, so it "
            f"caps nothing: the request goes out with the default token limit.\n"
            f"    To fix it, {fix}.", line=line, code="ai_option_not_applied")

    def _extract_ai_opts(self, children, verb=None):
        """
        Extract goal/persona/context/temperature/model from ai_opt_* alias nodes.
        Uses Lark tree.data aliases (ai_opt_goal, ai_opt_persona etc) to identify
        which option was matched -- no keyword tokens to search for.
        Returns dict of extracted values and list of remaining body items.
        """
        goal = persona = context = model = ""
        temperature = None
        max_tokens = 0
        body = []
        def _is_ai_opt(child):
            # After bottom-up transform, ai_opt_* returns ('ai_opt', KEY, val) tuples
            return isinstance(child, tuple) and len(child) == 3 and child[0] == 'ai_opt'

        _opt_seen = []
        for child in children:
            if _is_ai_opt(child):
                _opt_seen.append((str(child[1]).replace('_', ' '), getattr(child, 'line', 0) or 0))
        # ONE OF EACH (the last-wins sweep, 2026-11-17): each option below is assigned in turn, so a
        # second `goal` or `model` replaced the first without a word.
        _refuse_repeated_line("this AI block", _opt_seen)
        for child in children:
            if _is_ai_opt(child):
                _, key, val = child
                if key == 'goal':        goal = val
                elif key == 'persona':   persona = val
                elif key == 'context':   context = val
                elif key == 'model':     model = str(val)
                elif key == 'temperature': temperature = float(val) if val else 1.0
                # Carried, not applied here: the block that owns it decides. It was dropped for
                # every caller, so `max tokens 50` checked clean and capped nothing (2026-12-06).
                elif key == 'max_tokens':
                    max_tokens = int(val or 0)
                    if verb:        # every caller but ai.create, which refuses it itself
                        self._refuse_inline_max_tokens(verb, max_tokens, getattr(child, 'line', 0) or 0)
            else:
                body.append(child)
        return dict(goal=goal, persona=persona, context=context,
                    temperature=temperature, model=model, max_tokens=max_tokens), body

    def ai_prompt_opts(self, children):
        """Alias nodes handle extraction -- this is a pass-through stub."""
        return children

    # ai_opt_* transformers return tagged tuples so they survive
    # bottom-up transformation and can be identified in parent blocks.
    # Format: ('ai_opt', 'KEY', value_string)

    def _opt_val(self, children):
        """Extract string value from any child -- Token, Tree, or Mohio AST node."""
        for child in children:
            # Mohio AST node (Literal, DottedName etc)
            if hasattr(child, 'value'):
                return str(child.value).strip('"')
            elif isinstance(child, Token):
                return str(child).strip('"')
            elif hasattr(child, 'children'):
                v = self._opt_val(child.children)
                if v: return v
        return ""

    def _instruction_opt(self, children, keyword):
        """`goal` / `persona` -- the INSTRUCTION half. Literal text only.

        These had the same silent discard `context` did (Q99): `_opt_val` cannot flatten a
        DottedName, so `goal ticket.title` became "" and the agent ran with no goal at all,
        unreported. Unlike `context`, the answer here is NOT to wire it up. The goal is what
        the agent is told to DO, and building it out of data is the prompt-injection vector
        stated as a feature -- whatever wrote that data would be writing the instruction. The
        separation this release just built (instruction in the system role, data in the user
        turn) would be undone by a goal that IS data.

        So the silence is closed by refusing, which is both the safe answer and a real
        property worth saying out loud. An empty literal stays legal -- it is a literal, just
        an empty one, and refusing it would report the wrong problem.
        """
        val = self._opt_val(children)
        if val:
            return _ai_opt(children, keyword, val)
        node = next((c for c in children if not isinstance(c, Token)), None)
        if node is not None and type(node).__name__ != 'Literal':
            raise MohioCompileError(
                "`" + keyword + "` must be written as text, not taken from a value." + chr(10) +
                "    " + keyword + " \"...\" is the instruction the model is given, and an "
                "instruction built out of data is how injected text becomes a command." + chr(10) +
                "    To pass a value TO the model, put it in `context` instead, which is "
                "kept separate from the instruction:" + chr(10) +
                "        context ticket.body" + chr(10) +
                "    Or interpolate it into the text deliberately: " + keyword +
                " \"Handle {{ ticket.title }}\".",
                line=getattr(node, 'line', None))
        return _ai_opt(children, keyword, val)

    def ai_opt_goal(self, children):
        return self._instruction_opt(children, 'goal')
    def ai_opt_persona(self, children):
        return self._instruction_opt(children, 'persona')
    def ai_opt_context(self, children):
        """`context <value>` -- a literal stays a string; anything else keeps its NODE.

        Q99 (2026-09-01): `_opt_val` flattens a child to text by reading `.value` or recursing
        into `.children`. A DottedName has neither, so `context ticket.body` returned "" and the
        context was SILENTLY DISCARDED -- verified on both consumers:

            ai.agent   context ticket.body  -> context=''
            ai.decide  context ticket.body  -> context=''
            (a literal on either -> the literal text, so it looked like it worked)

        A developer passing the live ticket body to the model passed nothing, with no error at
        check time or run time. Keeping the node lets the interpreter evaluate it at run time,
        which is the only place its value exists. The literal path is untouched.
        """
        val = self._opt_val(children)
        if val:
            return _ai_opt(children, 'context', val)
        node = next((c for c in children if not isinstance(c, Token)), None)
        return _ai_opt(children, 'context', node if node is not None else "")
    def ai_opt_temperature(self, children):
        val = self._opt_val(children)
        # A temperature that is not a number used to become 1.0 with nothing said.
        try:
            return _ai_opt(children, 'temperature', float(val))
        except (TypeError, ValueError):
            raise MohioCompileError(
                f"`temperature {val}` needs a number. Write one, as in `temperature 0.2`.",
                line=_line(children[0]) if children else 0)
    def ai_opt_max_tokens(self, children):
        val = self._opt_val(children)
        # `max tokens 1.5` used to become 1000 with nothing said: a cap on spend replaced by a
        # larger one the author never wrote.
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        if tok is not None:
            return _ai_opt(children, 'max_tokens', _whole_number(tok, 'max tokens', 'max tokens 500'))
        return _ai_opt(children, 'max_tokens', int(val))
    def ai_opt_model(self, children):
        return _ai_opt(children, 'model', self._opt_val(children).strip('"'))

    def ai_decide_body(self, children):
        return children[0] if children else None

    def confidence_check(self, children):
        # THE ONE GATE IS `confidence above N` (RULED by Ron 2026-10-10). `check confidence above`
        # read like a second statement inside the block and is refused with the form to write;
        # `mio fmt --write` drops the `check` for you.
        # The spelling is MARKED here and refused by ai_decide_block, not raised here: ai.compare and
        # ai.respond share this body rule, and their own refusal (123c021) must stay as it is.
        chk = next((c for c in children if isinstance(c, Token) and c.type == 'CHECK'), None)
        value = next((c for c in children if not isinstance(c, Token)), None)
        node = ConfidenceCheck(operator='above', threshold=value)
        if chk is not None:
            node._check_spelling_line = _line(chk)
        return node

    def not_confident_outside_ai(self, children):
        # `not confident` on a non-AI block. Before this guard it matched check_when's
        # `NOT value_expr` alternative and was read as "when not confident" -- a test of an
        # ordinary variable named `confident`, undeclared, so the body ran on a meaningless
        # condition and mio check reported no errors and no warnings at all.
        # The replacements named here are verified to work on these blocks: on.failure,
        # on.success, when and otherwise all parse and capture their bodies on save/retrieve
        # (tests/test_battery_handler_vocabulary.py).
        tok = next((c for c in children if isinstance(c, Token)), None)
        raise MohioCompileError(
            "`not confident` is an AI-block form. It belongs inside ai.decide, ai.compare, "
            "ai.respond, ai.create or ai.rank, where it is the fallback for a decision that "
            "did not clear its confidence gate. On any other block there is no confidence to "
            "fall short of, and this line was being read as `when not confident` -- a test of "
            "an ordinary variable named `confident` -- so it ran on the wrong condition and "
            "said nothing. For a verb that can fail, use `on.failure`. For the path where "
            "nothing failed, use `otherwise`.",
            line=_line(tok) if tok is not None else 0)

    def misplaced_confidence_gate(self, children):
        # `confidence above N` after `not confident` / `on.failure`: handlers close the block, so
        # it is no longer a clause. Refused at its line, naming the ordering (RULED 2026-10-10).
        value = next((c for c in children if not isinstance(c, Token)), None)
        shown = getattr(value, 'value', None)
        n = shown if shown is not None and not isinstance(shown, (dict, list)) else '<n>'
        ln = getattr(value, 'line', 0) or 0
        raise MohioCompileError(
            f"Line {ln}: `confidence above {n}` must come BEFORE the handlers, with the block's "
            f"other clauses (weigh, ai.audit). Written after `not confident` / `on.failure` it is "
            f"not read as the confidence gate, because handlers close the block. Move the line up "
            f"with the rest of the clauses.", line=ln)

    def confidence_check_is_form(self, children):
        # `confidence is above N` / `check confidence is above N`. Reached for by analogy with
        # `when x is above n`, which IS valid -- in check/when, a different rule. Before this
        # guard the line had no confidence alternative to match, fell through the body's generic
        # statement catch-all, and built no ConfidenceCheck at all, so the interpreter used its
        # hardcoded 0.85: a block declaring 0.99 silently ran at 0.85, with mio check clean.
        # Refuse at compile time and name the one canonical spelling.
        tok = next((c for c in children if isinstance(c, Token)), None)
        raise MohioCompileError(
            "`confidence is above <n>` is not the confidence gate. The gate is written "
            "`confidence above <n>` -- no `is`, no `check` (RULED 2026-10-10; `mio fmt --write` "
            "rewrites it). `is above` is a check/when comparison "
            "(`when score is above 100`), a different form in a different block. Written here "
            "it matched no confidence clause at all, so the threshold you declared was dropped "
            "and the decision ran at the 0.85 default.",
            line=_line(tok) if tok is not None else 0)

    def using_chain(self, children):
        name = next((str(c) for c in children
                     if isinstance(c, Token) and c.type == 'NAME'), "")
        return UsingChain(chain_name=name)

    def weigh_item(self, children):
        # dotted_name STRIPPED? -- the input stays a DottedName (every reader of a weigh list expects
        # one), marked so the weigh evaluation sends the record without its protected fields.
        dn = next((c for c in children if isinstance(c, DottedName)), None)
        if dn is not None and any(isinstance(c, Token) and c.type == 'STRIPPED' for c in children):
            dn.stripped = True
        return dn

    def stripped_expr(self, children):
        from mohio_ast import StrippedExpr
        operand = next((c for c in children if not (isinstance(c, Token) and c.type == 'STRIPPED')), None)
        tok = next((c for c in children if isinstance(c, Token)), None)
        return StrippedExpr(operand=operand, line=_line(tok))

    def weigh_literal(self, children):
        """A literal in a weigh list: kept apart from a name, so the record can keep its line only."""
        from mohio_ast import WeighLiteral
        lit = next((c for c in children if isinstance(c, Literal)), None)
        return WeighLiteral(literal=lit)

    def weigh_clause(self, children):
        from mohio_ast import WeighLiteral
        weigh_list = _first_tree(children, 'weigh_list')
        inputs = []
        if weigh_list:
            inputs = [c for c in weigh_list.children if isinstance(c, (DottedName, WeighLiteral))]
        return WeighClause(inputs=inputs)

    def not_confident_block(self, children):
        body = [c for c in children if not isinstance(c, Token)]
        return NotConfidentBlock(body=body)

    def ai_audit_stmt(self, children):
        name = next((str(c) for c in children
                     if isinstance(c, Token) and c.type == 'NAME'), "")
        return AiAuditStmt(log_name=name)

    def ai_explain_block(self, children):
        ai_opts, remaining = self._extract_ai_opts(children, verb='ai.explain')
        opts = _filter_trees(remaining, 'ai_explain_opt')
        audience = None
        for opt in opts:
            # ai.explain APPLIES `audience` ONLY (measured 2026-12-06): `format`, and every shared
            # option (goal, persona, context, temperature, model, max tokens), arrived wrapped in
            # ai_explain_opt, out of the option reader's sight, and AiExplainBlock had nowhere to put
            # them, so the explanation came back identical whatever they said.
            for c in opt.children:
                if isinstance(c, tuple) and len(c) == 3 and c[0] == 'ai_opt':
                    _ln = getattr(c, 'line', 0) or 0
                    if c[1] == 'max_tokens':
                        self._refuse_inline_max_tokens('ai.explain', c[2], _ln)
                    raise MohioCompileError(
                        f"Line {_ln}: `{str(c[1]).replace('_', ' ')}` is not applied on ai.explain, "
                        f"so writing it changes nothing: the explanation is the same with or "
                        f"without it.\n    ai.explain takes `audience`.\n"
                        f"    To fix it, remove the line.", line=_ln, code="ai_option_not_applied")
                if isinstance(c, Token) and c.type == 'FORMAT_KW':
                    raise MohioCompileError(
                        f"Line {c.line}: `format` is not applied on ai.explain, so writing it "
                        f"changes nothing: the explanation is the same with or without it.\n"
                        f"    ai.explain takes `audience`.\n    To fix it, remove the line.",
                        line=c.line, code="ai_option_not_applied")
            tokens = [c for c in opt.children if isinstance(c, Token)]
            kw = next((str(t) for t in tokens
                       if t.type in ('AUDIENCE', 'FORMAT')), "")
            val = next((str(t).strip('"') for t in tokens
                        if t.type == 'STRING'), "")
            if kw == 'audience':
                audience = val
        # Grammar: AI_EXPLAIN NAME (AS NAME)? -- first NAME is the decision to
        # explain, the optional NAME after AS is where the explanation is bound.
        name_toks = [c for c in remaining
                     if isinstance(c, Token) and c.type == 'NAME']
        decision_name = str(name_toks[0]) if len(name_toks) > 0 else None
        alias = str(name_toks[1]) if len(name_toks) > 1 else None
        return AiExplainBlock(decision_name=decision_name,
                              alias=alias, audience=audience)

    def _ai_chain_block_retired(self, children):  # retired -- ai_connect_block replaces this
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'AI_CONNECT'), None)
        open_line = _line(open_token)
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_token) if name_token else ""
        self._validate_closer('ai.chain', children, open_line)
        steps = []  # retired -- ai.chain replaced by ai.connect
        return AiConnectBlock(names=[name] if name else [], steps=steps, line=open_line)

    def ai_chain_step(self, children):
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        provider = str(name_token) if name_token else ""
        body = [c for c in children if not isinstance(c, Token)]
        return None  # retired

    def ai_chain_step_body(self, children):
        return children[0] if children else None

    def ai_create_stmt(self, children):
        from mohio_ast import AiCreateStmt
        from lark import Token
        # Handlers now arrive wrapped by the shared `result_handlers` rule (2026-09-02).
        # Flatten first so every lookup below sees handler nodes as direct children,
        # exactly as it did when this block hand-listed them.
        children = self._flatten_result_handlers(children)
        _cline = _line(next((c for c in children if isinstance(c, Token)), None))
        self._refuse_decorative_confidence('ai.create', children, _cline, gate_only=True)
        self._refuse_when_on_ai_block('ai.create', children, _cline)
        # modality: the NEW kind-first block (`ai.create image as pic`) carries ai_create_type, which is
        # already transformed to its string ('image' / 'video' / ...) by the time this runs -- so it is a
        # plain string child, not a Tree. The retired `returns type_name` form (refused elsewhere) used a
        # type_name Tree. Read the string first, then fall back to the Tree forms.
        _kinds = {'text', 'image', 'video', 'audio', 'logic', 'data'}
        create_type = next((str(c).lower() for c in children
                            if isinstance(c, str) and str(c).lower() in _kinds), "")
        if not create_type:
            type_node = _first_tree(children, 'ai_create_type')
            if type_node:
                create_type = (_token_str(type_node) or "").lower()
            else:
                tn = _first_tree(children, 'type_name')
                create_type = (_token_str(tn) or "").lower() if tn else ""
        # name + alias: top-level NAME tokens are [block name, `as NAME` alias]
        name_toks = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        name  = str(name_toks[0]) if name_toks else ""
        alias = str(name_toks[1]) if len(name_toks) > 1 else ""
        # flatten ai_create_full_body wrappers so opts/attrs sit at top level
        flat = []
        for c in children:
            if _is_tree(c, 'ai_create_full_body'):
                flat.extend(c.children)
            else:
                flat.append(c)
        opts, remaining = self._extract_ai_opts(flat)

        def _num(s):
            try:
                return float(s)
            except (TypeError, ValueError):
                return None

        style = negative = size = voice = source = ""
        pace = duration = realistic = None
        attrs = {}
        body = []
        def _valstr(x):
            # Stringify a hint/source value: a dotted reference like report.key_findings
            # becomes "report.key_findings"; otherwise fall back to the opt value.
            if hasattr(x, 'parts'):
                return '.'.join(str(p) for p in x.parts)
            v = self._opt_val([x])
            return v if v else (str(x) if isinstance(x, (str, Token)) else "")
        for item in remaining:
            if   _is_tree(item, 'create_style'):    style    = self._opt_val(item.children)
            elif _is_tree(item, 'create_negative'): negative = self._opt_val(item.children)
            elif _is_tree(item, 'create_size'):     size     = self._opt_val(item.children)
            elif _is_tree(item, 'create_voice'):    voice    = self._opt_val(item.children)
            elif _is_tree(item, 'create_pace'):     pace     = _num(self._opt_val(item.children))
            elif _is_tree(item, 'create_duration'): duration = _num(self._opt_val(item.children))
            # `source X` on ai.create is not `from X`: it read a NAME as empty text and vanished
            # (measured 2026-12-06). Carried so ai_create_unapplied refuses it with the right words.
            elif _is_tree(item, 'create_source'):
                attrs['source'] = self._opt_val(item.children) or (
                    _valstr(item.children[0]) if item.children else "")
            elif _is_tree(item, 'create_template'): attrs['template'] = self._opt_val(item.children)
            elif _is_tree(item, 'create_realistic'): realistic = _num(self._opt_val(item.children))
            elif _is_tree(item, 'create_prompt'):
                # `prompt "..."` here means what it means in every other ai.* block: the goal.
                if not opts['goal']:
                    opts['goal'] = self._opt_val(item.children)
            elif _is_tree(item, 'name_value_pair'):
                kv = item.children
                if kv:
                    v = self._opt_val(kv[1:]) if len(kv) > 1 else ""
                    if not v and len(kv) > 1:
                        v = _valstr(kv[1])
                    if str(kv[0]) == 'using':
                        # `using NAME` names the ai.connect chain this generation goes to (built
                        # 2026-12-05), the same UsingChain node ai.decide / compare / respond carry,
                        # so every check that reads one (an undeclared chain, the local-model
                        # exemption for protected data) reads this one too. It was a free-form hint.
                        import re as _re
                        _cn = str(v or '').strip()
                        if not _re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', _cn):
                            raise MohioCompileError(
                                f"`using {_cn}` on ai.create names an ai.connect chain by its "
                                f"name, a single word such as `using images`.",
                                line=_line(kv[0]) if isinstance(kv[0], Token) else _cline,
                                code="ai_create_using_not_a_name")
                        body.append(UsingChain(chain_name=_cn,
                                               line=_line(kv[0]) if isinstance(kv[0], Token) else _cline))
                        continue
                    attrs[str(kv[0])] = v
            elif _is_tree(item, 'ai_create_type') or _is_tree(item, 'type_name'):
                pass
            elif isinstance(item, Token):
                pass
            elif isinstance(item, Closer):
                pass   # block closer -- not a body statement
            elif hasattr(item, 'parts') and not source:
                # A bare dotted reference in the block is the `from SOURCE` object.
                source = '.'.join(str(p) for p in item.parts)
            else:
                body.append(item)
        return AiCreateStmt(
            create_type=create_type, name=name, alias=alias, return_type=create_type,
            goal=opts['goal'], persona=opts['persona'], context=opts['context'],
            temperature=opts['temperature'], model=opts['model'],
            style=style, negative=negative, size=size, voice=voice,
            pace=pace, duration=duration, source=source, attrs=attrs, body=body,
            realistic=realistic, max_tokens=opts['max_tokens'])

    def ai_create_type(self, children):
        return children[0] if children else Tree('ai_create_type', [])

    def ai_override_stmt(self, children):
        """ai.override decision isFraudulent / by X / value / reason "..." / to log"""
        name_tokens = [c for c in children
                       if isinstance(c, Token) and c.type == 'NAME']
        name = str(name_tokens[0]) if name_tokens else ""
        # Extract body fields from the block
        body_nodes = [c for c in children if not isinstance(c, Token)
                      and not _is_tree(c, 'closer')]
        by_attribution = None
        value = None
        reason = ""
        log_target = ""
        for node in body_nodes:
            # Try to extract by/reason/to/value from field nodes
            if hasattr(node, 'children'):
                field_text = tree_to_str(node) if hasattr(node, 'data') else ""
                if 'by' in str(node).lower():
                    by_attribution = node
                elif 'reason' in str(node).lower():
                    reason = str(node)
                elif 'to' in str(node).lower():
                    log_target = str(node)
                else:
                    value = node
        return AiOverrideStmt(
            name=name, value=value,
            by_attribution=by_attribution,
            reason=reason, log_target=log_target
        )

    # -- TRY / CATCH / ALWAYS ----------------------------------

    def try_block(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'TRY'), None)
        open_line = _line(open_token)
        self._validate_closer('try', children, open_line)
        on_failure = next((c for c in children if isinstance(c, OnFailure)), None)
        on_success = next((c for c in children if isinstance(c, OnSuccess)), None)
        # ONE HANDLER OF EACH KIND (T1-TRY-ONFAILURE-DUP-LASTWINS, RULED by Ron 2026-10-23). Two
        # `on.failure` in one `try` ran only the second, without a word, as a connector's did.
        _handlers = []
        for c in children:
            for h in (c.children if _is_tree(c, 'result_handlers') else [c]):
                kind = ('on.failure' if isinstance(h, OnFailure) else 'on.success' if isinstance(h, OnSuccess)
                        else 'always' if isinstance(h, AlwaysClause) else None)
                if kind:
                    _handlers.append((kind, getattr(h, 'line', 0) or 0))
        _refuse_repeated_line("this `try`", _handlers)
        # on.failure / on.success arrive wrapped in a result_handlers Tree
        for c in children:
            if _is_tree(c, 'result_handlers'):
                for h in c.children:
                    if isinstance(h, OnFailure): on_failure = h
                    elif isinstance(h, OnSuccess): on_success = h
                    elif isinstance(h, (CheckWhen, OtherwiseClause)):
                        # The grammar lets `try` take result_handlers, so `when` and
                        # `otherwise` PARSE here and check clean -- and this transformer
                        # threw both away without a word. A conditional set on a `try` did
                        # nothing at all, silently.
                        #
                        # TryBlock has no field to hold them, and whether `try` SHOULD take
                        # a conditional set is a design question, not a bug fix. So refuse
                        # loudly rather than guess: a silent no-op is never the answer, and
                        # a loud refusal is one line to remove if it is later designed in.
                        word = 'when' if isinstance(h, CheckWhen) else 'otherwise'
                        raise MohioCompileError(
                            f"Line {open_line} -- `{word}` is not supported inside a `try` "
                            f"block in this build.\n"
                            f"    `try` handles what BROKE (catch / on.failure / always). "
                            f"A conditional set asks what CAME BACK.\n"
                            f"    Put the `{word}` on the verb block whose result you are "
                            f"testing, inside the try.")
        always = next((c for c in children if isinstance(c, AlwaysClause)), None)
        # No `catch` extraction: `retired_catch` raises before a CatchClause can ever be built
        # (2026-08-27). CatchClause itself stays defined -- the word is reserved for a possible
        # return inside `mio test`, not deleted.
        # modifiers arrive as ('retry'|'per'|'total'|'backoff', value) tuples
        mods = {k: v for (k, v) in
                (c for c in children if isinstance(c, tuple) and len(c) == 2)}
        body = self._body_without_closer([
            c for c in children
            if not isinstance(c, Token)
            and not isinstance(c, tuple)
            and not isinstance(c, (OnFailure, OnSuccess, OnError, AlwaysClause,
                                   CatchClause, Closer))
            and not _is_tree(c, 'result_handlers')
        ])
        return TryBlock(body=body,
                        on_failure=on_failure, on_success=on_success,
                        always=always, line=open_line,
                        retry_times=mods.get('retry'),
                        per_timeout=mods.get('per'),
                        total_timeout=mods.get('total'),
                        backoff=mods.get('backoff'))

    def purpose_block(self, children):
        str_tok = next((c for c in children
                        if isinstance(c, Token) and c.type == 'STRING'), None)
        purpose = str(str_tok)[1:-1] if str_tok is not None else None
        open_line = _line(str_tok)
        self._validate_closer('purpose', children, open_line)
        body = self._body_without_closer([
            c for c in children
            if not isinstance(c, Token) and not isinstance(c, Closer)
        ])
        return PurposeBlock(purpose=purpose, body=body, line=open_line)

    def for_purpose(self, children):
        tok = next((c for c in children
                    if isinstance(c, Token) and getattr(c, 'type', None) == 'STRING'), None)
        return ('for_purpose', str(tok)[1:-1] if tok is not None else None)

    def _wrap_for_purpose(self, stmt, children):
        """Desugar `<stmt> for.purpose "X"` into a one-statement purpose block, so the
        per-op form reuses the exact same enforcement + audit as the block form."""
        fp = next((c for c in children
                   if isinstance(c, tuple) and len(c) == 2 and c[0] == 'for_purpose'), None)
        if fp is not None and fp[1]:
            return PurposeBlock(purpose=fp[1], body=[stmt], line=getattr(stmt, 'line', 0))
        return stmt

    def retired_catch(self, children):
        """`catch` is retired (2026-08-27). It became a redundant alias for `on.failure`.

        Its ORIGINAL job was catching an issue DURING an action -- jumping out of a runaway
        loop mid-execution. That is now covered by the loop guards (MOHIO_MAX_LOOP_ITERATIONS,
        MOHIO_MAX_RUN_SECONDS), leaving `catch` orphaned onto the same job `on.failure`
        already does: reporting an error AFTER an action. One job, one word.

        Retiring it also closes a real bug rather than only tidying vocabulary: `catch` and
        `on.failure` in the SAME try block both fired (the interpreter looped over both
        handlers), so an error path ran twice. A retired `catch` cannot double-fire.

        RESERVED, not freed: the word may return with its original during-execution meaning
        inside `mio test`, so it stays a keyword and is still refused as an identifier.
        """
        raise MohioCompileError(
            "`catch` is retired: it means the same thing as `on.failure` (the action broke), "
            "and one job takes one word. Use `on.failure` for the error path, `on.success` for "
            "the success path. To stop a runaway loop, use the loop limits -- that was `catch`'s "
            "original job and the loop guards cover it now.")

    _TRY_UNIT_SECONDS = {
        'second': 1, 'seconds': 1, 'minute': 60, 'minutes': 60,
        'hour': 3600, 'hours': 3600, 'day': 86400, 'days': 86400,
        'week': 604800, 'weeks': 604800,
    }

    def _try_secs(self, children):
        num = next((c for c in children
                    if isinstance(c, Token) and c.type == 'NUMBER'), None)
        unit_node = _first_tree(children, 'try_time_unit')
        unit = (_token_str(unit_node) or 'seconds').strip() if unit_node else 'seconds'
        n = _coerce_number(str(num)) if num is not None else 0
        return float(n) * self._TRY_UNIT_SECONDS.get(unit, 1)

    def try_time_unit(self, children):
        return Tree('try_time_unit', children)

    def try_retry(self, children):
        num = next((c for c in children
                    if isinstance(c, Token) and c.type == 'NUMBER'), None)
        return ('retry', int(_coerce_number(str(num))) if num is not None else 1)

    def try_total_timeout(self, children):
        return ('total', self._try_secs(children))

    def try_per_timeout(self, children):
        return ('per', self._try_secs(children))

    def try_backoff(self, children):
        return ('backoff', self._try_secs(children))

    def always_clause(self, children):
        body = [c for c in children if not isinstance(c, Token)]
        return AlwaysClause(body=body)

    # -- ACTION STATEMENTS -------------------------------------

    def action_stmt(self, children):
        return children[0]

    def give_back_stmt(self, children):
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'GIVE'), None)
        open_line = _line(open_token)
        status_node = _first_tree(children, 'http_status')
        status = None
        if status_node:
            # HTTP_STATUS_CODE terminal (3-digit), STATUS_ALIAS keyword, or NUMBER fallback
            num = next((c for c in status_node.children
                        if isinstance(c, Token) and
                        c.type in ('STATUS_LABEL', 'HTTP_STATUS_CODE', 'NUMBER',
                                   'STATUS_ALIAS')), None)
            # `[404]` and `[ok]` are the canonical spellings. The brackets are the LABEL marker,
            # exactly as in `[pii]`; what is inside is the same status the bare form carried, so
            # it is unwrapped here and everything downstream is untouched.
            if num is not None and num.type == 'STATUS_LABEL':
                inner = str(num).strip()[1:-1].strip()
                status = ({'ok': 200, 'created': 201, 'unauthorized': 401, 'missing': 404,
                           'error': 500, 'pending': 202}[inner.lower()]
                          if inner.lower() in ('ok', 'created', 'unauthorized', 'missing',
                                               'error', 'pending')
                          else _coerce_number(inner))
            elif num is not None and num.type == 'STATUS_ALIAS':
                status = {'ok': 200, 'created': 201, 'unauthorized': 401,
                          'missing': 404, 'error': 500, 'pending': 202}[str(num).strip().lower()]
            elif num is not None:
                status = _coerce_number(str(num))
        # value is the first non-token, non-status child
        from mohio_ast import TrailingQualifier as _TQ
        non_tokens = [c for c in children
                      if not isinstance(c, Token) and not _is_tree(c, 'http_status')
                      and not _is_tree(c, 'give_back_mod')
                      and not isinstance(c, _TQ)]
        # THE BLOCK FORM, one `name value` per line, kept only its first line and answered with the host language's
        # text for that node (`FieldValue(line=26, ...)`), with no error. It is a record of its lines.
        from mohio_ast import FieldValue as _FV
        block_fields = [c for c in non_tokens if isinstance(c, _FV)] or None
        value = None if block_fields else (non_tokens[0] if non_tokens else None)
        mod_node = _first_tree(children, 'give_back_mod')
        mod = None
        if mod_node:
            mod = mod_node.children[-1] if mod_node.children else None
        qual = next((c for c in children if isinstance(c, _TQ)), None)
        trusted = any(isinstance(c, Token) and c.type == 'TRUSTED' for c in children)
        return self._wrap_for_purpose(GiveBackStmt(status=status, value=value, modifier=mod,
                            qualifier=qual, trusted=trusted, fields=block_fields, line=open_line), children)

    def give_stmt(self, children):
        """`give <value> as download ["<filename>"]`.

        The filename is kept as a raw string so interpolation runs on it at request
        time, the same way any other Mohio string works -- that is what makes
        `as download "invoice-{{ customer.lastname }}.pdf"` rename in transit for free.
        """
        from mohio_ast import TrailingQualifier as _TQG, GiveStmt
        open_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'GIVE'), None)
        name_node = _first_tree(children, 'give_as_name')
        filename = None
        if name_node is not None and name_node.children:
            _nm = name_node.children[0]
            if isinstance(_nm, Token) and _nm.type == 'STRING':
                filename = str(_nm)
                if len(filename) >= 2 and filename[0] in '"\'' and filename[-1] == filename[0]:
                    filename = filename[1:-1]
            else:
                # A BARE NAME (OR-7, RULED 2026-10-12): `as download export_name` reads exactly as
                # `as download "{{ export_name }}"`, so it takes the same interpolation, and the
                # same header guard, as the quoted form always has.
                _parts = getattr(_nm, 'parts', None)
                filename = "{{ " + ('.'.join(str(p) for p in _parts) if _parts else str(_nm)) + " }}"
        mod_node = _first_tree(children, 'give_back_mod')
        mod = None
        if mod_node is not None and mod_node.children:
            mod = str(mod_node.children[-1])
        value = next((c for c in children
                      if not isinstance(c, Token)
                      and not _is_tree(c, 'give_back_mod')
                      and not _is_tree(c, 'give_as_name')
                      and not isinstance(c, _TQG)), None)
        qual = next((c for c in children if isinstance(c, _TQG)), None)
        return GiveStmt(value=value, modifier=mod, filename=filename,
                        qualifier=qual, line=_line(open_token))

    def jump_to_stmt(self, children):
        dest = next((c for c in children
                     if isinstance(c, Token)
                     and c.type in ('PATH_LIT', 'STRING')), None)
        if dest is None:
            dest = next((c for c in children if isinstance(c, DottedName)), None)
        from mohio_ast import TrailingQualifier as _TQJ
        qual = next((c for c in children if isinstance(c, _TQJ)), None)
        return JumpToStmt(destination=str(dest) if isinstance(dest, Token) else dest,
                          qualifier=qual)

    # ── alternatives that used to collapse (see the aliases in mohio.lark) ────────────
    # Each of these rules was built only from filtered terminals, so every alternative produced
    # the same empty subtree and the choice was lost. `ai.create poster image` and
    # `ai.create poster video` compiled identically; a report grouped `by year` behaved exactly
    # like one grouped `by hour`. The aliases give each branch a handler; these return the value.
    def debug_mode_on(self, children):      return 'on'
    def debug_mode_off(self, children):     return 'off'
    def debug_mode_minimal(self, children): return 'minimal'
    def debug_mode_verbose(self, children): return 'verbose'

    def bucket_hour(self, children):    return 'hour'
    def bucket_day(self, children):     return 'day'
    def bucket_week(self, children):    return 'week'
    def bucket_month(self, children):   return 'month'
    def bucket_quarter(self, children): return 'quarter'
    def bucket_year(self, children):    return 'year'

    def create_type_image(self, children): return 'image'
    def create_type_audio(self, children): return 'audio'
    def create_type_logic(self, children): return 'logic'
    def create_type_text(self, children):  return 'text'
    def create_type_video(self, children): return 'video'
    def create_type_data(self, children):  return 'data'

    # ── map modifiers ─────────────────────────────────────────────────────────────────
    # `map_modifier` is a RULE, so the child arriving at map_alias_entry was a subtree, and the
    # parent selected modifiers with `isinstance(c, Token) and c.type in (...)`. No subtree can
    # satisfy that test, so every modifier was silently discarded and `modifiers` was always [].
    # Two entries with opposite case rules compiled identically. Aliasing each alternative gives
    # it a handler that collapses to a plain value the parent can actually see.
    def contribute_when_all_pass(self, children):   return 'when_all_pass'
    def contribute_opt_in_required(self, children): return 'opt_in_required'

    def mod_ignore_case(self, children):     return 'ignore.case'
    def mod_match_case(self, children):      return 'match.case'
    def mod_keep_whitespace(self, children): return 'keep.whitespace'

    def mod_retired_case_no(self, children):
        raise MohioCompileError(
            "`case.no` is retired. Use `ignore.case` -- it says what it does: matching "
            "disregards letter case.")

    def mod_retired_case_yes(self, children):
        raise MohioCompileError(
            "`case.yes` is retired. Use `match.case` -- it says what it does: matching is "
            "case-sensitive.")

    def debug_decl(self, children):
        """`debug on|off|minimal|verbose`.

        There was no handler, so the whole declaration survived into the finished AST as a raw
        Tree -- which always means some rule was never transformed, whatever the cause.
        """
        from mohio_ast import DebugDecl
        mode = next((c for c in children
                     if isinstance(c, str)
                     and c in ('on', 'off', 'minimal', 'verbose')), 'on')
        return DebugDecl(mode=mode)

    def debug_log_stmt(self, children):
        """`debug.log score` / `debug.log player.name`.

        FIX-B8-4 (T1-SILENT-SWEEP-BATCH8): no method existed for this rule at all, so
        `debug_log_stmt` survived into the finished AST as a raw Lark Tree -- the DebugLogStmt
        node `_exec_DebugLogStmt` (mohio_interpreter.py) actually dispatches on was never
        constructed, so a real `.mho` `debug.log` statement fell through to the generic
        "No executor for 'debug_log_stmt'" path. A full, working executor sat dead the whole
        time; the only thing missing was this method.

        `debug_log_target` has no transformer method of its own (NAME("."NAME)* has nothing
        to build), so it survives here as a raw Lark Tree; walk its children for the dotted
        NAME sequence -- the only shape `_resolve_debug_target` actually supports (a plain
        dotted variable path split on '.').
        """
        from mohio_ast import DebugLogStmt
        target_tree = next((c for c in children
                             if hasattr(c, 'data') and c.data == 'debug_log_target'), None)
        # WALK THE SUBTREE, and strip the marker. This looked only at DIRECT children that
        # were Tokens, and under the pretokenizer there are none: `p.chart` is folded into one
        # `USERVAR_DOTTED` token carrying a `__USERVAR__` marker, and it arrives wrapped two
        # levels down in `value_expr -> dotted_name -> Token`. So `names` came out EMPTY and the
        # statement was built with `target=''`. Measured in a real run's journey.log, which is
        # where both halves of the symptom showed at once:
        #
        #       = MohioValue(None, 'any')        <- no name, and no value
        #     plain = MohioValue('hello', 'string')
        #
        # The blank to the left of the `=` is the tell: it was never a lookup that missed, it
        # was a target that was never assembled. A plain single NAME was unaffected, which is
        # why this survived: the simplest case is the one that works.
        # THE TRANSFORMER RUNS BOTTOM-UP, so by the time this method is called the subtree is
        # no longer raw: `value_expr -> dotted_name` has already become a DottedName node with
        # `.parts`, and there is no Token left to find. Both shapes are read, because which one
        # arrives depends on whether the pretokenizer folded the name, and that is not something
        # this method should have to know.
        def _target_names(node):
            out = []
            if isinstance(node, Token):
                if node.type in ('NAME', 'USERVAR_DOTTED'):
                    out.append(str(node).replace('__USERVAR__', ''))
                return out
            parts = getattr(node, 'parts', None)
            if parts:
                out.extend(str(p).replace('__USERVAR__', '') for p in parts)
                return out
            for child in (getattr(node, 'children', None) or []):
                out.extend(_target_names(child))
            return out

        names = _target_names(target_tree) if target_tree is not None else []
        if not names:
            # NO NAME, NO TARGET (6.0.4). The grammar's `value_expr` alternative admits a quoted
            # value, `debug.log "handler reached"`, and with no name to read the statement was built
            # with target '' and wrote ` = ` into the log: the note silently dropped, under `mio run`
            # and `mio serve` alike. `debug.log` records a variable or a dotted field, so anything
            # else refuses here, with the form that records a note.
            _line = getattr(getattr(target_tree, 'meta', None), 'line', 0) or 0
            raise MohioCompileError(
                "`debug.log` records one variable or a dotted field (`debug.log total`, "
                "`debug.log user.email`), so it has nothing to record from a value written in place, "
                "and the line would write an empty entry to the debug log.\n"
                "  To record a note, give it a name first:\n"
                "      step_note \"handler reached\"\n"
                "      debug.log step_note",
                line=_line, code="debug_log_needs_a_name")
        return DebugLogStmt(target='.'.join(names))

    def debug_checkpoint(self, children):
        """`debug.checkpoint "label" ... done` -- a named checkpoint with nested debug.log lines.

        FIX-B8-5 (T1-SILENT-SWEEP-BATCH8): same shape as debug_log_stmt above -- no transformer
        method existed, so `debug.checkpoint` also fell through to "No executor," leaving
        `_exec_DebugCheckpoint`'s full, working implementation dead. The nested `debug_log_stmt`
        children are transformed bottom-up before this method runs, so they already arrive as
        real DebugLogStmt nodes here.
        """
        from mohio_ast import DebugCheckpoint, DebugLogStmt
        label_tok = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        label = _unquote(str(label_tok)) if label_tok is not None else ''
        logs = [c for c in children if isinstance(c, DebugLogStmt)]
        return DebugCheckpoint(label=label, logs=logs)

    def trailing_qualifier(self, children):
        """`if <condition>` trailing an action statement.

        This method did not exist. The grammar built the condition and the AST had a labelled
        `qualifier` slot waiting for it, so both layers read as finished -- but nothing moved the
        value between them, the field kept its default of None, and the guarded statement ran
        unconditionally. `halt if <cond>` halted every time; `give back ... if <cond>` responded
        every time. A guard that does not guard is worse than no guard, because the code reads as
        though the case is handled.

        Raising on a missing condition rather than returning None: a silent None here is exactly
        what made the original defect invisible.
        """
        from mohio_ast import TrailingQualifier
        cond = next((c for c in children if not isinstance(c, Token)), None)
        if cond is None:
            raise MohioCompileError("trailing `if` has no condition.")
        return TrailingQualifier(condition=cond)

    def halt_stmt(self, children):
        from mohio_ast import TrailingQualifier
        qual = next((c for c in children if isinstance(c, TrailingQualifier)), None)
        return HaltStmt(qualifier=qual)

    def stop_stmt(self, children):
        name_tok = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        cond = next((c for c in children if not isinstance(c, Token)), None)
        return StopStmt(target=str(name_tok) if name_tok else None, condition=cond)

    def skip_stmt_action(self, children):
        cond = next((c for c in children if not isinstance(c, Token)), None)
        return SkipStmt(condition=cond)

    def loop_block(self, children):
        """loop [name] ... loop: done -- open-ended loop, break with 'stop' or 'stop name'."""
        from mohio_ast import LoopBlock
        name_tok = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_tok) if name_tok else None
        body = self._body_without_closer([c for c in children if not isinstance(c, Token)])
        return LoopBlock(name=name, body=body)

    def show_stmt(self, children):
        value = next((c for c in children if not isinstance(c, Token)
                      and not _is_tree(c, 'show_mod')), None)
        mod_node = _first_tree(children, 'show_mod')
        mod = mod_node.children[-1] if mod_node and mod_node.children else None
        return self._wrap_for_purpose(ShowStmt(value=value, modifier=mod), children)

    def raise_stmt(self, children):
        name_token = next((c for c in children
                           if isinstance(c, Token)
                           and c.type in ('NAME', 'AGAIN')), None)
        error_name = str(name_token) if name_token else None
        value = next((c for c in children if not isinstance(c, Token)), None)
        return RaiseStmt(error_name=error_name, message=value)

    def send_stmt(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        value = non_tokens[0] if non_tokens else None
        target = non_tokens[1] if len(non_tokens) > 1 else None
        return SendStmt(value=value, target=target)

    def broadcast_stmt(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        room = non_tokens[0] if non_tokens else None
        excpt = next((c for c in children
                      if isinstance(c, Token) and c.type == 'EXCEPT'), None)
        except_session = non_tokens[1] if excpt and len(non_tokens) > 1 else None
        return BroadcastStmt(room=room, value=None, except_session=except_session)

    def cast_expr(self, children):
        # cast_expr: value_expr type_cast_mod  (postfix). Handles every as.* cast AND round.*.
        from mohio_ast import TypeCastExpr, RoundExpr
        value    = children[0]
        mod_tree = children[1] if len(children) > 1 else None
        toks = list(getattr(mod_tree, 'children', []) or [])
        mod  = str(toks[0]) if toks else str(mod_tree)
        # round family -> RoundExpr
        if mod in ('round.up', 'round.down', 'round.to'):
            # round.up N / round.down N take places like round.to N; no number is zero places for
            # up and down (round.to always has its number -- the grammar requires it).
            places = None
            if len(toks) > 1:
                _raw = str(toks[1])
                if not _raw.isdigit():
                    from mohio_ast import ROUNDING_FORMS
                    raise MohioCompileError(
                        f"`{mod} {_raw}` is not a number of places. Write a whole number, 0 or "
                        f"more, as in `price {mod} 2`. {ROUNDING_FORMS}",
                        line=getattr(mod_tree, 'line', 0) or getattr(value, 'line', 0) or 0)
                places = int(_raw)
            return RoundExpr(value=value, direction=mod.split('.')[1], places=places)
        # as.* casts -> TypeCastExpr
        cast_map = {
            'as.int':'int', 'as.decimal':'decimal', 'as.string':'string', 'as.text':'string', 'as.boolean':'boolean', 'as.bool':'boolean',
            'as.days':'days', 'as.hours':'hours', 'as.minutes':'minutes', 'as.seconds':'seconds',
            'as.weeks':'weeks', 'as.uc':'uc', 'as.lc':'lc', 'as.uppercase':'uc', 'as.lowercase':'lc', 'as.title':'title',
            'as.sentence':'sentence', 'as.absolute':'absolute', 'as.json':'json',
            'as.csv':'csv', 'as.pdf':'pdf', 'as.html':'html',
        }
        if mod.startswith('as.dec'):        # as.dec / as.decimal / .N
            places = None
            parts = mod.split('.')          # ['as','decimal'] or ['as','decimal','2']
            if len(parts) >= 3 and parts[2].isdigit():
                places = int(parts[2])
            return TypeCastExpr(value=value, cast_type='decimal', places=places)
        if mod in cast_map:
            return TypeCastExpr(value=value, cast_type=cast_map[mod])
        return value

    def in_timezone_expr(self, children):
        # in_timezone_expr: value_expr IN_TIMEZONE (STRING | dotted_name)  (postfix, same shape
        # as cast_expr). The zone arg is EITHER a literal STRING token (not yet transformed --
        # Lark leaves a bare Token alone) or an already-transformed value (dotted_name -> a
        # DottedName node by the time a Transformer method runs bottom-up).
        from mohio_ast import InTimezoneExpr
        value = children[0]
        zone_arg = children[-1]
        if isinstance(zone_arg, Token) and zone_arg.type == 'STRING':
            raw = str(zone_arg)
            name = raw[1:-1] if len(raw) >= 2 and raw[0] == raw[-1] == '"' else raw
            # A literal zone name is knowable now, so it is validated now -- the same source
            # and refusal as journey_timezone/field_timezone_mod, catching a typo at check
            # time rather than waiting for the line to run. A dotted-value zone (e.g.
            # customer.zone) is not knowable until run, so it is validated there instead
            # (see the InTimezoneExpr branch in mohio_interpreter.py's _eval).
            from mohio_timezones import is_valid_timezone_name, timezone_refusal_message
            if not is_valid_timezone_name(name):
                line = getattr(zone_arg, 'line', None)
                raise MohioCompileError(
                    f"line {line}: {timezone_refusal_message(name)} "
                    f"Use a real IANA zone name instead.", line=line)
            return InTimezoneExpr(value=value, zone_literal=name)
        return InTimezoneExpr(value=value, zone_value=zone_arg)

    def stream_stmt(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        value = non_tokens[0] if non_tokens else None
        target = non_tokens[1] if len(non_tokens) > 1 else None
        return StreamStmt(value=value, target=target)

    def notify_stmt(self, children):
        dotted = next((c for c in children if isinstance(c, DottedName)), None)
        via_token = next((str(c) for c in children
                          if isinstance(c, Token) and c.type == 'NAME'), None)
        # Each line as (word, value): `to`, `from`, `subject`, `message`, `template` or `via`.
        body = []
        for c in children:
            if _is_tree(c, 'notify_body'):
                _w = next((str(k).lower() for k in c.children if isinstance(k, Token)), '')
                body.append((_w, next((k for k in c.children if not isinstance(k, Token)), None)))
        injects = []
        for c in children:
            if _is_tree(c, 'notify_inject'):
                _src = next((k for k in c.children if not isinstance(k, Token)), None)
                _slot = [k for k in c.children if isinstance(k, Token) and k.type == 'NAME']
                injects.append((_src, str(_slot[-1])))
        line = _line(next((c for c in children if isinstance(c, Token)), None)) or 0
        # `via email` is built (T1-TEMPLATE); every other channel is declared and not built, and
        # refuses here, at check, as the whole statement did before email was built.
        _via = next((v for w, v in body if w == 'via'), None)
        if not (isinstance(_via, DottedName) and _via.parts == ['email']):
            _said = ('via ' + '.'.join(str(p) for p in _via.parts)) if isinstance(_via, DottedName) \
                else 'no `via` line'
            raise MohioCompileError(
                f"This notify has {_said}, and the only channel built in this release is email "
                f"(other channels are declared, not built yet, T1-NOTIFY-CHANNELS). Send it by email:\n"
                f"    notify with\n        to member.email\n        template welcome_email\n"
                f"        inject member into member\n        via email",
                line=line, code="notify_channel_not_built")
        return NotifyStmt(target=dotted, channel=via_token, body=body, injects=injects, line=line)

    def release_stmt(self, children):
        variant_token = next((c for c in children
                              if isinstance(c, Token)
                              and c.type in ('RELEASE', 'RELEASE_NOW',
                                             'RELEASE_LOCK')), None)
        variant = str(variant_token).lower() if variant_token else "release"
        name = next((c for c in children if isinstance(c, DottedName)), None)
        value = next((c for c in children
                      if not isinstance(c, Token)
                      and not isinstance(c, DottedName)), None)
        return ReleaseStmt(variant=variant,
                           name='.'.join(name.parts) if name else "",
                           value=value)

    def clear_stmt(self, children):
        name = next((c for c in children if isinstance(c, DottedName)), None)
        return VarStateStmt(op='clear', name='.'.join(name.parts) if name else "")

    def forget_stmt(self, children):
        name = next((c for c in children if isinstance(c, DottedName)), None)
        return VarStateStmt(op='forget', name='.'.join(name.parts) if name else "")

    def rename_stmt(self, children):
        name = next((c for c in children if isinstance(c, DottedName)), None)
        target = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        return VarStateStmt(op='rename',
                            name='.'.join(name.parts) if name else "",
                            target=str(target) if target else "")

    def replace_stmt(self, children):
        name = next((c for c in children if isinstance(c, DottedName)), None)
        value = next((c for c in children
                      if not isinstance(c, Token) and not isinstance(c, DottedName)), None)
        return VarStateStmt(op='replace',
                            name='.'.join(name.parts) if name else "",
                            value=value)

    def service_call_stmt(self, children):
        dotted_names = [c for c in children if isinstance(c, DottedName)]
        dotted = dotted_names[0] if dotted_names else None
        if dotted and len(dotted.parts) >= 2:
            service = dotted.parts[0]
            method = '.'.join(dotted.parts[1:])
        else:
            service = str(dotted) if dotted else ""
            method = ""
        # A MioQL/data verb used as a dotted service (save.do, find.by, retrieve.x)
        # is a mistake: these open blocks, they are not services. The grammar parses
        # any word.word as a service call, so fail loud here instead of silently
        # accepting a no-op. `remove` is excluded (it has real dotted forms like
        # remove.ws); ai./cm./mio* and other real services are unaffected.
        _DATA_BLOCK_VERBS = {'save', 'find', 'retrieve', 'grab',
                             'update', 'upsert', 'create'}
        if service in _DATA_BLOCK_VERBS:
            raise MohioCompileError(
                f"'{service}.{method}' is not a valid form. '{service}' is a data/block "
                f"verb, not a service, and a dotted spelling parses but does nothing. "
                f"Use a '{service}' block instead (for example `{service} ...`).",
                line=getattr(dotted, 'line', 0) or 0)
        # Args are every non-token child EXCEPT the service.method dotted name
        # itself. A value_expr arg can ITSELF be a DottedName (e.g. the decision
        # name in `ai.decide resolve_noun`), so we must not blanket-drop
        # DottedNames here -- doing so silently discarded the invocation target.
        arg_children = [c for c in children
                        if not isinstance(c, Token) and c is not dotted]
        args = arg_children[0] if arg_children else None
        params = arg_children[1:] if len(arg_children) > 1 else []
        # `balance.decrease 30` / `balance.increase 5` ON THEIR OWN LINE (reported by Ron 2026-11-21). The
        # grammar reads any word.word as a service call, so this checked clean and refused at run as a call
        # to a service named `balance`. No service has a decrease or increase, so the line is the value's own
        # verb: it RESTATES the variable, `balance (balance - 30)`, and keeps every rule a restatement has
        # (held, locked, text, a declared type, another currency), at check and at run alike.
        if dotted and len(dotted.parts) >= 2 and dotted.parts[-1] in ('decrease', 'increase'):
            line = getattr(dotted, '_src_line', 0) or getattr(args, 'line', 0) or 0
            spelled = '.'.join(dotted.parts)
            # No amount on the line. A statement does not end at the line break, so `balance.decrease` with
            # nothing after it took the NEXT line as a parameter (`show balance`), and `balance.decrease by 30`
            # took `by 30` the same way; both reached the evaluator as a compiler gap.
            if args is None or params or (isinstance(args, Tree) and args.data == 'service_param'):
                lead = args.children[0] if isinstance(args, Tree) and args.children else None
                said = (f" `{lead}` is not part of it: the amount follows the verb directly"
                        if isinstance(lead, Token) and str(lead) in ('by', 'to', 'of') else
                        " The amount goes on the same line, straight after the verb")
                raise MohioCompileError(
                    f"Line {line}: `{spelled}` needs the amount to {dotted.parts[-1]} by.{said}, "
                    f"for example:\n    {spelled} 30", line=line, code='adjust_without_amount')
            amount = _adjust_amount_text(args)
            if len(dotted.parts) > 2:
                owner, fname = '.'.join(dotted.parts[:-2]), dotted.parts[-2]
                raise MohioCompileError(
                    f"Line {line}: `{spelled} {amount}` would change the field `{fname}` of `{owner}` in "
                    f"memory, and Mohio has no form that changes a field of a record in place.\n"
                    f"To change the stored value, change it in the database:\n"
                    f"    update db.<table>\n        match id to {owner}.id\n"
                    f"        {fname}.{dotted.parts[-1]} {amount}\n    update: done\n"
                    f"Or give the number its own name and change that:  {fname} {owner}.{fname}",
                    line=line, code='adjust_record_field')
            name = dotted.parts[0]
            op = '-' if dotted.parts[-1] == 'decrease' else '+'
            return Assignment(name=name, value=MathExpr(left=DottedName(parts=[name], line=line), op=op,
                                                        right=args, line=line), line=line)
        return ServiceCallStmt(service=service, method=method,
                               args=args, params=params)

    def dotted_name_with_dot(self, children):
        # MIO_SERVICE_ROOT as well as NAME: the service roots are reserved words now, so the head
        # of `miosearch.index` is NOT a NAME token. Filtering on NAME alone silently DROPPED the
        # head and produced parts=['index'] -- the service name vanished, and the not-built check
        # never saw a service to complain about. Same allowlist-drops-what-it-does-not-recognize
        # bug as everywhere else.
        toks = [c for c in children if isinstance(c, Token) and c.type in ('NAME', 'MIO_SERVICE_ROOT')]
        dn = DottedName(parts=[str(c) for c in toks])
        # The line, for a refusal that names it (`balance.decrease`). Kept off the dataclass fields, so two
        # DottedNames still compare by their parts alone.
        dn._src_line = _line(toks[0]) if toks else 0
        return dn

    def inline_action(self, children):
        return children[0] if children else None

    # -- ASSIGNMENT --------------------------------------------

    def assignment(self, children):
        # `set` is RETIRED. It used to be accepted as noise and SILENTLY DISCARDED -- exactly
        # how a dead keyword survives in the docs and comes back as canon. It still parses so
        # that this message can be raised instead of a bare parser error.
        _set = next((c for c in children
                     if isinstance(c, Token) and c.type == 'SET'), None)
        if _set is not None:
            _nm = next((str(c) for c in children
                        if isinstance(c, Token) and c.type == 'NAME'), 'x')
            raise MohioCompileError(
                f"`set` is retired. Write the declaration directly: `{_nm} <value>` "
                f"(the `=` is optional sugar). Use `hold {_nm} <value>` to freeze it until "
                f"released, or `lock {_nm} <value>` for a permanent constant.")

        # SET? NAME (AS type_name)? =? value_expr
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_token) if name_token else ""
        # A bare `call X` / `run X` (no closer, no `with`) has no valid call/run rule,
        # so Earley falls back to parsing it as an assignment named `call`/`run`. That
        # is never what the author meant -- fail loud instead of silently creating a
        # variable. (`call`/`run` are reserved invocation keywords.)
        if name in ('call', 'run'):
            value = next((c for c in children
                          if not isinstance(c, Token) and not _is_tree(c, 'type_name')), None)
            target = None
            if value is not None:
                target = (getattr(value, 'name', None)
                          or ('.'.join(str(p) for p in getattr(value, 'parts', []))
                              if getattr(value, 'parts', None) else None))
            target = target or "<task>"
            raise MohioCompileError(
                f"'{name} {target}' is not a valid task invocation.\n"
                f"Use the block form:  call {target}   (then on its own line)  call: done\n"
                f"Or with arguments:  call {target} with <value>",
                line=_line(name_token))
        # Block-opener / connection keywords that mis-parse into an assignment name
        # mean an incomplete statement (no closer, or the wrong form). Earley falls
        # back to an assignment, which would silently create a junk variable (e.g.
        # `find xs in db.nums then show it.count` reads `find` as a variable and
        # `it.count` ends up counting the letters in "nums"). Fail loud at transform
        # time so `mio check` catches it, with the correct form. Only keywords whose
        # VALID form is a proper block are listed -- save/upsert/remove have valid
        # one-line forms that legitimately parse as assignments, so they are excluded.
        _RESERVED_OPENERS = {
            'connect': "`connect` opens a connection and is not a variable name.\n"
                       "Use:  connect db as postgres from env.DATABASE_URL\n"
                       "The engine is sqlite, postgres, mysql, mongodb or oracle, and the source "
                       "is always env.X or secret.X, never a literal string.\n"
                       "AI needs no connection (`ai.*` is always available), so "
                       "`connect ai` is never valid -- remove it.",
            'verify':  "`verify` is a keyword, not a variable name.\n"
                       "`verify token` needs a source:  verify token from "
                       "request.header \"Authorization\"\n"
                       "A bare `verify token` verifies nothing and must not pass silently.",
            'find':    "`find` opens a query block and must close with `find: done`.\n"
                       "    find xs in db.nums\n    find: done\n"
                       "then use xs (e.g. xs.count) or chain it:  ... then show it.count",
            'retrieve':"`retrieve` opens a query block and must close with `retrieve: done`.\n"
                       "    retrieve row from db.table\n        match id to 1\n    retrieve: done",
            'update':  "`update` opens a write block and must close with `update: done`.\n"
                       "    update db.table\n        match id to 1\n        field value\n    update: done",
            'grab':    "`grab` opens a quick-read block and must close with `grab: done`.\n"
                       "    grab cfg from db.config\n        match key to \"theme\"\n    grab: done",
            'as':      "Naming goes on the ACTION, never on a closer. "
                       "`<block>: done as NAME` is retired. "
                       "Use `check score as grade`, `retrieve rows from db.t`, "
                       "`find rows in db.t`. A nested `sql` block takes no alias -- the "
                       "enclosing query verb names the result.",
            'task':    "`task` opens a named block and must close with `task: done`.\n"
                       "    task total\n        a as int\n        returns int\n\n"
                       "        give back a\n    task: done",
            'uppercase': "`uppercase` is an adjective and follows the noun, it never leads.\n"
                         "Write it after the value: `name uppercase` (e.g. `show name "
                         "uppercase`, `hold display name uppercase`).",
            'miopublish': "`miopublish` is not a keyword on its own. The guaranteed-delivery "
                          "form is `miopublish.guaranteed \"message\" / to CHANNEL / miopublish: "
                          "done` (a not-built service that fails loud), not a bare `miopublish`.",
            'lowercase': "`lowercase` is an adjective and follows the noun, it never leads.\n"
                         "Write it after the value: `name lowercase` (e.g. `show name "
                         "lowercase`, `hold key name lowercase`).",
        }
        if name == 'default':
            # `connect db as sqlite from env.X default 5`: the connect's default is an address in
            # double quotes, so an unquoted one fell out of the connect and became a variable
            # named `default`, and the connect had no fallback at all (found 2026-10-11).
            _ln = _line(name_token)
            _src = self._source_lines[_ln - 1] if 0 < _ln <= len(self._source_lines) else ''
            import re as _re
            _cm = _re.match(r'(\s*connect\b.*?\bdefault\s+)(\S.*?)\s*$', _src)
            if _cm:
                raise MohioCompileError(
                    f"The connect's `default` is the address to use when the variable is not "
                    f"set, and an address is text, so it is written in double quotes. Unquoted, "
                    f"it is not read as part of the connect, and the connect has no fallback.\n"
                    f"    Write it as text:\n"
                    f"        {_cm.group(1).strip()} \"{_cm.group(2).strip(chr(34))}\"",
                    line=_ln)
        if name == 'as':
            # `x 5 as date` at the top level: `x 5`, then `as date` read as a statement of its
            # own. A type after a value, not a closer alias (RULED by Ron 2026-10-11).
            from mohio_ast import type_after_value_message
            _tav = type_after_value_message(self._source_lines, _line(name_token))
            if _tav:
                raise MohioCompileError(_tav, line=_line(name_token))
        if name in _RESERVED_OPENERS:
            # IS THE BLOCK ACTUALLY CLOSED? If it is, telling the author to close it is false,
            # and pointing at the opener sends them to the one line that was written correctly.
            # See _block_is_actually_closed for the root: a body line that cannot be read takes
            # the whole block down with it, because a statement here does not end at the line
            # break, and the failure then surfaces at the opener.
            _body = self._block_is_actually_closed(name, _line(name_token))
            if _body:
                # `and` BETWEEN MATCH PAIRS is the commonest line that takes a block down, and the
                # generic message below cannot say so. Name it on its own line, with the comma.
                import re as _re
                for _n, _t in _body:
                    _m = _re.match(r'^\s*(match(?:\.\w+)?)\s+(.+?)\s+and\s+(\S+\s+to\s+.+)$', _t)
                    if _m and _re.search(r'\bto\b', _m.group(2)):
                        raise MohioCompileError(
                            f"Line {_n}: `{_t.strip()}` joins two match pairs with `and`. Match "
                            f"pairs are separated by a comma:\n"
                            f"    {_m.group(1)} {_m.group(2)}, {_m.group(3)}\n"
                            f"or written one to a line:\n"
                            f"    {_m.group(1)} {_m.group(2)}\n"
                            f"    {_m.group(1)} {_m.group(3)}",
                            line=_n)
                _first, _last = _body[0][0], _body[-1][0]
                _where = (f"line {_first}" if _first == _last
                          else f"lines {_first} to {_last}")
                _shown = "\n".join(f"    {n} |  {t}" for n, t in _body[:6])
                raise MohioCompileError(
                    f"The `{name}` block on line {_line(name_token)} IS closed, so the block "
                    f"itself is fine. One of the lines inside it could not be read.\n"
                    f"A Mohio statement does not end at the line break, so a line that cannot "
                    f"be read takes the rest of the block with it, and the error surfaces here "
                    f"on the opener rather than where the mistake is.\n"
                    f"Look at {_where}:\n{_shown}",
                    line=_first)
            raise MohioCompileError(_RESERVED_OPENERS[name], line=_line(name_token))
        # AN ACCESS MODIFIER IS THE ONE FOREIGN-KEYWORD GROUP THAT STAYS A HARD ERROR, and it
        # is ruled that way rather than measured: public/private/protected/static/final/abstract
        # are reserved-adjacent. `private:` and `public:` are already Mohio, as journey path
        # declarations, so a bare `private "x"` is ambiguous with a construct the language owns,
        # and ambiguity with our own vocabulary is not the same risk as a foreign habit.
        #
        # EVERY OTHER FOREIGN KEYWORD IS A WARNING, not an error, per A4 (3dddeb3f). A4's
        # reasoning holds: those words CAN be legitimate variable names, so refusing one breaks a
        # program that was allowed to run, and a warning does not. The warning and its redirect
        # live in mohio_transformer.py beside A4's own tiers -- one place, not two.
        from mohio_transformer import FOREIGN_REFUSED as _FMOD, MOHIO_VISIBILITY as _VIS
        if name in _FMOD:
            # THE HEADLINE MUST NOT CONTRADICT THE BODY. `private` and `public` ARE Mohio
            # words -- journey-path visibility -- so leading with "not a Mohio word" and
            # then explaining the Mohio form underneath tells the reader two opposite
            # things about one line. What is true of them is narrower: they are not
            # variable-assignment targets.
            _head = (f"`{name}` is a Mohio word, but not one a value can be assigned to."
                     if name in _VIS else
                     f"`{name}` is not a Mohio word, and it cannot be a variable name "
                     f"either.")
            raise MohioCompileError(f"{_head}\n{_FMOD[name]}", line=_line(name_token))
        if name == 'validate':
            # `validate email` / `validate required` / `validate min 8` (inline built-in
            # validators) have no grammar rule yet, so they fall here as an assignment
            # named `validate` and would SILENTLY pass invalid input. Fail loud until
            # the inline validators are wired. (The working forms are
            # `validate using <ruleset>` and `validate against <expr>`.)
            value = next((c for c in children
                          if not isinstance(c, Token) and not _is_tree(c, 'type_name')), None)
            target = None
            if value is not None:
                target = (getattr(value, 'name', None)
                          or ('.'.join(str(p) for p in getattr(value, 'parts', []))
                              if getattr(value, 'parts', None) else None))
            target = target or "<rule>"
            raise MohioCompileError(
                f"Inline validator 'validate {target}' is not yet wired (it would "
                f"silently pass invalid input). Use 'validate using <ruleset>' or "
                f"'validate against <expr>' for now.",
                line=_line(name_token))
        type_node = _first_tree(children, 'type_name')
        type_name = _token_str(type_node) if type_node else None
        value_exprs = [c for c in children
                       if not isinstance(c, Token) and not _is_tree(c, 'type_name')]
        has_default = any(isinstance(c, Token) and c.type == 'DEFAULT' for c in children)
        value   = value_exprs[0] if value_exprs else None
        default = value_exprs[1] if (has_default and len(value_exprs) > 1) else None
        # THE QUOTED RENAME TAIL: `total (price + tax) as "grand_total"`. A STRING here is a
        # NAME, never a value -- the only other STRING an assignment can carry is the value
        # itself, and that has already been taken as a `value_expr`, so a bare STRING token
        # sitting loose in the children is the tail and nothing else.
        _rename_tok = next((c for c in children
                            if isinstance(c, Token) and c.type == 'STRING'), None)
        _refuse_verb_first_adjust(name, value, _line(name_token), None)
        node = Assignment(
            name=name,
            type_name=type_name,
            value=value,
            default=default,
            line=_line(name_token),
        )
        if _rename_tok is not None:
            node.rename_to = _mohio_decode_string(str(_rename_tok))
        return node

    def rename_existing(self, children):
        """`n as "grand_total"` -- rename an existing value.

        A rename takes a QUOTED name, and the quotes are what make the rule possible rather than
        what make it pretty. `n as int` and `n as grand_total` are the same shape to a
        newline-blind parser, so a bare-word rename would compete with the empty typed
        declaration and one of them would win on grounds unrelated to intent. A STRING and a
        TYPE_NAME are different terminals, so the two cannot overlap by construction. Confirmed
        by running, not assumed: `n as int` parses as `empty_typed_decl`, `n as "grand_total"` as
        this rule, and a bare `n as total` as neither.
        """
        from mohio_ast import Assignment
        name_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'NAME'), None)
        str_token = next((c for c in children
                          if isinstance(c, Token) and c.type == 'STRING'), None)
        node = Assignment(name=str(name_token) if name_token else "",
                          value=None, line=_line(name_token))
        node.rename_to = _mohio_decode_string(str(str_token)) if str_token else ""
        node.rename_only = True
        return node

    # -- CONDITIONS --------------------------------------------

    # ── conditions that reached the AST as raw Trees ──────────────────────────────────
    # Each of these had a grammar alias and NO transformer method, so a raw Tree reached the
    # interpreter, which fell back to evaluating the first child. Every one of them reduced to
    # "is the left operand truthy", which meant the guard fired regardless of the condition.
    # `is.not` is the documented spelling, so the wrong one was the one people were told to use.
    def cond_is_not(self, children):
        """`x is.not y` -- the dotted spelling of `x is not y`. Same primitive, one meaning."""
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='is not',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def cond_is_empty(self, children):
        """`x is.empty` -- true when x is None, "", or an empty collection.

        Distinct from `cond_empty`, which belongs to the client-side condition family and
        returns a tuple. Both grammar rules used to alias the same name, so the condition path
        received a tuple it could not read and fell through to truthiness -- a non-empty tuple
        is truthy, so `is.empty` was true for everything.
        """
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='is.empty', right=None)

    def cond_not_empty(self, children):
        """`not.empty x` -- true when x is NOT None/""/empty collection.

        Not the same as truthy: 0 is not empty, and the old fallback called it empty.
        """
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='not.empty', right=None)

    def cond_not_found(self, children):
        """`member not.found` -- the lookup that bound `member` came back with nothing: the same
        test as `member is.empty`, named for the question a lookup answers. The `NOT_FOUND` word was
        a terminal no rule used, so `when not.found` parsed as a variable named `not` and failed at
        run (T1-SPLIT-OPERATOR-FAMILIES)."""
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='is.empty', right=None)   # not.found: nothing came back

    def cond_is(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        left = non_tokens[0] if non_tokens else None
        right = non_tokens[1] if len(non_tokens) > 1 else None
        negated = any(isinstance(c, Token) and c.type == 'NOT'
                      for c in children)
        op = 'is not' if negated else 'is'
        return Condition(left=left, op=op, right=right)

    def cond_cmp(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        op_token = next((c for c in children
                         if isinstance(c, Token) and c.type == 'CMP_OP'), None)
        left = non_tokens[0] if non_tokens else None
        right = non_tokens[1] if len(non_tokens) > 1 else None
        return Condition(left=left, op=str(op_token) if op_token else "==",
                         right=right)

    def cond_above(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='above',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def cond_below(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='below',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def cond_is_morethan(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='above',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def cond_is_lessthan(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='below',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def cond_is_even(self, children):
        # `n is even` -- a unary parity predicate; no right operand.
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='even', right=None)

    def cond_is_odd(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='odd', right=None)

    def cond_is_above(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='above',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def cond_is_below(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return Condition(left=non_tokens[0] if non_tokens else None,
                         op='below',
                         right=non_tokens[1] if len(non_tokens) > 1 else None)

    def cond_dot_state(self, children):
        value = next((c for c in children if not isinstance(c, Token)), None)
        state_token = next((c for c in children
                            if isinstance(c, Token) and c.type == 'DOT_STATE'), None)
        if state_token:
            parts = str(state_token).split('.', 1)
            prefix = parts[0]
            state = parts[1] if len(parts) > 1 else ""
        else:
            prefix = state = ""
        return DotStateCheck(value=value, prefix=prefix, state=state)

    def cond_not(self, children):
        cond = next((c for c in children if not isinstance(c, Token)), None)
        return NotCondition(condition=cond)

    def cond_and(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return AndCondition(
            left=non_tokens[0] if non_tokens else None,
            right=non_tokens[1] if len(non_tokens) > 1 else None,
        )

    def cond_or(self, children):
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return OrCondition(
            left=non_tokens[0] if non_tokens else None,
            right=non_tokens[1] if len(non_tokens) > 1 else None,
        )

    def cond_bool(self, children):
        # A bare value_expr used as a truthiness condition, e.g. `unless door_open`.
        # Returned as the raw expression; _eval_condition evaluates it for truthiness.
        return children[0] if children else None

    # -- VALUE EXPRESSIONS -------------------------------------

    def value_expr(self, children):
        child = children[0] if children else None
        # Lark inlines single-terminal rules -- namespace ref tokens arrive raw
        if isinstance(child, Token):
            t = child.type
            v = str(child)
            if t == 'ENV_REF':
                return EnvRef(key=v.replace('env.', ''), line=_line(child))
            if t == 'SECRET_REF':
                return SecretRef(key=v.replace('secret.', ''), line=_line(child))
            if t == 'DB_REF':
                return DbRef(table=v.replace('db.', ''), line=_line(child))
            if t == 'SH_REF':
                return ShRef(shape_name=v.replace('sh.', ''), line=_line(child))
            if t in ('TRUE', 'FALSE', 'BOOL'):
                return Literal(value=(v == 'true'), literal_type='bool', line=_line(child))
            if t in ('NULL_KW', 'NONE_KW'):
                return Literal(value=None, literal_type='null', line=_line(child))
            if t == 'NUMBER':
                _v, _lt = _number_or_code(v)
                return Literal(value=_v, literal_type=_lt, line=_line(child))
            if t == 'STRING':
                return Literal(value=_mohio_decode_string(v), literal_type='string', line=_line(child))
            if t == 'TEMPLATE_STR':
                return TemplateString(template=v, line=_line(child))
            if t == 'NOW_CALL':
                return TimeExpr(base='now()', line=_line(child))
            if t in ('TODAY', 'YESTERDAY', 'LAST_WEEK', 'LAST_MONTH',
                     'LAST_QUARTER', 'LAST_YEAR', 'THIS_WEEK', 'THIS_MONTH',
                     'THIS_QUARTER', 'THIS_YEAR'):
                return TimeExpr(base=v, line=_line(child))
            # NAME or anything else -- wrap as dotted name. A bare DATE_LIT lands here too, ON PURPOSE (RULED
            # by Ron 2026-10-11): as a value a date is written as text, in double quotes, and a bare one is
            # refused with that teaching (_unknown_name_message); it is a date only where a date is compared
            # (`is after 2020-01-15`) and in a timespan.
            return DottedName(parts=[v], line=_line(child))
        return child

    def paragraph_string(self, children):
        # PARA_MARK STRING -> string Literal (marker is a signal; stripped here).
        # The STRING may contain real newlines (authored multi-line / prompt).
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        if tok is None:
            return Literal(value="", literal_type='string')
        return Literal(value=_mohio_decode_string(str(tok)), literal_type='string')

    def literal(self, children):
        token = children[0]
        if not isinstance(token, Token):
            return token   # already-built node (e.g. paragraph_string -> Literal)
        if token.type in ('TRUE', 'FALSE'):
            return Literal(value=(token.type == 'TRUE'), literal_type='bool')
        if token.type in ('NULL_KW', 'NONE_KW'):
            return Literal(value=None, literal_type='null')
        if token.type == 'NUMBER':
            _v, _lt = _number_or_code(str(token))
            return Literal(value=_v, literal_type=_lt)
        if token.type == 'STRING':
            return Literal(value=_mohio_decode_string(str(token)), literal_type='string')
        return Literal(value=str(token), literal_type='unknown')

    # Design literals (v3.8), wired for mioimage and ai.generate. The grammar defines these
    # rules and the interpreter has evaluators (MohioValue(value, 'color'|'percent'|
    # 'dimension')), but no method built the node, so every #ff8800 / 50% / 12px silently
    # evaluated to None. Same shape as uuid(): both ends present, nobody connected them.
    def color_lit(self, children):
        token = children[0]
        return ColorLit(value=str(token), line=_line(token))

    def percent_lit(self, children):
        token = children[0]
        return PercentLit(value=str(token), line=_line(token))

    def dimension_lit(self, children):
        token = children[0]
        return DimensionLit(value=str(token), line=_line(token))

    def dotted_name(self, children):
        # Handle pre-tokenized USERVAR_DOTTED tokens
        for c in children:
            if isinstance(c, Token) and c.type == 'USERVAR_DOTTED':
                # Strip __USERVAR__ prefix and split on dots
                from mohio_pretokenizer import unmark_dotted
                left, rest = unmark_dotted(str(c))
                parts = [left] + rest
                return DottedName(parts=parts)
        # Standard dotted name -- NAME tokens (plus 'average', a reserved terminal still valid as a
        # dotted segment, e.g. score.average), and NUMBER for a numeric index segment
        # (colors.position.2). Dropping the NUMBER made `.position.N` on a plain list resolve to
        # None -- a silent no-op on basic list access.
        parts = [str(c) for c in children
                 if isinstance(c, Token) and c.type in ('NAME', 'AVERAGE', 'NUMBER')]
        # T1-ENV-SECRET-IN-EXPRESSION: inside an expression (`(env.SINK & "/hook")`) the grammar reads
        # `env.X` and `secret.X` as a plain dotted name, so they looked up a variable called `env` and
        # failed at run while the bare value form read the environment. One job for the words: the
        # environment and the secret store, wherever they are written.
        if len(parts) == 2 and parts[0] in ('env', 'secret'):
            return EnvRef(key=parts[1]) if parts[0] == 'env' else SecretRef(key=parts[1])
        return DottedName(parts=parts)

    def sh_ref(self, children):
        token = next((c for c in children
                      if isinstance(c, Token) and c.type == 'SH_REF'), None)
        name = str(token).replace('sh.', '') if token else ""
        return ShRef(shape_name=name)

    def env_ref(self, children):
        token = next((c for c in children
                      if isinstance(c, Token) and c.type == 'ENV_REF'), None)
        key = str(token).replace('env.', '') if token else ""
        return EnvRef(key=key)

    def secret_ref(self, children):
        token = next((c for c in children
                      if isinstance(c, Token) and c.type == 'SECRET_REF'), None)
        key = str(token).replace('secret.', '') if token else ""
        return SecretRef(key=key)

    def db_ref(self, children):
        token = next((c for c in children
                      if isinstance(c, Token) and c.type == 'DB_REF'), None)
        table = str(token).replace('db.', '') if token else ""
        return DbRef(table=table)

    def func_call(self, children):
        dotted = next((c for c in children if isinstance(c, DottedName)), None)
        arg_list = _first_tree(children, 'arg_list')
        args = list(arg_list.children) if arg_list else []
        return FuncCall(name=dotted, args=args)

    def math_expr(self, children):
        # children contains the content between ( ) -- find math_inner or math_binop
        for c in children:
            if isinstance(c, Tree):
                return _build_math(c)
            if isinstance(c, MathExpr):
                return c
        # Fallback -- single value
        non_tokens = [c for c in children if not isinstance(c, Token)]
        return non_tokens[0] if non_tokens else None

    def math_binop(self, children):
        # Handled by _build_math below
        return Tree('math_binop', children)

    def math_val(self, children):
        return children[0] if children else None

    def template_str(self, children):
        token = children[0]
        return TemplateString(template=str(token))

    def list_lit(self, children):
        # RETIRED: the [a, b, c] bracket list literal. Square brackets are reserved for field tags
        # ([phi], [pii]) and facets -- not values. Fail loud at mio check (before deploy) with the
        # canonical fix, rather than parsing a value-bracket into a list. class_tag / _FACETS use
        # their own rules and are untouched. create list / as list build the list node directly.
        items = [c for c in children if not isinstance(c, Token)]
        line = next((getattr(c, 'line', 0) for c in items if getattr(c, 'line', 0)), 0)
        raise MohioCompileError(
            "the [a, b, c] list literal is retired -- square brackets are for field tags "
            "([phi], [pii]) and facets, not values.\n"
            "  Inline:  colors as list \"red\", \"green\", \"blue\"\n"
            "  Block:   create list colors / \"red\" / \"green\" / create: done",
            line=line)

    def map_lit(self, children):
        entries = [c for c in children if _is_tree(c, 'map_entry')]
        pairs = []
        for entry in entries:
            tokens = [t for t in entry.children if isinstance(t, Token)]
            key_token = next((t for t in tokens if t.type == 'NAME'), None)
            key = str(key_token) if key_token else ""
            value = next((c for c in entry.children if not isinstance(c, Token)), None)
            pairs.append((key, value))
        return MapLiteral(entries=pairs)

    def map_entry(self, children):
        return Tree('map_entry', children)

    # -- TIME --------------------------------------------------

    # Every token `time_expr` admits, named explicitly. The grammar rule is:
    #
    #   time_expr: NOW_CALL (("-"|"+") duration_expr)?  |  UUID_CALL
    #            | TODAY | YESTERDAY
    #            | LAST_WEEK | LAST_MONTH | LAST_QUARTER | LAST_YEAR
    #            | THIS_WEEK | THIS_MONTH | THIS_QUARTER | THIS_YEAR
    #            | SINCE time_anchor
    #
    # This list must name every one of them. If it does not, the missing token falls into
    # the fallthrough and becomes SOMETHING ELSE without any error -- which is exactly how
    # uuid() came to return a timestamp.
    _TIME_WORDS = ('TODAY', 'YESTERDAY',
                   'LAST_WEEK', 'LAST_MONTH', 'LAST_QUARTER', 'LAST_YEAR',
                   'THIS_WEEK', 'THIS_MONTH', 'THIS_QUARTER', 'THIS_YEAR')

    def time_expr(self, children):
        # `time_expr` admits BOTH now() and uuid(). This method used to name only NOW_CALL
        # and let everything else fall through to `TimeExpr(base=str(token))` -- so uuid()
        # became a TIME expression and the interpreter evaluated it as the current clock:
        #
        #     hold u uuid()   ->   u = "2026-07-14T20:36:18.842854"
        #
        # It parsed. It checked clean. It ran. It silently returned the WRONG KIND OF VALUE.
        # A "uuid" that is really a timestamp is PREDICTABLE and COLLIDABLE, so anything
        # using it for a token, a reset link, or a key had a security bug and no warning.
        #
        # The bitter part: `UuidCall` exists and the interpreter has always had a correct
        # evaluator for it (`str(uuid.uuid4())`). Both ends of the feature were built.
        # Nothing ever connected them -- exactly like ai.decide's confidence threshold,
        # which sat at a hardcoded 0.85 for the same reason.
        #
        # So: name every token, and REFUSE anything unnamed rather than guessing.
        token = children[0] if children else None
        if isinstance(token, Token):
            if token.type == 'UUID_CALL':
                return UuidCall(line=_line(token))
            # `since <anchor>`: the SINCE token leads, and time_anchor has already built a
            # SinceExpr sitting later in children. Return that built node rather than
            # choking on the leading SINCE token (which would hit the refuse-branch below).
            if token.type == 'SINCE':
                built = next((c for c in children if isinstance(c, SinceExpr)), None)
                if built is not None:
                    return built
                raise MohioCompileError(
                    "`since` with no anchor.", line=_line(token))
            # now() (producing) or bare now (representing) with an optional offset -- both name the
            # current moment, so they build the same node. The offset is the only thing carried.
            if token.type in ('NOW_CALL', 'NOW_WORD'):
                dur = next((c for c in children if isinstance(c, DurationExpr)), None)
                op_token = next((c for c in children
                                 if isinstance(c, Token)
                                 and str(c) in ('+', '-')), None)
                op = str(op_token) if op_token else None
                # THE SIGN IS READ FROM THE SOURCE. The grammar writes it as an anonymous "-"/"+",
                # and the parser drops anonymous tokens, so `op_token` was never found, the node
                # carried an offset with no direction, and the evaluator applied none: `x (now - 2
                # days)` and `(now + 3 days)` were both the current moment, silently (measured
                # 2026-10-07 while fixing HC-012; present before tonight). The sign is the first
                # thing after the `now` token on its line.
                if dur is not None and op is None:
                    _lines = getattr(self, '_source_lines', None) or []
                    # From the token's START plus its length: a tree loaded from the parse cache
                    # keeps a token's line and column but not its end position.
                    _ln = getattr(token, 'line', None)
                    _start = getattr(token, 'column', None)
                    _col = (_start + len(str(token))) if _start else None
                    _rest = (_lines[_ln - 1][_col - 1:] if _ln and _col and _ln <= len(_lines)
                             else '').lstrip()
                    if _rest[:1] in ('+', '-'):
                        op = _rest[:1]
                    else:
                        raise MohioCompileError(
                            f"Line {_line(token)}: this time offset has no direction the compiler "
                            f"could read. Write it as `now - 2 days` or `now + 2 days`.",
                            line=_line(token))
                return TimeExpr(base='now()', offset_op=op, offset=dur)
            if token.type in self._TIME_WORDS:
                return TimeExpr(base=str(token))
            # UNREACHABLE by any program: the grammar routes only known time tokens into a time
            # expression -- an unknown one (`now - 2 fortnights`) fails at PARSE before reaching here,
            # verified by running. Reaching here means a time token was added to the grammar without
            # being handled: a compiler bug, never an author's error. It fails loud as an internal
            # assertion rather than telling an author to edit an internal set (`_TIME_WORDS`) they have
            # never heard of. The original silent fall-through is what made uuid() return the current
            # time, so the guard stays -- only its audience changes from the author to the compiler
            # developer. (Batch 19 item 2.)
            raise AssertionError(
                f"internal: token {token!r} reached the time-expression builder but is neither a "
                f"known time word nor an offset form. The grammar routes only handled time tokens "
                f"here, so this is a compiler bug: add it to MohioTransformer._TIME_WORDS or give it "
                f"its own AST node.")
        # `since <anchor>` arrives already built by time_anchor.
        if children and not isinstance(children[0], Token):
            return children[0]
        raise MohioCompileError(
            "Empty time expression -- time_expr was reached with nothing to evaluate.")

    def time_anchor(self, children):
        token = children[0] if children else None
        dur = next((c for c in children if isinstance(c, DurationExpr)), None)
        return SinceExpr(anchor=str(token) if token else "")

    def datetime_expr(self, children):
        date_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'DATE_LIT'), None)
        time_token = next((c for c in children
                           if isinstance(c, Token) and c.type == 'TIME_LIT'), None)
        tz_token = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        if isinstance(children[0], TimeExpr):
            return children[0]
        return DatetimeExpr(
            date=str(date_token) if date_token else "",
            time=str(time_token) if time_token else None,
            timezone=str(tz_token) if tz_token else None,
        )

    def sign_block(self, children):
        """sign upload url for KEY / expires in N minutes / named NAME / on.failure

        THE NODE ALREADY EXISTED AND NOTHING BUILT IT. `SignBlock` carries sign_type,
        for_target, expires, named and handlers, the grammar rule has matched this shape for
        the life of the build, and there was no method here to turn one into the other. So a
        program that wrote it checked CLEAN, with a warning, and then died on the first real
        run with "No executor for 'sign_block'" -- the checks-clean-then-dies-live shape,
        which is worse than an outright refusal because the check is where a coder looks.

        The `upload` distinction is read from the tokens rather than assumed: `sign url for`
        signs a READ and `sign upload url for` signs a WRITE, and handing back a download URL
        to something that meant to upload would be a silent wrong answer about permission.
        """
        from mohio_ast import SignBlock
        # BY TOKEN TYPE. The first version compared the token's TEXT, which could never
        # match: `_UPLOAD` was filtered out of the tree by its leading underscore, so the
        # word never arrived and every `sign upload url for` was silently read as the
        # download form. A signature for the wrong method is the visible symptom; the real
        # fault is a program asking to write and being handed permission to read.
        has_upload = any(isinstance(c, Token) and c.type == 'UPLOAD' for c in children)
        target = next((c for c in children
                       if not isinstance(c, Token)
                       and not _is_tree(c, 'closer')
                       and not isinstance(c, (DurationExpr, OnFailure))
                       and not _is_tree(c, 'sign_body')), None)
        expires = None
        named = None
        named_word = False
        handlers = []
        # `sign url for target as link`: the NAME directly in the block's own children is the `as`
        # capture; a NAME inside a sign_body is the retired `named link`, refused at check.
        for child in children:
            if isinstance(child, Token) and child.type == 'NAME':
                named = str(child)
        for child in children:
            for node in ([child] + list(getattr(child, 'children', []) or [])
                         if _is_tree(child, 'sign_body') else [child]):
                if isinstance(node, DurationExpr):
                    expires = node
                elif isinstance(node, OnFailure):
                    handlers.append(node)
                elif (isinstance(node, Token) and node.type == 'NAME'
                      and _is_tree(child, 'sign_body')):
                    named = named or str(node)
                    named_word = True
        return SignBlock(sign_type=("upload url" if has_upload else "url"),
                         for_target=target, expires=expires, named=named,
                         handlers=handlers, named_word=named_word,
                         line=_line(children[0]) if children else 0)

    def _token_block(self, children, cls, opener):
        node = cls(line=_line(children[0]) if children else 0)
        for c in children:
            if isinstance(c, Token) and c.type == 'NAME' and hasattr(node, 'as_name'):
                node.as_name = str(c)
            elif _is_tree(c, 'token_for'):
                node.subject = c.children[0] if c.children else None
            elif _is_tree(c, 'token_scope'):
                node.scope = c.children[0] if c.children else None
            elif _is_tree(c, 'token_expires'):
                node.expires = next((x for x in c.children if isinstance(x, DurationExpr)), None)
            elif _is_tree(c, 'token_one_time'):
                node.one_time = True
            elif _is_tree(c, 'token_named'):
                node.named = str(c.children[0]) if c.children else ''
            elif _is_tree(c, 'token_uses'):
                _n = next((str(x) for x in c.children if isinstance(x, Token)), '0')
                # A count that is not a whole number becomes 0, which check refuses by name rather
                # than truncating `up to 2.5 times` to 2.
                node.uses = int(_n) if _n.isdigit() else 0
            elif _is_tree(c, 'token_value'):
                node.token = next((x for x in c.children if not isinstance(x, Token)), None)
        self._validate_closer(opener, children, node.line)
        return node

    def token_create_block(self, children):
        from mohio_ast import TokenCreateBlock
        return self._token_block(children, TokenCreateBlock, 'mioauth.token.create')

    def token_revoke_block(self, children):
        from mohio_ast import TokenRevokeBlock
        return self._token_block(children, TokenRevokeBlock, 'mioauth.token.revoke')

    def copy_path(self, children):
        """A copy source or destination: a quoted string or a bare path or filename is the path
        as written; a name is a variable holding the path."""
        tok = children[0] if children else None
        if isinstance(tok, Token):
            if tok.type == 'STRING':
                return Literal(value=_mohio_decode_string(str(tok)), literal_type='string')
            if tok.type in ('PATH_LIT', 'REL_PATH', 'FILENAME'):
                return Literal(value=str(tok), literal_type='string')
            if tok.type == 'NAME':
                return DottedName(parts=[str(tok)], line=_line(tok))
        return tok

    def copy_body(self, children):
        return Tree('copy_body', children)

    def copy_block(self, children):
        """copy SOURCE to DEST / rename NAME / allow overwrite / copy: done (T1-COPY-THROUGH-ZONES).
        It was a raw tree with a stub executor; it now builds CopyBlock, run through the miofile
        file area and its zone rules."""
        from mohio_ast import CopyBlock
        first = next((c for c in children if isinstance(c, Token) and c.type == 'COPY'), None)
        paths = [c for c in children if not isinstance(c, Token) and not _is_tree(c, 'copy_body')
                 and not isinstance(c, Closer)]
        rename = None
        overwrite = False
        for c in children:
            if _is_tree(c, 'copy_body'):
                toks = [t for t in c.children if isinstance(t, Token)]
                if any(t.type == 'RENAME' for t in toks):
                    rename = next((x for x in c.children if not isinstance(x, Token)), None)
                elif any(t.type == 'OVERWRITE' for t in toks):
                    overwrite = True
        if any(isinstance(c, Closer) for c in children):
            self._validate_closer('copy', children, _line(first))
        return CopyBlock(source=paths[0] if paths else None,
                         destination=paths[1] if len(paths) > 1 else None,
                         rename=rename, allow_overwrite=overwrite, line=_line(first))

    def sign_body(self, children):
        return Tree('sign_body', children)

    def duration_expr(self, children):
        num = next((c for c in children
                    if isinstance(c, Token) and c.type == 'NUMBER'), None)
        unit_node = _first_tree(children, 'time_unit')
        unit = _token_str(unit_node) if unit_node else ""
        # A WORD BETWEEN THE COUNT AND THE UNIT (`30 business days`) IS DECLARED AND NOT BUILT
        # (T1-DURATION-QUALIFIER-DROPPED, 2026-10-22). The grammar takes it and every reader dropped the
        # word, so 30 business days was read as 30 days, a silent change of meaning in a retention, a
        # timespan, an expiry or a `keep for`. No reader implements one, so it refuses here, once, for all.
        qual = next((c for c in children if isinstance(c, Token) and c.type == 'NAME'), None)
        if qual is not None:
            raise MohioCompileError(
                f"Line {_line(qual) or _line(num) or '?'}: `{num} {qual} {unit}` puts a word between the "
                f"number and the unit. A length like `{qual} {unit}` is declared in the grammar but not "
                f"built in this release (T1-DURATION-QUALIFIER-DROPPED), so it would be read as plain "
                f"{unit}, which is not what it says.\n"
                f"Write the length in plain units, for example `{num} {unit}`.")
        return DurationExpr(
            count=_coerce_number(str(num)) if num else None,
            unit=unit,
        )

    def time_unit(self, children):
        return Tree('time_unit', children)

    def type_name(self, children):
        token = children[0]
        # `list text` / `list int`: the ELEMENT type rides on the tree's meta, so every reader that
        # takes the type as one word still reads `list`, and a shape field can still say what its
        # items are. Keeping only the first token dropped the element type without a word, so a
        # request binding had no way to know `tags as list int` holds numbers.
        if len(children) == 2 and str(getattr(token, 'type', '')) == 'LIST_KW':
            from lark.tree import Meta as _Meta
            _m = _Meta()
            _m.element_type = str(children[1])
            return Tree('type_name', [token], _m)
        return Tree('type_name', [token])

    def miomail_stmt(self, children):
        from mohio_ast import MiomailStmt

        # Determine action from first token
        first_tok = next((c for c in children if isinstance(c, Token)), None)
        tok_type = str(first_tok.type).lower() if first_tok else ""
        if "queue" in tok_type:
            action = "queue"
        elif "template" in tok_type:
            action = "template"
        else:
            action = "send"

        to_ = from_ = from_name = subject = body = template = reply_to = None
        template_name = ""
        attach = []
        cc = []
        bcc = []
        injects = []

        # Walk body nodes
        for child in children:
            if not _is_tree(child, "miomail_body"):
                continue
            body_toks = [c for c in child.children if isinstance(c, Token)]
            body_vals = [c for c in child.children if not isinstance(c, Token)]
            key = str(body_toks[0]).lower() if body_toks else ""
            val = body_vals[0] if body_vals else (body_toks[1] if len(body_toks) > 1 else None)

            if key == "inject":
                # `inject <source> into <slot>`: the source is the value, the slot is the name the
                # template's {{ }} reads it by. Two names always (Ron, 2026-09-25).
                injects.append((body_vals[0], str(body_toks[-1])))
                continue
            if key == "template" and isinstance(val, Token) and val.type == 'STRING':
                # This line used to parse and then be dropped: the mail went out with no subject
                # and an empty body, and nothing said why.
                _tn = _unquote(str(val))
                raise MohioCompileError(
                    f"`template \"{_tn}\"` names a template in quotes. A template is declared with "
                    f"`template {_tn}` and named the same way in a send, without quotes:\n"
                    f"    miomail.send\n        to member.email\n        template {_tn}\n"
                    f"        inject member into member\n    miomail.send: done",
                    line=_line(val) or 0, code="mail_template_quoted")
            if key == "template":
                template_name = str(val)
                continue

            if key == "to":          to_ = val
            elif key == "from":
                from_ = val
                # Check for "as Name" -- from "addr" as "Name"
                as_tok = next((str(t) for t in body_toks if str(t).lower() == "as"), None)
                if as_tok and len(body_vals) > 1:
                    from_name = body_vals[1]
            elif key == "subject":   subject = val
            elif key == "body":      body = val
            elif key == "template":  template = val
            elif key == "attach":    attach.append(val)
            elif key == "cc":        cc.append(val)
            elif key == "bcc":       bcc.append(val)
            elif key == "reply_to":  reply_to = val

        return self._wrap_for_purpose(MiomailStmt(
            action=action, to=to_, from_=from_, from_name=from_name,
            subject=subject, body=body, template=template,
            attach=attach, cc=cc, bcc=bcc, reply_to=reply_to,
            template_name=template_name, injects=injects,
            line=_line(next((c for c in children if isinstance(c, Token)), None)) or 0
        ), children)



    def string_op_expr(self, children):
        from mohio_ast import StringOpExpr
        tokens = [c for c in children if isinstance(c, Token)]
        non_tokens = [c for c in children if not isinstance(c, Token)]
        # Detect which op by first token type
        if not tokens:
            return StringOpExpr(operation='unknown', operand=None)
        op_tok = tokens[0]
        op_type = str(op_tok.type).lower()
        # A TEXT OPERATION STARTS NO LINE (T1-TEXT-OP-LINE-GLUE, found 2026-10-27). Line breaks are not
        # tokens in this grammar, so a line that begins with one of these words (`before`, `after`,
        # `by`, `uppercase`, `trim`, ...) was read as part of the line above: `x 3` then `before (x + 0)`
        # parsed as `x 3 before (x + 0)`, checked clean, and failed at run reading `x` before it was set.
        # The value a text operation works on is written on the same line as the operation.
        _src = children[0] if children and not isinstance(children[0], Token) else None
        _src_line = getattr(_src, 'line', 0) or 0
        if _src is not None and _src_line and (op_tok.line or 0) > _src_line:
            _word = str(op_tok).strip()
            _takes = op_type in ('str_after', 'str_before', 'str_left', 'str_right', 'by_kw')
            _shown = f"name {_word} \"x\"" if _takes else f"name {_word}"
            raise MohioCompileError(
                f"`{_word}` starts this line, and `{_word}` is a text operation, so it was read as part of "
                f"the value on line {_src_line} rather than as a line of its own. A text operation goes on "
                f"the line of the value it works on, and a new value takes a name first, for example "
                f"`result ({_shown})`.",
                line=op_tok.line or 0)
        # Slice operators: value_expr OP value/number
        if op_type in ('str_after', 'str_before', 'str_left', 'str_right'):
            # Structure: value_expr OP value_expr [STR_DEFAULT value_expr]
            # tokens: [OP_TOKEN, possibly STR_DEFAULT]
            # non_tokens: [source, delimiter/count, optional default_val]
            src  = non_tokens[0] if non_tokens else None
            arg  = non_tokens[1] if len(non_tokens) > 1 else (tokens[1] if len(tokens) > 1 else None)
            # Check for STR_DEFAULT -- present if token list has 'STR_DEFAULT' type
            has_default = any(str(t.type) == 'STR_DEFAULT' for t in tokens)
            default_val = non_tokens[2] if (has_default and len(non_tokens) > 2) else None
            op_name = op_type.replace('str_', '')  # after/before/left/right
            return StringOpExpr(operation=op_name, operand=src, arg=arg, default_val=default_val)
        # mask.all -- source-first: value_expr MASK_ALL "except" (LAST|FIRST) NUMBER
        if op_type == 'mask_all':
            direction = ''
            count = None
            for t in tokens:
                if t.type == 'LAST':
                    direction = 'last'
                elif t.type == 'FIRST':
                    direction = 'first'
                elif t.type == 'NUMBER':
                    # the grammar requires `last` or `first` before the number, so direction is set
                    count = _whole_number(t, 'mask.all except ' + direction,
                                          'card mask.all except last 4')
            operand = non_tokens[0] if non_tokens else None
            return StringOpExpr(operation='mask.all', operand=operand,
                                arg=count, direction=direction)
        # pad.left/right source-first: value_expr PAD_x TO NUMBER "with" fill
        if op_type in ('pad_left', 'pad_right'):
            operand = non_tokens[0] if non_tokens else None
            num_tok = next((t for t in tokens if t.type == 'NUMBER'), None)
            n = (_whole_number(num_tok, op_type.replace('_', '.') + ' to',
                               'code pad.left to 6 with "0"') if num_tok is not None else 0)
            fill_tok = next((t for t in tokens if t.type == 'STRING'), None)
            fill = _mohio_decode_string(str(fill_tok)) if fill_tok is not None else ' '
            return StringOpExpr(operation=op_type.replace('_', '.'), operand=operand,
                                arg=n, default_val=fill)
        # truncate.to source-first: value_expr TRUNCATE_TO NUMBER (words|characters|chars)?
        if op_type == 'truncate_to':
            operand = non_tokens[0] if non_tokens else None
            num_tok = next((t for t in tokens if t.type == 'NUMBER'), None)
            n = (_whole_number(num_tok, 'truncate.to', 'summary truncate.to 40')
                 if num_tok is not None else 35)
            unit = 'words' if any(t.type == 'WORDS_KW' for t in tokens) else 'characters'
            return StringOpExpr(operation='truncate.to', operand=operand,
                                arg=n, direction=unit)
        # Existing ops
        if op_type == 'by_kw':
            src = non_tokens[0] if non_tokens else None
            cnt = non_tokens[1] if len(non_tokens) > 1 else None
            return StringOpExpr(operation='by', operand=src, arg=cnt)
        op_name = {
            'truncate_to': 'truncate.to',
            'mask_all': 'mask.all',
            'trim_kw': 'trim',
            'uppercase_kw': 'uppercase',
            'lowercase_kw': 'lowercase',
            'trim_front': 'trim.front',
            'trim_back': 'trim.back',
            'remove_ws': 'remove.ws',
            'remove_special': 'remove.special',
            'remove_html': 'remove.html',
        }.get(op_type, op_type)
        operand = non_tokens[0] if non_tokens else None
        return StringOpExpr(operation=op_name, operand=operand)

    def concat_expr(self, children):
        from mohio_ast import ConcatExpr
        # Filter out CONCAT_OP tokens -- keep only the value terms
        terms = [c for c in children
                 if not (isinstance(c, Token) and c.type == 'CONCAT_OP')]
        return ConcatExpr(terms=terms)

    # -- miocookie transformer methods (v4.0) ---------------------------------
    def miocookie_set(self, children):
        from mohio_ast import MioCookieSet, Closer
        # Block-form options arrive as ('__ck__', key, value) markers from the aliased clause
        # methods below; fold them onto the node. Formerly the whole body was discarded, so
        # secure / http only / same site / expires / domain / path never reached the runtime.
        opts = {}
        rest = []
        for c in children:
            if isinstance(c, tuple) and len(c) == 3 and c[0] == '__ck__':
                opts[c[1]] = c[2]
            else:
                rest.append(c)
        str_toks = [t for t in rest if isinstance(t, Token) and t.type == 'STRING']
        name = str(str_toks[0]).strip('"').strip("'") if str_toks else None
        # Inline form value: the lone non-token, non-closer node (the block-form `value` clause
        # arrives as a marker, so it is not double-counted here).
        vals = [c for c in rest if not isinstance(c, Token) and not isinstance(c, Closer)]
        inline_value = vals[0] if vals else None
        return MioCookieSet(
            name=name, inline_value=inline_value,
            value=opts.get('value'),
            secure=opts.get('secure'),
            http_only=opts.get('http_only'),
            same_site=opts.get('same_site'),
            expires_seconds=opts.get('expires'),
            domain=opts.get('domain'),
            path=opts.get('path'),
        )

    # Block-form miocookie.set clauses. Each grammar alternative is aliased so it arrives here
    # distinctly (the keyword terminals are filtered, so without the alias `domain "x"` and
    # `path "x"` are indistinguishable). Each returns a ('__ck__', key, value) marker.
    def _ck_string(self, children):
        s = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        return str(s).strip('"').strip("'") if s is not None else None

    def cookie_value(self, children):
        return ('__ck__', 'value', next((c for c in children if not isinstance(c, Token)), None))
    def cookie_secure(self, children):
        return ('__ck__', 'secure', True)
    def cookie_http_only(self, children):
        return ('__ck__', 'http_only', True)
    def cookie_same_site(self, children):
        return ('__ck__', 'same_site', self._ck_string(children) or 'lax')
    def cookie_domain(self, children):
        return ('__ck__', 'domain', self._ck_string(children))
    def cookie_path(self, children):
        return ('__ck__', 'path', self._ck_string(children))
    def cookie_expires_never(self, children):
        return ('__ck__', 'expires', 60 * 60 * 24 * 400)   # ~13 months: long-lived persistent cookie
    def cookie_expires(self, children):
        num = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        unit_node = _first_tree(children, 'time_unit')
        unit = (_token_str(unit_node) if unit_node else 'seconds').strip().lower()
        mult = {'second': 1, 'seconds': 1, 'minute': 60, 'minutes': 60,
                'hour': 3600, 'hours': 3600, 'day': 86400, 'days': 86400,
                'week': 604800, 'weeks': 604800}.get(unit, 1)
        secs = int(float(str(num)) * mult) if num is not None else None
        return ('__ck__', 'expires', secs)

    def miocookie_get_body(self, children): return children

    def limits_block(self, children):
        from mohio_ast import LimitsBlock
        from lark import Token
        max_steps = 0; max_tokens = 0; cost_ceiling = 0.0; timeout = None
        max_calls = 0; max_requests = 0
        # ONE CEILING OF EACH KIND (the last-wins sweep, 2026-11-17): each line below assigns its
        # ceiling, so a second `max tokens` replaced the first without a word.
        _refuse_repeated_line("this `limits` block", [
            (str(c.data).replace('limits_', '').replace('_', ' '),
             next((t.line for t in c.children if isinstance(t, Token)), 0))
            for c in children if hasattr(c, 'data') and str(c.data).startswith('limits_')])
        for child in children:
            if not hasattr(child, 'data'): continue
            rule = str(child.data)
            nums = [c for c in child.children
                    if isinstance(c, Token) and c.type in ('NUMBER', 'INT', 'FLOAT')]
            if not nums: continue
            n = str(nums[0])
            # A count limit with a fraction was truncated by int(float()), so `max tokens 0.5`
            # became 0, which a limits block reads as no limit at all: a spend cap that removed
            # itself. Counts are whole numbers and refuse otherwise; the cost and the timeout
            # keep their fraction.
            if rule == 'limits_max_steps':
                max_steps = _whole_number(nums[0], 'max steps', 'max steps 5')
            elif rule == 'limits_max_tokens':
                max_tokens = _whole_number(nums[0], 'max tokens', 'max tokens 1500')
            elif rule == 'limits_max_calls':
                max_calls = _whole_number(nums[0], 'max calls', 'max calls 10')
            elif rule == 'limits_cost_ceiling':
                cost_ceiling = float(n)
            elif rule == 'limits_timeout':
                timeout = float(n)
            elif rule == 'limits_max_requests':
                max_requests = _whole_number(nums[0], 'max requests', 'max requests 100 per second')
        return LimitsBlock(max_steps=max_steps, max_tokens=max_tokens, max_calls=max_calls,
                           cost_ceiling=cost_ceiling, timeout=timeout,
                           max_requests_per_second=max_requests)

    # -- sql_block and run_block (Zork critical) -------------------------------
    def raw_sql_content(self, children): return children
    def raw_sql_line(self, children):    return children

    def ai_connect_block(self, children):
        from mohio_ast import AiConnectBlock
        from lark import Token
        names = []
        order_providers = []
        handlers = []
        declared = []                       # coder-declared providers (inline `as NAME` + standalone)
        _standalone_addr = None             # a standalone `address ..` line, paired to the block name
        _standalone_key = None              # a standalone `key ..` line, paired to the block name
        closer_node = next((c for c in children if isinstance(c, Closer)), None)

        def _decl_val(tok):
            """A declared address/key token -> (value, type). A STRING is a literal (quotes stripped);
            an env/secret ref keeps its `env.X`/`secret.X` form so the interpreter resolves it."""
            t = getattr(tok, 'type', '')
            if t == 'STRING':
                return str(tok).strip('"').strip("'"), 'string'
            if t == 'ENV_REF':
                return str(tok), 'env'
            if t == 'SECRET_REF':
                return str(tok), 'secret'
            return str(tok), 'string'

        def _extract_order(order_tree):
            provs = []
            for prov in order_tree.children:
                if _is_tree(prov, 'order_provider'):
                    ptoks = [str(t) for t in prov.children if isinstance(t, Token)]
                    pname = ptoks[0] if ptoks else ''
                    pmodel = ptoks[1].strip('"').strip("'") if len(ptoks) > 1 else None
                    provs.append({'provider': pname, 'model': pmodel})
            return provs

        for child in children:
            if _is_tree(child, 'ai_connect_names'):
                names += [str(t) for t in child.children
                          if isinstance(t, Token) and t.type == 'NAME']
            elif _is_tree(child, 'order_block'):
                order_providers.extend(_extract_order(child))
            elif _is_tree(child, 'aic_provider_decl'):
                toks = [t for t in child.children if isinstance(t, Token)]
                name_tok = next((t for t in toks if t.type == 'NAME'), None)
                vals = [t for t in toks if t.type != 'NAME']   # [address, key] in grammar order
                addr_v, addr_t = _decl_val(vals[0]) if vals else (None, None)
                key_v, key_t = _decl_val(vals[1]) if len(vals) > 1 else (None, None)
                declared.append({'name': str(name_tok) if name_tok else '',
                                 'address': addr_v, 'address_type': addr_t,
                                 'key': key_v, 'key_type': key_t})
            elif _is_tree(child, 'aic_address'):
                tok = next((t for t in child.children if isinstance(t, Token)), None)
                if tok is not None:
                    _standalone_addr = _decl_val(tok)
            elif _is_tree(child, 'aic_key'):
                tok = next((t for t in child.children if isinstance(t, Token)), None)
                if tok is not None:
                    _standalone_key = _decl_val(tok)
            elif _is_tree(child, 'ai_connect_body'):
                for sub in child.children:
                    if _is_tree(sub, 'order_block'):
                        order_providers.extend(_extract_order(sub))
                    elif not isinstance(sub, (Token, Closer)):
                        handlers.append(sub)
            elif _is_tree(child, 'ai_connect_subgroup'):
                for sub in child.children:
                    if _is_tree(sub, 'ai_connect_names'):
                        names += [str(t) for t in sub.children
                                  if isinstance(t, Token) and t.type == 'NAME']
                    elif _is_tree(sub, 'order_block'):
                        order_providers.extend(_extract_order(sub))
            elif not isinstance(child, (Token, Closer)):
                handlers.append(child)

        # The standalone form (`ai.connect groq / address .. / key ..`) declares the provider NAMED by
        # the block. One of address/key may be absent here; the check-time pairing rule refuses an
        # unpaired one. Captured whenever either line is present.
        if _standalone_addr is not None or _standalone_key is not None:
            declared.append({'name': names[0] if names else '',
                             'address': _standalone_addr[0] if _standalone_addr else None,
                             'address_type': _standalone_addr[1] if _standalone_addr else None,
                             'key': _standalone_key[0] if _standalone_key else None,
                             'key_type': _standalone_key[1] if _standalone_key else None})
        return AiConnectBlock(names=names, providers=order_providers, handlers=handlers,
                              declared=declared)



    # -- upsert / save or update (Zork critical) ------------------------------
    def save_or_update_block(self, children):
        _refuse_adjust_outside_update(children, 'save or update')   # names `upsert` when written so
        from mohio_ast import SaveOrUpdateBlock, FieldValue
        from lark import Token
        source      = None
        matches     = []   # list of MatchClause; multiple are AND-ed -> composite conflict target
        fields      = []
        handlers    = []

        from mohio_ast import DbRef, MatchClause
        for child in children:
            if isinstance(child, Token):
                continue
            if isinstance(child, Closer):
                continue
            if isinstance(child, FieldValue):
                fields.append(child)
                continue
            # match_clause returns a LIST of MatchClause for multiple comma-separated pairs.
            if isinstance(child, list) or type(child).__name__ in _MATCH_NODE_NAMES:
                matches.extend(_take_match([child], 'upsert'))
                continue

            # Handle already-transformed AST objects (Lark transforms bottom-up)
            cls_name = type(child).__name__

            if cls_name in ('DbRef', 'SourceRef', 'MioRef'):
                # DbRef has only .table -- prefix "db." to match interpreter expectation
                if hasattr(child, 'table') and child.table:
                    source = f"db.{child.table}"
                elif hasattr(child, 'name'):
                    source = child.name
                else:
                    source = str(child)

            elif cls_name == 'DottedName':
                # Through the real `mio run`/enforce path the pre-tokenizer rewrites
                # `db.saved_games` (db is a known connection name) into a DottedName, not a
                # DbRef -- the same shape `save`/`find` already accept. Without this branch the
                # source stayed None and the table resolved to the invented "unknown", so upsert
                # wrote to a table nobody named (silent on SQLite, ON CONFLICT failure on PG).
                source = '.'.join(str(p) for p in getattr(child, 'parts', []))

            elif cls_name == 'MatchClause':
                matches.append(child)

            elif cls_name in ('OnSuccessHandler', 'OnFailureHandler',
                              'ResultHandler', 'OnResolveHandler'):
                handlers.append(child)

            elif hasattr(child, 'data'):
                # Raw tree (wasn't transformed) -- handle by rule name
                rule = str(child.data)
                if rule == 'source_ref':
                    source = '.'.join(str(t) for t in child.children
                                      if isinstance(t, Token)) or str(child)
                elif rule == 'match_clause':
                    pairs = [c for c in child.children
                             if isinstance(c, tuple) and len(c) == 3 and c[0] == '__pair__']
                    if pairs:
                        for (_t, nm, vv) in pairs:
                            matches.append(MatchClause(field=nm, value=vv))
                    else:
                        toks = [t for t in child.children if isinstance(t, Token) and t.type == 'NAME']
                        vals = [c for c in child.children if not isinstance(c, Token)]
                        if toks:
                            matches.append(MatchClause(field=str(toks[0]),
                                                       value=vals[0] if vals else None))
                elif rule == 'save_field':
                    ftoks = [t for t in child.children if isinstance(t, Token) and t.type == 'NAME']
                    fvals = [c for c in child.children if not isinstance(c, Token)]
                    if ftoks and fvals:
                        fields.append(FieldValue(name=str(ftoks[0]), value=fvals[0]))
                elif rule == 'result_handlers':
                    for h in child.children:
                        if h and not isinstance(h, Token):
                            handlers.append(h)

        # Use the canonical MatchClause dataclass, not an ad-hoc local class. A local class
        # (`<locals>._Match`) is UNPICKLABLE ("Can't get local object ..."), which would make
        # any node carrying it uncacheable, and it is not the same type the rest of the compiler
        # produces for a match. The interpreter reads .field / .value, which MatchClause has.
        # One match -> a single MatchClause (single-column upsert, unchanged). Multiple -> the
        # list, carried through so upsert emits a composite ON CONFLICT. Formerly a multi-field
        # match silently dropped to None here (only a single MatchClause was kept).
        match_obj = matches[0] if len(matches) == 1 else (matches if matches else None)
        _verb = 'upsert' if any(isinstance(c, Token) and c.type == 'UPSERT' for c in children) \
            else 'save or update'
        self._refuse_repeated_field(fields, _verb)

        return SaveOrUpdateBlock(
            source   = source,
            match    = match_obj,
            fields   = fields,
            handlers = handlers,
        )

    # upsert is an alias for save or update
    def upsert_block(self, children):
        return self.save_or_update_block(children)

    def map_decl(self, children):
        from mohio_ast import MapDecl, MapAliasEntry
        # Detect action form: first non-keyword child is NOT a plain NAME token
        # Action form: MAP_KW Literal/AST-node NAME(through) NAME(alias)
        # Declaration form: MAP_KW NAME(map_name) map_alias_entry* closer
        first_non_kw = next((c for c in children
                             if not (isinstance(c, Token) and c.type == 'MAP_KW')), None)
        # Action form if first child after MAP_KW is NOT a NAME token
        # (it's a transformed value -- Literal, DottedName, etc.)
        # T1-MAP-EXTRACTION (2026-08-24): the map name tokenizes as MAP_NAME, not NAME. MAP_NAME
        # exists so `route` and `data` cannot be swallowed as a map's name -- without it,
        # `map / route / a.mho -> "/a"` SILENTLY MISPARSED, the legacy alias rule taking `route`
        # as the name and reading the arrow line as an alias entry. Both token types must be
        # accepted here: testing NAME alone sent every declaration-form map down the ACTION
        # branch, which returns source/through/alias and DISCARDS the entries and their
        # modifiers outright. The silent-no-op lint caught exactly that (`map modifier` and
        # `map ignore vs match` collapsed to identical ASTs), which is what the lint is for.
        _MAP_NAME_TOKENS = ('NAME', 'MAP_NAME')
        is_action = (first_non_kw is not None and
                     not (isinstance(first_non_kw, Token) and
                          first_non_kw.type in _MAP_NAME_TOKENS))
        if is_action:
            # Action form: map source through map_name as alias
            name_toks = [str(c) for c in children
                         if isinstance(c, Token) and c.type in _MAP_NAME_TOKENS]
            source = first_non_kw  # the value_expr tree
            through = name_toks[0] if name_toks else ""
            alias   = name_toks[1] if len(name_toks) > 1 else ""
            return MapDecl(source=source, through=through, alias=alias)
        else:
            # Declaration form: map name / entries / map: done
            name_tok = next((c for c in children
                             if isinstance(c, Token) and c.type in _MAP_NAME_TOKENS), None)
            name = str(name_tok) if name_tok else ""
            entries = [c for c in children if isinstance(c, MapAliasEntry)]
            return MapDecl(name=name, entries=entries)

    # ── `map` sections: route (mount / redirect) and data ────────────────────────────────
    # T1-MAP-EXTRACTION (2026-08-24). The FREE mapping construct. Everything here is explicit,
    # developer-written mapping; the intelligent middleware stays in paid `miomap`.

    def map_mount_entry(self, children):
        from mohio_ast import MapMount
        # `about.mho to "/about"`. The file may be bare (a DottedName after the pretokenizer) or
        # quoted when it holds a separator; the path is always a string, because `/` is exactly
        # where a bare token turns ambiguous.
        vals = [c for c in children if not (isinstance(c, Token) and c.type in ('TO',))]
        source = self._map_text(vals[0]) if vals else ""
        path = self._map_text(vals[-1]) if len(vals) > 1 else ""
        return MapMount(source=source, path=path)

    def map_redirect_entry(self, children):
        from mohio_ast import MapRedirect
        strs = [self._map_text(c) for c in children
                if isinstance(c, Token) and c.type == 'STRING']
        if len(strs) < 2:
            strs = [self._map_text(c) for c in children
                    if not (isinstance(c, Token) and c.type in ('TO',))][:2]
        kind = next((c for c in children if isinstance(c, tuple)
                     and len(c) == 3 and c[0] == '__redirect__'), None)
        if kind is None:
            # Unreachable in practice -- the grammar routes a typeless redirect to
            # `redirect_missing_type` below, which raises. Kept as a belt-and-braces refusal
            # rather than a silent default, because the default it would have to invent is the
            # dangerous one.
            raise MohioCompileError(_REDIRECT_NO_TYPE)
        return MapRedirect(source=strs[0] if strs else "", target=strs[1] if len(strs) > 1 else "",
                           kind=kind[1], status=kind[2])

    def redirect_missing_type(self, children):
        # A redirect MUST declare its type. No default, and this is a hard error rather than a
        # warning: a permanent (301) redirect is cached aggressively by browsers, sometimes
        # indefinitely, so a guessed type is a costly and hard-to-undo, user-facing mistake.
        # Mount has a safe default and gets one; a redirect type does not and does not.
        raise MohioCompileError(_REDIRECT_NO_TYPE)

    def redirect_permanent(self, children): return ('__redirect__', 'permanent', 301)
    def redirect_temporary(self, children): return ('__redirect__', 'temporary', 302)

    def redirect_numeric(self, children):
        raw = str(children[0]).strip()
        try:
            code = int(float(raw))
        except (TypeError, ValueError):
            code = 0
        if code == 301:
            return ('__redirect__', 'permanent', 301)
        if code == 302:
            return ('__redirect__', 'temporary', 302)
        raise MohioCompileError(
            f"`as {raw}` is not a redirect Mohio knows. The numeric forms are `as 301` "
            f"(permanent) and `as 302` (temporary), which are aliases for `as permanent` and "
            f"`as temporary`. Write the word where you can -- it reads as English and it is "
            f"harder to get wrong.")

    # ── `data`: a multi-stage PIPELINE ───────────────────────────────────────────────────
    # A chain of stages joined by per-hop arrows, not a list of pairs. Structure-aware only:
    # the qualifier declares the stage's kind and the path is carried as text, unresolved.

    @staticmethod
    def _stage_split(raw):
        """Split a stage reference into (qualifier, path), unmarking the pretokenizer first.

        The pretokenizer rewrites a dotted reference whose head is a known symbol into
        `__USERVAR__db.ledger.amount`. Found by RUNNING the pipeline: the marker rode into the
        stage, so the qualifier read `__USERVAR__db` instead of `db`, the driver's db-stage test
        missed, and the value was written to a context variable instead of the database -- with
        no error anywhere. Strip the marker here, once, where every stage kind passes through.

        WHEREVER IT SITS, not only at the front (HC-096). A segment after the qualifier that names
        a known symbol is marked too, so `db.sink.copied` arrived as `db.__USERVAR__sink.copied`:
        the qualifier read `db`, and the write went to a table called `__USERVAR__sink`.
        """
        text = str(raw).replace('__USERVAR__', '')
        head, _, rest = text.partition('.')
        return head, rest

    def stage_db(self, children):
        # A `db.` stage: the qualifier declares the kind, exactly as DB_REF already does
        # elsewhere in the grammar.
        head, rest = self._stage_split(children[0])
        return ('__stage_ref__', head, rest)

    def stage_path(self, children):
        head, rest = self._stage_split(children[0])
        return ('__stage_ref__', head, rest)

    # ── the flow/walk USABILITY layer (T1-FLOW-USABILITY, 2026-08-25) ────────────────────
    # Every form here reuses a word the language already has. `flow` and `walk` were the two
    # additions; a usability layer needing a third would be a design smell.

    def flow_one_chain_block(self, children):
        return self._flow_with_handlers(children, dotted=True)

    def flow_all_chains_block(self, children):
        return self._flow_with_handlers(children, dotted=False)

    def _flow_with_handlers(self, children, dotted):
        """`flow <map>[.chain]` with on.success / on.failure -- the STATUS primitive.

        Status is the existing two-stage outcome channel, not a new return form. A flow either
        moved its data or a hop broke, and both are outcomes every other verb block already
        knows how to report.
        """
        from mohio_ast import FlowStmt
        raw = next((str(c) for c in children
                    if isinstance(c, Token) and c.type in ('MAP_STAGE_PATH', 'NAME')), "")
        head, rest = (raw.partition('.')[0], raw.partition('.')[2]) if dotted else (raw, "")
        handlers = []
        for c in children:
            if _is_tree(c, 'result_handlers'):
                handlers.extend(h for h in c.children
                                if isinstance(h, (OnFailure, OnSuccess, OnError, OtherwiseClause)))
            elif isinstance(c, (OnFailure, OnSuccess, OnError, OtherwiseClause)):
                handlers.append(c)
        return FlowStmt(map_name=head, chain=rest, handlers=handlers)

    def check_flow_one(self, children):
        return self._check_flow(children, dotted=True)

    def check_flow_all(self, children):
        return self._check_flow(children, dotted=False)

    def _check_flow(self, children, dotted):
        """`check flow <map>[.chain] [as NAME]` -- run it, report what landed at the END."""
        from mohio_ast import CheckFlowStmt
        toks = [c for c in children if isinstance(c, Token)
                and c.type in ('MAP_STAGE_PATH', 'NAME')]
        raw = str(toks[0]) if toks else ""
        alias = str(toks[1]) if len(toks) > 1 else ""
        head, rest = (raw.partition('.')[0], raw.partition('.')[2]) if dotted else (raw, "")
        return CheckFlowStmt(map_name=head, chain=rest, alias=alias)

    def grab_stage_end(self, children):
        """`grab first stage` / `grab last stage` -- the two SEMANTIC ends of a chain."""
        from mohio_ast import GrabStageStmt
        which = 'first' if any(isinstance(c, Token) and c.type == 'FIRST' for c in children) \
            else 'last'
        toks = [c for c in children if isinstance(c, Token)
                and c.type in ('MAP_STAGE_PATH', 'NAME')]
        raw = str(toks[0]) if toks else ""
        alias = str(toks[1]) if len(toks) > 1 else ""
        head, _, rest = raw.partition('.')
        return GrabStageStmt(map_name=head, chain=rest, which=which, alias=alias)

    def grab_stage_at(self, children):
        """`grab stage at N` / `grab stage at "name"` -- direct access, convenience only."""
        from mohio_ast import GrabStageStmt
        num = next((c for c in children if isinstance(c, Token) and c.type == 'NUMBER'), None)
        sname = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        toks = [c for c in children if isinstance(c, Token)
                and c.type in ('MAP_STAGE_PATH', 'NAME')]
        raw = str(toks[0]) if toks else ""
        alias = str(toks[1]) if len(toks) > 1 else ""
        head, _, rest = raw.partition('.')
        return GrabStageStmt(map_name=head, chain=rest, which='at', alias=alias,
                             at_position=(_whole_number(num, 'at', 'at 2')
                                          if num is not None else 0),
                             at_name=_mohio_decode_string(str(sname)) if sname is not None else "")

    def walk_report(self, children): return ('__walk__', 'report', None)
    def walk_log(self, children):    return ('__walk__', 'log', None)

    def walk_do(self, children):
        # Any other statement runs with the stage bound, so a walk can ACT at a handoff rather
        # than only look at it. A `then` chain is an ordinary statement and needs nothing special.
        body = [c for c in children if not isinstance(c, Token)]
        return ('__walk__', 'do', body)

    def walk_body(self, children):
        return next((c for c in children
                     if isinstance(c, tuple) and len(c) == 3 and c[0] == '__walk__'), None)

    def _walk(self, children, dotted):
        from mohio_ast import WalkStmt
        raw = next((str(c) for c in children
                    if isinstance(c, Token) and c.type in ('MAP_STAGE_PATH', 'NAME', 'MAP_NAME')),
                   "")
        if dotted:
            head, _, rest = raw.partition('.')
        else:
            head, rest = raw, ""
        actions = [c for c in children
                   if isinstance(c, tuple) and len(c) == 3 and c[0] == '__walk__']
        return WalkStmt(map_name=head, chain=rest, actions=actions)

    def walk_one_chain(self, children):  return self._walk(children, True)
    def walk_all_chains(self, children): return self._walk(children, False)

    def flow_all_chains(self, children):
        from mohio_ast import FlowStmt
        name = next((str(c) for c in children if isinstance(c, Token) and c.type != 'FLOW'), "")
        return FlowStmt(map_name=name, chain="")

    def flow_one_chain(self, children):
        from mohio_ast import FlowStmt
        raw = next((str(c) for c in children if isinstance(c, Token) and c.type != 'FLOW'), "")
        head, _, rest = raw.partition('.')
        return FlowStmt(map_name=head, chain=rest)

    def stage_transform(self, children):
        # A BARE stage: no qualifier, because it is not a place. It names a shape the value is
        # reformed by as it passes through. Carried with an empty qualifier so the driver can
        # tell the two kinds apart without re-parsing the text.
        raw = str(children[0])
        marker = '__USERVAR__'
        return ('__stage_ref__', '', raw[len(marker):] if raw.startswith(marker) else raw)

    def map_fmt_value(self, children):
        return ('__fmt__', ' '.join(str(c) for c in children))

    def map_stage_fmt(self, children):
        for c in children:
            if isinstance(c, tuple) and len(c) == 2 and c[0] == '__fmt__':
                return ('__stagefmt__', c[1])
        return ('__stagefmt__', ' '.join(str(c) for c in children if isinstance(c, Token)))

    def map_stage(self, children):
        from mohio_ast import MapStage
        ref = next((c for c in children if isinstance(c, tuple)
                    and len(c) == 3 and c[0] == '__stage_ref__'), None)
        fmt = next((c for c in children if isinstance(c, tuple)
                    and len(c) == 2 and c[0] == '__stagefmt__'), None)
        return MapStage(qualifier=ref[1] if ref else "", path=ref[2] if ref else "",
                        fmt=fmt[1] if fmt else "")

    # `is_transform` on MapStage distinguishes the two kinds; see mohio_ast.MapStage.

    def hop_forward(self, children):       return ('__hop__', 'forward')
    def hop_bidirectional(self, children): return ('__hop__', 'bidirectional')
    def hop_reverse(self, children):       return ('__hop__', 'reverse')

    def map_pipeline(self, children):
        from mohio_ast import MapPipeline, MapStage
        stages = [c for c in children if isinstance(c, MapStage)]
        hops = [c[1] for c in children
                if isinstance(c, tuple) and len(c) == 2 and c[0] == '__hop__']
        if len(hops) != len(stages) - 1:
            # A chain of N stages has exactly N-1 hops. Anything else means a stage or an arrow
            # was dropped between the parse and here, and a pipeline with the wrong number of
            # hops would map the wrong stages to each other -- silently.
            raise MohioCompileError(
                f"map data: this pipeline has {len(stages)} stage(s) but {len(hops)} arrow(s) "
                f"between them. A chain of N stages needs exactly N-1 arrows.")
        return MapPipeline(stages=stages, hops=hops)

    def map_pipeline_line(self, children):
        from mohio_ast import MapPipeline
        return ('__pipelines__', [c for c in children if isinstance(c, MapPipeline)])

    def map_route_mount(self, children):
        # A `route` section holds mounts and status responses side by side, so the section
        # hands back both rather than one -- a response declared next to a mount is the same
        # section talking about the same routing table.
        from mohio_ast import MapMount, MapStatusResponse
        _resp = [c for c in children if isinstance(c, MapStatusResponse)]
        if _resp:
            return ('__map_section__multi__',
                    [('mounts', [c for c in children if isinstance(c, MapMount)]),
                     ('responses', _resp)])
        return ('__map_section__', 'mounts',
                [c for c in children if isinstance(c, MapMount)])

    def map_status_response(self, children):
        """`[404] /page` -> serve that page at 404. `[404] "gone"` -> that text at 404."""
        from mohio_ast import MapStatusResponse
        label = next((c for c in children
                      if isinstance(c, Token) and c.type == 'STATUS_LABEL'), None)
        inner = str(label).strip()[1:-1].strip() if label is not None else ''
        status = ({'ok': 200, 'created': 201, 'unauthorized': 401, 'missing': 404,
                   'error': 500, 'pending': 202}.get(inner.lower())
                  or _coerce_number(inner))
        rest = next((c for c in children if c is not label), None)
        is_string = isinstance(rest, Token) and rest.type == 'STRING'
        target = self._map_text(rest) if rest is not None else ''
        return MapStatusResponse(status=int(status), kind='message' if is_string else 'page',
                                 target=target, line=_line(label))

    def map_route_redirect(self, children):
        from mohio_ast import MapRedirect
        return ('__map_section__', 'redirects',
                [c for c in children if isinstance(c, MapRedirect)])

    def map_data_section(self, children):
        pipelines = []
        for c in children:
            if isinstance(c, tuple) and len(c) == 2 and c[0] == '__pipelines__':
                pipelines.extend(c[1])
        return ('__map_section__', 'data', pipelines)

    def map_sections_decl(self, children):
        from mohio_ast import MapSectionsDecl
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type in ('NAME', 'MAP_NAME')), None)
        node = MapSectionsDecl(name=str(name_tok) if name_tok else "")
        for c in children:
            if isinstance(c, tuple) and len(c) == 3 and c[0] == '__map_section__':
                getattr(node, c[1]).extend(c[2])
            elif isinstance(c, tuple) and len(c) == 2 and c[0] == '__map_section__multi__':
                for slot, items in c[1]:
                    getattr(node, slot).extend(items)
        return node

    def _map_text(self, node):
        """The plain text of a map entry side: a quoted string without its quotes, or a bare
        dotted file name rejoined."""
        if isinstance(node, Token):
            raw = str(node)
            return raw[1:-1] if raw[:1] == '"' and raw[-1:] == '"' else raw
        parts = getattr(node, 'parts', None)
        if parts:
            return '.'.join(str(p) for p in parts)
        val = getattr(node, 'value', None)
        return str(val) if val is not None else str(node)

    def map_alias_entry(self, children):
        from mohio_ast import MapAliasEntry
        toks = [c for c in children if isinstance(c, Token)]
        # Arrow token
        arrow = next((str(c) for c in toks
                      if c.type in ('ARROW', 'BIDIR_ARROW', 'BACK_ARROW')), '->')
        modifiers = [c for c in children
                     if isinstance(c, str)
                     and c in ('ignore.case', 'match.case', 'keep.whitespace')]
        # Left and right can be STRING tokens OR transformed value_expr nodes
        non_tok_non_mod = [c for c in children
                           if c not in modifiers
                           and (not isinstance(c, Token) or
                                c.type not in ('ARROW', 'BIDIR_ARROW', 'BACK_ARROW'))]
        # Extract left and right -- could be Token(STRING) or AST node
        def extract_val(c):
            if isinstance(c, Token) and c.type == 'STRING':
                return str(c).strip('"')
            return c  # AST node -- interpreter will eval at runtime
        values = [extract_val(c) for c in non_tok_non_mod
                  if not (isinstance(c, Token) and
                          c.type in ('ARROW', 'BIDIR_ARROW', 'BACK_ARROW', 'MAP_KW'))]
        return MapAliasEntry(
            left=values[0] if values else "",
            right=values[1] if len(values) > 1 else "",
            arrow=arrow,
            modifiers=modifiers
        )

    # -- Moved inside class for Lark transformer dispatch --------------
    def prepend_stmt(self, children):
        from mohio_ast import PrependStmt
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        val = next((c for c in children if not isinstance(c, Token)), None)
        return PrependStmt(value=val, target=str(name_tok) if name_tok else "")

    def append_stmt(self, children):
        from mohio_ast import AppendStmt
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        val = next((c for c in children if not isinstance(c, Token)), None)
        return AppendStmt(value=val, target=str(name_tok) if name_tok else "")

    def add_stmt(self, children):
        # `add X to LIST` -- the canonical list-grow verb. Same executor as append, but strict:
        # LISTS ONLY (fails loud on a non-list target). append/prepend still handle strings.
        from mohio_ast import AppendStmt
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        val = next((c for c in children if not isinstance(c, Token)), None)
        return AppendStmt(value=val, target=str(name_tok) if name_tok else "",
                          strict_list=True)

    # Algorithms this build actually runs, split by what they are FOR. The split is the whole
    # point: bcrypt and pbkdf2 are slow and salted because a password must be expensive to
    # guess; sha256/sha512 are fast because a checksum must be cheap. Naming them in one
    # undifferentiated list is how a password ends up under a checksum digest.
    _HASH_FOR_PASSWORDS = ('bcrypt', 'pbkdf2', 'pbkdf2_sha256')
    _HASH_FOR_CHECKSUMS = ('sha256', 'sha512', 'sha384', 'sha224')
    # Refused outright. Both are broken for security work, and neither had ANY warning before
    # 2026-09-01 -- the grammar comment claimed `mio fmt` warned on them, `mio fmt` reported
    # "already canonical", and `mio check` (which announces "full compliance and security
    # analysis") reported no errors on `hash pw as hashed using md5`.
    _HASH_REFUSED = {
        'md5':  "MD5 is broken -- collisions are trivial to produce.",
        'sha1': "SHA-1 is broken -- a practical collision was published in 2017.",
    }

    def hash_block(self, children):
        from mohio_ast import HashBlock
        from lark import Token, Tree
        # Flatten hash_field results (block form) -- hash_field returns a list
        items = []
        for c in children:
            if isinstance(c, list):
                items.extend(c)
            elif isinstance(c, Tree) and c.data == 'hash_field':
                items.extend(c.children)
            else:
                items.append(c)

        # Collect EVERY value/alias pair, not just the first. The previous version kept the
        # first value and the last alias, so a two-field block wrote the FIRST value's hash
        # under the SECOND field's name and never set the first name at all -- verified
        # 2026-09-01: `pw as hashed_pw` + `pin as hashed_pin` left `hashed_pw` undefined and
        # put sha256("hunter2") into `hashed_pin`. In a credential block that is a password
        # hash filed under the PIN column, silently.
        pairs = []          # [{'value': node, 'alias': str|None}]
        algorithm = None
        key = None
        line = next((c.line for c in items
                     if isinstance(c, Token) and getattr(c, 'line', None)), None)
        i = 0
        while i < len(items):
            c = items[i]
            if isinstance(c, Token) and c.type == 'AS' and i + 1 < len(items):
                if pairs:
                    pairs[-1]['alias'] = str(items[i + 1])
                i += 2; continue
            if isinstance(c, Token) and c.type == 'USING' and i + 1 < len(items):
                algorithm = str(items[i + 1]); i += 2; continue
            if isinstance(c, Token) and c.type == 'WITH' and i + 1 < len(items):
                key = items[i + 1]; i += 2; continue
            # The closer arrives as a Closer AST NODE, not a Tree, so `_is_tree(c,
            # 'closer')` alone never matched it. The old code's `if value is None`
            # guard swallowed the surplus item silently; counting pairs exposes it.
            if (isinstance(c, Token) or _is_tree(c, 'closer')
                    or type(c).__name__ == 'Closer'):
                i += 1; continue
            pairs.append({'value': c, 'alias': None})
            i += 1

        _named = ", ".join(p['alias'] for p in pairs if p['alias'])
        if len(pairs) > 1:
            # RESOLVED 2026-09-01, not deferred. The complete list of things a developer could
            # legitimately mean by a multi-field hash was enumerated before deciding:
            #   (a) several values, each to its own name  -> one `hash` per value, already works
            #   (b) several values into ONE digest        -> `hash (a & "|" & b) as fp using ...`
            #   (c) one value under several algorithms    -> two `hash` statements
            # All three are already writable, so building a multi-field form would add a second
            # way to say what Mohio can already say. Worse, (b) is the only case that could not
            # be expressed otherwise, and a built-in version would have to pick a JOINING
            # convention on the developer's behalf -- joining with nothing makes "ab"+"c"
            # collide with "a"+"bc", silently, inside a fingerprint. That is the silent default
            # the no-silent-failures rule exists to stop. The concat form keeps the separator
            # visible and is canonical Mohio already.
            #
            # So this message teaches the two real forms rather than promising a future one:
            # the distinction between "declared but not yet built" (wait for it) and "this is
            # not how Mohio says it" (write it differently) has to be readable from the message.
            raise MohioCompileError(
                "`hash` takes one value, and this block names " + str(len(pairs))
                + " (" + _named + ")." + chr(10) +
                "    To hash each one separately, write a `hash` for each:" + chr(10) +
                "        hash pw as hashed_pw using bcrypt" + chr(10) +
                "        hash pin as hashed_pin using bcrypt" + chr(10) +
                "    To combine them into ONE digest, join them first, so you choose the "
                "separator:" + chr(10) +
                "        hash (device & \"|\" & owner) as fingerprint using sha256" + chr(10) +
                "    (Joining without a separator would let \"ab\" + \"c\" and \"a\" + \"bc\" "
                "produce the same digest, which is why Mohio does not do it for you.)",
                line=line)

        if algorithm is None:
            raise MohioCompileError(
                "`hash` needs `using <algorithm>` -- it will not choose one for you." + chr(10)
                + "    For a PASSWORD:  using bcrypt   (or `using pbkdf2`, no extra package)"
                + chr(10)
                + "    For a CHECKSUM:  using sha256   (or sha512)" + chr(10)
                + "    It used to default to sha256 silently, which gave a password a "
                "single-round unsalted digest -- fast to compute is exactly what makes it "
                "fast to crack.",
                line=line)

        algo = algorithm.lower()
        if algo in self._HASH_REFUSED:
            raise MohioCompileError(
                "`using " + algorithm + "` is refused. " + self._HASH_REFUSED[algo] + chr(10)
                + "    For a PASSWORD:  using bcrypt   (or `using pbkdf2`)" + chr(10)
                + "    For a CHECKSUM:  using sha256   (or sha512)",
                line=line)

        if algo not in self._HASH_FOR_PASSWORDS + self._HASH_FOR_CHECKSUMS:
            # Caught here rather than at run time: the algorithm is a bare word in the source,
            # so the compiler can already see it is not one Mohio runs. A typo like
            # `using bcrpyt` should not reach a live login route to be discovered there.
            raise MohioCompileError(
                "`hash` does not know the algorithm '" + algorithm + "'." + chr(10)
                + "    For a PASSWORD:  " + ", ".join(self._HASH_FOR_PASSWORDS) + chr(10)
                + "    For a CHECKSUM:  " + ", ".join(self._HASH_FOR_CHECKSUMS),
                line=line)

        if key is not None and algo in self._HASH_FOR_PASSWORDS:
            # A salted hash never comes out the same twice, so a key cannot make it matchable; and a
            # password needs no key, because nobody else should ever match it.
            raise MohioCompileError(
                "`with key` makes a matchable token, and `using " + algorithm + "` cannot make one: it "
                "salts every hash, so the same value never gives the same result twice." + chr(10)
                + "    For a token two parties match:  hash account.iban as token using sha256 with key "
                "secret.PSI_KEY" + chr(10)
                + "    For a PASSWORD, leave the key out:  hash form.password as hashed using bcrypt",
                line=line, code="hash_key_needs_deterministic")
        if key is not None and type(key).__name__ == 'Literal':
            # A key written in the source is a key everyone who reads the source holds.
            raise MohioCompileError(
                "`with key` takes the key from a secret, not from text written in the program: a key "
                "in the source is shared with everyone who can read the source, which is the person "
                "it is meant to keep out." + chr(10)
                + "    Set it in the environment and read it as a secret:  hash account.iban as token "
                "using sha256 with key secret.PSI_KEY",
                line=line, code="hash_key_from_source")
        return HashBlock(value=pairs[0]['value'] if pairs else None,
                         alias=pairs[0]['alias'] if pairs else None,
                         algorithm=algo, key=key)

    def replace_block(self, children):
        from mohio_ast import ReplaceBlock
        name_toks = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        list_entries = [c for c in children if isinstance(c, list)]
        if list_entries:
            # BLOCK form: replace in NAME / "old" with "new" / ... / replace: done
            entries = []
            for child in list_entries:
                toks = [c for c in child if isinstance(c, Token)]
                old_val = str(toks[0]).strip('"').strip("'") if toks else ""
                new_val = next((c for c in child if not isinstance(c, Token)), None)
                if old_val or new_val is not None:
                    entries.append((old_val, new_val))
            return ReplaceBlock(target=str(name_toks[0]) if name_toks else "", entries=entries)
        # INLINE form: replace "old" with "new" in NAME ("as" NAME)?
        string_toks = [c for c in children if isinstance(c, Token) and c.type == 'STRING']
        old_val = str(string_toks[0]).strip('"').strip("'") if string_toks else ""
        new_val = next((c for c in children
                        if not isinstance(c, Token) and not _is_tree(c, 'closer')), None)
        target = str(name_toks[0]) if name_toks else ""
        alias  = str(name_toks[1]) if len(name_toks) > 1 else ""
        return ReplaceBlock(target=target, entries=[(old_val, new_val)], alias=alias)

    def extract_stmt(self, children):
        from mohio_ast import ExtractStmt
        source = next((c for c in children
                       if not isinstance(c, Token)
                       and not _is_tree(c, 'closer')), None)
        name_toks = [str(c) for c in children
                     if isinstance(c, Token) and c.type == 'NAME']
        pattern = name_toks[0] if name_toks else ""
        alias   = name_toks[1] if len(name_toks) > 1 else ""
        return ExtractStmt(source=source, pattern=pattern, alias=alias)

# --------------------------------------------------------------
# MATH HELPER (builds MathExpr from nested math_inner trees)
# --------------------------------------------------------------
# NOTE: _build_math lives at the BOTTOM of this file (module level). It must NOT
# be defined here — a column-0 def mid-class silently ends MohioTransformer and
# orphans every method below it (was the cause of ~110 dead transformer methods).


# --------------------------------------------------------------
# PUBLIC API
# --------------------------------------------------------------

    def random_expr(self, children):
        from mohio_ast import RandomValue
        from lark import Token
        tokens = [c for c in children if isinstance(c, Token)]
        numbers = [c for c in children if isinstance(c, Token) and c.type == 'NUMBER']
        first_type = tokens[0].type if tokens else ''

        if first_type == 'RANDOM_UUID':
            return RandomValue(kind='uuid')
        elif first_type == 'UNIQUE_ID':
            return RandomValue(kind='unique')
        elif first_type == 'RANDOM_COLOR':
            return RandomValue(kind='color')
        elif first_type == 'RANDOM_TOKEN':
            length = _whole_number(numbers[0], 'random.token', 'random.token 32') if numbers else 32
            return RandomValue(kind='token', length=length)
        elif first_type == 'RANDOM_HEX':
            length = _whole_number(numbers[0], 'random.hex', 'random.hex 64') if numbers else 64
            return RandomValue(kind='hex', length=length)
        elif first_type == 'RANDOM_NUMBER':
            min_v = float(str(numbers[0])) if len(numbers) > 0 else 0
            max_v = float(str(numbers[1])) if len(numbers) > 1 else 100
            return RandomValue(kind='number', min_val=min_v, max_val=max_v)
        elif first_type == 'RANDOM_N':
            n = int(str(tokens[0]).replace('random.', ''))
            return RandomValue(kind='count', count=n)
        else:
            # random_from_source (its own rule) already produced a RandomValue
            from mohio_ast import RandomValue as _RV
            for c in children:
                if isinstance(c, _RV):
                    return c
            # bare `random` -> select (no source)
            from lark import Token as _Tok
            non_tokens = [c for c in children if not isinstance(c, _Tok)]
            source = non_tokens[0] if non_tokens else None
            return RandomValue(kind='select', source=source)

    def random_from_source(self, children):
        """random from <source> — pick one item from a collection."""
        from mohio_ast import RandomValue
        from lark import Token as _Tok
        non_tokens = [c for c in children if not isinstance(c, _Tok)]
        source = non_tokens[0] if non_tokens else None
        return RandomValue(kind='select', source=source)

    def verify_token_stmt(self, children):
        from mohio_ast import VerifyTokenStmt
        from lark import Token, Tree
        source = header = scope = as_name = None
        handlers = []
        for c in children:
            if isinstance(c, Tree) and c.data == 'verify_source':
                for cc in c.children:
                    if isinstance(cc, Token) and cc.type == 'STRING':
                        header = str(cc).strip('"')
                    elif not isinstance(cc, Token):
                        source = cc
            elif isinstance(c, Token) and c.type == 'NAME':
                as_name = str(c)
            elif isinstance(c, Tree) and c.data == 'verify_body':
                for cc in c.children:
                    if isinstance(cc, Token) and cc.type == 'STRING':
                        scope = str(cc).strip('"')
                    elif isinstance(cc, (OnFailure, OnSuccess)):
                        handlers.append(cc)
            elif isinstance(c, (OnFailure, OnSuccess)):
                handlers.append(c)
        _first = next((c for c in children if isinstance(c, Token)), None)
        if any(isinstance(c, Closer) for c in children):
            self._validate_closer('verify', children, _line(_first))
        return VerifyTokenStmt(source=source, header=header, scope=scope, handlers=handlers,
                               as_name=as_name, line=_line(_first))

    def give_back_val(self, children):
        from lark import Token
        from mohio_ast import RandomValue
        # Handle give back random / give back random as name / give back random.N as name
        tokens = [c for c in children if isinstance(c, Token)]
        non_tokens = [c for c in children if not isinstance(c, Token)]
        first_type = tokens[0].type if tokens else ''
        if first_type in ('RANDOM_KW', 'RANDOM_N'):
            kind = 'select'
            count = 0
            alias = ""
            if first_type == 'RANDOM_N':
                count = int(str(tokens[0]).replace('random.', ''))
                kind = 'count'
            # Check for AS NAME
            as_idx = next((i for i, t in enumerate(tokens) if t.type == 'AS'), -1)
            if as_idx >= 0 and as_idx + 1 < len(tokens):
                alias = str(tokens[as_idx + 1])
            return RandomValue(kind=kind, count=count, alias=alias)
        # Default -- return first non-token child
        return non_tokens[0] if non_tokens else (tokens[0] if tokens else None)


    # -- run_block transformer method REMOVED 2026-08-01 with the grammar rule (Row 2, Tier 4).
    # `run NAME` task invocation is retired; `call` is the canonical verb. With the rule gone,
    # `run NAME` falls back to an assignment named `run`, which the assignment guard above
    # already refuses (`if name in ('call','run')`) with "not a valid task invocation, use call".

    def call_value(self, children):
        """`total = call add with 2` -- a call used as a VALUE. Reuses CallBlock; the
        interpreter evaluates it and hands back the task's return value."""
        from mohio_ast import CallBlock
        names = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        arg = next((c for c in children if not isinstance(c, Token)), None)
        return CallBlock(task_name=str(names[0]) if names else "",
                         args=[], inline_arg=arg, alias="",
                         line=_line(names[0]) if names else 0)

    def call_procedure(self, children):
        """`call greet` -- a procedure call: no arguments, no closer."""
        from mohio_ast import CallBlock
        names = [c for c in children if isinstance(c, Token) and c.type == 'NAME']
        return CallBlock(task_name=str(names[0]) if names else "",
                         args=[], inline_arg=None,
                         alias=str(names[1]) if len(names) > 1 else "",
                         line=_line(names[0]) if names else 0)

    def call_block(self, children):
        """call NAME / arg value / call: done -- task invocation.
        call is the canonical verb, explicitly linked to task (locked)."""
        from mohio_ast import RunBlock, FieldValue
        from lark import Token
        name_toks = [c for c in children
                     if isinstance(c, Token) and c.type == 'NAME']
        name_tok = name_toks[0] if name_toks else None
        # A second top-level NAME (after `as`) is the result-capture alias:
        # `call greet with "Aria" as greeting`.
        alias = str(name_toks[1]) if len(name_toks) > 1 else ""
        non_tokens = [c for c in children
                      if not isinstance(c, (Token, Closer))]
        args = [c for c in non_tokens if not isinstance(c, Closer)]
        inline_arg = None
        # `call X with value` -> a single bare value becomes the inline arg.
        # A single named pair (FieldValue) must stay a named arg, not inline.
        if (len(args) == 1 and not isinstance(args[0], FieldValue)
                and not hasattr(args[0], 'children')):
            inline_arg = args[0]
            args = []
        self._refuse_repeated_field([a for a in args if isinstance(a, FieldValue)], 'call')
        return RunBlock(
            task_name=str(name_tok) if name_tok else "",
            args=args,
            inline_arg=inline_arg,
            alias=alias,
        )

    # NOTE: no hold_list_item transformer method on purpose. The list-form
    # detection in hold_decl() relies on `hold_list_item` subtrees surviving as
    # Lark Trees (via _is_tree). A transformer method here would collapse them to
    # bare tokens before hold_decl runs, breaking list detection (items lost,
    # closer leaks into value, is_list never set). Leave them as Trees.

    def hold_list_decl(self, children):
        """hold name / items / hold: done -- list form"""
        from mohio_ast import HoldDecl
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_tok) if name_tok else ""
        items = []
        for child in children:
            if _is_tree(child, 'hold_list_item'):
                val = child.children[0] if child.children else None
                if isinstance(val, Token):
                    raw = str(val)
                    if val.type == 'STRING':
                        raw = raw.strip('"')
                    elif val.type in ('TRUE', 'FALSE'):
                        raw = val.type == 'TRUE'
                    elif val.type == 'NUMBER':
                        from decimal import Decimal as _Dl
                        raw = _Dl(raw) if '.' in raw else int(raw)   # exact, like every literal
                    items.append(raw)
        return HoldDecl(name=name, is_list=True, items=items)

    def cm_purge_block(self, children):
        # Two forms:
        #   value form: `cm.purge member.id`   -> target (audit/declaration only)
        #   from form:  `cm.purge from db.X / match id to Y` -> source + matches
        #               (the interpreter deletes those matched rows + audits)
        from mohio_ast import CmPurgeBlock, MatchClause
        has_from = any(isinstance(c, Token) and c.type == 'FROM' for c in children)
        subject = None
        for c in children:
            if isinstance(c, Token) and c.type in ('CM_PURGE', 'FROM'):
                continue
            if _is_tree(c, 'cm_purge_body') or _is_tree(c, 'cm_purge_reason'):
                continue
            subject = c          # value_expr (member.id) or source_ref (db.members)
            break
        reason = None
        matches = []
        for c in children:
            if _is_tree(c, 'cm_purge_reason'):
                # `reason <value_expr>` -- the expression is already transformed;
                # keep the node so the interpreter evaluates it at runtime (a
                # literal, a variable, request.field, or a join all work).
                reason = c.children[0] if c.children else None
                continue
            if not _is_tree(c, 'cm_purge_body'):
                continue
            for k in c.children:
                if isinstance(k, MatchClause):
                    matches.append(k)
                elif isinstance(k, list) or type(k).__name__ in _MATCH_NODE_NAMES:
                    matches.extend(_take_match([k], 'cm.purge'))
        if has_from:
            return CmPurgeBlock(source=subject, matches=matches, reason=reason)
        return CmPurgeBlock(target=subject, reason=reason)

    def cm_action_stmt(self, children):
        # cm.retain / cm.expire / cm.lock / cm.report / cm.notify all reach here
        # as a flat rule. Dispatch on the leading CM_* token to a real node so
        # each gets its own executor (was a raw Tree -> "no executor").
        from mohio_ast import (CmRetainStmt, CmExpireStmt, CmLockStmt,
                               CmReportStmt, CmNotifyStmt)
        head = next((c for c in children if isinstance(c, Token)
                     and str(c.type).startswith('CM_')), None)
        tok = head.type if head is not None else ''
        non_tokens = [c for c in children if not isinstance(c, Token)]
        if tok == 'CM_RETAIN':
            return CmRetainStmt(value=non_tokens[0] if non_tokens else None,
                                duration=non_tokens[1] if len(non_tokens) > 1 else None)
        if tok == 'CM_EXPIRE':
            return CmExpireStmt(value=non_tokens[0] if non_tokens else None,
                                duration=non_tokens[1] if len(non_tokens) > 1 else None)
        if tok == 'CM_LOCK':
            name = next((c for c in children if isinstance(c, Token)
                         and c.type == 'NAME'), None)
            return CmLockStmt(target=str(name) if name is not None
                              else (non_tokens[0] if non_tokens else None))
        if tok == 'CM_REPORT':
            s = next((c for c in children if isinstance(c, Token)
                      and c.type == 'STRING'), None)
            n = next((c for c in children if isinstance(c, Token)
                      and c.type == 'NAME'), None)
            return CmReportStmt(report_type=_unquote(str(s)) if s is not None else '',
                                target=str(n) if n is not None else None)
        if tok == 'CM_NOTIFY':
            s = next((c for c in children if isinstance(c, Token)
                      and c.type == 'STRING'), None)
            return CmNotifyStmt(event=_unquote(str(s)) if s is not None else '',
                                body=non_tokens)
        return None

    # -- Phase 2 stub transformers ---------------------------------------------

    def resolve_cache(self, children):
        # Tier 1 source. `_CACHE` is a filtered terminal, so the tier is identified by this
        # rule alias rather than by inspecting children -- the previous approach looked for a
        # literal 'cache' token that Lark had already removed, so every tier came back None.
        name_tok = next((c for c in children if isinstance(c, Token)), None)
        return ('__tier__', 'cache', str(name_tok) if name_tok is not None else None)

    def resolve_learned(self, children):
        # Tier 2 source (a db.table / source_ref).
        ref = next((c for c in children if not isinstance(c, Token)), None)
        if ref is None:
            ref = next((c for c in children if isinstance(c, Token)), None)
        return ('__tier__', 'learned', ref)

    def resolve_live(self, children):
        # Tier 3: an invocation of a DECLARED ai.decide block, by name.
        inv = next((c for c in children
                    if type(c).__name__ in ('AiDecideInvoke', 'AiDecideBlock')), None)
        return ('__tier__', 'live', inv)

    def ai_resolve_block(self, children):
        from mohio_ast import AiResolveBlock
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        # ai.resolve CALLS NO MODEL ITSELF: its `live` line runs a declared ai.decide, and that
        # decision's own prompt and model are what reach the provider. Measured 2026-12-06: a
        # `persona`, `goal` or `model` here checked clean and never reached the request.
        # The options arrive inside an `ai_resolve_body` wrapper, which is why the option reader never
        # saw one: AiResolveBlock's goal, persona, context, temperature and model were always empty.
        _flat = [x for c in children
                 for x in (c.children if _is_tree(c, 'ai_resolve_body') else [c])]
        for c in _flat:
            if isinstance(c, tuple) and len(c) == 3 and c[0] == 'ai_opt' and c[1] == 'max_tokens':
                self._refuse_inline_max_tokens('ai.resolve', c[2], getattr(c, 'line', 0) or 0)
            if isinstance(c, tuple) and len(c) == 3 and c[0] == 'ai_opt':
                _ln = getattr(c, 'line', 0) or 0
                _w = str(c[1]).replace('_', ' ')
                raise MohioCompileError(
                    f"Line {_ln}: `{_w}` is not applied on ai.resolve, so writing it changes "
                    f"nothing: ai.resolve calls no model itself, and the ai.decide its `live` line "
                    f"names is what reaches the provider.\n"
                    f"    To fix it, write `{_w}` on that ai.decide instead.", line=_ln,
                    code="ai_option_not_applied")
        ai_opts, remaining = self._extract_ai_opts(children, verb='ai.resolve')
        self._refuse_weigh_shapes('ai.resolve', remaining)
        tiers = {t[1]: t[2] for t in remaining
                 if isinstance(t, tuple) and len(t) == 3 and t[0] == '__tier__'}
        return AiResolveBlock(
            name=str(name_tok) if name_tok else "",
            cache_ref=tiers.get('cache'),
            learned_ref=tiers.get('learned'),
            live_block=tiers.get('live'),
            goal=ai_opts['goal'], persona=ai_opts['persona'],
            context=ai_opts['context'], temperature=ai_opts['temperature'],
            model=ai_opts['model'],
        )

    # RETIRED (2026-08-06): the inline `max steps`/`max cost`/`max time` shorthand inside
    # ai.agent's body. Confirmed empirically before retiring: not a small gap, a whole
    # abandoned syntax family -- none of the three had any transformer handling at all
    # (a raw, untransformed Tree fell through to the generic unwired-construct scan), and
    # mio check's own required-limits validation never recognized the shorthand as
    # satisfying "ai.agent needs a limits declaration" either, so no developer could ever
    # have used it successfully. The `limits` block is the one real, working form.
    # Grammar productions are KEPT (aliased via -> so the transformer can tell the three
    # apart, since the underscore-filtered terminals leave an otherwise-identical bare
    # NUMBER for steps vs cost) so each message is precise, not a raw parse failure --
    # tested directly: removing the grammar alternatives instead produces a bare
    # "No terminal matches" error with no redirect at all, the wrong outcome here.
    def ai_agent_max_steps_shorthand(self, children):
        n = next((str(c) for c in children if isinstance(c, Token)), "N")
        raise MohioCompileError(
            f"`max steps {n}` written directly in an ai.agent body is retired: it was never "
            f"wired to anything. Declare it in the limits block instead:\n"
            f"    limits\n        max steps {n}\n    limits: done")

    def ai_agent_max_cost_shorthand(self, children):
        n = next((str(c) for c in children if isinstance(c, Token)), "N")
        raise MohioCompileError(
            f"`max cost {n}` written directly in an ai.agent body is retired: it was never "
            f"wired to anything. Declare it in the limits block instead:\n"
            f"    limits\n        cost ceiling {n}\n    limits: done")

    def ai_agent_max_time_shorthand(self, children):
        toks = [str(c) for c in children if isinstance(c, Token)]
        n = toks[0] if toks else "N"
        unit_node = _first_tree(children, 'time_unit')
        unit = _token_str(unit_node) if unit_node else (toks[1] if len(toks) > 1 else "seconds")
        raise MohioCompileError(
            f"`max time {n} {unit}` written directly in an ai.agent body is retired: it was "
            f"never wired to anything. The limits block's equivalent is `timeout`, not "
            f"`max time`:\n"
            f"    limits\n        timeout {n} {unit}\n    limits: done")

    def ai_agent_block(self, children):
        from mohio_ast import AiAgentBlock, ToolsBlock
        # Handlers now arrive wrapped by the shared `result_handlers` rule (2026-09-02).
        # Flatten first so every lookup below sees handler nodes as direct children,
        # exactly as it did when this block hand-listed them.
        children = self._flatten_result_handlers(children)
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        non_name = [c for c in children if not (isinstance(c, Token) and c.type == 'NAME')]
        # An agent's goal/persona/context/model arrive WRAPPED in ai_agent_body, one per
        # wrapper, while _extract_ai_opts looks for ('ai_opt', key, val) tuples as direct
        # children. So none of them were found and `goal` came out empty -- an agent declared
        # with a goal ran with no instructions at all, silently. Flatten single-item wrappers
        # first so the shared extractor sees what every other ai.* block gives it.
        self._refuse_decorative_confidence(
            'ai.agent',
            [c for c in children if not isinstance(c, Token)],
            _line(next((c for c in children if isinstance(c, Token)), None)),
            gate_only=True)
        _flat = []
        for _c in non_name:
            if _is_tree(_c, 'ai_agent_body') and len(getattr(_c, 'children', [])) == 1:
                _inner = _c.children[0]
                if isinstance(_inner, tuple) and len(_inner) == 3 and _inner[0] == 'ai_opt':
                    _flat.append(_inner)
                    continue
            _flat.append(_c)
        ai_opts, remaining = self._extract_ai_opts(_flat, verb='ai.agent')
        # Extract display_name from ai_agent_body children
        display_name = ""
        tools = []
        limits = None
        body = []
        for child in remaining:
            if _is_tree(child, 'ai_agent_body'):
                # A tools grant block rides inside an ai_agent_body wrapper; pull
                # its grants up to the agent's tools field rather than the body.
                inner = [c for c in child.children if not isinstance(c, Token)]
                if len(inner) == 1 and isinstance(inner[0], ToolsBlock):
                    tools = inner[0].grants
                    continue
                # The LIMITS block rides in the same wrapper and must be lifted the same way.
                # It was not, so `node.limits` stayed None and the boundary gate -- the ceilings
                # on steps, tokens, calls and cost that make an agent safe to run -- fell back to
                # defaults. The interpreter now recovers it by digging through the wrapper, but
                # a safety gate should not depend on a rescue: set the field the executor reads.
                from mohio_ast import LimitsBlock as _LimitsBlock, NotConfidentBlock as _NCB, OnFailure as _OF
                if len(inner) == 1 and isinstance(inner[0], _LimitsBlock):
                    limits = inner[0]
                    continue
                # `not confident` is the agent's fallback -- what runs when the model is not
                # sure enough to act. It was left in the wrapper too, so node.not_confident was
                # None and the fallback the developer wrote was never reachable.
                if len(inner) == 1 and isinstance(inner[0], _NCB):
                    # Unwrap it into body so consumers see a NotConfidentBlock rather than a
                    # raw Tree. AiAgentBlock has no dedicated field for it, so body is where it
                    # belongs -- but it must not stay wrapped, or anything scanning body for
                    # the fallback finds a Tree and moves on.
                    body.append(inner[0])
                    continue
                # `on.failure` -- what runs when the agent hard-fails (provider error or a
                # boundary-gate breach). Same disease as not_confident above, left wrapped so
                # _exec_AiAgentBlock's body scan (2026-08-04, Unit 2) could never find it: the
                # executor used to read a `node.handlers` field that does not exist on
                # AiAgentBlock at all, so on.failure never fired for any agent failure.
                if len(inner) == 1 and isinstance(inner[0], _OF):
                    body.append(inner[0])
                    continue
                body_toks = [str(c) for c in child.children if isinstance(c, Token)]
                body_vals = [c for c in child.children if not isinstance(c, Token)]
                if body_toks and body_toks[0].lower() == 'name' and body_vals:
                    display_name = str(body_vals[0]).strip('"')
                elif body_toks and body_toks[0].lower() == 'name' and len(body_toks) > 1:
                    display_name = body_toks[1].strip('"')
                else:
                    body.append(child)
            elif not isinstance(child, Token) and not _is_tree(child, 'closer') and not isinstance(child, Closer):
                body.append(child)
        return AiAgentBlock(
            name=str(name_tok) if name_tok else "",
            display_name=display_name, body=body, tools=tools, limits=limits,
            goal=ai_opts['goal'], persona=ai_opts['persona'],
            context=ai_opts['context'], temperature=ai_opts['temperature'],
            model=ai_opts['model'],
        )

    def tools_entry(self, children):
        # A granted tool is either an ai builtin (mioai.X) or a connector
        # operation reference (Connector.operation -> DottedName).
        from mohio_ast import DottedName
        for c in children:
            if isinstance(c, Token) and c.type == 'MIOAI_REF':
                return str(c)
            if isinstance(c, DottedName):
                return ".".join(c.parts)
        return None

    def tools_block(self, children):
        from mohio_ast import ToolsBlock
        return ToolsBlock(grants=[c for c in children if isinstance(c, str)])
    def languages_block(self, children):
        # LOCK (languages-declaration-2026-08-07): this is a REAL feature (a langmap
        # declaration on a journey), NOT unbuilt -- do not fail-loud-as-unbuilt here.
        # BATCH8 (T1-SILENT-SWEEP) previously routed this through NotBuiltService; that
        # was wrong and is corrected here. `languages_body` has no transformer method of
        # its own, so each occurrence survives as a raw `Tree('languages_body', [...])`
        # -- the KW token (CURRENT_KW/SUPPORTED_KW/DEPLOY_KW/PLANNED_KW/PRIMARY_KW)
        # identifies which field it's for; `lang_code` is already resolved to a plain
        # string by the time we see it. A `languages_body` that matched `map_block`/
        # `custom_block` instead carries no KW token -- those two rules return a bare
        # list of their own entries (map_entry/custom_entry, themselves still raw Lark
        # trees -- a separate, pre-existing gap in THAT sub-feature, not fixed here);
        # captured into `maps` as-is for a future consumer to read.
        from mohio_ast import LanguagesBlock
        current = deploy = ""
        supported, planned, maps = [], [], []
        # ONE CURRENT LANGUAGE, ONE DEPLOY LANGUAGE (the last-wins sweep, 2026-11-17): each was kept
        # from its last line. `supported` and `planned` add up and stay repeatable.
        _one = []
        for c in children:
            if hasattr(c, 'data') and c.data == 'languages_body':
                _t = next((x for x in c.children if isinstance(x, Token)), None)
                if _t is not None and _t.type in ('CURRENT_KW', 'PRIMARY_KW', 'DEPLOY_KW'):
                    _one.append(('deploy' if _t.type == 'DEPLOY_KW' else 'current', _line(_t)))
        _refuse_repeated_line("this `languages` block", _one)
        for c in children:
            if isinstance(c, Closer):
                continue
            if not (hasattr(c, 'data') and c.data == 'languages_body'):
                continue
            tok = next((x for x in c.children if isinstance(x, Token)), None)
            # Token is a str subclass in Lark -- excluding Token here is required, not
            # cosmetic, or the KW token itself (always first) is picked up as codes[0].
            codes = [x for x in c.children if isinstance(x, str) and not isinstance(x, Token)]
            if tok is None:
                maps.extend(c.children)
            elif tok.type in ('CURRENT_KW', 'PRIMARY_KW'):
                if codes: current = codes[0]
            elif tok.type == 'SUPPORTED_KW':
                supported.extend(codes)
            elif tok.type == 'DEPLOY_KW':
                if codes: deploy = codes[0]
            elif tok.type == 'PLANNED_KW':
                planned.extend(codes)
        return LanguagesBlock(current=current, supported=supported, deploy=deploy,
                              planned=planned, maps=maps)

    def enterprise_block(self, children):
        # The lock (journey-newest-decisions-2026-08-07) marks `enterprise` NOT fully
        # built / possibly outdated -- unlike languages_block above, this one keeps
        # failing loud (see _exec_EnterpriseBlock), but with honest wording ("not fully
        # built / under review", never "not built in this release" -- this is a real,
        # partially-specified design under review, not a simple deferral). Builds a
        # real EnterpriseBlock node (key_ref/tier, matching the grammar's own docstring)
        # so the fail-loud message can be specific and so the declaration is at least
        # inspectable, rather than routing through the generic NotBuiltService stub.
        # `enterprise_body` has no transformer method of its own (same shape as
        # languages_body above), so each occurrence survives as a raw
        # `Tree('enterprise_body', [...])` -- walk into it for the ENV_REF/NAME token
        # (verified live: a top-level token scan misses these entirely, since they are
        # nested one level down, not direct children of enterprise_block).
        from mohio_ast import EnterpriseBlock
        key_ref = ""
        tier = ""
        for c in children:
            if not (hasattr(c, 'data') and c.data == 'enterprise_body'):
                continue
            tok = next((x for x in c.children if isinstance(x, Token)), None)
            if tok is None:
                continue
            if tok.type == 'ENV_REF':
                key_ref = str(tok)
            elif tok.type == 'NAME':
                tier = str(tok)
        return EnterpriseBlock(key_ref=key_ref, tier=tier)

    def view_decl(self, children):
        from mohio_ast import ViewDecl
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        return ViewDecl(name=str(name_tok) if name_tok else "")

    def template_decl(self, children):
        """A named email or document (T1-TEMPLATE). Each line is kept RAW: the subject and body are
        text whose {{ }} slots fill at send from the injected values, never here, where nothing has
        been injected yet. A line written twice refuses, since one of the two would silently lose."""
        from mohio_ast import TemplateDecl
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        name = str(name_tok) if name_tok else ""
        decl = TemplateDecl(name=name, line=_line(name_tok) or 0)
        seen = {}
        def once(word, line):
            if word in seen:
                raise MohioCompileError(
                    f"template `{name}` says `{word}` twice (lines {seen[word]} and {line}), and only "
                    f"one can be used, so the other would be silently ignored. Remove one of the two `{word}` lines.",
                    line=line, code="template_line_repeated")
            seen[word] = line
        for c in children:
            if not isinstance(c, Tree):
                continue
            ln = _line(c) or decl.line
            kind = c.data
            if kind == 'template_line':
                vp = next((k for k in c.children if _is_tree(k, 'view_param')), None)
                if vp is None or any(_is_tree(k, 'display_block') for k in vp.children):
                    raise MohioCompileError(
                        f"template `{name}` has a `display` block, which belongs to a `view` (a piece of "
                        f"a page). A template is a message: give it `body \"...\"`, or `html \"file\"` "
                        f"and `text \"file\"`, for example:\n"
                        f"    template {name}\n        subject \"Hello {{{{ member.first_name }}}}\"\n"
                        f"        body \"Hi {{{{ member.first_name }}}}\"\n    template: done",
                        line=ln, code="template_display_block")
                toks = [k for k in vp.children if isinstance(k, Token)]
                slot = str(toks[0])
                tn = next((k for k in vp.children if _is_tree(k, 'type_name')), None)
                tname = str(tn.children[0]) if tn is not None and tn.children else ''
                mode_tok = next((k for k in toks[1:] if k.type in ('REQUIRED', 'OPTIONAL', 'DEFAULT')), None)
                mode = str(mode_tok.type).lower() if mode_tok is not None else 'required'
                default = next((k for k in vp.children
                                if not isinstance(k, Token) and not _is_tree(k, 'type_name')), None)
                once(f"slot {slot}", ln)
                decl.params.append((slot, tname, mode, default))
                continue
            word = {'template_subject': 'subject', 'template_from': 'from',
                    'template_reply_to': 'reply to', 'template_html': 'html',
                    'template_text': 'text', 'template_body': 'body'}.get(kind)
            if word is None:
                continue
            once(word, ln)
            strs = [k for k in c.children if isinstance(k, Token) and k.type == 'STRING']
            vals = [k for k in c.children if not isinstance(k, Token)]
            if kind == 'template_subject':   decl.subject = _unquote(strs[0])
            elif kind == 'template_body':    decl.text_body = _unquote(strs[0])
            elif kind == 'template_html':    decl.html_path = _unquote(strs[0])
            elif kind == 'template_text':    decl.text_path = _unquote(strs[0])
            elif kind == 'template_reply_to': decl.reply_to = vals[0] if vals else None
            elif kind == 'template_from':
                decl.from_ = vals[0] if vals else None
                decl.from_name = _unquote(strs[-1]) if strs else None
        if decl.text_body is not None and decl.text_path is not None:
            raise MohioCompileError(
                f"template `{name}` has both `body` and a `text` file, two plain-text versions of one "
                f"message, and only one can be sent. Remove one: use `body` for a short message or `text` "
                f"for a file; `html` is the one that goes alongside either.",
                line=decl.line, code="template_two_text_bodies")
        if decl.text_body is None and decl.text_path is None and decl.html_path is None:
            raise MohioCompileError(
                f"template `{name}` has nothing to send: it needs a `body`, an `html` file or a `text` "
                f"file. For example:\n    template {name}\n        subject \"Hello\"\n"
                f"        body \"Hi {{{{ member.first_name }}}}\"\n    template: done",
                line=decl.line, code="template_nothing_to_send")
        return decl

    def miotest_decl(self, children):
        from mohio_ast import MiotestDecl
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        return MiotestDecl(name=str(name_tok) if name_tok else "")

    def it_block(self, children):
        """`it "description" / ... / it: done` -- a named test case and ITS BODY.

        THE BODY USED TO BE DROPPED HERE. Only the description was kept, so every statement and
        every `expect` inside an `it` block was discarded at transform time and the interpreter
        never saw them. That is why the construct could parse, check clean, and assert nothing:
        there was nothing left to assert with.
        """
        from mohio_ast import ItBlock
        desc_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'STRING'), None)
        self._validate_closer('it', children, _line(desc_tok))
        modes = []
        for c in children:
            if _is_tree(c, 'name_list'):
                modes = [str(x) for x in getattr(c, 'children', []) if x is not None]
        # The closer is a Closer NODE by this point, not a Tree: filter it by type or it leaks
        # into the body and trips the stray-closer scanner (the miotest_block idiom).
        body = [c for c in children
                if not isinstance(c, Token)
                and type(c).__name__ != 'Closer'
                and not _is_tree(c, 'closer')
                and not _is_tree(c, 'name_list')]
        return ItBlock(description=str(desc_tok).strip('"') if desc_tok else "",
                       modes=modes, body=body)

    # ── expect ─────────────────────────────────────────────────────────────────────────
    # The forms this build EVALUATES each have a grammar alias, so the comparison that was
    # written is knowable here. Everything else lands in `expect_body` below and is refused at
    # run time rather than counted as a pass.

    def _expect(self, kind, children):
        """One assertion, with its operands turned into nodes the evaluator can read.

        SOME ALTERNATIVES CARRY A `value_expr`, which is already a node by the time this runs, and
        others carry a bare STRING or NUMBER token, which is not. Passing a raw token through
        meant the evaluator compared rows against `Token('STRING', '"Ada"')`, quotes included, so
        the assertion could not hold even when the value was there. Converting here keeps that
        difference out of every branch that reads an operand.
        """
        from mohio_ast import ExpectStmt, Literal

        def _node(c):
            if isinstance(c, Token):
                if c.type == 'STRING':
                    return Literal(value=str(c)[1:-1], literal_type='string')
                if c.type == 'NUMBER':
                    _t = str(c)
                    from decimal import Decimal as _Dp
                    return Literal(value=(_Dp(_t) if '.' in _t else int(_t)),   # exact
                                   literal_type='number')
                return Literal(value=str(c), literal_type='string')
            return c

        vals = [c for c in children if not isinstance(c, Token) or c.type not in ('EXPECT',)]
        target = vals[0] if vals else None
        value = _node(vals[1]) if len(vals) > 1 else None
        return ExpectStmt(kind=kind, target=target, value=value)

    def expect_is(self, children):        return self._expect('is', children)
    def expect_is_not(self, children):    return self._expect('is_not', children)
    def expect_above(self, children):     return self._expect('above', children)
    def expect_below(self, children):     return self._expect('below', children)
    def expect_contains(self, children):  return self._expect('contains', children)

    def expect_fallback_used(self, children):
        from mohio_ast import ExpectStmt
        return ExpectStmt(kind='fallback_used')

    def expect_human_review(self, children):
        from mohio_ast import ExpectStmt
        return ExpectStmt(kind='human_review')

    # EVERY REMAINING EXPECT FORM, named so the runner can say which one it met. A form with
    # no handler here arrives as 'unsupported', which reads as an oversight in the runner
    # rather than as a deferral somebody decided on and explained.
    def expect_matches(self, children):
        return self._expect('matches', children)
    def expect_email_sent(self, children):
        return self._expect('email_sent', children)
    def expect_no_email(self, children):
        return self._expect('no_email', children)
    def expect_page(self, children):
        return self._expect('page', children)
    def expect_page_snapshot(self, children):
        return self._expect('page_snapshot', children)
    def expect_file(self, children):
        return self._expect('file', children)
    def expect_no_file(self, children):
        return self._expect('no_file', children)
    def expect_log_entry(self, children):
        return self._expect('log_entry', children)
    def expect_no_log_entry(self, children):
        return self._expect('no_log_entry', children)
    def expect_db_contains(self, children):
        return self._expect('db_contains', children)
    def expect_database_queried(self, children):
        return self._expect('database_queried', children)

    def expect_database_not_queried(self, children):
        # A SEPARATE KIND, so the negation survives the trip through the tree. It shared an
        # alias with the positive form, and both of its keywords are filtered, so the two
        # assertions were indistinguishable by the time anything could read them.
        return self._expect('database_not_queried', children)
    def expect_cache_hit(self, children):
        return self._expect('cache_hit', children)
    def expect_received(self, children):
        return self._expect('received', children)
    def expect_response(self, children):
        return self._expect('response', children)
    def expect_and(self, children):
        return self._expect('and', children)

    def expect_body(self, children):
        """Every expect form this build does not evaluate yet.

        CARRIED, NOT DROPPED, and refused at run rather than here. A test file may legitimately
        contain a form that is not wired, and the right answer is for THAT ASSERTION to fail
        loudly when the suite runs, naming itself. Dropping it would make the test pass with one
        fewer assertion than it was written with, which is the precise failure this whole unit
        exists to remove.
        """
        from mohio_ast import ExpectStmt
        return ExpectStmt(kind='unsupported',
                          source=" ".join(str(c) for c in children if isinstance(c, Token))[:120])

    def it_body(self, children):
        """One statement inside an `it` block, unwrapped.

        The rule has exactly one child per alternative, and leaving the Tree wrapper on would
        hand the executor a parse node where it expects a statement.
        """
        return children[0] if len(children) == 1 else children

    def expect_stmt(self, children):
        from mohio_ast import ExpectStmt
        for c in children:
            if type(c).__name__ == 'ExpectStmt':
                return c
        return ExpectStmt(kind='unsupported', source='expect')

    def replace_entry(self, children):
        return children  # handled in replace_block

    def time_group_clause(self, children):
        """`by day` / `by merchant` / `by merchant by day`.

        This returned None outright, with a comment saying the grouping was handled by the
        find_body context. It was not: the bucket was discarded, so `by hour` and `by year`
        compiled identically and a report grouped by year behaved exactly like one grouped by
        hour. That produces plausible-looking numbers, which is harder to notice than a crash.
        """
        bucket = next((c for c in children
                       if isinstance(c, str)
                       and c in ('hour', 'day', 'week', 'month', 'quarter', 'year')), None)
        field = next((str(c) for c in children
                      if isinstance(c, Token) and c.type == 'NAME'), None)
        return ('__time_group__', field, bucket)

    def ignore_stmt(self, children):
        from mohio_ast import IgnoreStmt
        target = next((str(c) for c in children
                       if isinstance(c, Token)
                       and c.type in ('STRING', 'REL_PATH', 'PATH_LIT', 'NAME')), "")
        return IgnoreStmt(target=target.strip('"'))

    def ai_create_block(self, children):
        # NEW form: `ai.create KIND as NAME` -- KIND (ai_create_type) first, NAME (`as NAME`) last.
        # The shared builder already reads the modality from ai_create_type and the name from the NAME
        # token, so the kind-first block needs no special handling here.
        # A KIND THAT IS NOT BUILT REFUSES, NEVER FALLS BACK TO TEXT (Ron's amendment, 2026-10-13):
        # `logic` and `data` parsed and generated plain text, the same as `text`, with nothing said.
        from lark import Token
        _kind = next((c for c in children if isinstance(c, str) and not isinstance(c, Token)
                      and c in ('logic', 'data')), None)
        if _kind:
            _cline = _line(next((c for c in children if isinstance(c, Token)), None))
            _nm = next((str(c) for c in children if isinstance(c, Token) and c.type == 'NAME'), 'result')
            # DEFER-CHECK-MIRRORED: a transform-time refusal, so mio check and mio run both report it.
            raise MohioCompileError(
                f"(T1-AI-CREATE-LOGIC-DATA-KINDS) `ai.create {_kind}` is declared but not built yet: "
                f"a `{_kind}` kind has no generator of its own, and it used to produce plain text "
                f"instead. The built kinds are text, image, audio and video. For generated text, "
                f"write `ai.create text as {_nm}`.", line=_cline)
        return self.ai_create_stmt(children)

    def ai_create_block_retired(self, children):
        # `ai.create NAME returns KIND` -- the retired form (Ron 2026-09-26). Same grammatical shape as
        # the new one with the words meaning the opposite things, so it is refused, not run, with a
        # migration message naming the new spelling. `returns` itself is NOT retired (a task's return
        # type, ai.decide returns, ai.rank returns are all untouched); only ai.create stops borrowing it.
        from lark import Token
        _cline = _line(next((c for c in children if isinstance(c, Token)), None))
        name = next((str(c) for c in children if isinstance(c, Token) and c.type == 'NAME'), 'result')
        tn = _first_tree(children, 'type_name')
        kind = (_token_str(tn) or "").lower() if tn else ""
        if not kind:
            kind = "text"
        raise MohioCompileError(
            f"`ai.create {name} returns {kind}` is retired: ai.create now declares its KIND first and "
            f"binds its NAME last, the way `as` names a thing everywhere else in Mohio.\n"
            f"Write it as:\n"
            f"    ai.create {kind} as {name}\n"
            f"        ...\n"
            f"    ai.create: done\n"
            f"The body is unchanged. (`returns` still declares a task's return type -- only ai.create "
            f"stops using it for a kind.)", line=_cline)

    # The mioai service kinds that ai.create will grow (Ron 2026-09-26): a KIND in the position
    # image/video occupy, arriving with mioai, taking its own attributes and returning several named
    # parts. Not built here (that is a design session, see BUILD-LANE-DEFERRALS.md); this only makes
    # the refusal READ as declared-and-not-built rather than as a generic parse error. Extend this set
    # as mioai kinds are designed; a word NOT in it is treated as a genuinely wrong kind.
    _PLANNED_MIOAI_KINDS = {'story'}
    _BUILT_AI_CREATE_KINDS = ('text', 'image', 'video', 'audio', 'logic', 'data')

    def ai_create_block_unknown_kind(self, children):
        # `ai.create <word> ...` where <word> is not one of the built modality tokens. Two outcomes,
        # and the difference is the one the refusals chapter draws: a PLANNED mioai kind (`story`) is
        # real and not here yet, so it refuses as declared-and-not-built, arriving with mioai; anything
        # else is a mistake, so it refuses naming the kinds that exist. Refuse, never run.
        from lark import Token
        _cline = _line(next((c for c in children if isinstance(c, Token)), None))
        kind = next((str(c) for c in children if isinstance(c, Token) and c.type == 'NAME'), '')
        name = ''
        _names = [str(c) for c in children if isinstance(c, Token) and c.type == 'NAME']
        if len(_names) >= 2:
            name = _names[1]          # `ai.create story as article` -> the `as NAME`
        low = kind.lower()
        if low in self._PLANNED_MIOAI_KINDS:
            _as = (" as " + name) if name else ""
            raise MohioCompileError(
                f"`ai.create {kind}` is declared but NOT built yet -- it arrives with mioai, the "
                f"content service, as a kind in the position `image` and `video` occupy, and it will "
                f"take its own attributes (length, style, attribution) and give back several named "
                f"parts. It is real and coming, not a mistake, so today it does nothing.\n"
                f"For now use a built kind, for example:\n"
                f"    ai.create text{_as or ' as article'}\n"
                f"        prompt \"...\"\n"
                f"    ai.create: done\n"
                f"Tracked for the mioai release.", line=_cline)
        raise MohioCompileError(
            f"`ai.create {kind}` is not a kind ai.create can make. The kinds are: "
            f"{', '.join(self._BUILT_AI_CREATE_KINDS)}.\n"
            f"Write the kind first and bind the name last:\n"
            f"    ai.create image as {name or 'picture'}\n"
            f"        prompt \"...\"\n"
            f"    ai.create: done", line=_cline)

    def ai_create_inline_retired(self, children):
        # `ai.create [NAME] KIND` inline (FAC-23): the modality word was dropped in the transform and it
        # generated text regardless. Refuse it, pointing at the block form, rather than rebuild it.
        from lark import Token
        _cline = _line(next((c for c in children if isinstance(c, Token)), None))
        name = next((str(c) for c in children if isinstance(c, Token) and c.type == 'NAME'), 'result')
        # ai_create_type is already transformed to its string ('image' / 'video' / ...) by the time this
        # runs, so it arrives as a plain string child, not a Tree.
        _kinds = {'text', 'image', 'video', 'audio', 'logic', 'data'}
        kind = next((str(c).lower() for c in children
                     if isinstance(c, str) and str(c).lower() in _kinds), 'text')
        raise MohioCompileError(
            f"`ai.create {name} {kind}` (inline) is retired: the modality word was silently dropped and "
            f"it generated text regardless. Use the block form, KIND first and NAME last:\n"
            f"    ai.create {kind} as {name}\n"
            f"        ...\n"
            f"    ai.create: done", line=_cline)

    def give_back_block_body(self, children):
        from mohio_ast import FieldValue
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        val = next((c for c in children if not isinstance(c, Token)), None)
        if name_tok and val:
            return FieldValue(name=str(name_tok), value=val)
        return None

    def map_block(self, children): return children
    def custom_block(self, children): return children
    def lang_code(self, children): return str(children[0]) if children else ""


    def string_op_stmt(self, children):
        """uppercase member.name / lowercase product.sku / trim / truncate.to N"""
        from mohio_ast import StringOpExpr
        tokens = [c for c in children if isinstance(c, Token)]
        non_tokens = [c for c in children if not isinstance(c, Token)]
        # Determine operation from first token
        op = str(tokens[0]).lower() if tokens else ""
        operand = non_tokens[0] if non_tokens else None
        # Map token types to operation names
        token_map = {
            'UPPERCASE_KW': 'uppercase',
            'LOWERCASE_KW': 'lowercase', 
            'AS_TITLE': 'as.title',
            'AS_SENTENCE': 'as.sentence',
            'TRIM_FRONT': 'trim.front',
            'TRIM_BACK': 'trim.back',
            'REMOVE_WS': 'remove.ws',
            'REMOVE_SPECIAL': 'remove.special',
            'REMOVE_HTML': 'remove.html',
            'TRUNCATE_TO': 'truncate.to',
            'MASK_ALL': 'mask.all',
        }
        if tokens:
            op = token_map.get(tokens[0].type, str(tokens[0]).lower())
        return StringOpExpr(operation=op, operand=operand)


    # ── sec.* — DECLARED, NOT YET BUILT (fail loud, 2026-08-25) ──────────────────────────
    # These five transformed to None, which meant no AST node was produced, nothing reached the
    # interpreter, and the dispatcher's own unknown-node fail-loud was bypassed: the program
    # parsed, ran, did NOTHING, and `mio check` reported "no errors". For a SECURITY primitive
    # that is the worst possible failure -- `sec.headers` promises CSP/HSTS and delivered
    # nothing while reporting success, so the app looked hardened and was not.
    #
    # This is a DEFERRAL, not a resolution: the message says "declared but not yet built" so a
    # reader can tell it apart from "you wrote this wrong", and each is tracked in
    # the living backlog (T1-SEC-PRIMITIVES-UNBUILT).
    #
    # NOT affected, because both are really implemented and must keep working:
    #   * `sec.encrypt`      -- a field tag, enforced through _encrypted_fields at every write.
    #   * `sec.non_critical` -- enforced at validate time via noncritical_status().
    def _sec_unbuilt(self, form, promise):
        raise MohioCompileError(
            f"`{form}` is declared but NOT YET BUILT, so it would do nothing at all. Refusing "
            f"rather than letting a security declaration report success while absent -- "
            f"{promise} is not enforced by this build. Remove it, or enforce that rule another "
            f"way, until it is built (backlog: T1-SEC-PRIMITIVES-UNBUILT).")

    # `redirect "/x"` DECLARED, NOT BUILT (Ron, 2026-09-25, T1-REDIRECT-UNBUILT). It used to parse
    # as an ordinary variable named `redirect` and do nothing -- a silent no-op, the last silent
    # wrong answer on the board. It now has its own statement (grammar) so it can be REFUSED here,
    # loud, for both `mio check` and `mio run`. This is a DEFERRAL: the message says "declared but
    # not built" and points at `jump to`, which already performs the 303 redirect after a POST, so a
    # reader can tell this apart from "you wrote it wrong".
    def redirect_stmt(self, children):
        from lark import Token
        _ln = _line(next((c for c in children if isinstance(c, Token)), None))
        raise MohioCompileError(
            f"Line {_ln}: `redirect` is declared but NOT BUILT, so it would do nothing at all -- "
            f"refusing rather than letting a redirect silently not happen. Use `jump to` for a "
            f"redirect after a POST, which sends the browser to the new address:\n"
            f"    jump to \"/welcome\"\n"
            f"(backlog: T1-REDIRECT-UNBUILT).")

    def sec_classify_block(self, children):
        self._sec_unbuilt('sec.classify', 'data classification / strip-on-output')
    def sec_classify_body(self, children): return None
    def sec_classify_rule(self, children): return None
    def sec_validate_stmt(self, children):
        self._sec_unbuilt('sec.validate', 'input threat validation')
    def sec_threat_list(self, children): return None
    def sec_audit_stmt(self, children):
        self._sec_unbuilt('sec.audit', 'the audit requirement it states')
    def sec_nohardcode_stmt(self, children):
        self._sec_unbuilt('sec.nohardcode', 'the no-hardcoded-secrets rule')
    def sec_headers_block(self, children):
        self._sec_unbuilt('sec.headers', 'the security headers it lists (CSP, HSTS, X-Frame-Options)')
    def sec_header_entry(self, children): return None


    # -- miocookie -- full implementation --------------------------

    def miocookie_get(self, children):
        from mohio_ast import MioCookieGet
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'STRING'), None)
        name = str(name_tok).strip('"') if name_tok else ""
        default_val = next((c for c in children
                            if not isinstance(c, Token)), None)
        return MioCookieGet(name=name, default=default_val)

    # `check miocookie.exists "x"` / `player_session miocookie.get "x" default y` -- the
    # EXPRESSION forms. Same nodes as the statement forms; the interpreter's exec handlers
    # already return a MohioValue, so they work in a value slot as-is.
    def miocookie_exists_expr(self, children):
        return self.miocookie_exists(children)

    def miocookie_get_expr(self, children):
        return self.miocookie_get(children)

    def miocookie_delete(self, children):
        from mohio_ast import MioCookieDelete
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'STRING'), None)
        return MioCookieDelete(name=str(name_tok).strip('"') if name_tok else "")

    def miocookie_exists(self, children):
        from mohio_ast import MioCookieExists
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'STRING'), None)
        return MioCookieExists(name=str(name_tok).strip('"') if name_tok else "")

    # -- miolog ----------------------------------------------------

    def miolog_stmt(self, children):
        from mohio_ast import MioLogStmt
        tok = next((c for c in children if isinstance(c, Token)), None)
        level = str(tok.type).replace('MIOLOG_', '').lower() if tok else 'info'
        val = next((c for c in children if not isinstance(c, Token)), None)
        return MioLogStmt(level=level, value=val)

    # -- miocache --------------------------------------------------

    def miocache_stmt(self, children):
        from mohio_ast import MioCacheStmt
        tok = next((c for c in children if isinstance(c, Token)), None)
        op = str(tok.type).replace('MIOCACHE_', '').lower() if tok else 'get'
        name_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'STRING'), None)
        key = str(name_tok).strip('"') if name_tok else ""
        alias_tok = next((c for c in children
                          if isinstance(c, Token) and c.type == 'NAME'), None)
        alias = str(alias_tok) if alias_tok is not None else ""
        # `for NUMBER time_unit` -- captured, not dropped. It parsed all along and was
        # thrown away here, so `miocache.set "k" v for 10 minutes` cached forever (Q66).
        # `time_unit` is a `!`-prefixed rule, so it keeps its own word.
        _ttl = None
        _unit_node = _first_tree(children, 'time_unit')
        if _unit_node is not None:
            _num = next((c for c in children
                         if isinstance(c, Token) and c.type == 'NUMBER'), None)
            _unit = (_token_str(_unit_node) or '').strip().lower()
            _mult = self._TRY_UNIT_SECONDS.get(_unit)
            if _num is None or not _mult:
                # No silent default here. `... or 'seconds'` would turn a unit this cannot read
                # into SECONDS, so `for 10 hours` would quietly cache for ten seconds -- a
                # wrong lifetime, chosen without saying so. Caught by the silent-shape ratchet
                # on the day it was written, which is the point of the ratchet.
                raise MohioCompileError(
                    "`miocache.set` could not read the expiry `for " + str(_num or '?') + " "
                    + (_unit or '?') + "`." + chr(10) +
                    "    Use one of: " + ", ".join(sorted(set(self._TRY_UNIT_SECONDS))) + ".")
            _ttl = float(str(_num)) * _mult
        # The time_unit tree rides in `children` as a non-Token, so it would otherwise land in
        # `values` and sit behind the real value as a stray operand.
        vals = [c for c in children
                if not isinstance(c, Token) and not _is_tree(c, 'time_unit')]
        return MioCacheStmt(op=op, key=key, values=vals, alias=alias, ttl_seconds=_ttl)

    # -- mio* service stubs (not yet implemented) -----------------
    # miomail_stmt and miohttp_stmt are implemented above
    #
    # Not-built dedicated service rules used to `return None`, which dropped the
    # statement from the AST and let it silently no-op. They now route through
    # _not_built_service so the interpreter fails loud at the point of use, one
    # consistent auditable message. tier='commercial' for licensed managed services
    # (miovault/miotranslate/miosecurity...), 'plain' for not-built-yet.

    def _not_built_service(self, children, default_name, tier="plain", label=""):
        from mohio_ast import NotBuiltService
        tok = next((c for c in children if isinstance(c, Token)), None)
        raw = str(tok) if tok is not None else default_name
        line = getattr(tok, 'line', 0) or 0
        service, _, method = raw.partition('.')
        if not service:
            service = default_name
        return NotBuiltService(service=service, method=method, tier=tier, line=line, label=label)

    def miofile_stmt(self, children):
        from mohio_ast import MiofileStmt
        toks = [c for c in children if isinstance(c, Token)]
        vals = [c for c in children if not isinstance(c, Token)]
        op_tok = toks[0]
        op = str(op_tok).split('.')[-1]          # "miofile.read" -> "read"
        line = getattr(op_tok, 'line', 0) or 0
        alias = ""
        name_toks = [t for t in toks[1:] if getattr(t, 'type', '') == 'NAME']
        if name_toks:
            alias = str(name_toks[0])
        path    = vals[0] if len(vals) > 0 else None
        content = vals[1] if (op == 'write' and len(vals) > 1) else None
        dest    = vals[1] if (op in ('move', 'copy') and len(vals) > 1) else None
        overwrite = any(getattr(t, 'type', '') == 'OVERWRITE' for t in toks)
        return MiofileStmt(op=op, path=path, content=content, dest=dest, alias=alias, line=line,
                           overwrite=overwrite)
    def mioauth_stmt(self, children):   return self._not_built_service(children, "mioauth")
    def mioauth_body(self, children):   return children
    def mioresponse_stmt(self, children): return self._not_built_service(children, "mioresponse")
    def miostream_stmt(self, children): return self._not_built_service(children, "miostream")
    def mioschedule_run(self, children):
        from mohio_ast import RunSchedule
        from lark import Token
        name = next((str(c) for c in children
                     if isinstance(c, Token) and c.type == 'NAME'), "")
        return RunSchedule(name=name)
    def mioimage_stmt(self, children): return self._not_built_service(children, "mioimage")
    def miopublish_stmt(self, children): return self._not_built_service(children, "miopublish")
    def miopublish_body(self, children): return children
    def miopush_stmt(self, children): return self._not_built_service(children, "miopush")
    def miodata_stmt(self, children): return self._not_built_service(children, "miodata")
    def miosys_stmt(self, children): return self._not_built_service(children, "miosys")
    def mioprint_stmt(self, children): return self._not_built_service(children, "mioprint")
    def miograph_stmt(self, children): return self._not_built_service(children, "miograph")
    def miograph_body(self, children): return children
    def miosecurity_stmt(self, children): return self._not_built_service(children, "miosecurity", tier="commercial")
    def miotranslate_stmt(self, children): return self._not_built_service(children, "miotranslate", tier="commercial")
    def miovault_stmt(self, children): return self._not_built_service(children, "miovault", tier="commercial")


    # -- data primitives ------------------------------------------

    def hash_field(self, children): return children

    def check_against_stmt(self, children):
        from mohio_ast import CheckAgainstStmt
        non_toks = [c for c in children if not isinstance(c, Token)]
        value = non_toks[0] if non_toks else None
        stored = non_toks[1] if len(non_toks) > 1 else None
        # Handlers arrive through the shared `result_handlers` rule now (D-sweep 2026-09-02);
        # `check_against_body` is gone, and with it its hand-rolled `otherwise` that built no
        # node and could never run.
        non_toks = self._flatten_result_handlers(non_toks)
        body = []
        for c in non_toks[2:]:
            if isinstance(c, list):
                body.extend(c)
            elif isinstance(c, Closer):
                continue   # block closer -- not a body statement
            else:
                body.append(c)
        return CheckAgainstStmt(value=value, stored=stored, body=body)

    def check_against_missing_closer(self, children):
        """`check X against Y / on.success / ... / on.failure / ...` with no `check: done` --
        the unclosed form RULED retired (Ron, 2026-10-04). This rule only ever matches when no
        closer can be found anywhere for the construct (check_against_stmt, at priority .5,
        always wins whenever one is present and satisfiable), so firing at all means the closer
        is genuinely missing. Without it, Earley has nothing bounding the construct, and
        whatever statement follows in the same scope silently absorbs into the last handler's
        body instead of running as its own statement -- the exact swallowing bug this closer
        was ruled in to close; see tests/test_check_against_statement_swallowing.py."""
        line = next((c.line for c in children if isinstance(c, Token) and getattr(c, 'line', None)), 0)
        raise MohioCompileError(
            f"line {line}: `check ... against` needs its own closer now, the same "
            f"`check: done` every other check block uses. Without one, a statement written "
            f"after it silently disappears into its last on.success/on.failure handler "
            f"instead of running on its own.\n"
            f"    Add the closer:\n"
            f"        check \"...\" against ...\n"
            f"            on.success\n"
            f"                ...\n"
            f"            on.failure\n"
            f"                ...\n"
            f"        check: done",
            line)

    def encode_stmt(self, children):
        from mohio_ast import EncodeStmt
        # The format slot accepts TYPE_NAME as well as NAME (`base64` is both a format name and a
        # reserved type word), so filtering on NAME alone silently dropped the format token and
        # promoted the ALIAS into its place -- a wrong-but-plausible result, not a parse error.
        toks = [c for c in children
                if isinstance(c, Token) and c.type in ('NAME', 'TYPE_NAME')]
        fmt = str(toks[0]) if toks else "base64"
        alias = str(toks[1]) if len(toks) > 1 else ""
        val = next((c for c in children if not isinstance(c, Token)), None)
        return EncodeStmt(value=val, format=fmt, alias=alias)

    def decode_stmt(self, children):
        from mohio_ast import DecodeStmt
        # Same as encode_stmt above: the format slot takes TYPE_NAME too.
        toks = [c for c in children
                if isinstance(c, Token) and c.type in ('NAME', 'TYPE_NAME')]
        fmt = str(toks[0]) if toks else "base64"
        alias = str(toks[1]) if len(toks) > 1 else ""
        val = next((c for c in children if not isinstance(c, Token)), None)
        return DecodeStmt(value=val, format=fmt, alias=alias)

    def parse_stmt(self, children):
        from mohio_ast import ParseStmt
        val = next((c for c in children if not isinstance(c, Token)
                    and not _is_tree(c, 'type_name')), None)
        type_node = _first_tree(children, 'type_name')
        type_name = _token_str(type_node) if type_node else "text"
        alias_tok = next((c for c in children if isinstance(c, Token)
                          and c.type == 'NAME'), None)
        return ParseStmt(value=val, type_name=type_name,
                         alias=str(alias_tok) if alias_tok else "")

    def math_func_stmt(self, children):
        from mohio_ast import MathFuncStmt
        func_tok = next((c for c in children if isinstance(c, Token)
                         and c.type in ('ABSOLUTE_KW', 'MINIMUM_KW', 'MAXIMUM_KW',
                                        'AVERAGE', 'SUM_KW', 'PERCENTAGE_KW')), None)
        func = str(func_tok.type).lower().replace('_kw', '') if func_tok else "absolute"
        values = [c for c in children if not isinstance(c, Token)]
        alias_tok = next((c for c in reversed(children) if isinstance(c, Token)
                          and c.type == 'NAME'), None)
        return MathFuncStmt(
            func=func,
            value=values[0] if values else None,
            value2=values[1] if len(values) > 1 else None,
            alias=str(alias_tok) if alias_tok else "")

    def app_config_block(self, children):
        # T1-APP-CONFIG-BLOCK / T1-APP-CONFIG-SILENT-SETTINGS: one message for every form of the block.
        from mohio_reachability import app_config_refusal, APP_CONFIG_FIX
        _cl = _line(next((c for c in children if isinstance(c, Token)), None))
        raise MohioCompileError(app_config_refusal(_cl, 'app config') + ".\n" + APP_CONFIG_FIX, line=_cl)
        from mohio_ast import AppConfigBlock
        body = [c for c in children if not isinstance(c, Token)]
        return AppConfigBlock(body=body)

    def app_config_body(self, children): return children

    def mioschedule_decl(self, children):
        from mohio_ast import MioScheduleDecl
        name_tok = next((c for c in children if isinstance(c, Token)
                         and c.type == 'NAME'), None)
        body = [c for c in children if not isinstance(c, Token)
                and not _is_tree(c, 'closer') and not isinstance(c, Closer)]
        return MioScheduleDecl(name=str(name_tok) if name_tok else "", body=body)

    def mioschedule_stmt(self, children):
        """The BARE scheduling statements are declared but not built. Refuse at check time.

        `mioschedule.every`, `.at`, `.in` and `.cancel` parse, and there was no handler for them
        at all, so they transformed into a raw tree that reached the interpreter and died there
        on the generic no-executor guard. That guard is real and the program did stop, so this
        was never silent at RUN time. What was wrong is that `mio check` reported the file clean:
        the compiler could see perfectly well that nothing would run this, and said nothing until
        the program was already running.

        Compile-time refusal is the standing rule wherever the compiler can see the construct, so
        it now refuses here, and the message says declared-but-not-built rather than invalid,
        because those are different situations and the reader has to be able to tell which one
        they hit. Tracked in the project backlog as `mioschedule` scheduling statements.

        The mioschedule DECLARATION block (`mioschedule NAME / every 1 day / run task`) is a
        different rule, is built, and is untouched: it registers a schedule for an external
        driver. It does not start a timer on its own, which is why it is not offered here as a
        drop-in replacement.
        """
        kw = next((str(c) for c in children if isinstance(c, Token)
                   and c.type.startswith('MIOSCHEDULE_')), 'mioschedule')
        ln = next((_line(c) for c in children if isinstance(c, Token)), 0)
        raise MohioCompileError(
            f"`{kw}` is declared but not yet built, so nothing would run it.\n"
            f"The scheduling statements parse and no part of the compiler executes them, so a "
            f"program using one would reach this line and stop.\n"
            f"A repeating job can be DECLARED today with a `mioschedule` block:\n"
            f"    mioschedule nightly\n"
            f"        every 1 day\n"
            f"        run sweep\n"
            f"    mioschedule: done\n"
            f"That registers the schedule for an external driver to run. It does not start a "
            f"timer by itself.", line=ln)

    def mioschedule_body(self, children): return children

    # THE FIVE BODY LINES THAT MEAN DIFFERENT THINGS. Each keeps what it was, because the
    # keyword that said so is filtered out of the tree and a bare DurationExpr cannot be
    # told from another one. `_schedule_tasks` reads clauses looking for a task name and
    # ignores everything else, so wrapping these changes nothing it does today and leaves
    # the cadence work something to read when it is built.
    def _sched_clause(self, kind, children):
        from mohio_ast import MioScheduleClause
        values = [c for c in children if not isinstance(c, Token)]
        return MioScheduleClause(kind=kind, value=values[0] if values else None,
                                 extras=values[1:])

    def sched_every(self, children): return self._sched_clause('every', children)
    def sched_in(self, children):    return self._sched_clause('in', children)
    def sched_for(self, children):   return self._sched_clause('for', children)
    def sched_start(self, children): return self._sched_clause('start', children)
    def sched_end(self, children):   return self._sched_clause('end', children)
    def script_section(self, children): return None
    def script_body(self, children): return children
    def style_section(self, children): return None
    def style_body(self, children): return children
    def page_script_style(self, children): return None


    # -- service declaration transformers -------------------------

    def miomail_decl(self, children): return None
    def miomail_with_body(self, children): return children
    def miomail_sender_body(self, children): return children
    def miomail_sender_ref(self, children): return children

    def mioauth_decl(self, children): return self._not_built_service(children, "mioauth")
    def mioauth_provider_body(self, children): return children
    def mioauth_password_body(self, children): return children
    def mioauth_mfa_body(self, children): return children
    def mioauth_jwt_body(self, children): return children
    def mioauth_apikey_body(self, children): return children
    def mioauth_apikey_sub_body(self, children): return children
    def mioauth_ldap_body(self, children): return children

    def miofile_decl(self, children):
        from mohio_ast import MiofileDecl
        zones = [c for c in children if isinstance(c, dict) and 'kind' in c]
        line = next((getattr(c, 'line', 0) for c in children if isinstance(c, Token)), 0)
        # ONE AREA PER NAME (the last-wins sweep, 2026-11-17): two areas `as media` both registered,
        # and the name reached only the last one.
        _refuse_repeated_line("this `miofile` block",
                              [(f"as {z['name']}", z.get('line', 0) or line) for z in zones if z.get('name')])
        return MiofileDecl(zones=zones, line=line)

    def miofile_decl_body(self, children):
        _kw = {'local', 'temp', 'cloud'}
        kind = next((str(c) for c in children
                     if isinstance(c, Token) and str(c) in _kw), None)
        names = [str(c) for c in children
                 if isinstance(c, Token) and getattr(c, 'type', '') == 'NAME']
        paths = [str(c) for c in children
                 if isinstance(c, Token) and getattr(c, 'type', '') in ('REL_PATH', 'PATH_LIT', 'STRING')]
        policies = [c for c in children if isinstance(c, dict) and 'policy' in c]
        # A cloud area's connection settings, kept beside its policies rather than mixed in with
        # them: they answer different questions, and only one of the two governs what may be
        # stored.
        _settings = [c for c in children if isinstance(c, dict) and 'setting' in c]
        _area_line = next((_line(c) for c in children if isinstance(c, Token)), 0)
        # ONE OF EACH SETTING (the last-wins sweep, 2026-11-17): the dict kept the last `bucket`.
        _refuse_repeated_line(f"the `{names[0] if names else kind}` area",
                              [(s['setting'], _line(s['value']) if isinstance(s.get('value'), Token) else _area_line)
                               for s in _settings])
        settings = {c['setting']: c for c in _settings}
        return {'kind': kind, 'name': (names[0] if names else None), 'line': _area_line,
                'path': (paths[0] if paths else None), 'policies': policies,
                'settings': settings}

    def miofile_policy(self, children):
        _kw = {'accept', 'all', 'except', 'max', 'size', 'expires', 'clean', 'using', 'in', 'after'}
        policy = next((str(c) for c in children
                       if isinstance(c, Token) and str(c) in ('accept', 'max', 'expires', 'clean')), None)
        parts = [c for c in children
                 if not (isinstance(c, Token) and str(c) in _kw)]
        return {'policy': policy, 'parts': parts}

    def miofile_cloud_body(self, children):
        """One line inside a `cloud` area: a connection setting, or a policy it shares with a
        local area.

        THIS RETURNED ITS CHILDREN UNREAD, and everything in a cloud area was thrown away with
        them: the bucket, the region and the endpoint the coder wrote, and `accept` and
        `max size` too, so a cloud area enforced none of the rules the same words enforce on a
        local one. Verified before the fix, on an area declaring all five:

            {'kind': 'cloud', 'name': 'vault', 'path': None, 'policies': []}

        A policy dict is passed straight through so `miofile_decl_body` collects it exactly as it
        collects a local area's, which is what makes `accept` and `max size` mean one thing in
        both places.
        """
        for c in children:
            if isinstance(c, dict) and 'policy' in c:
                return c
        setting = next((str(c).lower() for c in children
                        if isinstance(c, Token)
                        and str(c).lower() in ('bucket', 'region', 'key', 'secret', 'endpoint')),
                       None)
        value = next((c for c in children
                      if isinstance(c, Token) and str(c).lower() != setting), None)
        if setting is None or value is None:
            return children
        return {'setting': setting, 'value': value, 'token_type': getattr(value, 'type', '')}

    # The miolog BLOCK (build ... as, alert) returned None, so it parsed, checked clean and did nothing:
    # an alert rule a coder wrote never fired and said nothing. It refuses now, like its sibling
    # declarations below. The miolog.* STATEMENTS are a different rule and stay built.
    def miolog_decl(self, children): return self._not_built_service(children, "miolog", label="the miolog block")
    def miolog_decl_body(self, children): return children
    def miolog_alert_body(self, children): return children

    def mioimage_decl(self, children): return self._not_built_service(children, "mioimage")
    def mioimage_decl_body(self, children): return children
    def mioimage_preset_body(self, children): return children

    def miopdf_decl(self, children): return self._not_built_service(children, "miopdf")
    def miopdf_with_body(self, children): return children

    # miosearch had NO transformer method at all (verified live, 2026-08-05): it stayed a
    # raw, untransformed Tree, so it fell into scan_unwired's generic "unwired construct"
    # bucket -- a deliberate WARNING for genuinely-scaffolded features, not the ERROR its
    # actual runtime behavior (a real crash, "No executor for 'miosearch_decl'") deserves.
    # Routing it through _not_built_service, exactly like mioimage_decl/miopdf_decl above,
    # moves it into scan_not_built_services' ERROR-level registry instead, matching its
    # siblings and matching what mio run actually does.
    def miosearch_decl(self, children): return self._not_built_service(children, "miosearch")
    def miosearch_body(self, children): return children
    def miosearch_embed_body(self, children): return children

    def load_pack_stmt(self, children): return None

    def apply_body(self, children): return children

    def modify_block(self, children):
        # modify every X in COLLECTION [where COND] / apply X / field value / apply: done
        from mohio_ast import ModifyBlock, FieldValue
        variant = 'all' if any(isinstance(c, Token) and c.type == 'ALL'
                               for c in children) else 'every'
        noun = next((str(c) for c in children
                     if isinstance(c, Token) and c.type == 'NAME'), None)
        collection = None
        condition = None
        field_changes = []
        cond_types = ('Condition', 'AndCondition', 'OrCondition', 'NotCondition')
        for c in children:
            if isinstance(c, (Token, Closer)):
                continue
            cn = type(c).__name__
            if cn in cond_types and condition is None:
                condition = c
            elif isinstance(c, list):            # modify_body -> list holding apply_block trees
                for item in c:
                    if _is_tree(item, 'apply_block'):
                        for ab in item.children:
                            if isinstance(ab, list) and len(ab) >= 2:
                                nm = next((str(t) for t in ab
                                           if isinstance(t, Token) and t.type == 'NAME'), None)
                                val = next((t for t in ab if not isinstance(t, Token)), None)
                                if nm is not None:
                                    field_changes.append(FieldValue(name=nm, value=val))
            elif _is_tree(c, 'apply_block'):
                for ab in c.children:
                    if isinstance(ab, list) and len(ab) >= 2:
                        nm = next((str(t) for t in ab
                                   if isinstance(t, Token) and t.type == 'NAME'), None)
                        val = next((t for t in ab if not isinstance(t, Token)), None)
                        if nm is not None:
                            field_changes.append(FieldValue(name=nm, value=val))
            elif collection is None and cn not in cond_types:
                collection = c
        return ModifyBlock(variant=variant, noun=noun, collection=collection,
                           condition=condition, body=field_changes)
    def modify_body(self, children): return children

    def inject_stmt(self, children):
        # FIX-B8-1 (T1-SILENT-SWEEP-BATCH8): genuinely unbuilt -- no InjectClause executor
        # exists anywhere (grep for _exec_Inject* returns nothing), even though the grammar
        # comment calls this "canonical." `inject ... into ...` used to `return None`, a
        # total silent no-op that never even reached the generic "no executor" fail-loud net
        # -- worse than every other orphan in this batch, since it was discarded before an
        # AST node ever existed. Same NotBuiltService mechanism as languages_block/
        # enterprise_block above.
        from mohio_ast import NotBuiltService
        line = _line(next((c for c in children if isinstance(c, Token)), None))
        return NotBuiltService(service='inject', method='', tier='plain', line=line)


    def sql_block(self, children):
        from mohio_ast import SqlBlock, Closer
        from mohio_pretokenizer import unmark_text
        alias = None
        sql_lines = []
        def gather(node):
            if isinstance(node, Closer):
                return
            if isinstance(node, Token):
                if node.type not in ('SQL_KW', 'SQL', 'DONE', 'DOTTED_CLOSER'):
                    sql_lines.append(str(node))
            elif isinstance(node, list):
                for x in node:
                    gather(x)
            elif hasattr(node, 'children'):
                for x in node.children:
                    gather(x)
        for child in children:
            if isinstance(child, Closer):
                alias = child.as_name
            else:
                gather(child)
        # SAME CAPTURE, SAME LEAK. `sql` gathers raw lines exactly as `show` does, and a
        # first probe appeared to exonerate it -- but that probe had put the dotted name
        # inside single quotes, and the pretokenizer skips quoted text, so it was measuring
        # nothing. Unquoted, `SELECT contact.name FROM messages` pretokenizes to
        # `SELECT __USERVAR__contact.name FROM messages` and the marker would ride into the
        # statement sent to the database. A false exoneration deletes the real suspect, so
        # this one was re-run under the right conditions before being called a sibling.
        sql_text = unmark_text("\n".join(l for l in sql_lines if l.strip()))
        # A `sql` block closes with `sql: done` (or a bare `done`), never another block's closer: a
        # borrowed closer is how a raw block runs past its end (HC-120 family).
        _kw = next((c for c in children if isinstance(c, Token) and c.type in ('SQL_KW', 'SQL')), None)
        if _kw is not None and any(isinstance(c, Closer) for c in children):
            self._validate_closer('sql', children, _line(_kw))
        return SqlBlock(sql=sql_text, alias=alias)

    def show_block(self, children):
        from mohio_ast import ShowBlock
        from mohio_pretokenizer import unmark_text
        # Gather raw HTML lines from raw_show_content (mirrors sql_block).
        html_lines = []
        html_at = []        # the source line of each entry in html_lines, kept in step with it
        for child in children:
            if _is_tree(child, 'raw_show_content'):
                for line_tree in child.children:
                    if _is_tree(line_tree, 'raw_show_line'):
                        for tok in line_tree.children:
                            html_lines.append(str(tok))
                            html_at.append(getattr(tok, 'line', None))
                    elif isinstance(line_tree, Token):
                        html_lines.append(str(line_tree))
                        html_at.append(getattr(line_tree, 'line', None))
            # RENDER_KIND is the container's NAME (`render scripts`), not content. It was not
            # excluded here, so the literal word `scripts` was gathered as an HTML line and
            # served inside <body> -- visible on the page, in every scripts render.
            elif isinstance(child, Token) and child.type not in (
                    'SHOW', 'RENDER', 'DONE', 'DOTTED_CLOSER', 'RENDER_KIND', 'RENDER_CLOSER'):
                html_lines.append(str(child))
                html_at.append(getattr(child, 'line', None))
        # UNDO THE PRETOKENIZER MARK BEFORE THE BODY BECOMES TEXT. A raw markup line is
        # captured verbatim, and the pretokenizer had already welded a dotted user name
        # inside it into `__USERVAR__contact.name` -- so the marker rode all the way to
        # `_interpolate_output`, which split on the dot and looked up a variable literally
        # called `__USERVAR__contact`. `examples/contact.mho`, a copyable reference example,
        # answered a real POST with `unknown_variable: {{ __USERVAR__contact.name }}` because
        # of it. Verified by running, not by reading: `show "{{ contact.name }}"` in the same
        # handler worked, because a STRING literal is never marked, while the render body two
        # lines below it failed.
        html_text = unmark_text("\n".join(l for l in html_lines if l.strip()))
        # One entry per line of html_text: a kept piece spanning several lines gives each its line.
        body_lines = []
        for _piece, _at in zip(html_lines, html_at):
            if _piece.strip():
                body_lines += [(_at + _k) if _at else None for _k in range(_piece.count('\n') + 1)]
        # A raw `show` block closes with `show: done` (or a bare `done`), never another block's
        # closer. When a block above it left its closer optional, the parser could hand that
        # closer to a `show` inside its handler, so `show "invalid two"` became raw text and every
        # statement after the block became part of the handler (measured 2026-10-06 on two
        # validates in a row). Refusing a borrowed closer makes that misparse loud.
        _show = next((c for c in children if isinstance(c, Token) and c.type == 'SHOW'), None)
        if _show is not None and any(isinstance(c, Closer) for c in children):
            self._validate_closer('show', children, _line(_show))
        return ShowBlock(html=html_text, body_lines=body_lines)

    def render_block(self, children):
        # `render` is the canonical view container; it captures the HTML view the
        # same way `show ... show: done` does and reuses the same executor. Unlike
        # show, render auto-escapes interpolated {{ }} values (HTML context); the
        # developer's literal markup is left as-is. mio.* helpers come in a later slice.
        block = self.show_block(children)
        block.escape = True

        # `render` defaults to HTML. A <script> in an HTML render is not a style problem --
        # it is a live JS escape hatch that the compiler was silently permitting, in a
        # language whose whole claim is that the compiler enforces the rules. So the
        # container must NAME the content: `render scripts`. Then the hatch is explicit,
        # greppable, and enforceable, instead of an accident of raw-HTML passthrough.
        kind_tok = next((c for c in children
                         if isinstance(c, Token) and c.type == 'RENDER_KIND'), None)
        kind = str(kind_tok) if kind_tok else 'html'
        block.kind = kind

        # `render code` shows source, so its body must keep the EXACT whitespace the author typed.
        # The raw-line capture above cannot: the indenter strips leading whitespace before the body
        # is tokenised (`        take name` arrives as `take name`), which is invisible for HTML but
        # destroys a code sample. So rebuild the body from the ORIGINAL source lines by line number,
        # filling blank lines the capture drops, then dedent by the common indent so the snippet
        # reads at its own left margin rather than the render block's.
        if kind == 'code' and self._source_lines:
            render_tok = next((c for c in children
                               if isinstance(c, Token) and c.type == 'RENDER'), None)
            rsc = next((c for c in children if _is_tree(c, 'raw_show_content')), None)
            render_line = getattr(render_tok, 'line', None)
            body_lines = []
            if rsc is not None:
                for lt in rsc.children:
                    toks = lt.children if _is_tree(lt, 'raw_show_line') else [lt]
                    body_lines += [getattr(t, 'line', None) for t in toks]
            body_lines = [n for n in body_lines if n and (render_line is None or n > render_line)]
            if body_lines:
                lo, hi = min(body_lines), max(body_lines)
                raw = [self._source_lines[n - 1] if n - 1 < len(self._source_lines) else ''
                       for n in range(lo, hi + 1)]
                import textwrap as _tw
                block.html = _tw.dedent("\n".join(raw))
                block.body_lines = list(range(lo, hi + 1))   # rebuilt with every line, blank too

        # REFUSE AN UNKNOWN KIND, LOUDLY. Only `html`, `scripts` and `code` are RENDER_KINDs.
        # A word like `render template` does NOT match RENDER_KIND, so the grammar would let it
        # slide onto the render line as the first BODY line and serve it as text -- a non-kind
        # word silently swallowed as content, the worst class this project has. Detected by
        # POSITION: a body line sitting on the SAME source line as `render` was written after
        # `render ` on that line, and a bare identifier there is a mistyped kind, never markup
        # (real markup carries `<`, a space, or a `{{`). Content genuinely meant as body goes on
        # the next line and is untouched.
        if kind_tok is None:
            render_tok = next((c for c in children
                               if isinstance(c, Token) and c.type == 'RENDER'), None)
            rsc = next((c for c in children if _is_tree(c, 'raw_show_content')), None)
            if render_tok is not None and rsc is not None and rsc.children:
                first = rsc.children[0]
                first_toks = first.children if _is_tree(first, 'raw_show_line') else [first]
                first_line = next((getattr(t, 'line', None) for t in first_toks), None)
                first_text = ("".join(str(t) for t in first_toks)).strip()
                import re as _r0
                # A bare word (`render text`) OR the `as` spelling of a non-kind (`render as text`,
                # which the grammar leaves in the body because `text` is not a RENDER_KIND). Both are
                # a mistyped kind on the render line, and both must be refused -- catching one spelling
                # and missing its neighbour is the leak this closes. A real kind via `as`
                # (`render as code`) never reaches here: the grammar consumes it as the kind.
                if (first_line == getattr(render_tok, 'line', None)
                        and _r0.fullmatch(r'(?:as\s+)?[A-Za-z][A-Za-z0-9_]*', first_text)):
                    raise MohioCompileError(
                        "Line %s: `render %s` names a render kind that does not exist. The kinds "
                        "are `html` (the default, a wrapped document), `fragment` (an unwrapped piece "
                        "of a page), `scripts` (a JavaScript container) and `code` (shows source as "
                        "text). Write one of them, or if `%s` is content, "
                        "move it to the next line:\n"
                        "    render\n        %s\n    render: done"
                        % (getattr(render_tok, 'line', '?'), first_text, first_text, first_text),
                        line=getattr(render_tok, 'line', None),
                        code="unknown_render_kind")

        # `render code` shows its body as SOURCE: every character is escaped and served as text,
        # so a `<script>` in it is inert text on the page, not a live hatch. The script refusal
        # exists to stop a LIVE script in markup; it must not fire on a script shown as an example.
        if kind not in ('scripts', 'code'):
            import re as _r
            body = getattr(block, 'html', '') or ''
            if _r.search(r'<\s*script\b', body, _r.I) or _r.search(r'\bon\w+\s*=', body, _r.I):
                raise MohioCompileError(
                    "Script in an HTML render. `render` (and `render html`) is for markup; "
                    "it does not carry JavaScript. Declare the container instead: "
                    "`render scripts` ... `render: done`. Inline event handlers (onclick=...) "
                    "count as script. For behaviour, prefer MioScript "
                    "(`listen for click on #btn`), which is the supported path.",
                    code="script_in_render")
        return block

    def title_decl(self, children):
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        return TitleDecl(text=_mohio_decode_string(str(tok)) if tok else "")

    def describe_decl(self, children):
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        return DescribeDecl(text=_mohio_decode_string(str(tok)) if tok else "")

    def image_decl(self, children):
        tok = next((c for c in children if isinstance(c, Token) and c.type == 'STRING'), None)
        return ImageDecl(text=_mohio_decode_string(str(tok)) if tok else "")

    def save_field(self, children):
        from mohio_ast import FieldValue, ShRef
        # `save to db.d as sh.D` is NOT the alias form -- the grammar's alias slot is
        # `(AS NAME)?`, and `sh.D` is not a NAME. So the line fell through to here and produced
        # a FIELD literally named `as` whose value was a shape reference, which then reached the
        # SQL binder and died as "type 'ShapeDecl' is not supported" -- a confusing error three
        # layers from the mistake, for a line that should never have been accepted.
        # Found 2026-09-02 while measuring `allowed`. Same shape as the B18-1 finding queued for
        # the next run (`email text [pii]` silently becoming a field named `text`): two words on
        # one line producing a bogus field instead of a refusal. Refused here by NAME, at compile
        # time, naming both real forms.
        _toks = [c for c in children if isinstance(c, Token)]
        if _toks and str(_toks[0]).lower() == 'as':
            # `code 5 as date`: a type after a value, not a row alias (RULED by Ron 2026-10-11).
            from mohio_ast import type_after_value_message
            _tav = type_after_value_message(self._source_lines, _line(_toks[0]))
            if _tav:
                raise MohioCompileError(_tav, line=_line(_toks[0]))
            raise MohioCompileError(
                "`as` is not a field name. If you meant to name the saved row, the form is "
                "`save to <table> as <name>` with a plain name, not `sh.<Shape>`. If you meant "
                "to validate the write against a shape, that is not a form this build has -- "
                "declare the shape and write the fields directly. Left as written, this became "
                "a column called `as` holding a shape reference.",
                line=_line(_toks[0]))
        # Grammar: save_field: NAME value_expr            // static:  troll_dead "true"
        #                    | dotted_name _TO value_expr // dynamic: puzzle.flag_set to "true"
        #
        # Discriminate on STRUCTURE, never on the `to` token. `_TO` is underscore-prefixed,
        # which tells Lark to DISCARD it, so the dynamic form's children are
        # [dotted_name, value_expr] with no `to` anywhere. The old check looked for exactly
        # that discarded token (`any(str(t).lower() == 'to' ...)`), so it was ALWAYS False:
        # every dynamic field fell into the static branch, where the NAME lookup found
        # nothing (name='') and the value slot picked up the FIELD NAME node instead of the
        # value -- writing a column named '' holding the field-name text, and discarding the
        # real value entirely, with no error. Structure is unambiguous and cannot rot the
        # same way (verified: static -> [Token(NAME), ...], dynamic -> [DottedName, ...]).
        tokens = [c for c in children if isinstance(c, Token)]
        non_tokens = [c for c in children if not isinstance(c, Token)]
        name_tok = next((t for t in tokens if t.type in _FIELD_NAME_TOKENS), None)
        if name_tok is None:
            # THE LEFT SIDE OF A FIELD LINE IS ALWAYS THE FIELD'S OWN NAME (RULED by Ron 2026-10-08).
            # `name to value` used to read `name` as a VARIABLE and write the column its value named:
            # with a variable `person_key` holding "personal-john", `person_key to "P-100"` made a
            # column called personal-john (the banking app, fa60288). A line that reads as "set
            # person_key" now sets person_key, whatever variables exist; no column name comes from a
            # value. A dotted left side names no single field, so it refuses.
            field_name = non_tokens[0] if non_tokens else None
            value = non_tokens[-1] if len(non_tokens) > 1 else None
            parts = [str(p).replace('__USERVAR__', '') for p in (getattr(field_name, 'parts', None) or [])]
            if len(parts) == 1 and parts[0]:
                return FieldValue(name=parts[0], value=value)
            _shown = '.'.join(parts) if parts else '?'
            raise MohioCompileError(
                f"`{_shown} to ...` names its field with `{_shown}`, and a field line names one field "
                f"in one word: the left side is always the field's own name, never a value read from "
                f"a variable. Write the field you mean, for example `{parts[-1] if parts else 'name'} to "
                f"...` or `{parts[-1] if parts else 'name'} <value>`.",
                line=getattr(field_name, 'line', None))
        value = non_tokens[0] if non_tokens else None
        _refuse_verb_first_adjust(str(name_tok), value, _line(name_tok), 'field')
        return FieldValue(name=str(name_tok), value=value)


    def concat_term(self, children):
        c = children[0] if children else None
        # A bare STRING token still carries its quotes; convert to a clean text
        # Literal so concatenation joins the value, not the quoted token.
        if isinstance(c, Token) and c.type == 'STRING':
            from mohio_ast import Literal
            s = str(c)
            if len(s) >= 2 and s[0] in '"\'' and s[-1] == s[0]:
                s = s[1:-1]
            return Literal(value=s, literal_type='text')
        return c


    def miohttp_stmt(self, children):
        from mohio_ast import MiohttpStmt

        first_tok = next((c for c in children if isinstance(c, Token)), None)
        tok_str = str(first_tok.type).lower() if first_tok else ""
        if "post"   in tok_str: method = "post"
        elif "put"  in tok_str: method = "put"
        elif "delete" in tok_str: method = "delete"
        elif "patch" in tok_str: method = "patch"
        else:                   method = "get"

        # URL is first non-token, non-body child
        url = next((c for c in children
                    if not isinstance(c, Token)
                    and not _is_tree(c, "miohttp_body")
                    and not _is_tree(c, "closer")), None)

        headers = []
        body = auth = None
        alias = ""
        timeout = 30
        declared = []               # (header name, the line as written, line) for the duplicate refusal

        for child in children:
            if not _is_tree(child, "miohttp_body"):
                continue
            toks = [c for c in child.children if isinstance(c, Token)]
            vals = [c for c in child.children if not isinstance(c, Token)]
            key  = str(toks[0]).lower() if toks else ""

            if key == "header":
                # header "Name" value_expr
                hname = str(toks[1]).strip('"') if len(toks) > 1 else ""
                hval  = vals[0] if vals else None
                headers.append((hname, hval))
                declared.append((hname, 'header "%s"' % hname, _line(toks[0])))
            elif key == "body":    body    = vals[0] if vals else None
            elif key == "auth":
                auth = vals[0] if vals else None
                declared.append(("Authorization", "auth", _line(toks[0])))
            elif key == "timeout":
                timeout = _miohttp_timeout_seconds(toks, vals)
            elif key == "as":
                alias = str(toks[1]) if len(toks) > 1 else ""

        _refuse_duplicate_headers(f"miohttp.{method}", declared,
                                  'auth env.API_KEY\n        header "Idempotency-Key" env.ORDER_KEY')
        return MiohttpStmt(
            method=method, url=url, headers=headers,
            body=body, auth=auth, timeout=timeout, alias=alias
        )


def transform(parse_tree, source: str = "") -> Program:
    """
    Transform a Lark parse tree into a Mohio AST Program node.

    Args:
        parse_tree: The tree returned by Lark.parse()
        source:     The original source text (used for error messages)

    Returns:
        Program -- the root AST node

    Raises:
        MohioCloserError   -- closer name mismatch
        MohioZoneError     -- statement in wrong zone
        MohioCompileError  -- other compile-time error
    """
    t = MohioTransformer()
    t.set_source(source)
    try:
        return t.transform(parse_tree)
    except VisitError as ve:
        # Lark wraps any exception raised inside a transformer rule method in a
        # VisitError. Unwrap it so clean compile errors (MohioCompileError,
        # MohioCloserError, ...) surface directly with their own message instead of
        # buried under a VisitError traceback.
        orig = getattr(ve, 'orig_exc', None)
        if orig is not None:
            raise orig
        raise


# --------------------------------------------------------------
# MATH HELPER (module-level — builds MathExpr from math_inner trees)
# Kept at the bottom so it never severs the MohioTransformer class.
# --------------------------------------------------------------
def _build_math(node) -> MathExpr:
    """Recursively build MathExpr from a math_inner tree."""
    if isinstance(node, Tree):
        if node.data == 'math_binop':
            left = _build_math(node.children[0])
            op_token = node.children[1]
            right = _build_math(node.children[2])
            return MathExpr(left=left, op=str(op_token), right=right)
        if node.data == 'math_cmp':
            # A parenthesised comparison: `(score > 100)`. Without this the builder fell through
            # to `return node`, handing a raw Tree to the interpreter, which evaluated the first
            # child -- so `(5 > 2)` became 5 and `(2 > 5)` became 2. A boolean silently turned
            # into a number, and every truthiness test downstream read the wrong thing.
            kids = [c for c in node.children if c is not None]
            op_token = next((c for c in kids if isinstance(c, Token)), None)
            operands = [c for c in kids if not isinstance(c, Token)]
            if op_token is not None and len(operands) >= 2:
                return Condition(left=_build_math(operands[0]),
                                 op=str(op_token),
                                 right=_build_math(operands[1]))
        if node.data == 'math_val':
            return node.children[0] if node.children else None
        if node.data == 'math_inner':
            if len(node.children) == 1:
                return _build_math(node.children[0])
            return _build_math(Tree('math_binop', node.children))
    return node  # already a value node
