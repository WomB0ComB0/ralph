#!/usr/bin/env bash
# Exercise the optional native path without installing it or using operator state.
set -euo pipefail
if [[ $(uname -s) != Linux || ! -e /proc/self/exe ]] || ! command -v "${CC:-cc}" >/dev/null; then
    echo "SKIP: native worker tests require Linux with /proc and a C compiler"
    echo "TOTAL: 0 passed, 0 failed"
    exit 0
fi
R=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d /tmp/ralph-worker.XXXXXXXX)
trap 'rm -rf "$work"' EXIT
cd "$work"
export HOME="$work/home" XDG_STATE_HOME="$work/state"
mkdir -p "$HOME" demo app/{lib,native,scripts} bin
cp "$R/ralph.sh" app/
cp "$R"/lib/agent*.py app/lib/
cp "$R/scripts/build-agent-client" app/scripts/
cp "$R/native/ralph_fast.c" app/native/
(cd app && ./scripts/build-agent-client)
ln -s ../app/lib/ralph-fast bin/ralph
echo 'touch CONFIG_EXECUTED' > .ralphrc
printf '%s\n' '#!/bin/sh' 'touch PYTHON_STARTED' 'exit 93' > bin/python3
chmod +x bin/python3

python3 -IB - <<'PY'
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import time

passed = 0
shell, native, link = 'app/ralph.sh', 'app/lib/ralph-fast', 'bin/ralph'
address = Path(os.environ['XDG_STATE_HOME']) / 'ralph/agent/worker.fifo'
warm = dict(os.environ, PATH=str(Path('bin').absolute()) + ':' + os.environ['PATH'])

def check(ok, description):
    global passed
    assert ok, 'FAIL: ' + description
    passed += 1

def run(*args, cli=shell, env=warm, rc=0):
    result = subprocess.run([cli, 'agent', *args], env=env, capture_output=True,
                            text=True, timeout=10)
    assert result.returncode == rc, ('FAIL', cli, args, result.returncode, result.stderr[:200])
    assert 'Traceback' not in result.stderr and 'unsafe-payload' not in result.stderr
    return result.stdout, result.stderr

def project(*args, **options):
    return json.loads(run(*args, '--project', 'demo', **options)[0])

def launch():
    worker = subprocess.Popen([shell, 'agent', 'serve'], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True)
    if not select.select([worker.stdout], [], [], 10)[0] or worker.stdout.readline() != 'ready\n':
        worker.kill()
        raise AssertionError(('FAIL: worker startup', worker.communicate()[1][:200]))
    return worker

def burst(worker):
    # Pause the consumer until more than a pipeful of native clients are ready.
    fd = os.open(address, os.O_WRONLY | os.O_NONBLOCK)
    try:
        capacity = fcntl.fcntl(fd, fcntl.F_SETPIPE_SZ, 4096)
    finally:
        os.close(fd)
    count = capacity // 4096 + 4
    with ThreadPoolExecutor(count) as pool:
        worker.send_signal(signal.SIGSTOP)
        try:
            jobs = [pool.submit(project, 'emit', 'manual.note', '--id', 'same', cli=native)
                    for _ in range(count)]
            deadline = time.monotonic() + 2
            while len(list(address.parent.glob('reply.*'))) < count:
                if any(job.done() for job in jobs) or time.monotonic() > deadline:
                    break
                time.sleep(0.005)
        finally:
            worker.send_signal(signal.SIGCONT)
        return [job.result() for job in jobs]

# Cold calls use the original CLI and never autostart a background service.
help_text = run('--help', env=None)
bad = ('emit', 'manual.note', '--id', 'unsafe-payload', '--command', 'sh')
error = run(*bad, env=None, rc=2)
check('usage:' in help_text[0] and error[1] and not error[0], 'cold CLI')
check(json.loads(run('project', 'list', cli=link, env=None)[0]) == [], 'cold symlink')
check(not address.exists(), 'no implicit worker')

