# Defensive threat intelligence in Ralph

## Boundary and operator experience

Run from a trusted operator directory with a trusted Ralph installation, PATH and
credentials. Bind each GitHub identity to exactly one absolute local asset root
in an operator-owned JSON file. Never infer authority from git remotes, discovery,
the scanned tree, report text or a model. CTI dispatches before load_config
because that function executes project shell code. CLI --config takes precedence
over RALPH_CTI_CONFIG and then ~/.config/ralph/cti.json.

```json
{
  "targets": {"acme/widget": "/srv/readonly/widget"},
  "feeds": ["kev", "ghsa"],
  "allowed_urls": [],
  "custom": []
}
```

```sh
ralph cti scan --repo acme/widget --once
ralph cti report --repo acme/widget
ralph cti detect --repo acme/widget
ralph cti scan --repo acme/widget --learn --sync --apply
ralph cti scan --repo acme/widget --publish --apply
ralph cti scan --repo acme/widget --beads --apply
ralph cti scan --repo acme/widget --analyze --sandbox
```

A scan is one bounded pass. A timer supplies repetition. Scan, report and detect
are local by default. Report replays saved evidence offline. Each external write
requires its named switch and --apply on a fresh scan. Beads queues review only.
For code-scanning numbers only, an operator may separately invoke triage
--fix-security. That flow retains its own target checks, branch and PR gates.
CTI has no git write, merge, remediation execution, blocking or deployment path.

## Data and trust model

1. **Collector** reads local manifests as data. Read-only adapters collect KEV
   and GitHub advisories including malware, with explicit options for OSV,
   repo alerts, NVD and EPSS. Package queries can disclose inventory, so require
   explicit consent. Custom JSON, restricted STIX 2.1, RSS and Atom adapters
   require exact HTTPS URL matches, public DNS answers, pinned transport and no
   redirects. Never fetch an indicator or follow an embedded link.
2. **Correlator** joins ecosystem, canonical name and version evidence. Unknown
   ranges remain leads. Scores use exploitation, severity, probability and
   dependency or workflow context. A declared dependency cannot prove runtime
   reachability. Keep unmatched public advisories out of the digest.
3. **Verifier** reconstructs every finding from typed source projections and
   inventory. Distinguish a version match from independent corroboration of an
   advisory identifier. Mirrors, optional scores and model votes cannot create
   a second source. Withhold unverifiable claims. A partial window or a failed
   source cannot establish resolution.
4. **Reviewer** may rank or flag existing records in a bounded offline sandbox.
   Discard prose and unknown references. Instructions in metadata, fence
   breakers, terminal codes, model replies and retrieved text have no authority.
   Fence and defang the projected fields. Never pass raw descriptions, alert
   secrets, arbitrary URLs, shell fragments or model text to a second stage.

Version 1 artifacts under .ralph/artifacts/cti/ carry repository, observation
time, coverage, sanitized source and manifest evidence, and derivable findings.
A source projection identifies its feed, provenance URL, timestamp and structured
claim (vulnerability, indicator or attack-pattern). A finding references evidence
and includes a stable key, confidence, priority, and verification state. This is
a restricted STIX-inspired schema, not a general STIX interpreter. Treat local
state and the operator configuration as trusted. Rechecking consistency cannot
authenticate an attacker who rewrites all evidence. Reject symlinks at storage
boundaries. Use private atomic files, finite cache lifetimes and bounded snapshots.

| Failure | Result |
|---|---|
| Unknown target, unsafe path, malformed policy or evidence | Refuse the operation before side effects |
| Invalid IOC or ID, missing evidence, uncertain version | Reject the claim or retain an explicitly unverified lead |
| Optional source or EPSS unavailable | Preserve supported results and mark gaps |
| Synapse unavailable or tenant unset | Continue locally without cross-repo memory |
| Incomplete coverage, ambiguous ownership, failed lookup or concurrent writer | Defer unsafe updates and never infer a fix from absence |
| Sandbox unavailable or ungrounded model output | No unsandboxed fallback or model-authored action |

## Delivery and verification

1. Write offline tests first, then wire Bash dispatch, inventory, passive
   adapters, deterministic gates, defanging and JSON/Markdown replay.
2. Add verified-only Signals, human resolution through Skills probation, scoped
   Synapse documents, idempotent Beads review tasks and a single marker-owned
   GitHub issue per repository. Update the digest only on a state change.
3. Add supervised sandbox review, validated draft detections and an opt-in
   read-only patrol intersection. Test replay, malicious inputs, outages, partial
   windows, concurrent attempts and control-file immutability in tests/run_all.sh.
