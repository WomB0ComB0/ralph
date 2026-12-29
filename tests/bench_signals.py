"""Offline comparison of Ralph's retained shell fallback and batched memory path.

Both arms read the same resolved records. Fixture construction is excluded.
No project configuration, credentials, model or network access is required.
"""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
DRIVER = r"""
set -euo pipefail
source "$1/lib/utils.sh"
source "$1/lib/signals.sh"
source "$1/lib/skills.sh"
families=(validation_failure runtime_failure lazy_streak loop_detected)
if [[ "$2" == shell ]]; then
    _signal_batch_available() { return 1; }
    recall_signals
    recall_log
    recall_skills
    for family in "${families[@]}"; do
        _signal_auto_resolve_family "$family"
    done
else
    _signal_batch_available
    recall_knowledge
    _signal_auto_resolve_family "${families[@]}"
fi
"""


def measure(directory, count, runs):
    records = directory / "signals"
    records.mkdir()
    for i in range(count):
        doc = dict(theme_key=f"case-{i}", status="resolved", type="validation_failure")
        (records / f"case-{i}.json").write_text(json.dumps(doc))
    env = dict(HOME=str(directory), PATH=os.environ["PATH"], SIGNAL_DIR=str(records), LC_ALL="C")
    samples = {"shell": [], "batch": []}
    for i in range(runs):
        for mode in (list(samples) if i % 2 == 0 else reversed(samples)):
            start = time.monotonic_ns()
            output = subprocess.check_output(["bash", "-c", DRIVER, "benchmark", str(ROOT), mode],
                                             env=env, cwd=directory, timeout=180)
            samples[mode].append((time.monotonic_ns()-start)/1e6)
            if output.strip():
                raise ValueError("unexpected output for resolved-only fixture")
    for mode, values in samples.items():
        values.sort()
        for pct in (50, 95):
            yield f"{mode}_p{pct}_ms", round(values[math.ceil(len(values)*pct/100)-1], 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signals", type=int, default=100)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.signals <= 1000 or not 1 <= args.runs <= 100:
        parser.error("use 1 to 1000 signals and 1 to 100 runs")
    with tempfile.TemporaryDirectory() as folder:
        stats = dict(measure(Path(folder), args.signals, args.runs))
    print(json.dumps(dict(signals=args.signals, runs=args.runs, **stats)))


if __name__ == "__main__":
    main()
