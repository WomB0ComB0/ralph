#!/usr/bin/env bash
# Exercise the installed CLI as an operator with no credentials or network.
set -euo pipefail
R=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
export HOME="$work/home" XDG_STATE_HOME="$work/private"
mkdir -p "$HOME" alpha beta "$work/bin"
ln -s "$R/ralph.sh" bin/ralph
echo 'touch CONFIG_EXECUTED' > .ralphrc
echo 'raise SystemExit(99)' > agent_facts.py
export PYTHONPATH=$work
python3 -IB - "$R/lib" <<'PY'
import concurrent.futures
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

passed = 0

def check(test):
    global passed
    assert test
    passed += 1

def cli(*args, rc=0):
    result = subprocess.run(['bin/ralph', 'agent', *map(str, args)], timeout=10,
                            capture_output=True, text=True)
    assert result.returncode == rc, (args, result.returncode, result.stderr[:200])
    if rc:
        assert 'Traceback' not in result.stderr and 'unsafe-payload' not in result.stderr
        return True
    return json.loads(result.stdout)

def a(*args, **kw):
    return cli(*args, '--project', 'alpha', **kw)

def b(*args, **kw):
    return cli(*args, '--project', 'beta', **kw)

def register(name, sources):
    return cli('project', 'add', name, Path(name).absolute(), '--sources', sources)

check(cli('project', 'list') == [])
check(register('alpha', 'runs,signals')['name'] == 'alpha')
check(register('beta', 'none')['name'] == 'beta')
check(cli('project', 'add', 'evil', '/', rc=2))
check(cli('project', 'add', 'alias', Path('alpha').absolute(), rc=2))
check(cli('tick', '--project', 'other', rc=2))
check(cli('tick', rc=2))
check(a('emit', 'run.completed', '--id', 'claim', rc=2))
check(a('emit', 'manual.note', '--id', 'unsafe-payload', '--command', 'sh', rc=2))
check(b('goal', 'add', 'test', '--on', 'signal.open', '--title', 'Disabled', rc=2))
check(a('goal', 'add', 'test', '--on', 'manual.note', '--after', 0, '--title', 'Both', rc=2))
check(a('goal', 'add', 'test', '--every', 0, '--title', 'Spin', rc=2))
check(a('goal', 'add', 'test', '--after', 3, '--ttl', 3, '--title', 'Late', rc=2))
check(a('goal', 'add', 'test', '--on', 'manual.note', '--title', 'line\nbreak', rc=2))
check(a('goal', 'add', 'test', '--on', 'manual.note', '--title', 'ghp_' + 'x'*40, rc=2))
a('emit', 'manual.note', '--id', 'before')
a('fact', 'set', 'owner', 'Local operator')
a('goal', 'add', 'notes', '--on', 'manual.note', '--title', 'Review $(touch EXECUTED)',
  '--context', 'owner', '--cooldown', 0, '--limit', 2)
check(a('tick', '--once')['delivered'] == 0)
with concurrent.futures.ThreadPoolExecutor(4) as pool:
    results = list(pool.map(lambda _:a('emit', 'manual.note', '--id', 'one'), range(6)))
check(sum(r['accepted'] for r in results) == 1)
check(a('emit', 'manual.other', '--id', 'one', rc=2))
check(b('emit', 'manual.note', '--id', 'one')['accepted'])
with concurrent.futures.ThreadPoolExecutor(3) as pool:
    checks = list(pool.map(lambda _:a('tick', '--once'), range(3)))
check(sum(r['delivered'] for r in checks) == 1)
cards = a('outbox')
check(len(cards) == 1 and cards[0]['context']['value'] == 'Local operator')
preview = subprocess.check_output(['bin/ralph', 'agent', 'outbox', '--project', 'alpha', '--text'], text=True)
check('Review $(touch EXECUTED)' in preview and 'Local operator' in preview and 'manual.note' in preview)
check(b('outbox') == [])
check(b('ack', cards[0]['id'], '--feedback', 'useful', rc=2))
a('fact', 'set', 'owner', 'Different operator')
check(a('outbox')[0]['context'] is None)
a('ack', cards[0]['id'], '--feedback', 'useful')
check(a('outbox') == [])
check(a('ack', cards[0]['id'], '--feedback', 'noise', rc=2))
check(a('goal', 'list')[0]['state'] == 'active')
a('goal', 'pause', 'notes')
a('emit', 'manual.note', '--id', 'paused')
a('goal', 'resume', 'notes')
check(a('tick')['delivered'] == 0)
a('emit', 'manual.note', '--id', 'two')
a('emit', 'manual.note', '--id', 'three')
check(a('tick')['delivered'] == 1)
check(a('goal', 'list')[0]['state'] == 'exhausted')
a('fact', 'revoke', 'owner')
check(a('outbox')[0]['context'] is None)
a('goal', 'cancel', 'notes')
check(a('outbox') == [])
check(a('goal', 'resume', 'notes', rc=2))
a('goal', 'add', 'today', '--title', 'Review project', '--after', 0)
check(a('tick')['delivered'] == 1 and a('tick')['delivered'] == 0)
a('goal', 'complete', 'today')
check(a('stats')['completed'] == 1)
check('Local operator' not in str(a('stats')))
check(not Path('EXECUTED').exists() and not Path('CONFIG_EXECUTED').exists())

# Match a real Ralph run manifest and handle source failure without replay storms.
a('goal', 'add', 'stalled', '--title', 'Check previous exit', '--on', 'run.interrupted')
runs = Path('alpha/.ralph/runs')
run = runs/'20261224-102030-12'
run.mkdir(parents=True)
(run/'run.json').write_text(json.dumps(dict(schema_version=1, run_id=run.name,
    status='interrupted', phase='terminal', reason='unclean_exit_detected', secret='unsafe-payload')))
check(a('tick')['delivered'] == 1)
check(a('outbox')[0]['kind'] == 'run.interrupted')
check(a('tick')['delivered'] == 0)
(run/'run.json').write_text('unsafe-payload')
check('runs' in a('tick')['gaps'])
check('runs' in a('tick')['gaps'])
check('unsafe-payload' not in str(a('inbox')))
check(cli('digest', '--project', 'alpha', '--project', 'beta')['projects']['alpha']['pending'] == 1)
check(cli('digest', '--project', 'alpha', '--project', 'unknown', rc=2))
path = Path(os.environ['XDG_STATE_HOME'])/'ralph/agent/state.sqlite3'
check(path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700)
check(b'unsafe-payload' not in path.read_bytes())
Path('alpha').rename('moved')
Path('alpha').mkdir()
check(a('tick', rc=2))
cli('project', 'revoke', 'alpha')
check(a('outbox', rc=2))
check(a('tick', rc=2))
check(b('tick')['delivered'] == 0)
path.rename(path.with_suffix('.bak'))
path.symlink_to(path.with_suffix('.bak'))
check(b('tick', rc=2))
print(f'TOTAL: {passed} passed, 0 failed')
PY
