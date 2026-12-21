"""test_routing.py - where nginx sends each host and path, in Docker.

    python3 -m unittest -v tests/nginx/test_routing.py

Renders etc/nginx for production (marketing split installed) and beta (not) with render.py, starts compose.yml and
sends real requests. There is no uwsgi in the containers, so a request nginx hands to Django answers 502: these tests
read 502 without X-Stub as "went to Django". A request served from the bucket carries X-Stub: s3.
Set NGINX_TEST_KEEP=1 to leave the containers running afterwards.
"""

import http.client
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import render  # noqa: E402

COMPOSE = ["docker", "compose", "-f", str(HERE / "compose.yml")]
PRODUCTION, BETA, IDENTITY = 18081, 18082, 18083
OUT = HERE / "out"


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run([*COMPOSE, *args], capture_output=True, text=True, check=check)


def make_cert() -> None:
    cert = OUT / "cert"
    cert.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=stub-s3",
         "-keyout", str(cert / "key.pem"), "-out", str(cert / "cert.pem")],
        capture_output=True, check=True,
    )
    for name in ("key.pem", "cert.pem"):
        (cert / name).chmod(0o644)


def wait_for(port: int) -> None:
    deadline = time.monotonic() + 30
    while True:
        try:
            request(port, "pivotalenergy.com", "/robots.txt")
            return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def setUpModule() -> None:  # noqa: N802
    render.render("production", "stub-bucket", OUT / "production")
    render.render("beta", "stub-bucket", OUT / "beta")
    make_cert()
    (OUT / "control").mkdir(exist_ok=True)
    started = compose("up", "-d", "--wait", check=False)
    if started.returncode:
        logs = compose("logs", check=False)
        raise RuntimeError(f"compose up failed:\n{started.stderr}\n{logs.stdout}{logs.stderr}")
    wait_for(PRODUCTION)
    wait_for(BETA)
    wait_for(IDENTITY)


def tearDownModule() -> None:  # noqa: N802
    if not os.environ.get("NGINX_TEST_KEEP"):
        compose("down", "-v", "--remove-orphans", check=False)


class Response:
    def __init__(self, status: int, headers: dict[str, str], body: str):
        self.status, self.headers, self.body = status, headers, body

    @property
    def from_bucket(self) -> bool:
        return self.headers.get("x-stub") == "s3"

    @property
    def to_django(self) -> bool:
        return self.status == 502 and not self.from_bucket


def request(port: int, host: str, path: str, method: str = "GET", headers: dict | None = None,
            body: str | None = None) -> Response:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, body=body, headers={"Host": host, **(headers or {})})
        resp = conn.getresponse()
        return Response(resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read().decode("utf-8", "replace"))
    finally:
        conn.close()


def last_log(marker: str) -> dict:
    """The access log line for the request carrying `marker`, parsed; docker's log driver can lag the response."""
    deadline = time.monotonic() + 10
    while True:
        logs = compose("logs", "--no-log-prefix", "--no-color", "nginx-identity").stdout
        lines = [line for line in logs.splitlines() if marker in line and line.startswith("{")]
        if lines:
            return json.loads(lines[-1])
        if time.monotonic() > deadline:
            raise AssertionError(f"no access log line holds {marker!r}")
        time.sleep(0.2)


class HarnessTests(unittest.TestCase):
    def test_nginx_config_is_valid(self):
        for service in ("nginx-production", "nginx-beta"):
            with self.subTest(service=service):
                result = compose("exec", "-T", service, "nginx", "-t", check=False)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_health_reaches_django(self):
        for port in (PRODUCTION, BETA):
            for host in ("pivotalenergy.com", "10.0.1.23"):
                with self.subTest(port=port, host=host):
                    self.assertTrue(request(port, host, "/elb-health").to_django)


OLD_DOMAINS = ("pivotal.energy", "pivotalenergy.net", "pivotalenergy.us", "pivotalenergysolutions.com",
               "pivotalenergysolutions.net", "pivotalenergysolutions.us")
RETIRED_DOMAINS = ("greenquery.", "homerecord.")


def hosts() -> list[str]:
    lines = (HERE / "hosts.txt").read_text().splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def expected_redirect(host: str, path: str) -> str | None:
    """Where a request for host + path must be sent, or None when it must not be redirected."""
    if any(host.startswith(name) or f".{name}" in host for name in RETIRED_DOMAINS):
        return "https://pivotalenergy.com/"
    for domain in OLD_DOMAINS:
        if host == domain or host.endswith("." + domain):
            subdomain = host[: -len(domain)].removeprefix("www.")
            return f"https://{subdomain}pivotalenergy.com{path}"
    return None


