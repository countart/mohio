<!-- Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC. -->
<!-- Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md. -->
# Part VII -- AI

## Chapter 35: The AI Verbs -- the Complete, Closed Set

*Every example below was run, not recalled. Each one ran against the built-in mock provider
(`MOHIO_AI=mock`), so no key and no network are needed to follow this chapter, and the result
shown is the one the command printed. Where a verb is declared but does not yet execute, that
is stated and the compiler's own refusal is quoted.*

---

### There are eleven AI verbs, and the set is closed

Mohio has exactly eleven `ai.` verbs. There are no others. `ai.` is not a namespace you can
extend with a verb of your own: a name is not a verb. Writing `ai.something` that is not on this
list is a compile error, not a call that quietly does nothing.

| Verb | What it does | Status |
|------|--------------|--------|
| `ai.decide` | A typed verdict, weighed against a confidence floor. | Built |
| `ai.rank` | Picks the best of several weighted options. | Built |
| `ai.compare` | Judges which of two or more inputs wins, and by how much. | Built |
| `ai.respond` | Generates a reply to something that happened. | Built |
| `ai.explain` | Explains a decision a prior `ai.decide` or `ai.rank` already made. | Built |
| `ai.create` | Generates a value: text, image, audio, or video. | Built |
| `ai.agent` | Runs a bounded task that may take steps and use granted tools. | Built |
| `ai.resolve` | Three-tier resolution: cache, then learned, then a live decision. | Built |
| `ai.audit` | Records an AI action to an immutable audit log. A clause, not a block. | Built |
| `ai.connect` | Declares a named provider group with a failover order. | Built |
| `ai.override` | Meant to replace a decision with a human one. | Declared, not executable |

This is not a convention you are asked to keep. The compiler enforces it. Here is the banking
app's invented verb, `ai.financial_insights`, run through `mio check`:

```
ai.financial_insights summary returns text
    weigh account.balance
ai.financial_insights: done
```

```
`ai.financial_insights` is not a Mohio verb. The AI verbs are: ai.decide, ai.rank,
ai.compare, ai.respond, ai.explain, ai.create, ai.agent, ai.resolve, ai.audit,
ai.connect, ai.override.
```

The refusal names the whole set, so a reader who reached for a verb that does not exist is
handed the ones that do. Treat the list above as complete: if you need behaviour no verb covers,
compose it from the verbs that are built, not from a verb you wish existed.

---

### `ai.decide` -- a typed verdict

`ai.decide` answers one typed question. It is the most governed of the verbs, and its contract
is deliberately strict: a decision must `weigh` its inputs, declare a `confidence above` floor,
record itself with `ai.audit`, and say what to do when the model is unsure (`not confident`) and
when the model is unreachable (`on.failure`). Leave any of those out and the block is refused at
check. Chapters 3 and 4 build this verb up in a served app; this is the shape.

```mohio
connect db from env.DATABASE_URL

body "Win a free prize now!!!"
history "new account, 0 prior messages"

ai.decide is_spam returns boolean
    weigh body, history
    confidence above 0.85
    ai.audit to spam_audit_log
    not confident
        give back pending "Sent to a human"
    on.failure
        give back [503] "Spam scoring unavailable"
ai.decide: done

ai.decide is_spam
show is_spam
show is_spam.confidence
```

```
true
0.91
```

The block *declares* the decision; the bare line `ai.decide is_spam` *invokes* it. After it
runs, the verdict is the name (`is_spam`) and the score is `is_spam.confidence` -- the gate and
the score are different things, both available on either path.

---

### `ai.rank` -- the best of several options

`ai.rank` chooses among weighted options and returns the winner. Each `option` may carry an
`if` guard (in the spoken form, `is more than N`) and a `weight`; a `default` catches the rest.
Unlike `ai.decide`, `ai.rank` does not require an audit or a `not confident` block.

```mohio
lock arr = 150000

ai.rank plan returns text for arr
    option "enterprise" if arr is more than 100000 weight 0.6
    option "growth" if arr is more than 10000 weight 0.3
    default "starter" weight 0.1
ai.rank: done

show plan
```

```
enterprise
```

