"""Dedicated loopback-only Jarvis knowledge receiver. Not an inference endpoint."""
import argparse
import hashlib
import hmac
import http.server
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import time

from knowledge_batch import HEADER_BYTES, MAX_BYTES, install_batch

ROUTE = "/v1/knowledge"
WINDOW = 120
MAX_WIRE = MAX_BYTES + HEADER_BYTES
MAX_NONCES = 512


def _mac(key, domain, timestamp, nonce, digest, value):
    fields = (domain, timestamp, nonce, digest, str(value))
    return hmac.new(key, "\n".join(fields).encode("ascii"), hashlib.sha256).hexdigest()


def read_key(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("Knowledge publisher key must be a private regular file")
        key = file.read(33)
    if len(key) != 32:
        raise ValueError("Knowledge publisher key must be 32 bytes")
    return key


class PublishServer(http.server.HTTPServer):
    request_queue_size = 4

    def __init__(self, port, destination, nonce_db, key):
        destination = Path(destination)
        directory = destination.parent
        if (not destination.is_absolute() or directory.resolve() != directory or
                directory.stat().st_mode & 0o077 or destination.is_symlink()):
            raise ValueError("Use a fixed destination under a private, non-symlink directory")
        self.destination = destination
        self.nonce_db = nonce_db
        self.key = key
        super().__init__(("127.0.0.1", port), PublishHandler)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(3)
        return sock, address

    def claim_nonce(self, nonce, now, timestamp):
        with sqlite3.connect(self.nonce_db, timeout=1) as db:
            db.execute("CREATE TABLE IF NOT EXISTS knowledge_nonces (nonce TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
            db.execute("DELETE FROM knowledge_nonces WHERE expires < ?", (now,))
            if db.execute("SELECT COUNT(*) FROM knowledge_nonces").fetchone()[0] >= MAX_NONCES:
                return False
            try:
                db.execute("INSERT INTO knowledge_nonces VALUES (?,?)", (nonce, timestamp + WINDOW))
            except sqlite3.IntegrityError:
                return False
        return True


class PublishHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def send_result(self, code, result):
        payload = json.dumps(result).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(payload)

    def one_header(self, name):
        values = self.headers.get_all(name, [])
        return values[0] if len(values) == 1 else ""

    def do_POST(self):
        if self.path != ROUTE:
            return self.send_result(404, {"status": "not_found"})
        if (self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Expect") or
                self.one_header("Content-Type") != "application/octet-stream"):
            return self.send_result(415, {"status": "invalid_format"})
        length = self.one_header("Content-Length")
        timestamp = self.one_header("X-Jarvis-Time")
        nonce = self.one_header("X-Jarvis-Nonce")
        digest = self.one_header("X-Jarvis-Batch")
        signature = self.one_header("X-Jarvis-Signature")
        now = int(time.time())
        if not re.fullmatch(r"[1-9][0-9]{0,7}", length) or int(length) > MAX_WIRE:
            return self.send_result(413, {"status": "invalid_length"})
        if (not re.fullmatch(r"[0-9]{10,11}", timestamp) or abs(now - int(timestamp)) > WINDOW or
                not re.fullmatch(r"[0-9a-f]{32}", nonce) or not re.fullmatch(r"[0-9a-f]{64}", digest) or
                not re.fullmatch(r"[0-9a-f]{64}", signature) or not hmac.compare_digest(
                    _mac(self.server.key, "sirus-knowledge-publish-v1", timestamp, nonce, digest, length),
                    signature)):
            return self.send_result(403, {"status": "unauthorized"})
        try:
            if not self.server.claim_nonce(nonce, now, int(timestamp)):
                return self.send_result(409, {"status": "not_accepted"})
            deadline = time.monotonic() + 20
            remaining = int(length)
            checksum = hashlib.sha256()
            # Authenticate the exact complete wire bytes before parsing. Large
            # uploads spill privately instead of retaining two copies in RAM.
            with tempfile.SpooledTemporaryFile(max_size=512 * 1024, mode="w+b",
                                               dir=self.server.destination.parent) as batch:
                while remaining:
                    if time.monotonic() > deadline:
                        raise TimeoutError("Knowledge batch read deadline elapsed")
                    chunk = self.rfile.read1(min(65536, remaining))
                    if not chunk:
                        raise ValueError("Incomplete knowledge batch")
                    remaining -= len(chunk)
                    checksum.update(chunk)
                    batch.write(chunk)
                if checksum.hexdigest() != digest:
                    raise ValueError("Knowledge batch did not match signed request")
                batch.seek(0)
                count = install_batch(batch, self.server.destination)
        except ValueError:
            return self.send_result(422, {"status": "invalid_batch"})
        except (OSError, sqlite3.Error):
            return self.send_result(503, {"status": "not_available"})
        receipt = _mac(self.server.key, "sirus-knowledge-receipt-v1", timestamp, nonce, digest, count)
        return self.send_result(200, {"status": "published", "records": count,
                                     "sha256": digest, "nonce": nonce, "receipt": receipt})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Use a dedicated, unprivileged local port")
    os.umask(0o077)
    try:
        key = read_key(args.key_file)
        state = args.destination.parent / ".knowledge-publish-nonces.sqlite3"
        if state.is_symlink():
            raise ValueError("Invalid local replay database")
        with PublishServer(args.port, args.destination, state, key) as server:
            server.serve_forever()
    except (ValueError, OSError):
        parser.error("Unable to start the configured private receiver")


if __name__ == "__main__":
    main()