class RedirectTests(unittest.TestCase):
    def test_hosts_file_lists_old_and_current_domains(self):
        names = hosts()
        self.assertIn("pivotalenergy.com", names)
        self.assertIn("axis.staging.pivotalenergy.net", names)
        self.assertIn("greenquery.com", names)

    def test_every_host_get(self):
        for port in (PRODUCTION, BETA):
            for host in hosts():
                with self.subTest(port=port, host=host):
                    response = request(port, host, "/x?y=1")
                    expected = expected_redirect(host, "/x?y=1")
                    if expected is None:
                        self.assertNotIn(response.status, (301, 308))
                    else:
                        self.assertEqual((response.status, response.headers.get("location")), (301, expected))

    def test_every_host_post_keeps_its_method(self):
        for host in hosts():
            expected = expected_redirect(host, "/api/v3/token/")
            if expected is None or expected == "https://pivotalenergy.com/":
                continue
            with self.subTest(host=host):
                response = request(PRODUCTION, host, "/api/v3/token/", "POST", {"Content-Type": "application/json"},
                                   '{"username": "x"}')
                self.assertEqual((response.status, response.headers.get("location")), (308, expected))

    def test_head_is_a_301(self):
        response = request(PRODUCTION, "axis.pivotalenergy.net", "/home/", "HEAD")
        self.assertEqual((response.status, response.headers.get("location")), (301, "https://axis.pivotalenergy.com/home/"))

    def test_retired_domains_drop_the_path(self):
        for method in ("GET", "POST"):
            with self.subTest(method=method):
                response = request(PRODUCTION, "greenquery.com", "/abc?d=1", method)
                self.assertEqual((response.status, response.headers.get("location")), (301, "https://pivotalenergy.com/"))

    def test_old_support_host_goes_to_the_new_one(self):
        response = request(PRODUCTION, "support.pivotalenergysolutions.com", "/hc/en-us/articles/1")
        self.assertEqual(response.headers.get("location"), "https://support.pivotalenergy.com/hc/en-us/articles/1")

    def test_lookalike_hosts_are_not_redirected(self):
        for host in ("pivotalenergy.com", "axis.pivotalenergy.com", "pivotalenergy.net.example.com",
                     "xpivotalenergy.net", "10.0.1.23"):
            with self.subTest(host=host):
                self.assertTrue(request(PRODUCTION, host, "/accounts/login/").to_django)


# pivotalenergy.com itself is off until launch (marketing.conf); staging is the marketing site.
APEX = "staging.pivotalenergy.com"
PAGE = "public, max-age=300"
DAY = "public, max-age=86400"
FOREVER = "public, max-age=31536000, immutable"


