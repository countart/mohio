# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""
mohio_ai.py
Mohio Language — AI Runtime
Phase 1: Anthropic API backend for ai.decide blocks.

Drop-in replacement for MockAiRuntime. Same interface, real reasoning.

The runtime packages the weigh inputs into a structured prompt,
calls the Anthropic API, parses the response into a typed result
with a confidence score, and returns an AiDecision.

Design principles:
  - The model never sees raw code — it sees business intent
  - Inputs are labeled plainly: "transaction amount: 75000"
  - The model returns JSON: { result, confidence, explanation }
  - Confidence below threshold → fell_back = True, not_confident fires
  - Every call is auditable — full input/output stored in AiDecision

Usage:
    from mohio_ai import AnthropicAiRuntime
    ai = AnthropicAiRuntime(api_key="sk-ant-...")
    interp = MohioInterpreter(ai=ai)
"""

from __future__ import annotations

import json
from mohio_egress import gated_print as print  # noqa: A001,E402 -- every print through the egress gate
import os
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from mohio_interpreter import AiDecision, MohioValue


# ── Model config (environment-configurable per the standing rule) ───────────────
# Anything hardwired -- provider, model, endpoint, key -- becomes env-configured. Model names and
# endpoints, not just keys. A8, 2026-07-31.

def _envval(name, default=""):
    return (os.environ.get(name, "") or "").strip().strip('"').strip("'") or default


# THE VENDOR'S OWN KEY NAMES AND ADDRESS, for the providers whose wires are built in. A built-in row
# in providers.json names its own env_key; these add Gemini's second name and ElevenLabs, an audio
# vendor with no chat row. Read ONLY by AnthropicAiRuntime._provider_key / _provider_base, the one
# place a credential is chosen (BYOK, 2026-12-05).
_VENDOR_ENV_KEYS = {"openai": ("OPENAI_API_KEY",), "anthropic": ("ANTHROPIC_API_KEY",),
                    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
                    "elevenlabs": ("ELEVENLABS_API_KEY",)}
_VENDOR_BASE = {"openai": "https://api.openai.com/v1",
                "gemini": "https://generativelanguage.googleapis.com/v1beta",
                "elevenlabs": "https://api.elevenlabs.io/v1"}


def _auth_header(key):
    """The bearer header for a key, or none: a provider the program declared at its own address with
    no key of its own is sent no credential at all, never the platform's."""
    return {"Authorization": f"Bearer {key}"} if key else {}

# Per-provider default text/decision model. Used when no model is named on the block, and to pick a
# startup default from whichever provider key is present.
DEFAULT_ANTHROPIC_MODEL = _envval("MOHIO_AI_MODEL") or _envval("MOHIO_AI_ANTHROPIC_MODEL") or "claude-sonnet-5"
DEFAULT_OPENAI_MODEL    = _envval("MOHIO_AI_OPENAI_MODEL") or "gpt-4o"
DEFAULT_GEMINI_MODEL    = _envval("MOHIO_AI_GEMINI_MODEL") or "gemini-1.5-pro"
DEFAULT_MODEL   = DEFAULT_ANTHROPIC_MODEL          # back-compat alias
DEFAULT_IMAGE_MODEL = _envval("MOHIO_AI_IMAGE_MODEL") or "gpt-image-1"
DEFAULT_VIDEO_MODEL = _envval("MOHIO_AI_VIDEO_MODEL") or "sora-2"
DEFAULT_AUDIO_MODEL = _envval("MOHIO_AI_AUDIO_MODEL") or "tts-1"      # OpenAI TTS by default (see A8)
MAX_TOKENS      = int(_envval("MOHIO_AI_MAX_TOKENS", "512"))
DEFAULT_THRESHOLD = 0.85
CALL_CAP        = int(_envval("MOHIO_AI_CALL_CAP", "0"))              # 0 = unlimited; classroom sets a cap

# ── Per-model USD pricing (A8 cost-cap fix, 2026-08-06) ───────────────────────────────
# $ per 1,000,000 tokens, input and output priced separately -- output is usually pricier.
# Sourced from each provider's own published pricing as of 2026-08-06. This table WILL
# drift as providers change pricing; it is the one place to update, not scattered across
# call sites. Longest-prefix match against the model name (same style as the existing
# claude*/gpt*/gemini* routing). An unrecognized model within a known vendor family falls
# back to that family's most expensive listed rate, and a totally unknown model falls back
# to the most expensive rate overall -- a cost cap must never silently under-count an
# unrecognized model as free or cheap; the safe direction to be wrong is "counts as more."
MODEL_PRICING_PER_1M = {
    "claude-opus":      (15.00, 75.00),
    "claude-sonnet":    (3.00, 15.00),
    "claude-haiku":     (0.80, 4.00),
    "gpt-4o":           (2.50, 10.00),
    "gpt-4":            (30.00, 60.00),
    "gpt-3.5":          (0.50, 1.50),
    "o1":               (15.00, 60.00),
    "o3":               (2.00, 8.00),
    "gemini-1.5-pro":   (1.25, 5.00),
    "gemini-1.5-flash": (0.075, 0.30),
    "gemini-2":         (1.25, 5.00),
}
_FALLBACK_PRICING_PER_1M = {
    "claude": (15.00, 75.00),   # opus rate -- worst case for an unrecognized claude model
    "gpt":    (30.00, 60.00),   # gpt-4 rate -- worst case for an unrecognized gpt model
    "o":      (15.00, 60.00),   # o1 rate -- worst case for an unrecognized o-series model
    "gemini": (1.25, 5.00),     # 1.5-pro rate -- worst case for an unrecognized gemini model
}

def _price_with_basis(model):
    """(input_$_per_1M, output_$_per_1M, basis) -- the rate AND a sentence saying how it was derived,
    so a cost figure never travels without its provenance. The NUMBER is unchanged from the historical
    _price_for_model; only the basis is added, from the SAME match so the two can never diverge. Shape
    mirrors _sampling_of: a table hit names the model; a family or worst-case fallback names ITSELF an
    upper bound, so a cap estimate is never read as a measurement. Longest matching prefix wins."""
    m = (model or "").lower()
    best = None
    for prefix, rate in MODEL_PRICING_PER_1M.items():
        if m.startswith(prefix) and (best is None or len(prefix) > len(best[0])):
            best = (prefix, rate)
    if best:
        return best[1][0], best[1][1], f"priced from the table for {model}"
    for prefix, rate in _FALLBACK_PRICING_PER_1M.items():
        if m.startswith(prefix):
            return rate[0], rate[1], (
                f"priced at the highest listed {prefix} rate because {model} is not individually "
                f"listed -- an upper bound, not a measurement.")
    r = _FALLBACK_PRICING_PER_1M["claude"]  # totally unknown model -- worst case, never free
    return r[0], r[1], (
        f"priced at the highest listed rate because {model} is not in the pricing table -- an "
        f"upper bound, not a measurement.")


def _price_for_model(model):
    """(input_$_per_1M, output_$_per_1M) for a model name. Longest matching prefix wins, so
    'claude-opus-4' matches 'claude-opus'. Delegates to _price_with_basis so the number and its
    basis are one source of truth; the worst-case fallback is unchanged."""
    in_rate, out_rate, _ = _price_with_basis(model)
    return (in_rate, out_rate)


def _cost_basis(model):
    """A short sentence saying how `cost` for this model was priced (table / family / worst-case).
    Same source as the number itself (_price_with_basis), so they never disagree."""
    return _price_with_basis(model)[2]


def _token_basis(completion):
    """How the token count on `completion` was obtained, or a named gap -- never a bare number.
    Mirrors _sampling_of: a completion object means a call happened. Provider-reported when the
    response carried usage; otherwise the gap is named (with the model that answered, when it named
    itself) rather than passed off as a measured count."""
    if completion is None:
        return "no provider call was made, so there is no token count"
    reported = ((getattr(completion, 'input_tokens', 0) or 0)
                + (getattr(completion, 'output_tokens', 0) or 0))
    if reported > 0:
        return "reported by the provider"
    named = getattr(completion, 'resolved_model', None)
    if named:
        return (f"the provider path that answered as {named} reported no token usage -- the call "
                f"was made, the count was not returned")
    return ("the provider path reported no token usage and did not name itself -- the call was "
            "made, the count was not returned")


def _cost_for_tokens(model, input_tokens, output_tokens):
    """Real USD cost for one call's real token usage, using the pricing table above."""
    in_rate, out_rate = _price_for_model(model)
    return (input_tokens / 1_000_000) * in_rate + (output_tokens / 1_000_000) * out_rate


def _require_count(value, present, field, provider):
    """Turn a provider's reported token count into an int, or REFUSE LOUD when the field is absent.

    Token counts drive cost, and the cost cap exists specifically to catch a breach before it
    happens (the pricing table above is even rounded UP so a cap can never under-count). A count
    read as a silent 0 because the provider omitted the field records a real call as costing
    nothing -- the exact silent under-count the cap must never make -- so an ABSENT field refuses
    here rather than falling through to $0. A field PRESENT with a value of 0 is a real count and is
    accepted; only a missing field refuses. A normal provider response always carries usage, so a
    healthy call is never refused by this."""
    if not present:
        raise AiProviderError(
            f"{provider} returned no token count for '{field}', so this call's cost cannot be "
            f"computed. Mohio refuses rather than record it as $0, which would let real spend slip "
            f"past the cost cap. The provider's response is missing a documented usage field -- "
            f"retry the call, or check the provider's status.",
            stage="call", provider=provider.lower())
    return int(value) if value is not None else 0

@dataclass
class CompletionResult:
    """_complete()'s real return shape (2026-08-06). Every provider's raw response DOES
    carry real usage/token counts -- _complete() used to discard all of it and return bare
    text, which is why the cost-cap boundary gate in ai.agent's `limits` block could never
    fire: nothing upstream ever had a real number to check. Text-only callers still work
    unchanged (CompletionResult.text), callers that need cost now have it too."""
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    # The model id the PROVIDER says it actually ran (Q97, 2026-09-01). `claude-sonnet-5` is a
    # moving alias the provider controls, so two decisions a year apart recorded identically
    # while possibly running on different weights -- and the audit trail could not tell them
    # apart. Every provider returns the concrete id in its response and this discarded it.
    # Empty when the provider reported none; the caller marks that case rather than passing the
    # requested alias off as a resolved one.
    resolved_model: str = ""
    # WHICH SAMPLING CONTROL ACTUALLY APPLIED (2026-09-13). anthropic 1.0 removed `temperature`
    # from messages.create, so on that SDK a decision runs under the provider's default sampling
    # rather than the value the program asked for. That is a real difference between two
    # decisions and the trail is the only place it can be seen, so it is recorded rather than
    # inferred -- the same reason `resolved_model` exists beside the requested one.
    sampling: str = ""
    # THE PROVIDER STOPPED AT THE TOKEN CAP, not because the answer was done (Batch 31). A completion
    # cut off at `max_tokens` is an INCOMPLETE answer, and presenting it as a whole one is the worst
    # outcome a ceiling can produce -- so the provider seam records it and the caller refuses rather
    # than returning a truncated answer as if it were complete. False when the model stopped on its
    # own (a real end), True when it hit the ceiling.
    truncated: bool = False


def _sampling_of(completion):
    """What the completion says governed its sampling, or a named admission that it said nothing.

    NEVER the dataclass default. That default means "no provider call was made", and a completion
    object exists precisely because one was -- so falling back to it here would write a sentence
    into the audit column that is false about the decision it describes. A provider path that
    reports nothing is a gap in this file, and the record says that instead, naming the provider
    so the gap can be found and closed rather than read as a property of the decision.
    """
    mode = getattr(completion, 'sampling', None) if completion is not None else None
    if mode:
        return mode
    named = getattr(completion, 'resolved_model', None) if completion is not None else None
    if named:
        return ("sampling not reported by the provider path that answered as %s -- the call "
                "was made, what governed its sampling was not recorded" % named)
    return ("sampling not reported, and the provider path did not name itself either -- the "
            "call was made, what governed its sampling was not recorded")


