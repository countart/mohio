# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""PlanGuard -- which physical plans are LEGAL for each write. Computed, never executed.

WHAT THIS IS. Roadmap Phase 5 (PlanGuard + batch equivalence), built as the first consumer of the
three foundations that were built and left inert: the WriteIntent IR (`mohio_write_intent`), the
dependency analysis (`mohio_write_effects`) and the capability model (`mohio_capability`). For every
write in a program it computes the set of physical plans that may legally carry it, and for every
plan it leaves out, the reason.

WHAT IT SELECTS (the runtime slice, 2026-12-01). The legal set is computed here, at load. At run
time `select_plan` picks one plan from that set for a write a loop is about to run, with the row
count in hand: the cheapest plan this build has an EXECUTOR for (`EXECUTORS`), never a plan outside
the set (it refuses one, loud). Two executors exist: the existing path, and MultiInsertPlan, which
only the Postgres connector emits. The interpreter may narrow further at run time, naming why, and
never widens. Everything else in the set stays a plan nobody runs yet. With the planner off (the
default) nothing is computed and nothing is selected.

THE ROADMAP RULES THIS MODULE CARRIES, verbatim:

  "Legality first, cost second."
  "Correctness must never depend on the cost model."
  "Initial ranking should be deterministic and simple."
  "Do NOT implement every strategy at once."
  "Do not assume fewer database commands means equivalent semantics."
  "Runtime must NOT broaden the legal plan space."
  "an unregulated write must not inherit audit-path overhead simply because regulated writes
   exist elsewhere."

And the measure-before-inventing rule, with its two measurements (the db-performance-profile
and the regulated-write-commits profiles). Both say the cost of a write is in its
COMMITS (98% of a regulated SQLite request is inside COMMIT; outside a `transaction` block every
write commits itself). That is the dimension the cost hints below rank on, and nothing here invents
a cost the measurements did not show.

THE MASTER INVARIANT, which every rule below serves: a regulated write is a data mutation plus its
durable audit evidence as ONE atomic unit. Never acknowledge before the evidence is durable; never
write the data first and catch the audit up after. The test at every line: if this operation had
failed completely, would this line still run? The atomicity guarantee is FREE and is never deferred:
it holds on every governed write, sector or not. This slice keeps it by leaving every governed write
on its existing path. What IS deferred is only the optimization of regulated writes: an optimized
regulated plan is added later, once it is proven to keep atomicity through envelope recovery.

THE EIGHT NEVER-COALESCE RULES (`NEVER_COALESCE`), each tied to the IR, effects or capability field
it reads and to its reason code. Removing any one of them turns a test red; that is how each one
is proven, not by being stated here.

  cross_policy               compliance policy class       CROSS_POLICY
  cross_tenant               tenant dimension              CROSS_TENANT
  cross_transaction          transaction scope             CROSS_TRANSACTION
  dependency                 dependencies.verdict (six)    LOOP_CARRIED_DEPENDENCY and its siblings
  observable_semantics       result / ordering / failure   GENERATED_VALUE_CONSUMED,
                                                           ORDER_REQUIRED, PER_ROW_FAILURE_OBSERVABLE
  unconfirmed_capability     the capability profile        BACKEND_CAPABILITY_MISSING,
                                                           CAPABILITY_UNCONFIRMED, CAPABILITY_UNMODELED
  not_normalized             normalized / operation        UNKNOWN_SEMANTICS_FALLBACK
  unregulated_no_audit       compliance policy class       (a grant, not a rejection: see the rule)

THE GATE FORBIDS ONLY DANGEROUS COALESCING. It never warns about, and never blocks, a way a coder
chose to write. Everything it decides is which physical plan may carry a write the coder already
wrote; the existing path is always in the legal set, so no program can be refused by this module.

THE REASON CODES ARE INTERNAL DIAGNOSTICS. No CLI word and no Mohio word is minted for them here;
how they surface is a separate language decision.

THE DEPLOY SAFETY VALVE, AND THE PLANNER IS OPT-IN. The planner is OFF unless `MOHIO_WRITE_PLANNER=on`
(RULED by Ron 2026-12-01: the default matches the opt-in intent before the planner becomes active).
Off, no plan set is computed, the record says why the existing path was kept (off by default, or
`MOHIO_WRITE_PLANNER=off`), and every write runs as it does today. In this slice every write already
runs on its existing path, so the setting changes nothing a program does. Any value other than `on`
or `off` refuses at load.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from mohio_capability import CAPABILITIES, NO, UNKNOWN, YES, declared_profile
from mohio_write_intent import (FailureContract, Operation, OrderingContract, RowSource,
                                TransactionScope)


# ── the override ────────────────────────────────────────────────────────────────────────

PLANNER_ENV = "MOHIO_WRITE_PLANNER"


def planner_mode():
    """'off' (the default) or 'on'. Anything else refuses, because a valve that silently reads a
    typo as either setting is not a valve."""
    raw = os.environ.get(PLANNER_ENV)
    if raw is None or raw.strip() == "":
        return "off"
    value = raw.strip().lower()
    if value in ("on", "off"):
        return value
    raise ValueError(
        "%s=%r is not a setting the write planner knows, and a safety valve that guessed at a "
        "typo could leave the planner on when it was meant to be off. Use %s=off to turn the "
        "planner off and keep every write on its existing path (the default), or %s=on to turn it on."
        % (PLANNER_ENV, raw, PLANNER_ENV, PLANNER_ENV))


# ── reason codes (internal) ─────────────────────────────────────────────────────────────

