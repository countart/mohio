# The Mohio runtime ABI: how a host starts, reads and stops a Mohio app

A host is the program that packages a Mohio app and runs it: a desktop shell around a webview, an installer,
a supervisor. This page is the contract between that host and the `mio` runtime. Every line of it is pinned:
the codes live in `mohio_abi.py`, and `tests/test_battery_runtime_abi.py` fails the build when this page and
the code disagree, so a host can depend on what is written here.

What is NOT stable: the prose a command prints for a person. A host never reads it. It reads exit codes, the
one-line records below, and `--json` documents.

## The commands

| Command | What a host uses it for |
|---|---|
| `mio version --json` | which runtime this is: `{"version": "...", "build": "...", "language": "..."}` on stdout, exit 0 |
| `mio check <app folder> --json` | whether the app is fit to start: one JSON document on stdout (the folder envelope: `app`, `passed`, `files`, `errors`, `warnings`), exit 0 or 1. It also validates the app's `mio.app.json` |
| `mio serve <app folder> --packaged` | run the app for its host (below) |
| `mio serve <app folder> --packaged --dev` | the same with the launch-token check off, behind a loud banner, while an app is being built. A packaged app never ships like this |

## Serving for a host: `mio serve --packaged`

1. The host starts `mio serve <app folder> --packaged` with stdin, stdout and stderr connected to pipes.
2. The host writes a fresh launch token on the first line of stdin: 32 to 256 characters of `A-Z a-z 0-9 _ -`,
   made new for each launch (32 random bytes in base64url is right). It keeps stdin open.
3. The runtime listens on 127.0.0.1 only, on a port the system picks, and once it is serving it prints one line
   on stdout:

       MOHIO_PACKAGED_LISTENING http://127.0.0.1:<port>

   The line is printed only once the server can answer, so a host may send a request or the stop signal the
   moment it reads it.
4. Every request the host's webview sends carries the token, as the `X-Mohio-Owner` header or the
   `mohio_owner` cookie the host sets in its webview. A request without it is refused before the app sees it
   (`mohio_local_auth.py`). The token is never logged, echoed, served or kept.
5. To stop the app, the host sends SIGTERM, or CTRL_BREAK on Windows (the runtime must be started in its own
   process group for that). The server finishes and closes, and the process exits 0.

`--host` and `--port` are refused with `--packaged`.

The app's data: a SQLite app keeps its data at the path given with `--db`, else `DATABASE_URL`, else a file
under `~/.mohio/data/`. A host passes `--db` pointing into the folder the app's `mio.app.json` names as
`storage`, which is outside the app folder, so replacing the app with a new version never replaces its data.
The runtime does not read `storage` itself yet.

## Exit codes

A host branches on these. A code is never renumbered or reused.

| Code | Name | Meaning |
|---|---|---|
| 0 | `ok` | success, including a stop the host asked for |
| 1 | `check_failed` | the app has errors, so it is not started; `mio check` says which |
| 1 | `failed` | any other failure; the failure line's `code` says which name applies |
| 2 | `input` | a command line or input file mio could not use |
| 2 | `internal` | an internal fault in mio (worth reporting) |
| 3 | `usage` | a command given without what it needs, or a file that is not there |
| 10 | `denied` | refused: the launch token is missing or is not a token |
| 11 | `timeout` | the launch token did not arrive within 30 seconds |
| 12 | `port_in_use` | the address to listen on is taken |
| 13 | `missing_dependency` | a package the app needs is not installed: uvicorn, a database driver, the AI SDK |
| 14 | `db_failure` | a database the app declares could not be reached at start |
| 130 | `interrupted` | stopped by Ctrl-C |

## The failure line

Whenever `mio serve` fails under `--packaged`, or with stderr connected to a pipe, it first writes one line
on stderr:

    MOHIO_FAILURE {"code": "db_failure", "exit": 14, "message": "Database connection failed for 'db' ..."}

`code` is a name from the table above and `exit` is the exit code the process ends with. `message` is the
same text a person sees, without terminal colours. The line never carries the launch token or anything else a
request sent.

## What this contract does not cover yet

- A frozen runtime (one that runs with no Python installed) does not exist yet; this contract is proven for the
  script runtime (`mio`, `python mio.py`).
- The runtime does not read `mio.app.json` when it serves: the capabilities it lists are checked by
  `mio check` and brokered by the host.
- Closing stdin does not stop the runtime; the stop signal does.
