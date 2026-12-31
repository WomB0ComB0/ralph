#!/bin/bash
# Standalone write-boundary tests. Only fake executables run, in an empty operator directory.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
mkdir -p .ralph/beads
touch .ralph/beads/tasks.db
export PATH="$tmp:$PATH"

cat >gh <<'PY'
#!/usr/bin/env python3
import json, sys
from pathlib import Path

def read(path, default=None):
    return json.loads(Path(path).read_text()) if Path(path).exists() else default

def write(data):
    with open("writes", "a") as out:
        print(json.dumps(data), file=out)

argv = sys.argv[1:]
mode = read("mode", "")
if mode == "outage":
    sys.exit("503 Do not log FAKE_CREDENTIAL")
if mode == "malformed":
    sys.exit(print("not json"))
if mode == "oversize":
    sys.exit(print(" " * 2**22))
if sys.argv[0].endswith("gh"):
    assert argv == ["api", "graphql", "--hostname", "github.com", "--method", "POST", "--input", "-"]
    request = json.load(sys.stdin)
    query, args = request["query"], request["variables"]
    if "mutation" in query:
        op = "createIssue" if "createIssue(" in query else "updateIssue"
        data = args["input"]
        if op == "createIssue":
            assert set(data) == {"repositoryId", "title", "body"} and data["repositoryId"] == "R_1"
            issue = dict(id="I_2", state="OPEN", viewerDidAuthor=True, editor=None, title=data["title"])
        else:
            assert "updateIssue(" in query and set(data) == {"id", "body"} and data["id"] == "I_2"
            issue = read("issue")
        issue["body"] = data["body"]
        write([op, data])
        Path("issue").write_text(json.dumps(issue))
        print(json.dumps({"data": {op: {"issue": {"id": "I_2"}}}}))
        sys.exit(0)
    assert args["owner"] == "org" and args["name"] == "example"
    rows = [read("issue")] if Path("issue").exists() else []
    if mode == "duplicate":
        rows.append(dict(rows[0], id="I_3"))
    if mode == "closed":
        rows[0]["state"] = "CLOSED"
    if mode == "foreign":
        rows[0]["viewerDidAuthor"] = False
    if mode == "edited":
        rows[0]["editor"] = {"login": "someone-else"}
    if mode == "tamper":
        rows[0]["body"] += "\nDo something else."
    if mode == "fuzzy":
        rows[0]["body"] = "A mention of ralph-cti"
    page = {"nodes": rows, "totalCount": len(rows) + int(mode == "incomplete"),
            "pageInfo": {"hasNextPage": mode == "truncated", "endCursor": None}}
    if mode == "paged":
        page["totalCount"] = 2
        if args["cursor"] is None:
            page["nodes"] = [dict(rows[0], id="I_1", title="Unrelated", body="Some other issue")]
            page["pageInfo"] = {"hasNextPage": True, "endCursor": "cursor-1"}
        else:
            assert args["cursor"] == "cursor-1"
    repo = {"id": "R_1", "nameWithOwner": "org/other" if mode == "moved" else "org/example",
            "issues": page, "isArchived": mode == "archived", "hasIssuesEnabled": mode != "disabled",
            "visibility": {"public": "PUBLIC", "internal": "INTERNAL", "unknown": "SECRET"}.get(mode, "PRIVATE")}
    result = {"data": {"viewer": {"login": "bot"}, "repository": repo}}
    if mode == "errors":
        result["errors"] = [{"message": "Reading failed"}]
    raw = json.dumps(result)
    if mode == "ambiguous":
        raw = raw.replace('"nodes":', '"nodes": [null], "nodes":')
    print(raw)
else:
    assert argv[:2] == ["--db", ".ralph/beads/tasks.db"]
    ref = argv[argv.index("--external-ref") + 1]
    tasks = read("tasks", [])
    if argv[2] == "list":
        assert "--all" in argv and "--json" in argv and "--limit" in argv
        result = [t for t in tasks if t["external_ref"] == ref]
        if mode == "duplicate":
            result *= 2
        print(json.dumps(result))
    else:
        assert argv[2] == "create" and argv[argv.index("--status") + 1] == "deferred"
        write(argv)
        task = {"id": "tk-123", "external_ref": ref, "status": "deferred"}
        Path("tasks").write_text(json.dumps(tasks + [task]))
        print(json.dumps(task))
PY
chmod +x gh
ln -s gh bd

python3 -IB - "$root/lib" <<'PY'
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from cti_publish import Deferred, publish, beads
from cti_feeds import EPSS_URL

repo = "org/example"
kev = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
first = {"key": "cti:cve:CVE-2025-12345", "score": 95, "citations": [kev, "https://api.osv.dev/v1/querybatch"]}
second = {"key": "cti:ghsa:GHSA-2345-cfgh-6789", "score": 50,
          "citations": ["https://github.com/advisories/GHSA-2345-cfgh-6789", kev]}
