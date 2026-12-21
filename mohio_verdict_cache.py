# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""The serve-startup verdict cache (Lever 2 Part B, design 2026-11-01).

WHAT IT KEEPS. Starting `mio serve` re-runs the whole verdict for every page: compile-time validation, the
AST build, the include and journey assembly, and every whole-program scanner. With the parse already
cached that verdict is nearly all of a warm start. This keeps a CLEAN verdict (no errors) beside the page,
as `<page>.mho.verdict`, and the next start reuses it when nothing it was built from has changed.

WHAT IT IS KEYED ON, because a stale clean verdict is a program that would now be refused going live:
  - the compiler: every compiler module, the grammar, every file under mohio_data (the bundled langmap
    packs, the bundled sector profiles, the diagnostics registry) and the Python and Lark versions;
  - the transitive source set: every `.mho` under the application root, and the `journey.mho` (or its
    absence) in the page's folder and in every folder above it, up to the drive root;
  - every sector profile on the search path (the certified location included) and every langmap pack in
    the folder a page's `// language:` header is resolved against;
  - and, recorded while the verdict was built, every other file the compiler read (an include outside the
    application root, a file a `{{ include }}` names) and every environment variable it read, compared
    when the verdict is reused. A value read from the environment is kept only as a hash.

WHAT IS NEVER REUSED. Two scanners read the moment or the deployment rather than the source, so identical
source can change their answer: the webhook secret rotation check (it reads the rotation date and today's
date) and the certified-sector requirement (it reads MOHIO_REQUIRE_CERTIFIED_SECTORS). Both run again on
every start, cached verdict or not. Declarations always run again too: they open the database.

