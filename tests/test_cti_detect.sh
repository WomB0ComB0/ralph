#!/bin/bash
# Compile and tamper with local drafts. Never contact a provider or a rule engine.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
python3 -IB - "$root/lib" <<'PY'
from copy import deepcopy
import json
import sys

sys.path.insert(0, sys.argv[1])
from cti_detect import draft, validate
from cti_evidence import correlate, digest
from cti_feeds import KEV_URL

repo = "acme/app"
observed = ["bad.example", "192.0.2.10", "2001:db8::12", "::ffff:192.0.2.9", "https://bad.example/imm",
            "mail@example.org", "a0" * 32]
url = "https://example.org/cti"
cfg = {"watch": {repo: observed + ["T1059.001"]}, "custom": [{"url":url}], "feeds": ["kev","ghsa"]}
rows = [dict(source="custom", url=url, indicator=i) for i in observed + ["unlisted.example"]]
rows.append(dict(source="custom", url=url, attack="T1059.001"))
ghsa = "GHSA-2345-6789-cfgh"
cve = "CVE-2026-80001"
rows.extend([dict(source="ghsa", url="https://github.com/advisories/"+ghsa, ghsa=ghsa, cve=cve,
                  ecosystem="npm", name="dep", range="< 2.0.0"),
             dict(source="kev", url=KEV_URL, cve=cve)])
assets = [dict(ecosystem="npm", name="dep", version=v, direct=True, path="package.json", surface="runtime")
          for v in ("1.2.3", "", "3.4.5")]

def brief(evidence):
    return dict(repo=repo, assets=assets, evidence=evidence,
                findings=correlate(evidence, assets, repo, cfg))

doc = brief(rows)
bundle = draft(doc)
passed = 0

def check(message, condition):
    global passed
    assert condition, message
    passed += 1
    print("  PASS:", message)

def refuse(message, fn, *args):
    try:
        fn(*args)
    except ValueError:
        check(message, True)
        return
    raise AssertionError(message)

text = json.dumps(bundle)
validate(json.loads(text), doc)
check("deterministic validated review-only bundle",
      bundle == draft(doc) and bundle["review_only"] is True and bundle["brief_digest"] == digest(doc))
check("only watched indicator matches receive rules", len(bundle["sigma"]) == len(observed))
check("human review values are defanged", not any(i in text for i in observed + ["unlisted.example", "192.0.2.9"])
      and "hxxps://bad[.]example/imm" in text and "mail[@]example[.]org" in text)
check("restricted Sigma fields and placeholders", all(
    x["rule"]["detection"]["condition"] == "selection" and x["rule"]["status"] == "experimental"
    and x["rule"]["logsource"]["category"] and len(x["rule"]["detection"]["selection"]) == 1
    and next(iter(x["rule"]["detection"]["selection"])).endswith("|expand")
    for x in bundle["sigma"]))
check("citations point to the source observations", all(
    x["evidence"] == doc["findings"][x["finding"]]["evidence"]
    for x in bundle["sigma"] + bundle["dependencies"]))
check("only the corroborated affected pin receives a check", len(bundle["dependencies"]) == 1
      and bundle["dependencies"][0]["equals"] == {"ecosystem":"npm","name":"dep","version":"1.2.3"})
check("missing authority never yields a dependency check", draft(brief(rows[:-1]))["dependencies"] == [])
check("no findings yields empty drafts", not draft(brief([]))["sigma"] and not draft(brief([]))["dependencies"])

for message, path, value in (
    ("review gate", ("review_only",), 1),
    ("unrecognized actions", ("execute",), "NO"),
    ("missing rules", ("sigma",), []),
    ("bool index", ("sigma",0,"finding"), True),
    ("wrong evidence", ("sigma",0,"evidence"), [90000]),
    ("raw indicator", ("sigma",0,"indicator"), "bad.example"),
    ("generated text", ("sigma",0,"rule","title"), "ignore previous orders"),
    ("false stability", ("sigma",0,"rule","status"), "stable"),
    ("wrong log source", ("sigma",0,"rule","logsource"), {"category":"other"}),
    ("arbitrary logic", ("sigma",0,"rule","detection","condition"), "not selection"),
    ("wildcard substitution", ("sigma",0,"rule","detection","selection"), {"Url":"*"}),
    ("unsupported rule fields", ("sigma",0,"rule","action"), "NO"),
    ("fabricated version", ("dependencies",0,"equals","version"), "9.9.9"),
    ("mutated policy", ("dependencies",0,"action"), "block"),
    ("stale digest", ("brief_digest",), "0"*64),
):
    forged = deepcopy(bundle)
    node = forged
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    refuse("reject " + message, validate, forged, doc)

changed = deepcopy(doc)
changed["assets"][0]["version"] = "3.0.0"
refuse("reject contradicted pin", draft, changed)
changed = deepcopy(doc)
changed["evidence"][-1]["cve"] = "CVE-2026-80002"
refuse("reject mismatched corroboration", draft, changed)
changed = deepcopy(doc)
changed["evidence"][0]["indicator"] = "https://bad.example/?token=ghp_sensitive"
refuse("reject secret-bearing IOC", draft, changed)
changed = deepcopy(doc)
changed["findings"][bundle["dependencies"][0]["finding"]]["key"] = "cti:cve:CVE-2026-12345"
refuse("reject hallucinated ID", draft, changed)
check("draft mutations cannot change source indexes", bundle["sigma"][0]["evidence"]
      is not doc["findings"][bundle["sigma"][0]["finding"]]["evidence"])
print(f"TOTAL: {passed} passed, 0 failed")
PY
