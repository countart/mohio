#!/usr/bin/env python3
# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""
mohio_test_grammar.py
Mohio Language — Grammar + Transformer Test Harness
Version: 3.8.0 | August 2026 | Particular LLC

Three test suites:
  1. PARSE TESTS    — snippets that must parse cleanly
  2. REJECT TESTS   — snippets the grammar must reject (retired/invalid syntax)
  3. TRANSFORMER    — compile errors and warnings
  4. DEMO FILES     — four full programs end-to-end

Run:
  python3 mohio_test_grammar.py
  python3 mohio_test_grammar.py --verbose
  python3 mohio_test_grammar.py --suite parse
  python3 mohio_test_grammar.py --suite transformer
  python3 mohio_test_grammar.py --suite demos
"""


# ================================================================================
#   THE GATE. It runs the SAME path `mio check` runs: mohio_enforce.enforce().
# ================================================================================
#   enforce() = validate() (parse tree) + transform() (AST) + scan_*() (whole program).
#
#   This gate used to call validate() ONLY. It was therefore blind to 25 transformer guards and
#   7 whole-program scanners, and reported a confident 154/154 while real bugs sat in main.
#
#   So: a green gate now means the compiler is green. Keep it that way -- do not "fix" a red
#   test by calling a single layer. If a snippet here is not a valid PROGRAM (a lone closer, a
#   call to an undeclared task), mark it expect="parse" -- do not weaken the door.
# ================================================================================

import os
import os, sys

os.chdir(os.path.dirname(os.path.abspath(__file__)))

# THE GATE PRINTS UTF-8 (2026-12-07). On a plain Windows terminal Python's output codec is cp1252,
# which has no check mark: measured, the gate reported 179/179 and then died on its own closing mark
# with exit 1, so a clean pass read as a failure. A character the console cannot show becomes a
# placeholder instead.
def _utf8_streams():
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError, OSError):
            pass  # SILENT-OK: a stream that cannot be reconfigured is kept as given, as mio does


_utf8_streams()

# A TREE A CAN-FAIL PROOF HAS MUTATED IS NOT GATED (T2-SUITE-RUNS-ON-MUTATED-TREE, 2026-11-20): the count would be
# a verdict on code changed on purpose. The runner's check, the one place that reads the proof's lock and record.
def _refuse_a_mutated_tree():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
    from run_tests import tree_mutation_refusal
    refusal = tree_mutation_refusal()
    if refusal:
        print(refusal)
        sys.exit(3)


_refuse_a_mutated_tree()

from lark import Lark, UnexpectedInput

import mohio_data
GRAMMAR_FILE = str(mohio_data.GRAMMAR_PATH)
VERBOSE = "--verbose" in sys.argv
SUITE   = next((sys.argv[i+1] for i, a in enumerate(sys.argv) if a == "--suite"), "all")


# ══════════════════════════════════════════════════════════════
# SETUP
# ══════════════════════════════════════════════════════════════

def load_grammar():
    with open(GRAMMAR_FILE, encoding="utf-8") as f:
        raw = f.read()
    return "\n".join(l for l in raw.splitlines() if not l.strip().startswith("//"))

def make_parser(grammar):
    return Lark(grammar, parser="earley", ambiguity="resolve", propagate_positions=True)

grammar = load_grammar()
parser  = make_parser(grammar)

# Import transformer
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mohio_transformer import validate
from mohio_enforce import enforce   # the single door: validate + transform + scanners


# ══════════════════════════════════════════════════════════════
# TEST RUNNER
# ══════════════════════════════════════════════════════════════

passed = 0
failed = 0
results = []

def run(name, src, expect="pass", error_contains=None, warn_contains=None):
    """
    expect: "pass"    — must parse and validate with no errors
            "parse"   — must parse (grammar only, no transformer)
            "reject"  — grammar must reject (parse error expected)
            "error"   — must parse but transformer must produce error
            "warn"    — must parse, transformer must produce warning, no errors
    """
    global passed, failed
    src = src.strip() + "\n"
    try:
        tree = parser.parse(src)
        parse_ok = True
    except Exception as e:
        parse_ok = False
        parse_err = str(e).split("\n")[0][:80]

    if expect == "reject":
        if not parse_ok:
            passed += 1
            results.append((name, "PASS", None))
            if VERBOSE:
                print(f"  ✅  {name}")
        else:
            failed += 1
            results.append((name, "FAIL", "Expected parse failure but it parsed"))
            print(f"  ❌  {name} — should have been rejected by grammar")
        return

    if not parse_ok:
        failed += 1
        results.append((name, "FAIL", parse_err))
        print(f"  ❌  {name}")
        print(f"       Parse error: {parse_err}")
        return

    if expect == "parse":
        passed += 1
        results.append((name, "PASS", None))
        if VERBOSE:
            print(f"  ✅  {name}")
        return

    ctx, _program = enforce(tree, source=src)   # all three layers, one door

    if expect == "pass":
        if ctx.errors:
            failed += 1
            results.append((name, "FAIL", ctx.errors[0].message))
            print(f"  ❌  {name} — unexpected compile error:")
            for e in ctx.errors:
                print(f"       [{e.line}] {e.message}")
        else:
            passed += 1
            results.append((name, "PASS", None))
            if VERBOSE:
                w = f" ({len(ctx.warnings)} warn)" if ctx.warnings else ""
                print(f"  ✅  {name}{w}")

    elif expect == "error":
        if not ctx.errors:
            failed += 1
            results.append((name, "FAIL", "Expected compile error — none produced"))
            print(f"  ❌  {name} — MISSED — should have produced a compile error")
        else:
            if error_contains and not any(error_contains.lower() in e.message.lower() for e in ctx.errors):
                failed += 1
                results.append((name, "FAIL", f"Error missing expected text: {error_contains}"))
                print(f"  ❌  {name} — error produced but wrong message:")
                for e in ctx.errors:
                    print(f"       [{e.line}] {e.message}")
            else:
                passed += 1
                results.append((name, "PASS", None))
                if VERBOSE:
                    print(f"  ✅  {name} — correctly caught: {ctx.errors[0].message[:60]}")

    elif expect == "warn":
        if ctx.errors:
            failed += 1
            results.append((name, "FAIL", "Got errors, expected only warnings"))
            print(f"  ❌  {name} — got errors (wanted warnings only):")
            for e in ctx.errors:
                print(f"       [{e.line}] {e.message}")
        elif not ctx.warnings:
            failed += 1
            results.append((name, "FAIL", "No warning produced"))
            print(f"  ❌  {name} — MISSED — should have produced a warning")
        else:
            if warn_contains and not any(warn_contains.lower() in w.message.lower() for w in ctx.warnings):
                failed += 1
                results.append((name, "FAIL", f"Warning missing expected text: {warn_contains}"))
                print(f"  ❌  {name} — warning produced but wrong message")
            else:
                passed += 1
                results.append((name, "PASS", None))
                if VERBOSE:
                    print(f"  ✅  {name} — correctly warned: {ctx.warnings[0].message[:60]}")


def section(title):
    print(f"\n{'='*55}")
    print(title)
    print('='*55)


# ══════════════════════════════════════════════════════════════
# SUITE 1 — PARSE TESTS
# ══════════════════════════════════════════════════════════════

if SUITE in ("all", "parse"):
    section("SUITE 1 — PARSE TESTS")

    # ── Declarations ──────────────────────────────────────────
    run("sector_financial",     "sector: financial")
    run("sector_healthcare",    "sector: healthcare")
    # A graded framework needs the store its trail is written to (refused at check without one).
    run("compliance_hipaa",     "connect db from env.DATABASE_URL\ncompliance: HIPAA")
    run("compliance_pci",       "connect db from env.DATABASE_URL\ncompliance: PCI_DSS")
    run("connect_db",           "connect db as postgres from env.DATABASE_URL")
    run("hold_simple",          "hold THRESHOLD 0.85")
    run("hold_eq",              "hold THRESHOLD = 0.85")
    run("lock_simple",          "lock MAX_RETRIES 3")
    run("include_file",         'include "config/app.mho"')
    # RETIRED 2026-09-16. Superseded twice over: a language map is named where it is
    # used, and a service is called by name, so there is no loading step left to have.
    run("load_pack",            "load pack miogscreen",
        expect="error", error_contains="retired")
    run("load_pack_version",    "load pack miogscreen version 1.2",
        expect="error", error_contains="retired")

    # ── Shapes ────────────────────────────────────────────────
    run("shape_basic", """