MOHIO_VERDICT_CACHE=off turns the cache off; nothing is read or written.
"""
import hashlib
import os
import pickle
import sys

CACHE_VERSION = "1-q"  # PROTOTYPE verdict_key_questions (was 1)
# The scanners whose answer depends on more than the source. Named here, beside the cache, and checked
# by name against the canonical scanner list, so a rename refuses rather than quietly caching one.
ALWAYS_RERUN = ("scan_webhook_secret_rotation", "scan_required_certified_sector")

# EVERY scanner is classified, and the DEFAULT IS INVERTED: an unclassified scanner FAILS THE BUILD
# (tests/test_battery_scanner_classification_gate.py), rather than being cached as if it were source-pure.
# This closes the hazard the serve-verdict bake creates: a NEW scanner that reads the moment, the
# environment, or the deployment would otherwise be reused silently from a baked verdict and serve a
# stale answer. So each scanner names which it is:
#   MOMENT  (== ALWAYS_RERUN): its answer can change with identical source -- it reads the clock, an
#           environment variable, or the deployment. It re-runs on every boot, baked verdict or not.
#   SOURCE-PURE: its answer is a pure function of the source set the verdict key already covers, so a
#           baked verdict may reuse it.
# Adding a scanner means adding its name to ONE of these. The gate refuses until it is classified, which
# is the point: the choice "does this read anything but the source?" is made deliberately, once, by the
# author who knows, not defaulted to "cacheable" by omission.
SOURCE_PURE_SCANS = frozenset({
    "scan_agent_tool_grants",
    "scan_ai_connect_valid",
    "scan_ai_create_unbuilt_clauses",
    "scan_ai_decide_declared_but_never_invoked",
    "scan_ai_decide_never_invoked",
    "scan_ai_explain_undeclared",
    "scan_ai_reads_upload",
    "scan_audit_destinations",
    "scan_audit_grade_requirement",
    "scan_audit_store_reachable",
    "scan_bare_now_uuid_as_value",
    "scan_bare_random_intrinsic",
    "scan_between_reversed_literals",
    "scan_block_opener_as_variable",
    "scan_calculate_unbuilt_functions",
    "scan_call_value_without_returns",
    "scan_check_with_no_branches",
    "scan_claim_result_unread",
    "scan_comparison_can_meet_empty",
    "scan_compliance_shape_no_marker",
    "scan_condition_words",
    "scan_connect_default_under_sector",
    "scan_connect_name_twice",
    "scan_connection_access_mode",
    "scan_connection_name_target_mismatch",
    "scan_connection_names_share_target",
    "scan_cookie_samesite_none_insecure",
    "scan_decorative_shape_modifiers",
    "scan_default_not_on_ungoverned_save",
    "scan_deferred_constructs",
    "scan_duplicate_routes",
    "scan_event_name_typos",
    "scan_executor_branch_deferrals",
    "scan_financial_multi_write_no_transaction",
    "scan_find_filter_runs_in_app",
    "scan_give_back_as_word",
    "scan_give_back_no_value",
    "scan_give_destination",
    "scan_grant_role_client_source",
    "scan_handler_reads_file_level_name",
    "scan_handler_reads_undeclared_request_field",
    "scan_held_value_restated",
    "scan_interpolation_never_set",
    "scan_join_key_protection_mismatch",
    "scan_join_match_must_connect",
    "scan_journey_without_timezone",
    "scan_list_type_word_declared",
    "scan_listener_with_no_handler",
    "scan_loose_unique_dynamic_target",
    "scan_match_to_empty_word",
    "scan_mioconnect_result_unchecked",
    "scan_miofile_dangerous_accept",
    "scan_miofile_zone_coverage",
    "scan_mixed_connector_chain",
    "scan_mongo_join_unbuilt",
    "scan_mongo_tagged_data",
    "scan_multi_database_reference",
    "scan_native_join_on_declared_list",
    "scan_not_built_services",
    "scan_not_found_refusal_in_failure",
    "scan_not_idempotent_line",
    "scan_old_agent_result_underscore_form",
    "scan_oracle_identifier_safety",
    "scan_orphan_it",
    "scan_orphan_vocabulary",
    "scan_other_kinds_known",
    "scan_otherwise_placement",
    "scan_outbound_call_in_transaction",
    "scan_outcome_lookups",
    "scan_page_class_outranked",
    "scan_paginate_without_page_size",
    "scan_password_field_without_format",
    "scan_plus_on_text",
    "scan_private_is_unlisted",
    "scan_protected_data_egress",
    "scan_protected_into_untagged_field",
    "scan_query_connection_name",
    "scan_raw_sql_on_document_store",
    "scan_raw_sql_writes_audit_relation",
    "scan_raw_sql_writes_classified_field",
    "scan_reference_rule",
    "scan_refuse_after_unwrapped_write",
    "scan_regulated_field_needs_type",
    "scan_release_never_held",
    "scan_release_now_lock_retired",
    "scan_render_include_bare",
    "scan_render_interpolation_unresolvable",
    "scan_reserved_namespace_names",
    "scan_retry_after_send",
    "scan_returning_call_without_capture",
    "scan_route_idempotency",
    "scan_route_path_param_form",
    "scan_same_path_two_classes_refused",
    "scan_same_path_two_classes_warning",
    "scan_save_from_record_undeclared",
    "scan_secret_egress",
    "scan_sector_idempotency_notice",
    "scan_sector_route_unauthenticated",
    "scan_sector_routes_not_idempotent",
    "scan_session_principal_writes",
    "scan_shape_field_assign",
    "scan_shape_may_not_loosen_sector",
    "scan_shape_name_collision",
    "scan_shape_name_start",
    "scan_shape_ref_field",
    "scan_shape_unique_governs_no_table",
    "scan_sign_in_outside_password_match",
    "scan_single_read_not_unique",
    "scan_state_op_requires_held",
    "scan_subjectless_when",
    "scan_success_on_possibly_empty_lookup",
    "scan_suppress_lines",
    "scan_table_as_value",
    "scan_table_name_collision",
    "scan_take_after_returns",
    "scan_task_param_undeclared_shape",
    "scan_text_long_query_misuse",
    "scan_text_long_unique",
    "scan_text_ordering",
    "scan_timespan_end_becomes_inclusive",
    "scan_token_blocks",
    "scan_transaction_onfailure_success",
    "scan_two_statements_one_line",
    "scan_typos",
    "scan_undeclared_connection",
    "scan_undeclared_connectors",
    "scan_undeclared_dotted_roots",
    "scan_undeclared_maps",
    "scan_undeclared_shapes",
    "scan_undeclared_tasks",
    "scan_undeclared_top_level_reads",
    "scan_unknown_db_driver",
    "scan_unknown_types",
    "scan_unreachable",
    "scan_unrecognized_field_classifier",
    "scan_unwired",
    "scan_update_empty_test_untyped",
    "scan_update_guard_forms",
    "scan_update_new_column",
    "scan_upload_accept_groups",
    "scan_upload_storage_durability",
    "scan_upload_zone_ambiguous",
    "scan_using_undeclared_chain",
    "scan_value_kinds_known",
    "scan_webhook_freshness_absent",
    "scan_webhook_unverified_error",
    "scan_webhook_unverified_warning",
    "scan_idempotent_authority_replay_warning",
    "scan_when_form_not_answered",
    "scan_when_is_as_field",
    "scan_write_field_outside_table_shape",
    "scan_write_verb_on_audit_relation",
})


def scanners_to_rerun(canonical=None):
    """The scanners a REUSED verdict must still run: the moment scanners, DERIVED as everything the
    classification does not mark source-pure. The derivation is the fail-safe half of the inverted
    default: an UNCLASSIFIED scanner is not in `SOURCE_PURE_SCANS`, so it lands here and re-runs rather
    than being served from a baked verdict -- a new moment-reading scanner cannot be cached stale by
    omission. The build gate (tests/test_battery_scanner_classification_gate.py) is the fail-loud half:
    it refuses an unclassified scanner so the classification stays complete.

    `canonical` defaults to the live scanner list; a test may pass its own to prove the fail-safe."""
    if canonical is None:
        from mohio_reachability import ERROR_SCANS, WARNING_SCANS
        canonical = [s.__name__ for s in (ERROR_SCANS + WARNING_SCANS)]
    canon = frozenset(canonical)
    rerun = canon - SOURCE_PURE_SCANS
    missing = frozenset(ALWAYS_RERUN) - rerun
    if missing:
        raise RuntimeError(
            "a known moment scanner is not in the re-run set: " + ", ".join(sorted(missing)) +
            ". ALWAYS_RERUN names it as reading the moment, but it is also in SOURCE_PURE_SCANS or is "
            "not a canonical scanner. Remove it from SOURCE_PURE_SCANS, or drop it from ALWAYS_RERUN.")
    return rerun

_HERE = os.path.dirname(os.path.abspath(__file__))
_DATA = os.path.join(_HERE, "mohio_data")
_SKIP_DIRS = {"node_modules", "__pycache__"}

# ── recording what a verdict read ───────────────────────────────────────────────────────────────

_recording = None
_hook_installed = False


def _derived_or_compiler(path):
    """True for a file whose content is already in the key by another route: a compiler module or a
    file under mohio_data (both fingerprinted), the interpreter's own library (the Python and Lark
    versions are in the key), and the parse caches, which are derived from sources that are."""
    p = os.path.normcase(os.path.abspath(path))
    if p.endswith((".cache", ".pkl", ".pyc", ".mho.verdict")):
        return True
    here = os.path.normcase(_HERE)
    if os.path.dirname(p) == here and p.endswith(".py"):
        return True
    if p.startswith(os.path.normcase(_DATA) + os.sep):
        return True
    for prefix in {sys.prefix, sys.base_prefix, sys.exec_prefix}:
        if prefix and p.startswith(os.path.normcase(os.path.abspath(prefix)) + os.sep):
            return True
    return False


def _audit(event, args):
    rec = _recording
    if rec is None:
        return
    if event == "open":
        path, mode, flags = (tuple(args) + (None, None, None))[:3]
        if isinstance(path, int) or path is None:
            return
        if mode is not None:
            if any(c in str(mode) for c in "wax+"):
                return
        elif isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR):
            return
        try:
            path = os.path.abspath(os.fsdecode(path))
        except (TypeError, ValueError):  # SILENT-OK: not a filesystem path; nothing was read from disk
            return
        if not _derived_or_compiler(path):
            rec["files"].add(path)


# PROTOTYPE (parser_proto/verdict_key_facts.patch). A FACT is an answer a verdict was built on that
# was worked out from many files (today: the journey spine, every word in the pages under a journey).
# The verdict keeps the answer's digest, not the files it was read from, so editing a page changes
# another page's verdict only when it changes the answer (the same rule mohio_check_cache applies).
FACT_FNS = {}          # kind -> function(args) -> the answer now (registered by mio)
_FACT_NOW = {}


def note_fact(kind, args, value):
    rec = _recording
    if rec is not None and "facts" in rec:
        rec["facts"][(kind, args)] = _fact_digest(value)


def _fact_digest(value):
    return hashlib.sha256("\n".join(sorted(map(str, value))).encode()).hexdigest()


def _fact_now(kind, args):
    k = (kind, args)
    if k not in _FACT_NOW:
        fn = FACT_FNS.get(kind)
        _FACT_NOW[k] = None if fn is None else _fact_digest(fn(args))
    return _FACT_NOW[k]


class suspended:
    """Reads made inside are not recorded as files (their answer is recorded as a fact instead)."""
    def __enter__(self):
        global _recording
        self._kept, _recording = _recording, None
        return self

    def __exit__(self, *exc):
        global _recording
        _recording = self._kept
        return False



# PROTOTYPE (parser_proto/verdict_key_questions.patch). The finer form of a fact: the verdict keeps the
# yes-or-no QUESTIONS it asked of a set worked out from many pages (is this name used under the
# journey?), with their answers, the way mohio_check_cache keys `mio check`. A page edit that adds a
# word nobody asks about leaves every answer the same, so no other verdict is rebuilt.
NONEMPTY = "\x00nonempty"


class VerdictSet(frozenset):
    """A frozenset that notes each membership question asked of it into the open serve recording."""

    def __new__(cls, items, label):
        self = super().__new__(cls, items)
        self._label = label
        return self

    def _q(self, item, answer):
        rec = _recording
        if rec is not None and "queries" in rec:
            rec["queries"].setdefault(self._label, {}).setdefault(item, answer)

    def __contains__(self, item):
        answer = frozenset.__contains__(self, item)
        self._q(item, answer)
        return answer

    def __bool__(self):
        answer = frozenset.__len__(self) > 0
        self._q(NONEMPTY, answer)
        return answer

    def _whole(self):
        rec = _recording
        if rec is not None and "wholes" in rec:
            rec["wholes"][self._label] = _fact_digest(frozenset.__iter__(self))

    def __iter__(self):
        self._whole()
        return frozenset.__iter__(self)

    def __len__(self):
        self._whole()
        return frozenset.__len__(self)

    def __reduce__(self):
        return (frozenset, (list(frozenset.__iter__(self)),))


for _op in ("__and__", "__or__", "__sub__", "__xor__", "__rand__", "__ror__", "__rsub__", "__rxor__",
            "union", "intersection", "difference", "symmetric_difference", "issubset", "issuperset",
            "isdisjoint", "__eq__", "__ne__", "__le__", "__lt__", "__ge__", "__gt__", "copy"):
    def _make(name):
        base = getattr(frozenset, name)

        def method(self, *a, **k):
            self._whole()
            return base(frozenset(frozenset.__iter__(self)), *a, **k)
        method.__name__ = name
        return method
    setattr(VerdictSet, _op, _make(_op))
VerdictSet.__hash__ = frozenset.__hash__


def verdict_set(items, kind, args):
    """`items` as a VerdictSet while a serve verdict is being recorded, else unchanged."""
    if _recording is None or "queries" not in _recording or type(items).__name__ == "RecordedSet":
        return items
    return VerdictSet(items, (kind, args))


_SET_NOW = {}


def _set_now(label):
    if label not in _SET_NOW:
        fn = FACT_FNS.get(label[0])
        _SET_NOW[label] = None if fn is None else frozenset(fn(label[1]))
    return _SET_NOW[label]


def _questions_hold(entry):
    for label, asked in (entry.get("queries") or {}).items():
        now = _set_now(label)
        if now is None:
            return f"the {label[0]} could not be worked out again"
        for item, answer in asked.items():
            got = (len(now) > 0) if item == NONEMPTY else (item in now)
            if got != answer:
                return (f"`{item}` is now {'used' if got else 'no longer used'} in the pages under a journey"
                        if item != NONEMPTY else f"the {label[0]} changed")
    for label, digest in (entry.get("wholes") or {}).items():
        now = _set_now(label)
        if now is None or _fact_digest(now) != digest:
            return f"the {label[0]} (read whole) changed"
    return None


class _RecordingEnviron(type(os.environ)):
    """os.environ itself, sharing its storage, that notes the name of every variable read."""

    def __init__(self, real, seen):
        super().__init__(real._data, real.encodekey, real.decodekey, real.encodevalue, real.decodevalue)
        self._seen = seen

    def __getitem__(self, key):
        self._seen.add(key)
        return super().__getitem__(key)


class Recording:
    """While open, every file the compiler reads and every environment variable it asks for is noted."""

    def __init__(self):
        self.files = set()
        self.env = set()
        self.facts = {}
        self.queries = {}
        self.wholes = {}
        self._real_env = None

    def __enter__(self):
        global _recording, _hook_installed
        if not _hook_installed:
            sys.addaudithook(_audit)
            _hook_installed = True
        _recording = {"files": self.files, "facts": self.facts, "queries": self.queries, "wholes": self.wholes}
        self._real_env = os.environ
        os.environ = _RecordingEnviron(self._real_env, self.env)
        return self

    def __exit__(self, *exc):
        global _recording
        _recording = None
        os.environ = self._real_env
        return False


# ── the key ─────────────────────────────────────────────────────────────────────────────────────

def _sha(path):
    """The SHA-256 of a file's bytes, or the word for its state when there are no bytes to hash. Absence
    is a state the key records, not a failure: a file that appears where none was changes the key."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except FileNotFoundError:  # SILENT-OK: absence is recorded as its own state, and a file appearing changes it
        return "absent"
    except IsADirectoryError:
        return "dir"
    except PermissionError:
        return "unreadable"


