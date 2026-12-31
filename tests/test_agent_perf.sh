#!/usr/bin/env bash
# Assert bounded SQLite work and fresh results without wall-clock thresholds.
set -euo pipefail
R=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
export XDG_STATE_HOME="$work/state" HOME="$work"
mkdir -p app/.ralph/runs/one
printf '%s\n' '{"run_id":"one","schema_version":1,"phase":"terminal","status":"completed"}' \
    > app/.ralph/runs/one/run.json
python3 -IB - "$R/lib" <<'PY'
from contextlib import closing
from pathlib import Path
import sys
import json
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import agent
import agent_store as store

passed = 0
now = 1800000000

def check(test):
    global passed
    assert test, f"FAIL assertion {passed + 1}"
    passed += 1

def cmd(*args):
    return agent.execute([*map(str, args), '--project', 'app'], now=now)

agent.execute(['project', 'add', 'app', str(Path('app').absolute()), '--sources', 'runs'], now=now)
cmd('goal', 'add', 'review', '--title', 'Review', '--on', 'manual.note', '--cooldown', 0,
    '--limit', 10000, '--context', 'note')
note = cmd('fact', 'set', 'note', 'Original')
check(cmd('tick')['added'] == 1)
now += 1
size = store.HISTORY
with closing(store.connect()) as db, store.transaction(db, now):
    # Simulate a v1 database already at both retention caps.
    db.executemany("""INSERT INTO events(project,uid,kind,observed,evidence,seen,processed)
                      VALUES('app',?,'manual.note',?,'{}',?,?)""",
                   ((str(i), now-1, now-1, now-1) for i in range(size-1)))
    db.executemany("""INSERT INTO outbox(project,goal,kind,receipt,delivered,evidence,feedback)
                      VALUES('app','review','manual.note',?,?,'{}','useful')""",
                   ((str(i), now-1) for i in range(size)))
    for index in ('event_history', 'delivery_history', 'inbox'):
        db.execute('DROP INDEX IF EXISTS ' + index)

check(cmd('tick')['delivered'] == 0)
with closing(store.connect()) as db:
    check(db.execute('PRAGMA synchronous').fetchone()[0] == 2)
    check(db.execute('PRAGMA user_version').fetchone()[0] == 1)
    # Leave plenty of room for two linear index walks, but no history sorts.
    steps = []
    db.set_progress_handler(lambda: steps.append(1), 1000)
    with patch.object(store, 'stats', wraps=store.stats) as stats:
        with store.transaction(db, now):
            check(store.ingest(db, 'app', now) == 0)
        with store.transaction(db, now):
            check(store.dispatch(db, 'app', now) == dict(delivered=0, queued=0, blocked=False, gaps=[]))
        check(stats.call_count == 0)
    db.set_progress_handler(None, 0)
    check(len(steps) < 80)
    check(db.total_changes == 0)

# One snapshot for all due timers, before any delivery or pruning.
for name in ('first', 'second'):
    cmd('goal', 'add', name, '--title', name, '--after', 0)
for i in range(4):
    cmd('emit', 'manual.note', '--id', i)
with patch.object(store, 'stats', wraps=store.stats) as stats:
    check(cmd('tick')['delivered'] == 6 and stats.call_count == 1)
with patch.object(store.facts, 'lookup', wraps=store.facts.lookup) as lookup:
    cards = cmd('outbox')
    check(lookup.call_count <= 1 and all(c['context'] == note for c in cards[2:]))
snapshot = cards[0]['evidence']['snapshot']
check(snapshot == cards[1]['evidence']['snapshot'])
check(snapshot['queued'] == 4 and snapshot['pending'] == 0 and snapshot['useful'] == size)
check(snapshot['events'] == {'manual': size + 3, 'run.completed': 1})
cmd('fact', 'set', 'note', 'Replacement')
check(all(c['context'] is None for c in cmd('outbox')))

