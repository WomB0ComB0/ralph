"""Content snapshot for progress gates. The watchdog uses cheaper metadata."""
import hashlib
import os
import stat
import subprocess
import sys

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def paths(excluded):
    # Use Git's tracked and untracked view, without invoking filters, hooks
    # or a repository fsmonitor. Ralph's private state is never progress.
    try:
        proc = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "ls-files", "-coz", "--exclude-standard"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
    except FileNotFoundError:
        proc = None
    if proc and not proc.returncode:
        for path in sorted(proc.stdout.split(b"\0")):
            if path and path.split(b"/", 1)[0] != b".ralph":
                yield path
        return
    for base, dirs, names in os.walk(b"."):
        dirs[:] = sorted(d for d in dirs if d not in excluded)
        for name in sorted(names):
            yield os.path.join(base, name)[2:]


def directory(root, parts):
    fd = os.dup(root)
    try:
        for part in parts:
            child = os.open(part, DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def content(folder, name):
    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    if stat.S_ISLNK(info.st_mode):
        return b"L" + hashlib.sha256(os.readlink(name, dir_fd=folder)).digest()
    if not stat.S_ISREG(info.st_mode):
        return None
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("file type changed")
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(262144), b""):
            digest.update(block)
        return b"F" + digest.digest()


def snapshot(excluded):
    result = hashlib.sha256()
    root = os.open(".", DIR)
    folder, previous = None, None
    try:
        for path in paths(excluded):
            parts = path.split(b"/")
            if any(part in (b"", b".", b"..") for part in parts):
                raise ValueError("invalid project path")
            try:
                if previous != parts[:-1]:
                    new = directory(root, parts[:-1])
                    if folder is not None:
                        os.close(folder)
                    previous, folder = parts[:-1], new
                data = content(folder, parts[-1])
            except (FileNotFoundError, NotADirectoryError):
                continue  # Git also lists deleted tracked paths.
            if data is not None:
                result.update(path + b"\0" + data)
    finally:
        if folder is not None:
            os.close(folder)
        os.close(root)
    return result.hexdigest()


if __name__ == "__main__":
    try:
        os.chdir(sys.argv[1])
        print(snapshot({b".ralph", *map(os.fsencode, sys.argv[2:])}))
    except (ValueError, OSError):
        sys.exit("could not capture project state")
