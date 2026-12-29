#!/bin/bash
# Do not call load_config here. Even a read-only scan must never source .ralphrc.
handle_cti_command() {
    umask 077
    # Isolated import path and no pycache writes into the installed control surface.
    exec python3 -IB "$SCRIPT_DIR/lib/cti.py" "$@"
}
# Private bridge used by cti.py under a locked operator directory. The only
# inputs are structured, verified summaries from this invocation, never a file.
_cti_memory() {
    local lib="$1" learn="$2" sync="$3" id theme summary severity signal doc
    source "$lib/utils.sh"
    source "$lib/signals.sh"
    source "$lib/skills.sh"
    source "$lib/synapse.sh"
    source "$lib/memory.sh"
    export SIGNAL_DIR=.ralph/artifacts/signals SKILL_DIR=.ralph/artifacts/skills
    export SYNAPSE_TIMEOUT=3 SYNAPSE_RETRIES=0
    # Disable curlrc and cap server responses. Keep the Synapse token on an FD.
    curl() { command curl -q --max-filesize 131072 "$@"; }
    while IFS=$'\t' read -r id theme severity summary doc; do
        [[ "$id" =~ ^[a-f0-9]{24}$ && -n "$theme" && -n "$doc" ]] || return 1
        if [[ "$learn" == 1 ]]; then
            # Numeric CVE components disappear in normal signal normalization.
            # Prefix the stable repository-specific hash with a non-hex letter.
            signal=$(record_signal cti "$theme" "refz$id $summary" \
                "Review advisory and dependency evidence. Verify changes before resolution." \
                "cti,verified" "$severity" cti) || return 1
            [[ -n "$signal" && -f "$SIGNAL_DIR/$signal.json" ]] || return 1
        fi
        if [[ "$sync" == 1 && -n "${SYNAPSE_TENANT:-}" ]]; then
            _memory_ingest_one "$doc" "$theme" >/dev/null 2>&1 || true
        fi
    done
    return 0
}
