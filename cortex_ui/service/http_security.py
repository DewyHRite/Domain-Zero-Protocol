"""cortex_ui.service.http_security -- HTTP security headers/policy (task
UI-20, v9.13.0 Phase 3).

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec8 ("Browser security model") and its Sec8.1
outbound exception (unaffected by this task -- SIEM export connectors are a
separate, disclosed, later-task concern), Sec19.2 (security test list this
module's companion test suite implements: "Host-header, Origin, CSRF,
DNS-rebinding, cross-site request... event-stream authentication tests" and
"CSP and no-network browser tests"). Depends on UI-17 (`cortex_ui/
launcher.py`): the service binds loopback-only with an OS-assigned
ephemeral port, and this module's `build_security_policy()` derives the
exact allowed Host/Origin from that REAL bound port -- never a guessed or
hardcoded one.

WHAT THIS MODULE ENFORCES (governing Sec8, verbatim bullets):
  - "Reject unexpected Host, Origin, and Sec-Fetch-Site values."
  - "Permit only an exact, launcher-generated origin; no wildcard CORS and
    no credentialed cross-origin requests."
  - "Use restrictive CSP with no remote sources, no inline scripts, no
    `eval`, and no unapproved WebAssembly."
  - "Send `frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, a
    restrictive Permissions Policy, and `Referrer-Policy: no-referrer`."
(CSRF-*token*-header verification -- the synchronizer pattern -- is
`cortex_ui.service.authz.py`'s job, layered on top of this module's Host/
Origin/Sec-Fetch-Site gate; see "TWO-LAYER CSRF DEFENSE" below.)

INTEGRATION: ONE pure-ASGI middleware (`HTTPSecurityMiddleware`), installed
by `cortex_ui.service.app.create_app()` via Starlette's own `middleware=`
constructor argument -- this is the SINGLE integration point; there is no
parallel/duplicate wiring anywhere else. It is the OUTERMOST SECURITY-relevant
layer Starlette builds (user `middleware=` wraps routing AND
`exception_handlers`) -- the first to see raw request headers for the
Host/Origin/Sec-Fetch-Site checks above -- so a rejected request never
reaches session lookup, `AuthService`, or any route handler at all. As of
task UI-24, `cortex_ui.service.api.CorrelationIdMiddleware` wraps one layer
further out (the absolute outermost entry of `create_app()`'s `middleware=`
list), purely to tag every response -- including one this class rejects --
with a correlation id; it never inspects or alters any security decision
this module makes (SEC-CORTEXUI-9.13.0-025: this paragraph was stale after
UI-24 added that layer -- see `HTTPSecurityMiddleware`'s own class
docstring below, corrected at the time, for the full ordering rationale).

TWO-TIER POLICY -- WHY A DEFAULT/COARSE MODE EXISTS AT ALL: `create_app()`
is called throughout the existing UI-16/UI-18/UI-19 test suites (`tests/
cortex_ui/test_app_scaffold.py`, `test_auth.py`) with NO knowledge of a real
bound port -- those tests construct raw ASGI request scopes with a bare
`Host: 127.0.0.1` header (no port) and no `Origin` header at all, and that
is a disclosed, deliberate, pre-existing fixture shape this task must not
regress (456/83 baseline). `SecurityPolicy.strict = False` (`DEFAULT_POLICY`,
used whenever `create_app()` is not given an explicit `security_policy=`)
is therefore a genuinely weaker, but never a NULL, policy: it still rejects
any Host/Origin whose HOSTNAME is not a literal loopback address (defeating
DNS rebinding, the primary Sec8 threat, unconditionally) and still adds
every static response header unconditionally -- it just does not know the
one, real, exact port to pin Host/Origin to, so it accepts any port on a
literal loopback host instead of exactly one. `SecurityPolicy.strict = True`
(`build_security_policy(host, port)`, wired by `cortex_ui.launcher.
_build_default_server()` from the REAL bound socket) is the full,
governing-Sec8-exact policy actually running in production -- see that
module's docstring for the wiring. This mirrors this codebase's existing
injectable-seam precedent (`control_conn_factory=None` in `app.py`) rather
than inventing a new pattern.

WHY DNS-REBINDING DEFENSE IS THE HOST CHECK, NOT AN IP CHECK: a DNS-
rebinding attacker controls what IP address a hostname resolves to, but
NEVER what literal string a compliant browser places in the `Host` header
-- that string is always the hostname the browser's URL bar/fetch() call
named, verbatim, regardless of what IP the name resolved to at request
time. A page at `http://attacker.example` that rebinds `attacker.example`
to `127.0.0.1` and then fetches `http://attacker.example:PORT/...` sends
`Host: attacker.example:PORT`, never `Host: 127.0.0.1:PORT` -- so an
allowlist of exactly the two governing-Sec4.1 loopback literals
(`127.0.0.1`, `::1`) as the ONLY acceptable Host hostnames defeats this
attack class structurally, independent of whatever the request's underlying
TCP peer address happens to be. `tests/cortex_ui/test_http_security.py`'s
DNS-rebinding tests assert exactly this Host-string rejection.

EXACT-ORIGIN CORS, NO WILDCARD, NO CREDENTIALED CROSS-ORIGIN -- DESIGN
CHOICE (a disclosed interpretation Megumi should scrutinize directly): this
module never emits a single `Access-Control-Allow-*` response header, in
ANY code path. There is no legitimate cross-origin caller in this
application's v9.13.0 scope (the future frontend, UI-25+, is served BY this
same origin, not a separate dev-server origin) -- so rather than emitting an
`Access-Control-Allow-Origin: <exact-origin>` header for the one caller that
IS permitted (which is architecturally unnecessary for same-origin browser
requests in the first place, since browsers apply CORS restrictions only to
CROSS-origin requests), this module achieves "permit only an exact origin;
no wildcard; no credentialed cross-origin" by rejecting anything that is NOT
that exact origin BEFORE the request reaches any route -- a stronger
guarantee than emitting scoped CORS headers, since it is structurally
impossible for this codebase to ever emit a wildcard or a credential-baring
cross-origin response: no code path exists that could.

TWO-LAYER CSRF DEFENSE: this module's Host/Origin/Sec-Fetch-Site check is
the FIRST layer -- it runs on every request, including pre-authentication
ones (`/auth/bootstrap`, `/auth/login`), and rejects any request that is
not verifiably same-origin before ANY route or session logic runs.
`cortex_ui.service.authz.AuthzService`'s synchronizer `X-CSRF-Token` check
(governing Sec6.3) is the SECOND layer -- it runs only for authenticated
`mutate`-and-stronger capability-class routes (Phase 4+), and defends even
a hypothetical same-origin-but-different-execution-context caller that
passed layer one. Both layers share the CLOSED Sec11.2 taxonomy's
`csrf_rejected` code (see REJECTION CODE CHOICE below) -- they are
deliberately presented to the browser as the same error class, since from
the caller's point of view both are "this request was not recognized as a
legitimate same-origin, credentialed request."

REJECTION CODE CHOICE: this module reuses `ErrorCode.CSRF_REJECTED`
(governing Sec11.2's CLOSED, 20-code taxonomy -- `cortex_ui.service.
errors.py`) for every Host/Origin/Sec-Fetch-Site rejection, rather than
inventing a 21st ad hoc code. This is a deliberate choice, not the only
possible one: governing Sec8 lists "Reject unexpected Host, Origin, and
Sec-Fetch-Site values" in the SAME bullet as "Require CSRF tokens... for
mutations," and `csrf_rejected` is the taxonomy's closest existing member
in kind (a browser-origin-trust failure, not a credential, validation, or
resource failure). The alternative -- inventing a new out-of-taxonomy JSON
shape, mirroring how `cortex_ui.service.app.NonLoopbackBindError` is
deliberately kept OUTSIDE the `CortexUIError` taxonomy -- was considered and
rejected: `NonLoopbackBindError` fires at process-BIND time, before any
HTTP request could ever be served; this module's rejections fire WHILE
serving a real HTTP request, so a real, closed-taxonomy JSON error envelope
(matching `cortex_ui.service.app._cortex_ui_error_handler`'s own shape and
status-code precedent, `403`) is the more consistent choice for an
already-running service's request/response boundary. Flagged here
explicitly as a Megumi review point.

CSP / NO UNAPPROVED WASM: `script-src 'self'` with NEITHER `'unsafe-eval'`
NOR `'wasm-unsafe-eval'` present blocks ALL WebAssembly instantiation in
CSP-enforcing browsers (both Chromium and Firefox gate `WebAssembly.
instantiate`/`compileStreaming` on one of those two tokens), which is the
correct v9.13.0-scope behavior since NO WebAssembly is approved yet --
"no unapproved WebAssembly" is satisfied by approving none, not by an
allowlist of specific modules that does not exist yet.

PERMISSIONS-POLICY EXTENSIBILITY: every browser feature this module knows
about is denied to every origin (`feature=()`) by default.
`PERMISSIONS_POLICY_FEATURES` and `build_permissions_policy_header()` are
the single, deliberately maintainable point future tasks extend -- the
plan's UI-69 row (Phase 6, OS notification opt-in) originally described
"Includes the single-feature Permissions-Policy edit (`notifications`
feature, additive) under C-M8.1-C-M8.3" as forward-carried work. That
scoping has since LANDED (v9.13.0 AMD10-41, `SEC-UINOTIF-9.13.0-008`, Megumi
T8.2 pass 2 Ruling 1, 2026-09-15) -- `STATIC_SECURITY_RESPONSE_HEADERS`
below now calls `build_permissions_policy_header(extra=(("notifications",
"(self)"),))` rather than the bare no-`extra` form, so the notifications
feature is explicitly, restrictively scoped to `self` in the live header,
not merely denied by default-permissive absence. This paragraph is
corrected here (not silently) per a Megumi P3 doc-nit finding on AMD10-41's
own review: the prior wording still framed this as future work after it
had already shipped. The mechanism itself remains the single, deliberately
maintainable extension point for any STILL-future browser feature this
module does not yet know about, so the DECLARED-vs-EFFECTIVE discipline
Sukuna's C9 established elsewhere in this plan continues to apply to any
later `extra=` addition.

CSP NO-NETWORK BROWSER TEST -- WHAT THE HEADLESS APPROXIMATION DOES AND
DOES NOT PROVE (governing Sec19.2: "CSP and no-network browser tests
proving the application loads with all outbound network access blocked"):
this task ships NO frontend yet (Phase 3 is backend-only; the frontend does
not exist until Phase 4's UI-25) and this project's `requirements-cortex-
ui.txt` deliberately excludes `httpx`/any browser-automation dependency
(see `cortex_ui/service/app.py`'s own module docstring on this discipline).
`tests/cortex_ui/test_http_security.py`'s no-network approximation is
therefore a STATIC, MECHANICAL assertion over the DECLARED policy string:
it parses `CONTENT_SECURITY_POLICY` and asserts no directive contains a
remote scheme (`http://`/`https://` other than the literal `'self'`
keyword), no wildcard (`*`), and `connect-src` -- the directive governing
fetch/XHR/WebSocket/EventSource network calls -- is restricted to `'self'`
alone. This PROVES the declared policy would refuse every outbound network
request IF a browser enforced it faithfully; it does NOT prove any real
browser actually enforces it, and it does NOT exercise a real page load. A
genuine browser-level no-network verification (a real CSP-violation-report
listener or a network-blocked Playwright context) is deferred to the
Phase 4/7 frontend Playwright/E2E suite (plan rows UI-46/UI-56) once a
browsable frontend exists to load -- this limitation is disclosed here and
in the companion test module's own docstring, not silently assumed away.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from cortex_ui.service.errors import ErrorCode

if TYPE_CHECKING:  # pragma: no cover - typing only
    from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = [
    "ALLOWED_LOOPBACK_HOSTNAMES",
    "SecurityPolicy",
    "DEFAULT_POLICY",
    "build_security_policy",
    "CONTENT_SECURITY_POLICY",
    "PERMISSIONS_POLICY_FEATURES",
    "build_permissions_policy_header",
    "REJECTION_STATUS_CODE",
    "REJECTION_ERROR_CODE",
    "STATIC_SECURITY_RESPONSE_HEADERS",
    "evaluate_request",
    "HTTPSecurityMiddleware",
]

# ---------------------------------------------------------------------------
# Loopback hostname allowlist -- deliberately DUPLICATED from
# `cortex_ui.service.app.ALLOWED_LOOPBACK_HOSTS` rather than imported, per
# this codebase's own established precedent (`cortex_ui.service.authz.
# _read_json_body`'s docstring: "keeping each service module's own private
# helpers self-contained instead of reaching into another module's
# underscore-prefixed internals"). `app.py` imports THIS module (to wire the
# middleware into `create_app()`), so importing back from `app.py` here
# would be circular in addition to violating that precedent.
# ---------------------------------------------------------------------------

ALLOWED_LOOPBACK_HOSTNAMES: "frozenset[str]" = frozenset({"127.0.0.1", "::1"})


# ---------------------------------------------------------------------------
# SecurityPolicy -- the two-tier (coarse/strict) policy, see module
# docstring's TWO-TIER POLICY section.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SecurityPolicy:
    """`strict=False` (the default, `DEFAULT_POLICY`): any literal loopback
    HOSTNAME on the Host/Origin headers is accepted regardless of port
    (`allowed_host`/`allowed_origin` are unused/`None`) -- see module
    docstring for why this mode exists and what it still defends against
    (DNS rebinding, unconditionally).

    `strict=True` (`build_security_policy()`): `allowed_host`/
    `allowed_origin` are the EXACT, single literal strings derived from a
    real bound loopback socket -- the governing-Sec8 policy this task's
    dependency note describes ("derive the exact allowed origin from that
    bound port")."""

    strict: bool
    allowed_host: "str | None" = None
    allowed_origin: "str | None" = None


DEFAULT_POLICY = SecurityPolicy(strict=False, allowed_host=None, allowed_origin=None)


def _url_host(host: str) -> str:
    """IPv6 literals need bracket notation in a URL authority component
    (`::1` -> `[::1]`); IPv4 literals are used as-is. Deliberately
    duplicated from `cortex_ui.launcher._url_host()` (same private-helper
    self-containment precedent as `ALLOWED_LOOPBACK_HOSTNAMES` above)."""
    return f"[{host}]" if ":" in host else host


def build_security_policy(host: str, port: int) -> SecurityPolicy:
    """Derives the STRICT, exact allowed Host header + Origin for a real
    bound loopback socket. `host`/`port` are expected to be exactly what
    `sock.getsockname()[:2]` reports AFTER `cortex_ui.service.app.
    create_bound_socket()` (or `cortex_ui.launcher.create_launch_socket()`)
    has bound and verified the socket -- i.e. the REAL OS-assigned
    ephemeral port, never a guessed/default one (governing Sec8, this
    task's UI-17 dependency note).

    Raises `ValueError` (never silently degrades to the coarse policy) if
    `host` is not one of the two governing-Sec4.1 loopback literals -- this
    function's caller (`cortex_ui.launcher._build_default_server()`) has
    already had that same invariant enforced once, structurally, by
    `verify_bound_socket_is_loopback()`; this is a second, independent
    check, not a redundant one -- a corrupted or crafted `host` string
    reaching THIS function must not silently produce a policy that is
    wrong in a way that looks valid.
    """
    if host not in ALLOWED_LOOPBACK_HOSTNAMES:
        raise ValueError(
            f"build_security_policy() requires a literal loopback host, got "
            f"{host!r} -- expected one of {sorted(ALLOWED_LOOPBACK_HOSTNAMES)} "
            "(governing Sec4.1/Sec8)"
        )
    url_host = _url_host(host)
    return SecurityPolicy(
        strict=True,
        allowed_host=f"{url_host}:{port}",
        allowed_origin=f"http://{url_host}:{port}",
    )


# ---------------------------------------------------------------------------
# Host header parsing
# ---------------------------------------------------------------------------


def _split_host_header(value: str) -> "tuple[str, int | None]":
    """Splits a raw `Host` header value into `(hostname, port)`. Handles
    bracketed IPv6 literals (`[::1]:8000`, bare `[::1]`) and bare IPv4/
    hostname-with-port (`127.0.0.1:8000`, bare `127.0.0.1`). A malformed or
    unparseable port is treated as absent (`None`) rather than raising --
    this helper feeds an ALLOWLIST comparison, never a trust decision on
    its own, so the caller's allowlist check is what ultimately fails
    closed on anything unexpected."""
    value = value.strip()
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return value, None
        hostname = value[1:end]
        rest = value[end + 1 :]
        if rest.startswith(":"):
            try:
                return hostname, int(rest[1:])
            except ValueError:
                return hostname, None
        return hostname, None
    if value.count(":") == 1:
        hostname, _, port_s = value.partition(":")
        try:
            return hostname, int(port_s)
        except ValueError:
            return value, None
    # Zero colons (plain IPv4/hostname, no port) or 2+ colons (a bare,
    # unbracketed IPv6 literal, e.g. "::1" -- technically non-conformant as
    # a Host value without brackets, but still an exact, parseable literal
    # this allowlist compares directly).
    return value, None


def _host_ok(value: "str | None", policy: SecurityPolicy) -> bool:
    if not value:
        return False
    if policy.strict:
        return value.strip() == policy.allowed_host
    hostname, _port = _split_host_header(value)
    return hostname.strip() in ALLOWED_LOOPBACK_HOSTNAMES


# The two loopback literals in URL-authority form (IPv6 bracketed) -- used
# only by the coarse/default Origin check below.
_LOOPBACK_ORIGIN_HOSTS: "tuple[str, ...]" = ("127.0.0.1", "[::1]")


def _origin_ok(value: str, policy: SecurityPolicy) -> bool:
    value = value.strip()
    if policy.strict:
        return value == policy.allowed_origin
    return any(
        value == f"http://{literal}" or value.startswith(f"http://{literal}:")
        for literal in _LOOPBACK_ORIGIN_HOSTS
    )


_SEC_FETCH_SITE_ALLOWED: "frozenset[str]" = frozenset({"same-origin", "none"})
_MUTATING_METHODS: "frozenset[str]" = frozenset({"POST", "PUT", "PATCH", "DELETE"})


# ---------------------------------------------------------------------------
# Response security headers (governing Sec8's static header bullets)
# ---------------------------------------------------------------------------

# "Use restrictive CSP with no remote sources, no inline scripts, no
# `eval`, and no unapproved WebAssembly." + "Send `frame-ancestors 'none'`".
# `script-src 'self'` with neither `'unsafe-eval'` nor `'wasm-unsafe-eval'`
# blocks WebAssembly instantiation too -- see module docstring's CSP /
# NO UNAPPROVED WASM section.
CONTENT_SECURITY_POLICY: str = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)

