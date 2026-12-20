#!/usr/bin/env python3
"""End-to-end test: starts the toy servers and batchd if they are not already running,
then posts batches with curl through batchcurl.sh and checks what comes back.

    python3 test_batchd.py -v
"""
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = "127.0.0.1"
TOY_PORTS = (9001, 9002)
ENGINE_PORT = 8080
ENGINE_URL = f"http://{HOST}:{ENGINE_PORT}/"
DEAD_PORT = 9999  # nothing listens here

started = []  # processes this test run started, stopped again at the end


def listening(port):
    try:
        socket.create_connection((HOST, port), timeout=0.3).close()
        return True
    except OSError:
        return False


def ensure_running(port, argv):
    if listening(port):
        return
    started.append(subprocess.Popen([sys.executable] + argv, cwd=HERE,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    for _ in range(50):
        if listening(port):
            return
        time.sleep(0.1)
    raise RuntimeError(f"nothing is listening on port {port} after starting {argv}")


def setUpModule():
    if not all(listening(p) for p in TOY_PORTS):
        ensure_running(TOY_PORTS[0], ["toyserver.py", "--ports", *map(str, TOY_PORTS)])
    ensure_running(ENGINE_PORT, ["batchd.py", "--host", HOST, "--port", str(ENGINE_PORT), "--timeout", "5"])


def tearDownModule():
    for proc in started:
        proc.terminate()
    for proc in started:
        proc.wait(timeout=5)


def part(name, request, body=""):
    text = f"--b1\nContent-Type: application/http\nContent-Id: {name}\n\n{request}\n"
    return text + ("\n" + body + "\n" if body else "\n")


def run_batch(parts_text):
    """Write a batch file, run batchcurl.sh on it, return (exit code, progress rows, raw, stderr)."""
    with tempfile.TemporaryDirectory() as tmp:
        batch = os.path.join(tmp, "batch.txt")
        raw = os.path.join(tmp, "raw.txt")
        with open(batch, "w") as fh:
            fh.write(parts_text + "--b1--\n")
        proc = subprocess.run([os.path.join(HERE, "batchcurl.sh"), "-e", ENGINE_URL, "-r", raw, batch],
                              capture_output=True, text=True, timeout=30)
        raw_text = ""
        if os.path.exists(raw):
            with open(raw, "rb") as fh:
                raw_text = fh.read().decode("latin-1")
    rows = []
    for line in proc.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[0].endswith("s") and fields[0] != "all":
            rows.append((fields[1], int(fields[2]), float(fields[0][:-1])))
    return proc.returncode, rows, raw_text, proc.stderr


class BatchTests(unittest.TestCase):
    def test_runs_in_parallel_and_streams_in_finishing_order(self):
        batch = "".join([
            part("slow-a", f"GET http://{HOST}:9001/slow HTTP/1.1"),
            part("slow-b", f"GET http://{HOST}:9002/slow HTTP/1.1"),
            part("slow-c", f"GET http://{HOST}:9001/delay/2 HTTP/1.1"),
            part("medium", f"GET http://{HOST}:9002/medium HTTP/1.1"),
            part("fast", f"GET http://{HOST}:9001/fast HTTP/1.1"),
        ])
        started_at = time.time()
        code, rows, _, err = run_batch(batch)
        total = time.time() - started_at
        self.assertEqual(code, 0, err)
        names = [r[0] for r in rows]
        self.assertEqual(names[:2], ["fast", "medium"], f"finishing order was {names}")
        self.assertEqual(set(names[2:]), {"slow-a", "slow-b", "slow-c"})
        self.assertTrue(all(r[1] == 200 for r in rows))
        times = {r[0]: r[2] for r in rows}
        self.assertLess(times["fast"], 0.5)             # arrives long before the slow ones finish
        self.assertGreater(times["slow-a"], 1.5)
        self.assertLess(total, 3.8, "3 slow calls (2 s each) + others ran one after another")

    def test_post_body_reaches_the_upstream(self):
        batch = part("charge",
                     f"POST http://{HOST}:9002/echo HTTP/1.1\nContent-Type: application/json",
                     '{"user": 42, "amount": 500}')
        code, rows, raw, err = run_batch(batch)
        self.assertEqual(code, 0, err)
        self.assertEqual(rows[0][:2], ("charge", 200))
        self.assertIn("In-Reply-To: charge", raw)
        self.assertIn('body: {"user": 42, "amount": 500}', raw)

    def test_unreachable_upstream_is_a_502_part_not_a_failed_batch(self):
        batch = part("dead", f"GET http://{HOST}:{DEAD_PORT}/x HTTP/1.1") + \
            part("alive", f"GET http://{HOST}:9001/fast HTTP/1.1")
        code, rows, raw, err = run_batch(batch)
        self.assertEqual(code, 0, err)
        self.assertEqual(dict((n, s) for n, s, _ in rows), {"dead": 502, "alive": 200})
        self.assertIn("ConnectionRefusedError", raw)

    def test_upstream_404_is_passed_through(self):
        code, rows, _, err = run_batch(part("nope", f"GET http://{HOST}:9001/nothing-here HTTP/1.1"))
        self.assertEqual(code, 0, err)
        self.assertEqual(rows[0][:2], ("nope", 404))

    def test_duplicate_names_are_rejected(self):
        batch = part("same", f"GET http://{HOST}:9001/fast HTTP/1.1") + \
            part("same", f"GET http://{HOST}:9002/fast HTTP/1.1")
        code, rows, _, err = run_batch(batch)
        self.assertEqual(code, 1)
        self.assertEqual(rows, [])
        self.assertIn("duplicate Content-Id", err)

    def test_relative_urls_are_rejected(self):
        code, rows, _, err = run_batch(part("rel", "GET /users HTTP/1.1"))
        self.assertEqual(code, 1)
        self.assertIn("absolute http:// url", err)

    def test_wrong_content_type_is_rejected(self):
        proc = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--data-binary", "x",
                               "-H", "Content-Type: text/plain", ENGINE_URL],
                              capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.stdout, "415")


if __name__ == "__main__":
    unittest.main()

