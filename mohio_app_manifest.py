# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""The app manifest, `mio.app.json` (CP-003, BUILD-SPEC mio package foundation 2026-11-18).

An app is the folder `mio serve <dir>` serves. A packaged app carries one JSON document at that folder's
root describing it to the host that packages and runs it: its id, name, version, the route the host opens,
what ships with it, where its data lives, the runtime it is qualified against, and the LEAST-PRIVILEGE list
of what it may use on the machine (network hosts, filesystem paths, notifications, devices). An app with no
manifest is not packaged and nothing here runs for it.

`mio check <dir>` calls `check_app_manifest`, which reports, as the folder check's own findings:

  * the manifest against the published schema (mohio_data/mio.app.schema.json). The schema is the rule:
    `validate` interprets it and refuses a schema keyword it does not implement, so a rule added there can
    never be silently skipped here;
  * every place the app's code uses a capability its manifest does not list: an outside call (miohttp,
    mioconnect, mail, notify, an AI call, a database on another machine) with no `network` entry, a literal
    host the `network` list does not name, a file operation with no `filesystem` entry;
  * `runtime.verified_compiler` against THIS compiler. It is earned by a build that passed, and a check
    never writes it: a check that stamped it would be a receipt written from an attempt;
  * `runtime.min` / `runtime.max` against this release, `storage` inside the app folder (replaced with
    the app on every update), and an `assets` entry that is not in the app folder.
