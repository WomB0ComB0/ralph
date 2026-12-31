"""Project snapshots for local review. A reported status never grants permission."""
from contextlib import contextmanager
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat


_DIRS = {"runs": ("runs",), "signals": ("artifacts", "signals"), "cti": ("artifacts", "cti")}
SOURCES = frozenset(_DIRS)
_TERMINAL = {"completed", "failed", "paused", "incomplete", "interrupted"}
KINDS = frozenset({"run." + status for status in _TERMINAL} |
                  {"signal.open", "signal.regressed", "cti.reported", "cti.incomplete"})
_REASONS = {"completion_signal", "backlog_drained", "stall_limit", "budget_exceeded",
            "provider_failure", "provider_failure_circuit_breaker", "model_selection_failed",
            "max_iterations", "unclean_exit_detected", "signal_int", "signal_term", "signal_hup",
            "single_iteration", "process_exit", "unexpected_exit"}
_MAX_FILES = 64
# Bounds one directory listing, not one read pass: _MAX_FILES already pages the
# reads through cursors. A listing cut short is an arbitrary scandir subset and
# marks the source incomplete even for tracked callers, so at the old 1024 a
# long-lived checkout (10k+ run directories) skipped its newest runs and never
# finished a pass. Run retention (`ralph resource report --prune-runs N`) keeps
# real checkouts far below this.
_MAX_NAMES = 65536
_MAX_BYTES = 8 * 1024 * 1024


def _require(condition):
    if not condition:
        raise ValueError("invalid local artifact")


def _unique(pairs):
    fields = dict(pairs)
    _require(len(fields) == len(pairs))
    return fields


