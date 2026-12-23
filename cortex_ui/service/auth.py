"""cortex_ui.service.auth -- Authentication service for the Cortex Browser UI
(task UI-18, v9.13.0 Phase 3).

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.1 (bootstrap token + owner login), Sec6.2
(credential storage -- delegated entirely to `cortex.control.owner_identity`,
UI-06), Sec6.3 (capability classes -- the four-gate destructive/break-glass
model is UI-19/UI-35/UI-36's job, NOT this module's), Sec8 (browser security
model -- loopback posture, no `Secure`-cookie rationale below), Sec11.2
(stable error taxonomy, reused verbatim via `cortex_ui.service.errors`),
Sec19.2 (security test list this module's companion test suite
implements).

CREDENTIAL PATH (governing Sec6.2, plan row UI-18: "Calls UI-06's
owner-identity module -- no parallel credential path"): this module NEVER
stores, hashes, or compares a password itself. Every credential operation
delegates to `cortex.control.owner_identity` (UI-06) -- `enroll()` for
first-run, `verify()` for login. `reenroll()` is DELIBERATELY NEVER CALLED
ANYWHERE in this module (Megumi's UI-06 cumulative-checkpoint forward-carry
recorded against this task): the four-gate break-glass
re-enrollment/recovery flow is UI-19/UI-35/UI-36's scope, not this one's.
`tests/cortex_ui/test_auth.py::TestNoReenrollSurface` proves this
structurally, via AST inspection of this module's own source -- not by
convention or a naive substring check (this docstring necessarily mentions
"reenroll" in prose several times; a text-search guard would be a false
positive against itself).

BOOTSTRAP TOKEN OWNERSHIP SPLIT: `cortex_ui.launcher` (UI-17) GENERATES the
one-time bootstrap token (`generate_bootstrap_token()`) -- launcher.py's own
docstring states: "ENFORCING expiry against a live request is UI-18's
(auth.py's) job, not this module's." This module owns registration
(`AuthService.issue_bootstrap_token()`) and single-use/expiry/
constant-time-comparison ENFORCEMENT (`AuthService.exchange_bootstrap_token()`)
against whatever token the caller registered. No token is ever GENERATED
inside this module. The live wiring closing this loop is in
`cortex_ui.launcher._post_ready()` (extended by this task): after minting
the token it would otherwise only print, it best-effort reaches the running
ASGI app's `app.state.auth` (via `server.config.app`, uvicorn's own
attribute chain) and registers it there -- see that function's docstring for
the full mechanism and its fail-soft posture (a fake/test server without a
`.config.app.state.auth` chain is a silent no-op, never a crash).

BOOTSTRAP TTL SOURCE (ISS-BOOTSTRAPTTL-9.13.0-001, USER decision D10,
2026-08-23, supersedes the paragraph a prior revision of this docstring had
here): `DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS` below is no longer an
independently hard-coded `120.0` literal duplicated from `cortex_ui.launcher.
BOOTSTRAP_TOKEN_TTL_SECONDS` -- both now import from a THIRD, shared leaf
module, `cortex_ui.bootstrap_ttl` (stdlib-only, imports neither `launcher.py`
nor this module, so it closes no cycle for either importer). The
`launcher.py -> service.app -> auth.py` import chain that made a direct
`auth.py -> launcher.py` import impossible in the first place (see that
chain's own module docstrings) is UNCHANGED and still real -- what changed is
that the shared VALUE now has one authoritative owner instead of two
literals a future edit could silently let drift apart, which is exactly what
`tests/cortex_ui/test_auth.py::TestBootstrapTtlConstant` still guards
against (now trivially true by construction rather than by convention). The
value the LIVE launcher actually issues per-launch is resolved from
`protocol.config.yaml`'s `cortex_ui.bootstrap_token_ttl_seconds` key (default
1800s, fail-closed bounds [60, 86400]s) by `cortex_ui.launcher.run_launcher()`
and passed explicitly to `AuthService.issue_bootstrap_token(token,
ttl_seconds=...)` -- `DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS` below is this
method's own PARAMETER DEFAULT for any OTHER caller that does not pass
`ttl_seconds` explicitly, not the value a real launch uses.

SESSION STORE: purely in-process (a plain Python dict; this is a single
local service, not a distributed system, so no external session backend is
introduced). NEVER persisted to disk: a service restart is therefore both a
bootstrap-token invalidation AND a full session invalidation event for
free, by construction -- governing Sec6.1's "sessions expire ... at service
shutdown" and this module's restart-invalidation tests rely on this
structural property (a fresh `AuthService` instance shares no state with
any prior one), not a separate persistence-clearing step.
`AuthService.invalidate_all_sessions()` is ALSO wired to Starlette's
`on_shutdown` event by `cortex_ui.service.app.create_app()`, for the
in-process case where the ASGI application itself is torn down and rebuilt
without the OS process exiting.

COOKIE POSTURE (governing Sec6.1, Sec8): `HttpOnly`, `SameSite=Strict`,
`Path=/`, and a `Secure` attribute DERIVED STRUCTURALLY per request, never a
hardcoded literal (`SEC-CORTEXUI-9.13.0-008`, train row AMD10-30a --
MF-AMD10-30A-01 flagged this paragraph as stale prose after the fix landed;
this revision closes that gap). `_cookie_secure_for_request()` (defined
below, next to `_set_session_cookie()`) reads the ASGI `scope["scheme"]`
key (via `request.url.scheme`) that the ASGI SERVER itself sets from the
real transport it accepted a connection over -- NOT from any request
header; this codebase wires no forwarded-header trust mechanism anywhere
(no `ProxyHeadersMiddleware`, no `X-Forwarded-Proto` handling), and none is
honoured, by design (CWE-16/CWE-346). TODAY's only live configuration
(`cortex_ui.launcher`, loopback-only, no TLS -- governing Sec4.1/Sec8,
verified structurally by UI-16's `verify_bound_socket_is_loopback()`)
always presents `scope["scheme"] == "http"`, so `Secure` is always ABSENT
in practice: this is a disclosed, spec-compliant OUTCOME of the current
bind, not a hardcoded policy. A browser NEVER sends a `Secure` cookie back
to an `http://` origin -- forcing that attribute on over plain HTTP would
not harden the session, it would silently and permanently break it, since
every authenticated request after the first would arrive with no cookie at
all; the structural derivation avoids exactly that failure mode while also
no longer needing a manual edit if a future TLS or reverse-proxy bind ever
makes `scope["scheme"] == "https"` (out of this project's v9.13.0 scope
today, per UI-16's loopback-only bind guard).

RATE LIMITING (governing Sec8: "Rate-limit authentication ... attempts
locally without revealing whether a credential field was close to
correct"): the system has exactly ONE owner account and exactly ONE
credential field (password) -- there is no username to enumerate and
therefore no per-FIELD signal to leak. What this module still guarantees is
uniform-response-per-outcome-class: a wrong password, a rate-limited
attempt, and a genuine system-state failure (corrupt verifier / keyring
unavailable) are each mapped to a single stable code, and none of them
echoes any detail about WHY (governing Sec11.1: "API errors never expose
... raw exception representations"). No artificial timing padding is added
-- `owner_identity.verify()`'s own `hmac.compare_digest`-based comparison
already avoids a hash-comparison timing oracle, and this module introduces
no new one.

LOCKOUT SCOPING (SEC-CORTEXUI-9.13.0-009, task UI-19 partial remediation):
`is_login_locked_out()` / `record_login_failure()` / `record_login_success()`
are now keyed by the caller's own pre-auth `session_id` (a per-source /
per-session window), NOT a single `AuthService`-wide shared counter. Prior
to this change, ANY caller able to reach `/api/v1/auth/login` -- regardless
of which pre-auth session presented the request -- shared one global
failure count, so a caller unrelated to the legitimate owner's own
in-progress login could force a sustained lockout against it
(`.protocol-state/security-review.md`, UI-18 review, "Rate limiting"
section: "login lockout is a single shared window (not per-session/
per-source)"). This task closes the per-session/per-source scoping half of
that finding, verbatim from the finding's own title. **It does NOT close
the finding outright**: (1) a caller who already possesses the SAME
session's cookie as the legitimate owner (session theft, or a same-origin
JS execution context) still shares that session's fate with the owner --
no per-source scoping mechanism can distinguish two different physical
actors presenting an identical, valid session identifier; that is a
session-confidentiality problem, not a lockout-scoping one, and is out of
this finding's stated scope. (2) The cross-origin vector this finding names
explicitly ("a same-origin JS execution context once UI-20's Origin checks
are NOT yet in place") is UI-20's Host/Origin/CSRF-header job, not this
module's -- per-session scoping narrows the blast radius (unrelated
sessions can no longer contend for the same lockout window) but does not
by itself require the attacker to be same-origin. Megumi's re-review should
confirm, once UI-20 lands, whether Origin/Host checks close the remaining
same-machine/cross-origin surface or whether it is judged an accepted
residual, per the forward-carry note's own instruction.

TASK T2.2 EXTENSION (v9.13.0, production CSRF issuance channel, synthesis
decision D2, verbatim: "CSRF issuance piggybacks on `auth/login` +
`auth/status` responses (Inumaki contract + Megumi lifecycle): body-only
`csrf_token` field, synchronizer pattern kept, session-bound, `status`
returns-existing/issues-if-absent, rotation on login,
`clear_csrf_token()` verified on logout/session death, `CSRF_REJECTED`
before business logic."): this module now reads `request.app.state.authz`
(a `cortex_ui.service.authz.AuthzService`, already constructed and stored
by `cortex_ui.service.app.create_app()`) from three route handlers:

- `_login()`: after `promote_to_authenticated()` succeeds, calls
  `authz.issue_csrf_token(new_session.session_id)` unconditionally --
  every login mints a FRESH token, satisfying "rotation on login." Because
  `promote_to_authenticated()` always deletes the pre-auth session id and
  issues a brand-new one (see this module's own SESSION FIXATION section),
  there is structurally never a pre-existing token for that new session id
  to collide with; "rotation" here means the route always calls the
  issuing (never the peeking) method, not that it must overwrite a
  same-session prior value.
- `_status()`: calls `authz.get_csrf_token()` (a NON-mutating peek,
  `cortex_ui/service/authz.py`'s own new T2.2 accessor) first, and only
  falls back to `issue_csrf_token()` if that returns `None` -- so a
  repeated status poll (the common case; `AuthFlow.tsx` polls this route
  on a timer) returns the SAME token every time instead of silently
  invalidating one already in flight to the frontend. This deliberately
  mirrors the reasoning documented at
  `validate_authenticated_session()`'s own docstring for why `_status()`
  must not treat a mere liveness check as a mutating action.
- `_logout()`: calls `authz.clear_csrf_token(session_id)` BEFORE
  `auth.invalidate_session(session_id)` -- session death always kills the
  token, whether death arrives via an explicit logout call or (see
  `cortex_ui.service.app.create_app()`'s existing `on_shutdown` wiring for
  `auth_service.invalidate_all_sessions`) a service shutdown; a stray
  future request replaying an old, now-logged-out session's token can
  never pass `authz.verify_csrf_token()` again, since the session cookie
  itself is already invalid by that point regardless (this call closes the
  narrower, session-still-live-but-logging-out race window instead of
  relying on session invalidation alone).

The token is delivered EXCLUSIVELY in the JSON response body of these two
routes (`{"authenticated": true, "csrf_token": "..."}`) -- never as a
cookie, never as a response header. This is a DELIBERATE continuation of
`authz.py`'s own synchronizer-pattern rationale (see that module's CSRF
docstring section): a cookie or ambient-readable header would be
automatically replayed by the browser on every request (defeating the
whole point of a synchronizer token, which must be something an attacker's
forged cross-site request cannot also possess), so the ONLY channel is a
value the frontend must have explicitly read out of a same-origin,
authenticated JSON response body first.

`_enroll()` is DELIBERATELY UNCHANGED by this task -- synthesis decision
D2 names `auth/login` + `auth/status` only, not `auth/enroll`. This is not
a gap: a freshly-enrolled session that has never yet received a token
still gets one the FIRST time it calls `/auth/status` (the
"issues-if-absent" half of D2 above) -- the frontend's own consumption of
that value (wiring `getCsrfToken()`, currently a disclosed stub per
`dailyWorkspaceTransport.ts`/`researchTransport.ts`'s own comments, to
this channel) is a separate, parallel task's scope, not this one's. See
`tests/cortex_ui/test_auth.py::TestCsrfIssuanceOnAuthRoutes` for the full
test suite this task adds.

AMENDMENT 5, TASK A5.1 (v9.13.0, head of the Amendment 5 serial chain,
USER GATE-2 approved 2026-08-25): extends `GET /auth/status` with
`idle_expires_at`, `absolute_expires_at`, `warning_threshold_seconds`,
`final_warning_seconds`, a server-computed closed 3-state `next_action`,
and `process_instance_id`. Governing design: Megumi's 2026-08-24 security
design doc (`.protocol-state/pending-appends/2026-08-24-megumi-amendment5-
security-design.md` §2/§3, `@approved`), remediating Toji finding `UX-001`
(`audits/2026-08-24-toji-cortex-ui-usability-session-lifecycle-external-
users.md`). The route remains STRICTLY NON-TOUCHING -- reuses
`validate_authenticated_session()` UNCHANGED; `SEC-AUTH-9.13.0-001`'s own
guarantee (a status poll must never itself slide the idle
window it is merely reporting on) is extended, not reopened, by this
task. See `AuthService.session_status_fields()`'s own docstring for the
`next_action` priority-ordering formula and the binding time-authority
discipline (Megumi §2: every wall-clock deadline is computed from
`datetime.now(timezone.utc)` plus a duration derived ENTIRELY from
monotonic deltas, never a monotonic float reinterpreted as an epoch
instant). Scope discipline: this task touches ONLY this module (plus its
test suite) -- A5.2 through A5.7 (`/auth/continue`, the bounded
reauthentication tombstone, `/auth/rejoin`, logout CSRF, etc.) are
serialized behind this row precisely because they all edit this same
file, and are DELIBERATELY NOT implemented here.

AMENDMENT 5, TASK A5.2 (v9.13.0, second row of the Amendment 5 `auth.py`
serial chain, dependency A5.1): adds `POST /api/v1/auth/continue` -- the
ONE deliberately-touching path among Amendment 5's additions. Governing
design: Megumi's 2026-08-24 security design doc §4, `@approved`, and her
2026-08-25 combined SEC-001/UX-001 remediation ruling (`.protocol-state/
pending-appends/2026-08-25-megumi-toji-UX001-SEC001-reconciliation.md`,
task A5.2-R) which SUPERSEDES the original §4 gate order below -- see that
ruling's "Exact, implementable contract change for Yuuji" section for the
corrected contract, implemented verbatim. `SEC-CORTEXUI-9.13.0-059` is the
control id for this route (`IMPL-IDTRACE-9.13.0-001`: re-derived from the
design-time `-058` candidate label to the actual minted registry id).
Gate order (corrected, A5.2-R): resolve the session
READ-ONLY first (`validate_authenticated_session()`, the same non-touching
resolver `/auth/status` already uses -- NOT `require_authenticated_
session()`, which would touch before the request has been proven
genuine), then the CSRF synchronizer check (`authz.verify_csrf_token()`,
the SAME check `authorize()` already enforces for `mutate`-and-stronger
capability classes; this is the first `auth.py`-owned route to need it
directly, since `login`/`enroll` are pre-auth and `status` is read-only),
then the absolute-ceiling check via `session_status_fields()`'s corrected
`next_action` formula (see that method's own docstring for the UX-001
fix) evaluated on the STILL-UNTOUCHED session, and only once every gate
above has passed does a single atomic `auth.touch()` call run -- the ONE
and ONLY mutation this route ever performs, and it never runs on a
rejection path. If the ceiling gate rejects, the request is rejected with
the EXISTING `ErrorCode.OPERATION_CONFLICT` -- never a 21st taxonomy code
(`errors.py`'s closed-at-20 discipline, design §0/§4) -- disambiguated by
ROUTE CONTEXT alone: the frontend only ever calls this route for this one
reason, so `operation_conflict` FROM `/auth/continue` means, unambiguously,
"cannot be extended past the absolute ceiling." No new response-body field
is added for this -- `cortex_ui.service.app`'s `_cortex_ui_error_handler`
stays exactly as it is (its own docstring: "returns ONLY the stable code
string... never `exc.detail`"); design §5.4 draws the explicit contrast (a
brand-new, non-generic-envelope route is what earns a body field; this
route reuses the existing uniform one). On success, the response body is
the SAME shape `/status` returns (a SECOND, post-touch `session_status_
fields()` call -- see `_continue()`'s own docstring for why this is now
two calls, not one, under the corrected gate order), so the frontend never
needs a follow-up call to learn the freshly-rotated deadlines. See
`_continue()`'s own docstring for the full gate-by-gate walkthrough. Scope
discipline unchanged: A5.3 through A5.7 remain DELIBERATELY NOT
implemented here.

AMENDMENT 5, TASK A5.3 (v9.13.0, third row of the Amendment 5 `auth.py`
serial chain, dependency A5.2, committed `859c8349`): the bounded
reauthentication tombstone -- `POST /api/v1/auth/reauthenticate` and
`GET /api/v1/auth/reauth-status` -- the direct, structural fix for Toji
finding `IMPL-001` (HIGH): `SessionExpiredModal` previously wired its
password form to `login()`, which cannot succeed once a session has
genuinely expired (`_require_pre_auth_session` finds nothing to
promote -- a doomed form shown to the owner). Governing design: Megumi's
2026-08-24 security design doc §5 (5.1-5.4), `@approved`,
`SEC-CORTEXUI-9.13.0-059` candidate, implemented verbatim EXCEPT for
one since-changed constant: `REAUTH_GRACE_WINDOW_SECONDS` is now 12 hours by
default and configurable (ISS-UISESSIONTIMES-9.13.1-P2-001), replacing §5.2's
`300.0` and decision D9's `900.0`. `SIGNED_OUT_MARKER_TTL_SECONDS` stays at
900.0: sign-out deletes the session, so nothing becomes recoverable when the
marker lapses.

ONE MECHANISM SERVES BOTH IDLE AND ABSOLUTE EXPIRY (design §5.1, ruling
on Nobara's own §12.3 open question -- resolved, not deferred): a
tombstone's `reason` field is the ONLY thing that differs between the
two cases; the reauthentication mechanism itself (fresh password,
rate-limited, single-use, mints a brand-new authenticated session) is
identical either way. A genuine SERVICE RESTART gets categorically
different treatment for free, structurally -- the tombstone store below
is an in-process dict, wiped exactly like `_sessions` on restart (see
this module's own SESSION STORE docstring section); no special-case
restart-detection code is needed, `reauth_available` is simply `false`
because the record genuinely does not exist. This is what makes a
restart and a grace-window-elapsed cookie genuinely indistinguishable to
a caller (design §5.1's own closing sentence;
`tests/cortex_ui/test_auth.py::TestReauthentication::
test_fresh_authservice_instance_with_old_cookie_is_indistinguishable_
from_grace_window_elapsed` proves this directly).

TOMBSTONE CREATION (design §5.2): `get_session()`'s existing eviction
path is extended -- when the evicted record's `stage == "authenticated"`
(pre-auth sessions are NEVER tombstoned), a `ReauthTombstoneRecord` is
`setdefault` (never overwritten -- a later poll on the same dead cookie
must not keep resetting the grace window) into `_reauth_tombstones`,
keyed by the OLD (now-dead) session id, recording `reason` (checked in
the SAME order `_is_expired()` itself checks: inactivity first, then the
absolute ceiling) and `tombstone_expires_at`.

`POST /api/v1/auth/reauthenticate` (design §5.3): body `{"password":
string}`. Correlator is the OLD session cookie (nothing has told the
browser to clear it merely on expiry). Gate order: tombstone lookup
(`AUTHENTICATION_REQUIRED` if none/expired -- the SAME code
`_require_pre_auth_session` already uses for "nothing recognizable to
work with") -> dedicated `_reauth_*` rate limit (`RATE_LIMITED`,
independent counter, same shape as `LOGIN_RATE_LIMIT_*`) ->
`verify_owner_password()`, the SAME three-exception ->
`INTERNAL_FAILURE` mapping `_login()` already uses, verbatim (never a
duplicated, potentially-divergent credential path) -> wrong password
records a failure WITHOUT consuming the tombstone (mirrors `authz.py`'s
own "consumed only on full success" discipline, so one mistyped attempt
does not cost the whole grace window) -> correct password clears the
attempt history, DELETES the tombstone (single-use, matching
`exchange_bootstrap_token()`'s own consumed-on-success discipline),
mints a BRAND-NEW `SessionRecord` directly at `stage="authenticated"`
(no pre-auth record exists to pop from, so this is a new method,
`_mint_authenticated_session()`, structurally parallel to
`promote_to_authenticated()` but without the pop), issues a fresh CSRF
token (rotation, matching login's own "always issue, never peek"
discipline), sets the new session cookie. Response: the full
`/status`-shape success body (§3), so the frontend never needs a
follow-up call to learn the freshly-rotated deadlines. NO CSRF header is
required on this route -- deliberate, matching `_login()`'s own
precedent: no session-bound CSRF token can exist yet for a caller with
no live session, and the Host/Origin/Sec-Fetch-Site gate
(`http_security.py`, outermost, runs on every request) is the actual
defense here, exactly as it already is for `/auth/login`.

`GET /api/v1/auth/reauth-status` (design §5.4): the `reauth_available`
capability-flag route -- ALWAYS 200, non-mutating,
UNAUTHENTICATED-REACHABLE by design (the whole point is answering this
question for a session that no longer authenticates), deliberately
OUTSIDE the generic `CortexUIError`/`_cortex_ui_error_handler` envelope
(that handler's own docstring: "returns ONLY the stable code string ...
never `exc.detail`" -- special-casing one route's body would be the
first crack in a closed taxonomy this codebase has otherwise kept
scrupulously shut). Response: `{"reauth_available": bool, "reason":
"idle_timeout" | "absolute_timeout" | "signed_out" | "no_record"}`,
checked in this exact order: (1) a live tombstone exists -> `{true,
tombstone.reason}`; (2) a live `_signed_out_markers` entry exists ->
`{false, "signed_out"}`; (3) neither -> `{false, "no_record"}` (covers
both "never had a session" and "process restarted, nothing survives"
identically -- the frontend does not need to, and per §5.1's ruling,
should not try to, distinguish those two). **`_signed_out_markers`
scope discipline (design §7, task A5.6's forward-carry):** this task
declares the `_signed_out_markers` dict, its record type, and the
reauth-status check order above -- it does NOT populate the dict.
`_logout()` is DELIBERATELY UNCHANGED by this task; wiring a
`setdefault` marker into `_logout()`'s own invalidation path is task
A5.6's job (design §7: "before invalidating, `setdefault` a
`_signed_out_markers[old_session_id]` entry"), serialized behind this
row for the same reason A5.3-A5.7 all serialize on this one file. Until
A5.6 lands, `_signed_out_markers` is always empty in production, so the
`"signed_out"` branch above is currently unreachable via `_logout()`
alone -- `tests/cortex_ui/test_auth.py::TestReauthStatusSignedOutMarker`
exercises the check-order logic directly (white-box) against the
declared dict/record type, disclosed as testing the MECHANISM this task
owns, not the population task A5.6 owns.

`SEC-CORTEXUI-9.13.0-063` is the control id for this task's routes
(re-derived from the design-time candidate label per
`IMPL-IDTRACE-9.13.0-001`, same id A5.2's docstring already cites for
its own, narrower share of the same design section -- Megumi's review
assigns the final registry id). Scope discipline unchanged: A5.4 through
A5.7 (`/auth/rejoin`, logout CSRF, timezone persistence) remain
DELIBERATELY NOT implemented here.

AMENDMENT 5, TASK A5.4 (v9.13.0, fourth row of the Amendment 5 `auth.py`
serial chain in this task's dispatch order -- dependency A5.1's
`process_instance_id`, dispatched after A5.6 in Mission Control's actual
train ordering; see Megumi's 2026-08-24 plan-review Task 1 Sec3.1 for the
`auth.py`-shared-file serialization concern this row is one link of):
`POST /api/v1/auth/rejoin`, plus the launcher-side half of the fix
(module `cortex_ui.launcher`'s `_wait_for_revival_signal()`) and the
frontend half (`frontend/cortex-ui/src/hooks/useServerRevivalProbe.ts`).
Governing design: Megumi's 2026-08-24 security design doc Sec6 (6.1-6.3),
`@approved`, remediating Toji finding `DESIGN-001` (HIGH): the audit's
core finding was that the launcher and a parked tab DISAGREED about what
"revived" means -- the launcher's own prior suppression signal (module
`cortex_ui.launcher`'s `first_request_event`, set by ANY HTTP request
reaching the app, regardless of whether it proved anything) actively
defeated the one browser action that would fix things, while the parked
tab's own probe (module docstring above did not previously cover this;
see `useServerRevivalProbe.ts`'s own header) treated ANY resolved
`fetch()` -- 401/500 included -- as "revived" and blindly reloaded.

Registry id **`SEC-CORTEXUI-9.13.0-069`** (minted; Megumi Tier-3
`@approved` on this task's own review,
`.protocol-state/pending-appends/2026-08-25-megumi-A5.4-review.md`) is
this row's confirmed control id -- distinct from the design-time
candidate `-061` (design Sec8), which was only ever a placeholder
numeral, never a reservation. This id was substituted in (A7.1-R
placeholder-substitution chore) for this row's own interim label,
which this module cited during implementation per that task's own
dispatch instructions, since no docstring/comment could assert a
specific numeral Gojo had not yet confirmed.

`process_instance_id` (already exposed by A5.1's extended `/auth/status`
shape, `AuthService.process_instance_id` above) SEPARATES LIVENESS FROM
IDENTITY (design Sec6.1): a tab that successfully authenticated against
THIS process always knows which process generation it last talked to:
comparing that remembered value against whatever process answers a
revival probe is what distinguishes "the SAME process had a transient
blip" from "a GENUINELY NEW process is now running" -- something mere
request arrival can never distinguish.

`POST /api/v1/auth/rejoin` (design Sec6.2) -- deliberately `POST`, not
`GET`, even though no request body is required: this route has a
mutating side effect (it can single-claim the one pending bootstrap
grant, see `AuthService.claim_pending_bootstrap_fragment()` below), and a
`GET` with a side effect is the classic state-changing-GET/prefetch
hazard OWASP flags -- speculatively prefetchable by a browser, a
link-scanner, or a security-extension crawler in a way a same-origin
`POST` structurally is not. UNAUTHENTICATED-REACHABLE by design, same
reasoning as `/auth/reauth-status` (Sec5.4 above): the whole point is
answering "should this dead/parked tab reconnect" for exactly the caller
that has no live session to present. NO CSRF header required -- same
precedent as `/auth/reauthenticate`/`/auth/login`: no session-bound CSRF
token can exist for a caller with no live session, and the outermost
Host/Origin/Sec-Fetch-Site gate (`http_security.py`, runs on every
request before this route is ever reached) is the actual defense here.
The comparison header itself, `X-Cortex-UI-Last-Process-Id`
(`_PROCESS_ID_HEADER_NAME` below) -- a deliberately CUSTOM, non-"simple"
header, never a body field alone -- is a SECOND, independent layer: a
custom header forces CORS preflight for any genuinely cross-origin
caller, and `http_security.py`'s own docstring already establishes this
codebase never emits a single `Access-Control-Allow-*` header on any
path, so a cross-origin caller cannot complete that preflight regardless
of what this route itself does.

Gate (the entire route, no session/CSRF gate precedes it): compares the
caller-supplied `X-Cortex-UI-Last-Process-Id` header value (absent ->
treated as an empty string, deliberately -- design Sec6.2: "Different (or
header absent) -> a genuine new process," never a special-cased third
outcome) against `auth.process_instance_id`. EQUAL -> `{"same_process":
true}` -- the caller's probe reached the SAME still-running process it
last knew; a transient blip that self-healed, not a restart; the
caller's own reload is safe here, exactly as the pre-this-task blind
reload always was for this one case. NOT EQUAL -> a genuine new process:
`auth.claim_pending_bootstrap_fragment()` is consulted (single-claim --
see that method's own docstring for the confidentiality/
indistinguishability requirement covering every reason it can return
`None`), and the response is `{"same_process": false, "bootstrap_
fragment": <fragment-or-None>}`.

THIS DOES NOT WEAKEN THE SINGLE-USE BOOTSTRAP GATE ANYWHERE: the claimed
fragment still must complete the EXACT SAME `/auth/bootstrap` exchange
(`exchange_bootstrap_token()`, unchanged by this task -- single-use,
constant-time-compared, expiry-checked) to become a session. This route
only affects DELIVERY of an already-valid, already-time-bounded grant to
the one tab that asks first -- it never mints, extends, or bypasses the
underlying token's own lifecycle.

`BootstrapTokenRecord.claimed_for_revival` (new field, default `False`):
set exactly once, by `claim_pending_bootstrap_fragment()`'s own success
path, the first time ANY caller successfully claims the pending
fragment -- a SECOND caller (a second parked tab probing moments later)
sees `claimed_for_revival is True` and gets `None`, satisfying
Recommendation 4's "exactly one tab" requirement structurally, never by
convention alone (`tests/cortex_ui/test_auth.py::TestRevive::
test_second_probe_after_a_claim_gets_a_null_fragment` proves this
directly). A fresh `issue_bootstrap_token()` call (a new launch, or this
task's sibling row A5.5's on-demand reopen) always replaces `self.
_bootstrap` with a BRAND NEW `BootstrapTokenRecord` -- `claimed_for_
revival` starts `False` again for that new record, by the dataclass
field's own default, with no separate reset step needed.

LAUNCHER-SIDE FIX (design Sec6.3, `cortex_ui.launcher._wait_for_
revival_signal()`): the audit's root cause was that `_post_ready()`'s
suppression signal (`server.config.app.state.first_request_event`,
Starlette's own `FirstRequestSignalMiddleware`) fired on ANY HTTP request
reaching the app -- a mere GET probe from a parked tab was enough to
suppress opening the fresh tokenized tab, even though that probe proved
NOTHING about whether the tab would actually go on to recover. This task
adopts Megumi's first offered option (design Sec6.3: "AuthService.
exchange_bootstrap_token() should set an asyncio.Event-equivalent"),
deliberately NOT her alternative ("repoint the existing first_request_
event") -- see `AuthService.__init__`'s own `revival_event` comment and
`exchange_bootstrap_token()`'s own docstring addition below for the
mechanism, and `cortex_ui.launcher._wait_for_revival_signal()`'s own
docstring for the one-line lookup-path change this implies. DISCLOSED
SCOPE DECISION: `cortex_ui.service.app`'s `first_request_event`/
`FirstRequestSignalMiddleware` wiring is UNTOUCHED by this task (`app.py`
is not in this row's declared file scope) -- it continues to fire on
every request exactly as before, but the launcher no longer consults it
for this purpose; it is vestigial with respect to THIS mechanism only
(every OTHER thing that might one day read `app.state.first_request_
event` is unaffected). Flagged here, not silently left implicit, as a
candidate follow-up cleanup for a future row that IS scoped to touch
`app.py`. Every pre-existing `tests/cortex_ui/test_api_shell.py` assertion
about `app.state.first_request_event`/`FirstRequestSignalMiddleware`
remains entirely valid and is untouched by this task, since `app.py`'s
own behavior did not change.

AMENDMENT 5, TASK A5.6 (v9.13.0, sixth row of the Amendment 5 `auth.py`
serial chain, dependency A5.3, committed `b73a3763`): reachable sign-out,
routed to the pre-existing `_logout()`, plus the `_signed_out_markers`
POPULATION path A5.3 declared and deliberately left unwired (see A5.3's
own docstring section above, `_signed_out_markers` scope-discipline
paragraph), plus a genuinely NEW finding surfaced while designing this
task: `POST /api/v1/auth/logout` had NO CSRF check at all. Governing
design: Megumi's 2026-08-24 security design doc §7, `@approved`,
implemented verbatim. Control id: `SEC-CORTEXUI-9.13.0-067` (minted by
Megumi's 2026-08-25 Tier-3 review, state `remediation-required` pending
this file's own A5.6-R fix -- see that review's §3 finding and the
`_logout()` docstring above for the one-line remediation it mandated:
`_logout()` must also consume any pre-existing reauth tombstone for the
session id it signs out, not only set the signed-out marker).

`_logout()` IS OTHERWISE UNCHANGED (design §7's own opening clause):
still clears the CSRF token, invalidates the session, clears the cookie.
Two additions only:

1. **CSRF gate, ONLY when a session cookie is present.** Reads the
   candidate token from the same `_CSRF_HEADER_NAME` (`X-CSRF-Token`)
   header `_continue()` already reads, verifies it via
   `authz.verify_csrf_token(session_id, candidate)`, and raises
   `ErrorCode.CSRF_REJECTED` (an EXISTING taxonomy member, zero new
   codes) on failure -- structurally identical to `_continue()`'s own
   Gate 1 check. **Disclosed scoping decision, NOT literally
   `_continue()`'s full gate stack:** `_continue()`'s Gate 0
   (`validate_authenticated_session()`) REQUIRES a live, `stage ==
   "authenticated"` session before it even reaches the CSRF check --
   appropriate there, because "continue" has no meaning for a
   non-existent session. Sign-out is different: `_logout()` has ALWAYS
   been safely callable with NO session cookie at all (a harmless no-op,
   `test_logout_with_no_session_cookie_does_not_crash`, pre-dating this
   task and NOT disturbed by it) -- gating the CSRF check on
   `validate_authenticated_session()` would turn that pre-existing,
   tested, idempotent-discard behavior into a hard rejection, which
   design §7's own "otherwise unchanged" framing does not ask for and no
   mandated test requires. This task therefore gates the check on
   `session_id` being present (a cookie exists) rather than on the
   session being live/authenticated -- the CORE verification call
   (`authz.verify_csrf_token` + `CSRF_REJECTED` on failure) is identical
   to `_continue()`'s; only the precondition for reaching it differs, and
   only in the one place `_continue()`'s own precondition would have
   broken already-shipped, already-tested behavior. One accepted
   consequence, disclosed rather than silently decided: a PRE-AUTH
   session (stage `"pre_auth"`, sitting at the login/enroll screen) that
   presents its own cookie to `/auth/logout` will now also be rejected
   with `CSRF_REJECTED`, because a pre-auth session id has never had a
   CSRF token issued for it (`login()`/`_mint_authenticated_session()`
   are the only issuers, both post-authentication) -- there is no
   existing test of this specific combination either direction, and it
   is flagged here for Megumi's review rather than resolved unilaterally.
2. **`auth.mark_signed_out(session_id)`** (new `AuthService` method, see
   below), called ONLY on the path that survives the CSRF gate, BEFORE
   `authz.clear_csrf_token()` and BEFORE `auth.invalidate_session()` --
   design §7's own ordering: "before invalidating, `setdefault` a
   `_signed_out_markers[old_session_id]` entry." `setdefault`, never
   overwrite -- mirrors `get_session()`'s own tombstone-creation
   discipline (A5.3), so a second logout attempt on an already-dead
   cookie (impossible via HTTP today since the session would already be
   gone, but defensive regardless) cannot keep resetting the window.

**Rejected-path non-touching guarantee:** on `CSRF_REJECTED`, NOTHING
is touched -- no marker, no CSRF-token clear, no session invalidation,
no cookie clear. The session remains exactly as live as it was before
the call, matching `_continue()`'s own A5.2-R non-touching discipline
extended here to logout's own rejection path (mandated test 2, design
§7).

**Multi-tab consequence (the whole point, per design §7):** after a
real, CSRF-accepted sign-out, `GET /api/v1/auth/reauth-status` on the
now-dead cookie reports `{false, "signed_out"}` (A5.3's own check order,
priority 2) rather than the less-truthful `{false, "no_record"}` -- and,
per design §7's closing sentence, a deliberate sign-out grants NO
reauthentication path: `POST /auth/reauthenticate` against that same old
cookie still finds no LIVE tombstone (a signed-out marker is a distinct
dict from `_reauth_tombstones`, never populated by `mark_signed_out()`)
and returns `AUTHENTICATION_REQUIRED`, exactly as it already does for
any other no-tombstone cookie.

**Frontend consumer status (checked, NOT edited by this task):**
`frontend/cortex-ui/src/screens/auth/authTransport.ts`'s `logout()`
sends NO `X-CSRF-Token` today, and its own header comment (~lines 20-34)
explicitly documents "NO CSRF HEADER ON THESE ROUTES" for the whole
`AuthTransport` interface. `grep -rn ".logout(" frontend/cortex-ui/src`
(excluding `__tests__`) finds ZERO production callers -- no
component/hook invokes `transport.logout()` today (the only reachable
call is `authTransport.test.ts`'s own direct exercise of the transport
function, which asserts URL/method only, never header presence or
absence, so it is not disturbed by this backend-only change either).
This backend gate therefore ships with ZERO live breakage. It DOES mean
`authTransport.ts`'s `logout()` implementation and its own now-stale "no
routes need this" comment must be updated to attach a real CSRF token
BEFORE task A5.8 (`SessionMenu`, the first real UI consumer of
`logout()`) wires a button to it -- flagged to Mission Control as a
blocker for A5.8's own scope, not fixed here (`frontend/**` is
out of scope for this task).

AMENDMENT 5, TASK A5.5 (v9.13.0, fifth row of the Amendment 5 `auth.py`
serial chain, dependency A5.4, files `cortex_ui/launcher.py` + this
module per plan-review finding 7): D10 "on-demand reopen" -- `POST
/api/v1/auth/bootstrap/reopen`, CLI-only, mints a fresh bootstrap grant
even when one is already claimed-but-unused, closing the ONE disclosed
residual A5.4's own design left open (design Sec6.2's closing "Flagged
for the USER" item 2: if the ONE tab that claims a fragment closes
before completing the exchange, no other tab can recover until the
token's own TTL naturally expires). Governing design: Megumi's
2026-08-24 plan-review-and-reopen-design doc, TASK 2, `@approved`.
Registry id: `SEC-CORTEXUI-9.13.0-074` (minted by Megumi's A5.5 review,
2026-08-26, `.protocol-state/pending-appends/
2026-08-26-megumi-A5.5-review.md`, superseding the interim SEC-ID
placeholder this module cited during A5.5's own implementation, and
superseding the design's own candidate label `SEC-CORTEXUI-9.13.0-064`
[design §9] -- which had already drifted to an unrelated T7.2/T7.3 control
by review time; see the review's §5 for the full numbering-collision
account).

AUTHORITY BOUNDARY (design §1) -- CLI-ONLY, no session/CSRF gate at all:
authenticated via a NEW per-process, owner-only-permissioned secret file
(`cortex_ui.launcher._write_reopen_secret()`/`_REOPEN_SECRET_FILENAME`)
-- the SAME filesystem-is-the-trust-boundary precedent
`--show-stepup`'s secret-delivery channel already relies on (whoever can
read an owner-only file created under this OS account IS the same
principal who ran the original launcher; there is no stronger authority
check anywhere in this subsystem). `AuthService.reopen_secret` is set
EXCLUSIVELY via `set_reopen_secret()`, called ONLY from
`cortex_ui.launcher._post_ready()`'s best-effort `server.config.app.
state.auth` reach-through (the SAME pattern already used for
`issue_bootstrap_token()`) -- `None` on a raw `AuthService` with no
launcher wiring, and NEVER inherited across instances: a fresh instance
(the structural equivalent of a real restart) always starts with
`reopen_secret is None`, so a secret captured from one process is
unconditionally rejected against a later one (design §8 mandated test
6, `TestBootstrapReopen::
test_a_reopen_secret_from_one_process_is_rejected_against_a_fresh_authservice`).

`_REOPEN_SECRET_HEADER_NAME` (`X-Cortex-UI-Reopen-Secret`) -- a
header-borne SHARED SECRET, not a session/CSRF token: no session exists
for this route to have issued a CSRF token against (same reasoning as
`/auth/reauthenticate`/`/auth/rejoin`), and a header-borne bearer
credential is inherently CSRF-resistant in a way a cookie-based route is
not -- classic CSRF depends on an AMBIENT credential (a cookie) the
browser attaches automatically; a custom header requires the attacker's
page to already possess the secret value, which it cannot obtain
without already having read the owner-only local file, at which point
CSRF is not the operative threat (arbitrary local code execution is --
the SAME threat class this subsystem's KEYRING INVARIANT already treats
as out of scope, identical to "whoever can read `control.db`'s key file
already has an equivalent local trust level," design §1). The outermost
Host/Origin/Sec-Fetch-Site gate (`http_security.py`, ASGI-layer, runs on
EVERY request) still applies unconditionally -- design §8 mandated test
9 confirms inheritance directly (`TestBootstrapReopen::
test_reopen_rejects_a_request_with_a_mismatched_host_header`). Passing
that gate is the CALLER's job, not this route's own: the CLI transport
(`cortex_ui.launcher._reopen_request()`) now sends an honest `Origin:
http://<host>:<port>` header matching `build_security_policy()`'s own
`allowed_origin` -- a correction landed by `BUG-REOPENCSRF-9.13.0-001`
(A13-3, 2026-09-06); before that fix, this route's ONLY legitimate
caller failed this very gate on every single call.

GATE ORDER (`_reopen_bootstrap()` below): rate limit FIRST (design §4 --
mirrors `_reauthenticate()`'s own Gate-1-before-Gate-2 discipline: a
caller already locked out never burns a fresh comparison attempt), THEN
constant-time credential verification (`hmac.compare_digest`, never
`==` -- this is NOT a `process_instance_id`-style disclosed-value
comparison; the reopen secret is exactly as sensitive as the bootstrap
token itself). `auth.reopen_secret is None` is checked BEFORE the
compare -- the SAME "nothing to compare against" early-return discipline
`exchange_bootstrap_token()` already applies to its own `record is None`
branch. A missing/wrong secret -> `auth.record_reopen_failure()`, then
`ErrorCode.AUTHENTICATION_REQUIRED` (reused, matching
`_require_pre_auth_session()`'s own established reuse of that code for
"nothing recognizable to work with"). A locked-out caller ->
`ErrorCode.RATE_LIMITED` (reused). ZERO new `ErrorCode` members --
identical taxonomy-closure discipline as every other Amendment 5 row.

`AuthService.reopen_bootstrap_grant()` (design §2, the route's ENTIRE
success-path mutation): "invalidate any existing `BootstrapTokenRecord`
for this process -- regardless of its `claimed_for_revival` state --
then mint and register a new one, using the same `issue_bootstrap_
token()` path the launcher itself calls at start-up." A single,
non-interruptible (no `await` anywhere in this call chain) statement
sequence -- `issue_bootstrap_token()` REPLACES `self._bootstrap`
outright (its own docstring: "at most one bootstrap token is ever live
at a time") -- so there is NEVER a window where the OLD and NEW grants
are simultaneously valid. Calling reopen twice in immediate succession
invalidates the first call's own grant in favor of the second (design
§8 mandated test 3) -- "never weakens the single-use gate" holds by
construction, not by a separate check. Returns the RAW token (never a
URL/fragment, unlike `claim_pending_bootstrap_fragment()`) -- the CLI
caller already knows its own host/port (from `cortex_ui.launcher.
is_launcher_running()`) and builds the one-time URL itself
(`cortex_ui.launcher.bootstrap_url()`). No token is GENERATED by
`cortex_ui.launcher` for this path -- `auth.py` cannot import
`launcher.py` at all (module docstring's BOOTSTRAP TOKEN OWNERSHIP
SPLIT / the `launcher.py -> service.app -> auth.py` import chain) -- so
this method generates its own token via `secrets.token_urlsafe(32)`,
matching `generate_bootstrap_token()`'s EXACT entropy convention rather
than importing it.

RATE LIMIT (design §4): GLOBALLY scoped (`_reopen_attempts`/
`_reopen_lockout_until` are a plain list/float, never a dict keyed by
session id) -- unlike every OTHER rate limit in this module, there is no
session/old-session-id correlator for this CLI-only, pre-any-session
route. `REOPEN_RATE_LIMIT_*` mirrors `REAUTH_RATE_LIMIT_*` exactly (same
shape, operator-predictable) but is a wholly independent counter. The
secret's own 256-bit entropy is the dominant defense (brute force is
computationally infeasible regardless of rate limiting); rate limiting
here is hygiene/detection, not the primary control (design §4's own
framing).

ORTHOGONALITY (design §5, disclosed as a structural guarantee, not
merely asserted): reopen operates ENTIRELY within the same still-running
process -- it never touches `process_instance_id` (which exists
specifically to distinguish across a restart) and never touches
`_sessions` (design §8 mandated test 8,
`TestBootstrapReopen::test_successful_reopen_leaves_sessions_completely_unchanged`
proves this directly). Composes with the single-claim `POST /auth/
revive` (A5.4) without needing to touch that route's own logic at all --
the reopen-minted token is claimed and consumed through the EXACT SAME
`claimed_for_revival`/`exchange_bootstrap_token()` machinery, no
special-casing required.

LAUNCHER-SIDE HALF (design §1's CLI flow, `cortex_ui.launcher`'s own
module docstring/`_run_reopen_cli()` for the full mechanism): a NEW,
DELIBERATELY SEPARATE third transient file from the existing
running-state and secret-delivery files (`_REOPEN_SECRET_FILENAME`) --
persists for the ENTIRE PROCESS LIFETIME (unlike secret-delivery's
single-read-then-delete discipline), deleted on graceful shutdown and
unconditionally deleted-then-recreated at the start of every new launch
so a leftover file from a crashed prior process can never be mistaken
for a LATER process's authority. `python dzp.py cortex-ui --reopen`:
(1) `is_launcher_running()` -- refuses cleanly, NO network call, if
`None` (design §8 mandated test 7); (2) reads the reopen-secret file --
refuses cleanly, again NO network call, if absent; (3) `_reopen_
request()` reaches this route with the secret; (4) on success, the EXACT
SAME TTY-gated delivery discipline `_post_ready()` already uses for the
original bootstrap URL -- never a third channel. **One explicit MUST-NOT
(design §6):** `--reopen` is a separate, deliberately-invoked flag, NEVER
combined with or implied by `--auto` -- `session_start_autolaunch()` is
entirely untouched by this task.

**RESOLVED (Amendment 5 / task A5.5-R, USER ruling D31, 2026-08-26,
Option A):** step (3) above -- the actual network hop from the separate
`--reopen` CLI process to this route -- was DISCLOSED BLOCKED during A5.5's
own implementation (`cortex_ui.launcher._reopen_request()` was an
explicit, loud `NotImplementedError`-raising stub) because Design §1's
`urllib.request` (stdlib) call tripped `tests/cortex_ui/
test_local_only_network_gate.py`'s `LOCAL-1` gate (a USER-ruled,
fail-closed static gate predating this design by five days, 2026-08-19,
plan Sec11.9/Sec11.10), which then banned `urllib.request` anywhere under
`cortex_ui/` with exactly one allowlist entry (the already-reviewed SIEM
exporter). Megumi's A5.5 review (`.protocol-state/pending-appends/
2026-08-26-megumi-A5.5-review.md` §3.2, `SEC-CORTEXUI-9.13.0-074`)
recommended, and the USER granted, a SECOND, narrowly-scoped `LOCAL-1`
allowlist entry for `cortex_ui/launcher.py` -- conditioned on four
structural pins (allowlist stays at exactly two entries; this is the ONLY
`urllib.request` call site in the module; the target host is
STRUCTURALLY loopback-only, enforced at runtime not just documented; the
secret never travels in a URL), all landed and verified in
`tests/cortex_ui/test_reopen_transport.py`. `_reopen_request()` now makes
a real HTTP call; this route, `AuthService.reopen_bootstrap_grant()`, and
every other A5.5 mechanism were already complete and fully tested before
this fix, and remain unchanged by it. Full disclosure and remediation
record: `.protocol-state/pending-appends/
2026-08-26-yuuji-A5.5-R-remediation.md` (this task); original disclosure:
`.protocol-state/pending-appends/2026-08-26-yuuji-A5.5-implementation.md`.
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import secrets
import threading
import time
import zoneinfo
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex import paths as _paths
from cortex.control import owner_identity as _owner_identity
from cortex.control import profile as _profile_mod
from cortex.errors import (
    OwnerKeyringPepperUnavailableError,
    OwnerNotEnrolledError,
    OwnerVerifierCorruptError,
)
from cortex_ui.bootstrap_ttl import (
    DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS as _SHARED_DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS,
)
from cortex_ui.fail_soft_log import log_fail_soft_exception_type, log_static_warning
from cortex_ui.session_limits import DEFAULT_SESSION_LIMITS, SessionLimits
from cortex_ui.service._verify_lockout import (
    LockedOutError,
    SessionLockRegistry,
    password_exceeds_cap,
    read_capped_json_body,
    retry_on_pepper_unavailable,
    run_argon2_offloaded,
    run_status_read_offloaded,
    verify_with_lockout,
)
from cortex_ui.service.errors import CortexUIError, ErrorCode

if TYPE_CHECKING:  # pragma: no cover - typing only
    import sqlite3

    # Deliberately TYPE_CHECKING-only (task T2.2): `cortex_ui.service.authz`
    # already imports FROM this module (`AuthService`, `SessionRecord`,
    # `require_authenticated_session`) -- a real top-level import here would
    # close an auth -> authz -> auth cycle. Runtime access to the AuthzService
    # instance is via `request.app.state.authz` (duck-typed, no import
    # needed), matching this module's own `AuthService` runtime-access
    # pattern for `request.app.state.auth`.
    from cortex_ui.service.authz import AuthzService

__all__ = [
    "DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS",
    "SESSION_COOKIE_NAME",
    "session_cookie_name_for",
    "SESSION_INACTIVITY_TIMEOUT_SECONDS",
    "SESSION_ABSOLUTE_TIMEOUT_SECONDS",
    "SESSION_IDLE_WARNING_THRESHOLD_SECONDS",
    "SESSION_IDLE_FINAL_WARNING_SECONDS",
    "LOGIN_RATE_LIMIT_MAX_ATTEMPTS",
    "LOGIN_RATE_LIMIT_WINDOW_SECONDS",
    "LOGIN_RATE_LIMIT_LOCKOUT_SECONDS",
    "REAUTH_GRACE_WINDOW_SECONDS",
    "MAX_ENDED_SESSION_RECORDS",
    "REAUTH_MAX_FAILURES_PER_RECORD",
    "PRE_AUTH_SESSION_TIMEOUT_SECONDS",
    "SIGNED_OUT_MARKER_TTL_SECONDS",
    "REAUTH_RATE_LIMIT_MAX_ATTEMPTS",
    "REAUTH_RATE_LIMIT_WINDOW_SECONDS",
    "REAUTH_RATE_LIMIT_LOCKOUT_SECONDS",
    "REOPEN_RATE_LIMIT_MAX_ATTEMPTS",
    "REOPEN_RATE_LIMIT_WINDOW_SECONDS",
    "REOPEN_RATE_LIMIT_LOCKOUT_SECONDS",
    "BootstrapTokenRecord",
    "SessionRecord",
    "ReauthTombstoneRecord",
    "SignedOutMarkerRecord",
    "AuthService",
    "auth_routes",
    "require_authenticated_session",
    "validate_authenticated_session",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# ISS-BOOTSTRAPTTL-9.13.0-001: imported from the shared leaf module
# `cortex_ui.bootstrap_ttl` (see this module's BOOTSTRAP TTL SOURCE
# docstring section above) rather than duplicated as an independent literal.
# `tests/cortex_ui/test_auth.py::TestBootstrapTtlConstant` still asserts
# this equals `cortex_ui.launcher.BOOTSTRAP_TOKEN_TTL_SECONDS` -- now
# trivially true (both are the same shared constant) rather than a
# convention-only invariant a future edit could silently break.
DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS = _SHARED_DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS

SESSION_COOKIE_NAME = "dzp_cortex_session"

# The DEFAULT sign-in time limits (ISS-UISESSIONTIMES-9.13.1-P2-001). A
# running service uses `AuthService.limits`, which `create_app()` resolves from
# the `cortex_ui.session_*` settings -- see `cortex_ui/session_limits.py`.
# Idle (sliding window): "Sessions expire after inactivity" (governing Sec6.1).
SESSION_INACTIVITY_TIMEOUT_SECONDS = DEFAULT_SESSION_LIMITS.idle_timeout_seconds

# Absolute session lifetime regardless of activity.
SESSION_ABSOLUTE_TIMEOUT_SECONDS = DEFAULT_SESSION_LIMITS.max_lifetime_seconds

# The `/auth/status` warning-window and final-announcement thresholds
# (SEC-CORTEXUI-9.13.0-051), see `AuthService.session_status_fields()`.
SESSION_IDLE_WARNING_THRESHOLD_SECONDS = DEFAULT_SESSION_LIMITS.warning_seconds
SESSION_IDLE_FINAL_WARNING_SECONDS = DEFAULT_SESSION_LIMITS.final_warning_seconds

# Rate limiting on /auth/login -- see module docstring's RATE LIMITING
# section for why "field-level" leakage does not apply to a single-owner,
# single-credential-field system, and what uniformity this module still
# guarantees.
LOGIN_RATE_LIMIT_MAX_ATTEMPTS = 5
LOGIN_RATE_LIMIT_WINDOW_SECONDS = 60.0
LOGIN_RATE_LIMIT_LOCKOUT_SECONDS = 30.0

# Amendment 5 / task A5.3 (`SEC-CORTEXUI-9.13.0-063`): after a session
# expires, how long the same page accepts the password to sign back in (default
# 12 h, ISS-UISESSIONTIMES-9.13.1-P2-001, replacing decision D9's 15 minutes).
# Counted from the moment of expiry. A signed-out marker only labels
# `reauth-status` as "signed_out"; it stays at 15 minutes, because sign-out
# deletes the session outright and nothing becomes recoverable when it lapses.
# Rate-limit constants mirror `LOGIN_RATE_LIMIT_*` but are a wholly
# INDEPENDENT counter -- see `AuthService._reauth_attempts` below.
REAUTH_GRACE_WINDOW_SECONDS = DEFAULT_SESSION_LIMITS.reauth_window_seconds
SIGNED_OUT_MARKER_TTL_SECONDS = 900.0
# Most ended-session records (and, separately, signed-out markers) kept at once.
MAX_ENDED_SESSION_RECORDS = 64
# Sign-in pages waiting for a password. Above this the least recently used is
# dropped; signed-in sessions are never dropped to make room.
MAX_PRE_AUTH_SESSIONS = 64
# Signed-in sessions held at once. A sign-in above this is refused, never made
# room for: dropping one would sign a working page out.
MAX_AUTHENTICATED_SESSIONS = 64
REAUTH_RATE_LIMIT_MAX_ATTEMPTS = 5
# Lifetime cap on failed sign-back-ins against ONE ended-session record. The
# per-30 s lockout alone allows thousands of guesses over a 12 h window.
REAUTH_MAX_FAILURES_PER_RECORD = 20

# Idle limit of a pre-auth (sign-in page) session, not configurable: it can be
# used to guess at `/auth/login` or, on first run, to set the owner password.
# A shorter configured idle limit or longest session applies too.
PRE_AUTH_SESSION_TIMEOUT_SECONDS = 1800.0
REAUTH_RATE_LIMIT_WINDOW_SECONDS = 60.0
REAUTH_RATE_LIMIT_LOCKOUT_SECONDS = 30.0

# Amendment 5 / task A5.5 (Megumi's 2026-08-24 plan-review-and-reopen-design
# doc, TASK 2 §4, `SEC-CORTEXUI-9.13.0-074` -- USER decision D10, "on-demand
# reopen"): the `POST /auth/bootstrap/reopen` route's own rate limit.
# Mirrors `REAUTH_RATE_LIMIT_*` exactly (same shape, operator-predictable)
# but is a GLOBALLY-scoped, wholly INDEPENDENT counter -- unlike every other
# rate limit in this module, there is no session/old-session-id correlator
# to key on for a CLI-only, pre-any-session route (see
# `AuthService._reopen_attempts`/`_reopen_lockout_until` below). Design §4:
# "the secret's own 256-bit entropy is the dominant defense... rate
# limiting here is hygiene and detection, not the primary control."
REOPEN_RATE_LIMIT_MAX_ATTEMPTS = 5
REOPEN_RATE_LIMIT_WINDOW_SECONDS = 60.0
REOPEN_RATE_LIMIT_LOCKOUT_SECONDS = 30.0


# ---------------------------------------------------------------------------
# Typed records
# ---------------------------------------------------------------------------


@dataclass
class BootstrapTokenRecord:
    """A single registered bootstrap token. `consumed=True` after its first
    successful exchange -- checked BEFORE the constant-time comparison so a
    reused token is refused even against its own remembered value.

    `claimed_for_revival` (Amendment 5 / task A5.4, design Sec6.2): `False`
    until `AuthService.claim_pending_bootstrap_fragment()` first hands this
    record's fragment out to a `POST /auth/rejoin` caller -- single-claim,
    independent of (and never itself sufficient for) `consumed`, which
    still only ever flips inside `exchange_bootstrap_token()`. A fresh
    `issue_bootstrap_token()` call always builds a brand-new record, so
    this field is never manually reset -- the dataclass default handles
    it."""

    token: str
    expires_at: float
    consumed: bool = False
    claimed_for_revival: bool = False


@dataclass
class SessionRecord:
    """One session (pre-auth OR authenticated). `gate` is meaningful only
    while `stage == "pre_auth"` -- governing Sec6.1's "grants only access to
    the login screen" (or, on first run, the enrollment screen)."""

    session_id: str
    stage: str  # "pre_auth" | "authenticated"
    gate: "str | None"  # "enroll" | "login" while pre_auth; None once authenticated
    created_at: float
    last_activity_at: float


