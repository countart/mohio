# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""The runtime's closed vocabularies and the pure helpers over them, in a module light enough for
`mio check` to read without loading the interpreter.

Each name here was defined in mohio_interpreter.py and is still reachable there under its old
name, so the runtime and the check-time scans read ONE definition and cannot drift apart. Nothing
here touches a database, a session or a program's values; it is words, sets and patterns.
"""
import re
from decimal import Decimal


_RENDER_EACH_OPEN = re.compile(
    r'^[ \t]*\{\{[ \t]*each[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]+in[ \t]+'
    r'([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)'
    r'(?:[ \t]+take[ \t]+(\d+))?[ \t]*\}\}[ \t\r]*$', re.MULTILINE)
_RENDER_EACH_CLOSE = re.compile(
    r'^[ \t]*\{\{[ \t]*each[ \t]*:[ \t]*done[ \t]*\}\}[ \t\r]*$', re.MULTILINE)


PAGE_FIELDS = frozenset({'current', 'total', 'more', 'count', 'size', 'next', 'prev', 'cursor',
                        # JOINS UNIT 6 (ruled by Ron, 2026-10-03): with.all's paged shape only.
                        # `unmatched` is the one NESTED field (`page.unmatched.count` /
                        # `page.unmatched.start`), resolved by Context.get_dotted's own
                        # one-level-deeper check right after the PAGE_FIELDS membership test
                        # below -- registered here so the membership test itself accepts it.
                        'unmatched', 'kind'})
PAGE_FIELDS_UNMATCHED = frozenset({'count', 'start'})
# THE PROPERTIES THE RUNTIME PUTS ON A LIST A LOOKUP HANDS BACK (`find`, `retrieve.all`), answered
# by the dotted reader (`Context.get_dotted`) from the list itself, never a column of the table:
# `items.count` is a number on every result, 0 on an empty one. One list, so the check-time scans
# and the runtime cannot disagree about what is a built-in and what is a field
# (tests/test_battery_builtin_result_properties_warning.py holds the two together).
LIST_RESULT_PROPERTIES = frozenset({'first', 'last', 'count', 'distinct', 'position', 'pos',
                                    'page', 'unmatched'})
# The retired snake_case spelling -> its replacement, so a program written before the rename
# gets a teaching refusal naming the exact fix, not a silent None or a generic did-you-mean.
PAGE_FIELDS_RETIRED = {
    'has_more': 'more',
    'per_page': 'size',
    'next_cursor': 'cursor',
}


def _page_field_error(sub_key, outer_name):
    """The one message both the runtime intercept (Context.get_dotted) and the check-time
    mirror (mohio_reachability.scan_executor_branch_deferrals) raise for an unrecognized
    `<result>.page.<sub_key>` read -- kept as one function so the two can never drift apart
    on wording. Returns the message string; the caller decides how to raise it (a
    MohioRuntimeError at run, a check-time `err(...)` at check)."""
    if sub_key in PAGE_FIELDS_RETIRED:
        new = PAGE_FIELDS_RETIRED[sub_key]
        return (f"'{outer_name}.page.{sub_key}' is retired -- it was renamed to "
                f"'{outer_name}.page.{new}'. Read '{outer_name}.page.{new}' instead.")
    import difflib as _difflib
    _close = _difflib.get_close_matches(sub_key, sorted(PAGE_FIELDS), n=1)
    _hint = f" Did you mean '{outer_name}.page.{_close[0]}'?" if _close else ""
    return (f"'{sub_key}' is not a known page field on '{outer_name}.page'. Known fields: "
            f"{', '.join(sorted(PAGE_FIELDS))}.{_hint}")


AI_DECIDE_RETURN_TYPES = ('boolean', 'text', 'result',
                          'number', 'decimal', 'integer', 'dec', 'int')
AI_DECIDE_NUMERIC_TYPES = ('number', 'decimal', 'integer', 'dec', 'int')


def _ai_return_type_message(return_type):
    """Why an ai.decide return type is refused, and what to write instead."""
    shown = ', '.join(AI_DECIDE_RETURN_TYPES)
    if str(return_type).startswith('sh.'):
        return (f"ai.decide cannot return a shape yet: `returns {return_type}` is declared but "
                f"the shape-return path is not built.\n"
                f"    It does not fail -- it silently answers `not confident` on every call, "
                f"whatever the inputs, so the decision never actually runs.\n"
                f"    Supported today: {shown}. Return one of those and read the fields you "
                f"need from it.")
    return (f"ai.decide cannot return `{return_type}`.\n"
            f"    Supported today: {shown}.\n"
            f"    An unsupported type used to answer `not confident` on every call rather "
            f"than saying so.")


class Currencies:
    """The currencies a money type may name, with how each displays (symbol, minor-unit places,
    separators). A class, as it was inside the interpreter, so a proof that guards one entry is
    tied to it and goes stale when the table changes."""
    TABLE = {
        'USD': {'symbol': '$', 'places': 2, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'EUR': {'symbol': '€', 'places': 2, 'thousands': '.', 'decimal': ',', 'symbol_before': True},
        'GBP': {'symbol': '£', 'places': 2, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'JPY': {'symbol': '¥', 'places': 0, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'CHF': {'symbol': 'CHF ', 'places': 2, 'thousands': "'", 'decimal': '.', 'symbol_before': True},
        'CAD': {'symbol': '$', 'places': 2, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'AUD': {'symbol': '$', 'places': 2, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'CNY': {'symbol': '¥', 'places': 2, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'HKD': {'symbol': 'HK$', 'places': 2, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'SGD': {'symbol': 'S$', 'places': 2, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'INR': {'symbol': '₹', 'places': 2, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'NZD': {'symbol': 'NZ$', 'places': 2, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'SEK': {'symbol': ' kr', 'places': 2, 'thousands': '\xa0', 'decimal': ',', 'symbol_before': False},
        'NOK': {'symbol': ' kr', 'places': 2, 'thousands': '\xa0', 'decimal': ',', 'symbol_before': False},
        'MXN': {'symbol': '$', 'places': 2, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'BRL': {'symbol': 'R$', 'places': 2, 'thousands': '.', 'decimal': ',', 'symbol_before': True},
        'ZAR': {'symbol': 'R', 'places': 2, 'thousands': '\xa0', 'decimal': '.', 'symbol_before': True},
        'KRW': {'symbol': '₩', 'places': 0, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        # THREE-DECIMAL CURRENCIES (ISO 4217 minor unit 3). The Gulf and North-African dinars are
        # divided into 1000, not 100, so a two-place quantize would silently drop the third digit
        # of every amount (0.001 -> 0.00). places=3 keeps them exact; the symbols use the common
        # ASCII currency abbreviations, before the amount, with the international ',' thousands and
        # '.' decimal that these codes are quoted with in cross-border finance.
        'BHD': {'symbol': 'BD ',  'places': 3, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'KWD': {'symbol': 'KD ',  'places': 3, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'OMR': {'symbol': 'OMR ', 'places': 3, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'JOD': {'symbol': 'JD ',  'places': 3, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'TND': {'symbol': 'DT ',  'places': 3, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'IQD': {'symbol': 'IQD ', 'places': 3, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
        'LYD': {'symbol': 'LD ',  'places': 3, 'thousands': ',', 'decimal': '.', 'symbol_before': True},
    }


CURRENCIES = Currencies.TABLE


# Upload extensions refused outright.
DANGEROUS_UPLOAD_EXT = {
    # Windows executables and installers
    'exe', 'com', 'scr', 'msi', 'msp', 'dll', 'cpl', 'msc', 'appx', 'msix',
    'gadget', 'pif', 'lnk', 'scf', 'inf', 'chm', 'jnlp',
    # Windows shell and scripting
    'bat', 'cmd', 'ps1', 'ps2', 'psc1', 'psc2', 'vbs', 'vbe', 'js', 'jse',
    'wsf', 'wsh', 'sct', 'hta', 'reg',
    # Macro-enabled Office documents and add-ins. The plain formats
    # (docx, xlsx, pptx) cannot carry macros and stay allowed.
    'docm', 'dotm', 'xlsm', 'xltm', 'xlam', 'xlsb', 'pptm', 'potm', 'ppam',
    'ppsm', 'sldm', 'xll', 'wll',
    # Java
    'jar', 'class', 'war',
    # Server-side scripts -- an uploaded one becomes remote code execution
    # the moment anything serves the upload directory.
    'php', 'phtml', 'php3', 'php4', 'php5', 'phar', 'asp', 'aspx', 'jsp',
    'jspx', 'cgi', 'pl',
    # macOS, Linux, mobile executables and packages
    'app', 'dmg', 'pkg', 'command', 'deb', 'rpm', 'run', 'out', 'elf',
    'so', 'dylib', 'apk', 'ipa', 'sh', 'bash', 'zsh', 'csh', 'ksh',
    # Disk images
    'iso', 'img', 'vhd', 'vhdx',
    # Ruled permanently blocked (catalog, 2026-07-22).
    # svg carries script and becomes stored cross-site scripting the moment it is
    # served inline. doc/xls/ppt are the legacy Office formats and can carry
    # macros; the modern docx/xlsx/pptx cannot, and stay allowed.
    'svg', 'doc', 'xls', 'ppt',
    # py/rb are paid-tier only and are not available in the free compiler. An
    # uploaded script is remote code execution the moment anything runs it, so
    # the free tier refuses rather than warns.
    'py', 'rb',
}


# The connection word a dotted source may lead with (`db.users`).
SOURCE_QUALIFIERS = ('db',)


def split_table_ref_parts(raw):
    """(table, column) from a dotted source reference, at any depth: strip a leading connection
    qualifier, then the table is the FIRST remaining segment and anything after it is a column or
    sub-selector (`db.users.email` -> ('users', 'email')). The runtime's `_split_table_ref` adds
    the SQL name check on top; a check-time scan reads a parsed NAME, which already satisfies it.
    Returns (None, None) when nothing resolvable is left."""
    text = str(raw if raw is not None else '').strip()
    marker = '__USERVAR__'
    if text.startswith(marker):
        text = text[len(marker):]
    segs = [s for s in text.split('.') if s]
    if segs and segs[0] in SOURCE_QUALIFIERS:
        segs = segs[1:]
    if not segs:
        return None, None
    return segs[0], ('.'.join(segs[1:]) or None)


def value_matches_type(value_py, type_name):
    """True if a Python value satisfies a declared scalar type (`x as int`). A numeric-looking text
    value does NOT satisfy a number type; None (an unassigned typed value) always satisfies its
    type; an unknown type (a shape reference and so on) is not enforced here and passes."""
    if value_py is None:
        return True
    t = str(type_name).lower().split('.')[0]      # dec.2 -> dec
    if str(type_name).upper() in CURRENCIES:
        return (isinstance(value_py, (int, float, Decimal))
                and not isinstance(value_py, bool))
    if t in ('int', 'integer'):
        return isinstance(value_py, int) and not isinstance(value_py, bool)
    if t in ('dec', 'decimal'):
        return isinstance(value_py, (int, float, Decimal)) and not isinstance(value_py, bool)
    if t in ('text', 'string'):
        return isinstance(value_py, str)
    if t in ('boolean', 'bool'):
        return isinstance(value_py, bool)
    return True      # non-scalar / unknown type: not enforced here


# Built-in provider routing table (shipped as data, not hardcoded): name -> {api_format, base_url,
# env_key}, read once from mohio_data/providers.json. A coder-declared provider overrides a built-in.
_BUILTIN_PROVIDERS_CACHE = None


def load_builtin_providers():
    """The shipped provider table, name -> {api_format, base_url, env_key}. Cached per process."""
    global _BUILTIN_PROVIDERS_CACHE
    if _BUILTIN_PROVIDERS_CACHE is None:
        import json as _json
        import mohio_data
        raw = _json.loads(mohio_data.PROVIDERS_PATH.read_text(encoding="utf-8"))
        _BUILTIN_PROVIDERS_CACHE = {k: v for k, v in raw.items() if not k.startswith("_")}
    return dict(_BUILTIN_PROVIDERS_CACHE)


def builtin_provider_names():
    """The set of built-in provider names, for the check-time unknown-provider refusal."""
    return set(load_builtin_providers().keys())


# ── PUSHDOWN: the where-operations a SQL engine runs natively ────────────────────────────────────
# One source for the runtime (which decides per find what goes into the SQL WHERE) and for `mio
# check` (which names, before anything runs, each filter that will run in Mohio instead). Moved here
# from mohio_interpreter.py unchanged (6.0.4), so the two can never disagree about what pushes.

# The numeric where-operations an SQL engine can run natively once a column is cast to its declared
# number type. Ordering/range only: exact numeric equality (== / !=) is NOT pushed, so the text-vs-REAL
# float question never arises. Datetime operations are not here (datetime stays app-side until
# write-path UTC normalization).
SQL_NUMERIC_PUSHABLE = frozenset({'above', 'below', 'not_above', 'not_below', 'between',
                                  '>', '<', '>=', '<='})

# PUSHDOWN UNIT 3: the text where-operations an SQL engine can run natively on a DECLARED `text`
# column via LIKE/ESCAPE (contains/starts/ends) or a plain comparison (empty/not_empty/is_not).
# contains/starts/ends push as a case-insensitive LIKE -- every engine here supports
# `LOWER(col) LIKE LOWER(?) ESCAPE '\'`, which matches the app-side `_text_predicate`'s own
# `.casefold()` rule for the ASCII case most search text is. It is NOT an exact casefold() match
# for exotic Unicode (German ss and the like) -- an INDEX-DEFEATING CAST, same shape as the
# numeric/datetime casts this project already accepts and records for the typed-storage design,
# recorded here rather than silently assumed identical.
SQL_TEXT_PUSHABLE = frozenset({'contains', 'starts', 'starts_with', 'ends', 'ends_with',
                               'empty', 'not_empty', 'is_not'})

# PUSHDOWN UNIT 4: `match any` (an OR-group of equality pairs) and `no.match` (a NOT-group) push
# down as plain `=`/`!=` comparisons, cast to TEXT the same way a join key already is -- every
# value _row_matches compares with a bare `str(...) ==`/`!=`, never a numeric cast, so the SQL
# equivalent needs none either, regardless of a field's declared type. These are STRUCTURAL
# (a whole block, not a single field+op), so they are gated once per find, not per filter: ALL
# fields across every or_groups/not_groups group must be declared and unencrypted, or NONE of it
# pushes -- a partial push would need to reconcile which rows an app-side group re-filters
# against an already-narrowed SQL result, which is not worth the complexity match-any/no.match's
# own small field count buys back.
SQL_GROUP_PUSHABLE = frozenset({'match_any', 'no_match'})


def pushdown_numeric_kind(type_name):
    """The numeric SQL-cast kind for a declared type, or None when it is not numeric (so not
    pushable): 'int' for integer types, 'decimal' for decimal and currency types and a declared-scale
    decimal (`dec.2`). text, datetime, bool and a loose (None) field all return None and stay app-side.

    A declared-scale decimal was None here, so `find ... where amount is above 5` on a `dec.2` column
    filtered in the app, against the pushdown invariant (T2-FIND-PUSHDOWN-DECLARED-SCALE). The bound is
    placed where the column stores it by `_scale_pushed_bound` (a scaled integer on SQLite, the real
    decimal elsewhere), the same helper an update's guard uses."""
    if not type_name:
        return None
    t = str(type_name).lower()
    if t in ('int', 'integer'):
        return 'int'
    if t in ('dec', 'decimal', 'number', 'num'):
        return 'decimal'
    if t.startswith(('dec.', 'decimal.')):
        return 'decimal'
    if t.upper() in CURRENCIES:
        return 'decimal'
    return None


