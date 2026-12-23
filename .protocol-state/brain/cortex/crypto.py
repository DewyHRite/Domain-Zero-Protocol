"""Cortex encryption-at-rest key management + connection factory (v9.8.0,
PLAN-CORTEX-ENC-001). Imported lazily by store.py only when encryption is enabled,
so the optional deps (sqlcipher3, argon2-cffi, keyring) are not required by default.
"""
from __future__ import annotations
import base64
import binascii
import os
import re
import stat
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

from .errors import CortexKeyUnavailableError, DependencyError  # re-exported + raised by resolve_key

ARGON2_PARAMS = {"memory_cost": 65536, "time_cost": 3, "parallelism": 1, "hash_len": 32}
SALT_FILENAME = "brain.db.salt"
KEYRING_SERVICE = "dzp-cortex"

# AMD10-140 Part B2 (ISS-KEYRINGSHAREDSLOT-9.13.0-001, USER ruling "own slot per pepper"): each NEW owner-verifier
# pepper is stored under its OWN keyring service, `OWNER_PEPPER_SERVICE_PREFIX + <ref>` with username `<ref>`, never
# in the shared `KEYRING_SERVICE`. The Windows keyring backend keeps ONE credential under the bare service name and
# shuffles the previous one to `<user>@<service>` on every set_password as three separate, unlocked credential calls;
# two processes setting different accounts under one service at the same moment silently lose an entry (measured: 33
# of 35 overlapping trials). A credential that is alone in its service never takes part in that shuffle. Reads try the
# new service first and fall back to the old `(KEYRING_SERVICE, ref)` location, so a pepper stored the old way is
# still found; nothing is migrated, rewritten or deleted. The refs are the opaque tokens `owner_identity` mints
# (`owner-pepper-<32 lower-case hex>`); every other account (encryption keys, capability probes) keeps the shared
# service. The other writers into the shared service are a known follow-up, deliberately not widened here.
OWNER_PEPPER_SERVICE_PREFIX = "dzp-cortex-owner-pepper-"
_OWNER_PEPPER_ACCOUNT_RE = re.compile(r"owner-pepper-[0-9a-f]{32}")  # used with fullmatch: `$` would accept a trailing newline


def load_or_create_salt(data_dir: str | Path) -> bytes:
    """Return the 16-byte KDF salt, creating it once as a 0600 sidecar.
    Stored OUTSIDE the encrypted DB (needed before the DB can be opened).

    SEC-CORTEX-ENC-001 (v9.8.0): atomic creation via O_EXCL so the file is
    never visible to other OS users with less-restrictive permissions between
    creation and chmod.  If a concurrent process wins the race (FileExistsError),
    fall back to reading the existing salt.

    C2-2 (v9.9.1, RISK-ENC-003 P3 residual #2): on Windows, 0o600 (passed to
    os.open above) sets no NTFS ACL — the salt file remains readable by any
    account with filesystem access to the containing directory.  Immediately
    after creating the file, ``_harden_windows_acl`` restricts the ACL to the
    current user only (fail-soft; never blocks brain operation).
    """
    path = Path(data_dir) / SALT_FILENAME
    if path.exists():
        return path.read_bytes()
    salt = os.urandom(16)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(str(path), flags, 0o600)
        try:
            os.write(fd, salt)
        finally:
            os.close(fd)
    except FileExistsError:
        # Another process created the salt file between our exists() check and
        # our O_EXCL open — read the winner's salt instead.
        return path.read_bytes()
    _harden_windows_acl(path)
    return salt


