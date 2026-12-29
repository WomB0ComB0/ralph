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

## Implemented contracts

**Policy.** A single configured identity can be selected implicitly. Multiple
targets require an exact `--repo`. Keep the policy outside the operator's
`.ralph/` tree. Never pass a credential in a custom URL. The following is an
example policy using reserved example names. It enables no inventory upload.

```json
{
  "targets": {"acme/widget": "/srv/readonly/widget"},
  "feeds": ["kev", "ghsa", "nvd", "epss"],
  "allowed_urls": ["https://feeds.example.org/public.json"],
  "custom": [{"url": "https://feeds.example.org/public.json", "format": "json"}],
  "watch": {"acme/widget": ["T1059.001", "sample.example", "192.0.2.1"]}
}
```

A JSON feed is an array of objects such as `{"attack":"T1059.001"}`, with one
typed field from `attack`, `indicator`, `cve` or `ghsa`. STIX bundles
(`stix`) support 2.1 literal value equality indicators, MITRE technique
references and CVE references. RSS and Atom (`rss`, `atom`) extract only CVE
and GHSA IDs from titles. XML declarations that introduce entities and CDATA are
rejected. Unwatched custom claims are discarded. A watch match indicates a topic
of interest, never proof of compromise. Feed transport checks every DNS answer,
connects to a checked numeric address with the original TLS hostname, and
refuses redirects. These restrictions apply to passive feed reads. Synapse is
an independently configured trusted service.

**Evidence.** In `brief.json`, `findings[].asset` indexes `assets` and
`findings[].evidence` indexes `evidence` with zero-based positions. The
first row supports the primary claim. Related rows corroborate the CVE or
contribute scoring evidence. `evidence_digest` commits to the selected pin and
source projections. The collection timestamp records the oldest collection in
the snapshot, including reused evidence on partial retries.
A verified match has a numeric pin in a supported advisory range or a matching
OSV version query, plus the same CVE in KEV or NVD. The second source confirms
the identifier. It need not independently confirm the package range. Standalone
GHSAs, OSV mirror IDs, watched IOCs, technique IDs and unpinned versions remain
leads. Confidence codes 90, 60 and 30 mean corroborated, matching pin and lead.
They are ordinal labels. Priority sums rounded `3*CVSS + 15*EPSS`, 30 each
for KEV or a malware advisory, 10 each for direct and runtime/workflow context,
5 for a matched pin and 60 for an open secret-scanning alert, capped at 100.

**Limits.** A single private snapshot per target doubles as a 15-minute cache.
Each output is at most 2 MiB. New collections invalidate derived drafts.
A partial scan retries incomplete source groups after replaying the prior
snapshot and checking the same policy and inventory. New package CVEs trigger
fresh corroboration queries. Partial retries retain the original cache deadline.
Forced refresh and external actions always bypass cached projections.
Opt-in OSV sends up to 1,024 distinct eligible package pins in batches of 100.
A pass allows three extra batch requests for continuation tokens. Unfinished
pages, unsupported identifiers and failed requests leave an explicit gap.
Each HTTPS read permits 4 MiB and eight seconds. A custom parser accepts 1 MiB
and 500 projected claims. Inventory visits at most 20,000 entries, 12 levels,
128 recognized files, 2 MiB per file and 8 MiB total, yielding up to 1,024
observations. Numeric comparisons support simple comma-conjoined bounds.
Dynamic workflow expressions, general YAML evaluation, dependency solving and
runtime execution are outside this profile. The operator lock is local. Run one
publisher per identity. More than 20 verified keys in an action, 500 GitHub
issues in the lookup, or an ambiguous/edited/closed digest defers publication.
Signal resolutions and skill approvals remain human decisions. See the
[operator guide](../README.md#defensive-threat-intelligence) for commands.

**Offline model contract.** Set `RALPH_CTI_IMAGE` to a locally installed,
audited image by full name and SHA-256 digest. Its entrypoint must contain the
inference engine and weights, read one prompt on stdin and write only a JSON
object to stdout. The first pass returns `{"items":[{"ref":0,"focus":"version"}]}`
with one ordered entry per position, choosing version, reachability or
provenance. The second pass uses `decision` with retain or challenge instead.
The maximum is 12 findings, 32 KiB input, 8 KiB output and 60 seconds per
pass. The Ralph supervisor wraps an output validator. Raw replies stay off
disk. Docker runs without pulls, host mounts or external networking, with a
read-only filesystem, no capabilities and CPU, memory and process limits.
Review suggestions in `review.json` cannot be combined with apply. Match
`brief_digest` to the current brief before consuming any derived artifact.
Sigma drafts use `|expand` placeholders. A human must map telemetry fields
and bind the cited value in a compatible backend before testing.

### References

- [CISA KEV](https://www.cisa.gov/known-exploited-vulnerabilities-catalog)
- [GitHub global advisory API](https://docs.github.com/en/rest/security-advisories/global-advisories)
- [OSV batch contract](https://google.github.io/osv.dev/post-v1-querybatch/)
- [NVD vulnerabilities API](https://nvd.nist.gov/developers/vulnerabilities)
- [FIRST EPSS](https://www.first.org/epss/api)
- [Sigma placeholders](https://sigmahq.io/sigma-specification/specification/sigma-rules-specification.html#placeholders)
- [OWASP SSRF guidance](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)
