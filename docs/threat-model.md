# Threat model

Protected: replayed approval, double-click, concurrent approvers, concurrent
execution claim, stale/expired approval, payload changed after approval,
approval moved across tenant/thread/interrupt, reject-then-execute.

Not protected: unauthenticated approver (host app must authenticate and
authorise), compromised approval database, direct graph invocation bypassing
the gate, non-idempotent downstream API after a crash in the unknown window,
approval fatigue or a human approving the wrong thing.

Raw payloads are not stored; only a versioned canonical digest. Floats are
rejected because their canonical form is ambiguous. Store files are created
with restrictive permissions where the OS supports it.
