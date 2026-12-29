#!/bin/bash
# Ralph Wiggum - Long-running AI agent loop
# Usage: ./ralph.sh [--tool opencode|claude|amp|agy|codex] [--max-iterations N] [--model MODEL] [--no-archive]

set -euo pipefail

# Source the library modules
SOURCE="${BASH_SOURCE[0]}"
while [ -h "$SOURCE" ]; do
  DIR="$( cd -P "$( dirname "$SOURCE" )" >/dev/null 2>&1 && pwd )"
  SOURCE="$(readlink "$SOURCE")"
  [[ $SOURCE != /* ]] && SOURCE="$DIR/$SOURCE"
done
SCRIPT_DIR="$( cd -P "$( dirname "$SOURCE" )" >/dev/null 2>&1 && pwd )"

# Queued coding tasks are independent of project shell configuration.
if [[ "${1:-}" == tasks ]]; then
    shift
    exec python3 -ISB "$SCRIPT_DIR/lib/tasks.py" "$@"
fi

# Operator-owned experiment state must be accessed before project configuration.
if [[ "${1:-}" == harness ]]; then
    shift
    exec python3 -ISB "$SCRIPT_DIR/lib/harness.py" "$@"
fi

# A passive inventory never executes project configuration or starts the agent loop.
if [[ "${1:-}" == "cti" ]]; then
    shift
    # shellcheck source=lib/cti.sh
    source "$SCRIPT_DIR/lib/cti.sh"
    handle_cti_command "$@"
    exit $?
fi

# Consolidated Libraries
# Keep operator grants separate from project shell configuration.
if [[ "${1:-}" == agent ]]; then
    if [[ -x "$SCRIPT_DIR/lib/ralph-fast" ]]; then
        exec "$SCRIPT_DIR/lib/ralph-fast" "$@"
    fi
    shift
    exec python3 -ISB "$SCRIPT_DIR/lib/agent.py" "$@"
fi

# shellcheck source=lib/utils.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/utils.sh"
# shellcheck source=lib/processes.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/processes.sh"
# shellcheck source=lib/run_manifest.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/run_manifest.sh"
# shellcheck source=lib/engine.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/engine.sh"
source "$SCRIPT_DIR/lib/harness.sh"
# shellcheck source=lib/tools.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/tools.sh"
# shellcheck source=lib/signals.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/signals.sh"
# shellcheck source=lib/skills.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/skills.sh"
# shellcheck source=lib/lint.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/lint.sh"
# shellcheck source=lib/triage.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/triage.sh"
# shellcheck source=lib/mine.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/mine.sh"
# shellcheck source=lib/jules.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/jules.sh"
# shellcheck source=lib/synapse.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/synapse.sh"
# shellcheck source=lib/memory.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/memory.sh"
# shellcheck source=lib/resources.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/resources.sh"

# NOTE: dependency checking is deferred to main() — it runs only on the iterating path
# (after --tool/config are parsed) so `--help`, `--version`, `--test`, and the read-only
# signal/skill/lint/swarm/copilot subcommands work on hosts without the full toolchain,
# and the AI-tool check sees the actual selected tool rather than always defaulting to opencode.

# Self-benchmarking suggestion: Consider caching sourced library paths or utilizing a module registry to speed up initialization when scaling up sub-libraries.

# Run main function
main "$@"