@dataclass
class ReauthTombstoneRecord:
    """Amendment 5 / task A5.3 (Megumi's 2026-08-24 security design doc
    §5.2): one bounded reauthentication grace window, created by
    `AuthService.get_session()`'s eviction path (never anywhere else) the
    moment a previously-authenticated session is first observed expired.
    `reason` records WHICH deadline fired -- checked in the same order
    `AuthService._is_expired()` itself checks (inactivity first) -- purely
    for `GET /auth/reauth-status`'s response/copy purposes; the
    reauthentication mechanism itself (§5.3) does not otherwise
    distinguish the two cases (design §5.1's ruling: one mechanism serves
    both)."""

    reason: str  # "idle_timeout" | "absolute_timeout"
    tombstone_expires_at: float
    failed_attempts: int = 0  # at REAUTH_MAX_FAILURES_PER_RECORD the record reads as absent


@dataclass
class SignedOutMarkerRecord:
    """Amendment 5 / task A5.3 (declared here) / A5.6 (populated there --
    see this module's own AMENDMENT 5, TASK A5.3 docstring section's
    `_signed_out_markers` scope-discipline paragraph): distinguishes a
    DELIBERATE sign-out from a generic/expired/never-existed session for
    `GET /auth/reauth-status`'s `"signed_out"` reason -- a deliberate
    sign-out must never grant a reauthentication path (design §7's own
    closing sentence)."""

    marker_expires_at: float


