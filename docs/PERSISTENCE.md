# Persistent personal agents

## Scope and trust

The unit of work here is a local review item. A person registers each project,
chooses the sources Ralph can observe and sets a goal with a reminder or periodic
brief. This command runs before project configuration. No agent output, reminder,
fact or watched file supplies a command or changes a permission. No prompt, model,
network, Git or repository writes are needed. Existing Ralph workflows keep their
own approvals. An acknowledgement measures the value of a reminder. Only a person
can mark the underlying goal complete.

## Execution model

- The operator's private SQLite database owns goal state, event checkpoints,
  typed observations, memory revisions and the local outbox. The same OS user
  and their trusted state directory are the authority. Separate untrusted users
  with distinct OS accounts. A project name scopes information, it is not an
  authentication mechanism.
- One bounded tick ingests selected local Ralph artifacts, then dispatches pending
  observations in order. A crash between these transactions leaves pending work.
  A crash during dispatch rolls back both the receipt and the checkpoint.
  A retry cannot duplicate a committed local delivery for the same retained event.
- Only explicitly named projects participate in a cross-project comparison.
  External data never becomes an instruction. Facts are versioned operator notes.
  A revoked or replaced fact must disappear from both new and old reminders.
- A missing or unreadable source must never imply a successful run or a resolved
  finding. Partial failures are visible and retried independently. SQLite lock
  contention and capacity limits defer work rather than overwrite pending items.
- Replay uses user feedback on delivered reminders. A proposal to reduce noise
  must preserve every useful and unlabelled example. Promotion requires an
  explicit decision and must remain reversible.

## Test plan

Exercise duplicate, concurrent and out-of-order intake, crashes between commits,
clock jumps, self-reports, timers, source outages, cancelled or expired intentions,
changed preferences, evidence scope, denial of cross-project access and feedback
replay over months. Run with a temporary HOME and no credentials or external calls.

## Operator guide

Requires Python 3.11+ with SQLite and a POSIX filesystem. Run from a trusted
account with a trusted Ralph installation. The command also works through the
symlink created by `install.sh`. All outputs are JSON except help, errors,
`serve` startup and `outbox --text`. Dates in JSON are epoch seconds. Durations
are in seconds.

### First review

Register an existing directory with a stable absolute path. This example reads
local run manifests and signals. It starts no service.

```bash
ralph agent project add app "$(pwd -P)" --sources runs,signals
ralph agent project list
ralph agent fact set owner "Release team" --project app --ttl 604800
ralph agent goal add exits --project app --on run.interrupted \
  --title "Review the last exit before resuming" --context owner --limit 30
ralph agent goal add daily --project app --every 86400 --title "Review project health"
ralph agent tick --project app --once
ralph agent inbox --project app
ralph agent outbox --project app --text
ralph agent stats --project app
```

To try it immediately, create a manual event with an ID unique to this project.
Repeating the same ID is harmless within the retention window. Reusing the ID
for another kind is an error. Manual events carry no payload or executable text.

```bash
ralph agent goal add release --project app --on manual.candidate \
  --title "Check the release notes" --cooldown 0 --limit 30
ralph agent emit manual.candidate --project app --id rc-01
ralph agent tick --project app --once
ralph agent outbox --project app --text
```

Use the displayed numeric ID to label a delivery. A reminder can be useful even
while the work is unfinished. Close the goal explicitly when the work is done.

```bash
ralph agent ack 1 --project app --feedback useful
ralph agent goal list --project app
ralph agent goal complete release --project app
```

### Goals and timing

| Trigger | Timing |
|---|---|
| `--on manual.NAME` | A local operator supplies the exact event kind and an ID. NAME starts with a lowercase letter and may contain lowercase letters, digits, hyphens and underscores. |
| `--on run.interrupted` | A subscribed terminal run is observed. Other terminal kinds are `run.completed`, `run.incomplete`, `run.failed` and `run.paused`. |
| `--on signal.open` or `--on signal.regressed` | An open signal or regression appears with a new fingerprint. |
| `--on cti.reported` or `--on cti.incomplete` | A subscribed CTI brief reports corroborated matches or incomplete coverage. Only counts and opaque references travel here. Inspect the original evidence before acting. |
| `--after 600` or `--at 2027-02-01T15:00:00Z` | One review on the first tick at or after the due time, before expiry. |
| `--every 86400` | A periodic snapshot of project counters taken before the tick dispatches notifications. A late tick coalesces missed intervals and retains the original cadence. |

