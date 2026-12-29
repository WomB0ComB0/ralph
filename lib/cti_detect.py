"""Draft a small Sigma 2.1 subset and exact dependency review checks.

The caller first replays the brief against operator policy. Each rule is a
YAML-compatible JSON mapping. A reviewer must confirm the telemetry field
mapping and bind the |expand placeholder to the cited observation in a compatible
pipeline. No conversion, installation, or enforcement takes place here.
"""

from cti_assets import affected, validate_asset
from cti_custom import endpoint, observable, require
from cti_evidence import FEEDS, defang, digest, validate_row


# Suggested telemetry fields. Availability and meaning vary across collectors.
_FIELDS = {
    "domain-name": ("dns_query", "QueryName"),
    "ipv4-addr": ("network_connection", "DestinationIp"),
    "ipv6-addr": ("network_connection", "DestinationIp"),
    "email-addr": ("email", "Sender"),
    "url": ("proxy", "c-uri"),
    "sha256": ("file_event", "SHA256"),
}


def _display(value, kind):
    return defang(value.replace(":", "[:]") if kind == "ipv6-addr" else value)


def _indices(doc):
    require(type(doc["findings"]) is list and len(doc["findings"]) <= 2000)
    sigma, dependencies = [], []
    for i, finding in enumerate(doc["findings"]):
        if finding["type"] == "indicator":
            sigma.append(i)
        elif finding["type"] == "vulnerability" and finding["verified"] is True:
            dependencies.append(i)
    return sigma, dependencies


def _rule(value):
    kind = observable(value)
    category, field = _FIELDS[kind]
    target = "%RalphCti" + digest(value)[:24] + "%"
    return {
        "title": "Review watched " + kind,
        "status": "experimental",
        "logsource": {"category": category},
        "detection": {"selection": {field + "|expand": target}, "condition": "selection"},
    }


def draft(doc):
    """Build drafts from observations only, then validate the actual output."""
    bundle = dict(schema_version=1, review_only=True, brief_digest=digest(doc),
                  sigma=[], dependencies=[])
    sigma, dependencies = _indices(doc)
    for i in sigma:
        refs = doc["findings"][i]["evidence"][:]
        value = doc["evidence"][refs[0]]["indicator"]
        bundle["sigma"].append(dict(finding=i, evidence=refs, indicator=_display(value, observable(value)),
                                    rule=_rule(value)))
    for i in dependencies:
        finding = doc["findings"][i]
        pin = doc["assets"][finding["asset"]]
        equals = {field: pin[field] for field in ("ecosystem", "name", "version")}
        bundle["dependencies"].append(dict(finding=i, evidence=finding["evidence"][:],
                                           asset=finding["asset"], action="review", equals=equals))
    validate(bundle, doc)
    return bundle


def _references(item, i, doc):
    require(type(item["finding"]) is int and item["finding"] == i)
    finding = doc["findings"][i]
    refs = item["evidence"]
    require(type(refs) is list and refs and refs == finding["evidence"]
            and all(type(n) is int and 0 <= n < len(doc["evidence"]) for n in refs)
            and len(refs) == len(set(refs)))
    rows = [doc["evidence"][n] for n in refs]
    require(sorted({r["url"] for r in rows}) == finding["citations"])
    return finding, rows


def _validate_sigma(item, i, doc):
    require(item.keys() == {"finding", "evidence", "indicator", "rule"})
    finding, rows = _references(item, i, doc)
    require(len(rows) == 1 and rows[0].keys() == {"indicator", "source", "url"}
            and rows[0]["source"] == "custom" and finding["asset"] is None
            and finding["verified"] is False)
    endpoint(rows[0]["url"])
    value = rows[0]["indicator"]
    kind = observable(value)
    reference = digest(value)[:24]
    require(finding["key"] == "cti:indicator:" + reference and item["indicator"] == _display(value, kind))

    # Only one literal selection with a source-bound placeholder. No arbitrary
    # conditions, wildcard modifiers, mappings, or model-generated metadata.
    rule = item["rule"]
    category, field = _FIELDS[kind]
    require(rule.keys() == {"title", "status", "logsource", "detection"}
            and rule["title"] == "Review watched " + kind and rule["status"] == "experimental"
            and rule["logsource"] == {"category": category})
    detection = rule["detection"]
    require(detection.keys() == {"condition", "selection"} and detection["condition"] == "selection"
            and detection["selection"] == {field + "|expand": "%RalphCti" + reference + "%"})


def _validate_dependency(item, i, doc):
    require(item.keys() == {"finding", "evidence", "asset", "action", "equals"}
            and item["action"] == "review")
    finding, rows = _references(item, i, doc)
    index = item["asset"]
    require(type(index) is int and 0 <= index < len(doc["assets"]) and index == finding["asset"]
            and finding["version_match"] is True)
    pin = doc["assets"][index]
    validate_asset(pin)
    version = pin["version"]
    require(version and item["equals"] == {k: pin[k] for k in ("ecosystem", "name", "version")})
    primary = rows[0]
    require(primary["source"] in ("ghsa", "osv", "dependabot")
            and (primary["name"], primary["ecosystem"]) == (pin["name"], pin["ecosystem"])
            and finding["key"] == "cti:cve:" + primary["cve"])
    for row in rows:
        validate_row(row, doc["repo"], {"feeds": FEEDS})
        require(row["cve"] == primary["cve"])
    sources = {row["source"] for row in rows[1:]}
    require(sources <= {"nvd", "kev", "epss"} and sources & {"nvd", "kev"})
    if primary["source"] == "osv":
        require(primary["version"] == version)
    else:
        require(affected(version, primary["range"]) is True)


def validate(bundle, doc):
    """Fail closed on missing, extra, malformed, or ungrounded review items."""
    try:
        require(bundle.keys() == {"schema_version", "review_only", "brief_digest", "sigma", "dependencies"}
                and type(bundle["schema_version"]) is int and bundle["schema_version"] == 1
                and bundle["review_only"] is True and bundle["brief_digest"] == digest(doc))
        sigma, dependencies = _indices(doc)
        for key, indexes, check in (("sigma", sigma, _validate_sigma),
                                    ("dependencies", dependencies, _validate_dependency)):
            items = bundle[key]
            require(type(items) is list and len(items) == len(indexes))
            for item, index in zip(items, indexes):
                check(item, index, doc)
    except (TypeError, KeyError, IndexError, AttributeError, ValueError):
        raise ValueError("invalid detection evidence or syntax") from None