class MarketingSplitTests(unittest.TestCase):
    def assertFromBucket(self, response, object_path, cache):  # noqa: N802
        self.assertTrue(response.from_bucket, (response.status, response.headers))
        self.assertEqual((response.status, response.body, response.headers.get("cache-control")),
                         (200, object_path, cache))

    def test_home_page_for_visitors(self):
        self.assertFromBucket(request(PRODUCTION, APEX, "/"), "/site/index.html", PAGE)
        self.assertFromBucket(request(PRODUCTION, APEX, "/", headers={"Cookie": "csrftoken=abc"}), "/site/index.html", PAGE)

    def test_home_page_for_a_signed_in_user_is_the_app(self):
        response = request(PRODUCTION, APEX, "/", headers={"Cookie": "csrftoken=abc; sessionid=x"})
        self.assertTrue(response.to_django)

    def test_pages(self):
        for path, key in (("/about", "/site/about.html"), ("/contact", "/site/contact.html"),
                          ("/privacy", "/site/privacy.html"), ("/terms", "/site/terms.html"),
                          ("/products", "/site/products.html"), ("/apex", "/site/apex.html"),
                          ("/products/builders", "/site/products/builders.html"),
                          ("/apex/raters", "/site/apex/raters.html"),
                          ("/case-studies", "/site/case-studies.html"),
                          ("/case-studies/x", "/site/case-studies/x.html"),
                          ("/contact?kind=demo", "/site/contact.html"),
                          ("/about?acl", "/site/about.html")):
            with self.subTest(path=path):
                self.assertFromBucket(request(PRODUCTION, APEX, path), key, PAGE)

    def test_site_files_and_their_caching(self):
        for path, cache in (("/_site/og-default.png", DAY), ("/_site/a.css", DAY),
                            ("/_site/logo.9-RqnVM2.svg", FOREVER), ("/_site/Base.BR_Ta5WG.css", FOREVER),
                            ("/_site/brand/0.6.0/fonts/InterVariable.woff2", FOREVER),
                            ("/_site/build.json", "no-store"), ("/_site/brand/latest.json", "no-store")):
            with self.subTest(path=path):
                self.assertFromBucket(request(PRODUCTION, APEX, path), "/site" + path, cache)

    def test_robots_and_sitemaps(self):
        for path, key in (("/robots.txt", "/site/robots.txt"), ("/sitemap-index.xml", "/site/sitemap-index.xml"),
                          ("/sitemap-0.xml", "/site/sitemap-0.xml"), ("/sitemap.xml", "/site/sitemap-index.xml")):
            with self.subTest(path=path):
                self.assertFromBucket(request(PRODUCTION, APEX, path), key, PAGE)

    def test_the_bucket_request(self):
        response = request(PRODUCTION, APEX, "/about", headers={"Cookie": "sessionid=x", "Authorization": "Token y",
                                                                 "X-Forwarded-For": "1.2.3.4"})
        self.assertEqual(response.headers.get("x-stub-host"), "stub-bucket.s3.us-west-2.amazonaws.com")
        sent = response.headers.get("x-stub-headers", "").split(",")
        for name in ("cookie", "authorization", "x-forwarded-for"):
            self.assertNotIn(name, sent)
        self.assertFalse([name for name in response.headers if name.startswith("x-amz-")])
        self.assertNotEqual(response.headers.get("server"), "AmazonS3")

    def test_missing_page_is_the_sites_404(self):
        # The stub answers 404 for a key named missing*, and 403 for denied* as S3 does when the reader cannot list.
        for path in ("/products/missing", "/case-studies/denied"):
            with self.subTest(path=path):
                response = request(PRODUCTION, APEX, path)
                self.assertTrue(response.from_bucket)
                self.assertEqual((response.status, response.body, response.headers.get("cache-control")),
                                 (404, "/site/404.html", PAGE))

    def test_app_paths_reach_django(self):
        for path in ("/products-legacy/", "/about-us", "/contact-success/", "/app/", "/api/v3/health/",
                     "/.well-known/webauthn", "/accounts/login/", "/elb-health", "/products/a%20b"):
            with self.subTest(path=path):
                self.assertTrue(request(PRODUCTION, APEX, path).to_django)
        self.assertEqual(request(PRODUCTION, APEX, "/app/main.abc.js").status, 301)

    def test_other_methods_reach_django(self):
        for method in ("POST", "PUT", "DELETE"):
            with self.subTest(method=method):
                self.assertTrue(request(PRODUCTION, APEX, "/contact", method, body="x").to_django)

    def test_only_the_apex_is_the_marketing_site(self):
        for host in ("pivotalenergy.com", "www.pivotalenergy.com", "apex.pivotalenergy.com", "axis.pivotalenergy.com",
                     "production.pivotalenergy.com", "10.0.1.23"):
            with self.subTest(host=host):
                self.assertTrue(request(PRODUCTION, host, "/").to_django)
                self.assertTrue(request(PRODUCTION, host, "/about").to_django)
                robots = request(PRODUCTION, host, "/robots.txt")
                self.assertFalse(robots.from_bucket)
                self.assertEqual(robots.status, 200)
        for host in ("staging.pivotalenergy.com", "www.staging.pivotalenergy.com"):
            with self.subTest(host=host):
                self.assertTrue(request(PRODUCTION, host, "/about").from_bucket)
                self.assertTrue(request(PRODUCTION, host, "/").from_bucket)

    def test_beta_has_no_marketing_site(self):
        for host in ("pivotalenergy.com", "beta.pivotalenergy.com"):
            with self.subTest(host=host):
                self.assertTrue(request(BETA, host, "/about").to_django)
                self.assertTrue(request(BETA, host, "/").to_django)

    def test_bucket_unreachable_is_the_error_page(self):
        error_page = (OUT / "production/html/50x.html").read_text()
        down = OUT / "control/down"
        down.touch()
        try:
            response = request(PRODUCTION, APEX, "/about")
        finally:
            down.unlink()
        self.assertEqual(response.status, 502)
        # nginx rests a failed address for fail_timeout (10s); S3 has several, the stub one.
        deadline = time.monotonic() + 20
        while not request(PRODUCTION, APEX, "/about").from_bucket:
            self.assertLess(time.monotonic(), deadline, "the site did not come back with the bucket")
            time.sleep(1)
        self.assertEqual(response.body, error_page)
        self.assertNotIn("<Error>", response.body)

    def test_no_404_page_in_the_bucket_is_the_local_404(self):
        local = (OUT / "production/html/404.html").read_text()
        flag = OUT / "control/no404"
        flag.touch()
        try:
            response = request(PRODUCTION, APEX, "/products/missing")
        finally:
            flag.unlink()
        self.assertEqual((response.status, response.body), (404, local))

    def test_app_hosts_keep_their_error_pages(self):
        # No uwsgi in the containers, so every request for the app fails 502 and must get the host's branded page.
        html = OUT / "production/html"
        for host, path, cookie, page in (("axis.pivotalenergy.com", "/", "", "50x.html"),
                                         ("apex.pivotalenergy.com", "/", "", "50x-apex.html"),
                                         ("neea.pivotalenergy.com", "/about", "", "50x-neea.html"),
                                         (APEX, "/", "sessionid=x", "50x.html"),
                                         (APEX, "/accounts/login/", "", "50x.html")):
            with self.subTest(host=host, path=path):
                response = request(PRODUCTION, host, path, headers={"Cookie": cookie} if cookie else None)
                self.assertEqual((response.status, response.body), (502, (html / page).read_text()))

    def test_internal_paths_cannot_be_asked_for(self):
        # Asked for directly they are not found: the answer is a 404 page, never the object behind the path.
        for path in ("/_marketing/about", "/_marketing/", "/_marketing/_site/build.json", "/_marketing_404"):
            with self.subTest(path=path):
                response = request(PRODUCTION, APEX, path)
                self.assertEqual(response.status, 404)
                self.assertNotIn(response.body, ("/site/about.html", "/site/index.html", "/site/_site/build.json"))

    def test_marketing_files_carry_no_other_placeholder(self):
        for name in ("marketing.conf", "marketing-proxy.inc"):
            with self.subTest(name=name):
                source = (render.REPO / "etc/nginx/default.d" / name).read_text()
                rendered = (OUT / "production/etc/nginx/default.d" / name).read_text()
                expected = source.replace("_MARKETING_BUCKET_", "stub-bucket").replace("169.254.169.253", "127.0.0.11")
                self.assertEqual(rendered, expected)