Choose exactly one trigger. The default lifetime is 90 days. Use `--ttl` up to
366 days. One-shot deadlines must be inside that interval. Repeating intervals
must be at least 60 seconds. Defaults are three deliveries per event goal with
a 24-hour cooldown and 90 deliveries per recurring timer. Use `--limit` up to
10,000. Event cooldowns range from zero to 30 days. Cooldowns apply at dispatch
and discard extra matches. Hitting a limit marks the goal exhausted, never
completed. Use `goal pause NAME`, `goal resume NAME`, `goal cancel NAME` or
`goal complete NAME` with `--project app`. Cancellation, completion and expiry
withdraw pending cards. Pausing keeps existing cards visible. Only newly observed
events after registration or resume qualify. A file written earlier but first read
after resume counts as a new observation. An overdue timer resumes once.

### Reading local artifacts

A project defaults to no sources. The immutable grant accepts `none` or a
comma-separated subset of `runs,signals,cti`. For CTI register the operator
directory containing the briefings, which may differ from the protected checkout.
The grant covers all CTI briefs below that directory. Use separate operator
directories for different trust domains.

- Runs come from `.ralph/runs/*/run.json`. Only terminal status, selected reason
  codes and standard run IDs are eligible. A status is an observation, never
  proof that the work was independently verified.
- Signals come from `.ralph/artifacts/signals/*.json`. The reader ignores
  resolution text and reports severity and recurrence count.
- CTI reads existing `.ralph/artifacts/cti/*/*/brief.json` files when available.
  No collection, publication, credentials or live services are involved.
- `ref` is the first 24 hexadecimal characters of SHA-256 of the UTF-8 relative
  path beginning with `.ralph/`. These identifiers can be guessed for predictable
  paths. Treat receipts as private. A changed root device or inode halts the tick.
- For a comparison use `ralph agent digest --project app --project other`
  after registering both projects. It shows counts, shared event kinds and
  matching signal references across the selected history. This can surface
  repeated problems. Check the source files to establish a common cause.

### Memory, learning and reversal

`fact set KEY VALUE`, `fact get KEY`, `fact history KEY`, `fact list` and
`fact revoke KEY` all require `--project NAME`. The key and version in a review
refer to the note active at delivery. If the version changes, expires or is
revoked, the card shows no note. An old version never becomes current again.
History retains revoked text. These are local, operator-entered notes and never
grant permission. Keep credentials and sensitive material out of arguments,
including notes, IDs and titles. Shell history and other local processes may
expose arguments. Common credential patterns are rejected as a precaution.

Use `--feedback noise` for an unwanted reminder. After collecting feedback,
`ralph agent replay exits --project app` compares longer cooldowns on retained
deliveries. A supported change must suppress noisy reminders at two or more
distinct additional timestamps without losing useful or unlabelled ones or
bringing back previously suppressed samples. To apply a suggested 300 seconds
use `ralph agent replay exits --project app --cooldown 300 --apply`. This
rechecks history in the write transaction. Only an active event goal with no
outstanding change can be tuned. Use `ralph agent goal rollback exits --project app`
to restore the previous value. Replay cannot measure missed opportunities or
guarantee future performance. It never modifies Ralph's skills or grants.

### Fast local commands on Linux

For repeated commands, keep one interpreter and argument parser ready. Build
from a trusted checkout with a C11 compiler, Linux with `/proc`, and the usual
Python and SQLite runtime. This replaces the user-local `ralph` symlink.

```bash
./install.sh --fast
"$HOME/.local/bin/ralph" agent serve
```

After `ready`, use the same account and state home in another terminal.

```bash
ralph agent tick --project app --once
ralph agent stats --project app
```