# Even a tick with no queued work must prune newly acknowledged/withdrawn
# history, retain pending cards, and break tied seen timestamps by sequence.
cmd('ack', cards[3]['id'], '--feedback', 'noise')
cmd('goal', 'cancel', 'first')
check(cmd('tick')['delivered'] == 0)
summary = cmd('stats')
check(summary['pending'] == 4 and summary['delivered'] == size + 4)
check(summary['noise'] == 1 and summary['useful'] == size - 2)
check(summary['events'] == {'manual': size - 1, 'run.completed': 1})
with closing(store.connect()) as db:
    # The oldest event is still observed. Its newer seen time protects it.
    check([r[0] for r in db.execute('SELECT seq FROM events ORDER BY seq LIMIT 2')] == [1, 6])
    check(db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok')
# A bounded page is incomplete until the end of the same listing. It is
# eligible at the next tick, even one second later. Corrupt files still back off.
def add_signal(number):
    key = f"sig-{number:04d}"
    file = folder / (key + ".json")
    file.write_text(json.dumps(dict(schema_version=1, theme_key=key, status="open",
                                    severity="low", frequency=1, regressed=False)))
    return file

folder = Path('more/.ralph/artifacts/signals')
folder.mkdir(parents=True)
agent.execute(['project', 'add', 'more', str(Path('more').absolute()), '--sources', 'signals'], now=now)
def more(command):
    return agent.execute([command, '--project', 'more'], now=now)

def source():
    return more('stats')['sources']['signals']

for i in range(64):
    add_signal(i)
now += 1
check(more('tick')['gaps'] == [] and source()['last_complete'] == now)
# Warm duplicate observations are one identity read and one freshness update.
now += 1
with closing(store.connect()) as db, store.transaction(db, now):
    statements = []
    db.set_trace_callback(statements.append)
    check(store.ingest(db, 'more', now) == 0)
    check(sum('SELECT uid,kind,seen,seq' in x for x in statements) == 1)
    check(sum('UPDATE events SET seen=' in x for x in statements) == 1)
add_signal(64)
now += 1
check(more('tick')['gaps'] == ['signals'])
check(source()['cursor'] == 64 and source()['failures'] == source()['retry_at'] == 0)
with patch.object(store.agent_sources, '_read', wraps=store.agent_sources._read) as reads:
    now += 1
    check(more('tick')['added'] == 1 and reads.call_count == 1)
check(source()['last_complete'] == now and source()['cursor'] == 0)

# A changed listing cannot use the tail of an older listing as a complete scan.
now += 1
check(more('tick')['gaps'] == ['signals'])
add_signal(65)
now += 1
check(more('tick')['gaps'] == ['signals'] and source()['last_complete'] == now - 2)
check(source()['failures'] == 0 and source()['cursor'] == 0)
now += 1
check(more('tick')['gaps'] == ['signals'])
now += 1
check(more('tick')['gaps'] == [] and source()['last_complete'] == now)

bad = add_signal(0)
bad.write_text('{')
now += 1
check(more('tick')['gaps'] == ['signals'] and source()['retry_at'] == now + 60)
add_signal(0)
now += 60
check(more('tick')['gaps'] == ['signals'] and source()['last_complete'] == now - 61)
for i in range(66, 1024):
    add_signal(i)
for page in range(16):
    now += 1
    check(more('tick')['gaps'] == (['signals'] if page < 15 else []))
    check(source()['cursor'] == (page + 1) * 64 % 1024 and source()['failures'] == 0)
check(source()['last_complete'] == now and more('stats')['events']['signal.open'] == 1024)
# The independent listing cap remains a hard coverage gap. Pin it low so the
# fixture stays small; the production cap is far above any real listing.
store.agent_sources._MAX_NAMES = 1024
add_signal(1024)
now += 1
check(more('tick')['gaps'] == ['signals'] and source()['retry_at'] > now)

print(f'TOTAL: {passed} passed, 0 failed')
PY
