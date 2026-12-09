# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""
mohio_transformer.py
Mohio Language -- Parse Tree Validator + Compile-Time Enforcement
Version: 3.8.0 | August 2026 | Particular LLC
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
#   This file is validate()
#   LAYER 1 of 3 -- the RAW PARSE TREE.
#
#   Rules that need tokens, positions, or raw text (a retired keyword is a TOKEN, not a node).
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

from dataclasses import dataclass, field
from mohio_egress import gated_print as print  # noqa: A001,E402 -- every print through the egress gate
from typing import Optional
from lark import Token, Tree
import re, sys


# -- Agent-readable error codes and hint lookup ------------------------------
# -- Reserved word list ------------------------------------------------
from mohio_services import SERVICE_ROOTS

# The mio* half of this set used to be typed out by hand here, and it had drifted from
# the grammar in BOTH directions: it reserved three names that were not services at all
# (so `miosms` was refused as a variable name for a service the grammar had never heard
# of) and it was missing five that were (mioprint, miopublish, miopush, mioresponse,
# miovalidate). It is now DERIVED from the one canonical list in mohio_services.py, and
# tests/test_service_name_reservation.py fails loud if the grammar and that list drift.
MOHIO_RESERVED_EXACT = {
    # Verb/outcome modifier namespaces
    "on", "do", "while",
    # AI primitive namespace
    "ai",
    # Shape type namespace
    "sh",
    # Environment namespace
    "env",
} | set(SERVICE_ROOTS)  # built-in mio namespaces -- exact match only (mio_something is fine)

MOHIO_RESERVED_WHAT = {
    "on":          "verb modifier namespace (on.failure, on.success, on.resolve)",
    "do":          "verb modifier namespace (do.once, do.after, do.unless)",
    "while":       "state modifier namespace (while.active)",
    "ai":          "AI primitive namespace (ai.decide, ai.audit, ai.explain)",
    "sh":          "shape type namespace (sh.ShapeName)",
    "env":         "environment namespace (env.VARIABLE_NAME)",
    "miocookie":   "built-in cookie service (miocookie.set, miocookie.get)",
    "miocache":    "built-in cache service (miocache.set, miocache.get)",
    "miolog":      "built-in logging service (miolog.info, miolog.warn)",
    "miohttp":     "built-in HTTP service (miohttp.get, miohttp.post)",
    "miomail":     "built-in email service (miomail.send)",
    "miofile":     "built-in file service (miofile.read, miofile.write)",
    "mioauth":     "built-in auth service (mioauth.login, mioauth.jwt)",
    "miopdf":      "built-in PDF service (miopdf.from, miopdf.merge)",
    "miotest":     "built-in test service (miotest.unit, miotest.expect)",
    "miosearch":   "built-in search service (miosearch.index, miosearch.query)",
    "mioimage":    "built-in image service (mioimage.resize, mioimage.crop)",
    "mioai":       "built-in AI generation service (mioai.generate, mioai.embed)",
    "miosms":      "built-in SMS service (miosms.send)",
    "miosys":      "built-in system service (miosys.run)",
    "miostream":   "built-in streaming service (miostream.open)",
    "miodata":     "built-in data service (miodata.xml, miodata.csv)",
    "mioenv":      "built-in environment service (mioenv.check)",
    "miograph":    "built-in graph service (miograph.query)",
    "miovault":    "built-in secrets service (miovault.get)",
    "mioschedule": "built-in scheduler (mioschedule.at, mioschedule.every)",
    "mioknow":     "built-in AI memory service (mioknow.recall)",
    "miochain":    "built-in blockchain service (miochain.tx)",
    "mioapp":      "built-in app declaration (mioapp)",
    "miolearn":    "built-in training data capture (miolearn)",
    "miotranslate":"built-in translation service (miotranslate)",
}

HINT_TABLE = {
    "RESERVED_WORD_VARIABLE":    "Use a different name -- this word is reserved for a Mohio built-in. See mohio.io/docs/reserved-words",
    "HARDCODED_CREDENTIAL":       "Replace with env.VARIABLE_NAME. Never hardcode credentials.",
    "MISSING_AGENT_LIMITS":       "Add: limits / max steps 10 / max cost 0.50 / limits: done",
    "SECTOR_VIOLATION":           "Raise confidence to sector floor or add sec.non_critical.",
    "SECURITY_DEBT_UNDOCUMENTED": "Add reason and expires to security: off declaration.",
    "SCHEMA_FIELD_UNKNOWN":       "Check field name against shape. Run mio schema generate.",
    "SCHEMA_TABLE_UNKNOWN":       "Add shape declaration for this table or check spelling.",
    "MIOMAP_FIELD_UNKNOWN":       "Check field exists in source or target shape.",
    "MISSING_FALLBACK":           "Add not confident block inside ai.decide.",
    "MISSING_AUDIT":              "Add ai.audit to [log_name] before not confident block.",
    "AUDIT_ORDER":                "Move ai.audit above the not confident block.",
    "SECTOR_SECURITY_FLOOR":      "Raise security level. sector: financial requires strict.",
    "VISIBILITY_CONFLICT":        "Move authenticated routes into a private section.",
    "TAINT_FLOW":                 "Pass request.body through a shape before using in queries.",
    "MISSING_AGENT_LIMITS":       "Add limits block with max steps and/or max cost.",
    "HARDCODED_SIGNING_KEY":      "Never hardcode a private key. Use miovault for signing. "
                                  "Private keys must never enter application memory.",
    "MISSING_SIGN_VIA":           "Add 'sign via miovault' to miochain.tx.send. "
                                  "All transaction signing must route through miovault.",
    "HARDCODED_CONTRACT_ADDR":    "Use env.CONTRACT_ADDRESS instead of a hardcoded address. "
                                  "Contract addresses belong in environment variables.",
}

# THE DIAGNOSTIC-CODE REGISTRY (BRIEF sector-idempotency-and-diagnostics, Part B, 2026-10-25). One entry per
# stable code in mohio_data/diagnostics.json: its type, its class (advisory or governance), whether a project
# may suppress it, what it says and its fix. The getmohio link a finding prints derives from it, and so does
# the published reference (tools/diagnostics); nothing keeps a second list. test_battery_diagnostics_registry
# fails the build on a code a compiler site names that is missing here, and on an entry no site names.
_DIAGNOSTIC_REGISTRY = []


def diagnostic_registry():
    """The registry, read once. A missing or unreadable file raises: the registry is shipped data, and a
    build without it is broken, not quietly without links."""
    if not _DIAGNOSTIC_REGISTRY:
        import json
        import mohio_data
        _DIAGNOSTIC_REGISTRY.append(json.loads(mohio_data.DIAGNOSTICS_PATH.read_text(encoding="utf-8")))
    return _DIAGNOSTIC_REGISTRY[0]


def diagnostic_entry(code):
    """The registry entry for a code, or None for a finding that carries no registered code."""
    if not code:
        return None
    return diagnostic_registry()["codes"].get(str(code))


def diagnostic_link(code):
    """`getmohio.com/codes/<code>` for a registered code; nothing for any other."""
    if diagnostic_entry(code) is None:
        return ""
    return diagnostic_registry()["link"].format(code=code)

@dataclass
class CompileError:
    message: str
    line:    int
    hint:    str = ""
    code:    str = ""   # structured error code e.g. HARDCODED_CREDENTIAL
    def __str__(self):
        parts = [f"\nLine {self.line} -- {self.message}"]
        if self.hint:
            parts.append(self.hint)
        return "\n".join(parts)
    def to_dict(self):
        import re as _re
        code = self.code or (_re.match(r"([A-Z][A-Z_]{2,}):", self.message) or [None,"ERROR"])[1] if self.message else "ERROR"
        if hasattr(code, 'group'): code = code.group(1)
        return {
            "code":    code,
            "line":    self.line,
            "message": self.message,
            "hint":    self.hint or HINT_TABLE.get(code, ""),
        }

@dataclass
class CompileWarning:
    message: str
    line:    int
    hint:    str = ""
    code:    str = ""
    def __str__(self):
        parts = [f"\nWarning -- Line {self.line} -- {self.message}"]
        if self.hint:
            parts.append(self.hint)
        return "\n".join(parts)
    def to_dict(self):
        import re as _re
        code = self.code or (_re.match(r"([A-Z][A-Z_]{2,}):", self.message) or [None,"WARNING"])[1] if self.message else "WARNING"
        if hasattr(code, 'group'): code = code.group(1)
        return {
            "code":    code,
            "line":    self.line,
            "message": self.message,
            "hint":    self.hint or HINT_TABLE.get(code, ""),
        }

class MohioCompileError(Exception):
    def __init__(self, errors):
        self.errors = errors
        msgs = "\n".join(str(e) for e in errors)
        super().__init__(f"\n{'='*55}\nBuild failed -- {len(errors)} error(s):\n{'='*55}\n{msgs}\n")


@dataclass
class CompileContext:
    sector: Optional[str] = None
    sector_base: str = ""
    sector_full: str = ""
    sector_profile: Optional[object] = None   # loaded SectorProfile
    compliance: list = field(default_factory=list)
    block_stack: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def error(self, msg, line, hint="", code=""):
        self.errors.append(CompileError(msg, line, hint, code))

    def warn(self, msg, line, hint="", code=""):
        self.warnings.append(CompileWarning(msg, line, hint, code))

    def push_block(self, name, line):
        self.block_stack.append((name, line))

    def pop_block(self):
        return self.block_stack.pop() if self.block_stack else ("", 0)

    @property
    def financial(self):
        return self.sector == "financial" or self.sector_base == "financial"

    @property
    def healthcare(self):
        return self.sector == "healthcare" or self.sector_base == "healthcare"

    @property
    def education(self):
        return self.sector == "education" or self.sector_base == "education"

    @property
    def crypto(self):
        return self.sector == "crypto" or self.sector_base == "crypto"

    @property
    def regulated(self):
        # T1-PROFILE-RULES LIMITATION: a sector PROFILE cannot yet carry rules like "an empty request
        # contract is an error", so this keys the fail-closed behaviour to a set of regulated sector
        # NAMES for now, exactly as the financial multi-write warning keys on `financial`. When
        # profiles can carry rules, this moves into the profile and stops being name-keyed.
        return self.sector_base in REGULATED_SECTORS


# The regulated sector names, by their first level (T1-PROFILE-RULES: a profile cannot carry the rule
# yet). One list, read by `ctx.regulated` and by the check scans that key a rule to a regulated sector.
REGULATED_SECTORS = ("financial", "healthcare", "government", "legal", "insurance")


def get_line(node):
    if isinstance(node, Token):
        return node.line or 0
    if hasattr(node, "meta") and hasattr(node.meta, "line"):
        return node.meta.line or 0
    if hasattr(node, "children"):
        for child in node.children:
            ln = get_line(child)
            if ln:
                return ln
    return 0

def first_token(tree, *types):
    if isinstance(tree, Token):
        return tree if (not types or tree.type in types) else None
    if hasattr(tree, "children"):
        for child in tree.children:
            r = first_token(child, *types)
            if r:
                return r
    return None


# A field or identifier NAME may be spelled with a type word (email, date, url, list, image, audio,
# video, file, time), which the lexer tags TYPE_NAME, not NAME -- TYPE_NAME beats NAME. The grammar
# accepts (NAME | TYPE_NAME) in every name slot (shape_field mohio.lark:787, save_field:2051,
# match_pair:3228, and every decl head), so a NAME-only lookup silently DROPS such a name. That was
# T1-SHAPE-EMAIL-FIELD-DROPPED: `_shape_field_names` read a field name with first_token(NAME), missed
# `email`, and the shape's contract lost the field with no error. This is the one place that rule
# lives, mirroring mohio_transformer_ast._FIELD_NAME_TOKENS / _field_name_token; every extractor of a
# field or identifier name goes through it so a type-word name is never dropped again.
_NAME_TOKENS = ('NAME', 'TYPE_NAME')


def field_name_token(tree):
    """The token naming a field or identifier, whether it tokenized as NAME or as a type word."""
    return first_token(tree, *_NAME_TOKENS)

_SECRET_PREFIX = re.compile(
    r'^(?:(?:sk|pk|rk)_(?:live|test)_|ghp_|gho_|ghs_|ghu_|github_pat_|xox[baprs]-|'
    r'AKIA|ASIA|AIza|ya29\.|glpat-)')

# A CREDENTIAL CONTEXT on the same line: a value being hashed (`... using bcrypt`) or assigned
# where the surrounding words say "secret". In that context a 20+ char string is a credential even
# when it reads as words -- a hardcoded PASSPHRASE-password (`correct-horse-battery-staple` fed to
# bcrypt) is still a hardcoded credential, unlike a readable workflow STATE with no such context.
_CRED_CONTEXT = re.compile(
    r'(?:\bhash\b|hashed|_hash\b|\bbcrypt\b|\bscrypt\b|\bargon2\b|\bpbkdf2\b|'
    r'\bpassword\b|\bpasswd\b|\bpassphrase\b|\bsecret\b|\btoken\b|'
    r'\bapi[_-]?key\b|\bapikey\b|\bprivate[_-]?key\b|\bcredential\b)', re.IGNORECASE)


# A name in the code that says the value beside it is a public digest: a commit id, a revision, a
# checksum. Read from the code with its strings blanked, never from the value.
_PUBLIC_DIGEST_NAME = re.compile(r'(commit|revision|\bsha\b|_sha\b|\bsha\d|checksum|digest)', re.IGNORECASE)
# ...and never when a name says secret anywhere in it (`commit_token`, `signing_key`): a part of a
# name is enough to keep the warning.
_SECRETISH_NAME = re.compile(r'(token|secret|passw|key|cred|auth|bearer|session|salt)', re.IGNORECASE)


def _looks_like_secret_literal(s):
    """A 20+ char quoted literal that looks like a real credential, NOT a readable identifier.

    A readable workflow state or HTML id -- `pending_human_approval`, `approved_to_schedule`,
    `treasury-payment-row` -- decomposes into dictionary-ish words and carries no high-entropy run,
    so it is NOT a credential and must not be flagged (Q7, 2026-09-20: the old `{20,}` shape punished
    readable naming, which is backwards for this language). A real API key, token or hash has a
    HIGH-ENTROPY RUN: a maximal letters-and-digits run (no `_`/`-`) of length >= 12 that mixes at
    least one digit with letters -- the shape of a Stripe secret key (sk_live_ or sk_test_ followed
    by a body of 24 or more letters and digits), an AWS access key id (AKIA followed by 16 capitals
    and digits), a hex hash, a base62 token. Well-known key prefixes match outright.
    """
    if _SECRET_PREFIX.match(s):
        return True
    for run in re.findall(r'[A-Za-z0-9]{12,}', s):
        if any(c.isdigit() for c in run) and any(c.isalpha() for c in run):
            return True
    return False


def _strip_trailing_comment(line):
    """Remove a trailing `//` comment from a single line, respecting string literals so a `//` inside
    a string (a URL) is not mistaken for a comment start. The raw-source keyword scans in the
    validation pass use this so a reserved word or a retired form written as PROSE in a comment
    (`show "hi" // invoke this later`) is not refused. Strings are kept, only the comment is cut."""
    in_str = None
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if in_str is not None:
            if c == in_str:
                in_str = None
        elif c in ('"', "'"):
            in_str = c
        elif c == '/' and i + 1 < n and line[i + 1] == '/':
            return line[:i]
        i += 1
    return line


def find_subtree(tree, name):
    if isinstance(tree, Tree):
        if tree.data == name:
            return tree
        for child in tree.children:
            r = find_subtree(child, name)
            if r:
                return r
    return None

def find_all_subtrees(tree, name):
    results = []
    if isinstance(tree, Tree):
        if tree.data == name:
            results.append(tree)
        for child in tree.children:
            results.extend(find_all_subtrees(child, name))
    return results

def tree_to_str(tree):
    if isinstance(tree, Token):
        return str(tree)
    if isinstance(tree, Tree):
        return " ".join(tree_to_str(c) for c in tree.children)
    return str(tree)

def strip_quoted_string_contents(text):
    """T1-SILENT-SWEEP-BATCH6-10 (2026-08-15): several AI-governance compliance gates below
    do a raw `'keyword' in text` substring search over tree_to_str(tree)'s output -- which
    includes the CONTENTS of every quoted STRING literal in the block verbatim (Lark keeps
    the quote marks in a STRING token's raw text, so the string's own text is right there in
    the joined output). An unrelated string value that happens to contain the phrase (e.g. a
    `reason "not confident this is the right call"` note) silently satisfied the check,
    exactly as if the real 'not confident' block existed. The real grammar keywords these
    checks look for are always bare, unquoted tokens in the joined text -- never spelled out
    inside a string literal's own content -- so blanking every quoted string's contents (kept
    quote marks so a caller that separately counts quote characters, e.g. ai.agent's `goal`
    fallback, is unaffected) removes exactly the spoofable surface and nothing else."""
    return re.sub(r'"[^"]*"', '""', text)

def has_real_block(tree, rule):
    """True when `rule` appears AND carries at least one real statement.

    C1 (T1-AI-GUARANTEE-STRUCTURAL, 2026-08-27). The AI-governance gates used to ask whether
    the WORDS appeared in the block's flattened text -- `"not confident" in _scrubbed`. That
    tests spelling, not protection, and an EMPTY block satisfied it: with the mis-grouping
    spelling `check confidence above`, the parser hoists the fallback's body out to a sibling
    statement, leaving `not_confident_block` present but with nothing in it. `mio check`
    reported "no errors" over a fallback that could never run.

    The substring approach had already been patched twice at the symptom
    (strip_quoted_string_contents, for a quoted `reason "not confident ..."` note). This asks
    the parse tree instead, which is the thing the guarantee is actually about: a block exists
    and it contains statements. A keyword inside a string literal is not a subtree, and an
    empty block has no statement children, so both bypasses die at the root rather than one
    spelling at a time.

    Body statements arrive as Tree children; the rule's own keyword tokens (NOT, CONFIDENT)
    are Tokens, so counting Tree children counts real statements.
    """
    for sub in find_all_subtrees(tree, rule):
        if any(isinstance(c, Tree) for c in sub.children):
            return True
    return False


def extract_closer_name(closer_tree):
    """
    Extract the block name from a closer tree node.
    Returns (block_name, as_name) where as_name may be None.
    
    Handles:
        blockname: done          -> ("blockname", None)
        blockname: done as X     -> ("blockname", "X")
        done                     -> ("", None)
        done as X                -> ("", "X")
    
    Note: "as" is a grammar literal so it does NOT appear as a Token.
    Any NAME token that is not DOTTED_CLOSER and not "done"/"as" is the as_name.
    """
    if not closer_tree or not hasattr(closer_tree, "children"):
        return "", None
    block_name = ""
    as_name    = None
    for child in closer_tree.children:
        if isinstance(child, Token):
            if child.type == "DOTTED_CLOSER":
                block_name = str(child)
            elif child.type == "DONE":
                pass  # skip "done" token
            elif child.type == "NAME":
                val = str(child).lower()
                if val not in ("done", "as"):
                    # Any NAME token is the as_name binding
                    as_name = str(child)
    return block_name, as_name

