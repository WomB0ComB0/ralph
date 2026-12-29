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
