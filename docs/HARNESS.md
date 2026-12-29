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

## Using the harness

Run from the project root. Inspection and experiment commands use Python
3.11+ and bypass project shell configuration. They do not start the coding
loop. Use a trusted installation and PATH. The normal coding loop keeps
Ralph's existing configuration behavior.

| Command | What it does |
|---|---|
| `ralph harness list` | Show every reviewed instruction, its version, activation conditions and permission. |
| `ralph harness plan --trigger stall` | Preview the selected instructions and trace. Use `--mode fast` to inspect the empty addition. |
| `ralph harness trace` | Summarize observed iterations by attached component versions. |
| `ralph harness propose` | Suggest general and specialized alternatives for problems seen in two or more distinct runs. |
| `ralph harness status` | Inspect staged receipts, comparative results, probation dates and activation. |
| `ralph --harness adaptive --once` | Run one normal coding iteration with adaptive context. This command can change the project. |

Fast mode is the default. It starts no additional interpreter and injects no
guidance. Adaptive mode runs the local selector before prompt estimation, once
per iteration. Neither mode adds provider calls. In adaptive mode, planner and
tester roles take precedence. For engineers the first matching rule wins.

1. A previous failed verification in this invocation selects `verify_fail`.
2. At least three no-progress iterations select `stall`. A shorter positive
   streak selects `no_progress`.
3. At least 16,000 estimated tokens in the last input selects `token_blowup`.
4. A local `test/` or `tests/` directory selects `tested_project`. Other work
   uses `ordinary`.

The selected guidance includes one base component and at most one approved
addition, together at most 600 characters. The model sees only catalog text.
An absent or invalid approval falls back to the base component. If selection
itself is unavailable the iteration continues with fast mode. The host's
private approvals are intentionally unavailable in an isolated sandbox.

### Reading the evidence

Look for `harness` in the JSONL iteration metrics and in each step's
`provider-summary.json`, including exhausted provider calls. The latter have
no normal completed-iteration metrics row. These fields describe attached
guidance. They cannot establish whether a model followed it. Latency describes
provider time. Token counts are input estimates, not total billable usage.
Ralph's existing prompt and output files remain sensitive.

The ledger reader examines the last 1 MiB and at most 2,000 lines of
`.ralph/state/metrics.json`. Export `METRICS_FILE` to use a different ledger.
It ignores malformed rows and deduplicates run ID and iteration. Older rows
show up as unattributed. Proposed triggers use verification failure, streak,
unchanged project and large input in that order. Proposals do not cause writes.

## Offline evaluation

Only `evaluate` runs experiments. It requires a recurring trigger, a trusted,
locally installed Docker image and a private case file. The operator supplies
the image's inference or task runner. No weights, cloud provider, benchmark
data or answer key ship with Ralph. Use a fixed executor, model and generation
settings across all attempts. This tests the effect of guidance on your
runner. It does not replay the full coding loop or measure arbitrary PR quality.

```bash
ralph harness propose
IMAGE_ID=$(docker image inspect --format '{{.Id}}' my-reviewed-runner:local)
ralph harness evaluate verify_fail --image "$IMAGE_ID" --suite "$HOME/evals/repair.json"
```

The default prints a comparison without recording a policy. Add `--stage` to
that command to record a qualifying result. This is a new evaluation whenever
you run it. Choose a larger fixed memory budget for an offline model with
`--memory-mib 8192` (default 1024, maximum 16384).

### Case and runner contract

Use a mode-0600 JSON file owned by your user, outside the checkout, with an
absolute canonical path, no links and at most 128 KiB. Supply 4 to 12 distinct
cases including at least two for each split. Each case has exactly these keys.

| Key | Value |
|---|---|
| `split` | `validation` or `holdout` |
| `input` | Nonblank UTF-8 task, up to 2,048 bytes |
| `sha256` | Lowercase SHA-256 hex of the expected answer bytes |

