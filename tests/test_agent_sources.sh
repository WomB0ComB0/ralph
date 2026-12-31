#!/bin/bash
# Use the real Ralph writers and hostile local files, never a model or service.
set -euo pipefail
R=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export PROJECT_DIR="$work/project" RUN_ID=20261228T072233-125-81 VERBOSE=false
export _RALPH_DIR="$PROJECT_DIR/.ralph"
export RUN_DIR="$_RALPH_DIR/runs/$RUN_ID" SIGNAL_DIR="$_RALPH_DIR/artifacts/signals"
mkdir -p "$RUN_DIR" "$SIGNAL_DIR"
cd "$work"
(
    # shellcheck source=../lib/utils.sh
    source "$R/lib/utils.sh"
    # shellcheck source=../lib/run_manifest.sh
    source "$R/lib/run_manifest.sh"
    # shellcheck source=../lib/signals.sh
    source "$R/lib/signals.sh"
    init_run_manifest
    set_run_outcome interrupted signal_term
    finalize_run_manifest 143
    ln -s "$RUN_DIR" "$_RALPH_DIR/runs/latest"
    record_signal test "do not copy" "sensitive-secret" 'touch EXECUTED' '' high tests >/dev/null
)

python3 -IB - "$R/lib" <<'PY'
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from unittest.mock import patch

sys.path.insert(0, sys.argv[1])
from agent_sources import collect, KINDS, SOURCES

checks = 0
def check(ok, label):
    global checks
    if not ok:
        sys.exit("FAIL: " + label)
    checks += 1

def save(file, body):
    file.write_text(json.dumps(body))

project = Path(os.environ['PROJECT_DIR'])
signals = Path(os.environ['SIGNAL_DIR'])
runs = project / '.ralph/runs'
signal = next(signals.glob('*.json'))
run = Path(os.environ['RUN_DIR']) / 'run.json'
check(collect(project, []) == ([], []), 'empty subscription')
check(collect(project, ['cti']) == ([], []), 'optional CTI store absent')
check(collect(project.parent, SOURCES) == ([], []), 'uninitialized project')
check(collect(project / 'missing', SOURCES) == ([], sorted(SOURCES)), 'root disappeared')
for root, sources in [(Path('/'), SOURCES), (Path('//'), SOURCES), (Path('.'), SOURCES),
                      (project / '..', SOURCES), (project, ['shell'])]:
    try:
        collect(root, sources)
    except ValueError:
        check(True, 'invalid source or root refused')
    else:
        sys.exit("FAIL: invalid source or root accepted")
events, gaps = collect(project, SOURCES)
check(not gaps and len(events) == 2, 'real Ralph files with latest symlink and no CTI')
info = project.stat()
identity = (info.st_dev, info.st_ino)
check(collect(project, SOURCES, expected_root=identity) == (events, gaps), 'bound project descriptor')
try:
    collect(project, SOURCES, expected_root=(info.st_dev, info.st_ino+1))
except ValueError:
    check(True, 'project replaced after registration')
else:
    sys.exit('FAIL: project identity mismatch')
check(collect(project, reversed(sorted(SOURCES))) == (events, gaps), 'order and identity stable')
check(all(k in KINDS and re.fullmatch('[a-f0-9]{64}', i) for k, i, e in events), 'typed event IDs')
check(all(x not in str(events) for x in ('touch', 'sensitive', 'secret', 'do not copy')),
      'private signal payload and filename omitted')
run_event, = collect(project, ['runs'])[0]
check(run_event[0] == 'run.interrupted' and run_event[2]['reason'] == 'signal_term'
      and run_event[2]['run_id'] == run.parent.name, 'terminal reason, valid run reference')
check(run_event[2]['ref'] == hashlib.sha256(str(run.relative_to(project)).encode()).hexdigest()[:24],
      'traceable opaque path')
body = json.loads(run.read_text())
for status in ('incomplete', 'failed', 'paused', 'completed'):
    save(run, dict(body, status=status, reason='sensitive', exit_code=0))
    rows, missing = collect(project, ['runs'])
    check(not missing and rows[0][0] == 'run.' + status and 'sensitive' not in str(rows), status)
save(run, dict(body, status='running', phase='active'))
check(collect(project, ['runs']) == ([], []), 'active run ignored')
save(run, dict(body, run_id='another-id'))
check(collect(project, ['runs']) == ([], ['runs']), 'run directory must match')
save(run, body)
row, = collect(project, ['signals'])[0]
check(row[0] == 'signal.open' and row[2]['severity'] == 'high', 'open signal')
content = json.loads(signal.read_text())
save(signal, dict(content, related=['irrelevant']))
check(collect(project, ['signals'])[0] == [row], 'metadata edits do not duplicate events')
save(signal, dict(content, frequency=True))
check(collect(project, ['signals']) == ([], ['signals']), 'boolean frequency invalid')
signal.write_text('{"status":"ack",' + json.dumps(content)[1:])
check(collect(project, ['signals']) == ([], ['signals']), 'duplicate keys not silently overwritten')
save(signal, dict(content, regressed=True, frequency=3))
regressed, = collect(project, ['signals'])[0]
check(regressed[0] == 'signal.regressed' and regressed[1] != row[1] and
      regressed[2]['frequency'] == 3, 'regression is a distinct event')
for status in ('resolved', 'ack'):
    save(signal, dict(content, status=status))
    check(collect(project, ['signals']) == ([], []), status + ' excluded')
