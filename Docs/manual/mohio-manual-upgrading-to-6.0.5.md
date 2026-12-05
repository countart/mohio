<!-- Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC. -->
<!-- Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md. -->
# Upgrading to 6.0.5

**The headline is one idea with five edges: in 6.0.5 the shape is the allowlist, and a value that
does not match its declared type is refused rather than quietly reshaped.** Four of the five
breaking changes below are that idea applied to a request boundary, a stored type, and a shape
declaration; the fifth refuses ordering text that Mohio cannot yet order. If your app takes money,
takes a webhook, or takes a form from the public web, read all five: each one turns a value that
6.0.4 accepted and guessed at into a loud refusal that names the field and the fix.

Every example below was run on the 6.0.5.5 build through `mio check`, `mio run`, or a real
`mio serve` with a real HTTP request, and the message shown is the one the command printed. The
batteries that hold each change are named where it is introduced.

## What to check before you upgrade

- Every `shape` whose request may carry a field the shape does not declare: a POST body is now
  refused, a GET query is not (items 1 and 2).
- Every handler that reads a bare name: if the name is not a declared field and nothing sets it,
  it is now a check error (item 2).
- Every field declared `as text` that a client fills with a number or a true/false (item 3).
- Every `find`, `where` or query that orders a text field (`is above`, `is below`, `>`, `<`) (item 4).
- Every `shape` field whose name has a dot in it (item 5).

Run `mio check --all` once after upgrading. Four of the five changes are caught at check, before a
request ever reaches the new behaviour.

## Breaking changes

### 1. A request body field your shape does not declare is refused (0z30)

The shape a POST handler names is now the allowlist for the request body. A field the shape does
not declare is refused with `422`, naming the field, rather than dropped before your handler runs.
Before 6.0.5 the extra field was silently discarded, so a client sending `role` to a signup that
did not accept it got a `201` and never learned the field was ignored.

This program is valid and unchanged:

```mohio
connect db as sqlite from env.DATABASE_URL

shape Signup
    email as text required
    name as text required
shape: done

listen for sh.Signup at /signup
    save to db.signups
        email email
        name name
    save: done
    give back [201] ("ok " & email)
listen: done
```

A POST carrying only the declared fields is accepted, as before:

```
POST /signup   {"email": "a@b.com", "name": "Ada"}
201  {"message": "ok a@b.com"}
```

A POST carrying an extra field is now refused, where 6.0.4 accepted it and dropped the field:

```
POST /signup   {"email": "a@b.com", "name": "Ada", "role": "admin"}
422  {"errors": {"role": "role is not a field of Signup, so the request is refused rather than
     the value dropped. Signup takes: email, name. Send only the fields Signup declares, or
     declare `role as <type>` in shape Signup if it belongs there."}}
```

The fix is one of the two the message names: stop sending the field, or declare it in the shape if
it belongs there.

**A GET query is the deliberate exception.** A tracking parameter on a link (`?who=ana`) still
passes, unread, so a shared link keeps working. Only a near miss of a declared field is refused on
a query, with a did-you-mean, since that is a misspelling whose value would otherwise vanish. The
request-allowlist rules for a body and a query are set out in full in Chapter 16, "Shapes". Held by
`tests/test_battery_request_unknown_field.py` and `tests/test_battery_get_query_near_miss.py`.

### 2. A handler that reads a field its shape does not declare is a check error (0z36)

Because an undeclared request field is never bound (a body field is refused, a query parameter
passes unread), a handler that reads such a name can never see a value. 6.0.5 catches that at
`mio check` instead of letting it ship as a read that is always empty:

```
shape Search
    q as text
shape: done

request for sh.Search at /search
    show q
    show category
    give back [200] "ok"
request: done
```

```
x Line 7: this handler reads `category`, and its shape `Search` does not declare it and nothing in
  the program sets it. A request field its shape does not declare is never bound (a query parameter
  is passed by unread, a body field is refused), so this read can never see a value.
    Declare it in the shape if the request carries it:
            shape Search
                category as text
            shape: done
    or set `category` on a line above if it does not come from the request.
    see getmohio.com/codes/handler_reads_undeclared_field
```

The fix is the one the message names. If the request carries the field, declare it in the shape:

```mohio
shape Search
    q as text
    category as text
shape: done

request for sh.Search at /search
    show q
    show category
    give back [200] "ok"
request: done
```

