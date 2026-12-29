"""Operator-owned personal agent coordinator, deliberately independent of project config."""
import argparse
from contextlib import closing
from datetime import datetime, UTC
from functools import lru_cache
import json
import os
from pathlib import Path
import sqlite3
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_store as store
import agent_facts


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **dict(kwargs, allow_abbrev=False))

    def error(self, message):
        # Never echo an unrecognized argument or a sensitive value.
        self.exit(2, "agent: invalid arguments. See ralph agent --help.\n")


def utc(value):
    return int(datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp())


@lru_cache(maxsize=1)
def parser():
    root = Parser(prog="ralph agent", description="Local goals and review queue. Times in UTC, durations in seconds.")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="keep a foreground local worker ready for the Linux C client")

    def scoped(group, name, help_text=None):
        cmd = group.add_parser(name, help=help_text)
        cmd.add_argument("--project", required=True)
        return cmd

    projects = commands.add_parser("project", help="manage operator grants").add_subparsers(
        dest="action", required=True)
    projects.add_parser("list")
    add = projects.add_parser("add")
    add.add_argument("name")
    add.add_argument("path", help="absolute path to a trusted project directory")
    add.add_argument("--sources", default="none", help="comma-separated runs,signals,cti or none")
    projects.add_parser("revoke").add_argument("name")
    forget = projects.add_parser("forget")
    forget.add_argument("name")
    forget.add_argument("--apply", action="store_true")

    goals = commands.add_parser("goal", help="register and manage intentions").add_subparsers(
        dest="action", required=True)
    scoped(goals, "list")
    retire = scoped(goals, "forget", "remove a closed goal and its history")
    retire.add_argument("name")
    retire.add_argument("--apply", action="store_true")
    for action in ("pause", "resume", "cancel", "complete", "rollback"):
        scoped(goals, action).add_argument("name")
    goal = scoped(goals, "add")
    goal.add_argument("name")
    goal.add_argument("--title", required=True, help="local review instruction, never executed")
    when = goal.add_mutually_exclusive_group(required=True)
    when.add_argument("--on", help=", ".join(sorted(store.agent_sources.KINDS)) + " or manual.NAME")
    when.add_argument("--after", type=int, help="one reminder in N seconds")
    when.add_argument("--at", type=utc, help="one reminder at YYYY-MM-DDTHH:MM:SSZ")
    when.add_argument("--every", type=int, help="periodic review, minimum 60 seconds")
    goal.add_argument("--cooldown", type=int, help="minimum seconds between event reminders (default 86400)")
    goal.add_argument("--limit", type=int, help="maximum reminders (default 3 for events, 90 for intervals)")
    goal.add_argument("--ttl", type=int, default=90*store.DAY, help="goal lifetime in seconds (default 90 days)")
    goal.add_argument("--context", help="optional project fact key")
    agent_facts.register(commands.add_parser("fact", help="versioned operator notes"))

    emit = scoped(commands, "emit", "queue an idempotent manual event")
    emit.add_argument("kind", help="manual.NAME")
    emit.add_argument("--id", required=True, help="unique event ID within project")
    scoped(commands, "tick", "collect and process one bounded batch").add_argument(
        "--once", action="store_true", help="single pass (default)")
    scoped(commands, "inbox", "inspect the latest 100 observations")
    scoped(commands, "outbox", "show up to 100 pending local reviews").add_argument(
        "--text", action="store_true", help="plain terminal view")
    scoped(commands, "stats", "inspect deliveries, coverage and feedback")
    ack = scoped(commands, "ack", "label a reminder, leaving its goal unchanged")
    ack.add_argument("id", type=int)
    ack.add_argument("--feedback", choices=("useful", "noise"), required=True)
    replay = scoped(commands, "replay", "compare event cooldowns against delivered reminders")
    replay.add_argument("name")
    replay.add_argument("--cooldown", type=int)
    replay.add_argument("--apply", action="store_true")
    digest = commands.add_parser("digest", help="compare explicitly named projects without sharing notes")
    digest.add_argument("--project", action="append", required=True)
    return root


