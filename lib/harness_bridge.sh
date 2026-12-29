#!/bin/bash
# Internal adapter. Invoked with a private per-experiment cwd and clean env.
set -eo pipefail
root=$(cd -P "$(dirname "$0")" && pwd)
source "$root/utils.sh"
source "$root/signals.sh"
source "$root/skills.sh"
SKILL_DIR=$PWD/skills
SIGNAL_DIR=$PWD/signals
VERBOSE=false
RUN_ID=harness
theme=$2
[[ "$theme" =~ ^harness-[a-f0-9]{64}$ ]] || exit 2
case "$1" in
    stage)
        [[ ! -e "$SKILL_DIR/$theme.json" && ! -L "$SKILL_DIR/$theme.json" ]] || exit 2
        record_skill "$theme" "$3" "$4" harness >/dev/null
        ;;
    approve)
        # This dedicated skill directory is never recalled by the normal loop.
        # No force switch or project config can bypass its verification.
        verify_skills
        _skill_verify_gate "$theme" >/dev/null
        jq -e '.status=="candidate" and .verified==true' "$SKILL_DIR/$theme.json" >/dev/null
        approve_skill "$theme"
        ;;
    reject)
        reject_skill "$theme"
        ;;
    sync)
        source "$root/synapse.sh"
        source "$root/memory.sh"
        curl() { command curl -q --max-filesize 131072 "$@"; }
        _memory_ingest_one "$3" "$theme"
        ;;
    *) exit 2 ;;
esac