@contextmanager
def _directory(parent, parts):
    # Anchor each next component to the already opened directory. A resolve/open
    # pair would allow a concurrent symlink swap after a successful path check.
    fd = os.dup(parent) if parent is not None else os.open("/", os.O_DIRECTORY)
    try:
        for name in parts:
            child = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read(parent, path, limit):
    with _directory(parent, path[:-1]) as folder:
        # Exclude special files before open; check again on the bound descriptor.
        _require(stat.S_ISREG(os.stat(path[-1], dir_fd=folder, follow_symlinks=False).st_mode))
        fd = os.open(path[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
    with os.fdopen(fd, "rb", buffering=0) as handle:
        info = os.fstat(fd)
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit)
        data = handle.read(info.st_size)
        _require(len(data) == info.st_size == os.fstat(fd).st_size)
        return data


def _paths(folder, source, gaps):
    remaining = _MAX_NAMES

    def names(fd, *, include_hidden=False):
        nonlocal remaining
        with os.scandir(fd) as entries:
            items = [entry.name for entry in islice(entries, remaining + 1)]
        if len(items) > remaining:
            gaps.add(source)
            items.pop()
        remaining -= len(items)
        return sorted(name for name in items if include_hidden or not name.startswith("."))

    paths = []
    children = names(folder)
    if source == "runs":
        # 'latest' is a convenience symlink to a run already listed.
        paths = [(name, "run.json") for name in reversed(children) if name != "latest"]
    elif source == "signals":
        paths = [(name,) for name in children if name.endswith(".json")]
    else:
        for owner in children:
            if not remaining:
                gaps.add(source)
                break
            try:
                with _directory(folder, (owner,)) as tenant:
                    # .github and other dot-prefixed repository names are legal.
                    paths.extend((owner, repo, "brief.json") for repo in names(tenant, include_hidden=True))
            except OSError:
                gaps.add(source)
    return paths


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _events(source, path, doc):
    _require(isinstance(doc, dict) and type(doc["schema_version"]) is int and doc["schema_version"] == 1)
    relative = "/".join((".ralph", *_DIRS[source], *path))
    ref = hashlib.sha256(relative.encode()).hexdigest()[:24]

    def event(kind, key, **fields):
        return kind, _digest([kind, ref, key]), dict(source=source, ref=ref, **fields)

    if source == "runs":
        _require(doc["run_id"] == path[0])
        status = doc["status"]
        if status in ("initializing", "running"):
            return []
        _require(status in _TERMINAL and doc["phase"] == "terminal")
        reason = doc.get("reason")
        fields = {"reason": reason if reason in _REASONS else "other"}
        if re.fullmatch(r"[0-9]{8}T[0-9]{6}-[0-9]{1,10}(-[0-9]{1,5})?", path[0]):
            fields["run_id"] = path[0]
        return [event("run." + status, doc.get("started_at"), **fields)]

    if source == "signals":
        _require(doc["theme_key"] + ".json" == path[0])
        if doc["status"] in ("ack", "resolved"):
            return []
        severity, count = doc["severity"], doc["frequency"]
        _require(doc["status"] == "open" and severity in ("high", "medium", "low"))
        _require(type(count) is int and 0 < count <= 2**63 - 1 and type(doc["regressed"]) is bool)
        kind = "signal.regressed" if doc["regressed"] else "signal.open"
        return [event(kind, [doc.get("first_seen"), count], severity=severity, frequency=count)]

    # The CTI verifier owns corroboration. Report only the count it recorded.
    _require(doc["repo"] == "/".join(path[:2]))
    findings, gaps = doc["findings"], doc["incomplete"]
    _require(type(findings) is list and len(findings) <= 2000)
    _require(type(gaps) is list and len(gaps) <= 16 and all(type(g) is str for g in gaps))
    matches = []
    for finding in findings:
        _require(type(finding["verified"]) is bool)
        if finding["verified"]:
            _require(re.fullmatch("[a-f0-9]{64}", finding["evidence_digest"]))
            matches.append(_digest([finding["key"], finding["evidence_digest"]]))
    events = []
    if matches:
        events.append(event("cti.reported", sorted(matches), reported_matches=len(matches)))
    if gaps:
        events.append(event("cti.incomplete", sorted(gaps), gap_count=len(gaps)))
    return events


def _scan(project, source, events, gaps, cursors, pages):
    prior = pages.pop(source, None)
    remaining = _MAX_BYTES
    limit = 2 * 1024 * 1024 if source == "cti" else 128 * 1024
    with _directory(project, (".ralph", *_DIRS[source])) as folder:
        paths = _paths(folder, source, gaps)
        # A page ends at the listing boundary. Do not wrap and reread the
        # head. A changed listing may continue for fairness, but cannot earn
        # a complete checkpoint until a clean pass starts from the beginning.
        start = cursors.get(source, 0)
        if not 0 <= start < len(paths):
            start = 0
        generation = _digest(paths) if start else None
        changed = bool(start and generation != prior)
        for i in range(start, len(paths)):
            if i - start == _MAX_FILES or remaining < limit:
                cursors[source] = i
                pages[source] = "" if changed or source in gaps else generation or _digest(paths)
                break
            path = paths[i]
            # Reserve before attempting I/O. A racing file can fail after reading
            # the entire allowance, so refund unused bytes only on success.
            remaining -= limit
            try:
                data = _read(folder, path, limit)
                remaining += limit - len(data)
                doc = json.loads(data, object_pairs_hook=_unique)
                events.extend(_events(source, path, doc))
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                gaps.add(source)
        else:
            cursors[source] = 0
            if changed:
                pages[source] = ""


def collect(root: Path, sources, cursors=None, *, expected_root=None, pages=None):
    """Return (kind, id, evidence) tuples and names of incomplete sources.

    Missing optional stores are ordinary for a new checkout. A vanished project,
    invalid record, unsafe path, or truncated scan makes the source incomplete.
    Pass cursors and a mutable pages map together to distinguish unfinished
    listings from read errors. A blank page fingerprint requests a clean pass.
    Callers without page tracking see all unfinished scans as gaps.
    """
    tracked = pages is not None
    pages = {} if pages is None else pages
    sources = set(sources)
    cursors = {} if cursors is None else cursors
    _require(sources <= SOURCES and root.anchor == "/" and ".." not in root.parts and root != Path("/"))
    events, gaps = [], set()
    try:
        with _directory(None, root.parts[1:]) as project:
            if expected_root is not None:
                info = os.fstat(project)
                _require((info.st_dev, info.st_ino) == expected_root)
            for source in sorted(sources):
                try:
                    _scan(project, source, events, gaps, cursors, pages)
                except FileNotFoundError:
                    # Distinguish an absent optional store from an empty, scanned one.
                    cursors[source] = None
                except OSError:
                    gaps.add(source)
    except OSError:
        gaps.update(sources)
    if not tracked:
        gaps.update(pages)
    return events, sorted(gaps)
