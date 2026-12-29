"""Plain pytest helpers; no auto-loading plugin, no global state."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from .core import ApprovalGate, InMemoryStore
def make_gate()->ApprovalGate: return ApprovalGate(InMemoryStore())
def simulate_duplicate_decisions(gate:ApprovalGate,approval_id:str,actors:list[str]):
    with ThreadPoolExecutor(max_workers=len(actors)) as pool:
        return list(pool.map(lambda a:gate.decide(approval_id,approve=True,actor=a),actors))
def assert_executed_once(results:list[Any])->None:
    kinds=[r.kind for r in results]
    assert kinds.count("executed")==1, f"expected one execution, got {kinds}"