# Each digest is taken once per process. A start's lookup takes them before the build, so the key a
# kept verdict carries is the state the build began from, and a directory of many pages walks its tree
# once rather than once per page.
_DIGESTS = {}


def _tree_digest(root, want, recursive=True, kind=""):
    """One digest over every file under `root` (only its own folder when not `recursive`) that
    `want(name)` accepts, by relative path and content. `kind` names `want` for the per-process memo."""
    memo_key = (os.path.normcase(os.path.abspath(root)), recursive, kind)
    if kind and memo_key in _DIGESTS:
        return _DIGESTS[memo_key]
    digest = _tree_digest_walk(root, want, recursive)
    if kind:
        _DIGESTS[memo_key] = digest
    return digest


def _tree_digest_walk(root, want, recursive):
    h = hashlib.sha256()
    if not os.path.isdir(root):
        h.update(b"absent")
        return h.hexdigest()
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in _SKIP_DIRS) if recursive else []
        for f in sorted(files):
            if want(f):
                p = os.path.join(d, f)
                h.update(os.path.relpath(p, root).replace(os.sep, "/").encode() + b"\0")
                h.update(_sha(p).encode() + b"\n")
    return h.hexdigest()


def _tree_names_digest(root, recursive=True):
    memo_key = ("names", os.path.normcase(os.path.abspath(root)), recursive)
    if memo_key in _DIGESTS:
        return _DIGESTS[memo_key]
    h = hashlib.sha256()
    if os.path.isdir(root):
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
            if not recursive:
                dirnames[:] = []
            for f in sorted(filenames):
                if f.endswith(".mho"):
                    h.update(os.path.relpath(os.path.join(dirpath, f), root).encode() + b"\n")
    _DIGESTS[memo_key] = h.hexdigest()
    return _DIGESTS[memo_key]


