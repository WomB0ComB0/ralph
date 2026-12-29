#!/usr/bin/env bash
# Real CLI, skill probation and tenant bridge. All containers and HTTP are stubs.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export HOME="$work/home" XDG_STATE_HOME="$work/state" PATH="$work/bin:$PATH"
mkdir -p "$HOME" "$work/bin" "$work/project/.ralph/state"
cd "$work/project"
echo 'touch UNTRUSTED' > .ralphrc
cat > "$work/bin/docker" <<'PY'
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args[0] == 'rm':
    sys.exit(0)
assert args[0] == 'run' and args[-1] == "sha256:"+"a"*64
for flag in ["--network=none", "--pull=never", "--read-only", "--cap-drop=ALL",
             "--security-opt=no-new-privileges", "--user=65534:65534"]:
    assert flag in args
assert not set(args).intersection(("-v", "--volume", "-e", "--mount", "--privileged"))
assert "SYNAPSE_TOKEN" not in os.environ and "--memory=1024m" in args
d = json.load(sys.stdin)
assert set(d) == {"input", "guidance", "trial"}
with open(Path.home() / "calls", "a") as f:
    f.write(json.dumps(d) + "\n")
mode = (Path.home() / 'mode').read_text()
if mode == 'fail':
    print('SENSITIVE', file=sys.stderr)
    sys.exit(1)
if mode == 'oversize':
    print('a'*100000)
    sys.exit(0)
# Only the scoped candidate solves the hard cases. A baseline retry, a tie,
# a failed holdout and an unstable improvement must all prevent promotion.
extra = "Reproduce the failure" in d["guidance"]
easy = "easy" in d["input"]
validation = d["input"].startswith("v")
correct = easy or extra
if mode == 'unstable' and d['trial'] == 2:
    correct = easy
if mode == 'regression' and not validation and extra and easy:
    correct = False
if mode == 'no-transfer' and not validation:
    correct = easy
if mode == 'tie':
    correct = True
if mode == 'retry' and d['trial'] == 2:
    correct = True
print("hidden-answer" if correct else "incorrect")
PY
cat > "$work/bin/curl" <<'BASH'
#!/bin/bash
if [[ -f "$HOME/offline" ]]; then exit 1; fi
printf '%s\n' "$@" >> "$HOME/sync"
printf '{"status":"ingested"}\n200'
BASH
chmod +x "$work/bin/"*
export SYNAPSE_TOKEN=NEVER_SEND_ON_ARGV
python3 -IB - "$root" <<'PY'
from pathlib import Path
import hashlib, json, os, subprocess, sys
root = Path(sys.argv[1])
home = Path.home()
state = Path(os.environ["XDG_STATE_HOME"])
ok = 0

def check(condition, message):
    global ok
    assert condition, 'FAIL: ' + message
    ok += 1

def cli(*args, fail=False, future=False, env=None):
    cmd = [root / 'ralph.sh', 'harness']
    if future:
        # Pass time in the test interpreter only. Production has no clock override.
        cmd = [sys.executable, '-ISB', '-c',
               'import sys,runpy,time; from unittest.mock import patch; '
               'p=sys.argv.pop(1); sys.path.insert(0,p); '
               'patch("time.time", return_value=time.time()+4*86400).start(); '
               'runpy.run_path(p+"/harness.py",run_name="__main__")', root/'lib']
    p = subprocess.run([*cmd, *args], capture_output=True, text=True, timeout=30,
                       env=dict(os.environ, **(env or {})))
    check(p.returncode == (2 if fail else 0), str(args[:2]) + ' ' + p.stderr[:180])
    check(all(x not in p.stdout + p.stderr for x in
              ('Traceback', 'hidden-answer', 'SENSITIVE', 'NEVER_SEND_ON_ARGV')), 'clean output')
    return json.loads(p.stdout) if not fail else None

check(not Path('UNTRUSTED').exists(), 'initial state')
catalog = cli('list')
check(all(c['version'] >= 1 and c['permission'] == 'guidance' for c in catalog), 'closed registry')
base = cli('plan', '--trigger', 'verify_fail')
check(base['trace']['mode']=='adaptive' and not base['trace']['receipt'], 'base plan')
check(not cli('plan','--mode','fast')['guidance'], 'fast mode')
cli('plan','--trigger','$(touch UNTRUSTED)', fail=True)
cli('promote','../outside','--apply',fail=True)
check(not state.exists(), 'preview creates no state')
metrics = Path('.ralph/state/metrics.json')
def row(run):
    return json.dumps(dict(run_id=run, iteration=1, changed=True, verify_ok=False,
                           latency=1.5, tokens=500, lazy_streak=0, tool='SENSITIVE'))
metrics.write_text(row('first')+'\n'+row('first')+'\n{bad\n')
check(not cli('propose'), 'retries do not establish recurrence')
metrics.write_text(metrics.read_text()+row('second')+'\n')
check(cli('propose')[0]['trigger']=='verify_fail', 'recurring across independent runs')
check(cli('trace')['rows']==2, 'deduplicated trace')
check(not Path('UNTRUSTED').exists(), 'no shell config')
image = 'sha256:'+'a'*64
suite = home / 'private.json'
digest = hashlib.sha256(b'hidden-answer').hexdigest()
cases = [dict(split=split,input=split[0]+'-'+kind,sha256=digest)
         for split in ('validation','holdout') for kind in ('easy','hard')]
