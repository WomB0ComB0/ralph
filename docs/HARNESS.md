# Adaptive guidance and offline evaluation

Ralph keeps the original coding loop and its independent completion checks. A
component can contribute a short, reviewed instruction. It cannot supply a shell
command, change a tool grant or choose a verifier. Normal runs do no search.

```mermaid
flowchart TD
    M[Iteration metrics] --> P[Recurring failure]
    P --> S[Two catalog proposals]
    S --> V[Validation against current policy]
    V -->|Stable wins| H[Hidden holdout]
    V -->|Regression or tie| K[Keep current policy]
    H -->|Pass| C[Candidate skill]
    H -->|Fail| K
    C --> T[Probation]
    T --> A[Human approval]
    A --> R[Project policy]
    R --> D[Adaptive prompt]
    D --> M
    R -->|Rollback| K
```

## Trust model

The trusted operator owns the installation, the private state directory, the
evaluation image and the hidden suite. An agent with unrestricted access to
that same account is not isolated. Use a separate identity or sandbox for
untrusted providers. Keep evaluation state, expected answers and credentials
out of their reach. Project metrics are only leads. They cannot promote tools
or supply prompt text. Approval binds the selected catalog entry and version
to a project, experiment and previous policy. Synapse is informational only.

## Acceptance criteria

- Keep the default path free of extra model calls and Python startup.
- Account for attached components, estimated input tokens, provider time and
  outcome, including model exhaustion, without adding prompt bodies to metrics.
- Refuse unsafe suites, duplicate cases, missing evidence and uncertain results.
  Keep the unchanged baseline available and give it the same retry budget.
- Choose on validation only. Require at least one stable win and zero losses
  against every baseline success on both splits. Never treat a tool failure
  as a baseline loss. Bound the number and duration of isolated runs.
- Stage only at explicit request. Recheck the Skills gate and require explicit
  activation. Detect changed evidence or skill content. Support withdrawal.
