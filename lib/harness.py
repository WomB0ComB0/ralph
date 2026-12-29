"""Compose bounded, versioned guidance. No executable components or project configuration."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

# IDs are stable in the run ledger. Bump a version when its meaning changes.
# Even an accidental unversioned change invalidates stored experiment digests.
CATALOG = {
    "plan-dependencies": (1, "Identify prerequisites and observable acceptance criteria for each independent task. Stay within the planner role."),
    "test-edges": (1, "Cover the changed behavior and a boundary case. Report reproducible evidence without changing feature code."),
    "test-first": (1, "Identify an existing test entry point. Capture the failing behavior before implementing the smallest change."),
    "narrow": (1, "Work on one independently verifiable change. Keep unrelated files untouched."),
    "repair": (1, "Prioritize the previously failing check and preserve the original acceptance criteria."),
    "unstick": (1, "Compare the current state with the requested artifact. Identify one missing observable change."),
    "compact": (1, "Read the smallest relevant section first. Preserve paths and line references for follow-up."),
    "evidence": (1, "Identify a falsifiable assumption. Check it against the available evidence before acting."),
    "reproduce": (1, "Reproduce the failure on the smallest input, isolate its cause, then rerun the original check."),
    "alternative": (1, "Identify the last ineffective approach and try a materially different, reversible step."),
    "artifact": (1, "Locate the missing deliverable and produce one testable part before expanding the scope."),
    "index": (1, "Build a short index of relevant symbols. Reopen only the definitions needed for this change."),
}
# (Always available, specialist challenger). The general challenger is shared.
ROUTES = {
    "ordinary": ("narrow", None),
    "planner": ("plan-dependencies", None),
    "tester": ("test-edges", None),
    "tested_project": ("test-first", None),
    "verify_fail": ("repair", "reproduce"),
    "stall": ("unstick", "alternative"),
    "no_progress": ("narrow", "artifact"),
    "token_blowup": ("compact", "index"),
}
TRIGGERS = tuple(k for k, (_, challenger) in ROUTES.items() if challenger)
LIMIT = 600


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def choices(trigger):
    return ("evidence", ROUTES[trigger][1])


def compose(trigger, extra=None, receipt=None, mode="adaptive"):
    need(trigger in ROUTES and mode in ("adaptive", "fast"), "unknown route")
    names = []
    if mode == "adaptive":
        names.append(ROUTES[trigger][0])
        if extra:
            need(trigger in TRIGGERS and extra in choices(trigger), "invalid combination")
            names.append(extra)
    guidance = "\n".join(CATALOG[name][1] for name in names)
    need(len(guidance) <= LIMIT, "guidance exceeds budget")
    return {"trace": {"mode": mode, "trigger": trigger, "receipt": receipt,
                      "components": [{"id": n, "version": CATALOG[n][0]} for n in names],
                      "chars": len(guidance)}, "guidance": guidance}


def plan(trigger, mode):
    if mode == "adaptive" and trigger in TRIGGERS:
        import harness_store
        current = harness_store.active(trigger)
        if current:
            return compose(trigger, current["winner"], current["receipt"])
    return compose(trigger, mode=mode)


def metrics():
    # Only consume bounded typed observations. No prompt, model or log text
    # enters guidance. Same outcome categories as the failure miner.
    path = Path(os.environ.get("METRICS_FILE") or ".ralph/state/metrics.json")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        need(stat.S_ISREG(st.st_mode), "invalid metrics file")
        start = max(0, st.st_size - 2**20)
        f.seek(start)
        lines = f.read(2**20).splitlines()
    rows = {}
    for line in lines[1 if start else 0:][-2000:]:
        if len(line) > 8192:
            continue
        try:
            r = json.loads(line)
            if (type(r) is not dict or type(r.get("run_id")) is not str
                    or not 0 < len(r["run_id"]) <= 128
                    or any(type(r.get(k)) is not int or not 0 <= r[k] <= 10**9
                           for k in ("iteration", "tokens", "lazy_streak"))
                    or type(r.get("changed")) is not bool or type(r.get("verify_ok")) is not bool
                    or type(r.get("latency")) not in (float, int) or not 0 <= r["latency"] <= 86400):
                continue
            rows[(r["run_id"], r["iteration"])] = r
        except (ValueError, UnicodeError, RecursionError):
            continue
    return list(rows.values())


def proposals(rows):
    groups = {t: set() for t in TRIGGERS}
    for r in rows:
        if not r["verify_ok"]:
            trigger = "verify_fail"
        elif r["lazy_streak"] >= 3:
            trigger = "stall"
        elif not r["changed"]:
            trigger = "no_progress"
        elif r["tokens"] >= 16000:
            trigger = "token_blowup"
        else:
            continue
        groups[trigger].add(r["run_id"])
    return [{"trigger": t, "runs": len(g), "challengers": choices(t)}
            for t, g in sorted(groups.items(), key=lambda item: -len(item[1])) if len(g) >= 2]


def summary(rows):
    groups = {}
    for r in rows:
        trace = r.get("harness")
        parts = trace.get("components") if isinstance(trace, dict) else None
        names = set()
        if isinstance(parts, list) and len(parts) <= 2:
            for part in parts:
                if not isinstance(part, dict):
                    continue
                name = part.get("id")
                if type(name) is str and name in CATALOG and part.get("version") == CATALOG[name][0]:
                    names.add(name + "@"+str(CATALOG[name][0]))
        key = "+".join(sorted(names)) or ("fast" if isinstance(trace, dict)
                                          and trace.get("mode") == "fast" else "unattributed")
        buckets = groups.setdefault(key, {"iterations": 0, "verification_failures": 0,
                                          "estimated_input_tokens": 0, "provider_seconds": 0})
        buckets["iterations"] += 1
        buckets["verification_failures"] += int(not r["verify_ok"])
        buckets["estimated_input_tokens"] += r["tokens"]
        buckets["provider_seconds"] = round(buckets["provider_seconds"] + r["latency"], 4)
    return {"rows": len(rows), "groups": groups}


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **dict(kwargs, allow_abbrev=False))

    def error(self, message):
        self.exit(2, "harness: invalid arguments. See ralph harness --help.\n")


def main():
    os.umask(0o077)
    p = Parser(prog="ralph harness", description="Inspect guidance and run explicit offline comparisons.")
    actions = p.add_subparsers(dest="action", required=True)
    for name in ("list", "trace", "propose", "status"):
        actions.add_parser(name)
    q = actions.add_parser("plan", help="preview context for an iteration")
    q.add_argument("--trigger", choices=ROUTES, default="ordinary")
    q.add_argument("--mode", choices=("fast", "adaptive"), default="adaptive")
    q.add_argument("--shell", action="store_true", help=argparse.SUPPRESS)
    q = actions.add_parser("evaluate", help="compare against the current policy in offline containers")
    q.add_argument("trigger", choices=TRIGGERS)
    q.add_argument("--suite", required=True, type=Path)
    q.add_argument("--image", required=True, help="local sha256 image ID")
    q.add_argument("--memory-mib", type=int, default=1024, choices=(512, 1024, 2048, 4096, 8192, 16384),
                   help="container memory limit (default 1024)")
    q.add_argument("--stage", action="store_true", help="put an eligible winner on probation")
    for action in ("promote", "rollback"):
        q = actions.add_parser(action)
        q.add_argument("receipt")
        q.add_argument("--apply", required=True, action="store_true")
        q.add_argument("--sync", action="store_true", help="best effort tenant summary to Synapse")
    args = p.parse_args()
    if args.action == "list":
        return [dict(id=k, version=v, permission="guidance", text=s,
                     triggers=[t for t, (b, c) in ROUTES.items()
                               if k in (b, c) or (k == "evidence" and c)])
                for k, (v, s) in CATALOG.items()]
    if args.action == "plan":
        value = plan(args.trigger, args.mode)
        if args.shell:
            print(encode(value["trace"]))
            print(value["guidance"])
            return None
        return value
    if args.action == "trace":
        return summary(metrics())
    if args.action == "propose":
        return proposals(metrics())
    import harness_store
    if args.action == "status":
        return harness_store.status()
    if args.action == "evaluate":
        import harness_lab
        import signal

        def stop(*_):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGHUP, stop)
        matches = [r for r in proposals(metrics()) if r["trigger"] == args.trigger]
        need(matches, "requires a recurring failure in two distinct runs")
        report = harness_lab.evaluate(args.trigger, args.suite, args.image,
                                      matches[0]["runs"], args.memory_mib)
        if args.stage and report["eligible"]:
            report["receipt"] = harness_store.stage(report)
        return report
    return harness_store.change(args.receipt, args.action, args.sync)


if __name__ == "__main__":
    try:
        result = main()
        if result is not None:
            print(encode(result))
    except KeyboardInterrupt:
        print("harness: interrupted", file=sys.stderr)
        sys.exit(130)
    except (OSError, UnicodeError, RecursionError, OverflowError, RuntimeError, KeyError, TypeError):
        print("harness: cannot access private state or runner", file=sys.stderr)
        sys.exit(2)
    except ValueError as exc:
        print("harness:", exc, file=sys.stderr)
        sys.exit(2)