def digest(db, names, now):
    store.require(2 <= len(names) <= 32 and len(names) == len(set(names)), "select distinct projects")
    projects, shared, signals = {}, {}, {}
    for name in names:
        store.project(db, name)
        store.expire(db, name, now)
        summary = store.stats(db, name)
        projects[name] = {k: v for k, v in summary.items() if k != "events"}
        for kind, count in summary["events"].items():
            if kind in store.agent_sources.KINDS:
                shared.setdefault(kind, {})[name] = count
        # A signal's opaque ref is derived from its relative path, which encodes
        # the normalized Ralph theme. No signal text or operator notes cross scopes.
        rows = db.execute("SELECT evidence FROM events WHERE project=? AND kind IN "
                          "('signal.open','signal.regressed')", (name,))
        for ref in {json.loads(row[0])["ref"] for row in rows}:
            signals.setdefault(ref, []).append(name)
    return {"projects": projects, "shared_kinds": {k: v for k, v in shared.items() if len(v) > 1},
            "shared_signal_refs": {k: v for k, v in signals.items() if len(v) > 1}}


def execute(argv, now=None):
    args = parser().parse_args(argv)
    command = args.command
    store.require(command != "serve", "cannot start a nested worker")
    # argparse normally takes the last value. Never silently change a capability
    # or destination when a caller accidentally passed two different flags.
    options = [a.partition("=")[0] for a in argv if a.startswith("--")
               and not (command == "digest" and a.partition("=")[0] == "--project")]
    store.require(len(options) == len(set(options)), "repeated option")
    os.umask(0o077)
    with closing(store.connect()) as db:
        if command == "tick":
            with store.transaction(db, now) as stamp:
                added = store.ingest(db, args.project, stamp)
            with store.transaction(db, now) as stamp:
                return dict(added=added, **store.dispatch(db, args.project, stamp))
        with store.transaction(db, now) as stamp:
            if command == "project":
                return store.register(db, args)
            if command == "digest":
                return digest(db, args.project, stamp)
            name = args.project
            store.project(db, name)
            store.expire(db, name, stamp)
            if command == "goal":
                return store.goal(db, args, stamp)
            if command == "fact":
                return agent_facts.run(db, args, stamp)
            if command == "emit":
                return store.emit(db, args, stamp)
            if command == "inbox":
                return [dict(r, evidence=json.loads(r["evidence"])) for r in db.execute(
                    """SELECT seq,kind,observed,evidence,processed,suppressed FROM events
                       WHERE project=? ORDER BY seq DESC LIMIT 100""", (name,))]
            if command == "outbox":
                cards = store.outbox(db, name, stamp)
                return store.render(cards) if args.text else cards
            if command == "ack":
                result = db.execute("""UPDATE outbox SET feedback=? WHERE project=? AND id=?
                                       AND withdrawn IS NULL AND (feedback IS NULL OR feedback=?)""",
                                    (args.feedback, name, args.id, args.feedback))
                store.require(result.rowcount == 1, "unknown, withdrawn or already labelled reminder")
                return {"acknowledged": args.id}
            if command == "replay":
                return store.replay(db, args)
            if command == "stats":
                summary = store.stats(db, name)
                summary["sources"] = {r["source"]: dict(r) for r in db.execute(
                    "SELECT source,failures,retry_at,last_complete,cursor FROM sources WHERE project=?",
                    (name,))}
                return summary
            raise ValueError("unknown command")


def main(argv=None):
    try:
        if argv is None:
            argv = sys.argv[1:]
            if argv[:1] == ["serve"]:
                parser().parse_args(argv)
                from agent_worker import serve
                return serve(main)
        result = execute(argv)
        print(result if isinstance(result, str) else json.dumps(result, sort_keys=True, allow_nan=False))
        return 75 if isinstance(result, dict) and result.get("blocked") else 0
    except store.Deferred:
        print("agent: inbox full, drain with tick", file=sys.stderr)
        return 75
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            print("agent: state busy, retry later", file=sys.stderr)
            return 75
        print("agent: state unavailable", file=sys.stderr)
    except (UnicodeError, sqlite3.Error, OSError, OverflowError, RuntimeError):
        print("agent: unsafe input or unavailable state", file=sys.stderr)
    except ValueError as exc:
        print(f"agent: {exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