class Reason:
    # the never-coalesce rules
    CROSS_POLICY = "CROSS_POLICY"
    CROSS_TENANT = "CROSS_TENANT"
    CROSS_TRANSACTION = "CROSS_TRANSACTION"
    LOOP_CARRIED_DEPENDENCY = "LOOP_CARRIED_DEPENDENCY"
    RESULT_CONSUMED_BY_NEXT = "RESULT_CONSUMED_BY_NEXT"      # the next iteration reads this one's id
    GENERATED_VALUE_CONSUMED = "GENERATED_VALUE_CONSUMED"    # the program keeps an id a plan can't return
    INTERVENING_TARGET_READ = "INTERVENING_TARGET_READ"
    WRITE_AFTER_WRITE = "WRITE_AFTER_WRITE"
    EXTERNAL_SIDE_EFFECT = "EXTERNAL_SIDE_EFFECT"
    NONDETERMINISTIC_INPUT = "NONDETERMINISTIC_INPUT"
    DEPENDENCY_UNPROVEN = "DEPENDENCY_UNPROVEN"
    ORDER_REQUIRED = "ORDER_REQUIRED"
    PER_ROW_FAILURE_OBSERVABLE = "PER_ROW_FAILURE_OBSERVABLE"
    BACKEND_CAPABILITY_MISSING = "BACKEND_CAPABILITY_MISSING"
    CAPABILITY_UNCONFIRMED = "CAPABILITY_UNCONFIRMED"
    CAPABILITY_UNMODELED = "CAPABILITY_UNMODELED"
    UNKNOWN_SEMANTICS_FALLBACK = "UNKNOWN_SEMANTICS_FALLBACK"
    # the free atomicity guarantee, which keeps a governed write on its existing path
    AUDIT_ATOMICITY_REQUIRED = "AUDIT_ATOMICITY_REQUIRED"
    # the shape of the write, before any rule
    SINGLE_ROW_WRITE = "SINGLE_ROW_WRITE"
    PATTERN_NOT_REPRESENTABLE = "PATTERN_NOT_REPRESENTABLE"
    SET_REWRITE_UNPROVEN = "SET_REWRITE_UNPROVEN"
    # stages
    NARROWED_AT_COMPILE = "NARROWED_AT_COMPILE"
    PLANNER_DISABLED = "PLANNER_DISABLED"
    # runtime dimension, recorded, never a veto here
    PARAMETER_LIMIT = "PARAMETER_LIMIT"


# The six dependency questions, each mapped to the reason that names it. Order is the order the
# report names them in when more than one fails.
_DEPENDENCY_REASONS = (
    ("loop_carried", Reason.LOOP_CARRIED_DEPENDENCY),
    ("result_consumed_by_next", Reason.RESULT_CONSUMED_BY_NEXT),
    ("intervening_read_of_target", Reason.INTERVENING_TARGET_READ),
    ("write_after_write", Reason.WRITE_AFTER_WRITE),
    ("external_side_effect_between", Reason.EXTERNAL_SIDE_EFFECT),
    ("nondeterministic_inputs", Reason.NONDETERMINISTIC_INPUT),
)


# ── policy and tenant classes ───────────────────────────────────────────────────────────

class Policy:
    """Which compliance policy a write runs under, decided over the WHOLE program.

    REGULATED    a sector, a .cm marker, or a tagged field written or matched by this write.
    MIXED        not regulated by this write's own fields, but the relation receives a tagged
                 write elsewhere in the program (or this write's fields are not static), so the
                 runtime's per-process tagged-table registry can turn this write regulated part
                 way through a run. Rows on either side of that flip must never share a batch.
    UNREGULATED  proven by explicit positive conditions, never by falling through. See
                 `_proven_unregulated`.
    """
    REGULATED = "regulated"
    MIXED = "mixed"
    UNREGULATED = "unregulated"


class Tenant:
    """The tenant dimension (ruled): never coalesce across a tenant boundary, whatever form the
    tenant model takes. Today the language has no request-scoped tenant identity, `serves:
    multiple tenants` is captured and not enforced, and a tenant is otherwise a value in a field.

    EXECUTION    every row of the write runs under one execution's security context and no field
                 the write touches can name a different tenant per row.
    PER_ROW      the write writes or matches a tenant field with a value that can differ per row.
    UNKNOWN      the program declares it serves multiple tenants, and nothing in the language can
                 yet prove two rows share one. UNKNOWN forbids.
    """
    EXECUTION = "execution"
    PER_ROW = "per_row"
    UNKNOWN = "unknown"


# Field names that carry a tenant. Data, not logic, so the next spelling is one line here.
TENANT_FIELDS = ("tenant_id", "tenant")


# ── the plan menu: eight candidates, each with the roadmap's ten-dimension contract ──────

@dataclass(frozen=True)
class PlanSpec:
    """One candidate physical plan, described along the roadmap's Phase 4 ten dimensions.

      1 patterns            which WriteIntent shapes it can represent
      2 capabilities        what the datasource must be able to do (names from CAPABILITIES)
      3 preconditions       the semantic proof it needs, in words
      4 runtime_limits      the limits that chunk it at run time (never a compile-time veto)
      5 results             which result needs it can preserve
      6 preserves_order     whether input order survives
      7 failure             what a failure leaves behind
      8 transaction         what it does to commit boundaries
      9 compliance          whether a governed write may use it in this slice
     10 cost                a rough, deterministic cost hint (lower is cheaper); never consulted
                            for legality, and nothing in this slice ranks with it
    """
    name: str
    operations: Tuple[str, ...]
    coalesces: bool                 # several logical rows share one statement or request
    overlaps: bool                  # sends a row before the previous row's reply
    capabilities: Tuple[str, ...]
    unmodeled: Tuple[str, ...]      # a requirement no capability name describes yet
    preconditions: str
    runtime_limits: Tuple[str, ...]
    results: Tuple[str, ...]
    returns_ids_with: Optional[str]  # the capability that brings generated ids back, if any
    preserves_order: bool
    failure: str
    transaction: str
    compliance: str
    cost: int
    needs_set_rewrite: bool = False

    def contract(self):
        """The ten dimensions as a mapping, in the roadmap's order."""
        return {
            "patterns": list(self.operations),
            "capabilities": list(self.capabilities) + ["<unmodeled: %s>" % u
                                                       for u in self.unmodeled],
            "preconditions": self.preconditions,
            "runtime_limits": list(self.runtime_limits),
            "results": list(self.results),
            "preserves_order": self.preserves_order,
            "failure": self.failure,
            "transaction": self.transaction,
            "compliance": self.compliance,
            "cost": self.cost,
        }


