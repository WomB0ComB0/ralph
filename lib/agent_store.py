"""Bounded, local coordinator. All deliveries and acknowledgements are SQLite rows."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

import agent_facts as facts
import agent_replay
import agent_sources

SCHEMA = """
CREATE TABLE IF NOT EXISTS clock (id INTEGER PRIMARY KEY CHECK(id=1), last_tick INTEGER);
CREATE TABLE IF NOT EXISTS projects (
    name TEXT PRIMARY KEY, root TEXT NOT NULL UNIQUE, device INTEGER NOT NULL,
    inode INTEGER NOT NULL, revoked INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sources (
    project TEXT REFERENCES projects(name) ON DELETE CASCADE, source TEXT NOT NULL,
    failures INTEGER DEFAULT 0, retry_at INTEGER DEFAULT 0, cursor INTEGER DEFAULT 0, last_complete INTEGER,
    PRIMARY KEY(project,source)
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT REFERENCES projects(name) ON DELETE CASCADE,
    uid TEXT NOT NULL, kind TEXT NOT NULL, observed INTEGER NOT NULL, evidence TEXT NOT NULL,
    processed INTEGER, suppressed INTEGER DEFAULT 0, seen INTEGER NOT NULL, UNIQUE(project,uid)
);
CREATE INDEX IF NOT EXISTS queue ON events(project,processed,seq);
CREATE TABLE IF NOT EXISTS goals (
    project TEXT REFERENCES projects(name) ON DELETE CASCADE, name TEXT NOT NULL,
    title TEXT NOT NULL, kind TEXT NOT NULL, context TEXT, cutoff INTEGER NOT NULL,
    period INTEGER, due INTEGER, cooldown INTEGER NOT NULL, previous INTEGER,
    max_fires INTEGER NOT NULL, expires INTEGER NOT NULL, state TEXT DEFAULT 'active',
    fired INTEGER DEFAULT 0, last_fire INTEGER, PRIMARY KEY(project,name)
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, goal TEXT NOT NULL,
    kind TEXT NOT NULL, receipt TEXT NOT NULL, delivered INTEGER NOT NULL,
    evidence TEXT NOT NULL, fact_version INTEGER, feedback TEXT, withdrawn INTEGER,
    FOREIGN KEY(project,goal) REFERENCES goals(project,name) ON DELETE CASCADE,
    UNIQUE(project,goal,receipt)
);
CREATE INDEX IF NOT EXISTS pending ON outbox(project,feedback,withdrawn,id);
"""

# Keep each rolling window in eviction order, separate from pending work.
# These are additive, so older v1 clients can continue to read/write the DB.
INDEXES = """
CREATE TABLE IF NOT EXISTS source_pages (
    project TEXT NOT NULL, source TEXT NOT NULL, generation TEXT NOT NULL,
    PRIMARY KEY(project,source),
    FOREIGN KEY(project,source) REFERENCES sources(project,source) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS event_history ON events(project,seen,seq) WHERE processed IS NOT NULL;
CREATE INDEX IF NOT EXISTS delivery_history ON outbox(project,id)
    WHERE feedback IS NOT NULL OR withdrawn IS NOT NULL;
CREATE INDEX IF NOT EXISTS inbox ON events(project,seq);
"""

DAY = 86400
MAX_PENDING = 1024
HISTORY = 3072


class Deferred(Exception):
    """Retry after the operator drains the queue."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def directory():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    require(base.is_absolute() and base.resolve() == base, "unsafe state path")
    root = base / "ralph/agent"
    for folder in (base, root.parent, root):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = folder.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and
                not info.st_mode & (0o077 if folder == root else 0o022), "unsafe state directory")
    return root


def connect():
    root = directory()
    path = root / "state.sqlite3"
    for item in (path, *(root / (path.name + suffix) for suffix in ("-wal", "-shm", "-journal"))):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                info.st_uid == os.getuid() and not info.st_mode & 0o077, "unsafe state file")
    db = sqlite3.connect(path, timeout=2, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA max_page_count=65536")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    require(version in (0, 1), "unsupported agent database version")
    if version == 0:
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + facts.SCHEMA + INDEXES + "PRAGMA user_version=1; COMMIT;")
    else:
        db.executescript(INDEXES)
    return db


@contextmanager
def transaction(db, now=None):
    with db:
        db.execute("BEGIN IMMEDIATE")
        stamp = int(time.time()) if now is None else now
        last = db.execute("SELECT last_tick FROM clock WHERE id=1").fetchone()
        require(not last or stamp >= last[0], "clock moved backwards")
        if not last or stamp > last[0]:
            db.execute("INSERT OR REPLACE INTO clock VALUES(1,?)", (stamp,))
        yield stamp


