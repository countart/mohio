# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""The local-owner boundary of a packaged app (DESIGN-local-auth-packaged-apps-2026-11-17, loopback v1).

A packaged desktop app serves on 127.0.0.1, where ANY local process can reach it, and a CSRF token does not
help: any local process can GET the page and read it (the QuickNotes v0.23 finding). So the door asks for
proof that a request comes from the app's own host, before the app sees it:

  * a PER-LAUNCH TOKEN the host makes and hands the runtime privately (the first line of stdin), and puts in
    its own webview, never in a page this runtime serves. A request carries it as the `X-Mohio-Owner`
    header or the `mohio_owner` cookie the host sets in its webview. Compared in constant time;
  * the HOST header names this loopback address (a DNS-rebinding page sends its own name);
  * an ORIGIN or REFERER, when the request has one, is this app's own (a browser tab elsewhere is refused
    even if it somehow carried the token: the Jupyter mitigation).

It is ADDITIVE. It establishes the owner and refuses everyone else; every gate the app has (`require role`,
sectors, classification, egress, audit) still runs behind it exactly as under any `mio serve`. It is an ASGI
layer around the served app and knows nothing about the transport, so a later socket or pipe is a swap of
what it wraps, not of it.

The token is never logged, echoed, served or persisted: a refusal says what was missing, never what was sent.
"""
import hmac
import re

TOKEN_HEADER = b"x-mohio-owner"
TOKEN_COOKIE = "mohio_owner"
OWNER_ACTOR = "local-owner"
_TOKEN_SHAPE = re.compile(r"^[A-Za-z0-9_\-]{32,256}$")


class LaunchTokenInvalid(ValueError):
    """The host's launch token is missing or not a token: a launch that cannot be guarded does not start."""


def check_launch_token(text):
    """The token the host handed over, checked for shape. Never echoed, so a refusal cannot leak it."""
    tok = (text or "").strip()
    if not tok:
        raise LaunchTokenInvalid(
            "mio serve --packaged needs the launch token from its host on the first line of stdin, and none "
            "arrived. The host makes one per launch (at least 32 characters of A-Z, a-z, 0-9, _ or -) and "
            "writes it to the runtime's stdin. To serve without it while you build, use mio serve --dev.")
    if not _TOKEN_SHAPE.match(tok):
        raise LaunchTokenInvalid(
            "the launch token on stdin is not a token: it must be 32 to 256 characters of A-Z, a-z, 0-9, _ or "
            "-, made fresh for each launch (for example 32 random bytes, base64url). It is not shown here.")
    return tok


def _header(scope, name):
    for k, v in scope.get("headers") or []:
        if k == name:
            return v.decode("latin-1")
    return None


def _cookie(scope, name):
    raw = _header(scope, b"cookie")
    if not raw:
        return None
    for part in raw.split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return None


class LocalOwnerGate:
    """ASGI middleware: only the app's own host reaches the app. See the module docstring."""

    def __init__(self, app, token, port):
        self.app = app
        self._token = token.encode("utf-8")
        self.port = int(port)
        self._hosts = {"127.0.0.1:%d" % self.port, "localhost:%d" % self.port}
        self._origins = {"http://127.0.0.1:%d" % self.port, "http://localhost:%d" % self.port}

    def _carries_token(self, scope):
        presented = _header(scope, TOKEN_HEADER) or _cookie(scope, TOKEN_COOKIE)
        if not presented:
            return False
        return hmac.compare_digest(presented.encode("utf-8"), self._token)

    def _refusal(self, scope):
        """Why this request is not the owner's, or None. Says what was missing, never a value sent."""
        if (_header(scope, b"host") or "").lower() not in self._hosts:
            return (421, "This app answers only at its own address, http://127.0.0.1:%d." % self.port)
        origin = _header(scope, b"origin")
        if origin is not None and origin.rstrip("/").lower() not in self._origins:
            return (403, "This app answers only its own window, and this request came from another page.")
        if origin is None:
            ref = _header(scope, b"referer")
            if ref is not None and not any(ref.lower() == o or ref.lower().startswith(o + "/")
                                           for o in self._origins):
                return (403, "This app answers only its own window, and this request came from another page.")
        if not self._carries_token(scope):
            return (401, "This app answers only its own window. The request did not carry the launch token "
                         "its host gives that window.")
        return None

    async def __call__(self, scope, receive, send):
        if scope.get("type") not in ("http", "websocket"):
            return await self.app(scope, receive, send)       # lifespan: startup and shutdown still run
        refused = self._refusal(scope)
        if refused is None:
            return await self.app(scope, receive, send)
        status, words = refused
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4401})
            return
        body = words.encode("utf-8")
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