shape Transaction
    id          as text
    amount      as decimal
shape: done
""")
    run("shape_mods", """
shape Payment
    card_cvv    as text     never store
    status      as text     default active
    amount      as decimal  required
shape: done
""")
    run("shape_retain", """
shape Order
    id      as uuid     required    default uuid()
    total   as decimal  required
    retain for 7 years
shape: done
""")
    run("shape_list_type", """
shape Member
    roles   as list text
    tags    as list NAME
shape: done
""")
    # 0z32 (RULED 2026-12-01): a dotted field name is refused, naming it. The `status.allowed` line
    # under a `status` field is the allowed-values form and still passes, so the error is the dotted one.
    run("shape_dotted_field", """
shape Member
    status as text
    status.allowed active, inactive, suspended
    mfa.verified as boolean default false
shape: done
""", expect="error", error_contains="`mfa.verified` has a dot in its name")

    # ── Task — new no-parens form ──────────────────────────────
    run("task_no_params", """
task runReport
    returns text
    give back "done"
task: done
""")
    run("task_one_param", """
task greet
    take name as text
    returns text
    give back "Hello"
task: done
""")
    run("task_keyword_param", """
connect db as sqlite from env.DATABASE_URL
shape Transaction
    id as uuid required
shape: done
task clearTransaction
    take transaction as sh.Transaction
    returns text
    save to db.cleared
        id transaction.id
    save: done
    give back "Cleared"
task: done
""")
    run("task_step_param", """
shape WorkflowStep
    name as text required
shape: done
task processStep
    take step as sh.WorkflowStep
    returns text
    give back "done"
task: done
""")

    # ── call verb — task invocation (call linked to task; run is async-only) ──
    run("call_named_block", """
task fulfillOrder
    take order, customer as text
    returns text

    give back "ok"
task: done

call fulfillOrder
    order    "o1"
    customer "c1"
call: done
""")
    run("call_with", 'task sendWelcome\n    take member as text\n    returns text\n\n    give back "ok"\ntask: done\n\ncall sendWelcome with "m1"')
    # Bare `call NAME` (no closer, no `with`) now fails loud: it degrades to an
    # assignment to a variable named "call" and silently no-ops the task call.
    # Bare `call NAME` is a PROCEDURE CALL (no args, no closer). It used to be rejected
    # because it mis-parsed into an assignment to a variable named 'call' and silently did
    # nothing; call_procedure now parses it properly, so the old rejection is obsolete.
    run("call_bare_procedure",
        'task generateReport\n    show "ok"\ntask: done\n\ncall generateReport')

    # ── MioQL — retrieve ───────────────────────────────────────
    run("retrieve_basic", """
