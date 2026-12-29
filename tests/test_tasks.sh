#!/usr/bin/env bash
# Real dispatcher, queue, Git snapshot and patch checks. Only providers are fakes.
set -euo pipefail
R=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" XDG_STATE_HOME="$tmp/state" RALPH="$R/ralph.sh"
mkdir "$HOME" "$tmp/bin" "$tmp/repo"
export PATH="$tmp/bin:$PATH" JULES_API_KEY=never-pass-jules GH_TOKEN=never-pass-github
cd "$tmp/repo"
git init -qb main
git config user.email nobody@example.invalid
git config user.name test
git remote add origin git@github.com:acme/app.git
printf '%s\n' 'print(1)' '# aaa' > main.py
echo 'print(2)' > second.py
for n in {1..7}; do echo 'print("ok")' > "extra$n.py"; done
printf 'print("é")\n' > extra7.py
echo 'touch EXECUTED' > .ralphrc
ln -s main.py linked
git add .
git commit -qm init
cat > "$tmp/bin/fake" <<'PY'
#!/usr/bin/env python3
import json, os, pathlib, sys, time
args = sys.argv[1:]
home = pathlib.Path.home()
mode = (home/'mode').read_text()
sid = '11111111-1111-1111-1111-111111111111'
url = 'https://github.com/acme/app/pull/23'
assert 'JULES_API_KEY' not in os.environ
assert not any('never-pass' in a or 'TASK_BODY' in a for a in args)
if pathlib.Path(sys.argv[0]).name == 'curl':
    assert 'GH_TOKEN' not in os.environ and args[0]=='-q' and '--noproxy' in args
    assert args[-1].startswith('http://127.0.0.1:11434/api/')
    data = json.load(sys.stdin)
    assert data['model']=='coder:local'
    if args[-1].endswith('/show'):
        print(json.dumps({'remote_host':'https://invalid'} if mode=='cloud' else {'details':{'format':'gguf'}}))
        sys.exit()
    assert 'TASK_BODY' in str(data) and 'print(1)' in str(data) and 'print(2)' not in str(data)
    assert 'DIRTY' not in str(data) and 'touch EXECUTED' not in str(data)
    edits = [dict(path='main.py',before='print(1)',after='print(3)')]
    if mode=='escape': edits[0]['path']='../outside'
    if mode=='wrong': edits[0]['before']='mismatch'
    if mode=='overlap': edits[0]['before']='aa'
    if mode=='syntax': edits[0]['after']='print('
    if mode=='nothing': edits=[]
    if mode=='slow': time.sleep(.6)
    print(json.dumps(dict(done=True,message=dict(content=json.dumps(dict(edits=edits))))))
    sys.exit()
assert os.environ.get('GH_TOKEN')=='never-pass-github'
if args[:2]==['agent-task','create']:
    assert '--repo' in args and 'acme/app' in args and 'main' in args and '-' in args
    task=sys.stdin.read()
    assert 'TASK_BODY' in task and 'DIRTY' not in task and 'print(1)' not in task
    with (home/'sent').open('a') as f: f.write('1\n')
    if mode=='interrupt':
        (home/'accepted').touch()
        time.sleep(.8)
        sys.exit()
    if mode=='failed':
        print('TASK_BODY never-pass-github',file=sys.stderr)
        sys.exit(1)
    if mode=='ambiguous':
        print('job job123 queued. View progress: https://github.com/copilot/agents')
    elif mode=='bad-url':
        print('https://github.com/other/app/pull/23')
    elif mode=='pr-only':
        print(url)
    else:
        print(url+'/agent-sessions/'+sid)
elif args[:2]==['agent-task','view']:
    sid=args[2]
    assert '--json' in args
    print(json.dumps(dict(id=sid,state='in_progress' if mode in ('pending','wrong-base-pending') else 'completed',
        repository='acme/app',pullRequestNumber=23,pullRequestUrl=url if mode!='mismatch' else url+'0')))
elif args[0]=='api' and 'repos/acme/app/pulls/23' in args:
    if mode=='offline': sys.exit(1)
    repo={'full_name':'acme/app'}
    print(json.dumps(dict(number=23,html_url=url,state='open',merged=False,changed_files=int(mode!='empty'),
        base=dict(ref='main' if mode not in ('wrong-base','wrong-base-pending') else 'other',repo=repo),
        head=dict(ref='copilot/solution',repo=repo,sha='a'*40))))
else:
    raise RuntimeError('unexpected invocation')
