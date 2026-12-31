"""Effects of an explicit fresh scan. No action takes a saved report as input."""
import json
import os
from pathlib import Path
import re
import subprocess

import cti_publish
from cti_assets import affected
from cti_evidence import digest, defang

LIB = Path(__file__).resolve().parent


def _package(repo, asset):
    # Version-independent so a fixed pin can prove the same package is safe.
    return digest([repo.lower(), asset["ecosystem"], asset["name"]])[:32]


def resolved(doc, key):
    """Return only package fingerprints proven unaffected by this fresh scan."""
    if doc["incomplete"] or any(f["key"] == key for f in doc["findings"]):
        return set()
    if not any(r["source"] in ("kev", "nvd") and "cti:cve:" + r["cve"] == key
               for r in doc["evidence"]):
        return set()
    safe = set()
    for row in doc["evidence"]:
        if row["source"] not in ("ghsa", "dependabot") or "cti:cve:" + row.get("cve", "") != key:
            continue
        assets = [a for a in doc["assets"] if a["ecosystem"] == row["ecosystem"]
                  and a["name"] == row["name"]]
        if not assets or not all(affected(a["version"], row.get("range")) is False for a in assets):
            return set()
        safe.add(_package(doc["repo"], row))
    return safe


def _synapse_enabled():
    url = os.environ.get("SYNAPSE_URL", "")
    tenant = os.environ.get("SYNAPSE_TENANT", "")
    return bool(re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", tenant) and
                (re.fullmatch(r"http://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", url)
                 or (os.environ.get("SYNAPSE_TOKEN") and
                     re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", url))))


def memory(repo, findings, learn, sync):
    sync = sync and _synapse_enabled()
    if not findings or not (learn or sync):
        return
    payload = []
    for f in findings:
        key = f["key"]
        identifier = digest([repo.lower(), key])[:24]
        severity = "high" if f["score"] >= 60 else "medium" if f["score"] >= 30 else "low"
        summary = f'{key} observed in {defang(repo)}. Review affected pins in the CTI brief.'
        document = dict(doc_id="ralph-cti-" + identifier, source_system="ralph",
                        source_uri="ralph://cti/" + identifier, title=key,
                        content_type="text/plain", language="en", owners=["agent:ralph"],
                        metadata=dict(kind="ralph_cti", verified=True, theme=key),
                        content=summary + " Evidence " + " ".join(map(defang, f["citations"])))
        payload.append("\t".join((identifier, key, severity, summary, json.dumps(document))) + "\n")
    names = ["PATH", "HOME"]
    if sync:
        names += ["SYNAPSE_URL", "SYNAPSE_TENANT", "SYNAPSE_PRINCIPAL", "SYNAPSE_TOKEN"]
    env = {k: os.environ[k] for k in names if k in os.environ}
    env.update(RUN_ID="cti-" + digest(repo)[:12], VERBOSE="false")
    try:
        subprocess.run(["bash", "--noprofile", "--norc", "-euo", "pipefail", "-c",
                        'source "$1/cti.sh"; _cti_memory "$@"', "cti", str(LIB),
                        str(int(learn)), str(int(sync))], input="".join(payload).encode(),
                       env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=90)
    except (OSError, subprocess.SubprocessError):
        if learn:
            raise cti_publish.Deferred() from None


def apply(args, doc):
    repo = doc["repo"]
    # Keep the best evidence per key, but retain every verified package binding.
    best = {}
    for f in doc["findings"]:
        if f["verified"] is True:
            index = f["asset"]
            if type(index) is not int or not 0 <= index < len(doc["assets"]):
                return 75
            item = best.setdefault(f["key"], dict(f, packages=set()))
            item["packages"].add(_package(repo, doc["assets"][index]))
    findings = list(best.values())
    if len(findings) > 20 or len(args.resolve) > 20:
        return 75
    proofs = {key: resolved(doc, key) for key in args.resolve}
    if not all(proofs.values()):
        return 75
    try:
        if args.publish:
            cti_publish.publish(repo, findings, proofs, allow_public=args.allow_public is True)
        if args.beads:
            cti_publish.beads(repo, findings)
        if args.learn or args.sync:
            memory(repo, findings, args.learn, args.sync)
    except cti_publish.Deferred:
        return 75
    return 0
