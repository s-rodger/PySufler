"""Optional RUAccent HTTP adapter, for a separately installed engine and cached weights."""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def log_message(self, *_):
        pass

    def send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.send_json(200 if self.path == "/health" else 404, {"ok": self.path == "/health"})

    def do_POST(self):
        if self.path != "/accent":
            return self.send_json(404, {"error": "Unknown route"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 32_000:
                raise ValueError()
            text = json.loads(self.rfile.read(size))["text"]
            if not isinstance(text, str) or not 1 <= len(text) <= 8000:
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            return self.send_json(400, {"error": "Invalid input"})
        self.send_json(200, {"text": self.server.accent.process_all(text)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8020)
    args = parser.parse_args()
    if not args.weights.is_dir():
        parser.error("Provide the prepared RUAccent weight directory")
    from ruaccent import RUAccent
    engine = RUAccent()
    engine.load(model="small", threads=2, workdir=str(args.weights.resolve()))
    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.accent = engine
        server.serve_forever()


if __name__ == "__main__":
    main()