# ---------------------------------------------------------------------------
# AuthService
# ---------------------------------------------------------------------------


# ISS-ARGONSYNCREST-9.13.0-001 (AMD10-100): the single key every owner
# credential write serializes on -- see `AuthService._owner_credential_write_locks`.
_OWNER_CREDENTIAL_WRITE_KEY = "owner-credential-write"

# AMD10-120: what `AuthService.exchange_bootstrap_token(..., resolve_gate=False)`
# returns once the token is validated and consumed but the enrollment gate has
# not been read yet. Never a valid gate value and never leaves this module's
# two exchange entry points.
_GATE_PENDING = "pending"

# The only values `create_pre_auth_session()` accepts as a gate (AMD10-120 round 1, N1).
_REAL_GATES = frozenset({"enroll", "login"})


class RetiredPageError(Exception):
    """The page behind a password check has gone, and its lockout counters with it."""


class AuthService:
    """In-process authentication state for one running cortex-ui service
    instance. Constructed once per app by
    `cortex_ui.service.app.create_app()` and stored at `app.state.auth`.
    Never persisted to disk -- see module docstring's SESSION STORE section
    for why this makes restart-invalidation structural rather than a
    mechanism this class must separately implement.
    """

    def __init__(
        self,
        conn_factory: "Callable[[], sqlite3.Connection]",
        *,
        clock: "Callable[[], float]" = time.monotonic,
        project_name: str = "",
        limits: SessionLimits = DEFAULT_SESSION_LIMITS,
        revival_scope: str = "",
    ) -> None:
        """`conn_factory` is called ONCE PER CREDENTIAL OPERATION (never
        cached) and the returned connection is closed by this class after
        use -- the same lazy-per-call-connection convention already
        established by `cortex_ui.launcher`'s macOS-migration audit emitter
        (see that module's docstring) and directly compatible with
        `cortex.control.store.connect()`, which is cheap to call repeatedly
        against the same on-disk `control.db` file. `clock` is injectable
        (defaults to `time.monotonic`, matching this module's use of
        monotonic time throughout -- never wall-clock subtraction, per
        governing Sec7.5's time-authority discipline extended here to
        session bookkeeping) so tests can fast-forward without sleeping.
        """
        self._conn_factory = conn_factory
        self._clock = clock
        self._project_name = project_name
        self.limits = limits
        # Told the id of a session with nothing left here, so that state held
        # elsewhere (the CSRF token) goes with it. `create_app()` wires it.
        self.on_session_retired: "Callable[[str], None] | None" = None
        # Amendment 5 / task A5.1 (Megumi §6.1): generated ONCE per process,
        # never persisted -- lets an authenticated tab know which process
        # generation it was last talking to (exposed via `/auth/status`'s
        # extended shape, `session_status_fields()` below). A fresh
        # `AuthService` instance (the structural equivalent of a service
        # restart -- see module docstring's SESSION STORE section) always
        # gets a fresh, distinct id.
        self.process_instance_id = secrets.token_urlsafe(16)
        # Amendment 5 / task A5.4 (Megumi's 2026-08-24 security design doc
        # Sec6.3, closing Toji finding `DESIGN-001`): fires EXCLUSIVELY from
        # `exchange_bootstrap_token()`'s own success path below -- never
        # from generic request routing -- the "successful bootstrap-token
        # consumption, not mere request arrival" signal design Sec6.3
        # mandates. `cortex_ui.launcher._wait_for_revival_signal()` reads
        # this via `server.config.app.state.auth.revival_event`. Created
        # once per process, same "never persisted, fresh per AuthService
        # instance" discipline as `process_instance_id` immediately above --
        # constructing `asyncio.Event()` here (outside any running event
        # loop, same as `cortex_ui.service.app.create_app()`'s own
        # `first_request_event = asyncio.Event()`) is safe: `asyncio.Event`
        # only binds to a running loop lazily, inside `wait()`/`set()`, not
        # at construction time.
        self.revival_event: "asyncio.Event" = asyncio.Event()
        self._bootstrap: "BootstrapTokenRecord | None" = None
        self._sessions: "dict[str, SessionRecord]" = {}
        # SEC-CORTEXUI-9.13.0-009 (UI-19 partial remediation, see module
        # docstring's LOCKOUT SCOPING section): keyed by pre-auth
        # `session_id`, never a single shared list/deadline -- each
        # session's login-failure history and lockout deadline are
        # independent of every other session's.
        self._login_attempts: "dict[str, list[float]]" = {}
        self._login_lockout_until: "dict[str, float]" = {}
        # SEC-ARGONOFFLOAD-9.13.0-P2-001 (AMD10-94 round 1): serializes
        # `is_login_locked_out` -> `verify_owner_password` ->
        # `record_login_success/failure` into one atomic sequence per
        # session_id -- see `cortex_ui.service._verify_lockout` module
        # docstring's P2 section. A fresh, empty registry per `AuthService`
        # instance, matching every other per-session dict on this class
        # (SESSION STORE docstring section): nothing here survives a
        # restart/new-instance either.
        self._login_verify_locks = SessionLockRegistry()
        self._places_held = 0  # see hold_a_session_place()
        self._revival_scope = revival_scope  # the repository: projects can share one store, and so one owner
        self._revival_proof: "tuple[int, str] | None" = None  # see revival_proof()
        self._credential_generation = 0  # raised by every password change made here
        # SEC-ARGONOFFLOAD-9.13.0-P3-006 (AMD10-100): the six per-session
        # counter dicts below (`_login_*`, `_reauth_*`) are mutated from
        # WORKER THREADS (the `on_success`/`on_failure` bookkeeping runs
        # inside the offloaded call -- see `_verify_lockout`) and read on the
        # event-loop thread. Their safety used to rest on the CPython GIL,
        # which is an implementation detail, not a language guarantee
        # (free-threaded CPython 3.13+). Every `is_login_locked_out` /
        # `record_login_*` / `is_reauth_locked_out` / `record_reauth_*`
        # method now runs under this lock. A plain `threading.Lock` (never
        # re-entered: no counter method calls another locked one), held only
        # across a few dict operations and a clock read.
        self._counters_lock = threading.Lock()
        # ISS-ARGONSYNCREST-9.13.0-001 (AMD10-100): serializes every OWNER
        # CREDENTIAL WRITE (first-run `enroll` here, password change in
        # `api/profile.py`) behind ONE key. Before the offload the event loop
        # serialized these for free (a synchronous handler cannot interleave
        # with another); off the loop two writers could both pass
        # `is_enrolled()` / both verify the old password and the last write
        # would silently win. Held BEFORE any per-session verify lock, never
        # inside one, so the two lock families cannot deadlock.
        self._owner_credential_write_locks = SessionLockRegistry()
        # Amendment 5 / task A5.3: bounded reauthentication tombstones,
        # signed-out markers, and their own independent rate-limit counters
        # (see module docstring's AMENDMENT 5, TASK A5.3 section). All
        # keyed by the OLD (now-dead) session id -- the correlator a caller
        # still presents after their session has expired or been signed
        # out. None of these dicts is ever persisted, matching every other
        # per-session table in this class (see SESSION STORE docstring
        # section) -- a service restart wipes reauth eligibility for free,
        # by construction, not by a separate check.
        self._reauth_tombstones: "dict[str, ReauthTombstoneRecord]" = {}
        self._signed_out_markers: "dict[str, SignedOutMarkerRecord]" = {}
        self._reauth_attempts: "dict[str, list[float]]" = {}
        self._reauth_lockout_until: "dict[str, float]" = {}
        # SEC-ARGONOFFLOAD-9.13.0-P2-001 (AMD10-94 round 1): the SAME
        # serialization as `_login_verify_locks` above, applied to
        # `_reauthenticate()`'s own independent `is_reauth_locked_out` /
        # `record_reauth_success/failure` counters. A SEPARATE registry
        # (never shared with `_login_verify_locks`) because it is keyed by
        # the OLD, already-expired session id, a distinct id space from the
        # pre-auth session ids `_login_verify_locks` keys on -- sharing one
        # registry would only ever add pointless contention, never fix or
        # break correctness, but keeping them separate matches this class's
        # own existing "independent counter" discipline for these two dict
        # pairs (see the comment at the top of the reauth section below).
        self._reauth_verify_locks = SessionLockRegistry()
        # Amendment 5 / task A5.5 (Megumi's TASK 2 design §1, USER decision
        # D10): a NEW per-process secret, set by `cortex_ui.launcher.
        # _post_ready()` via `set_reopen_secret()` (the same best-effort
        # `server.config.app.state.auth` reach-through already used for the
        # bootstrap token) -- `None` until then, and (like
        # `process_instance_id`/`revival_event` above) NEVER persisted by
        # THIS class and NEVER inherited across instances: a fresh
        # `AuthService` (the structural equivalent of a real restart) always
        # starts with `reopen_secret is None`, so a secret captured from one
        # process is unconditionally rejected against a later one (design
        # §8 mandated test 6). `_reopen_attempts`/`_reopen_lockout_until`
        # are GLOBAL (a plain list/float, not a dict keyed by session id) --
        # unlike `_reauth_*`, there is no session correlator for this
        # CLI-only, pre-any-session route.
        self.reopen_secret: "str | None" = None
        self._reopen_attempts: "list[float]" = []
        self._reopen_lockout_until: "float | None" = None

    def _conn(self) -> "sqlite3.Connection":
        return self._conn_factory()

    # -- bootstrap token --------------------------------------------------

    def issue_bootstrap_token(
        self, token: str, *, ttl_seconds: float = DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS
    ) -> None:
        """Registers a token GENERATED ELSEWHERE (governing Sec6.1's "every
        launch creates" is `cortex_ui.launcher.generate_bootstrap_token()`'s
        job -- see module docstring's BOOTSTRAP TOKEN OWNERSHIP SPLIT).
        Replaces any previously registered token outright: at most one
        bootstrap token is ever live at a time, matching "a ... single-use
        ... token" (singular, per launch -- not accumulating across
        launches sharing one long-lived process, though in practice this
        process model is one launch per process lifetime)."""
        self._bootstrap = BootstrapTokenRecord(
            token=token, expires_at=self._clock() + ttl_seconds, consumed=False
        )

    def exchange_bootstrap_token(self, candidate: str, *, resolve_gate: bool = True) -> "str | None":
        """Governing Sec6.1's exchange: single-use, constant-time compared,
        expiry-checked. Returns the enrollment `gate` (``"enroll"`` |
        ``"login"``) on success, `None` on ANY failure (no token
        registered/registered-in-a-different-process-lifetime, expired,
        already consumed, or mismatched) -- callers must not be able to
        distinguish these failure modes from the return value alone; the
        route layer maps every `None` to the same
        `ErrorCode.AUTHENTICATION_FAILED`.

        AMD10-120 (`ISS-AUTHBOOTSTRAPLOOP-9.13.0-001`): `resolve_gate=False`
        runs ONLY the validate-and-consume half (every check above, in the
        same order, including the constant-time compare and the
        consumed-flag write) and returns `_GATE_PENDING` on success instead
        of reading `control.db`. It exists for
        `exchange_bootstrap_token_offloaded()`, whose caller runs on the
        event loop: the validate-and-consume half is cheap, pure memory and
        MUST stay on the loop (it is what makes the token single-use -- no
        `await` sits between the compare and the consumed-flag write), while
        the gate read (the full `store.connect()` plus `is_enrolled`) is the
        part that must not. With `resolve_gate=False` this method does NOT
        set `revival_event`; the offloaded wrapper does, after the gate read
        succeeded, so the "set only on a fully successful exchange" rule
        below holds identically for both entry points. The default
        (`True`) is the original synchronous behaviour, unchanged.

        AMENDMENT 5 / TASK A5.4 ADDITION (design Sec6.3, closing Toji
        finding `DESIGN-001`): the ONE and ONLY place `self.revival_event`
        is ever set -- on this method's SUCCESS path only, never on any
        failure branch above. This is the "successful bootstrap-token
        consumption, not mere request arrival" signal
        `cortex_ui.launcher._wait_for_revival_signal()` now waits on (via
        `server.config.app.state.auth.revival_event`), replacing the prior
        "ANY HTTP request reaching the app" heuristic that let a mere probe
        suppress the launcher's own fresh-tab fallback. Idempotent
        (`asyncio.Event.set()` on an already-set event is a harmless
        no-op) -- a genuine real recovery need only ever prove itself
        once per process lifetime for `_wait_for_revival_signal()`'s
        purposes."""
        record = self._bootstrap
        if record is None:
            return None
        if record.consumed:
            # Checked BEFORE the constant-time comparison: a token that has
            # already been consumed must never validate again, even against
            # its own remembered value (single-use, governing Sec6.1).
            return None
        if self._clock() >= record.expires_at:
            return None
        # Constant-time comparison (governing Sec19.2's security test list;
        # `hmac.compare_digest`, never `==`).
        if not hmac.compare_digest(
            candidate.encode("utf-8", errors="surrogateescape"),
            record.token.encode("utf-8", errors="surrogateescape"),
        ):
            return None
        record.consumed = True
        if not resolve_gate:
            return _GATE_PENDING
        gate = self._read_enrollment_gate()
        # Amendment 5 / task A5.4: real recovery HAPPENED, not merely
        # attempted -- see this method's own docstring addition above.
        self.revival_event.set()
        return gate

    def _read_enrollment_gate(self) -> str:
        """The blocking half of the bootstrap exchange (AMD10-120): one fresh
        `control.db` connection (`_conn()` -- the lazy imports, data-dir and
        ledger reads, DACL check and schema init of `store.connect()`) and the
        `is_enrolled` read. Opens and closes its OWN connection, so it is safe
        on a worker thread; touches no per-instance mutable state."""
        conn = self._conn()
        try:
            return "login" if _owner_identity.is_enrolled(conn) else "enroll"
        finally:
            conn.close()

    async def exchange_bootstrap_token_offloaded(self, candidate: str) -> "str | None":
        """`exchange_bootstrap_token()` with its `control.db` read OFF the event
        loop (AMD10-120, `ISS-AUTHBOOTSTRAPLOOP-9.13.0-001`: the bootstrap
        request was the first caller of `_conn()` in the process and froze the
        loop 0.1-0.3 s in the M7 ready window).

        Ordering is the security property and is preserved: (1) validate and
        consume the token synchronously, on the loop, with no `await` between
        the compare and the consumed-flag write (so two concurrent exchanges of
        one token still yield exactly one success); (2) only then `await` the
        gate read on the dedicated pool (`run_argon2_offloaded`, the AMD10-94 /
        AMD10-100 shield-and-rejoin primitive, not a second mechanism); (3) set
        `revival_event` on the loop after the gate was read. Failure modes are
        the same uniform `None` as the synchronous method; an exception from the
        gate read propagates unchanged (the token stays consumed, as before).

        DISCLOSED RESIDUAL: if the caller is cancelled (client disconnect)
        between (1) and (3), the token is spent, the gate read still completes
        in the pool, but `revival_event` is not set. Before this change the
        whole exchange was one synchronous call and could not be cancelled
        mid-way. The cost is a spent token and a launcher that opens its
        fallback tab (the recovery paths for a spent token are unchanged:
        `--reopen`)."""
        if self.exchange_bootstrap_token(candidate, resolve_gate=False) is None:
            return None
        gate = await run_argon2_offloaded(self._read_enrollment_gate)
        self.revival_event.set()
        return gate

    # -- Amendment 5 / task A5.4: single-claim revival fragment delivery --
    # (Megumi's 2026-08-24 security design doc Sec6.2, closing Toji finding
    # `DESIGN-001`.)

    def claim_pending_bootstrap_fragment(self) -> "str | None":
        """Single-claim delivery of the currently-pending, UNCONSUMED
        bootstrap token's URL FRAGMENT to the ONE caller (a `POST
        /auth/rejoin` different-process branch) that asks first. This does
        NOT exchange/consume the token itself -- `exchange_bootstrap_
        token()` remains the sole validating/consuming operation,
        unaffected by this method -- it only marks the record `claimed_
        for_revival` so a SECOND caller (a second parked tab probing
        moments later) gets `None` instead of the same fragment
        (Recommendation 4's "exactly one tab" requirement, satisfied
        structurally rather than by convention).

        `AuthService` does not know the launcher's own host/port (only
        `cortex_ui.launcher` does -- see module docstring's BOOTSTRAP TOKEN
        OWNERSHIP SPLIT), so this returns only the URL FRAGMENT portion
        (`#token=<token>`, matching `cortex_ui.launcher.bootstrap_url()`'s
        own fragment convention exactly) -- a same-origin caller already
        knows its own origin and needs nothing else to reconstruct the
        full one-time URL.

        Returns `None` -- TIMING- AND SHAPE-INDISTINGUISHABLY, per design
        Sec6.2's confidentiality requirement, mirroring the SAME
        discipline `exchange_bootstrap_token()` already applies to its own
        `None` return -- whenever there is nothing eligible to hand out:
        no bootstrap token registered at all, it has already been fully
        consumed (a real session already exists from it), it has expired,
        or a PRIOR call to this same method already claimed it for another
        caller. Every branch below is a plain, O(1) dict/attribute read
        with no I/O and no branch-dependent delay -- there is no
        observable difference between any of the four `None` reasons, the
        same property `exchange_bootstrap_token()`'s own four failure
        branches already have."""
        record = self._bootstrap
        if record is None:
            return None
        if record.consumed:
            return None
        if record.claimed_for_revival:
            return None
        if self._clock() >= record.expires_at:
            return None
        record.claimed_for_revival = True
        return f"#token={record.token}"

    # -- sessions -----------------------------------------------------

    @staticmethod
    def _new_session_id() -> str:
        return secrets.token_urlsafe(32)

    def create_pre_auth_session(self, gate: str) -> SessionRecord:
        # AMD10-120 round 1 (Megumi N1): `exchange_bootstrap_token(resolve_gate=False)`
        # returns the plain string `_GATE_PENDING` for a consumed token whose gate has
        # not been read yet. This is the single place a gate becomes session state, so
        # anything that is not a real gate (the sentinel above all) is refused here.
        if gate not in _REAL_GATES:
            raise ValueError("create_pre_auth_session requires a resolved gate (enroll or login)")
        now = self._clock()
        record = SessionRecord(
            session_id=self._new_session_id(),
            stage="pre_auth",
            gate=gate,
            created_at=now,
            last_activity_at=now,
        )
        self._sessions[record.session_id] = record
        self._sweep(now=now)
        self._cap_pre_auth(keep=record.session_id)
        return record

    def _sweep(self, *, now: float) -> None:
        """Ends every expired session. Run on issuance, because an abandoned
        page is never looked up again."""
        for session_id, record in list(self._sessions.items()):
            if self._is_expired(record, now=now):
                self._end_expired(session_id, record, now=now)
        self._prune_ended_session_records(now=now)

    def has_room_for_a_session(self) -> bool:
        self._sweep(now=self._clock())
        live = sum(1 for record in self._sessions.values() if record.stage == "authenticated")
        return live + self._places_held < MAX_AUTHENTICATED_SESSIONS

    @contextlib.contextmanager
    def hold_a_session_place(self):
        """Keeps one place free across an await. Sign in straight after the block, with no await between."""
        self._places_held += 1
        try:
            yield
        finally:
            self._places_held -= 1

    def _cap_pre_auth(self, *, keep: str) -> None:
        waiting = sorted(
            (r for r in self._sessions.values() if r.stage == "pre_auth" and r.session_id != keep),
            key=lambda r: r.last_activity_at,
        )
        for record in waiting[: max(0, len(waiting) + 1 - MAX_PRE_AUTH_SESSIONS)]:
            self.invalidate_session(record.session_id)

    def _retire(self, session_id: str) -> None:
        """Drops what else is held for an id that has neither a session nor a
        return window."""
        with self._counters_lock:
            if session_id in self._sessions or session_id in self._reauth_tombstones:
                return
            self._login_attempts.pop(session_id, None)
            self._login_lockout_until.pop(session_id, None)
            self._reauth_attempts.pop(session_id, None)
            self._reauth_lockout_until.pop(session_id, None)
        if self.on_session_retired is not None:
            self.on_session_retired(session_id)

    def _expires_at(self, record: SessionRecord) -> float:
        """The instant `record` stops being live: idle or longest-session, whichever is first."""
        return min(
            record.last_activity_at + self._idle_limit(record),
            record.created_at + self.limits.max_lifetime_seconds,
        )

    def _idle_limit(self, record: SessionRecord) -> float:
        if record.stage == "pre_auth":
            return min(
                PRE_AUTH_SESSION_TIMEOUT_SECONDS,
                self.limits.idle_timeout_seconds,
                self.limits.max_lifetime_seconds,
            )
        return self.limits.idle_timeout_seconds

    def _is_expired(self, record: SessionRecord, *, now: float) -> bool:
        if now - record.last_activity_at > self._idle_limit(record):
            return True
        if now - record.created_at > self.limits.max_lifetime_seconds:
            return True
        return False

    def get_session(self, session_id: "str | None") -> "SessionRecord | None":
        """Returns the live session for `session_id`, or `None` if absent,
        expired (inactivity OR absolute), or `session_id` is falsy. An
        expired session is evicted from the store on the way out -- never
        left behind as stale state that could later be confused for a live
        one.

        AMENDMENT 5 / TASK A5.3 EXTENSION (Megumi's 2026-08-24 security
        design doc §5.2): when the record being evicted was
        `stage == "authenticated"` (a pre-auth session is NEVER
        tombstoned -- it never reached a state worth reauthenticating
        back into), a `ReauthTombstoneRecord` is `setdefault` into
        `_reauth_tombstones` BEFORE the session record is deleted,
        recording which deadline fired. `reason` is checked in the EXACT
        SAME order `_is_expired()` above checks its own two conditions
        (inactivity first) -- if both have technically elapsed, the
        tombstone's `reason` is `"idle_timeout"`, matching `_is_expired`'s
        own short-circuit order. `setdefault`, never overwrite: this
        method can only ever reach this branch once per session id (the
        record is deleted immediately after), so the guard is defensive
        -- see `tests/cortex_ui/test_auth.py::TestReauthentication::
        test_tombstone_setdefault_never_overwrites_an_existing_grace_
        window` for a direct, white-box proof of the discipline itself."""
        if not session_id:
            return None
        record = self._sessions.get(session_id)
        if record is None:
            return None
        now = self._clock()
        if self._is_expired(record, now=now):
            self._end_expired(session_id, record, now=now)
            return None
        return record

    def _end_expired(self, session_id: str, record: SessionRecord, *, now: float) -> None:
        """Removes an expired session, leaving a signed-in one its return window."""
        if record.stage == "authenticated":
            reason = (
                "idle_timeout"
                if now - record.last_activity_at > self.limits.idle_timeout_seconds
                else "absolute_timeout"
            )
            self._reauth_tombstones.setdefault(
                session_id,
                ReauthTombstoneRecord(
                    reason=reason,
                    # Counted from expiry, not from when it is first noticed:
                    # otherwise a stale cookie presented days later would
                    # open a fresh window.
                    tombstone_expires_at=self._expires_at(record) + self.limits.reauth_window_seconds,
                ),
            )
        self._sessions.pop(session_id, None)
        self._prune_ended_session_records(now=now)
        self._retire(session_id)

    def touch(self, session_id: str) -> None:
        record = self._sessions.get(session_id)
        if record is not None:
            record.last_activity_at = self._clock()

    def promote_to_authenticated(self, pre_auth_session_id: str) -> "SessionRecord | None":
        """Governing Sec6.1: "The service rotates the session identifier
        after authentication." The pre-auth session id is DELETED (never
        merely relabeled) and a BRAND NEW id issued with no derivable
        relationship to the old one -- this is what makes session fixation
        structurally impossible: an attacker who fixed a victim's PRE-auth
        session id gains nothing once authentication succeeds, because that
        id ceases to exist at that instant and the fresh
        `secrets.token_urlsafe(32)` id replacing it was never observable to
        the attacker. Returns `None` if `pre_auth_session_id` is not a
        currently-live session (already expired/invalidated/unknown) --
        callers must treat this as "cannot promote," never crash."""
        if self.get_session(pre_auth_session_id) is None:
            return None
        self._sessions.pop(pre_auth_session_id, None)
        self._retire(pre_auth_session_id)
        now = self._clock()
        new_record = SessionRecord(
            session_id=self._new_session_id(),
            stage="authenticated",
            gate=None,
            created_at=now,
            last_activity_at=now,
        )
        self._sessions[new_record.session_id] = new_record
        return new_record

    def invalidate_session(self, session_id: "str | None") -> None:
        if session_id:
            self._sessions.pop(session_id, None)
            self._retire(session_id)

    def end_sessions_for_password_change(self, changed_by: str) -> "SessionRecord | None":
        """After a password change: ends every session, waiting page and return window, including the session that
        made it, because a copy of its cookie would otherwise keep working. Returns that session's record if it
        was still live, for `replace_after_password_change()`. A sign-in that was still checking the old
        password finds its page gone and is refused. Event loop only."""
        self._credential_generation += 1
        writer = self.get_session(changed_by)
        for session_id in list(self._sessions):
            self._sessions.pop(session_id, None)
            self._reauth_tombstones.pop(session_id, None)
            self._retire(session_id)
        for session_id in list(self._reauth_tombstones):
            self.consume_reauth_tombstone(session_id)
        return writer

    def replace_after_password_change(self, ended: SessionRecord) -> "SessionRecord | None":
        """A new session for the request that proved the password. Its longest-session deadline is still the one
        of the session it replaces. None if that has passed. Send the cookie with no await after this."""
        now = self._clock()
        if self._is_expired(ended, now=now):
            return None
        record = SessionRecord(
            session_id=self._new_session_id(),
            stage="authenticated",
            gate=None,
            created_at=ended.created_at,
            last_activity_at=now,
        )
        self._sessions[record.session_id] = record
        return record

    def invalidate_all_sessions(self) -> None:
        """Governing Sec6.1: "Sessions expire ... at service shutdown."
        Wired to Starlette's `on_shutdown` event by
        `cortex_ui.service.app.create_app()`; also happens for free on a
        real OS process restart since `_sessions` is never persisted (see
        module docstring)."""
        ended = list(self._sessions)
        self._sessions.clear()
        for session_id in ended:
            self._retire(session_id)

    # -- rate limiting (login only) --------------------------------------
    #
    # SEC-CORTEXUI-9.13.0-009 (see module docstring's LOCKOUT SCOPING
    # section): every method below takes `session_id` and operates ONLY on
    # that session's own attempt history / lockout deadline. There is no
    # method left that reads or writes a single, caller-independent counter.

    def _prune_login_attempts(self, session_id: str, *, now: float) -> None:
        attempts = self._login_attempts.get(session_id, [])
        cutoff = now - LOGIN_RATE_LIMIT_WINDOW_SECONDS
        pruned = [t for t in attempts if t > cutoff]
        if pruned:
            self._login_attempts[session_id] = pruned
        else:
            self._login_attempts.pop(session_id, None)

    def is_login_locked_out(self, session_id: str) -> bool:
        with self._counters_lock:  # SEC-ARGONOFFLOAD-9.13.0-P3-006
            now = self._clock()
            lockout_until = self._login_lockout_until.get(session_id)
            if lockout_until is not None:
                if now < lockout_until:
                    return True
                # The lockout period has been served: clear it AND the failure
                # history that triggered it. Without also clearing history, a
                # served lockout would immediately re-trigger from stale counts
                # still inside the (longer) attempt-count window -- a served
                # penalty must give a clean slate, not an instant re-lockout.
                self._login_lockout_until.pop(session_id, None)
                self._login_attempts.pop(session_id, None)
            self._prune_login_attempts(session_id, now=now)
            return len(self._login_attempts.get(session_id, [])) >= LOGIN_RATE_LIMIT_MAX_ATTEMPTS

    def is_signed_in(self, session_id: str) -> bool:
        """Read-only, so a password worker can ask too."""
        record = self._sessions.get(session_id)
        return (
            record is not None
            and record.stage == "authenticated"
            and not self._is_expired(record, now=self._clock())
        )

    def run_if_session_live(self, session_id: str, action: "Callable[[], None]") -> None:
        """Runs `action` under the lock that retirement takes, only while the
        session still exists."""
        with self._counters_lock:
            if session_id in self._sessions:
                action()

    def charge_login_failure(self, session_id: str) -> None:
        """Counts a failure only while the sign-in page still exists, so a late
        one cannot bring back a counter that has been dropped. Every request
        path uses this."""
        with self._counters_lock:
            if session_id in self._sessions:
                self._add_login_failure(session_id)

    def record_login_failure(self, session_id: str) -> None:
        with self._counters_lock:  # SEC-ARGONOFFLOAD-9.13.0-P3-006
            self._add_login_failure(session_id)

    def _add_login_failure(self, session_id: str) -> None:
        """Caller holds `_counters_lock`."""
        now = self._clock()
        if now < self._login_lockout_until.get(session_id, 0.0):
            return  # already locked out: a request that overlapped the lockout adds nothing
        self._prune_login_attempts(session_id, now=now)
        if len(self._login_attempts.get(session_id, [])) >= LOGIN_RATE_LIMIT_MAX_ATTEMPTS:
            return
        self._login_attempts.setdefault(session_id, []).append(now)
        if len(self._login_attempts[session_id]) >= LOGIN_RATE_LIMIT_MAX_ATTEMPTS:
            self._login_lockout_until[session_id] = now + LOGIN_RATE_LIMIT_LOCKOUT_SECONDS

    def record_login_success(self, session_id: str) -> None:
        """A successful login clears the failure window -- the legitimate
        owner is never penalized by earlier typos once they enter the
        correct password. Scoped to `session_id` only (SEC-CORTEXUI-9.13.0-009):
        a success on one session never clears (or is affected by) another
        session's independent failure history."""
        with self._counters_lock:  # SEC-ARGONOFFLOAD-9.13.0-P3-006
            self._login_attempts.pop(session_id, None)
            self._login_lockout_until.pop(session_id, None)

    # -- Amendment 5 / task A5.3: bounded reauthentication tombstone ------
    # (Megumi's 2026-08-24 security design doc §5.2/§5.3, module docstring's
    # AMENDMENT 5, TASK A5.3 section). `session_id` throughout this section
    # is always the OLD (now-dead) session id -- the tombstone/rate-limit
    # correlator a caller still presents after expiry.

    def get_reauth_tombstone(self, session_id: str) -> "ReauthTombstoneRecord | None":
        """Returns the live tombstone for `session_id`, or `None` if absent
        or its own `tombstone_expires_at` has elapsed (an expired
        tombstone is left in the dict rather than proactively evicted --
        this method's own expiry check treats it as absent regardless, the
        same "checked at read time, never proactively swept" discipline
        `exchange_bootstrap_token()` already applies to `BootstrapTokenRecord`)."""
        record = self._reauth_tombstones.get(session_id)
        if record is None:
            return None
        if self._clock() >= record.tombstone_expires_at:
            return None
        if record.failed_attempts >= REAUTH_MAX_FAILURES_PER_RECORD:
            return None
        return record

    def consume_reauth_tombstone(self, session_id: str) -> None:
        """Deletes the tombstone for `session_id` -- single-use, called ONLY
        on a fully successful reauthentication (never on a failed
        attempt), matching `exchange_bootstrap_token()`'s own
        consumed-on-success discipline. A harmless no-op if already absent."""
        self._reauth_tombstones.pop(session_id, None)
        self._retire(session_id)

    def get_signed_out_marker(self, session_id: str) -> "SignedOutMarkerRecord | None":
        """Returns the live signed-out marker for `session_id`, or `None`
        if absent or expired -- same "checked at read time" discipline as
        `get_reauth_tombstone()`. See module docstring's `_signed_out_
        markers` scope-discipline paragraph: this task declares and reads
        this dict; task A5.6 is the only writer (`_logout()`'s own
        `setdefault`, not yet wired)."""
        record = self._signed_out_markers.get(session_id)
        if record is None:
            return None
        if self._clock() >= record.marker_expires_at:
            return None
        return record

    def mark_signed_out(self, session_id: str) -> None:
        """AMENDMENT 5, TASK A5.6 (design §7): `setdefault`s a
        `SignedOutMarkerRecord` for `session_id` -- the writer this
        module's own AMENDMENT 5, TASK A5.3 docstring section forward-
        carried to this task. Called ONLY from `_logout()`, ONLY on the
        path that survives its CSRF gate, BEFORE the session itself is
        invalidated (design §7's exact ordering). `setdefault`, never
        overwrite -- same discipline as `get_session()`'s own tombstone
        creation (A5.3): a later call for the SAME already-marked session
        id must not keep resetting the grace window. A harmless call for
        an id that never had (or no longer has) a live session -- this
        method never reads `_sessions`, so it cannot fail on a
        session_id it does not recognize."""
        self._signed_out_markers.setdefault(
            session_id,
            SignedOutMarkerRecord(
                marker_expires_at=self._clock() + SIGNED_OUT_MARKER_TTL_SECONDS
            ),
        )
        self._prune_ended_session_records(now=self._clock())

    def _prune_ended_session_records(self, *, now: float) -> None:
        """Keeps the two ended-session stores bounded: drops lapsed entries,
        then the soonest-to-lapse ones above `MAX_ENDED_SESSION_RECORDS`. A
        dropped tombstone takes its counters and CSRF token with it."""
        tombstones = self._reauth_tombstones
        by_age = sorted(list(tombstones.items()), key=lambda item: item[1].tombstone_expires_at)
        excess = len(by_age) - MAX_ENDED_SESSION_RECORDS
        for index, (session_id, tombstone) in enumerate(by_age):
            if index < excess or now >= tombstone.tombstone_expires_at:
                tombstones.pop(session_id, None)
                self._retire(session_id)

        markers = self._signed_out_markers
        by_age_markers = sorted(list(markers.items()), key=lambda item: item[1].marker_expires_at)
        excess = len(by_age_markers) - MAX_ENDED_SESSION_RECORDS
        for index, (session_id, marker) in enumerate(by_age_markers):
            if index < excess or now >= marker.marker_expires_at:
                markers.pop(session_id, None)

    def _prune_reauth_attempts(self, session_id: str, *, now: float) -> None:
        attempts = self._reauth_attempts.get(session_id, [])
        cutoff = now - REAUTH_RATE_LIMIT_WINDOW_SECONDS
        pruned = [t for t in attempts if t > cutoff]
        if pruned:
            self._reauth_attempts[session_id] = pruned
        else:
            self._reauth_attempts.pop(session_id, None)

    def is_reauth_locked_out(self, session_id: str) -> bool:
        """Independent of `is_login_locked_out()` -- a caller locked out of
        `/auth/reauthenticate` is not thereby locked out of `/auth/login`,
        and vice versa; they guard different actions and share no state
        (only their per-session-scoping DISCIPLINE is shared,
        SEC-CORTEXUI-9.13.0-009's own principle applied here from this
        gate's first line, mirroring `authz.py`'s own precedent for
        password-reverify)."""
        with self._counters_lock:  # SEC-ARGONOFFLOAD-9.13.0-P3-006
            now = self._clock()
            lockout_until = self._reauth_lockout_until.get(session_id)
            if lockout_until is not None:
                if now < lockout_until:
                    return True
                self._reauth_lockout_until.pop(session_id, None)
                self._reauth_attempts.pop(session_id, None)
            self._prune_reauth_attempts(session_id, now=now)
            return len(self._reauth_attempts.get(session_id, [])) >= REAUTH_RATE_LIMIT_MAX_ATTEMPTS

    def charge_reauth_failure(self, session_id: str) -> None:
        """As `charge_login_failure()`, for a page whose return window is open."""
        with self._counters_lock:
            if session_id in self._reauth_tombstones:
                self._add_reauth_failure(session_id)

    def record_reauth_failure(self, session_id: str) -> None:
        with self._counters_lock:  # SEC-ARGONOFFLOAD-9.13.0-P3-006
            self._add_reauth_failure(session_id)

    def _add_reauth_failure(self, session_id: str) -> None:
        """Caller holds `_counters_lock`."""
        now = self._clock()
        locked_out = now < self._reauth_lockout_until.get(session_id, 0.0)
        self._prune_reauth_attempts(session_id, now=now)
        if not locked_out and len(self._reauth_attempts.get(session_id, [])) < REAUTH_RATE_LIMIT_MAX_ATTEMPTS:
            self._reauth_attempts.setdefault(session_id, []).append(now)
            if len(self._reauth_attempts[session_id]) >= REAUTH_RATE_LIMIT_MAX_ATTEMPTS:
                self._reauth_lockout_until[session_id] = now + REAUTH_RATE_LIMIT_LOCKOUT_SECONDS
        record = self._reauth_tombstones.get(session_id)
        if record is None or record.failed_attempts >= REAUTH_MAX_FAILURES_PER_RECORD:
            return
        record.failed_attempts += 1
        # Not deleted here: this can run on a worker thread. Pruning removes it.
        if record.failed_attempts == REAUTH_MAX_FAILURES_PER_RECORD:
            log_static_warning(
                "too many failed sign-back-in attempts; that page can no longer sign back in. "
                "Run `python dzp.py cortex-ui --reopen`."
            )

    def record_reauth_success(self, session_id: str) -> None:
        """Clears this OLD session id's own failure window -- scoped to
        `session_id` only, mirroring `record_login_success()`'s own
        per-session-only guarantee: a success on one dead session's
        reauthentication never clears (or is affected by) a DIFFERENT
        dead session's independent failure history."""
        with self._counters_lock:  # SEC-ARGONOFFLOAD-9.13.0-P3-006
            self._reauth_attempts.pop(session_id, None)
            self._reauth_lockout_until.pop(session_id, None)

    # -- Amendment 5 / task A5.5: D10 on-demand bootstrap-grant reopen -----
    # (Megumi's 2026-08-24 plan-review-and-reopen-design doc, TASK 2,
    # `@approved`.)

    def set_reopen_secret(self, secret: str) -> None:
        """Called ONLY from `cortex_ui.launcher._post_ready()`'s best-effort
        `server.config.app.state.auth` reach-through (design §1) -- the SAME
        pattern already used for `issue_bootstrap_token()`. Overwrites any
        previous value outright (a fresh launch always gets a fresh secret;
        this class never needs to distinguish "first set" from "replaced")."""
        self.reopen_secret = secret

    def _prune_reopen_attempts(self, *, now: float) -> None:
        cutoff = now - REOPEN_RATE_LIMIT_WINDOW_SECONDS
        self._reopen_attempts = [t for t in self._reopen_attempts if t > cutoff]

    def is_reopen_locked_out(self) -> bool:
        """GLOBALLY scoped (design §4) -- there is no session/old-session-id
        correlator for this CLI-only, pre-any-session route, unlike every
        other rate limit in this module."""
        now = self._clock()
        if self._reopen_lockout_until is not None:
            if now < self._reopen_lockout_until:
                return True
            self._reopen_lockout_until = None
            self._reopen_attempts = []
        self._prune_reopen_attempts(now=now)
        return len(self._reopen_attempts) >= REOPEN_RATE_LIMIT_MAX_ATTEMPTS

    def record_reopen_failure(self) -> None:
        now = self._clock()
        self._prune_reopen_attempts(now=now)
        self._reopen_attempts.append(now)
        if len(self._reopen_attempts) >= REOPEN_RATE_LIMIT_MAX_ATTEMPTS:
            self._reopen_lockout_until = now + REOPEN_RATE_LIMIT_LOCKOUT_SECONDS

    def record_reopen_success(self) -> None:
        self._reopen_attempts = []
        self._reopen_lockout_until = None

    def reopen_bootstrap_grant(
        self, *, ttl_seconds: float = DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS
    ) -> str:
        """Design §2: the reopen route's ENTIRE success-path mutation --
        "invalidate any existing `BootstrapTokenRecord` for this process --
        regardless of its `claimed_for_revival` state -- then mint and
        register a new one, using the same `issue_bootstrap_token()` path
        the launcher itself calls at start-up."

        This is a single, non-interruptible (no `await` anywhere in this
        method or in `issue_bootstrap_token()`) Python statement sequence:
        `issue_bootstrap_token()` REPLACES `self._bootstrap` outright (its
        own docstring: "Replaces any previously registered token outright:
        at most one bootstrap token is ever live at a time") -- there is
        therefore never a window where the OLD and NEW grants are
        simultaneously valid. Calling this twice in immediate succession
        invalidates the first call's own grant in favor of the second
        (design §2's own closing sentence) -- "never weakens the single-use
        gate" holds by construction, not by a separate check.

        No token is GENERATED by `cortex_ui.launcher` for this path (unlike
        the launch-time bootstrap token) -- `auth.py` cannot import
        `launcher.py` at all (see module docstring's BOOTSTRAP TOKEN
        OWNERSHIP SPLIT / the `launcher.py -> service.app -> auth.py` import
        chain), so this method generates its own token, matching `cortex_ui.
        launcher.generate_bootstrap_token()`'s EXACT entropy convention
        (`secrets.token_urlsafe(32)`, 256 bits) rather than importing it.
        Returns the raw token (never a URL or fragment) -- the CLI caller
        already knows its own host/port (from `is_launcher_running()`) and
        builds the full one-time URL itself via `cortex_ui.launcher.
        bootstrap_url()`."""
        token = secrets.token_urlsafe(32)
        self.issue_bootstrap_token(token, ttl_seconds=ttl_seconds)
        return token

    def _mint_authenticated_session(self) -> SessionRecord:
        """Structurally parallel to `promote_to_authenticated()` -- SAME
        `stage="authenticated"`/`gate=None`/fresh `_new_session_id()`
        shape -- but with no pre-auth session id to pop: `/auth/
        reauthenticate`'s correlator is a DEAD (already-evicted) OLD
        session id, not a currently-live pre-auth one, so there is nothing
        in `_sessions` to remove before inserting the new record."""
        now = self._clock()
        self._sweep(now=now)
        new_record = SessionRecord(
            session_id=self._new_session_id(),
            stage="authenticated",
            gate=None,
            created_at=now,
            last_activity_at=now,
        )
        self._sessions[new_record.session_id] = new_record
        return new_record

    # -- credential operations (delegates to UI-06, NEVER reenroll) -----

    def enrollment_state(self) -> str:
        conn = self._conn()
        try:
            return _owner_identity.get_enrollment_state(conn)
        finally:
            conn.close()

    def enroll_owner(self, password: str, *, audit_install_id: "str | None" = None) -> dict:
        """First-run enrollment. Delegates entirely to
        `cortex.control.owner_identity.enroll()` -- see module docstring's
        CREDENTIAL PATH paragraph. Propagates
        `OwnerAlreadyEnrolledError`/`ValueError` unchanged; the route layer
        maps them to stable codes, never echoing the underlying exception
        text to the browser.

        AMENDMENT 6 / TASK A6.2 (`SEC-CORTEXUI-9.13.0-066`): now RETURNS
        `owner_identity.enroll()`'s result dict
        (`{"enrollment_state", "keyring_pepper_used"}`) instead of discarding
        it. The discard was the defect: `owner_identity` has always computed
        `keyring_pepper_used` correctly and this method threw it away, so the
        one caller in the system who could act on a degraded verifier -- the
        owner, in their browser, at the moment they choose their password --
        was the only party never told. Nothing else about the call changes.

        `audit_install_id` is forwarded verbatim so the keyring-fallback
        branch can emit its `siem_events` row (see `_generate_pepper()`'s own
        docstring for why the id cannot be derived inside `control.db`)."""
        conn = self._conn()
        try:
            return _owner_identity.enroll(conn, password, audit_install_id=audit_install_id)
        finally:
            conn.close()

    def owner_credential_write_lock(self):
        """ISS-ARGONSYNCREST-9.13.0-001 (AMD10-100): async context
        manager serializing every owner-credential WRITE (see
        `_owner_credential_write_locks` in `__init__`). Shared by
        `enroll_owner_offloaded()` and `api/profile.py::_change_password()`."""
        return self._owner_credential_write_locks.acquire(_OWNER_CREDENTIAL_WRITE_KEY)

    async def enroll_owner_offloaded(
        self,
        password: str,
        *,
        audit_install_id: "str | None" = None,
        at_dispatch: "Callable[[], None]" = lambda: None,
    ) -> dict:
        """ISS-ARGONSYNCREST-9.13.0-001 (AMD10-100): `enroll_owner()` with its
        Argon2id hash OFF the event loop, via the SAME shield-and-rejoin
        primitive as the verify sites (`_verify_lockout.run_argon2_offloaded`,
        the AMD10-94 pattern -- not a second one). Serialized against every
        other credential write. `enroll_owner()` opens its own fresh
        `control.db` connection per call (see `_conn()`), so it is safe to run
        on a worker thread. A cancelled caller never aborts the write: it
        completes in the pool and the caller waits (bounded) before
        re-raising. Exceptions (`OwnerAlreadyEnrolledError`, `ValueError`, ...)
        propagate unchanged for `_enroll()` to map. `at_dispatch` can refuse
        the write after the waits for the lock and a worker."""
        async with self.owner_credential_write_lock():
            return await run_argon2_offloaded(
                lambda: self.enroll_owner(password, audit_install_id=audit_install_id), at_dispatch=at_dispatch
            )

    def owner_keyring_pepper_used(self) -> bool:
        """AMENDMENT 6 / TASK A6.2 (`SEC-CORTEXUI-9.13.0-066`): whether the
        CURRENTLY STORED owner verifier was computed with an OS-keyring
        pepper, read FRESH from `control.db` on this call.

        Deliberately a database read, never a value cached on this instance:
        `AuthService` is per-process and its in-memory state is wiped by any
        restart (see the SESSION STORE docstring section), whereas the
        verifier row is durable. A remembered flag would be right until the
        first restart and silently wrong forever after -- and this flag drives
        a security claim shown to the owner, so "silently wrong" is the one
        failure mode it may not have. Uses the same
        `conn_factory`-per-operation convention as every other credential
        operation on this class.

        Returns `False` for a not-yet-enrolled owner, matching
        `owner_identity.status()`'s own no-row branch: no pepper exists, so
        the answer to "was a pepper used" is truthfully no. Callers that need
        to distinguish the two states read `enrollment_state()`."""
        conn = self._conn()
        try:
            return bool(_owner_identity.status(conn)["keyring_pepper_used"])
        finally:
            conn.close()

    def verify_owner_password(self, password: str) -> bool:
        """Ordinary login verification. Delegates to
        `cortex.control.owner_identity.verify()` -- see module docstring's
        CREDENTIAL PATH paragraph. Propagates
        `OwnerNotEnrolledError`/`OwnerVerifierCorruptError`/
        `OwnerKeyringPepperUnavailableError` unchanged; the route layer maps
        them to a stable code."""
        conn = self._conn()
        try:
            return _owner_identity.verify(conn, password)
        finally:
            conn.close()

    def revival_proof(self) -> "str | None":
        """See `owner_identity.revival_proof()`. Remembered once an owner exists, together with the
        password generation it was read under, so a slow read can't bring back the one from before a change."""
        remembered = self._revival_proof
        generation = self._credential_generation
        if remembered is not None and remembered[0] == generation:
            return remembered[1]
        conn = self._conn()
        try:
            proof = _owner_identity.revival_proof(conn, self._revival_scope)
        finally:
            conn.close()
        if proof is not None:
            self._revival_proof = (generation, proof)
        return proof

    @property
    def credential_generation(self) -> int:
        return self._credential_generation

    def revival_ticket(self) -> "str | None":
        """What a signed-in tab sends to `/auth/rejoin` after a restart: this process and this install."""
        proof = self.revival_proof()
        return None if proof is None else f"{self.process_instance_id}.{proof}"

    async def verify_login_password_locked(self, session_id: str, password: str) -> bool:
        """SEC-ARGONOFFLOAD-9.13.0-P1-001 / -P2-001 remediation (AMD10-94
        round 1): the cancellation-safe, per-`session_id`-serialized wrapper
        `_login()` uses instead of calling `verify_owner_password()`,
        `record_login_success()`, and `record_login_failure()` separately
        around a bare `await asyncio.to_thread(...)`. See
        `cortex_ui.service._verify_lockout` module docstring for the full
        rationale. Raises `LockedOutError` (mapped by the route layer to
        `ErrorCode.RATE_LIMITED`) if `is_login_locked_out(session_id)` is
        still True once this call's own lock is held; propagates
        `OwnerNotEnrolledError`/`OwnerVerifierCorruptError`/
        `OwnerKeyringPepperUnavailableError` unchanged, exactly like
        `verify_owner_password()` itself. On a normal (non-exception)
        return, `record_login_success`/`record_login_failure` has ALREADY
        been called -- the caller must not call either again.

        Raises `RetiredPageError`, before any hash, if the page has gone by
        the time the lock is held or a worker is free."""
        def _require_page() -> None:
            page = self.get_session(session_id)
            if page is None or page.stage != "pre_auth":
                raise RetiredPageError()

        return await verify_with_lockout(
            lock_registry=self._login_verify_locks,
            key=session_id,
            require_eligible=_require_page,
            is_locked_out=lambda: self.is_login_locked_out(session_id),
            verify=lambda: self.verify_owner_password(password),
            on_success=lambda: self.record_login_success(session_id),
            on_failure=lambda: self.charge_login_failure(session_id),
        )

    async def verify_reauth_password_locked(self, old_session_id: str, password: str) -> bool:
        """SEC-ARGONOFFLOAD-9.13.0-P1-001 / -P2-001 remediation (AMD10-94
        round 1): the SAME wrapper as `verify_login_password_locked()`
        above, applied to `_reauthenticate()`'s own independent
        `is_reauth_locked_out` / `record_reauth_success` /
        `record_reauth_failure` counters via `_reauth_verify_locks` (a
        SEPARATE registry -- see that attribute's own comment in
        `__init__`). `old_session_id` is the OLD, already-expired session id
        `_reauthenticate()` already correlates every other reauth counter
        against -- never a new id minted by this method. Raises
        `RetiredPageError`, before any hash, if the return window has been
        used, dropped, lapsed or guessed out by the time the lock is held or
        a worker is free."""
        def _require_window() -> None:
            if self.get_reauth_tombstone(old_session_id) is None:
                raise RetiredPageError()

        return await verify_with_lockout(
            lock_registry=self._reauth_verify_locks,
            key=old_session_id,
            require_eligible=_require_window,
            is_locked_out=lambda: self.is_reauth_locked_out(old_session_id),
            verify=lambda: self.verify_owner_password(password),
            on_success=lambda: self.record_reauth_success(old_session_id),
            on_failure=lambda: self.charge_reauth_failure(old_session_id),
        )

    # -- Amendment 5 / task A5.1: extended /auth/status fields ------------

    def session_status_fields(self, session: SessionRecord) -> dict:
        """Extended `GET /auth/status` fields (Amendment 5, task A5.1,
        Megumi's 2026-08-24 security design doc §2/§3,
        `SEC-CORTEXUI-9.13.0-051`): `idle_expires_at`,
        `absolute_expires_at`, `warning_threshold_seconds`,
        `final_warning_seconds`, a server-computed closed 3-state
        `next_action`, and `process_instance_id`. Includes the configured
        project folder name when available.

        NON-TOUCHING BY CONSTRUCTION (governing SEC-AUTH-9.13.0-001's own
        invariant, extended here rather than reopened): this method reads
        `self._clock()` and `session`'s own two EXISTING monotonic
        timestamps (`created_at`, `last_activity_at`) and writes to
        NEITHER -- it never calls `self.touch()` and never mutates
        `session` in any way. `_status()`'s existing call to
        `validate_authenticated_session()` (the read-only resolver) is
        what already keeps this route's liveness poll from sliding the
        inactivity window; this method's own job is only to REPORT on that
        already-resolved, unmodified session, so the guarantee holds
        without this method needing a second, independent proof beyond
        "it does not call `touch()`" (see
        `tests/cortex_ui/test_auth.py::TestStatusExtensionNonTouching`).

        `next_action` PRIORITY ORDERING (Megumi's 2026-08-25 UX-001
        reconciliation ruling, `.protocol-state/pending-appends/2026-08-25-
        megumi-toji-UX001-SEC001-reconciliation.md` §"Finding 2", correcting
        her own 2026-08-24 §3 formula -- transcribed verbatim; implement
        exactly as written, never as three independent booleans that could
        disagree with each other):

            absolute_remaining = SESSION_ABSOLUTE_TIMEOUT_SECONDS - elapsed_since_created
            idle_remaining     = SESSION_INACTIVITY_TIMEOUT_SECONDS - elapsed_since_touched
            continue_available = absolute_remaining > idle_remaining
            effective_remaining = min(idle_remaining, absolute_remaining)

        `continue_available` answers "would clicking Continue right now
        actually move the effective deadline forward?" Before a touch, the
        effective deadline is `min(idle_remaining, absolute_remaining)`;
        after a hypothetical touch, idle resets to a full
        `SESSION_INACTIVITY_TIMEOUT_SECONDS` window, so the effective
        deadline becomes `min(SESSION_INACTIVITY_TIMEOUT_SECONDS,
        absolute_remaining)`. Toji's 2026-08-24 audit (finding `UX-001`)
        proved the PRIOR formula (`absolute_remaining >
        SESSION_INACTIVITY_TIMEOUT_SECONDS`) answered a stricter, wrong
        question -- "would a full, uncapped renewal land before the
        ceiling" -- rather than "does touching genuinely move the deadline
        forward," and undercounted availability whenever a session was
        idle-but-not-fully-idle (`idle_remaining < SESSION_INACTIVITY_
        TIMEOUT_SECONDS`) with the ceiling still comfortably past that
        idle_remaining. Megumi's reconciliation ruling re-derives that,
        given the structural invariant `0 <= idle_remaining <=
        SESSION_INACTIVITY_TIMEOUT_SECONDS`, "touching would move the
        deadline forward" collapses to the single inequality
        `absolute_remaining > idle_remaining` above -- equivalent to (but
        simpler than, and never needing to reference the constant at all)
        comparing the two post-touch/pre-touch effective-deadline mins
        directly. Absolute-ceiling unavailability takes priority over the
        idle-warning threshold unconditionally -- checked FIRST, below --
        even if the idle window was JUST reset (see
        `tests/cortex_ui/test_auth.py::TestSessionStatusFieldsUnit::
        test_absolute_ceiling_wins_even_with_freshly_reset_idle`).
        Nobara's own literal `"none"` `next_action` value is deliberately
        DROPPED (Megumi §3, accept-modified) -- exactly three values are
        ever returned.

        TIME-AUTHORITY DISCIPLINE (Megumi §2, BINDING; hardened
        `ISS-AUTHDEADLINESKEW-9.13.0-001`, per the clock-authority ADR's D2
        "one anchor instant" principle -- `docs/superpowers/specs/
        2026-08-04-clock-authority-adr.md`): every wall-clock field below
        is computed as `wall_now + timedelta(seconds=remaining)`, where
        `remaining` comes ENTIRELY from `self._clock()` deltas against
        `session`'s own monotonic timestamps, and `wall_now` is a single
        `datetime.now(timezone.utc)` read shared by BOTH deadline fields in
        this same call (never a per-field read, which could skew the two
        deadlines against each other by a tick) -- NEVER a monotonic float
        reinterpreted as a wall-clock/epoch instant, the exact defect class
        `tests/cortex_ui/test_auth.py::TestMonotonicWallClockTrap` guards
        against.

        PAIRED-ANCHOR SAMPLING (the ISS-AUTHDEADLINESKEW-9.13.0-001 fix):
        `now_monotonic` and `wall_now` are the two halves of ONE anchor
        instant and MUST be read back-to-back, before any of the
        `remaining`/`next_action` arithmetic below runs. The two clock
        reads used to sit ~17 lines apart (monotonic first, wall-clock
        last), with the intervening `next_action` branching executed in
        between -- under scheduler contention that gap can widen enough to
        straddle a whole-second truncation boundary in `_wall_clock_
        deadline()`, producing a deadline string that visibly "moves" by a
        second even though no `touch()` occurred anywhere on this path.
        Sampling both clocks adjacently collapses that window to the width
        of a single Python statement pair instead of the whole method
        body, and the reads are captured ONCE and reused for every
        downstream computation and returned field -- no additional
        `self._clock()` or `datetime.now()` call anywhere else in this
        method."""
        now_monotonic = self._clock()
        wall_now = datetime.now(timezone.utc)

        absolute_remaining = self.limits.max_lifetime_seconds - (
            now_monotonic - session.created_at
        )
        idle_remaining = self.limits.idle_timeout_seconds - (
            now_monotonic - session.last_activity_at
        )
        continue_available = absolute_remaining > idle_remaining
        effective_remaining = min(idle_remaining, absolute_remaining)

        if not continue_available:
            next_action = "continue_unavailable_absolute_ceiling"
        elif effective_remaining <= self.limits.warning_seconds:
            next_action = "warn"
        else:
            next_action = "continue_available"

        fields = {
            "process_instance_id": self.process_instance_id,
            "idle_expires_at": _wall_clock_deadline(wall_now, idle_remaining),
            "absolute_expires_at": _wall_clock_deadline(wall_now, absolute_remaining),
            "warning_threshold_seconds": self.limits.warning_seconds,
            "final_warning_seconds": self.limits.final_warning_seconds,
            "next_action": next_action,
        }
        if self._project_name:
            fields["project_name"] = self._project_name
        return fields