# Every browser feature this module knows about, denied to every origin by
# default -- see module docstring's PERMISSIONS-POLICY EXTENSIBILITY section
# for how a future task (UI-69) adds exactly one entry via `extra=`.
PERMISSIONS_POLICY_FEATURES: "tuple[str, ...]" = (
    "accelerometer",
    "autoplay",
    "camera",
    "display-capture",
    "encrypted-media",
    "fullscreen",
    "geolocation",
    "gyroscope",
    "magnetometer",
    "microphone",
    "midi",
    "payment",
    "picture-in-picture",
    "publickey-credentials-get",
    "screen-wake-lock",
    "sync-xhr",
    "usb",
    "xr-spatial-tracking",
)


def build_permissions_policy_header(extra: "Iterable[tuple[str, str]]" = ()) -> str:
    """Builds the `Permissions-Policy` header value: every feature in
    `PERMISSIONS_POLICY_FEATURES` denied (`feature=()`), plus any
    `(feature, allowlist)` pairs a caller supplies additively (e.g. a
    future `UI-69` call passing `(("notifications", "(self)"),)`). Never
    hand-assemble this header string outside this function -- see module
    docstring's PERMISSIONS-POLICY EXTENSIBILITY section."""
    parts = [f"{feature}=()" for feature in PERMISSIONS_POLICY_FEATURES]
    parts.extend(f"{feature}={allowlist}" for feature, allowlist in extra)
    return ", ".join(parts)