def _harden_windows_acl(path: Path, *, is_dir: bool = False) -> None:
    """Best-effort Windows ACL hardening for a just-created key-equivalent
    file, OR (BUG-CORTEXREPAIR-9.12.0-001, v9.12.0 Wave B4 regression fix)
    for an owner-only-intended DIRECTORY.

    C2-2 (v9.9.1): POSIX-style 0o600 bits (set via os.open above) have no effect
    on Windows NTFS ACLs, so the salt sidecar remains readable by any account
    with filesystem access to the containing directory unless the ACL is
    explicitly restricted.  Uses the built-in ``icacls`` CLI via subprocess
    (no new dependency) rather than pywin32: this salt-creation path can run
    before the encryption extras (which bundle pywin32 on Windows, per
    requirements-enc.txt) are installed, so we avoid taking on a hard pywin32
    import here.

    Fail-soft by design: never raises and never blocks brain operation. On any
    failure (icacls missing, non-NTFS volume, permission denied, etc.) prints a
    single stderr warning and continues — the file still has the 0o600-style
    bits set by the caller. No-op on non-Windows platforms.

    CodeRabbit PR#105 (v9.9.1, closes accepted-P3 edge on SEC-CORTEX-ENC-010/
    RISK-ENC-003): a bare username passed to ``icacls /grant:r <user>:F`` is
    ambiguous/unreliable on domain-joined machines (local vs. domain account
    resolution). When ``USERDOMAIN`` is present and non-empty, the grant
    target is qualified as ``DOMAIN\\user``; otherwise the bare
    ``USERNAME``/``USER``/``getpass.getuser()`` fallback is used unchanged.

    BUG-CORTEXREPAIR-9.12.0-001 (v9.12.0 Wave B4 regression, discovered
    during the same wave's `brain repair-perms` rollout and confirmed on the
    live brain by Gojo investigation 2026-08-05): this primitive originated
    for a FILE (the salt sidecar) and its grant — plain ``<principal>:F``,
    with no ``(OI)(CI)`` object/container-inherit flags — is correct there.
    `repair.py::_harden_existing` and `recovery.ensure_owner_only_dir` later
    reused it UNCHANGED for DIRECTORIES that already have children relying
    on inherited ACEs. Replacing a directory's DACL with a non-inheritable
    grant (``/inheritance:r /grant:r principal:F``) triggers Windows'
    automatic-inheritance propagation on every child whose ACE is marked
    "inherited from this parent": the parent now publishes nothing
    inheritable, so those children lose their inherited ACE and — if they
    have no ACE of their own — end up with an EMPTY DACL, i.e. deny
    everyone, including the object's own owner. `is_dir=True` selects the
    directory-appropriate inheritable grant instead — ``principal:(OI)(CI)F``
    (object-inherit + container-inherit, Full Control) — so existing
    children keep receiving an equivalent owner-only ACE via inheritance
    instead of losing theirs, and NEW children created after hardening also
    inherit owner-only automatically. `is_dir` defaults to `False` so every
    pre-existing FILE call site (the salt sidecar here, and
    `recovery.write_owner_only`'s Windows branch which uses a different
    primitive entirely) is unaffected.
    """
    # SEC-STATE-9.12.0-001/-002 (idiom fold-in, v9.12.1 Batch B): project-wide
    # Windows-detection idiom is os.name == "nt" (immune to the
    # platform.system()/platform._uname_cache poisoning class AND to a live
    # sys.platform monkeypatch around real work -- BUG-STATE-001). This
    # guard never called platform.system()/uname() to begin with (sys.platform
    # itself is not the poisoning-prone API), so this is consistency
    # hardening, not a vulnerability fix -- os.name != "nt" is behaviorally
    # equivalent to sys.platform != "win32" on every platform this codebase
    # runs on.
    if os.name != "nt":
        return
    current_user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if not current_user:
        try:
            import getpass
            current_user = getpass.getuser()
        except Exception:
            current_user = ""
    if not current_user:
        print(
            f"WARNING: could not determine current user to harden Windows ACL on {path}; "
            "skipping ACL hardening (fail-soft, C2-2). The salt file relies on 0o600-style "
            "bits only, which NTFS does not enforce.",
            file=sys.stderr,
        )
        return
    userdomain = os.environ.get("USERDOMAIN", "").strip()
    principal = f"{userdomain}\\{current_user}" if userdomain else current_user
    # CodeRabbit PR#105 round-2 (ruff S607): fully-qualified icacls path so a
    # writable dir earlier in PATH can't shadow the system binary. Fail-soft:
    # if the resolved path is absent the FileNotFoundError below warns+continues.
    icacls_exe = os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe"
    )
    # BUG-CORTEXREPAIR-9.12.0-001: directories need an INHERITABLE grant
    # ((OI)(CI) = object-inherit + container-inherit) so existing/future
    # children keep an equivalent owner-only ACE via inheritance; a plain
    # grant is correct only for files (unchanged default behavior).
    grant_rights = "(OI)(CI)F" if is_dir else "F"
    try:
        result = subprocess.run(
            [icacls_exe, str(path), "/inheritance:r", "/grant:r", f"{principal}:{grant_rights}"],
            capture_output=True,
            text=True,
            timeout=10,
            # BUG-CORTEXTRIGGER-9.12.0-001: this function already early-returns
            # above on any non-Windows platform, so `subprocess.CREATE_NO_WINDOW`
            # (a Windows-only constant) is always safe to reference here.
            # Without it, icacls.exe -- a console-subsystem child -- pops a new
            # visible console when this runs under a console-less detached
            # parent (cortex_trigger.py via script_coordinator.py's
            # _spawn_detached).
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode != 0:
            print(
                f"WARNING: failed to harden Windows ACL on {path} "
                f"(icacls exit {result.returncode}): {result.stderr.strip()}. "
                "Continuing without ACL hardening (fail-soft, C2-2) — the salt file "
                "relies on 0o600-style bits only, which NTFS does not enforce.",
                file=sys.stderr,
            )
    except Exception as exc:
        print(
            f"WARNING: failed to harden Windows ACL on {path}: {exc}. "
            "Continuing without ACL hardening (fail-soft, C2-2) — the salt file "
            "relies on 0o600-style bits only, which NTFS does not enforce.",
            file=sys.stderr,
        )


def derive_key(passphrase: str, salt: bytes) -> bytes:
    """Derive a 32-byte AES-256 key from a passphrase via Argon2id.

    ENC-003 (v9.8.0): salt must be at least 16 bytes to prevent trivially weak
    KDF inputs.
    """
    if len(salt) < 16:
        raise ValueError("salt must be at least 16 bytes")
    try:
        from argon2.low_level import hash_secret_raw, Type
    except Exception as exc:  # pragma: no cover - optional dep
        raise DependencyError("argon2-cffi not installed; install requirements-enc.txt") from exc
    return hash_secret_raw(
        secret=passphrase.encode("utf-8"),
        salt=salt,
        time_cost=ARGON2_PARAMS["time_cost"],
        memory_cost=ARGON2_PARAMS["memory_cost"],
        parallelism=ARGON2_PARAMS["parallelism"],
        hash_len=ARGON2_PARAMS["hash_len"],
        type=Type.ID,
    )


# ---------------------------------------------------------------------------
# Hybrid key-resolution layer (Task 4)
# ---------------------------------------------------------------------------

_keyring_outcome = threading.local()


def keyring_get_last_status() -> str:
    """AMD10-134: WHY the last `_keyring_get()` on THIS thread returned what it did -- "ok" (a value), "absent" (the
    keyring answered but holds no such entry), "no_backend" (the `keyring` package is not installed: a documented
    degraded mode), "error" (the read raised: possibly transient, possibly a locked keyring), or "unknown" (no call
    yet on this thread). Lets the HTTP layer tell an entry that is gone for good (retrying cannot help) from a read
    that may recover."""
    return getattr(_keyring_outcome, "status", "unknown")


def reset_keyring_get_status() -> None:
    """Forget the last outcome on this thread, so a caller reading `keyring_get_last_status()` right after its OWN
    lookup can never see a stale value left by an earlier call (or by a test double that bypasses the real
    `_keyring_get`)."""
    _keyring_outcome.status = "unknown"


def owner_pepper_service(account: str) -> "str | None":
    """The own-slot keyring service for an owner-pepper account, or None when `account` is not one (then the shared
    `KEYRING_SERVICE` applies)."""
    if isinstance(account, str) and _OWNER_PEPPER_ACCOUNT_RE.fullmatch(account):
        return OWNER_PEPPER_SERVICE_PREFIX + account
    return None


def _keyring_read(service: str, account: str) -> str | None:
    """One lookup in one keyring service; records WHY in the per-thread status. Fail-soft: None on any failure."""
    try:
        import keyring
        value = keyring.get_password(service, account)
        _keyring_outcome.status = "ok" if value is not None else "absent"
        return value
    except ImportError:
        # The `keyring` package is simply not installed: a documented degraded mode, not a fault. Silent.
        _keyring_outcome.status = "no_backend"
        return None
    except Exception as exc:
        _keyring_outcome.status = "error"
        # AMD10-134: still fail-soft (None), but no longer silent -- a transient OS-keyring fault was
        # indistinguishable from a missing entry and left no trace. Only the exception TYPE is written
        # (never its message, the account, or any value); cortex_ui.fail_soft_log is not imported here
        # because the brain package must not depend on cortex_ui.
        try:
            sys.stderr.write(f"cortex.crypto: OS keyring read failed ({type(exc).__name__})\n")
        except Exception:
            pass
        return None


def _keyring_get_real(account: str) -> str | None:
    """Return the cached base64 key from the OS keystore, or None on any failure. An owner-pepper account is looked
    up in its own service first and then in the shared service (peppers stored before B2); a read never writes."""
    own = owner_pepper_service(account)
    if own is None:
        return _keyring_read(KEYRING_SERVICE, account)
    value = _keyring_read(own, account)
    first = getattr(_keyring_outcome, "status", "unknown")
    if value is not None:
        return value
    value = _keyring_read(KEYRING_SERVICE, account)
    if value is not None:
        return value
    second = getattr(_keyring_outcome, "status", "unknown")
    # Neither location answered: report the more informative cause (a read that raised may recover).
    for status in ("error", "no_backend"):
        if status in (first, second):
            _keyring_outcome.status = status
            break
    return None


#: SEC-KEYRINGGUARDCWD-9.13.0-P2-001: the environment variable `tests/conftest.py` sets (at import) to mark that the
#: suite's isolation guards are loaded. Every real OS-keyring write or delete in the Cortex package calls
#: `refuse_real_keyring_without_test_guards()` first, so a pytest session that did not load the root conftest (started
#: from another directory, with bare file names, `--noconftest`, `-c`, `--rootdir`, a different confcutdir) fails closed
#: at the dangerous call instead of writing a credential into the developer's real vault.
TEST_GUARD_SENTINEL_ENV = "DZP_TEST_ROOT_CONFTEST_LOADED"


def refuse_real_keyring_without_test_guards() -> None:
    """Raise (AssertionError) while pytest is running and the root conftest's sentinel is absent; otherwise a no-op.
    Inert outside a pytest run, so production behavior is unchanged. Incident 2026-10-30: pytest started from
    `tests/brain` with bare file names did not load `tests/conftest.py`, so its conftest-only write guard never ran and
    an unmocked test call wrote a bare `dzp-cortex` credential into the real Credential Manager."""
    if "pytest" not in sys.modules:
        return
    if os.environ.get(TEST_GUARD_SENTINEL_ENV) == "1":
        return
    raise AssertionError(
        "a real OS-keyring write or delete was attempted in a pytest session that did not load tests/conftest.py "
        f"({TEST_GUARD_SENTINEL_ENV} is not set), so none of the suite's isolation guards are active "
        "(SEC-KEYRINGGUARDCWD-9.13.0-P2-001; same class as ISS-KEYRINGFLOOD-9.13.0-001). Run pytest from the "
        "repository root (`python -m pytest tests/...`) so the root conftest loads."
    )


def _keyring_set_real(account: str, value_b64: str) -> None:
    """Store a base64 value in the OS keystore. An owner-pepper account goes to its OWN service; everything else to
    the shared one. Raises if keyring is absent."""
    refuse_real_keyring_without_test_guards()  # SEC-KEYRINGGUARDCWD-9.13.0-P2-001: fail closed in an unguarded pytest session
    import keyring  # raises ImportError if absent (intentional — caller must handle)
    keyring.set_password(owner_pepper_service(account) or KEYRING_SERVICE, account, value_b64)


def _keyring_forget_real(account: str) -> None:
    """Best-effort removal of an owner-pepper entry the caller has just made and will not use. Other accounts are left alone."""
    service = owner_pepper_service(account)
    if service is None:
        return
    try:
        refuse_real_keyring_without_test_guards()
        import keyring
        keyring.delete_password(service, account)
    except Exception:  # noqa: BLE001 - an unused entry is harmless
        pass


# The names every caller and test patches. The `_real` implementations exist so a test can put the genuine routing
# back after the suite-wide unmocked-write guard (tests/conftest.py) replaced `_keyring_set`.
_keyring_get = _keyring_get_real
_keyring_set = _keyring_set_real
keyring_forget = _keyring_forget_real


_WINDOWS_DRIVE_LETTER_NETLOC_RE = re.compile(r"^[A-Za-z]:$")
_WINDOWS_DRIVE_LETTER_PATH_RE = re.compile(r"^/([A-Za-z]:.*)$")


def _decode_key_value(value: str) -> bytes:
    """Accept a 'file:<path>' reference or a raw base64 key. Returns 32 raw bytes.

    ENC-002 (v9.8.0): parse file: URIs robustly via urlparse so that
    ``file://host/path`` (non-localhost host) is rejected with a clear error
    instead of silently becoming a relative path or leaking a UNC access.
    Accepted forms: ``file:/abs``, ``file:///abs``, ``file://localhost/abs``.

    BUG-ENC-9.13.0-001 (task AMD10-30 item e): a Windows absolute path's
    drive letter (``C:``) is not a real network authority, but ``urlparse``
    has no way to know that, so both existing-file Windows forms broke:

      - ``file://C:/...`` -- ``urlparse`` reads ``C:`` as the ``netloc``
        (the two-slash form's authority component), which then failed the
        ``netloc`` host check above as though ``C:`` were a real remote
        host name.
      - ``file:///C:/...`` -- ``urlparse`` reads ``/C:/...`` as the whole
        ``path`` (empty ``netloc``), and a *leading slash before a drive
        letter* is not a valid Windows path (``Path("/C:/...")`` mangles
        into ``\\C:\\...``, which does not exist).

    Both are reassembled into the correct native path below BEFORE the
    ``netloc`` host check and the ``Path(...).read_text()`` call --
    reusing the SAME check/read the pre-existing POSIX/localhost forms
    already went through, never a parallel code path. A genuine
    non-localhost host (anything that is not exactly one letter followed
    by a colon) is still rejected exactly as before -- this fix narrows
    what counts as "not a real host," it never widens what counts as
    "localhost."

    Raises CortexKeyUnavailableError if the decoded length is not exactly 32.
    """
    if value.startswith("file:"):
        parsed = urlparse(value)
        netloc = parsed.netloc
        path = parsed.path
        if netloc and _WINDOWS_DRIVE_LETTER_NETLOC_RE.match(netloc):
            # file://C:/... -- the "netloc" IS the drive letter; there is
            # no real host here at all. Reassemble the full path and treat
            # this exactly like the empty-netloc (file:///.../file:/...) forms.
            path = f"{netloc}{path}"
            netloc = ""
        elif netloc and netloc.lower() not in ("", "localhost"):
            raise CortexKeyUnavailableError(
                f"file: URI with a host is not supported; use file:///absolute/path "
                f"(got host={netloc!r})"
            )
        drive_letter_path_match = _WINDOWS_DRIVE_LETTER_PATH_RE.match(path)
        if drive_letter_path_match:
            # file:///C:/... (or file://localhost/C:/...) -- strip the
            # spurious leading '/' urlparse always prepends to `path`,
            # which is only ever spurious when what follows is itself a
            # drive-letter-rooted path.
            path = drive_letter_path_match.group(1)
        # Use the path component from urlparse; handles file:///abs and file:/abs forms.
        value = Path(path).read_text(encoding="ascii", errors="strict").strip()
    try:
        raw = base64.b64decode(value, validate=True)
    except binascii.Error:
        raise CortexKeyUnavailableError("env/key value is not valid base64")
    if len(raw) != 32:
        raise CortexKeyUnavailableError(
            f"resolved key is {len(raw)} bytes, expected 32"
        )
    return raw


def resolve_key(
    data_dir,
    *,
    key_env: str = "DZP_CORTEX_KEY",
    account: str = "default",
    allow_prompt: bool = True,
) -> bytes:
    """Return the 32-byte encryption key using the following priority order:

    1. Environment variable ``key_env`` — value is ``file:<path>`` (base64 file)
       or a raw base64-encoded 32-byte key.
    2. OS keyring via ``_keyring_get(account)``.
    3. Interactive passphrase prompt (TTY only, gated on ``allow_prompt``).

    Raises ``CortexKeyUnavailableError`` if no source is available.
    """
    # 1. env (file: ref or raw base64) — suitable for CI / non-interactive
    env_val = os.environ.get(key_env)
    if env_val:
        return _decode_key_value(env_val)
    # 2. OS keystore (cached base64 key written by store_passphrase)
    cached = _keyring_get(account)
    if cached:
        return _decode_key_value(cached)
    # 3. interactive passphrase (TTY only)
    if allow_prompt and sys.stdin is not None and sys.stdin.isatty():
        import getpass
        passphrase = getpass.getpass("Cortex passphrase: ")
        salt = load_or_create_salt(data_dir)
        return derive_key(passphrase, salt)
    raise CortexKeyUnavailableError(
        f"No Cortex key available: set {key_env} (file:<path> or base64), "
        "run `brain key set`, or provide a passphrase on an interactive terminal."
    )


def store_passphrase(data_dir, passphrase: str, account: str = "default") -> None:
    """Derive the 32-byte key from *passphrase* and cache it (base64) in the OS keystore."""
    salt = load_or_create_salt(data_dir)
    key = derive_key(passphrase, salt)
    _keyring_set(account, base64.b64encode(key).decode())


# ---------------------------------------------------------------------------
# Task 5: encrypted-connection factory
# ---------------------------------------------------------------------------

def sqlcipher_available() -> bool:
    """Return True if sqlcipher3 is installed and importable."""
    try:
        import sqlcipher3  # noqa: F401
        return True
    except Exception:
        return False


_CLOSING_SQLCIPHER_CLASS = None


def _closing_sqlcipher_connection_class(sqlcipher3_module):
    """The sqlcipher3 counterpart of `store._ClosingConnection` (ISS-STORECONNCLOSE-9.13.0-001): a subclass of the
    sqlcipher3 `Connection` whose context manager also closes the connection after the commit-or-rollback.
    Built lazily because sqlcipher3 is an optional dependency, and cached so every connection shares one class."""
    global _CLOSING_SQLCIPHER_CLASS
    if _CLOSING_SQLCIPHER_CLASS is None:

        class _ClosingSqlcipherConnection(sqlcipher3_module.Connection):
            def __exit__(self, exc_type, exc_value, traceback):
                try:
                    return super().__exit__(exc_type, exc_value, traceback)
                finally:
                    self.close()

        _CLOSING_SQLCIPHER_CLASS = _ClosingSqlcipherConnection
    return _CLOSING_SQLCIPHER_CLASS


def open_encrypted_connection(db_path, key: bytes, *, read_only: bool = False):
    """Open a SQLCipher connection, apply the key, load sqlite_vec, and mirror the
    plaintext Store.connect() setup. ``key`` is 32 raw bytes — SQLCipher raw-key hex.

    Key handling: PRAGMA key = "x'<hexchars>'" built from key.hex() (the key is 32
    validated raw bytes; the hex is built ONLY from those bytes, never user text —
    there is no injection surface here).

    SEC-CORTEX-ENC-004 (v9.8.0): key must be exactly 32 bytes.  A shorter key
    (e.g. 16 bytes for AES-128) or a longer key would silently produce a different
    cipher configuration; reject early with a clear error.

    ``read_only``: the driver itself refuses writes and never creates a missing file.
    """
    # SEC-CORTEX-ENC-004: validate key length before opening any connection.
    if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
        raise CortexKeyUnavailableError("encryption key must be exactly 32 bytes")
    try:
        import sqlcipher3
    except Exception as exc:  # pragma: no cover - optional dep
        raise DependencyError("sqlcipher3 not installed; install requirements-enc.txt") from exc
    # ISS-STORECONNCLOSE-9.13.0-001: the closing subclass, so `with store.connect() as conn:` closes the encrypted
    # connection at the end of the block exactly as the plaintext path does.
    target = Path(db_path).resolve().as_uri() + "?mode=ro" if read_only else str(db_path)
    conn = sqlcipher3.connect(
        target, uri=read_only, timeout=10.0, factory=_closing_sqlcipher_connection_class(sqlcipher3)
    )
    try:
        return _prepare_encrypted_connection(conn, sqlcipher3, key)
    except BaseException:
        conn.close()
        raise


def _prepare_encrypted_connection(conn, sqlcipher3, key: bytes):
    conn.row_factory = sqlcipher3.Row
    # Raw key (no KDF inside SQLCipher): PRAGMA key = "x'<hex>'". Parameterized form
    # is not supported for PRAGMA key in SQLCipher, so we build the hex literal from
    # validated raw bytes (never user text) — there is no injection surface here.
    # MUST be the first DB operation (SQLCipher requires the key before any read)
    conn.execute("PRAGMA key = \"x'%s'\"" % key.hex())
    # SEC-CORTEX-ENC-005 (v9.8.0): pin SQLCipher v4 cipher parameters so every
    # encrypted DB — migrations included — stays readable across sqlcipher3
    # upgrades that might change the default cipher suite.
    conn.execute("PRAGMA cipher_compatibility = 4")
    conn.execute("PRAGMA busy_timeout = 10000")
    # load sqlite_vec on the encrypted connection (spike-verified: enable_load_extension works)
    try:
        import sqlite_vec
    except Exception as exc:
        raise DependencyError("sqlite-vec is not installed; install requirements-brain.txt") from exc
    conn.enable_load_extension(True)
    try:
        sqlite_vec.load(conn)
    finally:
        conn.enable_load_extension(False)
    return conn


# ---------------------------------------------------------------------------
# Task 1 (R1a): Version/KDF-authenticated self-contained wrapped escrow
# (CODE-001, CODE-002, §18.1) — PLAN-CORTEX-RECOVERY-001
# ---------------------------------------------------------------------------

import json as _json

_WRAP_MAGIC = "DZPC-ESCROW-1"
_WRAP_VERSION = 1
_WRAP_NONCE_LEN = 12
# Accepted Argon2id bounds (parameter-agility guardrails, CODE-001)
_KDF_BOUNDS = {"memory_cost": (8192, 1 << 21), "time_cost": (1, 10), "parallelism": (1, 16), "hash_len": (32, 32)}


def _wrap_aad(version, kdf, salt_b64, nonce_b64, binding) -> bytes:
    return _json.dumps(
        {"version": version, "kdf": kdf, "salt": salt_b64, "nonce": nonce_b64, "binding": binding},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")


def export_wrapped(key: bytes, passphrase: str, *, binding: dict) -> bytes:
    if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
        raise ValueError("wrapped-escrow key must be exactly 32 bytes")
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except Exception as exc:  # pragma: no cover
        raise DependencyError("cryptography not installed; install requirements-enc.txt") from exc
    salt = os.urandom(16)
    kdf = {"algorithm": "argon2id", **{k: ARGON2_PARAMS[k] for k in ("memory_cost", "time_cost", "parallelism", "hash_len")}}
    wrap_key = derive_key(passphrase, salt)
    nonce = os.urandom(_WRAP_NONCE_LEN)
    salt_b64, nonce_b64 = base64.b64encode(salt).decode(), base64.b64encode(nonce).decode()
    aad = _wrap_aad(_WRAP_VERSION, kdf, salt_b64, nonce_b64, binding)
    ct = AESGCM(wrap_key).encrypt(nonce, bytes(key), aad)
    doc = {"magic": _WRAP_MAGIC, "version": _WRAP_VERSION, "kdf": kdf,
           "salt": salt_b64, "nonce": nonce_b64,
           "ciphertext": base64.b64encode(ct).decode(), "binding": binding}
    return _json.dumps(doc, indent=2).encode("utf-8")


def _derive_from_artifact_kdf(passphrase: str, salt: bytes, kdf: dict) -> bytes:
    if kdf.get("algorithm") != "argon2id":
        raise CortexKeyUnavailableError(f"unsupported escrow KDF algorithm: {kdf.get('algorithm')!r}")
    for name, (lo, hi) in _KDF_BOUNDS.items():
        v = kdf.get(name)
        if not isinstance(v, int) or not (lo <= v <= hi):
            raise CortexKeyUnavailableError(f"escrow KDF param {name}={v!r} out of accepted bounds [{lo},{hi}]")
    try:
        from argon2.low_level import hash_secret_raw, Type
    except Exception as exc:  # pragma: no cover
        raise DependencyError("argon2-cffi not installed") from exc
    return hash_secret_raw(secret=passphrase.encode("utf-8"), salt=salt,
                           time_cost=kdf["time_cost"], memory_cost=kdf["memory_cost"],
                           parallelism=kdf["parallelism"], hash_len=kdf["hash_len"], type=Type.ID)


# ---------------------------------------------------------------------------
# Task 5 (R1b): Generic payload wrap/unwrap — self-contained AEAD for arbitrary bytes
# (§18.3, PLAN-CORTEX-RECOVERY-001). Wrapped under the ESCROW passphrase (NOT the DB
# key) so memory exports survive total DB-key loss.
# ---------------------------------------------------------------------------

_PAYLOAD_MAGIC = "DZPC-PAYLOAD-1"
_PAYLOAD_VERSION = 1


def wrap_payload(data: bytes, passphrase: str, *, meta: dict) -> bytes:
    """AEAD-wrap arbitrary bytes under passphrase (escrow path). Self-contained:
    salt + nonce embedded, version+kdf+meta are authenticated (bound in AAD).
    Returns a JSON envelope as bytes (owner-only write is the caller's responsibility)."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except Exception as exc:  # pragma: no cover
        raise DependencyError("cryptography not installed; install requirements-enc.txt") from exc
    salt = os.urandom(16)
    kdf = {"algorithm": "argon2id", **{k: ARGON2_PARAMS[k] for k in ("memory_cost", "time_cost", "parallelism", "hash_len")}}
    wrap_key = derive_key(passphrase, salt)
    nonce = os.urandom(_WRAP_NONCE_LEN)
    salt_b64, nonce_b64 = base64.b64encode(salt).decode(), base64.b64encode(nonce).decode()
    aad = _wrap_aad(_PAYLOAD_VERSION, kdf, salt_b64, nonce_b64, meta)
    ct = AESGCM(wrap_key).encrypt(nonce, bytes(data), aad)
    return _json.dumps({"magic": _PAYLOAD_MAGIC, "version": _PAYLOAD_VERSION, "kdf": kdf,
                        "salt": salt_b64, "nonce": nonce_b64,
                        "ciphertext": base64.b64encode(ct).decode(), "meta": meta}, indent=2).encode("utf-8")


def unwrap_payload(blob: bytes, passphrase: str) -> tuple[bytes, dict]:
    """Unwrap a DZPC-PAYLOAD-1 envelope. Raises CortexKeyUnavailableError on tamper
    or wrong passphrase (matches the escrow error surface so callers have one catch)."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.exceptions import InvalidTag
    except Exception as exc:  # pragma: no cover
        raise DependencyError("cryptography not installed") from exc
    try:
        doc = _json.loads(blob.decode("utf-8"))
        if doc.get("magic") != _PAYLOAD_MAGIC:
            raise CortexKeyUnavailableError("not a DZPC payload artifact")
        if doc.get("version") != _PAYLOAD_VERSION:
            raise CortexKeyUnavailableError(f"unsupported payload version {doc.get('version')!r}")
        kdf, meta = doc["kdf"], doc["meta"]
        salt = base64.b64decode(doc["salt"], validate=True)
        nonce = base64.b64decode(doc["nonce"], validate=True)
        ct = base64.b64decode(doc["ciphertext"], validate=True)
    except (ValueError, KeyError, binascii.Error) as exc:
        raise CortexKeyUnavailableError(f"malformed payload artifact: {exc}")
    wrap_key = _derive_from_artifact_kdf(passphrase, salt, kdf)
    aad = _wrap_aad(doc["version"], kdf, doc["salt"], doc["nonce"], meta)
    try:
        data = AESGCM(wrap_key).decrypt(nonce, ct, aad)
    except InvalidTag:
        raise CortexKeyUnavailableError("payload unwrap failed — wrong passphrase or tampered artifact")
    return data, meta


# ---------------------------------------------------------------------------
# UI-01e (v9.13.0): `brain key set/status/export/recover` + `brain encrypt`
# compute relocation from brain.py's CLI layer, per the UI-01 domain
# extraction audit (.superpowers/sdd/2026-08-09-cortex-ui-engineering-plan/
# task-UI-01-report.md Sec3/Sec7 item 5: "Portability/Encryption"). crypto.py
# already IS the Encryption-domain module (see module docstring), so no new
# module was needed for these two handlers -- unlike UI-01d's `_gnogo`
# (Release domain), which needed a brand-new cortex/release.py.
#
# SECURITY-SENSITIVE TRANCHE: every function below is a STRICT relocate-
# don't-fix. Zero behavior change to key handling, passphrase prompting, key
# derivation, or encryption/decryption flow -- not "equivalent", identical.
# Interactive passphrase prompts (getpass) are a render/CLI concern and stay
# in brain.py's wrappers; none of the functions below call getpass/input/
# print in their own source (mechanically asserted by
# tests/brain/test_ui01e_extraction.py's `_assert_zero_cli_coupling`).
#
# Where a subcommand's ORIGINAL brain.py code interleaved a pure decision
# (path containment, confirmation-phrase match, install_id/schema
# validation) with prompting/printing, each is split into a small preflight/
# validate/write function pair so the CALLER (brain.py) can preserve the
# EXACT original order of operations -- most importantly, "reject an unsafe
# --to path / a foreign install_id / an unopenable DB BEFORE ever prompting
# the user for a passphrase" (`brain key export`'s containment check runs
# before `crypto.resolve_key`; the raw-confirm/escrow-passphrase getpass
# calls in the ORIGINAL code happen only after that check AND after
# resolve_key succeeds). Reordering this would be a genuine UX/behavior
# change (prompting for a secret the command is about to refuse anyway) and
# is exactly the class of subtle regression this tranche's discipline
# guards against. `_candidate_is_encrypted` (used by `brain key recover`'s
# schema-validation gate) is UI-01-classified as pure CLI glue, NOT an
# extraction target (audit report Sec3 "pure CLI glue" table) -- and cortex
# modules must never import brain.py (Rule 2, brain.py -> cortex/* only) --
# so `key_recover` below takes the already-computed `validate_schema: bool`
# from the caller instead, mirroring UI-01b's `build_query_store`, which
# takes brain.py's `_embedder`/`_store` as callables for the identical reason.
# ---------------------------------------------------------------------------


def key_set(data_dir, passphrase: str, *, account: str = "default") -> None:
    """`brain key set` compute (relocated UI-01e).

    Thin relocation of the existing store_passphrase() call -- store_passphrase
    was already CLI-free in its own source, so this is a near-mechanical
    wrapper, not new computation. brain.py's `_key_cmd()` wrapper still owns
    the `args.passphrase or <interactive prompt>` fallback and the "Cortex
    key cached in OS keystore." confirmation output.
    """
    store_passphrase(data_dir, passphrase, account=account)


def key_status(data_dir, cfg: dict) -> dict:
    """`brain key status` compute (relocated UI-01e).

    Deterministic + keyring-safe (preserved from the original docstring):
    when encryption.enabled is False, returns immediately WITHOUT touching
    the OS keyring (safe on headless CI) -- matches the pre-relocation
    behavior exactly, including the ordering (disabled check first).
    Returns {"encryption_status": "disabled" | "unlocked" | "locked"}.
    Zero print in its own source; brain.py's wrapper renders the single
    `encryption_status: <value>` line.
    """
    enc_cfg = (cfg or {}).get("encryption", {})
    if not enc_cfg.get("enabled", False):
        return {"encryption_status": "disabled"}
    try:
        resolve_key(data_dir, allow_prompt=False)
        return {"encryption_status": "unlocked"}
    except CortexKeyUnavailableError:
        return {"encryption_status": "locked"}


def key_export_preflight(repo, data_dir, out_path) -> dict:
    """`brain key export` pre-flight compute (relocated UI-01e): path-safety
    containment check + key resolution + install/generation lookup, in that
    EXACT order -- matching the pre-relocation inline sequence so the
    containment-check-before-any-prompt ordering is preserved by the caller.

    Returns {"safe": False} if the resolved `out_path` is inside the repo
    root or the Cortex data dir -- the wrapper renders the exact original
    refusal message and returns 2 WITHOUT calling resolve_key or prompting
    for a passphrase (this early-return is the whole point of splitting
    pre-flight out from the write step below).

    Returns {"safe": True, "key": bytes, "install_id": str,
    "key_generation": str} on success. Raises CortexKeyUnavailableError
    (propagated, unchanged) if no key is available -- the original inline
    call was also unguarded by a try/except here.

    Zero CLI output or interactive-prompt calls in its own source.
    """
    repo_root, dd = Path(repo).resolve(), Path(data_dir).resolve()
    out = Path(out_path).resolve()
    if out.is_relative_to(repo_root) or out.is_relative_to(dd):
        return {"safe": False}
    from cortex import recovery
    key = resolve_key(data_dir, allow_prompt=False)
    iid = recovery.current_install_id(data_dir)
    gen = recovery.current_key_generation(data_dir) or recovery.allocate_key_generation(data_dir, iid)
    return {"safe": True, "key": key, "install_id": iid, "key_generation": gen}


def key_export_write_raw(out_path, key: bytes, *, confirm_text: str) -> bool:
    """`brain key export --raw` write compute (relocated UI-01e): the
    break-glass unwrapped-key export.

    Returns False if `confirm_text` (already captured by the wrapper's
    interactive prompt, then passed in here) does not exactly match the
    required confirmation phrase -- the wrapper renders the exact original
    refusal message and returns 2. Returns True and writes the owner-only
    raw-key artifact on a match. Zero CLI output or interactive-prompt calls
    in its own source.
    """
    expected = "I understand this exports my raw database key"
    if (confirm_text or "").strip() != expected:
        return False
    from cortex import recovery
    recovery.write_owner_only(Path(out_path).resolve(), base64.b64encode(key))
    return True


def key_export_write_wrapped(
    out_path, key: bytes, *, passphrase: str, install_id: str, key_generation: str,
) -> None:
    """`brain key export` (default, wrapped-escrow) write compute (relocated
    UI-01e). `passphrase` is already captured by the wrapper's interactive
    prompt. Writes the wrapped-escrow artifact + sidecar recovery manifest,
    reusing the SAME `install_id`/`key_generation` resolved by
    `key_export_preflight` (DESIGN-001: a second export must NOT allocate a
    new generation). Zero CLI output or interactive-prompt calls in its own
    source.
    """
    from cortex import recovery
    from cortex.store import SUPPORTED_SCHEMA as _SUPPORTED_SCHEMA
    import time as _time
    out = Path(out_path).resolve()
    _sv = int(_SUPPORTED_SCHEMA)
    binding = {
        "install_id": install_id, "key_generation": key_generation,
        "schema_version": _sv, "db_identity": install_id,
    }
    recovery.write_owner_only(out, export_wrapped(key, passphrase, binding=binding))
    created = _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime())
    recovery.write_manifest(out, recovery.RecoveryManifest(
        1, created, key_generation, _sv, "wrapped-escrow", install_id, install_id,
        recovery.sha256_digest(out), "brain key export"))


def key_recover(
    data_dir, *, blob: bytes, passphrase: str, force_foreign: bool, validate_schema: bool,
) -> dict:
    """`brain key recover` compute (relocated UI-01e).

    `blob` (the artifact bytes) and `passphrase` (the wrapper's interactive
    prompt, which the ORIGINAL code always issued unconditionally right
    after reading the artifact, before any validation) are already resolved
    by the caller. `validate_schema` is `db.exists() and
    brain._candidate_is_encrypted(db)`, computed by the wrapper -- see the
    module-level note above for why (Rule 2 dependency direction).

    Propagates `crypto.import_wrapped`'s exceptions UNCHANGED (the original
    inline call had no try/except around it either -- e.g. a wrong
    passphrase raises CortexKeyUnavailableError, which the wrapper does not
    catch, matching pre-relocation behavior exactly).

    Return shapes:
      Foreign install_id rejected (no `--force-foreign`):
        {"ok": False, "error": "foreign_id",
         "artifact_install_id": str | None, "install_id": str}
      Schema-validation failure (trial-open/integrity/marker mismatch):
        {"ok": False, "error": "schema_invalid", "message": str}
      Success (keystore mutated):
        {"ok": True, "key_generation": str | None}

    Zero CLI output or interactive-prompt calls in its own source. The
    keystore (`_keyring_set`) is mutated ONLY on the success path, matching
    SEC-002's "validate before ANY keystore mutation" invariant exactly as
    before.
    """
    from cortex import recovery
    key, binding = import_wrapped(blob, passphrase)
    iid = recovery.current_install_id(data_dir)
    if binding.get("install_id") != iid and not force_foreign:
        return {
            "ok": False, "error": "foreign_id",
            "artifact_install_id": binding.get("install_id"), "install_id": iid,
        }

    if validate_schema:
        db = Path(data_dir) / "brain.db"
        try:
            conn = open_encrypted_connection(db, key)
            try:
                if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("integrity_check != ok")
                uv = conn.execute("PRAGMA user_version").fetchone()[0]
                row = conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
            finally:
                conn.close()
            mirror = int(row[0]) if row and str(row[0]).isdigit() else None
            from cortex.store import SUPPORTED_SCHEMA  # canonical source, not a literal (RISK-RECOVERY-R1-011)
            if mirror is None or not (1 <= mirror <= SUPPORTED_SCHEMA) or int(uv) != mirror:
                raise ValueError(
                    f"schema markers invalid/disagree (user_version={uv}, "
                    f"metadata.schema_version={row[0] if row else None}, "
                    f"supported<={SUPPORTED_SCHEMA})"
                )
        except Exception as exc:
            return {"ok": False, "error": "schema_invalid", "message": str(exc)}

    _keyring_set("default", base64.b64encode(key).decode())
    return {"ok": True, "key_generation": binding.get("key_generation")}


def escrow_status(data_dir, cfg: dict) -> dict:
    """`brain key escrow-status` compute (G8 reporting half, AMD10-55b4,
    SEC-KEYESCROW-9.13.0-P2-001).

    Deterministic + keyring-safe, matching `key_status()`'s own discipline:
    never touches the OS keyring, never prompts, never requires a passphrase
    or a resolved key -- reads only two non-secret, plaintext, on-disk
    records (`recovery.read_escrow_verification`, `recovery.
    current_key_generation`), both already present for any install that has
    ever exported or recovered an escrow. Safe to call on a LOCKED install.

    "Verified" means: the LAST `brain key export` (wrapped, non-`--raw`)
    round-trip-decrypted its own just-written artifact with the same
    passphrase and confirmed the recovered key matched exactly, AND that
    export's `key_generation` still matches the install's current
    `key_generation` record, AND the record's `install_id` still matches
    this install's current one.

    **Disclosed limitation** (matches `cortex.recover.
    verify_escrow_self_containment`'s own documented limit exactly -- this
    is the same class of check, not a stronger one): `key_generation` is
    allocated only by `brain key export`/`brain key recover`, never by
    `brain key set` alone. A `brain key set` passphrase ROTATION that is
    never followed by a fresh `brain key export` does NOT change
    `key_generation`, so a previously-verified escrow for an OLDER
    passphrase can still report "verified" after such a rotation even
    though it would recover the wrong (superseded) key. Re-export after
    every `brain key set` to keep the escrow's freshness meaningful.

    **`install_id` cross-check** (SEC-KEYESCROW-9.13.0-P3-001, AMD10-55b4
    Megumi Tier-3 remediation): `escrow-verification.json` is a plain,
    unauthenticated JSON file with no cryptographic binding to the install
    it describes -- ANY process with filesystem write access to the data
    directory can hand-write one. That write access already implies far
    greater capability over this install (it could corrupt `brain.db`
    directly), so this is not a privilege-escalation defense; it is a
    narrow, cheap correctness check that closes the one concrete forgery
    this function COULD otherwise be fooled by for free: a record copied
    verbatim from a DIFFERENT install's data directory, whose
    `key_generation` string happens to coincide with this install's. Before
    reporting "verified", the record's `install_id` is compared against
    `recovery.current_install_id(data_dir)` UNCONDITIONALLY (no `is not
    None` carve-out); a mismatch -- including a record that OMITS the
    `install_id` field entirely, or sets it to `null` -- is reported
    "unverified" with a clear reason, exactly like a stale `key_generation`.
    (`recovery.current_install_id()` itself never returns `None`/falsy, so
    there is no legitimate record shape this comparison could wrongly
    reject.) This check does NOT make the record tamper-proof -- a forger with
    write access to this install's OWN data directory can simply write the
    correct `install_id` too. See `docs/guides/CORTEX_DATA_SAFETY.md` §12
    for the full, honest disclosure of what this record does and does not
    prove.

    Returns one of:
      {"escrow_status": "not_applicable"} -- encryption disabled; no warning.
      {"escrow_status": "unverified", "reason": <str>} -- no record, the
        record's install_id doesn't match this install, or the record's
        key_generation no longer matches the current one.
      {"escrow_status": "verified", "verified_utc": str, "artifact_sha256": str,
       "key_generation": str} -- see the disclosed limitations above.
    """
    from . import recovery

    enc_cfg = (cfg or {}).get("encryption", {})
    if not enc_cfg.get("enabled", False):
        return {"escrow_status": "not_applicable"}
    record = recovery.read_escrow_verification(data_dir)
    if record is None:
        return {
            "escrow_status": "unverified",
            "reason": "no escrow has ever been verified for this install -- run `brain key export --to <path>`",
        }
    current_iid = recovery.current_install_id(data_dir)
    record_iid = record.get("install_id")
    # SEC-KEYESCROW-9.13.0-P3-001 completeness fix (Megumi Tier-3 re-review,
    # AMD10-55b4R2): NO "is not None" guard here. recovery.current_install_id()
    # NEVER returns None/falsy (it always falls back to the data directory's
    # own name, which is always a non-empty string for a resolved Path), so
    # there is no legitimate reason record_iid could be None/absent other
    # than a forged or hand-written record omitting the field entirely --
    # the round-1 fix's "is not None" guard let exactly that forged shape
    # skip this check completely and fall through to the key_generation
    # comparison alone. Comparing unconditionally treats a missing/null
    # install_id exactly like any other mismatch: never verified.
    if record_iid != current_iid:
        return {
            "escrow_status": "unverified",
            "reason": (
                f"the verified record's install_id ({record_iid!r}) does not match this "
                f"install ({current_iid!r}) -- a record from a different install cannot be "
                "trusted; run `brain key export --to <path>` again on this install"
            ),
        }
    current_gen = recovery.current_key_generation(data_dir)
    record_gen = record.get("key_generation")
    if current_gen is not None and record_gen != current_gen:
        return {
            "escrow_status": "unverified",
            "reason": (
                f"the last verified escrow is stale (verified key_generation={record_gen!r}, "
                f"current key_generation={current_gen!r}) -- run `brain key export --to <path>` again"
            ),
        }
    return {
        "escrow_status": "verified",
        "verified_utc": record.get("verified_utc"),
        "artifact_sha256": record.get("artifact_sha256"),
        "key_generation": record_gen,
    }


def key_export_verify_and_record(
    out_path, key: bytes, *, passphrase: str, data_dir, install_id: str, key_generation: "str | None",
) -> dict:
    """G8 (a) durable verification (AMD10-55b4, SEC-KEYESCROW-9.13.0-P2-001):
    round-trip-decrypt the wrapped escrow artifact `key_export_write_wrapped`
    just wrote, using the SAME passphrase used to create it, and — ONLY on a
    byte-for-byte matching round trip — persist a non-secret durable record
    (`recovery.write_escrow_verification`) so a later `brain key
    escrow-status` can report "verified" without ever needing the passphrase
    or the artifact again.

    This is an ADDITIONAL proof step layered on top of the artifact/manifest
    `key_export_write_wrapped` already wrote successfully — never a
    replacement for them, and a round-trip failure here does NOT undo or
    invalidate that write (the artifact itself may still be perfectly
    recoverable by a correctly-typed passphrase later; this call only failed
    to PROVE that automatically right now).

    Never stores the key, the passphrase, or the artifact's own bytes —
    only the artifact's sha256 digest (`recovery.sha256_digest`, the same
    field already disclosed in every export's sidecar manifest), the
    install/key-generation identifiers, and a measured UTC timestamp.

    Returns {"verified": True, "artifact_sha256": str, "verified_utc": str}
    or {"verified": False, "reason": <str>} — never raises.
    """
    from . import recovery
    import time as _time

    out = Path(out_path).resolve()
    try:
        blob = out.read_bytes()
        recovered_key, _binding = import_wrapped(blob, passphrase)
    except Exception as exc:
        return {"verified": False, "reason": f"round-trip decrypt failed: {exc}"}
    if not isinstance(recovered_key, (bytes, bytearray)) or bytes(recovered_key) != bytes(key):
        return {"verified": False, "reason": "round-trip key mismatch"}
    digest = recovery.sha256_digest(out)
    verified_utc = _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime())
    recovery.write_escrow_verification(
        data_dir,
        install_id=install_id,
        key_generation=key_generation,
        artifact_sha256=digest,
        verified_utc=verified_utc,
    )
    return {"verified": True, "artifact_sha256": digest, "verified_utc": verified_utc}