def validate_closer(ctx, closer_tree, expected, open_line):
    if not closer_tree:
        return
    found, as_name = extract_closer_name(closer_tree)
    if found == "":
        return
    if found != expected:
        ctx.error(
            f"Closer mismatch -- '{found}: done' closes the wrong block.",
            get_line(closer_tree),
            hint=f"The '{expected}' block (line {open_line}) requires '{expected}: done'. Found '{found}: done'."
        )


PCI_NEVER_STORE = {"card_cvv", "cvv", "card_verification"}
PCI_NEVER_LOG   = {"card_cvv", "cvv", "card_number", "card_verification"}
PHI_FIELDS = {"mrn","npi","diagnosis","dob","prescription","medication","lab_result",
              "vital_sign","clinical_note","treatment_plan","patient_name","ssn"}


def noncritical_status(block_text):
    """Single source of truth for the sector-floor exemption rule, shared by the
    validator (compile gate) and the security report (audit) so they cannot drift.

    Returns (present, has_reason):
      present    -- the block contains `sec.non_critical`
      has_reason -- it carries `reason "..."` (REQUIRED for a valid exemption;
                    every override must be justified, and the reason is logged).

    sec.non_critical exempts a single NON-regulatory ai.decide from the sector
    confidence floor. It can never lower the security level or disable a mandatory
    baseline -- the sector minimum is immutable.
    """
    import re as _re
    present = 'sec.non_critical' in block_text
    has_reason = bool(_re.search(r'sec\.non_critical\s+reason\s+["\']', block_text))
    return present, has_reason


