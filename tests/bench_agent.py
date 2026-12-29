#!/usr/bin/env python3
"""Opt-in CLI latency benchmark. Run from either checkout with --root PATH.

Use --serve for a warm worker and --native to bypass the shell launcher.
Both switches require scripts/build-agent-client in the measured checkout.
"""
import argparse
import json
import math
import os
from contextlib import contextmanager, nullcontext
from pathlib import Path
import select
import statistics
import subprocess
import tempfile
import time


@contextmanager
def worker(root, work, env):
    process = subprocess.Popen([root / "ralph.sh", "agent", "serve"], cwd=work,
                               env=env, stdout=subprocess.PIPE)
    try:
        if not select.select([process.stdout], [], [], 10)[0] or os.read(process.stdout.fileno(), 6) != b"ready\n":
            raise RuntimeError("worker did not become ready")
        yield
        if process.poll() is not None:
            raise RuntimeError("worker exited during benchmark")
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        finally:
            process.stdout.close()


def benchmark(launcher, work, env, runs):
    def cli(*args, **expected):
        command = [launcher, "agent", *args]
        start = time.perf_counter_ns()
        result = subprocess.run(command, cwd=work, env=env, check=True,
                                stdout=subprocess.PIPE, timeout=10)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        output = json.loads(result.stdout)
        if any(type(output[k]) is not type(v) or output[k] != v for k, v in expected.items()):
            raise RuntimeError(f"{args}: expected {expected}, received {output}")
        return elapsed

    def tick(project, added=0, delivered=0):
        return cli("tick", "--once", "--project", project, added=added,
                   delivered=delivered, queued=0, gaps=[], blocked=False)

    for name in ("idle", "busy", "scan"):
        (work / name).mkdir()
        sources = "runs" if name == "scan" else "none"
        cli("project", "add", name, work / name, "--sources", sources, name=name)
    cli("goal", "add", "review", "--project", "busy", "--on", "manual.note",
        "--title", "Review item", "--cooldown", "0", "--limit", "1024", state="active")
    for i in range(64):
        folder = work / "scan/.ralph/runs" / f"20261228T101010-{i}"
        folder.mkdir(parents=True)
        (folder / "run.json").write_text(json.dumps(dict(
            schema_version=1, run_id=folder.name, phase="terminal",
            status="completed", reason="backlog_drained")))
    tick("scan", added=64)

    samples = {key: [] for key in ("idle_tick", "emit_tick", "scan_64", "stats")}
    for i in range(runs + 1):  # discard the first full round as warmup
        idle = tick("idle")
        emit = cli("emit", "manual.note", "--id", f"note-{i}", "--project", "busy", accepted=True)
        busy = emit + tick("busy", delivered=1)
        scan = tick("scan")
        stats = cli("stats", "--project", "scan", events={"run.completed": 64}, gaps=[], queued=0)
        if i:
            for series, value in zip(samples.values(), (idle, busy, scan, stats)):
                series.append(value)
    return {key: dict(p50=round(statistics.median(values), 3),
                      p95=round(sorted(values)[math.ceil(.95 * runs) - 1], 3))
            for key, values in samples.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.runs <= 1000:
        parser.error("--runs must be between 1 and 1000")
    root = args.root.resolve()
    native = root / "lib/ralph-fast"
    if (args.serve or args.native) and not os.access(native, os.X_OK):
        parser.error(f"run {root}/scripts/build-agent-client first")
    launcher = native if args.native else root / "ralph.sh"
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        work = Path(directory)
        env = dict(PATH=os.environ["PATH"], HOME=directory, XDG_STATE_HOME=str(work / "state"))
        with worker(root, work, env) if args.serve else nullcontext():
            results = benchmark(launcher, work, env, args.runs)
    print(json.dumps(dict(mode="serve" if args.serve else "oneshot", launcher=launcher.name,
                          runs=args.runs, unit="ms", workloads=results), indent=2))


if __name__ == "__main__":
    main()