PY
chmod +x "$tmp/bin/fake"
ln -s fake "$tmp/bin/gh"
ln -s fake "$tmp/bin/curl"
python3 -ISB - <<'PY'
import json, os, subprocess, time
from pathlib import Path

passed=0
home=Path.home()
def check(test, what):
    global passed
    if not test: raise AssertionError(what)
    passed+=1

def mode(value):
    (home/'mode').write_text(value)

def call(*args, fail=False, raw=False):
    p=subprocess.run([os.environ['RALPH'],'tasks',*args],input='TASK_BODY\n',capture_output=True,text=True,timeout=12)
    check(('TASK_BODY' not in p.stdout+p.stderr and 'never-pass' not in p.stdout+p.stderr), 'redacted')
    check((p.returncode!=0)==fail, (args,p.returncode,p.stdout[:260],p.stderr[:260]))
    if not fail: return p.stdout if raw else json.loads(p.stdout)

local=['submit','--provider','ollama','--model','coder','--file','main.py']
remote=['submit','--provider','copilot','--repo','acme/app','--base','main']
mode('ok')
export=home/'jules-export'
session=export/'sessions/987654'
session.mkdir(parents=True)
repo=export/'repos/demo'
repo.mkdir(parents=True)
(export/'env-variables.json').write_text('never-pass-credentials')
(export/'scheduled-tasks.json').write_text('TASK_BODY')
(session/'patch-0.diff').write_text('TASK_BODY')
(session/'patch-1.diff').symlink_to(export/'env-variables.json')
(repo/'setup.sh').write_text('touch EXECUTED')
(repo/'memories.json').write_text('TASK_BODY')
(export/'sessions/123').symlink_to(repo)
inventory=call('inventory',str(export))
check(inventory['patches']==1 and inventory['sessions']==1 and inventory['setup_scripts']==1
      and inventory['session_ids_with_patches']==['987654'] and inventory['has_schedules'],'metadata only')
check(not (Path(os.environ['XDG_STATE_HOME'])/'ralph/tasks').exists(),'inventory has no state')
(home/'linked').symlink_to(export)
call('inventory',str(home/'linked'),fail=True)
call(*local,'--file','../outside',fail=True)
call(*local,'--file','linked',fail=True)
call(*local,'--file','.ralphrc',fail=True)
call(*local,'--model','other',fail=True)
call(*remote[:-1],'--danger',fail=True)
call(*remote[:4],'other/app','--base','main',fail=True)
call('status','../a',fail=True)
Path('main.py').write_text('DIRTY\n')
a=call(*local)
check(a['state']=='queued' and call(*local)['id']==a['id'],'stable local ID')
check(call('list')[0]['id']==a['id'],'queue list')
check(call('worker','--provider','ollama','--once')['state']=='patch_ready','timer')
patch=call('diff',a['id'],raw=True)
check('-print(1)' in patch and '+print(3)' in patch,'patch from HEAD')
check(Path('main.py').read_text()=='DIRTY\n','failed to isolate checkout')
subprocess.run(['git','apply','--cached','--check'],input=patch,text=True,check=True)
call('run',a['id'],fail=True)
for m in ('escape','wrong','nothing','syntax','cloud','overlap'):
    mode(m)
    t=call(*local,'--key',m)
    call('run',t['id'],fail=True)
    check(call('status',t['id'])['state']=='failed',m)
    call('diff',t['id'],fail=True)
# Count Git commands for a maximum-sized snapshot. Git reads raw byte lengths.
real_git=__import__('shutil').which('git')
wrapper=home.parent/'bin/git'
wrapper.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$HOME/git-calls"\nexec "'+real_git+'" "$@"\n')
wrapper.chmod(0o700)
extra=[arg for i in range(1,8) for arg in ('--file',f'extra{i}.py')]
mode('ok')
batch=call(*local,*extra)
check(call('run',batch['id'])['state']=='patch_ready','multi-file unicode patch')
git_calls=(home/'git-calls').read_text().splitlines()
check(sum('ls-tree ' in x for x in git_calls)==2 and
      sum('cat-file ' in x for x in git_calls)==2,'two snapshot processes per phase')
wrapper.unlink()
call(*local,'--file','absent.py',fail=True)
call(*local,'--file','linked',fail=True)
mode('slow')
t=call(*local,'--key','concurrent')
p=subprocess.Popen([os.environ['RALPH'],'tasks','run',t['id']],stdout=subprocess.PIPE)
for i in range(100):
    if call('status',t['id'])['state']=='running': break
    time.sleep(.01)
