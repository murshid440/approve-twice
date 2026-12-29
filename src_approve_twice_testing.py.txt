"""Compatibility shim for ``siganta.testing`` (formerly approve-twice)."""
from siganta.testing import (  # noqa: F401
    assert_executed_once, make_gate, simulate_duplicate_decisions,
)
