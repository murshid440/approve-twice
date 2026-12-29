# Changelog

## 0.2.0 — Unreleased

- Renamed from approve-twice to **Siganta**: package, import and CLI are
  now `siganta`. Compatibility shim keeps `approve_twice` imports and the
  `approve-twice` command working. Idempotency-key prefix changed to
  `siganta:` — drain/reconcile in-flight claimed/unknown approvals before
  upgrading if downstream deduplication uses the old key.

## 0.1.1 — Unreleased

- Demo: `demo --naive` now actually executes the bare-boolean failure
  (labelled an illustrative simulation) instead of returning a canned
  result; added `docs/DEMO.md` walkthrough, refreshed
  `docs/demo-output.txt` from a clean-venv run, and expanded
  `examples/refund_demo.py`.
- Audited `recover_interrupted()` for approvals left `claimed` by a crash,
  with stale-claim guard, required actor/reason, and regression tests.
- Approvals bind to `tool_version`: propose/execute with a different version
  is refused instead of reusing the approval.
- Re-proposing after a pending approval expires creates a fresh approval
  instead of returning the expired one.
- SQLite connections are closed explicitly (Windows file locking).

## 0.1.0 — Unreleased

- Initial release candidate.
