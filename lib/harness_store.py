"""Project-scoped, content-addressed experiment receipts and explicit activation."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

from harness import CATALOG, ROUTES, TRIGGERS, choices, digest, encode, need

BRIDGE = Path(__file__).resolve().with_name("harness_bridge.sh")
PROBATION = 3 * 86400
MAX_RECEIPTS = 64


def private(path, create=False):
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and
         not info.st_mode & 0o077, "unsafe harness directory")
    return path


def scope():
    project = Path.cwd()
    info = project.stat()
    return digest([str(project), info.st_dev, info.st_ino])


def directory(create=False):
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home()/".local/state")
    need(base.is_absolute() and base.resolve() == base, "invalid state home")
    state = base / "ralph" / "harness"
    need(Path.cwd() not in state.parents and state != Path.cwd(), "state must be outside project")
    if create:
        base.mkdir(mode=0o700, exist_ok=True, parents=True)
    for path in (base, base/"ralph"):
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
        s = path.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and
             not s.st_mode & 0o022, "unsafe state home")
    return private(private(state, create) / scope(), create)


@contextmanager
def locked():
    root = directory(True)
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield root
    finally:
        os.close(fd)


def read(path):
    fd = os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        need(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and
             st.st_nlink == 1 and not st.st_mode & 0o077, "unsafe private file")
        raw = f.read(32769)
    need(len(raw) <= 32768, "record too large")
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ValueError("invalid receipt") from None
    need(type(doc) is dict, "invalid record")
    return doc


def write(path, value):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(encode(value)+"\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def valid_id(value):
    need(type(value) is str and re.fullmatch("[a-f0-9]{64}", value), "invalid receipt ID")
    return value


def bridge(folder, action, rid, *values):
    env = {k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ}
    env["RALPH_NOW"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time()))
    if action == "sync":
        for k in ("SYNAPSE_TENANT", "SYNAPSE_URL", "SYNAPSE_TOKEN", "SYNAPSE_PRINCIPAL"):
            if k in os.environ:
                env[k] = os.environ[k]
        env.update(SYNAPSE_RETRIES="0", SYNAPSE_TIMEOUT="5")
    try:
        result = subprocess.run(["/bin/bash", "--noprofile", "--norc", str(BRIDGE), action,
                                 "harness-"+valid_id(rid), *values], cwd=folder, env=env,
                                capture_output=True, timeout=12, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ValueError("skill operation timed out") from None
    need(result.returncode == 0, "skill operation refused")
    return result.stdout.decode().strip()


def pointer(root, trigger):
    try:
        return valid_id(read(root/(trigger+".json")).get("receipt"))
    except FileNotFoundError:
        return None


def verify_report(doc):
    need(doc.get("schema") == 1 and doc.get("project") == scope() and
         doc.get("eligible") is True and doc.get("trigger") in TRIGGERS and
         doc.get("catalog") == digest([CATALOG, ROUTES]) and
         doc.get("winner") in choices(doc["trigger"]), "incompatible experiment")
    need("previous" in doc and type(doc.get("image")) is str and re.fullmatch(r"sha256:[a-f0-9]{64}", doc["image"])
         and type(doc.get("started")) is int and 0 <= doc["started"] <= 2**53
         and type(doc.get("distinct_runs")) is int and 2 <= doc["distinct_runs"] <= 2000,
         "invalid experiment")
    valid_id(doc.get("suite"))
    if doc.get("previous") is not None:
        valid_id(doc["previous"])
    attempts = 0
    for group in ("validation", "holdout"):
        scores = doc.get(group)
        need(type(scores) is dict and {"current", doc["winner"]} <= scores.keys()
             and scores.keys() <= {"current", *choices(doc["trigger"])} and
             (group != "holdout" or len(scores) == 2), "invalid scores")
        control, win = scores["current"], scores[doc["winner"]]
        need(type(control) is dict and type(control.get("attempts")) is int, "invalid control")
        for score in scores.values():
            need(type(score) is dict and set(score) == {
                "attempts", "solved", "wins", "losses", "total_ms", "p95_ms"} and
                all(type(v) is int and 0 <= v <= 10**7 for v in score.values()), "invalid counts")
            n = score["attempts"]
            need(n % 2 == 0 and 4 <= n <= 20 and score["solved"] <= n//2
                 and n == control["attempts"] and score["total_ms"] >= score["p95_ms"],
                 "invalid comparison")
        attempts += control["attempts"]
        need(win["wins"] > 0 and win["losses"] == 0 and
             win["solved"] == control["solved"] + win["wins"], "insufficient evidence")
    need(attempts <= 24, "experiment over budget")


def checked(root, rid):
    folder = private(root/valid_id(rid))
    doc = read(folder/"evidence.json")
    need(digest(doc) == rid, "changed receipt")
    verify_report(doc)
    theme = "harness-"+rid
    skill = read(private(folder/"skills")/(theme+".json"))
    need(skill.get("theme_key") == theme and skill.get("schema_version") == 1 and
         skill.get("resolution") == CATALOG[doc["winner"]][1] and
         skill.get("problem") == doc["trigger"] and
         skill.get("status") in ("approved", "candidate", "rejected"), "changed skill")
    if skill["status"] == "approved":
        need(skill.get("verified") is True and skill.get("approved_at"), "unverified skill")
    return doc, skill


def active(trigger):
    # Fail closed on learned text. A damaged optional store cannot stop the loop.
    try:
        root = directory()
        rid = pointer(root, trigger)
        if rid:
            doc, skill = checked(root, rid)
            if doc["trigger"] == trigger and skill["status"] == "approved":
                return dict(winner=doc["winner"], receipt=rid)
    except INVALID:
        pass
    return None


def stage(report):
    doc = dict(report, project=scope(), started=int(time.time()))
    verify_report(doc)
    rid = digest(doc)
    with locked() as root:
        need(pointer(root, doc["trigger"]) == doc["previous"], "policy changed during experiment")
        need(sum(1 for p in root.iterdir() if len(p.name) == 64) < MAX_RECEIPTS,
             "archive inactive experiments before staging")
        # Publish the two files together. An interrupted bridge leaves no visible receipt.
        with tempfile.TemporaryDirectory(dir=root, prefix=".stage-") as scratch:
            folder = private(Path(scratch)/rid, True)
            private(folder/"skills", True)
            write(folder/"evidence.json", doc)
            bridge(folder, "stage", rid, doc["trigger"], CATALOG[doc["winner"]][1])
            _, skill = checked(Path(scratch), rid)
            need(skill["status"] == "candidate", "candidate staging failed")
            folder.rename(root/rid)
    return rid


INVALID = (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError)


def selected(root):
    return {t: pointer(root, t) for t in TRIGGERS}


def status():
    try:
        root = directory()
    except FileNotFoundError:
        return []
    result = []
    current = selected(root)
    ids = {p.name for p in root.iterdir() if re.fullmatch("[0-9a-f]{64}", p.name)}
    ids.update(rid for rid in current.values() if rid)
    for rid in sorted(ids):
        try:
            doc, skill = checked(root, rid)
            result.append(dict(doc, receipt=rid, status=skill["status"],
                               eligible_after=doc["started"]+PROBATION,
                               active=current[doc["trigger"]] == rid and skill["status"] == "approved"))
        except INVALID:
            # Even a missing or obsolete experiment can be explicitly detached by ID.
            result.append(dict(receipt=rid, status="invalid", active=False,
                               selected_for=[t for t, value in current.items() if value == rid]))
    return result


def sync(folder, rid, doc, status):
    tenant = os.environ.get("SYNAPSE_TENANT", "")
    if not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", tenant):
        return "skipped"
    name = doc["winner"]
    summary = dict(kind="harness_experiment", receipt=rid, component=name,
                   trigger=doc["trigger"], status=status, version=CATALOG[name][0],
                   holdout_wins=doc["holdout"][name]["wins"])
    body = dict(doc_id="ralph-harness-"+rid+"-"+status, source_system="ralph",
                source_uri="ralph://harness/"+rid, content_type="text/plain", language="en",
                owners=["agent:ralph"], title="Review of "+name, metadata=summary,
                content=encode(summary))
    try:
        reply = bridge(folder, "sync", rid, encode(body))
        return reply if reply in ("ingested", "replayed") else "failed"
    except (OSError, ValueError):
        return "failed"


def change(rid, action, send):
    valid_id(rid)
    with locked() as root:
        try:
            doc, skill = checked(root, rid)
        except INVALID:
            # Never derive a pathname or replacement from corrupt evidence.
            need(action == "rollback", "cannot approve an invalid experiment")
            matches = [t for t, current in selected(root).items() if current == rid]
            need(len(matches) == 1, "not active")
            (root/(matches[0]+".json")).unlink()
            return {"receipt": rid, "status": "detached", "sync": "skipped"}
        trigger = doc["trigger"]
        current = pointer(root, trigger)
        path = root/(trigger+".json")
        folder = root/rid
        if action == "promote":
            need(current == doc["previous"] and (not current or active(trigger)), "stale baseline")
            need(skill["status"] in ("candidate", "approved") and time.time() >= doc["started"]+PROBATION,
                 "candidate must survive three days of probation")
            if skill["status"] == "candidate":
                bridge(folder, "approve", rid)
                _, skill = checked(root, rid)
            # A retry after an interrupted approval may only finish the same transition.
            need(skill["status"] == "approved", "approval failed")
            write(path, {"receipt": rid})
        else:
            need(current == rid and skill["status"] in ("approved", "rejected"), "not active")
            if skill["status"] == "approved":
                bridge(folder, "reject", rid)
                _, skill = checked(root, rid)
            need(skill["status"] == "rejected", "withdrawal failed")
            previous = doc["previous"]
            if previous:
                try:
                    prior, prev_skill = checked(root, previous)
                    if prior["trigger"] != trigger or prev_skill["status"] != "approved":
                        previous = None
                except INVALID:
                    previous = None
            if previous:
                write(path, {"receipt": previous})
            else:
                path.unlink()
        result = {"receipt": rid, "status": skill["status"]}
        if send:
            result["sync"] = sync(folder, rid, doc, skill["status"])
        return result
