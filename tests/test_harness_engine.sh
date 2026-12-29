#!/usr/bin/env bash
# Exercise the real iteration prompt, completion gates and provider failure path.
set -euo pipefail
SCRIPT_DIR=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
export HOME="$work/home" XDG_STATE_HOME="$work/state" PROJECT_DIR="$work"
mkdir -p "$HOME" artifacts run
export STATE_DIR="$work" ARTIFACT_DIR="$work/artifacts" MEMORY_DIR="$work/memory"
source "$SCRIPT_DIR/lib/utils.sh"
source "$SCRIPT_DIR/lib/engine.sh"
source "$SCRIPT_DIR/lib/harness.sh"
TOOL=codex SELECTED_MODEL=test MAX_ITERATIONS=3 RUN_DIR=$work/run RUN_ID=unit
METRICS_FILE=$work/metrics.json LOG_FILE=$work/log
DIAGRAM_FILE=$work/diagram PRD_FILE=$work/prd QUALITY_FILE=$work/rubric PLAN_FILE=$work/plan
printf 'PROJECT-TEXT\n' > AGENTS.md
touch log
for fn in print_header log_success log_debug log_error log_warning get_role_instructions \
          get_resource_usage read_context_files recall_signals recall_log recall_lessons \
          consume_events synapse_grounding_context ensure_quality_file build_gitdiff_exclude_args \
          save_recovery_state save_checkpoint sync_plan_file commit_task_state record_signal \
          _signal_auto_resolve_family _run_manifest_heartbeat_safe emit_event store_lesson \
          extract_and_store_memories log_append load_plan_context; do
    eval "$fn() { :; }"
done
create_temp_file() { mktemp "$work/out.XXXXXX"; }
compute_project_hash() { echo stable; }
resolve_agents_file() { echo AGENTS.md; }
load_quality_context() { echo QUALITY-TEXT; }
estimate_tokens() { echo 42; }
validate_artifacts() { :; }
verify_runtime() { echo 'Runtime blocked'; }
run_ai_with_fallback() {
    printf '%s\n' "$3" > captured
    [[ "$answer" == success ]] || return 1
    echo '<promise>COMPLETE</promise>' > "$5"
}
pass=0
check() {
    if "$@"; then ((pass+=1)); else echo "FAIL: $*" >&2; exit 1; fi
}
parse_arguments --harness adaptive
LAST_VERIFY_OK=false
answer=success
rc=0
execute_iteration 1 || rc=$?
check test "$rc" = 1
check grep -q '<harness_guidance>' captured
check test "$(grep -A1 '^<quality_rubric>$' captured | tail -1)" = QUALITY-TEXT
check test "$(grep -A1 '^<project_instructions>$' captured | tail -1)" = PROJECT-TEXT
check test "$(grep -cF PROJECT-TEXT captured)" = 1
check test "$LAST_VERIFY_OK" = false
check grep -q 'completion is BLOCKED' <<< "$NEXT_INSTRUCTION"
check jq -e '.harness.trigger=="ordinary" and (.harness.components|length)>0 and .tokens==42 and .verify_ok==false' "$METRICS_FILE"
check jq -e '.harness.mode=="adaptive" and .outcome=="verification_failed"' run/steps/iter-1/provider-summary.json
answer=failure
rc=0
execute_iteration 2 || rc=$?
check test "$rc" = 2
check jq -e '.outcome=="provider_failure" and .harness.trigger=="verify_fail" and .harness.components[0].id=="repair"' run/steps/iter-2/provider-summary.json
check grep -q 'previously failing check' captured
parse_arguments --harness=fast
rc=0
execute_iteration 3 || rc=$?
check test "$rc" = 2
check jq -e '.outcome=="provider_failure" and .harness.mode=="fast" and .harness.components==[]' run/steps/iter-3/provider-summary.json
if grep -q 'harness_guidance' captured; then echo 'FAIL: fast prompt changed'; exit 1; fi
trace=$(METRICS_FILE="$METRICS_FILE" "$SCRIPT_DIR/ralph.sh" harness trace)
check jq -e '.groups["narrow@1"].verification_failures==1 and .groups["narrow@1"].estimated_input_tokens==42' <<< "$trace"
parse_arguments --harness adaptive
user_provided_context=""
RALPH_ROLE=planner
_harness_attach
check jq -e '.trigger=="planner"' <<< "$_harness_trace"
RALPH_ROLE=engineer
_RALPH_HARNESS_VERIFY=true
LAZY_STREAK=3
_harness_attach
check jq -e '.trigger=="stall"' <<< "$_harness_trace"
LAZY_STREAK=0
_RALPH_LAST_INPUT_TOKENS=18000
_harness_attach
check jq -e '.trigger=="token_blowup"' <<< "$_harness_trace"
_RALPH_LAST_INPUT_TOKENS=42
mkdir tests
_harness_attach
check jq -e '.trigger=="tested_project"' <<< "$_harness_trace"
if (parse_arguments --harness unsafe); then echo 'FAIL: unknown mode accepted'; exit 1; fi
echo "TOTAL: $pass passed, 0 failed"
