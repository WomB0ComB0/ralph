"""Narrow CTI write boundary. Called only under the operator lock on fresh evidence."""

import hashlib
import json
import os
import re
import selectors
import signal
import stat
import subprocess
import time
from contextlib import contextmanager

from cti_evidence import defang
from cti_feeds import CVE, GHSA, KEV_URL, OSV_URL, EPSS_URL


class Deferred(Exception):
    """Lookup, identity, coverage or write result is uncertain. Do not retry blindly."""


def _require(ok):
    if not ok:
        raise Deferred("CTI write deferred")


@contextmanager
def _boundary():
    # Neither a provider error nor a schema exception is safe to log.
    try:
        yield time.monotonic() + 60
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError,
            RecursionError, subprocess.SubprocessError):
        raise Deferred("CTI write deferred") from None


def _unambiguous(pairs):
    data = dict(pairs)
    _require(len(data) == len(pairs))
    return data


def _command(deadline, argv, request=None):
    """One bounded call. Do not spool untrusted API bodies or credentials to disk."""
    deadline = min(deadline, time.monotonic() + 10)
    _require(time.monotonic() < deadline)
    payload = json.dumps(request).encode() if request else b""
    env_keys = ["PATH", "HOME", "XDG_CONFIG_HOME"]
    if argv[0] == "gh":
        env_keys.extend(["GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR"])
    env = {k: os.environ[k] for k in env_keys if k in os.environ}
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
    output = bytearray()
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True, env=env) as proc:
        try:
            with selectors.DefaultSelector() as io:
                io.register(proc.stdout, selectors.EVENT_READ)
                if payload:
                    io.register(proc.stdin, selectors.EVENT_WRITE)
                else:
                    proc.stdin.close()
                while io.get_map():
                    ready = io.select(deadline - time.monotonic())
                    _require(ready and time.monotonic() < deadline)
                    for key, event in ready:
                        if event == selectors.EVENT_WRITE:
                            payload = payload[os.write(key.fd, payload[:512]):]
                            if not payload:
                                io.unregister(key.fd)
                                proc.stdin.close()
                        else:
                            chunk = os.read(key.fd, 65536)
                            if not chunk:
                                io.unregister(key.fd)
                            output.extend(chunk)
                            _require(len(output) <= 2 * 1024 * 1024)
            _require(proc.wait(timeout=deadline - time.monotonic()) == 0)
        finally:
            # A helper may exit while its descendants still hold a pipe open.
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    return json.loads(output, object_pairs_hook=_unambiguous)


# Query repository issues directly, including closed issues. A fuzzy search result
# can omit newly created digests until the search index catches up.
_LOOKUP = """
query($owner:String!, $name:String!, $cursor:String) {
  viewer { login }
  repository(owner:$owner, name:$name) {
    id nameWithOwner hasIssuesEnabled isArchived visibility
    issues(first:100, after:$cursor, states:[OPEN,CLOSED]) {
      totalCount pageInfo { hasNextPage endCursor }
      nodes { id state title body viewerDidAuthor editor { login } }
    }
  }
}"""
_CREATE = "mutation($input:CreateIssueInput!) { createIssue(input:$input) { issue { id } } }"
_UPDATE = "mutation($input:UpdateIssueInput!) { updateIssue(input:$input) { issue { id } } }"
_TITLE = "Ralph CTI | Security review"
_GUIDANCE = ("Human review only. Check current lockfiles against upstream advisories "
             "and review fixes. Items remain until explicitly resolved.")


def _graphql(deadline, query, **variables):
    response = _command(deadline, ["gh", "api", "graphql", "--hostname", "github.com",
                                    "--method", "POST", "--input", "-"], {"query": query, "variables": variables})
    _require(isinstance(response, dict) and "errors" not in response)
    return response["data"]