class MohioValidator:
    def __init__(self, tree, source="", symbol_table=None):
        self.tree = tree
        self.source = source
        self.ctx = CompileContext()
        self.lines = source.splitlines() if source else []
        self.symbol_table = symbol_table  # Pre-pass symbol table for disambiguation

    def validate(self):
        self._scan_source()
        self._walk(self.tree)
        self._check_duplicate_declarations()
        self._check_write_on_get()
        self._check_prefix_predicate_in_check_when()
        self._check_unclosed()
        return self.ctx

    # The declaration kinds whose NAME is how the rest of the program refers to them. A second
    # declaration of the same name does not merge and does not error -- the later one simply
    # wins wherever the runtime registers it.
    _DECL_KINDS = (
        ('shape_decl',      'shape',      'sh.NAME references it, and it is the allowlist'),
        ('task_decl',       'task',       '`call NAME` runs it'),
        ('journey_decl',    'journey',    'its routes and page rules are bound by name'),
        ('mioconnect_decl', 'mioconnect', 'its address and operations are bound by name'),
    )

    # Write verbs. A GET route must be safe and idempotent, so none of these may appear inside
    # a `request for` block. Names are the grammar's, so a new write verb has to be added here
    # deliberately rather than inheriting the hole by default.
    _WRITE_RULES = ('save_block', 'update_block', 'remove_block', 'upsert_block',
                    'modify_block', 'save_all_block', 'remove_all_block')
    # A raw `sql` statement writes when its first word does (the runtime's _SQL_WRITE_WORDS). It
    # passed this check inside a `request for` and ran on every GET (C-58 sibling, 2026-12-06). A
    # `flow` is not listed: its section form reshapes a value and writes nothing.
    _SQL_WRITE_WORDS = ('insert', 'update', 'delete', 'merge', 'replace', 'upsert')

    def _get_write_verb(self, sub):
        """The verb a subtree writes with, or None: a write verb, or a `sql` statement whose first word
        writes."""
        rule = str(getattr(sub, 'data', ''))
        if rule in self._WRITE_RULES:
            # The dotted verbs keep their dot: `remove all` and `save all` are not how they are written.
            return {'save_all_block': 'save.all', 'remove_all_block': 'remove.all'}.get(
                rule, rule.replace('_block', ''))
        if rule == 'sql_block':
            text = ' '.join(str(t) for t in sub.scan_values(lambda v: isinstance(v, Token))
                            if t.type != 'SQL_KW')
            if any(stmt.strip().split(None, 1)[0].lower() in self._SQL_WRITE_WORDS
                   for stmt in text.split(';') if stmt.strip()):
                return 'sql'
        return None

    def _check_write_on_get(self):
        """A mutation inside a `request for` block is refused at CHECK time, not only at run.

        Q62 (probed 2026-09-01). The runtime already refuses this correctly -- a real GET to
        such a route returns 500 and writes nothing (`_refuse_write_on_get`). What it did NOT
        do was tell anyone before the request arrived: `mio check` reported `no errors` on a
        route whose whole body could never run. That is the W2-W5 class -- the compiler silent
        on something the runtime catches -- and it is the more dangerous half, because a green
        check is what a developer trusts before deploying.
        Statically decidable: the handler and the write verb are both right there in the source.
        """
        tasks = {}
        for node in self.tree.iter_subtrees():
            if str(getattr(node, 'data', '')) == 'task_decl':
                _nm = next((c for c in node.children if isinstance(c, Token) and c.type == 'NAME'), None)
                if _nm is not None:
                    tasks.setdefault(str(_nm), node)
        for node in self.tree.iter_subtrees():
            if str(getattr(node, 'data', '')) != 'request_inbound_block':
                continue
            for inner in node.iter_subtrees():
                verb = self._get_write_verb(inner)
                if verb is not None:
                    self.ctx.error(
                        f"`{verb}` cannot run inside a `request for` block.",
                        get_line(inner),
                        hint=("A `request for` route answers a GET, and a GET must be safe to "
                              "repeat -- a browser, a link preview or a crawler may fetch it "
                              "more than once. The runtime already refuses this at the moment "
                              "the request arrives; this says it before you deploy. Move the "
                              "write into a `listen for sh.X` handler, which answers a POST."))
                    break
            else:
                # A WRITE REACHED THROUGH A CALLED TASK (C-58 sibling, 2026-12-06). The walk above reads
                # the route's own body, so a `request for` that called a task with a `save` in it
                # checked clean and wrote on every GET. The task is followed, transitively.
                hit = self._task_write_from(node, tasks, set())
                if hit is not None:
                    call_line, task, write = hit
                    verb = self._get_write_verb(write)
                    self.ctx.error(
                        f"`{task}` runs `{verb}` (line {get_line(write)}), and this `request for` "
                        f"block calls it.",
                        call_line,
                        hint=("A `request for` route answers a GET, and a GET must be safe to "
                              "repeat -- a browser, a link preview or a crawler may fetch it "
                              "more than once, and a task it calls runs every time. Move the "
                              "write into a `listen for sh.X` handler, which answers a POST, or "
                              "call a task without the write from here."),
                        code="get_write_through_task")

    def _task_write_from(self, tree, tasks, seen):
        """(call line, task called, write subtree) for the first write the tree reaches through a task
        it calls (`call NAME ...` in any of its forms: a CALL token then the task's NAME), followed
        transitively, each task once. None when it reaches none."""
        for sub in tree.iter_subtrees_topdown():
            kids = sub.children
            for i, c in enumerate(kids[:-1]):
                if not (isinstance(c, Token) and c.type == 'CALL'):
                    continue
                nm = kids[i + 1]
                name = str(nm) if isinstance(nm, Token) and nm.type == 'NAME' else ''
                if not name or name in seen or name not in tasks:
                    continue
                seen.add(name)
                body = tasks[name]
                write = next((w for w in body.iter_subtrees_topdown()
                              if self._get_write_verb(w) is not None), None)
                if write is None:
                    deeper = self._task_write_from(body, tasks, seen)
                    write = deeper[2] if deeper is not None else None
                if write is not None:
                    return get_line(nm), name, write
        return None

    # Condition rules that a check/when block reaches (via its `WHEN where_condition` /
    # `WHEN condition` forks) which, when a developer writes the predicate BEFORE its subject --
    # `when is even`, meaning `when x is even` -- swallow the `is` keyword as the subject
    # identifier and misparse. Run-verified this way (Batch 32, the position sweep):
    #   when is above N / is below N   -> cond_above/below(`is`)
    #       checks clean, then FAILS LOUD at run reading `is` as a variable (500). Caught here.
    # The `is even / is odd / is empty / is more/less than N` cases used to parse as `wc_is_name`
    # (`is` read as a field), and were caught here too. That grammar alternative was DELETED (Ron,
    # 2026-09-25, T1-WHERE-CONDITION-FORK-SPLIT): with no bareword allowed in the field position,
    # `when is even` now fails at the GRAMMAR (a friendly parse-error hint names the subject-first
    # form), never reaching this guard. So `wc_is_name` is dropped from the list below; the
    # `cond_above`/`cond_below` cases still parse and are still caught here.
    _WRONGORDER_COND_RULES = ('cond_above', 'cond_below')

    # Predicate keywords that, when they LEAD a check/when condition with a tail after them, mean the
    # predicate was written before its subject (`is not empty`, `starts with "x"`, `is even n`,
    # `matches other n`). These parse into `cond_bool`, which reads the keyword as a boolean variable
    # and 500s at run on the undefined name -- loud, but only at run, slipping past `mio check`. The
    # guard below refuses them at check. A BARE predicate word alone (`when is`, `when starts`) is left
    # unchanged: one word, no tail, not a wrong-order predicate. `not` is excluded on purpose --
    # `when not active` is a real form. (Batch 40 item 4's coverage-table holes.)
    _PREDICATE_HEADS = frozenset(('is', 'starts', 'ends', 'contains', 'matches'))

    def _check_prefix_predicate_in_check_when(self):
        for cb in self.tree.iter_subtrees():
            if str(getattr(cb, 'data', '')) != 'check_block':
                continue
            subj = None
            for c in cb.children:
                if isinstance(c, Tree) and c.data == 'value_expr':
                    subj = tree_to_str(c).strip()
                    break
            import re as _re
            _src_lines = self.source.split("\n") if self.source else []
            for cw in cb.children:
                if not (isinstance(cw, Tree) and cw.data == 'check_when'):
                    continue
                # A subject-less or trailing-subject predicate -- `is not empty`, `starts with "x"`,
                # `is even n`, `matches other n` -- FRAGMENTS the parse (the leading keyword becomes a
                # `cond_bool` read as a bare variable and the tail lands in sibling nodes), so the AST
                # text of the first condition is unreliable for these. The SOURCE line is not: a `when`
                # whose condition LEADS with a predicate keyword and carries a tail is one of these.
                # A bare predicate word (`when is`, `when starts`) has no tail and is left alone; a
                # subject-first condition (`when n is even`) leads with the subject, not the keyword.
                _ln = get_line(cw)
                _srcline = (_src_lines[_ln - 1].strip()
                            if _ln and 0 <= _ln - 1 < len(_src_lines) else "")
                _m = _re.match(r'^when\s+(is|starts|ends|contains|matches)\b\s+\S', _srcline)
                if _m:
                    _head = _m.group(1)
                    _cond_txt = _srcline[len("when"):].strip()
                    _cond_txt = _re.split(r'\s*->\s*', _cond_txt)[0].strip()   # drop a cosmetic arrow
                    _fixed = f"{subj} {_cond_txt}" if subj else f"<subject> {_cond_txt}"
                    self.ctx.error(
                        f"`{_cond_txt}` puts the predicate before its subject, so `check`/`when` "
                        f"reads `{_head}` as the value to test and this branch never matches.",
                        _ln,
                        hint=(f"Name the subject first, the way a trailing `if` already requires:\n"
                              f"        when {_fixed}\n"
                              f"A condition reads subject-first everywhere in Mohio, in each half of "
                              f"a compound one too; the subject-less order is not a second spelling."))
                    continue
                # The AST recursion still catches a wrong-order operand in the SECOND half of a
                # COMPOUND condition -- `when x is above 5 and is below 10`, where `is below 10` nests
                # inside `cond_and` and the source line leads with the real subject `x`, so the line
                # check above does not fire.
                cond = next((c for c in cw.children if isinstance(c, Tree)), None)
                if cond is None:
                    continue
                bad = next((n for n in cond.iter_subtrees()
                            if n.data in self._WRONGORDER_COND_RULES
                            and field_name_token(n) is not None
                            and str(field_name_token(n)) == 'is'), None)
                if bad is None:
                    continue
                wrong = " ".join(tree_to_str(bad).split()).strip()   # "is above 5", "is below 10"
                fixed = f"{subj} {wrong}" if subj else f"<subject> {wrong}"
                self.ctx.error(
                    f"`{wrong}` puts the predicate before its subject, so `check`/`when` "
                    f"reads `is` as the value to test and this branch never matches.",
                    get_line(cw),
                    hint=(f"Name the subject first, the way a trailing `if` already requires:\n"
                          f"        when {fixed}\n"
                          f"A condition reads subject-first everywhere in Mohio, in each half of "
                          f"a compound one too; the subject-less order is not a second spelling."))

    # Constructs the OPEN runtime declines to run. Each is refused at run time already; the
    # point here is to say so at check time, where the decision to deploy is made.
    _COMMERCIAL_TIER = {
        'miomail.queue':    "deferred delivery",
        'miomail.template': "managed templates",
    }
    # The check-time message must carry the SAME information as the runtime one, including the
    # full free-tier form. The first version said only "use `miomail.send` instead", which is
    # less than the runtime already said -- and because `mio run` now stops at check, that
    # SHORTER message replaced the better one at the moment a developer hits it. Caught by
    # tests/test_retire_and_miomail_gate.py, which locks the 2026-07-31 decision that the
    # refusal names the free alternative concretely rather than by name alone. Moving a refusal
    # earlier must not quietly downgrade what it says.
    _COMMERCIAL_FREE_FORM = "miomail.send to X subject Y body Z"

    def _check_commercial_tier(self, raw, i):
        """`miomail.queue` refuses at run time; `mio check` used to pass it clean.

        Q64 (probed 2026-09-01). The runtime is right and the message is good -- it refuses
        rather than silently sending immediately, which is what it did before 2026-07-31, and
        `queue` is the entire promise of the word. But `mio check` said `no errors`, so a
        program built around queued mail looked fine right up until it ran. Same W2-W5 shape as
        Q62 above, and the same answer: say it where the developer is looking.
        """
        for _kw, _what in self._COMMERCIAL_TIER.items():
            if _kw in raw:
                self.ctx.error(
                    f"`{_kw}` requires Mohio Commercial Runtime.", i,
                    hint=(f"{_kw} is {_what}, which the open runtime does not provide. It "
                          f"refuses rather than quietly sending immediately -- which is what "
                          f"it did before 2026-07-31, making `queue` the whole promise and "
                          f"the whole lie. For the open tier, send immediately with "
                          f"{self._COMMERCIAL_FREE_FORM}."))

    def _check_duplicate_declarations(self):
        """A second declaration of the same name is REFUSED, not silently preferred.

        Found 2026-09-01 by probing, because the queue item ("flow-collision declaration-time
        fail-loud") had no spec left in the tree. All four kinds accepted a duplicate and
        reported no errors:

            shape Person / name as text   +   shape Person / email as text
              -> mio check: no errors. BOTH survive the transform, and whichever registers
                 last is the one the program actually gets.

        For `shape` that is the sharp one: the shape IS the allowlist (Q13, and the agent
        tool-input enforcement added the same day). A developer who duplicates a shape and then
        edits the wrong copy keeps a green check and loses the protection they believe they
        declared. `mioconnect` is the same shape with a different blast radius -- a second
        declaration silently rebinds the ADDRESS, so calls, including an agent's granted tool
        calls, go somewhere other than where the program appears to say.

        Refused rather than merged: merging two declarations would invent a rule for what
        happens when they disagree about a field's type or an operation's path, and picking
        either side is the same guess the silent version was already making. The program has to
        say which one it means.

        Nothing in the corpus declares a duplicate (checked across cookbook / examples /
        start-here / tests / drafts before building this), so the refusal breaks nothing today.
        """
        for rule, word, why in self._DECL_KINDS:
            seen = {}
            for node in self.tree.iter_subtrees():
                if str(getattr(node, 'data', '')) != rule:
                    continue
                tok = field_name_token(node)
                if not tok:
                    continue                      # `journey` may be unnamed; nothing to collide
                name = str(tok)
                line = getattr(tok, 'line', None) or get_line(node)
                if name in seen:
                    self.ctx.error(
                        f"`{word} {name}` is already declared on line {seen[name]}.",
                        line,
                        hint=(f"A second `{word} {name}` does not extend the first -- whichever "
                              f"is registered last is the one the program gets, and until now "
                              f"neither check nor run said so ({why}). Rename this one, or "
                              f"merge the two declarations into one."))
                else:
                    seen[name] = line

    def _in_map_data(self, line_no):
        """True when line `line_no` sits inside a `map ... data ...` pipeline section.

        T1-MAP-EXTRACTION (2026-08-25). Two line-based rules here predate `map` and fire wrongly
        inside it: the `<->` reserved-arrow rule (all three directions are real in a data
        pipeline) and the space-form-cast rule (a stage's `as dec.4` is per-stage FORMATTING, not
        a cast of a value in an expression). Both already had context exemptions -- `in_languages`
        for one -- so this follows the pattern rather than inventing a mechanism.

        The answer for a line is decided by the nearest boundary ABOVE it: inside the `data`
        section of a `map` if that boundary is the `map` opener and a `data` header sits between the
        opener and the line; a closed map (`map: done`) or another section (`route`) above it means
        outside. It reads the real lines rather than guessing from a window, because a pipeline
        chain can sit many lines below its header.

        COMPUTED ONCE PER FILE, in one forward pass. It used to walk backwards from every line it
        was asked about, which is quadratic in the length of the file: measured on a 3,820-line app,
        18.8 of a warm `mio check`'s 23 seconds were spent here. The forward pass carries the same
        two facts the backward walk found (the nearest boundary, and whether a `data` header came
        after it), so every answer is the same.
        """
        marks = getattr(self, '_map_data_marks', None)
        if marks is None or len(marks) != len(self.lines) + 1:
            marks = [False] * (len(self.lines) + 1)   # index = 1-based line number
            boundary, seen_data = None, False
            for n, raw in enumerate(self.lines, 1):
                marks[n] = boundary == 'map' and seen_data   # decided by the lines ABOVE line n
                t = raw.strip()
                if not t or t.startswith('//'):
                    continue
                if t.startswith('map: done'):
                    boundary, seen_data = 'closed', False     # a closed map: outside it
                elif t == 'data' or t.startswith('data '):
                    seen_data = True
                elif t == 'route' or t.startswith('route '):
                    boundary, seen_data = 'route', False      # a different section of the map
                elif t == 'map' or t.startswith('map '):
                    boundary, seen_data = 'map', False        # the opener: inside data once seen
            self._map_data_marks = marks
        return marks[line_no] if 0 < line_no < len(marks) else False

    def _scan_source(self):
        # THE BODY OF A render/show BLOCK IS MARKUP, NOT MOHIO, and the line-level warnings below
        # do not describe it. The one that actually bit: a `<style>` block is CSS, CSS is written
        # in single braces, and the retired-curly-brace warning fired on every rule. A served,
        # styled Mohio app is a first-class thing to build -- it is what a demo shown on a screen
        # IS -- and the compiler was telling anyone who built one that their stylesheet used
        # retired syntax.
        #
        # THE OPENER AND CLOSER ARE STILL MOHIO. Only the lines BETWEEN them are exempt, which is
        # why the closer decrements before the checks run and the opener increments after.
        _raw_depth = 0
        for i, raw in enumerate(self.lines, 1):
            _st = raw.strip()
            if _st in ('render: done', 'show: done'):
                _raw_depth = max(0, _raw_depth - 1)
            _line_is_markup = _raw_depth > 0
            if _st == 'render' or _st == 'show' or re.match(r'^(?:render|show)\s+\w+$', _st):
                _raw_depth += 1
            s = raw.strip()
            # A render/show INTERIOR line is MARKUP, not Mohio code, so none of the code-level
            # warnings below (retired keywords like `set`/`route`/`emit`, reserved words, curly
            # braces, arrows) describe it. The opener and closer lines are still Mohio and are still
            # checked -- the depth is tracked ABOVE this guard. FAC-15 sibling sweep: `set up your
            # account` written on a render line was refused as the retired `set`; the two checks that
            # already carried a `not _line_is_markup` guard (the `#`/CSS and curly-brace warnings)
            # are now covered by this one guard for the whole loop.
            if _line_is_markup:
                continue
            # A `#` STARTING A LINE OF MARKUP IS CSS, NOT A MISTAKEN COMMENT. `_line_is_markup`
            # above already carved render/show bodies out of the retired-curly-brace warning for
            # exactly this reason, and this check was never given the same exemption, so
            # `#panel { color:#0b3b33; }` in a <style> block was refused while the identical hex
            # colour mid-line was fine. The difference was only ever whether the `#` happened to
            # be the first character, which is nothing to do with comments and everything to do
            # with a CSS id selector being written the way CSS writes one.
            if s.startswith("#") and not _line_is_markup:
                self.ctx.error("Mohio comments use '//', not '#' or '##'.", i,
                    hint="Convert this line to a // comment. '#' is reserved and is not a comment marker.")
                continue
            if s.startswith("//"):
                continue

            # A trailing `//` comment is prose, not code. Cut it from `s` (strings preserved) so every
            # keyword scan below reads only the code, not a reserved word or retired form a developer
            # mentioned in a comment. The raw line stays in `raw` for the credential scan (a secret in
            # a comment is still a secret) and the start-of-line structural checks. (Batch 18 item 3.)
            s = _strip_trailing_comment(s)

            # Cost controller (compile-time, best effort): a plain 'while' with no visible exit
            # (stop / give back / halt) is likely an infinite loop. while.active is intentionally
            # persistent, so it is excluded. Runtime guards still apply either way.
            _wm = re.match(r'(\s*)while\b(?!\s*:)', raw)
            if _wm and not s.startswith('while.active'):
                _wind = len(_wm.group(1)); _has_exit = False
                for _j in range(i, len(self.lines)):
                    _bl = self.lines[_j]
                    if _bl.strip() == '':
                        continue
                    _bind = len(_bl) - len(_bl.lstrip())
                    if _bind <= _wind:
                        break
                    if re.search(r'\b(stop|halt|exit)\b', _bl) or 'give back' in _bl:
                        _has_exit = True; break
                if not _has_exit:
                    self.ctx.warn("This 'while' loop has no visible exit (stop / give back / halt) and may run forever.", i,
                        hint="Ensure the condition becomes false or add a 'stop'. A runtime guard will also stop it, but catching it here is better.", code="while_no_exit")
            # Wrong data-verb connector. Each data verb pairs with exactly one
            # connector word: find/in, and retrieve/grab/get/remove/from. Using
            # the wrong one makes the parser mis-derive and report a confusing
            # closer mismatch elsewhere -- so we name the real mistake here.
            _cw = s.split()
            if _cw and _cw[0] in ('find', 'retrieve', 'grab', 'get', 'remove'):
                _verb = _cw[0]
                _want = 'in' if _verb == 'find' else 'from'
                _conn = next((w for w in _cw[1:]
                              if w in ('in', 'from', 'to', 'into')), None)
                if _conn and _conn != _want:
                    _other = ("'from' is for retrieve / grab / get / remove"
                              if _want == 'in' else "'in' is for find")
                    self.ctx.error(
                        f"'{_verb}' connects with '{_want}', not '{_conn}'.", i,
                        hint=f"Use '{_verb} ... {_want} <source>'. {_other}.")
            self._check_commercial_tier(raw, i)
            # Hardcoded secrets.
            #
            # Q61 (2026-09-01): the shape below only matches `[A-Za-z0-9_-]{20,}`, so it caught
            # `sk_live_...` and missed everything containing a `:`, `/`, `@` or `.` -- which is
            # every connection string, i.e. the MORE common leak by a distance. Verified before
            # the fix: of `postgres://admin:pass@host/db`, a `redis://default:pw@host` and a
            # JWT, the detector fired on NONE of them, and warned only about the `sk_live_`
            # key beside them.
            # THE CONTEXT IS THE CODE, NOT THE VALUE (Summit R35). The context words were searched in
            # the whole line, the quoted value included, so the identifier `r35-password-contract`
            # was its own "password" context; and a public commit id (`compiler_commit "cb944a..."`)
            # has the hex shape of a key. A credential word written in the code still flags any
            # 20+ character literal; a hex digest the code names as a commit, revision, checksum or
            # digest, with no credential word beside it, is provenance, not a secret.
            _code = re.sub(r'"[^"]*"', '""', raw)
            _cred_ctx = _CRED_CONTEXT.search(_code)
            for secret in re.findall(r'"([A-Za-z0-9_\-]{20,})"', raw):
                _public_digest = (not _cred_ctx and re.fullmatch(r'[0-9a-fA-F]{7,64}', secret)
                                  and _PUBLIC_DIGEST_NAME.search(_code)
                                  and not _SECRETISH_NAME.search(_code))
                if ("env." not in raw and "secret." not in raw and not _public_digest
                        and (_looks_like_secret_literal(secret) or _cred_ctx)):
                    self.ctx.warn("Possible hardcoded credential.", i,
                        hint=f"Value '{secret[:8]}...' looks like a key. Use env.X or secret.X.", code="possible_credential")
            # A URL with USERINFO is not a guess about shape -- a password written into a URL
            # IS a credential, wherever it appears. This is the form DB, Redis, AMQP and SMTP
            # credentials are almost always written in.
            for _scheme, _user in re.findall(
                    r'"([A-Za-z][A-Za-z0-9+.\-]*)://([^:@/"\s]+):[^@/"\s]+@', raw):
                self.ctx.warn("Hardcoded credential in a connection URL.", i,
                    hint=(f"The `{_scheme}://` URL carries a password for '{_user}' in the "
                          f"text. Anyone who reads this file has the credential, and it "
                          f"travels into every log and backup the file reaches. Move the "
                          f"whole URL to `env.X` or `secret.X`."), code="credential_in_url")
            # A JWT is three base64url segments separated by dots, so the shape above can never
            # match one -- the dots disqualify it. A signed token in source is a live credential
            # until it expires, and often longer.
            for _jwt in re.findall(r'"(eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[^"\s]{8,})"',
                                   raw):
                self.ctx.warn("Hardcoded token.", i,
                    hint=(f"'{_jwt[:12]}...' is a signed token (JWT). It grants whatever it was "
                          f"issued for until it expires. Use `env.X` or `secret.X`."), code="hardcoded_token")
            # A private key pasted into source. No length or charset rule catches this, because
            # the body is newline-wrapped base64 -- the header is the reliable tell.
            if re.search(r'-----BEGIN [A-Z ]*PRIVATE KEY-----', raw):
                self.ctx.warn("Private key in source.", i,
                    hint=("A private key belongs in `env.X` or `secret.X`, never in a file that "
                          "is committed, copied or pasted."), code="private_key_in_source")
            # Hardcoded CONNECTION source. A connect source must be env.X or secret.X,
            # never a literal string. A literal here hardcodes a credential (e.g. a
            # postgres URL with user:pass) -- non-suppressible by principle -- AND the
            # grammar only accepts ENV_REF/SECRET_REF, so the string form silently
            # mis-parses into junk assignments and the connection never even opens.
            # The plain-secret scan above misses connection URLs (the :// : @ / chars
            # fall outside its alphanumeric class), so catch the connect form here.
            if re.match(r'\s*connect\b', raw) and not s.startswith('connect:'):
                _ctext = raw
                if not re.search(r'\bfrom\b', raw):        # block form: `from` is on a later line
                    for _j in range(i, min(i + 12, len(self.lines))):
                        _bl = self.lines[_j]
                        if _bl.strip().startswith('connect:'):
                            break
                        _ctext += ' ' + _bl
                if re.search(r'''\bfrom\s+["']''', _ctext):
                    self.ctx.errors.append(CompileError(
                        "Hardcoded connection source. A connect source must be env.X "
                        "or secret.X, never a literal string -- a literal hardcodes a "
                        "credential, and the string form silently fails to open the "
                        "connection (HARDCODED_CREDENTIAL).",
                        i, code="HARDCODED_CREDENTIAL",
                        hint="Use `from env.DATABASE_URL` or `from secret.DB_URL`."))
            # ── Space-form cast not yet supported — FAIL LOUD ─────────────
            # Canon (for now) is the dotted modifier: as.int / as.number /
            # as.decimal / as.boolean / as.text. The space form ("value as int")
            # has no grammar rule and silently mis-parses (the cast vanishes,
            # numeric data stays a string, math then crashes). It is reserved
            # for the Rust rewrite, which will accept both. Until then we catch
            # it here so it screams instead of running wrong.
            # Distinguish from the LEGIT `NAME as type` declaration form (shape
            # field, assignment target, hold/lock/task-param): those have a single
            # leading identifier before `as`. Cast position has more (a value,
            # a default clause, or a close paren) before `as`.
            # A `map ... data ...` stage carries its own per-stage formatting (`as dec.4`,
            # `as.usd`, `in.EUR`). That is a property of the stage, not a cast of a value in an
            # expression, so the space-form-cast rule does not apply there.
            if not self._in_map_data(i) and not s.startswith(('parse ', 'check ', 'miovalidate', 'task ', 'take ')):
                _cm = re.search(r'\bas\s+(int|integer|number|num|decimal|dec|boolean|bool|string|text)\b', s)
                if _cm:
                    _prefix = s[:_cm.start()].strip()
                    # A COMMA LIST IS A DECLARATION, not a cast. `a, b, c as text` declares
                    # three fields sharing a type, the same convention `take` has always had,
                    # and the prefix test only allowed ONE identifier, so a group was read as a
                    # value being cast and refused. `take` never hit this because the whole
                    # statement is skipped above; shape fields had no group until now.
                    _is_decl = re.fullmatch(
                        r'(set\s+|hold\s+|lock\s+)?[A-Za-z_][\w.]*(\s*,\s*[A-Za-z_][\w.]*)*',
                        _prefix) is not None
                    if not _is_decl:
                        _ct = _cm.group(1)
                        _dotted = {'int':'as.int','integer':'as.int','number':'as.number','num':'as.number',
                                   'decimal':'as.decimal','dec':'as.decimal','boolean':'as.boolean','bool':'as.boolean',
                                   'string':'as.text','text':'as.text'}[_ct]
                        self.ctx.error(
                            f"Space-form cast 'as {_ct}' is not supported yet -- use the dotted modifier '{_dotted}'.",
                            i,
                            hint=(f"Write '{_dotted}', e.g. (value default \"0\") {_dotted}. "
                                  f"The space form is reserved for the Rust rewrite; until then the dotted "
                                  f"modifier is canonical and the space form silently mis-parses."))
            # ── give back render / give back show — the page misparse — FAIL LOUD ──
            # `give back` returns DATA; `render`/`show` are page-output blocks. Written
            # together (`give back render ... render: done`) they silently decompose into
            # a junk `give = back` assignment plus a standalone block -- both individually
            # valid, so nothing complains. The trailing block alone IS the page form.
            _gb = re.match(r'give\s+back\s+(?:\d{3}\s+)?(render|show)\b', s)
            if _gb:
                _kw = _gb.group(1)
                self.ctx.error(
                    f"`give back {_kw}` is not valid. `give back` returns data; `{_kw}` is the "
                    f"page-output block. Together they silently mis-parse into a junk assignment "
                    f"plus a standalone {_kw} block.",
                    i,
                    hint=(f"To serve a page, end the endpoint with a `{_kw}` block and no "
                          f"`give back` -- the {_kw} block IS the response. To return data, use "
                          f"`give back <value>` (optionally `give back <status> <value>`)."))
            # ## comments retired
            if re.match(r'\s*##', raw):
                self.ctx.warn("'##' comments are retired.", i,
                    hint="Use '//' for single-line comments or '/* */' for block comments.", code="comment_hash_retired")
            # or if -- in CODE only: `show "go left or if not, right"` is prose inside a string.
            if re.search(r'\bor\s+if\b', re.sub(r'//.*$', '', re.sub(r'"(?:[^"\\]|\\.)*"', '""', s))):
                self.ctx.warn("'or if' is retired.", i,
                    hint="Use 'check / when / otherwise'. mio fmt converts automatically.", code="or_if_retired")
            # The bare `listen for` wrapper (no subject) is RETIRED and now fails loud in the AST
            # transform (mohio_transformer_ast.listen_block), which every path -- check, run, serve --
            # runs, so a warning here would only duplicate that error. A `listen for` WITH a subject
            # (`listen for sh.X`) or a client selector (`listen for #btn on click`) is a different,
            # still-valid form and is untouched.
            # `check confidence above N` is CANONICAL. Locked Apr 3 (LDD v2.0), never
            # overturned. A warning used to sit here telling developers it was retired and
            # to drop the `check` prefix -- written by a compiler chat off a stale marker,
            # never a design decision. The advice was backwards, and a gate test then
            # asserted the warning was correct, cementing it. Nothing here is retired.
            # { } outside templates, and outside markup. Inside a render/show body the braces
            # belong to CSS or to the page's own markup, and calling those retired Mohio syntax
            # is simply wrong.
            # TEXT INSIDE A STRING IS NOT SYNTAX. A quoted regex quantifier (`pattern "[0-9]{8}"`)
            # is text the program carries, and warning on it as retired syntax was wrong; string
            # contents (escaped quotes included) and a trailing `//` comment are removed first.
            _s_nostr = re.sub(r'"(?:[^"\\]|\\.)*"', '""', s)
            _s_nostr = re.sub(r'//.*$', '', _s_nostr)
            if (not _line_is_markup) and re.search(r'\{[^{]', _s_nostr) and not re.search(r'\{\{', _s_nostr):
                self.ctx.warn("Curly braces '{ }' are retired.", i,
                    hint="Use named fields or 'as list sh.[Shape]' for nested structures.", code="curly_braces_retired")
            # Phase 3 reserved -- only flag as KEYWORDS, not inside string literals OR comments.
            # Strip string literals first, then a `//` comment, so a reserved word written as prose
            # ("// invoke this later") is not refused. Strings are stripped BEFORE the comment so a
            # `//` inside a string (a URL) is not read as a comment start. (Batch 18 item 3: a
            # developer was refused for a word in a comment; same class as the langmap clitic bleed.)
            _stripped = re.sub(r'"[^"]*"|\'[^\']*\'', '', s)
            _stripped = re.sub(r'//.*$', '', _stripped)
            for word in ("invoke", "recall", "mioagent"):
                if re.search(rf'\b{re.escape(word)}\b', _stripped):
                    self.ctx.error(f"\'{word}\' is Phase 3 reserved -- not yet available.", i,
                        hint=f"Remove this. {word}/mioagent support arrives in Phase 3.")
            # Note: "remember" removed from reserved list -- it appears in string
            # literals legitimately (e.g. game dialogue) and mioknow.remember
            # uses the mioknow. prefix so bare "remember" is safe
            # 'call' is the canonical task-invocation verb (linked to 'task').
            # 'run' for tasks is rejected by the AST transformer (run is async/schedule only).
            # define reserved
            if re.match(r'\s*define\s+\w', raw):
                # `load pack` came off this list when it was retired below. A refusal that
                # recommends a retired form sends the reader from one dead end to another,
                # and this one was doing it in the message a newcomer is most likely to hit.
                self.ctx.error("'define' is reserved -- not valid in this version.", i,
                    hint="Use 'shape' to describe data, 'task' to do something with it, or "
                         "'miovalidate' for a rule.")
            # take back reserved
            if re.search(r'\btake\s+back\b', s):
                self.ctx.error("'take back' is reserved. Use 'give back'.", i)
            # load pack retired
            if re.match(r'\s*load\s+pack\b', raw):
                # RETIRED, and superseded twice over rather than merely unbuilt. A langmap is
                # loaded where it is used (`EN -> klingon using maps/en-klingon.langmap`), and
                # a service arrives by being named (`servicename.actionname`), so there is no
                # remaining job for a separate loading step. It had no executor at all, so a
                # program using it checked clean and then died with the generic no-executor
                # message, which says nothing about what to write instead.
                self.ctx.error("`load pack` is retired.", i,
                    hint="Nothing needs loading first. A language map is named where it is "
                         "used (`EN -> fr using maps/en-fr.langmap`), and a service is "
                         "called by name (`servicename.actionname`).")
            # set retired. The retired statement is `set <name> <value>`; a field or variable CALLED
            # set (`set as int`, a tennis score) is an ordinary name (RULED by Ron 2026-10-09).
            if re.match(r'\s*set\s+(?!(?:as|is|to|default)\b)[A-Za-z_]', raw):
                # RETIRED, not warned. A warning is silent acceptance with extra steps: the
                # code still runs, so the dead keyword survives in docs and comes back as canon.
                self.ctx.error("`set` is retired.", i,
                    hint="Write the declaration directly: `name <value>` (the `=` is optional "
                         "sugar). Use `hold` to freeze until released, or `lock` for a "
                         "permanent constant.")
            # route retired
            if re.match(r'\s*route\s+(GET|POST|PUT|DELETE|PATCH)\b', raw, re.I):
                self.ctx.warn("'route' is retired.", i,
                    hint="Write a handler on its own: `request for sh.X at /path`, or `listen for sh.X at /path` for a write. Use `map route` for explicit routing.", code="route_retired")
            # emit retired
            if re.match(r'\s*emit\b', s):
                self.ctx.warn("'emit' is retired and reserved.", i,
                    hint="There is no replacement construct for it. Rename the variable, or "
                         "remove the line if it was left over from an earlier draft.", code="emit_retired")
            # A type label on a hold/assignment (space form) is parsed but dropped --
            # it does not coerce. Casting is the expression form: hold x = value as.int
            if re.match(r'\s*(?:hold|set)\s+[\w.]+\s+as\s+\w', raw) and ' as.' not in raw:
                self.ctx.warn("A type label on a hold/assignment does not convert the value.", i,
                    hint="To coerce, cast in the value: hold x = value as.int. A bare 'as <type>' here is ignored.", code="type_label_does_not_convert")
            # <-> bidirectional arrow -- reserved. Valid ONLY inside a languages
            # map block (or an inline langmap using 'using'). Anywhere else
            # (notably miomap field mapping) it is a compile error.
            if re.search(r'<->', s):
                prior = '\n'.join(self.lines[max(0, i-8):i])
                # Note: match the WORD 'languages', not a loose 'map' (which would
                # falsely match 'miomap' and suppress the error).
                in_languages = bool(re.search(r'\blanguages\b', prior)) or bool(re.search(r'\busing\s+', s))
                # Since T1-MAP-EXTRACTION a `map ... data ...` pipeline is the other place all
                # three arrow directions are real and carry meaning, so it is exempt too.
                if not in_languages and not self._in_map_data(i):
                    self.ctx.error(
                        "'<->' (bidirectional arrow) is reserved and not supported here.",
                        i,
                        hint="Use '->' for one-directional miomap field mapping. "
                             "'<->' is reserved for languages map blocks only.")
            # modify every in [collection] without noun -- compile error
            if re.search(r'\bmodify\s+every\s+in\b', s):
                self.ctx.error(
                    "'modify every in [collection]' requires a noun between 'every' and 'in'.",
                    i,
                    hint="Fix: 'modify every portrait in portrait_file' -- not 'modify every in portrait_file'."
                )

    def _walk(self, node):
        if isinstance(node, Token):
            return
        if not isinstance(node, Tree):
            return
        self._check_trailing_guard_body(node)
        handler = getattr(self, f"_v_{node.data}", None)
        if handler:
            handler(node)
        else:
            for c in node.children:
                self._walk(c)

    def _check_trailing_guard_body(self, node):
        """A trailing `if`/`unless` guard never opens a block. If the next statement
        in the same block is indented FURTHER than the guarded statement, it looks
        guarded by the condition but actually runs unconditionally -- a silent trap
        (verified: with the condition false, the guarded statement is suppressed but
        the indented line below it still runs). The AST flattens the indented line
        into a sibling, so we catch it here on the parse tree, where indentation
        (meta.column) is still visible.

        A trailing guard is an IF_KW / UNLESS_KW token sitting as a DIRECT child of a
        `statement` node (the leading-if block form parses as `retired_if_block`, a
        different node, and is reported separately -- this never double-fires on it).
        """
        stmts = [c for c in node.children
                 if isinstance(c, Tree) and c.data == "statement"]
        for i in range(len(stmts) - 1):
            cur, nxt = stmts[i], stmts[i + 1]
            guard = next((c for c in cur.children
                          if isinstance(c, Token) and c.type in ("IF_KW", "UNLESS")),
                         None)
            if guard is None:
                continue
            cur_col = getattr(cur.meta, "column", None) if not getattr(cur.meta, "empty", True) else None
            nxt_col = getattr(nxt.meta, "column", None) if not getattr(nxt.meta, "empty", True) else None
            if cur_col is None or nxt_col is None:
                continue
            if nxt_col > cur_col:
                nxt_line = getattr(nxt.meta, "line", 0) if not getattr(nxt.meta, "empty", True) else 0
                self.ctx.errors.append(CompileError(
                    f"A trailing `{guard}` guard does not open a block. The line "
                    f"indented beneath it runs unconditionally -- it only LOOKS "
                    f"guarded by the condition.",
                    nxt_line or 0,
                    hint=("Give that line its own trailing guard on its own line, or "
                          "use check/when to guard a block: `check x / when ... / "
                          "... / check: done`.")))

    def _block(self, tree, name, suppress_closer_error=False):
        line = get_line(tree)
        self.ctx.push_block(name, line)
        closer = None
        for c in tree.children:
            if isinstance(c, Tree) and c.data == "closer":
                closer = c
            else:
                self._walk(c)
        if not suppress_closer_error:
            validate_closer(self.ctx, closer, name, line)
        self.ctx.pop_block()

    # WHAT EACH COMPLIANCE ACTION ACTUALLY DOES, checked by running each one and reading the
    # database back, not by reading the old warning. All five used to share one message saying
    # every one of them is declared but not executed and will not run, which is false for three
    # of them in two different directions.
    #
    #   cm.retain / cm.expire  RECORD a policy in the compliance trail. The statement runs. What
    #                          does not happen is the deletion when the period ends.
    #   cm.lock                RECORDS a legal hold AND ENFORCES it: a later `cm.purge` of that
    #                          target is refused, loudly, with its own refusal record. Telling a
    #                          coder this does nothing is the dangerous direction on a legal hold.
    #   cm.report / cm.notify  STOP the program if reached. They are commercial-runtime
    #                          capabilities, and a message saying they merely will not run
    #                          understates it: the program does not continue past them.
    _CM_ACTION_NOTES = {
        'CM_RETAIN': ("'cm.retain' records a retention policy in the compliance trail; nothing "
                      "is kept or removed by it when the period ends.",
                      "Perform the expiry yourself when the period is up "
                      "(cm.purge from db.<table> / match ... / reason \"...\")."),
        'CM_EXPIRE': ("'cm.expire' records an expiry policy in the compliance trail; nothing is "
                      "deleted by it when the period ends.",
                      "Perform the deletion yourself when the period is up "
                      "(cm.purge from db.<table> / match ... / reason \"...\")."),
        'CM_REPORT': ("'cm.report' is a commercial-runtime capability and will STOP this program "
                      "if it is reached; no report is filed.",
                      "Remove it, or file the report through your own path, until you are on "
                      "the commercial runtime."),
        'CM_NOTIFY': ("'cm.notify' is a commercial-runtime capability and will STOP this program "
                      "if it is reached; no notification is sent.",
                      "Remove it, or send the notification through your own path "
                      "(miomail.send / miolog.alert), until you are on the commercial runtime."),
    }

    def _v_cm_action_stmt(self, tree):
        head = next((c for c in tree.children if isinstance(c, Token)
                     and str(c.type).startswith('CM_')), None)
        note = self._CM_ACTION_NOTES.get(str(head.type) if head is not None else '')
        # cm.lock is deliberately absent from the table: it works, so it gets no warning.
        if note:
            self.ctx.warn(note[0], get_line(tree), hint=note[1], code="cm_action_note")
        for c in tree.children:
            self._walk(c)

    def _v_notify_stmt(self, tree):
        # `notify ... via email` runs (T1-TEMPLATE); any other channel is refused by the AST
        # transformer (notify_channel_not_built), so there is no blanket warning left to give.
        for c in tree.children:
            self._walk(c)

    def _v_require_role_decl(self, tree):
        line = get_line(tree)
        # Check role_val children -- warn if bare NAME (no quotes)
        for child in find_all_subtrees(tree, 'role_val'):
            tok = field_name_token(child)
            str_tok = first_token(child, 'STRING')
            if tok and not str_tok:
                self.ctx.warn(f"Role value '{tok}' should be in quotes.", line,
                    hint=f'Use require role "{tok}" -- all role values are strings and go in quotes.', code="role_unquoted")
        for c in tree.children:
            self._walk(c)

    # Declarations
    def _v_sector_decl(self, tree):
        # Read full dotted sector name e.g. "education.us.nc.k12.high-school"
        segments = []
        def collect_segs(node):
            if hasattr(node, 'type') and node.type == 'SECTOR_SEG':
                segments.append(str(node).lower())
            elif hasattr(node, 'children'):
                for child in node.children:
                    collect_segs(child)
        collect_segs(tree)
        self._v_sector_line_ends(tree, segments)
        if segments and self.ctx.sector_full and self.ctx.sector_full != ".".join(segments):
            # ONE SECTOR PER FILE (the last-wins sweep, 2026-11-17): a second `sector:` line replaced
            # the first, so a program read as governed by both was governed by the last. The same
            # line repeated changes nothing and stays legal.
            _ln = getattr(getattr(tree, 'meta', None), 'line', 0) or 0
            self.ctx.error(
                f"Line {_ln}: this file declares a second sector, `{', '.join(segments)}`, after "
                f"`{self.ctx.sector_full.replace('.', ', ')}`. A program is governed by one sector "
                f"declaration, so the second would replace the first.",
                _ln,
                hint="Keep one line. To narrow a sector, list its levels on that line:\n"
                     f"    sector: {self.ctx.sector_full.replace('.', ', ')}, <level>",
                code="sector_declared_twice")
            return
        if segments:
            full_name = ".".join(segments)
            self.ctx.sector      = segments[0]   # base for .financial/.healthcare checks
            self.ctx.sector_base = segments[0]
            self.ctx.sector_full = full_name
            # AN UNRESOLVED SECTOR WARNS AND RUNS (OR-0, RULED by Ron 2026-10-12). 2cfaa31 made it
            # refuse; that contradicted the ruling and is reversed here. The warning names the sector,
            # says no sector rules are applied, and hints the nearest installed profile. A certified
            # profile that is present but fails to verify still refuses below, unchanged.
            from mohio_sector_loader import (find_sector_profile as _fsp,
                                             sector_requires_license as _srl,
                                             sector_not_found_message as _snfm)
            _line = getattr(getattr(tree, 'meta', None), 'line', 0) or 0
            if _fsp(full_name) is None and not _srl(full_name):
                self.ctx.warn(_snfm(full_name), _line, code="sector_name_format")
            else:
                self._check_sector_trust(full_name, getattr(tree, 'meta', None))
        for c in tree.children:
            self._walk(c)

        # Load sector profile if available. A certified `.sector` that fails to verify FAILS CLOSED:
        # surface a compile error naming the file and why, and never fall back to a same-named `.mho`.
        try:
            from mohio_sector_loader import (get_sector_profile, SectorVerificationError,
                                             SectorUnenforceableRuleError, SectorUnreadableLineError)
            try:
                profile = get_sector_profile(self.ctx.sector_full or self.ctx.sector_base)
                self.ctx.sector_profile = profile
                # A level of the declaration with no profile adds nothing (broadest first, RULED
                # 2026-10-13); say so rather than let the declaration read as fully governed.
                from mohio_sector_loader import missing_level_message as _mlm
                _mline = getattr(getattr(tree, 'meta', None), 'line', 0) or 0
                for _lvl, _slug in (getattr(profile, 'missing_levels', None) or []):
                    self.ctx.warn(_mlm(self.ctx.sector_full or self.ctx.sector_base, _lvl, _slug), _mline, code="sector_level_message")
            except SectorVerificationError as _e:
                line = getattr(getattr(tree, 'meta', None), 'line', 0) or 0
                self.ctx.error(str(_e), line,
                    hint="A certified profile is a .sector signed by Mohio. A free community profile is "
                         "a .mho file. Refused rather than downgraded, so a certified profile is never "
                         "silently replaced by an unverified one.")
                self.ctx.sector_profile = None
            except SectorUnenforceableRuleError as _e:
                # Same shape as the verification failure above: a deliberate refusal, not a crash.
                # A profile naming a rule this loader does not enforce (mfa/session/lockout/password)
                # must refuse at CHECK time too, not only surface as a runtime surprise at `mio run`.
                line = getattr(getattr(tree, 'meta', None), 'line', 0) or 0
                # An unreadable line names its own fix in the message; the security-requirements hint
                # is about the unenforced-rule refusal only, and sent a reader after the wrong block.
                self.ctx.error(str(_e), line,
                    hint=("Correct or remove the profile line the message names; a line the loader "
                          "cannot read refuses rather than doing nothing."
                          if isinstance(_e, SectorUnreadableLineError) else
                          "Remove the unenforced rule lines from the sector profile, or drop the "
                          "`security requirements` block. `require role` covers access control today."))
                self.ctx.sector_profile = None
        except ImportError:
            self.ctx.sector_profile = None

    def _v_sector_line_ends(self, tree, segments):
        """A sector declaration is exactly one line, its levels separated by commas.

        Two slips parse as something else and quietly change what the program is governed by,
        measured through `mio run` and `mio check` 2026-11-17:
          * a TRAILING COMMA joins the next line into the declaration. `sector: club,` above
            `lock greeting = "hi"` read `lock` as a sector level with no profile, which only
            warned, and the program ran with `greeting` an ordinary, changeable value.
          * a MISSING COMMA ends the declaration at the first level. `sector: club club` above a
            `connect` line is the sector `club` and then a statement `club`, which only warned as
            an unread value, so the second level was never applied.
        Where the joined text does not parse (`sector: club,` above `show "hi"`), the parser
        already refuses, naming line 1.
        Both refuse here, on the parse tree, so text in a page that happens to start with
        `sector:` is never mistaken for one.
        """
        line = getattr(getattr(tree, 'meta', None), 'line', 0) or 0
        if not line or not self.lines or line > len(self.lines):
            return
        written = self.lines[line - 1].strip()
        seg_toks = []

        def _collect(node):
            if hasattr(node, 'type') and node.type == 'SECTOR_SEG':
                seg_toks.append(node)
            elif hasattr(node, 'children'):
                for child in node.children:
                    _collect(child)
        _collect(tree)
        joined = [t for t in seg_toks if getattr(t, 'line', line) != line]
        if joined:
            on_line = [str(t) for t in seg_toks if getattr(t, 'line', line) == line]
            self.ctx.error(
                f"Line {line}: `{written}` ends in a comma, so the next line was read as a sector "
                f"level (`{joined[0]}`) instead of as its own line. A sector declaration is one line.",
                line,
                hint=f"Remove the trailing comma:\n    sector: {', '.join(on_line)}",
                code="sector_line_trailing_comma")
            return
        end_line = getattr(getattr(tree, 'meta', None), 'end_line', line) or line
        end_col = getattr(getattr(tree, 'meta', None), 'end_column', 0) or 0
        if end_line != line or not end_col:
            return
        rest = self.lines[line - 1][end_col - 1:]
        for _c in ("//", "/*"):
            if _c in rest:
                rest = rest[:rest.index(_c)]
        rest = rest.strip()
        if rest:
            levels = [str(t) for t in seg_toks] + rest.replace(",", " ").split()
            self.ctx.error(
                f"Line {line}: `{rest}` follows the sector levels on the same line without a comma, "
                f"so it is not a level: the program is governed by `{', '.join(str(t) for t in seg_toks)}` "
                f"alone. Sector levels are separated by commas.",
                line,
                hint=f"Write:\n    sector: {', '.join(levels)}\nor move `{rest}` to its own line.",
                code="sector_line_extra_words")

    def _check_sector_trust(self, sector_name, meta):
        line = getattr(meta, 'line', 0) if meta else 0
        # PAYGATE KEYS ON TIER, NOT NAME (Ron's Batch-14 ruling). A pioneer's own self-built profile
        # is a `.mho` and must NEVER be refused for its name, so the old name-based refusal (a
        # PAID_SECTORS name required a license) is gone. Authenticity of a certified `.sector` is
        # enforced by signature in the loader (fail closed); ENTITLEMENT (is this customer licensed
        # for certified profiles) is a BACKEND decision and is deliberately NOT built here.
        # Sector truth lives in the loader, not here. The profile's real tier
        # drives the guidance warning, and the loader decides whether a base is known,
        # so a loaded profile (a demo or a licensed profile) is never misflagged.
        from mohio_sector_loader import sector_tier, is_known_sector_base, PAID_SECTORS
        base = sector_name.split(".")[0]
        tier = sector_tier(sector_name)   # from the loaded profile; None if no profile
        if tier == "official":
            pass  # official profile -- no warning
        elif tier == "certified":
            self.ctx.warnings.append(CompileWarning(
                f"sector: {sector_name} is Mohio-certified but not actively maintained. "
                f"Verify it reflects current regulations before deployment.",
                line,
                hint="Run 'mio check --sector-verify' to check profile currency.",
            code="sector_unmaintained"))
        elif tier is None and base.lower() in PAID_SECTORS:
            # A licensed/official sector whose profile isn't bundled with the open
            # compiler. The interpreter reports the licensed-profile note separately.
            pass
        else:
            self.ctx.warnings.append(CompileWarning(
                f"sector: {sector_name} is a community or unverified profile. "
                f"Review carefully before production use.",
                line,
                hint="Use an official Mohio sector profile for production compliance.",
            code="sector_community_profile"))
        if not is_known_sector_base(sector_name):
            self.ctx.warnings.append(CompileWarning(
                f"Unrecognized sector base '{base}'. If custom, ensure it extends a known base.",
                line,
                hint="Use a paid/enterprise base or provide a matching .sector profile.",
            code="sector_base_unrecognized"))

    def _check_reserved_name(self, name, context, line):
        """Check if a name is a reserved Mohio word. Fatal error if so."""
        name_lower = name.strip().lower()
        if name_lower in MOHIO_RESERVED_EXACT:
            what = MOHIO_RESERVED_WHAT.get(name_lower, "a Mohio built-in namespace")
            # Suggest an alternative
            suggestions = {
                "on": "on_result, outcome, status",
                "do": "do_action, action, run_task", 
                "while": "while_active, is_active, running",
                "ai": "ai_score, ai_result, model_output",
                "sh": "shape_data, shape_ref, record",
                "env": "env_config, config, settings",
            }
            suggestion = suggestions.get(name_lower, f"{name_lower}_value or {name_lower}_data")
            self.ctx.errors.append(CompileError(
                f"`{name}` is reserved; it is the Mohio {what}. "
                f"Use '{suggestion}' or similar instead.",
                line,
                hint=f"Reserved words cannot be used as {context} names. "
                     f"See mohio.io/docs/reserved-words"
            ))
            return True
        return False


    def _v_compliance_decl(self, tree):
        t = field_name_token(tree)
        if t:
            self.ctx.compliance.append(str(t).upper())
        for c in tree.children:
            self._walk(c)

    # Data blocks
    def _v_retrieve_block(self, t): self._block(t, "retrieve")
    def _v_retrieve_mod_block(self, t):
        tok = first_token(t, "RETRIEVE_MOD")
        self._block(t, str(tok) if tok else "retrieve")
    def _v_find_block(self, t): self._block(t, "find")
    def _v_grab_block(self, t): self._block(t, "grab")
    def _v_get_block(self, t): self._block(t, "get")
    def _v_pull_block(self, t): self._block(t, "pull")
    def _v_compare_block(self, t): self._block(t, "compare")
    def _v_summarize_block(self, t): self._block(t, "summarize")
    def _v_calculate_block(self, t): self._block(t, "calculate")
    def _v_join_block(self, t): self._block(t, "with")

    def _v_save_block(self, tree):
        line = get_line(tree)
        if self.ctx.financial:
            for fv in find_all_subtrees(tree, "save_field"):
                tok = field_name_token(fv)
                if tok and str(tok).lower() in PCI_NEVER_STORE:
                    self.ctx.error(f"PCI violation -- '{tok}' cannot be stored (sector: financial).",
                        get_line(fv) or line,
                        hint="card_cvv must never be stored -- PCI-DSS v4. Tokenize immediately.")
        # Warn on dynamic field names -- cannot validate at compile time
        for fv in find_all_subtrees(tree, "save_field"):
            text = tree_to_str(fv)
            if "set field" in text.lower():
                self.ctx.warn(
                    "Dynamic field assignment -- cannot validate field name at compile time.",
                    get_line(fv) or line,
                    hint="'set field' resolves the column name at runtime. "
                         "Ensure the value is a valid column name before executing.",
                code="dynamic_field_assignment")
        self._block(tree, "save")

    def _v_save_or_update_block(self, t):
        """save or update / upsert -- both are valid block names for the closer."""
        line = get_line(t)
        self.ctx.push_block("save", line)
        closer = None
        for c in t.children:
            if isinstance(c, Tree) and c.data == "closer":
                closer = c
            else:
                self._walk(c)
        # Accept either "save" or "upsert" as the closer name
        if closer:
            found, _as = extract_closer_name(closer)
            if found not in ("", "save", "upsert", "save or update"):
                self.ctx.error(
                    f"Closer mismatch -- '{found}: done' closes the wrong block.",
                    get_line(closer),
                    hint=f"Use 'upsert: done' or 'save: done' to close this block."
                )
        self.ctx.pop_block()
    def _v_save_all_block(self, t): self._block(t, "save")
    def _v_update_block(self, t): self._block(t, "update")
    def _v_remove_block(self, t): self._block(t, "remove")
    def _v_remove_all_block(self, t): self._block(t, "remove.all")
    def _v_check_mioql_block(self, t): self._block(t, "check")

    def _v_create_block(self, tree):
        line = get_line(tree)
        if find_subtree(tree, "find_block"):
            self.ctx.error("'find' inside 'create' is not valid.", line,
                hint="Run find first in its own block, then use the result in create.")
        self._block(tree, "create")

    def _v_make_retired_block(self, tree):
        # 'make' is retired -> 'create'. Surface a clean check error (the AST
        # transform also fails loud at run time).
        self.ctx.error("'make' is retired -- use 'create'.", get_line(tree),
            hint="Rename 'make' to 'create' (and 'make: done' to 'create: done'). "
                 "create builds from pieces; ai.create builds from nothing via AI.")

    def _v_apply_block(self, t): self._block(t, "apply")
    def _v_apply_collection_block(self, t): self._block(t, "apply")

    def _v_modify_block(self, tree):
        line = get_line(tree)
        if re.search(r'\bmodify\s+every\s+in\b', tree_to_str(tree)):
            self.ctx.error("'modify every in' requires a noun between 'every' and 'in'.", line,
                hint="Fix: 'modify every portrait in portrait_file'.")
        self._block(tree, "modify")

    def _v_copy_block(self, t): self._block(t, "copy")
    def _v_call_block(self, tree):
        # call is the canonical task-invocation verb (linked to task).
        self._block(tree, "call")

    def _v_run_block(self, t): self._block(t, "run")

    def _v_request_outbound_block(self, t): self._block(t, "request")
    def _v_request_inbound_block(self, t): self._block(t, "request")

    # AI blocks
    def _v_ai_decide_block(self, tree):
        line = get_line(tree)
        tok = field_name_token(tree)
        name = str(tok) if tok else "unknown"
        text = tree_to_str(tree)

        # Sector confidence floor check
        if self.ctx.sector_profile and self.ctx.sector_profile.confidence_floors:
            profile = self.ctx.sector_profile
            floor = profile.get_confidence_floor(name)
            if floor > 0:
                # Extract declared confidence from the block
                conf_match = re.search(r'(?:confidence\s+)?above\s+([\d.]+)', text)
                if conf_match:
                    declared = float(conf_match.group(1))
                    if declared < floor:
                        # sec.non_critical (WITH a reason) is the explicit, audited
                        # exemption for a non-regulatory decision. Check raw source --
                        # the same basis the security report uses -- so the rule is
                        # identical in both places (see noncritical_status).
                        block_src = ("\n".join(self.lines[max(0, line-1): line + 15])
                                     if self.lines else text)
                        present, has_reason = noncritical_status(block_src)
                        if present and has_reason:
                            pass   # justified exemption -- floor suppressed; logged as an audit notice
                        elif present:
                            self.ctx.errors.append(CompileError(
                                f"ai.decide '{name}' uses sec.non_critical without a reason.",
                                line,
                                code="SEC_NONCRITICAL_NO_REASON",
                                hint='Every override must be justified and is logged: '
                                     'sec.non_critical reason "why this decision is non-regulatory".'))
                        else:
                            self.ctx.errors.append(CompileError(
                                f"ai.decide '{name}' confidence {declared} is below the "
                                f"{self.ctx.sector_base} sector floor of {floor}.",
                                line,
                                code="SECTOR_CONFIDENCE_FLOOR",
                                hint=f"Raise confidence to at least {floor} for "
                                     f"{self.ctx.sector_base} sector compliance, or, if this "
                                     f'decision is non-regulatory, add sec.non_critical reason "...". '
                                     f"See: mohio.io/docs/sectors/{self.ctx.sector_base}"
                            ))
        # T1-SILENT-SWEEP-BATCH6-10 (2026-08-15): checked raw `text` before -- a quoted
        # string anywhere in the block containing "not confident"/"ai.audit" (e.g. a
        # `reason "not confident this call is safe"` note) silently satisfied a
        # compliance-critical check with no real block present. See
        # strip_quoted_string_contents's own docstring.
        # COMPILE-TIME REFUSAL is the standing rule where the compiler can SEE an unbuilt
        # construct -- and it can see this one: `returns sh.X` is right there in the source.
        # Refusing here rather than at runtime means the developer learns before deploying,
        # not from a decision that quietly never ran.
        _type_node = find_subtree(tree, 'type_name')
        _rt = tree_to_str(_type_node).strip() if _type_node is not None else ''
        if _rt:
            from mohio_runtime_vocab import AI_DECIDE_RETURN_TYPES, _ai_return_type_message
            if _rt.lower() not in AI_DECIDE_RETURN_TYPES:
                _msg = _ai_return_type_message(_rt).split(chr(10))
                self.ctx.error(_msg[0], line,
                               hint=chr(10).join(l.strip() for l in _msg[1:]))

        _scrubbed = strip_quoted_string_contents(text)
        # C1: STRUCTURAL, not substring. `not confident` must be a real block carrying real
        # statements -- see has_real_block. The old `"not confident" in _scrubbed` passed an
        # EMPTY fallback, so the compliance guarantee could be satisfied by a dead shell.
        has_nc = has_real_block(tree, 'not_confident_block')
        _nc_present = bool(find_all_subtrees(tree, 'not_confident_block'))
        # A + B: STRUCTURAL too, following C1's template rather than repeating the substring
        # mistake. `ai_audit_stmt` is `AI_AUDIT TO NAME` -- a statement, not a body-carrying
        # block, so its mere presence as a subtree IS the guarantee (its destination name is
        # separately a hard build error already). `on.failure` DOES carry a body, so it goes
        # through has_real_block: an empty handler is the same dead shell C1 refuses.
        has_audit = bool(find_all_subtrees(tree, 'ai_audit_stmt'))
        has_onfail = has_real_block(tree, 'on_failure_handler')
        _onfail_present = bool(find_all_subtrees(tree, 'on_failure_handler'))
        audit_pos = _scrubbed.find("ai.audit")
        nc_pos = _scrubbed.lower().find("not confident")
        audit_first = audit_pos != -1 and nc_pos != -1 and audit_pos < nc_pos

        if not has_nc:
            if _nc_present:
                # C1: the block is there and does nothing. Named separately from "missing"
                # because it is a different mistake -- the developer believes they wrote a
                # fallback. The hint used to blame the `check confidence above` mis-grouping and
                # steer people off the LOCKED canonical spelling onto the bare one. That
                # mis-grouping was fixed in the grammar (2026-09-02, Q111 / Finding 7): the
                # fallback now keeps its body in every clause ordering, so the only way to reach
                # this error is an actually-empty block, and the old advice would send a coder to
                # change a line that is correct.
                self.ctx.error(
                    f"ai.decide '{name}' has an EMPTY 'not confident' block.", line,
                    hint="A fallback that runs nothing is not a fallback. Put at least one "
                         "statement inside it, indented under `not confident` -- what should "
                         "happen when the AI is not sure enough: route to a human, return a safe "
                         "default, or log the uncertainty.",
                    code="ai_decide_empty_not_confident")
            else:
                self.ctx.error(f"ai.decide '{name}' is missing a 'not confident' block.", line,
                    hint=f"Every ai.decide must define what happens when confidence falls below threshold.\nAdd 'not confident' inside 'ai.decide {name}'.",
                    code="ai_decide_no_not_confident")
        if has_audit and has_nc and not audit_first:
            self.ctx.error(f"ai.decide '{name}' -- ai.audit must appear before 'not confident'.", line,
                hint="Move ai.audit above the 'not confident' block.",
                code="ai_decide_audit_order")
        # A (2026-08-27): was a WARNING, so two of the three advertised compile-time AI
        # guarantees were not guarantees at all. Now an ERROR, consistent with ai.audit's
        # DESTINATION name, which was already a hard build error -- it made no sense to refuse
        # a badly-named audit log while permitting no audit log at all.
        if not has_audit:
            self.ctx.error(f"ai.decide '{name}' has no 'ai.audit' declaration.", line,
                hint="Add 'ai.audit to [log_name]' so this AI decision produces an immutable record.\n"
                     "An unaudited AI decision cannot be reviewed or defended after the fact.",
                code="ai_decide_no_audit")
        # B (2026-08-27): no detector existed at all -- removing on.failure produced nothing,
        # not even a warning. Structural, per C1: an EMPTY handler is refused too, because a
        # handler that runs nothing leaves the failure unhandled exactly as if it were absent.
        if not has_onfail:
            if _onfail_present:
                self.ctx.error(
                    f"ai.decide '{name}' has an EMPTY 'on.failure' handler.", line,
                    hint="A handler that runs nothing does not handle anything. Put at least "
                         "one statement inside it.",
                    code="ai_decide_empty_on_failure")
            else:
                self.ctx.error(f"ai.decide '{name}' has no 'on.failure' handler.", line,
                    hint=f"Add 'on.failure' inside 'ai.decide {name}' so the program says what "
                         f"happens when the AI service itself is unreachable.\n"
                         f"Without it a provider outage becomes an unhandled error at runtime.",
                    code="ai_decide_no_on_failure")
        self._block(tree, "ai.decide")

    def _v_ai_override_stmt(self, tree):
        line = get_line(tree)
        text = tree_to_str(tree)
        # E008 -- missing 'by' attribution
        if not re.search(r'\bby\b', text):
            self.ctx.error("ai.override E008: missing 'by' attribution.", line,
                hint="Add 'by [reviewer_id]' -- who made this correction must be recorded.")
        # E009 -- missing decision correction value
        if not re.search(r'\breason\b', text):
            pass  # reason is E010, checked below
        # E009 -- missing decision correction value
        # Must have a line that is the decision name followed by a value
        # e.g. "isFraudulent false" or "approved true"
        lines_in_block = text.splitlines()
        has_decision_value = any(
            re.match(r'\s+\w+\s+(true|false|\d+|"[^"]*")', l)
            for l in lines_in_block
            if 'by' not in l.lower() and 'reason' not in l.lower() and 'to' not in l.lower()
        )
        if not has_decision_value:
            self.ctx.error("ai.override E009: missing decision correction value.", line,
                hint="Add the decision name and new value, e.g.: isFraudulent false")

        # E010 -- missing reason
        if not re.search(r'\breason\b', text):
            self.ctx.error("ai.override E010: missing 'reason' declaration.", line,
                hint="Add: reason \"Your explanation here\" -- E010 requires a reason string.")
        for c in tree.children:
            self._walk(c)

    def _v_ai_connect_block(self, t): self._block(t, "ai.connect")
    def _v_ai_explain_block(self, tree):
        for c in tree.children:
            self._walk(c)

    def _v_ai_resolve_block(self, tree):
        line = get_line(tree)
        # T1-SILENT-SWEEP-BATCH7 (2026-08-15): the substring checks below used to search
        # tree_to_str(tree)'s flattened text for the literal words "cache"/"learned"/"live" --
        # but `_CACHE`/`_LEARNED`/`_LIVE` are underscore-prefixed Lark terminals, filtered out
        # of the tree entirely (standard Lark convention), so their matched text NEVER
        # appears in tree_to_str's output for a real declaration. The check false-positived
        # as "missing" even on a genuinely correct `cache NAME` / `learned ...` / `live
        # ai.decide X` block (confirmed: reproduced with all three real tiers declared,
        # still reported "missing: live"). Fixed to look at the actual tree structure instead
        # of text: each tier's grammar rule is ALIASED (`_CACHE NAME -> resolve_cache`, etc.),
        # and Lark's alias survives on the resulting subtree's `.data` even though the
        # underlying keyword terminal itself does not survive as a token -- find_subtree
        # (already used elsewhere in this file) finds these directly, no string matching.
        has_cache = find_subtree(tree, 'resolve_cache') is not None
        has_learned = find_subtree(tree, 'resolve_learned') is not None
        has_live = find_subtree(tree, 'resolve_live') is not None
        if not (has_cache and has_learned and has_live):
            missing = [t for t, h in [('cache', has_cache), ('learned', has_learned), ('live', has_live)] if not h]
            self.ctx.error(
                f"ai.resolve is missing: {', '.join(missing)}.",
                line,
                hint="ai.resolve requires all three tiers: cache, learned, and live."
            )
        self._block(tree, "ai.resolve")

    def _v_ai_agent_block(self, tree):
        line = get_line(tree)
        text = tree_to_str(tree)
        # T1-SILENT-SWEEP-BATCH6-10 (2026-08-15): checked raw `text` before -- a quoted
        # string containing "goal"/"name"/"limits"/"max steps"/"not confident" (e.g. a
        # `reason "no clear goal was set"` note) could silently satisfy these
        # compliance-critical checks. Scrubbing quoted-string CONTENTS is safe here even
        # for the quote-counting fallback below: the scrub only blanks what is BETWEEN a
        # pair of quote marks, never the quote characters themselves, so `.count('"')` is
        # identical on scrubbed vs raw text.
        _scrubbed = strip_quoted_string_contents(text)
        # goal or name satisfies the "what is this agent doing" requirement
        # tree_to_str drops grammar literals like "goal" -- check raw source instead
        raw_src = getattr(tree.meta, 'orig_text', '') if hasattr(tree, 'meta') else ''
        # Fallback: check if any string value exists in the block (goal produces a string)
        # The goal/name keywords are grammar literals lost in tree_to_str
        # but the goal VALUE (a string) is preserved
        has_goal = ('goal' in _scrubbed or 'name' in _scrubbed or
                    bool(raw_src and 'goal' in raw_src) or
                    _scrubbed.count('"') >= 2)  # goal requires a string value
        # limits satisfied by: limits block OR direct max steps/cost/time
        has_limits = ('limits' in _scrubbed or 'max steps' in _scrubbed
                      or 'max cost' in _scrubbed or 'max time' in _scrubbed)
        has_nc = 'not confident' in _scrubbed.lower()
        if not has_goal:
            self.ctx.error("ai.agent is missing a 'goal' declaration.", line,
                hint="Add: goal \"Description of what this agent does\"")
        if not has_limits:
            self.ctx.error("ai.agent is missing a limits declaration.", line,
                hint="Add 'max steps N' to prevent infinite loops and runaway token spend.")
        if not has_nc:
            self.ctx.warn("ai.agent has no 'not confident' block.", line,
                hint="Add 'not confident' -- what to do when the agent cannot complete with sufficient confidence.", code="ai_agent_no_not_confident")
        self._block(tree, "ai.agent")

    def _v_ai_create_stmt(self, tree):
        line = get_line(tree)
        if self.ctx.healthcare:
            text = tree_to_str(tree).lower()
            if "data" in text and any(f in text for f in PHI_FIELDS):
                if not ("realistic" in text and "0.0" in text):
                    self.ctx.error("ai.create data from PHI source requires 'realistic 0.0'.", line,
                        hint="Add 'realistic 0.0' to prevent generated data passing as real patient records.")
        for c in tree.children:
            self._walk(c)

    def _v_ai_create_block(self, tree):
        # A block-form ai.create makes a live AI generation call. Warn (not error) when
        # it generates from a source with no on.failure fallback, so a model outage is
        # handled gracefully instead of crashing the request.
        import re
        line = get_line(tree)
        text = tree_to_str(tree)
        if re.search(r'\bfrom\b', text) and 'on.failure' not in text:
            self.ctx.warn(
                "ai.create generates from a source via a live AI call but has no "
                "'on.failure' fallback.", line,
                hint="Add an 'on.failure' block inside ai.create so a model outage is "
                     "handled gracefully.", code="ai_create_no_failure")
        for c in tree.children:
            self._walk(c)

    # Structure blocks
    def _v_shape_decl(self, t):
        line = get_line(t)
        tok = field_name_token(t)
        if tok:
            self._check_reserved_name(str(tok), "shape", line)
        # Check shape fields against sector profile forbidden/never_store rules
        if self.ctx.sector_profile:
            profile = self.ctx.sector_profile
            # Fields arrive wrapped: shape_decl -> shape_body -> shape_field. The previous
            # version looked for a child whose rule name contained 'field' and found none,
            # because the direct children are `shape_body` -- so a never-store field passed the
            # compiler untouched while the profile correctly declared it forbidden. The rule
            # existed, the profile loaded, and nothing enforced either.
            def _shape_fields(node):
                for child in getattr(node, 'children', []):
                    data = str(getattr(child, 'data', ''))
                    if 'shape_field' in data:
                        yield child
                    elif 'shape_body' in data:
                        for inner in _shape_fields(child):
                            yield inner

            for field_node in _shape_fields(t):
                field_tok = field_name_token(field_node)
                if not field_tok:
                    continue
                fname = str(field_tok).lower()
                if profile.is_never_store(fname):
                    self.ctx.errors.append(CompileError(
                        f"Field '{fname}' is classified as never-store "
                        f"in {self.ctx.sector_base} sector profile. "
                        f"Use a tokenized identifier instead.",
                        get_line(field_node),
                        code="SECTOR_NEVER_STORE",
                        hint=f"Replace '{fname}' with a token reference. "
                             f"Raw {fname} must never be stored."
                    ))
        self._block(t, "shape")
    def _v_pattern_decl(self, t): self._block(t, "pattern")
    def _v_miomap_decl(self, t): self._block(t, "miomap")
    def _v_mioconnect_decl(self, t): self._block(t, "mioconnect")
    def _v_mioconnect_operation(self, t): self._block(t, "operation")
    def _v_miosearch_decl(self, t): self._block(t, "miosearch")
    def _v_miopdf_decl(self, t): self._block(t, "miopdf")
    def _v_mioimage_decl(self, t): self._block(t, "mioimage")
    def _v_miovalidate_decl(self, t): self._block(t, "miovalidate")

    def _v_task_decl(self, tree):
        line = get_line(tree)
        tok = field_name_token(tree)
        task_name = str(tok) if tok else "task"
        self._check_reserved_name(task_name, "task", line)
        closer = find_subtree(tree, "closer")
        suppress = False
        if closer:
            found, _as = extract_closer_name(closer)
            # If developer used taskName: done instead of task: done -- warn, not error
            if found and found != "task" and found == task_name:
                self.ctx.warn(f"Task closer '{task_name}: done' should be 'task: done'.",
                    get_line(closer) or line,
                    hint="The canonical task closer is 'task: done'. mio fmt converts automatically.", code="task_closer_named")
                suppress = True  # Don't also fire a closer mismatch error
        self._block(tree, "task", suppress_closer_error=suppress)


    def _v_hold_decl(self, tree):
        line = get_line(tree)
        tok = field_name_token(tree)
        if tok:
            self._check_reserved_name(str(tok), "variable", line)
        for c in tree.children:
            self._walk(c)

    def _v_assignment(self, tree):
        line = get_line(tree)
        tok = field_name_token(tree)
        if tok:
            self._check_reserved_name(str(tok), "variable", line)
        for c in tree.children:
            self._walk(c)

    def _v_connect_decl(self, tree):
        line = get_line(tree)
        # connect NAME as ... -- alias is the NAME (or type-word) token
        toks = [t for t in tree.children
                if hasattr(t, 'type') and t.type in _NAME_TOKENS]
        if toks:
            self._check_reserved_name(str(toks[0]), "connection", line)
        for c in tree.children:
            self._walk(c)

    def _v_journey_decl(self, t):
        line = get_line(t)
        tok = field_name_token(t)
        if tok:
            self._check_reserved_name(str(tok), "journey", line)
        self._block(t, "journey")
    def _v_saga_decl(self, t): self._block(t, "saga")
    def _v_step_block(self, t): self._block(t, "step")
    def _v_timespan_decl(self, t): self._block(t, "timespan")
    def _v_listen_block(self, t):
        self._block(t, "listen")
        # `listen for sh.X` IS the handler for arriving data (RULED 2026-10-07; `new` is not a
        # handler), so its request reads get the same shape allowlist `new sh.X` had. Without this,
        # migrating a handler from `new` to `listen for` silently dropped the check-time refusal of
        # an undeclared `request.<field>`. A `listen for` with no shape on it finds none and is
        # unaffected.
        self._q13_request_allowlist(t)
    def _v_retrieve_body(self, t):
        """`expect sh.X as NAME` inside a query body is declared but not built -- refuse it.

        The clause is a BARE TOKEN alternative in the grammar (`EXPECT SH_REF AS NAME`), so it
        produces no AST node, and the transformer's node-class body filter drops it without a
        word. The consequence surfaced later and elsewhere: the program checked clean, then
        died at runtime with `undeclared_variable: 'casted'` -- a name the developer plainly
        DID declare, on a line the error never mentions.

        Refused at CHECK time, per the standing rule and matching the guard just ported to
        `find`: an unbuilt clause says so where it is written, rather than doing nothing and
        letting a downstream read take the blame. Refused-now, wire-later -- the cast-capture
        capability itself is a queued feature, not a deferred fix.
        """
        _toks = [c for c in t.children if isinstance(c, Token)]
        _expect = next((tk for tk in _toks if tk.type == 'EXPECT'), None)
        if _expect is not None and any(tk.type == 'SH_REF' for tk in _toks):
            _shape = next((str(tk) for tk in _toks if tk.type == 'SH_REF'), 'sh.X')
            _name = next((str(tk) for tk in _toks if tk.type == 'NAME'), 'name')
            self.ctx.error(
                f"`expect {_shape} as {_name}` is declared but not yet built.",
                getattr(_expect, 'line', get_line(t)),
                hint=(f"The clause parses and then does nothing: `{_name}` is never created, "
                      f"so the next line that reads it fails with "
                      f"\"variable '{_name}' is not declared\" -- pointing at the wrong "
                      f"place.\n"
                      f"    Remove it for now and read the rows directly; cast-capture is on "
                      f"the roadmap."))
        for c in t.children:
            self._walk(c)

    def _v_new_block(self, t):
        self._block(t, "new")
        self._q13_request_allowlist(t)

    def _q13_request_allowlist(self, t):
        """Q13: inside `new sh.X`, `request.<field>` must name a field the shape declares.

        The shape IS the allowlist. Statically decidable here because the handler names its
        shape (`SH_REF`), so a reference to a field that shape does not declare is a contract
        violation the compiler can see -- no runtime payload needed.

        SCOPE, deliberately narrow (2026-08-30): this rejects UNDECLARED fields only. It does
        NOT enforce the shape's declared CONSTRAINTS (required/min/max/allowed) on the write
        path -- that half needs a shape-to-table binding the language does not have yet, and
        that design is paused. Allowlist-rejection is true under any binding design, so it can
        land now; constraint-on-write cannot.

        Only the explicit `request.<field>` form is checked. A BARE `<field>` also resolves
        from the payload, but a bare name is ambiguous with an ordinary local variable, and
        guessing there would produce false errors on correct programs.
        """
        sh_tok = next((c for c in t.children
                       if isinstance(c, Token) and c.type == 'SH_REF'), None)
        if sh_tok is None:
            return
        shape_name = str(sh_tok).split('.', 1)[-1]
        shapes = getattr(self, '_q13_shapes', None)
        if shapes is None:
            shapes = self._q13_shapes = _shape_field_names(self.tree)
        declared = shapes.get(shape_name)
        if declared is None:
            # No such shape -- a different diagnostic owns that.
            return
        fieldless = not declared
        # A SIGNED ROUTE TAKES THE SENDER'S EXTRA FIELDS (0z33, RULED by Ron 2026-12-02). A route that
        # verifies a signature knows who sent the payload, and the fields the sender adds stay in
        # `request` for the handler to read, so `request.<field>` may name one the shape does not
        # declare. The allowlist still holds on every route without a signature.
        signed = any(str(getattr(s, 'data', '')) == 'verify_signature_decl' for s in t.iter_subtrees())
        for field, sub in self._request_field_reads(t):
            if fieldless:
                # A FIELDLESS request contract accepts ANY field (the allowlist has nothing to check
                # against), which is a mass-assignment hole. Declaring an empty shape is fine and
                # triggers nothing; only READING request.<field> from one does. By default a warning,
                # so planning shapes up front and filling them in is not blocked; under a regulated
                # sector it fails closed, because a regulated app shipping an open request contract is
                # a real hole. (Keyed to the sector via ctx.regulated -- T1-PROFILE-RULES: a profile
                # cannot carry this rule yet.)
                report = self.ctx.error if self.ctx.regulated else self.ctx.warn
                report(
                    f"shape `{shape_name}` has no fields yet, so `request.{field}` accepts any value "
                    f"a caller sends.",
                    get_line(sub),
                    hint=(f"Add the field to restrict it:\n"
                          f"    shape {shape_name}\n"
                          f"        {field} as <type>\n"
                          f"    shape: done\n"
                          f"(A warning while you build; an error under a regulated sector.)"))
                continue
            if field in declared or field in _REQUEST_BUILTINS or signed:
                continue
            self.ctx.error(
                f"`request.{field}` is not a field of shape {shape_name}.",
                get_line(sub),
                hint=(f"A shape is the request's contract: only the fields it declares can be "
                      f"read from the payload.\n"
                      f"    {shape_name} declares: {', '.join(sorted(declared))}\n"
                      f"    Add `{field}` to the shape if it belongs there. If it does not, "
                      f"this is how a caller smuggles an extra field into a write -- the "
                      f"whole payload used to be readable whether the shape mentioned it or "
                      f"not."))

    def _request_field_reads(self, t):
        """Yield (field, subtree) for every explicit `request.<field>` read under `t`. Shared by the
        undeclared-field check and the fieldless-contract check so both see the same reads.

        `request.header "X"` (a verify_source, read by `verify token from` and `once per`)
        names a request HEADER, not a payload field, so it is no read of the shape."""
        from mohio_pretokenizer import unmark_dotted
        _header_refs = {id(c) for s in t.iter_subtrees() if str(getattr(s, 'data', '')) == 'verify_source'
                        for c in s.children if str(getattr(c, 'data', '')) == 'dotted_name'}
        for sub in t.iter_subtrees():
            if str(getattr(sub, 'data', '')) != 'dotted_name' or id(sub) in _header_refs:
                continue
            toks = [c for c in sub.children if isinstance(c, Token)]
            # TWO shapes reach here, and only one of them exists on the path `mio check`
            # actually runs. The pretokenizer collapses a dotted user name into a single
            # USERVAR_DOTTED token (`__USERVAR__request.is_admin`), so the plain two-child
            # form appears only when the grammar is driven directly, as a test harness does.
            if len(toks) == 1 and getattr(toks[0], 'type', '') == 'USERVAR_DOTTED':
                _root, _rest = unmark_dotted(str(toks[0]))
                parts = [_root] + list(_rest)
            else:
                parts = [str(c) for c in toks]
            if len(parts) < 2 or parts[0] != 'request':
                continue
            yield parts[1], sub
    def _v_check_block(self, t): self._block(t, "check")

    def _v_each_block(self, tree):
        line = get_line(tree)
        if find_subtree(tree, "ai_connect_block"):
            self.ctx.error("'ai.connect' must not appear inside an 'each' loop.", line,
                hint="Resolve ai.chain before the each loop via on.resolve.")
        self._block(tree, "each")

    def _v_repeat_block(self, t): self._block(t, "repeat")
    def _v_while_block(self, t): self._block(t, "while")
    def _v_while_active_block(self, t): self._block(t, "while.active")
    def _v_transaction_block(self, t): self._block(t, "transaction")
    def _v_section_block(self, t): self._block(t, "section")
    def _v_sign_block(self, t): self._block(t, "sign")
    def _v_from_connector_block(self, tree):
        for c in tree.children:
            self._walk(c)
    # The rules that actually CATCH. `on.success`, `always`, `when` and `otherwise` all sit in
    # `result_handlers` beside on.failure and none of them stops an error leaving the block.
    _CATCHING_RULES = ('on_failure_handler', 'on_failure_spaced', 'on_error_handler',
                       'retired_catch')

    def _v_try_block(self, tree):
        """A `try` with nothing inside it that catches is a scope, not a guard.

        MEASURED: `try` around a failing retrieve, with no handler anywhere, checks clean and
        answers 500 -- the error walks straight out. A reader who writes `try` expecting the word
        itself to protect gets no error, no warning, and a working-looking program that does not
        protect anything.

        ASKED OF THE WHOLE BLOCK, not of the try alone, and that is what keeps it from firing on
        correct code: an inner block carrying its own `on.failure` protects exactly as well
        (measured both ways), so a try wrapped around blocks that each handle themselves is
        deliberate and says nothing here.
        """
        caught = any(str(getattr(sub, 'data', '')) in self._CATCHING_RULES
                     for sub in tree.iter_subtrees())
        if not caught:
            self.ctx.warn(
                "This `try` has no `on.failure`, so it does not catch anything -- an error "
                "inside it still leaves the block and stops the program.",
                get_line(tree),
                hint="Add the handler inside the try:\n"
                     "    try\n        save to db.items\n            name \"Bo\"\n"
                     "        save: done\n        on.failure\n            show \"failed\"\n"
                     "    try: done\n"
                     "A block inside the try may carry its own `on.failure` instead, which "
                     "protects just as well. `try` on its own is a scope, not a guard.", code="try_without_failure")
        for c in tree.children:
            self._walk(c)


    def _v_languages_block(self, tree):
        line = get_line(tree)
        text = tree_to_str(tree)
        # Check for primary instead of current -- deprecation warning
        if 'primary' in text and 'current' not in text:
            self.ctx.warn("'primary' in languages block should be 'current'.", line,
                hint="The canonical keyword is 'current' -- mio fmt converts 'primary' automatically.", code="languages_primary_retired")
        for c in tree.children:
            self._walk(c)

    def _v_enterprise_block(self, tree):
        line = get_line(tree)
        text = tree_to_str(tree)
        if 'env.' not in text:
            self.ctx.error("enterprise 'key' must use env.VARIABLE -- never hardcoded.", line,
                hint="Add: key env.MOHIO_ENTERPRISE_KEY")
        for c in tree.children:
            self._walk(c)

    def _v_miotest_decl(self, tree):
        # miotest blocks are valid -- pass through for test runner
        for c in tree.children:
            self._walk(c)

    def _v_it_block(self, tree):
        for c in tree.children:
            self._walk(c)

    def _v_view_decl(self, tree):
        self._block(tree, "view")

    def _v_template_decl(self, tree):
        self._block(tree, "template")

    def _v_ai_resolve_block_outer(self, t): self._block(t, "ai.resolve")
    def _v_ai_agent_block_outer(self, t): self._block(t, "ai.agent")
    def _v_tools_block(self, t): self._block(t, "tools")
    def _v_limits_block(self, t): self._block(t, "limits")
    def _v_run_block(self, t): self._block(t, "run")
    def _v_ignore_stmt(self, tree):
        line = get_line(tree)
        self.ctx.warn("ignore suppresses inherited declarations.", line,
            hint="Suppression logged to build report. Verify this is intentional.", code="ignore_inherited")
        for c in tree.children:
            self._walk(c)

    # Phase 3 reserved blocks
    def _v_invoke_block(self, t):
        self.ctx.error("'invoke' is Phase 3 reserved.", get_line(t),
            hint="Remove this block. mioagent arrives in Phase 3.")
    def _v_recall_block(self, t):
        self.ctx.error("'recall' is Phase 3 reserved.", get_line(t),
            hint="Remove this block. mioagent arrives in Phase 3.")
    def _v_remember_block(self, t):
        self.ctx.error("'remember' is Phase 3 reserved.", get_line(t),
            hint="Remove this block. mioagent arrives in Phase 3.")

    # Compliance
    def _v_cm_purge_block(self, tree):
        line = get_line(tree)
        # cm_purge_body children -- first body must be a reason (STRING)
        # The grammar: cm_purge_body: "reason" STRING | "includes" ... | "preserve" ...
        # Lark drops the string "reason" literal -- check if ANY cm_purge_body child
        # contains a STRING token that looks like a reason (not includes/preserve)
        bodies = [c for c in tree.children if isinstance(c, Tree) and c.data == "cm_purge_body"]
        # A `reason <value_expr>` line parses to a cm_purge_reason tree (the
        # source-first reason enhancement). Its presence alone satisfies the
        # reason requirement; main's `reason STRING` -> cm_purge_body still works too.
        has_reason = any(isinstance(c, Tree) and c.data == "cm_purge_reason"
                         for c in tree.children)
        for body in bodies:
            if has_reason:
                break
            # First body with a bare STRING (not inside string_list) = reason
            str_tok = first_token(body, "STRING")
            if str_tok and not find_subtree(body, "string_list"):
                has_reason = True
                break
        if not has_reason:
            self.ctx.error("'cm.purge' requires a 'reason' declaration.", line,
                hint='Data deletion must include an audit reason.\nAdd: reason "GDPR Article 17"')
        # A FALSE SAFE ON A DELETION VERB, which is worse than no warning at all. Both forms
        # used to be told that nothing is deleted and that the block fails loud at runtime.
        # Measured on a real database: `cm.purge from db.members / match id to "7"` REMOVES
        # that row and leaves the others, so a coder who believed the warning would have run
        # an erasure believing it was a no-op. The message is now per form, because the two
        # forms genuinely do different things.
        #
        # The FROM form deletes, so it gets no warning. It is not unguarded: the runtime
        # refuses a purge with no `match` (a table-wide erasure), and refuses a match on a
        # field other than the id unless a per-deployment audit salt is set, so the tombstone
        # can reference the erased row without being reversible. Those refusals are loud and
        # are the right place for them, at the moment the program actually runs.
        #
        # The VALUE form records the request in the compliance trail and deletes nothing,
        # which is worth saying because the word is the same and the effect is not.
        has_from = any(isinstance(c, Token) and c.type == 'FROM' for c in tree.children)
        if not has_from:
            self.ctx.warn(
                "this form of 'cm.purge' RECORDS an erasure request in the compliance "
                "trail; it does not delete anything.",
                line,
                hint="To erase rows, name where they live and which ones: "
                     "cm.purge from db.<table> / match <field> to <value> / reason \"...\". "
                     "Keep this form when the record of the request is what you want.", code="cm_purge_records_only")
        for c in tree.children:
            self._walk(c)

    # Service calls
    def _v_service_call_stmt(self, tree):
        if self.ctx.financial:
            line = get_line(tree)
            text = tree_to_str(tree).lower()
            if "miolog" in text:
                for field in PCI_NEVER_LOG:
                    if field in text:
                        self.ctx.error(f"PCI violation -- '{field}' must not appear in logs.", line,
                            hint="PCI-DSS prohibits logging card numbers/CVV. Log only masked/tokenized references.")
        for c in tree.children:
            self._walk(c)

    # Assignment
    def _v_assignment(self, tree):
        # Bare `call NAME` (no closer, no `with`) is ambiguous and degrades to an
        # assignment whose target is the word "call" -- silently no-opping the
        # intended task call. `call` is reserved; fail loud with the real fix.
        name_tok = next((c for c in tree.children
                         if isinstance(c, Token) and c.type == 'NAME'), None)
        if name_tok is not None and str(name_tok).strip().lower() == 'call':
            self.ctx.error(
                "Bare 'call NAME' is not a valid task call -- it parses as an "
                "assignment to a variable named 'call' and does nothing.",
                get_line(tree),
                hint="Use 'call NAME / call: done' (no arguments) or "
                     "'call NAME with VALUE'.")
            return
        tok = first_token(tree, "SET")
        if tok:
            self.ctx.error("`set` is retired.", tok.line or get_line(tree),
                hint="Write the declaration directly: `name <value>` (the `=` is optional "
                     "sugar). Use `hold` to freeze until released, or `lock` for a permanent "
                     "constant.")
        for c in tree.children:
            self._walk(c)

    def _check_unclosed(self):
        for name, open_line in self.ctx.block_stack:
            self.ctx.error(f"'{name}' block was never closed.", open_line,
                           hint=f"Add '{name}: done' to close this block.")

    # -- miocookie validator methods -------------------------------------------
    # miocookie forms are expression-level and block-level nodes.
    # _v_miocookie_set uses _block() to validate the opener/closer pair.
    # The get/delete/exists forms are expression nodes -- no block validation.

    def _v_miocookie_set(self, t):
        """miocookie.set block -- validate opener/closer pair."""
        self._block(t, "miocookie.set")

    def _v_miocookie_get(self, t):
        """miocookie.get -- expression node, no block validation needed."""
        pass

    def _v_miocookie_delete(self, t):
        """miocookie.delete -- expression node, no block validation needed."""
        pass

    def _v_miocookie_exists(self, t):
        """miocookie.exists -- expression node, no block validation needed."""
        pass

    # -- string_op_expr validator ----------------------------------------------
    # after/before/default -- expression node, no block validation needed.
    # The interpreter handles execution; the validator only validates structure.

    def _v_string_op_expr(self, t):
        """after/before/default string operation -- expression, no block needed."""
        pass




