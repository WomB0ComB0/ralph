# Background coding tasks

Use `ralph tasks` to queue a local patch or delegate a PR to GitHub.
A queued task stays on this machine until a worker claims it. The coding
loop, patrol and personal-agent reminders never start a cloud task.

| Former Jules workflow | Ralph replacement | What still needs review |
|---|---|---|
| Start a session and come back later | Submit a Copilot task, then run it with `--apply` | Review the PR, diff and CI on GitHub |
| Pull a small patch | Ask local Ollama for edits in selected files | Inspect the draft and run the project's checks |
| Repair until verification succeeds | Use the ordinary loop with an installed executor, e.g. `ralph --tool codex` | Review the resulting local changes |
| Schedule background work | Run a single-pass worker on a timer | Choose provider and budget explicitly |

## Preserve your Jules work

Google put Jules into read-only mode after November 11, 2026 and announced
shutdown for December 31, 2026. Follow [Google's export instructions](https://jules.google/docs/changelog/2026-10-29)
before the deadline. Use a private directory outside any checkout. The export
can include environment variable values, unpublished diffs, instructions and
other sensitive data. Keep it out of Git, prompts and ticket attachments.

```bash
ralph tasks inventory "$HOME/jules-export"
```

This command works outside Git. It counts the official layout by directory
entry only. It skips links and never reads exported file contents. Look under
`sessions/<id>/patch-*.diff` for drafts. The report includes up to 100 numeric
session IDs with patches. Counts cover at most 100,000 directory entries.
An inventory cannot tell whether the export succeeded or a patch was merged.
Check branches and PRs for duplicates before requeueing work. Review schedules,
memories and setup commands manually. Ralph never runs or imports them.

Replace `TOOL=jules` and `TOOL=jules-cli` in your shell, trusted configuration
and timer units. The normal loop and triage stop on these old choices. No
prompt gets silently redirected. Existing Jules provider files stay in place.
For a Google-hosted interactive alternative, see [Antigravity Remote Agents](https://antigravity.google/docs/remote-agents/).
Its CLI currently excludes print mode. Ralph's existing `--tool agy` runs a
local coding agent and does not resume a Jules session.

## Local patch

Use Python 3.11+, Git, curl and a local Ollama server with a GGUF coding model
installed. Use a server that supports the `:local` selector. For strict local
operation [disable cloud features](https://docs.ollama.com/faq) on the server
with `OLLAMA_NO_CLOUD=1` and restart it. The server and model are trusted.
Replace the example model and filename with ones available on your machine.

```bash
cd /path/to/checkout
id=$(printf '%s\n' 'Fix the spelling error in the introduction.' |
  ralph tasks submit --provider ollama --model qwen2.5-coder:7b --file README.md |
  jq -er .id)
ralph tasks run "$id"
ralph tasks diff "$id"
```

Only regular Git blobs from the recorded commit are used. Local changes,
untracked files and project configuration are excluded. Select 1–8 distinct
UTF-8 files with LF endings using repeated `--file` options. Each file is capped
at 32 KiB and total input files at 48 KiB. Hidden paths, symlinks and some
common credential patterns are refused. Review inputs yourself, since these
checks cannot identify all sensitive material.

The client sends the task and selected contents to loopback port 11434.
It ignores proxies, redirects and endpoint overrides. The model returns one
exact replacement per edited file. It cannot issue shell commands. Ralph checks
unique matches, validates Python or JSON syntax where applicable and generates
the patch itself. It checks and replays the patch in a temporary directory,
then compares the bytes. A draft is limited to 64 KiB and 400 added or removed
lines including headers. The model call has a five-minute timeout.

`patch_ready` means the diff passed these mechanical checks. Review it and
test its behavior. Ralph does not write it to the checkout. To check whether
it still applies to the current working tree, use the following command.

```bash
set -o pipefail
ralph tasks diff "$id" | git apply --check -
```

## Hosted pull request

Use an authenticated [GitHub CLI with agent-task support](https://docs.github.com/en/copilot/how-tos/use-copilot-agents/cloud-agent/use-cloud-agent-from-cli)
(version 2.80 or later) and an eligible paid Copilot plan with cloud agent
enabled for this repository. This preview feature can consume paid usage.
Run from a trusted checkout with a single GitHub.com origin. Always specify
the intended repository and remote base branch. Unpushed local work is excluded.

```bash
id=$(printf '%s\n' 'Add tests for empty input and run the relevant suite.' |
  ralph tasks submit --provider copilot --repo OWNER/REPO --base main --key issue-123 |
  jq -er .id)
ralph tasks status "$id"
ralph tasks run "$id" --apply
ralph tasks check "$id"
```

Only the run or worker command with `--apply` sends the prompt to GitHub.
The hosted agent gets the permissions and repository access configured on
GitHub. Its branch and PR can be visible to collaborators. The queue sends no
local source files, credentials from Jules or local verification logs. Keep
secrets out of the request. There is no automatic push by Ralph, approval,
merge or deployment. Review permissions on the hosted service independently.

`run` returns after submission. GitHub continues the work even when the local
machine is off. `status` and `list` show cached receipts. `check` refreshes the
specific session and records `pr_open` only after GitHub independently confirms
an open, nonempty PR in the expected repository against the expected base.
This is a review handoff. Check branch protection, CI and the current head before
merging. Handle feedback and active-session cancellation directly on GitHub.

### Recover a lost response

A timeout, missing session ID or unexpected provider output can mean GitHub
accepted the request. Ralph marks it `uncertain` and never sends it again.
Inspect [GitHub's agent sessions](https://github.com/copilot/agents) and
compare the task ID in the submitted prompt, repository, PR and branch.
Only associate a session after confirming it belongs to this task.

```bash
gh agent-task list --limit 50 --json id,repository,state,pullRequestUrl
ralph tasks check "$id" --session "$REVIEWED_SESSION_UUID"
```

The UUID must be unclaimed in this checkout. Ralph checks the PR identity,
including any known PR number, and stores the association. A creation job ID
is different from a session UUID. A failed check leaves the last observation
in place. Repeat the read-only check after a transient failure.

## Operations

```bash
ralph tasks list
ralph tasks worker --provider ollama --once
ralph tasks cancel "$id"
ralph tasks forget "$id" --apply
```

Use the last two commands only for tasks you intend to withdraw or remove.
`cancel` works only before dispatch. `forget` removes an inactive receipt and
its duplicate guard, including for an uncertain task. Confirm the remote
outcome before forgetting. A new key also counts as a new submission.

To drain the local queue in the background on Linux, start a transient
user timer from the checkout. Use the installed launcher on your PATH.

```bash
systemd-run --user --unit=ralph-local-tasks --working-directory="$PWD" \
  --on-active=5s --on-unit-inactive=2min "$(command -v ralph)" tasks worker --provider ollama --once
systemctl --user status ralph-local-tasks.timer
# Stop when no longer needed
systemctl --user stop ralph-local-tasks.timer
```

This example schedules no paid requests. A cloud worker requires
`--provider copilot --apply` and can send one queued request per invocation.
Use the same account, checkout, PATH and state home for submission and work.
To repeat an intentional task each week, submit it with a distinct reviewed
period key such as `--key "weekly-$(date -u +%G-W%V)"`. Reusing a key with new
inputs fails. Without a key, identical submissions reuse their existing receipt.

The private SQLite queue lives under `$XDG_STATE_HOME/ralph/tasks`, defaulting
to `~/.local/state/ralph/tasks`. Each checkout has its own canonical path,
device and inode scope. Moving or recloning a project creates a fresh queue.
Keep this directory outside the checkout. The queue holds up to 256 receipts.
It retains pending instructions (8 KiB maximum), drops them on claim or
cancellation and keeps local patches until forgotten. Same-account processes
can access these data. Use trusted executables, a private state home and local
storage with working file locks.

One dispatch worker owns each checkout. Checks of already submitted cloud
tasks can proceed during a local draft. A stale response cannot overwrite a
changed receipt. If a worker dies, the next locked operation
marks abandoned local work failed and remote work uncertain. Ralph does not retry these requests. To repeat a failed local request after fixing setup, submit it under a
new key. `ralph tasks` does not source `.ralphrc` or start the main loop.
