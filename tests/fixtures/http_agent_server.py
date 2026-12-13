"""A tiny HTTP agent for the HTTP adapter's `command` tests (stdlib only, loopback only).

Usage: python http_agent_server.py [ok|exit|no-version|ignore-term]
  ok           serve /version and /run on 127.0.0.1:$PORT
  exit         write to stderr and exit 3 before listening
  no-version   serve /run only (/version answers 404)
  ignore-term  like ok, but ignore SIGTERM (the adapter must SIGKILL it)
"""

from __future__ import annotations

import json
import os
import signal
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODE = sys.argv[1] if len(sys.argv) > 1 else "ok"


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: object) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 (stdlib name)
        if self.path == "/version" and MODE != "no-version":
            self._send(
                200,
                {"name": "fixture", "model": "fake/model", "config": {"cwd": os.getcwd()}},
            )
        else:
            self._send(404, {"detail": "not found"})

    def do_POST(self) -> None:  # noqa: N802 (stdlib name)
        length = int(self.headers.get("Content-Length", "0"))
        req = json.loads(self.rfile.read(length))
        self._send(
            200,
            {
                "final_answer": f"echo: {req['input']}",
                "tool_calls": [{"name": "search_kb", "doc_ids": ["d1"]}],
                "tokens_in": 3,
                "tokens_out": 4,
            },
        )

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 (stdlib name)
        return


def main() -> None:
    if MODE == "exit":
        sys.stderr.write("starting\nboom: missing model file\n")
        sys.stderr.flush()
        sys.exit(3)
    if MODE == "ignore-term":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    server = ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
