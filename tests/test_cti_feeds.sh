#!/bin/bash
# Offline tests for the read-only adapters. Never resolve or connect to a real host.
set -euo pipefail
lib="$(cd "$(dirname "${BASH_SOURCE[0]}")/../lib" && pwd)"
python3 -IB - "$lib" <<'PY'
import json
import socket
import sys
import time
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, sys.argv[1])
import cti_custom as custom
import cti_feeds as feeds

REPO = "org/app"
ASSETS = [{"ecosystem": "npm", "name": "fixture", "version": "1.2.3"}]
CVE = "CVE-2026-12345"
GHSA = "GHSA-2345-6789-cfgh"


class TestFeeds(unittest.TestCase):
    def setUp(self):
        self.dns = self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("DNS")))
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("connect")))

    def test_passive_projection(self):
        def fake(url, body=None):
            self.assertIsNone(body)
            if url == feeds.KEV_URL:
                return json.dumps({"count": 1, "vulnerabilities": [
                    {"cveID": CVE, "shortDescription": "forbidden"}]}).encode()
            self.assertTrue(url.startswith("https://api.github.com/advisories?"))
            self.assertIn("modified=", url)
            kind = "malware" if "type=malware" in url else "reviewed"
            return json.dumps([{
                "ghsa_id": GHSA, "cve_id": CVE, "type": kind,
                "description": "forbidden", "html_url": "https://forbidden.invalid",
                "cvss": {"score": 7.3}, "vulnerabilities": [
                    {"package": {"ecosystem": "npm", "name": "fixture"},
                     "vulnerable_version_range": "< 1.3.0"}]}]).encode()

        with patch.object(feeds, "fetch", side_effect=fake) as http:
            rows, incomplete = feeds.collect(REPO, ASSETS, ["kev", "ghsa"])
        self.assertEqual(incomplete, [])
        self.assertEqual(http.call_count, 3)
        self.assertEqual(next(r["url"] for r in rows if r["source"] == "kev"), feeds.KEV_URL)
        ghsa = [r for r in rows if r["source"] == "ghsa"]
        self.assertEqual(len(ghsa), 2)
        self.assertEqual(sum(bool(r.get("malware")) for r in ghsa), 1)
        self.assertEqual(ghsa[0]["cvss"], 7.3)
        self.assertEqual(ghsa[0]["range"], "< 1.3.0")
        self.assertNotIn("forbidden", json.dumps(rows))

    def test_custom_credentials_and_embedded_claims_are_rejected(self):
        for fake in ("glpat-" + "x" * 20, "sk_live_" + "x" * 20, "npm_" + "x" * 20,
                     "TOKEN-" + "x" * 20, "api_key/" + "x" * 8, "secret/" + "x" * 8,
                     "Bearer-abcdefgh", "eyJhbGciOiJIUzI1NiJ9.e30.fake", "ASIA" + "X" * 16,
                     "prefix-" + CVE, "prefix-" + GHSA.lower(), "x/T1059.001"):
            url = "https://test.example/feed/" + fake
            with self.assertRaises(ValueError, msg=fake):
                custom.endpoint(url)
            with self.assertRaises(ValueError, msg=fake):
                custom.parse("json", json.dumps([{"indicator": url}]).encode())
        for value in ("glpat-" + "x" * 20 + "@test.example", "cve-2026-12345.test",
                      GHSA + "@test.example", "token-abcdefgh.test"):
            with self.assertRaises(ValueError, msg=value):
                custom.observable(value)
        url = "https://test.example/feeds/v2/updates.json"
        custom.endpoint(url)
        self.assertEqual(custom.observable(url), "url")
        self.assertEqual(custom.observable("a" * 64), "sha256")
        self.assertEqual(custom.claim({"cve": CVE}), {"cve": CVE})
        self.assertEqual(custom.claim({"ghsa": GHSA}), {"ghsa": GHSA})

    def test_outages_and_bad_schemas_are_not_clean_scans(self):
        for data in (b'{"count":1,"vulnerabilities":[]}', b'null', b'???',
                     b'{"count":1,"vulnerabilities":[{"cveID":"invalid"}]}'):
            with patch.object(feeds, "fetch", return_value=data):
                self.assertEqual(feeds.collect(REPO, [], ["kev"]), ([], ["kev"]))
        with patch.object(feeds, "fetch", side_effect=TimeoutError("forbidden")):
            self.assertEqual(feeds.collect(REPO, [], ["ghsa"]), ([], ["ghsa"]))


    def test_unsupported_ranges_and_unknown_ecosystems(self):
        data = json.dumps([{
            "ghsa_id": GHSA, "vulnerabilities": [
                {"package": {"ecosystem": "nuget", "name": "skip"}},
                {"package": {"ecosystem": "pip", "name": "A_B"},
                 "vulnerable_version_range": "forbidden < 2.x"},
            ]}]).encode()
        with patch.object(feeds, "fetch", side_effect=[data, b'[]']):
            rows, gaps = feeds.collect(REPO, ASSETS, ["ghsa"])
        self.assertEqual(gaps, [])
        self.assertEqual([r["name"] for r in rows], ["a-b"])
        self.assertNotIn("range", rows[0])

    def test_reject_ambiguous_json(self):
        data = b'{"count":0,"vulnerabilities":[],"count":0}'
        with patch.object(feeds, "fetch", return_value=data):
            self.assertEqual(feeds.collect(REPO, [], ["kev"]), ([], ["kev"]))

    def test_bad_package_does_not_taint_a_valid_advisory(self):
        data = json.dumps([{"ghsa_id": GHSA, "vulnerabilities": [
            {"package": {"ecosystem": "npm", "name": "ghp_forbidden"}},
            {"package": {"ecosystem": "npm", "name": "fixture"}},
        ]}]).encode()
        with patch.object(feeds, "fetch", side_effect=[data, b'[]']):
            rows, gaps = feeds.collect(REPO, ASSETS, ["ghsa"])
        self.assertEqual(gaps, ["ghsa"])
        self.assertEqual([r["name"] for r in rows], ["fixture"])

    def test_pagination_is_bounded_and_visible(self):
        assets = [dict(ASSETS[0], name=f"fixture-{n}") for n in range(101)]
        first = json.dumps({"results": [{}] * 100}).encode()
        second = json.dumps({"results": [{"vulns": [{"id": CVE}]}]}).encode()
        with patch.object(feeds, "fetch", side_effect=[first, second]) as http:
            rows, gaps = feeds.collect(REPO, assets + assets[-1:], ["osv"])
            self.assertEqual([len(c.args[1]["queries"]) for c in http.call_args_list], [100, 1])
            self.assertEqual(gaps, [])
            self.assertEqual([r["name"] for r in rows], ["fixture-100"])
        with patch.object(feeds, "fetch", side_effect=[first, TimeoutError()]):
            self.assertEqual(feeds.collect(REPO, assets, ["osv"]), ([], ["osv"]))
        with patch.object(feeds, "fetch", return_value=first) as http:
            self.assertEqual(feeds.collect(REPO, assets[:100], ["osv"]), ([], []))
            http.assert_called_once()
        data = json.dumps([{"ghsa_id": GHSA, "vulnerabilities": []}] * 100).encode()
        with patch.object(feeds, "fetch", side_effect=[data, b'[]']):
            self.assertEqual(feeds.collect(REPO, ASSETS, ["ghsa"]), ([], ["ghsa"]))

    def test_osv_join_and_enrichments(self):
        def fake(url, body=None):
            if url == feeds.OSV_URL:
                self.assertEqual(body, {"queries": [
                    {"package": {"name": "fixture", "ecosystem": "npm"}, "version": "1.2.3"}
                ]})
                return json.dumps({"results": [{"vulns": [{"id": CVE}, {"id": GHSA}]}]}).encode()
            if url == feeds.EPSS_URL + "?cve=" + CVE:
                return json.dumps({"data": [{"cve": CVE, "epss": "0.07"}]}).encode()
            self.assertEqual(url, feeds.NVD_URL + "?cveIds=" + CVE)
            return json.dumps({"vulnerabilities": [{"cve": {
                "id": CVE, "descriptions": ["forbidden"], "metrics": {
                    "cvssMetricV31": [{"type": "Primary", "cvssData": {"baseScore": 8.5}}]}
            }}]}).encode()

        assets = ASSETS + [{"ecosystem": "npm", "name": "unused", "version": ""}]
        with patch.object(feeds, "fetch", side_effect=fake):
            rows, gaps = feeds.collect(REPO, assets, ["osv", "epss", "nvd"])
        self.assertEqual(gaps, [])
        self.assertEqual([r["version"] for r in rows if r["source"] == "osv"], ["1.2.3"] * 2)
        self.assertEqual(next(r["cvss"] for r in rows if r["source"] == "nvd"), 8.5)
        self.assertEqual(next(r["epss"] for r in rows if r["source"] == "epss"), 0.07)
        self.assertNotIn("forbidden", json.dumps(rows))

    def test_osv_inventory_limit_and_failure_preserve_prior_pages(self):
        assets = [dict(ASSETS[0], name=f"fixture-{n}") for n in range(1024)]

        def fake(url, body):
            self.assertEqual(url, feeds.OSV_URL)
            self.assertLessEqual(len(body["queries"]), 100)
            return json.dumps({"results": [{}] * len(body["queries"])}).encode()

        with patch.object(feeds, "fetch", side_effect=fake) as http:
            self.assertEqual(feeds.collect(REPO, assets, ["osv"]), ([], []))
            self.assertEqual(http.call_count, 11)
            self.assertEqual([q["package"]["name"] for call in http.call_args_list
                              for q in call.args[1]["queries"]], [a["name"] for a in assets])
        first = json.dumps({"results": [{"vulns": [{"id": CVE}]}] + [{}] * 99}).encode()
        with patch.object(feeds, "fetch", side_effect=[first, TimeoutError()]) as http:
            rows, gaps = feeds.collect(REPO, assets, ["osv"])
            self.assertEqual(gaps, ["osv"])
            self.assertEqual(http.call_count, 2)
            self.assertEqual([r["name"] for r in rows], ["fixture-0"])

    def test_osv_continuations_keep_pin_identity_and_stop(self):
        assets = ASSETS + [dict(ASSETS[0], name="other")]
        first = json.dumps({"results": [{}, {"next_page_token": "opaque"}]}).encode()
        last = json.dumps({"results": [{"vulns": [{"id": CVE}]}]}).encode()
        with patch.object(feeds, "fetch", side_effect=[first, last]) as http:
            rows, gaps = feeds.collect(REPO, assets, ["osv"])
            self.assertEqual(gaps, [])
            self.assertEqual([r["name"] for r in rows], ["other"])
            self.assertEqual(http.call_args.args[1]["queries"], [
                dict(http.call_args_list[0].args[1]["queries"][1], page_token="opaque")])
            self.assertNotIn("opaque", json.dumps(rows))
        repeated = json.dumps({"results": [{"next_page_token": "again"}]}).encode()
        with patch.object(feeds, "fetch", return_value=repeated) as http:
            self.assertEqual(feeds.collect(REPO, ASSETS, ["osv"]), ([], ["osv"]))
            self.assertLessEqual(http.call_count, 4)

    def test_incomplete_queries(self):
        for response in ({"results": [{"next_page_token": "forbidden"}]}, {"results": []},
                         {"results": [{"vulns": [{"id": "unmapped"}]}]}):
            with patch.object(feeds, "fetch", return_value=json.dumps(response).encode()):
                self.assertEqual(feeds.collect(REPO, ASSETS, ["osv"]), ([], ["osv"]))
        with patch.object(feeds, "fetch") as http:
            self.assertEqual(feeds.collect(REPO, ASSETS, ["epss", "nvd"]), ([], []))
            http.assert_not_called()

    def test_no_unrelated_enrichment(self):
        def fake(url, body=None):
            if url == feeds.OSV_URL:
                return json.dumps({"results": [{"vulns": [{"id": CVE}]}]}).encode()
            if url.startswith(feeds.EPSS_URL):
                return json.dumps({"data": [{"cve": CVE, "epss": "NaN"}]}).encode()
            return b'{"vulnerabilities":[{"cve":{"id":"CVE-2026-9999"}}]}'

        with patch.object(feeds, "fetch", side_effect=fake):
            rows, gaps = feeds.collect(REPO, ASSETS, ["osv", "nvd", "epss"])
        self.assertCountEqual(gaps, ["nvd", "epss"])
        self.assertEqual([r["source"] for r in rows], ["osv"])

    def test_alerts_projection_and_fixed_destinations(self):
        def fake(url, *, token):
            self.assertEqual(token, "forbidden")
            self.assertTrue(url.startswith(f"https://api.github.com/repos/{REPO}/"))
            self.assertTrue(url.endswith("/alerts?state=open&per_page=30"))
            row = {"number": 9, "state": "open", "secret": "forbidden", "rule": {"id": "forbidden"},
                   "html_url": "forbidden", "dependency": {
                       "package": {"ecosystem": "npm", "name": "fixture"}},
                   "security_advisory": {"ghsa_id": GHSA, "cve_id": CVE, "summary": "forbidden"},
                   "security_vulnerability": {"vulnerable_version_range": "< 1.3.0"}}
            return json.dumps([row, dict(row, state="closed")]).encode()

        with patch("subprocess.run", return_value=Mock(stdout=b"forbidden\n")) as gh, \
                patch.object(feeds, "fetch", side_effect=fake):
            rows, gaps = feeds.collect(REPO, ASSETS, ["alerts"])
        self.assertEqual(gh.call_args.args[0], ["gh", "auth", "token", "--hostname", "github.com"])
        self.assertEqual(gaps, [])
        self.assertCountEqual([r["source"] for r in rows], ["code-scanning", "secret-scanning", "dependabot"])
        self.assertEqual(next(r["ghsa"] for r in rows if r["source"] == "dependabot"), GHSA)
        self.assertNotIn("forbidden", json.dumps(rows))

    def test_private_mixed_and_malformed_refused(self):
        for url in ("http://good.test", "https://good.test:444/", "https://good.test@local/",
                    "https://good.test#ref", "https://good.test//x", "https://user:pass@good.test",
                    "https://127.0.0.1", "https://[::1]/", "https://good.test/\n"):
            with self.assertRaises(ValueError):
                feeds.fetch(url)
        self.dns.assert_not_called()
        self.dns.side_effect = None
        for addr in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:10.0.0.1",
                     "100.64.0.1", "224.0.0.1", "fc00::1", "2002:7f00:1::", "64:ff9b::7f00:1"):
            self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
                                     for ip in ("1.1.1.1", addr)]
            with self.assertRaises(ValueError), patch("socket.socket") as sock:
                feeds.fetch("https://good.test/feed")
            sock.assert_not_called()

    def test_slow_dns_and_malformed_alerts(self):
        with patch.object(feeds, "TIMEOUT", 0.02):
            self.dns.side_effect = lambda *a, **kw: time.sleep(1)
            with self.assertRaises(TimeoutError):
                feeds.fetch("https://good.test/feed")
        with patch("subprocess.run", return_value=Mock(stdout=b"forbidden\n")), \
                patch.object(feeds, "fetch", side_effect=[b'[]', b'[{"number":true,"state":"open"}]', b'[]']):
            self.assertEqual(feeds.collect(REPO, ASSETS, ["alerts"]), ([], ["alerts"]))

    def test_pinned_tls_no_redirect_no_oversize(self):
        self.dns.side_effect = None
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]
        with patch("socket.socket") as sock, patch("ssl.create_default_context") as tls, \
                patch.object(feeds._PinnedHTTPS, "getresponse") as get:
            response = get.return_value.__enter__.return_value
            response.status, response.length = 302, 0
            with self.assertRaises(ValueError):
                feeds.fetch("https://good.test/feed")
            response.read.assert_not_called()
            self.dns.assert_called_once()
            raw = sock.return_value.__enter__.return_value
            raw.connect.assert_called_once_with(("1.1.1.1", 443))
            tls.return_value.wrap_socket.assert_called_once_with(raw, server_hostname="good.test")
            response.status, response.length = 200, None
            response.read.return_value = b"x" * (feeds.MAX_BYTES + 1)
            with self.assertRaises(ValueError):
                feeds.fetch("https://good.test/feed")
            response.read.assert_called_once_with(feeds.MAX_BYTES + 1)
            with self.assertRaises(ValueError):
                feeds.fetch("https://good.test/feed", token="forbidden")


result = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(TestFeeds))
failed = len(result.errors) + len(result.failures)
print(f"TOTAL: {result.testsRun - failed} passed, {failed} failed")
sys.exit(int(not result.wasSuccessful()))
PY