# ---------------------------------------------------------------------------
# Cookie helpers (governing Sec6.1/Sec8 -- see module docstring COOKIE
# POSTURE for the no-`Secure`-over-plain-loopback-HTTP rationale)
# ---------------------------------------------------------------------------


def _cookie_secure_for_request(request: Request) -> bool:
    """Derives the session cookie's `Secure` attribute STRUCTURALLY from the
    transport `request` actually arrived over -- never a hardcoded literal
    (`SEC-CORTEXUI-9.13.0-008`, train row AMD10-30a: "nothing catches it
    going stale if TLS/reverse-proxy is ever added").

    TRUST BOUNDARY (corrected `SEC-CORTEXUI-9.13.0-P2-010`, Toji 2026-09-06
    finding `SEC-001`, CWE-346, train row A13-6): reads ONLY
    `request.url.scheme`, which Starlette's `Request.url` derives directly
    from the ASGI `scope["scheme"]` key -- a value the ASGI SERVER (uvicorn)
    itself sets from the real transport it accepted the connection over,
    never from a request header, PROVIDED THE SERVER ITSELF is configured
    not to trust forwarded headers. This codebase's OWN `middleware=` stack
    (`cortex_ui.service.app.create_app()`) wires no `ProxyHeadersMiddleware`
    or any other forwarded-header trust (verified: neither this module,
    `app.py`, nor `http_security.py` contains any `X-Forwarded-Proto`/
    forwarded-header handling) -- but that is only HALF the boundary.
    `uvicorn.Config` itself defaults `proxy_headers=True` with
    `forwarded_allow_ips` trusting `127.0.0.1`, which would let uvicorn
    install its OWN `ProxyHeadersMiddleware` OUTSIDE this app (a server-layer
    concern this app's own middleware stack cannot see or override) and
    rewrite `scope["scheme"]` from a spoofed header sent by ANY local
    caller. The real, deployed boundary is therefore this app's middleware
    stack (above) TOGETHER WITH `cortex_ui.launcher._build_default_server()`
    explicitly passing `proxy_headers=False` into `uvicorn.Config` -- both
    halves must hold for there to be "no mechanism through which an
    ATTACKER-SUPPLIED header could ever reach `scope['scheme']`". Keying off
    such a header without either mechanism already existing would be
    INVENTING untrusted-proxy trust the codebase does not have (CWE-16
    "Configuration"/CWE-346 "Origin Validation Error") -- this function
    deliberately does not do that;
    `tests/cortex_ui/test_auth_cookie_secure.py::
    TestCookieSecureIgnoresUntrustedForwardedHeader` proves the APP half (a
    spoofed `X-Forwarded-Proto: https` header over a real plain-http scope,
    driven straight through the Starlette app, cannot flip the result), and
    `tests/cortex_ui/test_launcher_proxy_headers.py::
    TestSpoofedForwardedProtoNeverFlipsScopeScheme` proves the SERVER half
    (the same spoofed header driven through the REAL `uvicorn.Config`/
    `Server` `_build_default_server()` constructs, including uvicorn's own
    `ProxyHeadersMiddleware` wrapping step, still cannot flip the scheme).

    Today's ONLY live configuration (`cortex_ui.launcher`, loopback-only,
    no TLS -- governing Sec4.1/Sec8, verified structurally by UI-16's
    `verify_bound_socket_is_loopback()`) always presents
    `scope["scheme"] == "http"`, so this returns `False` today, identically
    to the previous hardcoded literal's behaviour. A future TLS or
    reverse-proxy bind that terminates TLS at the ASGI server itself (so
    uvicorn sets `scope["scheme"] == "https"`) flips this to `True`
    automatically instead of silently staying stale."""
    return request.url.scheme == "https"


