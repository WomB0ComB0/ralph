"""Review the official Jules export layout without opening any exported file."""
from contextlib import contextmanager
import os
import re
import stat

from task_providers import require


@contextmanager
def directory(name, parent=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        require(info.st_uid == os.getuid() and not info.st_mode & 0o022, "unsafe export directory")
        yield fd
    finally:
        os.close(fd)


def inventory(path):
    require(path.is_absolute() and path.resolve() == path, "use an absolute export path without symlinks")
    remaining = 100000

    def entries(fd):
        nonlocal remaining
        with os.scandir(fd) as listing:
            for item in listing:
                remaining -= 1
                require(remaining >= 0, "export exceeds inventory budget")
                yield item

    def files(fd):
        return {f.name for f in entries(fd) if f.is_file(follow_symlinks=False)}

    counts = dict(sessions=0, patches=0, repos=0, setup_scripts=0, memories=0,
                  has_schedules=False, has_environment=False, session_ids_with_patches=[])
    with directory(path) as root:
        for section in entries(root):
            if section.is_file(follow_symlinks=False):
                if section.name == "scheduled-tasks.json":
                    counts["has_schedules"] = True
                if section.name == "env-variables.json":
                    counts["has_environment"] = True
            if section.name not in ("sessions", "repos") or not section.is_dir(follow_symlinks=False):
                continue
            with directory(section.name, root) as groups:
                for item in entries(groups):
                    if not item.is_dir(follow_symlinks=False):
                        continue
                    with directory(item.name, groups) as group:
                        names = files(group)
                    counts[section.name] += 1
                    if section.name == "repos":
                        counts["setup_scripts"] += int("setup.sh" in names)
                        counts["memories"] += int("memories.json" in names)
                    else:
                        patches = sum(1 for n in names if re.fullmatch(r"patch-[0-9]+\.diff", n))
                        counts["patches"] += patches
                        if patches and re.fullmatch("[0-9]{1,30}", item.name):
                            counts["session_ids_with_patches"].append(item.name)
    counts["session_ids_with_patches"].sort()
    counts["session_ids_with_patches"] = counts["session_ids_with_patches"][:100]
    return counts
