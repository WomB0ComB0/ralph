#!/usr/bin/env bash
# A lost response can follow a committed write. The client must never replay it.
set -euo pipefail
if [[ $(uname -s) != Linux || ! -e /proc/self/exe ]] || ! command -v "${CC:-cc}" >/dev/null; then
    echo "SKIP: native transport requires Linux and a C compiler"
    echo "TOTAL: 0 passed, 0 failed"
    exit 0
fi
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d /tmp/ralph-transport.XXXXXXXX)
trap 'rm -rf "$work"' EXIT
cd "$work"
export HOME="$work/home"
unset XDG_STATE_HOME
mkdir -p app/{lib,scripts,native} "$HOME"
cp "$root/install.sh" app/
cp "$root"/lib/agent*.py app/lib/
cp "$root/scripts/build-agent-client" app/scripts/
cp "$root/native/ralph_fast.c" app/native/
printf '%s\n' '#!/bin/bash' 'printf "[%s]\n" "$@"' > app/ralph.sh
./app/install.sh --fast >/dev/null

python3 -IB - <<'PY'
import os
from pathlib import Path
import select
import struct
import subprocess

cli = Path.home() / ".local/bin/ralph"
lib = Path("app/lib").resolve()
folder = Path.home() / ".local/state/ralph/agent"
folder.mkdir(parents=True, mode=0o700)
path = folder / "worker.fifo"
passed = 0

def check(ok):
    global passed
    assert ok, f"FAIL: transport check {passed+1}"
    passed += 1

check(cli.resolve() == lib / "ralph-fast")
check(subprocess.check_output([cli, "--model", "space *"]) == b"[--model]\n[space *]\n")
# A fallback is identifiable even when the CLI would normally exit with 2.
stub = cli.with_name("python3")
stub.write_text("#!/bin/sh\ntouch FALLBACK\nexit 93\n")
stub.chmod(0o700)
env = dict(os.environ, PATH=str(cli.parent) + ":" + os.environ["PATH"])
cmd = [cli, "agent", "project", "revoke", "demo"]

def once():
    return subprocess.run(cmd, capture_output=True, env=env, timeout=5).returncode

path.touch(mode=0o600)
check(once() == 2)
path.unlink()
os.mkfifo(path, 0o600)
server = os.open(path, os.O_RDWR | os.O_NONBLOCK)
try:
    path.chmod(0o666)
    check(once() == 2)
    path.chmod(0o600)
    folder.chmod(0o755)
    check(once() == 2)
    folder.chmod(0o700)

    def exchange(data):
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as proc:
            assert select.select([server], [], [], 3)[0], 'FAIL: no request'
            frame = os.read(server, 4096)
            header, body = frame.split(b'\n', 1)
            version, token, identity, size = header.split()
            check(len(frame) == 4096 and version == b'RALPH1' and len(token) == 32)
            check(body[:int(size)] == b'project\0revoke\0demo\0')
            check(identity.decode() == f"{lib.stat().st_dev}:{lib.stat().st_ino}")
            name = folder / ('reply.' + token.decode())
            check(name.is_fifo() and name.stat().st_mode & 0o777 == 0o600)
            fd = os.open(name, os.O_WRONLY | os.O_NONBLOCK)
            os.write(fd, data)
            os.close(fd)
            out, err = proc.communicate(timeout=5)
            check(not name.exists())
            return proc.returncode, out, err

    for reply in (b"", b"\x00", struct.pack("!BBI", 0, 0, 10) + b"short",
                  struct.pack("!BBI", 0, 0, 2**32-1), struct.pack("!BBI", 99, 1, 0)):
        code, out, err = exchange(reply)
        check(code == 75 and not out and b"unknown" in err)
    check(exchange(struct.pack("!BBI", 75, 0, 3) + b"{}\n") == (75, b"{}\n", b""))
finally:
    os.close(server)
check(not Path("FALLBACK").exists())
check(once() == 93 and Path("FALLBACK").exists())  # stale FIFO, no request sent
path.unlink()
path.symlink_to('target')
check(once() == 2)
check(subprocess.run([cli, 'agent', 'serve'], capture_output=True).returncode == 2)
check(path.is_symlink())
path.unlink()

# Validate actual worker framing, independent of the native producer.
with subprocess.Popen([cli, 'agent', 'serve'], stdout=subprocess.PIPE) as proc:
    try:
        assert select.select([proc.stdout], [], [], 5)[0] and proc.stdout.readline() == b'ready\n'
        token = '0' * 32
        reply = folder / ('reply.' + token)
        identity = f"{lib.stat().st_dev}:{lib.stat().st_ino}"
        grant = b'project\0add\0demo\0' + bytes(Path('app').absolute()) + b'\0'

        def frame(body, claim=identity, delta=0, end=b''):
            header = f"RALPH1 {token} {claim} {len(body)+delta}\n".encode()
            with path.open('wb', buffering=0) as stream:
                stream.write((header + body + end).ljust(4096, b'\0'))

        def reject(*args, **opts):
            os.mkfifo(reply, 0o600)
            fd = os.open(reply, os.O_RDONLY | os.O_NONBLOCK)
            frame(*args, **opts)
            try:
                check(select.select([fd], [], [], 3)[0] and os.read(fd, 6)[:1] == b'\x02')
            finally:
                os.close(fd)

        reject(grant, claim='0:0')
        reject(grant, end=b'extra')
        reject(grant, delta=-1)
        reject(grant, delta=4096)
        reject(grant[:-1] + b"\xff\0")
        reject(b'serve\0')
        os.mkfifo(reply, 0o600)  # simulate a client that died after sending
        frame(grant)
        check(subprocess.check_output([cli, 'agent', 'project', 'list']) == b'[]\n')
        check(not reply.exists())
        target = Path('target').absolute()
        target.write_text('unchanged')
        reply.symlink_to(target)
        frame(grant)
        check(subprocess.check_output([cli, 'agent', 'project', 'list']) == b'[]\n')
        check(target.read_text() == 'unchanged' and reply.is_symlink())
        with (lib / 'agent_store.py').open('a') as module:
            module.write('\n# new version\n')
        result = subprocess.run([cli, 'agent', 'project', 'list'], capture_output=True)
        check(result.returncode == 2 and b'restart' in result.stderr)
    finally:
        proc.terminate()
        proc.wait(timeout=5)
print(f"TOTAL: {passed} passed, 0 failed")
PY