STATIC_SECURITY_RESPONSE_HEADERS: "tuple[tuple[bytes, bytes], ...]" = (
    (b"content-security-policy", CONTENT_SECURITY_POLICY.encode("ascii")),
    (b"x-content-type-options", b"nosniff"),
    # Defense-in-depth companion to CSP's `frame-ancestors 'none'` -- some
    # older/non-CSP-aware tooling honors only this header.
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    # SEC-UINOTIF-9.13.0-008 (Megumi T8.2 pass 2 Ruling 1, 2026-09-15): the
    # single additive extra= scoping this module's own PERMISSIONS-POLICY
    # EXTENSIBILITY docstring section (above) names as the UI-69 forward
    # carry. The OS-notification feature (os-notify.ts, shipped G-A) must be
    # explicitly, restrictively scoped to `self` rather than left absent
    # (default-permissive under standard browser semantics, not default-
    # deny) -- explicit scoping is audit-visible discipline, the same
    # standard Sukuna's C9 applies to a header elsewhere in this plan.
    (
        b"permissions-policy",
        build_permissions_policy_header(extra=(("notifications", "(self)"),)).encode(
            "ascii"
        ),
    ),
)


# ---------------------------------------------------------------------------
# Request evaluation
# ---------------------------------------------------------------------------