def project(db, name):
    p = db.execute("SELECT * FROM projects WHERE name=? AND revoked=0", (name,)).fetchone()
    require(p, "unknown or revoked project")
    return p


def register(db, args):
    if args.action == "list":
        rows = []
        for r in db.execute("SELECT name,root,revoked FROM projects ORDER BY name"):
            grants = db.execute("SELECT source FROM sources WHERE project=? ORDER BY source", (r["name"],))
            rows.append(dict(r, sources=[item[0] for item in grants]))
        return rows
    name = facts.validate_key(args.name)
    if args.action == "revoke":
        project(db, name)
        db.execute("UPDATE projects SET revoked=1 WHERE name=?", (name,))
        return {"revoked": name}
    if args.action == "forget":
        require(args.apply, "forget requires --apply")
        cursor = db.execute("DELETE FROM projects WHERE name=? AND revoked=1", (name,))
        require(cursor.rowcount == 1, "revoke the project first")
        return {"forgotten": name}
    root = Path(args.path)
    require(root.is_absolute() and root.is_dir() and root.resolve() == root and
            not root.is_relative_to(directory()) and not directory().is_relative_to(root),
            "expected a real, absolute project path outside agent state")
    selected = [] if args.sources == "none" else args.sources.split(",")
    require(set(selected) <= agent_sources.SOURCES and len(selected) == len(set(selected)),
            "select runs, signals, cti or none")
    info = root.stat()
    require(db.execute("SELECT count(*) FROM projects").fetchone()[0] < 32, "project limit reached")
    db.execute("INSERT INTO projects(name,root,device,inode) VALUES (?,?,?,?)",
               (name, str(root), info.st_dev, info.st_ino))
    db.executemany("INSERT INTO sources(project,source) VALUES (?,?)", [(name, x) for x in selected])
    return {"name": name, "sources": selected}


def enqueue(db, name, now, kind, uid, evidence):
    before = db.execute("SELECT kind,seen,seq FROM events WHERE project=? AND uid=?", (name, uid)).fetchone()
    if before:
        require(before["kind"] == kind, "event ID previously used for a different kind")
        # Keep still-observed source artifacts hot when the rolling window advances.
        if not uid.startswith("manual:") and before["seen"] < now:
            db.execute("UPDATE events SET seen=? WHERE seq=?", (now, before["seq"]))
        return False
    db.execute("INSERT INTO events(project,uid,kind,observed,evidence,seen) VALUES(?,?,?,?,?,?)",
               (name, uid, kind, now, json.dumps(evidence), now))
    return True


def manual(kind):
    return re.fullmatch(r"manual\.[a-z][a-z0-9_-]{0,39}", kind) is not None


def emit(db, args, now):
    require(manual(args.kind), "use a manual.NAME event")
    facts.validate_text(args.kind)
    uid = "manual:" + hashlib.sha256(facts.validate_key(args.id).encode()).hexdigest()
    accepted = enqueue(db, args.project, now, args.kind, uid, {"source": "manual"})
    if db.execute("SELECT count(*) FROM events WHERE project=? AND processed IS NULL",
                  (args.project,)).fetchone()[0] > MAX_PENDING:
        raise Deferred()
    return {"accepted": accepted}


def check_root(p):
    root = Path(p["root"])
    info = root.lstat()
    require(stat.S_ISDIR(info.st_mode) and root.resolve() == root and
            (info.st_dev, info.st_ino) == (p["device"], p["inode"]), "registered directory changed")
    return root


def observe(db, name, now, events):
    """Read one bounded page of event identities and refresh its retention order in bulk."""
    if not events:
        return 0
    ids = [event[1] for event in events]
    require(len(ids) <= 256, "source page too large")
    marks = ",".join("?" for _ in ids)
    known = {r["uid"]: r for r in db.execute(
        f"SELECT uid,kind,seen,seq FROM events WHERE project=? AND uid IN ({marks})", (name, *ids))}
    changed = [r["seq"] for r in known.values() if r["seen"] < now]
    if changed:
        marks = ",".join("?" for _ in changed)
        db.execute(f"UPDATE events SET seen=? WHERE seq IN ({marks})", (now, *changed))
    added = 0
    for kind, uid, evidence in events:
        if uid in known:
            require(known[uid]["kind"] == kind, "event ID previously used for a different kind")
        else:
            added += enqueue(db, name, now, kind, uid, evidence)
    return added


