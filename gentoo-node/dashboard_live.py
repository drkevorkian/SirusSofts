"""Authenticated, bounded WebSocket feed for the private Gentoo dashboard.

Uses an HTTPS-authenticated one-minute token issued by dashboard.py after
HTTP Basic authentication. Token is sent as the first masked WebSocket
message, never in URL or browser logs. No commands are accepted.
"""
from __future__ import annotations
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import secrets
import select
import struct
import threading
import time

# Loopback HTTP/WS is permitted solely for a browser running on Gentoo itself.
# The service binds 127.0.0.1:18080; the public sites remain HTTPS/WSS only.
ALLOWED_ORIGINS = {
    "sirussofts.com": "https://sirussofts.com",
    "gentoo.sirussofts.com": "https://gentoo.sirussofts.com",
    "127.0.0.1:18080": "http://127.0.0.1:18080",
}
ALLOWED_HOSTS = tuple(ALLOWED_ORIGINS)
MAX_CONNECTIONS = 12
MAX_FRAME = 2048


def _private_record(path, *, owner, limit):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as handle:
        info=os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=owner or
                info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o600 or
                not 0<info.st_size<=limit):
            raise ValueError("Unsafe dashboard private record")
        raw=handle.read(limit+1)
        if len(raw)!=info.st_size:raise ValueError("Dashboard private record changed")
    return raw


def _epoch_path(auth_path):
    return Path(auth_path).with_suffix(".session")


def _derive_session_secret(record,epoch):
    if not isinstance(record,str) or not re.fullmatch(r"[a-f0-9]{64}",epoch):
        raise ValueError("Invalid dashboard session generation")
    return hmac.new(record.encode(),b"gentoo-dashboard-session-v1\n"+epoch.encode(),hashlib.sha256).hexdigest()