# Reuses the CLOSED Sec11.2 taxonomy's `csrf_rejected` code -- see module
# docstring's REJECTION CODE CHOICE section for why, and why `403` matches
# `cortex_ui.service.app._PROVISIONAL_STATUS_BY_CODE[ErrorCode.CSRF_REJECTED]`
# (cross-checked directly by this module's own test suite).
REJECTION_ERROR_CODE: ErrorCode = ErrorCode.CSRF_REJECTED
REJECTION_STATUS_CODE: int = 403


def _reject() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": REJECTION_ERROR_CODE.value}},
        status_code=REJECTION_STATUS_CODE,
    )


def evaluate_request(headers: Headers, *, method: str, policy: SecurityPolicy) -> "JSONResponse | None":
    """Governing Sec8's request-time gate: `None` means the request may
    proceed; a `JSONResponse` means it must be returned immediately without
    ever reaching routing, session lookup, or any handler.

    Order matters for cost, not correctness (every check is independently
    sufficient to reject): Host is checked first since it is present on
    every well-formed HTTP/1.1+ request and is the primary DNS-rebinding
    defense (module docstring); Sec-Fetch-Site next (present on nearly all
    modern-browser requests, including many that omit `Origin`); Origin
    last.
    """
    if not _host_ok(headers.get("host"), policy):
        return _reject()

    sec_fetch_site = headers.get("sec-fetch-site")
    if sec_fetch_site is not None and sec_fetch_site.strip().lower() not in _SEC_FETCH_SITE_ALLOWED:
        return _reject()

    origin = headers.get("origin")
    if origin is not None:
        if not _origin_ok(origin, policy):
            return _reject()
    elif policy.strict and method.upper() in _MUTATING_METHODS:
        # governing Sec8: browsers attach `Origin` to every state-changing
        # fetch/XHR request (same-origin included, in every modern
        # browser). A mutating request with NO `Origin` at all is refused
        # rather than assumed benign -- defense-in-depth alongside the
        # Host check. Only enforced in STRICT mode: the coarse/default
        # policy's own back-compat contract (module docstring) is that a
        # missing `Origin` is never, by itself, a rejection reason, so as
        # not to regress the pre-existing UI-16/UI-18/UI-19 test fixtures
        # that never send one.
        return _reject()

    return None