def session_cookie_name_for(security_policy: "object | None") -> str:
    """The session cookie's name for one server: the base name plus the port it is bound to.

    Cookies are shared by every port on a host, so with one name a second project's sign-in would replace the first
    project's cookie. A server with no exact bound port (the coarse default policy) keeps the base name."""
    allowed_host = getattr(security_policy, "allowed_host", None)
    port = allowed_host.rpartition(":")[2] if isinstance(allowed_host, str) else ""
    return f"{SESSION_COOKIE_NAME}_{port}" if port.isdigit() else SESSION_COOKIE_NAME


def _cookie_name(request: Request) -> str:
    return getattr(request.app.state, "session_cookie_name", SESSION_COOKIE_NAME)


def _set_session_cookie(request: Request, response: JSONResponse, session_id: str, *, secure: bool) -> None:
    response.set_cookie(
        key=_cookie_name(request),
        value=session_id,
        httponly=True,
        samesite="Strict",
        secure=secure,  # see _cookie_secure_for_request() -- never a literal
        path="/",
    )


def _clear_session_cookie(request: Request, response: JSONResponse) -> None:
    response.delete_cookie(key=_cookie_name(request), path="/")


def _session_id_from_request(request: Request) -> "str | None":
    return request.cookies.get(_cookie_name(request))


def _wall_clock_deadline(wall_now: "datetime", remaining_seconds: float) -> str:
    """Amendment 5 / task A5.1: formats an RFC3339 UTC deadline string
    (`%Y-%m-%dT%H:%M:%SZ`, matching this codebase's established convention
    -- see `cortex_ui.service.api.utc_now_rfc3339()`/`jobs.py`'s/
    `events.py`'s own `_utc_now_iso()` helpers, duplicated here per that
    same established per-module self-contained-helper convention rather
    than imported) from a caller-supplied WALL-CLOCK anchor instant plus a
    `remaining_seconds` duration. The caller (`AuthService.
    session_status_fields()`) computes `remaining_seconds` ENTIRELY from
    monotonic deltas and supplies `wall_now` as a single shared
    `datetime.now(timezone.utc)` read -- this function itself never reads
    the clock, so it cannot itself reintroduce a monotonic/wall-clock
    mixup regardless of how it is called."""
    deadline = wall_now + timedelta(seconds=remaining_seconds)
    return deadline.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

# Amendment 5 / task A5.2: deliberately DUPLICATED from
# `cortex_ui.service.authz.CSRF_HEADER_NAME` rather than imported -- this
# module's own TASK T2.2 EXTENSION docstring section already establishes the
# discipline that runtime access to `AuthzService` is via
# `request.app.state.authz` (duck-typed, no import needed) precisely so a
# module-level `auth.py -> authz.py` import is never introduced (`authz.py`
# already imports FROM this module at its own top level -- see this module's
# `if TYPE_CHECKING` block above). A plain string constant carries no such
# cycle risk even as a local import, but this file keeps the SAME
# no-runtime-import-from-authz discipline uniformly rather than special-
# casing one value; `authz.py`'s own `_read_json_body()` docstring documents
# the identical deliberately-duplicated-private-helper precedent this
# constant follows.
_CSRF_HEADER_NAME = "X-CSRF-Token"

# Amendment 5 / task A5.4 (design Sec6.2): the `POST /auth/rejoin`
# comparison header -- deliberately a CUSTOM header (never a body field
# alone), see `_revive()`'s own docstring for why a custom header buys a
# second, independent CORS-preflight defense layer on top of the outermost
# Host/Origin/Sec-Fetch-Site gate every request already passes through.
_PROCESS_ID_HEADER_NAME = "X-Cortex-UI-Last-Process-Id"

# Amendment 5 / task A5.5 (design §1): a header-borne shared secret, NOT a
# session/CSRF token -- no session exists for this route to have issued one
# against (same reasoning as `/auth/reauthenticate`/`/auth/rejoin`), and a
# header-borne bearer credential is inherently CSRF-resistant in a way a
# cookie-based route is not (design §1's own "classic CSRF depends on an
# AMBIENT credential" paragraph).
_REOPEN_SECRET_HEADER_NAME = "X-Cortex-UI-Reopen-Secret"


