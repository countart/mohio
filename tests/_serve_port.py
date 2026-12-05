# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""Start a served app on a port the server picks itself (T2-TEST-FREE-PORT-RACE, 2026-11-23).

The tests picked a port by binding port 0 and closing it before `mio serve` bound it, so another process
(another battery on the parallel runner, or an outgoing connection's own port) could take it in between: the
battery then waited on a server that had died at startup, or talked to the other process's server that answered
on the same port (the seed-protection flake, 2026-11-21). There is no window here: the server is started with
`--port 0`, binds a free port itself in one step, and its banner names the port it holds (`Listening on
http://127.0.0.1:N`, which said `:0` until 2026-11-23). The port is read from that banner. A server that stops
before it answers comes back as it is, for the battery to report.

    proc, port = start_serve([sys.executable, mio_py, "serve", app, "--host", "127.0.0.1"],
                             env=env, cwd=tmp, log_path=os.path.join(tmp, "serve.log"))
"""
import re
import subprocess
import time
import urllib.request

_BANNER = re.compile(r"Listening on\s+http://[^\s:]+:(\d+)")


def start_serve(argv, env, cwd, log_path, ready_path="/mio/health", wait_seconds=120, host="127.0.0.1"):
    """Start `argv + ["--port", "0"]`, its output written to `log_path` (a file, so nothing has to drain it).

    Answers (process, port) once the server answers `ready_path`, or once it has stopped, or once `wait_seconds`
    pass; the caller judges the last two (port is 0 when no banner named one)."""
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(list(argv) + ["--port", "0"], cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.time() + wait_seconds
    port = 0
    while time.time() < deadline and proc.poll() is None:
        if not port:
            m = _BANNER.search(_read(log_path))
            if not m:
                time.sleep(0.2)
                continue
            port = int(m.group(1))
        # The port is this server's own: it bound it, so no other process answers here.
        try:
            urllib.request.urlopen("http://%s:%d%s" % (host, port, ready_path), timeout=2)
            return proc, port
        except Exception:   # SILENT-OK: not answering yet; the deadline bounds the wait and the caller reports it
            time.sleep(0.2)
    return proc, port


class LogLines:
    """The server's output as a list of lines, read from its log file each time it is asked, for a battery that
    reads output it used to collect from a pipe (`len(out)`, `out[n:]`, `for l in out`)."""

    def __init__(self, path):
        self.path = path

    def _lines(self):
        return _read(self.path).splitlines(True)

    def __len__(self):
        return len(self._lines())

    def __getitem__(self, i):
        return self._lines()[i]

    def __iter__(self):
        return iter(self._lines())


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""