A top-level `ai.rank` runs the moment the program starts, so an input it reads must already
exist then. A plain `arr 150000` statement does not qualify: top-level statements run after the
block, so the value is not there yet, and the compiler refuses it, naming the two fixes below.
Give `arr` a value that exists at start -- here a constant, `lock arr = 150000` -- or, the usual
production shape, put the `ai.rank` inside the handler that receives `arr`, where a plain
variable works.

---

### `ai.compare` -- which one wins, and by how much

`ai.compare` judges two or more inputs and binds a record with three fields: `winner`, `margin`
(how decisive the win was, from 0 to 1), and `explanation`. It has no confidence gate -- a
comparison's margin *is* its confidence, so `confidence above` is refused here on purpose.

```mohio
a "red apple, slightly bruised"
b "green apple, fresh"

ai.compare best
    weigh a, b
ai.compare: done

show best.winner
show best.margin
```

```
mock_result
0.76
```

---

### `ai.respond` -- generate a reply

`ai.respond` reacts to something that happened and binds generated text: a support reply, a chat
turn, a line of game narration. Like `ai.compare`, it takes no confidence gate -- generated text
has quality, not decision confidence.

```mohio
message "my order never arrived"

ai.respond reply
    goal "write a short, friendly support reply"
    weigh message
ai.respond: done

show reply
```

Under the mock provider the reply echoes its input; with a real provider configured it is the
model's generated response.

---

### `ai.explain` -- explain a decision already made

`ai.explain` does not make a decision. It explains one a prior `ai.decide` or `ai.rank` already
reached, and binds the explanation to a name with `as`. Name a decision no block declared and it
is refused at check (`ai_explain_undeclared`).

```mohio
connect db as sqlite from env.DATABASE_URL
message "win a prize"

ai.decide is_spam returns boolean
    confidence above 0.85
    weigh message
    ai.audit to spam_audit_log
    not confident
        give back pending "Sent to a human"
    on.failure
        give back [503] "Spam scoring unavailable"
ai.decide: done

ai.decide is_spam
ai.explain is_spam as reason
    audience "the end user"
ai.explain: done

show "why: " & reason
```

```
why: Decision: True (confidence 91%, model mock-v1). Inputs: ['message'].
```

---

### `ai.create` -- generate a value

`ai.create` generates content. The first word is the kind, `as` binds the result, and you give
it a `goal` (or `prompt`). The block generates once, at declaration; you read the bound name
afterwards -- there is no separate invoke line.

```mohio
ai.create text as blurb
    goal "a one-line welcome for a new user"
ai.create: done

show blurb
```

```
[mock ai.create text] a one-line welcome for a new user
```

The built kinds are **text, image, audio, and video**. `logic` and `data` are declared but not
built (they refuse, pointing you at `text`), and `story` is reserved for mioai and refuses today.
A richer form adds hints, a source to generate `from`, `limits`, an `ai.audit`, and a
`not confident` fallback -- Chapter 36 covers `ai.create` and `ai.agent` in full.

---

### `ai.agent` -- a bounded task

`ai.agent` runs a task that may take several steps and call the tools you grant it, inside limits
you set. The `limits` block is required and closes with its own `limits: done`; a `not confident`
fallback says what happens when the agent cannot finish within its budget.

```mohio
connect db from env.DATABASE_URL

ai.agent researcher
    goal "summarize the latest support tickets"
    limits
        max steps 3
    limits: done
    not confident
        give back pending "Handed to a human"
ai.agent: done

show researcher
```

```
Response  202  Handed to a human
```

With no real model configured the mock agent cannot reach its goal within budget, so it takes
the `not confident` path and hands off -- the behaviour a real deployment plans for. Chapter 36
shows the `tools` grant and the full `limits` vocabulary (`max steps`, `max tokens`, `max calls`,
`cost ceiling`, `timeout`).

---

### `ai.resolve` -- cache, then learned, then live

`ai.resolve` answers in three tiers so a repeated question costs as little as possible: a `cache`
first, a `learned` store of prior decisions next, and a `live` call to a declared `ai.decide`
only when the cheaper tiers miss. You declare the decision once and name it under `live`.