connect db as sqlite from env.DATABASE_URL
retrieve member from db.members
    match id to request.id
retrieve: done
""")
    run("retrieve_as_alias", """
connect db as sqlite from env.DATABASE_URL
retrieve member as username from db.members
    match id to request.id
retrieve: done
""")
    run("retrieve_one", """
connect db as sqlite from env.DATABASE_URL
retrieve.one member from db.members
    match email to request.email
retrieve.one: done
""")
    run("retrieve_on_failure", """
connect db as sqlite from env.DATABASE_URL
retrieve member from db.members
    match id to request.id
    on.failure
        give back [503] "lookup unavailable"
retrieve: done
""")

    # ── MioQL — find ───────────────────────────────────────────
    run("find_basic", """
connect db as sqlite from env.DATABASE_URL
find members in db.members
    where status is active
find: done
""")
    run("find_above", """
connect db as sqlite from env.DATABASE_URL
find flagged in db.transactions
    where amount is above 10000
find: done
""")
    run("find_below", """
connect db as sqlite from env.DATABASE_URL
find small in db.transactions
    where amount is below 100
find: done
""")
    run("find_between", """
connect db as sqlite from env.DATABASE_URL
find mid in db.members
    where score is between 700 and 850
find: done
""")
    run("find_contains", """
connect db as sqlite from env.DATABASE_URL
find smiths in db.members
    where last_name contains "Smith"
find: done
""")
    run("find_starts", """
connect db as sqlite from env.DATABASE_URL
find info in db.members
    where email starts "info@"
find: done
""")
    run("find_is_in_days", """
connect db as sqlite from env.DATABASE_URL
find recent in db.transactions
    where created_at is.in last 30 days
find: done
""")
    run("find_is_in_hours", """
connect db as sqlite from env.DATABASE_URL
find recent in db.transactions
    where created_at is.in last 24 hours
find: done
""")
    run("find_and_is_in", """
connect db as sqlite from env.DATABASE_URL
find recent in db.transactions
    where member_id is request.member_id
    and created_at is.in last 24 hours
find: done
""")
    run("find_older_than", """
connect db as sqlite from env.DATABASE_URL
find old in db.sessions
    where created_at is older than 90 days
find: done
""")
    run("find_is_empty", """
connect db as sqlite from env.DATABASE_URL
find pending in db.orders
    where deleted_at is empty
find: done
""")
    run("find_in_list", """
connect db as sqlite from env.DATABASE_URL
find active in db.members
    where status active, pending
find: done
""")
    run("find_not_in_list", """
connect db as sqlite from env.DATABASE_URL
find allowed in db.members
    where status is.not banned, deleted
find: done
""")
    run("find_order_up", """
connect db as sqlite from env.DATABASE_URL
find members in db.members
    order.up by name
find: done
""")
    run("find_order_down", """
connect db as sqlite from env.DATABASE_URL
find tx in db.transactions
    order.down by created_at
find: done
""")
    run("find_up_to", """
connect db as sqlite from env.DATABASE_URL
find members in db.members
    up to 25
find: done
""")
    run("find_skip", """
connect db as sqlite from env.DATABASE_URL
find members in db.members
    skip 40
find: done
""")
    run("find_paginate", """
connect db as sqlite from env.DATABASE_URL
find members in db.members
    up to 25
    paginate by 1
find: done
""")
    # cursor pagination and paginate-with-or/not now refuse AT CHECK (T1-EXECUTOR-BRANCH-DEFERRALS),
    # so the paginate case above tests the built offset form; the cursor form moved to a reject test
    # below. `paginate by` with no `up to` refuses too (T1-PAGINATE-WITHOUT-PAGE-SIZE): it names the
    # page, and `up to` is the page's size.
    # 2026-09-01: `find ... by <field>` REFUSES when nothing says what each group comes back
    # as. CORRECTED same day: the first version of this comment (and the message it asserted)
    # said summarize "does not parse in this build" and that grouping had no working companion.
    # Both were false -- summarize parses and groups; the pretokenizer folding `amount.sum`
    # into one token was what broke it in any program that also saved that field. The refusal
    # stands, the reason changed, so the assertion moved onto the text that is actually true.
    run("find_by_group_refused", """
find summary by merchant in db.transactions
    up to 10
find: done
""", expect="error", error_contains="nothing here says what each group")
    # ...and the companion form the message points at must PARSE, or the message sends the
    # developer somewhere that does not exist -- which is exactly the bug being corrected.
    run("find_by_group_with_summarize", """
connect db as sqlite from env.DATABASE_URL
find totals by status in db.orders
    summarize
        total amount.sum
    summarize: done
find: done
""")
    run("find_cache", """
find members in db.members
    where status is active
    cache for 10 minutes
find: done
""", expect="error", error_contains="not yet built on `find`")
    run("find_match_to", """
connect db as sqlite from env.DATABASE_URL
find active in db.members
    match status to "active"
find: done
""")

    # ── MioQL — save / update / remove ─────────────────────────
    run("save_basic", """
connect db as sqlite from env.DATABASE_URL
save to db.members
    name    request.name
    email   request.email
save: done
""")
    run("save_or_update", """
save or update db.members
    match email to request.email
    name request.name
save: done
""")
    run("update_basic", """
connect db as sqlite from env.DATABASE_URL
update db.members
    match id to member.id
    status "active"
update: done
""")
    run("remove_basic", """
connect db as sqlite from env.DATABASE_URL
remove from db.sessions
    match user_id to user.id
