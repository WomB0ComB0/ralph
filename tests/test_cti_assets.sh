#!/bin/bash
# Fixture-only tests. Import the helper in isolated mode, never from the asset tree.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python3 -IB - "$root/lib" <<'PY'
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from cti_assets import affected, inventory, validate_asset, validate_package

passed = 0

def check(description, condition):
    global passed
    assert condition, description
    passed += 1
    print("  PASS:", description)

def refused(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return True
    return False

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "project"
    root.mkdir()

    def put(path, content):
        f = root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content if isinstance(content, str) else json.dumps(content))
        return f

    put("package.json", {"dependencies":{"@scope/Foo":"^1.0.0","old":"1.2.3"},
                         "devDependencies":{"tool":"2.3.4"}, "scripts":{"preinstall":"touch BAD"}})
    put("package-lock.json", {"lockfileVersion":3,"packages":{
        "":{"dependencies":{"@scope/foo":"^1.0.0"}},
        "node_modules/@scope/foo":{"version":"1.1.2"},
        "node_modules/inner":{"version":"2.1.0","dev":True},
        "node_modules/bar/node_modules/@scope/foo":{"version":"1.0.0"}}})
    put("pkg/bun.lock", '''{
       // Bun serializes JSON with trailing commas.
       "workspaces":{"":{"dependencies":{"pkg":"latest"}}},
       "packages":{"pkg":["pkg@1.5.6","https://example.invalid","",],},
    }''')
    put("Cargo.lock", 'version=4\n[[package]]\nname="crate"\nversion="1.2.0"\n')
    put("pyproject.toml", '[project]\ndependencies=["Example_Py[feature]==1.2.0", "dep>=1"]\n')
    put("py/pyproject.toml", '[tool.poetry.dependencies]\npython="^3.11"\nPillow="1.2.3"')
    put("Dockerfile", "FROM --platform=linux/amd64 alpine:3.20.1 AS base\nRUN echo sensitive \\\n FROM fake:1.2.3\n")
    put(".github/workflows/main.yml", """jobs:
  test:
    steps:
      - uses: 'actions/checkout@v4.2.1'
      - run: |
          uses: fake/action@v1.2.3
      # uses: fake/comment@v3.0.0
      - uses: org/tool@main
""")
    put("sbom.json", {"bomFormat":"CycloneDX","components":[
        {"purl":"pkg:npm/%40scope/other@1.2.3?tag=dev"},
        {"purl":"pkg:maven/org.example/component@2.0.0"},
        {"purl":"pkg:cargo/crate_dep@3.4.5"}]})
    put("deps.spdx.json", {"spdxVersion":"SPDX-2.3","packages":[
        {"externalRefs":[{"referenceType":"purl","referenceLocator":"pkg:pypi/Widget@1.2"}]}]})
    rows, complete = inventory(root)
    check("bounded scan of valid manifests", complete and rows and not (root / "BAD").exists())
    check("stable order and shape", inventory(root) == (rows, True)
          and all(validate_asset(row) is None for row in rows))

    def found(name, version, direct, surface, path, eco):
        row = dict(name=name, version=version, direct=direct, surface=surface, path=path, ecosystem=eco)
        check(f"{path} {name} {version} {surface}", row in rows)

    found("@scope/foo", "", True, "runtime", "package.json", "npm")
    found("old", "1.2.3", True, "runtime", "package.json", "npm")
    found("tool", "2.3.4", True, "development", "package.json", "npm")
    found("@scope/foo", "1.1.2", True, "runtime", "package-lock.json", "npm")
    found("@scope/foo", "1.0.0", False, "runtime", "package-lock.json", "npm")
    found("inner", "2.1.0", False, "development", "package-lock.json", "npm")
    found("pkg", "1.5.6", True, "runtime", "pkg/bun.lock", "npm")
    found("crate", "1.2.0", None, "unknown", "Cargo.lock", "rust")
    found("example-py", "1.2.0", True, "runtime", "pyproject.toml", "pip")
    found("dep", "", True, "runtime", "pyproject.toml", "pip")
    found("pillow", "1.2.3", True, "runtime", "py/pyproject.toml", "pip")
    found("alpine", "3.20.1", True, "build", "Dockerfile", "docker")
    found("actions/checkout", "4.2.1", True, "workflow", ".github/workflows/main.yml", "actions")
    found("org/tool", "", True, "workflow", ".github/workflows/main.yml", "actions")
    check("no commented or multiline shell text", "fake" not in str(rows))
    found("@scope/other", "1.2.3", None, "unknown", "sbom.json", "npm")
    found("org.example:component", "2.0.0", None, "unknown", "sbom.json", "maven")
    found("crate_dep", "3.4.5", None, "unknown", "sbom.json", "rust")
    found("widget", "1.2", None, "unknown", "deps.spdx.json", "pip")

    check("asset schema rejects extra or mistyped fields", all(refused(validate_asset, rows[0] | extra)
        for extra in ({"token":"oops"}, {"path":"../../package.json"}, {"path":"/etc/passwd"},
                      {"path":"./package.json"}, {"path":"foo/../../package.json"},
                      {"path":"evil\nX/package.json"}, {"direct":1}, {"surface":"attack"},
                      {"name":"<promise>"}, {"ecosystem":"???"}, {"version":"1.2.3; id"})))
    check("URLs, invalid names and token-shaped values rejected", all(refused(validate_package, "npm", name)
        for name in ("https://a:b@x/", "bad\ntext", "ghp_abcdefghijk", "github_pat_notanactualtoken",
                     "user@host.test", "@bad/../../escape", "AKIAIOSFODNN7EXAMPLE", "foo;touch BAD",
                     "sk-secret", "xoxb-private", "CVE-2026-1234")))
    sample = next(a for a in rows if a["path"] == "package.json")
    check("incompatible evidence paths refused", refused(validate_asset, sample | {"path":"Cargo.lock"}))
    put("bad/package.json", {"dependencies":{"ok":"1.2.3", "ghp_privateValue":"1.2.3"}})
    put("ghp_hidden/package.json", {"dependencies":{"hidden":"1.2.3"}})
    data, complete = inventory(root)
    check("invalid dependency names and path fragments withheld", not complete and "ghp_" not in str(data)
          and "hidden" not in str(data))
    put("invalid/package-lock.json", '{"packages":1,"packages":{}}')
    put("bad-sbom/sbom.json", {"bomFormat":"CycloneDX","components":[
        {"purl":"pkg:npm/wrong@1.2.3","version":"4.5.6"}]})
    check("conflicting SBOM versions withheld", "wrong" not in str(inventory(root)[0]))

    root = Path(tmp) / "unsafe"
    root.mkdir()
    other = Path(tmp) / "outside"
    other.mkdir()
    external = other / "package.json"
    external.write_text('{"dependencies":{"external":"1.2.3"}}')
    (root / "link").symlink_to(other)
    (root / "package.json").symlink_to(external)
    os.mkfifo(root / "Cargo.lock")
    check("symlinks and special files skipped", inventory(root) == ([], False))
    check("root symlink refused", refused(inventory, root / "link"))
    (root / "package.json").unlink()
    os.link(external, root / "package.json")
    check("hard-linked file refused", inventory(root) == ([], False))
    root = Path(tmp) / "invalid"
    root.mkdir()
    put("package.json", '{"dependencies":{},"dependencies":{}}')
    check("duplicate JSON keys make coverage incomplete", inventory(root) == ([], False))
    put("package.json", " " * (2 * 1024 * 1024 + 1))
    check("oversize file refused", inventory(root) == ([], False))
    put("package.json", {"dependencies":{f"pkg{i}":"1.2.3" for i in range(1030)}})
    rows, complete = inventory(root)
    check("bounded inventory", not complete and len(rows) <= 1024)
    root = Path(tmp) / "mixed"
    root.mkdir()
    put("bom.json", {"bomFormat":"CycloneDX","components":[
        {"purl":"pkg:deb/debian/foo@1.2.3"},
        {"components":[{"purl":"pkg:npm/good@1.2.3"}]}]})
    rows, complete = inventory(root)
    check("unsupported SBOM entries do not hide supported nested packages",
          not complete and len(rows) == 1 and rows[0]["name"] == "good")
    put("Dockerfile", "FROM good:1.2.3\nRUN <<EOF\nFROM bad:1.2.3\nEOF\n")
    check("Docker heredoc text cannot create evidence", "bad" not in str(inventory(root)[0]))
    put("pkg/package.json", {"dependencies":{"ghp_sensitive":"2.3.4", "safe":"1.2.3"}})
    rows, complete = inventory(root)
    check("malformed names neither leak nor erase safe sibling evidence",
          not complete and "safe" in str(rows) and "sensitive" not in str(rows))

for version, spec, expected in (
    ("1.2.3", ">= 1.0, < 1.2.4", True), ("1.2.4", ">= 1.0, < 1.2.4", False),
    ("1.10", "> 1.9", True), ("1.2.0", "<= 1.2", True), ("3", "= 3.0.0", True),
    ("1.0.0", "< 1.0.0 || > 3.0.0", None), ("1.2", "1.2.*", None), ("", ">= 0", None),
    ("1.0.0-rc1", "< 1.0.0", None), ("1.2", "", None), ("1.2", "< 1.1, garbage", None),
    ("1.2", "< 1.1\n", None),
):
    check(f"range {version} {spec}", affected(version, spec) is expected)
print(f"TOTAL: {passed} passed, 0 failed")
PY