# ---------------------------------------------------------------------------
# ASGI middleware
# ---------------------------------------------------------------------------


class HTTPSecurityMiddleware:
    """Pure ASGI middleware (not `starlette.middleware.base.
    BaseHTTPMiddleware`) -- deliberately, so this module never buffers or
    reconstructs a streaming response body. `UI-23`'s authenticated SSE
    event stream is a later Phase-3 task that will be wrapped by this same
    middleware (via `create_app()`'s single `middleware=` list); a
    body-buffering `BaseHTTPMiddleware` implementation would be a structural
    problem for that future streaming response, so a raw ASGI class is the
    correct choice now, not merely an optimization.

    On a rejected request: sends the `evaluate_request()` JSON response and
    returns WITHOUT ever calling the wrapped app -- no route, session
    lookup, or `AuthService` code runs.

    On an allowed request: wraps `send` so that `STATIC_SECURITY_RESPONSE_
    HEADERS` is appended to EVERY response `http.response.start` message --
    including ones Starlette's own `ExceptionMiddleware`/`CortexUIError`
    handler produced further inside the stack, so error responses carry the
    same security headers as success responses.

    UPDATED by task UI-24 (`cortex_ui/service/api/__init__.py`): this
    middleware is the outermost SECURITY-relevant ASGI layer -- the first
    to see raw request headers for the Host/Origin/Sec-Fetch-Site checks
    above -- but is no longer, as of UI-24, the absolute outermost entry of
    `create_app()`'s `middleware=` list. `cortex_ui.service.api.
    CorrelationIdMiddleware` now wraps one layer further out, purely to tag
    every response (including one THIS class rejects before routing) with a
    correlation id; it never inspects or alters any security decision this
    class makes, and this class's own request-time gate and static-header
    behavior are unchanged by that addition.
    """

    def __init__(self, app: "ASGIApp", *, policy: "SecurityPolicy | None" = None) -> None:
        self._app = app
        self._policy = policy if policy is not None else DEFAULT_POLICY

    async def __call__(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        if scope["type"] != "http":
            # Non-HTTP scopes (`lifespan`, and any future `websocket`) pass
            # through untouched -- this module's request-time gate is an
            # HTTP-header concept only. `AuthService.invalidate_all_sessions`
            # is wired to the `lifespan` `shutdown` event by `create_app()`
            # independently of this middleware; nothing here must interfere
            # with that.
            await self._app(scope, receive, send)
            return

        async def send_wrapper(message: dict) -> None:
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = [
                    *message.get("headers", ()),
                    *STATIC_SECURITY_RESPONSE_HEADERS,
                ]
            await send(message)

        headers = Headers(scope=scope)
        rejection = evaluate_request(headers, method=scope.get("method", "GET"), policy=self._policy)
        if rejection is not None:
            # Routed through the SAME send_wrapper as a normal response --
            # even this module's own rejection response carries the static
            # security headers (see this class's own docstring).
            await rejection(scope, receive, send_wrapper)
            return

        await self._app(scope, receive, send_wrapper)