def new_session_secret(record,auth_path=None):
    """Fresh process generation; publish only to the existing local private owner.

    Diagnostics read the local epoch plus the existing password verifier. The
    browser receives neither; no old signed tokens are valid after restart.
    """
    epoch=secrets.token_hex(32)
    if auth_path is not None:
        auth_path=Path(auth_path)
        owner=os.geteuid()
        if auth_path.parent.resolve(strict=True)!=auth_path.parent:
            raise ValueError("Unsafe dashboard credential directory")
        info=auth_path.parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=owner
                or stat.S_IMODE(info.st_mode)!=0o700):
            raise ValueError("Unsafe dashboard credential directory")
        if _private_record(auth_path,owner=owner,limit=1024).decode().strip()!=record:
            raise ValueError("Dashboard password record changed")
        target=_epoch_path(auth_path)
        if target.exists() or target.is_symlink():
            _private_record(target,owner=owner,limit=64)
        fd,name=tempfile.mkstemp(prefix=".dashboard-session-",dir=target.parent)
        try:
            with os.fdopen(fd,"wb") as handle:
                os.fchmod(handle.fileno(),0o600)
                handle.write(epoch.encode());handle.flush();os.fsync(handle.fileno())
            os.replace(name,target)
            parent=os.open(target.parent,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
            try:os.fsync(parent)
            finally:os.close(parent)
        finally:
            if os.path.exists(name):os.unlink(name)
    return _derive_session_secret(record,epoch)


def current_session_secret(auth_path):
    """Local diagnostics only. No fallback to the persistent password hash."""
    auth_path=Path(auth_path)
    owner=auth_path.lstat().st_uid
    if os.geteuid() not in (0,owner):
        raise ValueError("Private dashboard session generation unavailable")
    record=_private_record(auth_path,owner=owner,limit=1024).decode().strip()
    epoch=_private_record(_epoch_path(auth_path),owner=owner,limit=64).decode()
    return _derive_session_secret(record,epoch)


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def new_token(secret: str, *, now: int | None = None) -> str:
    now = int(time.time()) if now is None else now
    payload = json.dumps({"exp": now + 90, "nonce": secrets.token_hex(16)},
                         separators=(",", ":")).encode()
    return b64(payload) + "." + b64(hmac.new(secret.encode(), payload, hashlib.sha256).digest())


def verify_token(secret: str, token: str, *, now: int | None = None) -> bool:
    now = int(time.time()) if now is None else now
    if not isinstance(token, str) or len(token) > 256 or token.count(".") != 1:
        return False
    try:
        raw, sig = token.split(".")
        payload = unb64(raw)
        digest = unb64(sig)
        if len(digest) != 32 or not hmac.compare_digest(
            hmac.new(secret.encode(), payload, hashlib.sha256).digest(), digest
        ):
            return False
        claims = json.loads(payload)
        return (type(claims) is dict and type(claims.get("exp")) is int
                and now - 2 <= claims["exp"] <= now + 92
                and isinstance(claims.get("nonce"), str)
                and len(claims["nonce"]) == 32)
    except (ValueError, TypeError, UnicodeError, OverflowError):
        return False


class LiveState:
    """One producer shared by every viewer, not one coordinator poll per socket."""
    def __init__(self, initial: dict | None = None):
        self.condition = threading.Condition()
        self.version = 0
        self.snapshot = initial or {
            "type": "snapshot", "metrics": {}, "hardware": {},
            "jobs": [], "graph": [], "sync": "Collecting live data."
        }
        self.last_serialized = None

    def publish(self, value: dict) -> bool:
        serialized = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        if len(serialized) > 250000:
            return False
        with self.condition:
            if serialized == self.last_serialized:
                return False
            self.last_serialized = serialized
            self.snapshot = value
            self.version += 1
            self.condition.notify_all()
        return True

    def wait(self, last: int, timeout: float = 15) -> tuple[int, dict]:
        with self.condition:
            if self.version == last:
                self.condition.wait(timeout)
            return self.version, self.snapshot


def masked_frame(reader):
    header = reader.read(2)
    if len(header) != 2 or header[0] & 0x70 or not header[1] & 0x80:
        raise ValueError("Invalid WebSocket client frame")
    opcode = header[0] & 15
    length = header[1] & 127
    if length == 126:
        data = reader.read(2)
        if len(data) != 2:
            raise ValueError("Truncated frame")
        length = struct.unpack("!H", data)[0]
    elif length == 127:
        raise ValueError("Oversized client frame")
    if length > MAX_FRAME:
        raise ValueError("Client frame exceeds limit")
    mask = reader.read(4)
    if len(mask) != 4:
        raise ValueError("Truncated mask")
    payload = reader.read(length)
    if len(payload) != length:
        raise ValueError("Truncated payload")
    return opcode, bytes(char ^ mask[i % 4] for i, char in enumerate(payload))


def frame(payload: bytes, opcode: int = 1) -> bytes:
    length = len(payload)
    prefix = bytes((0x80 | opcode,))
    if length < 126:
        return prefix + bytes((length,)) + payload
    if length <= 65535:
        return prefix + bytes((126,)) + struct.pack("!H", length) + payload
    return prefix + bytes((127,)) + struct.pack("!Q", length) + payload


def _authenticated_subprotocol(headers, secret: str) -> bool:
    """Authenticate before HTTP 101; do not rely on a fragile first frame.

    Browsers cannot add custom Authorization headers to WebSocket requests.
    The short-lived HMAC token is therefore carried in one offered subprotocol,
    while the agreed response subprotocol is always the fixed 'sirus-live'.
    Neither a token nor a secret is written to URLs or application logs.
    """
    offered = headers.get("Sec-WebSocket-Protocol", "")
    if not isinstance(offered, str) or not 0 < len(offered) <= 512:
        return False
    parts = [item.strip() for item in offered.split(",")]
    if len(parts) != 2 or parts[0] != "sirus-live":
        return False
    signed = parts[1]
    if not signed.startswith("sirus-auth."):
        return False
    return verify_token(secret, signed[len("sirus-auth."):])


def stream(handler) -> None:
    """Perform an authenticated HTTP/1.1 WebSocket upgrade, then send snapshots."""
    slots = handler.server.live_slots
    if not slots.acquire(blocking=False):
        handler.send(503, b"Live dashboard connection limit reached",
                     "text/plain; charset=utf-8")
        return
    upgraded = False
    try:
        headers = handler.headers
        host = headers.get("Host", "").lower()
        origin = headers.get("Origin", "")
        key = headers.get("Sec-WebSocket-Key", "")
        try:
            raw_key = base64.b64decode(key, validate=True)
        except (ValueError, TypeError):
            raw_key = b""
        if (host not in ALLOWED_ORIGINS
                or origin != ALLOWED_ORIGINS[host]
                or handler.request_version != "HTTP/1.1"
                or headers.get("Upgrade", "").lower() != "websocket"
                or "upgrade" not in headers.get("Connection", "").lower()
                or headers.get("Sec-WebSocket-Version") != "13"
                or len(raw_key) != 16):
            handler.send(403, b"WebSocket handshake rejected",
                         "text/plain; charset=utf-8")
            return
        if not _authenticated_subprotocol(headers, handler.server.secret):
            handler.send(403, b"WebSocket authentication rejected",
                         "text/plain; charset=utf-8")
            return
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()
        handler.send_response(101, "Switching Protocols")
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.send_header("Sec-WebSocket-Accept", accept)
        handler.send_header("Sec-WebSocket-Protocol", "sirus-live")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.flush()
        handler.close_connection = True
        upgraded = True
        handler.connection.settimeout(25)
        handler.wfile.write(frame(b'{"type":"ready"}'))
        handler.wfile.flush()
        current = -1
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            version, state = handler.server.live_state.wait(current, 12)
            if version != current:
                outgoing = json.dumps(state, separators=(",", ":"), ensure_ascii=True).encode()
                handler.wfile.write(frame(outgoing))
                handler.wfile.flush()
                current = version
            else:
                handler.wfile.write(frame(b"", opcode=9))
                handler.wfile.flush()
            # Browsers respond to PING with masked PONG. Read control frames,
            # detect closes, and reject client data (this is a read-only feed).
            if select.select([handler.connection], [], [], 0)[0]:
                opcode, _ = masked_frame(handler.rfile)
                if opcode == 8:
                    break
                if opcode not in (9, 10):
                    break
        try:
            handler.wfile.write(frame(b"", opcode=8))
            handler.wfile.flush()
        except OSError:
            pass
    except (OSError, ValueError, TimeoutError, BrokenPipeError,
            ConnectionError, json.JSONDecodeError):
        # No signed tokens or user-controlled headers in server logs.
        pass
    finally:
        try:
            handler.connection.settimeout(None)
        except OSError:
            pass
        slots.release()