async def _read_json_body(request: Request) -> dict:
    # SEC-AUTHINPUTBOUND-9.13.0-P3-001 (AMD10-152): every auth route reads its body through the SIZE-CAPPED reader
    # (`_verify_lockout.read_capped_json_body`): an oversized body is refused before it is parsed, and a malformed or
    # non-object body is the same `validation_failed` the previous inline reader produced. `detail` is
    # local-diagnostic text and never carries body content (a body that failed to parse had no password field to leak).
    return await read_capped_json_body(request)


async def _bootstrap_exchange(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    body = await _read_json_body(request)
    token = body.get("token")
    if not isinstance(token, str) or not token:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="token is required")

    # AMD10-120 (`ISS-AUTHBOOTSTRAPLOOP-9.13.0-001`): the gate read opens
    # `control.db` through the full `store.connect()`; it runs off the loop.
    gate = await auth.exchange_bootstrap_token_offloaded(token)
    if gate is None:
        raise CortexUIError(ErrorCode.AUTHENTICATION_FAILED)

    session = auth.create_pre_auth_session(gate)
    response = JSONResponse({"gate": gate})
    _set_session_cookie(request, response, session.session_id, secure=_cookie_secure_for_request(request))
    return response


def _require_pre_auth_session(
    request: Request, auth: AuthService, expected_gate: str
) -> SessionRecord:
    session_id = _session_id_from_request(request)
    session = auth.get_session(session_id)
    if session is None or session.stage != "pre_auth" or session.gate != expected_gate:
        raise CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED)
    return session


def _validate_enroll_timezone(body: dict) -> "str | None":
    """Amendment 5 / task A5.7 (`IMPL-CORTEXUITZ-9.13.0-001`, Toji
    2026-08-24 IMPL-002, closed per Megumi's 2026-08-24 security design doc
    Sec10): `timezone` is an OPTIONAL field alongside `password` on
    `POST /auth/enroll` -- the confirmed IANA zone `EnrollmentScreen.tsx`'s
    step 2 already required the owner to acknowledge but, before this task,
    never sent past component state (that screen's own prior docstring
    conceded this outright). Validated HERE, before `enroll_owner()` is ever
    called by `_enroll()` below -- a malformed zone must never create an
    owner account this function then can't cleanly attach a preference to.
    Returns the validated zone string, or `None` if the field was omitted
    entirely (the pre-A5.7 wire shape, still fully supported). Raises
    `CortexUIError(VALIDATION_FAILED)` on a present-but-invalid value --
    NEVER silently substitutes `PREFERENCE_ALLOWLIST["timezone"]`'s own
    `"UTC"` default (Nobara's 2026-08-24 session-lifecycle UX design's own
    "never silently substitute UTC" requirement)."""
    timezone_value = body.get("timezone")
    if timezone_value is None:
        return None
    if not isinstance(timezone_value, str) or timezone_value not in zoneinfo.available_timezones():
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="timezone is not a recognized IANA zone"
        )
    return timezone_value


def _persist_enroll_timezone(request: Request, auth: AuthService, timezone_value: str) -> int:
    """Persists the confirmed zone via the EXISTING `PREFERENCE_ALLOWLIST
    ["timezone"]` write path (owner-global scope), per Megumi's Sec10
    contract: "persist ... after `enroll_owner()` succeeds, in the same
    request." Returns the resulting profile revision so the caller can
    surface it in the enrollment response (durability confirmation, rather
    than the frontend merely assuming the write happened).

    Deliberately opens its connection via `auth._conn()` -- the SAME
    `control_conn_factory` `AuthService` itself already used for the
    `enroll_owner()` call immediately above this function's call site --
    rather than `request.app.state.profile.conn_factory()`. The latter is
    an INDEPENDENTLY configured seam (`cortex_ui.service.api.profile.
    ProfileService` carries its own `repo_root`/`config` defaults) that is
    not guaranteed to target the same physical `control.db` file a given
    deployment or test harness configures for `AuthService` -- reusing
    `auth._conn()` is what makes "in the same request" also mean "in the
    same database" as the write it must be durable alongside.
    `repo_root`/`config` (needed only for this module's own project-
    override-scope resolution, never for the owner-global write below) are
    still taken from the already-constructed `ProfileService`, so no third
    config source is invented."""
    profile_service = request.app.state.profile
    conn = auth._conn()
    try:
        current_revision = _profile_mod.resolve_effective_profile(
            conn, profile_service.repo_root, profile_service.config
        ).revision
        result = _profile_mod.update_preference(
            conn,
            profile_service.repo_root,
            profile_service.config,
            scope=_profile_mod.SCOPE_OWNER_GLOBAL,
            key="timezone",
            value=timezone_value,
            actor="owner",
            expected_revision=current_revision,
        )
    except Exception:
        # A genuine persistence failure after the owner account was already
        # created (e.g. a `ProfileRevisionConflictError` from a concurrent
        # write, or a real DB error) -- surfaced as a retryable error, never
        # a silent fallback to the allowlist's own "UTC" default. The owner
        # IS enrolled at this point; there is no rollback mechanism for
        # `owner_identity` writes in this codebase, the same disclosed
        # posture `_enroll()`'s own `OPERATION_CONFLICT` mapping already
        # accepts for the analogous concurrent-enrollment race.
        raise CortexUIError(ErrorCode.INTERNAL_FAILURE) from None
    finally:
        conn.close()
    return result.revision



# ISS-OWNERPASSWORDRECOVERY-9.13.0-001 Phase 2 (v9.13.0, train row AMD10-56):
# a DECLARED-SIBLING LITERAL of `cortex_ui.launcher.OWNER_PASSWORD_RESET_
# EVENT_TYPE`, NOT an import of it (design decision D3, implementation
# record `.protocol-state/pending-appends/2026-09-19-yuuji-
# OWNERPASSWORDRECOVERY-phase2-login.md`): `launcher.py` already imports
# `cortex_ui.service.app`, which wires this module's own routes at app
# construction time -- importing `cortex_ui.launcher` FROM this module would
# risk a circular, partially-initialized-module import at process start.
# Parity between the two literals is enforced by
# `tests/cortex_ui/test_login_password_reset_notice.py::
# TestEventTypeConstantParity` (a same-process test comparing two already-
# importable modules' constants needs no cross-import at production
# call time), the same "declared sibling, drift caught by test" discipline
# phase 1's SHOULD-1 already used for the 8-character password-length parity.
_OWNER_PASSWORD_RESET_EVENT_TYPE = "crypto.owner_password_reset"

# The one PREFERENCE_ALLOWLIST key this phase adds
# (.protocol-state/brain/cortex/control/profile.py) -- the `event_id` of the
# LAST `crypto.owner_password_reset` event the owner has acknowledged.
# Written ONLY through the ALREADY-EXISTING, already-authenticated
# `POST /api/v1/profile/preferences` route (no new HTTP route was added for
# this feature -- design decision D2).
#
# RENAMED under SEC-OWNERPWRESETNOTICE-9.13.0-P2-001 (Megumi F2 / R2 Ruling
# A, 2026-09-19): this key originally stored the event's `occurred_at`
# string (`security.password_reset_ack_at`). `occurred_at` has only
# WHOLE-SECOND resolution (`_utc_now_iso()`), so two genuinely distinct
# reset events landing in the same wall-clock second produced IDENTICAL
# `occurred_at` strings, and `_password_reset_notice_verdict()` below
# incorrectly treated the SECOND, unacknowledged reset as already
# acknowledged -- a real correctness/security defect, not merely a flaky
# test (it was the root cause of the intermittent
# `test_a_later_distinct_reset_event_refires_even_after_an_old_ack` failure).
# `event_id` (`str(uuid.uuid4())`, `cortex.control.audit.record_event()`) is
# always unique per row, closing the collision structurally. See
# `profile.py`'s own docstring on this key for why `event_id` was preferred
# over the also-unique `insert_seq` (least-disclosure).
_PASSWORD_RESET_ACK_PREFERENCE_KEY = "security.password_reset_ack_event_id"


def _login_reset_notice(
    auth: "AuthService", request: Request
) -> "tuple[bool, str | None, str | None, int]":
    """AMD10-120: the connection-owning wrapper `_login()` runs on a worker
    thread -- one fresh `control.db` connection (`auth._conn()`), the verdict,
    close. A connection failure propagates exactly as it did when this was
    inline; the verdict itself is fail-soft (see its docstring)."""
    conn = auth._conn()
    try:
        return _password_reset_notice_verdict(conn, request)
    finally:
        conn.close()


def _owner_reset_events_newest_first(conn, install_id: str) -> "list[dict]":
    """AMD10-120 (`ISS-AUTHBOOTSTRAPLOOP-9.13.0-001`, Maki M7 finding a): the
    `crypto.owner_password_reset` events THIS install recorded with
    `outcome == "allowed"`, newest first, as the three-key dicts
    (`event_id`, `occurred_at`, `insert_seq`) the verdict below reads.

    This replaces `_audit.list_events_recent_first(conn)` plus a Python filter.
    That primitive has no LIMIT and builds a 17-column dict for every SIEM row,
    so its cost grew with the whole SIEM table on every login; the filter is
    now part of the query and only the matching rows are materialised, with
    only the columns the verdict reads. Same predicate, same order
    (`insert_seq DESC`, the durable monotonic counter the primitive's own
    docstring chooses), so the verdict is byte-for-byte what it was. The
    privacy rule in the verdict's docstring is kept structurally: the SELECT
    names exactly three columns, so `error_detail_code`, `override_reason`,
    `install_id` and every other envelope column cannot reach the response."""
    rows = conn.execute(
        "SELECT event_id, occurred_at, insert_seq FROM siem_events "
        "WHERE type = ? AND install_id = ? AND outcome = 'allowed' "
        "ORDER BY insert_seq DESC",
        (_OWNER_PASSWORD_RESET_EVENT_TYPE, install_id),
    ).fetchall()
    return [
        {"event_id": row[0], "occurred_at": row[1], "insert_seq": row[2]} for row in rows
    ]


def _password_reset_notice_verdict(
    conn, request: Request
) -> "tuple[bool, str | None, str | None, int]":
    """Amendment (ISS-OWNERPASSWORDRECOVERY-9.13.0-001 Phase 2): resolves
    whether `_login()`'s response should surface the post-reset notice
    (USER Ruling 1; Nobara's login-design ruling §6), the `reset_at`/
    `reset_event_id` pair to key it on, and how many
    `crypto.owner_password_reset` events have occurred since the owner's
    last acknowledgement (SEC-OWNERPWRESETNOTICE-9.13.0-P3-001, Megumi F1 /
    R2 Ruling B).

    Reads every `crypto.owner_password_reset` SIEM event for this install
    with `outcome == "allowed"` (SEC-OWNERPWRESETNOTICE-9.13.0-P3-002,
    Megumi F4: an explicit outcome check, not merely a single-call-site
    invariant), via `_owner_reset_events_newest_first()` (AMD10-120: a
    filtered, three-column query in the SAME newest-first `insert_seq` order
    as `cortex.control.audit.list_events_recent_first()`, which this used to
    call and filter in Python -- that primitive has no LIMIT and cost grew
    with the whole SIEM table on every login). If the MOST RECENT such event's `event_id` does
    NOT match the owner's last-acknowledged value
    (`security.password_reset_ack_event_id`, read via
    `resolve_effective_profile()`), the notice fires with that event's
    `occurred_at`/`event_id` as `reset_at`/`reset_event_id` -- re-triggering
    on a LATER, DISTINCT reset even after an earlier one was acknowledged,
    per Nobara's own re-trigger ruling.

    `resets_since_ack` counts every matching event whose `insert_seq` is
    STRICTLY GREATER than the acknowledged event's `insert_seq` -- i.e. every
    reset since (and NOT including) the one the owner last acknowledged. When
    there is no acknowledgement yet, or the acknowledged `event_id` does not
    match any known event (e.g. it predates this install's history, or the
    preference was cleared), every matching event counts. This is returned
    UNCONDITIONALLY -- even when the latest event IS the acknowledged one
    (where it is always `0`) -- because `_login()` surfaces it on every
    successful login, not only when the notice itself fires.

    SECURITY REVIEWER'S BINDING NOTE honored here structurally, not by
    discipline alone: only `occurred_at`/`event_id`/`insert_seq` are ever
    read off the event rows -- `error_detail_code`/`override_reason`/
    `install_id`/every other envelope column is never touched, so there is
    no code path by which those fields could reach the caller's response
    body.

    FAIL-SOFT (design decision D4): returns `(False, None, None, 0)` on ANY
    exception (a missing/corrupt `install_id`, a profile-resolution failure,
    a stray SIEM read error) -- a telemetry/preference-read failure must
    never break an ordinary login. Mirrors `_audit_install_id()`'s own "a
    value that cannot be resolved truthfully must not break the caller"
    precedent (Amendment 6 / task A6.2). Unlike that function, THIS one's
    fail-soft path is not silent (SEC-OWNERPWRESETNOTICE-9.13.0-P2-002,
    Megumi F3): it emits a best-effort stderr line naming only the exception
    TYPE, matching `cortex_ui.launcher._emit_owner_password_reset_event()`'s
    own sibling "best-effort audit hook -- never fatal" precedent -- no
    message text, no install id, no path is ever included. The actual stderr
    write lives in `cortex_ui.fail_soft_log` (a new, minimal, stdlib-only
    leaf module), NOT inline here: this module carries an absolute,
    test-enforced ban on emitting console output or using the standard
    logging facility anywhere in its own source
    (`tests/cortex_ui/test_auth.py::TestSecretRedaction::
    test_no_print_or_logging_calls_in_module`), since it handles raw
    password strings on every request. See that leaf module's own docstring
    for why delegating is the correct fix, not a workaround of the guard."""
    try:
        install_id = _audit_install_id(request)
        if install_id is None:
            return False, None, None, 0

        matching = _owner_reset_events_newest_first(conn, install_id)
        if not matching:
            return False, None, None, 0
        latest = matching[0]

        profile_service = request.app.state.profile
        effective = _profile_mod.resolve_effective_profile(
            conn, profile_service.repo_root, profile_service.config
        )
        # `EffectiveUserProfile.values` (NOT `.profile` -- that name belongs
        # only to the SEPARATE `cortex_ui.facade.profile.get_effective_profile()`
        # wrapper's own result shape, which this module deliberately does not
        # call here to avoid a second, redundant resolution of the same data).
        acknowledged_event_id = effective.values.get(_PASSWORD_RESET_ACK_PREFERENCE_KEY)

        ack_insert_seq: "int | None" = None
        if acknowledged_event_id is not None:
            for event in matching:
                if event["event_id"] == acknowledged_event_id:
                    ack_insert_seq = event["insert_seq"]
                    break
        if ack_insert_seq is None:
            # No ack yet, or the acked id no longer resolves to a known
            # event -- every matching reset counts.
            resets_since_ack = len(matching)
        else:
            resets_since_ack = sum(1 for event in matching if event["insert_seq"] > ack_insert_seq)

        if acknowledged_event_id == latest["event_id"]:
            return False, None, None, resets_since_ack
        return True, latest["occurred_at"], latest["event_id"], resets_since_ack
    except Exception as exc:
        log_fail_soft_exception_type("could not resolve the post-reset owner notice; login proceeds without it", exc)
        return False, None, None, 0


def _audit_install_id(request: Request) -> "str | None":
    """Amendment 6 / task A6.2 (`SEC-CORTEXUI-9.13.0-066`): the opaque
    `install_id` `cortex.control.audit.record_event()` requires, resolved
    from the SAME already-constructed `ProfileService` seam A5.7's
    `_persist_enroll_timezone()` uses -- explicitly so that no third config
    source is invented for a value that must identify the same install the
    credential write itself lands in. `control.db` stores no `install_id` of
    its own, so it genuinely cannot be recovered further down the stack.

    Returns `None` -- meaning "emit nothing" -- if the seam is unavailable
    for any reason. A telemetry identifier that cannot be resolved truthfully
    must not be guessed at, invented, or defaulted to a placeholder: a
    misattributed audit row is worse than an absent one, and the stderr
    warning in `owner_identity._warn_pepper_fallback()` still fires either
    way. Never raises -- enrollment must not fail because telemetry
    attribution could not be computed."""
    try:
        return _paths.install_id(request.app.state.profile.repo_root)
    except Exception:  # pragma: no cover - defensive; see docstring
        return None


async def _enroll_and_save(
    request: Request, auth: AuthService, password: str, timezone_value: "str | None"
) -> "tuple[dict, int | None]":
    """The two writes of a first run: the password, then the time zone if one was sent."""
    def _require_page() -> None:
        try:
            _require_pre_auth_session(request, auth, "enroll")
        except CortexUIError:
            raise RetiredPageError() from None

    try:
        # ISS-ARGONSYNCREST-9.13.0-001 (AMD10-100): the enroll Argon2id hash
        # (64 MiB x3) used to run inline here and stall every other request.
        # Off the loop via `enroll_owner_offloaded()` (AMD10-94 pattern).
        # `_audit_install_id(request)` is read on the loop thread first: it
        # touches the request, which must not cross into the worker.
        enroll_result = await auth.enroll_owner_offloaded(
            password, audit_install_id=_audit_install_id(request), at_dispatch=_require_page
        )
    except RetiredPageError:
        raise CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED) from None
    except Exception:
        # Covers `OwnerAlreadyEnrolledError` (a genuine race: enrolled by a
        # concurrent request between the bootstrap gate decision and this
        # call) and any other owner_identity failure -- never surfaced with
        # detail past the stable code (governing Sec11.1).
        raise CortexUIError(ErrorCode.OPERATION_CONFLICT) from None

    profile_revision: "int | None" = None
    if timezone_value is not None:
        # ISS-AUTHLOOPRESIDUAL-9.13.0-001 (AMD10-152): `_persist_enroll_timezone()` opens control.db (a full
        # `store.connect()`) twice; it now runs on the dedicated pool (the AMD10-120 pattern for the login and
        # bootstrap reads). It reads only `request.app.state.profile` (a plain attribute read), so it is safe to hand
        # the request through; the connection is opened and closed inside the worker.
        profile_revision = await run_argon2_offloaded(
            lambda: _persist_enroll_timezone(request, auth, timezone_value)
        )
    return enroll_result, profile_revision


async def _enroll(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    session = _require_pre_auth_session(request, auth, "enroll")
    body = await _read_json_body(request)
    password = body.get("password")
    if not isinstance(password, str) or len(password) < 8:
        # Minimum length only -- a fuller password policy is not this
        # task's scope (governing Sec6.2 specifies storage, not composition
        # rules); 8 is a disclosed placeholder floor, not derived from the
        # governing spec.
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="password does not meet minimum requirements"
        )
    if password_exceeds_cap(password):
        # SEC-AUTHINPUTBOUND-9.13.0-P3-001 (AMD10-152): a ceiling, checked before any hash. A password being CREATED is
        # a validation failure (see `_verify_lockout.MAX_PASSWORD_CHARS` for the number). No owner whose password is at or
        # under the cap is locked out; one above it recovers through the terminal reset ceremony.
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="password exceeds the maximum length")
    # Amendment 5 / task A5.7: validated BEFORE enroll_owner() below -- see
    # _validate_enroll_timezone()'s own docstring.
    timezone_value = _validate_enroll_timezone(body)
    # The body read yields, so the page can expire meanwhile; nothing may be written for it then.
    # The room check clears out expired pages, which can include this one, so look for the page after it.
    has_room = auth.has_room_for_a_session()
    session = _require_pre_auth_session(request, auth, "enroll")
    if not has_room:
        raise _too_many_sessions()

    with auth.hold_a_session_place():  # other pages can sign in as soon as the password exists
        enroll_result, profile_revision = await _enroll_and_save(request, auth, password, timezone_value)

    new_session = auth.promote_to_authenticated(session.session_id)
    if new_session is None:  # pragma: no cover - defensive, see docstring
        # The pre-auth session was confirmed live by _require_pre_auth_session
        # just above, in the same request; a concurrent invalidation between
        # that check and here is not reachable in this single-process,
        # single-worker service, but this module never assumes it cannot
        # happen -- fail closed rather than raise an uncaught TypeError.
        raise CortexUIError(ErrorCode.SESSION_EXPIRED)
    # Amendment 6 / task A6.2 (`SEC-CORTEXUI-9.13.0-066`): surface the pepper
    # state. UNCONDITIONAL (unlike `profile_revision` below): the frontend
    # renders a security claim off this field, and an OMITTED field is
    # indistinguishable from a pre-A6.2 backend, so it must always be present
    # and always a real JSON boolean. Non-secret by construction -- it reveals
    # only WHETHER a pepper exists, never the pepper, its reference, or any
    # verifier material (`owner_identity.status()`'s own docstring makes the
    # same guarantee for the same value).
    response_body: "dict[str, object]" = {
        "authenticated": True,
        "keyring_pepper_used": bool(enroll_result["keyring_pepper_used"]),
    }
    if profile_revision is not None:
        # Amendment 5 / task A5.7: durability confirmation -- see
        # _persist_enroll_timezone()'s own docstring. Omitted entirely
        # (never `null`) when no `timezone` field was sent at all, so the
        # pre-A5.7 response shape is unchanged byte-for-byte for callers
        # that never adopt the new field.
        response_body["profile_revision"] = profile_revision
    response = JSONResponse(response_body)
    _set_session_cookie(request, response, new_session.session_id, secure=_cookie_secure_for_request(request))
    return response


def _too_many_sessions() -> CortexUIError:
    return CortexUIError(ErrorCode.RATE_LIMITED, detail="too many signed-in sessions", reason="too_many_sessions")


def _require_room_for_a_session(auth: AuthService) -> None:
    if not auth.has_room_for_a_session():
        raise _too_many_sessions()