def guard_numeric_kind(type_name):
    """The numeric SQL-cast kind an update's `only when` and `.decrease` run a declared type with
    (T1-CAS-INEQUALITY-GUARD). The same answer a pushed `find` gets, so the guard and the find compare a
    column one way. Shared by check and run."""
    return pushdown_numeric_kind(type_name)


def pushdown_text_kind(type_name):
    """'text' for a declared text column (pushable), None otherwise -- the text-filter twin
    of `pushdown_numeric_kind`, same reason: a loose (undeclared) field is never pushed, because
    there is no declared type to cast against safely."""
    if not type_name:
        return None
    return 'text' if str(type_name).lower() == 'text' else None


# THE MOMENT WORDS AN SQL ENGINE RUNS ON A DECLARED DATETIME (0z4 slice 3, RULED by Ron 2026-11-20, path (b)).
# A declared datetime is stored in one form, `YYYY-MM-DDTHH:MM:SS.ffffffZ`, fixed width, so its text orders as its
# moments do, and the start check refuses any row in another form. A pushed moment word is that text compared byte
# by byte with its bound placed in the same form, with the bound's whole-day grain applied first, exactly as the
# app-side words apply it (`_row_matches`). MongoDB is not given these yet; there they stay in the app, named.
SQL_MOMENT_PUSHABLE = frozenset({'before', 'after', 'older', 'newer', 'since', 'from', 'not_after',
                                 'not_before', 'between'})