def anthropic_sampling(temperature):
    """What to send for sampling, and what to record about it.

    Returns (kwargs, mode). `kwargs` goes straight into messages.create; `mode` is the sentence
    the audit records.

    ASKED OF THE SIGNATURE, not of the version number. A future SDK that restores the parameter,
    or a fork that never dropped it, is handled without anybody maintaining a table of versions.
    """
    value = temperature if temperature is not None else 1.0
    if _anthropic_takes_temperature():
        return {"temperature": value}, "temperature applied: %s" % value
    # OMITTED, AND SAID SO. The decision runs under whatever the provider does by default, which
    # is NOT what the program asked for, and an auditor reading this a year later cannot tell
    # from anything else in the record.
    return {}, ("provider default sampling: the installed anthropic SDK does not accept "
                "temperature, so the requested %s was not applied" % value)


_ANTHROPIC_TEMPERATURE_SUPPORT = None


def _anthropic_takes_temperature():
    """Does the installed SDK's messages.create accept `temperature`? Asked once, cached."""
    global _ANTHROPIC_TEMPERATURE_SUPPORT
    if _ANTHROPIC_TEMPERATURE_SUPPORT is not None:
        return _ANTHROPIC_TEMPERATURE_SUPPORT
    supported = True
    try:
        import inspect
        import anthropic as _a
        _sig = inspect.signature(_a.resources.messages.Messages.create)
        supported = ("temperature" in _sig.parameters
                     or any(p.kind == inspect.Parameter.VAR_KEYWORD
                            for p in _sig.parameters.values()))
    except Exception:                                   # noqa: BLE001
        # THE DETECTION FAILING IS NOT AN ANSWER OF NO. Sending the parameter to an SDK that
        # takes it is correct; the case that breaks is omitting it when it was wanted. So an
        # unanswerable question keeps the behaviour the program asked for, and the call itself
        # reports loudly if that turns out to be wrong.
        supported = True
    _ANTHROPIC_TEMPERATURE_SUPPORT = supported
    return supported


class AiProviderError(RuntimeError):
    """Raised by decide() when NO real model answer was obtained: the API call itself
    failed (network/auth/timeout, chain exhaustion) or it returned but could not be
    parsed into a decision (malformed/empty response). Ruled 2026-08-04: this must
    stay distinct from a genuine low-confidence answer, which returns normally with
    fell_back=True instead of raising. Every caller of decide() (ai.decide, ai.agent,
    ai.compare, ai.respond, mio ai-check) catches this and surfaces it loudly --
    on.failure / not_confident -- rather than letting it look like a real result.

    IT SAYS WHERE IT FAILED (RULED by Ron, 2026-10-05). `stage` is `call` (the provider request
    itself failed), `response validation` (an answer came back that is not a usable decision) or
    `confidence` (the confidence it carried is not a confidence); `provider` names who was asked;
    `status` is the provider's HTTP status when there was one. A failure that says only "failed"
    sends whoever is on call to guess between a bad key, an outage and a malformed answer."""

    def __init__(self, message="", stage=None, provider=None, status=None):
        super().__init__(message)
        self.stage = stage
        self.provider = provider
        self.status = status


class AiAnswerRepeatsKey(AiProviderError):
    """A provider's JSON answer names a key twice in one object (6.0.5.8, the AI sibling of C03).

    Python's parser keeps the LAST value of a repeated key and another reader keeps the first, so
    `{"result": false, "result": true}` or `{"confidence": 0.1, "confidence": 0.99}` says two things;
    it was read last-wins. It is refused, never resolved, the same rule a request body, a mioconnect
    answer and a miohttp answer follow. The call reached the provider and an answer came back, so the
    stage is `response validation`, and `failure.error` names the code."""

    def __init__(self, what, key, provider=None):
        super().__init__(
            f"{what}: the answer names the key \"{key}\" twice in one JSON object. A repeated key is "
            f"ambiguous: one reader keeps the first value and another the last, so the answer is refused "
            f"rather than read either way. Nothing was read from this answer.",
            stage="response validation", provider=provider)
        self.key = key
        self.detail = f"duplicate_json_key \"{key}\""


def _answer_loads(raw, what, provider=None, **kw):
    """JSON from an AI provider, refusing a key named twice in one object (AiAnswerRepeatsKey)."""
    def _once(pairs):
        seen = set()
        for k, _v in pairs:
            if k in seen:
                raise AiAnswerRepeatsKey(what, k, provider)
            seen.add(k)
        return dict(pairs)
    return json.loads(raw, object_pairs_hook=_once, **kw)


def _provider_label(model, route_provider=None):
    """Who a call went to, from the routed provider or the model name, for a failure's detail."""
    if route_provider:
        return str(route_provider)
    m = str(model or "").lower()
    if m.startswith("claude") or "sonnet" in m or "haiku" in m or "opus" in m or "fable" in m:
        return "anthropic"
    if m.startswith(("gpt", "o1", "o3", "o4", "chatgpt")):
        return "openai"
    if m.startswith("gemini"):
        return "google"
    return m or None


def _http_status(err):
    """The provider's HTTP status carried on an exception, when there is one."""
    for cand in (getattr(err, "status_code", None), getattr(err, "status", None),
                 getattr(getattr(err, "response", None), "status_code", None),
                 getattr(err, "code", None)):
        if isinstance(cand, int) and 100 <= cand <= 599:
            return cand
    return None


# ── Built-in provider routing table (shipped as data, not hardcoded) ───────────
# name -> {api_format, base_url, env_key}. Read once from mohio_data/providers.json so the table can
# be refreshed on a tag without a code change and no model strings live in the compiler. A coder-
# declared provider (an ai.connect `address`/`key` block) overrides a built-in of the same name.
# The loader lives in mohio_runtime_vocab so `mio check` can read the table without this module.
from mohio_runtime_vocab import load_builtin_providers, builtin_provider_names  # noqa: E402,F401


# A chain entry carries provider identity: {provider, model}. A bare string is an old-style model id.
def _entry_provider(entry):
    return entry.get('provider') if isinstance(entry, dict) else str(entry)


def _entry_model(entry):
    return entry.get('model') if isinstance(entry, dict) else None


def _entry_label(entry):
    """Human label for a chain entry in a log line: `provider (model)`."""
    p = _entry_provider(entry)
    m = _entry_model(entry)
    return f"{p} ({m})" if m else str(p)


# ── Chain runtime ─────────────────────────────────────────────────────────────

class ResolvedChain:
    """
    A resolved ai.connect — knows which provider is active.
    Handles two failure modes:

    1. Pre-loop resolution: resolve() is called once before processing.
       All records in the loop use the cached active_provider — free.

    2. Mid-loop forced fallback: if the active provider fails during
       execution (credits exhausted, rate limit, timeout), fallback()
       advances to the next provider and updates active_provider in place.
       Record 48 automatically uses the new provider without any
       re-resolution cost — and so do records 49, 50, ..., 100.

    The chain never goes backwards. Once a provider is abandoned mid-loop,
    it stays abandoned for the rest of that execution.
    """

    def __init__(self, name: str, providers: list[str]):
        self.name = name
        self.providers = providers
        self.active_provider: Optional[str] = None
        self._resolved = False
        self._active_index = 0          # index into providers list
        self._fallback_count = 0        # how many mid-loop fallbacks occurred
        self._fallback_log: list[str] = []  # audit trail of forced switches
        self.answer_refused = None       # a provider's answer refused while resolving (AiAnswerRepeatsKey)

    def resolve(self, test_fn) -> bool:
        """
        Pre-loop resolution: try each provider, cache the first available one.
        test_fn(provider) → bool (True = provider is available).
        """
        for i, provider in enumerate(self.providers):
            if test_fn(provider):
                self.active_provider = provider
                self._active_index = i
                self._resolved = True
                return True
        return False

    def fallback(self, reason: str = "") -> Optional[str]:
        """
        Mid-loop forced fallback: the current provider failed during execution.
        Advances to the next available provider and updates active_provider
        IN PLACE so all subsequent calls in this execution use the new provider.

        Returns the new provider name, or None if all providers exhausted.

        This is the critical behavior: record 48 triggers a fallback,
        records 49-100 automatically use the new provider at zero cost.
        No re-resolution. No re-evaluation. The switch persists.
        """
        previous = _entry_label(self.active_provider)
        next_index = self._active_index + 1

        if next_index >= len(self.providers):
            log_entry = (f"Chain '{self.name}' exhausted all providers. "
                         f"Last active: {previous}. Reason: {reason}")
            self._fallback_log.append(log_entry)
            print(f"  [ai.connect] EXHAUSTED — {log_entry}")
            return None

        self._active_index = next_index
        self.active_provider = self.providers[next_index]
        self._fallback_count += 1

        log_entry = (f"Chain '{self.name}' fallback #{self._fallback_count}: "
                     f"{previous} → {_entry_label(self.active_provider)}. Reason: {reason}")
        self._fallback_log.append(log_entry)
        print(f"  [ai.connect] FALLBACK — {log_entry}")
        print(f"  [ai.connect] Remaining records will use: {_entry_label(self.active_provider)}")

        return self.active_provider

    @property
    def resolved(self) -> bool:
        return self._resolved

    @property
    def has_fallbacks(self) -> bool:
        return self._fallback_count > 0


# ── Prompt builder ────────────────────────────────────────────────────────────

def _build_system_prompt(decision_name, return_type,
                         prompt=None, persona=None):
    """
    Build the system prompt for an ai.decide call.

    Three layers — all optional:
    1. prompt   — replaces the generic decision description (focuses the vote)
    2. [core]   — structured JSON contract — always present, never overridden
    3. persona  — shapes the explanation field only (voice, not verdict)
    """
    type_guidance = {
        "boolean": "true or false",
        "text":    "a short descriptive string",
        "number":  "a numeric value",
        "result":  "approved, denied, pending, or flagged",
    }.get(return_type, "an appropriate value")

    if prompt:
        decision_description = "Your specific task: " + prompt.strip()
    else:
        decision_description = (
            'Your job is to evaluate a decision called "' + decision_name + '" '
            "based on the inputs provided."
        )

    persona_instruction = ""
    if persona:
        persona_instruction = (
            "\n\nFor the explanation field only: " + persona.strip() +
            " The result and confidence must remain objective."
        )

    core = (
        "You are a reasoning engine embedded in the Mohio programming language."
        "\n\n" + decision_description + "\n\n"
        "You must respond with ONLY a JSON object — no explanation, no preamble, no markdown."
        "\n\nThe JSON must have exactly these three fields:"
        "\n  result      — " + type_guidance +
        "\n  confidence  — a number between 0.0 and 1.0 representing how certain you are"
        "\n  explanation — one sentence explaining your reasoning in plain English"
        "\n\nExample response format:"
        '\n{"result": true, "confidence": 0.92, '
        '"explanation": "Transaction amount exceeds typical pattern for this member."}'
        "\n\nIf you are genuinely uncertain, return a lower confidence score (below 0.85)."
        "\nDo not hedge with language — hedge with the confidence number."
        + persona_instruction
    )
    return core


def _build_user_prompt(decision_name: str, inputs: dict,
                       return_type: str) -> str:
    """
    Build the user prompt from the weigh inputs.
    Formats them as readable labeled pairs — never raw code.
    """
    lines = [f"Decision: {decision_name}", ""]

    if inputs:
        lines.append("Inputs:")
        for key, value in inputs.items():
            # Unwrap MohioValue
            if isinstance(value, MohioValue):
                value = value.to_python()
            # Q376. This was `key.split(".")[-1]`, which collapsed `customer.name` and
            # `agent.name` to the same label `name`, and `applicant.income` and
            # `coapplicant.income` to two identical `income` lines. The model was then asked to
            # weigh two values it could not tell apart, and the audit recorded a decision made
            # on inputs that read as duplicates. That is a governance-correctness bug, not a
            # formatting one: whose income was weighed is exactly the question an adverse-action
            # review asks. The owner is kept when there is one.
            label = key.replace(".", " ").replace("_", " ")
            lines.append(f"  {label}: {value}")
    else:
        lines.append("No inputs provided.")

    lines.append("")
    lines.append(f"Return type expected: {return_type}")
    lines.append("")
    lines.append("Respond with only the JSON object.")

    return "\n".join(lines)


