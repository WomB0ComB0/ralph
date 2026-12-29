#!/bin/bash
# Offline counterfactual tests. Never read a user's live history.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
python3 -IB - "$root/lib" <<'PY'
import json
import sys

sys.path.insert(0, sys.argv[1])
from agent_replay import evaluate

passed = 0

def check(condition, message):
    global passed
    if not condition:
        raise AssertionError("FAIL " + message)
    passed += 1

def invalid(*args):
    try:
        evaluate(*args)
    except ValueError:
        return True
    return False

empty = evaluate([], 0)
check(empty["observed"] == 0 and empty["recommended_seconds"] is None, "empty evidence")
check(evaluate([], 2592000)["candidate"] is None, "maximum already reached")

# Cooldown starts with the last reminder kept, not the last event seen.
series = [(0, "useful"), (5, "noise"), (9, "noise"), (10, None)]
result = evaluate(series, 0, 10)
check(result["feedback"] == {"useful": 1, "noise": 2, "unknown": 1}, "all labels accounted")
check(result["baseline"]["kept"] == 4 and result["candidate"]["kept"] == 2, "strict boundary")
check(result["candidate"]["suppressed"] == {"useful": 0, "noise": 2, "unknown": 0},
      "suppressed breakdown")
check(result["recommended_seconds"] == 10, "explicit safe improvement")
check(evaluate(series, 0, 11)["recommended_seconds"] is None, "protect unknown")
check(evaluate(series + [(11, "useful")], 0, 10)["recommended_seconds"] is None, "protect useful")
check(evaluate(series, 0, 8)["recommended_seconds"] is None, "one reduction is insufficient")
check(evaluate(series, 6, 10)["recommended_seconds"] is None, "exclude already suppressed noise")
check(evaluate([(0, "useful"), (1, "noise"), (1, "noise")], 0, 2)["recommended_seconds"] is None,
      "do not count the same timestamp twice")
# At 5s, t=7 fires and t=10 is suppressed. At 10s, t=10 comes back.
shifted = [(0, "useful"), (7, "noise"), (10, "noise"), (17, "noise"), (24, "noise"), (31, "noise")]
check(evaluate(shifted, 5, 10)["recommended_seconds"] is None, "reject shifted reintroductions")

# Six months of daily useful reports, each followed by one noisy duplicate.
history = [(day * 86400 + delay, label) for day in range(180)
           for delay, label in [(0, "useful"), (40, "noise")]]
best = evaluate(history, 0)
check(best["recommended_seconds"] == 60, "prefer shortest safe ladder step on tie")
check(best["candidate"]["kept"] == 180 and best["observed"] == 360, "longitudinal replay")
check(best == json.loads(json.dumps(evaluate(history, 0))), "repeatable JSON report")
check(evaluate(history, 60)["recommended_seconds"] is None, "same history cannot ratchet upward")

for bad in [-1, 2592001, True, 0.5, "60"]:
    check(invalid(series, bad) and invalid(series, 0, bad), "invalid cooldown")
check(invalid(series, 10, 10) and invalid(series, 10, 9), "no shorter or identical replay")
for bad in [[(1, None), (0, "noise")], [(0, "good")], [(True, None)], [(-1, "noise")],
            [(1,)], [(0, "noise")] * 5001]:
    check(invalid(bad, 0), "reject malformed or excessive evidence")

print(f"TOTAL: {passed} passed, 0 failed")
PY
