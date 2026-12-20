#!/usr/bin/env python3
"""toyserver - two tiny HTTP servers on two ports, with endpoints that take different times.

Used to try out batchd. Every port serves the same endpoints:

    /fast         answers after 0.05 s
    /medium       answers after 0.6 s
    /slow         answers after 2.0 s
    /delay/<sec>  answers after <sec> seconds (max 30)
    /echo         answers at once (a POST body is sent back)

GET and POST both work on all of them; a POST body is echoed back after the delay.
"""
import argparse
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DELAYS = {"/fast": 0.05, "/medium": 0.6, "/slow": 10.0, "/echo": 0.0}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def delay(self):
        path = self.path.split("?")[0]
        if path in DELAYS:
            return DELAYS[path]
        if path.startswith("/delay/"):
            try:
                return min(max(float(path[len("/delay/"):]), 0.0), 30.0)
            except ValueError:
                return None
        return None

    def handle_any(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        delay = self.delay()
        if delay is None:
            data = b"not found\n"
            self.send_response(404)
        else:
            time.sleep(delay)
            head = f"{self.command} {self.path} on :{self.server.server_port} after {delay}s\n"
            data = head.encode() + (b"body: " + body + b"\n" if body else b"")
            self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = handle_any

    def log_message(self, fmt, *args):
        pass


def main():
    ap = argparse.ArgumentParser(description="toy servers with slow and fast endpoints")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--ports", type=int, nargs="+", default=[9001, 9002])
    args = ap.parse_args()
    for port in args.ports:
        server = ThreadingHTTPServer((args.host, port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"toyserver on http://{args.host}:{port}/", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