def _compiler_digest():
    if "compiler" in _DIGESTS:
        return _DIGESTS["compiler"]
    _DIGESTS["compiler"] = _compiler_digest_build()
    return _DIGESTS["compiler"]


def _compiler_digest_build():
    import lark
    h = hashlib.sha256()
    h.update(f"verdict-v{CACHE_VERSION}|py{sys.version_info[0]}.{sys.version_info[1]}|lark{lark.__version__}|".encode())
    for f in sorted(os.listdir(_HERE)):
        if f.endswith((".py", ".lark")):
            h.update(f.encode() + b"\0" + _sha(os.path.join(_HERE, f)).encode())
    h.update(_tree_digest(_DATA, lambda f: not f.startswith(".") and not f.endswith((".pkl", ".tmp"))).encode())
    return h.hexdigest()


def _ancestor_journeys(page_dir, root=None):
    """The journey.mho (or its absence) in the page's folder and every folder above it.
    PORTABLE KEYS: inside the application's root a journey is named from the root, present or absent;
    above the root only a journey that is there is in the key (by its full path and content), since an
    absent one above the root changes nothing and its path differs on every machine."""
    import mohio_portable as _mp
    h = hashlib.sha256()
    cur = os.path.abspath(page_dir)
    top = os.path.abspath(root) if root else None
    while True:
        p = os.path.join(cur, "journey.mho")
        inside = top is not None and (cur == top or cur.startswith(top + os.sep))
        if inside:
            h.update(_mp.portable(p, top).encode() + b"\0" + _sha(p).encode() + b"\n")
        elif top is None or os.path.exists(p):
            h.update(p.encode() + b"\0" + _sha(p).encode() + b"\n")
        parent = os.path.dirname(cur)
        if parent == cur:
            return h.hexdigest()
        cur = parent


