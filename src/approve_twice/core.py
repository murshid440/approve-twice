"""Compatibility shim for ``siganta.core`` (formerly approve-twice)."""
from siganta.core import *  # noqa: F401,F403
from siganta.core import (  # noqa: F401
    ApprovalError, ApprovalGate, ApprovalRecord, BindingMismatch, ClaimResult,
    DecisionResult, DuplicateBinding, ExecutionResult, InMemoryStore,
    NoEffectError, NotFound, PayloadMismatch, SqliteStore, Status, Store,
    StoreUnavailable, UnknownOutcomeError, payload_digest,
)