remove: done
""")
    run("remove_all", "connect db as sqlite from env.DATABASE_URL\nremove.all from db.temp_imports\nremove.all: done")

    # ── Flow control ──────────────────────────────────────────
    run("check_when", """
check status
    when "active"  -> give back [200] "ok"
    when "pending" -> give back [202] "pending"
    otherwise        give back [400] "unknown"
check: done
""")
    run("check_above", """
check score
    above 90  -> give back "excellent"
    above 70  -> give back "good"
    otherwise -> give back "needs review"
check: done
""")
    run("each_basic", """
each user in users
    give back 200 user
each: done
""")
    run("repeat_basic", """
repeat 3 times
    give back [200] "retry"
repeat: done
""")
    run("while_basic", """
while queue.size > 0
    give back [200] "processing"
while: done
""")

    # ── if — trailing qualifier ONLY ──────────────────────────
    run("halt_if",          "halt if maintenance_mode is true")
    # was `is empty` (two words) -- that form silently misparses as `member IS empty`
    # (bareword equality, not an emptiness predicate); the test was passing on the misparse,
    # not on real if-guard behavior. Fixed to the canonical dot form, 2026-08-10 --
    # T1-SPACED-MISPARSE-GUARDS.
    run("give_back_if",     'give back 404 "not found" if member is.empty')
    run("halt_plain",       "halt")
    run("stop_stmt",        "stop")

    # ── Shape line boundary (Q459 / FORK-6 / Q308) ────────────
    # A shape line declares ONE field. Omitting `as` used to split the line in two and attach
    # every modifier to the phantom second field, so `purpose` -- the strongest enforcement
    # claim in the product -- silently vanished while `mio check` reported no errors.
    run("shape_field_type_needs_as", """
shape S
    email text [pii] purpose "billing"
shape: done
""", expect="error", error_contains="declares 2 fields at once")

    run("shape_field_bare_tag_refused", """
shape S
    email text pii purpose "billing"
shape: done
""", expect="error", error_contains="declares 3 fields at once")

    run("shape_field_bare_words_refused", """
shape S
    foo bar baz
shape: done
""", expect="error", error_contains="declares 3 fields at once")

    # Both CORRECT spellings still pass: with the type, and with no type at all.
    run("shape_field_with_as_passes", """
shape S
    email as text [pii] purpose "billing"
shape: done
""")
    # A TYPELESS FIELD IS FINE UNTIL IT IS REGULATED, which is the type-resolution ruling in two
    # cases. An unregulated field may be left to inference, because a wrong inference fails loud
    # the first time the value is used. A classified one may not: the type decides how the value
    # is stored, matched and erased, and there is no second chance at the point of use.
    run("shape_field_no_type_passes", """
shape S
    nickname purpose "greeting"
shape: done
""")
    run("shape_field_no_type_refused_when_classified", """
shape S
    email [pii] purpose "billing"
shape: done
""", expect="error", error_contains="has no declared type")

    # ── `as table` (Phase 2, recovered shape model) ────────────
    run("shape_as_table_opens_a_scope", """
shape S
    users as table
        email as text
    orders as table
        email as text
shape: done
""")

    # ── Unnamed all-table shape (Phase 2 item 3) ──────────────
    # The grammar is newline-blind, so an optional name would read `shape Person / email as
    # text` two ways at once. Requiring `NAME AS table` right after `shape` makes the named and
    # unnamed readings disjoint on every input; these four pin that both still parse and that
    # neither swallowed the other.
    run("shape_unnamed_all_tables", """
shape
    users as table
        email as text
    orders as table
        total as int
shape: done
""")
    run("shape_named_with_tables_still_parses", """
shape Store
    users as table
        email as text
shape: done
""")
    run("shape_named_ordinary_still_parses", """
shape Person
    email as text
shape: done
""")
    run("shape_unnamed_with_loose_field_refused", """
shape
    email as text
shape: done
""", expect="error", error_contains="the shape above it has no name")

    # ── Listen for ────────────────────────────────────────────
    # Handlers stand alone (Batch 16): no `listen for` wrapper -- each is a top-level statement.
    # RULED by Ron, 2026-10-07: `new` is not a handler. Arriving data is `listen for sh.X`.
    run("listen_new", """
shape Transaction
    amount as int
shape: done
listen for sh.Transaction
    require role "screener"
    give back [200] "ok"
listen: done
""")
    run("new_is_not_a_handler", """
shape Transaction
    amount as int
shape: done
new sh.Transaction
    require role "screener"
    give back [200] "ok"
new: done
""", expect="error", error_contains="is not a handler")
    # RULED by Ron: `end every session for person <who>` ends every session that person holds.
    run("end_every_session_for_person", """
shape Revoke
    who as text
shape: done
listen for sh.Revoke at /revoke
    require role "admin"
    end every session for person Revoke.who
    give back [200] "revoked"
listen: done
""")
    # RULED by Ron: `stripped` trails the record it describes, at the call (weigh, or a payload).
    run("weigh_record_stripped", """
connect db from env.DATABASE_URL
ai.decide flag returns boolean
    confidence above 0.5
    weigh patient stripped, note
    ai.audit to decision_audit_log
    not confident
        give back pending "human"
    on.failure
        show "down"
ai.decide: done
""")
    run("payload_record_stripped", """
miohttp.post "https://example.com/x"
    body patient stripped
    as r
miohttp.post: done
""")
    run("end_every_session_needs_person", """
end every session for client "x"
""", expect="error", error_contains="write `for person <who>`")
    run("listen_request_inbound", """
shape InvoiceDownload
    invoice_id as text
