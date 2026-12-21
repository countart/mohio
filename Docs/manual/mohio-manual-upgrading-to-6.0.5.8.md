<!-- Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC. -->
<!-- Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md. -->
# Upgrading to 6.0.5.8

6.0.5.8 is a patch release with breaking changes. Every one of them turns a value that an earlier
build accepted and guessed at into a loud refusal that names what is wrong and the fix: a `parse`
that could not read its value and handed the input back, an AI answer that repeated a JSON key and
was read last-wins, a query on a second database that silently resolved `db`, and a connection
address whose TLS options were dropped without a word. Read this if your app parses values by type,
opens more than one database connection, passes TLS or wallet options in a connection address, or
depends on an AI provider's structured answer.

Every example below was run on the 6.0.5.8 build through `mio check` or `mio run`, and the message
shown is the one the command printed.

## What to check before you upgrade

- Every `parse VALUE as TYPE` whose value might not already be written as that type (item 1).
- Every program that opens two or more connections, especially if none is named `db` (item 2).
- Every connection address that carries options after `?` on an `oracle://` or `mysql://` URL (item 3).
- Every `ai.decide`, `ai.create` or `ai.agent` that reads a provider's structured answer (item 4).
- Every browser `on.idle` block or `is checked` condition in your MioScript (item 5).

## Breaking changes

### 1. `parse VALUE as TYPE` refuses a value that is not written as that type

A `parse` that cannot read its value as the named type now refuses with `coercion_error` (400),
naming the type and the value, instead of handing the input back unchanged. `as int` no longer reads
`4.5` as `4.5`, and `as boolean` no longer reads any word but `true` as `false`.

A value that is written as the type still parses:

```mohio
parse "42" as int as n
show n
```

```
42
```

A value that is not is now refused, where an earlier build returned it unchanged:

```
parse "abc" as int as n
Response  400  coercion_error: parse as int: expected a whole number, like 42, and this value is
    "abc", which is not. Nothing was read.

parse "4.5" as int as n
Response  400  coercion_error: parse as int: expected a whole number, like 42, and this value is
    "4.5", which is not. Nothing was read.

parse "maybe" as boolean as b
Response  400  coercion_error: parse as boolean: expected true or false (also yes / no, 1 / 0), and
    this value is "maybe", which is not. Nothing was read.
```

The fix is to check the value before parsing it, or catch the refusal with `on.failure` inside a
`try`.

**A type that `parse` does not read is now a check error.** `parse` reads text, int, decimal,
boolean, date, datetime and json. A parse written `as email`, `as uuid`, `as dec.2`, a currency, or
a shape is refused at `mio check` with `parse_type_not_read`, because it used to hand the input back
untouched at run:

```
parse x as email as e
x Line 2: parse does not read a value as `email`, so this line would refuse when it runs. Parse
  reads text, int, decimal, boolean, date, datetime or json.
    see getmohio.com/codes/parse_type_not_read
```

The fix is to parse to one of the types parse reads, then use the value. Precision and currency
belong to the field the value is stored in, not to a parse.

### 2. A program with two or more connections and none named `db` is refused

A statement now reads and writes the connection it names by the first word of its table, so
`find rows in reports.visits` reads the connection declared `connect reports as ...`. Every query
verb used to resolve `db` whatever the statement said. The default connection (`db`, or the only
connection when a program declares one) keeps the governed audit ledger, so a program that declares
two or more connections and names none of them `db` is now refused at `mio check` and at run, with
`default_connection_unnamed`, asking for the primary connection to be named `db`. The first declared
connection used to be taken as the default silently.

The fix is to name your primary connection `db`:

```mohio
connect db as sqlite from env.MAIN_URL
connect reports as sqlite from env.REPORTS_URL
shape Visit
    visits as table
        page as text
shape: done
find rows in reports.visits
    where page is "home"
find: done
show rows.count
```

The full behavior of named connections, including what a non-default connection refuses to serve
(a tagged table, a table under a sector, a write inside a transaction, a join across connections)
and the access qualifiers, is in Part VII, "Data and Persistence", under "More than one connection".

### 3. A connection address's options reach the driver, or refuse (security)

The options after `?` on an `oracle://` or `mysql://` address now reach the driver under its own
names, where both runtimes used to rebuild the connection from the host, port, user, password and
database and drop every option with no word. That silently dropped a TLS or wallet option, so a
connection a program meant to protect could come up unprotected.

A known option is now carried through:

```mohio
connect db as mysql from env.MYSQL_URL default "mysql://localhost:3306/app?ssl_verify_cert=true"
```

