# Siganta

**Single-use human approvals for AI agents. Approval is not idempotency.**

Click Approve twice. Refund once.

Siganta is the single-claim approval protocol: replay-safe human approvals for LangGraph interrupts and other paused agent
threads. Siganta binds a decision to one tenant, thread, interrupt,
tool and exact payload, consumes it atomically, and claims the side effect
before execution — so double-clicks, retries, concurrent approvers, stale
approvals and replayed resumes are blocked from claiming the action again.

```bash
# Not yet on PyPI. From a checkout: pip install .  (PyPI name siganta to be claimed at publish)
siganta demo
siganta demo --naive   # the failure this prevents: two refunds
```

60-second walkthrough: [docs/DEMO.md](docs/DEMO.md) · captured output:
[docs/demo-output.txt](docs/demo-output.txt) · script:
[examples/refund_demo.py](examples/refund_demo.py)

## The failure

A resumed LangGraph node restarts from the beginning. If approval is a bare
boolean, or the resume can be replayed, code around the interrupt can run
twice. Approval is not idempotency.

## Quickstart

```python
from siganta import ApprovalGate, SqliteStore

gate = ApprovalGate(SqliteStore("approvals.db"))
payload = {"tool": "refund", "amount_gbp": "500", "order": "123"}

approval = gate.propose(
    tenant_id="acme", thread_id=thread_id, interrupt_id=interrupt_id,
    tool="refund", payload=payload, requester="agent",
)
# Authenticate the approver in your app first. Never trust a resume payload
# to tell you who approved.
gate.decide(approval.approval_id, approve=True, actor=current_user.id)

result = gate.execute_once(
    approval.approval_id, payload=payload, thread_id=thread_id,
    interrupt_id=interrupt_id, tenant_id="acme",
    fn=lambda idempotency_key: payments.refund(
        order="123", amount_gbp="500", idempotency_key=idempotency_key),
)
# result.kind: executed | already_claimed | rejected | expired | unknown | failed | not_approved
# PayloadMismatch / BindingMismatch / NotFound are raised as exceptions.
```

Default approval TTL is 15 minutes. `gate.reconcile(approval_id,
executed=True/False, actor=...)` resolves an `unknown` record after manual
checking. If the claiming process crashed and left a record `claimed`,
`gate.recover_interrupted(approval_id, executed=..., actor=..., reason=...)`
resolves it with an audit trail once the claim is stale (15 minutes by
default) — check the downstream system with the idempotency key first, and set
`stale_after` above your worst-case tool runtime — recovering a claim
that is still executing can cause a duplicate under a new approval.
Approvals are bound to `tool_version` too: proposing or executing with a
different version is refused, so a tool upgrade cannot reuse an old approval.
The `Store` protocol is exported for custom stores.

## Honest guarantee

- **At-most-once approval consumption and execution claiming.**
- **Effectively-once side effects only when the downstream system honours
  the stable idempotency key** (`siganta:<approval-id>`).
- If a tool may have acted but the outcome is unknown, the record enters
  `unknown` and is **never retried automatically**. Reconcile it explicitly.
- SQLite is single-host. Do not use it on NFS or ephemeral filesystems.
  For multi-host deployments, implement the `Store` protocol with Postgres
  conditional updates.
- This package does not authenticate approvers. Your application must do
  that, and authorise the specific action, before calling `decide()`.

## Also included

```bash
siganta doctor checkpoint-export.json   # read-only, counts only
siganta diff old-graph.json new-graph.json
siganta inspect <approval-id> --db approvals.db
```

The checkpoint doctor never echoes values — only key names, counts, sizes
and pattern-match counts. Pattern matches are not proof of PII or secrets.
The graph diff is a heuristic warning layer; it cannot prove paused threads
resume safely. Golden-resume exported checkpoints in CI before deploying.

## Testing helpers

```python
from siganta.testing import simulate_duplicate_decisions
```

Plain helpers, no auto-loading pytest plugin and no global state.

## Development

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

MIT licensed. See `docs/threat-model.md`.

Not affiliated with LangChain or LangGraph.


## Formerly approve-twice

Siganta was previously developed as `approve-twice`. A compatibility shim
keeps `import approve_twice` (including `approve_twice.cli`,
`approve_twice.core`, `approve_twice.doctor` and `approve_twice.testing`)
and the `approve-twice` command working for now; new code should use
`siganta`. The idempotency-key prefix changed from `approve-twice:` to
`siganta:` in 0.2.0, so drain or reconcile in-flight `claimed`/`unknown`
approvals before upgrading if your downstream system deduplicates on the
old key.