def pushdown_moment_kind(type_name):
    """'moment' for a declared `datetime` column (pushable), None otherwise. A `date` field is not stored in the
    one form, so it stays app-side."""
    if not type_name:
        return None
    return 'moment' if str(type_name).lower() == 'datetime' else None


# THE COMPARISON FORMS A `when` ANSWERS, by the grammar's own `wc_*` names (found 2026-11-17: `when deadline
# is after now` checked clean and answered 500, because the `when` evaluator had no branch for it and
# nothing at check knew). The interpreter's `_match_where_condition` answers exactly these; `mio check`
# refuses a `when` that uses any other (scan_when_form_not_answered), and a structural test fails when
# the grammar has a `wc_*` form in neither set, so a new form cannot check clean and refuse at run.
WHEN_FORMS_ANSWERED = frozenset({
    'wc_is', 'wc_not_is', 'wc_above', 'wc_below', 'wc_not_above', 'wc_not_below', 'wc_between',
    'wc_cmp', 'wc_in_list', 'wc_not_in_list',
    'wc_contains', 'wc_starts', 'wc_starts_with', 'wc_ends', 'wc_ends_with', 'wc_minlen', 'wc_maxlen',
    'wc_empty', 'wc_not_empty', 'wc_is_empty', 'wc_is_not_empty',
    'wc_after', 'wc_before', 'wc_not_after', 'wc_not_before', 'wc_older', 'wc_newer', 'wc_time_in',
})
# Declared in the grammar and not built in a `when`: each refuses at check, naming itself and what to
# write today. `matches` is not built in a `where` either (WHERE_CONDITIONS_NOT_BUILT).
WHEN_FORMS_NOT_BUILT = {
    'wc_above_avg': ('is above average of',
                     'Work the average out first into a value of its own, then compare with it: '
                     '`when score is above typical`, where `typical` holds the average.'),
    'wc_pattern': ('matches',
                   'Test the text with `contains`, `starts.with` or `ends.with`.'),
}
# The `where` conditions a query does not run, by the condition name the transformer gives them.
WHERE_CONDITIONS_NOT_BUILT = {
    'pattern': ('matches', 'Filter the text with `contains`, `starts.with` or `ends.with`.'),
}


