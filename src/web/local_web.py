"""Shared HTTP responses for the loopback UI."""
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path


STATIC_DIR = Path(__file__).with_name("static")


class LocalHandler(BaseHTTPRequestHandler):
    def valid_host(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def reply(self, status, mime, body, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, status, obj):
        self.reply(status, "application/json; charset=utf-8", json.dumps(obj).encode())

    def log_message(self, *args):
        pass