def _shape_field_bounds(tree):
    """Every shape -> {field: (min, max)} for the fields that declare one.

    Reads the same `shape_decl` walk `_shape_field_names` does, and takes the bound off the
    modifier rules the grammar already names: field_min_mod, field_max_mod, field_minmax_mod
    (mohio.lark:812-814).
    """
    out = {}
    for node in tree.iter_subtrees():
        if str(getattr(node, 'data', '')) != 'shape_decl':
            continue
        sh_tok = field_name_token(node)
        if not sh_tok:
            continue

        def _fields(n):
            for child in getattr(n, 'children', []):
                data = str(getattr(child, 'data', ''))
                if 'shape_field' in data:
                    yield child
                elif 'shape_body' in data:
                    for inner in _fields(child):
                        yield inner

        bounds = {}
        for fnode in _fields(node):
            ftok = field_name_token(fnode)
            if not ftok:
                continue
            lo = hi = None
            for sub in fnode.iter_subtrees():
                kind = str(getattr(sub, 'data', ''))
                nums = [str(c) for c in getattr(sub, 'children', [])
                        if isinstance(c, Token) and c.type == 'NUMBER']
                if kind == 'field_min_mod' and nums:
                    lo = nums[0]
                elif kind == 'field_max_mod' and nums:
                    hi = nums[0]
                elif kind == 'field_minmax_mod' and len(nums) >= 2:
                    lo, hi = nums[0], nums[1]
            if lo is not None or hi is not None:
                bounds[str(ftok)] = (lo, hi)
        if bounds:
            out[str(sh_tok)] = bounds
    return out


