<!-- Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC. -->
<!-- Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md. -->
# Part IX -- Operational Guarantees

## Chapter 43: Writes, refusals and the outside world

A program writes to its own database, and sometimes it also reaches the outside world: a payment,
a transfer, an email, a call to another service. The two are not the same, and the difference is
the whole of this chapter. Mohio can take back a database write when a request refuses. It cannot
take back a call that has already left your machine. Every claim below was established by running.

### Every writing handler is one transaction

A handler that writes, one row or many, runs in a single request transaction. It commits when the
handler answers with a 2xx (or jumps), and it rolls back when the handler answers with a non-2xx or
anything throws. So a write followed by a refusal leaves nothing behind, whether it wrote once or
several times:

```mohio
listen for sh.Order at /order
    save to db.orders
        amount 20
    save: done
    give back [400] "refused"      // the write above rolls back; the table holds no row
listen: done
```

Verified by running, through a real POST: this handler answers `[400]` and the table is empty
afterwards. A failed `require role` rolls the write back the same way. The same holds for a handler
that writes two rows and then refuses, both roll back:

```mohio
listen for sh.Order at /order
    save to db.orders
        amount 20
    save: done
    save to db.lines
        ref "L-20"
    save: done
    give back [400] "refused after both writes"   // both rows roll back
listen: done
```

The one case that still stands is a single write that fails under its OWN `on.failure` while the
handler then answers 2xx: nothing else was written, so that answer is honest and holds. This is
covered in full, with the interaction with your own `transaction` block, in the handlers chapter
(`mohio-manual-part8-ch29-listening-for-requests.md`). The audit trail records the attempt either
way: a rolled-back write leaves an append-only record carrying `outcome: rolled_back`, never silence
(`mohio-manual-part9-ch38-transactions-and-audit.md`).

**MongoDB is the exception.** MongoDB has no program transaction yet, so a single write there runs on
its own, and a refusal after it does NOT roll it back. `mio check` warns a program that connects `as
mongodb` when a write can be followed by a refusal, so with MongoDB you decide BEFORE you write:
check what you need to check, refuse if you must, and only then save.

### The outside world is not part of the transaction

A connector call is not a database write. It leaves your machine, and nothing Mohio does can pull it
back. So a call that has already been made stays made, even if the request that made it refuses a
moment later and rolls back every row it wrote. Rolling back the database does not roll back the
charge.

Today an outbound call is at-most-once with no automatic recovery: if it fails or times out you
decide what to do, and you cannot assume a retry is safe, because there is no idempotency key yet to
make it safe (`mohio-manual-part9-ch40-connector-calls.md`). The consequence for this chapter is a
rule: never place an irreversible outside-world call where a later refusal would need to undo it.
Put differently, do not call the outside world in the middle of a set of writes that might still
roll back.

### The pattern today: record intent, commit, call, record the outcome

Until the reliability layer lands, the safe shape for an outside-world effect is two steps, so that a
crash at any point leaves a record to reconcile rather than a charge nobody can see:

```mohio
// Step 1: record intent and commit by answering 2xx. The pending row survives a crash.
listen for sh.Transfer at /transfer
    require role "member"
    save to db.transfers
        amount request.amount
        status "pending"
    save: done
    give back [202] "queued"
listen: done

// Step 2: find a pending transfer, call the outside world, then record the outcome.
listen for sh.Transfer at /settle
    require role "worker"
    retrieve t from db.transfers
        match status to "pending"
        on.failure
            give back [503] "transfer store unavailable"
    retrieve: done
    Pay.charge with t.amount as receipt
    update db.transfers
        status "settled"
        match id to t.id
    update: done
    give back [200] "settled"
listen: done
```

Verified clean at `mio check`. Step 1 commits a `pending` row and answers, so the intent is durable
before any call is made. Step 2, run as a follow-up request or a scheduled job, makes the call and
then records the result. If the process dies between the call and the record, the row is still
`pending`, so a later pass can see it and reconcile rather than guess. This is the outbox pattern,
built by hand; the built version is planned (below).

### What the compiler sees, and what it does not warn about yet

The compiler sees what each line does. `mio writes` lists each write in a file, normalized, so you
can read what a program will change before you run it (`mohio-manual-cli-reference.md`), and `mio
check` catches a large class of mistakes at build time.

**`mio check` warns only where a refusal can still keep a write (verified by running).** Because
every writing handler is now auto-wrapped (above), a single write followed by a refusal rolls back on
SQLite, Postgres, MySQL and Oracle, and is NOT warned. Two cases remain where the write is not inside
the handler's transaction, and the check warns about each:

- **On MongoDB**, which runs no request transaction yet, a write followed by a refusal keeps the row.
  The check names both lines and teaches the fix that works there, check first:

```
! This handler writes at line 6 and can still refuse at line 9 (`give back [403]`). This program
  connects MongoDB, which runs no request transaction yet, so the refusal answers while the row is
  already saved. Move the refusal above the write.
  Check first, then write: move the test that refuses (line 9) above the write.
```

- **A write placed outside the handler's own `transaction`**, where a refusal can still follow it, is
  warned with both fixes: check first, or move the write into the transaction so the refusal undoes it.

A multi-write handler, a write wrapped in a `transaction` that also covers the refusal, a `require
role` before the write, a refusal in the other branch of a `check`, and a refusal in the write's own
`on.failure` all do NOT warn, because none of them answers a refusal with a row already committed.

What it does NOT warn about yet, verified by running: an outside-world call that sits among writes
which might still roll back. That case checks clean today, so keeping an irreversible call out of a
set of writes that can refuse is still yours to hold.

The fuller model behind the warning is planned, not built:

- outside-world calls HELD until after the request commits, through an outbox, so a call is never
  made for a request that then rolls back;
- an explicit marker for a write that must SURVIVE a refusal (an audit or security record that
  should persist even when the business write rolls back);
- a `mio check` warning for the outside-world-call-among-writes shape too.

The design is recorded in `Docs/design/DESIGN-request-atomicity.md`, and the outbound-reliability
half (idempotency keys, a retry policy that never resubmits a payment, the outbox, a dead-letter
path, reconciliation) is tracked as `T1-CONNECTOR-RELIABILITY`. Treat everything in this list as a
roadmap, not a guarantee the runtime makes today.

### Why this model

- **The refusal path and the commit path are both in the code.** A reader sees where a handler
  refuses and where it commits, so the question "what happens to the writes when this refuses" is
  answered by reading the handler, not by knowing a framework's hidden rules.
- **The audit records attempts and outcomes, not intentions.** A rolled-back write is on the record
  as rolled back, so a failed write is never mistaken for a success and a success is never missing.
- **The database boundary is honest about the outside world.** Mohio does not pretend it can undo a
  call it cannot undo. By keeping the outside world outside the transaction and saying so, it pushes
  you toward the pattern that actually survives a crash, rather than one that only looks atomic.