```mohio
connect db as sqlite from env.DATABASE_URL
message "win a prize"

ai.decide is_spam returns boolean
    confidence above 0.85
    weigh message
    ai.audit to spam_audit_log
    not confident
        give back pending "human"
    on.failure
        give back [503] "down"
ai.decide: done

ai.resolve spam_answer
    cache spam_cache
    learned db.prior_spam
    live ai.decide is_spam
ai.resolve: done

show spam_answer
```

```
true
```

---

### `ai.audit` -- the immutable record

`ai.audit` is a clause inside an AI block, not a block of its own. It writes the AI action to an
append-only audit log, and the destination name must end in `_audit_log` (or `_limits_log`):

```mohio
    ai.audit to spam_audit_log
```

It needs a connected store to write to, so a program using it has a `connect` line at the top.
A destination that does not follow the naming convention, or an audit with nothing connected to
hold it, is refused at check -- the record of an AI decision is not allowed to be written
nowhere.

---

### `ai.connect` -- a named provider group

`ai.connect` declares a group of providers and the `order` they are tried in, with an
`on.failure` for when the whole group is unreachable. Mohio keeps no per-provider default model,
so each provider names the exact model string it should use.

```mohio
ai.connect fraud_providers
    order
        anthropic model "claude-sonnet-4"
        openai model "gpt-4o"
    order: done
    on.failure give back "AI unavailable"
ai.connect: done
```

An AI block then reaches a group by name (`using fraud_providers`). A provider named with no
model is refused at check, naming the provider.

---

### `ai.override` -- declared, not executable yet

`ai.override` is in the grammar, so it parses, but it does not run. It is meant to replace an AI
decision with a human one, attribute it, record a reason, and signal the audit and learning
pipeline -- and until all of that is wired, running it would silently keep the AI's original
decision while reading as though a human had overridden it. In a fraud or compliance setting that
is the worst possible failure, so it fails loud instead of pretending:

```mohio
ai.override is_spam with false
```

```
ai.override is declared but not yet executable in this build. It would SILENTLY KEEP the
AI's original decision while appearing to override it -- unsafe for fraud / compliance
review. Do not rely on it to override a decision yet. Real override (value, attribution,
reason, audit + learning-loop signal) is tracked for a future release.
```

Do not build on `ai.override` yet. To correct a decision today, carry the human verdict as your
own value and record it with the audit tools you already have.

---

### A provider answer is validated before you see it

Before any AI verb hands you a value, Mohio validates the provider's answer, and two checks refuse
loud rather than let a wrong value through. Both reach the verb's `on.failure`, so you handle them
the same way you handle an unreachable model.

**A repeated JSON key in the answer is refused.** If the provider's answer, or the model's own JSON
decision (including JSON found inside prose), names a key twice, Mohio does not read it last-wins,
because one reader would keep the first value and another the last. The verb's `on.failure` runs at
stage `response validation`, `failure.error` names `duplicate_json_key`, and the decision is not
taken:

```
failure.error   duplicate_json_key
failure.stage   response validation
```

This holds on the openai-format, Gemini, image and video wires, a video job's poll answer included.
The Anthropic wire's transport envelope is read by its own client library, not by Mohio, so that one
envelope is outside this check (the model's decision JSON inside it is still validated).

**A provider answer with no token count is refused under a cost ceiling.** When a journey or an
`ai.create` sets a `cost ceiling`, Mohio prices the call from the provider's token count. An answer
that carries no count used to be read as a silent zero cost, so a paid call looked free and the cap
never tripped. It now refuses loud instead, on `ai.decide`, `ai.create` and `ai.agent`, for both the
estimate taken before the call and the cost measured after it, naming the token field that was
missing. A call under a cost ceiling fails closed rather than slipping past the cap.

---

### Where to go next

- **Chapters 3 and 4** set up AI (including mock mode) and build a served app around `ai.decide`.
- **Chapter 36** covers `ai.create` and `ai.agent` in depth -- sources, hints, tool grants, and
  the full `limits` vocabulary.

The one rule that governs all of them: the eleven verbs above are the AI surface. If a verb is
not on the list, it is not a verb.