def _check_script_bounds(tree, ctx):
    """A `create ... as sh.X` whose literal value breaks the shape's own min or max.

    STATICALLY DECIDABLE AND NARROW. The block names its shape, the value is a literal in the
    same tree, and nothing has to be guessed about which shape governs which table -- the
    question Q42 is blocked on. Only a literal number is compared: anything computed is left
    alone, because a wrong warning about a value nobody can see at check time is worse than
    silence.
    """
    bounds = _shape_field_bounds(tree)
    if not bounds:
        return
    for node in tree.iter_subtrees():
        if str(getattr(node, 'data', '')) != 'create_block':
            continue
        sh_tok = next((c for c in node.children
                       if isinstance(c, Token) and c.type == 'SH_REF'), None)
        if sh_tok is None:
            continue
        shape = str(sh_tok).split('.', 1)[-1]
        declared = bounds.get(shape)
        if not declared:
            continue
        for sub in node.iter_subtrees():
            if str(getattr(sub, 'data', '')) != 'create_body':
                continue
            # THE NAME AND THE VALUE ARE IN DIFFERENT SUBTREES. `create_body` holds the field
            # name; the number sits in a nested `literal`. Asking one subtree for both found
            # neither and the scan quietly did nothing.
            toks = [c for c in getattr(sub, 'children', []) if isinstance(c, Token)]
            fname = next((str(t) for t in toks if t.type in _NAME_TOKENS), None)
            if fname is None or fname not in declared:
                continue
            num = next((c for inner in sub.iter_subtrees()
                        for c in getattr(inner, 'children', [])
                        if isinstance(c, Token) and c.type == 'NUMBER'), None)
            if num is None:
                # A QUOTED TEXT VALUE, against the min/max a text field declares: its length, the
                # same thing the request path checks (2026-10-12). This scan compared numbers only,
                # so `name "x"` against `min 3` ran with nothing said.
                txt = next((c for inner in sub.iter_subtrees()
                            for c in getattr(inner, 'children', [])
                            if isinstance(c, Token) and c.type == 'STRING'), None)
                if txt is None or len(str(txt)) < 2:
                    continue
                length = len(str(txt)[1:-1])
                lo, hi = declared[fname]
                broke = None
                if lo is not None and length < float(lo):
                    broke = "shorter than the declared minimum of %s characters" % lo
                elif hi is not None and length > float(hi):
                    broke = "longer than the declared maximum of %s characters" % hi
                if broke:
                    ctx.warn(
                        f"`{fname}` is {length} characters, which is {broke} on shape `{shape}` "
                        f"-- and NOTHING CHECKS IT HERE. A shape's min and max are enforced where a "
                        f"request is bound to it, which answers 422 with a message. A value "
                        f"written directly in a script does not go through that, so this runs.",
                        _line_of(txt) or _line_of(sh_tok) or 0,
                        hint="The declaration is real and is enforced on the request path. This "
                             "says out loud that the script path is not the enforcing one, rather "
                             "than letting the line look checked when it is not.", code="bound_unchecked_length")
                continue
            # NO NET ON THIS CONVERSION, deliberately. The grammar's NUMBER is a number
            # (mohio.lark), so a failure here does not mean `skip this field`, it means
            # the token is not what this code believes it is -- and swallowing that would
            # hide the one thing worth knowing. Nothing reaches this line but a NUMBER.
            value = float(str(num))
            lo, hi = declared[fname]
            broke = None
            if lo is not None and value < float(lo):
                broke = "below the declared minimum of %s" % lo
            elif hi is not None and value > float(hi):
                broke = "above the declared maximum of %s" % hi
            if broke:
                ctx.warn(
                    f"`{fname}` is {str(num)}, which is {broke} on shape `{shape}` -- and "
                    f"NOTHING CHECKS IT HERE. A shape's min and max are enforced where a "
                    f"request is bound to it, which answers 422 with a message. A value "
                    f"written directly in a script does not go through that, so this runs.",
                    _line_of(num) or _line_of(sh_tok) or 0,
                    hint="The declaration is real and is enforced on the request path. This "
                         "says out loud that the script path is not the enforcing one, rather "
                         "than letting the line look checked when it is not.", code="bound_unchecked_number")