shape: done
request for sh.InvoiceDownload
    require role "member"
request: done
""")
    run("listen_from_connector", """
from Stripe
    when payment.succeeded
        update db.orders
            status "paid"
            match id to event.order_id
        update: done
    otherwise
        miolog.info "Unhandled event"
""", expect="error", error_contains="not built in this release")

    # ── AI primitives ─────────────────────────────────────────
    run("ai_decide_full", """
connect db from env.DATABASE_URL
ai.decide isFraudulent returns boolean
    confidence above 0.85
    weigh transaction.amount, member.history
    ai.audit to fraud_audit_log
    not confident
        give back [202] "Referred to manual review"
    on.failure
        give back [503] "Unavailable"
ai.decide: done
""")
    # `ai.chain` is retired; `ai.connect` with an `order` block is canonical, and `try` inside a
    # provider block is retired with it. This test asserted the retired form and only survived
    # because the gate never built an AST.
    run("ai_connect", """
ai.connect fraud_chain
    order
        anthropic model "claude-haiku-4-5-20251001"
        anthropic model "claude-sonnet-4-6"
    order: done
ai.connect: done
""")
    run("ai_audit_stmt",    "connect db from env.DATABASE_URL\nai.audit to fraud_audit_log")

    # ── New verbs ─────────────────────────────────────────────
    run("load_pack",        "load pack miogscreen",
        expect="error", error_contains="retired")
    run("apply_single", """
apply miogscreen.remove_background as clean_image
    target_color #00FF00
apply: done
""", expect="error", error_contains="not executable in this build")
    run("apply_collection", """
apply miogscreen to every portrait in portrait_file
    method mask
    tolerance 5%
apply: done
""", expect="error", error_contains="not executable in this build")
    run("modify_every", """
modify every portrait in portrait_file
    apply miogscreen.remove_background
    apply: done
    modify.in greenscreen/output
modify: done
""")
    run("copy_basic",       "copy source_file to destination\ncopy: done")
    run("copy_unquoted",    "copy removed_image to img/removals\n    rename output.png\ncopy: done")
    run("get_block", """
get config from cache.settings
    match key to "app_config"
get: done
""")
    run("pull_bounded", """
connect db as sqlite from env.DATABASE_URL
pull up to 100 from db.transactions
pull: done
""")
    # filtering a pull now refuses AT CHECK (T1-EXECUTOR-BRANCH-DEFERRALS): the runtime fetched
    # unfiltered, so a `where`/`match` on a pull is deferred. The bounded form above is built.
    run("request_outbound", """
request ocr_result from GoogleVision.ocr
    with vision_request
    on.failure give back [503] "unavailable"
request: done
""", expect="error", error_contains="not executable in this build")

    # ── mioconnect ────────────────────────────────────────────
    run("mioconnect_full", """
shape ChargeRequest
    amount as int
shape: done
shape ChargeResult
    status as text
shape: done
mioconnect Stripe
    address "https://api.stripe.com/v1"
    auth bearer secret.STRIPE_KEY
    timeout 30 seconds
    operation charge
        path "/charges"
        sends sh.ChargeRequest
        returns sh.ChargeResult
    operation: done
mioconnect: done
""")
    run("mioconnect_alias", """
mioconnect Stripe as StripeUS
    address "https://api.stripe.com/v1"
    auth bearer secret.STRIPE_US_KEY
mioconnect: done
""")
    run("mioconnect_from",  "mioconnect QuickBooks from env.QB_CONNECTION\nmioconnect: done")

    # ── miovalidate ───────────────────────────────────────────
    run("miovalidate_decl", """
miovalidate subscriber_rules
    check name as text length 2 to 100
    check email as email
    check age as integer between 18 and 120
miovalidate: done
""")
    run("validate_using", """
validate using subscriber_rules
    on.failure give back 422 errors
validate: done
""")

    # ── Saga / journey ────────────────────────────────────────
    run("saga_basic", """
connect db as sqlite from env.DATABASE_URL
saga fulfill_order
    step reserve_inventory
        save to db.holds
            id order.id
        save: done
        undo
            remove from db.holds
                match id to order.id
            remove: done
    step: done
saga: done
""")

    # ── Actions ───────────────────────────────────────────────
    run("give_back_200",    'give back [200] "OK"')
    run("give_back_value",  "give back member")
    run("give_back_422",    'give back [422] "Transaction blocked"')
    run("jump_to",          "jump to /dashboard")
    run("require_single",   'require role "admin"')
    run("require_or",       'require role "admin" or "screener"')

    # ── Expressions ───────────────────────────────────────────
    run("math_basic",       "total (price * quantity)")
    run("math_date_cast",   "age_days (today - member.created_at) as.days")
    run("math_round",       "total (price * quantity) round.up")
    run("math_round_to",    "total (price * quantity) round.to 2")
    run("bool_expr",        "is_large (amount > 1000)")
    run("math_equality",    "is_match (result = expected)")
    run("as_decimal",       "price amount as.decimal")

    # ── String ops ────────────────────────────────────────────
    run("truncate_to",      "short_name truncate.to 35")
    run("mask_all",         'hold masked = "4111111111111234" mask.all except last 4')
    run("remove_special",   "remove.special raw_input")
    run("remove_html",      "remove.html raw_input")
    run("prepend_stmt",     'prepend "TXN-" to reference_number')
    run("append_stmt",      'append ".pdf" to filename')

    # ── Rerun ─────────────────────────────────────────────────
    run("rerun_simple",     "rerun sendAlert with event", expect="error", error_contains="not executable in this build")
    run("rerun_n",          "rerun.3 sendAlert with event", expect="error", error_contains="not executable in this build")
    run("rerun_after",      "rerun.after 5 seconds sendAlert with event", expect="error", error_contains="not executable in this build")

    # ── Sign / verify ─────────────────────────────────────────
    run("sign_url", """