Oracle carries `protocol`, `ssl_server_dn_match`, `ssl_server_cert_dn`, `wallet_location`,
`wallet_password`, `use_sni`, `retry_count`, `retry_delay`, `tcp_connect_timeout`, `expire_time`,
`https_proxy` and `https_proxy_port`; MySQL carries `ssl_ca`, `ssl_cert`, `ssl_key`,
`ssl_key_password`, `ssl_verify_cert`, `ssl_verify_identity`, `ssl_disabled`, `connect_timeout`,
`read_timeout` and `write_timeout`. An Oracle easy-connect string and the Postgres and MongoDB
addresses are read by their drivers whole, unchanged.

An unknown option, an option named twice, or a value of the wrong kind is now refused before
anything connects, naming the option and the setting, never the value. For an address written as a
connect line's `default`, that refusal comes at `mio check`, code `connect_address_option`:

```
connect db as mysql from env.MYSQL_URL default "mysql://localhost:3306/app?banana=1"
x connect db: the `mysql://` address in the `default` on this connect line carries the option
  `banana`, which Mohio does not carry into the mysql connection, so nothing was connected: dropping
  it could bring the connection up without the protection it asks for (a TLS or wallet setting).
    see getmohio.com/codes/connect_address_option
```

A `default` whose scheme Mohio does not open is refused at `mio check` too, with
`connect_address_scheme`, rather than opened as a SQLite file.

### 4. An AI provider's repeated JSON key is refused, and a missing token count fails loud

An AI provider's JSON answer that names a key twice is now refused, never read last-wins, in the
same words a request body and a `mioconnect` answer use. This covers the model's own decision (a
repeated `result` or `confidence`, including JSON found inside prose) and the provider's HTTP answer
on the openai-format, Gemini, image and video wires, a video job's poll answer included. It reaches
your operation's `on.failure` at stage `response validation` with `failure.error` naming
`duplicate_json_key`, and a chain whose provider answered this way says so rather than reporting
every provider unreachable.

An AI provider answer that carries no token count now refuses loud instead of being read as a silent
zero cost under a cost ceiling, so a paid call is not made on a cost estimate that could not be had.

The Anthropic wire's own transport answer is read by its client library, not by Mohio, so it is not
covered by this change.

### 5. Browser (MioScript): `on.idle` and `is checked` refuse what did nothing

`value`, `key`, `x` or `y` read inside an `on.idle` block is now refused at `mio check`. `on.idle`
fires when the page has gone quiet, not on an event, so there is nothing for `value` to read; it used
to throw in the browser when the timer fired, and the body did nothing:

```
on.idle 5 minutes
    show value
on.idle: done
x Line 1: `on.idle` has no event, so `value` has nothing to read: it runs when the page has gone
  quiet, not when something happened. Read it in a listener and keep it, then use what you kept.
```

`is checked` under a subject other than `value` is refused at `mio check` too, because it asks
whether the listened element is ticked and does not apply to a value such as `key`:

```
listen for change on #box
    check key
        when key is checked
            show "on"
    check: done
listen: done
x Line 2: `is checked` asks whether the element the listener is bound to is ticked, so it does not
  apply to `key`, which is a value, not an element. Check the listened element instead.
```

The valid form checks the listened element:

```mohio
listen for change on #box
    check value
        when value is checked
            show "on"
    check: done
listen: done
```

## Fixed, not breaking: comparisons in a compound condition, a `while` and an `unless`

`is greater than` now works in a compound condition, a `while` and an `unless`, as `is above`
always did. `x is less than 0 or x is greater than 14` used to answer 500 (it read `greater` as a
variable), and greater-first in an `or` ran neither branch with no error:

```mohio
x 20
check x
    when x is less than 0 or x is greater than 14
        show "out of range"
    otherwise
        show "in range"
check: done
```

```
out of range
```

The negated forms had the same gap and are fixed with it: `is not more than`, `is not above`,
`is not greater than`, `is not less than` and `is not below` now work in a compound, a `while` and a
trailing `unless`. `is between`, and the spaced `starts with` and `ends with`, work in those places
too, as the single-`when` form always did.

## Also in 6.0.5.8

- A declared `unique` is accepted when the table already enforces that column with a primary key or a
  unique index under any name, with no false `mio migrate add-unique` refusal and no redundant index
  built; a single-column `unique` on one column of a composite key is still built.
- A `mioconnect` result read for its data while its outcome is never checked now warns at `mio check`.
- The `password` format advisory (`password_no_format`) is scoped to form-input fields and no longer
  fires on a persisted, table-bound column, since a stored password is never re-rendered into a
  failed form.

## What did not change

A 6.0.5.7 program that already parsed values to a type parse reads, named its primary connection
`db`, passed only known options in its connection addresses, and handled AI answers through
`on.failure` sees no new refusal. Every change above fires on a value an earlier build accepted and
guessed at.