# A ROUTE PARAMETER IS WRITTEN THE WAY EVERY OTHER VALUE IS: `{{id}}`, spacing inside stripped, so `{{id}}`
# and `{{ id }}` are one route. THE ONE MATCHER for a route template (T0-FOLDER-ROUTE-PARAM-MATCH, found
# 2026-11-17): a page's own router and a served directory's folder-level selection both match through it,
# so the folder cannot pass over a page whose route the page would answer (it compared literal prefixes,
# and `/api/runs/{{id}}` never matched `/api/runs/some-id`).
PATH_PARAM_SEG = re.compile(r'^\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}$')


def match_path_template(template, actual):
    """Bind a request path against a route template, or None when it does not match.

    SEGMENT FOR SEGMENT, same count. A parameter stands for exactly one segment, so `/t/{{id}}/review`
    answers `/t/42/review` and not `/t/42/extra/review`; a template that swallowed several segments would
    make two routes overlap silently. AN EMPTY SEGMENT IS NOT A MATCH: `/t//review` would otherwise bind
    `id` to nothing and the handler would run with a parameter that looks present and is empty."""
    if not template or not actual:
        return None
    t_segs = str(template).split('/')
    a_segs = str(actual).split('/')
    if len(t_segs) != len(a_segs):
        return None
    params = {}
    for t, a in zip(t_segs, a_segs):
        m = PATH_PARAM_SEG.match(t.strip())
        if m:
            if not a:
                return None
            params[m.group(1)] = a
        elif t != a:
            return None
    return params


def route_shape(path):
    """What a route answers, with each parameter's name left out: two routes of one shape answer exactly
    the same requests, so no rule can say which of two pages owning them should answer."""
    return tuple('{{}}' if PATH_PARAM_SEG.match(s.strip()) else s for s in str(path).split('/'))


def route_specificity(path):
    """Order between two routes that both match a request: a literal segment beats a parameter at the first
    place they differ, so `/runs/new` beats `/runs/{{id}}` and `/x/b/{{y}}` beats `/x/{{id}}/a`."""
    return tuple(0 if PATH_PARAM_SEG.match(s.strip()) else 1 for s in str(path).split('/'))
