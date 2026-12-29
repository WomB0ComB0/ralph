#!/bin/bash
# Ralph Benchmark Helper
# Usage: ./benchmark.sh [MAX_ITERATIONS]

set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )"
MAX_ITER="${1:-5}"

# Keep the caller's run ledger untouched. Ralph still executes a real
# provider, so run this only in a disposable trusted checkout.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export METRICS_FILE="$tmp/metrics.json"
REPORT_FILE="$SCRIPT_DIR/benchmark_report.md"

echo "=== Starting Ralph Benchmark ==="
echo "Scenario: $MAX_ITER iteration(s) on current project"

cd "$SCRIPT_DIR"
if [[ ! -f AGENTS.md ]]; then
    echo "Run in a benchmark checkout with AGENTS.md." >&2
    exit 1
fi

echo "Running Ralph..."
# Measure the whole process, including preparation, verification and teardown.
python3 -ISB - "$MAX_ITER" "$tmp/elapsed" <<'PY'
import subprocess
import sys
import time

start = time.monotonic()
rc = subprocess.call(["./ralph.sh", "--max-iterations", sys.argv[1], "--no-archive"])
elapsed = time.monotonic() - start
with open(sys.argv[2], "w") as out:
    print(elapsed, file=out)
sys.exit(rc)
PY
read -r wall < "$tmp/elapsed"

echo -e "\n=== Benchmarking Complete ==="
echo "Analyzing results..."

if [[ -f "$METRICS_FILE" ]]; then
    # Fold in process-cleanup latency from the runs this benchmark just produced.
    CLEANUP_STATS="$tmp/cleanup-stats.json"
    if "$SCRIPT_DIR/ralph.sh" cleanup-stats > "$CLEANUP_STATS" 2>/dev/null; then
        python3 "$SCRIPT_DIR/benchmark_analyzer.py" --input "$METRICS_FILE" --wall-seconds "$wall" \
            --cleanup-stats "$CLEANUP_STATS" --output "$REPORT_FILE"
    else
        python3 "$SCRIPT_DIR/benchmark_analyzer.py" --input "$METRICS_FILE" --wall-seconds "$wall" --output "$REPORT_FILE"
    fi
    echo "Benchmark report generated at: $REPORT_FILE"
else
    echo "Error: No metrics file found at $METRICS_FILE"
    exit 1
fi
