#!/bin/bash
# Optional procedure selection. No callback, model or script can be supplied by a project.
_harness_attach() {
    [[ "${RALPH_HARNESS_MODE:-fast}" == adaptive ]] || return 0
    local trigger=ordinary bundle text
    # Role constraints take precedence over a generic recovery procedure.
    if [[ "${RALPH_ROLE:-}" == planner || "${RALPH_ROLE:-}" == tester ]]; then
        trigger=$RALPH_ROLE
    elif [[ "${_RALPH_HARNESS_VERIFY:-unknown}" == false ]]; then
        trigger=verify_fail
    elif [[ "${LAZY_STREAK:-0}" =~ ^[0-9]+$ ]] && (( ${LAZY_STREAK:-0} >= 3 )); then
        trigger=stall
    elif [[ "${LAZY_STREAK:-0}" =~ ^[1-9][0-9]*$ ]]; then
        trigger=no_progress
    elif [[ "${_RALPH_LAST_INPUT_TOKENS:-0}" =~ ^[0-9]+$ ]] && (( ${_RALPH_LAST_INPUT_TOKENS:-0} >= 16000 )); then
        trigger=token_blowup
    elif [[ -d "${PROJECT_DIR:-.}/tests" || -d "${PROJECT_DIR:-.}/test" ]]; then
        trigger=tested_project
    fi
    bundle=$(cd -P -- "${PROJECT_DIR:-.}" &&
        python3 -ISB "$SCRIPT_DIR/lib/harness.py" plan --trigger "$trigger" --shell 2>/dev/null) || return 0
    [[ "$bundle" == *$'\n'* ]] || return 0
    text="${bundle#*$'\n'}"
    [[ -n "$text" && ${#text} -le 600 ]] || return 0
    # execute_iteration owns these locals. The trace never includes the prompt text.
    _harness_trace="${bundle%%$'\n'*}"
    printf -v user_provided_context '%s\n<harness_guidance>\n%s\n</harness_guidance>\n' "$user_provided_context" "$text"
}
