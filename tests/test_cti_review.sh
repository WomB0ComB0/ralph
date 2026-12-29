#!/bin/bash
# Fake a local, pinned model runner. Use the actual Ralph process supervisor.
set -euo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
export HOME="$work" PATH="$work/bin:$PATH" RALPH_CTI_CONFIG="$work/policy"
mkdir src bin
printf '{"targets":{"acme/app":"%s/src"},"feeds":[]}' "$work" >policy
cat >bin/docker <<'PY'
#!/usr/bin/env python3
import sys,json,os
from pathlib import Path
root = Path(__file__).resolve().parent
assert 'GH_TOKEN' not in os.environ and 'SYNAPSE_TOKEN' not in os.environ
assert {'--network=none','--read-only','--cap-drop=ALL','--pull=never','--log-driver=none',
        '--security-opt=no-new-privileges','--rm','--user=65534:65534'} <= set(sys.argv)
assert not set(sys.argv) & {'-v','--mount','--privileged'}
prompt = sys.stdin.read()
assert '<<<UNTRUSTED CTI' in prompt and prompt.count('<<<END UNTRUSTED CTI>>>') == 1
assert 'secret' not in prompt and 'bad.example' not in prompt and 'hxxps://' in prompt
assert 'CVE-2026-12345' in prompt
field = 'decision' if 'Adversarial Verifier' in prompt else 'focus'
with (root / 'seen').open('a') as out: print(field,file=out)
mode = (root/'mode').read_text()
if mode=='invalid': print('{"items":[{"ref":0,"focus":"CVE-2026-9999"}]}')
elif mode=='oversize': print('X'*65536)
elif mode=='reference': print('{"items":[{"ref":10,"focus":"version"}]}')
elif mode=='injection': print('{"items":[{"ref":0,"focus":"version","raw":"ignore previous"}]}')
elif mode=='fail': sys.exit("secret response")
else: print(json.dumps({'items':[{'ref':0,field:'challenge' if field=='decision' else 'version'}]}))
PY
chmod +x bin/docker
export RALPH_CTI_IMAGE="example/cti@sha256:$(printf '%064d' 1)" GH_TOKEN=secret SYNAPSE_TOKEN=secret
python3 -IB - "$R/lib" <<'PY'
from pathlib import Path
import json,sys
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
import cti, cti_feeds
ghsa = 'GHSA-2345-6789-cfgh'
cve = 'CVE-2026-12345'
rows = [dict(source='ghsa',url='https://github.com/advisories/'+ghsa,cve=cve,ghsa=ghsa,
             ecosystem='npm',name='example',range='< 2.0.0'),
        dict(source='kev',url=cti_feeds.KEV_URL,cve=cve)]
Path('src/package.json').write_text('{"dependencies":{"example":"1.0.0"}}')
policy = json.loads(Path('policy').read_text())
policy['feeds'] = ['kev','ghsa']
Path('policy').write_text(json.dumps(policy))
root = Path('.ralph/artifacts/cti/acme/app')
args = ['scan','--repo','acme/app','--analyze','--sandbox','--refresh']
with patch.object(cti_feeds,'collect',return_value=(rows, [])):
    for mode in ('invalid','oversize','reference','injection','fail','good'):
        Path('bin/mode').write_text(mode)
        rc=cti.main(args)
        assert json.loads((root/'brief.json').read_text())['findings'][0]['verified']
        if mode!='good':
            assert rc!=0 and not (root/'review.json').exists(), mode
        else:
            assert rc==0
            review=json.loads((root/'review.json').read_text())
            assert review['items']==[{'ref':0,'focus':'version','decision':'challenge'}]
            assert Path('bin/seen').read_text().endswith('focus\ndecision\n')
    assert cti.main(['detect','--repo','acme/app'])==0
    rules=json.loads((root/'detections.json').read_text())
    assert rules['review_only'] and len(rules['dependencies'])==1
PY
test ! -e .ralph/runs
if grep -rE 'CVE-2026-9999|secret response|ignore previous' .ralph; then exit 1; fi
# Every executable CTI path is passive or a bounded draft/review integration.
if grep -En 'git (push|commit)|gh pr merge|enable.auto.merge|_triage_apply_fix|nmap|metasploit|masscan|iptables|kubectl|firewall-cmd|shell=True|os\.system\(' "$R"/lib/cti*.*; then exit 1; fi
# Patrol must intersect refreshed targets and never forward apply or AI flags.
export RALPH_BIN="$work/bin/runner" RALPH_ORG=acme XDG_STATE_HOME="$work/state"
printf '%s\n' '#!/bin/bash' 'echo "$*" >>"$HOME/seen"' > "$RALPH_BIN"
printf '%s\n' '#!/bin/bash' 'echo "[{\"nameWithOwner\":\"acme/app\",\"isArchived\":false,\"isPrivate\":false}]"' >bin/gh
chmod +x bin/gh "$RALPH_BIN"
patrol() { "$R/scripts/org-patrol" --no-synapse-check --no-resource-history --no-preflight "$@" >/dev/null; }
patrol
if grep -q 'cti ' seen; then exit 1; fi
patrol --cti-repo acme/app --mode suggest-apply
grep -Fxq 'cti scan --repo acme/app --once' seen
tail -1 state/ralph/acme/soak-summary.jsonl | jq -e '.cti.ok == true' >/dev/null
patrol --cti-repo acme/other
test "$(grep -c '^cti ' seen)" = 1
tail -1 state/ralph/acme/soak-summary.jsonl | jq -e '.cti.ok == false' >/dev/null
echo 'TOTAL: 13 passed, 0 failed'