def build_encrypt_migration_argv(
    data_dir, *, check: bool, rollback: bool, execute: bool,
    key_bytes: "bytes | None", purge_backup: bool,
) -> list[str]:
    """`brain encrypt` argv-construction compute for the standalone
    migrate_cortex_encrypt_9_8 delegate (relocated UI-01e).

    `key_bytes` must already be resolved by the caller when `execute=True`
    -- the ORIGINAL inline call was bare `crypto.resolve_key(data_dir)`
    (default `allow_prompt=True`), which CAN itself issue an interactive
    secret-entry prompt inside crypto.resolve_key's own source (pre-existing
    infra, not touched by this relocation -- same precedent as UI-01b's
    build_query_store calling `crypto.resolve_key(data_dir,
    allow_prompt=False)` directly). Keeping that call, and its
    CortexKeyUnavailableError handling + error output, in brain.py's wrapper
    keeps the interactive-prompt-capable call on the render/CLI side, per
    the controller's explicit ruling for this tranche.

    C2-3 (v9.9.1, preserved verbatim): `--key-b64` requires
    `--insecure-key-argv-ok` because a real CLI invocation exposes the key
    via OS-visible process argv. This call is safe without that caveat
    applying: `mig.main(mig_argv)` (brain.py's wrapper) is an in-process
    Python function call (importlib module_from_spec, not subprocess.run)
    -- mig_argv is a plain list passed as a function argument, so the key
    never appears in this process's actual argv or any other process's view
    of it. The ack flag is passed purely to satisfy the migration's own
    CLI-level gate.

    Zero CLI output, interactive-prompt, or process-exit calls in its own
    source.
    """
    mig_argv = ["--data-dir", str(data_dir)]
    if check:
        mig_argv.append("--check")
    elif rollback:
        mig_argv.append("--rollback")
    elif execute:
        key_b64 = base64.b64encode(key_bytes).decode()
        mig_argv += ["--execute", "--key-b64", key_b64, "--insecure-key-argv-ok"]
        # IMPL-001 (v9.9.2, preserved verbatim): forward --purge-backup so the
        # recommended in-process `brain encrypt --execute` workflow can reach
        # the v9.9.1 purge mitigation (RISK-ENC-003). Default remains OFF.
        if purge_backup:
            mig_argv.append("--purge-backup")
    return mig_argv