def ingest(db, name, now):
    p = project(db, name)
    root = check_root(p)
    due = db.execute("""SELECT source,cursor,failures,retry_at,last_complete,generation
                        FROM sources LEFT JOIN source_pages USING(project,source)
                        WHERE project=? AND retry_at<=?""", (name, now)).fetchall()
    if not due:
        return 0
    # Leave room for a whole source snapshot. Drain a full inbox before scanning again.
    depth = db.execute("SELECT count(*) FROM events WHERE project=? AND processed IS NULL",
                       (name,)).fetchone()[0]
    if depth > MAX_PENDING - 256:
        return 0
    cursors = {row["source"]: row["cursor"] for row in due}
    pages = {r["source"]: r["generation"] for r in due if r["generation"] is not None}
    events, gaps = agent_sources.collect(root, set(cursors), cursors, pages=pages,
                                        expected_root=(p["device"], p["inode"]))
    check_root(p)
    added = observe(db, name, now, events)
    for prior in due:
        source = prior["source"]
        if cursors[source] is None:
            if (prior["last_complete"] is None and not prior["failures"]
                    and not prior["cursor"] and prior["generation"] is None):
                continue
            gaps.append(source)
            cursors[source] = 0
        if source in gaps:
            pages.pop(source, None)
        if source in pages and pages[source] != prior["generation"]:
            db.execute("INSERT OR REPLACE INTO source_pages VALUES(?,?,?)", (name, source, pages[source]))
        elif source not in pages and prior["generation"] is not None:
            db.execute("DELETE FROM source_pages WHERE project=? AND source=?", (name, source))
        if source in gaps:
            db.execute("""UPDATE sources SET cursor=?,retry_at=?+min(3600,60 << failures),
                          failures=min(6,failures+1) WHERE project=? AND source=?""",
                       (cursors[source], now, name, source))
        elif source in pages:
            # Regular pagination is due at the next tick. Keep last_complete
            # unchanged until every page of a stable listing has succeeded.
            db.execute("""UPDATE sources SET cursor=?,failures=0,retry_at=0
                          WHERE project=? AND source=?""", (cursors[source], name, source))
        elif (prior["cursor"] != cursors[source] or prior["failures"] or prior["retry_at"]
              or prior["last_complete"] != now):
            db.execute("""UPDATE sources SET cursor=?,failures=0,retry_at=0,last_complete=?
                          WHERE project=? AND source=?""", (cursors[source], now, name, source))
    return added


def expire(db, name, now):
    db.execute("""UPDATE goals SET state='expired' WHERE project=? AND expires<=?
                  AND state IN ('active','paused','exhausted')""", (name, now))
    db.execute("""UPDATE outbox SET withdrawn=? WHERE project=? AND feedback IS NULL AND
                  withdrawn IS NULL AND goal IN (SELECT name FROM goals WHERE project=?
                  AND state IN ('cancelled','completed','expired'))""", (now, name, name))


