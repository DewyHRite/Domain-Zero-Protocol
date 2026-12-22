"""Guided Cortex recovery orchestrator (PLAN-CORTEX-RECOVERY-001 R1b).
Capability probing (not classification), the §18.2 data-intact gate, a durable
idempotent recovery journal (§17.5), stale-lock reaping, and the guided ladder."""
from __future__ import annotations
import hashlib, importlib.util, json, os, re, shutil, sqlite3, tempfile, time
from pathlib import Path
from typing import Iterable
from . import recovery, paths

# Stable machine-readable exit codes (§17.5)
EXIT_OK = 0
EXIT_DIAGNOSTICS = 0
EXIT_USER_CANCEL = 1
EXIT_WRONG_FACTOR = 3
EXIT_CORRUPTION = 4
EXIT_UNSAFE_SCOPE = 5
EXIT_FAILED_MUTATION = 6


def canonical_smoke():
    """Return a callable wrapping the canonical vec0/fts5 smoke
    (`migrate_cortex_encrypt_9_8._smoke_test_virtual_tables`, raises on failure).
    RISK-RECOVERY-R1-010: try multiple candidate layouts (dev tree AND consumer distro
    layouts) and raise a NAMED FileNotFoundError if absent — never a cryptic import error
    that silently fails the data-intact gate forever."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "migrate_cortex_encrypt_9_8.py",   # .protocol-state/  (dev + standard distro)
        here.parents[1] / "migrate_cortex_encrypt_9_8.py",   # brain/            (flattened layout)
        here.parent / "migrate_cortex_encrypt_9_8.py",       # cortex/           (engine-colocated layout)
    ]
    mig = next((p for p in candidates if p.exists()), None)
    if mig is None:
        raise FileNotFoundError(
            "canonical vec0 smoke helper migrate_cortex_encrypt_9_8.py not found; looked in: "
            + ", ".join(str(c) for c in candidates))
    spec = importlib.util.spec_from_file_location("migrate_cortex_encrypt_9_8", str(mig))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def _smoke(conn) -> bool:
        mod._smoke_test_virtual_tables(conn)  # raises on failure
        return True
    return _smoke


def data_intact(conn, data_dir, *, smoke, valid_versions) -> tuple[bool, list[str]]:
    """Deterministic §18.2 predicate. ALL must hold; returns (ok, [failed reasons])."""
    reasons: list[str] = []
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            reasons.append("integrity_check != ok")
        if conn.execute("PRAGMA foreign_key_check").fetchall():
            reasons.append("foreign_key_check reported violations")
    except Exception as exc:
        reasons.append(f"integrity/foreign_key check raised: {exc}")
    iid = recovery.current_install_id(data_dir)
    try:
        n = conn.execute("SELECT count(*) FROM cortex_installs WHERE install_id=?", (iid,)).fetchone()[0]
        if n < 1:
            reasons.append(f"cortex_installs has no row for the current install ({iid})")
    except Exception as exc:
        reasons.append(f"cortex_installs unreadable: {exc}")
    if smoke is None:
        reasons.append("vec0 virtual-table smoke check not provided (required)")
    else:
        try:
            if not smoke(conn):
                reasons.append("vec0 virtual-table smoke check failed")
        except Exception as exc:
            reasons.append(f"vec0 smoke raised: {exc}")
    try:
        refs = conn.execute("SELECT count(*) FROM content_refs").fetchone()[0]
        hw = recovery.read_high_water_or_none(data_dir)
        if hw is None:
            reasons.append("no high-water baseline recorded — cannot verify completeness")
        elif refs < hw:
            reasons.append(f"content_refs {refs} below high-water {hw} (possible truncation)")
    except Exception as exc:
        reasons.append(f"content_refs unreadable: {exc}")
    try:
        row = conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
        sv = int(row[0]) if row and str(row[0]).isdigit() else None
        if sv is None or sv not in set(valid_versions):
            reasons.append(f"metadata.schema_version {row[0] if row else None!r} is not a known-valid version")
    except Exception as exc:
        reasons.append(f"schema_version unreadable: {exc}")
    return (len(reasons) == 0, reasons)


# ---------------------------------------------------------------------------
# Task 3: Durable recovery journal — validated state machine + idempotent
# resume/abort + opaque tokens (DESIGN-002, SEC-003)
# ---------------------------------------------------------------------------

class CorruptJournalError(Exception):
    """Raised when a non-trailing journal line is malformed (possible tampering or mid-write
    corruption with valid records after it).  Callers should route to EXIT_CORRUPTION."""


def tokenize(data_dir, path) -> str:
    """Data-dir-relative token, else opaque external:<sha8>. Never leaks a raw path (SEC-003)."""
    p = Path(path)
    try:
        return str(p.resolve().relative_to(Path(data_dir).resolve())).replace("\\", "/")
    except Exception:
        digest = hashlib.sha256(str(p).encode("utf-8")).hexdigest()[:8]
        return f"external:{digest}"


class RecoveryJournal:
    """Durable, non-secret, validated-state-machine recovery journal (§17.5 / DESIGN-002).
    One JSON object per line; the latest object for an op_id is its current state (resumable)."""
    _TERMINAL = {"recovery-complete", "aborted", "rolled-back"}
    _TRANSITIONS = {
        "started": {"backup-created", "aborted"},
        "backup-created": {"mutation-started", "aborted"},
        "mutation-started": {"verification-failed", "recovery-complete", "aborted"},
        "verification-failed": {"rollback-pending", "aborted"},
        "rollback-pending": {"rolled-back", "aborted"},
        "recovery-complete": set(),
        "rolled-back": set(),
        "aborted": set(),
    }

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "recovery-journal.jsonl"

    def _now(self) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def _append(self, obj: dict) -> None:
        if not self.path.exists():
            recovery.write_owner_only(self.path, b"")   # establish owner-only on first write
        line = json.dumps(obj, separators=(",", ":")) + "\n"
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line); f.flush(); os.fsync(f.fileno())   # durable

    def begin(self, operation, *, source, target, key_generation, intent, rollback_pointer=None) -> str:
        op_id = f"{operation}-{self._now().replace(':','').replace('-','')}-{os.getpid()}"
        self._append({"op_id": op_id, "operation": operation,
                      "source": tokenize(self.data_dir, source),
                      "target": tokenize(self.data_dir, target),
                      "key_generation": key_generation, "intent": intent,
                      "stage": "started", "rollback_pointer": rollback_pointer,
                      "verification_result": None, "ts": self._now()})
        return op_id

    def _write_state(self, rec: dict, stage: str, **updates) -> dict:
        rec = dict(rec); rec["stage"] = stage; rec["ts"] = self._now()
        for k, v in updates.items():
            if v is not None:
                rec[k] = v
        self._append(rec)
        return rec

    def advance(self, op_id, stage, *, verification_result=None, rollback_pointer=None) -> dict:
        rec = self.read(op_id)
        if rec is None:
            raise ValueError(f"unknown op_id {op_id!r}")
        cur = rec["stage"]
        if stage == cur:
            return rec  # idempotent
        if stage not in self._TRANSITIONS.get(cur, set()):
            raise ValueError(f"illegal journal transition {cur!r} -> {stage!r}")
        return self._write_state(rec, stage, verification_result=verification_result,
                                 rollback_pointer=rollback_pointer)

    def set_verification(self, op_id, result) -> dict:
        rec = self.read(op_id)
        if rec is None:
            raise ValueError(f"unknown op_id {op_id!r}")
        return self._write_state(rec, rec["stage"], verification_result=result)

    def abort(self, op_id, reason) -> dict:
        rec = self.read(op_id)
        if rec is None:
            raise ValueError(f"unknown op_id {op_id!r}")
        if rec["stage"] in self._TERMINAL:
            return rec  # idempotent
        return self._write_state(rec, "aborted", verification_result=f"aborted: {reason}")

    def read(self, op_id) -> "dict | None":
        if not self.path.exists():
            return None
        lines = [l for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]
        latest = None
        last_idx = len(lines) - 1
        for idx, raw in enumerate(lines):
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                if idx == last_idx:
                    # Trailing truncation (common power-loss case): tolerate and stop.
                    break
                # Malformed line with valid records after it — structural corruption.
                raise CorruptJournalError(
                    f"journal line {idx} is not valid JSON (mid-file corruption at {self.path})"
                ) from None
            if obj.get("op_id") == op_id:
                latest = obj
        return latest

    def resume(self, op_id) -> "dict | None":
        rec = self.read(op_id)
        if rec is None or rec["stage"] in self._TERMINAL:
            return None
        return rec


# ---------------------------------------------------------------------------
# Task 4: --clear-lock stale index.lock reaper (§6 F6)
# ---------------------------------------------------------------------------

def clear_stale_lock(data_dir, *, ttl_seconds: int = 900) -> tuple[bool, str]:
    """Remove <data_dir>/index.lock only if it is STALE. Returns (removed, message).

    AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-006): staleness is now the shared rule in
    `cortex.index_lock` -- an old mtime AND (for a lock whose recorded pid is on this host) a dead
    pid, so a hung but live holder is never reaped; an empty legacy lock keeps the age-only rule; the
    reap is an atomic rename-aside. The default `ttl_seconds` equals `index_lock.INDEX_LOCK_STALE_SECONDS`
    (pinned equal by a test)."""
    from .index_lock import reap_stale

    return reap_stale(data_dir, ttl_seconds)


# ---------------------------------------------------------------------------
# Task 8: probe_state — observed capability probe (DESIGN-003)
# ---------------------------------------------------------------------------

def probe_state(data_dir) -> dict:
    """Observed state ONLY — no F-classification (capability probing, not F1/F3 distinction).

    SEC-NEW-001 / R1-005: resolve the key ONCE and reuse it for the open — no TOCTOU
    re-resolve that could mislabel a key-not-found as a connection error.

    UI-75 (v9.13.0, SIEM design §3.4's worked `crypto.decrypt_failed`
    example): `decrypt_failure_detected` is an ADDITIVE key, always present,
    default `False`. It is set `True` in EXACTLY ONE branch below — the
    "query failure on an already-`unlocked` encrypted DB" demotion (see that
    branch's own comment) — which is the literal scenario SIEM design §3.4
    cites as "Today's real example: a SQLCipher HMAC verification failure on
    open." This function remains PURE COMPUTE (no I/O beyond the DB probe it
    already performed; zero `siem_emit`/`siem_direct` import or call here,
    per this task's compute/render placement ruling) — it only SURFACES the
    signal; brain.py's `_recover_cmd` orchestration wrapper is the one that
    decides whether to emit, and does so without this key ever reaching the
    wrapper's own pre-existing printed diagnostics (popped before that print
    loop — see `_recover_cmd`'s own comment). No other existing key, value,
    or control-flow branch in this function is changed by this addition.
    """
    from . import crypto
    dd = Path(data_dir)
    db = dd / "brain.db"
    st = {
        "db_present": db.exists(),
        "encrypted": None,
        "key_status": "disabled",
        "schema_markers_agree": None,
        "lock_present": (dd / "index.lock").exists(),
        "decrypt_failure_detected": False,
    }
    if not db.exists():
        return st
    with open(db, "rb") as f:
        st["encrypted"] = f.read(16) != b"SQLite format 3\x00"
    conn = None
    try:
        if st["encrypted"]:
            try:
                # SEC-NEW-001/R1-005: resolve ONCE, reuse — no TOCTOU re-resolve.
                # open_encrypted_connection does NOT raise on a wrong key; SQLCipher defers
                # HMAC verification to the first page read.  Mark "unlocked" tentatively
                # after the open succeeds; demote to "locked" in the outer except if the
                # first query fails (wrong key / corrupt data).
                key = crypto.resolve_key(data_dir, allow_prompt=False)
                conn = crypto.open_encrypted_connection(db, key)
                st["key_status"] = "unlocked"
            except Exception:
                st["key_status"] = "locked"
                return st
        else:
            import sqlite3 as _sqlite3
            conn = _sqlite3.connect(str(db))
        uv = conn.execute("PRAGMA user_version").fetchone()[0]
        row = conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
        mirror = int(row[0]) if row and str(row[0]).isdigit() else None
        st["schema_markers_agree"] = (mirror is not None and int(uv) == mirror)
    except Exception:
        # A query failure on an encrypted DB means the key cannot actually decrypt the data.
        if st["encrypted"] and st["key_status"] == "unlocked":
            st["key_status"] = "locked"
            # UI-75: this is the exact "unlocked -> locked" demotion SIEM
            # design §3.4 names as its worked `crypto.decrypt_failed`
            # example (SQLCipher defers HMAC verification to the first
            # page read -- the open succeeded, THIS query is where it
            # actually fails). Additive-only; every pre-existing key/value
            # above and below is unchanged.
            st["decrypt_failure_detected"] = True
        st["schema_markers_agree"] = None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return st


# ---------------------------------------------------------------------------
# Task 9: finalize — best-effort cleanup + salt-sidecar gating (§17.6/IMPL-005)
# ---------------------------------------------------------------------------

def finalize(data_dir, *, artifacts, escrow_verified) -> dict:
    """Best-effort cleanup contract (§17.6). NOT a purge guarantee.

    brain.db.salt is NEVER removed unless escrow_verified is True (§18.1).
    Always warns about external copies (filesystem history / cloud sync /
    volume snapshots / SSD over-provisioning).
    """
    res: dict = {"removed": [], "kept": [], "warnings": []}
    salt = (Path(data_dir) / "brain.db.salt").resolve()
    for a in artifacts:
        p = Path(a)
        if p.resolve() == salt and not escrow_verified:
            res["kept"].append(str(p))
            res["warnings"].append(
                "brain.db.salt kept: escrow self-containment not round-trip-verified (§18.1)"
            )
            continue
        try:
            p.unlink()
            res["removed"].append(str(p))
        except FileNotFoundError:
            res["warnings"].append(f"{p.name}: already absent")
        except OSError as exc:
            res["kept"].append(str(p))
            res["warnings"].append(f"{p.name}: could not remove ({exc})")
    res["warnings"].append(
        "best-effort only — external copies may persist: filesystem history, "
        "cloud sync, volume snapshots, SSD over-provisioning"
    )
    return res


# ---------------------------------------------------------------------------
# Task 10 (v9.13.0, UI-01f — Cortex-UI engineering plan Phase 1 domain
# extraction, tranche 6/8, "Recovery cluster"): compute-side relocations for
# brain.py's `_recover_cmd` sub-dispatches. Per the controller's binding
# compute/render ruling ("Extract COMPUTE, retain RENDER"), every function
# below is pure business logic — zero print/getpass/input/sys.exit/argparse/
# sys.argv, and none take a raw argparse.Namespace. brain.py's `_recover_cmd`
# keeps its original name/signature and does all interactive prompting
# (getpass) and rendering (print/sys.stderr/exit-code selection) itself,
# calling into these functions for the actual work. `--clear-lock` (already
# delegates to `clear_stale_lock` above) and the default diagnostics-ladder
# branch (already delegates to `probe_state` above, plus a static option-menu
# print) were ALREADY thin wrappers before this task and are untouched.
# ---------------------------------------------------------------------------


def clear_key_gen_lock(data_dir) -> dict:
    """Compute for `brain recover --clear-key-gen-lock` (RISK-RECOVERY-R1-001
    escape hatch): reap a stale key-generation.lock left by an interrupted
    key operation. Pure filesystem check + unlink; no printing.

    Returns {"removed": bool, "path": str}.
    """
    gl = Path(data_dir) / "key-generation.lock"
    if gl.exists():
        gl.unlink()
        return {"removed": True, "path": str(gl)}
    return {"removed": False, "path": str(gl)}


def reset_high_water_action(conn, data_dir, *, smoke, valid_versions) -> dict:
    """Compute for `brain recover --reset-high-water` (RISK-RECOVERY-R1-003
    escape hatch): re-baseline the content_refs high-water mark to the
    current count, but ONLY when the DB is otherwise healthy — a failing
    §18.2 data-intact reason that does not itself mention "high-water" is
    a refusal (that other failure must be dealt with first); a reason that
    DOES mention "high-water" is treated as the very thing being fixed and
    does not block the reset. This nuance is relocated verbatim from the
    original inline logic.

    Caller owns `conn`'s lifetime (open before calling, close in a
    try/finally after) — this function never opens or closes it, matching
    SEC-R1B-P3-001's file-lock-avoidance requirement, which the caller must
    still satisfy (an open SQLite connection holds a file lock on brain.db
    on Windows, which would block a subsequent recovery attempt).

    Returns {"ok": True, "new_high_water": int} on success, or
            {"ok": False, "reasons": [...]} on refusal (only the non-
            high-water reasons — matching the original's exact filtering).
    """
    ok, reasons = data_intact(conn, data_dir, smoke=smoke, valid_versions=valid_versions)
    if not ok:
        non_hw = [r for r in reasons if "high-water" not in r]
        if non_hw:
            return {"ok": False, "reasons": non_hw}
    n = recovery.reset_high_water(conn, data_dir)
    return {"ok": True, "new_high_water": n}


def repair_schema_marker_precheck(conn, data_dir, journal, op_id, *, valid_versions) -> dict:
    """Compute for `brain recover --repair-schema-marker`'s pre-gate: resolve
    the canonical vec0/fts5 smoke helper (SEC-B4-001: absence on a consumer
    install must be a clean, journaled abort, never an unhandled traceback)
    and run the §18.2 data-intact predicate. On EITHER failure, the journal
    is advanced to "aborted" here (a pure state mutation, not I/O printing —
    it belongs in compute, not render) so a caller can never forget to
    journal a refusal.

    Caller owns `conn`'s lifetime (same contract as `reset_high_water_action`
    above — this function neither opens nor closes it).

    Returns one of:
      {"ok": True}
      {"ok": False, "stage": "smoke-resolve-failed", "error": <str(exc)>}
      {"ok": False, "stage": "data-intact-failed", "reasons": [...]}
    """
    try:
        smoke_fn = canonical_smoke()
    except Exception as exc:
        journal.abort(op_id, f"pre-gate setup failed: {exc}")
        return {"ok": False, "stage": "smoke-resolve-failed", "error": str(exc)}
    # CARRY-FORWARD (SEC-R1B-B1-003): the data_intact gate (integrity_check +
    # foreign_key_check + smoke + install row + advisory high-water) provides
    # confidence against ACCIDENTAL corruption/truncation. It is NOT
    # cryptographic proof and a filesystem-level adversary could edit the
    # flat high-water file. Defense-in-depth against corruption, not against
    # a malicious local actor.
    ok, reasons = data_intact(conn, data_dir, smoke=smoke_fn, valid_versions=valid_versions)
    if not ok:
        journal.abort(op_id, "data-intact predicate failed: " + "; ".join(reasons))
        return {"ok": False, "stage": "data-intact-failed", "reasons": reasons}
    return {"ok": True}


def repair_schema_marker_backup(data_dir, db, journal, op_id, *, supported_schema, encrypted) -> Path:
    """Compute for `brain recover --repair-schema-marker`'s backup-first step
    (§18.2 backup-before-mutation ordering): copy brain.db to a timestamped
    `.bak` sidecar, write its RecoveryManifest, and advance the journal
    through backup-created -> mutation-started. Pure filesystem + journal
    mutation; no printing.

    `encrypted` is passed in by the caller (computed via brain.py's own
    `_candidate_is_encrypted`, which is pre-`main()` CLI glue per the UI-01
    audit's own classification — cortex modules must never import brain.py,
    matching UI-01e's `key_recover`'s `validate_schema` parameter precedent).

    Returns the backup Path.
    """
    backup = Path(data_dir) / (
        f"brain.db.prerepair-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.bak"
    )
    shutil.copy2(db, backup)
    recovery.write_manifest(
        backup,
        recovery.RecoveryManifest(
            1,
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            recovery.current_key_generation(data_dir) or "unknown",
            supported_schema,
            "encrypted" if encrypted else "plaintext",
            recovery.current_install_id(data_dir),
            recovery.current_install_id(data_dir),
            recovery.sha256_digest(backup),
            "pre-repair backup",
        ),
    )
    journal.advance(op_id, "backup-created", rollback_pointer=tokenize(data_dir, backup))
    journal.advance(op_id, "mutation-started")
    return backup


def repair_schema_marker_mutate(conn, journal, op_id, *, supported_schema) -> dict:
    """Compute for `brain recover --repair-schema-marker`'s mutation step:
    re-validate metadata.schema_version AT STAMP TIME (RISK-RECOVERY-R1-008 —
    the §18.2 predicate ran on a now-closed connection; a concurrent write
    could have changed metadata.schema_version in between) and, only if it is
    still a known-valid value, stamp `PRAGMA user_version` to match. On an
    invalid mirror, journals verification-failed then aborted (pure state
    mutation, no printing) instead of mutating the DB.

    `int(mirror)` blocks SQL injection into the PRAGMA statement; the
    preceding `str(mirror).isdigit()` + range check is what makes an
    out-of-range or non-numeric value a clean abort rather than a raised
    exception.

    Caller owns `conn`'s lifetime (same contract as the precheck above).

    Returns {"ok": True, "user_version": int} or
            {"ok": False, "mirror": <raw value>}.
    """
    mirror_row = conn.execute(
        "SELECT value FROM metadata WHERE key='schema_version'"
    ).fetchone()
    mirror = mirror_row[0] if mirror_row else None
    if not (mirror is not None and str(mirror).isdigit()
            and 1 <= int(mirror) <= supported_schema):
        journal.advance(
            op_id, "verification-failed",
            verification_result=f"mirror {mirror!r} not known-valid at stamp time",
        )
        journal.abort(op_id, "schema_version not known-valid at stamp time")
        return {"ok": False, "mirror": mirror}
    conn.execute(f"PRAGMA user_version = {int(mirror)}")
    conn.commit()
    journal.advance(op_id, "recovery-complete", verification_result=f"user_version={int(mirror)}")
    return {"ok": True, "user_version": int(mirror)}


def verify_escrow_self_containment(data_dir, binding: dict) -> dict:
    """Compute for `brain recover --finalize`'s escrow self-containment check
    (F3, SEC-CR104-CRITICAL): `crypto.import_wrapped` only proves an escrow
    artifact decrypts with the given passphrase — it does NOT prove the key
    belongs to this install's CURRENT key generation. A stale or foreign
    escrow could otherwise mark `escrow_verified=True` and let the caller
    remove brain.db.salt, cutting off passphrase-based recovery. This
    confirms BOTH:
      (a) binding.install_id == current install_id
      (b) binding.key_generation == current key_generation (only when a
          current generation is already recorded — a fresh install with no
          key-generation.json yet cannot be judged stale)
    before returning verified=True; either mismatch returns verified=False
    with a `reason` string (the caller appends the fixed "; salt sidecar
    will be kept." suffix when printing — kept out of this pure function).

    Returns {"verified": True} or {"verified": False, "reason": <str>}.
    """
    current_iid = recovery.current_install_id(data_dir)
    current_gen = recovery.current_key_generation(data_dir)
    esc_iid = binding.get("install_id", "")
    esc_gen = binding.get("key_generation", "")
    if esc_iid != current_iid:
        return {
            "verified": False,
            "reason": f"binding install_id={esc_iid!r} does not match current install_id={current_iid!r}",
        }
    if current_gen is not None and esc_gen != current_gen:
        return {
            "verified": False,
            "reason": f"binding key_generation={esc_gen!r} is stale (current={current_gen!r})",
        }
    return {"verified": True}


# ===========================================================================
# UI-01g (v9.13.0): `brain reset` / `brain restore` -- Reset/Backup cluster.
#
# Relocates the COMPUTE half of `_reset` (SEC-CORTEX-ACCESS-008 destruction
# guard + scope ladder) and `_restore` (SEC-002, CWE-345, verified restore)
# from brain.py. Every function below takes zero argparse.Namespace/args,
# contains zero print/getpass/input/sys.exit/sys.stderr/argparse/sys.argv in
# its own source, and preserves the pre-extraction behavior exactly -- error
# strings and exit codes are returned via dict fields for the brain.py
# wrapper to print/return unchanged, never printed here.
# ===========================================================================

_ENV_IID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def reset_requires_yes(yes: bool) -> None:
    """SEC-CORTEX-ACCESS-008 top-level destruction guard for `brain reset`.
    Raises ValueError (not a return code) if --yes was not passed -- matches
    the original inline `if not args.yes: raise ValueError(...)` exactly."""
    if not yes:
        raise ValueError("reset requires --yes")


def unrecoverable_reset_requires_ack(acknowledged: bool) -> bool:
    """SEC-CORTEX-ACCESS-008: True when `--unrecoverable` was requested
    without the required `--acknowledge-permanent-memory-loss` flag (the
    caller must then refuse and return EXIT_UNSAFE_SCOPE)."""
    return not acknowledged


def resolve_invoking_install_id(repo, cfg, *, allow_unsafe: bool = False) -> str:
    """SEC-ACCESS-008-FOLLOWUP-3 (v9.7.1): resolve the invoking install_id for
    `brain reset`'s shared-brain guard.

    Order:
      1. DZP_CORTEX_INSTALL_ID env var (override, e.g. for tests / CI) --
         stripped, then validated against a max length (64) and allowed
         charset [A-Za-z0-9_-] (matches the 12-hex install_id format; also
         allows longer CI/test override values). Validation failure falls
         through silently (no error raised) so CI/test overrides keep
         working and no hard error breaks the normal path. This prevents
         log-injection via embedded newlines in ForeignInstallError/
         SharedBrainError messages and eliminates the memory-pressure vector
         from a multi-MB value in LIKE-prefix building.
      2. paths.resolve_install_segment(repo, cfg) -- the same segment used
         for storage.
    """
    env_iid = os.environ.get("DZP_CORTEX_INSTALL_ID", "").strip()
    if env_iid and _ENV_IID_RE.match(env_iid):
        return env_iid
    return paths.resolve_install_segment(repo, cfg)


def resolve_reset_scope(scope: str, shared_ok: bool) -> "tuple[str, bool]":
    """`brain reset`'s scope/shared_ok resolution.

    - `--shared-ok` implies scope-self (it is the safe path, not a full-wipe
      acknowledgement): scope=all + shared_ok=True becomes scope=self.
    - `--scope self` is inherently the safe path; the returned
      effective_shared_ok is always True for scope=self so
      Store.check_reset_safety allows it on a shared brain without requiring
      an explicit --shared-ok flag.

    Returns (effective_scope, effective_shared_ok).
    """
    if shared_ok and scope == "all":
        scope = "self"
    effective_shared_ok = shared_ok or (scope == "self")
    return scope, effective_shared_ok


def perform_preserving_snapshot(*, escrow_passphrase_fn, do_memory_export_fn) -> dict:
    """R1-004 / §17.4: orchestrates the preserving-reset guard -- a fresh,
    readable, VERIFIED memory snapshot MUST succeed before ANY destructive
    scope=self/all reset action proceeds. Prompts for the escrow passphrase
    ONCE (via `escrow_passphrase_fn`) and reuses it for both export and
    verify -- no second interactive prompt, no false-negative abort from a
    second-prompt typo. Never raises; any failure is caught and returned as
    {"ok": False, "error": <str>} for the caller to print and return
    EXIT_UNSAFE_SCOPE.

    `escrow_passphrase_fn` (`() -> str | None`) and `do_memory_export_fn`
    (`(passphrase: str) -> Path | None`) are brain.py infra (interactive
    passphrase prompt / env access, DB export orchestration) injected as
    callables per the UI-01e/f
    dependency-direction precedent -- cortex must never import brain.py.
    `cortex.memory_export.verify_memory_export` is called directly (already
    cortex-side, no injection needed).

    Returns {"ok": True, "memories": int, "snapshot_name": str} on success,
    or {"ok": False, "error": str} on any failure.
    """
    from cortex.memory_export import verify_memory_export

    try:
        pw = escrow_passphrase_fn()
        if not pw:
            raise RuntimeError(
                "no escrow passphrase available to wrap the memory snapshot "
                "(set DZP_CORTEX_ESCROW_PASSPHRASE or run interactively without --yes)"
            )
        out = do_memory_export_fn(pw)
        if out is None:
            raise RuntimeError("memory snapshot export produced no artifact")
        summary = verify_memory_export(out, pw)
        if not summary.get("ok"):
            raise RuntimeError("snapshot failed verification")
        return {"ok": True, "memories": summary["memories"], "snapshot_name": out.name}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def backup_live_db(
    db: Path,
    data_dir: Path,
    *,
    retention_count: int,
    encryption_key: "bytes | None" = None,
    mirror_dir: "Path | None" = None,
    protect: "Iterable[str | Path] | None" = None,
) -> "Path | None":
    """SEC-CORTEX-ACCESS-009 (v9.7.1): fail-soft backup of the live brain.db
    before a destructive operation -- shared by `_reset`'s scope=all full
    wipe AND `_restore`'s overwrite-copy (same underlying operation, same
    fail-soft contract). Delegates to Store.backup_db, which itself never
    raises (logs a warning and returns None on failure) -- this function adds
    no new behavior, it only relocates the call site out of brain.py.

    For the scope=all wipe path specifically: this MUST be called by the
    caller's wrapper BEFORE it drops its own Store reference / calls
    gc.collect() -- see `wipe_db_file`'s docstring for why that ownership
    boundary lives in the wrapper, not in cortex.

    encryption_key: ISS-BACKUPFRESHRACE-9.13.0-001 T1 (v9.13.0, A18-3) --
    threaded straight through to `Store.backup_db()`'s own `encryption_key`
    param (see its docstring). Optional, default None -- existing callers
    that do not resolve a key (this row's file list scoped only
    `cortex_ui/service/api/backup.py`'s `_create_backup` to do so; `reset.py`'s
    two call sites are unmodified) still get a successful backup; only the
    manifest's content_generation field degrades to "" (unknown) on an
    encrypted install, which is the safe, fail-closed direction.

    mirror_dir: AMD10-55 batch 2 (G3, ISS-LIVEDATADIRDELETE-9.13.0-001) --
    threaded straight through to `Store.backup_db()`'s own `mirror_dir` param
    (see its docstring). Optional, default None -- zero behavior change for
    a caller that omits it.

    protect: AMD10-142 (ISS-REFUSEDRESTOREPRUNE-9.13.0-001) -- backup files retention pruning must never
    delete; a restore passes the file it is reading from. Threaded straight through to
    `Store.backup_db()`'s own `protect` param (see its docstring). Optional, default None.
    """
    from cortex.store import Store

    return Store.backup_db(
        db,
        data_dir,
        retention_count=retention_count,
        encryption_key=encryption_key,
        mirror_dir=mirror_dir,
        protect=protect,
    )


def wipe_db_file(db: Path) -> bool:
    """`brain reset --scope all`'s actual destructive action: delete
    brain.db if present. Returns whether it existed (mirrors the original
    inline `if db.exists(): db.unlink()` exactly).

    Windows file-lock ownership boundary (documented per the UI-01g task's
    explicit call-out): the caller (brain.py's `_reset` wrapper) MUST have
    already dropped its own `Store` reference and forced `gc.collect()`
    before calling this. That responsibility cannot be moved into this
    function or into `backup_live_db` above -- only the WRAPPER holds the
    original `store` local variable produced by brain.py's `_store()`
    factory; a compute function accepting `store` as a parameter would not
    let the caller's own reference die, because the caller's own binding
    would still exist. This is why the pre-extraction inline sequence
    (backup -> del store -> gc.collect() -> unlink) is preserved by having
    the wrapper call `backup_live_db()`, then do its own `del store;
    gc.collect()`, then call this function -- not by wrapping the whole
    sequence in one cortex function.
    """
    existed = db.exists()
    if existed:
        db.unlink()
    return existed


def verify_restore_candidate(candidate: Path, data_dir: Path, *, is_encrypted: bool) -> dict:
    """SEC-002 (CWE-345, Toji audit v9.8.0->v9.9.1): digest/key/integrity/
    schema verification for `brain restore`, run by DEFAULT for ANY DB
    replacement (the caller's `--force-unverified` break-glass path skips
    calling this entirely -- that gating decision stays in the brain.py
    wrapper, since it also owns the loud stderr warnings).

    `is_encrypted` is pre-computed by the caller via brain.py's own
    `_candidate_is_encrypted` (pure CLI glue per the UI-01 audit's own
    classification -- a pre-`main()` magic-bytes sniff with zero print/
    CLI-argument coupling, not itself an extraction target) and passed in as
    an already-known typed value, matching the UI-01f `encrypted` parameter
    precedent on `repair_schema_marker_backup`.

    Never raises; every failure path returns {"ok": False, "exit_code": int,
    "message": str} with the ORIGINAL inline `_restore` exit code (4 or 8)
    and human-readable error string verbatim, for the wrapper to print/return
    unchanged. Returns {"ok": True} when every check passes.
    """
    man = recovery.read_manifest(candidate)
    if man is not None and recovery.sha256_digest(candidate) != man.integrity_digest:
        return {
            "ok": False, "exit_code": 4,
            "message": "ERROR: candidate digest does not match its manifest. Refusing.",
        }

    if is_encrypted:
        from cortex import crypto as _crypto
        try:
            key = _crypto.resolve_key(data_dir, allow_prompt=False)
        except Exception:
            return {
                "ok": False, "exit_code": 8,
                "message": "ERROR: candidate is ENCRYPTED but no key available. Refusing to replace live DB.",
            }
        try:
            conn = _crypto.open_encrypted_connection(candidate, key)
            integ = conn.execute("PRAGMA integrity_check").fetchone()[0]
            sv = conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
            conn.close()
        except Exception as exc:
            return {
                "ok": False, "exit_code": 8,
                "message": f"ERROR: encrypted candidate did not open with the resolved key ({exc}). Refusing.",
            }
    else:
        conn = sqlite3.connect(str(candidate))
        try:
            integ = conn.execute("PRAGMA integrity_check").fetchone()[0]
            sv = conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
        finally:
            conn.close()

    if integ != "ok":
        return {
            "ok": False, "exit_code": 4,
            "message": f"ERROR: candidate failed integrity_check ({integ}). Refusing.",
        }
    if sv is None or not str(sv[0]).isdigit():
        return {
            "ok": False, "exit_code": 4,
            "message": "ERROR: candidate has no valid metadata.schema_version. Refusing.",
        }

    return {"ok": True}


def copy_restore_candidate(src: Path, db: Path) -> None:
    """`brain restore`'s actual destructive action: copy `src` over the live
    `db`. Raises on failure (mkdir or copy2 error) -- the caller (brain.py's
    `_restore` wrapper) catches and reports, matching the original inline
    try/except contract exactly (message format decided by the wrapper)."""
    db.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(src), str(db))


# ===========================================================================
# AMD10-55 batch 1 (G2, `ISS-LIVEDATADIRDELETE-9.13.0-001`): `brain
# purge-data-dir` -- the ONLY sanctioned way to remove a Cortex data
# directory. See docs/superpowers/specs/2026-09-18-cortex-data-dir-delete-
# guards.md section "G2" and its Revision 2 SPEC-1/SPEC-2 hardening.
#
# `safe_remove_data_dir()` NEVER raises for an expected refusal -- a refusal
# is a typed result (`{"ok": False, "code": ..., "reason": ...}`), the same
# "never crosses a public function's boundary as an exception" convention
# `SiemPurgeError`'s own docstring establishes elsewhere in this package for
# an authorization-shaped question rather than a caller-contract violation.
# brain.py's CLI wrapper is the one that decides the process exit code and
# does any printing.
#
# DISCLOSED BATCH-1 SCOPE LIMIT: the spec's ledger-backed (G4) cross-project
# liveness record and the G3-backed `--live` ceremony are NOT implemented by
# this function -- G4 is a later train batch. `live=True` is therefore
# ALWAYS refused here; see `_LIVE_UNAVAILABLE_REASON` below.
# ===========================================================================

_THROWAWAY_SIZE_CEILING_BYTES = 64 * 1024 * 1024  # spec default: 64 MB

# AMD10-86 round 0 (pre-review fix): bounded timeout for the READ-ONLY
# control.db open `_control_db_has_enrolled_owner(..., read_only=True)`
# uses -- see that function's own docstring. Short deliberately: this path
# is reached synchronously from `cortex_ui.launcher._post_ready()`, inside
# the event loop, on every foreground startup; SQLite's own default
# connect() timeout (5s) would let a live, lock-holding install stall
# startup for up to 5s for what is only ever a diagnostic label.
_CONTROL_DB_READONLY_TIMEOUT_SECONDS = 0.5

_LIVE_UNAVAILABLE_REASON = (
    "the --live ceremony requires a verified, fresh off-directory backup "
    "(G3) before it may proceed; G3 itself shipped in AMD10-55 batch 2, but "
    "the --live ceremony's own interactive confirmation flow has not been "
    "built yet (staleness fix, batch 3 round 1: this text previously said "
    "'G3 has not shipped yet', which stopped being true once G3 shipped -- "
    "see docs/guides/CORTEX_DATA_SAFETY.md section 7's own disclosed scope "
    "limit) -- live-data-directory deletion is refused unconditionally in "
    "this build. Deleting a live install today is a manual, explicit "
    "operator decision outside this tool."
)


def _expected_default_data_dir(repo_root, config: "dict | None" = None) -> Path:
    """Non-creating computation of THIS repo's BARE, canonical Cortex data
    directory -- used only to answer "is `target` this repo's own default
    data directory" (G2's own-default refusal), never to actually open or
    create anything.

    DELIBERATELY IGNORES `install_group` (env `DZP_CORTEX_INSTALL_GROUP` /
    `config['install_group']`), UNLIKE `cortex.paths.data_dir()`'s own
    resolution. This is not an oversight -- it is what makes the own-default
    refusal compatible with the shared-brain / isolated-throwaway-install
    mechanism (`BUG-CORTEX-001`) at all: the incident this refusal exists to
    prevent (`ISS-LIVEDATADIRDELETE-9.13.0-001`) was an operator's unpaired
    override falling back to the BARE per-repo-hash default
    (`install_id(repo_root)`, no `install_group` in play) -- THAT is "the
    repo's own default" in the sense worth protecting. A deliberately
    install_group-scoped alternate install (e.g. `tests/e2e/specs/
    cortex-ui/_lane.ts`'s `dzp-e2e-*` labels) is, by design, a DIFFERENT
    directory from this repo's bare default, and must remain independently
    deletable via the throwaway path once it is itself G1-marked
    "throwaway" and passes G2's other checks -- if this function instead
    mirrored `resolve_install_segment()`'s env fold-in, EVERY isolated
    install_group-scoped directory would spuriously equal "its own default"
    under the SAME env that created it, permanently blocking exactly the
    cleanup path this batch exists to sanction.

    An explicit `config['data_dir']` override is the one case where caller
    intent is unambiguous either way, so it is still honored verbatim,
    exactly mirroring `data_dir()`'s own override branch.

    Deliberately a SEPARATE, local, narrowly-scoped helper rather than a new
    public `paths.resolve_data_dir()` -- that non-creating resolver, and the
    tripwire-ordering guarantee it must satisfy, is spec Revision 3's R3-2
    binding on G4 (a later batch); pre-empting its name/shape here would
    collide with that dedicated design work. This helper answers a strictly
    narrower question (path equality for one already-resolved target) and
    carries none of R3-2's "no accessor creates ahead of the tripwire"
    contract.
    """
    from . import paths as _paths

    config = config or {}
    override = str(config.get("data_dir") or "").strip()
    if override:
        d = Path(override).expanduser()
        if not d.is_absolute():
            d = Path(repo_root).resolve() / d
    else:
        d = _paths.per_user_cortex_root() / _paths.install_id(repo_root)
    return d.resolve()


def _is_strictly_inside(path: Path, parent: Path) -> bool:
    """True when `path` is inside `parent` and NOT equal to `parent` itself.
    Both arguments must already be resolved (symlinks/junctions followed)."""
    if path == parent:
        return False
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


# Sentinel returned by `_control_db_has_enrolled_owner()` to distinguish
# "control.db exists but could not be read" from a verified True/False
# enrolled-owner answer (Megumi F1 / `SEC-DATADIRGUARD-9.13.0-P1-001`).
CONTROL_DB_UNREADABLE = "control-db-unreadable"


def _control_db_has_enrolled_owner(data_dir: Path, *, read_only: bool = False) -> "bool | str":
    """SPEC-1 heuristic (batch-1-available half): a `control/control.db`
    with an ENROLLED owner is strong evidence this is a real, live install,
    regardless of what its marker claims.

    Returns:
      - `False` -- VERIFIED: `control.db` does not exist at all. This is
        the ONLY case that means "cleared by this heuristic".
      - `True`  -- VERIFIED: `control.db` was read successfully and has an
        enrolled owner.
      - `False` -- VERIFIED: `control.db` was read successfully and has NO
        enrolled owner.
      - `CONTROL_DB_UNREADABLE` -- `control.db` EXISTS but could not be
        read: locked (`sqlite3.OperationalError: database is locked`),
        corrupt/truncated bytes, permission denied, an unexpected schema,
        or any other exception. FAILS CLOSED (Megumi F1 /
        `SEC-DATADIRGUARD-9.13.0-P1-001`): the caller MUST treat this the
        same as (or more strictly than) "enrolled" -- these failure modes
        are disproportionately evidence of an ACTIVE install (e.g. a
        running Cortex UI service holding control.db open under a WAL
        lock), never evidence it is safe to delete. A directory whose
        control.db cannot be read has NOT been cleared by this heuristic;
        it has been refused by it, with its own distinct refusal code.

    `read_only` (AMD10-86 round 0, pre-review fix -- `ISS-INSTALLLABELADVISORY-
    9.13.0-001`'s own label path, `resolve_install_liveness_label()` below,
    passes `True`; the DEFAULT (`False`) is what `_safe_remove_data_dir_core()`
    still calls, UNCHANGED in effect from before this fix): when `True`,
    opens `control.db` via a `mode=ro` URI filename with a SHORT, bounded
    `_CONTROL_DB_READONLY_TIMEOUT_SECONDS` timeout, instead of an ordinary
    read-write `sqlite3.connect(str(control_db))` with SQLite's own default
    5-second busy timeout. Both the lock-wait bound and the read-write handle
    itself matter here: this function is reached SYNCHRONOUSLY, inside the
    event loop, from `cortex_ui.launcher._post_ready()` on every foreground
    startup -- for a PURELY DIAGNOSTIC label, neither stalling startup for up
    to 5s while a real, running Cortex UI service holds `control.db` open,
    nor holding a write-capable handle against that live database, is
    acceptable. `mode=ro` still never creates the file (the pre-existing
    `is_file()` early return above already guarantees it exists before this
    point is ever reached either way) and a lock/busy condition surfaces as
    `sqlite3.OperationalError` exactly as the default path's does, so it
    still falls through to the SAME `except Exception: return
    CONTROL_DB_UNREADABLE` fail-closed branch below -- read_only changes
    ONLY how the connection is opened, never what a failure means.
    """
    control_db = data_dir / "control" / "control.db"
    if not control_db.is_file():
        return False
    try:
        import sqlite3

        from .control import owner_identity as _owner_identity

        if read_only:
            # `Path.as_uri()` (NOT `.as_posix()`) percent-encodes the path
            # per RFC 8089/3986 -- confirmed against a real path containing
            # spaces (AMD10-86 round 0 verification) -- which is exactly
            # what SQLite's own URI-filename parser expects; this is what
            # makes `mode=ro` safe to use here where the comment on the
            # `else` branch below explains why a NAIVE, non-percent-encoded
            # URI string would not be.
            conn = sqlite3.connect(
                control_db.as_uri() + "?mode=ro",
                uri=True,
                timeout=_CONTROL_DB_READONLY_TIMEOUT_SECONDS,
            )
        else:
            # Plain (non-URI) connect, deliberately: control_db.as_posix() is
            # never percent-encoded, so a URI filename would mis-parse a path
            # containing a space or another URI-special character (a real
            # possibility for a per-user OS data root). This function only ever
            # SELECTs, never writes, so the extra safety a URI-mode=ro connection
            # would add over an ordinary connection is not worth that fragility.
            conn = sqlite3.connect(str(control_db))
        try:
            return bool(_owner_identity.is_enrolled(conn))
        finally:
            conn.close()
    except Exception:
        # Fail CLOSED with a DISTINCT code -- never silently equivalent to
        # a clean "not enrolled" answer. See docstring above (Megumi F1).
        return CONTROL_DB_UNREADABLE


# ===========================================================================
# AMD10-86 (`ISS-INSTALLLABELADVISORY-9.13.0-001`, USER ruling "Fix before
# release"): `resolve_install_liveness_label()` -- the single, read-only
# source of truth for `cortex_ui.launcher`'s LIVE/THROWAWAY/UNMARKED install
# label (both `--print-launcher-dir`'s stderr diagnostic and the foreground
# launcher's own startup banner). Reuses the EXACT SAME SPEC-1 live-signal
# predicates `_safe_remove_data_dir_core()` layers over the G1 marker below
# it -- `_expected_default_data_dir()`, `install_ledger.get_record()`/
# `is_sustained_use()`, the `_THROWAWAY_SIZE_CEILING_BYTES` comparison, and
# `_control_db_has_enrolled_owner()` -- never a hand copy of that logic, so a
# directory `safe_remove_data_dir()` would refuse to remove as live can never
# be mislabeled THROWAWAY by the launcher (spec `docs/superpowers/specs/
# 2026-09-18-cortex-data-dir-delete-guards.md` Revision 2 SPEC-1's own gap,
# disclosed at the time as `ISS-INSTALLLABELADVISORY-9.13.0-001`).
#
# Deliberately READ-ONLY and CHEAP, unlike `_safe_remove_data_dir_core()`:
# no `cortex.install_lock` guard, no directory creation, no marker/ledger/DB
# write of any kind. The four predicates it calls are already read-only --
# `_control_db_has_enrolled_owner()` only ever `SELECT`s against the never-
# encrypted `control/control.db` (see that function's own docstring; control
# identity material is a SEPARATE database from the encrypted `brain.db`,
# confirmed via `cortex.control.owner_identity`'s own module boundary) -- and
# the size-ceiling check is a bare `Path.stat()`, never a `brain.db` open;
# `brain.db` itself is never decrypted here.
#
# AMD10-86 round 0 (pre-review fix): the `control.db` check below calls
# `_control_db_has_enrolled_owner(..., read_only=True)`, NOT that function's
# default read-write connection -- this label is reached SYNCHRONOUSLY,
# inside the event loop, from the foreground launcher's own startup path
# (`cortex_ui.launcher._post_ready()`), so a read-write handle with SQLite's
# default 5s busy timeout could both stall startup for up to 5s against a
# live, lock-holding install AND hold a write-capable handle open for a
# purely diagnostic read. `read_only=True` opens a `mode=ro` URI connection
# with a short, bounded timeout instead -- see that parameter's own
# docstring for the full reasoning and the Windows-path-with-spaces
# verification. `_safe_remove_data_dir_core()` below is UNCHANGED: it still
# calls `_control_db_has_enrolled_owner()` at its default (`read_only=False`).
# ===========================================================================


# AMD10-86 remediation round 1 (CODE-INSTALLLABEL-9.13.0-P3-001, Megumi
# Finding 1): named identifiers for the four SPEC-1 signals
# resolve_install_liveness_label() below evaluates, in the exact order it
# evaluates them. Purely a documentation/test anchor -- NOT consumed by
# resolve_install_liveness_label()'s own OR-chain below, which stays
# byte-for-byte as reviewed and @approved this row. Mirrors
# _SAFE_REMOVE_CORE_LIVE_REGARDLESS_OF_MARKER_SIGNALS, declared immediately
# above _safe_remove_data_dir_core() further down this file -- see that
# constant's own comment. tests/brain/test_recover_purge_data_dir.py::
# TestResolveInstallLivenessLabel::test_spec1_signal_sets_match_between_label_and_purge_core
# asserts the two never drift apart; a future editor who adds a FIFTH
# "treated as live regardless of its marker" signal to either function
# without updating BOTH constants makes that test fail loudly rather than
# silently.
_LABEL_LIVE_REGARDLESS_OF_MARKER_SIGNALS = (
    "own-default",
    "ledger-sustained-use",
    "oversized-brain-db",
    "enrolled-or-unreadable-control-db",
    "unreadable-ledger",
    "undatable-ledger",
)


def _purge_ledger_verdict(segment: str, repo_root: "str | Path", config: "dict | None") -> dict:
    """The ONE reading of the install ledgers that both the purge gate
    (`_safe_remove_data_dir_core`) and the LIVE/THROWAWAY label use, so they cannot
    drift (AMD10-121: `SEC-ENROLLLEDGER-9.13.0-P1-001`, round 2
    `SEC-ENROLLLEDGER-9.13.0-P3-018` and `-P3-019`).

    Reads BOTH the primary per-user ledger and the off-directory mirror ledger
    (G3/R3-1 makes them co-authoritative) through `inspect_ledger()`, never the
    tolerant `get_record()`. Returns `{"state": ..., "reason": ..., "record": ...}`:

      - `"unreadable"` -- a ledger file exists but cannot be read (corrupt or
        malformed), or the mirror root cannot be resolved at all. History cannot be
        established, so the caller must refuse. For this DELETE guard an unresolvable
        mirror fails closed too (the tripwire is loud-not-closed because it runs on
        every open; this runs only on an owner's purge).
      - `"undatable"` -- a readable record for this segment whose timestamps are
        missing or unparseable: damage, not "no sustained use".
      - `"sustained"` -- a readable record shows use spanning the threshold.
      - `"clear"` -- every ledger that exists is readable and none shows sustained
        use; "absent everywhere" is an established "no history". Never raises."""
    locations = []
    try:
        locations.append(("primary", paths.per_user_cortex_root()))
    except Exception as exc:
        # `SEC-ENROLLLEDGER-9.13.0-P3-026`: no file is involved, so this return carries its own
        # cause tag (same class as the mirror-root tag below) and the caller gives it its own
        # remedy instead of the repair-or-remove-that-file text.
        return {
            "state": "unreadable",
            "cause": "primary-root",
            "record": None,
            "reason": f"the primary ledger root cannot be resolved ({exc!r})",
        }
    try:
        locations.append(("mirror", paths.backup_mirror_root(repo_root, config)))
    except Exception as exc:
        return {
            "state": "unreadable",
            "cause": "mirror-root",
            "record": None,
            "reason": (
                f"the backup-mirror ledger root cannot be resolved ({exc!r}), so the mirror "
                "ledger cannot be consulted"
            ),
        }
    from . import install_ledger as _install_ledger

    refusal = None
    for name, root in locations:
        state, data = _install_ledger.inspect_ledger(root)
        if state == "corrupt":
            return {
                "state": "unreadable",
                "record": None,
                "reason": (
                    f"the {name} install ledger ({_install_ledger.LEDGER_FILENAME}) at {root} "
                    "exists but cannot be read (corrupt or malformed)"
                ),
            }
        if state != "ok":
            continue
        record = data["installs"].get(segment)
        if record is None:
            continue
        verdict = _install_ledger.sustained_use_state(
            record, threshold_seconds=paths.LEDGER_SUSTAINED_USE_THRESHOLD_SECONDS
        )
        if verdict == "unknown" and refusal is None:
            refusal = {
                "state": "undatable",
                "record": record,
                "reason": (
                    f"the {name} install ledger at {root} has a record for this install whose "
                    "first_seen_utc / last_open_utc is missing or unparseable"
                ),
            }
        elif verdict == "sustained" and (refusal is None or refusal["state"] != "undatable"):
            refusal = {
                "state": "sustained",
                "record": record,
                "reason": f"the {name} install ledger at {root} shows sustained use",
            }
    return refusal or {"state": "clear", "record": None, "reason": ""}


def resolve_install_liveness_label(
    resolved_target: "str | Path",
    *,
    repo_root: "str | Path",
    config: "dict | None" = None,
) -> "str | None":
    """Best-effort `"LIVE"` / `"THROWAWAY"` / `"UNMARKED"` label for
    `resolved_target` (an already-resolved Cortex data directory -- the
    caller's own resolution, e.g. `cortex_ui.launcher._launcher_dir(...)
    .parent`; this function never re-derives it).

    FAILS TOWARD LIVE, NEVER TOWARD THROWAWAY: each SPEC-1 live signal below
    is evaluated independently and short-circuits on the first `True` --
    but, critically, an EXCEPTION evaluating any ONE signal is treated as
    "cannot rule out live" (counts as that signal firing), never as if the
    signal were simply absent. This is the deliberate asymmetry this
    function exists to enforce: `ISS-INSTALLLABELADVISORY-9.13.0-001` was
    exactly the OPPOSITE failure mode (a THROWAWAY-shaped label on a
    directory a real deletion guard would have refused) -- an unevaluable
    signal defaulting to "no evidence of live" would silently reintroduce
    that same gap one level down.

    If ANY live signal fires, returns `"LIVE"` immediately -- REGARDLESS of
    what the G1 marker (`install_marker.read_marker()`) itself claims,
    matching `_safe_remove_data_dir_core()`'s own "treated as live
    regardless of its marker" framing for these exact four checks. Only
    when EVERY live signal cleanly evaluates `False` does this fall back to
    the marker: `"UNMARKED"` when `read_marker()` returns `None` (that
    function already folds "absent" and "unparseable" together -- see its
    own docstring -- so this label does too, by construction), or the
    marker's own `kind` field, uppercased, otherwise (`write_marker()`
    enforces `kind in {"live", "throwaway"}` at write time, so this is
    always one of those two words for any marker this codebase itself ever
    wrote).

    A hard marker-READ failure (`read_marker()` itself raising -- distinct
    from it cleanly returning `None`; that function's own contract is to
    never raise, so this is a narrow, defense-in-depth case only) returns
    `None`: this label is diagnostic-only, and this ONE specific failure
    should not fabricate a label out of nothing. This can never cause a
    live signal to be lost -- the live-signal checks above always run
    FIRST and independently of the marker; this fallback is only reached
    once every one of them has already cleanly evaluated "no evidence of
    live".

    Never raises."""
    resolved_target = Path(resolved_target).resolve()

    def _signal(compute) -> bool:
        try:
            return bool(compute())
        except Exception:
            # Cannot evaluate this ONE signal -- fail toward LIVE, never
            # toward THROWAWAY (this function's own governing rule above).
            return True

    from . import install_ledger as _install_ledger

    def _ledger_not_clear(segment: str) -> bool:
        # AMD10-121: read BOTH ledgers through `inspect_ledger()` (shared with the purge
        # gate). Anything but "clear" -- unreadable, undatable or sustained -- is LIVE:
        # fail toward LIVE, exactly like `control-db-unreadable`.
        return _purge_ledger_verdict(segment, repo_root, config)["state"] != "clear"

    is_live = (
        _signal(lambda: resolved_target == _expected_default_data_dir(repo_root, config))
        or _signal(lambda: _ledger_not_clear(resolved_target.name))
        or _signal(lambda: (resolved_target / "brain.db").is_file()
                   and (resolved_target / "brain.db").stat().st_size > _THROWAWAY_SIZE_CEILING_BYTES)
        or _signal(lambda: _control_db_has_enrolled_owner(resolved_target, read_only=True)
                   in (True, CONTROL_DB_UNREADABLE))
    )
    if is_live:
        return "LIVE"

    from . import install_marker as _install_marker

    try:
        marker = _install_marker.read_marker(resolved_target)
    except Exception:
        return None
    if marker is None:
        return "UNMARKED"
    return str(marker.get("kind", "unmarked")).upper()


# AMD10-86 remediation round 1 (CODE-INSTALLLABEL-9.13.0-P3-001, Megumi
# Finding 1): named identifiers for _safe_remove_data_dir_core()'s own four
# "treated as live regardless of its marker" refusal triggers below (three
# carry that literal phrase in their own "reason" strings --
# ledger-sustained-use, the brain.db size ceiling, and the enrolled-owner
# branch of not-throwaway; own-default is the fourth -- it is checked
# BEFORE the marker is even read, which is why it does not need the phrase
# to have the same "regardless of the marker" effect). Purely a
# documentation/test anchor -- NOT consumed by this function's own code
# below, which stays byte-for-byte untouched by this row (see the AMD10-86
# boundary comment above resolve_install_liveness_label() above). Mirrors
# _LABEL_LIVE_REGARDLESS_OF_MARKER_SIGNALS, declared immediately above
# resolve_install_liveness_label() above this function -- see that
# constant's own comment for the test that keeps the two from drifting
# apart.
_SAFE_REMOVE_CORE_LIVE_REGARDLESS_OF_MARKER_SIGNALS = (
    "own-default",
    "ledger-sustained-use",
    "oversized-brain-db",
    "enrolled-or-unreadable-control-db",
    "unreadable-ledger",
    "undatable-ledger",
)


class _RemoveTreeFailed(Exception):
    """The final `shutil.rmtree` of `_safe_remove_data_dir_core()` failed
    (`ISS-INSTALLLOCKRACE-9.13.0-001`). Private: never escapes the public
    callers, which turn it into a typed `remove-failed` result."""

    def __init__(self, target: Path, cause: OSError) -> None:
        super().__init__(str(cause))
        self.target = target
        self.cause = cause


def _run_remove_core(
    resolved_target: Path,
    repo_root: "str | Path",
    config: "dict | None",
    **core_kwargs,
) -> dict:
    """Run `_safe_remove_data_dir_core()` and return its result, converting a
    failed final delete into a TYPED `remove-failed` result so a purge never
    raises for an expected filesystem condition (WinError 145 when something
    was created in the directory while it was being deleted)."""
    try:
        return _safe_remove_data_dir_core(resolved_target, repo_root, config, **core_kwargs)
    except _RemoveTreeFailed as failure:
        return {
            "ok": False,
            "code": "remove-failed",
            "reason": (
                f"{failure.target} could not be fully removed "
                f"({type(failure.cause).__name__}: {failure.cause}); it may be partly "
                "deleted -- check what remains, then retry; if the retry refuses "
                "(for example marker-missing), manual removal of what remains may be needed"
            ),
        }


def _safe_remove_data_dir_core(
    resolved_target: Path,
    repo_root: "str | Path",
    config: "dict | None",
    *,
    skip_enrolled_owner_check: bool = False,
) -> dict:
    """Shared decision core of `safe_remove_data_dir()` (the ordinary G2
    path) and `attest_throwaway_and_remove()` (the ISS-DATADIRGUARD-9.13.0-
    P2-001 Typed human-only ceremony) -- factored out in AMD10-55 batch 3
    round 1 remediation so the two callers cannot drift into checking these
    guards two different ways. `resolved_target` MUST already be
    `Path(...).resolve()`d and confirmed `is_dir()` by the caller (this
    function does not re-check either -- both callers already do their own
    `target-not-found` refusal before reaching here).

    `skip_enrolled_owner_check=True` lifts ONLY the SPEC-1 spoofing guard's
    enrolled-control.db-owner branch below -- the USER's own ruling on the
    ceremony (recorded verbatim in the domain record) is explicit that the
    ceremony "mirrors the G2 `--live` pattern" and lifts exactly one
    refusal. Every OTHER check in this function -- containment, own-default,
    the G1 throwaway marker, the ledger sustained-use heuristic, the size
    ceiling, and `control-db-unreadable`'s own fail-closed behavior -- is
    UNCONDITIONAL regardless of this flag, so `safe_remove_data_dir()` (the
    non-ceremony path) is never weakened by this refactor: it always calls
    this function with the flag at its default (`False`).

    Returns the same shape `safe_remove_data_dir()` has always returned --
    see that function's own docstring for the full refusal-code table.
    """
    from . import paths as _paths

    per_user_root = _paths.per_user_cortex_root()
    if not _is_strictly_inside(resolved_target, per_user_root):
        return {
            "ok": False,
            "code": "outside-root",
            "reason": (
                f"{resolved_target} does not resolve strictly inside the per-user "
                f"Cortex root ({per_user_root}) -- refusing (no symlink/junction "
                "escape, never the root itself)"
            ),
        }

    own_default = _expected_default_data_dir(repo_root, config)
    if resolved_target == own_default:
        return {
            "ok": False,
            "code": "own-default",
            "reason": (
                f"{resolved_target} is the invoking repo's own default Cortex data "
                "directory -- refusing to delete it via the throwaway-cleanup path"
            ),
        }

    from . import install_marker as _install_marker

    # AMD10-55 batch 3 (SEC-DATADIRGUARD-9.13.0-P3-003): hold the SAME
    # per-directory install guard lock cortex.paths.data_dir() acquires
    # around its own marker read-decide-write sequence (SEC-DATADIRGUARD-
    # 9.13.0-P3-002), spanning the marker read below through the actual
    # shutil.rmtree() call. This closes the TOCTOU window between this
    # function's own refusal checks and the delete: a concurrent data_dir()
    # open of THIS SAME resolved_target can no longer interleave between
    # "we decided this is safe to remove" and "we removed it" -- either the
    # opener's marker/ledger write happens-before this function's checks (so
    # this function sees the fresh, correct state and (usually) refuses),
    # or this function's delete happens-before the opener even starts (so
    # the opener correctly treats the now-missing directory as a fresh
    # create). See cortex.install_lock's own module docstring for the full
    # race description shared by both call sites.
    from . import install_lock as _install_lock

    # ISS-INSTALLLOCKRACE-9.13.0-001: the lock is the SIBLING file in the parent
    # directory that `cortex.paths.data_dir()` takes (install_lock.
    # sibling_lock_path), not a file inside `resolved_target` -- a lock inside
    # the directory is deleted by the very rmtree below, so an opener racing
    # this purge lost its lock mid-way and either wrote a marker into a deleted
    # directory or created files in the half-deleted one (rmdir then failed
    # with WinError 145). With the lock outside, an opener waits for this
    # function to finish and then sees the directory as simply absent.
    with _install_lock.acquire_install_guard_lock(
        resolved_target,
        lock_file=_install_lock.sibling_lock_path(resolved_target),
    ) as _install_guard_held:
        # ISS-PURGEUNLOCKED-9.13.0-001 (Toji SYS-TOJI-509, owner decision "Fail
        # closed", 2026-12-16): acquire_install_guard_lock() yields False when the
        # lock could not be taken (a live holder outlasted the wait, or the lock file
        # could not be created). For an opener that degrade is advisory, but a PURGE
        # is destructive: deleting without the lock is exactly the interleave the lock
        # exists to prevent. So refuse, and delete nothing.
        if not _install_guard_held:
            return {
                "ok": False,
                "code": "install-lock-unavailable",
                "reason": (
                    f"could not take the install guard lock for {resolved_target} "
                    "(another process holds it, or its lock file could not be created) "
                    "-- refusing to delete without it; nothing was removed. Retry once "
                    "the other process (an opener, a purge, or the Cortex UI) has finished"
                ),
            }
        marker = _install_marker.read_marker(resolved_target)
        if marker is None:
            return {
                "ok": False,
                "code": "marker-missing",
                "reason": (
                    f"{resolved_target} has no readable install marker "
                    f"({_install_marker.MARKER_FILENAME}) -- refusing (G1 marker is "
                    "required evidence before any delete)"
                ),
            }

        if marker.get("kind") != _install_marker.KIND_THROWAWAY:
            return {
                "ok": False,
                "code": "not-throwaway",
                "reason": (
                    f"{resolved_target}'s install marker records kind={marker.get('kind')!r}, "
                    "not 'throwaway' -- refusing"
                ),
            }

        # AMD10-55 batch 2 (G4, SEC-DATADIRGUARD-9.13.0-P1-002): a throwaway
        # marker set at creation time (e.g. by an ambient DZP_CORTEX_THROWAWAY=1
        # left over in an operator's shell) cannot be un-set by this codebase's
        # own G1 rules -- but the install ledger's first_seen_utc/last_open_utc
        # span is independent, ever-growing evidence a marker cannot lie about
        # after the fact. A short-lived e2e throwaway install never reaches the
        # sustained-use threshold; a directory used across days/weeks does.
        from . import install_ledger as _install_ledger

        #
        # AMD10-121 (`SEC-ENROLLLEDGER-9.13.0-P1-001`, HIGH, USER ruling 2026-10-05):
        # this gate used to read through the tolerant `get_record()`, which turns an
        # UNREADABLE ledger into "no record" -- so one malformed sibling record
        # anywhere in the shared machine-wide file hid this install's own sustained-
        # use history and the purge could reach `shutil.rmtree`. It now reads through
        # `inspect_ledger()` and FAILS CLOSED: when the ledger state cannot be
        # established the purge refuses. An ABSENT ledger remains an established
        # "no history" (a throwaway that never reached a ledger), as before.
        # Round 2 (`SEC-ENROLLLEDGER-9.13.0-P3-018`, `-P3-019`): the verdict reads the
        # primary AND the mirror ledger, and a record that cannot be dated is "unknown",
        # not "no sustained use".
        _ledger_verdict = _purge_ledger_verdict(resolved_target.name, repo_root, config)
        if _ledger_verdict["state"] == "unreadable":
            if _ledger_verdict.get("cause") == "mirror-root":
                # `SEC-ENROLLLEDGER-9.13.0-P3-023`: no file is involved, so the remedy is
                # the setting, never "repair or remove that file".
                remedy = (
                    "No ledger was modified. Correct the backup mirror location -- the "
                    "`backup.mirror_dir` setting in the Cortex config or the "
                    "`DZP_CORTEX_MIRROR_DIR` environment variable -- so that it resolves "
                    "outside the per-user Cortex root and this install's data directory, "
                    "then retry (SEC-ENROLLLEDGER-9.13.0-P3-018)"
                )
            elif _ledger_verdict.get("cause") == "primary-root":
                # `SEC-ENROLLLEDGER-9.13.0-P3-026`: likewise no file is involved -- the
                # per-user Cortex location itself cannot be resolved.
                remedy = (
                    "No ledger was modified. Make the per-user Cortex data location "
                    "resolvable -- on Windows set LOCALAPPDATA, elsewhere set XDG_DATA_HOME "
                    "or make the home directory resolvable -- then retry "
                    "(SEC-ENROLLLEDGER-9.13.0-P3-026)"
                )
            else:
                remedy = (
                    "No ledger was modified. Repair or remove that file (see "
                    "docs/guides/CORTEX_DATA_SAFETY.md section 6; removing it makes Cortex "
                    "treat installs as brand-new), then retry (SEC-ENROLLLEDGER-9.13.0-P1-001)"
                )
            return {
                "ok": False,
                "code": "ledger-unreadable",
                "reason": (
                    f"{_ledger_verdict['reason']}, so {resolved_target}'s usage history cannot "
                    "be established -- treated as live regardless of its marker, refusing. "
                    + remedy
                ),
            }
        if _ledger_verdict["state"] == "undatable":
            return {
                "ok": False,
                "code": "ledger-undatable",
                "reason": (
                    f"{_ledger_verdict['reason']}, so {resolved_target}'s usage history cannot "
                    "be established -- treated as live regardless of its marker, refusing. "
                    "No ledger was modified; repair the record (SEC-ENROLLLEDGER-9.13.0-P3-019)"
                ),
            }
        if _ledger_verdict["state"] == "sustained":
            ledger_rec = _ledger_verdict["record"]
            return {
                "ok": False,
                "code": "ledger-sustained-use",
                "reason": (
                    f"{resolved_target}'s install ledger shows sustained use spanning at "
                    f"least {paths.LEDGER_SUSTAINED_USE_THRESHOLD_SECONDS} seconds "
                    f"(first_seen_utc={ledger_rec.get('first_seen_utc')!r}, "
                    f"last_open_utc={ledger_rec.get('last_open_utc')!r}; {_ledger_verdict['reason']}) "
                    "-- treated as live regardless of its marker (SPEC-1 spoofing guard)"
                ),
            }

        brain_db = resolved_target / "brain.db"
        if brain_db.is_file() and brain_db.stat().st_size > _THROWAWAY_SIZE_CEILING_BYTES:
            return {
                "ok": False,
                "code": "not-throwaway",
                "reason": (
                    f"{resolved_target}'s brain.db is {brain_db.stat().st_size} bytes, "
                    f"exceeding the throwaway ceiling ({_THROWAWAY_SIZE_CEILING_BYTES} bytes) "
                    "-- treated as live regardless of its marker (SPEC-1 spoofing guard)"
                ),
            }

        _owner_check = _control_db_has_enrolled_owner(resolved_target)
        if _owner_check == CONTROL_DB_UNREADABLE:
            return {
                "ok": False,
                "code": CONTROL_DB_UNREADABLE,
                "reason": (
                    f"{resolved_target}'s control/control.db exists but could not be "
                    "read (locked, corrupt, permission error, or unexpected schema) -- "
                    "refusing: an unreadable control.db is treated as evidence of an "
                    "ACTIVE install, never as 'not enrolled' (Megumi F1 / "
                    "SEC-DATADIRGUARD-9.13.0-P1-001)"
                ),
            }
        if _owner_check is True and not skip_enrolled_owner_check:
            return {
                "ok": False,
                "code": "not-throwaway",
                "reason": (
                    f"{resolved_target}'s control/control.db has an ENROLLED owner -- "
                    "treated as live regardless of its marker (SPEC-1 spoofing guard)"
                ),
            }

        # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-007, Megumi condition 7d + round 1 finding 7): a running
        # Cortex UI service holds `<dir>/service.lock` for its whole life. Deleting the directory under it is
        # exactly the damage the lock exists to prevent, so a held lock refuses the purge (fail SAFE: an
        # unprobeable lock file counts as held). The probe runs HERE, inside the install guard lock and
        # immediately before the delete, so a launcher that opened the directory between an earlier check and
        # the delete is not excluded. The stale `service.lock`/`service.lock.info` of a service that is NOT
        # running are known runtime files and never block anything.
        from . import service_lock as _service_lock

        if _service_lock.lock_is_held(resolved_target):
            return {
                "ok": False,
                "code": "service-running",
                "reason": (
                    f"a Cortex UI service holds the install's service lock in {resolved_target} "
                    f"({_service_lock.describe_holder(_service_lock.read_holder_info(resolved_target))}); "
                    "stop it first -- refusing to delete a data directory a live service is using"
                ),
            }

        try:
            shutil.rmtree(resolved_target)
        except OSError as exc:
            # ISS-INSTALLLOCKRACE-9.13.0-001: a failed delete (a file another
            # process holds open, or one created in the directory after the
            # decision above -- WinError 145 "directory not empty") is an
            # expected filesystem condition. It leaves this block (releasing the
            # install guard lock) as a private exception that the two public
            # callers convert into the typed `remove-failed` result, so this
            # function's own set of refusal branches -- which a structural test
            # pins one by one against the live-regardless-of-marker signals --
            # is unchanged: `remove-failed` says nothing about whether the
            # install was live, only that the delete did not complete.
            raise _RemoveTreeFailed(resolved_target, exc) from exc
        return {"ok": True, "removed": str(resolved_target)}


def safe_remove_data_dir(
    target: "str | Path",
    *,
    repo_root: "str | Path",
    config: "dict | None" = None,
    live: bool = False,
) -> dict:
    """G2's compute core. Returns:

      - `{"ok": True, "removed": <str absolute path>}` after an actual
        deletion, or
      - `{"ok": False, "code": <str>, "reason": <str>}` on refusal --
        NEVER raises for any of these expected-refusal conditions.

    Refusal codes (spec order, batch-1 scope):
      - `"live-unavailable"`       -- `live=True` (always refused, see
                                       `_LIVE_UNAVAILABLE_REASON`)
      - `"outside-root"`           -- target does not resolve strictly
                                       inside the per-user Cortex root (no
                                       symlink/junction escape, never the
                                       root itself)
      - `"own-default"`            -- target IS the invoking repo's own
                                       default data directory
      - `"marker-missing"`         -- no readable install marker (G1)
      - `"not-throwaway"`          -- marker kind != "throwaway", OR one of
                                       the batch-1 spoof heuristics
                                       (oversized brain.db / control.db has
                                       an enrolled owner) overrides a
                                       throwaway claim
      - `"control-db-unreadable"`  -- `control/control.db` exists but could
                                       not be read (locked, corrupt,
                                       permission error, unexpected schema)
                                       -- FAILS CLOSED, refused the same as
                                       a confirmed live install (Megumi F1
                                       / `SEC-DATADIRGUARD-9.13.0-P1-001`)
      - `"ledger-unreadable"`      -- the install ledger (`installs.json`) exists
                                       but cannot be read, so this install's
                                       sustained-use history cannot be
                                       established -- FAILS CLOSED (AMD10-121,
                                       `SEC-ENROLLLEDGER-9.13.0-P1-001`); also
                                       raised when the BACKUP-MIRROR ledger is
                                       unreadable or its root cannot be resolved
                                       (`SEC-ENROLLLEDGER-9.13.0-P3-018`)
      - `"ledger-undatable"`       -- a ledger record for this install has missing
                                       or unparseable timestamps, so sustained use
                                       cannot be established -- FAILS CLOSED
                                       (`SEC-ENROLLLEDGER-9.13.0-P3-019`)
      - `"target-not-found"`       -- target does not exist at all
      - `"service-running"`        -- a Cortex UI service holds the install's
                                       `service.lock` (AMD10-102a1,
                                       `SEC-GATECOMMIT-9.13.0-P2-007`)
      - `"remove-failed"`          -- the final delete failed part-way (a file in use
                                       or created after the decision); the directory
                                       may be partly removed
                                       (`ISS-INSTALLLOCKRACE-9.13.0-001`)
      - `"install-lock-unavailable"` -- the install guard lock could not be taken
                                       (a live holder outlasted the wait, or the
                                       lock file could not be created). A purge
                                       FAILS CLOSED here and removes nothing; the
                                       lock stays advisory for openers only
                                       (`ISS-PURGEUNLOCKED-9.13.0-001`)

    AMD10-55 batch 3 round 1 remediation: the decision logic below `live`/
    `target-not-found` now lives in the shared `_safe_remove_data_dir_core()`
    helper (also used by the ISS-DATADIRGUARD-9.13.0-P2-001 ceremony below)
    -- byte-for-byte the same checks, in the same order, as before this
    refactor; this function's own behavior and refusal codes are unchanged.
    """
    if live:
        return {"ok": False, "code": "live-unavailable", "reason": _LIVE_UNAVAILABLE_REASON}

    resolved_target = Path(target).resolve()

    if not resolved_target.is_dir():
        return {
            "ok": False,
            "code": "target-not-found",
            "reason": f"{resolved_target} does not exist or is not a directory",
        }

    return _run_remove_core(resolved_target, repo_root, config)


# ===========================================================================
# ISS-DATADIRGUARD-9.13.0-P2-001 (AMD10-55 batch 3 round 1 remediation): the
# "Typed human-only ceremony" -- an interactive-TTY-only purge path for
# throwaway-declared e2e install debris that happens to have enrolled a real
# control.db owner during its own test run. USER ruling (recorded verbatim
# in the domain record, cited in this row's dispatch): "'Typed human-only
# ceremony (Recommended)' = an interactive-TTY-only purge option; operator
# types the exact install segment and confirms credential destruction;
# allowed ONLY when the install ledger recorded declared_kind throwaway at
# creation, never for a ledger-live install; agents cannot run it; mirrors
# the G2 --live pattern."
#
# This function lifts ONLY `_safe_remove_data_dir_core()`'s enrolled-owner
# refusal (via `skip_enrolled_owner_check=True`) -- every other guard stays
# unconditional: containment, own-default, the G1 throwaway marker, the
# ledger sustained-use heuristic, the size ceiling, and control-db-
# unreadable's own fail-closed behavior. The non-ceremony `safe_remove_
# data_dir()` above is completely untouched by this addition -- it still
# always calls the shared core with the flag at its default (skip=False),
# so an enrolled-owner install is refused exactly as before this batch.
# ===========================================================================

#: The exact phrase an operator must type, verbatim, to confirm they
#: understand this ceremony will destroy any enrolled owner's credential
#: material. A single, fixed, non-negotiable string -- not configurable,
#: exactly like the install-segment match itself.
ATTEST_CONFIRMATION_PHRASE = "DESTROY ENROLLED OWNER CREDENTIALS"


def _strip_one_trailing_newline(s: str) -> str:
    """Removes exactly ONE trailing newline (`\\r\\n` or `\\n`) from `s`, and
    nothing else -- per this ceremony's own "exact match; no trimming beyond
    a trailing newline" requirement. A raw `sys.stdin` read (as opposed to
    `input()`, which already strips its own trailing newline) keeps the
    newline; this normalizes that ONE difference without silently trimming
    leading/trailing spaces or any other whitespace, which the ceremony
    treats as significant (an exact match is exactly that)."""
    if s.endswith("\r\n"):
        return s[:-2]
    if s.endswith("\n"):
        return s[:-1]
    return s


def attest_throwaway_and_remove(
    target: "str | Path",
    *,
    repo_root: "str | Path",
    config: "dict | None" = None,
    stdin_isatty: bool,
    stdout_isatty: bool,
    typed_segment: str,
    typed_confirmation: str,
) -> dict:
    """ISS-DATADIRGUARD-9.13.0-P2-001's Typed human-only ceremony -- the
    ONLY sanctioned way to remove a throwaway-declared Cortex data directory
    whose `control/control.db` has an ENROLLED owner (the one case
    `safe_remove_data_dir()` above always refuses, by design, per Megumi's
    prior ruling that this is a security-sensitive policy decision requiring
    explicit USER sign-off -- see this row's own implementation record for
    the full escalation history).

    NEVER raises for any of these expected-refusal conditions -- returns
    `{"ok": True, "removed": <str>}` after an actual deletion, or
    `{"ok": False, "code": <str>, "reason": <str>}` on refusal, matching
    `safe_remove_data_dir()`'s own typed-result convention.

    Refusal codes, checked IN THIS ORDER (fail fast on the cheapest/most
    fundamental check first):
      - `"not-a-tty"`            -- `stdin_isatty` and/or `stdout_isatty` is
                                     `False`. THIS is what makes "agents
                                     cannot run it" true -- there is no env
                                     var, flag, or config key anywhere in
                                     this function that bypasses this check.
                                     **Limit, stated honestly**: `isatty()`
                                     proves an interactive terminal is
                                     attached to this process; it does NOT
                                     prove a human is physically at the
                                     keyboard -- a pseudo-TTY (e.g. one
                                     allocated by an automation harness) can
                                     still satisfy it. This function's
                                     safety rests on requiring genuine
                                     terminal attachment plus two distinct
                                     typed confirmations, not on `isatty()`
                                     alone being unforgeable.
      - `"target-not-found"`     -- target does not exist or is not a
                                     directory.
      - `"outside-root"`         -- target does not resolve strictly inside
                                     the per-user Cortex root (same check as
                                     `safe_remove_data_dir()`'s own).
      - `"ledger-missing"`       -- the per-user install ledger (G4) has no
                                     record for this exact resolved segment
                                     name -- covers BOTH a genuinely missing
                                     record and an unreadable/malformed
                                     ledger file (`install_ledger.read_ledger()`
                                     never raises and degrades to "no
                                     records" on either condition, so both
                                     collapse to this one code; see that
                                     module's own docstring). A missing or
                                     unreadable ledger is NEVER treated as
                                     evidence of throwaway status -- fail
                                     closed.
      - `"ledger-not-throwaway"` -- the ledger record exists but its
                                     `declared_kind` (recorded once, at
                                     first-ever-open, never rewritten
                                     afterward) is NOT `"throwaway"` -- this
                                     is what makes the ceremony "NEVER
                                     available for a ledger-live install"
                                     true.
      - `"segment-mismatch"`     -- the operator's typed install segment did
                                     not EXACTLY match the resolved target's
                                     directory name (only a single trailing
                                     newline is stripped -- see
                                     `_strip_one_trailing_newline()`).
      - `"confirmation-mismatch"`-- the operator's typed confirmation phrase
                                     did not EXACTLY match
                                     `ATTEST_CONFIRMATION_PHRASE`.
      - Any refusal code `_safe_remove_data_dir_core()` can return
        (`"marker-missing"`, `"not-throwaway"` [size ceiling only -- the
        enrolled-owner branch is the ONE thing this ceremony lifts],
        `"control-db-unreadable"`, `"ledger-sustained-use"`, `"own-default"`)
        -- every one of THOSE guards still applies, unconditionally, even
        once every ceremony-specific check above has passed. This is what
        makes "every other guard still applies unchanged" true.

    Nothing is deleted on any refusal -- exactly as `safe_remove_data_dir()`.
    """
    if not (stdin_isatty and stdout_isatty):
        return {
            "ok": False,
            "code": "not-a-tty",
            "reason": (
                "this ceremony requires an interactive terminal on BOTH stdin and "
                "stdout -- refusing. This is what makes 'agents cannot run it' true: "
                "no environment variable, CLI flag, or config key bypasses this "
                "check. NOTE: a pseudo-TTY can still satisfy isatty() -- this check "
                "proves an interactive terminal is attached, not that a human is "
                "physically at the keyboard; safety here rests on that PLUS two "
                "distinct typed confirmations below, never on this check alone."
            ),
        }

    resolved_target = Path(target).resolve()
    if not resolved_target.is_dir():
        return {
            "ok": False,
            "code": "target-not-found",
            "reason": f"{resolved_target} does not exist or is not a directory",
        }

    from . import install_ledger as _install_ledger
    from . import paths as _paths

    per_user_root = _paths.per_user_cortex_root()
    if not _is_strictly_inside(resolved_target, per_user_root):
        return {
            "ok": False,
            "code": "outside-root",
            "reason": (
                f"{resolved_target} does not resolve strictly inside the per-user "
                f"Cortex root ({per_user_root}) -- refusing (no symlink/junction "
                "escape, never the root itself)"
            ),
        }

    # CODE-DATADIRGUARD-9.13.0-P3-001 (Megumi Tier-3 re-review, AMD10-55 batch 3 round 2, NEWID-G):
    # this read runs BEFORE the interactive typed-segment/typed-confirmation prompts below (which,
    # for a real human, can take seconds to minutes) and OUTSIDE _safe_remove_data_dir_core()'s
    # per-directory install_lock critical section -- so its TOCTOU-safety rests ENTIRELY on
    # install_ledger.record_open()'s write-once rule for declared_kind
    # (cortex/install_ledger.py: "if declared_kind is not None and 'declared_kind' not in rec:
    # rec['declared_kind'] = declared_kind" -- first write wins, never rewritten afterward). If a
    # future record_open() change ever weakens that guarantee, this check stops being trustworthy
    # evidence "at creation" with no warning at this call site. Pinned by
    # tests/brain/test_recover_purge_data_dir.py::TestAttestThrowawayAndRemove::
    # test_declared_kind_write_once_invariant_holds_at_the_ceremonys_own_call_site.
    ledger_rec = _install_ledger.get_record(per_user_root, resolved_target.name)
    if ledger_rec is None:
        return {
            "ok": False,
            "code": "ledger-missing",
            "reason": (
                f"the install ledger at {per_user_root} has no record for "
                f"{resolved_target.name!r} (or the ledger itself is missing/unreadable) "
                "-- refusing. This ceremony requires declared_kind='throwaway' recorded "
                "in the ledger at creation time; a missing or unreadable ledger record "
                "is never treated as evidence of throwaway status."
            ),
        }
    if ledger_rec.get("declared_kind") != "throwaway":
        return {
            "ok": False,
            "code": "ledger-not-throwaway",
            "reason": (
                f"the install ledger records declared_kind={ledger_rec.get('declared_kind')!r} "
                f"for {resolved_target.name!r}, not 'throwaway' -- refusing. This ceremony is "
                "NEVER available for a ledger-live install."
            ),
        }

    if _strip_one_trailing_newline(typed_segment) != resolved_target.name:
        return {
            "ok": False,
            "code": "segment-mismatch",
            "reason": (
                "the typed install segment did not exactly match "
                f"{resolved_target.name!r} -- refusing, nothing deleted"
            ),
        }

    if _strip_one_trailing_newline(typed_confirmation) != ATTEST_CONFIRMATION_PHRASE:
        return {
            "ok": False,
            "code": "confirmation-mismatch",
            "reason": (
                "the typed confirmation phrase did not exactly match "
                f"{ATTEST_CONFIRMATION_PHRASE!r} -- refusing, nothing deleted"
            ),
        }

    return _run_remove_core(
        resolved_target, repo_root, config, skip_enrolled_owner_check=True
    )


# ===========================================================================
# AMD10-55 batch 2 (G3, `ISS-LIVEDATADIRDELETE-9.13.0-001`): off-directory
# backup mirror. See docs/superpowers/specs/2026-09-18-cortex-data-dir-
# delete-guards.md section "G3" and Revision 3 R3-3. `paths.backup_mirror_root()`
# resolves and containment-checks the mirror location; the two functions
# below do the actual file copying, fail-soft (never raise) in both
# directions.
#
# DISCLOSED BATCH-2 SCOPE LIMIT: `mirror_backup()` is wired as a best-effort
# trailing step of `Store.backup_db()` (optional `mirror_dir` param, default
# None -- zero behavior change for every existing caller that omits it) and
# of the two brain.py CLI backup call sites (`reset`, `restore`). It is NOT
# yet wired into every OTHER internal `backup_db()` call site across the
# codebase (e.g. Store's own automatic backups during ordinary index
# operations) -- disclosed, not silent; see this row's implementation
# record for the full list and the reasoning.
# ===========================================================================


def _copy_atomically(src: Path, dst: Path) -> None:
    """Copy `src` to `dst` through a temp name in the SAME directory, flush it to disk, then `os.replace` it into
    place, so `dst` is always either the old complete file or the new complete file, never a partial one. The temp
    name starts with a dot and ends in `.tmp`, so it can never match the `brain-*.db` glob a restore reads. A
    failed copy removes its temp (best effort) and re-raises."""
    tmp = dst.with_name(f".{dst.name}.{_secrets.token_hex(6)}.tmp")
    try:
        shutil.copy2(str(src), str(tmp))
        with open(tmp, "r+b") as handle:
            os.fsync(handle.fileno())
        os.replace(tmp, dst)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def mirror_backup(data_dir: "str | Path", mirror_dir: "str | Path") -> dict:
    """Best-effort, fail-soft mirror of one data directory's recoverable
    content into `mirror_dir` (a caller-resolved, already containment-checked
    location -- see `paths.backup_mirror_root()`): the NEWEST
    `backups/brain-*.db` file plus its `.manifest.json` sibling (if any),
    `brain.db.salt` (if present -- the single point of total loss for an
    encrypted install without which the encrypted DB can never be opened
    again), `control/control.db` (if present), and every `memories/*.jsonl`
    file (if the directory exists). NEVER raises -- returns
    `{"ok": True, "copied": [...]}` or `{"ok": False, "reason": str}`. A
    mirror failure must NEVER abort or block the PRIMARY backup this is
    always called alongside (see call sites)."""
    try:
        data_dir = Path(data_dir)
        mirror_dir = Path(mirror_dir)
        mirror_dir.mkdir(parents=True, exist_ok=True)
        recovery.ensure_owner_only_dir(mirror_dir)

        copied: "list[str]" = []

        backups_dir = data_dir / "backups"
        if backups_dir.is_dir():
            candidates = sorted(backups_dir.glob("brain-*.db"))
            if candidates:
                latest = candidates[-1]
                dst = mirror_dir / latest.name
                # The manifest goes first, so a database in the mirror always has its manifest beside it
                # (a manifest whose database never arrived is harmless: restore is driven by the database).
                manifest_src = Path(str(latest) + ".manifest.json")
                if manifest_src.is_file():
                    _copy_atomically(manifest_src, mirror_dir / manifest_src.name)
                    copied.append(manifest_src.name)
                _copy_atomically(latest, dst)
                copied.append(dst.name)

        salt_src = data_dir / "brain.db.salt"
        if salt_src.is_file():
            shutil.copy2(str(salt_src), str(mirror_dir / salt_src.name))
            copied.append(salt_src.name)

        control_src = data_dir / "control" / "control.db"
        if control_src.is_file():
            control_dst_dir = mirror_dir / "control"
            # Remediation round 3 (Megumi NEWID-D / SEC-DATADIRGUARD-9.13.0-P3-005):
            # owner-only hardening, matching in-dir backups' own hardening
            # (spec G3: "with the same owner-only hardening ... as in-dir
            # backups") -- a bare .mkdir(exist_ok=True) left this
            # POSIX-mode-dependent on the process umask instead.
            recovery.ensure_owner_only_dir(control_dst_dir)
            shutil.copy2(str(control_src), str(control_dst_dir / "control.db"))
            copied.append("control/control.db")

        mem_src_dir = data_dir / "memories"
        if mem_src_dir.is_dir():
            mem_dst_dir = mirror_dir / "memories"
            recovery.ensure_owner_only_dir(mem_dst_dir)
            for f in mem_src_dir.glob("*.jsonl"):
                shutil.copy2(str(f), str(mem_dst_dir / f.name))
                copied.append(f"memories/{f.name}")

        return {"ok": True, "copied": copied}
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}


def _choose_mirror_copy(backups: "list[Path]", notes: "list[str]") -> "tuple[Path | None, str | None]":
    """Pick the mirrored `brain-*.db` to restore: the newest one whose bytes match the digest in its manifest.
    A newer copy that fails is skipped (and named in `notes`) in favour of an older one that verifies. When no copy
    has a usable manifest the newest is used, with a warning note (the old behaviour: nothing can be checked). When
    copies have manifests and every one fails, nothing is restored: returns `(None, reason)`. Never prints (this
    module computes, `brain.py` renders `notes`)."""
    unverifiable: "list[Path]" = []
    mismatched = 0
    for candidate in reversed(backups):
        try:
            manifest = recovery.read_manifest(candidate)
        except Exception:
            manifest = None
        if manifest is None:
            unverifiable.append(candidate)
            continue
        try:
            matches = recovery.sha256_digest(candidate) == manifest.integrity_digest
        except OSError:
            matches = False
        if matches:
            if candidate is not backups[-1]:
                notes.append(
                    f"newer mirrored copies were skipped because they did not match their manifest or had none; "
                    f"restored the newest copy that verifies ({candidate.name})"
                )
            return candidate, None
        mismatched += 1
        notes.append(f"mirrored copy {candidate.name} does not match its manifest digest; skipped")
    if unverifiable:
        notes.append(
            f"WARNING: no mirrored copy could be checked against a manifest; restored the newest "
            f"({unverifiable[0].name}) unverified"
        )
        return unverifiable[0], None
    return None, (
        "every mirrored backup fails the digest in its manifest, so none was restored; "
        f"{mismatched} copy(ies) were checked"
    )


def recover_from_mirror(
    data_dir: "str | Path", mirror_dir: "str | Path", *, allow_cross_install: bool = False
) -> dict:
    """Restore `data_dir` (must be EMPTY or MISSING -- never overwrites live
    content) from `mirror_dir`'s mirrored content (the newest
    `brain-*.db`/manifest as `brain.db`/`brain.db.manifest.json`,
    `brain.db.salt`, `control/control.db`, `memories/*.jsonl`). NEVER
    raises. Does NOT restore a G1 install marker -- the next
    `paths.data_dir()` call on the recovered directory correctly backfills a
    fresh `live` marker (a recovered directory must never be silently
    treated as throwaway).

    Identity check (`SEC-DATADIRGUARD-9.13.0-P3-008`, Megumi re-review
    NEWID-G): by construction, the SANCTIONED default resolution
    (`paths.resolve_mirror_install_dir()`, used by every call site that does
    not pass an explicit `--mirror-dir`) always names `mirror_dir` after
    `data_dir`'s own install segment (`Path(data_dir).name ==
    Path(mirror_dir).name`). An explicit, operator-supplied `--mirror-dir`
    naming a DIFFERENT segment was previously restored silently -- `rc=0`,
    no signal at all that the content being restored belongs to a different
    install. This function now refuses that case by default (a real,
    testable identity check, not merely a documented residual) UNLESS the
    caller explicitly passes `allow_cross_install=True` -- preserving
    Megumi's own prior ruling that a deliberate manual recovery into a
    renamed/relocated install (the one legitimate reason to point
    `--mirror-dir` at a differently-named segment) must remain possible, just
    never silent. The default (non-`--mirror-dir`) flow never triggers this
    check at all, since its segment names always match by construction."""
    try:
        data_dir = Path(data_dir)
        mirror_dir = Path(mirror_dir)
        if not mirror_dir.is_dir():
            return {"ok": False, "reason": f"mirror directory {mirror_dir} does not exist"}
        segment_mismatch = mirror_dir.name != data_dir.name
        if segment_mismatch and not allow_cross_install:
            return {
                "ok": False,
                "reason": (
                    f"mirror directory {mirror_dir} is named {mirror_dir.name!r}, which does "
                    f"not match the target install segment {data_dir.name!r} -- refusing an "
                    "implicit cross-install restore (SEC-DATADIRGUARD-9.13.0-P3-008). If this "
                    "is a deliberate manual recovery (e.g. restoring a backup into a renamed "
                    "or relocated install), pass allow_cross_install=True "
                    "(`brain recover --from-mirror --mirror-dir PATH --allow-cross-install`)."
                ),
            }
        # NEWID-D (CODE-RECOVERCLI-9.13.0-P3-001, remediation): `True` only
        # when the override above ACTUALLY changed the outcome (a real
        # segment mismatch was bypassed, not merely passed-but-unneeded).
        # This function stays print-free (matching this module's own
        # compute/render split -- see brain.py's `_recover_cmd`, which is
        # the one that prints the matching stderr NOTE when this is `True`,
        # exactly the same split already used for every other `_recover_cmd`
        # branch in this file). `False` whenever the segments already
        # matched (the sanctioned default flow, which never triggers this
        # check at all) OR when `allow_cross_install` was passed but not
        # actually needed.
        cross_install_override_used = bool(segment_mismatch and allow_cross_install)
        # ISS-INSTALLLOCKCOVERAGE-9.13.0-001: the emptiness check, the directory creation and every copy run
        # under the SIBLING install lock (the one `paths.data_dir()` and `safe_remove_data_dir()` take), so an
        # opener of the same segment cannot create and mark the directory between the check and the copies.
        # The caller (`brain.py`) runs this BEFORE `data_dir()`, so the directory is usually MISSING here; the
        # sibling form needs no directory. A lock that cannot be taken (timeout, or an unwritable parent with no
        # directory) PROCEEDS UNLOCKED, exactly as `data_dir()` does, so override installs stay recoverable;
        # `install_lock` prints its own stderr line. The lock is released BEFORE `regenerate_restore_epoch`
        # below (it may resolve a key from the keyring), and nothing inside the span calls `paths.data_dir()`
        # (the lock is not re-entrant). Residual, not wrapped here: ISS-INSTALLLOCKLATE-9.13.0-001 (late
        # creators after `data_dir()` returns) and ISS-MACOSMIGRATELOCK-9.13.0-001 (the macOS legacy migration).
        from . import install_lock as _install_lock

        with _install_lock.acquire_install_guard_lock(
            data_dir,
            lock_file=_install_lock.sibling_lock_path(data_dir),
            create_lock_parent=True,
        ):
            # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-007): the stale service-lock files of a service that is
            # NOT running are known runtime files, not content, and do not make the directory "non-empty";
            # a restore marker, a staged partial or any other file still does. A directory whose service
            # lock is HELD is in use by a live service and is refused.
            from . import service_lock as _service_lock

            # Exactly ONE more runtime name is ignored: the in-directory guard lock this very call may have just
            # created (when the sibling lock cannot be created, `acquire_install_guard_lock` falls back to
            # `<data_dir>/.dzp-cortex-guard.lock` and yields True). It is released on exit and never copied; the
            # ignore set is not widened beyond that one name (Megumi round 1, ISS-INSTALLLOCKCOVERAGE-9.13.0-001).
            # ISS-INSTALLLOCKEMPTYORPHAN-9.13.0-P2-001: the in-directory lock is now published by linking a private temp
            # `<lock name>.<32 hex>.tmp`, which a killed opener can leave behind. It is the SAME runtime file under
            # another name: ignored by that exact shape only (`is_lock_temp_name`), never by a wider pattern.
            _ignorable = (*_service_lock.IGNORABLE_FOR_EMPTINESS, _install_lock.GUARD_LOCK_FILENAME)
            if data_dir.exists() and any(
                child.name not in _ignorable
                and not _install_lock.is_lock_temp_name(child.name, _install_lock.GUARD_LOCK_FILENAME)
                for child in data_dir.iterdir()
            ):
                return {
                    "ok": False,
                    "reason": (
                        f"{data_dir} is not empty -- refusing to overwrite live content "
                        "(use `brain purge-data-dir` first if this is a genuine throwaway "
                        "you want to discard)"
                    ),
                }
            if data_dir.exists() and _service_lock.lock_is_held(data_dir):
                return {
                    "ok": False,
                    "reason": (
                        f"a Cortex UI service holds the install's service lock in {data_dir} -- refusing "
                        "to restore into a directory a live service is using; stop it first"
                    ),
                }

            data_dir.mkdir(parents=True, exist_ok=True)
            recovery.ensure_owner_only_dir(data_dir)
            restored: "list[str]" = []

            notes: "list[str]" = []
            backups = sorted(mirror_dir.glob("brain-*.db"))
            latest, refusal = _choose_mirror_copy(backups, notes) if backups else (None, None)
            if refusal is not None:
                return {"ok": False, "reason": refusal, "cross_install_override_used": cross_install_override_used}
            if latest is not None:
                shutil.copy2(str(latest), str(data_dir / "brain.db"))
                restored.append("brain.db")
                manifest_src = Path(str(latest) + ".manifest.json")
                if manifest_src.is_file():
                    shutil.copy2(str(manifest_src), str(data_dir / "brain.db.manifest.json"))
                    restored.append("brain.db.manifest.json")

            salt_src = mirror_dir / "brain.db.salt"
            if salt_src.is_file():
                shutil.copy2(str(salt_src), str(data_dir / "brain.db.salt"))
                restored.append("brain.db.salt")

            control_src = mirror_dir / "control" / "control.db"
            if control_src.is_file():
                # Remediation round 3 (Megumi NEWID-D / SEC-DATADIRGUARD-9.13.0-P3-005):
                # same owner-only hardening fix as mirror_backup() above.
                recovery.ensure_owner_only_dir(data_dir / "control")
                shutil.copy2(str(control_src), str(data_dir / "control" / "control.db"))
                restored.append("control/control.db")

            mem_src_dir = mirror_dir / "memories"
            if mem_src_dir.is_dir():
                dst_mem = data_dir / "memories"
                recovery.ensure_owner_only_dir(dst_mem)
                for f in mem_src_dir.glob("*.jsonl"):
                    shutil.copy2(str(f), str(dst_mem / f.name))
                    restored.append(f"memories/{f.name}")

        if not restored:
            return {
                "ok": False,
                "reason": f"mirror directory {mirror_dir} has no recognizable backup content",
                "cross_install_override_used": cross_install_override_used,
            }
        # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-005, Megumi condition 4c): a mirror restore brings back
        # an OLD history together with the old epoch, so older manifests of the same epoch would pass
        # the currency rule. Regenerate the epoch here too (best effort: needs the key on an encrypted
        # store, and this function never raises); when it cannot be written the result says so, which
        # is the recorded residual.
        epoch_result = (
            regenerate_restore_epoch(data_dir / "brain.db", data_dir)
            if "brain.db" in restored
            else {"epoch_regenerated": False, "epoch_note": "no brain.db was restored"}
        )
        return {
            "ok": True,
            "restored": restored,
            "notes": notes,
            "cross_install_override_used": cross_install_override_used,
            **epoch_result,
        }
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}


# ===========================================================================
# AMD10-102a1 -- STAGED ATOMIC RESTORE (SEC-GATECOMMIT-9.13.0-P1-001 and its sub
# ids; revision 1 section 4.5, delta items 9-11, Megumi conditions 3-4 and 6b).
#
# The old restore was `shutil.copy2(src, live)`: an interruption left a truncated
# live brain.db, verification ran on the SOURCE while a different byte stream was
# copied, a hot journal beside the old file could be replayed onto the new one, and
# nothing noticed a swapped file that did not open. Now:
#
#   stage_restore()            OUTSIDE any hold (seconds; the mutate-lane worker):
#       stream-copy the source to a private temp NEXT TO the live file, hashing while
#       copying, fsync, re-hash; digest against the manifest (H1); schema gate;
#       write a fresh RESTORE EPOCH into the temp through a direct connection;
#       re-hash (H2); full integrity_check on the temp. The temp is both the thing
#       verified and the thing swapped in, so there is no source-versus-temp gap.
#   commit_staged_restore()    UNDER the store gate's REPLACE hold and index.lock:
#       hot-journal check, temp re-stat, marker (phase staged), hard-link rollback,
#       ONE os.replace (retried on a Windows sharing violation), marker (phase
#       swapped), read-only post-swap open check (epoch + schema + one query), and
#       only then delete the rollback link and, LAST, the marker. A swap that does
#       not open is rolled back with os.replace(link, live).
#   reconcile_pending_restore() at service start, before any route serves: acts
#       automatically ONLY in the exact-state table below; any other state keeps
#       every artifact and degrades visibly. No automatic rollback ever overwrites
#       a file that has been written since the swap.
#
# POSIX behaviour of the replace/link/fsync legs is UNPROVEN until a POSIX runner
# exists (ISS-POSIXRUNNER-9.13.0-001); the Windows legs are exercised by tests.
# ===========================================================================

import contextlib as _contextlib
import gc as _gc
import secrets as _secrets
import uuid as _uuid
from dataclasses import dataclass as _dataclass, field as _field

RESTORE_MARKER_NAME = "restore-pending.json"
_STAGE_CHUNK_BYTES = 8 * 1024 * 1024
FREE_SPACE_MARGIN_BYTES = 256 * 1024 * 1024
SWAP_RETRIES = 5
SWAP_RETRY_SLEEP_SECONDS = 0.2
_SQLITE_MAGIC_HEADER = b"SQLite format 3\x00"


class RestoreRefused(Exception):
    """A restore step refused. `code` is a stable short string, `message` is
    local-diagnostic text (the HTTP layer maps it to a stable error code and never
    shows the message verbatim). The live file is untouched unless the code is
    `post_open_failed_no_rollback`."""

    def __init__(self, code: str, message: str, exit_code: int = 6) -> None:
        self.code = code
        self.message = message
        # The CLI's stable exit codes (the section 17.5 table above): 4 = the candidate is bad (digest,
        # integrity, schema, legacy without confirmation), 8 = a key problem, 6 = the mutation could not be
        # done (no space, journal, swap...). The HTTP layer ignores it and maps `code`.
        self.exit_code = exit_code
        super().__init__(f"{code}: {message}")


@_dataclass
class StagedRestore:
    temp: Path
    src: Path
    encrypted: bool
    legacy: bool
    h1: str
    h2: str
    epoch: str
    schema_restored: "int | None"
    schema_current: int
    temp_stat: "tuple[int, int, int]"
    walls: "dict[str, float]" = _field(default_factory=dict)
    warnings: "list[str]" = _field(default_factory=list)
    key: "bytes | None" = _field(default=None, repr=False)  # raw key material: never in a repr


def _sha256_stream(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_STAGE_CHUNK_BYTES), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_stat_triple(path: Path) -> "tuple[int, int, int]":
    st = os.stat(path)
    return (st.st_size, st.st_mtime_ns, st.st_ino)


def _identity(path: Path) -> "dict[str, object]":
    st = os.stat(path)
    return {"file_id": f"{st.st_dev}:{st.st_ino}", "size": st.st_size, "mtime_ns": st.st_mtime_ns}


def _is_plaintext_file(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(16) == _SQLITE_MAGIC_HEADER
    except OSError:
        return True


def _open_direct(path: Path, key: "bytes | None"):
    """A bare connection chosen from the file's own header (never from the live store):
    no Store, no schema initialisation, no install stamp. `key` is None for plaintext."""
    if key is None:
        conn = sqlite3.connect(str(path), timeout=10.0)
    else:
        import sqlcipher3

        conn = sqlcipher3.connect(str(path), timeout=10.0)
        conn.execute("PRAGMA key = \"x'%s'\"" % key.hex())
        conn.execute("PRAGMA cipher_compatibility = 4")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def _open_for_integrity(path: Path, key: "bytes | None"):
    if key is None:
        return sqlite3.connect(str(path), timeout=10.0)
    from cortex import crypto as _crypto

    return _crypto.open_encrypted_connection(path, key)


def _fsync_dir(directory: Path) -> None:
    """Directory fsync after the swap. A no-op on Windows (no directory handles through
    os.open); UNPROVEN on POSIX until a runner exists (ISS-POSIXRUNNER-9.13.0-001)."""
    if os.name == "nt":
        return
    fd = os.open(str(directory), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _marker_path(data_dir) -> Path:
    return Path(data_dir) / RESTORE_MARKER_NAME


def read_restore_marker(data_dir) -> "dict | None":
    """None when there is no marker; a dict (possibly `{"_corrupt": True}`) otherwise."""
    path = _marker_path(data_dir)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"_corrupt": True}
    except Exception:  # noqa: BLE001
        return {"_corrupt": True}


def _write_marker(data_dir, marker: dict) -> None:
    """temp + fsync + rename, so a crash never leaves a half-written marker."""
    path = _marker_path(data_dir)
    tmp = path.with_name(f"{path.name}.{_uuid.uuid4().hex[:8]}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(marker, sort_keys=True))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(str(tmp), str(path))


def _clear_marker(data_dir) -> None:
    with _contextlib.suppress(FileNotFoundError):
        _marker_path(data_dir).unlink()


def restore_marker_blocks(data_dir) -> "str | None":
    """Why a restore, reset or factory reset must refuse right now (a marker exists), or None."""
    marker = read_restore_marker(data_dir)
    if marker is None:
        return None
    phase = marker.get("phase", "unreadable")
    return (
        f"a previous restore did not finish (restore-pending.json, phase {phase}); "
        "it is reconciled when the service starts, or resolve it by hand before retrying"
    )


def is_legacy_manifest(manifest) -> bool:
    """AMD10-131 (ISS-LEGACYRESTORECONSENT-9.13.0-001): THE rule for "legacy", written once. A backup is legacy
    when it has no manifest or its manifest was not made by the snapshot method (the pre-102a1 byte copy),
    because `PRAGMA integrity_check` cannot detect a torn copy of such a file. `stage_restore` (the refusal)
    and `is_legacy_backup` (the backup list's flag) both call this, so the two can never disagree."""
    return manifest is None or getattr(manifest, "method", "") != "snapshot"


def is_legacy_backup(path: Path) -> bool:
    """True when the restore of `path` would need the owner's explicit legacy consent. A manifest that cannot
    be read answers False: `stage_restore` refuses such a backup as `verification_failed` whatever the
    consent, so a consent prompt for it would be meaningless."""
    try:
        manifest = recovery.read_manifest(Path(path))
    except Exception:  # noqa: BLE001 - same breadth as stage_restore's manifest read
        return False
    return is_legacy_manifest(manifest)


def stage_restore(
    src: Path,
    db: Path,
    data_dir: Path,
    *,
    key: "bytes | None" = None,
    verify: bool = True,
    allow_legacy: bool = False,
    allow_no_epoch: bool = False,
    clock=time.monotonic,
) -> StagedRestore:
    """Everything that can happen OUTSIDE the hold. Raises `RestoreRefused` with the live file
    untouched; on a refusal only the temp THIS call created is deleted. See the section header
    for the sequence. `verify=False` is the break-glass `--force-unverified` shape: it skips the
    digest, integrity, schema and legacy checks, but still stages, hashes twice, and ATTEMPTS the
    epoch (an unwritable epoch then refuses unless `allow_no_epoch`)."""
    from cortex import crypto as _crypto
    from .store import SUPPORTED_SCHEMA, Store

    src = Path(src)
    db = Path(db)
    walls: "dict[str, float]" = {}
    warnings: "list[str]" = []
    t0 = clock()

    if not src.is_file():
        raise RestoreRefused("source_missing", f"no such backup file: {src.name}")
    src_size = src.stat().st_size
    encrypted = not _is_plaintext_file(src)

    manifest = None
    if verify:
        try:
            manifest = recovery.read_manifest(src)
        except Exception as exc:  # noqa: BLE001
            raise RestoreRefused("verification_failed", f"the backup manifest is unreadable ({type(exc).__name__})", 4) from None
    legacy = is_legacy_manifest(manifest)
    if verify and legacy and not allow_legacy:
        raise RestoreRefused(
            "legacy_backup",
            "this backup was made by the old copy method (or has no manifest); its internal "
            "consistency cannot be verified, because PRAGMA integrity_check does not detect a torn "
            "copy. Restore it anyway only with an explicit confirmation.",
            4,
        )

    # preflight: the temp, plus the old file the rollback link keeps alive, plus a margin
    live_size = db.stat().st_size if db.exists() else 0
    needed = int(src_size * 1.1) + live_size + FREE_SPACE_MARGIN_BYTES
    free = shutil.disk_usage(str(db.parent)).free
    if free < needed:
        raise RestoreRefused(
            "no_space",
            f"not enough free space beside the live store: need about {needed} bytes, have {free}",
        )

    if encrypted and key is None:
        try:
            key = _crypto.resolve_key(data_dir, allow_prompt=False)
        except Exception:  # noqa: BLE001
            key = None
        if key is None and verify:
            raise RestoreRefused(
                "key_unavailable",
                "ERROR: candidate is ENCRYPTED but no key available. Refusing to replace live DB.",
                8,
            )

    temp = db.parent / f"{db.name}.restore-{_uuid.uuid4().hex}.partial"
    recovery.ensure_owner_only_new_file(temp)
    try:
        src_before = (src.stat().st_size, src.stat().st_mtime_ns)
        h_src = hashlib.sha256()
        with open(src, "rb") as fi, open(temp, "r+b") as fo:
            for chunk in iter(lambda: fi.read(_STAGE_CHUNK_BYTES), b""):
                h_src.update(chunk)
                fo.write(chunk)
            fo.flush()
            os.fsync(fo.fileno())
        src_after = (src.stat().st_size, src.stat().st_mtime_ns)
        if src_before != src_after:
            raise RestoreRefused("source_changed", "the backup file changed while it was being copied; refusing", 4)
        h1 = _sha256_stream(temp)  # re-hash of the TEMP: the bytes that will be swapped in
        if h1 != h_src.hexdigest():
            raise RestoreRefused("verification_failed", "the staged copy does not match the source it was read from", 4)
        walls["stage_s"] = round(clock() - t0, 3)
        t1 = clock()

        if verify and manifest is not None and manifest.integrity_digest != h1:
            raise RestoreRefused("digest_mismatch", "ERROR: candidate digest does not match its manifest. Refusing.", 4)

        schema_restored: "int | None" = None
        if verify:
            try:
                conn = _open_direct(temp, key if encrypted else None)
                try:
                    user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                    mirror_row = conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
                finally:
                    conn.close()
            except RestoreRefused:
                raise
            except Exception as exc:  # noqa: BLE001
                if encrypted:
                    raise RestoreRefused(
                        "verification_failed",
                        f"ERROR: encrypted candidate did not open with the resolved key ({exc}). Refusing.",
                        8,
                    ) from None
                raise RestoreRefused(
                    "verification_failed",
                    f"the staged candidate did not open ({type(exc).__name__}); refusing",
                    4,
                ) from None
            if mirror_row is None or not str(mirror_row[0]).isdigit():
                raise RestoreRefused(
                    "verification_failed", "ERROR: candidate has no valid metadata.schema_version. Refusing.", 4
                )
            if user_version == 0:
                raise RestoreRefused("schema_mismatch", "the candidate carries no PRAGMA user_version; refusing", 4)
            if user_version > int(SUPPORTED_SCHEMA):
                raise RestoreRefused(
                    "schema_too_new",
                    f"the candidate is schema v{user_version}, newer than this engine's v{SUPPORTED_SCHEMA}; "
                    "swapping it in would make every open fail",
                    4,
                )
            if int(mirror_row[0]) != user_version:
                raise RestoreRefused(
                    "schema_mismatch",
                    f"the candidate's schema markers disagree (user_version {user_version}, metadata {mirror_row[0]}); refusing",
                    4,
                )
            schema_restored = user_version

        epoch = _secrets.token_hex(16)
        try:
            conn = _open_direct(temp, key if encrypted else None)
            try:
                Store._set_restore_epoch(conn, epoch)
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            if not allow_no_epoch:
                raise RestoreRefused(
                    "epoch_unwritable",
                    f"a fresh restore epoch could not be written into the staged copy ({type(exc).__name__}); "
                    "without it older backups could read as current. Confirm explicitly to restore anyway.",
                    4,
                ) from None
            epoch = ""
            warnings.append("the restore epoch could not be written; older backups may read as current")

        h2 = _sha256_stream(temp)
        if verify:
            try:
                conn = _open_for_integrity(temp, key if encrypted else None)
                try:
                    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                finally:
                    conn.close()
            except Exception as exc:  # noqa: BLE001
                raise RestoreRefused(
                    "verification_failed",
                    f"the staged candidate failed its integrity check ({type(exc).__name__}); refusing",
                    8 if encrypted else 4,
                ) from None
            if integrity != "ok":
                raise RestoreRefused(
                    "verification_failed", f"ERROR: candidate failed integrity_check ({integrity}). Refusing.", 4
                )
        walls["verify_s"] = round(clock() - t1, 3)
        return StagedRestore(
            temp=temp, src=src, encrypted=encrypted, legacy=legacy, h1=h1, h2=h2, epoch=epoch,
            schema_restored=schema_restored, schema_current=int(SUPPORTED_SCHEMA),
            temp_stat=_file_stat_triple(temp), walls=walls, warnings=warnings,
            key=key if encrypted else None,
        )
    except BaseException:
        discard_staged_path(temp)
        raise


def discard_staged_path(temp: Path) -> None:
    """Deletes ONLY the temp this module created (a path named by the caller from a StagedRestore
    or from its own creation)."""
    with _contextlib.suppress(OSError):
        Path(temp).unlink()


def discard_staged(staged: "StagedRestore | None") -> None:
    if staged is not None:
        discard_staged_path(staged.temp)


def _journal_files_present(db: Path) -> "list[Path]":
    found = []
    for suffix in ("-journal", "-wal", "-shm"):
        side = Path(str(db) + suffix)
        try:
            if side.exists() and side.stat().st_size > 0:
                found.append(side)
        except OSError:
            continue
    return found


def _ensure_no_hot_journal(db: Path, key: "bytes | None") -> None:
    """A rollback journal or WAL belonging to the OLD file, left beside the NEW file, would be
    replayed onto it at the next open. One recovery open and close of the live store (a
    rollback journal is replayed by any open), then a re-check; still present = refuse."""
    if not db.exists() or not _journal_files_present(db):
        return
    try:
        conn = _open_direct(db, key if not _is_plaintext_file(db) else None)
        try:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass
    remaining = _journal_files_present(db)
    if remaining:
        raise RestoreRefused(
            "journal_present",
            "an unrecovered journal or WAL sits beside the live store ("
            + ", ".join(p.name for p in remaining)
            + "); open and close the store once (for example `brain status`) and retry",
        )


def _collect_for_retry(retry: int) -> None:
    """The collection a refused swap runs before its next attempt (AMD10-141, ISS-RESTOREGCCOLLECT-9.13.0-001).
    A full collection costs time proportional to the whole heap and holds the GIL, so the FIRST retry collects
    only the young generations (microseconds whatever the heap) and every later retry a full collection. On
    CPython 3.12 an unclosed sqlite3 connection sits in a reference cycle and keeps the file open on Windows
    until a collection reaches it; a young one is freed by the cheap pass, a long-lived one by the full pass.
    Connections from `Store.connect()` no longer leak this way (`ISS-STORECONNCLOSE-9.13.0-001`: they close at
    the end of their `with` block), so after a Store workload the swap is not refused and this is never called
    (`SEC-RESETGCFALLBACK-9.13.0-P2-001`); it remains the last resort for a foreign handle."""
    _gc.collect(1 if retry <= 1 else 2)


def _replace_with_retries(source: Path, dest: Path, *, sleep=time.sleep) -> int:
    """os.replace, retried SWAP_RETRIES times SWAP_RETRY_SLEEP_SECONDS apart on a Windows sharing
    violation (an antivirus scanner, a sync client, a reader holding the live file). Any other
    OSError is raised at once. Returns the number of retries used. The retried set is Windows-only
    (winerror 5, 32 or 33), the same predicate as `cortex_ui.service.api.reset._is_sharing_violation`
    (SEC-SHARINGVIOLATIONSCOPE-9.13.0-P3-001): on POSIX a plain `PermissionError` is a real refusal."""
    retries = 0
    while True:
        try:
            os.replace(str(source), str(dest))
            return retries
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) in (5, 32, 33) and retries < SWAP_RETRIES:
                retries += 1
                _collect_for_retry(retries)
                sleep(SWAP_RETRY_SLEEP_SECONDS)
                continue
            raise


def _post_swap_check(db: Path, key: "bytes | None", epoch: str) -> None:
    """READ-ONLY (Megumi condition 3): open the live file with the opener chosen from its own
    header, read schema_version and the restore epoch (it must equal the staged epoch), and run
    one small query. Raises on any failure."""
    plain = _is_plaintext_file(db)
    if not plain and key is None:
        raise RuntimeError("the swapped-in file is encrypted and no key is available to open it")
    conn = _open_direct(db, None if plain else key)
    try:
        sv = conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
        if sv is None or not str(sv[0]).isdigit():
            raise RuntimeError("the swapped-in store has no valid schema_version")
        if epoch:
            row = conn.execute("SELECT value FROM metadata WHERE key='restore_epoch'").fetchone()
            if row is None or str(row[0]) != epoch:
                raise RuntimeError("the swapped-in store does not carry the staged restore epoch")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    finally:
        conn.close()


def commit_staged_restore(
    staged: StagedRestore,
    db: Path,
    data_dir: Path,
    *,
    key: "bytes | None" = None,
    pre_swap_check=None,
    verify_after_swap: bool = True,
    clock=time.monotonic,
    sleep=time.sleep,
) -> dict:
    """The swap. `verify_after_swap=False` exists ONLY for the CLI's `--force-unverified` break-glass
    ("ZERO safety checks", SEC-002): the candidate is swapped in even when it is not a store at all, with
    the pre-op backup and the rollback link still taken; every other caller keeps the default.
    The CALLER holds the store gate's REPLACE and `index.lock` (the CLI holds the
    lock alone). Returns a report (rollback kind, retries, hold wall, schema versions, epoch).
    Raises `RestoreRefused`; the live file is wholly old or wholly new at every point."""
    db = Path(db)
    t0 = clock()
    if key is None:
        key = staged.key
    blocker = restore_marker_blocks(data_dir)
    if blocker:
        raise RestoreRefused("marker_present", blocker)
    _ensure_no_hot_journal(db, key)
    if _file_stat_triple(staged.temp) != staged.temp_stat:
        raise RestoreRefused("temp_changed", "the staged copy changed between verification and the swap; aborting")
    if pre_swap_check is not None:
        pre_swap_check()

    link: "Path | None" = None
    rollback_kind = "none"
    old_identity = None
    if db.exists():
        old_identity = _identity(db)
        link = db.with_name(f"{db.name}.pre-restore-{_uuid.uuid4().hex[:12]}")
        rollback_kind = "hard-link"
    marker = {
        "id": _uuid.uuid4().hex,
        "phase": "staged",
        "swap_hash": staged.h2,
        "temp": staged.temp.name,
        "rollback_link": link.name if link is not None else "",
        "rollback_kind": rollback_kind,
        "old_identity": old_identity,
        "epoch": staged.epoch,
        "live": db.name,
    }
    # The marker is durable BEFORE anything else changes (a crash after this line is reconciled at
    # the next service start); if THIS write fails nothing exists yet and the live file is untouched.
    _write_marker(data_dir, marker)
    if link is not None:
        try:
            os.link(str(db), str(link))
        except OSError:
            link = None
            rollback_kind = "backup-only"
            marker["rollback_link"] = ""
            marker["rollback_kind"] = rollback_kind
            _write_marker(data_dir, marker)
    # Windows file-lock ownership boundary (the `wipe_db_file` precedent): an unclosed sqlite3 connection
    # sits in a reference cycle that holds the file open until the cyclic collector runs (measured
    # 2026-10-10: a live Store makes os.rename of its file fail with WinError 32 until gc.collect(); measured
    # 2026-10-22: on CPython 3.12 ANY unclosed connection does). The unconditional full collection that used
    # to sit here stopped the whole interpreter for a time proportional to the live heap, on the mutate lane
    # (AMD10-141, ISS-RESTOREGCCOLLECT-9.13.0-001). The swap is now tried first; a refused swap collects
    # inside `_replace_with_retries` (young generations on the first retry, a full collection after).
    try:
        retries = _replace_with_retries(staged.temp, db, sleep=sleep)
    except BaseException as exc:
        # nothing was swapped: the live file is untouched. Remove what THIS call created.
        if link is not None:
            with _contextlib.suppress(OSError):
                link.unlink()
        _clear_marker(data_dir)
        raise RestoreRefused(
            "swap_failed",
            f"the live store could not be replaced ({type(exc).__name__}); it was left unchanged",
        ) from None
    _fsync_dir(db.parent)
    marker["phase"] = "swapped"
    _write_marker(data_dir, marker)

    try:
        if verify_after_swap:
            _post_swap_check(db, key, staged.epoch)
    except Exception as exc:  # noqa: BLE001
        if link is None:
            raise RestoreRefused(
                "post_open_failed_no_rollback",
                f"the restored store did not open ({type(exc).__name__}) and no rollback link exists "
                "(this filesystem has no hard links); restore the pre-restore backup",
            ) from None
        marker["phase"] = "rolling-back"
        _write_marker(data_dir, marker)
        try:
            _replace_with_retries(link, db, sleep=sleep)
        except Exception as rb_exc:  # noqa: BLE001
            raise RestoreRefused(
                "post_open_failed_no_rollback",
                f"the restored store did not open and the rollback also failed ({type(rb_exc).__name__}); "
                f"the old store is preserved as {link.name}",
            ) from None
        _clear_marker(data_dir)
        raise RestoreRefused(
            "post_open_failed",
            f"the restored store did not open ({type(exc).__name__}); the previous store was put back unchanged",
        ) from None

    if link is not None:
        with _contextlib.suppress(OSError):
            link.unlink()
    _clear_marker(data_dir)  # LAST
    return {
        "ok": True,
        "rollback_kind": rollback_kind,
        "swap_retries": retries,
        "hold_s": round(clock() - t0, 3),
        "schema_restored": staged.schema_restored,
        "schema_current": staged.schema_current,
        "epoch": staged.epoch,
        "legacy_backup": staged.legacy,
        "phase_walls": dict(staged.walls),
        "warnings": list(staged.warnings),
    }


def reconcile_pending_restore(db: Path, data_dir: Path, *, key: "bytes | None" = None) -> dict:
    """Run at service start before any route serves. Acts automatically ONLY in these exact
    states; every other state keeps every artifact and returns state "degraded":
      1  staged  and live is the same file as the rollback link / equals old_identity
                 -> the swap never happened: clear temp, link and marker.
      2  staged  and live hash equals swap_hash -> the swap happened before the phase write:
                 treated as swapped (3).
      3  swapped and live hash equals swap_hash -> read-only post-swap check, then roll forward
                 (delete link, then marker). If the check fails and a link exists, roll back
                 (nothing was written since the swap, the hash proves it).
      4  rolling-back and live equals the old identity (link moved back, or still the same
                 file) -> clear.
    A hash is computed only when the sizes agree (a mismatch is decided without reading 678 MB).
    No automatic rollback ever overwrites a file written since the swap."""
    db = Path(db)
    marker = read_restore_marker(data_dir)
    if marker is None:
        return {"state": "none"}
    if marker.get("_corrupt"):
        return {"state": "degraded", "reason": "restore-pending.json is unreadable", "phase": "unreadable"}
    phase = marker.get("phase")
    link = db.with_name(marker["rollback_link"]) if marker.get("rollback_link") else None
    temp = db.with_name(marker["temp"]) if marker.get("temp") else None
    old = marker.get("old_identity")
    swap_hash = marker.get("swap_hash", "")
    epoch = marker.get("epoch", "")

    def _same_file(a: Path, b: Path) -> bool:
        try:
            return os.path.samestat(os.stat(a), os.stat(b))
        except OSError:
            return False

    def _live_equals_old() -> bool:
        if not db.exists():
            return False
        if link is not None and link.exists() and _same_file(db, link):
            return True
        if old:
            ident = _identity(db)
            return ident["file_id"] == old["file_id"] and ident["size"] == old["size"] and ident["mtime_ns"] == old["mtime_ns"]
        return False

    def _live_hash_matches() -> bool:
        if not db.exists() or not swap_hash:
            return False
        try:
            return _sha256_stream(db) == swap_hash
        except OSError:
            return False

    def _cleanup(*, delete_link: bool) -> None:
        if temp is not None:
            discard_staged_path(temp)
        if delete_link and link is not None:
            with _contextlib.suppress(OSError):
                link.unlink()
        _clear_marker(data_dir)

    if phase == "staged":
        if _live_equals_old():
            _cleanup(delete_link=True)
            return {"state": "cleared-not-swapped"}
        if _live_hash_matches():
            phase = "swapped"
        else:
            return {"state": "degraded", "reason": "live store matches neither the old nor the staged file", "phase": "staged"}
    if phase == "swapped":
        if not _live_hash_matches():
            return {"state": "degraded", "reason": "live store changed since the swap; not touching it", "phase": "swapped"}
        try:
            _post_swap_check(db, key, epoch)
        except Exception as exc:  # noqa: BLE001
            if link is not None and link.exists():
                try:
                    _replace_with_retries(link, db)
                except Exception:  # noqa: BLE001
                    return {"state": "degraded", "reason": "post-swap check failed and the rollback failed", "phase": "swapped"}
                _cleanup(delete_link=False)
                return {"state": "rolled-back", "reason": f"post-swap check failed ({type(exc).__name__})"}
            return {"state": "degraded", "reason": f"post-swap check failed ({type(exc).__name__}) and no rollback link exists", "phase": "swapped"}
        _cleanup(delete_link=True)
        return {"state": "rolled-forward"}
    if phase == "rolling-back":
        if _live_equals_old():
            _cleanup(delete_link=True)
            return {"state": "cleared-rollback"}
        return {"state": "degraded", "reason": "rollback was interrupted and the live store is not the old file", "phase": "rolling-back"}
    return {"state": "degraded", "reason": f"unknown restore phase {phase!r}", "phase": str(phase)}


def regenerate_restore_epoch(db: Path, data_dir: Path, *, key: "bytes | None" = None) -> dict:
    """Writes a FRESH restore epoch into an already-placed store (the mirror restore, and any other
    path that places a file as the live store without the staged flow). Best effort, NEVER raises:
    returns `{"epoch_regenerated": True, "epoch": ...}` or `{"epoch_regenerated": False,
    "epoch_note": <why>}`, and a False result is the recorded residual (older backups of the same
    history may still read as current until the next restore or reset)."""
    try:
        from .store import Store

        db = Path(db)
        plain = _is_plaintext_file(db)
        if not plain and key is None:
            from cortex import crypto as _crypto

            key = _crypto.resolve_key(data_dir, allow_prompt=False)
        epoch = _secrets.token_hex(16)
        conn = _open_direct(db, None if plain else key)
        try:
            Store._set_restore_epoch(conn, epoch)
            conn.commit()
        finally:
            conn.close()
        return {"epoch_regenerated": True, "epoch": epoch}
    except Exception as exc:  # noqa: BLE001 - never raises by contract
        return {"epoch_regenerated": False, "epoch_note": f"the restore epoch could not be written ({type(exc).__name__})"}