def import_wrapped(blob: bytes, passphrase: str) -> tuple[bytes, dict]:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.exceptions import InvalidTag
    except Exception as exc:  # pragma: no cover
        raise DependencyError("cryptography not installed") from exc
    try:
        doc = _json.loads(blob.decode("utf-8"))
        if doc.get("magic") != _WRAP_MAGIC:
            raise CortexKeyUnavailableError("not a DZPC escrow artifact")
        if doc.get("version") != _WRAP_VERSION:
            raise CortexKeyUnavailableError(f"unsupported escrow artifact version {doc.get('version')!r}")
        kdf = doc["kdf"]; binding = doc["binding"]
        salt = base64.b64decode(doc["salt"], validate=True)
        nonce = base64.b64decode(doc["nonce"], validate=True)
        ct = base64.b64decode(doc["ciphertext"], validate=True)
    except (ValueError, KeyError, binascii.Error) as exc:
        raise CortexKeyUnavailableError(f"malformed escrow artifact: {exc}")
    wrap_key = _derive_from_artifact_kdf(passphrase, salt, kdf)
    aad = _wrap_aad(doc["version"], kdf, doc["salt"], doc["nonce"], binding)
    try:
        key = AESGCM(wrap_key).decrypt(nonce, ct, aad)
    except InvalidTag:
        raise CortexKeyUnavailableError("escrow unwrap failed — wrong passphrase or tampered artifact")
    if len(key) != 32:
        raise CortexKeyUnavailableError(f"unwrapped key is {len(key)} bytes, expected 32")
    return key, binding