_ROW_LIMITS = ("max_bind_parameters", "max_variable_number", "max_allowed_packet")
_ALL_RESULTS = ("none", "affected_count", "generated_id", "returned_row", "per_row_status",
                "unknown")
_WRITES = (Operation.INSERT, Operation.UPDATE, Operation.DELETE, Operation.UPSERT)

SCALAR = PlanSpec(
    name="ScalarPlan", operations=_WRITES + (Operation.OPAQUE,), coalesces=False,
    overlaps=False, capabilities=(), unmodeled=(),
    preconditions="none: it is the write's existing execution path, unchanged",
    runtime_limits=(), results=_ALL_RESULTS, returns_ids_with=None, preserves_order=True,
    failure="exactly as today", transaction="exactly as today",
    compliance="every write, governed or not: the compliant fallback", cost=100)

PREPARED_SCALAR = PlanSpec(
    name="PreparedScalarPlan", operations=_WRITES, coalesces=False, overlaps=False,
    capabilities=(), unmodeled=("prepared statements",),
    preconditions="the statement repeats (a loop or a collection); row-by-row semantics kept",
    runtime_limits=(), results=_ALL_RESULTS, returns_ids_with=None, preserves_order=True,
    failure="per row, as today", transaction="per-row commits kept",
    compliance="ungoverned writes only in this slice", cost=80)

PIPELINE = PlanSpec(
    name="PipelinePlan", operations=_WRITES, coalesces=False, overlaps=True,
    capabilities=("pipelining", "multi_statement_transaction"), unmodeled=(),
    preconditions="rows independent across iterations; inside a transaction, so rows sent "
                  "after a failure roll back with it",
    runtime_limits=(), results=_ALL_RESULTS, returns_ids_with=None, preserves_order=True,
    failure="rows after a failure may already be sent", transaction="needs an enclosing transaction",
    compliance="ungoverned writes only in this slice", cost=60)

MULTI_INSERT = PlanSpec(
    name="MultiInsertPlan", operations=(Operation.INSERT,), coalesces=True, overlaps=False,
    capabilities=("multi_row_insert",), unmodeled=(),
    preconditions="row-independent insert values; result, error and order needs preserved",
    runtime_limits=_ROW_LIMITS, results=("none", "unknown", "generated_id"),
    returns_ids_with="returns_ids_on_batch", preserves_order=True,
    failure="the batch fails whole", transaction="one statement per batch",
    compliance="ungoverned writes only in this slice", cost=20)

NATIVE_BULK_INSERT = PlanSpec(
    name="NativeBulkInsertPlan", operations=(Operation.INSERT,), coalesces=True, overlaps=False,
    capabilities=("native_bulk_insert",), unmodeled=(),
    preconditions="the stricter proof: no generated value consumed, no order observed",
    runtime_limits=("max_write_batch_size",), results=("none", "unknown"),
    returns_ids_with=None, preserves_order=False,
    failure="the batch fails whole, no row named", transaction="one load per batch",
    compliance="ungoverned writes only in this slice", cost=10)

SET_UPDATE = PlanSpec(
    name="SetUpdatePlan", operations=(Operation.UPDATE, Operation.DELETE), coalesces=True,
    overlaps=False, capabilities=("set_update",), unmodeled=(),
    preconditions="a compiler proof that the iterative updates are one set operation",
    runtime_limits=(), results=("none", "unknown", "affected_count"), returns_ids_with=None,
    preserves_order=False, failure="the statement fails whole",
    transaction="one statement for every row", compliance="ungoverned writes only in this slice",
    cost=15, needs_set_rewrite=True)

ORDERED_BULK = PlanSpec(
    name="MongoOrderedBulkPlan", operations=(Operation.INSERT,), coalesces=True, overlaps=False,
    capabilities=("native_bulk_insert", "preserves_input_order"), unmodeled=(),
    preconditions="rows independent; one bulk request carrying the rows in order, inside the "
                  "program's transaction",
    runtime_limits=("max_write_batch_size",), results=("none", "unknown", "generated_id"),
    returns_ids_with="returns_ids_on_batch", preserves_order=True,
    failure="stops at the first failed row; the transaction takes the rest with it",
    transaction="needs an enclosing transaction",
    compliance="ungoverned writes only in this slice", cost=25)

UNORDERED_BULK = PlanSpec(
    name="MongoUnorderedBulkPlan", operations=(Operation.INSERT,), coalesces=True, overlaps=True,
    capabilities=("native_bulk_insert", "multi_statement_transaction"), unmodeled=(),
    preconditions="order and error order not observable: inside a transaction, so a failure "
                  "takes every row with it",
    runtime_limits=("max_write_batch_size",), results=("none", "unknown", "generated_id"),
    returns_ids_with="returns_ids_on_batch", preserves_order=False,
    failure="continues past a failed row", transaction="needs an enclosing transaction",
    compliance="ungoverned writes only in this slice", cost=20)

# The roadmap's eight, in its order. The existing path is first and is always legal.
PLAN_MENU = (SCALAR, PREPARED_SCALAR, PIPELINE, MULTI_INSERT, NATIVE_BULK_INSERT, SET_UPDATE,
             ORDERED_BULK, UNORDERED_BULK)