sign url for cloud_storage as download_url
    expires in 30 minutes
sign: done
""")
    # `named` as a capture word is retired for `as` (ruled 2026-10-06); it still parses so mio
    # check can teach the `as` form.
    run("sign_url_named_retired", """
sign url for cloud_storage
    expires in 30 minutes
    named download_url
sign: done
""", expect="error", error_contains="is retired as a capture word")
    run("token_create", """
connect db as sqlite from env.DATABASE_URL
mioauth.token.create as approve_token
    for "m-1"
    scope "approve:payment-1"
    expires in 1 hour
    one time
mioauth.token.create: done
verify token from approve_token as grant
    scope "approve:payment-*"
    on.failure
        show "refused"
verify: done
mioauth.token.revoke
    for "m-1"
    scope "approve:*"
mioauth.token.revoke: done
""")
    run("verify_token", """
verify token from request.header "Authorization"
    scope "read:members"
    on.failure give back [401] "Unauthorized"
verify: done
""", expect="error", error_contains="T1-VERIFY-BEARER-TOKEN")

    # ── miomap — field direction arrows ──────────────────────
    run("miomap_arrow_canonical", """
miomap ACHToCanonical
    from sh.ACH
    to sh.Canonical
    fields
        account_number -> account
        routing_number -> routing
        full_name      -> display_name
    fields: done
miomap: done
""", expect="error", error_contains="miomap is declared in the grammar but not built")
    run("miomap_to_alternative", """
miomap ACHToCanonical
    from sh.ACH
    to sh.Canonical
    fields
        account_number to account
        routing_number to routing
    fields: done
miomap: done
""", expect="error", error_contains="miomap is declared in the grammar but not built")
    run("miomap_with_transform", """
miomap ACHToCanonical
    from sh.ACH
    to sh.Canonical
    fields
        amount -> total
            divide.by 100
        full_name -> display_name
            as.uc
    fields: done
miomap: done
""", expect="error", error_contains="miomap is declared in the grammar but not built")

    # ── miomap — rejected forms ───────────────────────────────
    run("left_arrow_rejected",  "name ← source", expect="reject")
    run("left_arrow_ascii_rejected", "name <- source", expect="reject")
    run("cm_purge_with_reason", """
cm.purge member.id
    reason "GDPR Article 17"
    includes "user_records"
cm.purge: done
""")

    # ── Time expressions ──────────────────────────────────────
    run("time_now",         "cutoff now()")
    run("time_now_minus",   "cutoff now() - 24 hours")
    run("time_today",       "cutoff today")
    run("time_last_month",  "cutoff last_month")
    run("uuid_call",        "id uuid()")
    run("uuid_default", """
shape X
    id as uuid default uuid()
shape: done
""")

    # ── Closers ───────────────────────────────────────────────
    # A lone closer must PARSE (that is what powers the "unmatched closer" error),
    # but it is not a valid program -- so grammar-only.
    run("named_closer",     "retrieve: done",  expect="parse")
    run("ai_closer",        "ai.decide: done", expect="parse")
    run("bare_done",        "done",            expect="parse")

    # ── Error handling ────────────────────────────────────────
    run("try_block", """
try
    give back [200] "ok"
on.failure
    give back [503] "error"
always
    miolog.info "attempt complete"
try: done
""")
    run("transaction_block", """
connect db as sqlite from env.DATABASE_URL
transaction
    save to db.orders
        amount cart.total
    save: done
transaction: done
""")

    # ── Service calls ─────────────────────────────────────────
    run("service_2part",    'miolog.alert "High-risk transaction flagged"')
    run("miomail_send",     "miomail.send to user.email")

    # ── Comments / whitespace ─────────────────────────────────
    run("comment",          "// this is a comment\nhalt")
    run("blank_lines",      "\n\nhalt\n\n")


# ══════════════════════════════════════════════════════════════
# SUITE 2 — REJECT TESTS (grammar must refuse)
# ══════════════════════════════════════════════════════════════

if SUITE in ("all", "reject"):
    section("SUITE 2 — REJECT TESTS (grammar must refuse)")

    # if as block opener — retired
    # `if` as a block opener now PARSES on purpose (retired_if_block), so the transformer can
    # raise the directional "if is a trailing guard" message instead of the user getting a bare
    # "Syntax error". A compile error is the stronger assertion: it proves the MESSAGE fires.
    run("if_block_opener_rejected", """
if score > 90
    give back "excellent"
if: done
""", expect="error")

    # parens on task — retired
    run("task_parens_rejected",
        'task greet(name text) returns text\n    give back "Hello"\ntask: done',
        expect="reject")

    # parens on ai.decide — retired
    run("ai_decide_parens_rejected",
        "ai.decide isFraudulent(transaction) returns boolean\n    confidence above 0.85\n    not confident\n        give back false\nai.decide: done",
        expect="reject")

    # match is (old form) inside retrieve — retired, match TO is canonical
    # Note: 'match id is value' is now just parsed as assignment in some contexts
    # This tests that the retrieve block with wrong match form fails structurally
    # (Skipping — Earley may still parse it as assignment noise, grammar doesn't hard-reject)

    # order by ... ascending/descending — retired SQL form
    # Grammar parses these as assignment noise; transformer source scan warns
    run("order_by_ascending_retired", """
find members in db.members
    order by name ascending
