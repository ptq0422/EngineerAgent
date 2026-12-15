import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

data = json.loads(Path(__file__).with_name("workbench-test.json").read_text(encoding="utf-8"))

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/solidworks-verify":
            self.send_error(404)
            return
        self.send_response(302)
        self.send_header("Set-Cookie", f"engineering-local-user={data['owner']}; Path=/; HttpOnly; SameSite=Lax")
        self.send_header("Location", "http://localhost:32549/" + data["bootstrap"])
        self.end_headers()

with HTTPServer(("127.0.0.1", 32551), Handler) as server:
    server.timeout = 45
    server.handle_request()