def _sector_profiles(root=None):
    """Every sector profile on the search path, in search order, the certified location included.
    PORTABLE KEYS: a search folder inside the application or the compiler is named from there."""
    import mohio_sector_loader as sl
    import mohio_portable as _mp
    h = hashlib.sha256()
    for sp in sl._default_search_paths():
        h.update(_mp.portable(os.path.abspath(sp), root).encode() + b"\0")
        h.update(_tree_digest(sp, lambda f: f.startswith("sector-")).encode() + b"\n")
    return h.hexdigest()


def _langmap_packs(page_dir):
    """The packs in the folder a page's `// language:` header is resolved against (bundled packs are
    under mohio_data, in the compiler digest)."""
    return _tree_digest(os.path.join(page_dir, "..", "maps"), lambda f: f.endswith(".langmap"))


def key_parts(page_path, app_root):
    """Each part of the key by name, so a rebuilt verdict can say which part changed."""
    page_path = os.path.abspath(page_path)
    page_dir = os.path.dirname(page_path)
    # A served directory is the application, and its whole tree is in the key. A single file is keyed on
    # its own folder only: it may sit in a folder holding anything at all (a temporary directory, a home
    # folder), and walking all of that on every start cost more than the verdict it saves. What a single
    # file reads beyond its folder is recorded as it is read, and the journeys above it are in the key.
    root = os.path.abspath(app_root) if app_root else page_dir
    import mohio_portable as _mp
    # PORTABLE KEYS: the page and the folder it is served from are said from the application's root, so
    # the same application in another folder has the same key here.
    return {
        "the compiler": _compiler_digest(),
        "the page and its application root": hashlib.sha256(
            f"{_mp.relative_place(page_path, root)}|{bool(app_root)}|{_mp.relative_place(os.getcwd(), root)}".encode()).hexdigest(),
        "a journey.mho in a folder above the page": _ancestor_journeys(page_dir, root),
        # PROTOTYPE (parser_proto/verdict_key_names.patch): the NAMES of the application's .mho files,
        # not their contents. A file appearing or going away still rebuilds every verdict (the compiler
        # may only look for it); a file's content is in a verdict's key only if the verdict read it
        # (recorded in "files"), so editing one page no longer rebuilds the other pages.
        "a .mho file in the application": _tree_names_digest(root, recursive=bool(app_root)),
        "a sector profile": _sector_profiles(root),
        "a langmap pack": _langmap_packs(page_dir),
    }


