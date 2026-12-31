#!/bin/bash
# Test the real CLI orchestration, memory bridge and probation without network access.
set -euo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
mkdir bin src
export PATH="$work/bin:$PATH" HOME="$work" RALPH_CTI_CONFIG="$work/policy"
printf '{"targets":{"acme/app":"%s/src"},"feeds":["kev","ghsa"]}' "$work" >policy
printf '{"dependencies":{"x":"1.0.0"}}' >src/package.json
# Effects require the target directory to be a checkout of the target repository.
git -c init.defaultBranch=main -C src init -q
git -C src remote add origin https://github.com/acme/app.git
cat >bin/curl <<'MOCK'
#!/bin/bash
printf '%s\n' "$*" >> requests
if [[ "$*" == *private-token* ]]; then touch LEAK; exit 1; fi
if [[ -f offline ]]; then exit 1; fi
printf '{"status":"ingested"}\n200'
MOCK
chmod +x bin/curl
export SYNAPSE_TENANT=example SYNAPSE_TOKEN=private-token SYNAPSE_URL=https://memory.example
python3 -IB - "$R/lib" <<'PY'
import json, sys, os, subprocess
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
import cti, cti_publish, cti_feeds
app = ['scan','--repo','acme/app']
def run(rows, *args, gaps=None):
    with patch.object(cti_feeds,'collect',return_value=(rows,gaps or [])):
        return cti.main(app + list(args))
rows = []
for i, ghsa in enumerate(('GHSA-2345-6789-cfgh','GHSA-2345-6789-cfgj')):
    cve = f'CVE-2026-{1000+i}'
    rows.extend([dict(source='kev',url=cti_feeds.KEV_URL,cve=cve),
                 dict(source='ghsa',url='https://github.com/advisories/'+ghsa,cve=cve,
                      ghsa=ghsa,ecosystem='npm',name='x',range='< 2.0.0')])
signals = Path('.ralph/artifacts/signals')
with patch.object(cti_publish,'publish') as publish, patch.object(cti_publish,'beads') as beads:
    assert run(rows) == 0
    assert not signals.exists() and not Path("requests").exists()
    assert not publish.called and not beads.called
    flags = ('--learn','--sync','--apply')
    assert run(rows[1:2],*flags) == 0
    assert not list(signals.glob('*.json')) and not Path('requests').exists()
    assert run(rows,*flags) == 0
    files = sorted(signals.glob('cti--*.json'))
    assert len(files)==2
    request = Path('requests').read_text()
    assert 'cti:cve:CVE-2026-1000' in request and 'cti:cve:CVE-2026-1001' in request
    assert 'X-Tenant-Id: example' in request and 'private-token' not in request
    assert 'verified' in request and 'hxxps://' in request and not Path('LEAK').exists()
    assert run(rows,*flags) == 0
    assert all(json.loads(f.read_text())['frequency']==2 for f in files)
    Path('offline').touch()
    assert run(rows,'--sync','--apply') == 0
    assert run(rows,'--publish','--apply') == 0
    assert publish.call_count==1 and len(publish.call_args.args[1])==2 and not beads.called
    assert publish.call_args.kwargs == {'allow_public': False}
    assert run(rows,'--beads','--apply') == 0 and beads.call_count==1
    def origin(url):
        subprocess.run(['git','-C','src','remote','set-url','origin',url], check=True)
    for url in ('https://github.com/acme/other.git', 'https://github.com/acme/app.evil/x',
                'https://example.com/acme/app.git', 'git@github.com:acme/app-fork.git'):
        origin(url)
        assert run(rows,'--publish','--apply') == 1 and publish.call_count==1
        assert run(rows,'--beads','--apply') == 1 and beads.call_count==1
    origin('git@github.com:Acme/App.git')
    os.environ['GIT_DIR'] = '/nonexistent'
    assert run(rows,'--beads','--apply') == 0 and beads.call_count==2
    del os.environ['GIT_DIR']
    origin('https://github.com/acme/app.git')
    assert run(rows,'--publish','--apply','--allow-public') == 0
    assert publish.call_count==2 and publish.call_args.kwargs == {'allow_public': True}
    publish.side_effect = cti_publish.Deferred()
    assert run(rows,'--publish','--apply') == 75
    publish.reset_mock()
    assert run([], '--publish','--apply','--resolve','cti:cve:CVE-2026-1000',gaps=['kev'])==75
    assert not publish.called
    publish.side_effect = None
    assert run(rows,'--publish','--apply','--resolve','cti:cve:CVE-2026-1000')==75
    assert not publish.called
    Path('src/package.json').write_text('{"dependencies":{"x":"2.0.0"}}')
    assert run(rows,'--publish','--apply','--resolve','cti:cve:CVE-2026-1000')==0
    assert set(publish.call_args.args[2]) == {'cti:cve:CVE-2026-1000'}
    del os.environ['SYNAPSE_TENANT']
    before=Path('requests').read_bytes()
    assert run(rows,'--sync','--apply')==0 and Path('requests').read_bytes()==before

