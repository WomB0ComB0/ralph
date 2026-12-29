"""Compare catalog guidance in disposable offline containers with a host-side oracle."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import selectors
import signal
import stat
import subprocess
import time

from harness import CATALOG, ROUTES, choices, compose, digest, need, plan

MAX_OUTPUT = 65536
PER_TRIAL = 30
TOTAL_SECONDS = 600


def unique(pairs):
    data = dict(pairs)
    need(len(data) == len(pairs), "duplicate JSON key")
    return data


def cases(path):
    cwd = Path.cwd()
    need(path.is_absolute() and path.resolve() == path and cwd not in path.parents,
         "use a private absolute suite path outside the project")
    fd = os.open(path, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY)
    with os.fdopen(fd, "rb") as f:
        meta = os.fstat(fd)
        need(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and
             meta.st_nlink == 1 and not meta.st_mode & 0o077, "suite must be private")
        raw = f.read(131073)
    need(len(raw) <= 131072, "suite too large")
    try:
        data = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError):
        raise ValueError("invalid suite JSON") from None
    need(type(data) is list and 4 <= len(data) <= 12, "expected 4 to 12 cases")
    seen = set()
    groups = {"validation": [], "holdout": []}
    for row in data:
        need(type(row) is dict and set(row) == {"input", "split", "sha256"} and
             all(type(v) is str for v in row.values()) and row["split"] in groups and
             re.fullmatch("[0-9a-f]{64}", row["sha256"]) and
             0 < len(row["input"].strip()) and len(row["input"].encode()) <= 2048, "invalid case")
        key = " ".join(row["input"].split()).casefold()
        need(key not in seen, "duplicate input")
        seen.add(key)
        groups[row["split"]].append(row)
    need(min(map(len, groups.values())) >= 2, "each split needs at least two cases")
    return groups


def wire(body):
    payload = (json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    need(len(payload) <= 4096, "case exceeds wire budget")
    return payload


def execute(image, body, deadline, memory_mib):
    """Pass only a small request on stdin. No project mounts, secrets or grader."""
    name = "ralph-eval-" + secrets.token_hex(16)
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
    args = ["docker", "run", "--name", name, "--rm", "--pull=never", "--network=none",
            "--log-driver=none", "--read-only", "--cap-drop=ALL", "--user=65534:65534",
            "--security-opt=no-new-privileges", f"--memory={memory_mib}m", "--cpus=1", "--pids-limit=64",
            "--tmpfs=/tmp:size=32m,nosuid,nodev", "-i", image]
    end = min(time.monotonic()+PER_TRIAL, deadline)
    need(end > time.monotonic(), "experiment budget exhausted")
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd="/",
                          stderr=subprocess.DEVNULL, env=env, start_new_session=True) as proc:
        complete = False
        try:
            # Both directions are bounded, even if the image never reads stdin.
            payload = wire(body)
            os.set_blocking(proc.stdin.fileno(), False)
            need(os.write(proc.stdin.fileno(), payload) == len(payload), "runner did not read input")
            proc.stdin.close()
            data = bytearray()
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    left = end - time.monotonic()
                    need(left > 0 and sel.select(left), "runner timed out")
                    chunk = os.read(proc.stdout.fileno(), 8192)
                    if not chunk:
                        break
                    data.extend(chunk)
                    need(len(data) <= MAX_OUTPUT, "runner output exceeded limit")
            need(proc.wait(timeout=max(0, end-time.monotonic())) == 0, "runner failed")
            complete = True
            need(data.strip(), "empty response")
            return hashlib.sha256(data.removesuffix(b"\n")).hexdigest()
        except subprocess.TimeoutExpired:
            raise ValueError("runner timed out") from None
        finally:
            if not complete:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                try:
                    subprocess.run(["docker", "rm", "-f", name], cwd="/", env=env, timeout=5,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, check=False)
                except (OSError, subprocess.TimeoutExpired):
                    pass


def compare(rows, variants, image, deadline, memory_mib):
    # Match tasks, attempts, limits and image. Credit either baseline attempt
    # but require both challenger attempts to solve each protected case.
    scores = {name: [] for name in variants}
    costs = {name: [] for name in variants}
    for row in rows:
        for name, guidance in variants.items():
            hits = 0
            for trial in (1, 2):
                body = dict(input=row["input"], guidance=guidance, trial=trial)
                started = time.monotonic()
                observed = execute(image, body, deadline, memory_mib)
                costs[name].append(round(1000*(time.monotonic()-started)))
                hits += int(observed == row["sha256"])
            scores[name].append(hits)
    baseline = scores["current"]
    result = {}
    for name, hits in scores.items():
        elapsed = sorted(costs[name])
        result[name] = dict(attempts=len(elapsed), total_ms=sum(elapsed),
                            p95_ms=elapsed[math.ceil(len(elapsed)*.95)-1],
                            solved=sum(v >= (1 if name == "current" else 2) for v in hits),
                            wins=sum(x == 2 and y == 0 for x, y in zip(hits, baseline)),
                            losses=0 if name == "current" else
                            sum(x < 2 and y > 0 for x, y in zip(hits, baseline)))
    return result


def improves(score):
    return score["wins"] > 0 and score["losses"] == 0


def evaluate(trigger, suite, image, runs, memory_mib):
    need(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "require a pinned local image ID")
    groups = cases(suite)
    start = plan(trigger, "adaptive")
    variants = {"current": start["guidance"]}
    for name in choices(trigger):
        candidate = compose(trigger, name)["guidance"]
        if candidate != variants["current"]:
            variants[name] = candidate
    # Reject oversize wire frames before paying for any trials.
    for rows in groups.values():
        for row in rows:
            for guidance in variants.values():
                wire(dict(input=row["input"], guidance=guidance, trial=2))
    deadline = time.monotonic() + TOTAL_SECONDS
    validation = compare(groups["validation"], variants, image, deadline, memory_mib)
    qualified = [k for k in variants if k != "current" and improves(validation[k])]
    winner = None
    holdout = {}
    if qualified:
        # Freeze the finalist before opening the holdout to the executor.
        winner = min(qualified, key=lambda k: (-validation[k]["wins"], len(variants[k]), k))
        holdout = compare(groups["holdout"], {k: variants[k] for k in ("current", winner)},
                          image, deadline, memory_mib)
    return dict(schema=1, trigger=trigger, distinct_runs=runs, image=image, suite=digest(groups),
                memory_mib=memory_mib, trial_seconds=PER_TRIAL, max_seconds=TOTAL_SECONDS,
                catalog=digest([CATALOG, ROUTES]), previous=start["trace"]["receipt"],
                validation=validation, holdout=holdout, winner=winner,
                eligible=bool(winner and improves(holdout[winner])))