# ── keeping and reusing a verdict ───────────────────────────────────────────────────────────────

def enabled():
    return os.environ.get("MOHIO_VERDICT_CACHE", "").strip().lower() not in ("off", "0", "false", "no")


def _path_for(page_path):
    return os.path.splitext(os.path.abspath(page_path))[0] + ".mho.verdict"


def _env_hash(name, root=None):
    import mohio_portable as _mp
    return _mp.env_digest(name, root)


def _root_of(page_path, app_root):
    return os.path.abspath(app_root) if app_root else os.path.dirname(os.path.abspath(page_path))


_KEY_FIELDS = ("files", "facts", "queries", "wholes")


def load(page_path, app_root):
    """(entry, None) for a verdict that still holds; (None, why) when it was rebuilt for a reason worth
    saying; (None, None) when there was none to reuse. With MOHIO_SHARED_CACHE, a page whose own verdict
    is missing or stale is looked up there too; the reason said is the page's own when neither holds."""
    import mohio_portable as _mp
    entry, why = _load_from(_path_for(page_path), page_path, app_root)
    if entry is not None:
        return entry, None
    shared = _mp.shared_path("verdict", _path_for(page_path), _root_of(page_path, app_root))
    if shared:
        s_entry, _s_why = _load_from(shared, page_path, app_root)
        if s_entry is not None:
            SHARED_STATS["reused"] += 1
            return s_entry, None
    return None, why