# ── seeded connector capabilities (ruled 0z22) ──────────────────────────────────────────
#
# WHAT THE CONNECTOR EMITS, never what the engine supports. A plan is only ever run by Mohio's own
# connector code, so an engine feature the connector never writes (COPY on Postgres, insertMany or
# a bulk write on Mongo) is NO here: seeding the engine's answer would mark legal a plan nothing can
# execute, which is a receipt written from intent. Keyed by the connector CLASS, so a connector
# somebody else writes for the same engine gets no seed and declares its own.
#
# Each entry is read from the code, and tests/test_battery_planguard.py holds every YES to an
# emitter the connector class declares (a `save_many` override counts as the multi-row emitter):
#   PostgresRuntime  multi_row_insert YES   save_many, one INSERT through execute_values
#                    native_bulk_insert NO  the engine has COPY; nothing here emits it
#   MySQLRuntime     multi_row_insert NO    save_many is not overridden; rows go one at a time
#                    native_bulk_insert NO  nothing here emits LOAD DATA
#   MongoRuntime     multi_row_insert NO    a program row is written with insert_one; the one
#                    native_bulk_insert NO  insert_many in the tree writes audit envelopes, and
#                    preserves_input_order NO  no bulk_write is emitted, ordered or unordered, so
#                                           there is no batch whose order could be kept
# A live probe later only narrows this: a probed NO wins over a seed, and a probed YES never
# makes a plan legal that the connector does not emit.
def seeded_connector_capabilities():
    """The seed table, built fresh on each call so no caller can change it for the next one."""
    return {
        "PostgresRuntime": {"multi_row_insert": YES, "native_bulk_insert": NO},
        "MySQLRuntime": {"multi_row_insert": NO, "native_bulk_insert": NO},
        "MongoRuntime": {"multi_row_insert": NO, "native_bulk_insert": NO, "preserves_input_order": NO},
    }

_ENGINE_OF_RUNTIME = {
    "PostgresRuntime": "postgres",
    "MySQLRuntime": "mysql",
    "MongoRuntime": "mongo",
    "DbRuntime": "sqlite",
    "OracleRuntime": "oracle",
}


def engine_of(runtime):
    """The engine a bound runtime speaks to, or None when nobody has said."""
    return _ENGINE_OF_RUNTIME.get(type(runtime).__name__)


