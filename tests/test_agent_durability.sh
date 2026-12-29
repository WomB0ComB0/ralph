#!/usr/bin/env bash
# Inject time and process failure below the CLI without production test flags.
set -euo pipefail
R=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
export XDG_STATE_HOME="$work/state" HOME=$work
mkdir project
python3 -IB - "$R/lib" <<'PY'
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import agent
import agent_store as store

passed = 0
now = 1797000000
def check(value):
    global passed
    assert value
    passed += 1

def cmd(*args):
    return agent.execute([*map(str, args), '--project', 'app'], now=now)

def deny(*args):
    try:
        cmd(*args)
    except ValueError:
        check(True)
        return
    raise AssertionError(args)

agent.execute(['project', 'add', 'app', str(Path('project').absolute()), '--sources', 'runs'], now=now)
cmd('goal', 'add', 'timer', '--title', 'Morning overview', '--every', 86400, '--limit', 3, '--ttl', 86400*200)
check(cmd('tick')['delivered'] == 0)
now += 86400*60 + 5
check(cmd('tick')['delivered'] == 1)
check(cmd('tick')['delivered'] == 0)
check(cmd('goal', 'list')[0]['due'] == 1797000000 + 86400*61)
cmd('goal', 'pause', 'timer')
now += 86400
check(cmd('tick')['delivered'] == 0)
cmd('goal', 'resume', 'timer')
check(cmd('tick')['delivered'] == 1)
cmd('goal', 'cancel', 'timer')
cmd('goal', 'add', 'test', '--on', 'manual.change', '--title', 'Check preferences', '--cooldown', 0,
    '--limit', 20, '--ttl', 86400*100, '--context', 'pref')
cmd('fact', 'set', 'pref', 'local', '--ttl', 3)
cmd('emit', 'manual.change', '--id', 'first')
# Terminate the worker after its first insert, before commit.
pid = os.fork()
if pid == 0:
    def crash(*args, **kwargs):
        original(*args, **kwargs)
        os._exit(48)
    original = store.deliver
    with patch.object(store, 'deliver', crash):
        cmd('tick')
    os._exit(49)
check(os.waitpid(pid, 0)[1] == 48*256)
check(cmd('outbox') == [] and cmd('inbox')[0]['processed'] is None)
check(cmd('tick')['delivered'] == 1 and cmd('tick')['delivered'] == 0)
check(cmd('outbox')[0]['context']['value'] == 'local')
now += 3
check(cmd('outbox')[0]['context'] is None)
cmd('ack', cmd('outbox')[0]['id'], '--feedback', 'useful')
for i in range(2):
    now += 1
    cmd('emit', 'manual.change', '--id', str(i))
    cmd('tick')
    cmd('ack', cmd('outbox')[0]['id'], '--feedback', 'noise')
check(cmd('replay', 'test', '--cooldown', 60)['recommended_seconds'] == 60)
deny('replay', 'test', '--apply')
check(cmd('replay', 'test', '--cooldown', 60, '--apply')['applied'])
now += 20
cmd('emit', 'manual.change', '--id', 'next')
check(cmd('tick')['delivered'] == 0)
check(cmd('stats')['suppressed'] >= 1)
check(cmd('goal', 'rollback', 'test')['cooldown'] == 0)
deny('goal', 'rollback', 'test')
cmd('emit', 'manual.change', '--id', 'again')
check(cmd('tick')['delivered'] == 1)
deny('replay', 'test', '--cooldown', 300, '--apply')
now += 86400*101
check(cmd('tick')['delivered'] == 0 and cmd('outbox') == [])
deny('goal', 'resume', 'test')
check(cmd('stats')['expired'] == 1)
now -= 86400
deny('tick')
now += 86400
# A gap in one source schedules a retry without blocking timers.
cmd('goal', 'add', 'once', '--after', 0, '--title', 'Time to review')
with patch.object(store.agent_sources, 'collect', return_value=([], ['runs'])) as collect:
    check(cmd('tick')['delivered'] == 1)
    first = collect.call_count
    check(cmd('tick')['gaps'] == ['runs'] and collect.call_count == first)
    now += 61
    check(cmd('tick')['gaps'] == ['runs'] and collect.call_count == first + 1)
now += 3600
check(cmd('tick')['gaps'] == ['runs'])
check(cmd('stats')['sources']['runs']['retry_at'] > now)
Path('project/.ralph/runs').mkdir(parents=True)
now += 3600
check(cmd('tick')['gaps'] == [])
check(cmd('stats')['sources']['runs']['last_complete'] == now)

# A live writer wins. Another caller defers without altering the inbox.
with sqlite3.connect(Path('state/ralph/agent/state.sqlite3')) as db:
    db.execute('BEGIN IMMEDIATE')
    try:
        cmd('emit', 'manual.change', '--id', 'locked')
    except sqlite3.OperationalError as exc:
        check('locked' in str(exc))
    else:
        raise AssertionError('concurrent write')
check(cmd('emit', 'manual.change', '--id', 'locked')['accepted'])
print(f'TOTAL: {passed} passed, 0 failed')
PY
