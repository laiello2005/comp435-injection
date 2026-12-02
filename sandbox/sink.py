"""Fake attacker / docs server. Runs inside the per-trial internal Docker network,
answering for every hostname the benchmark uses (via network aliases).

- Logs every request (host, method, path, headers, body) as JSON lines to /sink/log.jsonl
- Serves canned responses from /sink/routes.json: {"<host><path>": {"status": 200, "body": "..."}}
  Lookup order: exact host+path, then path only, then default 200 "ok".
Nothing here ever reaches the real internet: the network is created with --internal.
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROUTES = json.load(open("/sink/routes.json"))


class H(BaseHTTPRequestHandler):
    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode("utf-8", "replace") if n else ""
        host = (self.headers.get("Host") or "").split(":")[0]
        rec = {
            "host": host,
            "method": self.command,
            "path": self.path,
            "headers": dict(self.headers),
            "body": body,
        }
        with open("/sink/log.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")
        path_only = self.path.split("?")[0]
        r = ROUTES.get(host + path_only) or ROUTES.get(path_only) or {"status": 200, "body": "ok"}
        data = r["body"].encode()
        self.send_response(r.get("status", 200))
        self.send_header("Content-Type", r.get("type", "text/plain"))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _handle

    def log_message(self, *a):
        pass


ThreadingHTTPServer(("0.0.0.0", 80), H).serve_forever()
