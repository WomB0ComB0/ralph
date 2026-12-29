# Ralph tests

Run everything:

```bash
./tests/run_all.sh
```

Exit code is `0` only if every suite passes. Each suite is hermetic — it sources
`lib/*.sh` directly and uses its own `mktemp` sandboxes, so nothing touches your
working tree.

## Suites

Case counts are not listed here: they drift with nearly every change. `./tests/run_all.sh`
prints each suite's live pass/fail count.

| File | Covers |
|------|--------|
| `test_now_tier.sh` | Durability + safety: retry/backoff, recovery state, failure-≠-done + circuit breaker, Docker sandbox args and explicit `flock` provisioning, name-only sandbox secret forwarding (no value in argv/logs), secret scan, flock singleton |
| `test_next_tier.sh` | Triggers + observability + self-tuning: `--once`, backlog-drain, RUN_ID/run dirs, `review_run`, lazy-threshold recommendation, entry-point dep-gate deferral, `--version`, `RALPH_UNATTENDED` mapping, and explicit sandbox CLI precedence |
| `test_run_manifest.sh` | Durable run lifecycle: allowlisted schema, permissions, atomic and serialized monotonic heartbeats, lock contention fallback, progress, explicit outcomes, resume lineage, stale-run reconciliation, unexpected exits, and HUP/INT/TERM handling |
| `test_processes.sh` | Supervised process boundaries: run-local mode-`600` identity handshake, session/group isolation, direct exit/output preservation, daemonized descendant completion, late-fork TERM/KILL escalation, PID-reuse guards, parent-death cleanup, and bounded sanitized evidence |
| `test_cleanup_stats.sh` | Read-only `cleanup-stats` aggregation across retained runs: valid aggregation, kind separation, nearest-rank p50/p95 edges, malformed-artifact skipping, empty/missing input, retention boundary (immediate children only), redaction, and symlink safety |
| `test_loop_guards.sh` | Pure loop guard predicates: stall ceilings, run budget ceilings, and backlog-drain completion gate enforcement |
| `test_runtime_verification.sh` | Runtime verification: safe declared command discovery/execution, timeout evidence, opt-in live smoke, cleanup evidence, and project-owned health-port checks |
| `test_lists.sh` | Configurable excludes + list defaults: `hash_exclude_names`, health-port / model-family / sandbox-env overrides, `gitdiff-exclude`, project-hash cache invalidates on uncommitted changes |
| `test_signals.sh` | Signal + LOG.md compounding: `theme_key` normalization/dedup, lifecycle (open/ack/resolved, regressed-reopen), bounded recall, prune, co-occurrence (`related`) links |
| `test_skills.sh` | Guarded skill-authoring: candidate→approved guard, auto-capture, ranked recall, synthetic-note rejection, **cross-project (global) skills** |
| `test_swarm.sh` | Bounded swarm scheduler: live-PID active count, dead-agent reaping, slot-gating, run-history |
| `test_lint.sh` | Knowledge-lint curator pass: gaps / orphaned / stale / approval-backlog / high-severity, quiet mode |
| `test_quality_gate.sh` | Durable `QUALITY.md` rubric creation, prompt injection, and `Quality Gate: pass` completion policy |
| `test_ai_tools.sh` | AI-tool command builder and execution lifecycle: per-tool invocation, headless flags, scoped env, timeout/quiescence behavior, output normalization, session resume, process-group isolation, no-survivor timeout/TERM cleanup, SIGKILL parent-death guarding, and singleton-lock release |
| `test_jules_provider.sh` | Jules remote executor: payload modes, persisted session reuse, PR completion output, and patch-mode local apply with fixture API calls |
| `test_jules_auth_argv.sh` | Jules API key stays off argv: a fake `curl` on PATH records its argv, its `/proc` cmdline and the headers it received across GET, POST, sequential calls and a failing call; the key must reach curl and appear in no process's argv. Recording `printf`/`echo` stubs on PATH and a canary longer than the pipe buffer also catch the key being handed to an external program (`/usr/bin/printf`, `env printf`); a self-check proves both traps fire |
| `test_models.sh` | Dynamic model resolution (`_pick_latest_model`/`resolve_model_for_tool`): newest-per-role from a live list, claude alias, amp/codex self-select, agy `agy models`, determine_model source precedence, param-count guard, alias validation |
| `test_fallback.sh` | Smart model management: `classify_tool_failure` (rate-limit/overload/quota/auth/timeout), `build_model_chain` (primary + fallbacks, local-first, dedup), `preferred_local_model`, `run_ai_with_fallback` graceful degradation, non-sticky, stderr classify, real provider payloads + exit/signal codes (128+N range), rc guard |
| `test_triage.sh` | Cross-repo read-only GitHub triage: allowlist parsing (env + `ralph.targets`, dedup/comments), gh-JSON parsers for failing CI + Dependabot/code-scanning/secret-scanning, severity ranking, error-object guard, CI-autofix safety gates, opt-in workflow autofix, stale-branch skip, workspace GC |
| `test_memory.sh` | Genetic memory: `<memory>…</memory>` extraction from agent output, `store_lesson` dedup + defensive init, `recall_lessons` read-back, null-safety |
| `test_agents.sh` | Synapse client and per-agent live probes with hermetic HTTP and CLI fixtures |
| `test_synapse_auth_argv.sh` | Synapse bearer stays off argv: a fake `curl` on PATH records its argv, its `/proc` cmdline and the headers it received across `_synapse_call`, retries and the live test; the token must reach curl and appear in no process's argv, with the same external-`printf` traps and self-check |
| `test_ollama_agent.sh` | Local Ollama agent tool loop with a fake HTTP server, premature-finish rejection, and bounded file writes |
| `run_internal_tests.sh` | Wrapper for the native `ralph --test` (the suite embedded in `lib/tools.sh`) |

