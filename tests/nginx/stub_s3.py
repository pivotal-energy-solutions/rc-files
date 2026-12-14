#!/usr/bin/env python3
"""stub_s3.py - stands in for the marketing bucket's S3 endpoint in test_routing.py.

Answers GET and HEAD over https on port 443 with 200, header X-Stub: s3 and the request path (query included) as the
body. /site/missing.html answers 404 and /site/denied.html 403, with S3's XML error bodies (S3 answers 403 for a
missing key when the reader cannot list the bucket). Echoes the Host header in X-Stub-Host and the request header
names in X-Stub-Headers, and sends the x-amz-* and Cache-Control headers S3 does so tests can check nginx drops them.
"""

import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TYPES = {".html": "text/html", ".css": "text/css", ".svg": "image/svg+xml", ".json": "application/json",
         ".xml": "application/xml", ".txt": "text/plain", ".woff2": "font/woff2", ".png": "image/png"}
ERRORS = {"/site/missing.html": (404, "NoSuchKey"), "/site/denied.html": (403, "AccessDenied")}


class Handler(BaseHTTPRequestHandler):
    def _answer(self, send_body: bool) -> None:
        path = self.path.split("?", 1)[0]
        status, code = ERRORS.get(path, (200, None))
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
        self.send_header("Server", "AmazonS3")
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


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/stub/cert/cert.pem", "/stub/cert/key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