@dataclass
class EngineCapabilities:
    """The one question a deploy-stage plan asks: can THIS CONNECTOR, on this deployment, run it.

    emits(name)     what the connector does: the class's own declared NO first (the capability
                    model's rule, a declared NO wins), else the seed, else the declared answer.
    answer(name)    emits(name), narrowed by a probe: a probed NO wins over everything, and a
                    probed YES is ignored, because an engine that can do a thing does not make the
                    connector write it.
    """
    engine_name: str = ""
    declared: Dict[str, str] = field(default_factory=dict)
    observed: Dict[str, str] = field(default_factory=dict)
    seeded: Dict[str, str] = field(default_factory=dict)

    def emits(self, name):
        declared = self.declared.get(name, UNKNOWN)
        if declared == NO:
            return NO
        seeded = self.seeded.get(name)
        if seeded in (YES, NO):
            return seeded
        return declared

    def answer(self, name):
        if self.observed.get(name, UNKNOWN) == NO:
            return NO
        return self.emits(name)

    def fingerprint(self):
        """Stale-plan detection: the deploy answer changes when any of these does."""
        payload = json.dumps({"engine": self.engine_name,
                              "answers": {c: self.answer(c) for c in CAPABILITIES}},
                             sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def capabilities_for(runtime, observed=None):
    """The deploy-stage answers for a bound runtime. Makes NO call to the database: the declared
    half is read off the class, the seed is data, and `observed` is only what a caller already
    probed."""
    eng = engine_of(runtime) or ""
    return EngineCapabilities(engine_name=eng, declared=declared_profile(runtime),
                              observed=dict(observed or {}),
                              seeded=seeded_connector_capabilities().get(
                                  type(runtime).__name__, {}))


# ── one write site, as the gate sees it ─────────────────────────────────────────────────

@dataclass
class SiteFacts:
    """What the gate reads about one write. Names and classes only: a value never enters."""
    intent: object
    policy: str = Policy.MIXED
    policy_why: str = ""
    tenant: str = Tenant.UNKNOWN
    tenant_why: str = ""


@dataclass
class SiteVerdict:
    """The legal plan set for one write, stage by stage, with every rejection's reason."""
    verb: str
    relation: Optional[str]
    line: int
    policy: str
    tenant: str
    key: Dict[str, object]
    compile_legal: Tuple[str, ...] = ()
    compile_rejected: Dict[str, Tuple[str, ...]] = field(default_factory=dict)
    deploy_legal: Optional[Tuple[str, ...]] = None
    deploy_rejected: Dict[str, Tuple[str, ...]] = field(default_factory=dict)
    chunking_legal: bool = False
    runtime_limits: Tuple[str, ...] = ()
    grants: Tuple[str, ...] = ()

    def describe(self):
        where = self.relation if self.relation is not None else "<unresolved>"
        parts = ["line %-5d %-18s %-14s policy=%-11s tenant=%-9s" % (
            self.line, self.verb, where, self.policy, self.tenant)]
        parts.append("    compile legal: " + ", ".join(self.compile_legal))
        for plan, why in self.compile_rejected.items():
            parts.append("      %-22s %s" % (plan, " ".join(why)))
        if self.deploy_legal is not None:
            parts.append("    deploy legal:  " + ", ".join(self.deploy_legal))
            for plan, why in self.deploy_rejected.items():
                parts.append("      %-22s %s" % (plan, " ".join(why)))
        return "\n".join(parts)


# ── the eight never-coalesce rules ──────────────────────────────────────────────────────
#
# Each takes the facts about one write and one candidate plan and returns the reasons that plan
# may not carry this write (empty when the rule does not object). Each is its own function so a
# mutation can break exactly one and the battery can show which test notices.

def _touches_execution(plan):
    """A plan the rules guard: one that combines rows or overlaps them. The existing path and a
    row-by-row prepared repeat change neither, so the coalescing rules have nothing to say."""
    return plan.coalesces or plan.overlaps


def rule_cross_policy(site, plan):
    """CROSS_POLICY, reading the compliance policy class. Rows that can fall on both sides of the
    runtime's regulated flip must never share a batch."""
    if not _touches_execution(plan):
        return ()
    if site.policy == Policy.MIXED:
        return (Reason.CROSS_POLICY,)
    return ()


def rule_cross_tenant(site, plan):
    """CROSS_TENANT, reading the tenant dimension. Never coalesce across a tenant boundary."""
    if not _touches_execution(plan):
        return ()
    if site.tenant != Tenant.EXECUTION:
        return (Reason.CROSS_TENANT,)
    return ()


def rule_cross_transaction(site, plan):
    """CROSS_TRANSACTION, reading the transaction scope. Only inside the program's own
    `transaction` block may rows share a batch or overlap.

    Outside one, every write commits itself, so a loop's rows are separate transactions: a batch of
    them spans a boundary per row, and a failure leaves a different set of rows behind than the
    row-by-row loop does. That holds for a plan that overlaps rows too, since a row sent before the
    last reply can land after a failure the loop would have stopped at. And it holds for the rows
    of one `save all`, because outside a transaction that verb is one commit on one backend and a
    commit per row on another today, so nothing at compile time can call it one commit."""
    if not _touches_execution(plan):
        return ()
    if site.intent.transaction != TransactionScope.ENCLOSING_BLOCK:
        return (Reason.CROSS_TRANSACTION,)
    return ()


def rule_dependency(site, plan):
    """The six dependency questions, reading dependencies.verdict. INDEPENDENT is necessary for
    any plan that combines or overlaps rows, never sufficient.

    The rows of one `save all` are a collection the program built before the write ran, so no row
    can see another's write: independent by construction, granted on that explicit condition."""
    if not _touches_execution(plan):
        return ()
    intent = site.intent
    if intent.row_source == RowSource.COLLECTION and not getattr(intent, "in_loop", False):
        return ()
    dep = intent.dependencies
    if dep.verdict == "independent":
        return ()
    named = tuple(reason for q, reason in _DEPENDENCY_REASONS
                  if getattr(dep, q, "unknown") == "dependent")
    return named or (Reason.DEPENDENCY_UNPROVEN,)


def rule_observable_semantics(site, plan):
    """What the program can observe: the result it reads, the order it relies on, and which row a
    failure names. A plan that cannot preserve one of them is not equivalent, however fast."""
    if not _touches_execution(plan):
        return ()
    intent = site.intent
    out = []
    if intent.failure in (FailureContract.PER_ROW_OBSERVABLE, FailureContract.UNKNOWN):
        out.append(Reason.PER_ROW_FAILURE_OBSERVABLE)
    if intent.ordering in (OrderingContract.EXECUTION_ORDER_OBSERVABLE, OrderingContract.UNKNOWN):
        out.append(Reason.ORDER_REQUIRED)
    elif intent.ordering == OrderingContract.INPUT_ORDER_OBSERVABLE and not plan.preserves_order:
        out.append(Reason.ORDER_REQUIRED)
    if intent.result_bound_to and plan.coalesces and plan.returns_ids_with is None:
        out.append(Reason.GENERATED_VALUE_CONSUMED)
    return tuple(out)


def rule_unconfirmed_capability(site, plan, caps):
    """The deploy-stage rule, reading the capability profile. UNKNOWN forbids; a probed NO wins
    over any seed. A requirement no capability name models is never assumed met."""
    if caps is None:
        return ()
    out = []
    for need in required_capabilities(site.intent, plan):
        answer = caps.answer(need)
        if answer == NO:
            out.append(Reason.BACKEND_CAPABILITY_MISSING + ":" + need)
        elif answer != YES:
            out.append(Reason.CAPABILITY_UNCONFIRMED + ":" + need)
    for need in plan.unmodeled:
        out.append(Reason.CAPABILITY_UNMODELED + ":" + need.replace(" ", "_"))
    return tuple(out)


def rule_not_normalized(site, plan):
    """UNKNOWN_SEMANTICS_FALLBACK, reading normalized / operation / target. A flow hop and raw sql
    keep their existing path: an IR that guesses reads as knowledge."""
    if plan is SCALAR:
        return ()
    intent = site.intent
    if (not intent.normalized or intent.operation == Operation.OPAQUE
            or not intent.target.resolved):
        return (Reason.UNKNOWN_SEMANTICS_FALLBACK,)
    return ()


def rule_unregulated_no_audit(site, plan):
    """THE INVERSE RULE: an unregulated write must not inherit audit-path overhead because
    regulated writes exist elsewhere. It is the boundary of the free atomicity guarantee, so the
    two are one rule: a GOVERNED write (regulated) keeps its existing path, where data and evidence
    commit as one unit, and only an write PROVEN unregulated may be offered anything else. Whether
    a write is governed is the policy class, which `_proven_unregulated` grants only on explicit
    positive conditions."""
    if plan is SCALAR:
        return ()
    if site.policy == Policy.REGULATED:
        return (Reason.AUDIT_ATOMICITY_REQUIRED,)
    return ()


@dataclass(frozen=True)
class Rule:
    name: str
    reads: str
    reasons: Tuple[str, ...]
    check: object
    stage: str = "compile"


NEVER_COALESCE = (
    Rule("cross_policy", "compliance policy class (IR compliance + whole-program writes)",
         (Reason.CROSS_POLICY,), rule_cross_policy),
    Rule("cross_tenant", "tenant dimension (tenant fields written or matched; serves:)",
         (Reason.CROSS_TENANT,), rule_cross_tenant),
    Rule("cross_transaction", "IR transaction scope",
         (Reason.CROSS_TRANSACTION,), rule_cross_transaction),
    Rule("dependency", "effects: dependencies.verdict and the six questions",
         tuple(r for _q, r in _DEPENDENCY_REASONS) + (Reason.DEPENDENCY_UNPROVEN,),
         rule_dependency),
    Rule("observable_semantics", "IR result_bound_to / ordering / failure",
         (Reason.GENERATED_VALUE_CONSUMED, Reason.ORDER_REQUIRED,
          Reason.PER_ROW_FAILURE_OBSERVABLE), rule_observable_semantics),
    Rule("unconfirmed_capability", "capability profile (observed, seeded, declared)",
         (Reason.BACKEND_CAPABILITY_MISSING, Reason.CAPABILITY_UNCONFIRMED,
          Reason.CAPABILITY_UNMODELED), rule_unconfirmed_capability, stage="deploy"),
    Rule("not_normalized", "IR normalized / operation / target.resolved",
         (Reason.UNKNOWN_SEMANTICS_FALLBACK,), rule_not_normalized),
    Rule("unregulated_no_audit", "compliance policy class (the governed boundary)",
         (Reason.AUDIT_ATOMICITY_REQUIRED,), rule_unregulated_no_audit),
)


# ── shape and capability requirements per write ─────────────────────────────────────────

def _shape_reasons(intent, plan):
    """Can this plan represent this write at all? Not a safety rule: a plan simply has no form
    for a write it was never meant to carry."""
    if plan is SCALAR:
        return ()
    if intent.operation not in plan.operations:
        return (Reason.PATTERN_NOT_REPRESENTABLE,)
    repeats = bool(getattr(intent, "in_loop", False)) or intent.row_source == RowSource.COLLECTION
    if not repeats:
        return (Reason.SINGLE_ROW_WRITE,)
    if plan.coalesces and not plan.needs_set_rewrite and intent.row_source not in (
            RowSource.SINGLE_LITERAL, RowSource.COLLECTION):
        return (Reason.PATTERN_NOT_REPRESENTABLE,)
    if plan.needs_set_rewrite:
        # NO SET-REWRITE PROOF EXISTS in this compiler, so this plan is in the menu and is never
        # legal until one is built. Stated, rather than left out, so the menu is the roadmap's.
        return (Reason.SET_REWRITE_UNPROVEN,)
    return ()


def required_capabilities(intent, plan):
    """What THIS write needs from the datasource to use THIS plan: the plan's own needs plus the
    ones the write's contracts add."""
    needs = list(plan.capabilities)
    if intent.result_bound_to and plan.returns_ids_with:
        needs.append(plan.returns_ids_with)
    if (intent.ordering == OrderingContract.INPUT_ORDER_OBSERVABLE and plan.coalesces
            and plan.preserves_order and "preserves_input_order" not in needs):
        needs.append("preserves_input_order")
    if (plan.coalesces and intent.transaction == TransactionScope.ENCLOSING_BLOCK
            and "multi_statement_transaction" not in needs):
        # the batch commits inside the program's transaction, so that transaction must be real
        needs.append("multi_statement_transaction")
    return tuple(needs)


# ── classification over the whole program ───────────────────────────────────────────────

# The .cm verbs, any one of which puts a program inside the compliance guarantee (Ron 2026-09-24).
# The interpreter's own list is `MohioInterpreter._CM_MARKER_NODES`; the battery asserts the two agree.
CM_MARKER_NODES = ("CmPurgeBlock", "CmRetainStmt", "CmReportStmt", "CmExpireStmt", "CmLockStmt",
                   "CmNotifyStmt")


def _touched_names(intent):
    return {str(n) for n in tuple(intent.field_names) + tuple(intent.predicate_fields)}


def _proven_unregulated(intent, tagged_for, governed_program, tagged_relations):
    """THE ONLY WAY A WRITE IS CALLED UNREGULATED: every condition below holds, each one positive.

      - no sector and no .cm marker anywhere in the program;
      - the write's field names are statically complete (not a `save all` of runtime records,
        whose keys are not known until the rows arrive), unless nothing at all is tagged for
        its relation;
      - it writes and matches no tagged field;
      - no other write in the program sends a tagged field to the same relation, so the
        runtime's per-process tagged-table registry can never turn it regulated mid-run.
    """
    if governed_program:
        return False
    # A WRITE NOBODY COULD READ cannot be shown to touch nothing tagged: raw sql can write any table.
    if not intent.normalized or not intent.target.resolved:
        return False
    tagged = tagged_for(intent.target.relation)
    complete = intent.row_source != RowSource.COLLECTION
    if not complete and tagged:
        return False
    if _touched_names(intent) & tagged:
        return False
    if intent.target.relation in tagged_relations:
        return False
    return True


def classify_sites(intents, tagged_for, governed_program, multi_tenant, tenant_by_site=None):
    """Policy and tenant class for every write, over the whole program."""
    tagged_relations = set()
    for w in intents:
        if w.target.relation and _touched_names(w) & tagged_for(w.target.relation):
            tagged_relations.add(w.target.relation)
    out = []
    for w in intents:
        f = SiteFacts(intent=w)
        if governed_program or (_touched_names(w) & tagged_for(w.target.relation)):
            f.policy = Policy.REGULATED
            f.policy_why = ("a sector or .cm marker is active" if governed_program
                            else "writes or matches a tagged field")
        elif _proven_unregulated(w, tagged_for, governed_program, tagged_relations):
            f.policy = Policy.UNREGULATED
            f.policy_why = "no tag, sector or marker reaches this write or its relation"
        else:
            f.policy = Policy.MIXED
            f.policy_why = ("the relation receives a tagged write elsewhere, or its fields are known "
                            "only when the rows arrive, so this write can turn regulated part way "
                            "through a run")
        per_row = (tenant_by_site or {}).get(id(w), False)
        if multi_tenant:
            f.tenant = Tenant.UNKNOWN
            f.tenant_why = "serves: multiple tenants, and no tenant identity exists to prove one"
        elif per_row:
            f.tenant = Tenant.PER_ROW
            f.tenant_why = "a tenant field is written or matched with a value that can vary"
        else:
            f.tenant = Tenant.EXECUTION
            f.tenant_why = "one execution's security context, and no tenant field varies"
        out.append(f)
    return out


def _tenant_varies(node):
    """Does this write node write or match a tenant field with something other than a literal?"""
    items = []
    for attr in ("fields", "body", "dedupe_fields"):
        items.extend(getattr(node, attr, None) or [])
    for attr in ("match", "condition"):
        value = getattr(node, attr, None)
        items.extend(value if isinstance(value, list) else ([value] if value else []))
    for item in items:
        name = getattr(item, "name", None) or getattr(item, "field", None)
        if name is None and isinstance(item, str):
            # a dedupe field names a column with no value of its own here; the value comes from
            # the write's field of the same name, which is checked on its own line
            continue
        if not name or str(name).split(".")[-1] not in TENANT_FIELDS:
            continue
        if type(getattr(item, "value", None)).__name__ != "Literal":
            return True
    return False


def equivalence_key(site):
    """The batch equivalence key, as far as the program can state it. Two rows may share a
    physical plan only when every field matches; within one write site the static fields match by
    construction, and the two that can vary per row (policy and tenant) are what the rules check.
    The deploy stage adds the capability fingerprint, and the runtime stage adds the encryption key
    version and the write concern (verdict_for, threaded from the interpreter); the schema fingerprint
    is the one runtime fact still outside the key. This compile slice reaches none of them."""
    w = site.intent
    return {
        "datasource": w.target.datasource,
        "relation": w.target.relation,
        "transaction": w.transaction,
        "tenant": site.tenant,
        "policy": site.policy,
        "tagged_fields": list(w.compliance.tagged_fields),
        "durability": w.compliance.durability,
        "ordering": w.ordering,
        "failure": w.failure,
        "operation": w.operation,
    }


# ── the three stages ────────────────────────────────────────────────────────────────────

def compile_stage(site):
    """Compile time: which plans the program's semantics allow. Engine-independent."""
    legal, rejected = [], {}
    for plan in PLAN_MENU:
        # A WRITE THE IR COULD NOT NORMALIZE IS ANSWERED BY THAT FACT FIRST. Asking whether a plan
        # has a form for an operation nobody could read would report a shape problem where the
        # real answer is that the write's meaning is unknown.
        reasons = list(rule_not_normalized(site, plan))
        if not reasons:
            reasons = list(_shape_reasons(site.intent, plan))
        if not reasons:
            for rule in NEVER_COALESCE:
                if rule.stage != "compile":
                    continue
                for r in rule.check(site, plan):
                    if r not in reasons:
                        reasons.append(r)
        if reasons:
            rejected[plan.name] = tuple(reasons)
        else:
            legal.append(plan.name)
    return tuple(legal), rejected


def deploy_stage(site, compile_legal, caps):
    """Deploy (source-binding) time: the compile set intersected with what the bound connector
    emits. It reads ONLY the compile survivors, so it cannot broaden: a plan the compile stage
    refused never reaches a capability question. Returns (legal, rejected)."""
    legal, rejected = [], {}
    by_name = {p.name: p for p in PLAN_MENU}
    for name in compile_legal:
        plan = by_name[name]
        reasons = []
        for rule in NEVER_COALESCE:
            if rule.stage == "deploy":
                reasons.extend(rule.check(site, plan, caps))
        if reasons:
            rejected[name] = tuple(reasons)
            continue
        legal.append(name)
    for name in (p.name for p in PLAN_MENU):
        if name not in compile_legal and name not in rejected:
            rejected[name] = (Reason.NARROWED_AT_COMPILE,)
    return tuple(legal), rejected


def _grants(site):
    out = []
    if site.policy == Policy.UNREGULATED:
        out.append("UNREGULATED_NO_AUDIT_PATH: " + site.policy_why)
    if site.intent.row_source == RowSource.COLLECTION and not getattr(site.intent, "in_loop", False):
        out.append("COLLECTION_ROWS_INDEPENDENT: the rows were built before the write ran")
    return tuple(out)


def _limits_for(legal):
    by_name = {p.name: p for p in PLAN_MENU}
    out = []
    for name in legal:
        for lim in by_name[name].runtime_limits:
            if lim not in out:
                out.append(lim)
    return tuple(out)


def verdict_for(site, caps=None, key_version=None, write_concern=None):
    """The full verdict for one write."""
    w = site.intent
    legal, rejected = compile_stage(site)
    v = SiteVerdict(verb=w.verb, relation=w.target.relation, line=w.line, policy=site.policy,
                    tenant=site.tenant, key=equivalence_key(site), compile_legal=legal,
                    compile_rejected=rejected, grants=_grants(site),
                    runtime_limits=_limits_for(legal),
                    # CHUNKING IS A PLAN DIMENSION, legal only where chunk-level transaction
                    # semantics are: inside the program's own transaction. One `save all` outside
                    # one is one write and one commit, so splitting it would split its atomicity.
                    chunking_legal=(w.transaction == TransactionScope.ENCLOSING_BLOCK))
    if caps is not None:
        v.deploy_legal, v.deploy_rejected = deploy_stage(site, legal, caps)
        v.key = dict(v.key, capability_fingerprint=caps.fingerprint())
    # RUNTIME FACTS THREADED INTO THE KEY (the runtime twin of the compile-slice key). Two writes that differ in the
    # encryption KEY VERSION (the key a versioned ciphertext is sealed under) or the WRITE CONCERN (the
    # durability the runtime commits with) must never share a batch, or the batch would seal or commit one
    # row the way the other needed. The compile slice cannot reach either (see equivalence_key); the runtime
    # stage adds them here, the same way the deploy stage adds the capability fingerprint. They are present
    # even when constant for a run (key_version '' with no key, write_concern 'default' when ungoverned): a
    # constant is still an identity dimension the key must name, or a later batching slice coalesces across
    # it unseen -- the exact hole an incomplete key leaves.
    if key_version is not None:
        v.key = dict(v.key, encryption_key_version=key_version)
    if write_concern is not None:
        v.key = dict(v.key, write_concern=write_concern)
    return v


# ── the whole program ───────────────────────────────────────────────────────────────────

@dataclass
class PlanSet:
    """Every write's verdict. `mode` records whether the planner ran; when it is off, `sites` is
    empty and `forced_existing_path` says why, so an override is never silent."""
    mode: str = "on"
    sites: Tuple[SiteVerdict, ...] = ()
    forced_existing_path: str = ""
    engine: str = ""

    def describe(self):
        if self.mode == "off":
            return "write planner: off (%s)" % self.forced_existing_path
        return "\n".join(s.describe() for s in self.sites)


    def site_at(self, line):
        """The verdict for the write on `line` (a SourceLine, so a journey's line N is not the page's
        line N), or None when the planner computed none for it."""
        for s in self.sites:
            if s.line == line:
                return s
        return None


# ── runtime selection ───────────────────────────────────────────────────────────────────

# The plans this build can RUN. A legal plan with no executor is never selected: legality says a
# plan may carry the write, the executor is what makes it carry it.
EXECUTORS = ("ScalarPlan", "MultiInsertPlan")
_BY_NAME = {p.name: p for p in PLAN_MENU}


def select_plan(site, rows, executable=EXECUTORS):
    """(plan name, why) for one write site about to carry `rows` rows, chosen at run time.

    THE BRIEF'S STEPS 7 TO 9. Rank the plans compile and deploy ALREADY proved legal, deterministically
    (the cost hint, then the menu's order), select one, and say why. Correctness never depends on the
    ranking: every candidate is legal, and the existing path is always among them. One row has nothing
    to batch. "Runtime must NOT broaden the legal plan space": a choice outside the deploy-legal set is a
    fault in this module, so it raises rather than run a plan nobody proved."""
    legal = tuple(site.deploy_legal or ())
    if not legal or legal[0] != SCALAR.name:
        raise ValueError("write planner: the site on line %s has no deploy-legal set that starts with the "
                         "existing path, so nothing can be selected for it" % (site.line,))
    if rows < 2:
        return SCALAR.name, "one row, nothing to batch: the existing path"
    runnable = [n for n in legal if n in executable and n in _BY_NAME]
    best = min(runnable, key=lambda n: (_BY_NAME[n].cost, PLAN_MENU.index(_BY_NAME[n])))
    if best not in legal:
        raise ValueError("write planner: %s was selected for line %s but is not in its legal set %s; the "
                         "runtime never widens what compile and deploy proved" % (best, site.line, legal))
    if best == SCALAR.name:
        return SCALAR.name, "no legal plan this build can run beats the existing path"
    return best, ("%s for %d rows: the cheapest legal plan this build can run (cost %d against the "
                  "existing path's %d)" % (best, rows, _BY_NAME[best].cost, SCALAR.cost))


def plan_program(program, classifier=None, runtime=None, runtime_classification=None,
                 governed=None, observed=None, key_version=None, write_concern=None):
    """The legal plan set for every write in a program.

    `program`                 the program after includes and the journey are applied
    `classifier`              the static field classification; built from the program if absent
    `runtime`                 a bound runtime, for the deploy stage (no database call is made)
    `runtime_classification`  the runtime's own classification at bind time, which can carry
                              protections from the database's field register; read alongside the
                              static one, so binding can only add a tag, never remove one
    `governed`                True when the runtime already knows a sector or .cm marker is active
    `key_version`             the running encryption key's id (DB-free, from the interpreter), threaded
                              into each write's equivalence key; None leaves it out
    `write_concern`           the runtime's commit durability ('durable' under governance, else
                              'default'), threaded into each write's equivalence key; None leaves it out
    """
    mode = planner_mode()
    if mode == "off":
        _chosen = (os.environ.get(PLANNER_ENV) or "").strip() != ""
        return PlanSet(mode="off", forced_existing_path=(
            ("%s=off: the planner is disabled and every write keeps its existing path" % PLANNER_ENV)
            if _chosen else
            ("the planner is off by default and every write keeps its existing path; %s=on turns "
             "it on" % PLANNER_ENV)), engine=engine_of(runtime) or "")

    from mohio_write_effects import analyze_program
    from mohio_write_intent import scan_program

    # ONE WALK for every whole-program fact (classification, sector, markers, tenancy): five
    # separate walks were most of the cost on a large program.
    facts_of_program = scan_program(program)
    if classifier is None:
        classifier = facts_of_program["classifier"]

    def tagged_for(relation):
        names = set(classifier.fields_with("encrypted", relation) if relation
                    else classifier.fields_with("encrypted"))
        if runtime_classification is not None:
            try:
                names |= set(runtime_classification.fields_with("encrypted", relation)
                             if relation else runtime_classification.fields_with("encrypted"))
            except TypeError:
                names |= set(runtime_classification.fields_with("encrypted"))
        return {str(n) for n in names}

    tenant_rows = {}

    def visit(node, intent):
        tenant_rows[id(intent)] = _tenant_varies(node)

    intents = analyze_program(program, classifier, visit=visit,
                              sector=facts_of_program["sector"])
    governed_program = (bool(governed) or facts_of_program["sector"]
                        or bool(facts_of_program["kinds"] & set(CM_MARKER_NODES)))
    facts = classify_sites(intents, tagged_for, governed_program,
                           facts_of_program["serves_multiple_tenants"], tenant_rows)
    caps = capabilities_for(runtime, observed) if runtime is not None else None
    return PlanSet(mode="on",
                   sites=tuple(verdict_for(f, caps, key_version, write_concern) for f in facts),
                   engine=(caps.engine_name if caps is not None else ""))
