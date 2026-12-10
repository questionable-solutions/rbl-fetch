"""Local stand-in for egrul.nalog.ru: the documented protocol, fixture PDF, no network.

Used for end-to-end runs on a machine that cannot reach the service (and in tests).

    python tests/fixtures/stub_egrul.py --port 8766 --inn 2540000000 \
        --pdf tests/fixtures/egrul_extract_synthetic.pdf
"""

from __future__ import annotations

import argparse
import json
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs


class StubState:
    def __init__(self, inn: str, pdf: bytes) -> None:
        self.inn = inn
        self.pdf = pdf
        self.search_polls = 0
        self.vyp_polls = 0


class Handler(BaseHTTPRequestHandler):
    state: StubState

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - stdlib signature
        return

    def _json(self, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        path = self.path.split("?", 1)[0]
        if path in ("/index.html", "/"):
            body = b"<html><body>stub</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Set-Cookie", "JSESSIONID=stub; Path=/")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/search-result/"):
            self.state.search_polls += 1
            if self.state.search_polls <= 1:
                self._json({"status": "wait"})
                return
            self._json(
                {
                    "status": "ok",
                    "rows": [
                        {
                            "i": self.state.inn,
                            "o": "1022500000000",
                            "n": "ПАО «Тест»",
                            "t": "ROW1",
                        }
                    ],
                }
            )
            return
        if path.startswith("/vyp-request/"):
            self._json({"t": "VYP1", "captchaRequired": False})
            return
        if path.startswith("/vyp-status/"):
            self.state.vyp_polls += 1
            self._json({"status": "wait" if self.state.vyp_polls <= 1 else "ready"})
            return
        if path.startswith("/vyp-download/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(self.state.pdf)))
            self.end_headers()
            self.wfile.write(self.state.pdf)
            return
        self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        length = int(self.headers.get("Content-Length", "0"))
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        query = (form.get("query") or [""])[0]
        if query != self.state.inn:
            self._json({"t": "SEARCH0", "captchaRequired": False})
            return
        self.state.search_polls = 0
        self.state.vyp_polls = 0
        self._json({"t": "SEARCH1", "captchaRequired": False})


def serve(port: int, inn: str, pdf_path: pathlib.Path) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"state": StubState(inn, pdf_path.read_bytes())})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--inn", default="2540000000")
    parser.add_argument("--pdf", type=pathlib.Path, required=True)
    args = parser.parse_args()
    server = serve(args.port, args.inn, args.pdf)
    print(f"stub egrul on http://127.0.0.1:{args.port} for INN {args.inn}", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
