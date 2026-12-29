# Changelog

## 0.1.1 — Unreleased

- Audited `recover_interrupted()` for approvals left `claimed` by a crash,
  with stale-claim guard, required actor/reason, and regression tests.
- Approvals bind to `tool_version`: propose/execute with a different version
  is refused instead of reusing the approval.
- Re-proposing after a pending approval expires creates a fresh approval
  instead of returning the expired one.
- SQLite connections are closed explicitly (Windows file locking).

## 0.1.0 — Unreleased

- Initial release candidate.