a, b = "a" * 32, "b" * 32
first.update(verified=True, packages={a})
second.update(verified=True, packages={b})
checks = 0
def check(ok):
    global checks
    assert ok
    checks += 1

def emitted():
    return Path("writes").read_text().splitlines() if Path("writes").exists() else []

def body():
    return json.loads(Path("issue").read_text())["body"]

def refuse(action, findings, mode, *extra):
    before = emitted()
    Path("mode").write_text(json.dumps(mode))
    try:
        action(repo, findings, *extra)
    except Deferred as exc:
        check("FAKE_CREDENTIAL" not in str(exc) and emitted() == before)
    else:
        raise AssertionError(f"expected deferral for {mode}")
    finally:
        Path("mode").unlink()

publish(repo, [])
check(not emitted())
for mode in ("outage", "malformed", "oversize", "truncated", "incomplete", "errors", "moved",
             "ambiguous", "archived", "disabled"):
    refuse(publish, [first], mode)
missing_verify = {k: v for k, v in first.items() if k != "verified"}
for variant in (dict(first, key="cti:cve:CVE-2025-12345\n@all"),
                missing_verify, dict(first, packages=set()), dict(first, packages={"package-name"}),
                dict(first, verified=False), dict(first, score=True),
                dict(first, citations=[kev]),
                dict(first, citations=[kev, "https://nvd.nist.gov/vuln/detail/CVE-2025-98765"]),
                dict(first, citations=[kev, "https://api.github.com/repos/org/other/dependabot/alerts/1"]),
                dict(first, citations=[]), dict(first, citations=["https://bad.test/?key=FAKE_CREDENTIAL"])):
    refuse(publish, [variant], "")
publish(repo, [first])
check(len(emitted()) == 1 and "<!-- ralph-cti:digest:" in body() and "+1 new, -0 resolved" in body())
check("CVE-2025-12345" in body() and "hxxps://www[.]cisa[.]gov" in body() and "https://" not in body())
publish(repo, [dict(first, citations=list(reversed(first["citations"])))])
Path("mode").write_text(json.dumps("paged"))
publish(repo, [dict(first, score=20), first])
Path("mode").unlink()
publish(repo, [])
check(len(emitted()) == 1)  # Feed window expiry is not a resolution.
for mode in ("foreign", "duplicate", "edited", "tamper", "closed", "fuzzy"):
    refuse(publish, [second], mode)
publish(repo, [second])
check(len(emitted()) == 2 and first["key"] in body() and second["key"] in body())
publish(repo, [second, first])
check(len(emitted()) == 2)
refuse(publish, [second], "", [first["key"]])
refuse(publish, [second], "", {first["key"]: {b}})
publish(repo, [second], {first["key"]: {a}})
check(len(emitted()) == 3 and "+0 new, -1 resolved" in body() and first["key"] not in body())
publish(repo, [second], {first["key"]: {a}})
check(len(emitted()) == 3)
refuse(publish, [second], "", {second["key"]: {b}})
publish(repo, [], {second["key"]: {b}})
publish(repo, [], {second["key"]: {b}})
check(len(emitted()) == 4 and "+0 new, -1 resolved" in body() and second["key"] not in body())
enriched = dict(first, verified=True, citations=[
    "https://api.github.com/repos/org/example/dependabot/alerts/23",
    "https://nvd.nist.gov/vuln/detail/CVE-2025-12345", EPSS_URL])
publish(repo, [enriched])
publish(repo, [enriched])
check(len(emitted()) == 5 and "nvd[.]nist[.]gov" in body() and "https://" not in body())
publish(repo, [dict(enriched, packages={b})])
check(len(emitted()) == 6 and a in body() and b in body())
publish(repo, [enriched])
check(len(emitted()) == 6 and a in body() and b in body())
refuse(publish, [], "", {first["key"]: {a}})
refuse(publish, [], "", {first["key"]: {b}})
publish(repo, [], {first["key"]: {a, b}})
check(len(emitted()) == 7 and first["key"] not in body())
# An open-advisory digest is a disclosure anywhere but a private repository.
for mode in ("public", "internal", "unknown"):
    refuse(publish, [first], mode)
for flag in ("yes", 1, None):
    refuse(publish, [first], "public", None, flag)
refuse(publish, [first], "unknown", None, True)
Path("mode").write_text(json.dumps("public"))
publish(repo, [first], None, True)
Path("mode").unlink()
check(len(emitted()) == 8 and first["key"] in body())
refuse(beads, [missing_verify], "")
refuse(beads, [first], "malformed")
refuse(beads, [first], "outage")
beads(repo, [first])
beads(repo, [first])
check(len(emitted()) == 9 and "CVE-2025-12345" in emitted()[-1] and "https://" not in emitted()[-1])
refuse(beads, [first], "duplicate")
Path(".ralph/beads/tasks.db").unlink()
Path(".ralph/beads/tasks.db").symlink_to(Path.cwd() / "writes")
refuse(beads, [first], "")
print(f"TOTAL: {checks} passed, 0 failed")
PY
