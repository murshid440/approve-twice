# Siganta demo: click Approve twice, refund once (60 seconds)

No account, no network, no real payment. The refund is a local function
that counts how many times it was called.

## Run it

```bash
pip install .            # from a checkout; not yet on PyPI
siganta demo --naive
siganta demo
python examples/refund_demo.py
```

Captured output from a real run: [demo-output.txt](demo-output.txt).
The `idempotency_key` in it is run-specific (derived from that run's
random approval id), so yours will differ.

## Storyboard

| Time | What happens | What to notice |
| --- | --- | --- |
| 0:00 | `demo --naive`: approval is a bare boolean. A double-click / replayed resume runs the refund function again. This is an illustrative simulation, executed for real — it is not library code protecting anything. | `"refunds": 2` |
| 0:15 | `demo`: the same double-click through the gate. Two approvers decide; the second decision is refused. | `"decisions": ["decided", "already_decided"]` |
| 0:30 | First execution runs; the replay is blocked before the refund function is called again. | `"first": "executed"`, `"replay": "already_claimed"`, `"refunds": 1` |
| 0:45 | A replay with a changed amount (£500 → £5,000) is refused outright. | `"changed_payload": "PayloadMismatch"` |
| 0:55 | The stable idempotency key is what you pass downstream, so a payment provider that honours it can deduplicate too. | `"idempotency_key": "siganta:<approval-id>"` |

## What this does and does not prove

It proves the local gate consumes an approval once, claims execution
once, and binds the exact payload. Effectively-once side effects still
depend on the downstream system honouring the idempotency key — see the
"Honest guarantee" section of the README.
