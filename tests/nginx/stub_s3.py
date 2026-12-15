#!/usr/bin/env python3
"""stub_s3.py - stands in for the marketing bucket's S3 endpoint in test_routing.py.

Answers GET and HEAD over https on port 443 with 200, header X-Stub: s3 and the request path (query included) as the
body. A key whose name starts with missing answers 404 and one starting with denied 403, with S3's XML error bodies (S3 answers 403 for a
missing key when the reader cannot list the bucket). Echoes the Host header in X-Stub-Host and the request header
names in X-Stub-Headers, and sends the x-amz-* and Cache-Control headers S3 does so tests can check nginx drops them.
While /stub/control/no404 exists /site/404.html answers 403 too. While /stub/control/down exists it drops every connection, which nginx sees as S3 unreachable. (Stopping the
container instead would let Docker's DNS answer the bucket's name with the real S3.)
"""

import os
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TYPES = {".html": "text/html", ".css": "text/css", ".svg": "image/svg+xml", ".json": "application/json",
         ".xml": "application/xml", ".txt": "text/plain", ".woff2": "font/woff2", ".png": "image/png"}
ERRORS = {"missing": (404, "NoSuchKey"), "denied": (403, "AccessDenied")}


class Handler(BaseHTTPRequestHandler):
    def version_string(self) -> str:
        return "AmazonS3"

    def _answer(self, send_body: bool) -> None:
        path = self.path.split("?", 1)[0]
        name = path.rsplit("/", 1)[-1]
        status, code = next((v for prefix, v in ERRORS.items() if name.startswith(prefix)), (200, None))
        if path == "/site/404.html" and os.path.exists("/stub/control/no404"):
            status, code = 403, "AccessDenied"
        if code:
            body = f'<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>{code}</Code></Error>'.encode()
            content_type = "application/xml"
        else:
            body = self.path.encode()
            content_type = next((t for ext, t in TYPES.items() if path.endswith(ext)), "binary/octet-stream")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Stub", "s3")
        self.send_header("X-Stub-Host", self.headers.get("Host", ""))
        self.send_header("X-Stub-Headers", ",".join(sorted(k.lower() for k in self.headers.keys())))
        self.send_header("Cache-Control", "no-cache")
        for name in ("x-amz-id-2", "x-amz-request-id", "x-amz-version-id", "x-amz-server-side-encryption"):
            self.send_header(name, "stub")
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        self._answer(True)

    def do_HEAD(self) -> None:  # noqa: N802
        self._answer(False)

    def log_message(self, *args) -> None:
        pass


class Server(ThreadingHTTPServer):
    def verify_request(self, request, client_address) -> bool:
        return not os.path.exists("/stub/control/down")


if __name__ == "__main__":
    server = Server(("0.0.0.0", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/stub/cert/cert.pem", "/stub/cert/key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