The native client passes other Ralph commands to Bash unchanged. To try the
client without installing it, run `./scripts/build-agent-client` and invoke
`./lib/ralph-fast` directly. The checkout's `./ralph.sh agent` also uses the
client when built. Stop the foreground worker with Ctrl+C or SIGTERM. It never
schedules ticks. To remove the optimization, run `./install.sh` and then
`rm -f lib/ralph-fast` in that checkout. Rebuild and restart after updates.

- One worker per state directory serves requests sequentially. It uses a
  private mode-0600 named pipe and one randomly named reply pipe per client.
  Pipe contents stay in memory. All processes running as this OS user are
  trusted. No network listener, project shell configuration or service install
  is involved.
- Each request reopens SQLite, checks state permissions, and follows the same
  transaction and grant checks as a fresh process. No grants, project files or
  facts are cached. Existing v1 databases build three additional indexes on
  first use. Allow some time and free space for that first operation.
- With no listener or an argument list too large for one atomic 4 KiB request,
  the client starts Python once. Unsafe paths and incompatible workers fail
  closed. The client waits up to ten seconds for transport. A lost reply can
  follow a committed write. If exit 75 reports an unknown outcome, check the
  project, inbox or outbox before retrying. The client never resends a write
  after handing it to the worker.

To measure your own setup, the following benchmark creates throwaway projects,
checks each result and reports median and p95 wall times in milliseconds. The
last command starts and stops its own worker outside the measured rounds.

```bash
python3 -IB tests/bench_agent.py --runs 40
python3 -IB tests/bench_agent.py --runs 40 --native
python3 -IB tests/bench_agent.py --runs 40 --native --serve
```

### Scheduling and recovery

Call `ralph agent tick --project app --once` from cron or a systemd user timer.
Use one invocation per registered project and the same state home every time.
A five-minute cron example follows. Nothing is installed automatically.

```cron
*/5 * * * * "$HOME/.local/bin/ralph" agent tick --project app --once
```

- Exit 0 means the pass ran. Inspect `queued`, `gaps` and `stats.sources`
  before interpreting coverage. A missing optional store has no last complete
  scan. A previously seen store that disappears reports a gap. Source failures
  back off from one minute to one hour. No missing evidence resolves an issue.
- Exit 75 indicates lock contention or capacity pressure. A blocked pass may
  have committed some reviews. Acknowledge items, then retry. An event with
  multiple recipients commits all its cards together. Exit 2 means invalid
  input, a revoked grant, a backwards clock or unavailable state. Check directory
  permissions and the system clock before retrying.
- SQLite state lives at `$XDG_STATE_HOME/ralph/agent/state.sqlite3`, defaulting
  to `~/.local/state/ralph/agent/state.sqlite3`. Use a local filesystem.
  The directory is private and the database is mode 0600. This is plaintext
  user state. A process with the same OS identity can read and change it.
- Limits per project are 64 goals, 128 fact keys with 32 versions each, 1,024
  queued events and 1,024 outstanding cards. One tick processes up to 64 events.
  Inbox and outbox show 100 items at a time. The coordinator keeps 3,072
  recently seen processed events and 3,072 closed cards per project. After
  eviction, an old ID can be accepted again. Stats describe retained records.
  There are at most 32 projects and 65,536 SQLite pages across the database.
- Each enabled source inspects up to 1,024 directory entries, 64 files and
  8 MiB per attempt. Files must be regular, unlinked elsewhere and at most
  128 KiB each (2 MiB for CTI). A file or byte limit leaves a gap and a cursor.
  Healthy pages continue on the next tick with zero retry delay. For example,
  65 small files take two ticks and 1,024 take sixteen. A complete pass requires
  a stable list of names across pages. Changes during a pass keep the gap open
  until a clean pass starts at the beginning and finishes. Completion records
  coverage of those names over time, without claiming an atomic snapshot.
  Invalid records and directory listings above the 1,024-entry cap still cause
  backoff. Entries beyond that cap may stay unseen.
- To retire a closed goal and its cards use `goal forget NAME --project app --apply`.
  To block access use `project revoke app`. Reuse of that identity or directory
  requires `project forget app --apply` after revocation. This deletes the
  project's coordinator records, including notes and feedback. It leaves the
  original project and all other projects intact.
