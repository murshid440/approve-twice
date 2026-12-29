"""Replay-safe, single-use approvals for paused agent threads.

The guarantee is deliberately narrow: an approval can be decided once and
claimed once.  External side effects are effectively-once only when the
downstream system honours the stable idempotency key supplied by this
package.  Unknown outcomes are never retried automatically.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import secrets
import sqlite3
import threading
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Protocol, TypeVar

DIGEST_VERSION = 3
T = TypeVar("T")


class ApprovalError(Exception):
    code = "AG000"


class NotFound(ApprovalError):
    code = "AG404"


class PayloadMismatch(ApprovalError):
    code = "AG010"


class BindingMismatch(ApprovalError):
    code = "AG011"


class StoreUnavailable(ApprovalError):
    code = "AG020"


class DuplicateBinding(ApprovalError):
    code = "AG021"


class NoEffectError(Exception):
    """Raise from a tool only when it is certain no side effect happened."""


class UnknownOutcomeError(Exception):
    """Raise when a tool may have acted but its outcome is not known."""


class Status(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CLAIMED = "claimed"
    EXECUTED = "executed"
    FAILED = "failed"
    UNKNOWN = "unknown"
    EXPIRED = "expired"
    SUPERSEDED = "superseded"


@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: str
    tenant_id: str
    thread_id: str
    interrupt_id: str
    tool: str
    tool_version: str
    requester: str
    payload_digest: str
    digest_version: int
    status: Status
    created_at: str
    expires_at: str
    decided_by: str | None = None
    decided_at: str | None = None
    claimed_at: str | None = None
    outcome: str | None = None

    @property
    def idempotency_key(self) -> str:
        return f"approve-twice:{self.approval_id}"


@dataclass(frozen=True)
class DecisionResult:
    kind: str  # decided | already_decided | conflict | expired
    record: ApprovalRecord


@dataclass(frozen=True)
class ClaimResult:
    kind: str  # claimed | already_claimed | rejected | expired | not_approved
    record: ApprovalRecord

    @property
    def idempotency_key(self) -> str:
        return self.record.idempotency_key


@dataclass(frozen=True)
class ExecutionResult:
    kind: str  # executed | already_claimed | rejected | expired | failed | unknown
    record: ApprovalRecord
    value: Any = None


def _canonical(value: Any, _depth: int = 0) -> Any:
    if _depth > 100:
        raise TypeError("payload nested too deeply")
    """Unambiguous type-tagged encoding; no value can impersonate another."""
    if value is None:
        return ["null"]
    if isinstance(value, bool):
        return ["bool", value]
    if isinstance(value, int):
        return ["int", str(value)]
    if isinstance(value, float):
        raise TypeError("float payloads are ambiguous; use Decimal or a string")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise TypeError("non-finite Decimal payloads are not allowed")
        # Canonicalise from the tuple form: normalize() rounds to the
        # 28-digit context precision and can collide distinct amounts.
        sign, digits, exponent = value.as_tuple()
        digits = list(digits)
        while digits and digits[-1] == 0:
            digits.pop()
            exponent += 1
        if not digits:
            return ["decimal", "0"]
        return ["decimal", ("-" if sign else "") + "".join(map(str, digits))
                + f"e{exponent}"]
    if isinstance(value, str):
        return ["str", unicodedata.normalize("NFC", value)]
    if isinstance(value, bytes):
        return ["bytes", value.hex()]
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise TypeError("datetime payloads must be timezone-aware")
        return ["datetime", value.astimezone(timezone.utc).isoformat()]
    if isinstance(value, tuple):
        return ["tuple", [_canonical(v, _depth + 1) for v in value]]
    if isinstance(value, list):
        return ["list", [_canonical(v, _depth + 1) for v in value]]
    if isinstance(value, dict):
        entries = []
        seen = set()
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("payload object keys must be strings")
            norm = unicodedata.normalize("NFC", key)
            if norm in seen:
                raise TypeError(f"duplicate payload key after normalisation: {norm!r}")
            seen.add(norm)
            entries.append([norm, _canonical(item, _depth + 1)])
        return ["dict", sorted(entries)]
    raise TypeError(f"unsupported payload type: {type(value).__name__}")


def payload_digest(payload: Any) -> str:
    """Versioned canonical digest. Raw payloads are never stored."""
    body = json.dumps(
        {"digest_version": DIGEST_VERSION, "payload": _canonical(payload)},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(body).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


class Store(Protocol):
    def insert(self, record: ApprovalRecord) -> None: ...
    def get(self, approval_id: str) -> ApprovalRecord | None: ...
    def find_by_binding(self, tenant_id: str, thread_id: str,
                        interrupt_id: str) -> list[ApprovalRecord]: ...
    def transition(self, approval_id: str, expected: tuple[Status, ...],
                   new_status: Status, *, not_expired_before: str | None = None,
                   **fields: Any) -> ApprovalRecord | None: ...


class InMemoryStore:
    """Demo/test store only. Not durable, not multi-process."""

    def __init__(self) -> None:
        self._rows: dict[str, ApprovalRecord] = {}
        self._lock = threading.Lock()

    def insert(self, record: ApprovalRecord) -> None:
        with self._lock:
            if record.approval_id in self._rows:
                raise StoreUnavailable("duplicate approval id")
            for row in self._rows.values():
                if (row.tenant_id, row.thread_id, row.interrupt_id) == \
                        (record.tenant_id, record.thread_id, record.interrupt_id) and \
                        row.status in (Status.PENDING, Status.APPROVED, Status.CLAIMED,
                                       Status.EXECUTED, Status.UNKNOWN):
                    raise DuplicateBinding("active approval exists for this interrupt")
            self._rows[record.approval_id] = record

    def get(self, approval_id: str) -> ApprovalRecord | None:
        with self._lock:
            return self._rows.get(approval_id)

    def find_by_binding(self, tenant_id, thread_id, interrupt_id):
        with self._lock:
            return [r for r in self._rows.values()
                    if (r.tenant_id, r.thread_id, r.interrupt_id) ==
                    (tenant_id, thread_id, interrupt_id)]

    def transition(self, approval_id, expected, new_status, *,
                   not_expired_before=None, **fields):
        with self._lock:
            row = self._rows.get(approval_id)
            if row is None or row.status not in expected:
                return None
            if not_expired_before and row.expires_at <= not_expired_before:
                return None
            updated = ApprovalRecord(**{**row.__dict__, "status": new_status, **fields})
            self._rows[approval_id] = updated
            return updated


_COLUMNS = (
    "approval_id tenant_id thread_id interrupt_id tool tool_version requester "
    "payload_digest digest_version status created_at expires_at decided_by "
    "decided_at claimed_at outcome"
).split()


class SqliteStore:
    """Single-host durable store. Atomic transitions via BEGIN IMMEDIATE.

    Not suitable for NFS or ephemeral/serverless filesystems. Implement the
    Store protocol with Postgres conditional updates for multi-host use.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.closing(self._connect()) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute(
                    """CREATE TABLE IF NOT EXISTS approvals (
                    approval_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL, interrupt_id TEXT NOT NULL,
                    tool TEXT NOT NULL, tool_version TEXT NOT NULL,
                    requester TEXT NOT NULL, payload_digest TEXT NOT NULL,
                    digest_version INTEGER NOT NULL, status TEXT NOT NULL,
                    created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                    decided_by TEXT, decided_at TEXT, claimed_at TEXT, outcome TEXT)"""
                )
                db.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS active_binding "
                    "ON approvals(tenant_id, thread_id, interrupt_id) "
                    "WHERE status IN ('pending','approved','claimed','executed','unknown')")
            try:
                self.path.chmod(0o600)
            except OSError:
                pass
        except sqlite3.Error as exc:
            raise StoreUnavailable(str(exc)) from exc

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _record(row: sqlite3.Row) -> ApprovalRecord:
        data = {k: row[k] for k in _COLUMNS}
        data["status"] = Status(data["status"])
        return ApprovalRecord(**data)

    def insert(self, record: ApprovalRecord) -> None:
        values = [getattr(record, c) for c in _COLUMNS]
        values[_COLUMNS.index("status")] = record.status.value
        try:
            with contextlib.closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    f"INSERT INTO approvals ({','.join(_COLUMNS)}) "
                    f"VALUES ({','.join('?' * len(_COLUMNS))})", values)
                db.execute("COMMIT")
        except sqlite3.IntegrityError as exc:
            raise DuplicateBinding("active approval exists for this interrupt") from exc
        except sqlite3.Error as exc:
            raise StoreUnavailable(str(exc)) from exc

    def get(self, approval_id: str) -> ApprovalRecord | None:
        try:
            with contextlib.closing(self._connect()) as db:
                row = db.execute(
                    "SELECT * FROM approvals WHERE approval_id=?", (approval_id,)
                ).fetchone()
            return self._record(row) if row else None
        except sqlite3.Error as exc:
            raise StoreUnavailable(str(exc)) from exc

    def find_by_binding(self, tenant_id, thread_id, interrupt_id):
        try:
            with contextlib.closing(self._connect()) as db:
                rows = db.execute(
                    "SELECT * FROM approvals WHERE tenant_id=? AND thread_id=? "
                    "AND interrupt_id=?", (tenant_id, thread_id, interrupt_id)).fetchall()
            return [self._record(r) for r in rows]
        except sqlite3.Error as exc:
            raise StoreUnavailable(str(exc)) from exc

    def transition(self, approval_id, expected, new_status, *,
                   not_expired_before=None, **fields):
        allowed = {"decided_by", "decided_at", "claimed_at", "outcome"}
        if set(fields) - allowed:
            raise ValueError("unknown transition field")
        assignments = ["status=?"] + [f"{k}=?" for k in fields]
        params: list[Any] = [new_status.value, *fields.values(), approval_id,
                             *[s.value for s in expected]]
        expiry_clause = ""
        if not_expired_before:
            expiry_clause = " AND expires_at > ?"
            params.append(not_expired_before)
        try:
            with contextlib.closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                cur = db.execute(
                    f"UPDATE approvals SET {','.join(assignments)} "
                    f"WHERE approval_id=? AND status IN ({','.join('?' * len(expected))})"
                    + expiry_clause,
                    params)
                if cur.rowcount != 1:
                    db.execute("ROLLBACK")
                    return None
                row = db.execute(
                    "SELECT * FROM approvals WHERE approval_id=?", (approval_id,)
                ).fetchone()
                db.execute("COMMIT")
            return self._record(row)
        except sqlite3.Error as exc:
            raise StoreUnavailable(str(exc)) from exc


