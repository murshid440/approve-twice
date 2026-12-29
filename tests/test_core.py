import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from siganta import (ApprovalError, ApprovalGate, BindingMismatch, InMemoryStore,
                           NoEffectError, PayloadMismatch, SqliteStore, Status,
                           payload_digest)
from siganta.cli import demo
from siganta.doctor import diff_graph_specs, inspect_checkpoint
from siganta.testing import assert_executed_once, simulate_duplicate_decisions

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
    def test_decimal_precision_no_collision(self):
        self.assertNotEqual(
            payload_digest({"x": Decimal("123456789012345678901234567890")}),
            payload_digest({"x": Decimal("123456789012345678901234567891")}))
        self.assertEqual(payload_digest({"x": Decimal("-0")}),
                         payload_digest({"x": Decimal("0")}))
        with self.assertRaises(TypeError):
            payload_digest({"x": Decimal("NaN")})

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
        self.assertEqual(execute(gate, rec).kind, "unknown")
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

    def test_claimed_crash_recovery_audited(self):
        now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "a.db"
            gate, rec = make_gate(SqliteStore(path), clock=lambda: now[0])
            gate.decide(rec.approval_id, approve=True, actor="alice")
            claim = gate.claim(rec.approval_id, payload=PAYLOAD, thread_id="th1",
                               interrupt_id="i1", tenant_id="t1")
            self.assertEqual(claim.kind, "claimed")
            # Process "crashes" here: no execute, no outcome recorded.
            gate2 = ApprovalGate(SqliteStore(path), clock=lambda: now[0])
            with self.assertRaises(ApprovalError):  # too fresh: may be live
                gate2.recover_interrupted(rec.approval_id, executed=True,
                                          actor="ops", reason="checked provider")
            now[0] += timedelta(hours=1)
            with self.assertRaises(ValueError):  # reason required for audit
                gate2.recover_interrupted(rec.approval_id, executed=True,
                                          actor="ops", reason=" ")
            recovered = gate2.recover_interrupted(
                rec.approval_id, executed=True, actor="ops",
                reason="provider shows refund with idempotency key")
            self.assertEqual(recovered.status, Status.EXECUTED)
            self.assertIn("recovered:ops:", recovered.outcome)
            self.assertEqual(execute(gate2, rec).kind, "already_claimed")

    def test_tool_version_change_not_reused(self):
        gate, rec = make_gate()
        with self.assertRaises(ApprovalError):
            gate.propose(tenant_id="t1", thread_id="th1", interrupt_id="i1",
                         tool="refund", payload=PAYLOAD, requester="agent",
                         tool_version="2")
        gate.decide(rec.approval_id, approve=True, actor="alice")
        with self.assertRaises(BindingMismatch):
            gate.execute_once(rec.approval_id, payload=PAYLOAD, thread_id="th1",
                              interrupt_id="i1", tenant_id="t1",
                              fn=lambda k: "ok", tool_version="2")

    def test_expired_pending_repropose_creates_fresh(self):
        now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
        gate, rec = make_gate(clock=lambda: now[0])
        now[0] += timedelta(hours=1)  # past default 15-minute TTL
        fresh = gate.propose(tenant_id="t1", thread_id="th1", interrupt_id="i1",
                             tool="refund", payload=PAYLOAD, requester="agent")
        self.assertNotEqual(fresh.approval_id, rec.approval_id)
        self.assertEqual(fresh.status, Status.PENDING)
        self.assertEqual(gate.inspect(rec.approval_id).status, Status.EXPIRED)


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


class RenameShimTests(unittest.TestCase):
    def test_siganta_is_primary_and_approve_twice_shim_works(self):
        import approve_twice
        import siganta
        from approve_twice.cli import demo as legacy_demo
        from approve_twice.core import ApprovalGate as LegacyGate
        from approve_twice.doctor import inspect_checkpoint as legacy_inspect
        from approve_twice.testing import make_gate as legacy_make_gate

        self.assertIs(approve_twice.ApprovalGate, siganta.ApprovalGate)
        self.assertIs(LegacyGate, siganta.ApprovalGate)
        self.assertEqual(approve_twice.__version__, siganta.__version__)
        self.assertEqual(legacy_demo()["refunds"], 1)
        self.assertIn("pattern_match_counts", legacy_inspect({}))
        self.assertIsNotNone(legacy_make_gate())

    def test_idempotency_key_uses_siganta_prefix(self):
        _gate, rec = make_gate()
        self.assertTrue(rec.idempotency_key.startswith("siganta:"))


if __name__ == "__main__":
    unittest.main()