find: done
""", expect="parse")  # grammar accepts (noise) — mio fmt converts

    run("order_by_descending_retired", """
find tx in db.transactions
    order by created_at descending
find: done
""", expect="parse")  # grammar accepts (noise) — mio fmt converts


# ══════════════════════════════════════════════════════════════
# SUITE 3 — TRANSFORMER TESTS
# ══════════════════════════════════════════════════════════════

if SUITE in ("all", "transformer"):
    section("SUITE 3 — TRANSFORMER TESTS")

    # ── Hard errors ───────────────────────────────────────────

    run("error_ai_decide_missing_not_confident", """
ai.decide isFraudulent returns boolean
    confidence above 0.85
    weigh transaction.amount
    ai.audit to fraud_audit_log
ai.decide: done
""", expect="error", error_contains="not confident")

    run("error_ai_audit_after_not_confident", """
ai.decide isFraudulent returns boolean
    confidence above 0.85
    weigh transaction.amount
    not confident
        give back [202] "Referred"
    ai.audit to fraud_audit_log
ai.decide: done
""", expect="error", error_contains="before")

    run("error_cm_purge_no_reason", """
cm.purge member.id
    includes "user_records"
cm.purge: done
""", expect="error", error_contains="reason")

    run("error_invoke_phase3", """
invoke TransactionMonitor
    with transaction
invoke: done
""", expect="error", error_contains="Phase 3")

    # call is retired — must compile error
    # Note: call generates error in _scan_source before grammar parsing
    # So it appears in transformer errors, not grammar reject tests.
    # Test is in the transformer test suite instead.

    run("error_recall_phase3", """
recall from agent.memory
    similar to "fraud patterns"
    limit 5
recall: done
""", expect="error", error_contains="Phase 3")

    run("error_modify_every_no_noun", """
modify every in portrait_file
    apply miogscreen.remove_background
    apply: done
modify: done
""", expect="error", error_contains="noun")

    run("error_bidir_arrow_reserved", """
miomap SyncMap
    from sh.Source
    to sh.Dest
    fields
        account <-> account_number
    fields: done
miomap: done
""", expect="error", error_contains="bidirectional")

    run("error_closer_mismatch", """
retrieve member from db.members
    match id to request.id
find: done
""", expect="error", error_contains="mismatch")

    run("error_pci_save_cvv", """
sector: financial
save to db.cards
    card_cvv request.card_cvv
save: done
""", expect="error", error_contains="PCI")

    # ── Warnings ──────────────────────────────────────────────

    # `set` is RETIRED, not merely warned about. It used to be accepted as noise and silently
    # discarded, which is how a dead keyword survives in docs and comes back as canon.
    run("set_keyword_rejected",
        'set name "Ronnie"',
        expect="error")

    run("warn_task_named_closer", """
task greet
    take name as text
    returns text
    give back "Hello"
greet: done
""", expect="warn", warn_contains="task: done")

    # `check confidence above N` is CANONICAL as a SPELLING -- locked Apr 3 (LDD v2.0), never
    # overturned. This test used to assert it warned "retired", which CEMENTED a drift a
    # compiler chat introduced off a stale marker. A test written against the implementation
    # makes the implementation true by definition. It must assert the DESIGN.
    #
    # THE OPEN DESIGN QUESTION THIS TEST CARRIED IS NOW SETTLED (2026-09-02, Q111 / Finding 7).
    # It used to assert the opposite: that the canonical ordering `check confidence above`
    # BEFORE the fallback fails loud with "EMPTY 'not confident' block". That error was real,
    # but it was a symptom, not the design -- Earley mis-grouped the fallback's body out to a
    # sibling statement, and the C1 structural check refused the wreckage. The comment here
    # named the right end state ("FIX the grouping so the locked canonical spelling WORKS"),
    # and that is what the grammar now does: the low-priority `_ai_decide_loose_stmt` catch-all
    # makes the nesting derivation win, so the fallback keeps its body in EVERY clause ordering.
    # This test now asserts the settled behaviour. The empty-block guard is still live and is
    # pinned by nc_block_truly_empty_fails_loud below.
    run("check_confidence_above_before_fallback_parses", """
connect db from env.DATABASE_URL
ai.decide isFraudulent returns boolean
    confidence above 0.85
    weigh transaction.amount
    ai.audit to fraud_audit_log
    not confident
        give back [202] "Referred"
    on.failure
        give back [503] "AI unavailable"
ai.decide: done
""", expect="pass")

    # The guard the test above used to stand in for: a fallback with NOTHING under it is still
    # refused. Mutation-relevant -- if a future ambiguity change made not_confident_block
    # swallow the following clause, this is the case that would go quiet.
    run("nc_block_truly_empty_fails_loud", """
ai.decide isFraudulent returns boolean
    confidence above 0.85
    weigh transaction.amount
    ai.audit to fraud_audit_log
    not confident
    on.failure
        give back [503] "AI unavailable"
ai.decide: done
""", expect="error", error_contains="EMPTY 'not confident' block")

    # `confidence is above <n>` -- the spoken form borrowed from check/when. It matched no
    # confidence clause, fell through the body catch-all, and the declared threshold was
    # silently replaced by the 0.85 default. Refused by name now.
    run("confidence_is_above_refused", """
ai.decide isFraudulent returns boolean
    confidence is above 0.99
    weigh transaction.amount
    ai.audit to fraud_audit_log
    not confident
        give back [202] "Referred"
    on.failure
        give back [503] "AI unavailable"
