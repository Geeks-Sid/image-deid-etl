import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output quiet
        pass

    def _serve(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.server.calls.append((method, self.path, self.headers.get("Authorization")))
        route = self.server.routes.get((method, self.path))
        if callable(route):
            route = route(body)
        status, payload, declared_length = route or (404, b'{"HttpError": "Not Found"}', None)
        self.send_response(status)
        # declared_length > len(payload) simulates a connection dropped mid-download.
        self.send_header("Content-Length", str(declared_length if declared_length is not None else len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        if declared_length is not None:
            self.close_connection = True

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        self._serve("POST")


@pytest.fixture
def fake_orthanc(monkeypatch):
    """A real local HTTP server standing in for Orthanc, with ORTHANC_* env pointing at it.

    Register responses with `fake_orthanc.json("GET", "/studies/", [...])` or `fake_orthanc.route(method, path, (status, bytes, declared_len))`.
    """
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.routes, server.calls = {}, []
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    monkeypatch.setenv("ORTHANC_CREDENTIALS", "alice:p@ss")
    monkeypatch.setenv("ORTHANC_HOST", "127.0.0.1")
    monkeypatch.setenv("ORTHANC_PORT", str(server.server_address[1]))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    def route(method, path, response):
        server.routes[(method, path)] = response

    def json_route(method, path, value, status=200):
        route(method, path, (status, json.dumps(value).encode(), None))

    server.route, server.json = route, json_route
    yield server
    server.shutdown()
    server.server_close()