For example, generate a private test file for an image that answers short
arithmetic questions with bare numbers. These cases illustrate the interface.
Use unseen, representative tasks when deciding whether to promote a change.

```bash
mkdir -p "$HOME/evals"
python3 - <<'PY'
import hashlib, json, os
from pathlib import Path
os.umask(0o077)
rows = [("validation", "2+2", "4"), ("validation", "7*3", "21"),
        ("holdout", "9-2", "7"), ("holdout", "8*9", "72")]
with (Path.home()/"evals/repair.json").open("x") as f:
    json.dump([dict(split=s, input=q, sha256=hashlib.sha256(a.encode()).hexdigest())
               for s, q, a in rows], f)
PY
```

Each trial starts a fresh container. Its entry point reads one JSON object on
stdin containing `input`, `guidance` and `trial` (1 or 2). Apply the guidance as
procedure context and pass the task as data. Return the exact answer on stdout
and exit zero. Ralph removes one final LF, hashes the remaining bytes on the
host and compares the result against the private digest. The split, expected
digest, other outputs and trial scores never enter the runner. Logs on stdout
break exact matching. Send diagnostics to stderr, which Ralph discards.

The runner uses a pinned local image ID, no pulls, no network, no host
mounts, a non-root UID, a read-only root filesystem, 32 MiB scratch space,
a single CPU and a 64-process limit. Do not bake secrets or suites into the
image. The request limit is 4 KiB after JSON encoding. Output is capped at
64 KiB. Each attempt has 30 seconds under a shared ten-minute trial deadline.
A failed, empty, oversized or timed-out execution stops the comparison. Cleanup
is best effort after interruption. Docker must be trusted and available locally.

### Selection and activation

Validation compares the current policy and up to two alternatives. Both the
current policy and each alternative get two attempts per case. Credit the
current policy for either passing attempt. Require the challenger to pass both.
A challenger must keep every protected case and gain at least one. Rank
eligible challengers by wins, then shorter guidance, then stable ID. Compare
only the frozen finalist and the current policy on holdout with the same
rule. Keep the baseline on any holdout loss or no new win. A minimal
four-case experiment with two challengers and a finalist runs 20 containers.
Rotate private cases between experiments to limit overfitting.

A staged receipt contains aggregate scores and times, catalog and suite
digests, image ID, selected alternative, prior approval and project identity.
An experiment skill has its own directory. It cannot enter ordinary skill
recall or become a global skill. Three days of probation must elapse before
the operator can approve it. The waiting period alone provides no evidence of
real-world use. Review the holdout outcomes and newer failure signals first.

```bash
ralph harness status
ralph harness promote "$RECEIPT" --apply
ralph harness plan --trigger verify_fail
ralph harness rollback "$RECEIPT" --apply
```

Use the full receipt ID from the staged result. A changed baseline requires
a fresh experiment. Rollback withdraws the selected skill and restores its
previous approved policy when still valid. When a catalog change or corrupted
receipt invalidates the selected policy, `status` shows its ID and
`selected_for`. Roll back that ID to clear the stale reference safely.

Promotion and rollback accept `--sync` with an explicit `SYNAPSE_TENANT`.
The optional summary includes a receipt reference, component, version,
trigger, decision and holdout win count. A transport failure does not undo
local changes. Remote documents never activate a policy.

The operator store is under `$XDG_STATE_HOME/ralph/harness`, defaulting to
`~/.local/state/ralph/harness`. Scope includes the canonical project path,
device and inode, so moving a checkout invalidates prior associations. Limit
64 receipts per scope. Archive obsolete, unreferenced receipts outside that
directory before staging more. Keep the active rollback chain intact.

## Verification

```bash
bash tests/test_harness.sh
bash tests/test_harness_engine.sh
./tests/run_all.sh
```

The first test exercises the complete comparison and promotion workflow with
a deterministic local Docker stand-in and a fake Synapse endpoint. The second
drives the real prompt builder, metrics and completion gates with a stub
provider. Neither requires model credentials or a network connection.