def goal(db, args, now):
    name, action = args.project, args.action
    if action == "list":
        return [dict(r) for r in db.execute("SELECT * FROM goals WHERE project=? ORDER BY name", (name,))]
    key = (name, facts.validate_key(args.name))
    current = db.execute("SELECT * FROM goals WHERE project=? AND name=?", key).fetchone()
    if action == "forget":
        require(args.apply and current and current["state"] in ("completed", "expired", "cancelled"),
                "forget requires a closed goal and --apply")
        db.execute("DELETE FROM goals WHERE project=? AND name=?", key)
        return {"forgotten": args.name}
    cutoff = db.execute("SELECT coalesce(max(seq),0) FROM events WHERE project=?", (name,)).fetchone()[0]
    if action == "add":
        require(not current and db.execute("SELECT count(*) FROM goals WHERE project=?",
                (name,)).fetchone()[0] < 64, "goal already exists or limit reached")
        title = facts.validate_text(args.title)
        context = facts.validate_key(args.context) if args.context is not None else None
        require(1 <= args.ttl <= 366 * DAY, "invalid lifetime")
        due, period, kind = None, args.every, args.on
        if kind is not None:
            facts.validate_text(kind)
            source = {"run": "runs", "signal": "signals", "cti": "cti"}.get(kind.partition(".")[0])
            require(manual(kind) or (kind in agent_sources.KINDS and db.execute(
                    "SELECT 1 FROM sources WHERE project=? AND source=?", (name, source)).fetchone()),
                    "event kind unavailable for this project")
            cooldown = DAY if args.cooldown is None else args.cooldown
            limit = 3 if args.limit is None else args.limit
        else:
            require(args.cooldown is None, "timers use --every, not cooldowns")
            if period is not None:
                require(60 <= period < args.ttl, "invalid interval")
                due = now + period
            else:
                due = args.at if args.at is not None else now + args.after
                require(now <= due < now + args.ttl and args.limit is None, "invalid single reminder")
            kind, cooldown = "timer", 0
            limit = (90 if period else 1) if args.limit is None else args.limit
        require(0 <= cooldown <= 30 * DAY and 1 <= limit <= 10000, "invalid cooldown or limit")
        db.execute("""INSERT INTO goals(project,name,title,kind,context,cutoff,period,due,cooldown,
                      max_fires,expires) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (*key, title, kind, context, cutoff, period, due, cooldown, limit, now + args.ttl))
    else:
        require(current and current["state"] in ("active", "paused", "exhausted"), "unknown or closed goal")
        if action == "rollback":
            require(current["previous"] is not None, "no prior cooldown")
            db.execute("UPDATE goals SET cooldown=previous,previous=NULL WHERE project=? AND name=?", key)
        else:
            state = {"pause": "paused", "resume": "active", "complete": "completed", "cancel": "cancelled"}[action]
            if action in ("pause", "resume"):
                require(current["state"] == ("active" if action == "pause" else "paused"), "invalid transition")
            db.execute("UPDATE goals SET state=?,cutoff=? WHERE project=? AND name=?", (state, cutoff, *key))
            expire(db, name, now)
    return dict(db.execute("SELECT * FROM goals WHERE project=? AND name=?", key).fetchone())


def gaps(db, name):
    return [r[0] for r in db.execute(
        """SELECT source FROM sources LEFT JOIN source_pages USING(project,source)
           WHERE project=? AND (failures>0 OR cursor>0 OR generation IS NOT NULL)
           ORDER BY source""", (name,))]


def stats(db, name):
    result = {state: 0 for state in ("active", "paused", "exhausted", "completed", "cancelled", "expired")}
    result.update(db.execute("SELECT state,count(*) FROM goals WHERE project=? GROUP BY state", (name,)))
    result.update(dict(db.execute("""
        SELECT count(*) AS delivered, count(*) FILTER(WHERE feedback IS NULL AND withdrawn IS NULL) AS pending,
               count(*) FILTER(WHERE feedback='useful') AS useful,
               count(*) FILTER(WHERE feedback='noise') AS noise
        FROM outbox WHERE project=?""", (name,)).fetchone()))
    # Snapshot size must be independent of caller-chosen manual event names.
    result.update(queued=0, suppressed=0, events={})
    for category, count, queued, suppressed in db.execute("""
        SELECT CASE WHEN kind LIKE 'manual.%' THEN 'manual' ELSE kind END AS category, count(*),
               count(*) FILTER(WHERE processed IS NULL), coalesce(sum(suppressed),0)
        FROM events WHERE project=? GROUP BY category""", (name,)):
        result["events"][category] = count
        result["queued"] += queued
        result["suppressed"] += suppressed
    result["gaps"] = gaps(db, name)
    return result


def deliver(db, g, now, receipt, evidence):
    name = g["project"]
    fact = facts.lookup(db, name, g["context"], now) if g["context"] else None
    db.execute("""INSERT INTO outbox(project,goal,kind,receipt,delivered,evidence,fact_version)
                  VALUES(?,?,?,?,?,?,?)""", (name, g["name"], g["kind"], receipt, now, evidence,
                                              fact["version"] if fact else None))
    # Coalesce missed intervals while preserving the original cadence.
    due = None
    if g["period"]:
        due = g["due"] + (1 + (now - g["due"]) // g["period"]) * g["period"]
    db.execute("""UPDATE goals SET fired=fired+1, last_fire=?, due=?,
                  state=CASE WHEN fired+1>=max_fires THEN 'exhausted' ELSE 'active' END
                  WHERE project=? AND name=?""", (now, due, name, g["name"]))


def dispatch(db, name, now):
    check_root(project(db, name))
    expire(db, name, now)
    timers = db.execute("""SELECT * FROM goals WHERE project=? AND state='active' AND due<=?
                           ORDER BY due,name""", (name, now)).fetchall()
    # Only timers need a history snapshot. Take it once, before any delivery.
    summary = stats(db, name) if timers else None
    outstanding = summary["pending"] if summary else db.execute("""
        SELECT count(*) FROM outbox WHERE project=? AND feedback IS NULL AND withdrawn IS NULL""",
        (name,)).fetchone()[0]
    slots = MAX_PENDING - outstanding
    delivered = 0
    blocked = False
    for g in timers:
        if delivered >= slots:
            blocked = True
            break
        deliver(db, g, now, "timer:" + str(g["due"]), json.dumps({"due": g["due"], "snapshot": summary}))
        delivered += 1
    # A group of notifications and its event checkpoint commit together.
    pending = db.execute("""SELECT * FROM events WHERE project=? AND processed IS NULL
                            ORDER BY seq LIMIT 64""", (name,)).fetchall()
    for event in pending:
        goals = db.execute("""SELECT * FROM goals WHERE project=? AND kind=? AND state='active'
                              AND cutoff<? ORDER BY name""", (name, event["kind"], event["seq"])).fetchall()
        ready = [g for g in goals if g["last_fire"] is None or now >= g["last_fire"] + g["cooldown"]]
        if delivered + len(ready) > slots:
            blocked = True
            break
        for g in ready:
            deliver(db, g, now, "event:" + str(event["seq"]), event["evidence"])
            delivered += 1
        db.execute("UPDATE events SET processed=?,suppressed=? WHERE seq=?",
                   (now, len(goals)-len(ready), event["seq"]))
    # Outstanding deliveries never get discarded to make room for new work.
    db.execute("""DELETE FROM outbox WHERE id IN (SELECT id FROM outbox WHERE project=?
                  AND (feedback IS NOT NULL OR withdrawn IS NOT NULL) ORDER BY id DESC LIMIT -1 OFFSET ?)""",
               (name, HISTORY))
    db.execute("""DELETE FROM events WHERE seq IN (SELECT seq FROM events WHERE project=?
                  AND processed IS NOT NULL ORDER BY seen DESC,seq DESC LIMIT -1 OFFSET ?)""", (name, HISTORY))
    remaining = db.execute("SELECT count(*) FROM events WHERE project=? AND processed IS NULL",
                           (name,)).fetchone()[0]
    return dict(delivered=delivered, queued=remaining,
                gaps=summary["gaps"] if summary else gaps(db, name), blocked=blocked)


def outbox(db, name, now):
    rows = db.execute("""SELECT o.*,g.title,g.context FROM outbox o JOIN goals g
                         ON o.goal=g.name AND o.project=g.project WHERE o.project=?
                         AND feedback IS NULL AND withdrawn IS NULL ORDER BY id LIMIT 100""", (name,))
    cards = []
    notes = {}
    for row in rows:
        card = dict(row)
        card["evidence"] = json.loads(row["evidence"])
        # Keep a version pointer, never a second copy of the fact. A changed or
        # revoked note disappears even from previously delivered cards.
        key = row["context"]
        if row["fact_version"] and key not in notes:
            notes[key] = facts.lookup(db, name, key, now)
        f = notes.get(key)
        card["context"] = f.copy() if f and f["version"] == row["fact_version"] else None
        cards.append(card)
    return cards


def render(cards):
    """Plain terminal view. Only validated operator text and projected fields appear."""
    lines = []
    for card in cards:
        lines.append(f"#{card['id']}  {card['goal']}  [{card['kind']}]  {card['title']}")
        if card["context"]:
            note = card["context"]
            lines.append(f"    {note['key']} (v{note['version']}) = {note['value']}")
        data = card["evidence"]
        if card["kind"] == "timer":
            s = data["snapshot"]
            lines.append(f"    {s['active']} active goals, {s['pending']} prior reviews, "
                         f"{s['queued']} queued events, {len(s['gaps'])} source gaps")
        else:
            lines.append("    " + "  ".join(f"{k}={v}" for k, v in data.items()))
    return "\n".join(lines) or "No pending reviews."


def replay(db, args):
    key = (args.project, args.name)
    g = db.execute("SELECT * FROM goals WHERE project=? AND name=?", key).fetchone()
    require(g and g["kind"] != "timer", "expected an event goal")
    samples = db.execute("""SELECT delivered,feedback FROM outbox WHERE project=? AND goal=?
                            ORDER BY delivered,id""", key).fetchall()
    report = agent_replay.evaluate(samples, g["cooldown"], args.cooldown)
    report["applied"] = False
    if args.apply:
        require(args.cooldown is not None and args.cooldown == report["recommended_seconds"] and
                g["state"] == "active" and g["previous"] is None,
                "specify a replay-supported change for an active, untuned goal")
        db.execute("UPDATE goals SET previous=cooldown,cooldown=? WHERE project=? AND name=?",
                   (args.cooldown, *key))
        report["applied"] = True
    return report
