"""Read selected manifest data without loading project code or running package tools.

This is a bounded inventory, not a resolver. Lock entries, declarations, literal
workflow uses, Docker FROM tags and SBOM PURLs describe separate observations.
Directness and location are hints, never proof of execution. Unsupported versions
remain unknown. Only plain, comma-conjoined numeric release comparisons are
decisive. Workflow and Dockerfile support is intentionally line oriented.
"""

import json
import os
import re
import stat
import tomllib
from pathlib import Path
from urllib.parse import unquote


_NAMES = {
    "npm": r"(?:@[A-Za-z0-9_-][A-Za-z0-9._-]*/)?[A-Za-z0-9_-][A-Za-z0-9._-]*",
    "pip": r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?",
    "rust": r"[A-Za-z0-9_][A-Za-z0-9_-]*",
    "actions": r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+",
    "docker": r"[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)*",
    "go": r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*",
    "maven": r"[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+",
}
ECOSYSTEMS = frozenset(_NAMES)
# Do not allow even syntactically valid names to carry common credentials,
# fabricated threat identifiers or opaque hashes into evidence and reports.
_UNSAFE = re.compile(
    r"gh[oprsu]_|github_pat_|glpat-|xox[baprs]-|(?:akia|asia)[a-z0-9]{16}|"
    r"AIza[a-z0-9_-]{30}|(?:^|[/@])sk-|(?:sk|pk)_(?:live|test)_|"
    r"npm_[a-z0-9]{10}|(?:secret|token|password|api[_-]?key)[_-][a-z0-9]{8}|"
    r"[a-z0-9]{32}|cve-\d{4}-\d{4}|ghsa-\w{4}-|(?:^|[\W_])t\d{4}\b", re.I | re.ASCII)
_NUMBER = r"(?:0|[1-9][0-9]{0,8})"
_RELEASE = re.compile(rf"{_NUMBER}(?:\.{_NUMBER}){{0,3}}")
_BOUND = re.compile(rf"(<=|>=|==|=|<|>) *({_RELEASE.pattern})")
_MANIFESTS = {"package.json": "npm", "package-lock.json": "npm", "bun.lock": "npm",
              "Cargo.lock": "rust", "pyproject.toml": "pip", "Dockerfile": "docker"}
_BOMS = {"bom.json", "sbom.json", "cyclonedx.json", "spdx.json"}
_SKIP = {".git", ".ralph", "node_modules", ".venv", "__pycache__", "vendor", "target"}
_FILE_LIMIT = 2 * 1024 * 1024


def _require(ok):
    if not ok:
        raise ValueError("invalid manifest evidence")


def validate_package(ecosystem, name):
    _require(isinstance(ecosystem, str) and ecosystem in ECOSYSTEMS
             and isinstance(name, str) and 0 < len(name) <= 214
             and re.fullmatch(_NAMES[ecosystem], name)
             and not _UNSAFE.search(name) and ".." not in name
             and "." not in name.split("/") and not name.startswith("-"))


def canonical_name(ecosystem, name):
    validate_package(ecosystem, name)
    if ecosystem == "pip":
        return re.sub("[-_.]+", "-", name).lower()
    return name.lower() if ecosystem in ("npm", "docker", "actions") else name


def _recognized(path):
    name = path.split("/")[-1]
    return (name in _MANIFESTS or name in _BOMS or name.endswith((".cdx.json", ".spdx.json", ".sbom.json"))
            or re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path))


def validate_asset(a):
    _require(isinstance(a, dict)
             and a.keys() == {"ecosystem", "name", "version", "direct", "path", "surface"})
    path = a["path"]
    _require(isinstance(path, str) and 0 < len(path) <= 256 and _recognized(path)
             and not _UNSAFE.search(path)
             and all(part not in (".", "..") and re.fullmatch(r"[A-Za-z0-9._+-]+", part)
                     for part in path.split("/")))
    expected = _MANIFESTS.get(path.split("/")[-1])
    if path.startswith(".github/workflows/"):
        expected = "actions"
    _require((expected is None or a["ecosystem"] == expected)
             and a["name"] == canonical_name(a["ecosystem"], a["name"])
             and type(a["direct"]) in (bool, type(None))
             and a["surface"] in ("runtime", "development", "workflow", "build", "unknown")
             and isinstance(a["version"], str)
             and (not a["version"] or _RELEASE.fullmatch(a["version"])))