"""
import json
import os
import re

MANIFEST_NAME = "mio.app.json"

# A rule name in the parse tree -> the capability it uses. Read from the grammar (mohio.lark), each one
# checked by a run in tests/test_battery_app_manifest.py.
_NETWORK_RULES = {
    "miohttp_stmt": "an outside call (miohttp)",
    "mioconnect_decl": "a connector (mioconnect)",
    "miomail_stmt": "sending mail (miomail.send)",
    "miomail_decl": "a mail provider (miomail.with)",
    "notify_stmt": "a notify",
    "ai_decide_block": "an AI call (ai.decide)",
    "ai_decide_invoke": "an AI call (ai.decide)",
    "ai_compare_block": "an AI call (ai.compare)",
    "ai_respond_block": "an AI call (ai.respond)",
    "ai_rank_block": "an AI call (ai.rank)",
    "ai_resolve_block": "an AI call (ai.resolve)",
    "ai_agent_block": "an AI call (ai.agent)",
    "ai_create_block": "an AI call (ai.create)",
    "ai_explain_block": "an AI call (ai.explain)",
}
_FILE_RULES = {
    "miofile_stmt": "a file operation (miofile)",
}
_LOCAL_ENGINES = {"sqlite"}

_SCHEMA_KEYWORDS_IGNORED = {"$schema", "$id", "title", "description"}
_SCHEMA_KEYWORDS = {"type", "required", "properties", "additionalProperties", "pattern", "enum", "const",
                    "items", "minLength", "minItems", "uniqueItems"} | _SCHEMA_KEYWORDS_IGNORED
_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
}


class SchemaKeywordNotImplemented(RuntimeError):
    """The schema uses a keyword `validate` does not check: a compiler bug, never a silently skipped rule."""


def load_schema():
    import mohio_data
    return json.loads(mohio_data.APP_SCHEMA_PATH.read_text(encoding="utf-8"))


def validate(value, schema, where="manifest"):
    """Every way `value` breaks `schema`, as (where, what) pairs, in document order."""
    unknown = set(schema) - _SCHEMA_KEYWORDS
    if unknown:
        raise SchemaKeywordNotImplemented(
            f"mio.app.schema.json uses {sorted(unknown)} at {where}, which mohio_app_manifest.validate does "
            f"not check. Implement it there before the schema relies on it.")
    out = []
    if "const" in schema and value != schema["const"]:
        out.append((where, f"must be {json.dumps(schema['const'])}"))
        return out
    if "enum" in schema and value not in schema["enum"]:
        out.append((where, "must be one of " + ", ".join(json.dumps(x) for x in schema["enum"])))
        return out
    kind = schema.get("type")
    if kind is not None:
        if kind not in _TYPES:
            raise SchemaKeywordNotImplemented(f"type {kind!r} at {where} is not one validate checks")
        if not _TYPES[kind](value):
            out.append((where, f"must be {'an' if kind[0] in 'aeiou' else 'a'} {kind}"))
            return out
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            out.append((where, "must not be empty" if schema["minLength"] == 1
                        else f"must be at least {schema['minLength']} characters"))
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append((where, f"{json.dumps(value)} is not in the form it takes"))
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            out.append((where, f"must list at least {schema['minItems']}"))
        if schema.get("uniqueItems") and len({json.dumps(x, sort_keys=True) for x in value}) != len(value):
            out.append((where, "lists one entry twice"))
        if "items" in schema:
            for i, item in enumerate(value, 1):
                out += validate(item, schema["items"], f"{where} entry {i}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                out.append((f"{where}.{key}" if where != "manifest" else key, "is required and missing"))
        for key, item in value.items():
            name = f"{where}.{key}" if where != "manifest" else key
            if key in props:
                out += validate(item, props[key], name)
            elif schema.get("additionalProperties") is False:
                out.append((name, "is not a field the manifest has (" + ", ".join(props) + ")"))
    return out


def _release(text):
    return tuple(int(x) for x in str(text).split(".") if x.isdigit())


def _literal_string(tree):
    """The text of a value written as one literal string, else None (a value worked out at run)."""
    toks = list(tree.scan_values(lambda v: hasattr(v, "type")))
    if len(toks) == 1 and toks[0].type == "STRING":
        return str(toks[0])[1:-1]
    return None


def _host_of(url):
    if url is None:
        return None
    from urllib.parse import urlparse
    try:
        parsed = urlparse(url)
        netloc = parsed.netloc
        port = parsed.port
    except ValueError:
        return None             # a URL that does not parse: no host to confirm, so it is warned as unconfirmed
    if not parsed.hostname or "{" in netloc or "}" in netloc:
        return None             # a host written with {{ }} is worked out when it runs
    return parsed.hostname + (f":{port}" if port else "")


def capability_uses(tree, filename):
    """Each use of a capability in one parsed file: dict(kind, what, host, file, line)."""
    uses = []
    for st in tree.iter_subtrees_topdown():
        line = getattr(st.meta, "line", 0) if not getattr(st.meta, "empty", True) else 0
        if st.data in _NETWORK_RULES:
            host = None
            known = False
            if st.data == "miohttp_stmt":
                values = [c for c in st.children if getattr(c, "data", None) == "value_expr"]
                host = _host_of(_literal_string(values[0])) if values else None
                known = host is not None
            elif st.data == "mioconnect_decl":
                for c in st.children:
                    if getattr(c, "data", None) == "mc_address":
                        host = _host_of(_literal_string(c))
                        known = host is not None
            uses.append(dict(kind="network", what=_NETWORK_RULES[st.data], host=host, known=known,
                             file=filename, line=line))
        elif st.data in _FILE_RULES:
            uses.append(dict(kind="filesystem", what=_FILE_RULES[st.data], host=None, known=True,
                             file=filename, line=line))
        elif st.data == "connect_decl":
            names = [str(t) for t in st.children if getattr(t, "type", None) == "NAME"]
            engine = names[1].lower() if len(names) > 1 else ""
            if engine and engine not in _LOCAL_ENGINES:
                uses.append(dict(kind="network", what=f"a {engine} database", host=None, known=False,
                                 file=filename, line=line))
    return uses


def _finding(code, message, file=MANIFEST_NAME, line=0):
    return dict(code=code, file=file, line=line, message=message)


def check_app_manifest(app_root, parsed_files, rel=lambda p: p):
    """(errors, warnings) for the manifest at `app_root`, or ([], []) when the app has none.

    `parsed_files` is [(path, parse tree)] for every Mohio file of the app (pages and statement includes)."""
    path = os.path.join(app_root, MANIFEST_NAME)
    if not os.path.isfile(path):
        return [], []
    errors, warnings = [], []
    try:
        with open(path, encoding="utf-8-sig") as fh:
            manifest = json.load(fh)
    except (ValueError, UnicodeDecodeError) as e:
        errors.append(_finding(
            code="manifest_invalid",
            message=f"{MANIFEST_NAME} is not JSON ({e}), so the host cannot read what this app is. Write it "
                    f"as one JSON object, for example {{\"manifest\": 1, \"app_id\": \"com.example.notes\", ...}}."))
        return errors, warnings
    for where, what in validate(manifest, load_schema()):
        errors.append(_finding(
            code="manifest_invalid",
            message=f"{MANIFEST_NAME}: {where} {what}. The host refuses a manifest the schema does not "
                    f"accept; the fields and their forms are in mohio_data/mio.app.schema.json."))
    if errors or not isinstance(manifest, dict):
        return errors, warnings

    caps = manifest.get("capabilities") or {}
    hosts = {h.lower() for h in caps.get("network", [])}
    for f, tree in parsed_files:
        for use in capability_uses(tree, f):
            where = f"{rel(use['file'])} line {use['line']}"
            if use["kind"] not in caps:
                example = (f'"network": ["{use["host"]}"]' if use["kind"] == "network" and use["host"]
                           else '"network": ["the.host.it.calls"]' if use["kind"] == "network"
                           else '"filesystem": ["the folder it reads or writes"]')
                errors.append(_finding(
                    code="manifest_capability_undeclared", file=rel(use["file"]), line=use["line"],
                    message=f"{where}: {use['what']} uses {use['kind']}, and {MANIFEST_NAME} does not list "
                            f"{use['kind']} in its capabilities, so the host will not let the app use it. "
                            f"Add it: \"capabilities\": {{{example}}}."))
            elif use["kind"] == "network" and use["known"] and use["host"].lower() not in hosts:
                errors.append(_finding(
                    code="manifest_capability_undeclared", file=rel(use["file"]), line=use["line"],
                    message=f"{where}: {use['what']} reaches {use['host']}, which {MANIFEST_NAME} does not "
                            f"list under capabilities.network, so the host will not let the app reach it. "
                            f"Add \"{use['host']}\" to capabilities.network."))
            elif use["kind"] == "network" and not use["known"]:
                warnings.append(_finding(
                    code="manifest_host_unconfirmed", file=rel(use["file"]), line=use["line"],
                    message=f"{where}: {use['what']} reaches a host worked out when it runs, so check "
                            f"cannot confirm it is one of capabilities.network. The host allows only the "
                            f"hosts listed there; write the address in place to have it checked here."))

    runtime = manifest.get("runtime") or {}
    if "verified_compiler" in runtime:
        from mohio_version import BUILD_SHA
        claimed = runtime["verified_compiler"].lower()
        here = BUILD_SHA.lower()      # mohio_version says "unknown" itself when no commit is recorded
        if here == "unknown" or not (here.startswith(claimed) or claimed.startswith(here)):
            errors.append(_finding(
                code="manifest_compiler_mismatch",
                message=f"{MANIFEST_NAME}: runtime.verified_compiler is {claimed}, and this compiler is "
                        f"{here}, so the app has not been verified on the compiler checking it. Build it on "
                        f"this compiler to earn the stamp again; a check never writes it."))
    from mohio_version import VERSION
    if "min" in runtime and _release(VERSION) < _release(runtime["min"]):
        errors.append(_finding(
            code="manifest_runtime_out_of_range",
            message=f"{MANIFEST_NAME}: runtime.min is {runtime['min']}, and this runtime is {VERSION}, which "
                    f"is older, so the app says it does not run here. Use a newer runtime or lower runtime.min."))
    if "max" in runtime and _release(VERSION)[:len(_release(runtime["max"]))] > _release(runtime["max"]):
        errors.append(_finding(
            code="manifest_runtime_out_of_range",
            message=f"{MANIFEST_NAME}: runtime.max is {runtime['max']}, and this runtime is {VERSION}, which "
                    f"is newer, so the app says it does not run here. Qualify it on {VERSION} and raise "
                    f"runtime.max."))

    root = os.path.realpath(app_root)

    def inside(p):
        full = os.path.realpath(os.path.join(root, os.path.expanduser(p)))
        return full == root or full.startswith(root + os.sep)

    storage = manifest.get("storage")
    if storage is not None and (not (os.path.isabs(os.path.expanduser(storage))) or inside(storage)):
        errors.append(_finding(
            code="manifest_storage_in_bundle",
            message=f"{MANIFEST_NAME}: storage {json.dumps(storage)} is inside the app folder, which the next "
                    f"version of the app replaces, so the app's data would go with it. Give a folder outside "
                    f"it, for example \"~/.notes-app/data\"."))
    for asset in manifest.get("assets", []):
        if not inside(asset) or not os.path.exists(os.path.join(root, asset)):
            errors.append(_finding(
                code="manifest_asset_missing",
                message=f"{MANIFEST_NAME}: assets lists {json.dumps(asset)}, which is not in the app folder, so "
                        f"the package would ship without it. Add the file under the app folder, or remove "
                        f"the entry."))
    return errors, warnings