def _line_of(tok):
    return getattr(tok, 'line', 0)


def _shape_field_names(tree):
    """Every shape declared in the program -> the set of field names it declares.

    Q13 (mass assignment, 2026-08-30). A `shape` is the request's CONTRACT, but nothing
    enforced it on the way in: `clean = {k: v for k, v in request.items() ...}` exposes the
    WHOLE payload, so `request.<anything>` resolved whether the shape declared it or not.
    Verified before the fix -- `shape Member` declaring only name+plan, a handler writing
    `is_admin request.is_admin`, and a POST carrying `"is_admin": true`:

        mio check -> no errors
        row       -> {'id': 1, 'name': 'Al', 'plan': 'Pro', 'is_admin': '1'}

    The shape looked like an allowlist and was decoration. This makes the existing
    declaration mean what it already says, rather than adding a second `$fillable`-style list
    beside it -- a list the developer would then have to keep in sync, which is the drift
    Mohio exists to delete.
    """
    shapes = {}
    for node in tree.iter_subtrees():
        if str(getattr(node, 'data', '')) != 'shape_decl':
            continue
        name_tok = field_name_token(node)
        if not name_tok:
            continue

        def _fields(n):
            for child in getattr(n, 'children', []):
                data = str(getattr(child, 'data', ''))
                if 'shape_field' in data:
                    yield child
                elif 'shape_body' in data:
                    for inner in _fields(child):
                        yield inner

        names = set()
        for fnode in _fields(node):
            ftok = field_name_token(fnode)
            if ftok:
                names.add(str(ftok))
        shapes[str(name_tok)] = names
    return shapes