async def _login(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    session = _require_pre_auth_session(request, auth, "login")

    if auth.is_login_locked_out(session.session_id):
        raise CortexUIError(ErrorCode.RATE_LIMITED)

    body = await _read_json_body(request)
    # Each await below can outlive the page; every answer after one starts by looking for it again.
    session = _require_pre_auth_session(request, auth, "login")
    password = body.get("password")
    if not isinstance(password, str) or not password:
        # Uniform failure -- a missing/malformed password field is treated
        # exactly like a wrong one (governing Sec8: no field-level signal
        # leakage), not a distinct validation_failed response, and still
        # counts against the rate-limit budget like any other failed
        # attempt. Scoped to THIS session (SEC-CORTEXUI-9.13.0-009).
        auth.charge_login_failure(session.session_id)
        raise CortexUIError(ErrorCode.AUTHENTICATION_FAILED)
    if password_exceeds_cap(password):
        # SEC-AUTHINPUTBOUND-9.13.0-P3-001 (AMD10-152): a password being CHECKED that is longer than any password this
        # service accepts cannot be correct, so it gets the SAME uniform failure and the SAME rate-limit count as a wrong
        # one, before any hash or control.db read (no length oracle, and not free to probe with).
        auth.charge_login_failure(session.session_id)
        raise CortexUIError(ErrorCode.AUTHENTICATION_FAILED)

    try:
        # AMD10-94 (`ISS-LIGHTLOGINLOAD-9.13.0-001`, mechanism (b) of that
        # row's own recon): `verify_owner_password()` runs a real Argon2id
        # hash (64 MiB memory cost x3 parallelism, per
        # `cortex.crypto.ARGON2_PARAMS`, reused verbatim by
        # `owner_identity.py`) PLUS a synchronous OS-keyring pepper read --
        # both genuinely CPU/IO-blocking, synchronous Python. Calling it
        # directly here, inline, stalled the WHOLE single-threaded asyncio
        # event loop for the hash's duration: every OTHER in-flight
        # coroutine on this process (another request, a health poll, an SSE
        # tick) was starved until this one call returned.
        #
        # AMD10-94 ROUND 1 (`SEC-ARGONOFFLOAD-9.13.0-P1-001` /
        # `-P2-001`, Megumi's 2026-09-26 @remediation-required review of
        # round 0's bare `asyncio.to_thread(...)` here): round 0 moved the
        # call off the event loop but left two gaps a genuinely slow verify
        # call exposes -- (P1) a client disconnect mid-verify could skip the
        # lockout bookkeeping below entirely (the awaiting coroutine's
        # `CancelledError` propagated straight out, before
        # `record_login_success`/`record_login_failure` ever ran); (P2) the
        # `is_login_locked_out` check above and the bookkeeping below had no
        # lock spanning them, so two concurrent requests on the SAME session
        # could both pass the check before either recorded a failure.
        # `verify_login_password_locked()` (see its own docstring and
        # `cortex_ui.service._verify_lockout`'s module docstring) closes
        # both: it serializes check -> verify -> record per session_id, and
        # shields the worker-thread call so the record call fires even if
        # this coroutine is cancelled first. Every OTHER existing security
        # semantic is unchanged: the rate-limit gate above (this is now a
        # SECOND, authoritative re-check, not a replacement for it), the
        # exception mapping below, the success bookkeeping/CSRF
        # issuance/cookie-set that follow, all stay exactly where they were,
        # in the SAME order, on the event-loop thread -- the callable either
        # returns `ok` (with `record_login_success`/`record_login_failure`
        # ALREADY called) or raises one of the same three exceptions, and
        # `await` re-raises/returns exactly as a direct call would.
        # `AuthService._conn()` opens a FRESH `sqlite3.Connection` per call
        # (verified: `conn_factory` is called once per credential operation,
        # never a connection shared across threads/calls) -- safe to run on
        # a worker thread for exactly that reason.
        ok = await retry_on_pepper_unavailable(
            lambda: auth.verify_login_password_locked(session.session_id, password), label="login"
        )
    except RetiredPageError:
        raise CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED) from None
    except LockedOutError:
        raise CortexUIError(ErrorCode.RATE_LIMITED) from None
    except (
        OwnerNotEnrolledError,
        OwnerVerifierCorruptError,
        OwnerKeyringPepperUnavailableError,
    ):
        # A genuine system-state failure, not a wrong-password guess -- the
        # WIRE-level code still never echoes which one occurred, but it is
        # NOT counted against the caller's own rate-limit budget for a
        # problem that is not their fault.
        raise CortexUIError(ErrorCode.INTERNAL_FAILURE) from None

    _require_pre_auth_session(request, auth, "login")  # the same answer whether or not the password was right
    if not ok:
        # record_login_failure already ran inside verify_login_password_locked.
        raise CortexUIError(ErrorCode.AUTHENTICATION_FAILED)

    # record_login_success already ran inside verify_login_password_locked.
    _require_room_for_a_session(auth)
    new_session = auth.promote_to_authenticated(session.session_id)
    if new_session is None:  # pragma: no cover - defensive, see _enroll's twin comment
        raise CortexUIError(ErrorCode.SESSION_EXPIRED)
    # Task T2.2 / synthesis decision D2: "rotation on login" -- issue
    # (never merely peek) a fresh CSRF token for the BRAND NEW authenticated
    # session id `promote_to_authenticated()` just minted. See this module's
    # own TASK T2.2 EXTENSION docstring note for the full rationale.
    authz: "AuthzService" = request.app.state.authz
    csrf_token = authz.issue_csrf_token(new_session.session_id)
    # ISS-OWNERPASSWORDRECOVERY-9.13.0-001 Phase 2 (USER Ruling 1; Nobara's
    # login-design ruling §6): computed AFTER promotion succeeds -- mirrors
    # `_enroll()`'s own ordering, where security-relevant response fields are
    # appended only once the login itself is already confirmed successful, so
    # a verdict-computation issue (fail-soft, D4) can only ever affect what is
    # ADDED to an already-successful login, never the login itself.
    # UNCONDITIONAL boolean (never omitted), matching `_enroll()`'s own
    # `keyring_pepper_used` precedent: the frontend renders a security claim
    # off this field, so an omitted field must never be indistinguishable
    # from "no reset happened". `reset_at`/`reset_event_id` are omitted
    # entirely (never `null`) when no notice is owed -- mirrors
    # `profile_revision`'s own "omitted entirely, never null" convention.
    # `resets_since_ack` (SEC-OWNERPWRESETNOTICE-9.13.0-P3-001, Megumi F1 /
    # R2 Ruling B) is UNCONDITIONAL, like `password_recently_reset` itself --
    # it is meaningful even when the notice does not fire (always `0` then).
    response_body: "dict[str, object]" = {"authenticated": True, "csrf_token": csrf_token}
    # AMD10-120 (`ISS-AUTHBOOTSTRAPLOOP-9.13.0-001`): this was a SECOND full
    # `store.connect()` plus a SIEM scan on the event-loop thread, after the
    # verify (which already runs off the loop, see above). It now runs on the
    # same dedicated pool. The session was promoted and the CSRF token issued
    # on the loop above, in the same order as before; the verdict only ADDS
    # fields to an already-successful login (and is fail-soft inside), so a
    # slow or failed read can never change whether the login succeeded.
    try:
        password_recently_reset, reset_at, reset_event_id, resets_since_ack = await run_argon2_offloaded(
            lambda: _login_reset_notice(auth, request)
        )
    except BaseException:
        # Cancelled or failed: the cookie is never sent, so this session would hold a place nobody can use.
        auth.invalidate_session(new_session.session_id)
        raise
    if auth.get_session(new_session.session_id) is None:
        raise CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED)  # a password change ended it meanwhile
    response_body["password_recently_reset"] = password_recently_reset
    if password_recently_reset and reset_at is not None:
        response_body["reset_at"] = reset_at
        if reset_event_id is not None:
            response_body["reset_event_id"] = reset_event_id
    response_body["resets_since_ack"] = resets_since_ack
    response = JSONResponse(response_body)
    _set_session_cookie(request, response, new_session.session_id, secure=_cookie_secure_for_request(request))
    return response


def _resolve_authenticated_session(request: Request) -> SessionRecord:
    """Shared resolution logic for `require_authenticated_session()` and
    `validate_authenticated_session()` (SEC-AUTH-9.13.0-001, Toji 2026-08-13
    audit finding SEC-001): looks up the live authenticated session for
    `request`'s cookie and raises the stable `SESSION_EXPIRED` /
    `AUTHENTICATION_REQUIRED` distinction identically either way. Deliberately
    does NOT touch the session -- callers decide, per their own call site's
    semantics, whether resolving a session also counts as the kind of
    activity that should slide the inactivity clock."""
    auth: AuthService = request.app.state.auth
    session_id = _session_id_from_request(request)
    session = auth.get_session(session_id)
    if session is None or session.stage != "authenticated":
        if session_id:
            raise CortexUIError(ErrorCode.SESSION_EXPIRED)
        raise CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED)
    return session


def require_authenticated_session(request: Request) -> SessionRecord:
    """Shared dependency-style helper for route modules whose OWN request
    represents genuine authenticated user action (UI-19's authorization
    gates, UI-22's job manager, UI-23's event stream connect) to reuse.
    Touches (slides) the session's inactivity window on every successful
    call, per governing Sec6.1's "expire after inactivity" (an actively-used
    session must not expire out from under continued legitimate use).

    NOT used by this module's own `/auth/status` route as of
    SEC-AUTH-9.13.0-001 (Toji 2026-08-13 audit finding SEC-001) -- a status
    poll is mere LIVENESS CHECKING, not user action, and touching here made
    the inactivity timeout unreachable for as long as a tab
    stayed open and kept polling. See `validate_authenticated_session()`
    for the read-only counterpart `/auth/status` uses instead."""
    session = _resolve_authenticated_session(request)
    auth: AuthService = request.app.state.auth
    auth.touch(session.session_id)
    return session


def validate_authenticated_session(request: Request) -> SessionRecord:
    """Read-only counterpart to `require_authenticated_session()`
    (SEC-AUTH-9.13.0-001, Toji 2026-08-13 audit finding SEC-001,
    Megumi-endorsed remediation shape): resolves and returns the live
    authenticated session for `request` WITHOUT sliding (touching) its
    inactivity window. Exists specifically for callers whose own request
    represents mere liveness checking, OR whose own gating logic needs to
    run BEFORE any mutation is committed -- this module's own `/auth/status`
    route (mere liveness checking), and, as of task A5.2-R
    (`SEC-CORTEXUI-9.13.0-059`, remediating Toji finding `SEC-001`),
    `/auth/continue`'s own Gate 0 (its later gates decide whether the
    request earns a touch at all; see `_continue()`'s own docstring). Every
    OTHER authenticated route (UI-19's authorization gates, UI-22's job
    manager, UI-23's event stream connect) MUST keep using
    `require_authenticated_session()` so real use continues to slide the
    inactivity window as governing Sec6.1 requires. Raises the identical
    `SESSION_EXPIRED` / `AUTHENTICATION_REQUIRED` distinction as
    `require_authenticated_session()`."""
    return _resolve_authenticated_session(request)


async def _apply_owner_pepper_state(payload: "dict[str, object]", auth: AuthService) -> None:
    """Amendment 6 / task A6.2 (`SEC-CORTEXUI-9.13.0-066`): stamps
    `keyring_pepper_used` onto a status-shaped response body, in place.

    Applied to ALL THREE status-shaped routes -- `/auth/status`,
    `/auth/continue`, `/auth/reauthenticate` -- not just the one the row
    names. That is deliberate and load-bearing, not scope creep: those three
    responses are contractually SHAPE-IDENTICAL (machine-checked by
    `tests/cortex_ui/test_auth.py::TestContinueRoute::
    test_continue_response_shape_matches_status_response_fields` and its
    `TestReauthentication` twin), precisely so a frontend can parse them with
    one reader. Adding the field to `/status` alone would have broken that
    invariant, and -- worse than the failing test -- would have let a client
    that swapped in a `/continue` payload silently LOSE a flag it was
    rendering a security notice from. The alternative, narrowing those two
    parity tests, would have been weakening a correct test to accommodate a
    change; the tests were right.

    Reads `control.db` fresh on every call (see
    `AuthService.owner_keyring_pepper_used()`'s own docstring for why a
    cached value would be right until the first restart and silently wrong
    forever after). Deliberately NOT folded into `session_status_fields()`,
    which is a pure in-memory projection of ONE SESSION and never opens the
    database -- this value is owner-scoped and durable, not session-scoped.
    """
    # ISS-AUTHLOOPRESIDUAL-9.13.0-001 (AMD10-152, Megumi AMD10-120 T2 question 5): `owner_keyring_pepper_used()` is a full
    # `store.connect()` plus a read. `/auth/status` is the session-liveness POLL, so doing it on the event loop charged
    # every poll (and every `/auth/continue` and `/auth/reauthenticate`) the whole connect. It now runs off the loop on the
    # STATUS lane's own small pool with a bounded wait (`_verify_lockout.run_status_read_offloaded`, ISS-STATUSPOLLLANE-
    # 9.13.0-P3-001, AMD10-152 round 2): round 1 put it behind the four-permit Argon2 semaphore and pool, so the liveness
    # poll could queue behind four hashes or a hung keyring worker with no bound. The connection is opened and closed inside
    # the worker; an exception propagates as it did inline; a timeout is `cortex_degraded`.
    payload["keyring_pepper_used"] = await run_status_read_offloaded(auth.owner_keyring_pepper_used)
    payload["revival_ticket"] = await _read_or_none(auth.revival_ticket)


async def _read_or_none(read: "Callable[[], str | None]") -> "str | None":
    """Only decides whether a tab can come back by itself after a restart, so a failed read never fails the request."""
    try:
        return await run_status_read_offloaded(read)
    except Exception as exc:  # noqa: BLE001 - logged by type, never surfaced
        log_fail_soft_exception_type("could not read the restart proof; a parked tab will not come back by itself", exc)
        return None


async def _status(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    session = validate_authenticated_session(request)
    # Task T2.2 / synthesis decision D2: "status returns-existing/issues-if-
    # absent" -- peek first (`get_csrf_token()`, non-mutating), and only
    # issue a new token when none exists yet. A repeated status poll must
    # return the SAME token every time it already has one, never silently
    # invalidate a token already in flight to the frontend (see this
    # module's own TASK T2.2 EXTENSION docstring note, and
    # `AuthzService.get_csrf_token()`'s own docstring).
    authz: "AuthzService" = request.app.state.authz
    csrf_token = authz.get_csrf_token(session.session_id)
    if csrf_token is None:
        csrf_token = authz.issue_csrf_token(session.session_id)
    # Amendment 5 / task A5.1 (Megumi's 2026-08-24 security design doc §3):
    # `session_status_fields()` reads-only -- see that method's own
    # docstring for the full non-touching argument. Merged into the SAME
    # response body `_status()` already returns; no new route, no new
    # request.
    payload = {"authenticated": True, "csrf_token": csrf_token}
    payload.update(auth.session_status_fields(session))
    await _apply_owner_pepper_state(payload, auth)
    validate_authenticated_session(request)  # the reads yield, and a session that ended meanwhile gets no ticket
    return JSONResponse(payload)


async def _continue(request: Request) -> JSONResponse:
    """Amendment 5 / task A5.2 (`POST /api/v1/auth/continue`), CORRECTED by
    task A5.2-R (v9.13.0, `SEC-CORTEXUI-9.13.0-059`): the ONE deliberately-
    touching path among Amendment 5's additions, re-gated so that touching
    is the LAST thing that happens, not the first. Governing design:
    Megumi's 2026-08-24 security design doc §4, `@approved`, superseded on
    this exact gate order by her 2026-08-25 combined SEC-001/UX-001
    reconciliation ruling (`.protocol-state/pending-appends/2026-08-25-
    megumi-toji-UX001-SEC001-reconciliation.md`, "Exact, implementable
    contract change for Yuuji" under Finding 1) -- responding to Toji's
    2026-08-24 audit finding `SEC-001` (CWE-352: a CSRF-rejected call could
    still slide the idle window because the OLD Gate 0 touched
    unconditionally, before CSRF was even checked). This docstring walks
    the CORRECTED gates in the exact order they run.

    Gate 0 -- resolve, READ-ONLY: `validate_authenticated_session()` (the
    same non-touching resolver `/auth/status` already uses) resolves the
    live authenticated session WITHOUT sliding its inactivity window. This
    is the one-line swap from the prior `require_authenticated_session()`
    that fixes SEC-001 -- everything downstream now runs against a session
    that has not yet been mutated in any way.

    Gate 1 -- CSRF: `/continue` is a `POST` that mutates session state
    (governing Sec6.3: "Mutations require CSRF protection."), so it calls
    into `authz.verify_csrf_token()` -- the SAME synchronizer check
    `authorize()` already enforces for `mutate`-and-stronger capability
    classes -- reading the candidate token from the `X-CSRF-Token` header
    (`_CSRF_HEADER_NAME`, deliberately duplicated from `authz.py`'s own
    constant -- see that constant's own comment). A missing or stale token
    raises `ErrorCode.CSRF_REJECTED`. Because Gate 0 above never touched the
    session, this rejection is now a TRUE no-op on `last_activity_at`, both
    deadlines, and CSRF token state -- not merely a numeric coincidence in
    a test fixture, but structurally, because no mutation has happened yet
    on any path that can still reach a rejection.

    Gate 2 -- absolute-ceiling check: computes `session_status_fields()`'s
    corrected `next_action` formula (see that method's own docstring for
    the UX-001 fix: `continue_available = absolute_remaining >
    idle_remaining`) on the STILL-UNTOUCHED session from Gate 0 -- this is
    now a genuine pre-touch evaluation, unlike the prior gate order, which
    evaluated it after an unconditional touch had already reset
    `idle_remaining` to a fresh window. If `next_action ==
    "continue_unavailable_absolute_ceiling"`, rejects with the EXISTING
    `ErrorCode.OPERATION_CONFLICT` -- reused, never a 21st taxonomy code
    (design §0/§4) -- disambiguated by ROUTE CONTEXT alone (this module's
    AMENDMENT 5, TASK A5.2 docstring section explains why no new
    response-body field is needed for this). Session state is STILL
    entirely untouched at this point on the reject path.

    Gate 3 (NEW, A5.2-R) -- the ONE atomic touch: only once every gate
    above has passed does `auth.touch(session.session_id)` run -- the
    single mutation this route ever performs, and the only path that can
    reach it is the path that survived Gates 0-2. `SessionRecord` is a
    plain mutable dataclass and `AuthService.get_session()` returns the
    SAME object reference held in the session store (confirmed by
    Megumi's reconciliation ruling), so this one call is sufficient -- no
    re-fetch needed.

    Success response: identical shape to `/status`'s -- but `fields` is
    recomputed via a SECOND `session_status_fields()` call, taken AFTER
    Gate 3's touch, so the response reports the genuinely-fresh post-touch
    deadlines rather than the pre-touch values Gate 2 evaluated (merged
    into the same `{"authenticated": True, "csrf_token": ...}` envelope
    `_status()` already returns) -- the frontend never needs a follow-up
    call to learn the freshly-rotated deadlines.
    """
    auth: AuthService = request.app.state.auth
    authz: "AuthzService" = request.app.state.authz

    # Gate 0: resolve READ-ONLY -- do NOT touch (SEC-001 fix).
    session = validate_authenticated_session(request)

    # Gate 1: CSRF. Session state is still untouched by construction.
    candidate_csrf = request.headers.get(_CSRF_HEADER_NAME)
    if not authz.verify_csrf_token(session.session_id, candidate_csrf):
        raise CortexUIError(ErrorCode.CSRF_REJECTED)

    # Gate 2: absolute-ceiling check, evaluated on the still-untouched
    # session (UX-001 fix: continue_available = absolute_remaining >
    # idle_remaining, inside session_status_fields()).
    if (
        auth.session_status_fields(session)["next_action"]
        == "continue_unavailable_absolute_ceiling"
    ):
        raise CortexUIError(ErrorCode.OPERATION_CONFLICT)

    # Gate 3 (NEW): the ONE atomic touch, only on the path that survived
    # every gate above.
    auth.touch(session.session_id)

    # Success: recompute fields AFTER the touch, so the response reports
    # the genuinely-fresh post-touch deadlines. Same returns-existing/
    # issues-if-absent CSRF discipline `_status()` already uses -- a
    # `/continue` call must not itself silently invalidate a token already
    # in flight to the frontend.
    fields = auth.session_status_fields(session)
    csrf_token = authz.get_csrf_token(session.session_id)
    if csrf_token is None:  # pragma: no cover - defensive; Gate 1 above
        # already required a VALID token to reach this point, so a token
        # must already exist for this session -- this branch is
        # unreachable in practice but fails safe (issues one) rather than
        # raising a bare KeyError-shaped surprise if it ever were.
        csrf_token = authz.issue_csrf_token(session.session_id)
    payload = {"authenticated": True, "csrf_token": csrf_token}
    payload.update(fields)
    await _apply_owner_pepper_state(payload, auth)
    validate_authenticated_session(request)  # as in `_status()`
    return JSONResponse(payload)


async def _logout(request: Request) -> JSONResponse:
    """AMENDMENT 5, TASK A5.6 (`SEC-001`, control id
    `SEC-CORTEXUI-9.13.0-067`): Megumi's 2026-08-24 security design doc
    §7, `@approved`. See module docstring's AMENDMENT 5, TASK A5.6
    section for the full rationale (why the CSRF gate is keyed on
    `session_id` presence rather than `_continue()`'s own stricter
    `validate_authenticated_session()` precondition, the disclosed
    pre-auth-session consequence, and the frontend-caller finding).

    Gate order: (1) resolve `session_id` from the cookie (unchanged --
    `_session_id_from_request`, never touches anything); (2) IF a cookie
    is present, verify `X-CSRF-Token` via
    `authz.verify_csrf_token(session_id, candidate)` -- missing or wrong
    raises `ErrorCode.CSRF_REJECTED` (an EXISTING code, reused from
    `_continue()`'s own Gate 1) and NOTHING is touched: no marker, no
    tombstone consumption, no CSRF-token clear, no session invalidation,
    no cookie clear -- the session remains exactly as live as before the
    call (mandated test 2, design §7). (3) On success (or no cookie at
    all -- pre-existing, unchanged no-op path): `auth.mark_signed_out(
    session_id)` FIRST (design §7's own ordering: "before invalidating"),
    THEN `auth.consume_reauth_tombstone(session_id)` (A5.6-R remediation,
    `SEC-CORTEXUI-9.13.0-067`, Megumi's 2026-08-25 re-review finding §3:
    closes a gap in design §7 itself -- a deliberate sign-out must
    unconditionally foreclose ANY reauth grace window open for this
    session id, including one created by an earlier, unrelated eviction
    such as a second tab's `/status` poll after this session
    idle/absolute-expired but before this logout call arrived; a harmless
    no-op if no tombstone exists), THEN `authz.clear_csrf_token(
    session_id)` (Task T2.2 / synthesis decision D2, unchanged), THEN
    `auth.invalidate_session(session_id)` (unchanged), THEN clear the
    cookie (unchanged)."""
    auth: AuthService = request.app.state.auth
    authz: "AuthzService" = request.app.state.authz
    session_id = _session_id_from_request(request)
    if session_id:
        candidate_csrf = request.headers.get(_CSRF_HEADER_NAME)
        if not authz.verify_csrf_token(session_id, candidate_csrf):
            raise CortexUIError(ErrorCode.CSRF_REJECTED)
        # AMENDMENT 5, TASK A5.6 (design §7): setdefault the signed-out
        # marker BEFORE invalidating, keyed by the OLD session id.
        auth.mark_signed_out(session_id)
        # A5.6-R remediation (SEC-CORTEXUI-9.13.0-067, Megumi's 2026-08-25
        # review §3): also consume any PRE-EXISTING reauth tombstone for
        # this session id. Without this, a tombstone created by an
        # unrelated earlier eviction (e.g. a second tab's `/status` poll)
        # would outlive this deliberate sign-out, and `/reauth-status`
        # would keep reporting `{reauth_available: true}` even though the
        # user just explicitly signed out -- exactly the outcome design
        # §7's closing sentence forbids. Harmless no-op if absent.
        auth.consume_reauth_tombstone(session_id)
        # Task T2.2 / synthesis decision D2: "clear_csrf_token() verified on
        # logout/session death" -- cleared BEFORE the session itself is
        # invalidated (order is immaterial to correctness here, since
        # `clear_csrf_token()` is keyed by session_id and a no-op if absent,
        # but matches this route's own existing "resolve id, then act"
        # shape).
        authz.clear_csrf_token(session_id)
        # ISS-STEPUPNOCHANNEL-9.13.0-001 / SEC-CORTEXUISTEPUP-9.13.0-001
        # (Megumi's threat model, T6): also clear any still-armed terminal
        # step-up confirmation for this session id -- a deliberate sign-out
        # must never leave an armed confirmation behind for a subsequent
        # login to inherit. Harmless no-op if never armed, matching every
        # other clear-on-logout call in this same block.
        authz.clear_step_up_confirmation(session_id)
    auth.invalidate_session(session_id)
    response = JSONResponse({"authenticated": False})
    _clear_session_cookie(request, response)
    return response


async def _step_up_submit(request: Request) -> JSONResponse:
    """POST /api/v1/auth/step-up (`ISS-STEPUPNOCHANNEL-9.13.0-001` /
    `SEC-CORTEXUISTEPUP-9.13.0-001`, Inumaki's wiring contract Part 1 +
    Megumi's Tier-3 threat model, security-authoritative doc): the ONE HTTP
    path that redeems the launcher-printed terminal step-up code, arming
    the caller's OWN authenticated session's step-up gate
    (`authz.py::authorize()`'s Gate 2) for a subsequent destructive/
    break_glass action. Deliberately a BESPOKE handler -- like `_continue()`
    and `_logout()` above -- rather than routed through the generic
    `authorize(..., facade_fn=...)` dispatcher: there is no facade function
    for "redeem a step-up code", since this route mutates `AuthzService`'s
    own auth-substrate state directly, exactly like those two siblings.

    Gate order (checklist item 2, threat-model doc):
      (a) resolve the authenticated session READ-ONLY, from the cookie
          ONLY -- `validate_authenticated_session()`, mirroring
          `_continue()`'s own SEC-001 discipline so a rejection below is a
          TRUE no-op on session/attempt state. There is no `session_id`
          field anywhere on this route's accepted body shape (T5) -- a
          crafted body naming a different session id is never read, let
          alone armed.
      (b) CSRF, via the SAME `authz.verify_csrf_token()` every other
          mutate-or-stronger route uses -- BEFORE any attempt-counter
          increment or code comparison (T8): a CSRF-rejected probe never
          consumes the legitimate owner's own rate-limit budget.
      (c) per-session rate limit (`is_step_up_code_locked_out()`, T1) --
          independent counter, own dict, own state.
      (d) `code` field type-checked (missing/non-string -> VALIDATION_
          FAILED, never counted as a guess -- mirrors (b)'s "a malformed
          probe is not a guessing attempt" reasoning); then constant-time
          compared via `authz.submit_step_up_code()` (TTL-checked,
          global-single-use, T2/T3).
      (e) only on full success: the session's armed flag is set (T4) and
          the response confirms it; on failure, the attempt is recorded
          (T1) and the response is the SAME uniform `STEP_UP_REQUIRED`
          whether the code was wrong, expired, already-consumed, or never
          registered at all -- no oracle (mirrors `_login()`'s own
          "uniform failure, no field-level signal leakage" discipline).
    """
    authz: "AuthzService" = request.app.state.authz

    # Gate (a): resolve READ-ONLY -- do NOT touch (mirrors _continue()'s
    # SEC-001 fix). Session id comes from the cookie alone.
    session = validate_authenticated_session(request)

    # Gate (b): CSRF, before any attempt-counter increment or code compare.
    candidate_csrf = request.headers.get(_CSRF_HEADER_NAME)
    if not authz.verify_csrf_token(session.session_id, candidate_csrf):
        raise CortexUIError(ErrorCode.CSRF_REJECTED)

    # Gate (c): per-session rate limit -- independent counter (T1).
    if authz.is_step_up_code_locked_out(session.session_id):
        raise CortexUIError(ErrorCode.RATE_LIMITED)

    body = await _read_json_body(request)
    code = body.get("code")
    if not isinstance(code, str):
        # Malformed/missing field -- NOT counted against the rate-limit
        # budget (same reasoning as the CSRF gate above: a shape probe is
        # not a guessing attempt). Deliberately no length/charset
        # pre-validation beyond "is a string" -- the comparison itself
        # naturally rejects any wrong value; validating shape further
        # would only leak a shape oracle for no benefit.
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="code is required")

    # The body read yields: sign-out, expiry or a lockout can land meanwhile. Repeat gates (a) to (c), with no
    # await before the compare, so a dead session can neither spend the code nor leave a counter behind.
    session = validate_authenticated_session(request)
    if not authz.verify_csrf_token(session.session_id, candidate_csrf):
        raise CortexUIError(ErrorCode.CSRF_REJECTED)
    if authz.is_step_up_code_locked_out(session.session_id):
        raise CortexUIError(ErrorCode.RATE_LIMITED)

    # Gate (d)/(e): constant-time compare, TTL-checked, globally single-use.
    if authz.submit_step_up_code(session.session_id, code):
        authz.record_step_up_code_success(session.session_id)
        return JSONResponse({"step_up_confirmed": True})

    authz.record_step_up_code_failure(session.session_id)
    # Uniform failure code for every "the code was wrong" reason (wrong /
    # expired / already-consumed / never-issued) -- no oracle.
    raise CortexUIError(ErrorCode.STEP_UP_REQUIRED)


