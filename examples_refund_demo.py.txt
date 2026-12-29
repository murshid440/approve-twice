"""60-second demo: the same double-click, with and without the gate.

Run after `pip install .`:
    python examples/refund_demo.py

1. Naive (illustrative simulation, executed for real): approval is a bare
   boolean, so the replayed resume runs the refund function twice.
2. Protected: two approvers decide, the action executes once, a replay is
   `already_claimed`, and a changed amount is refused (PayloadMismatch).
   The idempotency key is run-specific: it is derived from the random
   approval id created for this run, so it differs every time.
"""
import json

from siganta.cli import demo

for label, result in [("naive (no gate)", demo(naive=True)),
                      ("protected (Siganta)", demo())]:
    print(f"== {label} ==")
    print(json.dumps(result, indent=2, sort_keys=True))
