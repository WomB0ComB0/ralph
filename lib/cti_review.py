"""Two constrained local model passes. Neither pass can supply a factual claim."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

LIB = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(LIB))

from cti_custom import require, unique
from cti_evidence import digest, fence

ROLES = {
    "focus": ("Correlator", ("version", "reachability", "provenance")),
    "decision": ("Adversarial Verifier", ("retain", "challenge")),
}


def check(data, field, count):
    """One closed-vocabulary decision per position. No text is carried forward."""
    payload = json.loads(data, object_pairs_hook=unique)
    require(isinstance(payload, dict) and payload.keys() == {"items"})
    items = payload["items"]
    require(type(items) is list and len(items) == count)
    for i, item in enumerate(items):
        require(type(item) is dict and item.keys() == {"ref", field}
                and type(item["ref"]) is int and item["ref"] == i and item[field] in ROLES[field][1])
    return items


def _worker(image, field, count):
    # This child alone reads untrusted stdout. Never let it reach supervisor logs.
    argv = ["docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
            "--pids-limit=64", "--cpus=2", "--memory=4g", "--log-driver=none",
            "--cidfile=container.id", "-i", image]
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            raw = proc.stdout.read(8193)
            require(len(raw) <= 8192 and proc.wait() == 0)
            items = check(raw, field, count)
        finally:
            if proc.poll() is None:
                proc.kill()
    print(json.dumps({"items": items}))


def _ask(image, field, observations):
    role, choices = ROLES[field]
    duty = ("Select the most important manual check for each observation." if field == "focus" else
            "Challenge weak version matches, missing evidence and unsupported conclusions. "
            "Retain only grounded prioritizations. A vote cannot verify a claim.")
    prompt = (role + ". " + duty + ' Return only JSON {"items":[{"ref":0,"' + field +
              '":"' + choices[0] + '"}]}. Include every ref in order. Allowed ' + field +
              " values are " + ", ".join(choices) + ".\n" +
              fence(json.dumps(observations, separators=(",", ":"))) + "\n")
    require(len(prompt.encode()) <= 32768)
    # Do not inherit a remote Docker context, registry credentials, arbitrary
    # environment, project mount, agent config, or the operator's home directory.
    with tempfile.TemporaryDirectory(dir="/tmp") as work:
        env = {"PATH": os.environ["PATH"], "HOME": work, "DOCKER_CONFIG": work}
        args = [sys.executable, "-IB", str(LIB / "process_supervisor.py"),
                "--state-file", "boundary", "--log-file", "result", "--",
                sys.executable, "-IB", str(LIB / "cti_review.py"), image, field, str(len(observations))]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env=env, cwd=work) as proc:
            try:
                proc.communicate(prompt.encode(), timeout=60)
                require(proc.returncode == 0)
                return check((Path(work) / "result").read_bytes(), field, len(observations))
            finally:
                if proc.poll() is None:
                    proc.terminate()  # Supervisor forwards termination to the isolated group.
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                # A timed-out Docker client can leave the sandbox in the daemon.
                cid = Path(work) / "container.id"
                if cid.exists() and re.fullmatch("[a-f0-9]{64}", cid.read_text().strip()):
                    subprocess.run(["docker", "rm", "-f", cid.read_text().strip()], env=env,
                                   cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=5, check=False)


def analyze(doc):
    image = os.environ.get("RALPH_CTI_IMAGE", "")
    require(re.fullmatch(r"[a-z0-9][a-z0-9./_-]{0,150}@sha256:[0-9a-f]{64}", image))
    observed = []
    for i, f in enumerate(doc["findings"][:12]):
        asset = doc["assets"][f["asset"]] if f["asset"] is not None else {}
        observed.append(dict(ref=i, key=f["key"], score=f["score"], verified=f["verified"],
                             version=asset.get("version"), match=f["version_match"],
                             direct=asset.get("direct"), surface=asset.get("surface"),
                             citations=f["citations"][:4]))
    if observed:
        focus = _ask(image, "focus", observed)
        for obs, item in zip(observed, focus):
            obs.update(item)
        decisions = _ask(image, "decision", observed)
        result = [dict(a, **b) for a, b in zip(focus, decisions)]
    else:
        result = []
    return dict(schema_version=1, review_only=True, brief_digest=digest(doc), items=result)


if __name__ == "__main__":
    try:
        _worker(sys.argv[1], sys.argv[2], int(sys.argv[3]))
    except Exception:
        sys.exit(1)
