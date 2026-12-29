#!/bin/bash
# Operator-authored facts are private, versioned data. No providers or network.
set -euo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
python3 -IB - "$R/lib" <<'PY'
import argparse
import contextlib
import io
import sqlite3
import sys

sys.path.insert(0, sys.argv[1])
import agent_facts as facts

db = sqlite3.connect(':memory:', isolation_level=None)
db.row_factory = sqlite3.Row
db.executescript("""
PRAGMA foreign_keys=ON;
CREATE TABLE projects(name TEXT PRIMARY KEY);
INSERT INTO projects VALUES ('one'), ('two');
""" + facts.SCHEMA)
parser = argparse.ArgumentParser()
facts.register(parser)
checks = 0


def check(value):
    global checks
    if not value:
        raise AssertionError(f"FAIL assertion {checks + 1}")
    checks += 1


def run(now, *args, project='one'):
    namespace = parser.parse_args([*args, '--project', project])
    return facts.run(db, namespace, now)


def refuse(*args):
    try:
        run(*args)
    except ValueError:
        check(True)
        return
    raise AssertionError('FAIL unexpectedly accepted invalid fact operation')


db.execute('BEGIN IMMEDIATE')
for args in (['list'], ['set', 'k', 'v'], ['get', 'k'], ['revoke', 'k'], ['history', 'k']):
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            parser.parse_args(args)
        except SystemExit as exc:
            check(exc.code == 2)
        else:
            raise AssertionError('FAIL project scope optional')

check(facts.lookup(db, 'one', 'style', 99) is None)
check(run(99, 'list') == [])
refuse(99, 'get', 'style')
first = run(100, 'set', 'style', 'Detailed')
check(first['version'] == 1 and first['state'] == 'active')
check(run(101, 'set', 'style', 'Detailed') == first)
check(facts.lookup(db, 'two', 'style', 101) is None)
foreign = run(101, 'set', 'style', 'Private', project='two')
check(run(101, 'list', project='two') == [foreign])
second = run(110, 'set', 'style', 'Brief', '--ttl', '20')
check(second['version'] == 2 and second['valid_until'] == 130)
check(run(129, 'get', 'style') == second)
check(run(129, 'history', 'style') == [
    second, dict(first, state='superseded', valid_until=110)])
check(facts.lookup(db, 'one', 'style', 130) is None)
check(run(130, 'list') == [])
refuse(130, 'get', 'style')
third = run(130, 'set', 'style', 'Updated')
check(third['version'] == 3 and third['valid_until'] is None)
check(run(131, 'history', 'style')[1]['state'] == 'expired')
# A clock rollback must never resurrect an expired predecessor of a newer revision.
check(run(129, 'list') == [])
check(facts.lookup(db, 'one', 'style', 129) is None)
check(run(131, 'revoke', 'style')['state'] == 'revoked')
check(facts.lookup(db, 'one', 'style', 132) is None)
check(run(132, 'revoke', 'style')['valid_until'] == 131)
check(run(132, 'history', 'style')[0]['state'] == 'revoked')
check(run(132, 'get', 'style', project='two') == foreign)
check(run(132, 'set', 'style', 'Repeat')['version'] == 4)
check(run(132, 'set', 'style', 'Same second')['version'] == 5)
check(facts.lookup(db, 'one', 'style', 131) is None)
refuse(131, 'set', 'style', 'Stale')
refuse(131, 'revoke', 'style')
check(run(132, 'get', 'style')['value'] == 'Same second')

for key in ('', '.', '../test', 'one/other', 'a b', 'x' * 65):
    refuse(140, 'set', key, 'x')
for value in ('', ' ', 'é' * 257, 'foo\x00', '\x1b[2J', 'two\nlines', '\u202eabc'):
    refuse(140, 'set', 'style', value)
for value in ('token=test', 'Bearer ABC', 'ghp_example', 'sk-proj-test123',
              '-----BEGIN PRIVATE KEY-----', 'https://user:password@example.com'):
    refuse(140, 'set', 'style', value)
for key in ('password', 'api_key', 'ghp_example'):
    refuse(140, 'set', key, 'example')
for ttl in ('0', '-1', '31536001', '999999999999999999999'):
    refuse(140, 'set', 'style', 'changed', '--ttl', ttl)
check(run(140, 'get', 'style')['value'] == 'Same second')

# A fact may contain shell or SQL syntax. It remains data, including on replay.
literal = """$(false)'; DROP TABLE projects; --"""
check(run(141, 'set', 'style', literal)['value'] == literal)
for n in range(40):
    run(150 + n, 'set', 'style', str(n))
history = run(190, 'history', 'style')
check(len(history) == 32 and history[0]['version'] == 46)
check(history[-1]['version'] == 15 and history[-1]['state'] == 'superseded')
for n in range(127):
    run(191, 'set', f'other.{n}', 'active')
refuse(192, 'set', 'overflow', 'extra')
check(len(run(192, 'list')) == 128)
check(run(192, 'set', 'style', 'changed')['version'] == 47)
check(run(192, 'list', project='two') == [foreign])
db.execute("DELETE FROM projects WHERE name='one'")
check(db.execute("SELECT count(*) FROM facts").fetchone()[0] == 1)
db.rollback()
check(run(193, 'list', project='two') == [])
print(f'TOTAL: {checks} passed, 0 failed')
PY