save(signal, content)
brief = project / '.ralph/artifacts/cti/acme/private-name/brief.json'
brief.parent.mkdir(parents=True)
doc = dict(schema_version=1, repo='acme/private-name', collected_at='2026-12-01T01:00:00Z',
           findings=[dict(key='sensitive', verified=True, evidence_digest='a'*64),
                     dict(key='private', verified=False)], incomplete=['ghsa'])
save(brief, doc)
rows, gaps = collect(project, ['cti'])
check(not gaps and {r[0] for r in rows} == {'cti.incomplete', 'cti.reported'}, 'CTI reports and gaps')
check('sensitive' not in str(rows) and 'private' not in str(rows), 'no copied CTI strings')
check(any(r[2].get('reported_matches') == 1 for r in rows), 'lead excluded from count')
save(brief, dict(doc, collected_at='2026-12-02T16:00:00Z'))
check(collect(project, ['cti'])[0] == rows, 'daily CTI rescan does not duplicate')
save(brief, dict(doc, findings=[], incomplete=[]))
check(collect(project, ['cti']) == ([], []), 'empty brief cannot clear incidents')
save(brief, dict(doc, findings=[dict(verified='yes')]))
check(collect(project, ['cti']) == ([], ['cti']), 'invalid CTI flag')
save(brief, dict(doc, repo='evil/other'))
check(collect(project, ['cti']) == ([], ['cti']), 'repo identity must match')
brief.parent.rename(brief.parent.with_name('.github'))
brief = brief.parent.with_name('.github') / 'brief.json'
save(brief, dict(doc, repo='acme/.github'))
check(len(collect(project, ['cti'])[0]) == 2, 'dot-prefixed repository name')
for i in range(5):
    big = brief.parents[1] / f'big-{i}' / 'brief.json'
    big.parent.mkdir()
    save(big, dict(doc, repo=f'acme/big-{i}', padding='x' * 1800000))
rows, gaps = collect(project, ['cti'])
check(len(rows) == 10 and gaps == ['cti'], 'aggregate byte budget bounded')
cursors = {'signals': 17}
check(collect(project, ['cti'], cursors) == (rows, gaps) and cursors == {'signals': 17, 'cti': 5},
      'byte-bounded scan saves only subscribed cursor')
next_rows, gaps = collect(project, ['cti'], cursors)
check(len({r[1] for r in rows+next_rows}) == 12 and gaps == ['cti'],
      'byte-bounded scan reaches last brief')
with patch('agent_sources._read', side_effect=OSError) as failed:
    cursors = {}
    check(collect(project, ['cti'], cursors) == ([], ['cti']) and failed.call_count == 4
          and cursors == {'cti': 4}, 'failed reads count against the byte budget')
bad = signals / 'bad.json'
for payload in [b'null', b'{"schema_version":1,"schema_version":2}', b'['*2000,
                b' '*131073, b'\xff']:
    bad.write_bytes(payload)
    rows, gaps = collect(project, ['signals'])
    check(rows == [row] and gaps == ['signals'], 'malformed or oversized artifact isolated')
bad.unlink()
os.mkfifo(bad)
check(collect(project, ['signals']) == ([row], ['signals']), 'FIFO refused')
bad.unlink()
other = project.parent / 'outside'
signal.rename(other)
for create in (signal.symlink_to, signal.hardlink_to):
    create(other)
    check(collect(project, ['signals']) == ([], ['signals']), 'linked file refused')
    signal.unlink()
other.rename(signal)
real = signals.with_name('elsewhere')
signals.rename(real)
signals.symlink_to(real)
check(collect(project, ['signals']) == ([], ['signals']), 'intermediate symlink refused')
check(collect(project, ['runs']) == ([run_event], []), 'disabled sources never read')
link = project.parent / 'alias'
link.symlink_to(project)
check(collect(link, ['runs']) == ([], ['runs']), 'project symlink refused')
for i in range(70):
    folder = runs / f'custom-{i}'
    folder.mkdir()
    save(folder/'run.json', dict(body, run_id=folder.name))
rows, gaps = collect(project, ['runs'])
check(len(rows) == 64 and gaps == ['runs'], 'truncation is visible and bounded')
cursors = {}
check(collect(project, ['runs'], cursors) == (rows, gaps) and cursors == {'runs': 64},
      'file-bounded scan remembers next offset')
next_rows, gaps = collect(project, ['runs'], cursors)
check(len({r[1] for r in rows+next_rows}) == 71 and gaps == ['runs'],
      'file-bounded scan eventually reaches all entries')
check(collect(project, ['runs'], {'runs': 71}) == (rows,gaps), 'stale offset wraps after shrink')
# More run directories than the old 1024-name listing cap: a tracked caller
# still pages through every run with no gap and returns to the start.
for i in range(70, 1100):
    folder = runs / f'custom-{i}'
    folder.mkdir()
    save(folder/'run.json', dict(body, run_id=folder.name))
total = sum(1 for d in runs.iterdir() if d.name != 'latest' and (d / 'run.json').is_file())
cursors, pages, seen, clean = {}, {}, set(), True
for _ in range(total // 64 + 2):
    rows, gaps = collect(project, ['runs'], cursors, pages=pages)
    clean = clean and gaps == []
    seen.update(r[1] for r in rows)
    if cursors.get('runs') == 0:
        break
check(total > 1024 and clean and len(seen) == total and cursors['runs'] == 0,
      'long listing pages to completion without a gap')
check(not Path('EXECUTED').exists(), 'no execution')
print(f'TOTAL: {checks} passed, 0 failed')
PY