If the value does not come from the request, set it on a line above the read. On a signed webhook
route a sender's extra field is read as `request.<field>`, not as a bare name; see Chapter 31. Held
by `tests/test_battery_handler_undeclared_read.py`.

### 3. A field declared `as text` refuses a number, a true/false, or a list

A field declared `as text` now takes text, and only text. A JSON number, a true or false, or a
list sent to a text field is the shape's `422`, naming the field, its declared type, the kind that
arrived, and the one cast that turns a number into text. Before 6.0.5 a text field had no kind
guard: `100` the number was turned into the text `"100"` and stored, so a financial API could not
tell `"100"` from `100` and could not refuse a client sending the wrong kind.

The shape is unchanged:

```mohio
shape Signup
    email as text required
    name as text required
shape: done
```

Text still passes:

```
POST /signup   {"email": "42", "name": "Ada"}
201  {"message": "ok 42"}
```

A number, or a true/false, sent to a text field is now refused:

```
POST /signup   {"email": 42, "name": "Ada"}
422  {"errors": {"email": "email is declared as text, but the request sent a number (42). Send it
     as text, in quotes: \"42\". To accept a number here, declare email as int and write
     `email as.text` where you need its text."}}

POST /signup   {"email": "a@b.com", "name": true}
422  {"errors": {"name": "name is declared as text, but the request sent true or false (true).
     Send it as text, in quotes: \"true\". To accept true or false here, declare name as boolean
     and write `name as.text` where you need its text."}}
```

The fix is the one the message names: send the value as text in quotes, or declare the field as the
kind it really is (`int`, `boolean`) and cast with `as.text` where you need its text. An `int` field
still takes `"5"` as before. Held by `tests/test_battery_text_field_takes_text.py`.

### 4. Ordering words and comparison symbols on text refuse (`text_ordering_not_built`)

Mohio does not put text in order yet, so an ordering word (`is above`, `is below`, `is between` and
their `is not` forms) or a comparison symbol (`>`, `<`, `>=`, `<=`) used on a text value in a
`where` now refuses, rather than matching nothing or ordering by character code. Before 6.0.5 such a
query ran and returned a result ordered by character code, which put capitals before lower case and
was not the alphabetical order a reader expected.

```
connect db from env.DATABASE_URL
shape Person
    people as table
        name as text
shape: done
find hits in db.people
    where name is above "m"
find: done
show hits.count
```

```
x Line 7: `name is above` orders text: `name` is declared as text. Mohio does not put text in order
  yet, so it refuses rather than match nothing. Alphabetical order is planned, with one order on
  every database.
    To match text, use `where name is "..."`, `contains` or `starts with`. To order, compare a
    number or a date field.
    see getmohio.com/codes/text_ordering_not_built
```

The fix is the one the message names: to find a text value, match it with `is`, `contains` or
`starts with`; to order, compare a number or a date field. Alphabetical ordering of text is planned,
with one agreed order on every database, and is not built in 6.0.5. Held by
`tests/test_battery_value_kinds_grid.py` and the ordering batteries.

### 5. A dotted name in a shape field is a check error (0z32)

A dot does not declare a nested field, so a shape field name with a dot in it is now a check error
that names the field and shows the one-word fix. Before 6.0.5 `mfa.verified as boolean` silently
declared a field named `mfa` and dropped `.verified`, so a program believed it had a
`mfa.verified` field that did not exist.

```
shape Account
    mfa.verified as boolean
shape: done
```

```
x Line 2: the shape field `mfa.verified` has a dot in its name. A shape field name is one word, and
  a dot does not declare a nested field: this line would declare a field named `mfa` and drop
  `.verified` without a word. Name the field as one word:
        mfaVerified as boolean
    see getmohio.com/codes/shape_field_dotted_name
```

The fix is to name the field as one word:

```mohio
shape Account
    mfaVerified as boolean
shape: done
```

Held by `tests/test_battery_shape_dotted_field.py`.

## What did not change

Nothing in a 6.0.4 program that already declared each request field, stored each value as the kind
it is, and named each shape field as one word changes under 6.0.5. The five refusals above all fire
on a value 6.0.4 accepted and guessed at; a program that was already precise about its shapes sees
no new refusal.