def _parse_response(raw: str, return_type: str) -> tuple[Any, float, str]:
    """
    Parse the model's JSON response.
    Returns (result, confidence, explanation).

    The API call SUCCEEDED to reach here -- a response came back. If that response
    cannot be read as a decision (no JSON, unparseable JSON), that is not a low-confidence
    opinion, it is no opinion at all -- raises AiProviderError instead of faking a
    result, so it is never mistaken for the model genuinely being unsure (2026-08-04).
    """
    # Strip any accidental markdown fences
    text = raw.strip()
    text = re.sub(r'^```(?:json)?\s*', '', text)
    text = re.sub(r'\s*```$', '', text)

    from decimal import Decimal as _Dec
    try:
        data = _answer_loads(text, "the model's decision", parse_float=_Dec)   # exact numbers (2026-10-05)
    except json.JSONDecodeError:
        # Try extracting the first JSON object from the response
        match = re.search(r'\{[^{}]+\}', text, re.DOTALL)
        if match:
            try:
                data = _answer_loads(match.group(), "the model's decision", parse_float=_Dec)
            except json.JSONDecodeError:
                raise AiProviderError(f"Model returned unparseable response: {text[:100]}")
        else:
            raise AiProviderError(f"No JSON found in response: {text[:100]}")

    result     = data.get("result")
    # Q373/Q21B -- THE CONFIDENCE BYPASS. This was `float(data.get("confidence", 0.0))` with no
    # bound, so a model (or anything that can influence one) returning `confidence: 7` cleared
    # EVERY `check confidence above` threshold, including 0.99. That is the one defect that
    # voids the earned claim "an AI decision without a working confidence gate does not
    # compile": the gate compiled, ran, and was meaningless.
    #
    # RAISE rather than clamp, matching the raise-not-degrade discipline this function already
    # uses three times above for unparseable JSON, missing JSON and a non-boolean boolean. A
    # confidence of 7 is not a low-confidence opinion and it is not a high-confidence one; it is
    # not a confidence at all, and silently rewriting it to 1.0 would invent an answer the model
    # never gave. Out of range is a broken response, and a broken response is no opinion.
    #
    # A NON-NUMERIC value used to escape as a bare ValueError from float(), straight past the
    # typed AiProviderError path every other failure here takes -- so `confidence: "high"`
    # surfaced as an untyped crash instead of a provider error the runtime knows how to route.
    _raw_conf = data.get("confidence", 0.0)
    try:
        confidence = float(_raw_conf)
    except (TypeError, ValueError):
        raise AiProviderError(
            f"Model returned a non-numeric confidence: {_raw_conf!r}. Confidence must be a "
            f"number between 0 and 1.")
    if not (0.0 <= confidence <= 1.0):
        raise AiProviderError(
            f"Model returned a confidence outside 0..1: {confidence!r}. A value out of range "
            f"is not a low-confidence answer and not a high-confidence one -- it is a broken "
            f"response, and treating it as either would let it clear a threshold it never met.")
    explanation = str(data.get("explanation", ""))

    # Coerce result to the declared return type
    if return_type == "boolean":
        if isinstance(result, bool):
            pass
        elif isinstance(result, str):
            # A string result that isn't a recognized true/false token used to fall
            # through to `in (...)` silently, so "maybe"/"unsure"/"N/A" all became a
            # plain False -- indistinguishable from the model genuinely answering no.
            # Same disease as the top-level "no JSON" / "unparseable JSON" cases just
            # above: the model answered, but not with a real boolean, so this raises
            # instead of guessing (2026-08-04).
            _norm = result.strip().lower()
            _true_strings  = ("true", "yes", "1", "approved")
            _false_strings = ("false", "no", "0", "denied")
            if _norm in _true_strings:
                result = True
            elif _norm in _false_strings:
                result = False
            else:
                raise AiProviderError(
                    f"Model returned a boolean decision as an unrecognized string: "
                    f"{result!r}. Expected true/false, yes/no, 1/0, or approved/denied.")
        elif isinstance(result, (int, float)):
            result = bool(result)
        else:
            # T1-SILENT-SWEEP-BATCH6-10 (2026-08-15): a missing "result" key (None) or a
            # non-scalar value (list/dict) fell through every branch above unchanged and was
            # returned as-is -- a wrong-type value passed through masquerading as a real
            # boolean decision, indistinguishable from the model genuinely deciding. Same
            # disease the 2026-08-04 string-coercion fix above already closed for strings;
            # this closes the sibling gap for every other non-boolean type.
            raise AiProviderError(
                f"Model returned a boolean decision as an unusable value: {result!r} "
                f"(type {type(result).__name__}). Expected true/false, yes/no, 1/0, or "
                f"approved/denied.")

    elif return_type == "number":
        try:
            result = result if isinstance(result, (int, _Dec)) and not isinstance(result, bool) \
                else _Dec(str(result))
        except (TypeError, ValueError, ArithmeticError):
            # T1-SILENT-SWEEP-BATCH6-10 (2026-08-15): a malformed/missing "result" used to
            # silently become 0.0 -- indistinguishable from the model genuinely computing
            # zero. A real 0/0.0 result converts via float() without ever reaching this
            # except, so the legitimate case is untouched; this only fires when the value
            # truly cannot be read as a number.
            raise AiProviderError(
                f"Model returned a number decision as an unusable value: {result!r} "
                f"(type {type(result).__name__}). Expected a numeric value.")

    elif return_type in ("dec", "int"):
        # Canonical spellings of decimal/integer (CLAUDE.md retires `number`/`num` in their
        # favour). They were absent here and in the mock, so the CANONICAL forms fell through
        # every branch and returned the model's raw value uncoerced.
        try:
            result = result if isinstance(result, (int, _Dec)) and not isinstance(result, bool) \
                else _Dec(str(result))
        except (TypeError, ValueError, ArithmeticError):
            raise AiProviderError(
                f"Model returned {result!r}, which cannot be read as a number for "
                f"`returns {return_type}`.")
    elif return_type == "text":
        result = str(result) if result is not None else ""

    else:
        # An UNSUPPORTED return type fell through every branch above and returned the model's
        # raw value with no coercion and no validation -- a wrong-typed value passed off as a
        # real decision. The compile-time refusal in the validator should stop this long
        # before here; this is the backstop for the real-provider path.
        from mohio_interpreter import AI_DECIDE_RETURN_TYPES, _ai_return_type_message
        if str(return_type).lower() not in AI_DECIDE_RETURN_TYPES:
            raise AiProviderError(_ai_return_type_message(return_type))

    return result, confidence, explanation


# ── Anthropic runtime ─────────────────────────────────────────────────────────