async def _reauthenticate(request: Request) -> JSONResponse:
    """Amendment 5 / task A5.3 (`POST /api/v1/auth/reauthenticate`),
    Megumi's 2026-08-24 security design doc §5.3, `@approved`. The direct
    fix for Toji finding `IMPL-001` (HIGH): unlike `_login()`, this route
    is reachable by a caller whose session has ALREADY expired -- the
    cookie it reads (`_session_id_from_request`) is the OLD, now-dead
    session id, correlated against `_reauth_tombstones` rather than
    `_sessions`. See module docstring's AMENDMENT 5, TASK A5.3 section for
    the full gate-order rationale; this docstring lists the gates in the
    exact order they run.

    Gate 0 -- tombstone lookup: `auth.get_reauth_tombstone(old_session_id)`.
    `None` (no cookie, no tombstone, or the grace window has elapsed) ->
    `ErrorCode.AUTHENTICATION_REQUIRED` -- the SAME code
    `_require_pre_auth_session()` already uses for "nothing recognizable
    to work with," reused rather than a new one.

    Gate 1 -- reauth rate limit: `auth.is_reauth_locked_out(old_session_id)`
    -> `ErrorCode.RATE_LIMITED` if locked out. An INDEPENDENT counter from
    `/auth/login`'s own lockout (see `is_reauth_locked_out()`'s own
    docstring).

    Gate 2 -- credential verification: `auth.verify_owner_password(
    password)`, the SAME delegation `_login()` uses, with the SAME
    three-exception -> `ErrorCode.INTERNAL_FAILURE` mapping, verbatim (a
    genuine system-state failure is never counted against this session's
    own reauth rate-limit budget, exactly like `_login()`'s own reasoning
    for the identical three exceptions). A missing/malformed password
    field is treated uniformly with a wrong one (mirrors `_login()`'s own
    "no field-level signal leakage" reasoning) -- both record a failure
    and raise `ErrorCode.AUTHENTICATION_FAILED`, and NEITHER consumes the
    tombstone (design §5.3 item 4: "Tombstone is NOT consumed on a failed
    attempt").

    Gate 3 (success only) -- the ONE mutation this route performs:
    `auth.record_reauth_success()` (clears this old session's own failure
    history), `auth.consume_reauth_tombstone()` (single-use, DELETES the
    tombstone), `auth._mint_authenticated_session()` (a BRAND-NEW
    authenticated session -- no pre-auth record exists to pop from),
    `authz.issue_csrf_token()` (rotation, matching login's own "always
    issue, never peek" discipline). Response: the full `/status`-shape
    success body (same `{"authenticated": True, "csrf_token": ...,
    **session_status_fields(...)}` envelope `_status()`/`_continue()`
    already return), with the NEW session cookie set.

    Deliberately NO CSRF header check on this route -- see module
    docstring's AMENDMENT 5, TASK A5.3 section for why this mirrors
    `_login()`'s own precedent (no session-bound CSRF token can exist yet
    for a caller with no live session; the Host/Origin/Sec-Fetch-Site gate
    is the actual defense here)."""
    auth: AuthService = request.app.state.auth
    authz: "AuthzService" = request.app.state.authz
    old_session_id = _session_id_from_request(request)

    tombstone = auth.get_reauth_tombstone(old_session_id) if old_session_id else None
    if tombstone is None:
        raise CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED)

    if auth.is_reauth_locked_out(old_session_id):
        raise CortexUIError(ErrorCode.RATE_LIMITED)

    body = await _read_json_body(request)
    password = body.get("password")
    def _require_same_window() -> None:
        if auth.get_reauth_tombstone(old_session_id) is not tombstone:
            raise CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED)

    def _refusal(code: ErrorCode) -> CortexUIError:
        # A record that has used up its guesses answers like one that is gone.
        if auth.get_reauth_tombstone(old_session_id) is None:
            return CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED)
        return CortexUIError(code)

    _require_same_window()
    if not isinstance(password, str) or not password:
        auth.charge_reauth_failure(old_session_id)
        raise _refusal(ErrorCode.AUTHENTICATION_FAILED)
    if password_exceeds_cap(password):
        # SEC-AUTHINPUTBOUND-9.13.0-P3-001 (AMD10-152): same uniform, counted failure as `_login()`'s over-cap branch.
        auth.charge_reauth_failure(old_session_id)
        raise _refusal(ErrorCode.AUTHENTICATION_FAILED)

    try:
        # AMD10-94: SAME off-event-loop move as `_login()`'s identically-
        # shaped call above -- see that call site's own comment for the
        # full rationale (verbatim-reused here, never a second, potentially-
        # divergent explanation for the same fix).
        #
        # AMD10-94 ROUND 1 (`SEC-ARGONOFFLOAD-9.13.0-P1-001` / `-P2-001`):
        # SAME cancellation-safe, per-`old_session_id`-serialized wrapper as
        # `_login()`'s own round-1 fix above -- see
        # `verify_reauth_password_locked()`'s own docstring and
        # `cortex_ui.service._verify_lockout`'s module docstring for the
        # full rationale (verbatim-reused, never re-explained divergently).
        # `record_reauth_success`/`record_reauth_failure` are now called
        # INSIDE this wrapper, not separately below.
        ok = await retry_on_pepper_unavailable(
            lambda: auth.verify_reauth_password_locked(old_session_id, password), label="reauthenticate"
        )
    except RetiredPageError:
        raise CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED) from None
    except LockedOutError:
        raise _refusal(ErrorCode.RATE_LIMITED) from None
    except (
        OwnerNotEnrolledError,
        OwnerVerifierCorruptError,
        OwnerKeyringPepperUnavailableError,
    ):
        raise CortexUIError(ErrorCode.INTERNAL_FAILURE) from None

    _require_same_window()  # the same answer whether or not the password was right
    if not ok:
        # record_reauth_failure already ran inside verify_reauth_password_locked.
        raise CortexUIError(ErrorCode.AUTHENTICATION_FAILED)

    # Finish the status read before consuming the one-time grant, so a
    # transient failure leaves the same cookie eligible for retry.
    pepper_state: dict[str, object] = {}
    try:
        await _apply_owner_pepper_state(pepper_state, auth)
    except Exception:
        _require_same_window()  # a window that has gone answers as gone, not with the read's own error
        raise

    # Password verification and the status read yield to the event loop.
    # In one synchronous step, require and consume the same live tombstone.
    # The room check comes first because it clears out ended sessions, which
    # can drop this very tombstone.
    has_room = auth.has_room_for_a_session()
    _require_same_window()
    if not has_room:
        raise _too_many_sessions()  # before the one-time grant is used up
    auth.consume_reauth_tombstone(old_session_id)
    new_session = auth._mint_authenticated_session()
    csrf_token = authz.issue_csrf_token(new_session.session_id)
    payload = {"authenticated": True, "csrf_token": csrf_token}
    payload.update(auth.session_status_fields(new_session))
    payload.update(pepper_state)
    response = JSONResponse(payload)
    _set_session_cookie(request, response, new_session.session_id, secure=_cookie_secure_for_request(request))
    return response


async def _reauth_status(request: Request) -> JSONResponse:
    """Amendment 5 / task A5.3 (`GET /api/v1/auth/reauth-status`), Megumi's
    2026-08-24 security design doc §5.4, `@approved`. ALWAYS 200,
    non-mutating, UNAUTHENTICATED-REACHABLE by design -- see module
    docstring's AMENDMENT 5, TASK A5.3 section for the full rationale
    (deliberately outside the generic `CortexUIError` envelope; this is
    the ONE `auth.py` route whose success body needs a shape the closed
    taxonomy has no code for). Never raises `CortexUIError` -- every
    branch below returns a 200 `JSONResponse` directly.

    Check order (design §5.4, exact): (1) a live tombstone -> `{true,
    tombstone.reason}`; (2) a live signed-out marker -> `{false,
    "signed_out"}`; (3) neither (including no cookie at all) -> `{false,
    "no_record"}`. This is the direct answer `SessionExpiredModal` needs
    BEFORE rendering a password form -- `IMPL-001`'s core defect was
    rendering that form unconditionally and letting a doomed `login()`
    call fail; this route lets the caller check first."""
    auth: AuthService = request.app.state.auth
    session_id = _session_id_from_request(request)
    if session_id:
        tombstone = auth.get_reauth_tombstone(session_id)
        if tombstone is not None:
            return JSONResponse({"reauth_available": True, "reason": tombstone.reason})
        marker = auth.get_signed_out_marker(session_id)
        if marker is not None:
            return JSONResponse({"reauth_available": False, "reason": "signed_out"})
    return JSONResponse({"reauth_available": False, "reason": "no_record"})


async def _revive(request: Request) -> JSONResponse:
    """Amendment 5 / task A5.4 (`POST /api/v1/auth/rejoin`), Megumi's
    2026-08-24 security design doc Sec6 (6.1-6.3), `@approved`. The direct
    fix for Toji finding `DESIGN-001` -- see module docstring's AMENDMENT
    5, TASK A5.4 section for the full rationale (why POST not GET, why no
    CSRF header, why the custom header is a second CORS-preflight defense
    layer, and the launcher/frontend halves of this same fix). This
    docstring lists the gate in the exact (single) step it runs.

    UNAUTHENTICATED-REACHABLE by design, matching `/auth/reauth-status`'s
    own reasoning: a parked/dead-server tab has no live session to
    present, and the whole point of this route is answering "should this
    tab reconnect" for exactly that caller. Never raises `CortexUIError` --
    every branch returns a 200 `JSONResponse` directly (no failure
    condition exists for this route: an absent/wrong header is simply
    "different process," never an error).

    Gate (the entire route): the caller-supplied `X-Cortex-UI-Last-
    Process-Id` header (absent -> empty string, per design Sec6.2:
    "Different (or header absent) -> a genuine new process") is compared
    against `auth.process_instance_id`. This is NOT a secret-vs-secret
    comparison -- `process_instance_id` is already disclosed to every
    currently-authenticated tab via `/auth/status`'s own extended shape
    (A5.1) -- so a plain `==` is used, not `hmac.compare_digest`; nothing
    in this route's confidentiality model depends on hiding
    `process_instance_id` itself (design Sec6.2 draws this same
    distinction: the CONFIDENTIALITY requirement below applies to
    `bootstrap_fragment`, never to the process id).

    EQUAL -> `{"same_process": true}`: the caller's probe reached the SAME
    still-running process it last knew -- a transient network blip that
    self-healed, not a restart. The caller's own reload is safe here,
    exactly as the pre-this-task blind reload always was for this one
    case; nothing else changes.

    NOT EQUAL -> a genuine new process. The header is a `revival_ticket`
    (`<process id>.<install proof>`, from the status responses of a signed-in
    tab). Without the proof of THIS install's owner record the answer is a null
    fragment: another project's parked tab, a client that was never signed in,
    and an install with no owner yet all get nothing
    (ISS-REVIVEFIRSTCALLER-9.13.0-P3-001). v9.13.0 answered at `/auth/revive`
    and gave its link to any caller. This route has its own name so that a
    page that needs the proof checked never asks a server that doesn't check it. With it, `auth.claim_pending_bootstrap_
    fragment()` is consulted (single-claim; see that method's own
    docstring for the CONFIDENTIALITY/INDISTINGUISHABILITY requirement --
    `bootstrap_fragment: null` must be timing- and shape-indistinguishable
    regardless of WHY it is null: already-claimed vs. expired vs.
    never-issued vs. already-consumed -- a direct extension of Nobara's
    own generic-`grant-rejected`-copy requirement to this new claim path,
    per design Sec6.2's closing paragraph). Response:
    `{"same_process": false, "bootstrap_fragment": <fragment-or-None>}`."""
    auth: AuthService = request.app.state.auth
    candidate_process_id, _dot, proof = (request.headers.get(_PROCESS_ID_HEADER_NAME) or "").partition(".")
    if candidate_process_id == auth.process_instance_id:
        return JSONResponse({"same_process": True})
    # The port can now belong to another project, or to one with no owner yet, where the link would let the caller set
    # the first password. So the link goes only to a tab that was signed in to this same install.
    generation = auth.credential_generation
    expected = await _read_or_none(auth.revival_proof) if proof else None
    if generation != auth.credential_generation:
        expected = None  # the password changed during the read, so this proof may be the old one
    fragment = None
    if expected is not None and hmac.compare_digest(proof.encode("utf-8", errors="surrogateescape"), expected.encode()):
        fragment = auth.claim_pending_bootstrap_fragment()
    return JSONResponse({"same_process": False, "bootstrap_fragment": fragment})


async def _reopen_bootstrap(request: Request) -> JSONResponse:
    """Amendment 5 / task A5.5 (`POST /api/v1/auth/bootstrap/reopen`),
    Megumi's 2026-08-24 plan-review-and-reopen-design doc TASK 2, `@approved`
    -- USER decision D10, "on-demand reopen." CLI-ONLY: authenticated via
    the OWNER-ONLY-PERMISSIONED reopen-secret file
    `cortex_ui.launcher._write_reopen_secret()` writes at process start
    (design §1) -- the SAME filesystem-is-the-trust-boundary precedent
    `--show-stepup`'s secret-delivery channel already relies on. Never
    session/CSRF-gated -- see `_REOPEN_SECRET_HEADER_NAME`'s own comment for
    why a header-borne shared secret is the correct mechanism here.

    Gate 0 -- rate limit (checked FIRST, same ordering discipline as
    `_reauthenticate()`'s own Gate 1-before-Gate-2: a caller already locked
    out never burns a fresh comparison attempt): `auth.is_reopen_locked_out()`
    -> `ErrorCode.RATE_LIMITED` if locked out. GLOBALLY scoped (design §4) --
    there is no session/old-session-id correlator for this route.

    Gate 1 -- credential verification: `auth.reopen_secret is None` (never
    configured -- e.g. a raw `AuthService` with no launcher wiring, or a
    fresh/restarted instance that never inherited a prior process's secret,
    design §8 mandated test 6) is checked BEFORE the constant-time compare,
    the SAME "nothing to compare against" early-return discipline
    `exchange_bootstrap_token()` already applies to its own `record is None`
    branch. A missing header resolves to `""` (never crashes on `.encode()`).
    Constant-time compared (`hmac.compare_digest`, never `==`) against the
    real secret -- this is NOT a `process_instance_id`-style disclosed-value
    comparison; the reopen secret is exactly as sensitive as the bootstrap
    token itself. A missing/wrong secret -> `auth.record_reopen_failure()`,
    then `ErrorCode.AUTHENTICATION_REQUIRED` -- matching
    `_require_pre_auth_session()`'s own established reuse of that code for
    "nothing recognizable to work with" (design §4). Zero side effects on
    failure: the pending bootstrap grant (if any) is left completely
    untouched (design §8 mandated test 1).

    Gate 2 (success only) -- the ONE mutation this route performs:
    `auth.record_reopen_success()` (clears the global failure history),
    `auth.reopen_bootstrap_grant()` (design §2's atomic invalidate-then-mint
    -- never weakens the single-use bootstrap gate). Response: `{"token":
    <the fresh raw bootstrap token>}` -- never a URL/fragment; the CLI
    caller already knows its own host/port and builds the one-time URL
    itself (`cortex_ui.launcher.bootstrap_url()`).

    Inherits, rather than bypasses, the outermost existing
    Host/Origin/Sec-Fetch-Site gate (`http_security.py`, ASGI-layer, runs on
    EVERY request before this handler is ever reached) -- design §8 mandated
    test 9 confirms inheritance directly. Passing that gate is the CALLER's
    job: `cortex_ui.launcher._reopen_request()` now sends an honest `Origin`
    header matching `build_security_policy()`'s `allowed_origin`
    (`BUG-REOPENCSRF-9.13.0-001`, A13-3 fix, 2026-09-06) -- before that fix,
    this route's ONLY legitimate caller failed this gate on every call."""
    auth: AuthService = request.app.state.auth
    if auth.is_reopen_locked_out():
        raise CortexUIError(ErrorCode.RATE_LIMITED)

    candidate = request.headers.get(_REOPEN_SECRET_HEADER_NAME) or ""
    expected = auth.reopen_secret
    if expected is None or not hmac.compare_digest(
        candidate.encode("utf-8", errors="surrogateescape"),
        expected.encode("utf-8", errors="surrogateescape"),
    ):
        auth.record_reopen_failure()
        raise CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED)

    auth.record_reopen_success()
    token = auth.reopen_bootstrap_grant()
    return JSONResponse({"token": token})


async def _reopen_step_up(request: Request) -> JSONResponse:
    """Amendment 18 / task A18-2 (`POST /api/v1/auth/step-up/reopen`,
    `ISS-CORTEXUISTEPUPUX-9.13.0-001` re-mint half, Nobara's 2026-09-15 UX
    ruling §3a item 3, Megumi's same-day review "@approved-with-conditions",
    train row A18-2). Mints a FRESH terminal step-up code against THIS
    already-running instance, with NO restart -- the fix for "must restart
    to re-mint, which re-triggers indexing," the defect's own stated root
    cause (`ISS-CORTEXUISTEPUPUX-9.13.0-001`'s original complaint).

    Authenticated and rate-limited EXACTLY like its sibling
    `_reopen_bootstrap()` above -- same owner-only reopen-secret file, same
    `_REOPEN_SECRET_HEADER_NAME` header, same constant-time compare, and
    CRITICALLY, per M-cond 3, the SAME `auth.is_reopen_locked_out()` /
    `auth.record_reopen_success()` / `auth.record_reopen_failure()` counter
    object -- not an independently-scoped one. Minting a fresh step-up code
    and minting a fresh bootstrap grant are both, at bottom, "a guess
    against `reopen_secret`," and a second, parallel counter would double
    the effective guess budget against that one underlying secret for no
    benefit (Megumi's 2026-09-15 review, Item 3, first sub-question).

    On success, delegates the ENTIRE mint -- generation, `AuthzService`
    registration (including a fresh `on_consumed` self-healing callback,
    M-cond 1's discipline applied identically to a re-minted code), and
    on-disk delivery-file persistence -- to
    `authz.reopen_step_up_code()`, which calls back into
    `cortex_ui.launcher._post_ready()`'s own injected hook (see that
    method's own docstring for why this indirection exists: THIS module
    cannot import `cortex_ui.launcher` at all -- see module docstring's
    BOOTSTRAP TOKEN OWNERSHIP SPLIT section for the one-directional
    `launcher.py -> service.app -> auth.py` import chain). `auth.py` itself
    never touches the delivery file or `AuthzService`'s step-up internals
    directly -- it only reads the `(code, expires_at)` pair the hook
    returns and reports it.

    `authz.reopen_step_up_code()` returning `None` (no live launcher wiring
    -- a raw app under test, or a request that somehow arrives before
    `_post_ready()` has run) OR raising ANY exception is mapped to a single,
    generic `ErrorCode.INTERNAL_FAILURE` -- never a crash, never disclosing
    which specific precondition failed (matches `authorize()`'s own
    "a system fault is not a guessing attempt... never a raw exception"
    posture for genuine system-state failures).

    Response: `{"step_up_code": <fresh code>, "expires_at": <epoch
    seconds>}` -- deliberately a DIFFERENT shape from `_reopen_bootstrap()`'s
    `{"token": ...}`; kept as its OWN dedicated route rather than folded
    into the bootstrap-reopen response for exactly that reason (design
    decision 1, this row's own implementation record).

    `SEC-CORTEXUI-9.13.0-P3-020` (disclosed, accepted residual -- Megumi's
    2026-09-15 design-stage review, Item 3's "real new finding," M-cond 5):
    this route makes possessing `reopen_secret` ALONE sufficient to obtain a
    fresh destructive-action-gate step-up code, for the full remaining
    process lifetime -- previously `reopen_secret` only ever granted a
    fresh BOOTSTRAP token (ordinary session power), never destructive-gate
    arming, which required the separately-timed, separately-lived step-up
    secret. Accepted, not closed, in this deployment shape (both secrets
    already live in the same owner-only directory on the same OS user) --
    see the review for the full architectural-vs-practical distinction. NOT
    a reason to relax M-cond 3's shared-counter requirement above; this id
    stays at its minted `P3` severity because the shared-counter condition
    IS satisfied by this implementation (see this row's own implementation
    record, design decision 2) -- if a FUTURE change ever gives this route
    its own independent rate-limit budget, the id's severity must be
    revisited (P3 -> possible P2) before shipping, per the plan row's own
    M-cond 5 text.

    Inherits, rather than bypasses, the outermost Host/Origin/Sec-Fetch-Site
    gate (`http_security.py`, ASGI-layer, runs on EVERY request before this
    handler is ever reached) -- no per-route opt-in needed, exactly like
    `_reopen_bootstrap()` above."""
    auth: AuthService = request.app.state.auth
    if auth.is_reopen_locked_out():
        raise CortexUIError(ErrorCode.RATE_LIMITED)

    candidate = request.headers.get(_REOPEN_SECRET_HEADER_NAME) or ""
    expected = auth.reopen_secret
    if expected is None or not hmac.compare_digest(
        candidate.encode("utf-8", errors="surrogateescape"),
        expected.encode("utf-8", errors="surrogateescape"),
    ):
        auth.record_reopen_failure()
        raise CortexUIError(ErrorCode.AUTHENTICATION_REQUIRED)

    auth.record_reopen_success()

    authz: "AuthzService" = request.app.state.authz
    try:
        result = authz.reopen_step_up_code()
    except Exception:  # noqa: BLE001 - mapped to a stable code below, never left raw
        result = None
    if result is None:
        raise CortexUIError(ErrorCode.INTERNAL_FAILURE)
    step_up_code, expires_at = result
    return JSONResponse({"step_up_code": step_up_code, "expires_at": expires_at})


def auth_routes() -> "list[Route]":
    """The auth route set this module contributes to `create_app()`.
    Deliberately a plain function returning `Route` objects (matching
    `cortex_ui.service.app.create_app()`'s own `routes = [...]` list-literal
    style) rather than a Starlette sub-`Router`/mount -- Phase 3's later API
    shell tasks (UI-19..UI-24) can compose these into the same flat list
    `app.py` already builds for `/api/v1/health`."""
    return [
        Route("/api/v1/auth/bootstrap", _bootstrap_exchange, methods=["POST"]),
        Route("/api/v1/auth/enroll", _enroll, methods=["POST"]),
        Route("/api/v1/auth/login", _login, methods=["POST"]),
        Route("/api/v1/auth/logout", _logout, methods=["POST"]),
        Route("/api/v1/auth/step-up", _step_up_submit, methods=["POST"]),
        Route("/api/v1/auth/status", _status, methods=["GET"]),
        Route("/api/v1/auth/continue", _continue, methods=["POST"]),
        Route("/api/v1/auth/reauthenticate", _reauthenticate, methods=["POST"]),
        Route("/api/v1/auth/reauth-status", _reauth_status, methods=["GET"]),
        Route("/api/v1/auth/rejoin", _revive, methods=["POST"]),
        Route("/api/v1/auth/bootstrap/reopen", _reopen_bootstrap, methods=["POST"]),
        Route("/api/v1/auth/step-up/reopen", _reopen_step_up, methods=["POST"]),
    ]
