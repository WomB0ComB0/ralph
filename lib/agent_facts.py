"""Versioned operator notes. Facts provide context only and confer no authority."""
import re

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    project TEXT NOT NULL REFERENCES projects(name) ON DELETE CASCADE,
    key TEXT NOT NULL,
    version INTEGER NOT NULL,
    value TEXT NOT NULL,
    valid_from INTEGER NOT NULL,
    valid_until INTEGER,
    state TEXT NOT NULL CHECK (state IN ('active','superseded','revoked','expired')),
    PRIMARY KEY (project, key, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS current_fact ON facts(project,key) WHERE state='active';
"""

MAX_KEYS = 128
MAX_VERSIONS = 32
_CREDENTIAL = r"(?:password|passwd|secret|token|api[_-]?key|access[_-]?token)"
# Reject common accidental credential pastes. Operator notes are not a secret store.
_SECRET = re.compile(
    _CREDENTIAL + r"\s*[:=]|\bbearer\s+\S|://[^/\s]+@|-----BEGIN .*PRIVATE KEY|"
    r"\b(?:gh[pousr]_|github_pat_|glpat-|xox[baprs]-|sk-[\w-]{8}|"
    r"AKIA[A-Z0-9]{16}|AIza[\w-]{20}|eyJ[\w-]{5,}\.[\w-]+\.)", re.I | re.ASCII)


def validate_text(value):
    if (not isinstance(value, str) or not value.strip() or not value.isprintable()
            or len(value.encode()) > 512 or _SECRET.search(value)):
        raise ValueError("expected short, printable, non-sensitive text")
    return value


def validate_key(key):
    if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", validate_text(key))
            or re.fullmatch(_CREDENTIAL, key, re.I)):
        raise ValueError("invalid fact key")
    return key


def register(parser):
    subs = parser.add_subparsers(dest="fact_command", required=True)
    for action in ("set", "get", "list", "history", "revoke"):
        cmd = subs.add_parser(action, allow_abbrev=False)
        cmd.add_argument("--project", required=True)
        if action != "list":
            cmd.add_argument("key")
        if action == "set":
            cmd.add_argument("value", help="operator-authored note, never a secret")
            cmd.add_argument("--ttl", type=int, help="lifetime in seconds, at most 365 days")


def _record(row, now):
    item = dict(row)
    end = item["valid_until"]
    if item["state"] == "active" and end is not None and end <= now:
        item["state"] = "expired"
    return item


def _latest(db, project, key, now):
    # Selecting by version before checking time avoids resurrecting older notes.
    row = db.execute("SELECT * FROM facts WHERE project=? AND key=? "
                     "ORDER BY version DESC LIMIT 1", (project, validate_key(key))).fetchone()
    return _record(row, now) if row else None


def lookup(db, project, key, now):
    current = _latest(db, project, key, now)
    if current and current["state"] == "active" and current["valid_from"] <= now:
        return current
    return None


def run(db, args, now):
    """Mutate only inside the caller's transaction. Intervals are [from, until)."""
    project, action = args.project, args.fact_command
    if action == "list":
        return [dict(row) for row in db.execute(
            "SELECT * FROM facts WHERE project=? AND state='active' AND valid_from<=? "
            "AND (valid_until IS NULL OR valid_until>?) ORDER BY key", (project, now, now))]

    key = validate_key(args.key)
    pair = (project, key)
    if action == "history":
        return [_record(row, now) for row in db.execute(
            "SELECT * FROM facts WHERE project=? AND key=? ORDER BY version DESC", pair)]
    current = _latest(db, project, key, now)
    if not current and action != "set":
        raise ValueError("unknown fact")
    if current and (current["valid_from"] > now or
                    (current["state"] != "active" and current["valid_until"] > now)):
        raise ValueError("fact timestamp is in the future")

    if action == "get":
        if current["state"] != "active":
            raise ValueError("fact is inactive")
        return current

    version = current["version"] if current else 0
    if action == "set":
        value = validate_text(args.value)
        if args.ttl is not None and not 1 <= args.ttl <= 31536000:
            raise ValueError("invalid fact lifetime")
        end = now + args.ttl if args.ttl else None
        if current and current["state"] == "active" and (value, end) == (
                current["value"], current["valid_until"]):
            return current
        if not current and db.execute(
                "SELECT count(DISTINCT key) FROM facts WHERE project=?", (project,)
        ).fetchone()[0] >= MAX_KEYS:
            raise ValueError("project fact key limit reached")
    elif action != "revoke":
        raise ValueError("unknown fact operation")

    if current and current["state"] != "revoked":
        # Persist an observed expiry on mutation without extending the original TTL.
        state = "revoked" if action == "revoke" else "superseded"
        until = now
        if current["state"] == "expired":
            state, until = "expired", current["valid_until"]
        db.execute("UPDATE facts SET state=?, valid_until=? "
                   "WHERE project=? AND key=? AND version=?", (state, until, *pair, version))
    if action == "set":
        db.execute("INSERT INTO facts VALUES (?,?,?,?,?,?,'active')",
                   (*pair, version + 1, value, now, end))
        db.execute("DELETE FROM facts WHERE project=? AND key=? AND version<=?",
                   (*pair, version + 1 - MAX_VERSIONS))
    return _latest(db, project, key, now)
