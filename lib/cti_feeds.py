"""Bounded passive HTTPS readers. Only projected evidence leaves this module."""

import http.client
import ipaddress
import json
import math
import re
import signal
import socket
import ssl
import subprocess
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

from cti_assets import ECOSYSTEMS, affected, canonical_name

KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
OSV_URL = "https://api.osv.dev/v1/querybatch"
NVD_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"
EPSS_URL = "https://api.first.org/data/v1/epss"
MAX_BYTES = 4 * 1024 * 1024
TIMEOUT = 8

CVE = re.compile(r"CVE-[0-9]{4}-[0-9]{4,19}")
GHSA = re.compile(r"GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}")
HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


def _require(valid):
    if not valid:
        raise ValueError("invalid feed or response")


def _json(raw):
    def unique(pairs):
        obj = dict(pairs)
        _require(len(pairs) == len(obj))
        return obj

    return json.loads(raw, object_pairs_hook=unique, parse_constant=lambda _: _require(False))


def _public(ip):
    # Older Python releases mark some transition addresses as globally routable.
    if not ip.is_global or ip.is_reserved or ip.is_multicast or ip.is_loopback:
        return False
    if ip.version == 6:
        return not (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.is_site_local)
    return ip not in ipaddress.ip_network("192.88.99.0/24")


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Validate the whole answer and bind directly to one numeric endpoint."""

    def connect(self):
        records = socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM)
        _require(records and all(_public(ipaddress.ip_address(r[4][0])) for r in records))
        # Prefer IPv4 on hosts where DNS includes AAAA but IPv6 routing is absent.
        family, kind, proto, _, addr = min(records, key=lambda r: r[0] != socket.AF_INET)
        with socket.socket(family, kind, proto) as raw:
            raw.settimeout(TIMEOUT)
            raw.connect(addr)
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _timeout(signum, frame):
    raise TimeoutError("feed deadline")


def fetch(url, body=None, *, token=None):
    """Exact URLs come from trusted policy or adapter constants. No proxy or redirects."""
    _require(len(url) <= 2048 and re.fullmatch(r"[!-~]+", url) and "\\" not in url)
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    _require(parsed.scheme == "https" and parsed.netloc == host and HOST.fullmatch(host)
             and len(host) <= 253 and "#" not in url and not parsed.path.startswith("//"))
    headers = {"User-Agent": "ralph-defensive-cti/1"}
    if token:
        _require(host == "api.github.com" and re.fullmatch(r"[A-Za-z0-9_\-]{1,1024}", token))
        headers["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        _require(url == OSV_URL)
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()

    # CTI runs synchronously on the CLI main thread. Include DNS and slow streams
    # in the wall-clock deadline, in addition to the socket inactivity timeout.
    old_handler = signal.signal(signal.SIGALRM, _timeout)
    signal.setitimer(signal.ITIMER_REAL, TIMEOUT)
    try:
        context = ssl.create_default_context()
        context.keylog_filename = None
        conn = _PinnedHTTPS(host, timeout=TIMEOUT, context=context)
        try:
            path = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
            conn.request("POST" if data else "GET", path, data, headers)
            with conn.getresponse() as response:
                _require(response.status == 200)
                expected = response.length
                _require(expected is None or 0 <= expected <= MAX_BYTES)
                raw = response.read(MAX_BYTES + 1)
                _require(len(raw) <= MAX_BYTES and (expected is None or len(raw) == expected))
                return raw
        finally:
            conn.close()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old_handler)


def _ids(ghsa=None, cve=None):
    ids = {}
    if ghsa is not None:
        _require(GHSA.fullmatch(ghsa))
        ids["ghsa"] = ghsa
    if cve is not None:
        _require(CVE.fullmatch(cve))
        ids["cve"] = cve
    _require(ids)
    return ids


def _kev():
    catalog = _json(fetch(KEV_URL))
    entries = catalog["vulnerabilities"]
    _require(isinstance(entries, list) and type(catalog["count"]) is int
             and catalog["count"] == len(entries) <= 5000)
    return [{"source": "kev", "url": KEV_URL, **_ids(cve=e["cveID"])} for e in entries], False


def _package(pkg, bounds):
    eco = pkg["ecosystem"]
    row = {"ecosystem": eco, "name": canonical_name(eco, pkg["name"])}
    # Preserve a lead but discard prose or unsupported range syntax.
    if isinstance(bounds, str) and re.fullmatch(r"[0-9.,<>= ]{1,160}", bounds) and affected("0", bounds) is not None:
        row["range"] = bounds
    return row


def _score(value, upper):
    _require(type(value) in (int, float, str))
    score = float(value)
    _require(math.isfinite(score) and 0 <= score <= upper)
    return score


def _ghsa(kind):
    since = datetime.now(timezone.utc) - timedelta(days=1)
    query = urlencode({"type": kind, "modified": ">=" + since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "per_page": 100, "sort": "updated"})
    entries = _json(fetch("https://api.github.com/advisories?" + query))
    _require(isinstance(entries, list) and len(entries) <= 100)
    rows = []
    partial = len(entries) == 100
    for entry in entries:
        if entry.get("withdrawn_at"):
            continue
        _require(entry.get("type", kind) == kind)
        ids = _ids(entry["ghsa_id"], entry.get("cve_id"))
        row = {"source": "ghsa", "url": "https://github.com/advisories/" + ids["ghsa"], **ids}
        if kind == "malware":
            row["malware"] = True
        score = (entry.get("cvss") or {}).get("score")
        if score is not None:
            row["cvss"] = _score(score, 10)
        _require(isinstance(entry["vulnerabilities"], list))
        for item in entry["vulnerabilities"]:
            if item["package"]["ecosystem"] not in ECOSYSTEMS:
                continue
            try:
                pkg = _package(item["package"], item.get("vulnerable_version_range"))
            except ValueError:
                partial = True
                continue
            rows.append({**row, **pkg})
            _require(len(rows) <= 1000)
    return rows, partial


_OSV_ECOSYSTEM = {
    "npm": "npm", "pip": "PyPI", "rust": "crates.io", "actions": "GitHub Actions",
    "go": "Go", "maven": "Maven",
}


_OSV_BATCH = 100
_OSV_CONTINUATIONS = 3


def _osv_page(batch, rows, seen):
    # Match each result to its original package, even on a sparse continuation.
    queries = []
    for (eco, name, version), token in batch:
        query = {"package": {"ecosystem": _OSV_ECOSYSTEM[eco], "name": name}, "version": version}
        if token:
            query["page_token"] = token
        queries.append(query)
    results = _json(fetch(OSV_URL, {"queries": queries}))["results"]
    _require(isinstance(results, list) and len(results) == len(batch))
    more, partial = [], False
    for (pin, _), result in zip(batch, results):
        eco, name, version = pin
        token = result.get("next_page_token", "")
        _require(type(token) is str and len(token) <= 2048)
        if token:
            if (pin, token) in seen:
                partial = True
            else:
                seen.add((pin, token))
                more.append((pin, token))
        vulns = result.get("vulns", [])
        _require(isinstance(vulns, list))
        for vuln in vulns:
            identifier = vuln["id"]
            if GHSA.fullmatch(identifier):
                ids = {"ghsa": identifier}
            elif CVE.fullmatch(identifier):
                ids = {"cve": identifier}
            else:
                partial = True
                continue
            # Only retain supported IDs. Page tokens and prose stay in memory.
            if len(rows) >= 1000:
                return [], True
            rows.append({"source": "osv", "url": OSV_URL, "ecosystem": eco,
                         "name": name, "version": version, **ids})
    return more, partial


def _osv(assets):
    # Only the explicit OSV option sends package coordinates to a third party.
    pins = dict.fromkeys((a["ecosystem"], a["name"], a["version"]) for a in assets
                         if a["version"] and a["ecosystem"] in _OSV_ECOSYSTEM)
    _require(len(pins) <= 1024)
    # Prioritize first visits. Up to eleven initial batches and three requests
    # for pending tokens, with no per-package retry loop.
    pending = [(pin, "") for pin in pins]
    rows, seen, partial = [], set(), False
    budget = (len(pins) + _OSV_BATCH - 1) // _OSV_BATCH + _OSV_CONTINUATIONS
    for _ in range(budget):
        if not pending or len(rows) >= 1000:
            break
        batch, pending = pending[:_OSV_BATCH], pending[_OSV_BATCH:]
        try:
            more, truncated = _osv_page(batch, rows, seen)
        except (OSError, http.client.HTTPException, ValueError, TypeError, LookupError,
                AttributeError, OverflowError, RecursionError):
            # Preserve earlier pages, but do not amplify an outage.
            return rows, True
        pending.extend(more)
        partial |= truncated
    return rows, partial or bool(pending)


def _alerts(repo, kind, token):
    # Same three open-alert endpoints as triage_scan_repo. Preserve numeric IDs
    # and structured ranges without passing summaries, paths or secret values to TSV.
    base = f"https://api.github.com/repos/{repo}/{kind}/alerts"
    entries = _json(fetch(base + "?state=open&per_page=30", token=token))
    _require(isinstance(entries, list) and len(entries) <= 30)
    rows = []
    partial = len(entries) == 30
    for item in entries:
        if item["state"] != "open":
            continue
        number = item["number"]
        _require(type(number) is int and 0 < number < 10**12)
        row = {"source": kind, "number": number, "url": f"{base}/{number}"}
        if kind == "dependabot":
            advisory = item["security_advisory"]
            if advisory.get("withdrawn_at"):
                continue
            row.update(_ids(advisory["ghsa_id"], advisory.get("cve_id")))
            try:
                row.update(_package(item["dependency"]["package"],
                                    item["security_vulnerability"].get("vulnerable_version_range")))
            except ValueError:
                partial = True
                continue
        rows.append(row)
    return rows, partial


def _nvd(ids):
    data = _json(fetch(NVD_URL + "?cveIds=" + ",".join(ids[:50])))
    entries = data["vulnerabilities"]
    _require(isinstance(entries, list) and len(entries) <= 50)
    rows = []
    for entry in entries:
        cve = entry["cve"]
        identifier = cve["id"]
        _require(identifier in ids[:50])
        if cve.get("vulnStatus") == "Rejected":
            continue
        row = {"source": "nvd", "cve": identifier,
               "url": "https://nvd.nist.gov/vuln/detail/" + identifier}
        metrics = cve.get("metrics", {})
        for field in ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30", "cvssMetricV2"):
            if metrics.get(field):
                values = metrics[field]
                metric = next((m for m in values if m.get("type") == "Primary"), values[0])
                row["cvss"] = _score(metric["cvssData"]["baseScore"], 10)
                break
        rows.append(row)
    return rows, len(ids) > 50 or data.get("totalResults", len(entries)) > len(entries)


def _epss(ids):
    data = _json(fetch(EPSS_URL + "?cve=" + ",".join(ids[:50])))
    entries = data["data"]
    _require(isinstance(entries, list) and len(entries) <= 50)
    rows = []
    for entry in entries:
        _require(entry["cve"] in ids[:50])
        rows.append({"source": "epss", "url": EPSS_URL, "cve": entry["cve"],
                     "epss": _score(entry["epss"], 1)})
    return rows, len(ids) > 50 or data.get("total", len(entries)) > len(entries)


def collect(repo, assets, feeds, *, previous=None):
    """Reuse only complete projections of a replayed, policy- and inventory-bound brief."""
    cached = previous["evidence"] if previous else []
    reuse = set(feeds) - set(previous["incomplete"]) if previous else set()
    package_sources = {"ghsa", "osv", "dependabot", "code-scanning", "secret-scanning"}
    rows = [r for r in cached if r["source"] in package_sources and
            (r["source"] if r["source"] in ("ghsa", "osv") else "alerts") in reuse]
    incomplete = []

    def read(source, adapter, *args):
        try:
            result, truncated = adapter(*args)
            rows.extend(result)
        except (OSError, http.client.HTTPException, ValueError, TypeError, LookupError, AttributeError,
                OverflowError, RecursionError, subprocess.SubprocessError):
            # Upstream exceptions may include response data or credentials.
            truncated = True
        if truncated and source not in incomplete:
            incomplete.append(source)

    if "ghsa" in feeds and "ghsa" not in reuse:
        for kind in ("reviewed", "malware"):
            read("ghsa", _ghsa, kind)
    if "osv" in feeds and "osv" not in reuse:
        read("osv", _osv, assets)
    if "alerts" in feeds and "alerts" not in reuse:
        _require(re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo)
                 and repo.split("/")[1] not in (".", ".."))
        try:
            token = subprocess.run(["gh", "auth", "token", "--hostname", "github.com"],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, timeout=5, check=True).stdout.strip().decode()
            _require(token)
        except (OSError, ValueError, subprocess.SubprocessError):
            incomplete.append("alerts")
        else:
            for kind in ("dependabot", "code-scanning", "secret-scanning"):
                read("alerts", _alerts, repo, kind, token)

    # Projections only contain relevant KEV entries. A newly recovered package
    # feed can expand the CVE set and require a new catalog or score lookup.
    packages = {(a["ecosystem"], a["name"]) for a in assets}

    def ids(records, include_unmatched_alerts=False):
        return {r["cve"] for r in records if "cve" in r and "name" in r
                and ((r["ecosystem"], r["name"]) in packages
                     or (include_unmatched_alerts and r["source"] == "dependabot"))}

    if "kev" in feeds:
        if "kev" in reuse and ids(rows, True) <= ids(cached, True):
            rows.extend(r for r in cached if r["source"] == "kev")
        else:
            read("kev", _kev)
    current = ids(rows)
    if current:
        for source, adapter in (("nvd", _nvd), ("epss", _epss)):
            if source in reuse and current == ids(cached):
                rows.extend(r for r in cached if r["source"] == source)
            elif source in feeds:
                read(source, adapter, sorted(current))
    return rows, incomplete