def _lookup(repo, deadline, allow_public=False):
    owner, name = repo.split("/")
    issue = identity = cursor = None
    seen = set()
    for _ in range(5):
        data = _graphql(deadline, _LOOKUP, owner=owner, name=name, cursor=cursor)
        actor = data["viewer"]["login"]
        target = data["repository"]
        _require(target["nameWithOwner"].lower() == repo.lower())
        _require(target["hasIssuesEnabled"] is True and target["isArchived"] is False)
        # The digest lists unremediated advisories against this repository's
        # dependencies. On anything but a private repository that is a public
        # disclosure, so it needs the operator's explicit, per-run consent.
        visibility = target["visibility"]
        _require(visibility in ("PRIVATE", "INTERNAL", "PUBLIC"))
        _require(visibility == "PRIVATE" or allow_public is True)
        page = target["issues"]
        total = page["totalCount"]
        _require(type(total) is int and 0 <= total <= 500)
        _require(isinstance(actor, str) and actor and isinstance(target["id"], str) and target["id"])
        current = (target["id"], actor, total, visibility)
        _require(identity in (None, current))
        identity = current
        _require(isinstance(page["nodes"], list) and len(page["nodes"]) <= 100)
        for row in page["nodes"]:
            _require(isinstance(row["id"], str) and row["id"] and row["id"] not in seen)
            seen.add(row["id"])
            _require(isinstance(row["title"], str) and isinstance(row["body"], str)
                     and row["state"] in ("OPEN", "CLOSED") and type(row["viewerDidAuthor"]) is bool)
            if row["title"] != _TITLE and "ralph-cti:digest:" not in row["body"]:
                continue
            _require(issue is None and row["title"] == _TITLE and row["state"] == "OPEN")
            _require(row["viewerDidAuthor"] is True)
            _require(row["editor"] is None or row["editor"]["login"] == actor)
            issue = row
        info = page["pageInfo"]
        if info["hasNextPage"] is False:
            _require(len(seen) == total)
            return target["id"], issue
        cursor = info["endCursor"]
        _require(info["hasNextPage"] is True and isinstance(cursor, str) and cursor)
    raise Deferred("CTI lookup limit reached")


def _valid_key(key):
    return (isinstance(key, str) and
            ((key.startswith("cti:cve:") and CVE.fullmatch(key[8:])) or
             (key.startswith("cti:ghsa:") and GHSA.fullmatch(key[9:]))))


def _line(repo, key, score, citations):
    _require(_valid_key(key) and type(score) is int and 0 <= score <= 100)
    _require(isinstance(citations, list) and 2 <= len(citations) <= 12)
    sources = set()
    refs = []
    for url in sorted(set(citations)):
        if url in (KEV_URL, OSV_URL, EPSS_URL):
            sources.add(url)
        elif url.startswith("https://github.com/advisories/"):
            ghsa = url[len("https://github.com/advisories/"):]
            _require(GHSA.fullmatch(ghsa) and (not key.startswith("cti:ghsa:") or key == "cti:ghsa:" + ghsa))
            sources.add("github")
        elif url.startswith("https://nvd.nist.gov/vuln/detail/"):
            cve = url[len("https://nvd.nist.gov/vuln/detail/"):]
            _require(CVE.fullmatch(cve) and key == "cti:cve:" + cve)
            sources.add("nvd")
        else:
            _require(re.fullmatch(r"https://api\.github\.com/repos/" + re.escape(repo)
                                  + r"/dependabot/alerts/[1-9][0-9]{0,11}", url))
            sources.add("github")
        refs.append(defang(url))
    _require(sources & {KEV_URL, "nvd"} and sources & {"github", OSV_URL})
    return f"- `{key}` · score {score} · `" + "` `".join(refs) + "`"


def _packages(values):
    _require(isinstance(values, (set, frozenset)) and 1 <= len(values) <= 1024)
    _require(all(re.fullmatch("[a-f0-9]{32}", v) for v in values))
    return frozenset(values)


def _rows(repo, findings):
    _require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_\.-]{1,100}", repo))
    _require(repo.split("/")[1] not in (".", ".."))
    # Multiple local assets can map to the same advisory. Publish one row with
    # the highest evidenced priority, without disclosing any inventory names.
    rows = {}
    for item in findings:
        _require(item.get("verified") is True)
        key, score = item["key"], item["score"]
        line = _line(repo, key, score, item["citations"])
        best, packages = rows.get(key, ((-1, ""), frozenset()))
        rows[key] = max(best, (score, line)), packages | _packages(item["packages"])
    return {k: (row, packages) for k, ((_, row), packages) in rows.items()}


