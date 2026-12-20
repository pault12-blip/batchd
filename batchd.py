#!/usr/bin/env python3
"""batchd - one multipart/batch POST in, N HTTP requests out, results streamed back.

Send one request:

    POST / HTTP/1.1
    Content-Type: multipart/batch; boundary=b1

Each part is an application/http message with an ABSOLUTE url and a Content-Id name.
The engine runs all parts in parallel and streams one multipart part back as each one
finishes, tagged "In-Reply-To: <name>". Plain HTTP, meant for a trusted network (VPN):
anyone who can reach this port can make it call anything it can reach, so bind it
to the VPN interface.
"""
import argparse
import http.client
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

DROP_REQUEST = {"content-length", "host", "connection", "transfer-encoding", "keep-alive"}
DROP_RESPONSE = {"content-length", "connection", "transfer-encoding", "keep-alive"}


class BadBatch(Exception):
    pass


def split_head(data):
    """Split an HTTP-style message at the first blank line -> (head, body)."""
    cuts = [(i, n) for i, n in ((data.find(b"\r\n\r\n"), 4), (data.find(b"\n\n"), 2)) if i != -1]
    if not cuts:
        return data, b""
    i, n = min(cuts)
    return data[:i], data[i + n:]


def strip_one_newline(data, end):
    for nl in (b"\r\n", b"\n"):
        if end == "start" and data.startswith(nl):
            return data[len(nl):]
        if end == "end" and data.endswith(nl):
            return data[:-len(nl)]
    return data


def parse_headers(lines):
    out = []
    for line in lines:
        if not line.strip():
            continue
        name, sep, value = line.partition(":")
        if not sep:
            raise BadBatch(f"bad header line: {line!r}")
        out.append((name.strip(), value.strip()))
    return out


def parse_batch(body, boundary):
    """Return a list of (name, method, url, headers, body); raise BadBatch on trouble."""
    delimiter = b"--" + boundary.encode()
    chunks = body.split(delimiter)
    if len(chunks) < 2:
        raise BadBatch("no parts found for the given boundary")
    requests, seen = [], set()
    for raw in chunks[1:]:
        if raw.startswith(b"--"):  # closing delimiter
            break
        raw = strip_one_newline(strip_one_newline(raw, "start"), "end")
        part_head, message = split_head(raw)
        part_headers = {k.lower(): v for k, v in parse_headers(part_head.decode("latin-1").splitlines())}
        name = part_headers.get("content-id", "").strip().strip("<>")
        if not name:
            raise BadBatch("every part needs a Content-Id name")
        if name in seen:
            raise BadBatch(f"duplicate Content-Id: {name}")
        seen.add(name)
        head, req_body = split_head(message)
        lines = head.decode("latin-1").splitlines()
        if not lines:
            raise BadBatch(f"{name}: empty request")
        tokens = lines[0].split()
        if len(tokens) < 2:
            raise BadBatch(f"{name}: bad request line: {lines[0]!r}")
        method, url = tokens[0].upper(), tokens[1]
        parts = urlsplit(url)
        if parts.scheme != "http" or not parts.hostname:
            raise BadBatch(f"{name}: need an absolute http:// url, got {url!r}")
        headers = [(k, v) for k, v in parse_headers(lines[1:]) if k.lower() not in DROP_REQUEST]
        requests.append((name, method, url, headers, req_body))
    if not requests:
        raise BadBatch("batch is empty")
    return requests


def call(method, url, headers, body, timeout):
    """Make one upstream request. Never raises: failures become a 502 result."""
    u = urlsplit(url)
    path = (u.path or "/") + ("?" + u.query if u.query else "")
    try:
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
        conn.request(method, path, body=body or None, headers=dict(headers))
        resp = conn.getresponse()
        data = resp.read()
        result = (resp.status, resp.reason, resp.getheaders(), data)
        conn.close()
        return result
    except Exception as exc:  # unreachable, timeout, reset, ...
        text = f"{type(exc).__name__}: {exc}".encode()
        return 502, "Bad Gateway", [("Content-Type", "text/plain")], text


def encode_part(boundary, name, status, reason, headers, data):
    head = [f"HTTP/1.1 {status} {reason}"]
    head += [f"{k}: {v}" for k, v in headers if k.lower() not in DROP_RESPONSE]
    head.append(f"Content-Length: {len(data)}")
    return (
        f"--{boundary}\r\nContent-Type: application/http\r\nIn-Reply-To: {name}\r\n\r\n".encode()
        + "\r\n".join(head).encode("latin-1", "replace")
        + b"\r\n\r\n" + data + b"\r\n"
    )

# 120 seconds!

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout_s = 120
    max_parallel = 32
    max_body = 10 * 1024 * 1024

    def reply_text(self, code, text):
        data = (text + "\n").encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def write_chunk(self, data):
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def do_POST(self):
        msg = Message()
        msg["Content-Type"] = self.headers.get("Content-Type", "")
        boundary = msg.get_param("boundary")
        if msg.get_content_type() not in ("multipart/batch", "multipart/http") or not boundary:
            return self.reply_text(415, "send Content-Type: multipart/batch; boundary=...")
        try:
            length = int(self.headers["Content-Length"])
        except (TypeError, ValueError):
            return self.reply_text(411, "Content-Length required")
        if length > self.max_body:
            return self.reply_text(413, "batch too large")
        try:
            batch = parse_batch(self.rfile.read(length), boundary)
        except BadBatch as exc:
            return self.reply_text(400, str(exc))

        out = secrets.token_hex(12)
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/batch; boundary={out}")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.flush()

        workers = min(len(batch), self.max_parallel)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(call, method, url, headers, body, self.timeout_s): name
                for name, method, url, headers, body in batch
            }
            try:
                for future in as_completed(futures):
                    status, reason, headers, data = future.result()
                    self.write_chunk(encode_part(out, futures[future], status, reason, headers, data))
                self.write_chunk(f"--{out}--\r\n".encode())
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                for future in futures:  # client left: skip calls that haven't started
                    future.cancel()
                self.close_connection = True

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))


def main():
    ap = argparse.ArgumentParser(description="multipart/batch fan-out engine")
    ap.add_argument("--host", default="127.0.0.1", help="address to bind (use your VPN address)")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--timeout", type=float, default=10, help="per-request upstream timeout, seconds")
    ap.add_argument("--max-parallel", type=int, default=32)
    ap.add_argument("--max-body", type=int, default=10 * 1024 * 1024, help="largest batch accepted, bytes")
    args = ap.parse_args()
    Handler.timeout_s, Handler.max_parallel, Handler.max_body = args.timeout, args.max_parallel, args.max_body
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"batchd listening on http://{args.host}:{args.port}/", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

