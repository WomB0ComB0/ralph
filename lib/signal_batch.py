"""One scan per prompt or maintenance phase over Ralph's per-theme JSON files."""

from collections import defaultdict
import heapq
from itertools import groupby, islice
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


def read(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("expected regular file")
        doc = json.load(stream)
    if not isinstance(doc, dict) or doc.get("theme_key") != path.stem:
        raise ValueError("theme and filename disagree")
    return doc, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def records(directory):
    try:
        names = os.listdir(directory)
    except OSError:
        return
    # Compare stems, since "-" sorts before the suffix separator in filenames.
    for name in sorted(names, key=lambda item: item[:-5]):
        if name.startswith(".") or not name.endswith(".json"):
            continue
        path = directory / name
        try:
            doc, version = read(path)
        except (ValueError, OSError, RecursionError):
            continue  # A damaged record must not blank the entire prompt.
        yield path, doc, version


def update(path, doc, version):
    """Publish only if the observed signal still exists and has not changed."""
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".sig.")
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(doc, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        info = path.lstat()
        if version == (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns):
            os.replace(tmp, path)
            tmp = None
    except (OSError, ValueError, RecursionError):
        pass  # Housekeeping is best-effort.
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def resolve(directory, now, note, *families):
    # Synthetic clean-streak notes are never candidates for skill capture.
    for path, doc, version in records(directory):
        if doc.get("status") == "open" and doc.get("type") in families:
            doc.update(status="resolved", resolved_at=now, note=note)
            update(path, doc, version)


def link(directory, limit):
    # In lexical theme order, only the first K+1 members per run can contribute
    # to any theme's first K distinct neighbors (one entry may be itself).
    groups = defaultdict(list)
    signals = {}
    for path, doc, version in records(directory):
        runs = doc.get("runs") or []
        if not isinstance(runs, list) or not all(isinstance(run, str) for run in runs):
            continue
        key = path.stem
        runs = set(runs)
        signals[key] = runs, doc.get("related"), version
        for run in runs:
            if len(groups[run]) <= limit:
                groups[run].append(key)
    for key, (runs, previous, version) in signals.items():
        ordered = heapq.merge(*(groups[run] for run in runs))
        related = list(islice((k for k, _ in groupby(ordered) if k != key), limit))
        if previous == related:
            continue
        path = directory / (key + ".json")
        try:
            doc, fresh = read(path)
        except (OSError, ValueError, RecursionError):
            continue
        if fresh == version:
            doc["related"] = related
            update(path, doc, version)


def approved(name, local, shared):
    # Only an absent local file permits global fallback. A damaged, pending
    # or rejected project skill must still suppress a global copy.
    suffix = ""
    try:
        try:
            doc, _ = read(local / name)
        except FileNotFoundError:
            doc, _ = read(shared / name)
            suffix = " (cross-project fix)"
    except (ValueError, OSError, RecursionError):
        return None
    if doc.get("status") == "approved":
        resolution = doc.get("resolution")
        return f"- {doc['theme_key']}: {resolution if isinstance(resolution, str) else '(no resolution)'}{suffix}"
    return None


def retain(heap, size, item):
    if len(heap) < size:
        heapq.heappush(heap, item)
    else:
        heapq.heappushpop(heap, item)


def recall(directory, n, k, local, shared):
    signals, skills = [], []
    for path, doc, _ in records(directory):
        if doc.get("status") not in ("open", "ack"):
            continue
        severity = str(doc.get("severity", "null"))
        rank = {"high": 3, "medium": 2, "low": 1}.get(severity, 0)
        freq = doc.get("frequency")
        freq = freq if type(freq) is int else 0
        if n:
            reg = doc.get("regressed") is True
            line = (f"- [{severity} x{freq}{' REGRESSED' if reg else ''}] {path.stem}: "
                    f"{doc.get('observation', 'null')} -> {doc.get('suggested_action', 'null')}")
            rel = doc.get("related")
            if isinstance(rel, list) and rel and all(isinstance(item, str) for item in rel):
                line += " (related: " + ", ".join(rel) + ")"
            retain(signals, n, (reg, rank, freq, str(doc.get("last_seen") or ""), path.stem, line))
        if k:
            line = approved(path.name, local, shared)
            if line is not None:
                retain(skills, k, (max(rank, 1), freq, line))
    if signals:
        print("\n<signals>\nRecurring patterns this loop keeps hitting (act on these or resolve them):")
        print(*(x[-1] for x in sorted(signals, reverse=True)), sep="\n")
        print("</signals>", end="")
    # Match the engine's original concatenation of three command substitutions.
    history = sys.stdin.read().rstrip("\n")
    sys.stdout.write(history)
    if skills:
        print("\n<skills>\nProven resolutions for problems you are currently hitting (apply these):")
        print(*(x[-1] for x in sorted(skills, reverse=True)), sep="\n")
        print("</skills>", end="")
    if signals or history or skills:
        print()


def limit(raw, default):
    return min(int(raw), sys.maxsize) if raw.isascii() and raw.isdecimal() and len(raw) < 20 else default


if __name__ == "__main__":
    directory = Path(sys.argv[1])
    mode, *args = sys.argv[2:]
    if mode == "resolve":
        resolve(directory, *args)
    elif mode == "link":
        link(directory, limit(args[0], 8))
    elif mode == "recall":
        n, k, local, shared = args
        recall(directory, limit(n, 5), limit(k, 5), Path(local), Path(shared))
    else:
        sys.exit("unknown signal operation")