class AccessLogTests(unittest.TestCase):
    """CloudWatch reads fields only from lines that are valid JSON, and alerts and searches rely on these fields."""

    def test_account_is_logged_and_kept_from_the_client(self):
        for path in ("/api/v3/users/?m=acct-api", "/accounts/login/?m=acct-login", "/elb-health?m=acct-health"):
            with self.subTest(path=path):
                resp = request(IDENTITY, "pivotalenergy.com", path)
                self.assertEqual(resp.status, 200)
                self.assertEqual([name for name in resp.headers if name.startswith("x-axis-")], [])
        line = last_log("m=acct-api")
        self.assertEqual((line["user_id"], line["company_id"], line["impersonator_id"]), ("1234", "567", "12"))

    def test_client_cannot_supply_the_account(self):
        request(IDENTITY, "pivotalenergy.com", "/api/v3/users/?m=forged", headers={"X-Axis-User": "1"})
        self.assertEqual(last_log("m=forged")["user_id"], "1234")

    def test_redirected_request_logs_the_host_it_asked_for(self):
        resp = request(IDENTITY, "homeinnovation.pivotalenergy.net", "/api/v3/users/?m=old-host")
        self.assertIn(resp.status, (301, 308))
        line = last_log("m=old-host")
        self.assertEqual((line["host"], line["status"]), ("homeinnovation.pivotalenergy.net", resp.status))
        self.assertEqual((line["user_id"], line["company_id"], line["impersonator_id"]), ("", "", ""))

    def test_quotes_and_backslashes_in_the_user_agent(self):
        request(IDENTITY, "pivotalenergy.com", "/api/v3/users/?m=agent", headers={"User-Agent": 'a"b\\c'})
        self.assertEqual(last_log("m=agent")["user_agent"], 'a"b\\c')

    def test_credential_type_is_logged_never_the_credential(self):
        """A 401 carries no account, so the alert says what the caller sent: nothing usually means a redirect dropped it."""
        cases = (
            ("none", None),
            ("bearer", "Bearer s3cret-jwt"),
            ("basic", "Basic czNjcmV0OnBhc3M="),
            ("token", "Token s3cret-key"),
            ("other", "Digest s3cret"),
        )
        for expected, value in cases:
            with self.subTest(expected=expected):
                marker = f"m=auth-{expected}"
                request(IDENTITY, "pivotalenergy.com", f"/api/v3/users/?{marker}",
                        headers={"Authorization": value} if value else None)
                line = last_log(marker)
                self.assertEqual(line["auth"], expected)
                self.assertNotIn("s3cret", json.dumps(line))
                self.assertNotIn("czNjcmV0", json.dumps(line))

    def test_missing_user_agent_is_a_dash(self):
        """The 401 alert counts per client and user agent, and AWS does not say it counts an empty key."""
        request(IDENTITY, "pivotalenergy.com", "/api/v3/users/?m=no-agent")
        self.assertEqual(last_log("m=no-agent")["user_agent"], "-")


if __name__ == "__main__":
    unittest.main()
