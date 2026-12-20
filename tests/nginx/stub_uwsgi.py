"""stub_uwsgi.py - a stand-in for axis behind uwsgi, for test_routing.py.

Answers every request 200 with the account headers axis's AccountHeaderMiddleware sets, so the tests can check that
nginx logs them and keeps them from the client.
"""

import os
import socketserver
import struct

SOCKET = "/run/uwsgi/uwsgi.sock"
RESPONSE = (
    b"HTTP/1.1 200 OK\r\n"
    b"Content-Type: text/plain\r\n"
    b"Content-Length: 2\r\n"
    b"X-Axis-User: 7236\r\n"
    b"X-Axis-Company: 20584\r\n"
    b"X-Axis-Impersonator: 12\r\n"
    b"\r\n"
    b"ok"
)


class Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        _, size, _ = struct.unpack("<BHB", self.rfile.read(4))
        self.rfile.read(size)
        self.wfile.write(RESPONSE)


if __name__ == "__main__":
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    with socketserver.ThreadingUnixStreamServer(SOCKET, Handler) as server:
        os.chmod(SOCKET, 0o666)
        server.serve_forever()
