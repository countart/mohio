# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""The database engines Mohio knows, in ONE place.

The runtime factory (`_make_db_runtime`) and the check-time refusal (`scan_unknown_db_driver`) both
read this, so an unknown engine is refused the SAME way at `mio check` and `mio run`, and adding an
engine later updates both at once. Kept in a tiny dependency-free module so the check pass can import
it without pulling in the interpreter.
"""

# Every accepted driver spelling, including the aliases each family answers to and the empty string,
# which `connect db` with no engine word means (sqlite). Lowercase; callers lowercase before testing.
SUPPORTED_DB_DRIVERS = frozenset({
    'sqlite', 'sqlite3', '',
    'postgres', 'postgresql',
    'mysql', 'mariadb',
    'mongodb', 'mongo',
    'oracle',
})

# The families the refusal NAMES: one canonical spelling each, no aliases and no empty string, so the
# message reads as a short menu rather than a list of synonyms.
SUPPORTED_DB_DRIVERS_DISPLAY = 'sqlite, postgres, mysql, mongodb or oracle'


# Every address scheme Mohio opens, and the engine each one names. A scheme not here is refused, never
# guessed (M069, 2026-11-25): `db2://` or a mistyped `postgresl://` used to fall through to SQLite, so the
# app opened the address as a file name and, where that open succeeded, wrote to the wrong database.
ADDRESS_SCHEMES = {
    'sqlite': 'sqlite',
    'postgres': 'postgres', 'postgresql': 'postgres',
    'mysql': 'mysql', 'mariadb': 'mysql',
    'mongodb': 'mongo', 'mongodb+srv': 'mongo',
    'oracle': 'oracle',
}

ADDRESS_SCHEMES_DISPLAY = ('sqlite://, postgres:// (or postgresql://), mysql:// (or mariadb://), '
                           'mongodb:// (or mongodb+srv://) or oracle://')


def driver_from_address(address, source=None):
    """The engine an address names, from its scheme. An address with no `://` is a file path, so SQLite,
    unchanged. An address whose scheme is not in ADDRESS_SCHEMES refuses, naming the schemes Mohio opens.

    `source` names where the address came from (`env.DATABASE_URL`), so the refusal points at the setting
    to fix. The refusal names the scheme only, never the address, which can carry a password."""
    s = str(address or '').strip()
    if '://' not in s:
        return 'sqlite'
    scheme = s.split('://', 1)[0].lower()
    engine = ADDRESS_SCHEMES.get(scheme)
    if engine:
        return engine
    import difflib
    near = difflib.get_close_matches(scheme, list(ADDRESS_SCHEMES), n=1, cutoff=0.75)
    where = (" in %s" % source) if source else ""
    raise RuntimeError(
        "the address%s starts with `%s://`, which is not a database Mohio can open, so nothing was "
        "connected: guessing an engine for it, SQLite or any other, would connect to the wrong database.\n"
        "    To proceed: %suse %s, or a file path for SQLite."
        % (where, scheme, ("did you mean `%s://`? Otherwise " % near[0]) if near else "",
           ADDRESS_SCHEMES_DISPLAY))


# THE OPTIONS AN ADDRESS MAY CARRY, per engine whose connection Mohio builds from the address's parts
# (v6.0.5.8). The Oracle and MySQL runtimes read host, port, user, password and database from the
# address and never read its query, so `oracle://...?protocol=tcps&wallet_location=/w` connected with the
# TLS and wallet options dropped, and nothing said so: a dropped TLS directive can bring a connection up
# unverified. Each name here is the driver's own connect parameter (python-oracledb, PyMySQL), carried
# under that name; any other option refuses, naming it. Postgres and MongoDB hand the whole address to
# their drivers, which read its options themselves, so they are not here. An Oracle easy-connect string
# (no `oracle://`) is the driver's own syntax and is parsed by the driver, unchanged.
ADDRESS_OPTIONS = {
    'oracle': {
        'protocol': ('choice', ('tcp', 'tcps')), 'ssl_server_dn_match': ('bool', None),
        'ssl_server_cert_dn': ('text', None), 'wallet_location': ('text', None),
        'wallet_password': ('text', None), 'use_sni': ('bool', None),
        'retry_count': ('int', None), 'retry_delay': ('int', None),
        'tcp_connect_timeout': ('number', None), 'expire_time': ('int', None),
        'https_proxy': ('text', None), 'https_proxy_port': ('int', None),
    },
    'mysql': {
        'ssl_ca': ('text', None), 'ssl_cert': ('text', None), 'ssl_key': ('text', None),
        'ssl_key_password': ('text', None), 'ssl_verify_cert': ('bool', None),
        'ssl_verify_identity': ('bool', None), 'ssl_disabled': ('bool', None),
        'connect_timeout': ('int', None), 'read_timeout': ('int', None), 'write_timeout': ('int', None),
    },
}
_ADDRESS_BOOL = {'true': True, 'yes': True, 'on': True, '1': True,
                 'false': False, 'no': False, 'off': False, '0': False}


def address_options(engine, address, source=None):
    """The options an `engine://` address carries, as the driver's connect parameters, converted to the
    kind each takes. Refuses (RuntimeError) an option the engine does not carry, an option named twice and
    a value that is not the option's kind, each naming the option and never its value, which can be a
    secret (a wallet or key password). An address with no query, or an engine not in ADDRESS_OPTIONS,
    carries none. `source` names where the address came from, so the refusal points at the setting."""
    from urllib.parse import urlsplit, unquote
    s = str(address or '').strip()
    allowed = ADDRESS_OPTIONS.get(engine)
    if allowed is None or '://' not in s:
        return {}
    query = urlsplit(s).query
    if not query:
        return {}
    where = (" in %s" % source) if source else ""
    scheme = s.split('://', 1)[0].lower()
    carried = ', '.join(sorted(allowed))
    out = {}
    for pair in query.split('&'):
        if not pair:
            continue
        name, _, raw = pair.partition('=')
        name, raw = unquote(name).strip(), unquote(raw.replace('+', ' '))
        if name not in allowed:
            raise RuntimeError(
                "the `%s://` address%s carries the option `%s`, which Mohio does not carry into the %s "
                "connection, so nothing was connected: dropping it could bring the connection up without "
                "the protection it asks for (a TLS or wallet setting).\n"
                "    To proceed: use one of %s, or remove `%s` from the address."
                % (scheme, where, name, engine, carried, name))
        if name in out:
            raise RuntimeError(
                "the `%s://` address%s names the option `%s` twice, so nothing was connected: one reader "
                "keeps the first value and another the last.\n    To proceed: name `%s` once."
                % (scheme, where, name, name))
        kind, choices = allowed[name]
        value = raw.strip()
        try:
            if kind == 'bool':
                value = _ADDRESS_BOOL[value.lower()]
            elif kind == 'int':
                value = int(value)
            elif kind == 'number':
                value = float(value)
            elif kind == 'choice':
                if value.lower() not in choices:
                    raise ValueError(value)
                value = value.lower()
            elif not value:
                raise ValueError(value)
        except (KeyError, ValueError):
            wants = {'bool': 'true or false', 'int': 'a whole number', 'number': 'a number',
                     'choice': ' or '.join(choices or ()), 'text': 'a value'}[kind]
            raise RuntimeError(
                "the `%s://` address%s gives the option `%s` a value that is not %s, so nothing was "
                "connected.\n    To proceed: set `%s` to %s." % (scheme, where, name, wants, name, wants))
        out[name] = value
    return out


def is_supported_driver(driver):
    """True when `driver` is an engine Mohio knows (case-insensitive)."""
    return (driver or '').strip().lower() in SUPPORTED_DB_DRIVERS


def unknown_driver_message(driver):
    """The one refusal for an engine word Mohio does not know. `connect db as csv` reaches it through
    the check pass; `connect db as json` never parses (json is a Mohio word), so the parse-error path
    gives the same text rather than a bare character (RULED by Ron 2026-10-11)."""
    return ("'%s' is not a database Mohio knows. To proceed: use %s."
            % (driver, SUPPORTED_DB_DRIVERS_DISPLAY))


def sqlite_path_from_address(address):
    """The file a `sqlite:` address names, or the address unchanged when it has no `sqlite:` scheme.

    ACCEPTED AS SQLITE (RULED by Ron, 2026-10-07). Other engines are addressed by URL, so a deployment
    reasonably writes SQLite the same way, `sqlite:///app.db`. It was passed to SQLite whole, as a
    file NAMED `sqlite:///app.db`: on Windows the open failed, elsewhere it made a stray file in a
    directory called `sqlite:`, and the app looked connected to a database it was not reading.

        sqlite:///app.db         app.db, relative to where the app runs
        sqlite:////srv/app.db    /srv/app.db (four slashes: an absolute path)
        sqlite:///C:/data/app.db C:/data/app.db
        sqlite://  or  sqlite:///:memory:   in memory

    A host (`sqlite://server/app.db`) or a query (`?mode=ro`) has no meaning Mohio applies here, and
    is refused rather than dropped."""
    s = str(address or '')
    if not s.lower().startswith('sqlite:'):
        return address
    rest = s[len('sqlite:'):]
    if rest in ('', '//', '///:memory:', '//:memory:'):
        return ':memory:'
    if rest.startswith('///') and '?' not in rest and len(rest) > 3:
        return rest[3:]
    raise RuntimeError(
        f"`{s}` is not a SQLite address Mohio can open. A SQLite address names a file: "
        f"`sqlite:///app.db` (relative), `sqlite:////srv/app.db` (absolute), or `sqlite:///:memory:`. "
        f"A server name or a `?` option has no meaning for a SQLite file.\n"
        f"    To proceed: write the file's path after `sqlite:///`, or give the path on its own.")
