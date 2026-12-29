import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from approve_twice import (ApprovalGate, BindingMismatch, InMemoryStore,
                           NoEffectError, PayloadMismatch, SqliteStore, Status,
                           payload_digest)
from approve_twice.cli import demo
from approve_twice.doctor import diff_graph_specs, inspect_checkpoint
from approve_twice.testing import assert_executed_once, simulate_duplicate_decisions

PAYLOAD = {"tool": "refund", "amount": Decimal("500.00"), "order": "o1"}


def make_gate(store=None, clock=None):
    gate = ApprovalGate(store or InMemoryStore(), clock=clock) if clock else ApprovalGate(store or InMemoryStore())
    rec = gate.propose(tenant_id="t1", thread_id="th1", interrupt_id="i1",
                       tool="refund", payload=PAYLOAD, requester="agent")
    return gate, rec


def execute(gate, rec, fn=lambda key: "ok", payload=PAYLOAD):
    return gate.execute_once(rec.approval_id, payload=payload, thread_id="th1",
                             interrupt_id="i1", tenant_id="t1", fn=fn)


class DigestTests(unittest.TestCase):
    def test_key_order_and_unicode(self):
        self.assertEqual(payload_digest({"a": 1, "b": "e\u0301"}),
                         payload_digest({"b": "é", "a": 1}))

    def test_int_bool_decimal_distinct(self):
        self.assertNotEqual(payload_digest({"x": 1}), payload_digest({"x": True}))
        self.assertEqual(payload_digest({"x": Decimal("1.00")}),
                         payload_digest({"x": Decimal("1")}))

    def test_no_type_tag_collisions(self):
        self.assertNotEqual(payload_digest(1), payload_digest({"$int": "1"}))
        self.assertNotEqual(payload_digest(b"\x01"), payload_digest({"$bytes": "01"}))
        self.assertNotEqual(payload_digest((1, 2)), payload_digest([1, 2]))
    def test_float_rejected(self):
        with self.assertRaises(TypeError):
            payload_digest({"x": 1.5})

    def test_non_string_key_rejected(self):
        with self.assertRaises(TypeError):
            payload_digest({1: "x"})


class GateTests(unittest.TestCase):
    def test_happy_path_and_replay_blocked(self):
        gate, rec = make_gate()
        self.assertEqual(gate.decide(rec.approval_id, approve=True, actor="alice").kind, "decided")
        calls = []
        first = execute(gate, rec, lambda k: calls.append(k) or "done")
        replay = execute(gate, rec, lambda k: calls.append(k))
        assert_executed_once([first, replay])
        self.assertEqual(len(calls), 1)
        self.assertEqual(replay.kind, "already_claimed")

    def test_double_decision_and_conflict(self):
        gate, rec = make_gate()
        gate.decide(rec.approval_id, approve=True, actor="alice")
        self.assertEqual(gate.decide(rec.approval_id, approve=True, actor="bob").kind, "already_decided")
        self.assertEqual(gate.decide(rec.approval_id, approve=False, actor="bob").kind, "conflict")

    def test_reject_never_executes(self):
        gate, rec = make_gate()
        gate.decide(rec.approval_id, approve=False, actor="alice")
        self.assertEqual(execute(gate, rec).kind, "rejected")

    def test_pending_never_executes(self):
        gate, rec = make_gate()
        self.assertEqual(execute(gate, rec).kind, "not_approved")

    def test_payload_change_blocked(self):
        gate, rec = make_gate()
        gate.decide(rec.approval_id, approve=True, actor="alice")
        with self.assertRaises(PayloadMismatch):
            execute(gate, rec, payload=dict(PAYLOAD, amount=Decimal("5000")))

    def test_cross_thread_blocked(self):
        gate, rec = make_gate()
        gate.decide(rec.approval_id, approve=True, actor="alice")
        with self.assertRaises(BindingMismatch):
            gate.execute_once(rec.approval_id, payload=PAYLOAD, thread_id="other",
                              interrupt_id="i1", tenant_id="t1", fn=lambda k: None)

    def test_expiry_with_injected_clock(self):
        now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
        gate, rec = make_gate(clock=lambda: now[0])
        now[0] += timedelta(hours=1)
        self.assertEqual(gate.decide(rec.approval_id, approve=True, actor="a").kind, "expired")

    def test_unknown_never_retried_and_reconcile(self):
        gate, rec = make_gate()
        gate.decide(rec.approval_id, approve=True, actor="alice")
        def boom(key):
            raise RuntimeError("network lost after send")
        self.assertEqual(execute(gate, rec, boom).kind, "unknown")
        self.assertEqual(execute(gate, rec).kind, "already_claimed")
        self.assertEqual(gate.reconcile(rec.approval_id, executed=True, actor="ops").status, Status.EXECUTED)

    def test_no_effect_marks_failed(self):
        gate, rec = make_gate()
        gate.decide(rec.approval_id, approve=True, actor="alice")
        def no(key):
            raise NoEffectError("validation failed before send")
        self.assertEqual(execute(gate, rec, no).kind, "failed")

    def test_concurrent_decisions_one_wins(self):
        gate, rec = make_gate()
        results = simulate_duplicate_decisions(gate, rec.approval_id, [f"a{i}" for i in range(16)])
        self.assertEqual([r.kind for r in results].count("decided"), 1)

    def test_concurrent_execute_one_wins_sqlite(self):
        with tempfile.TemporaryDirectory() as td:
            gate, rec = make_gate(SqliteStore(Path(td) / "a.db"))
            gate.decide(rec.approval_id, approve=True, actor="alice")
            calls = []
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: execute(gate, rec, lambda k: calls.append(k)), range(8)))
            assert_executed_once(results)
            self.assertEqual(len(calls), 1)

    def test_sqlite_survives_reopen(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "a.db"
            gate, rec = make_gate(SqliteStore(path))
            gate.decide(rec.approval_id, approve=True, actor="alice")
            gate2 = ApprovalGate(SqliteStore(path))
            self.assertEqual(execute(gate2, rec).kind, "executed")
            self.assertEqual(execute(gate2, rec).kind, "already_claimed")

    def test_duplicate_propose_is_idempotent(self):
        gate, rec = make_gate()
        again = gate.propose(tenant_id="t1", thread_id="th1", interrupt_id="i1",
                             tool="refund", payload=PAYLOAD, requester="agent")
        self.assertEqual(again.approval_id, rec.approval_id)
    def test_supersede(self):
        gate, rec = make_gate()
        self.assertEqual(gate.supersede(rec.approval_id).status, Status.SUPERSEDED)

    def test_demo(self):
        self.assertEqual(demo()["refunds"], 1)
        self.assertEqual(demo(naive=True)["refunds"], 2)


class DoctorTests(unittest.TestCase):
    def test_counts_only_no_values(self):
        report = inspect_checkpoint({"email": "person@example.com", "nested": {"x": "hello"}})
        self.assertNotIn("person@example.com", str(report))
        self.assertEqual(report["pattern_match_counts"]["email"], 1)

    def test_diff_warns_removed_node(self):
        result = diff_graph_specs({"nodes": ["a", "b"], "state_keys": ["x"]},
                                  {"nodes": ["a"], "state_keys": []})
        codes = {w["code"] for w in result["warnings"]}
        self.assertIn("NODE_REMOVED", codes)
        self.assertIsNone(result["safe_to_deploy"])


if __name__ == "__main__":
    unittest.main()
