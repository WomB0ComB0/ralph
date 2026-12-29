"""Private, checkout-scoped coding tasks. Project configuration is not consulted."""
import argparse
from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import shutil
import sqlite3
import stat
import subprocess
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import task_providers as providers
from task_providers import Refused, encode, require, sha


def connect(scope):
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home()/".local/state")
    folder = base/"ralph/tasks"
    require(base.is_absolute() and base.resolve() == base and
            Path.cwd() not in (folder, *folder.parents), "state must be private and outside checkout")
    for part in (base, folder.parent, folder):
        part.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = part.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and not info.st_mode & (0o077 if part == folder else 0o022), "unsafe task directory")
    path = folder/(scope+".sqlite3")
    for tail in ("", "-journal", "-wal", "-shm"):
        try:
            info = Path(str(path)+tail).lstat()
        except FileNotFoundError:
            continue
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and info.st_nlink == 1 and not info.st_mode & 0o077, "unsafe task database")
    db = sqlite3.connect(path, timeout=2, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript("""
        PRAGMA trusted_schema=OFF;
        PRAGMA secure_delete=ON;
        PRAGMA synchronous=FULL;
        PRAGMA max_page_count=8192;
        CREATE TABLE IF NOT EXISTS tasks(
            id TEXT PRIMARY KEY, ticket TEXT UNIQUE, fingerprint TEXT NOT NULL, provider TEXT NOT NULL,
            spec TEXT NOT NULL, prompt TEXT, state TEXT NOT NULL, created INTEGER NOT NULL,
            updated INTEGER NOT NULL, session TEXT, pr INTEGER, head TEXT, patch TEXT, digest TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS sessions ON tasks(lower(session)) WHERE session IS NOT NULL;
        CREATE INDEX IF NOT EXISTS pending ON tasks(provider,state,created);
    """)
    return db


@contextmanager
def worker_lock(db):
    # A separate lock avoids holding a database transaction during a provider call.
    name = db.execute("PRAGMA database_list").fetchone()["file"]
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("another worker owns this checkout") from None
        # No live worker can own either state now. Never replay a lost remote request.
        db.execute("""UPDATE tasks SET state=CASE state WHEN 'dispatching' THEN 'uncertain'
                      ELSE 'failed' END, updated=strftime('%s','now') WHERE state IN ('running','dispatching')""")
        yield
    finally:
        os.close(fd)


def get(db, task_id):
    row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    require(row is not None, "unknown task in this checkout")
    return row


def receipt(row):
    result = {key: row[key] for key in ("id", "provider", "state", "created", "updated",
                                       "pr", "session", "head", "digest") if row[key] is not None}
    spec = json.loads(row["spec"])
    result.update({k: spec[k] for k in ("repo", "base", "commit", "model", "files") if k in spec})
    if row["pr"]:
        result["url"] = f"https://github.com/{spec['repo']}/pull/{row['pr']}"
    return result


def submit(db, args, scope):
    if args.provider == "copilot":
        require(args.repo and args.base and not args.file and args.model is None,
                "copilot needs --repo OWNER/REPO and --base BRANCH")
        spec = providers.target(args.repo, args.base)
    else:
        require(args.model and args.file and args.repo is None and args.base is None,
                "ollama needs --model NAME and at least one --file PATH")
        spec = providers.local(args.model, args.file)
    require(args.key is None or re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", args.key), "invalid task key")
    raw = sys.stdin.buffer.read(8193)
    require(0 < len(raw) <= 8192 and raw.strip(), "provide up to 8192 bytes of task text on stdin")
    text = providers.clean(raw.decode().strip())
    fingerprint = sha(encode([spec, text]))
    ticket = sha(args.key) if args.key else None
    tid = sha(encode([scope, ticket, fingerprint]))[:24]
    db.execute("BEGIN IMMEDIATE")
    with db:
        old = db.execute("SELECT fingerprint FROM tasks WHERE id=?", (tid,)).fetchone()
        if old:
            require(old[0] == fingerprint, "task key already bound to different input")
        else:
            require(not db.execute("SELECT 1 FROM tasks WHERE ticket=?", (ticket,)).fetchone(),
                    "task key already bound to different input")
            require(db.execute("SELECT count(*) FROM tasks").fetchone()[0] < 256,
                    "queue full, forget reviewed receipts explicitly")
            db.execute("""INSERT INTO tasks(id,ticket,fingerprint,provider,spec,prompt,state,created,updated)
                         VALUES(?,?,?,?,?,?,'queued',strftime('%s','now'),strftime('%s','now'))""",
                       (tid, ticket, fingerprint, args.provider, encode(spec), text))
        return receipt(get(db, tid))


def dispatch(db, args):
    with worker_lock(db):
        if args.command == "worker":
            provider = args.provider
            require(provider != "copilot" or args.apply, "remote worker requires --apply")
            queued = db.execute("""SELECT id FROM tasks WHERE provider=? AND state='queued'
                                  ORDER BY created,rowid LIMIT 1""", (provider,)).fetchone()
            if not queued:
                return {"state": "idle"}
            tid = queued["id"]
        else:
            tid = args.id
        row = get(db, tid)
        remote = row["provider"] == "copilot"
        require(not remote or args.apply, "cloud dispatch requires --apply")
        spec = json.loads(row["spec"])
        require(row["state"] == "queued" and row["provider"] == spec["provider"] and
                row["fingerprint"] == sha(encode([spec, row["prompt"]])), "not a pending request")
        if remote:
            require(shutil.which("gh"), "install GitHub CLI with agent-task support")
            providers.target(spec["repo"], spec["base"])
        # The intent is durable before provider I/O. Drop the private prompt at claim time.
        changed = db.execute("""UPDATE tasks SET state=?,prompt=NULL,updated=strftime('%s','now')
                             WHERE id=? AND state='queued' AND fingerprint=?""",
                             ("dispatching" if remote else "running", tid, row["fingerprint"]))
        require(changed.rowcount == 1, "claim conflict")
        try:
            if remote:
                value = providers.create(spec, row["prompt"], tid)
                db.execute("""UPDATE tasks SET session=?,pr=?,state=?,updated=strftime('%s','now')
                             WHERE id=?""", (value.get("session"), value.get("pr"),
                                             "submitted" if value.get("session") else "uncertain", tid))
                require(value.get("session"), "missing session receipt")
            else:
                patch = providers.draft(spec, row["prompt"])
                db.execute("""UPDATE tasks SET patch=?,digest=?,state='patch_ready',updated=strftime('%s','now')
                              WHERE id=?""", (patch, sha(patch), tid))
        except BaseException:
            db.execute("""UPDATE tasks SET state=?,updated=strftime('%s','now')
                          WHERE id=? AND state IN ('dispatching','running')""",
                       ("uncertain" if remote else "failed", tid))
            if remote:
                raise Refused("dispatch uncertain, inspect GitHub and use tasks check ID --session UUID")
            raise
        return receipt(get(db, tid))


def check(db, args):
    row = get(db, args.id)
    if row["state"] == "dispatching":
        # Only a worker that has acquired the lock can recover a lost claim.
        with worker_lock(db):
            row = get(db, args.id)
    require(row["provider"] == "copilot" and row["state"] not in ("queued", "cancelled"),
            "only dispatched cloud tasks can be checked")
    require(not args.session or (row["state"] == "uncertain" and not row["session"]),
            "cannot replace a session")
    # Manual association is only for a missing create receipt. No create on this path.
    if args.session:
        require(not db.execute("SELECT 1 FROM tasks WHERE lower(session)=lower(?)",
                               (args.session,)).fetchone(), "session is already bound")
    data = providers.inspect_session(json.loads(row["spec"]), args.session or row["session"],
                                     row["pr"], adopting=bool(args.session))
    # Poll outside the dispatch lock. A concurrent check or adoption must
    # never be overwritten by a stale response, including a NULL session.
    changed = db.execute("""UPDATE tasks SET session=:session,pr=:pr,state=:state,head=:head,
                          updated=strftime('%s','now') WHERE id=:id AND state=:old_state
                          AND session IS :old_session AND pr IS :old_pr AND head IS :old_head
                          AND fingerprint=:fingerprint AND created=:created""",
                         dict(data, id=args.id, old_state=row["state"], old_session=row["session"],
                              old_pr=row["pr"], old_head=row["head"], fingerprint=row["fingerprint"],
                              created=row["created"]))
    require(changed.rowcount == 1, "task changed while checking, refresh its status")
    return receipt(get(db, args.id))


def handle(db, args, scope):
    if args.command == "submit":
        return submit(db, args, scope)
    if args.command == "list":
        rows = db.execute("""SELECT id,provider,state,created,updated,pr,session,head,digest,spec
                             FROM tasks ORDER BY rowid DESC""")
        return [receipt(row) for row in rows]
    if args.command in ("run", "worker"):
        return dispatch(db, args)
    if args.command == "check":
        return check(db, args)
    if args.command == "cancel":
        changed = db.execute("""UPDATE tasks SET state='cancelled',prompt=NULL,updated=strftime('%s','now')
                              WHERE id=? AND state='queued'""", (args.id,))
        require(changed.rowcount == 1, "only queued tasks can be cancelled here")
    if args.command == "forget":
        with worker_lock(db):
            removed = db.execute("""DELETE FROM tasks WHERE id=? AND state IN
                                 ('failed','cancelled','closed','patch_ready','timed_out','uncertain')""",
                                 (args.id,))
            require(removed.rowcount == 1, "unknown or active task")
            return {"forgotten": args.id}
    row = get(db, args.id)
    if args.command == "diff":
        require(row["state"] == "patch_ready" and sha(row["patch"]) == row["digest"], "no intact patch")
        sys.stdout.buffer.write(row["patch"].encode())
        return None
    return receipt(row)


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **dict(kwargs, allow_abbrev=False))

    def error(self, message):
        self.exit(2, "tasks: invalid arguments. See ralph tasks --help.\n")


def main():
    parser = Parser(prog="ralph tasks", description="Checkout-scoped coding queue. See docs/TASKS.md.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("inventory", help="count files in a local Jules export without reading them").add_argument(
        "directory", type=Path, help="canonical absolute export directory")
    create = commands.add_parser("submit", help="queue a task from stdin without starting a provider")
    create.add_argument("--key", help="optional stable ticket or schedule instance")
    create.add_argument("--repo", help="GitHub OWNER/REPO matching origin")
    create.add_argument("--base", help="remote target branch")
    create.add_argument("--model", help="installed local Ollama model")
    create.add_argument("--file", action="append", help="tracked path at HEAD, repeatable")
    worker = commands.add_parser("worker", help="process at most one queued request of one provider")
    worker.add_argument("--once", action="store_true", help="single pass (default)")
    for sub in (create, worker):
        sub.add_argument("--provider", required=True, choices=("copilot", "ollama"))
    commands.add_parser("list", help="show local receipts, newest first")
    for action, help_text in [
            ("run", "process a queued request by ID"), ("status", "show last recorded state"),
            ("check", "refresh an existing cloud task from GitHub"),
            ("diff", "write a generated patch to stdout"), ("cancel", "withdraw a queued request"),
            ("forget", "remove an inactive receipt and its duplicate guard")]:
        sub = commands.add_parser(action, help=help_text)
        sub.add_argument("id")
        if action == "run":
            sub.add_argument("--apply", action="store_true", help="authorize one hosted submission")
        if action == "forget":
            sub.add_argument("--apply", action="store_true", required=True)
        if action == "check":
            sub.add_argument("--session", help="associate a manually reviewed session after a lost receipt")
    worker.add_argument("--apply", action="store_true", help="authorize one hosted submission")
    args = parser.parse_args()
    flags = [s.partition("=")[0] for s in sys.argv[1:] if s.startswith("--") and s.partition("=")[0] != "--file"]
    require(len(flags) == len(set(flags)), "duplicate option")
    os.umask(0o077)
    if args.command == "inventory":
        from task_inventory import inventory
        print(encode(inventory(args.directory)))
        return
    scope = providers.root()
    with closing(connect(scope)) as db:
        result = handle(db, args, scope)
        if result is not None:
            print(encode(result))


def interrupted(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        main()
    except Refused as exc:
        sys.exit(f"tasks: {exc}")
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError,
            RuntimeError, subprocess.SubprocessError, sqlite3.Error):
        sys.exit("tasks: invalid input, unavailable provider or inaccessible state")