class ApprovalGate:
    def __init__(self, store: Store, *, clock: Callable[[], datetime] = _now) -> None:
        self.store = store
        self.clock = clock

    def propose(self, *, tenant_id: str, thread_id: str, interrupt_id: str,
                tool: str, payload: Any, requester: str,
                tool_version: str = "1", ttl: timedelta = timedelta(minutes=15)
                ) -> ApprovalRecord:
        for name, value in [("tenant_id", tenant_id), ("thread_id", thread_id),
                            ("interrupt_id", interrupt_id), ("tool", tool),
                            ("requester", requester)]:
            if not value or not str(value).strip():
                raise ValueError(f"{name} is required")
        if ttl <= timedelta(0):
            raise ValueError("ttl must be positive")
        digest = payload_digest(payload)
        for existing in self.store.find_by_binding(tenant_id, thread_id, interrupt_id):
            existing = self._expire_if_needed(existing)
            if existing.status in (Status.PENDING, Status.APPROVED, Status.CLAIMED,
                                   Status.EXECUTED, Status.UNKNOWN):
                if existing.payload_digest == digest and existing.tool == tool \
                        and existing.tool_version == tool_version \
                        and existing.requester == requester:
                    return existing
                raise ApprovalError(
                    "an active approval already exists for this interrupt with "
                    "different payload/tool/tool_version; supersede it explicitly first")
        now = self.clock()
        record = ApprovalRecord(
            approval_id=secrets.token_urlsafe(24), tenant_id=tenant_id,
            thread_id=thread_id, interrupt_id=interrupt_id, tool=tool,
            tool_version=tool_version, requester=requester,
            payload_digest=digest, digest_version=DIGEST_VERSION,
            status=Status.PENDING, created_at=_iso(now), expires_at=_iso(now + ttl))
        try:
            self.store.insert(record)
        except DuplicateBinding:
            for existing in self.store.find_by_binding(tenant_id, thread_id, interrupt_id):
                existing = self._expire_if_needed(existing)
                if existing.payload_digest == digest and existing.tool == tool \
                        and existing.tool_version == tool_version \
                        and existing.requester == requester and \
                        existing.status in (Status.PENDING, Status.APPROVED,
                                            Status.CLAIMED, Status.EXECUTED,
                                            Status.UNKNOWN):
                    return existing
            raise ApprovalError(
                "an active approval already exists for this interrupt with "
                "different payload/tool/tool_version; supersede it explicitly first")
        return record

    def _get(self, approval_id: str) -> ApprovalRecord:
        record = self.store.get(approval_id)
        if record is None:
            raise NotFound(f"approval not found: {approval_id}")
        return record

    def _expire_if_needed(self, record: ApprovalRecord) -> ApprovalRecord:
        if record.status in (Status.PENDING, Status.APPROVED) and \
                self.clock() >= datetime.fromisoformat(record.expires_at):
            updated = self.store.transition(
                record.approval_id, (record.status,), Status.EXPIRED)
            return updated or self._get(record.approval_id)
        return record

    def decide(self, approval_id: str, *, approve: bool, actor: str,
               payload: Any = None, verify_payload: bool = False) -> DecisionResult:
        if not actor.strip():
            raise ValueError("actor is required; authenticate it in the host app")
        record = self._expire_if_needed(self._get(approval_id))
        if (verify_payload or payload is not None) and \
                payload_digest(payload) != record.payload_digest:
            raise PayloadMismatch("payload does not match the proposed action")
        if record.status is Status.EXPIRED:
            return DecisionResult("expired", record)
        target = Status.APPROVED if approve else Status.REJECTED
        updated = self.store.transition(
            approval_id, (Status.PENDING,), target,
            not_expired_before=_iso(self.clock()),
            decided_by=actor, decided_at=_iso(self.clock()))
        if updated:
            return DecisionResult("decided", updated)
        current = self._get(approval_id)
        kind = "already_decided" if current.status is target or \
            current.status in (Status.CLAIMED, Status.EXECUTED, Status.UNKNOWN) \
            else "conflict"
        return DecisionResult(kind, current)

    def claim(self, approval_id: str, *, payload: Any, thread_id: str,
              interrupt_id: str, tenant_id: str,
              tool_version: str | None = None) -> ClaimResult:
        record = self._expire_if_needed(self._get(approval_id))
        if (record.thread_id, record.interrupt_id, record.tenant_id) != \
                (thread_id, interrupt_id, tenant_id):
            raise BindingMismatch("approval is bound to a different thread/interrupt/tenant")
        if payload_digest(payload) != record.payload_digest:
            raise PayloadMismatch("payload changed after approval")
        if tool_version is not None and tool_version != record.tool_version:
            raise BindingMismatch(
                "approval was granted for a different tool version; "
                "propose and approve again for the new version")
        if record.status is Status.EXPIRED:
            return ClaimResult("expired", record)
        if record.status is Status.REJECTED:
            return ClaimResult("rejected", record)
        if record.status is Status.PENDING:
            return ClaimResult("not_approved", record)
        if record.status in (Status.CLAIMED, Status.EXECUTED, Status.UNKNOWN,
                             Status.FAILED, Status.SUPERSEDED):
            kind = {Status.CLAIMED: "already_claimed",
                    Status.EXECUTED: "already_claimed",
                    Status.UNKNOWN: "unknown",
                    Status.FAILED: "failed",
                    Status.SUPERSEDED: "superseded"}[record.status]
            return ClaimResult(kind, record)
        updated = self.store.transition(
            approval_id, (Status.APPROVED,), Status.CLAIMED,
            not_expired_before=_iso(self.clock()),
            claimed_at=_iso(self.clock()))
        if updated:
            return ClaimResult("claimed", updated)
        current = self._get(approval_id)
        return ClaimResult(
            "expired" if current.status is Status.EXPIRED else "already_claimed",
            current)

    def execute_once(self, approval_id: str, *, payload: Any, thread_id: str,
                     interrupt_id: str, tenant_id: str,
                     fn: Callable[[str], T],
                     tool_version: str | None = None) -> ExecutionResult:
        """Claim, then call fn(idempotency_key). Unknown is never retried."""
        claim = self.claim(approval_id, payload=payload, thread_id=thread_id,
                           interrupt_id=interrupt_id, tenant_id=tenant_id,
                           tool_version=tool_version)
        if claim.kind != "claimed":
            return ExecutionResult(claim.kind, claim.record)
        try:
            value = fn(claim.idempotency_key)
        except NoEffectError as exc:
            updated = self.store.transition(
                approval_id, (Status.CLAIMED,), Status.FAILED,
                outcome=type(exc).__name__)
            return ExecutionResult("failed", updated or self._get(approval_id))
        except Exception as exc:  # outcome may be unknown; fail closed
            updated = self.store.transition(
                approval_id, (Status.CLAIMED,), Status.UNKNOWN,
                outcome=type(exc).__name__)
            return ExecutionResult("unknown", updated or self._get(approval_id))
        updated = self.store.transition(
            approval_id, (Status.CLAIMED,), Status.EXECUTED, outcome="ok")
        if updated is None:
            # Recovered/reconciled concurrently while fn ran. The side effect
            # did happen, but the record no longer says so; surface that
            # honestly instead of claiming a clean execution.
            return ExecutionResult("unknown", self._get(approval_id), value)
        return ExecutionResult("executed", updated, value)

    def reconcile(self, approval_id: str, *, executed: bool, actor: str,
                  reason: str = "") -> ApprovalRecord:
        """Resolve an UNKNOWN record after checking downstream manually."""
        if not actor.strip():
            raise ValueError("actor is required")
        target = Status.EXECUTED if executed else Status.FAILED
        audit = f"reconciled:{actor}" + (f":{reason.strip()}" if reason.strip() else "")
        updated = self.store.transition(
            approval_id, (Status.UNKNOWN,), target, outcome=audit[:500])
        if updated is None:
            raise ApprovalError(
                "only unknown approvals can be reconciled; for a claimed "
                "approval interrupted by a crash use recover_interrupted()")
        return updated

    def recover_interrupted(self, approval_id: str, *, executed: bool,
                            actor: str, reason: str,
                            stale_after: timedelta = timedelta(minutes=15)
                            ) -> ApprovalRecord:
        """Audited recovery for a CLAIMED approval whose process crashed.

        A claim may belong to a live execution, so recovery requires the
        claim to be at least ``stale_after`` old, plus an actor and a reason
        (recorded in the outcome audit field). Check the downstream system
        with the idempotency key first; this never re-executes anything.
        """
        if not actor.strip():
            raise ValueError("actor is required")
        if not reason.strip():
            raise ValueError("reason is required for audited recovery")
        if stale_after < timedelta(0):
            raise ValueError("stale_after must not be negative")
        record = self._get(approval_id)
        if record.status is not Status.CLAIMED:
            raise ApprovalError("only claimed approvals can be recovered this way")
        claimed_at = (datetime.fromisoformat(record.claimed_at)
                      if record.claimed_at else None)
        if claimed_at is None:
            raise ApprovalError(
                "claim has no claimed_at timestamp (legacy or manually "
                "written row); inspect and repair the record manually")
        if self.clock() - claimed_at < stale_after:
            raise ApprovalError(
                "claim is not stale yet; it may belong to a live execution. "
                "Wait, or pass a smaller stale_after if you have verified "
                "the claiming process is dead")
        target = Status.EXECUTED if executed else Status.FAILED
        updated = self.store.transition(
            approval_id, (Status.CLAIMED,), target,
            outcome=f"recovered:{actor}:{reason.strip()}"[:500])
        if updated is None:
            raise ApprovalError("approval changed state during recovery")
        return updated

    def supersede(self, approval_id: str) -> ApprovalRecord:
        updated = self.store.transition(
            approval_id, (Status.PENDING, Status.APPROVED), Status.SUPERSEDED)
        if updated is None:
            raise ApprovalError("approval cannot be superseded in its current state")
        return updated

    def inspect(self, approval_id: str) -> ApprovalRecord:
        return self._expire_if_needed(self._get(approval_id))