def _digest(repo):
    return hashlib.sha256(repo.lower().encode("ascii")).hexdigest()[:24]


def _render(line, packages):
    return line + " <!-- packages:" + ",".join(sorted(_packages(packages))) + " -->"


def _parse(repo, marker, body):
    # Preserve historical entries only under the original narrow grammar.
    head, delta, guidance, blank, *lines = body.split("\n")
    _require(head == marker and guidance == _GUIDANCE and not blank)
    _require(re.fullmatch(r"\+[0-9]+ new, -[0-9]+ resolved", delta))
    old = {}
    for line in lines:
        match = re.fullmatch(r"- `([^`]+)` · score ([0-9]+) · `(.+)` <!-- packages:([a-f0-9,]+) -->", line)
        _require(match)
        key, score, refs, hashes = match.groups()
        urls = refs.replace("hxxps://", "https://").replace("[.]", ".").split("` `")
        row = _line(repo, key, int(score), urls), _packages(set(hashes.split(",")))
        _require(key not in old and line == _render(*row))
        old[key] = row
    return old


def publish(repo, findings, resolved=None, allow_public=False):
    """One issue, one mutation at most. Absence from a feed is never proof of a fix.

    Refuses unless the repository is private, or allow_public is exactly True.
    """
    with _boundary() as deadline:
        fresh = _rows(repo, findings)
        if resolved is None:
            resolved = {}
        _require(isinstance(resolved, dict))
        cleared = {key: _packages(proof) for key, proof in resolved.items()}
        _require(all(map(_valid_key, cleared)) and not cleared.keys() & fresh.keys())
        if not fresh and not cleared:
            return
        marker = f"<!-- ralph-cti:digest:{_digest(repo)} -->"
        repository_id, issue = _lookup(repo, deadline, allow_public)
        old = _parse(repo, marker, issue["body"]) if issue else {}
        current = old.copy()
        for key, proof in cleared.items():
            if key in old:
                _require(old[key][1] <= proof)
                del current[key]
        for key, (line, packages) in fresh.items():
            # A later scan may cover only one of several affected packages.
            # Never forget an earlier binding until a complete resolution.
            previous = old[key][1] if key in old else frozenset()
            current[key] = line, previous | packages
        if current == old:
            return
        delta = f"+{len(current.keys() - old.keys())} new, -{len(old.keys() - current.keys())} resolved"
        lines = [_render(*current[key]) for key in sorted(current)]
        body = "\n".join([marker, delta, _GUIDANCE, "", *lines])
        _require(len(body.encode()) <= 60000)
        if issue:
            result = _graphql(deadline, _UPDATE, input={"id": issue["id"], "body": body})
            _require(result["updateIssue"]["issue"]["id"] == issue["id"])
        else:
            data = {"repositoryId": repository_id, "title": _TITLE, "body": body}
            result = _graphql(deadline, _CREATE, input=data)
            _require(result["createIssue"]["issue"]["id"])


def beads(repo, findings):
    """Match Ralph's _bd database and keep human review out of the ready queue."""
    with _boundary() as deadline:
        rows = _rows(repo, findings)
        _require(len(rows) <= 20)
        db = ".ralph/beads/tasks.db"
        for path in (".ralph", ".ralph/beads"):
            _require(stat.S_ISDIR(os.lstat(path).st_mode))
        info = os.lstat(db)
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        bd = ["bd", "--db", db]
        pending = []
        for key in sorted(rows):
            ref = "ralph-cti-" + _digest(repo + ":" + key)
            matches = _command(deadline, bd + ["list", "--all", "--json", "--limit", "2",
                                               "--external-ref", ref])
            _require(isinstance(matches, list) and len(matches) <= 1)
            if matches:
                _require(matches[0]["external_ref"] == ref and matches[0]["id"])
            else:
                pending.append((key, ref))
        for key, ref in pending:
            title = "Human review | " + defang(repo) + " | " + key
            task = _command(deadline, bd + ["create", title, "-d", _GUIDANCE + "\n" + rows[key][0],
                                           "--status", "deferred", "--external-ref", ref, "--json"])
            _require(task["external_ref"] == ref and task["id"] and task["status"] == "deferred")