# Members of `request` that are NOT shape fields and must not be reported as undeclared.
# `cookie` is attached by the runtime (request.cookie.NAME); the leading-underscore keys are
# stripped before the payload is exposed, so they can never be read anyway.
_REQUEST_BUILTINS = {'cookie'}


def validate(tree, source="", filename="", symbol_table=None):
    v = MohioValidator(tree, source=source, symbol_table=symbol_table)
    ctx = v.validate()
    # Claim 11: Compiler warns if ai.decide blocks exist with no AI compliance tests
    # Check if this is a test file -- if not, note untested ai.decide blocks
    if filename and not filename.endswith('.test.mho'):
        _check_ai_test_coverage(tree, ctx, filename)
    _check_dead_stores(tree, ctx, filename)
    # A SCRIPT WRITE THAT BREAKS A DECLARED BOUND. Enforced on the request path, not on
    # this one, and the difference was invisible. See _check_script_bounds.
    _check_script_bounds(tree, ctx)
    return ctx

def _test_file_has_assertions(path):
    """Does this test file contain a case that actually asserts something?

    STRUCTURAL, NOT A RUN, and deliberately so: `mio check` must never execute the program it is
    checking, because a test file may write rows or call a provider. Whether the assertions HOLD
    is `mio test`'s question. Whether any exist is this one.

    Comments and string literals are removed before looking, so neither `// expect` nor
    `show "it works, expect nothing"` can fake a case.
    """
    import re as _re
    try:
        with open(path, encoding='utf-8-sig', errors='replace') as fh:
            src = fh.read()
    except OSError:
        # UNREADABLE IS NOT SATISFIED. A control that cannot read its evidence has not been met.
        return False
    src = _re.sub(r"/\*.*?\*/", " ", src, flags=_re.S)     # block comments
    src = _re.sub(r"//[^\n]*", " ", src)                    # line comments
    src = _re.sub(r'"(?:[^"\\]|\\.)*"', '""', src)          # string literals, emptied
    has_case = _re.search(r"(?m)^\s*it\s+\"", src) is not None
    has_expect = _re.search(r"(?m)^\s*expect\s+\S", src) is not None
    return has_case and has_expect


def _check_ai_test_coverage(tree, ctx, filename):
    """Claim 11: Track ai.decide blocks and warn if no .test.mho file covers them."""
    import os
    from lark import Tree, Token
    ai_decides = []
    def _find_ai_decides(node):
        if isinstance(node, Tree):
            if node.data == 'ai_decide_block':
                name_tok = next((c for c in node.children
                                 if isinstance(c, Token) and c.type in _NAME_TOKENS), None)
                if name_tok:
                    ai_decides.append(str(name_tok))
            for c in node.children:
                _find_ai_decides(c)
    _find_ai_decides(tree)
    if not ai_decides:
        return
    # Look for a corresponding .test.mho file that actually ASSERTS something.
    test_file = filename.replace('.mho', '.test.mho')
    ai_test_file = os.path.join(os.path.dirname(filename), 'ai.test.mho')
    present = [p for p in (test_file, ai_test_file) if os.path.exists(p)]
    has_tests = any(_test_file_has_assertions(p) for p in present)
    if present and not has_tests:
        # THE FILE IS THERE AND ASSERTS NOTHING, which is a different mistake from having no
        # tests at all and deserves its own sentence. This is the case the old presence check
        # could not see: `touch ai.test.mho` satisfied a governance control completely.
        names = ", ".join(f"'{n}'" for n in ai_decides)
        ctx.warn(
            f"ai.decide block(s) {names} have a test file that asserts nothing.",
            0,
            hint=(f"{os.path.basename(present[0])} exists but contains no `it` case with an "
                  f"`expect` in it, so nothing about these decisions is actually checked.\n"
                  f"    Write a case:  it \"an uncertain decision goes to a human\"\n"
                  f"                       ai.decide <name>\n"
                  f"                       expect fallback was used\n"
                  f"                   it: done\n"
                  f"    Then run them:  mio test {os.path.basename(present[0])}"),
        code="ai_test_asserts_nothing")
        return
    if not has_tests:
        names = ", ".join(f"'{n}'" for n in ai_decides)
        ctx.warn(
            f"ai.decide block(s) {names} have no AI compliance tests.",
            0,
            # This used to end with "Run 'mio test --generate ai_compliance'". There is no `mio
            # test` subcommand (the CLI is serve/run/check/walk/fmt/version/warmup/generate/
            # translate/install-hooks/schema/audit/schedule/harvest/ai-check/help), so the
            # flagship demo's own output sent every new user to a command that does not exist.
            # A tool may not instruct an action it cannot perform: name the file to write, and
            # say plainly that generation is not built yet rather than implying it is.
            hint=f"Create {os.path.basename(test_file)} or ai.test.mho with compliance tests.\n"
                 f"Generating them is not built yet -- write the cases by hand for now.",
        code="ai_test_missing")


# Leading-word that a newcomer reaches for out of another language, appended to the dead-store
# hint TEXT only. Membership here NEVER decides whether the warning fires -- the general
# assigned-but-never-read mechanism does that. This is purely "did you mean ...".
# ── foreign keywords, refused as variable names ────────────────────────────────────────
#
# WHY THIS EXISTS AND WHY IT IS THIS LONG. `name value` is Mohio's assignment, and a foreign
# keyword followed by a value has exactly that shape, so it was taken as one. Measured across
# 114 keywords a newcomer might lead a line with: 100 became variables with no error at all, 94
# without even a warning, and 96 produced a program that ran to completion. A person writing
# `echo "hello"` got a variable called echo, no output, and nothing to tell them why.
#
# The unused-variable warning was not a safety net. It fires only when the variable is never
# read, so the moment the program grows enough to use the name, the last signal disappears.
#
# MEMBERSHIP WAS MEASURED, NOT CHOSEN. Every word here was first checked against every .mho in
# the repository for use as a statement head, because an over-long list refuses working programs,
# which is the same false statement pointing the other way and harder to catch because it looks
# like caution. Words that real Mohio does use -- where, require, from, method, include, log,
# output, display, filter, select, case, default, end -- are deliberately NOT here.
#
# Each entry is one line saying what Mohio does instead. Not a lecture: the reader is mid-thought
# in a language they know, and what they need is the sentence that gets them back to work.
_FSAY = ("Mohio prints with `show`:  show \"hello\"  -- and inserts a value with double "
                "braces:  show \"Hi {{ name }}\"")
_FLOOP = ("Mohio loops with `repeat`:  repeat 3 times ... repeat: done  /  "
                 "repeat each item in items ... repeat: done")
_FTASK = ("Mohio puts behaviour in a `task`:\n"
                 "    task greet\n        take name as text\n        returns text\n        give back (\"Hi \" & name)\n"
                 "    task: done")
_FGIVE = "Mohio returns a value with `give back`:  give back (a + b)"
_FSHAPE = ("MOHIO HAS NO CLASSES. Data goes in a `shape`, behaviour goes in a `task` that "
                  "takes it:\n"
                  "    shape Patient\n        name as text required\n    shape: done\n"
                  "    task greet\n        take patient as sh.Patient\n"
                  "        returns text\n"
                  "        give back (\"Hi \" & patient.name)\n    task: done\n"
                  "A task gives a value back to its caller only when it declares `returns`. Without it, its\n"
                  "`give back` is the response and the program ends there.\n"
                  "A shape describes, a task acts. Naming one does not turn it into the other.\n"
                  "WHERE THE METHODS GO: a task that TAKES a shape and RETURNS one is the method\n"
                  "equivalent, and it works today:\n"
                  "    task rename\n        take patient as sh.Patient\n        returns sh.Patient\n"
                  "        give back patient\n    task: done")
_FDECL = ("A value needs no type keyword:  count 5  /  name \"Ada\". A type is optional "
                 "and trails the name:  count as int")
_FIMPORT = ("Mohio has no import. A service is always available by name (miofile.read, "
                   "miohttp.get), and a database is reached with `connect db as ...`.")
_FCHECK = ("Mohio decides with `check` / `when` / `otherwise`, or with `unless`:\n"
                  "    check score\n        when score is more than 100\n            show \"big\"\n"
                  "        otherwise\n            show \"small\"\n    check: done")
_FFAIL = ("Mohio handles failure with `try` and `on.failure`:\n"
                 "    try\n        save to db.items\n            name \"Bo\"\n        save: done\n"
                 "        on.failure\n            show \"failed\"\n    try: done")
_FASYNC = ("Mohio has no async keyword. A statement waits for its own result, and a "
                  "long-running job is declared with `mioschedule <name> ... mioschedule: done`.")
# THE FOUR WITH NO MOHIO EQUIVALENT. Reach is declared where it is enforced, never as a
# keyword in front of a declaration.
_FMODIFIER = ("Mohio has no access modifiers. Reach is declared where it is enforced: "
              "`require role \"admin\"` on a request, and `authorize:` / `hidden:` on a "
              "journey path.")
# PRIVATE AND PUBLIC ARE OURS, and the general message above is half-wrong for them. They
# declare journey-path visibility (mohio.lark:1297-1298), so somebody who wrote `private`
# has very nearly written a real Mohio line and must be told which one rather than told
# the language has no such thing. They stay an ERROR because the bare assignment shape is
# ambiguous with vocabulary the language owns -- that is the reason, not the absence of a
# feature.
_FVISIBILITY = ("`unlisted:` and `public:` declare JOURNEY-PATH VISIBILITY, and they are "
                "not variable-assignment targets. The colon is what makes them a "
                "declaration (`private:` is the old spelling of `unlisted:`):\n"
                "    journey App\n        unlisted: /docs\n        public: /notice\n"
                "        request for sh.Q at /home\n"
                "            give back [200] \"ok\"\n        request: done\n"
                "    journey: done\n"
                "For who may reach a request, that is `require role \"admin\"`.")

# THE REFUSAL TIER. Not modifiers only any more: `except` joins them because it is a pure
# foreign habit with no dotted form and no leading use anywhere in the grammar, so the
# coming two-word split cannot make a bare `except <value>` mean anything. `do` and `for`
# are deliberately NOT here -- both have dotted forms that a split would spell as two
# words, and a hard error on an unsettled question becomes a blocker.
FOREIGN_REFUSED = {}
FOREIGN_KEYWORDS = {}
for _w in ("print", "println", "printf", "sprintf", "echo", "puts", "write", "writeln",
           "console", "alert"):
    FOREIGN_KEYWORDS[_w] = _FSAY
# `until` IS OURS: UNTIL, mohio.lark:443, used by `| UNTIL datetime_expr`
# (mohio.lark:1592). Removed for the same reason `raise` was.
for _w in ("for", "foreach", "do"):
    FOREIGN_KEYWORDS[_w] = _FLOOP
for _w in ("def", "func", "function", "fn", "proc", "sub", "lambda"):
    FOREIGN_KEYWORDS[_w] = _FTASK
for _w in ("return", "yield"):
    FOREIGN_KEYWORDS[_w] = _FGIVE
for _w in ("class", "struct", "interface", "enum", "trait", "namespace", "extends",
           "implements", "this", "self", "super"):
    FOREIGN_KEYWORDS[_w] = _FSHAPE
for _w in ("var", "let", "const", "float", "double", "long", "short", "byte", "auto"):
    FOREIGN_KEYWORDS[_w] = _FDECL
# `import` IS OURS in the reserved sense (T1-DEPLOY-IMPORT-RULINGS): no rule
# reads it, and the IMPORT terminal that no rule referenced was dropped
# (T1-IMPORT-TERMINAL-UNWIRED, 2026-11-10) -- but it is still our word, not a
# foreign one, and it comes off for that reason. `using` is ours too
# (USING, mohio.lark:307, used by using_chain at 2632 and validate_stmt at
# 1134).
for _w in ("package",):
    FOREIGN_KEYWORDS[_w] = _FIMPORT
for _w in ("elif", "elseif", "switch"):
    FOREIGN_KEYWORDS[_w] = _FCHECK
# `raise` IS NOT HERE, and the gap is the point. It is a real Mohio statement
# (`raise_stmt`, mohio.lark), so it never reaches the assignment seam and denying it
# would have been a refusal aimed at a word the language already owns. The corpus scan
# that decided this list did not catch it, because no corpus file happens to write one.
# Every entry was then run: 70 of 71 fire, and this was the one that did not.
for _w in ("finally", "throw", "ensure"):
    FOREIGN_KEYWORDS[_w] = _FFAIL