ai.decide: done
""", expect="error", error_contains="is not the confidence gate")

    # The spelling itself is still canonical and accepted -- proof it was not retired.
    # The gate now comes BEFORE the handlers, like every other verb block's clauses. Handlers
    # moved to the shared `result_handlers` rule on 2026-09-02, which places them structurally
    # last, so a clause written after them is no longer read as a clause. This test previously
    # had the gate trailing the handlers; that ordering is now refused BY NAME (see
    # confidence_gate_after_handlers_refused below), not silently misread.
    run("check_confidence_above_is_canonical", """
connect db from env.DATABASE_URL
ai.decide isFraudulent returns boolean
    confidence above 0.85
    weigh transaction.amount
    ai.audit to fraud_audit_log
    not confident
        give back [202] "Referred"
    on.failure
        give back [503] "AI unavailable"
ai.decide: done
""", expect="pass")

    # ...and the ordering it used to use now fails LOUD, naming the real cause. Saying "`when`
    # is not available" to someone who wrote `confidence above` would be true about the
    # wrong thing.
    run("confidence_gate_after_handlers_refused", """
ai.decide isFraudulent returns boolean
    weigh transaction.amount
    ai.audit to fraud_audit_log
    not confident
        give back [202] "Referred"
    on.failure
        give back [503] "AI unavailable"
    confidence above 0.85
ai.decide: done
""", expect="error", error_contains="must come BEFORE the handlers")

    # A (2026-08-27): missing ai.audit was a WARNING, so the advertised compile-time
    # guarantee was not one. It is an ERROR now -- consistent with ai.audit's destination
    # name, which was already a hard build error. Renamed from warn_ai_decide_no_audit.
    run("error_ai_decide_no_audit", """
ai.decide isFraudulent returns boolean
    confidence above 0.85
    weigh transaction.amount
    not confident
        give back [202] "Referred"
    on.failure
        give back [503] "AI unavailable"
ai.decide: done
""", expect="error", error_contains="no 'ai.audit'")

    # B (2026-08-27): missing on.failure produced NOTHING before -- no error, no warning.
    run("error_ai_decide_no_on_failure", """
ai.decide isFraudulent returns boolean
    confidence above 0.85
    weigh transaction.amount
    ai.audit to fraud_audit_log
    not confident
        give back [202] "Referred"
ai.decide: done
""", expect="error", error_contains="no 'on.failure'")

    # ── Clean pass — no errors, no warnings ───────────────────

    run("pass_ai_decide_full", """
sector: financial
connect db from env.DATABASE_URL
ai.decide isFraudulent returns boolean
    confidence above 0.85
    weigh transaction.amount, member.history
    ai.audit to fraud_audit_log
    not confident
        give back [202] "Referred to manual review"
    on.failure
        give back [503] "AI unavailable"
ai.decide: done
""")

    run("pass_cm_purge_with_reason", """
cm.purge member.id
    reason "GDPR Article 17"
    includes "user_records"
cm.purge: done
""")

    run("pass_task_canonical", """
task greet
    take name as text
    returns text
    give back "Hello"
task: done
""")

    run("pass_halt_if", "halt if maintenance_mode is true")


# ══════════════════════════════════════════════════════════════
# SUITE 4 — DEMO FILES
# ══════════════════════════════════════════════════════════════

if SUITE in ("all", "demos"):
    section("SUITE 4 — DEMO FILES (parse + transform)")

    demo_files = {
        "fraud_demo":       "tests/fraud_demo.mho",
        "invoice_saga":     "tests/invoice_saga.mho",
        "member_dashboard": "tests/member_dashboard.mho",
        "patient_intake":   "tests/patient_intake.mho",
    }

    for name, path in demo_files.items():
        try:
            with open(path, encoding='utf-8') as f:
                src = f.read()
            run(name, src)
        except FileNotFoundError:
            failed += 1
            print(f"  ❌  {name} — file not found: {path}")


# ══════════════════════════════════════════════════════════════
# SUMMARY
# ══════════════════════════════════════════════════════════════

# ── silent no-op lint ─────────────────────────────────────────────────────────────────
# Gated deliberately. This bug class -- a construct that parses cleanly and then discards the
# value the developer wrote -- survived review after review, because every layer looks correct in
# isolation and nothing ever errors. A lint that is not gated drifts back up; one that is gated
# cannot. Findings must stay at zero.
_lint_findings = 0
try:
    import subprocess as _sp
    _lint = _sp.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                  'tools', 'silent_noop_lint.py')],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=180,
                    env=dict(os.environ, PYTHONPATH=os.path.dirname(os.path.abspath(__file__)),
                             PYTHONUTF8='1', PYTHONIOENCODING='utf-8'))
    _lint_findings = 0 if _lint.returncode == 0 else 1
    if _lint_findings:
        failed += 1
        results.append(("silent no-op lint", "FAIL", "constructs discarding their values"))
        print("\n" + _lint.stdout.strip()[-1200:])
    else:
        passed += 1
        results.append(("silent no-op lint", "PASS", ""))
except Exception as _e:
    # A lint that cannot run must not silently pass -- that would be the same failure mode it
    # exists to catch.
    failed += 1
    results.append(("silent no-op lint", "FAIL", f"lint could not run: {_e}"))

total = passed + failed
print(f"\n{'='*55}")
print(f"RESULTS: {passed}/{total} passed", "✅" if failed == 0 else f"— {failed} FAILED ❌")
if failed:
    print("\nFailed tests:")
    for name, status, err in results:
        if status == "FAIL":
            print(f"  - {name}" + (f": {err}" if err else ""))
print('='*55)
sys.exit(0 if failed == 0 else 1)
