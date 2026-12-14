"""test_routing.py - where nginx sends each host and path, in Docker.

    python3 -m unittest -v tests/nginx/test_routing.py

Renders etc/nginx for production (marketing split installed) and beta (not) with render.py, starts compose.yml and
sends real requests. There is no uwsgi in the containers, so a request nginx hands to Django answers 502: these tests
read 502 without X-Stub as "went to Django". A request served from the bucket carries X-Stub: s3.
Set NGINX_TEST_KEEP=1 to leave the containers running afterwards.
"""

import http.client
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
PRODUCTION, BETA = 18081, 18082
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
    started = compose("up", "-d", "--wait", check=False)
    if started.returncode:
        logs = compose("logs", check=False)
        raise RuntimeError(f"compose up failed:\n{started.stderr}\n{logs.stdout}{logs.stderr}")
    wait_for(PRODUCTION)
    wait_for(BETA)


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
            return f"https://{host[: -len(domain)]}pivotalenergy.com{path}"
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


if __name__ == "__main__":
    unittest.main()
