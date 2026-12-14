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


if __name__ == "__main__":
    unittest.main()
