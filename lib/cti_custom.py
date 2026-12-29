"""Non-executable, intentionally narrow custom-feed profiles. Never follow links."""
import ipaddress
import json
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from cti_feeds import CVE, GHSA, HOST

ATTACK = re.compile(r"T[0-9]{4}(?:\.[0-9]{3})?")
# A URL/path or email can carry a credential even without userinfo or a query.
# Threat identifiers only belong in typed fields, never embedded in a display URL.
TOKEN = re.compile(
    r"gh[pousr]_|github_pat_|glpat[-_]|(?:akia|asia)[a-z0-9]{16}|AIza[a-z0-9_-]{20}|"
    r"sk-|(?:sk|pk|rk)_(?:live|test)_|whsec_|npm_|pypi-|hf_|xox[baprs]-|xapp-|"
    r"eyJ[a-z0-9_-]{5,}\.[a-z0-9_-]+\.|(?:token|secret|password|api[_-]?key|bearer)[/_.-]|"
    r"[a-z0-9_-]{32,}|cve-[0-9]{4}-|ghsa-[a-z0-9]{4}-|(?:^|[^a-z0-9])t[0-9]{4}\b",
    re.I | re.ASCII,
)
FORMATS = ("json", "stix", "rss", "atom")


def require(value):
    if not value:
        raise ValueError("invalid CTI input")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def host(value):
    require(len(value) <= 253 and HOST.fullmatch(value) and not TOKEN.search(value))


def endpoint(url):
    # Allow only explicit, credential-free paths. No percent escapes, query or port.
    require(isinstance(url, str) and len(url) <= 512 and
            re.fullmatch(r"https://[a-z0-9.-]+(?:/[A-Za-z0-9._~-]+)*/?", url))
    parsed = urlsplit(url)
    host(parsed.netloc)
    require(not set(parsed.path.split("/")) & {".", ".."} and not TOKEN.search(parsed.path))


def observable(value):
    require(type(value) is str and 1 <= len(value) <= 320)
    if re.fullmatch(r"[0-9a-fA-F]{64}", value):
        return "sha256"
    require(not TOKEN.search(value))
    if value.startswith(("http://", "https://")):
        require(re.fullmatch(r"https?://[a-z0-9.-]+(?:/[a-zA-Z0-9._~-]+)*/?", value))
        parsed = urlsplit(value)
        require(not set(parsed.path.split("/")) & {".", ".."})
        require(observable(parsed.netloc) in ("domain-name", "ipv4-addr"))
        return "url"
    if "@" in value:
        user, domain = value.split("@", 1)
        require(re.fullmatch(r"[a-zA-Z0-9_+.-]{1,64}", user))
        host(domain)
        return "email-addr"
    if re.fullmatch("[0-9.]+", value):
        ipaddress.IPv4Address(value)
        return "ipv4-addr"
    if ":" in value:
        require("%" not in value)
        ipaddress.IPv6Address(value)
        return "ipv6-addr"
    host(value)
    return "domain-name"


def claim(item):
    require(isinstance(item, dict))
    fields = set(item) & {"indicator", "attack", "cve", "ghsa"}
    require(len(fields) == 1)
    field = fields.pop()
    value = item[field]
    require(type(value) is str)
    if field == "indicator":
        observable(value)
    else:
        require({"attack": ATTACK, "cve": CVE, "ghsa": GHSA}[field].fullmatch(value))
    return {field: value}


def _stix(obj):
    require(isinstance(obj, dict))
    if obj.get("revoked") or obj.get("type") not in ("indicator", "vulnerability", "attack-pattern"):
        return []
    require(obj.get("spec_version") == "2.1")
    if obj["type"] == "indicator":
        require(obj.get("pattern_type") == "stix")
        match = re.fullmatch(r"\[([a-z0-9-]+):value = '([^']+)'\]", obj["pattern"])
        require(match and observable(match[2]) == match[1])
        return [{"indicator": match[2]}]
    field, authority = ("attack", "mitre-attack") if obj["type"] == "attack-pattern" else ("cve", "cve")
    return [claim({field: r["external_id"]}) for r in obj["external_references"]
            if r.get("source_name") == authority]


def parse(fmt, raw):
    require(fmt in FORMATS and len(raw) <= 1024 * 1024)
    text = raw.decode("utf-8")
    if fmt in ("json", "stix"):
        data = json.loads(text, object_pairs_hook=unique)
        if fmt == "json":
            require(isinstance(data, list) and len(data) <= 500)
            return [claim(entry) for entry in data]
        require(data["type"] == "bundle" and isinstance(data["objects"], list)
                and len(data["objects"]) <= 500)
        rows = [entry for obj in data["objects"] for entry in _stix(obj)]
    else:
        require("<!" not in text.upper() and "\x00" not in text)
        tree = ET.fromstring(text)
        require(tree.tag == ("rss" if fmt == "rss" else "{http://www.w3.org/2005/Atom}feed"))
        titles = tree.findall("./channel/item/title" if fmt == "rss" else "./{*}entry/{*}title")
        require(len(titles) <= 500)
        rows = []
        for title in titles:
            for value in re.findall(r"\b(?:CVE-[0-9]{4}-[0-9]{4,19}|GHSA-(?:[a-z0-9]{4}-){2}[a-z0-9]{4})\b",
                                    (title.text or "")[:512]):
                rows.append(claim({value.split("-")[0].lower(): value}))
    require(len(rows) <= 500)
    return rows