def affected(version, range_text):
    """Three-valued predicate. Never resolve a finding from an unknown range."""
    if not (isinstance(version, str) and _RELEASE.fullmatch(version)
            and isinstance(range_text, str) and re.fullmatch(r"[0-9.,<>= ]{1,160}", range_text)):
        return None

    def parts(text):
        return (tuple(map(int, text.split("."))) + (0, 0, 0))[:4]

    v, result = parts(version), True
    for expr in range_text.split(","):
        match = _BOUND.fullmatch(expr.strip())
        if not match:
            return None
        op, limit = match.groups()
        n = parts(limit)
        result &= {"<": v < n, "<=": v <= n, "=": v == n, "==": v == n,
                   ">": v > n, ">=": v >= n}[op]
    return result


def _json_obj(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _bun_json(text):
    # Preserve JSON strings (including URLs) while dropping JSONC comments
    # and trailing commas. Do not evaluate JavaScript or Bun expressions.
    token = re.compile(r'"(?:[^"\\]|\\.)*"|//[^\n]*|/\*.*?\*/|,|\s+|[^"/,\s]+', re.S)
    parts, i = [], 0
    while i < len(text):
        match = token.match(text, i)
        _require(match)
        value, i = match[0], match.end()
        if value.startswith("/") or value.isspace():
            value = " "
        if value.startswith(("]", "}")):
            j = len(parts) - 1
            while j >= 0 and parts[j] == " ":
                j -= 1
            if j >= 0 and parts[j] == ",":
                parts[j] = " "
        parts.append(value)
    return "".join(parts)


def _node(filename, data):
    sections = (("devDependencies", "development"), ("optionalDependencies", "runtime"),
                ("dependencies", "runtime"))
    if filename == "package.json":
        for section, surface in sections:
            for name, spec in data.get(section, {}).items():
                _require(isinstance(spec, str))
                exact = spec.removeprefix("=")
                # npm 1 and 1.2 are ranges, even without an explicit operator.
                yield "npm", name, exact if exact.count(".") == 2 else "", True, surface
        return

    if filename == "bun.lock":
        direct = {name: surface for workspace in data.get("workspaces", {}).values()
                  for section, surface in sections for name in workspace.get(section, {})}
        for key, entry in data["packages"].items():
            name, _, version = entry[0].rpartition("@")
            if version.startswith("workspace:"):
                continue
            yield "npm", name, version, key in direct, direct.get(key, "unknown")
        return

    if "packages" not in data:  # npm v1 nested dependency tree
        def walk(deps, top):
            for name, meta in deps.items():
                yield "npm", name, meta["version"], None if top else False, (
                    "development" if meta.get("dev") else "runtime")
                yield from walk(meta.get("dependencies", {}), False)
        yield from walk(data["dependencies"], True)
        return

    packages = data["packages"]
    declared = {name for section, _ in sections for name in packages.get("", {}).get(section, {})}
    for key, meta in packages.items():
        if not key or meta.get("link") or not re.search(r"(?:^|/)node_modules/", key):
            continue
        name = key.rsplit("node_modules/", 1)[1]
        direct = key == "node_modules/" + name and name in declared if "" in packages else None
        yield "npm", meta.get("name", name), meta["version"], direct, (
            "development" if meta.get("dev") else "runtime")


def _python(data):
    project = data.get("project", {})
    for group in [project.get("dependencies", []), *project.get("optional-dependencies", {}).values()]:
        _require(isinstance(group, list))
        for spec in group:
            match = re.fullmatch(r"\s*([A-Za-z0-9._-]+)(?:\[[^]]*\])?\s*([<>=!~;@\(].*)?", spec)
            _require(match)
            name, constraint = match.groups()
            version = constraint[2:].strip() if constraint and constraint.startswith("==") else ""
            yield "pip", name, version, True, "runtime"
    poetry = data.get("tool", {}).get("poetry", {})
    for section, surface in (("dependencies", "runtime"), ("dev-dependencies", "development")):
        for name, spec in poetry.get(section, {}).items():
            if isinstance(spec, dict):
                spec = spec.get("version", "")
            if name != "python":
                yield "pip", name, spec, True, surface


def _sbom(data):
    def components(items):
        for c in items:
            yield c.get("purl"), c.get("version")
            yield from components(c.get("components", []))

    if data.get("bomFormat") == "CycloneDX":
        refs = components(data["components"])
    else:
        _require(data["spdxVersion"].startswith("SPDX-"))
        refs = ((r["referenceLocator"], p.get("versionInfo")) for p in data["packages"]
                for r in p.get("externalRefs", []) if r.get("referenceType") == "purl")
    for ref, declared in refs:
        if not (isinstance(ref, str) and ref.startswith("pkg:")):
            yield None  # partial evidence, continue to supported packages
            continue
        kind, _, item = ref[4:].partition("/")
        name, _, version = item.split("#")[0].split("?")[0].rpartition("@")
        name, version = unquote(name), unquote(version)
        if not version or (declared and declared != version):
            yield None
            continue
        eco = {"cargo": "rust", "pypi": "pip", "golang": "go", "githubactions": "actions"}.get(kind, kind)
        if eco == "maven":
            name = name.replace("/", ":")
        if eco == "go":
            version = version.removeprefix("v")
        yield eco, name, version, None, "unknown"


def _workflow(text):
    block = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if block is not None and indent > block:
            continue
        block = None
        if re.search(r":\s*[>|][-+0-9]*\s*(?:#.*)?$", line):
            block = indent
            continue
        match = re.fullmatch(r"""\s*(?:-\s+)?uses:\s*(['"]?)([\w.-]+/[\w.-]+)(?:/[\w./-]+)?@([\w./-]+)\1\s*(?:#.*)?""", line)
        if match:
            _, name, ref = match.groups()
            version = ref.removeprefix("v")
            yield "actions", name, version if version.count(".") == 2 else "", True, "workflow"
        elif re.match(r"\s*(?:-\s+)?uses:", line):
            yield None


def _parse(path, text):
    name = path.split("/")[-1]
    if name == "Cargo.lock":
        for package in tomllib.loads(text)["package"]:
            yield "rust", package["name"], package["version"], None, "unknown"
    elif name == "pyproject.toml":
        yield from _python(tomllib.loads(text))
    elif name == "Dockerfile":
        stages = set()
        continuing = False
        for line in text.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            _require("<<" not in line)
            continuation = line.rstrip().endswith("\\")
            if continuing or continuation:
                if not continuing and re.match(r"\s*FROM\s", line, re.I):
                    yield None
                continuing = continuation
                continue
            match = re.fullmatch(r"\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?\s*", line, re.I)
            if match:
                image, alias = match.groups()
                if image.lower() not in stages and image != "scratch":
                    package, _, tag = image.partition("@")[0].partition(":")
                    yield "docker", package, tag, True, "build"
                if alias:
                    stages.add(alias.lower())
    elif path.startswith(".github/workflows/"):
        yield from _workflow(text)
    else:
        data = json.loads(_bun_json(text) if name == "bun.lock" else text, object_pairs_hook=_json_obj)
        if name in ("package.json", "package-lock.json", "bun.lock"):
            yield from _node(name, data)
        else:
            yield from _sbom(data)


def _root_fd(root):
    """Each open is relative to the previous validated directory descriptor."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in root.absolute().parts[1:]:
            _require(part != "..")
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except (OSError, ValueError):
        os.close(fd)
        raise ValueError("unsafe or inaccessible asset root") from None


def inventory(root: Path):
    """Return (projected observations, coverage complete within the supported subset)."""
    rows = {}
    entries, files, budget = 20000, 128, 4 * _FILE_LIMIT
    complete = True

    def scan(fd, prefix="", depth=0):
        nonlocal entries, files, budget, complete
        names = []
        with os.scandir(fd) as listing:
            for item in listing:
                entries -= 1
                _require(entries >= 0)
                if item.name not in _SKIP:
                    names.append(item.name)
        for name in sorted(names):
            path = prefix + name
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                _require(not stat.S_ISLNK(st.st_mode))
                if stat.S_ISDIR(st.st_mode):
                    _require(depth < 12)
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        scan(child, path + "/", depth + 1)
                    finally:
                        os.close(child)
                    continue
                if not _recognized(path):
                    continue
                files -= 1
                _require(files >= 0 and stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
                limit = min(_FILE_LIMIT, budget)
                _require(st.st_size <= limit)
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
                    current = os.fstat(stream.fileno())
                    _require(os.path.samestat(st, current) and current.st_nlink == 1)
                    raw = stream.read(limit + 1)
                    budget -= len(raw)
                    _require(len(raw) == current.st_size and budget >= 0)
                for item in _parse(path, raw.decode("utf-8")):
                    if item is None:
                        complete = False
                        continue
                    eco, pkg, version, direct, surface = item
                    try:
                        row = dict(ecosystem=eco, name=canonical_name(eco, pkg), path=path,
                                   version=version if _RELEASE.fullmatch(version) else "",
                                   direct=direct, surface=surface)
                        validate_asset(row)
                    except (ValueError, TypeError):
                        complete = False
                        continue
                    if len(rows) >= 1024:
                        complete = False
                        return
                    rows[tuple(row.values())] = row
            except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
                complete = False

    fd = _root_fd(root)
    try:
        scan(fd)
    except (OSError, ValueError):
        complete = False
    finally:
        os.close(fd)
    return list(rows.values()), complete