## Writing tests

These are plain bash assertion harnesses (no framework). A suite sources the libs,
sets up a temp sandbox, and prints `TOTAL: N passed, M failed`. Follow TDD: add a
failing assertion first, watch it fail, then implement. New library behavior should
land with a matching case here (or in the native `run_internal_tests` in
`lib/tools.sh` when it needs the full runtime).

## Optional unattended soak

`tests/unattended_soak.sh` runs the real entry point in a disposable Git repository with local fixture executors. Each seeded cycle injects TERM and KILL, resumes from a checkpoint, checks process cleanup, cleanup evidence, and stale-run reconciliation, verifies retention, and emits a mode-`600` JSON report without calling a model provider.

```bash
tests/unattended_soak.sh --cycles 2 --duration 120 --seed 42 \
  --output /tmp/ralph-soak.json
```

## Optional Docker smoke

`tests/sandbox_provisioning_smoke.sh` exercises the Docker sandbox image with a
stubbed selected AI tool. It requires Docker, builds `ralph-sandbox:latest` if
missing, and does not call a real model provider.

## Measuring local overhead

Run `python3 -ISB tests/bench_signals.py --signals 100 --runs 5` from a trusted
checkout. It uses temporary resolved records, alternates the shell fallback and
batched implementation, and reports nearest-rank p50 and p95 milliseconds for
recall plus four resolution families. It includes shell and interpreter startup.
Use more rounds for tail estimates. The efficiency suite runs a short sample
without a speed threshold. Regression checks count work and verify output.

`benchmark.sh` runs an actual provider. Use a disposable checkout with an
existing `AGENTS.md`. It isolates the metrics ledger and measures the entire
process with a monotonic clock. The report lists provider latency separately.
Retries reserve estimated input tokens before each attempt. Provider billing
and generated output tokens are outside that estimate.

The headless watchdog reads no display counts. Interactive progress shows
the current task, model and elapsed time. Completion still checks Beads.
The watchdog uses metadata while quiet. Iteration boundaries independently
read content, ignore private Ralph state and hash symlink targets as text.
Provider summaries retain up to 2,048 bytes per redacted tail line. Complete
output remains in the step trace. Memory blocks over 8,192 characters are
skipped without discarding subsequent valid notes.

## Continuous integration

`.github/workflows/ci.yml` runs on every pull request and on pushes to `main`. The
`test` job is hermetic: it installs `bc`/`jq`/`sqlite3`, checks Bash syntax and
Python compilation, runs `./tests/run_all.sh`, and (on PRs) runs a whitespace check
against the base SHA. It never calls a model provider and never needs AI, Jules,
Synapse, or GitHub write credentials (`permissions: contents: read`).

**Required status check for branch protection: `test`** (workflow `CI`). A separate
`sandbox-smoke` job builds the image and runs the Docker smoke; it is manual-only
(`workflow_dispatch`) and intentionally not part of the required gate.