# `except` REFUSES rather than warns. It has no dotted form, and every use of it in the
# grammar is preceded by something -- `mask.all except last 4` (mohio.lark:1062, 3469),
# `broadcast to room x except y` (3007), `accept all except <list>` (4026) -- so a bare
# leading `except` is not the two-word spelling of anything and never will be.
FOREIGN_REFUSED["except"] = _FFAIL
for _w in ("async", "await", "promise", "defer"):
    FOREIGN_KEYWORDS[_w] = _FASYNC
# THE MODIFIERS ARE THE ERROR TIER, in their own table so the severity split is visible
# here rather than inferred at the call site. Ruled, not measured: these six are
# reserved-adjacent, and two of them are already Mohio in another spelling -- `private:`
# and `public:` are journey path declarations (mohio.lark:1297-1298) -- so a bare
# `private "x"` is ambiguous with vocabulary the language already owns, which is a
# different risk from a foreign habit and is why this group alone stays an error.
for _w in ("protected", "static", "final", "abstract"):
    FOREIGN_REFUSED[_w] = _FMODIFIER
# NAMED AS A SET so the refusal can lead with a true sentence for these two.
MOHIO_VISIBILITY = frozenset({"public", "private", "unlisted"})
for _w in ("public", "private", "unlisted"):
    FOREIGN_REFUSED[_w] = _FVISIBILITY
FOREIGN_KEYWORDS["goto"] = ("Mohio has no goto. A named piece of work is a `task`, called with "
                            "`call <name> ... call: done`.")
FOREIGN_KEYWORDS["break"] = ("Mohio leaves a loop with `stop`:  loop ... stop ... loop: done")
FOREIGN_KEYWORDS["continue"] = ("Mohio has no continue. Guard the body instead: "
                                "`check x / when ... / check: done` inside the loop.")
# `pass` IS OURS: _PASS, mohio.lark:4871, used by `when all pass`
# (mohio.lark:3874) and by a secret/env source at 3951.
for _w in ("exit", "die"):
    FOREIGN_KEYWORDS[_w] = ("Mohio ends a request with `give back`:  give back [200] \"ok\". "
                            "There is no statement that stops the whole program.")
FOREIGN_KEYWORDS["upload"] = (
    "`upload` is not a verb on its own. It names a SIGNED UPLOAD URL and is written "
    "`sign upload url for <value> ... sign: done` (recognised, not yet wired). RECEIVING a file "
    "is not built: an uploaded file cannot be accepted, stored, or read yet.")

_DEAD_STORE_HINTS = {
    'print':   "Did you mean `show`? Mohio displays a value with `show`.",
    'echo':    "Did you mean `show`? Mohio displays a value with `show`.",
    'puts':    "Did you mean `show`? Mohio displays a value with `show`.",
    'console': "Did you mean `show`? There is no `console.log` in Mohio.",
    'log':     "Did you mean `show`? Mohio displays a value with `show`.",
    'printf':  "Did you mean `show`? Mohio displays a value with `show`.",
    'if':      "A decision is `check` / `when` / `otherwise` (or a trailing `unless`).",
    'def':     "Define reusable work with `task NAME ... task: done`.",
    'function':"Define reusable work with `task NAME ... task: done`.",
    'func':    "Define reusable work with `task NAME ... task: done`.",
    'fn':      "Define reusable work with `task NAME ... task: done`.",
    'var':     "Declare a value with `name value` -- there is no `var`.",
    'let':     "Declare a value with `name value` -- there is no `let`.",
    'return':  "Return a value from a task with `give back`.",
    # THE FOUR THAT FELL THROUGH to "Declared but never read", measured 2026-09-15. Each sentence
    # below names a form that was RUN before it was written here, because a message that teaches
    # something nobody can type is the same failure it exists to fix.
    #
    # THREE OF THE FOUR ARE MOHIO'S OWN WORDS, which is why a foreign-redirect table never had
    # them: that table was built from other languages' vocabulary. Telling somebody `times` is a
    # foreign habit would be wrong -- it is the word in `repeat 3 times`.
    'import':  ("`import` is reserved and nothing reads it. To bring another file in, Mohio uses "
                "`include`:\n    include \"helpers.mho\""),
    'select':  ("`select` is SQL's word. Mohio asks a datasource for what it wants:\n"
                "    find admins in db.members\n        where role is \"admin\"\n    find: done\n"
                "(Mohio does have a `select`, but only client-side, inside a `validate` block.)"),
    'times':   ("`times` belongs to a count, not to a name:\n"
                "    repeat 3 times\n        show \"hi\"\n    repeat: done\n"
                "To multiply, group the arithmetic: `total (price * quantity)`."),
    'index':   ("Mohio has no `index`. An item is reached by its POSITION, counting from 1:\n"
                "    show colors.position.2      // or colors.pos.2\n"
                "    show colors.first           // and colors.last"),
}

# THE TWO PATHS SHARE ONE VOCABULARY. `_DEAD_STORE_HINTS` is A4's own table and covers fifteen
# words; the redirects below it cover sixty. A word must not get a different answer depending on
# whether the program happened to read it, so the smaller table is filled from the larger one and
# its own wording wins wherever it already has an entry.
for _fk, _fh in FOREIGN_KEYWORDS.items():
    _DEAD_STORE_HINTS.setdefault(_fk, _fh)

# Real Mohio verbs. A lowercase verb never reaches the dead-store check (it parses as a statement,
# not an assignment); only a WRONG-CASE form (`Show`, `Check`) lands here as a bare assignment. So
# these entries only ever fire on a case mistake, and the hint says exactly that.
_DEAD_STORE_VERBS = {
    'show', 'check', 'save', 'find', 'remove', 'repeat', 'task', 'create', 'connect',
    'retrieve', 'listen', 'replace', 'update', 'modify', 'hold', 'lock', 'loop', 'while',
    'call', 'encode', 'verify', 'require', 'summarize', 'calculate', 'compare',
}


def _edit_distance_within(a, b, limit):
    """Levenshtein distance, answered only as `is it <= limit`. Bails out early."""
    if abs(len(a) - len(b)) > limit:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return False
        prev = cur
    return prev[-1] <= limit


def _find_misread_name(declared, reads, writes_all):
    """The name a reader probably MEANT to write, when `declared` is never read.

    Returns a read-but-never-assigned name that is one or two edits from `declared`, or None.
    Deliberately conservative -- this replaces an existing warning, so a false positive sends
    the reader somewhere wrong. Guards: both names at least 4 characters (short names collide
    by chance), never a Mohio verb (those have their own tier-2 did-you-mean), and exactly ONE
    candidate must match (two near-misses means we cannot tell which was meant).
    """
    if len(declared) < 4:
        return None
    limit = 1 if len(declared) < 6 else 2
    hits = [r for r in reads
            if r not in writes_all and r != declared and len(r) >= 4
            and r.lower() not in _DEAD_STORE_VERBS
            and _edit_distance_within(r, declared, limit)]
    return hits[0] if len(hits) == 1 else None


# A `{{ ... }}` interpolation READS the variables named inside it -- in a `show` string, a render
# fence, a form/field/guard directive, a MioScript fragment, anywhere a token carries the pair. The
# dead-store scan collects reads from NAME tokens, and an interpolated name never becomes a NAME
# token (it rides inside a STRING or a raw render-line token), so a value used ONLY through `{{ }}`
# looked unread and warned "set but never used" -- on the most basic thing a beginner writes, show a
# value you computed. This extracts the variable ROOTS an interpolation reads so they count as reads.
_INTERP_SPAN = re.compile(r'(?<!\\)\{\{(.*?)\}\}', re.DOTALL)   # `\{{ }}` is an escaped literal, not a read
_INTERP_IDENT = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)(?:\.[A-Za-z0-9_]+)*')  # dotted root: `a.b` -> `a`


def _interpolation_reads(text):
    """The variable roots read by every `{{ ... }}` in `text`. `{{ user.name }}` reads `user`;
    a quoted literal inside the pair (`{{ include "footer" }}`) is NOT a read, so it is stripped
    first. Over-narrow would re-open the false warning; the roots are what a read actually needs."""
    out = set()
    for m in _INTERP_SPAN.finditer(text):
        body = re.sub(r'"[^"]*"', ' ', m.group(1))   # drop string literals so their words are not read
        for idm in _INTERP_IDENT.finditer(body):
            out.add(idm.group(1))
    return out


def _check_dead_stores(tree, ctx, filename=""):
    """Assigned-but-never-read (dead store).

    `print "hello world"` checks clean and runs silently: with no `print` keyword, the line is
    absorbed as a bare `NAME value` assignment (print = "hello world") and nothing is shown. Same
    shape for `Show "hi"`, `echo`, `return x`, etc. -- any leading word a newcomer brings from
    another language becomes a variable that is set and never read.

    This is the GENERAL detector for that whole class: any top-level `name value` assignment whose
    name is never read anywhere in the program earns a check-time WARNING. `_DEAD_STORE_HINTS` only
    enriches the hint text when the name is a known foreign keyword; it never gates the warning.

    ONE narrow exception is a hard ERROR (A4): a leading word that is a case-variant of a real
    Mohio verb (`Show`, `SHOW`, `Save`) -- not a variable at all, just a mis-cased keyword. A
    foreign keyword (`print`) and any other unknown name stay warnings.

    Scope: TOP-LEVEL statements only (a dead store nested inside a task/block body is ordinary
    unused-local noise, not the newcomer trap). Reads are collected GLOBALLY, so a top-level value
    read anywhere -- including deep inside a task -- counts as used.

    CROSS-FILE SUPPRESSION (accepted trade). The read-scan sees ONLY this single file's Lark tree.
    A value declared here and read in an `include` target, or in the auto-applied `journey.mho`
    spine, looks unread and would warn FALSELY -- and a false warning is worse than a missed one.
    So the WARNING is suppressed for any file that has an `include` or a co-located spine. The A4
    ERROR (a mis-cased verb) is NOT suppressed -- it is read-independent and never a cross-file
    false positive. REAL COST, stated plainly: zork's `index.mho` has BOTH an include and a spine,
    so dead-store warnings are effectively OFF for the largest app in the repo. That is the
    accepted trade; the correct fix is to collect reads at the AST layer AFTER include/spine
    assembly (not at this single-file tree layer), tracked as a known limitation with a revisit
    trigger in the backlog.
    """
    from lark import Tree, Token
    from mohio_pretokenizer import unmark_dotted  # lazy: avoids a module-load import cycle

    # ---- reads, collected globally (every NAME used as a value, every dotted first-part) ----
    target_ids = set()   # id() of NAME tokens that are assignment TARGETS (writes, not reads)
    reads = set()
    # T1-CHECK-UNDEFINED-SUBJECT (2026-08-27): the two halves needed to name a MISREAD name
    # rather than blaming the innocent declaration. `writes_all` is every assignment target in
    # any scope (not just top level, unlike the dead-store scan below); `read_lines` remembers
    # where each name was read so the diagnostic can point at the typo, not at the declaration.
    writes_all = set()
    read_lines = {}

    def _assign_target(node):
        for c in node.children:
            if isinstance(c, Token) and c.type == 'NAME':
                return c
        return None

    def _mark_targets(node):
        if isinstance(node, Tree):
            if node.data == 'assignment':
                t = _assign_target(node)
                if t is not None:
                    target_ids.add(id(t))
                    writes_all.add(str(t))
            for c in node.children:
                _mark_targets(c)
    _mark_targets(tree)

    def _collect_reads(node):
        if isinstance(node, Tree):
            for c in node.children:
                _collect_reads(c)
        elif isinstance(node, Token):
            if node.type == 'NAME' and id(node) not in target_ids:
                reads.add(str(node))
                read_lines.setdefault(str(node), getattr(node, 'line', 0))
            elif node.type == 'USERVAR_DOTTED':
                _root = unmark_dotted(str(node))[0]
                reads.add(_root)
                read_lines.setdefault(_root, getattr(node, 'line', 0))
            # A `{{ x }}` interpolation reads `x`, and it rides inside a STRING or a raw render-line
            # token, never a NAME token -- so scan any token that carries the pair, whatever its type
            # (show string, render fence, form/field directive, MioScript fragment). Without this a
            # value shown only through `{{ }}` warned "set but never used" on correct code.
            _sval = str(node)
            if '{{' in _sval:
                for _r in _interpolation_reads(_sval):
                    reads.add(_r)
                    read_lines.setdefault(_r, getattr(node, 'line', 0))
    _collect_reads(tree)

    # ---- writes, TOP-LEVEL statements only ----
    # top-level statements are the direct children of `start`; do not descend into block bodies.
    top = tree
    if isinstance(top, Tree) and top.data != 'start':
        found = next((c for c in top.iter_subtrees() if isinstance(c, Tree) and c.data == 'start'), None)
        if found is not None:
            top = found

    def _is_block(node):
        # a block introduces its own scope and always closes -- with a `closer` node, or (a few
        # edge blocks) a bare DONE token. Detect the close structurally rather than by rule name,
        # so `task_decl`, `*_block`, and the DONE-closed edge blocks are all treated as scopes.
        return isinstance(node, Tree) and any(
            (isinstance(c, Tree) and c.data == 'closer') or
            (isinstance(c, Token) and c.type == 'DONE')
            for c in node.children)

    warned = set()
    def _top_level_assignments(node):
        # collect assignment nodes that sit at the top level (not inside a block body)
        if not isinstance(node, Tree):
            return
        if node.data == 'assignment':
            t = _assign_target(node)
            if t is not None:
                yield str(t), getattr(t, 'line', 0)
            return
        for c in node.children:
            # never descend into a block body -- a block introduces its own scope, where an
            # unused local is ordinary noise, not the newcomer leading-word trap.
            if isinstance(c, Tree) and not _is_block(c):
                yield from _top_level_assignments(c)

    # Cross-file suppression (see the docstring): this scan sees only THIS file, so a value read
    # in an include target or the co-located journey.mho spine looks unread. Suppress the WARNING
    # (never the A4 error) for such files. NARROW -- only when this file actually has an include or
    # a spine, never globally.
    import os as _os
    has_include = any(isinstance(n, Tree) and getattr(n, 'data', None) == 'include_decl'
                      for n in tree.iter_subtrees())
    has_spine = False
    if filename:
        _base = _os.path.basename(filename)
        _dir = _os.path.dirname(_os.path.abspath(filename))
        if _base != 'journey.mho' and _os.path.isfile(_os.path.join(_dir, 'journey.mho')):
            has_spine = True
    suppress_warnings = has_include or has_spine

    for name, line in _top_level_assignments(top):
        if name in warned:
            continue
        low = name.lower()
        # A4 (tier 1): a case-variant of a real Mohio verb (`Show`, `SHOW`, `Save`, `Check`) is
        # NOT a variable. The line reads aloud as an action and is not one -- a Walk-By failure --
        # and no legitimate variable is named `Show` when `show` is a verb (keywords are
        # case-sensitive; the corpus has zero capitalized bare variables). So this is a hard
        # ERROR, not the dead-store warning, and it fires whether or not the name is read (a read
        # `Show` is still a mistaken verb, not a legitimate variable). NARROW: only case-variants
        # of actual verbs escalate -- a capitalized name that is not a verb (a shape) is untouched.
        if low in _DEAD_STORE_VERBS and name != low:
            warned.add(name)
            ctx.error(f"`{name}` is not a Mohio word. Mohio keywords are lowercase.",
                      line, hint=f"Did you mean `{low}`?")
            continue
        # A4 TIER 2 -- A FOREIGN KEYWORD, WARNED WHETHER OR NOT IT IS READ.
        #
        # A4 put this inside the assigned-but-never-read detector, which meant the warning
        # existed only while the program was too small to use the name it had accidentally
        # created. Measured across 114 keywords a newcomer might lead a line with: 100 became
        # variables with no error, 94 with not even a warning, and 96 produced a program that
        # ran. `print "hi"` warned; `print "hi"` followed by `show print` said nothing at all,
        # and the second one is what a person actually writes.
        #
        # THE SEVERITY IS A4'S AND STAYS A4'S. These words CAN be legitimate variable names, so
        # refusing one breaks a program that was allowed to run and a warning does not. Narrow
        # beats broad. What moved is only when the warning is allowed to speak.
        # CONFINED TO THE CASE A4 COULD NOT REACH: the name IS read. When it is never read, the
        # assigned-but-never-read warning below already fires and already carries a redirect,
        # and that path is A4's and is left exactly as it was. Adding a second warning for the
        # same line would be two diagnostics about one mistake.
        if low in FOREIGN_KEYWORDS and name == low and name in reads:
            warned.add(name)
            ctx.warn(f"`{name}` is not a Mohio word. If you meant it as a variable name it will "
                     f"work, but this line reads as an instruction and is not one. Use the "
                     f"Mohio form shown below instead.",
                     line, hint=FOREIGN_KEYWORDS[low], code="not_a_mohio_word")
            continue
        # tiers 3-4 are the assigned-but-never-read detector. A name that IS read anywhere is a
        # legitimate variable (tier 4) -- no diagnostic. A plausible unused variable (tier 3)
        # stays a WARNING; never escalate those.
        if name in reads:
            continue
        if suppress_warnings:
            continue   # cross-file: a value read in an include/spine looks unread from here
        warned.add(name)
        if low in _DEAD_STORE_HINTS:
            hint = _DEAD_STORE_HINTS[low]
            if name != low:
                hint = "Mohio keywords are lowercase. " + hint
        else:
            # T1-CHECK-UNDEFINED-SUBJECT (2026-08-27): before calling this an unused
            # declaration, ask the question the pass already has the data to answer -- is there
            # a READ of a near-miss name that is never assigned anywhere? That is a typo in the
            # READ, and blaming the declaration sends the reader to the wrong line. The sweep
            # case: `is_admin true` + `check is_adnim` reported "`is_admin` is set but never
            # used" and never mentioned `is_adnim`, the name that actually broke the program.
            _typo = _find_misread_name(name, reads, writes_all)
            if _typo is not None:
                warned.add(name)
                ctx.warn(f"`{_typo}` is never declared, and `{name}` is declared but never "
                         f"read. This is usually one typo, not two problems.",
                         read_lines.get(_typo, line),
                         hint=f"Did you mean `{name}`? A `check` on an undeclared name fails "
                              f"loud at runtime rather than silently taking `otherwise`.", code="typo_declared_never_read")
                continue
            # a plausible real variable, not a foreign keyword -- so this is an honest
            # unused-declaration notice, not a did-you-mean. Do not assume display intent.
            hint = "Declared but never read. Remove it, or read the value somewhere if it is needed."
        ctx.warn(f"`{name}` is set but never used.", line, hint=hint, code="dead_store")


# the script-path bound check runs with the other whole-program scans
def validate_and_raise(tree, source="", filename=""):
    ctx = validate(tree, source=source, filename=filename)
    for w in ctx.warnings:
        print(str(w), file=sys.stderr)
    if ctx.errors:
        raise MohioCompileError(ctx.errors)
    return ctx
