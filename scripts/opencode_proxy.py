#!/usr/bin/env python3
"""Local proxy that forwards OpenAI-compatible requests to an upstream base URL
and adds the headers OpenCode Go requires (x-opencode-session)."""
import http.server
import json
import sys
import urllib.error
import urllib.request
import uuid

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8797
UPSTREAM = (sys.argv[2] if len(sys.argv) > 2 else "https://opencode.ai/inference/go/openai/v1").rstrip("/")
SID = [str(uuid.uuid4())]


class H(http.server.BaseHTTPRequestHandler):
    def _forward(self, body: bytes | None = None, retry: bool = True) -> None:
        method = "POST" if body is not None else "GET"
        path = self.path
        if path.startswith("/v1/"):
            path = path[3:]
        req = urllib.request.Request(UPSTREAM + path, data=body, method=method)
        for k, v in self.headers.items():
            if k.lower() not in ("host", "content-length", "connection"):
                req.add_header(k, v)
        req.add_header("x-opencode-session", SID[0])
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                data = r.read()
                self.send_response(r.status)
                for k, v in r.headers.items():
                    if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as e:
            data = e.read()
            if retry and body is not None and e.code == 400 and b"Responses continuation" in data:
                SID[0] = str(uuid.uuid4())
                try:
                    payload = json.loads(body)
                    for m in payload.get("messages") or []:
                        if isinstance(m, dict):
                            for k in ("reasoning_content", "reasoning", "reasoning_details"):
                                m.pop(k, None)
                    body = json.dumps(payload).encode()
                except Exception:
                    pass
                return self._forward(body, retry=False)
            self.send_response(e.code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._forward(body)

    def do_GET(self) -> None:
        self._forward(None)

    def log_message(self, *a) -> None:
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