suite.write_text(json.dumps(cases))
suite.chmod(0o600)
def evaluate(mode='win', path=suite, img=image, fail=False, stage=True):
    (home/'mode').write_text(mode)
    return cli('evaluate','verify_fail','--suite',path,'--image',img,
               *(['--stage'] if stage else []),fail=fail)

evaluate(img='mutable:latest',fail=True)
local = Path('suite.json')
local.write_text(suite.read_text())
local.chmod(0o600)
evaluate(path=local.absolute(),fail=True)
suite.write_text(json.dumps(cases + [cases[0]]))
evaluate(fail=True)
suite.write_text(json.dumps(cases[:2]))
evaluate(fail=True)
suite.write_text(json.dumps(cases[:-1]+[dict(cases[-1],input="\x01"*1500)]))
evaluate(fail=True)
check(not (home/'calls').exists(), 'reject before container start')
suite.write_text(json.dumps(cases))
for mode in ('fail','oversize'):
    evaluate(mode,fail=True)
for mode in ('tie','regression','unstable','no-transfer','retry'):
    result = evaluate(mode)
    check(not result['eligible'] and not result.get('receipt'), 'keep current policy on '+mode)
check(cli('status') == [], 'no promotions for failed trials')
(home/'calls').write_text('')
result = evaluate(stage=False)
check(result['eligible'] and not result.get('receipt'), 'evaluation dry run')
calls = [json.loads(s) for s in (home/'calls').read_text().splitlines()]
check(len(calls)==20 and all('hidden-answer' not in str(c) for c in calls), 'bounded and blind')
check(all(c['input'].startswith('v') for c in calls[:12]), 'validation first')
check(len({c['guidance'] for c in calls[12:]})==2, 'one finalist versus control')
# A failed skill write must not leave a partially published experiment.
bad_jq = home.parent/'bin/jq'
bad_jq.write_text('#!/bin/sh\nexit 1\n')
bad_jq.chmod(0o700)
evaluate(fail=True)
bad_jq.unlink()
check(cli('status')==[], 'failed staging is atomic')
result = evaluate()
rid = result['receipt']
check(len(rid)==64 and result['eligible'], 'staged receipt')
check(cli('status')[0]['status']=='candidate','probation')
check(cli('plan','--trigger','verify_fail')==base,'not activated automatically')
cli('promote',rid,fail=True)
cli('promote',rid,'--apply',fail=True,env={'RALPH_SKILL_REQUIRE_VERIFY':'0','RALPH_NOW':'2099-01-01T00:00:00Z'})
check(not (home/'sync').exists(), 'no sync before promotion')
reply = cli('promote',rid,'--apply','--sync',future=True,env={'SYNAPSE_TENANT':'demo'})
check(reply['status']=='approved', 'human activation')
active = cli('plan','--trigger','verify_fail')
check(active['trace']['receipt']==rid and 'Reproduce the failure' in active['guidance'], 'learned component')
check(cli('plan','--trigger','stall')['trace']['receipt'] is None, 'scope match')
sync = (home/'sync').read_text()
check('demo' in sync and rid in sync and 'NEVER_SEND_ON_ARGV' not in sync and 'hidden-answer' not in sync, 'tenant sync')
check(not any('hidden-answer' in f.read_text() for f in state.rglob('*.json')), 'no answer persisted')
skill = next(state.rglob('harness-'+rid+'.json'))
original = skill.read_text()
skill.write_text(original.replace('Reproduce the failure','SENSITIVE'))
check(cli('plan','--trigger','verify_fail')==base,'modified skill excluded')
skill.write_text(original)
cli('rollback',rid,fail=True)
cli('rollback',rid,'--apply')
check(cli('plan','--trigger','verify_fail')==base, 'rollback restores base')
cli('promote',rid,'--apply',future=True,fail=True)
# Re-evaluate after withdrawal and exercise a failed optional sync.
(home/'offline').touch()
again = evaluate()['receipt']
second = cli('promote', again, '--apply', '--sync', future=True, env={'SYNAPSE_TENANT':'demo'})
check(second['status']=='approved' and second['sync']=='failed', 'remote outage does not undo approval')
check(cli('plan','--trigger','verify_fail')['trace']['receipt']==again, 'new receipt attached')
damaged = next(state.rglob('harness-'+again+'.json')).parent.parent/'evidence.json'
damaged.write_text('{"trigger":"SENSITIVE"}')
check(cli('plan','--trigger','verify_fail')==base, 'changed evidence disabled')
bad = [d for d in cli('status') if d['receipt']==again][0]
check(bad['status']=='invalid' and bad['selected_for']==['verify_fail'], 'corrupt receipt is isolated')
check(cli('rollback',again,'--apply')['status']=='detached','withdraw stale policy without trusting it')
check(evaluate()['eligible'], 'stale pointer no longer blocks a replacement')
check(not Path('UNTRUSTED').exists(), 'no untrusted writes')
print(f'TOTAL: {ok} passed, 0 failed')
PY