class AnthropicAiRuntime:
    """
    Real AI runtime backed by the Anthropic API.

    Drop-in replacement for MockAiRuntime — same interface,
    same AiDecision return type. Swap in by passing to MohioInterpreter:

        ai = AnthropicAiRuntime()
        interp = MohioInterpreter(ai=ai)
    """

    def __init__(self,
                 api_key: Optional[str] = None,
                 model: Optional[str] = None,
                 verbose: bool = False,
                 declared_keys=()):
        """
        Args:
            api_key: Anthropic API key (back-compat). Any provider key from the environment
                     (ANTHROPIC_API_KEY / OPENAI_API_KEY / GEMINI_API_KEY) also activates the runtime.
            model:   Default model. If unset, chosen from whichever provider key is present.
            verbose: Print prompts and raw responses to stdout.

        A8 (2026-07-31): startup accepts ANY provider key and picks a default model from whichever is
        present. The Anthropic client is built LAZILY (only when a claude model actually runs), so a
        developer with only an OpenAI or Gemini key can run the headline feature.
        """
        self._anthropic_key = (api_key or _envval("ANTHROPIC_API_KEY")) or ""
        self._openai_key    = _envval("OPENAI_API_KEY")
        self._gemini_key    = _envval("GEMINI_API_KEY") or _envval("GOOGLE_API_KEY")
        # THE PROGRAM'S OWN PROVIDER COUNTS (RULED by Ron 2026-10-09). A program whose `ai.connect`
        # names its own key (`key env.MYKEY`) was refused at startup for lacking one of the three
        # vendor keys it never uses. With only a declared key there is no default provider, so a
        # call that names no chain refuses (see _complete) rather than guessing one.
        _own_key = any(_envval(k) for k in (declared_keys or ()))
        if not (self._anthropic_key or self._openai_key or self._gemini_key or _own_key):
            raise RuntimeError(
                "No AI provider key found. Set ANTHROPIC_API_KEY, OPENAI_API_KEY, or GEMINI_API_KEY, "
                "or the key your program's `ai.connect` names (or run with MOHIO_AI=mock for the "
                "labeled mock provider).")

        # Default model: explicit arg > env (MOHIO_AI_MODEL) > the default for the key that IS present.
        self._model = model or (
            DEFAULT_ANTHROPIC_MODEL if self._anthropic_key else
            DEFAULT_OPENAI_MODEL    if self._openai_key else
            DEFAULT_GEMINI_MODEL    if self._gemini_key else None)
        self._client  = None            # lazy Anthropic client (built on first claude model use)
        self._verbose = verbose
        self._overrides: dict[str, AiDecision] = {}
        self._chains: dict[str, ResolvedChain] = {}
        # The provider routing table: built-in rows from providers.json, plus any coder-declared
        # rows merged in (coder wins). Each row is {api_format, base_url, env_key} and may also carry
        # a resolved `api_key` for a coder-declared provider whose key was a secret ref.
        self._provider_table = load_builtin_providers()
        self._calls    = 0              # per-session AI call counter (cost-cap hook)
        self._call_cap = CALL_CAP       # 0 = unlimited

    def merge_provider_table(self, rows):
        """Add/override provider rows (coder-declared providers win over a built-in of the same name).
        `rows` is {name: {api_format, base_url, env_key?, api_key?}}. Called by the interpreter when an
        ai.connect block declares a provider with its own address+key."""
        for name, row in (rows or {}).items():
            # `declared` marks a row the PROGRAM wrote, so the credential resolver can tell the
            # program's own provider from a shipped one (BYOK, 2026-12-05).
            self._provider_table[str(name)] = dict(row, declared=True)

    def _provider_row(self, provider):
        return dict((getattr(self, '_provider_table', None) or {}).get(str(provider)) or {})

    def _provider_base(self, provider):
        """The address a provider's calls go to: the row's own base_url (a program's declared address
        wins, as the provider table says), else the vendor's shipped one."""
        row = self._provider_row(provider)
        return (row.get('base_url') or _VENDOR_BASE.get(str(provider)) or "").rstrip("/") or None

    def _provider_key(self, provider):
        """THE ONE PLACE A PROVIDER CREDENTIAL IS CHOSEN (BYOK, 2026-12-05). Every wire in this file
        asks here, by provider name; none reads a vendor key from the environment itself.

        Found by an app lane, reproduced through `mio run`: a program that declared its own key
        (`ai.connect openai / key env.CREATOR_KEY`) had every `ai.create image` sent with the
        platform's OPENAI_API_KEY, because each wire read the environment directly and never looked
        at the row the program declared. The same held for text, video, audio and ai.decide on
        openai, anthropic and gemini, and for an `anthropic` or `gemini` chain named with `using`.
        A creator's key that is declared and then ignored bills the platform for the creator's use.

        Order: the key the program declared for this provider; then, for a provider the program did
        not give a key, the platform's own (the --api-key this run started with for anthropic, then
        the env var the row names, then the vendor's standard names). One exception, so a platform
        key never leaves for an address the program chose: a provider the program declared at an
        address other than the vendor's own, with no key of its own, is sent NO credential.

        Returns the key, or "" for that no-credential case. Raises, naming what to set, when a key
        is needed and none exists."""
        p = str(provider)
        row = self._provider_row(p)
        if row.get('api_key'):
            return str(row['api_key']).strip()
        if row.get('declared') and row.get('base_url'):
            _shipped = (load_builtin_providers().get(p) or {}).get('base_url') or _VENDOR_BASE.get(p)
            if not _shipped or str(row['base_url']).rstrip('/') != str(_shipped).rstrip('/'):
                return ""
        if p == 'anthropic' and getattr(self, '_anthropic_key', ''):
            return self._anthropic_key
        names = [row['env_key']] if row.get('env_key') else []
        names += [n for n in _VENDOR_ENV_KEYS.get(p, ()) if n not in names]
        for n in names:
            v = _envval(n)
            if v:
                return v
        _own = f"give the program its own with `ai.connect {p}` / `key env.YOUR_KEY` / `ai.connect: done`"
        if names:
            raise RuntimeError(f"no API key for AI provider `{p}`: set {' or '.join(names)}, or {_own}.")
        raise RuntimeError(f"no API key for AI provider `{p}`: {_own}.")

    def _anthropic_client(self):
        """The Anthropic client for the key `_provider_key('anthropic')` chooses, built on first
        claude use. A gpt/gemini-only deployment never reaches this, so it needs neither the key nor
        the `anthropic` package. Rebuilt when the chosen key or address changes, so a key the
        program declares after a first call is the one its later calls carry."""
        if getattr(self, '_client', None) is not None and not hasattr(self, '_client_for'):
            return self._client                     # placed directly (a test), never built from a key
        try:
            key = self._provider_key('anthropic')
        except RuntimeError:
            raise RuntimeError(
                "This request needs a Claude model but ANTHROPIC_API_KEY is not set. Set it, or "
                "declare the program's own with `ai.connect anthropic` / `key env.YOUR_KEY`, or "
                "name a gpt*/gemini* model, or set MOHIO_AI_MODEL to a model your key supports.")
        base = self._provider_row('anthropic').get('base_url') or None
        want = (key, base)
        if getattr(self, '_client', None) is not None and self._client_for == want:
            return self._client
        import anthropic as _anthropic
        try:
            self._client = _anthropic.Anthropic(api_key=key, **({'base_url': base} if base else {}))
        except Exception as e:
            raise RuntimeError(
                f"This request needs a Claude model, and the Anthropic client could not start: {e}. "
                f"Check that ANTHROPIC_API_KEY, or the key the program declares with `ai.connect anthropic`, "
                f"is a valid key, or name a gpt*/gemini* model, or set MOHIO_AI_MODEL to a model your key "
                f"supports.")
        self._client_for = want
        return self._client

    def _tick(self):
        """Count one provider call and enforce the per-session cap (MOHIO_AI_CALL_CAP; 0 = unlimited).
        Per-session = per runtime instance (one per request under `mio serve`). Uses getattr so a
        bare object built via __new__ (used in unit tests of _complete routing) still works."""
        self._calls = getattr(self, "_calls", 0) + 1
        cap = getattr(self, "_call_cap", 0)
        if cap and self._calls > cap:
            raise RuntimeError(
                f"AI call cap reached: {cap} calls per session (MOHIO_AI_CALL_CAP). "
                f"This session attempted {self._calls}.")

    def set_response(self, decision_name: str, result: Any,
                     confidence: float = 0.95):
        """
        Pre-configure a response for a named decision.
        Overrides bypass the API — used for testing.
        """
        self._overrides[decision_name] = AiDecision(
            result=result,
            confidence=confidence,
            model="override",
            inputs={},
        )

    def register_chain(self, chain_name: str, providers: list) -> ResolvedChain:
        """Register an ai.connect declaration. Each entry carries provider identity ({provider,
        model}); a bare string is normalized to {provider: <string>, model: None} so an old chain of
        model-id strings still works. Resolution happens lazily on first use."""
        entries = [p if isinstance(p, dict) else {'provider': str(p), 'model': None}
                   for p in (providers or [])]
        chain = ResolvedChain(chain_name, entries)
        self._chains[chain_name] = chain
        return chain

    def egress_destination(self, chain_name=None, model_override=None):
        """The address a call with this routing reaches, or None for a provider's own endpoint.
        Mirrors decide()'s routing exactly: an explicit model goes to its vendor; a resolved
        `ai.connect` chain goes to its active provider's row. The interpreter asks this so the
        protected-data rule can tell a local model at a loopback address from a remote one."""
        if model_override or not chain_name:
            return None
        chain = (getattr(self, '_chains', None) or {}).get(chain_name)
        if chain is None or not getattr(chain, 'resolved', False) or not getattr(chain, 'active_provider', None):
            return None
        return self._endpoint_of(_entry_provider(chain.active_provider))

    def _endpoint_of(self, provider):
        """The base_url a provider's row routes to, for the resolved-provider record (so a grok/groq
        mix-up is visible as the actual vendor URL rather than silent)."""
        row = (getattr(self, '_provider_table', None) or {}).get(str(provider))
        return (row or {}).get('base_url') if row else None

    def resolve_chain(self, chain_name: str, ping: bool = True) -> Optional[str]:
        """
        Resolve which provider in the chain is currently available.
        Tests each provider with a minimal ping. Caches the result.
        This is the on.resolve step — pay this cost once, before any loops.

        `ping=False` (ai.create image / video / audio) takes the first entry without a test call:
        the ping is a chat completion, which an image, video or speech model cannot answer, so it
        would mark every media provider unreachable and bill a call for the privilege. A media
        entry that fails is advanced past at the call instead, as a mid-loop fallback is.
        """
        if chain_name not in self._chains:
            return None

        chain = self._chains[chain_name]
        if chain.resolved:
            return chain.active_provider  # Already resolved — free
        if not ping:
            chain.resolve(lambda _entry: True)
            return chain.active_provider

        def test_provider(entry) -> bool:
            """Ping a provider with a minimal request to check availability, routed by the provider's
            row (so a coder-declared or non-OpenAI provider is pinged at its own endpoint)."""
            try:
                self._complete_provider(_entry_provider(entry), _entry_model(entry),
                                        "Reply with: ok", "ping", temperature=0, max_tokens=5)
                return True
            except AiAnswerRepeatsKey as e:
                # The provider answered, so it is not unreachable: its answer was refused. Kept on the
                # chain, so a chain that resolves to nothing says why instead of "unreachable".
                e.provider = e.provider or _entry_label(entry)
                chain.answer_refused = e
                print(f"  [ai.connect] Provider {_entry_label(entry)!r} answer refused: {e}")
                return False
            except Exception as e:
                print(f"  [ai.connect] Provider {_entry_label(entry)!r} unavailable: {type(e).__name__}")
                return False

        resolved = chain.resolve(test_provider)
        if resolved:
            _prov = _entry_provider(chain.active_provider)
            _ep = self._endpoint_of(_prov)
            # RECORD THE RESOLVED PROVIDER AND ITS ENDPOINT, so a wrong-vendor call (grok vs groq) is
            # visible as the actual URL rather than silent. Verbose here; the interpreter also carries
            # it into the audit record.
            _at = f" at {_ep}" if _ep else ""
            print(f"  [ai.connect] '{chain_name}' resolved → {_entry_label(chain.active_provider)}{_at}")
        else:
            print(f"  [ai.connect] WARNING: no providers available for '{chain_name}'")
        return chain.active_provider

    def _complete(self, model, system, user, temperature=None, max_tokens=None):
        """Dispatch a completion to the right provider based on model name.
        Returns a CompletionResult (text + real input/output token counts, 2026-08-06 --
        see CompletionResult's docstring for why). Reads each provider's key from env.
        This is the single seam that makes ai.connect multi-provider work."""
        if not model:
            raise AiProviderError(
                "This run has no default AI provider: its only key is the one an `ai.connect` names, "
                "so the call has to name that connection. Add `using NAME` to the block, or set "
                "ANTHROPIC_API_KEY, OPENAI_API_KEY or GEMINI_API_KEY for a default.", stage="call")
        self._tick()
        mt = max_tokens or MAX_TOKENS
        m = (model or "").lower()
        if m.startswith("claude") or "sonnet" in m or "haiku" in m or "opus" in m:
            _sampling_kwargs, _sampling_mode = anthropic_sampling(temperature)
            try:
                msg = self._anthropic_client().messages.create(
                    model=model, max_tokens=mt, system=system,
                    messages=[{"role": "user", "content": user}],
                    **_sampling_kwargs
                )
            except TypeError as _sdk_err:
                # THE INSTALLED SDK DOES NOT TAKE THIS CALL, and the raw error names somebody
                # else's keyword argument and nothing about Mohio. Measured: anthropic 1.0.0
                # removed `temperature` from messages.create -- not renamed, not moved, gone --
                # and requirements ask for `>=0.96.0`, which 1.0.0 satisfies. So a fresh install
                # gets an SDK this code cannot call, and the first real AI call a pioneer makes
                # dies with `Messages.create() got an unexpected keyword argument 'temperature'`.
                #
                # NOT SILENTLY DROPPED AND RETRIED. Temperature is the model's sampling knob, set
                # per decision, and a decision that quietly runs at a different temperature than
                # the program asked for is not the same decision -- which matters most in exactly
                # the audited case this language is for. The refusal says what to do instead.
                if 'temperature' not in str(_sdk_err):
                    raise
                self._raise_temperature_refusal(_sdk_err)
            if not msg.content:
                raise ValueError("Anthropic returned empty content")
            usage = getattr(msg, 'usage', None)
            return CompletionResult(
                text=msg.content[0].text,
                input_tokens=_require_count(
                    getattr(usage, 'input_tokens', None),
                    usage is not None and getattr(usage, 'input_tokens', None) is not None,
                    'input_tokens', 'Anthropic'),
                output_tokens=_require_count(
                    getattr(usage, 'output_tokens', None),
                    usage is not None and getattr(usage, 'output_tokens', None) is not None,
                    'output_tokens', 'Anthropic'),
                resolved_model=str(getattr(msg, 'model', '') or ''),
                sampling=_sampling_mode,
                truncated=(getattr(msg, 'stop_reason', None) == 'max_tokens'),
            )
        if m.startswith("gpt") or m.startswith("o1") or m.startswith("o3") or m.startswith("openai"):
            # the `openai` row's address; with no api_key passed, the wire asks `_provider_key("openai")`
            # for the key, the program's own when it declared one (BYOK)
            return self._complete_openai(model, system, user, temperature, mt,
                                         base_url=self._provider_base("openai"))
        if m.startswith("gemini") or m.startswith("google"):
            return self._complete_gemini(model, system, user, temperature, mt)
        raise RuntimeError(
            f"ai.connect: unknown provider/model '{model}'. "
            f"Supported prefixes: claude*, gpt*/o1*/o3*, gemini*.")

    def _complete_provider(self, provider, model, system, user,
                           temperature=None, max_tokens=None):
        """Route a completion by the PROVIDER's row, not by the model-name prefix. This is what lets
        a coder-declared or non-OpenAI provider work: an openai-format row (openai, groq, kimi, a
        local llama) goes through the raw-HTTP wire at the row's own base_url with its own key; an
        anthropic/gemini row keeps the SDK/native client. A provider NOT in the table is treated as a
        bare model id and prefix-routed through `_complete` (back-compat for a chain of plain model
        strings)."""
        # getattr default: a runtime built via __new__ (some tests) has no table -- treat as empty,
        # so an unregistered provider falls through to prefix routing exactly as before.
        _table = getattr(self, '_provider_table', None) or {}
        row = _table.get(str(provider)) if provider else None
        if row is None:
            # Not a registered provider name -- treat `provider` as a model id (old chains stored
            # model strings) and route by prefix.
            return self._complete(model or provider, system, user, temperature, max_tokens)
        if not model:
            raise RuntimeError(
                f"provider '{provider}' was named with no model; ai.connect needs an explicit model "
                f"string (Mohio keeps no per-provider default model).")
        _af = row.get("api_format")
        fmt = str(_af) if _af else "openai"   # a row always carries api_format; openai is the wire default
        if fmt == "openai":
            # Counted against MOHIO_AI_CALL_CAP like every other call. This branch never reached
            # `_complete`, so a chain on an openai-format provider was never counted (found beside the
            # BYOK fix, 2026-12-05): the cap a program set did not cap it.
            self._tick()
            return self._complete_openai(model, system, user, temperature,
                                         max_tokens or MAX_TOKENS,
                                         base_url=self._provider_base(provider),
                                         env_key=row.get("env_key"),
                                         api_key=self._provider_key(provider))
        if fmt == "anthropic_sdk" and row.get("base_url"):
            # Honor a coder-declared endpoint for anthropic-wire: the installed SDK accepts base_url
            # (established 2026-09-30), so route through a client built at that address.
            self._tick()
            return self._complete_anthropic_at(
                model, system, user, temperature, max_tokens or MAX_TOKENS,
                base_url=row["base_url"], api_key=self._provider_key(provider))
        # anthropic_sdk (no custom endpoint) / gemini_native keep their dedicated clients; `_complete`
        # routes them by the model prefix (claude* -> SDK, gemini* -> native).
        return self._complete(model, system, user, temperature, max_tokens)

    def _complete_anthropic_at(self, model, system, user, temperature, max_tokens,
                               base_url, api_key):
        """An anthropic-wire completion against a coder-declared endpoint (a proxy/gateway). Reuses
        anthropic_sampling() so the SDK-version temperature handling is identical to the default path;
        the only difference is the client is built at `base_url` rather than the cached default one."""
        import anthropic as _anthropic
        client = _anthropic.Anthropic(api_key=api_key, base_url=base_url)
        _sampling_kwargs, _sampling_mode = anthropic_sampling(temperature)
        msg = client.messages.create(
            model=model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": user}], **_sampling_kwargs)
        if not msg.content:
            raise ValueError("Anthropic returned empty content")
        usage = getattr(msg, "usage", None)
        return CompletionResult(
            text=msg.content[0].text,
            input_tokens=_require_count(
                getattr(usage, "input_tokens", None),
                usage is not None and getattr(usage, "input_tokens", None) is not None,
                "input_tokens", "Anthropic"),
            output_tokens=_require_count(
                getattr(usage, "output_tokens", None),
                usage is not None and getattr(usage, "output_tokens", None) is not None,
                "output_tokens", "Anthropic"),
            resolved_model=str(getattr(msg, "model", "") or ""),
            sampling=_sampling_mode,
            truncated=(getattr(msg, "stop_reason", None) == "max_tokens"))

    def _raise_temperature_refusal(self, sdk_err):
        """The SDK took the call and refused the parameter anyway. Say so in Mohio's own words.

        WHY THIS SURVIVES THE FEATURE CHECK. Detection asks the signature, and a signature can be
        wrong about the call: a wrapper, a proxy client, a **kwargs that forwards to something
        stricter. When that happens the raw error names somebody else's keyword argument and
        nothing about Mohio, which is the failure a pioneer actually hit on a fresh install.
        """
        try:
            import anthropic as _a
            _ver = getattr(_a, '__version__', 'unknown')
        except Exception:                               # noqa: BLE001
            _ver = 'unknown'
        raise AiProviderError(
            "the installed anthropic SDK (%s) accepted this call but refused `temperature`. "
            "Version 1.0 removed it from messages.create.\n"
            "    Install an SDK that still takes it:  pip install \"anthropic<1.0.0\"\n"
            "    Temperature is not dropped automatically on purpose: it is the model's "
            "sampling knob, and an audited decision that quietly ran at a different "
            "temperature than the program asked for is a different decision."
            % _ver) from sdk_err

    def _complete_openai(self, model, system, user, temperature, max_tokens,
                         base_url=None, env_key=None, api_key=None):
        """The OpenAI chat-completions wire. The endpoint and key default to OpenAI's own, but a
        provider ROW supplies its own `base_url` and `env_key` (or a resolved `api_key`) so every
        openai-format provider -- groq, kimi, qwen, a local llama on localhost -- reaches the same
        code at a different address. `{base_url}/chat/completions` is the request URL."""
        import json as _json, urllib.request
        # The key comes from `_provider_key` (the one place a credential is chosen): every caller in
        # this file passes it. `api_key=None` is only a direct caller that resolved nothing, which
        # gets the env var it named or the `openai` row; "" is a declared keyless address (no header).
        if api_key is None:
            if env_key:
                api_key = _envval(env_key)
                if not api_key:
                    raise RuntimeError("`%s` not set" % env_key)
            else:
                api_key = self._provider_key("openai")
        key = str(api_key).strip().strip('"').strip("'")
        _base = (base_url if base_url else "https://api.openai.com/v1").rstrip("/")
        body = _json.dumps({
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature if temperature is not None else 1.0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }).encode()
        req = urllib.request.Request(
            _base + "/chat/completions", data=body,
            headers=dict(_auth_header(key), **{"Content-Type": "application/json"}), method="POST")
        # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
        with urllib.request.urlopen(req, timeout=60) as r:
            data = _answer_loads(r.read().decode(), "the AI provider's answer", _provider_label(model))
        usage = data.get("usage")
        _u = usage if isinstance(usage, dict) else {}
        return CompletionResult(
            text=data["choices"][0]["message"]["content"],
            input_tokens=_require_count(_u.get("prompt_tokens"),
                                        _u.get("prompt_tokens") is not None,
                                        "prompt_tokens", _provider_label(model)),
            output_tokens=_require_count(_u.get("completion_tokens"),
                                         _u.get("completion_tokens") is not None,
                                         "completion_tokens", _provider_label(model)),
            resolved_model=str(data.get("model", "") or ""),
            truncated=(data["choices"][0].get("finish_reason") == "length"),
            # THIS PROVIDER TAKES THE PARAMETER, and the value sent is the one recorded. The
            # Anthropic path has to feature-detect because its SDK dropped the argument; this
            # one is a plain HTTP field, so there is nothing to detect and nothing conditional
            # about it. The record still has to say so: an auditor comparing two decisions
            # cannot be left to infer the sampling state from which provider answered.
            sampling="temperature applied: %s" % (
                temperature if temperature is not None else 1.0),
        )

    def _gemini_url(self, provider, model, method):
        """A Gemini REST address on the provider's row, carrying the key `_provider_key` chose."""
        key = self._provider_key(provider)
        return (f"{self._provider_base(provider)}/models/{model}:{method}"
                + (f"?key={key}" if key else ""))

    def _complete_gemini(self, model, system, user, temperature, max_tokens):
        import json as _json, urllib.request
        url = self._gemini_url("gemini", model, "generateContent")
        body = _json.dumps({
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {
                "temperature": temperature if temperature is not None else 1.0,
                "maxOutputTokens": max_tokens},
        }).encode()
        req = urllib.request.Request(url, data=body,
            headers={"Content-Type": "application/json"}, method="POST")
        # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
        with urllib.request.urlopen(req, timeout=60) as r:
            data = _answer_loads(r.read().decode(), "the AI provider's answer", "gemini")
        # Field names per Gemini's documented generateContent response shape
        # (usageMetadata.promptTokenCount / .candidatesTokenCount). NOT live-verified
        # against a real Gemini response in this build (no key available) -- flagging
        # that explicitly rather than overclaiming; verify against a real call before
        # relying on Gemini cost figures specifically.
        usage = data.get("usageMetadata")
        _u = usage if isinstance(usage, dict) else {}
        return CompletionResult(
            text=data["candidates"][0]["content"]["parts"][0]["text"],
            input_tokens=_require_count(_u.get("promptTokenCount"),
                                        _u.get("promptTokenCount") is not None,
                                        "promptTokenCount", "Gemini"),
            output_tokens=_require_count(_u.get("candidatesTokenCount"),
                                         _u.get("candidatesTokenCount") is not None,
                                         "candidatesTokenCount", "Gemini"),
            # `modelVersion` per Gemini's documented response shape. Carries the same
            # not-live-verified caveat as the token counts directly above.
            resolved_model=str(data.get("modelVersion", "") or ""),
            # Sent inside generationConfig rather than at the top level, but sent, and by the
            # same reasoning as the OpenAI sibling above.
            sampling="temperature applied: %s" % (
                temperature if temperature is not None else 1.0),
            truncated=(str((data.get("candidates") or [{}])[0].get("finishReason", "")).upper()
                       == "MAX_TOKENS"),
        )

    # ── Pre-call token estimation (C, 2026-08-06 -- the cost-cap fix's second slice) ──
    # Real per-provider token counting, no heuristic, ever: a character-count guess was
    # considered and rejected (requirements.txt has the full reasoning) because pre-call
    # refusal exists specifically to catch a breach before it happens, and an inaccurate
    # estimate defeats that in either direction -- wrongly refusing a valid call, or
    # wrongly letting a real breach through. Each provider gets its own accurate method:
    # Claude has messages.count_tokens (SDK-native), Gemini has its own :countTokens REST
    # endpoint (confirmed 2026-08-06 against ai.google.dev -- NOT the same bucket as GPT,
    # checked rather than assumed), GPT has neither, so it genuinely needs tiktoken.
    def estimate_input_tokens(self, model, messages, system=None, tools=None):
        m = (model or "").lower()
        if m.startswith("claude") or "sonnet" in m or "haiku" in m or "opus" in m:
            return self._estimate_tokens_claude(model, messages, system, tools)
        if m.startswith("gpt") or m.startswith("o1") or m.startswith("o3") or m.startswith("openai"):
            return self._estimate_tokens_openai(model, messages, system)
        if m.startswith("gemini") or m.startswith("google"):
            return self._estimate_tokens_gemini(model, messages, system)
        raise RuntimeError(
            f"ai.agent pre-call cost estimate: unknown provider/model '{model}'. "
            f"Supported prefixes: claude*, gpt*/o1*/o3*, gemini*.")

    def _estimate_tokens_claude(self, model, messages, system=None, tools=None):
        """Real, exact input-token count via the Anthropic SDK's own count_tokens --
        the same call agent_turn() and _complete() would send, so the estimate reflects
        the real upcoming request, not an approximation of it."""
        kwargs = dict(model=model, messages=messages or [])
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        result = self._anthropic_client().messages.count_tokens(**kwargs)
        return result.input_tokens

    def _estimate_tokens_openai(self, model, messages, system=None):
        """GPT has no count-tokens API call -- tiktoken is the accurate, offline
        alternative (network-free, so this adds no latency to the boundary-gate check).
        Falls back to a modern general encoding for a model tiktoken does not
        recognize by name, rather than failing the estimate outright."""
        import tiktoken
        try:
            enc = tiktoken.encoding_for_model(model)
        except KeyError:
            enc = tiktoken.get_encoding("o200k_base")
        total = len(enc.encode(system)) if system else 0
        for msg in (messages or []):
            content = msg.get("content", "") if isinstance(msg, dict) else msg
            total += len(enc.encode(str(content)))
        return total

    def _estimate_tokens_gemini(self, model, messages, system=None):
        """Real, exact input-token count via Gemini's own :countTokens REST endpoint --
        confirmed to exist 2026-08-06 (ai.google.dev/api/tokens), same class of real
        provider-native method as Claude's count_tokens, not a GPT-style tiktoken
        workaround. Response field is totalTokens (distinct from generateContent's own
        usageMetadata.promptTokenCount -- a different endpoint, a different response
        shape). NOT live-verified against a real Gemini response in this build (no key
        available) -- flagging rather than overclaiming, same as _complete_gemini's own
        usage-field note."""
        import json as _json, urllib.request
        url = self._gemini_url("gemini", model, "countTokens")
        contents = [{"role": "user", "parts": [{"text": str(
            msg.get("content", "") if isinstance(msg, dict) else msg)}]}
            for msg in (messages or [])]
        if system:
            body = {"generateContentRequest": {
                "contents": contents,
                "systemInstruction": {"parts": [{"text": system}]}}}
        else:
            body = {"contents": contents}
        req = urllib.request.Request(url, data=_json.dumps(body).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
        with urllib.request.urlopen(req, timeout=30) as r:
            data = _answer_loads(r.read().decode(), "the AI provider's answer", "gemini")
        return _require_count(data.get("totalTokens"), data.get("totalTokens") is not None,
                              "totalTokens", "Gemini")

    # ── ai.create generators: text / image / video / audio (multi-provider) ───
    # WHERE A GENERATION GOES. With `using NAME` the chain the program declared is the ONLY place it
    # may go (RULED by Ron 2026-10-09 for the ai.* blocks, built for ai.create 2026-12-05): its active
    # entry's provider and model, never a model named beside it. Without `using`, the model name picks
    # the vendor. Either way the call carries the key `_provider_key` chooses for that provider, so a
    # key the program declared is the one that pays.
    def _names_both(self, who, chain_name, model):
        return AiProviderError(
            f"{who} names both `using {chain_name}` and `model \"{model}\"`, so it "
            f"cannot tell which one decides where the request goes. Name the model inside the "
            f"chain instead, for example `{chain_name} model \"{model}\"` under its "
            f"`order`, and keep `using {chain_name}` on the block.",
            stage="call", provider=f"ai.connect chain {chain_name}")

    def _chain_unusable(self, chain_name, who):
        """Why a chain a block named with `using` cannot take the call. One wording for ai.decide and
        ai.create, so on.failure sees the same failure from either."""
        chain = (getattr(self, '_chains', None) or {}).get(chain_name)
        if chain is None and chain_name in (getattr(self, '_provider_table', None) or {}):
            # A standalone `ai.connect NAME / address / key` defines a PROVIDER, with no
            # model and no order, so there is no chain to send this call to.
            reason = (f"`{chain_name}` is a provider, not a chain: its `ai.connect` gives an "
                      f"address and a key but no `order`, so there is no model to call. Give "
                      f"it one, for example `order` / `{chain_name} model \"<model>\"` / "
                      f"`order: done` inside the same `ai.connect`.")
        elif chain is None:
            reason = (f"ai.connect chain '{chain_name}' is not registered "
                      f"(no ai.connect block declared it) -- {who} "
                      f"named it with 'using {chain_name}' but there is "
                      f"nothing to resolve.")
        elif not chain.resolved and getattr(chain, 'answer_refused', None) is not None:
            # A provider answered and its answer was refused (a key named twice): that is the reason,
            # in its own words, not "unreachable".
            return chain.answer_refused
        elif not chain.resolved:
            reason = (f"ai.connect chain '{chain_name}' failed to resolve -- "
                      f"every declared provider was unreachable.")
        else:
            reason = (f"ai.connect chain '{chain_name}' is exhausted -- "
                      f"every provider in it has failed.")
        return AiProviderError(reason, stage="call", provider=f"ai.connect chain {chain_name}")

    def chain_model(self, chain_name):
        """The model a resolved chain's active entry names, for pricing a call before it is made."""
        chain = (getattr(self, '_chains', None) or {}).get(chain_name)
        if chain is None or not chain.resolved or not chain.active_provider:
            return None
        return _entry_model(chain.active_provider) or _entry_provider(chain.active_provider)

    def last_route(self):
        """(provider, model) of the generation that last ANSWERED, for the record a governed step
        writes: what made the content, never what was asked for or the text default."""
        return getattr(self, '_last_route', None)

    def _through_chain(self, chain_name, who, call):
        """Run `call(provider, model)` on the chain's active entry; on a provider failure advance the
        chain once and retry, exactly as ai.decide does. Exhaustion refuses, naming the chain."""
        chain = (getattr(self, '_chains', None) or {}).get(chain_name)
        if chain is None or not chain.resolved or not chain.active_provider:
            raise self._chain_unusable(chain_name, who)
        entry = chain.active_provider
        try:
            return call(_entry_provider(entry), _entry_model(entry) or _entry_provider(entry))
        except AiProviderError:
            raise                                   # a refusal about the route, not an outage
        except Exception as e:
            nxt = chain.fallback(reason=f"{type(e).__name__}: {e}")
            if not nxt:
                raise AiProviderError(
                    f"{who}: every provider in `using {chain_name}` failed; the last: "
                    f"{type(e).__name__}: {e}", stage="call",
                    provider=f"ai.connect chain {chain_name}", status=_http_status(e)) from e
            print(f"  [ai.connect] Retrying with {_entry_label(nxt)}...")
            return call(_entry_provider(nxt), _entry_model(nxt) or _entry_provider(nxt))

    def generate_text_result(self, *, goal, persona="", context="", style="",
                             model=None, temperature=None, max_tokens=None, chain_name=None):
        """Text generation returning the FULL CompletionResult (text + tokens + `truncated`), so a
        caller enforcing a token ceiling can tell a completed answer from one cut off at the cap
        (Batch 31). `generate_text` keeps returning bare text for every existing caller."""
        system = ("You are a generation assistant. Produce only the requested "
                  "content, with no preamble or commentary.")
        if persona:
            system += f" Voice: {persona}."
        if style:
            system += f" Style: {style}."
        user = goal or ""
        if context:
            user = f"{user}\n\nContext: {context}"
        if chain_name:
            if model:
                raise self._names_both("ai.create text", chain_name, model)
            if not getattr(self._chains.get(chain_name), 'resolved', False):
                self.resolve_chain(chain_name)

            def _call(provider, mdl):
                res = self._complete_provider(provider, mdl, system, user, temperature, max_tokens)
                self._last_route = (provider, mdl)
                return res
            return self._through_chain(chain_name, "ai.create text", _call)
        model = model or self._model
        res = self._complete(model, system, user, temperature, max_tokens)
        self._last_route = (_provider_label(model), model)
        return res

    def generate_text(self, *, goal, persona="", context="", style="",
                      model=None, temperature=None, max_tokens=None, chain_name=None):
        """Text generation — reuses the multi-provider _complete dispatch
        (Claude / GPT / Gemini, routed by model name)."""
        return self.generate_text_result(goal=goal, persona=persona, context=context, style=style,
                                         model=model, temperature=temperature,
                                         max_tokens=max_tokens, chain_name=chain_name).text

    # The vendor a model name picks for a media kind when no chain is named, and the media each wire
    # can make. A chain entry names its provider outright, so it skips the first table.
    _MEDIA_BY_MODEL = {
        "image": ((("dall-e", "gpt-image", "openai"), "openai"), (("imagen", "gemini", "google"), "gemini")),
        "video": ((("sora", "openai"), "openai"), (("veo", "gemini", "google"), "gemini")),
        "audio": ((("eleven",), "elevenlabs"), (("",), "openai")),
    }
    _MEDIA_UNKNOWN = {"image": "dall-e-3, gpt-image-1, imagen-3.0-*",
                      "video": "sora-2, veo-3.0-*", "audio": "tts-1, gpt-4o-mini-tts, eleven_*"}

    def _media_wire(self, kind, provider, model):
        """Which built wire makes this kind on this provider: `openai`, `gemini` or `elevenlabs`.
        Asks the provider's row (its api_format), so a program's own openai-format provider makes
        images at its own address. A provider that cannot make the kind refuses, naming it."""
        row = self._provider_row(provider)
        if not row and provider not in _VENDOR_BASE:
            raise AiProviderError(
                f"ai.create {kind}: `{provider}` is not a provider this program or Mohio knows.",
                stage="call", provider=str(provider))
        if kind == "audio" and str(model or "").lower().startswith("eleven"):
            return "elevenlabs"
        fmt = row.get("api_format") or ("gemini_native" if provider == "gemini" else "openai")
        if fmt == "openai":
            return "openai"
        if fmt == "gemini_native" and kind in ("image", "video"):
            return "gemini"
        raise AiProviderError(
            f"ai.create {kind}: provider `{provider}` cannot make {kind} in this release. "
            f"{kind.capitalize()} runs on an openai-format provider"
            + (" or gemini." if kind in ("image", "video") else ", or ElevenLabs with an eleven_* model."),
            stage="call", provider=str(provider))

    @staticmethod
    def _not_on_provider(kind, written, provider):
        """A clause the program wrote that the provider this call goes to cannot honour. Refused,
        naming the provider, instead of sent nowhere (2026-12-06): the Gemini image and video wires
        take no size, and ElevenLabs speech takes no pace."""
        return AiProviderError(
            f"ai.create {kind}: `{written}` cannot be applied on `{provider}`, which takes no "
            f"{written.split()[0]} for {kind}, so writing it would change nothing. Remove the line, "
            f"or route this {kind} to a provider that takes it.",
            stage="call", provider=str(provider))

    def _generate_media(self, kind, model, chain_name, run):
        """Route one media generation and record what answered. `run(wire, provider, model)` makes
        the call. Each attempt counts against MOHIO_AI_CALL_CAP."""
        def _call(provider, mdl):
            wire = self._media_wire(kind, provider, mdl)
            self._tick()
            out = run(wire, provider, mdl)
            self._last_route = (provider, mdl)
            return out
        if chain_name:
            if model:
                raise self._names_both(f"ai.create {kind}", chain_name, model)
            self.resolve_chain(chain_name, ping=False)
            return self._through_chain(chain_name, f"ai.create {kind}", _call)
        model = model or {"image": DEFAULT_IMAGE_MODEL, "video": DEFAULT_VIDEO_MODEL,
                          "audio": DEFAULT_AUDIO_MODEL}[kind]
        m = str(model).lower()
        provider = next((p for prefixes, p in self._MEDIA_BY_MODEL[kind] if m.startswith(prefixes)), None)
        if provider is None:
            raise RuntimeError(
                f"ai.create {kind}: unknown model '{model}'. Supported: {self._MEDIA_UNKNOWN[kind]}.")
        return _call(provider, model)

    def generate_image(self, *, goal, style="", negative="", size=None,
                       model=None, n=1, chain_name=None):
        """Image generation. dall-e-* / gpt-image-* -> OpenAI ; imagen-* -> Google; or the chain
        `using` names."""
        prompt = goal or ""
        if style:
            prompt += f". Style: {style}"
        if negative:
            prompt += f". Do not include: {negative}"

        def run(wire, provider, mdl):
            if wire == "openai":
                return self._image_openai(mdl, prompt, size, n, provider=provider)
            if size:
                raise self._not_on_provider("image", f"size {size}", provider)
            return self._image_google(mdl, prompt, provider=provider)
        return self._generate_media("image", model, chain_name, run)

    def _image_openai(self, model, prompt, size, n=1, provider="openai"):
        import json as _json, urllib.request
        key = self._provider_key(provider)
        body = _json.dumps({"model": model, "prompt": prompt,
                            "size": size or "1024x1024", "n": n}).encode()
        req = urllib.request.Request(
            f"{self._provider_base(provider)}/images/generations", data=body,
            headers=dict(_auth_header(key), **{"Content-Type": "application/json"}), method="POST")
        # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
        with urllib.request.urlopen(req, timeout=120) as r:
            data = _answer_loads(r.read().decode(), "the AI provider's answer", provider)
        item = data["data"][0]
        handle = item.get("url") or item.get("b64_json")
        if not handle:
            # T1-SILENT-SWEEP-BATCH6-10 (2026-08-15): a response with neither field used to
            # return None, silently treated by the caller as a valid image handle -- an image
            # that structurally does not exist looked like a successful generation.
            raise RuntimeError(
                f"ai.create image (OpenAI, {model}): the API call succeeded but the response "
                f"contains neither 'url' nor 'b64_json' -- no image data was returned. "
                f"Raw item keys: {list(item.keys())}")
        return handle

    def _image_google(self, model, prompt, provider="gemini"):
        import json as _json, urllib.request
        url = self._gemini_url(provider, model, "predict")
        body = _json.dumps({"instances": [{"prompt": prompt}],
                            "parameters": {"sampleCount": 1}}).encode()
        req = urllib.request.Request(url, data=body,
            headers={"Content-Type": "application/json"}, method="POST")
        # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
        with urllib.request.urlopen(req, timeout=120) as r:
            data = _answer_loads(r.read().decode(), "the AI provider's answer", provider)
        preds = data.get("predictions", [{}])
        handle = preds[0].get("bytesBase64Encoded") or preds[0].get("image")
        if not handle:
            # T1-SILENT-SWEEP-BATCH6-10 (2026-08-15): same sibling gap as the OpenAI image
            # path above -- a response with neither field used to return None as if it were
            # a valid handle.
            raise RuntimeError(
                f"ai.create image (Google, {model}): the API call succeeded but the response "
                f"contains neither 'bytesBase64Encoded' nor 'image' -- no image data was "
                f"returned. Raw prediction keys: {list(preds[0].keys()) if preds else []}")
        return handle

    def generate_video(self, *, goal, style="", duration=None, size=None, model=None,
                       chain_name=None):
        """Video generation (async create + poll). sora-* -> OpenAI ; veo-* -> Google; or the chain
        `using` names. Returns a URL or job reference."""
        prompt = goal or ""
        if style:
            prompt += f". Style: {style}"

        def run(wire, provider, mdl):
            if wire == "openai":
                return self._video_openai(mdl, prompt, duration, size, provider=provider)
            if size:
                raise self._not_on_provider("video", f"size {size}", provider)
            return self._video_google(mdl, prompt, duration, provider=provider)
        return self._generate_media("video", model, chain_name, run)

    def _video_openai(self, model, prompt, duration, size, provider="openai"):
        import json as _json, time as _t, urllib.request
        key = self._provider_key(provider)
        base = self._provider_base(provider)
        hdr = dict(_auth_header(key), **{"Content-Type": "application/json"})
        payload = {"model": model, "prompt": prompt}
        if duration:
            payload["seconds"] = str(int(duration))
        if size:
            payload["size"] = size
        req = urllib.request.Request(f"{base}/videos",
                                     data=_json.dumps(payload).encode(),
                                     headers=hdr, method="POST")
        # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
        with urllib.request.urlopen(req, timeout=60) as r:
            job = _answer_loads(r.read().decode(), "the AI provider's answer", provider)
        job_id = job.get("id")
        for _ in range(120):  # poll up to ~10 min
            if job.get("status") in ("completed", "succeeded"):
                break
            if job.get("status") in ("failed", "cancelled"):
                raise RuntimeError(f"video job {job_id} {job.get('status')}")
            _t.sleep(5)
            preq = urllib.request.Request(f"{base}/videos/{job_id}", headers=hdr)
            # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
            with urllib.request.urlopen(preq, timeout=30) as r:
                job = _answer_loads(r.read().decode(), "the AI provider's answer", provider)
        # T1-SILENT-SWEEP-BATCH6-10 (2026-08-15): the loop used to fall through with no
        # timeout check, `return job.get("url") or job_id` then silently returned the BARE
        # JOB ID as if it were a completed video URL -- an unfinished job looked identical
        # to a real one downstream. Checked here rather than relying on for/else so a job
        # that completes exactly on the final poll (no further status re-check) is also
        # caught, not just the exhausted-loop case.
        if job.get("status") not in ("completed", "succeeded"):
            raise RuntimeError(
                f"video job {job_id} did not complete within the poll window (~10 min); "
                f"last known status: {job.get('status')!r}")
        url = job.get("url")
        if not url:
            raise RuntimeError(
                f"video job {job_id} reports status={job.get('status')!r} but the response "
                f"has no 'url' -- no video was actually returned.")
        return url

    def _video_google(self, model, prompt, duration, provider="gemini"):
        import json as _json, time as _t, urllib.request
        key = self._provider_key(provider)
        base = self._provider_base(provider)
        _q = f"?key={key}" if key else ""
        url = self._gemini_url(provider, model, "predictLongRunning")
        params = {}
        if duration:
            params["durationSeconds"] = int(duration)
        body = _json.dumps({"instances": [{"prompt": prompt}],
                            "parameters": params}).encode()
        req = urllib.request.Request(url, data=body,
            headers={"Content-Type": "application/json"}, method="POST")
        # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
        with urllib.request.urlopen(req, timeout=60) as r:
            op = _answer_loads(r.read().decode(), "the AI provider's answer", provider)
        op_name = op.get("name")
        for _ in range(120):
            if op.get("done"):
                break
            _t.sleep(5)
            preq = urllib.request.Request(f"{base}/{op_name}{_q}")
            # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
            with urllib.request.urlopen(preq, timeout=30) as r:
                op = _answer_loads(r.read().decode(), "the AI provider's answer", provider)
        # T1-SILENT-SWEEP-BATCH6-10 (2026-08-15): sibling of the OpenAI video fix above --
        # the loop used to fall through with no timeout check, and the final `or op_name`
        # silently returned the bare OPERATION NAME as if it were a completed video URI.
        if not op.get("done"):
            raise RuntimeError(
                f"video operation {op_name} did not complete within the poll window "
                f"(~10 min).")
        resp = op.get("response", {})
        vids = resp.get("generatedVideos") or resp.get("videos") or [{}]
        uri = vids[0].get("video", {}).get("uri") or vids[0].get("uri")
        if not uri:
            raise RuntimeError(
                f"video operation {op_name} reports done=True but the response has no "
                f"video uri -- no video was actually returned.")
        return uri

    def generate_audio(self, *, goal, voice="", pace=None, style="", model=None, chain_name=None, **kw):
        """Text-to-speech. A8 (2026-07-31): OpenAI TTS by default (reuses the existing OpenAI seam,
        one REST call, no new dependency). Set MOHIO_AI_AUDIO_MODEL to an `eleven*` model (or pass a
        model starting `eleven`) to route to ElevenLabs for higher voice quality (podblaster.ai).
        Or the chain `using` names. Returns raw audio bytes."""
        def run(wire, provider, mdl):
            if wire == "elevenlabs":
                if pace:
                    raise self._not_on_provider("audio", f"pace {pace}", provider)
                return self._audio_elevenlabs(goal or "", voice, mdl, provider=provider)
            return self._audio_openai(goal or "", voice or "alloy", mdl, pace, provider=provider)
        return self._generate_media("audio", model, chain_name, run)

    def _audio_openai(self, text, voice, model, pace=None, provider="openai"):
        import json as _json, urllib.request
        key = self._provider_key(provider)
        # T1-SILENT-SWEEP-BATCH6-10 (2026-08-15): used to silently replace an explicit model
        # override with "tts-1" whenever it didn't happen to start with the literal string
        # "tts" -- contradicts this file's own "an explicit override wins outright"
        # principle, and this code has no business guessing at OpenAI's model-naming scheme.
        # `model` is never unset here -- generate_audio() already resolved it to
        # DEFAULT_AUDIO_MODEL before calling in, so there is no missing-value case left to
        # protect against; a genuinely wrong model name is the real API's to reject, loudly,
        # not this code's to silently "fix".
        payload = {"model": model, "input": text, "voice": voice or "alloy"}
        if pace:
            try: payload["speed"] = float(pace)
            except Exception: pass
        req = urllib.request.Request(
            f"{self._provider_base(provider)}/audio/speech", data=_json.dumps(payload).encode(),
            headers=dict(_auth_header(key), **{"Content-Type": "application/json"}), method="POST")
        # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()          # audio bytes (mp3)

    def _audio_elevenlabs(self, text, voice, model, provider="elevenlabs"):
        import json as _json, urllib.request
        key = self._provider_key(provider)
        voice_id = voice or _envval("MOHIO_AI_ELEVENLABS_VOICE", "21m00Tcm4TlvDq8ikWAM")
        url = f"{self._provider_base(provider) or _VENDOR_BASE['elevenlabs']}/text-to-speech/{voice_id}"
        body = _json.dumps({"text": text,
                            "model_id": _envval("MOHIO_AI_ELEVENLABS_MODEL", "eleven_multilingual_v2")}).encode()
        req = urllib.request.Request(url, data=body,
            headers=dict(({"xi-api-key": key} if key else {}), **{"Content-Type": "application/json"}),
            method="POST")
        # EGRESS-EXEMPT: AI provider transport; the AI boundary is gated in the interpreter (_egress_refuse('ai')) before any provider call
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()          # audio bytes (mp3)

    def agent_turn(self, *, messages, tools=None, model=None,
                   temperature=None, max_tokens=None, system=None):
        """One real agent turn: a single Messages API call with tools, translated
        into the simple AgentTurn contract the loop understands. The provider
        either answers (text) or asks to use one tool; the content-block detail
        is handled here so the loop never sees it. A provider failure RAISES
        AiProviderError (2026-08-04, Unit 2 of the same ruling as decide()):
        it used to return a fake text turn ("[provider error: ...]") that the
        loop's `if turn.kind == 'text'` treated as the agent finishing normally
        -- structurally identical to a genuine completion, with the failure
        text bound as if it were the agent's real answer. The interpreter's
        loop already correctly catches a raised exception here and routes to
        on.failure / not confident (now that AiAgentBlock's body is scanned
        for them the same way ai.decide's is)."""
        from mohio_interpreter import AgentTurn
        m  = model or self._model
        ml = m.lower()
        mt = max_tokens or 1024
        is_claude = ml.startswith("claude") or "sonnet" in ml or "haiku" in ml or "opus" in ml
        if not is_claude:
            # A8: route by prefix. gpt/gemini agent turns run the TEXT path -- tool-calling on those
            # providers needs per-provider tool-schema translation, deferred (see backlog).
            if tools:
                raise RuntimeError(
                    "multi-provider agent tool-calling is declared but not yet built: ai.agent tools "
                    f"run on Claude only for now. Use a claude* model for tool-using agents, or run "
                    f"without tools on '{m}'. Tracked for a future release.")
            try:
                _user = "\n".join(str(x.get("content", "")) if isinstance(x, dict) else str(x)
                                  for x in (messages or []))
                _res = self._complete(m, system or "You are an agent. Answer the request "
                                      "directly.",
                                      _user, temperature, mt)   # _complete ticks the cap
            except AiAnswerRepeatsKey:
                raise                       # the answer refused, in its own words (response validation)
            except Exception as e:
                raise AiProviderError(f"ai.agent provider call failed: {type(e).__name__}: {e}",
                                      stage="call", provider=_provider_label(m),
                                      status=_http_status(e))
            _tokens = _res.input_tokens + _res.output_tokens
            # Price the model that ANSWERED, not the requested alias -- the same rule decide() uses
            # for its audit cost. The provider-reported id when it gave one, else the requested model.
            _priced = _res.resolved_model if getattr(_res, 'resolved_model', '') else m
            _cost = _cost_for_tokens(_priced, _res.input_tokens, _res.output_tokens)
            return AgentTurn(kind='text', text=_res.text or "Done.", tokens=_tokens, cost=_cost)
        # Claude: the full tool-capable path.
        self._tick()
        # THE SECOND PLACE THE PARAMETER IS SENT. Found by sweeping for the first one: the
        # agent's tool-capable path builds its own kwargs, so fixing the completion path alone
        # would have left every agent turn raising on the same SDK.
        _agent_sampling, _ = anthropic_sampling(temperature)
        kwargs = dict(model=m, max_tokens=mt, messages=messages, **_agent_sampling)
        # The agent's GOAL travels in the system role, separate from the context/tool-result
        # data in the user turns (Q99 Fix C). Passing it as another user message would put the
        # instruction on the same footing as the data it is supposed to govern.
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        try:
            msg = self._anthropic_client().messages.create(**kwargs)
        except Exception as e:
            raise AiProviderError(f"ai.agent provider call failed: {type(e).__name__}: {e}",
                                  stage="call", provider="anthropic", status=_http_status(e))
        usage  = getattr(msg, 'usage', None)
        in_tok  = _require_count(getattr(usage, 'input_tokens', None),
                                 usage is not None and getattr(usage, 'input_tokens', None) is not None,
                                 'input_tokens', 'Anthropic')
        out_tok = _require_count(getattr(usage, 'output_tokens', None),
                                 usage is not None and getattr(usage, 'output_tokens', None) is not None,
                                 'output_tokens', 'Anthropic')
        tokens = in_tok + out_tok
        # Price the model the provider says it ran (msg.model, the resolved id on the Claude SDK
        # path), not the requested alias -- the same rule decide() uses. Falls back to the requested
        # model when the response names none.
        _priced = str(getattr(msg, 'model', '') or '') or m
        cost = _cost_for_tokens(_priced, in_tok, out_tok)
        if getattr(msg, 'stop_reason', None) == 'tool_use':
            for block in (getattr(msg, 'content', None) or []):
                if getattr(block, 'type', None) == 'tool_use':
                    return AgentTurn(kind='tool', tool_name=block.name,
                                     tool_input=dict(block.input or {}),
                                     tool_id=block.id, tokens=tokens, cost=cost)
        text = "".join(getattr(b, 'text', '') for b in (getattr(msg, 'content', None) or [])
                       if getattr(b, 'type', None) == 'text')
        return AgentTurn(kind='text', text=text or "Done.", tokens=tokens, cost=cost)

    def decide(self, name: str, inputs: dict,
               threshold: float = DEFAULT_THRESHOLD,
               return_type: str = "boolean",
               chain_name: Optional[str] = None,
               system_prompt: Optional[str] = None,
               persona: Optional[str] = None,
               context: Optional[str] = None,
               temperature: Optional[float] = None,
               max_tokens_override: Optional[int] = None,
               model_override: Optional[str] = None) -> AiDecision:
        """Public entry point. CONTRACT (revised 2026-08-04, ruling: the two must never
        share a behavior):

        - A genuine model answer -- even a low-confidence one -- returns normally, with
          fell_back set from the confidence-vs-threshold check. That is a real opinion
          the model formed; not_confident is the right, quiet handler for it.
        - A HARD failure -- network/auth/timeout, chain exhaustion, a response that
          could not be parsed into a decision at all -- means there IS no model answer.
          This raises AiProviderError instead of returning a fell_back AiDecision that
          looks identical to a real low-confidence one. The old guarantee ("no runtime
          failure ever escapes decide()") conflated "the app doesn't crash" with "the
          caller never learns the real answer didn't come from the model" -- only the
          first half is still true. Every caller (ai.decide, ai.agent, ai.compare,
          ai.respond, mio ai-check) catches AiProviderError and surfaces it loudly --
          on.failure, not a silent success-shaped fallback. The explicit signature is
          kept (rather than *args/**kwargs) so the runtime stays in parity with the
          Mock and so genuine wrong-argument programming errors still surface loudly
          at the call boundary.
        """
        return self._decide_impl(
            name, inputs, threshold=threshold, return_type=return_type,
            chain_name=chain_name, system_prompt=system_prompt,
            persona=persona, context=context, temperature=temperature,
            max_tokens_override=max_tokens_override,
            model_override=model_override)

    def _decide_impl(self, name: str, inputs: dict,
               threshold: float = DEFAULT_THRESHOLD,
               return_type: str = "boolean",
               chain_name: Optional[str] = None,
               system_prompt: Optional[str] = None,
               persona: Optional[str] = None,
               context: Optional[str] = None,
               temperature: Optional[float] = None,
               max_tokens_override: Optional[int] = None,
               model_override: Optional[str] = None) -> AiDecision:
        """
        Execute an AI decision via the Anthropic API.

        Args:
            name:          The ai.decide block name (e.g. "isFraudulent")
            inputs:        The weigh inputs — dict of name → MohioValue
            threshold:     Confidence threshold from the block declaration
            return_type:   Declared return type ("boolean", "text", etc.)
            chain_name:    If set, use the resolved chain's active provider
            system_prompt: From goal/prompt keyword — focuses the vote.
                           Replaces generic "evaluate decision X" description.
                           Does NOT override the JSON contract.
            context:       From context keyword — appended to user prompt.
                           Adds situational info without changing the mechanism.
            temperature:   From temperature keyword — controls creativity.
            max_tokens_override: From max tokens keyword.

        Returns:
            AiDecision with result, confidence, model, inputs, explanation
        """
        # Override takes priority — useful for tests alongside real AI
        if name in self._overrides:
            d = self._overrides[name]
            d.inputs = inputs
            return d

        # Model resolution order (2026-08-04 ruling, Stage 3 of the model-selection
        # sequence): explicit call > active chain > app default. An explicit
        # model_override on the block is the developer's own instruction for THIS
        # call, not a silent default -- it wins outright and short-circuits chain
        # resolution entirely. This was backwards: a resolved chain used to silently
        # overrule an explicit model_override, the opposite of what a developer
        # naming a specific model for a specific decision would expect.
        _route_provider = None   # when a chain resolved a provider, route the call by its row
        if model_override and chain_name:
            # `using` names the ONLY place this call may go (RULED by Ron 2026-10-09). A model named
            # beside it used to win outright and route to that model's own vendor, leaving the chain
            # the program named for a provider it never named.
            raise self._names_both(f"'{name}'", chain_name, model_override)
        if model_override:
            model = model_override
        elif chain_name:
            chain = self._chains.get(chain_name)
            if chain is not None and chain.resolved and chain.active_provider:
                _entry = chain.active_provider                 # {provider, model}
                _route_provider = _entry_provider(_entry)
                # the model STRING for pricing/record; a back-compat string entry has the id here
                model = _entry_model(_entry) or _entry_provider(_entry)
            else:
                # A chain was explicitly named for this decision, but it produced no
                # usable provider -- never registered, never resolved (every provider
                # failed its ping), or exhausted mid-loop -- and there is no explicit
                # model_override to fall back to either (that case already returned
                # above). Silently using self._model here would answer from an
                # unnamed, possibly out-of-policy model while the decision comes back
                # looking like the chain worked (real confidence, fell_back=False):
                # the exact same disease as an ai.decide hard failure, just with a
                # wrong answer instead of no answer. Ruled 2026-08-04: never
                # indistinguishable from a normal success.
                raise self._chain_unusable(chain_name, f"'{name}'")
        else:
            model = self._model  # app default -- the runtime's own configured model

        # Build system prompt with layered model:
        # prompt  → replaces the "what to decide" description (focuses the vote)
        # persona → shapes explanation field only (voice, not verdict)
        # Build system prompt with clean separation:
        # goal/prompt → focuses the vote (what to decide)
        # persona     → shapes explanation field only
        system = _build_system_prompt(
            name, return_type,
            prompt=system_prompt,
            persona=persona,
        )

        # context → appended to user prompt (situational info, safe)
        user = _build_user_prompt(name, inputs, return_type)
        if context:
            user = f"Additional context:\n{context.strip()}\n\n{user}"

        if self._verbose:
            print(f"\n[ai.decide → API] {name}")
            print(f"  Model: {self._model}")
            print(f"  Inputs: {list(inputs.keys())}")
            print(f"  Prompt:\n{user}")

        raw = None
        res = None
        try:
            if _route_provider:
                res = self._complete_provider(_route_provider, model, system, user,
                                              temperature, max_tokens_override or MAX_TOKENS)
            else:
                res = self._complete(model, system, user, temperature,
                                     max_tokens_override or MAX_TOKENS)
            raw = res.text
            print(f"  Raw response: {raw}")  # Always print — critical for debugging

        except Exception as e:
            _call_err = e
            error_msg = f"API call failed: {type(e).__name__}: {e}"
            print(f"  [ai.decide ERROR] {error_msg}")
            if raw is not None:
                print(f"  Partial raw: {raw!r:.200}")

            # Mid-loop forced fallback:
            # If this decide is using a chain, advance to the next provider
            # and retry ONCE with the new provider.
            # This updates the chain's active_provider in place so all
            # subsequent records in the loop use the new provider automatically.
            if chain_name and chain_name in self._chains:
                chain = self._chains[chain_name]
                new_provider = chain.fallback(reason=error_msg)
                if new_provider:
                    # The next entry carries provider identity; route the retry by its row and price
                    # from its model string.
                    _rp = _entry_provider(new_provider)
                    _rm = _entry_model(new_provider) or _entry_provider(new_provider)
                    print(f"  [ai.connect] Retrying with {_entry_label(new_provider)}...")
                    try:
                        retry_res = self._complete_provider(_rp, _rm, system, user,
                                             temperature, max_tokens_override or MAX_TOKENS)
                        print(f"  Raw response (retry): {retry_res.text}")
                        result, confidence, explanation = _parse_response(retry_res.text, return_type)
                        fell_back = confidence < threshold
                        # Same rule as the main return: price the model that ANSWERED the retry,
                        # which is the provider-resolved id when it reported one, else the retry's
                        # own requested model -- never the first (failed) provider's alias.
                        _priced_rm = (retry_res.resolved_model
                                      if getattr(retry_res, 'resolved_model', '')
                                      else _rm)
                        return AiDecision(
                            result=result,
                            confidence=confidence,
                            # THE SAMPLING SIBLING, for the same reason the model one below it
                            # exists: a chain fallback is exactly when what actually governed the
                            # call matters most, because the decision did not run where the
                            # program said it would.
                            sampling=_sampling_of(retry_res),
                            # Q97, the chain-retry sibling: this recorded the alias the retry
                            # ASKED for. A chain fallback is exactly when the recorded model
                            # matters most -- the decision did not run where the program said
                            # it would -- so the resolved id belongs here more than anywhere.
                            model=(retry_res.resolved_model
                                   if getattr(retry_res, 'resolved_model', '')
                                   else f"requested:{_rm}"),
                            requested_model=_rm,
                            inputs=inputs,
                            explanation=explanation,
                            fell_back=fell_back,
                            tokens=retry_res.input_tokens + retry_res.output_tokens,
                            cost=_cost_for_tokens(_priced_rm, retry_res.input_tokens, retry_res.output_tokens),
                            cost_basis=_cost_basis(_priced_rm),
                            tokens_basis=_token_basis(retry_res),
                        )
                    except Exception as retry_e:
                        print(f"  [ai.connect] Retry also failed: {retry_e}")
                        # Chain will advance again on next call — no action needed here

            # No real model answer was obtained -- not even from a chain retry. This is
            # the "dead model / network failure" case, not a low-confidence opinion, so
            # it raises rather than returning a fell_back AiDecision that would be
            # indistinguishable from one (2026-08-04 ruling).
            if isinstance(_call_err, AiAnswerRepeatsKey):
                # The call reached the provider and its answer repeated a key: that is the answer
                # refused (response validation), not the call failing, so it keeps its own words.
                _call_err.provider = _call_err.provider or _provider_label(model, _route_provider)
                raise _call_err
            raise AiProviderError(error_msg, stage="call",
                                  provider=_provider_label(model, _route_provider),
                                  status=_http_status(_call_err))

        try:
            result, confidence, explanation = _parse_response(raw, return_type)
        except AiProviderError as _pe:
            # The call succeeded and the ANSWER was unusable: say which part of it.
            _pe.stage = _pe.stage or ("confidence" if "confidence" in str(_pe).lower()
                                      else "response validation")
            _pe.provider = _pe.provider or _provider_label(model, _route_provider)
            raise

        fell_back = confidence < threshold

        # PRICE THE MODEL THAT ANSWERED, not the alias that was asked for. The recorded `model`
        # field below already prefers the provider-resolved id (Q97); the cost has to name the SAME
        # model, or the audit row prices one model while its model column claims another. When the
        # provider reported no resolved id, the requested model is what ran, so price that (bare, no
        # `requested:` display prefix -- the basis names the real model string).
        _priced = res.resolved_model if getattr(res, 'resolved_model', '') else model

        if self._verbose:
            print(f"  Result: {result}  Confidence: {confidence:.2f}  "
                  f"Threshold: {threshold}  Fell back: {fell_back}")

        return AiDecision(
            result=result,
            confidence=confidence,
            # WHAT GOVERNED THE SAMPLING on the call that produced this. Carried from the
            # completion rather than recomputed, so the record describes the call that actually
            # happened rather than what the same call would do if made again now.
            sampling=_sampling_of(res),
            # Q97 (2026-09-01): the model the PROVIDER says it ran, not the alias that was
            # ASKED for. `claude-sonnet-5` is a moving alias the provider controls, so two
            # decisions a year apart recorded identically while possibly running on different
            # weights, and the audit trail could not tell them apart -- the audit trail is the
            # whole claim, so it has to record what happened, not what was requested.
            #
            # When the provider reports nothing, the requested alias is recorded PREFIXED
            # rather than passed off as resolved. Silently substituting the request for the
            # answer would make the record claim a precision it does not have, which is the
            # same silent-default shape being removed everywhere else -- and in the one column
            # whose entire job is to be trustworthy later. The prefix keeps it greppable
            # without a schema change to the canonical audit columns.
            #
            # (`model` here is already the model ACTUALLY contacted -- chain/override/default,
            # not always self._model. That was a separate fix; this one goes a level further,
            # from "which alias did we contact" to "which weights answered".)
            model=(res.resolved_model if getattr(res, 'resolved_model', '')
                   else f"requested:{model}"),
            requested_model=model,
            inputs=inputs,
            explanation=explanation,
            fell_back=fell_back,
            tokens=res.input_tokens + res.output_tokens,
            cost=_cost_for_tokens(_priced, res.input_tokens, res.output_tokens),
            cost_basis=_cost_basis(_priced),
            tokens_basis=_token_basis(res),
        )

    def explain(self, decision: AiDecision,
                audience: str = "developer",
                fmt: str = "paragraph") -> str:
        """Return the explanation stored on the decision, or a formatted version."""
        if decision.explanation:
            return decision.explanation
        return (
            f"Decision: {decision.result} "
            f"(confidence {decision.confidence:.0%}, model {decision.model})."
        )