SHARED_STATS = {"reused": 0}


def _load_from(path, page_path, app_root):
    import mohio_portable as _mp
    try:
        with open(path, "rb") as fh:
            entry = pickle.load(fh)
    except FileNotFoundError:
        return None, None
    except Exception:  # SILENT-OK: an unreadable verdict is rebuilt, and the reason is said
        return None, f"{os.path.basename(path)} could not be read"
    if not isinstance(entry, dict) or entry.get("version") != CACHE_VERSION:
        return None, "the verdict was written by another build of the cache"
    _root = _root_of(page_path, app_root)
    for _k in _KEY_FIELDS:
        if _k in entry:
            entry[_k] = _mp.local(entry[_k], _root)
    parts = key_parts(page_path, app_root)
    for name, digest in parts.items():
        if entry["parts"].get(name) != digest:
            return None, f"{name} changed"
    for (kind, args), digest in (entry.get("facts") or {}).items():
        if _fact_now(kind, args) != digest:
            return None, f"the {kind} (words used in the pages under a journey) changed"
    _why = _questions_hold(entry)
    if _why:
        return None, _why
    for f, digest in entry["files"].items():
        if _sha(f) != digest:
            return None, f"{f} changed"
    for name, digest in entry["env"].items():
        if _env_hash(name, _root) != digest:
            return None, f"the environment variable {name} changed"
    return entry, None


def store(page_path, app_root, recording, payload):
    """Keep a clean verdict. Returns None, or a sentence saying why it could not be kept."""
    entry = {"version": CACHE_VERSION, "parts": key_parts(page_path, app_root),
             "files": {f: _sha(f) for f in sorted(recording.files)},
             "env": {n: _env_hash(n, _root_of(page_path, app_root)) for n in sorted(recording.env)},
             "facts": dict(getattr(recording, "facts", {}) or {}),
             "queries": {k: dict(v) for k, v in (getattr(recording, "queries", {}) or {}).items()},
             "wholes": dict(getattr(recording, "wholes", {}) or {})}
    import mohio_portable as _mp
    _root = _root_of(page_path, app_root)
    for _k in _KEY_FIELDS:
        entry[_k] = _mp.portable(entry[_k], _root)
    entry.update(payload)
    path = _path_for(page_path)
    try:
        _write(path, entry)
    except (OSError, pickle.PicklingError, TypeError, AttributeError) as e:
        try:
            os.remove(path + f".{os.getpid()}.tmp")
        except OSError:  # SILENT-OK: the temporary file was never written
            pass
        return f"the verdict could not be kept beside the page ({type(e).__name__}: {e})"
    if _mp.shared_push():
        shared = _mp.shared_path("verdict", path, _root)
        if shared:
            try:
                os.makedirs(os.path.dirname(shared), exist_ok=True)
                _write(shared, entry)
            except (OSError, pickle.PicklingError, TypeError, AttributeError):  # SILENT-OK: the page's own verdict is kept; the shared copy is a convenience for other machines
                pass
    return None


def _write(path, entry):
    tmp = path + f".{os.getpid()}.tmp"
    with open(tmp, "wb") as fh:  # EGRESS-EXEMPT: the verdict is kept on this machine, beside the page, or in the build's own shared cache folder; it is never served (mohio_server denies it)
        pickle.dump(entry, fh, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, path)