call('run',t['id'],fail=True)
check(p.wait(5)==0,'worker finishes')
mode('ok')
r=call(*remote,'--key','ticket')
check(call(*remote[:4],'ACME/App','--base','main','--key','ticket')['id']==r['id'],'case-insensitive repo')
call(*local,'--key','ticket',fail=True)
subprocess.run(['git','remote','set-url','origin','git@github.com:acme/other.git'],check=True)
call('run',r['id'],'--apply',fail=True)
check(call('status',r['id'])['state']=='queued','changed origin rejected before claim')
subprocess.run(['git','remote','set-url','origin','git@github.com:acme/app.git'],check=True)
call('run',r['id'],fail=True)
call('worker','--provider','copilot','--once',fail=True)
check(not (home/'sent').exists(),'dispatch must be explicit')
check(call('run',r['id'],'--apply')['state']=='submitted','cloud submitted')
check(call(*remote,'--key','ticket')['id']==r['id'],'dedup across runs')
call('run',r['id'],'--apply',fail=True)
mode('pending')
# Emulate an unrelated local worker holding the dispatch lock.
import fcntl
database=next((Path(os.environ['XDG_STATE_HOME'])/'ralph/tasks').glob('*.sqlite3'))
with database.open('rb') as busy:
    fcntl.flock(busy,fcntl.LOCK_EX | fcntl.LOCK_NB)
    check(call('check',r['id'])['state']=='in_progress','check while another task runs')
    call('worker','--provider','ollama','--once',fail=True)
for m in ('offline','mismatch','wrong-base','empty'):
    mode(m)
    call('check',r['id'],fail=True)
    check(call('status',r['id'])['state']!='pr_open',m)
mode('ok')
ready=call('check',r['id'])
check(ready['state']=='pr_open' and ready['pr']==23 and ready['head']=='a'*40,'actual PR')
check((home/'sent').read_text()=='1\n','poll never resubmits')
for idx,m in enumerate(('failed','ambiguous','bad-url','pr-only'),2):
    mode(m)
    r=call(*remote,'--key',m)
    call('run',r['id'],'--apply',fail=True)
    check(call('status',r['id'])['state']=='uncertain',m)
    call('run',r['id'],'--apply',fail=True)
    mode('ok')
    call('check',r['id'],'--session','11111111-1111-1111-1111-111111111111',fail=True)
    sid=f'{idx:08d}-1111-1111-1111-111111111111'
    mode('wrong-base-pending')
    call('check',r['id'],'--session',sid,fail=True)
    check(call('status',r['id'])['state']=='uncertain','cannot bind an unrelated pending PR')
    mode('ok')
    check(call('check',r['id'],'--session',sid)['state']=='pr_open','adopt after review')
check((home/'sent').read_text()=='1\n'*5,'one create attempt per remote task')
mode('interrupt')
interrupted=call(*remote,'--key','interrupt')
proc=subprocess.Popen([os.environ['RALPH'],'tasks','run',interrupted['id'],'--apply'],stdout=subprocess.PIPE)
for i in range(200):
    if (home/'accepted').exists(): break
    time.sleep(.01)
check((home/'accepted').exists(),'remote create in flight')
proc.kill()
proc.wait(5)
mode('ok')
check(call('worker','--provider','copilot','--once','--apply')['state']=='idle','lost claim not retried')
check(call('status',interrupted['id'])['state']=='uncertain','unclean shutdown recorded')
check((home/'sent').read_text()=='1\n'*6,'no duplicate send after crash')
x=call(*remote,'--key','cancel')
check(call('cancel',x['id'])['state']=='cancelled','cancel before dispatch')
call('run',x['id'],'--apply',fail=True)
call('forget',x['id'],fail=True)
call('forget',x['id'],'--apply')
call('status',x['id'],fail=True)
check(call(*local,'--key','cancel')['id']!=x['id'],'old ID cannot run new content')
for legacy in ('jules','jules-cli'):
    pre=subprocess.run(['/bin/bash','-c',
        'source "$1/lib/utils.sh"; source "$1/lib/engine.sh"; run_ai_with_fallback "$2" engineer task log out',
        'test',str(Path(os.environ['RALPH']).parent),legacy],capture_output=True,text=True,timeout=5)
    check(pre.returncode==2 and 'ralph tasks' in pre.stdout+pre.stderr,'retired provider exits early')
check(not Path('EXECUTED').exists(),'bypass project config')
check(not Path('../outside').exists(),'path confinement')
check(Path('main.py').read_text()=='DIRTY\n','original checkout unchanged')
print(f'TOTAL: {passed} passed, 0 failed')
PY