worker = launch()
try:
    check(address.is_fifo() and address.stat().st_mode & 0o777 == 0o600, 'private FIFO')
    inode = address.stat().st_ino
    second = subprocess.run([shell, 'agent', 'serve'], capture_output=True, timeout=5)
    check(second.returncode != 0 and address.stat().st_ino == inode, 'singleton preserved')
    check(run('--help') == help_text, 'warm help output')
    check(run(*bad, cli=native, rc=2) == error, 'warm error output')
    check(json.loads(run('project', 'add', 'demo', str(Path('demo').absolute()), cli=link)[0])
          == {'name': 'demo', 'sources': []}, 'grant via symlink')

    worker.kill()
    stdout, stderr = worker.communicate(timeout=5)
    check('unsafe-payload' not in stdout + stderr and 'Traceback' not in stderr, 'no payload echo')
    check(address.is_fifo(), 'abrupt exit left a stale FIFO')
    check(json.loads(run('project', 'list', env=None)[0])[0]['name'] == 'demo', 'stale fallback')
    worker = launch()
    check(json.loads(run('project', 'list')[0])[0]['name'] == 'demo', 'FIFO recovery')
    for directory in (address.parent, address.parent.parent, address.parent.parent.parent):
        mode = directory.stat().st_mode & 0o777
        directory.chmod(0o777)
        try:
            run('project', 'revoke', 'demo', cli=native, rc=2)
        finally:
            directory.chmod(mode)
    if os.geteuid() == 0:
        os.chown(address.parent, 1, -1)
        try:
            run('project', 'revoke', 'demo', cli=native, rc=2)
        finally:
            os.chown(address.parent, 0, -1)
    check(not json.loads(run('project', 'list')[0])[0]['revoked'], 'unsafe state denied')

    title = 'Review café $(touch EXECUTED)'
    project('fact', 'set', 'owner', 'Local operator')
    project('goal', 'add', 'note', '--title', title, '--on', 'manual.note', '--context', 'owner')
    # A rejected write returns EX_TEMPFAIL. Only callers decide when to retry.
    with sqlite3.connect(address.with_name('state.sqlite3')) as db:
        db.execute('BEGIN IMMEDIATE')
        out, err = run('emit', 'manual.note', '--id', 'same', '--project', 'demo', cli=native, rc=75)
        check(not out and 'busy' in err, 'state busy propagated')
    db.close()
    check(project('inbox') == [], 'busy request not replayed')
    events = burst(worker)
    with ThreadPoolExecutor(3) as pool:
        ticks = list(pool.map(lambda cli: project('tick', '--once', cli=cli), (native, shell, link)))
    check(sum(e['accepted'] for e in events) == 1, 'one event on concurrent retries')
    check(sum(t['delivered'] for t in ticks) == 1, 'one delivery on concurrent ticks')
    check(not list(address.parent.glob('reply.*')), 'no abandoned reply pipes')
    cards = project('outbox')
    check(len(cards) == 1 and cards[0]['context']['value'] == 'Local operator', 'context')
    check(title in run('outbox', '--text', '--project', 'demo')[0], 'literal UTF-8 text')
    project('fact', 'revoke', 'owner')
    check(project('outbox')[0]['context'] is None, 'revoked context immediately hidden')
    # Non-ASCII values expand in JSON, overflowing a 64 KiB response pipe.
    expected = {f'note{i}': '界' * 165 + str(i) for i in range(64)}
    for key, value in expected.items():
        project('fact', 'set', key, value, cli=native)
    reply, _ = run('fact', 'list', '--project', 'demo', cli=native)
    check(len(reply) > 65536 and {n['key']: n['value'] for n in json.loads(reply)} == expected,
          'large response')
    project('goal', 'cancel', 'note')
    check(project('outbox') == [], 'cancel withdraws pending review')
    check(json.loads(run('project', 'revoke', 'demo')[0]) == {'revoked': 'demo'}, 'revoke')
    denied = run('stats', '--project', 'demo', rc=2)
    check(not Path('PYTHON_STARTED').exists(), 'no per-request Python startup')
finally:
    worker.terminate()
    try:
        stdout, stderr = worker.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        worker.kill()
        worker.communicate()
        raise
check(not address.exists(), 'FIFO removed on SIGTERM')
check(worker.returncode == 0 and 'Traceback' not in stderr, 'clean shutdown')
check(run('stats', '--project', 'demo', env=None, rc=2) == denied, 'cold permissions unchanged')
check(json.loads(run('project', 'list', cli=native, env=None)[0])[0]['revoked'], 'cold fallback')
check(not address.exists() and not Path('CONFIG_EXECUTED').exists() and not Path('EXECUTED').exists(),
      'no autostart, project config or shell evaluation')
print(f'TOTAL: {passed} passed, 0 failed')
PY
