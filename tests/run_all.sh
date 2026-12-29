#!/bin/bash
# Run every Ralph test suite, including the native `ralph --test`.
# Each suite sources lib/*.sh directly and uses its own mktemp sandboxes, so this
# is hermetic and safe to run anywhere. Exit 0 iff every suite passes.
#
# Usage: ./tests/run_all.sh
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fail=0

run() {
    local name="$1" script="$2" out tmpd rc summary
    tmpd=$(mktemp -d)
    # Run in a throwaway cwd so no suite can write into the repo.
    out=$(cd "$tmpd" && bash "$script" 2>&1); rc=$?
    rm -rf "$tmpd"
    summary=$(printf '%s\n' "$out" | grep -oE 'TOTAL: [0-9]+ passed.*|Test Summary: [0-9]+ passed.*' | head -1)
    # Pass only if the suite EXITED 0 *and* reported zero failures: a crash before the
    # summary line fails the rc check; a non-zero failure count fails the grep.
    if [[ $rc -eq 0 ]] && printf '%s\n' "$out" | grep -qE 'TOTAL: [0-9]+ passed, 0 failed|Test Summary: [0-9]+ passed, 0 failed'; then
        printf '  PASS  %-9s %s\n' "$name" "$summary"
    else
        printf '  FAIL  %-9s (exit %s) %s\n' "$name" "$rc" "$summary"
        # A passing assertion may mention "failure". Prefer actual errors.
        printf '%s\n' "$out" | grep -iE '^[[:space:]]*(FAIL|ERROR)|syntax error|unbound variable' | head -8 ||
            printf '%s\n' "$out" | tail -8
        fail=1
    fi
}

echo "Ralph test suites:"
run tasks    "$DIR/test_tasks.sh"
run harness  "$DIR/test_harness.sh"
run efficiency "$DIR/test_efficiency.sh"
run harness-loop "$DIR/test_harness_engine.sh"
run now      "$DIR/test_now_tier.sh"
run next     "$DIR/test_next_tier.sh"
run session  "$DIR/test_session_resume.sh"
run manifest "$DIR/test_run_manifest.sh"
run processes "$DIR/test_processes.sh"
run cleanup  "$DIR/test_cleanup_stats.sh"
run resource "$DIR/test_resource_report.sh"
run lists    "$DIR/test_lists.sh"
run agent     "$DIR/test_agent.sh"
run durability "$DIR/test_agent_durability.sh"
run limits    "$DIR/test_agent_limits.sh"
run facts     "$DIR/test_agent_facts.sh"
run sources   "$DIR/test_agent_sources.sh"
run replay    "$DIR/test_agent_replay.sh"
run retention "$DIR/test_agent_perf.sh"
run transport "$DIR/test_agent_transport.sh"
run worker    "$DIR/test_agent_worker.sh"
run signals  "$DIR/test_signals.sh"
run skills   "$DIR/test_skills.sh"
run swarm    "$DIR/test_swarm.sh"
run lint     "$DIR/test_lint.sh"
run mine     "$DIR/test_mine.sh"
run quality  "$DIR/test_quality_gate.sh"
run ai-tools "$DIR/test_ai_tools.sh"
run jules    "$DIR/test_jules_provider.sh"
run jules_argv "$DIR/test_jules_auth_argv.sh"
run models   "$DIR/test_models.sh"
run fallback "$DIR/test_fallback.sh"
run triage   "$DIR/test_triage.sh"
run cti      "$DIR/test_cti.sh"
run cti-assets "$DIR/test_cti_assets.sh"
run cti-feeds  "$DIR/test_cti_feeds.sh"
run cti-publish "$DIR/test_cti_publish.sh"
run cti-actions "$DIR/test_cti_actions.sh"
run cti-detect "$DIR/test_cti_detect.sh"
run cti-review "$DIR/test_cti_review.sh"
run github   "$DIR/test_github_helpers.sh"
run synapse  "$DIR/test_synapse.sh"
run synapse_argv "$DIR/test_synapse_auth_argv.sh"
run org      "$DIR/test_org_scripts.sh"
run memory   "$DIR/test_memory.sh"
run synapse_memory "$DIR/test_synapse_memory.sh"
run guards   "$DIR/test_loop_guards.sh"
run runtime "$DIR/test_runtime_verification.sh"
run agents   "$DIR/test_agents.sh"
run ollama-agent "$DIR/test_ollama_agent.sh"
run native   "$DIR/run_internal_tests.sh"

echo
if [[ $fail -eq 0 ]]; then
    echo "All suites passed."
else
    echo "Some suites FAILED."
fi
exit $fail
