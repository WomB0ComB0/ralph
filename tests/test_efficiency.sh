#!/usr/bin/env bash
# Deterministic work counts. No timing threshold or network.
set -euo pipefail
R=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" PROJECT_DIR="$tmp/tree" SCRIPT_DIR="$R"
mkdir "$HOME" "$PROJECT_DIR"
cd "$PROJECT_DIR"
source "$R/lib/utils.sh"
source "$R/lib/tools.sh"
source "$R/lib/engine.sh"
source "$R/lib/run_manifest.sh"
pass=0
check() {
    if "$@"; then ((pass+=1)); else echo "FAIL: $*" >&2; exit 1; fi
}

# A redirected progress display must do no external work, even with Beads installed.
(
    bd() { touch "$tmp/queried"; }
    date() { touch "$tmp/date"; echo 1; }
    start_progress_timer
    render_status_bar 1 1 0 > "$tmp/frame"
    _RALPH_RUN_ACTIVE=1 _RALPH_RUN_FINALIZED=0 _RALPH_RUN_PHASE=provider_execution
    _RALPH_LAST_HEARTBEAT_SECONDS=$SECONDS
    run_manifest_file() { touch "$tmp/probed"; echo "$tmp/frame"; }
    run_manifest_heartbeat provider_execution 1 0
)
check test ! -s "$tmp/frame"
for marker in queried date probed; do check test ! -e "$tmp/$marker"; done

# Whole-second high-water marks miss both of these changes.
git init -q
printf before > 'a file'
printf newest > b
touch -t 202201010000.00 'a file'
touch -t 202201020000.00 b
git add .
first=$(compute_project_hash)
printf edited > 'a file'
touch -t 202201010000.00 'a file'
second=$(compute_project_hash)
check test -n "$first"
check test -n "$second"
check test "$first" != "$second"
fp=$(_project_progress_fingerprint)
rm 'a file'
check test "$fp" != "$(_project_progress_fingerprint)"
check test "$second" != "$(compute_project_hash)"
mkdir -p .ralph node_modules
fp=$(_project_progress_fingerprint)
baseline=$(compute_project_hash)
echo data > .ralph/runtime
check test "$baseline" = "$(compute_project_hash)"
ln -s "$tmp/external" link
echo 'outside' > "$tmp/external"
first=$(compute_project_hash)
echo different > "$tmp/external"
check test "$first" = "$(compute_project_hash)"
ln -sfn other link
check test "$first" != "$(compute_project_hash)"
rm link
echo data > node_modules/dep
check test "$fp" = "$(_project_progress_fingerprint)"
check test ! -e "$HOME/.cache/ralph/project_hash_cache"

# Count admitted prompts and test the deadline without a real provider.
build_model_chain() { echo test; }
ralph_local_model_attempt() { return 1; }
log_warning() { :; }
AI_RETRY_ATTEMPTS=3 AI_RETRY_BASE_DELAY=0
calls=0
run_ai_tool() {
    calls=$((calls+1))
    echo overloaded > "$5"
    [[ $calls == 3 ]]
}
try_provider() { run_ai_with_fallback test engineer prompt "$tmp/log" "$tmp/out"; }
: > "$tmp/log"
_RALPH_ATTEMPT_TOKENS=10 RUN_TOKENS_TOTAL=0 RALPH_MAX_RUN_TOKENS=30
try_provider
check test "$calls" = 3
check test "$RUN_TOKENS_TOTAL" = 30
calls=0 RUN_TOKENS_TOTAL=0 RALPH_MAX_RUN_TOKENS=25
rc=0
try_provider || rc=$?
check test "$rc" != 0
check test "$calls" = 2
check test "$RUN_TOKENS_TOTAL" = 20
check test -n "$_RALPH_BUDGET_REASON"
calls=0 RUN_TOKENS_TOTAL=0 RALPH_MAX_RUN_TOKENS=0
_RALPH_RUN_DEADLINE=$((SECONDS+30))
AI_RETRY_BASE_DELAY=60
sleep() { touch "$tmp/unwanted-wait"; }
try_provider && exit 1
check test "$calls" = 1
check test ! -e "$tmp/unwanted-wait"
_RALPH_RUN_DEADLINE=0
run_ai_tool() { calls=$((calls+1)); echo 'invalid API key' > "$5"; return 1; }
calls=0
try_provider && exit 1
check test "$calls" = 1
check test ! -e "$tmp/unwanted-wait"
unset -f sleep

# Status checks must never infer an empty backlog from a failed read.
mkdir -p .ralph/beads
BD_BIN=true
_bd() { if [[ $3 == closed ]]; then echo 1; else return 1; fi; }
if backlog_drained; then echo "FAIL: unreadable task count accepted"; exit 1; fi
((pass+=1))

# The event window bounds both count and per-event data, regardless of history.
_get_bus() { echo "$tmp/events.db"; }
emit_event started ok
sqlite3 "$tmp/events.db" "WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<150)
  INSERT INTO events(sender,type,payload) SELECT 'worker','started',printf('%02000d',i) FROM n;"
consume_events > "$tmp/window"
check test "$(grep -c 'worker' "$tmp/window")" = 64
check test "$(wc -c < "$tmp/window")" -lt 70000
check test "$(sqlite3 "$tmp/events.db" "SELECT count(*) FROM sqlite_master WHERE name='events_recent'")" = 1
# Include a small matched timing sample for human inspection only.
bench=$(python3 -ISB "$R/tests/bench_signals.py" --runs 1 --signals 40)
check jq -e '.shell_p50_ms > 0 and .batch_p50_ms > 0' <<<"$bench"
echo "TOTAL: $pass passed, 0 failed | $bench"
