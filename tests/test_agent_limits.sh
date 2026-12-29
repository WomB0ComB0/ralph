#!/usr/bin/env bash
set -euo pipefail
R=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
export XDG_STATE_HOME="$work/state" HOME="$work"
mkdir a b
python3 -IB - "$R/lib" <<'PY'
from contextlib import closing
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
import agent
import agent_store as store

passed = 0
now = 1800000000

def check(test):
    global passed
    assert test
    passed += 1

def cmd(*args):
    return agent.execute([str(a) for a in args], now=now)

def a(*args):
    return cmd(*args, '--project', 'a')

def deny(*args):
    try:
        a(*args)
    except (ValueError, SystemExit):
        check(True)
    else:
        raise AssertionError(args)

for p in ('a', 'b'):
    cmd('project', 'add', p, Path(p).absolute(), '--sources', 'runs,signals')
check(cmd('project', 'list')[0]['sources'] == ['runs', 'signals'])
deny('fact', 'set', 'one', 'hello', '--project=b')
deny('emit', 'manual.tip', '--id', 'first', '--id', 'second')
deny('goal', 'add', 'title', '--title', 'a', '--title', 'b', '--on', 'manual.check')
deny('goal', 'add', 'title', '--title', 'a', '--on', 'manual.check', '--on', 'manual.unsafe')
check(cmd('fact', 'list', '--project', 'b') == [])
a('goal', 'add', 'retire', '--title', 'Retire', '--after', 0)
deny('goal', 'forget', 'retire', '--apply')
a('tick')
a('goal', 'complete', 'retire')
deny('goal', 'forget', 'retire')
check(a('goal', 'forget', 'retire', '--apply')['forgotten'] == 'retire')
check(a('stats')['delivered'] == 0)
check(a('goal', 'add', 'retire', '--title', 'New use', '--after', 0)['state'] == 'active')

# A saturated queue must neither drop pending work nor deliver a partial group.
store.MAX_PENDING = 3
a('goal', 'add', 'x', '--on', 'manual.alert', '--title', 'X', '--cooldown', 0)
a('goal', 'add', 'y', '--on', 'manual.alert', '--title', 'Y', '--cooldown', 0)
for i in range(3):
    a('emit', 'manual.alert', '--id', str(i))
try:
    a('emit', 'manual.alert', '--id', 'overflow')
except store.Deferred:
    check(a('stats')['queued'] == 3)
else:
    raise AssertionError("inbox overflow")
result = a('tick')
check(result['blocked'] and result['delivered'] == 3 and result['queued'] == 2)
first = a('outbox')
a('ack', first[0]['id'], '--feedback', 'useful')
check(a('tick')['blocked'] and a('stats')['pending'] == 2)
a('ack', first[1]['id'], '--feedback', 'useful')
check(a('tick')['delivered'] == 2 and a('stats')['queued'] == 1)
store.MAX_PENDING = 1024
check(a('tick')['delivered'] == 2 and a('stats')['queued'] == 0)
check(len({c['id'] for c in a('outbox')}) == 5)

# A changing source is isolated from manual traffic and retention pressure.
store.HISTORY = 8
run = Path('.ralph/runs/20261228T101010-1')
for p in ('a', 'b'):
    target = Path(p)/run
    target.mkdir(parents=True)
    (target/'run.json').write_text('{"run_id":"20261228T101010-1","schema_version":1,'
                                  '"status":"failed","phase":"terminal"}')
    cmd('goal', 'add', 'failed', '--on', 'run.failed', '--title', 'Check failure', '--cooldown', 0,
        '--project', p)
    check(cmd('tick', '--project', p)['delivered'] == 1)
check(cmd('digest', '--project', 'a', '--project', 'b')['shared_kinds'] == {'run.failed': {'a': 1, 'b': 1}})
for i in range(12):
    now += 1
    a('emit', 'manual.private' + str(i), '--id', 'k' + str(i))
    check(a('tick')['delivered'] == 0)
a('goal', 'add', 'bounded', '--title', 'Brief', '--after', 0)
check(a('tick')['delivered'] == 1)
card = a('outbox')[-1]
check(len(str(card['evidence'])) < 1024 and 'manual.private' not in str(card))
check(len(a('inbox')) <= 8)
check(a('stats')['pending'] == 7)
for p in ('a', 'b'):
    signals = Path(p)/'.ralph/artifacts/signals'
    signals.mkdir(parents=True)
    (signals/'shared.json').write_text('{"schema_version":1,"status":"open","theme_key":"shared",'
        '"severity":"medium","frequency":3,"regressed":false}')
    cmd('emit', 'manual.private', '--project', p, '--id', 'secret-event')
    cmd('tick', '--project', p)
cross = cmd('digest', '--project', 'a', '--project', 'b')
check(len(cross['shared_signal_refs']) == 1)
check(list(cross['shared_signal_refs'].values()) == [['a', 'b']])
check('manual.private' not in str(cross) and 'shared.json' not in str(cross))
cmd('project', 'revoke', 'a')
check(cmd('project', 'forget', 'a', '--apply')['forgotten'] == 'a')
check(len(cmd('project', 'list')) == 1 and cmd('stats', '--project', 'b')['pending'] == 1)
with closing(store.connect()) as db:
    check(not db.execute('PRAGMA foreign_key_check').fetchall())
    check(db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok')
print(f'TOTAL: {passed} passed, 0 failed')
PY