# The same CVE can affect several unrelated packages. Verify across actual scans
# and a simulated server-side digest without carrying state in the test client.
issue = {}
def mutate(deadline, query, *, input):
    op = 'updateIssue' if issue else 'createIssue'
    issue.update(id='I_1', body=input['body'])
    return {op: {'issue': {'id': issue['id']}}}
def pins(left, right):
    Path('src/package.json').write_text(json.dumps(
        {'dependencies': {'private-left': left, 'private-right': right}}))
left = dict(rows[1], name='private-left')
right = dict(rows[1], name='private-right')
review = ('--publish', '--apply')
clear = (*review, '--resolve', 'cti:cve:CVE-2026-1000')
with patch.object(cti_publish, '_lookup', side_effect=lambda *_: ('R_1', issue or None)), \
     patch.object(cti_publish, '_graphql', side_effect=mutate) as writes:
    pins('1.0.0', '2.0.0')
    assert run([rows[0], left], *review) == 0 and writes.call_count == 1
    assert 'private-left' not in issue['body'] and '1.0.0' not in issue['body']
    # The left-hand advisory expired, but its pin is still affected.
    assert run([rows[0], right], *clear) == 75 and writes.call_count == 1
    pins('1.0.0', '1.0.0')
    assert run([rows[0], right], *review) == 0 and writes.call_count == 2
    pins('2.0.0', '2.0.0')
    for incomplete in ([rows[0], left], [rows[0], right], [left, right]):
        assert run(incomplete, *clear) == 75 and writes.call_count == 2
    assert run([rows[0], left, right], *clear) == 0 and writes.call_count == 3
    assert 'CVE-2026-1000' not in issue['body']
    # Same-tick observations must be unioned before per-CVE deduplication.
    pins('1.0.0', '1.0.0')
    assert run([rows[0], left, right], *review) == 0 and writes.call_count == 4
    pins('2.0.0', '2.0.0')
    for partial in (left, right):
        assert run([rows[0], partial], *clear) == 75 and writes.call_count == 4
PY
key=$(basename "$(find .ralph/artifacts/signals -name 'cti--*.json' | head -1)" .json)
"$R/ralph.sh" signal resolve "$key" "Reviewed updated lockfile and repeated the dependency check."
candidate=".ralph/artifacts/skills/$key.json"
jq -e '.status=="candidate" and .verified==false' "$candidate" >/dev/null
"$R/ralph.sh" skill approve "$key" | grep -q 'Refusing'
source "$R/lib/utils.sh"
source "$R/lib/signals.sh"
source "$R/lib/skills.sh"
RALPH_SKILL_PROBATION_SECONDS=0 verify_skills
jq -e '.verified==true' "$candidate" >/dev/null
if grep -rqF 'private-token' .ralph; then exit 1; fi
printf 'TOTAL: 39 passed, 0 failed\n'
