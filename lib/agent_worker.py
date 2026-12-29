"""Single-user foreground worker. IPC carries argv and replies, never commands to run."""
import errno
import fcntl
import io
import os
from pathlib import Path
import re
import select
import signal
import stat
import struct
import sys
import time
from contextlib import redirect_stderr, redirect_stdout

import agent_store as store

FRAME = 4096  # Linux PIPE_BUF. One complete atomic write per client.
MAX_REPLY = 4 * 1024 * 1024
LIB = Path(__file__).resolve().parent
MODULES = tuple(LIB / name for name in ("agent.py", "agent_store.py", "agent_worker.py",
                                        "agent_sources.py", "agent_facts.py", "agent_replay.py"))


class Stop(BaseException):
    """Exit the listener, unwinding SQLite and the FIFO lock."""


def _stop(*_):
    raise Stop


def _identity():
    info = LIB.stat()
    return f"{info.st_dev}:{info.st_ino}".encode("ascii")


def _revision():
    return tuple((s.st_dev, s.st_ino, s.st_ctime_ns, s.st_size)
                 for s in (p.stat() for p in MODULES))


def _remove(folder, name, expected):
    try:
        if os.path.samestat(expected, os.stat(name, dir_fd=folder, follow_symlinks=False)):
            os.unlink(name, dir_fd=folder)
    except FileNotFoundError:
        pass


def _private_pipe(info):
    return (stat.S_ISFIFO(info.st_mode) and info.st_uid == os.getuid() and
            info.st_nlink == 1 and info.st_mode & 0o777 == 0o600)


def _run(main, body):
    argv = body[:-1].decode("utf-8").split("\0")
    out, err = io.StringIO(), io.StringIO()
    # Single threaded. Reuse argparse including its help, never let it terminate serve.
    with redirect_stdout(out), redirect_stderr(err):
        try:
            status = main(argv)
        except SystemExit as exc:
            status = exc.code
    error = bool(err.tell())
    data = (err if error else out).getvalue().encode("utf-8")
    if len(data) > MAX_REPLY:
        return 75, True, b"agent: reply too large, inspect state before retrying\n"
    return status, error, data


def _write(fd, data):
    end = time.monotonic() + 2
    view = memoryview(data)
    while view and time.monotonic() < end:
        try:
            view = view[os.write(fd, view):]
        except BlockingIOError:
            left = end - time.monotonic()
            if left <= 0 or not select.select([], [fd], [], left)[1]:
                return


def _handle(main, folder, identity, revision, frame):
    header, _, payload = frame.partition(b"\n")
    match = re.fullmatch(rb"RALPH1 ([0-9a-f]{32}) (\d{1,20}:\d{1,20}) (\d{1,4})", header)
    if not match:
        return
    token, client, size = match.groups()
    # Never open arbitrary paths or follow symlinks, even for a malformed request.
    name = "reply." + token.decode("ascii")
    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    if not _private_pipe(info):
        return
    try:
        fd = os.open(name, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError as exc:
        if exc.errno == errno.ENXIO:  # no reader left, never execute this request
            _remove(folder, name, info)
            return
        raise
    try:
        pipe = os.fstat(fd)
        if not _private_pipe(pipe) or not os.path.samestat(info, pipe):
            return
        _remove(folder, name, info)
        n = int(size)
        status, error, data = 2, True, b"agent: invalid request or different installation, restart worker\n"
        if (len(frame) == FRAME and identity == client and 0 < n <= len(payload) and
                payload[n-1] == 0 and not payload[n:].strip(b"\0") and _revision() == revision):
            try:
                status, error, data = _run(main, payload[:n])
            except UnicodeDecodeError:
                pass
        _write(fd, struct.pack("!BBI", status, error, len(data)) + data)
    finally:
        os.close(fd)


def serve(main):
    store.require(sys.platform == "linux" and os.access(LIB / "ralph-fast", os.X_OK),
                  "build the Linux client with scripts/build-agent-client first")
    os.umask(0o077)
    folder = os.open(store.directory(), os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("worker already running") from None
        identity = _identity()
        revision = _revision()
        name = "worker.fifo"
        try:
            old = os.stat(name, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            store.require(_private_pipe(old), "unsafe worker path")
            os.unlink(name, dir_fd=folder)  # stale after an unclean shutdown
        os.mkfifo(name, 0o600, dir_fd=folder)
        pipe = os.open(name, os.O_RDWR | os.O_NOFOLLOW, dir_fd=folder)
        try:
            info = os.fstat(pipe)
            store.require(_private_pipe(info), "unsafe worker pipe")
            signal.signal(signal.SIGTERM, _stop)
            signal.signal(signal.SIGINT, _stop)
            print("ready", flush=True)
            while True:
                frame = os.read(pipe, FRAME)
                try:
                    _handle(main, folder, identity, revision, frame)
                except OSError:
                    # Client disconnected or removed its reply pipe.
                    continue
        except Stop:
            return 0
        finally:
            os.close(pipe)
            _remove(folder, name, info)
    finally:
        os.close(folder)
