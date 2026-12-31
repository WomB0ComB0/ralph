"""CLI orchestration. Local evidence is a replay input, never authority for writes."""
import argparse
import datetime as dt
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from xml.etree.ElementTree import ParseError

LIB = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(LIB))

import cti_assets
import cti_custom
import cti_feeds
from cti_custom import require, unique
from cti_evidence import FEEDS, correlate, digest, markdown, project

REPO = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}")
# The GitHub remote forms git writes for a clone: HTTPS (optionally with a
# user), scp-like SSH and ssh:// URLs, each with an optional .git suffix.
ORIGIN = re.compile(r"(?:https://(?:[^@/\s]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
                    r"([a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}?)(?:\.git)?/?",
                    re.IGNORECASE)
LIMIT = 2 * 1024 * 1024
TTL = 900


def regular(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
            info.st_uid == os.getuid() and not info.st_mode & 0o022)


def read_json(path, limit=LIMIT):
    regular(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fh:
        data = fh.read(limit + 1)
    require(len(data) <= limit)
    return json.loads(data, object_pairs_hook=unique)


def private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022)
    return path


def save(path, data):
    # Replacing a fixed set of files bounds retention even on unattended timers.
    if isinstance(data, dict):
        data = json.dumps(data, sort_keys=True, allow_nan=False)
    data = data.encode()
    require(len(data) <= LIMIT)
    if os.path.lexists(path):
        regular(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".write-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def policy(path, repo):
    path = Path(path).absolute()
    cwd = Path.cwd()
    require(not any(cwd.is_relative_to(d) for d in (LIB, LIB.parent / "scripts")))
    require(not path.is_relative_to(cwd / ".ralph"))
    require(path.resolve(strict=True) == path)
    cfg = read_json(path, 65536)
    require(isinstance(cfg, dict) and set(cfg) <= {"targets", "feeds", "allowed_urls", "custom", "watch"})
    targets = cfg["targets"]
    require(type(targets) is dict and 1 <= len(targets) <= 100)
    if repo is None and len(targets) == 1:
        repo = next(iter(targets))
    require(repo in targets)
    require(len({k.lower() for k in targets}) == len(targets))
    for name, location in targets.items():
        require(REPO.fullmatch(name) and ".." not in name and not name.endswith("/.")
                and not cti_custom.TOKEN.search(name) and type(location) is str and
                Path(location).is_absolute() and ".." not in Path(location).parts)
    asset = Path(targets[repo])
    require(asset != Path("/") and asset.resolve(strict=True) == asset and asset.is_dir())
    feeds = cfg.setdefault("feeds", ["kev", "ghsa"])
    require(isinstance(feeds, list) and len(feeds) == len(set(feeds)) and set(feeds) <= set(FEEDS))
    allowed = cfg.setdefault("allowed_urls", [])
    custom = cfg.setdefault("custom", [])
    require(type(allowed) is list and type(custom) is list and len(custom) <= 4 and len(allowed) <= 16)
    for url in allowed:
        cti_custom.endpoint(url)
    for src in custom:
        require(src.keys() == {"format", "url"} and src["url"] in allowed
                and src["format"] in cti_custom.FORMATS)
    watch = cfg.setdefault("watch", {})
    require(isinstance(watch, dict) and watch.keys() <= targets.keys())
    for values in watch.values():
        require(type(values) is list and len(values) <= 100)
        for value in values:
            if not (cti_custom.ATTACK.fullmatch(value) or cti_feeds.CVE.fullmatch(value)
                    or cti_feeds.GHSA.fullmatch(value)):
                cti_custom.observable(value)
    return cfg, asset


def bound(asset, repo):
    """True only when asset sits in a git checkout whose origin is github.com/<repo>.

    Effects attribute the scan to `repo`. A policy that maps `repo` to some other
    directory would otherwise publish or record one tree's exposure under another
    repository's name. Inherited GIT_* variables are dropped so GIT_DIR and
    friends cannot point the lookup at a different repository.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        proc = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(asset),
             "config", "--local", "--get", "remote.origin.url"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd="/", env=env, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0 or len(proc.stdout) > 512:
        return False
    match = ORIGIN.fullmatch(proc.stdout.decode("utf-8", "replace").strip())
    return match is not None and match.group(1).lower() == repo.lower()


def collect(repo, cfg, assets, gaps, previous=None):
    rows, incomplete = cti_feeds.collect(repo, assets, cfg["feeds"], previous=previous)
    gaps.update(incomplete)
    if previous and "custom" not in previous["incomplete"]:
        rows.extend(r for r in previous["evidence"] if r["source"] == "custom")
        return project(rows, repo, cfg, assets, gaps)
    for src in cfg["custom"]:
        try:
            data = cti_feeds.fetch(src["url"])
            items = cti_custom.parse(src["format"], data)
            rows.extend(dict(item, source="custom", url=src["url"]) for item in items)
        except (http.client.HTTPException, OSError, ParseError, ValueError, KeyError,
                TypeError, AttributeError, OverflowError, RecursionError):
            gaps.add("custom")
    return project(rows, repo, cfg, assets, gaps)


def _validate_snapshot(doc, cfg, repo):
    require(doc.keys() == {"schema_version", "repo", "policy", "assets", "evidence",
                           "incomplete", "collected_at", "findings"})
    require(doc["schema_version"] == 1 and doc["repo"] == repo and doc["policy"] == digest(cfg))
    require(type(doc["assets"]) is list and len(doc["assets"]) <= 1024)
    require(type(doc["evidence"]) is list and len(doc["evidence"]) <= 12000)
    require(type(doc["incomplete"]) is list and
            set(doc["incomplete"]) <= set(FEEDS) | {"custom", "packages", "inventory"})
    when = dt.datetime.strptime(doc["collected_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    age = (dt.datetime.now(dt.UTC) - when).total_seconds()
    require(age >= 0)
    return age


def replay(doc, cfg, repo):
    age = _validate_snapshot(doc, cfg, repo)
    computed = correlate(doc["evidence"], doc["assets"], repo, cfg)
    require(digest(computed) == digest(doc["findings"]))
    return age


def scan(root, repo, cfg, asset, refresh):
    assets, complete = cti_assets.inventory(asset)
    path = root / "brief.json"
    reuse = None
    policy_key = digest(cfg)
    if not refresh and path.exists():
        previous = read_json(path)
        if previous.get("policy") == policy_key:
            age = replay(previous, cfg, repo)
            if age < TTL and complete and previous["assets"] == assets:
                if not previous["incomplete"]:
                    return previous
                if not {"inventory", "packages"}.intersection(previous["incomplete"]):
                    reuse = previous
    gaps = set() if complete else {"inventory"}
    rows = collect(repo, cfg, assets, gaps, reuse)
    # Preserve the oldest collection time. Repeated partial retries must
    # never extend the lifetime of other sources or cache a failed adapter.
    stamp = reuse["collected_at"] if reuse else dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc = dict(schema_version=1, repo=repo, policy=policy_key, assets=assets, evidence=rows,
               collected_at=stamp, incomplete=sorted(gaps), findings=correlate(rows, assets, repo, cfg))
    if refresh:
        # All external effects force a fresh collection and a second evidence check.
        replay(doc, cfg, repo)
    else:
        _validate_snapshot(doc, cfg, repo)
    # A fresh scan invalidates review artifacts, even when the model is unavailable.
    for name in ("review.json", "detections.json"):
        prior = root / name
        if os.path.lexists(prior):
            regular(prior)
            prior.unlink()
    save(path, doc)
    return doc


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "cti: invalid arguments. See cti --help.\n")


def main(argv):
    parser = Parser(prog="ralph cti", allow_abbrev=False)
    parser.add_argument("command", choices=["scan", "report", "detect"])
    parser.add_argument("--config", default=os.environ.get("RALPH_CTI_CONFIG",
                                                         Path.home() / ".config/ralph/cti.json"))
    parser.add_argument("--repo", help="exact owner/name (required for multiple configured targets)")
    parser.add_argument("--refresh", action="store_true", help="bypass the 15-minute cache")
    parser.add_argument("--once", action="store_true", help="one bounded scan (default)")
    for name in ("learn", "sync", "publish", "beads", "apply"):
        parser.add_argument("--" + name, action="store_true")
    parser.add_argument("--allow-public", action="store_true",
                        help="let --publish write the digest to a repository that is not private")
    parser.add_argument("--resolve", action="append", default=[], metavar="CTI_KEY")
    parser.add_argument("--analyze", action="store_true", help="two local review passes, requires --sandbox")
    parser.add_argument("--sandbox", action="store_true", help="require an offline digest-pinned Docker image")
    args = parser.parse_args(argv)
    if args.analyze and (not args.sandbox or args.apply or args.command != "scan"):
        parser.error("analysis requires isolated, local-only scan")
    effects = args.publish or args.beads or args.learn or args.sync
    if args.apply != effects or (args.resolve and not args.publish) or (effects and args.command != "scan"):
        parser.error("effects require named intent and apply")
    if args.allow_public and not args.publish:
        parser.error("--allow-public only qualifies --publish")
    if args.command != "scan" and (args.refresh or args.once):
        parser.error("scan options")
    repo = args.repo
    cfg, asset = policy(args.config, repo)
    repo = args.repo = repo or next(iter(cfg["targets"]))
    base = private(private(private(Path(".ralph")) / "artifacts") / "cti")
    with os.fdopen(os.open(base / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW |
                          os.O_NONBLOCK, 0o600), "rb") as lock:
        regular(base / ".lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        owner, name = repo.split("/")
        root = private(private(base / owner) / name)
        # Only interrupted writes from this operator can remain under the lock.
        for leftover in root.glob(".write-*"):
            regular(leftover)
            leftover.unlink()
        if args.command == "scan":
            doc = scan(root, repo, cfg, asset, args.refresh or effects)
        else:
            doc = read_json(root / "brief.json")
            replay(doc, cfg, repo)
        rendered = markdown(doc)
        save(root / "brief.md", rendered)
        if args.command == "report":
            print(rendered, end="")
        else:
            print(f'cti: {len(doc["findings"])} findings, {len(doc["incomplete"])} gaps. See {root}/brief.md')
        if args.command == "detect":
            import cti_detect
            save(root / "detections.json", cti_detect.draft(doc))
            print(f"cti: draft for human review in {root}/detections.json")
        if args.analyze:
            import cti_review
            prior = root / "review.json"
            if os.path.lexists(prior):
                regular(prior)
                prior.unlink()
            try:
                review = cti_review.analyze(doc)
            except Exception:
                print("cti: isolated review failed or output rejected", file=sys.stderr)
                return 75
            save(root / "review.json", review)
            print(f"cti: review suggestions in {root}/review.json")
        if effects:
            import cti_actions
            if args.learn or args.sync:
                directory = private(base.parent / "signals")
                for entry in directory.glob("*.json"):
                    regular(entry)
            # Recheck operator scope and inventory just before leaving the local boundary.
            if policy(args.config, repo) != (cfg, asset):
                return 75
            if not bound(asset, repo):
                print("cti: refused: the target directory is not a checkout of the target repository",
                      file=sys.stderr)
                return 1
            current, complete = cti_assets.inventory(asset)
            if current != doc["assets"] or (not complete and args.resolve):
                return 75
            rc = cti_actions.apply(args, doc)
            if rc:
                print("cti: action deferred. Check evidence, permissions and deduplication.", file=sys.stderr)
            return rc
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main(sys.argv[1:]))
    except BlockingIOError:
        sys.exit(75)
    except Exception:
        # Untrusted filenames, upstream errors and credentials cannot enter patrol logs.
        print("cti: refused invalid input, unsafe state or unavailable operation", file=sys.stderr)
        sys.exit(1)
