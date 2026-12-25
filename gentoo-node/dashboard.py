#!/usr/bin/env python3
"""Private Gentoo dashboard: local metrics and authenticated node-scoped CMS task history."""
from __future__ import annotations
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import hmac
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import ssl
import socket
from urllib.error import HTTPError, URLError
import sqlite3
import threading
import time
from urllib.parse import urlsplit
import client
import dashboard_live
import pdf_admin
import process_inspector
import process_actions
import gpu_maintenance

HOST, PORT = "127.0.0.1", 18080
AUTH = "/etc/sirus-gentoo-node/dashboard.auth"
CONFIG = "/etc/sirus-gentoo-node/config.json"
DB = "/var/lib/sirusnode/dashboard.sqlite3"
ITERATIONS = 300000


def make_hash(password: str) -> str:
    if not 14 <= len(password) <= 256:
        raise ValueError("Dashboard password must be 14..256 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return ":".join(("pbkdf2-sha256", str(ITERATIONS), salt.hex(), digest.hex()))


def verify(password: str, record: str) -> bool:
    try:
        algorithm, rounds, salt, stored = record.strip().split(":")
        if algorithm != "pbkdf2-sha256" or int(rounds) != ITERATIONS:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(),
                                    bytes.fromhex(salt), ITERATIONS)
        return hmac.compare_digest(actual, bytes.fromhex(stored))
    except (ValueError, UnicodeError):
        return False


def metrics_db(path: str):
    conn = sqlite3.connect(path, timeout=5)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("CREATE TABLE IF NOT EXISTS samples "
                 "(at INTEGER PRIMARY KEY,cpu REAL,memory REAL,disk REAL)")
    return conn


def sample_loop(path: str, stop: threading.Event):
    while not stop.is_set():
        try:
            m = client.performance()
            memory = client.memory_bytes()
            total = m.get("disk_total_bytes", 0)
            now = int(time.time())
            with metrics_db(path) as conn:
                conn.execute("INSERT OR REPLACE INTO samples VALUES (?,?,?,?)",
                             (now, m.get("cpu_pct"),
                              round(100*m["memory_used_bytes"]/max(1,memory),2),
                              round(100*m["disk_used_bytes"]/max(1,total),2)))
                conn.execute("DELETE FROM samples WHERE at < ?", (now-86400,))
        except (OSError,ValueError,sqlite3.Error,ZeroDivisionError) as error:
            print("Sampling error:",type(error).__name__,flush=True)
        stop.wait(60)


def chart(path: str) -> str:
    try:
        with metrics_db(path) as conn:
            values = [min(100,max(0,float(v))) for (v,) in conn.execute(
                "SELECT cpu FROM samples WHERE cpu IS NOT NULL ORDER BY at")]
    except (OSError,ValueError,sqlite3.Error):
        values=[]
    if len(values)<2:
        return '<p class="muted">Collecting CPU history; check back after two samples.</p>'
    line=" ".join(f"{i*600/(len(values)-1):.1f},{110-v:.1f}"
                  for i,v in enumerate(values))
    return ('<svg viewBox="0 0 600 120" preserveAspectRatio="none" '
            'role="img" aria-label="CPU use over 24 hours">'
            '<polyline stroke="#6db9ff" stroke-width="2" fill="none" points="'
            +line+'"/></svg>')


def chart_points(path: str) -> list[float]:
    """Bounded 24-hour CPU samples as numbers for the live chart."""
    try:
        with metrics_db(path) as conn:
            return [min(100, max(0, float(v))) for (v,) in conn.execute(
                "SELECT cpu FROM samples WHERE cpu IS NOT NULL ORDER BY at DESC LIMIT 1440")][::-1]
    except (OSError, ValueError, sqlite3.Error):
        return []


def live_loop(server, stop: threading.Event):
    """One metrics and signed-history producer for all connected browsers."""
    metrics, jobs, graph = {}, [], []
    hardware = {"node_id": server.config["node_id"],
                "ram_bytes": client.memory_bytes(),
                "cpu_threads": max(1, os.cpu_count() or 1)}
    sync = "Connecting to Ubuntu's signed work broker."
    next_metrics = next_jobs = next_graph = 0.0
    while not stop.is_set():
        now = time.monotonic()
        changed = False
        if now >= next_metrics:
            try:
                fresh = client.performance()
                if isinstance(fresh, dict):
                    metrics = fresh
                    # Process inventory is private to the Basic-authenticated
                    # dashboard; do not add sensitive PID data to Ubuntu heartbeats.
                    metrics['process_inventory'] = process_inspector.inventory()
                    metrics['gpu_maintenance'] = gpu_maintenance.overview(
                        metrics.get("gpus", []),
                        metrics["process_inventory"],
                        metrics.get("services", []))
                    changed = True
            except (OSError, ValueError, TypeError) as error:
                print("Live metrics failed:", type(error).__name__, flush=True)
            next_metrics = now + 10
        if now >= next_jobs:
            try:
                key = client.load_key(server.config["key_file"])
                response = client.work_request(server.config, key, "history")
                fresh = response.get("jobs", []) if isinstance(response, dict) else []
                if not isinstance(fresh, list):
                    raise ValueError("Invalid history response")
                jobs = [entry for entry in fresh[:40] if isinstance(entry, dict)]
                sync = "Live signed node-scoped jobs from Ubuntu."
            except Exception as error:
                sync = history_error_message(error) + (
                    " Displaying previously received jobs." if jobs else "")
                print("Live history unavailable:", type(error).__name__, flush=True)
            changed = True
            next_jobs = now + 4
        if now >= next_graph:
            graph = chart_points(server.db)
            changed = True
            next_graph = now + 60
        if changed:
            safe_jobs = []
            for entry in jobs[:40]:
                item = {k: entry.get(k) for k in
                        ("request_id", "kind", "state", "attempts", "updated_at", "error")}
                raw = entry.get("result", {})
                try:
                    value = json.dumps(raw, ensure_ascii=True)
                    item["result"] = raw if len(value) <= 8192 else {"notice": "Result exceeds display limit"}
                except (TypeError, ValueError):
                    item["result"] = {}
                safe_jobs.append(item)
            server.live_state.publish({
                "type": "snapshot", "metrics": metrics, "hardware": hardware,
                "jobs": safe_jobs, "graph": graph, "sync": sync
            })
        stop.wait(2)


def bytes_gib(value):
    return "N/A" if not isinstance(value,(int,float)) else f"{value/1073741824:.2f} GiB"


def date_utc(value):
    try:
        return datetime.fromtimestamp(int(value),timezone.utc).strftime("%b %d %H:%M UTC")
    except (ValueError,TypeError,OverflowError):
        return "N/A"


def history_error_message(error: Exception) -> str:
    """Explain broker failures after authentication; never expose URLs or credentials."""
    if isinstance(error, HTTPError):
        if error.code == 401:
            return ("Ubuntu rejected signed task history (HTTP 401). "
                    "Check the node HMAC key/enrollment and CMS work broker.")
        if error.code == 404:
            return ("Ubuntu task-history endpoint is missing (HTTP 404). "
                    "Check that the CMS node-work.php upgrade is deployed.")
        if error.code == 405:
            return ("Ubuntu rejected the task-history POST (HTTP 405). "
                    "Check HTTPS and the CMS work endpoint routing.")
        if error.code == 503:
            return ("Ubuntu work broker is not configured (HTTP 503). "
                    "Check its private nodes/keys directory and database permissions.")
        return f"Ubuntu work broker returned HTTP {error.code}; check server logs."
    if isinstance(error, (ssl.SSLError, ssl.CertificateError)):
        return "Could not verify the Ubuntu HTTPS certificate; check trust and system clock."
    if isinstance(error, (URLError, TimeoutError, socket.timeout, ConnectionError)):
        return "Could not reach the Ubuntu HTTPS work broker; check DNS, TLS and routing."
    if isinstance(error, (ValueError, KeyError, PermissionError)):
        return "Task history could not be validated; check node configuration and HMAC key."
    return "Coordinator history is temporarily unavailable; check Gentoo dashboard logs."


def gpu_telemetry_note(gpu: dict) -> str:
    """Display why an inventoried GPU may have no driver-backed readings."""
    if any(gpu.get(k) is not None for k in
           ("usage_pct", "temp_c", "vram_used_bytes", "vram_total_bytes")):
        return ""
    if gpu.get("vendor") == "0x10de":
        return ("Detected by PCI; NVIDIA telemetry requires a loaded compatible "
                "driver and readable NVML/nvidia-smi.")
    if gpu.get("vendor") == "0x1002":
        return ("Detected by PCI; AMD utilization/temperature require readable "
                "DRM or hwmon driver interfaces.")
    return "Detected by PCI, but performance counters are unavailable."


def page(m: dict, hardware: dict, jobs: list, graph: str, sync: str) -> bytes:
    e=lambda value:escape(str(value),quote=True)
    gpu_rows=""
    for gpu in m.get("gpus",[]):
        if not isinstance(gpu,dict):
            continue
        pct="N/A" if gpu.get("usage_pct") is None else f'{gpu["usage_pct"]}%'
        temperature="N/A" if gpu.get("temp_c") is None else f'{gpu["temp_c"]} °C'
        detail=gpu_telemetry_note(gpu)
        label=e(gpu.get("name","GPU"))+(("<small>"+e(detail)+"</small>") if detail else "")
        gpu_rows+=("<tr><td>"+label+"</td><td>"+e(pct)+
                   "</td><td>"+e(temperature)+"</td><td>"+
                   e(bytes_gib(gpu.get("vram_used_bytes")))+" / "+
                   e(bytes_gib(gpu.get("vram_total_bytes")))+"</td></tr>")
    proc=m.get("process_inventory",{})
    process_rows=""
    for entry in proc.get("processes",[])[:48]:
        if not isinstance(entry,dict): continue
        vram=entry.get("vram_bytes")
        ram=entry.get("rss_bytes")
        cores=entry.get("affinity",[])
        process_rows+=("<tr><td>"+e(entry.get("pid",""))+"</td><td>"+
            e(entry.get("name",""))+"</td><td>"+e(entry.get("importance","unknown"))+
            "</td><td>"+e(bytes_gib(vram))+"</td><td>"+e(", ".join(entry.get("gpu_handles",[])) or "unknown")+"</td><td>"+e(bytes_gib(ram))+
            "</td><td>"+e(len(cores))+"</td><td>Refresh for controls</td></tr>")
    rows=""
    for job in jobs[:40]:
        if not isinstance(job,dict):
            continue
        result=json.dumps(job.get("result",{}),indent=2,ensure_ascii=True)[:8192]
        rows+=("<tr><td><code>"+e(job.get("request_id",""))+"</code></td><td>"+
               e(job.get("kind",""))+"</td><td>"+e(job.get("state",""))+
               "</td><td>"+e(job.get("attempts",0))+"</td><td>"+
               e(date_utc(job.get("updated_at")))+"</td><td><details><summary>Details</summary>"+
               "<pre>"+e(result)+"</pre><small>"+e(job.get("error",""))+
               "</small></details></td></tr>")
    used=m.get("memory_used_bytes",0)
    ram=hardware["ram_bytes"]
    total=m.get("disk_total_bytes",0)
    disk=m.get("disk_used_bytes",0)
    cpu="N/A" if m.get("cpu_pct") is None else f'{m["cpu_pct"]:.1f}%'
    body=f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Gentoo · SirusSofts</title>
<style>
:root{{color-scheme:dark;--bg:#07121f;--panel:#132a40;--stroke:#31536c;
--text:#eaf4ff;--muted:#a5bcd0;--accent:#6db9ff}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);
font:15px/1.6 system-ui,Arial,sans-serif}}main{{max-width:1200px;margin:auto;padding:25px}}
h1{{font-size:clamp(29px,5vw,46px);margin:4px 0}}h2{{font-size:19px;margin:0 0 15px}}
a{{color:var(--accent)}}.muted,small{{color:var(--muted)}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));
gap:15px;margin:22px 0}}.card,section{{background:var(--panel);
border:1px solid var(--stroke);border-radius:15px;padding:21px}}
.card strong{{display:block;font-size:26px}}section{{margin:20px 0}}
.wrap{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;min-width:650px}}
th,td{{border-bottom:1px solid var(--stroke);padding:10px;vertical-align:top;text-align:left}}
th{{color:var(--muted);font-size:12px}}code,pre{{font-size:12px;overflow-wrap:anywhere}}
pre{{max-height:270px;overflow:auto;white-space:pre-wrap}}
svg{{display:block;width:100%;height:150px}}summary{{cursor:pointer}}
</style></head><body><main><small>SIRUSSOFTS · GENTOO COMPUTE NODE</small>
<h1>{e(hardware["node_id"])}</h1>
<p class="muted">Compute workloads run on Gentoo. Ubuntu provides HTTPS,
assigns jobs and stores the authoritative task history.
<a href="https://sirussofts.com/admin/infrastructure">CMS infrastructure</a> ·\n<a href="https://sirussofts.com/admin/updates">Update Center — Ubuntu and Gen Two</a></p>
<div class="cards">
<div class="card"><small>CPU · {hardware["cpu_threads"]} threads</small><strong id="live-cpu">{e(cpu)}</strong></div>
<div class="card"><small>Memory</small><strong id="live-memory">{100*used/max(1,ram):.1f}%</strong></div>
<div class="card"><small>Root disk</small><strong id="live-disk">{100*disk/max(1,total):.1f}%</strong></div>
<div class="card"><small>Uptime</small><strong id="live-uptime">{int(m.get("uptime_seconds",0))//3600}h</strong></div>
</div>
<section><h2>CPU utilization · last 24 hours</h2><div id="live-cpu-chart">{graph}</div></section>
<section><h2>Running Gentoo services</h2>
<p class="muted">Live OpenRC inventory from Gentoo, not a remote-command interface.</p>
<div id="live-services">{e(", ".join(m.get("services",[])[:48]) or "Collecting service inventory")}</div>
<h2>Locally hosted application health</h2>
<div id="live-apps">{e(", ".join(
    str(item.get("name","app")) + ": " +
    ("healthy" if item.get("healthy") else "unavailable")
    for item in m.get("applications",[])[:8] if isinstance(item,dict)
) or "Collecting application status")}</div></section>
<section><h2>Graphics hardware</h2><div class="wrap"><table>
<thead><tr><th>GPU</th><th>Usage</th><th>Temperature</th><th>VRAM</th></tr></thead>
<tbody id="live-gpu-rows">{gpu_rows or '<tr><td colspan="4">No GPUs found</td></tr>'}</tbody>
</table></div></section>
<section><h2>GPU memory accounting and release planning</h2>
<p class="muted">This is a read-only analysis. NVIDIA allocations are
only partially observable; AMD per-process VRAM is not measured here.
Reset controls stay disabled until independent maintenance safeguards exist.</p>
<div id="live-gpu-maintenance"><p>Collecting reset-readiness and
unattributed-memory information.</p></div></section>
<section><h2>Process and VRAM ownership (top 48)</h2>
<p class="muted">Read-only process sampling. VRAM attribution covers reported
NVIDIA compute clients only; AMD and NVIDIA graphics allocations may be unknown.
A zero or missing process reading does not mean the GPU is empty. GPU handles indicate open device files, not measured VRAM usage. Importance is
a caution label, not permission to terminate an application.</p>
<p class="muted" id="live-process-coverage">Process details refresh every 10 seconds.
Driver reset is unavailable without a separately approved privileged controller.</p>
<div class="wrap"><table><thead><tr><th>PID</th><th>Name</th><th>Importance</th>
<th>Attributed VRAM</th><th>GPU handles</th><th>RAM resident</th><th>Allowed logical CPUs</th><th>Controls</th></tr></thead>
<tbody id="live-process-rows">{process_rows or '<tr><td colspan="8">Collecting process inventory</td></tr>'}</tbody>
</table></div><p class="muted">Process controls are restricted to the
dashboard service account. Termination requests SIGTERM only. CPU core
limits set scheduler affinity, not utilization. Driver reset/VRAM flush
is unavailable here because it requires privileged maintenance and may
interrupt active inference or the display server.</p>
<p id="live-process-action-status" role="status" aria-live="polite"></p>
</section>
<section><h2>Previous tasks</h2><p class="muted" id="live-history-status">{e(sync)}</p>
<div class="wrap"><table><thead><tr><th>ID</th><th>Kind</th><th>Status</th>
<th>Attempts</th><th>Updated</th><th>Result</th></tr></thead>
<tbody id="live-job-rows">{rows or '<tr><td colspan="6">No previous jobs</td></tr>'}</tbody></table></div>
</section><small>Read-only · WebSocket updates without page reloads</small>
<small id="live-status" role="status" aria-live="polite">Live: connecting</small>
<small id="live-socket-diagnostic" role="status">WSS diagnostic: waiting for browser</small>
<small id="live-updated"></small></main>
<script defer src="./dashboard_live.js"></script></body></html>"""
    return body.encode("utf8")


class Handler(BaseHTTPRequestHandler):
    # BaseHTTPRequestHandler defaults to HTTP/1.0 even when a browser sends
    # HTTP/1.1. RFC 6455 WebSocket upgrade responses must use HTTP/1.1;
    # HTTP/1.0 101 is rejected by browsers before the first socket frame.
    # Regular HTTP responses already set Content-Length in send().
    protocol_version="HTTP/1.1"
    server_version="SirusGentoo/0.1"
    def log_message(self, fmt, *args):
        print("Gentoo dashboard:",fmt % args,flush=True)

    def log_request(self, code="-", size="-"):
        # BaseHTTPRequestHandler logs the raw request line, including query
        # text, and logs malformed input when parsing fails. Keep metadata only.
        self.log_message("HTTP response status=%s", code)

    def log_error(self, fmt, *args):
        self.log_message("HTTP protocol error")

    def reject_unread_body(self,status,data,ctype,authenticate=False):
        # A rejected request can still have bytes queued on this connection.
        # Do not drain an untrusted body or parse it as another request.
        return self.send(status,data,ctype,authenticate,close=True)

    def send(self,status:int,data:bytes,ctype:str,authenticate=False,*,close=False):
        self.send_response(status)
        if close:
            self.send_header("Connection","close")
            self.close_connection=True
        self.send_header("Content-Type",ctype)
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        # The loopback-only test uses ws://, but public pages must not gain
        # permission to open plaintext WebSockets or local device sockets.
        local_ws = (" ws://127.0.0.1:18080" if
                    self.headers.get("Host", "").lower() == "127.0.0.1:18080"
                    else "")
        self.send_header("Content-Security-Policy",
                         "default-src 'none';style-src 'unsafe-inline';"
                         "script-src 'self';connect-src 'self' "
                         "wss://sirussofts.com wss://gentoo.sirussofts.com"
                         + local_ws + ";"
                         "frame-ancestors 'none';form-action 'none'")
        if authenticate:
            self.send_header("WWW-Authenticate",'Basic realm="SirusSofts Gentoo"')
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path=="/process/control":
            return self._process_control()
        # The website PHP administrator proxies through Ubuntu's loopback SSH
        # tunnel. A node-scoped, HMAC-signed request is mandatory here; Basic
        # dashboard passwords and public browser requests are not sufficient.
        if urlsplit(self.path).path != "/internal/pdf-admin":
            return self.reject_unread_body(404,b"Not found","text/plain; charset=utf-8")
        length = self.headers.get("Content-Length", "")
        if (self.headers.get("Transfer-Encoding") or not length.isdecimal() or
                not 0 < int(length) <= pdf_admin.MAX_BODY):
            return self.reject_unread_body(413,b"Invalid request size","text/plain; charset=utf-8")
        raw = self.rfile.read(int(length))
        try:
            request = json.loads(raw.decode("utf-8"), object_pairs_hook=pdf_admin.unique_object)
            if not isinstance(request, dict) or request.get("op") not in ("manual_meta", "manual_page"):
                return self.send(403,b'{"ok":false,"error":"Private administration required"}',
                                 "application/json; charset=utf-8")
            payload = pdf_admin.process(
                raw,self.headers.get("X-Sirus-Pdf-Signature",""),
                self.server.pdf_key,self.server.config["node_id"])
            result = json.dumps(payload,separators=(",",":"),ensure_ascii=True).encode()
            # Rendered, approved PDF pages travel only as bounded JPEG data
            # inside this signed loopback response. No PDF bytes are served.
            cap = 3_400_000 if payload.get("operation") == "manual_page" else 120000
            if len(result)>cap:
                raise pdf_admin.PDFAdminError("PDF response too large")
            return self.send(200,result,"application/json; charset=utf-8")
        except pdf_admin.PDFAdminError as error:
            print("Gentoo PDF control rejected:",str(error)[:130],flush=True)
            return self.send(403,b'{"ok":false,"error":"PDF control request rejected"}',
                             "application/json; charset=utf-8")
        except (OSError,sqlite3.Error,ValueError) as error:
            print("Gentoo PDF control unavailable:",type(error).__name__,flush=True)
            return self.send(503,b'{"ok":false,"error":"Gentoo PDF database unavailable"}',
                             "application/json; charset=utf-8")

    def _process_control(self):
        # Public requests cannot administer processes. Only existing Basic
        # authentication plus a one-use, short-lived scoped token and
        # same-origin browser request may reach the unprivileged controller.
        host=self.headers.get("Host","").lower()
        origin=self.headers.get("Origin","")
        if host not in dashboard_live.ALLOWED_ORIGINS or origin!=dashboard_live.ALLOWED_ORIGINS[host]:
            return self.reject_unread_body(403,b'{"ok":false,"error":"Origin rejected"}',
                             "application/json; charset=utf-8")
        if self.headers.get("Sec-Fetch-Site","") not in ("","same-origin"):
            return self.reject_unread_body(403,b'{"ok":false,"error":"Cross-site request"}',
                             "application/json; charset=utf-8")
        auth=self.headers.get("Authorization","")
        try:
            if not auth.startswith("Basic ") or len(auth)>512:
                raise ValueError("Missing credentials")
            username,password=base64.b64decode(auth[6:],validate=True).decode().split(":",1)
            if not(hmac.compare_digest(username,"admin") and
                   verify(password,self.server.password_record)):
                raise ValueError("Invalid credentials")
        except (ValueError,UnicodeError):
            return self.reject_unread_body(401,b'{"ok":false,"error":"Admin authentication required"}',
                             "application/json; charset=utf-8",True)
        length=self.headers.get("Content-Length","")
        if (self.headers.get("Transfer-Encoding") or
                self.headers.get("Content-Type","").split(";")[0].strip().lower()!="application/json"
                or not length.isdecimal() or not 0<int(length)<=2048):
            return self.reject_unread_body(413,b'{"ok":false,"error":"Invalid request size or type"}',
                             "application/json; charset=utf-8")
        token=self.headers.get("X-Sirus-Control-Token","")
        if not dashboard_live.verify_token("process-control:"+self.server.secret,token):
            return self.reject_unread_body(403,b'{"ok":false,"error":"Control token rejected"}',
                             "application/json; charset=utf-8")
        # Fail closed if the normal process-control guard was not initialized.
        if not hasattr(self.server,"control_lock") or not hasattr(self.server,"used_control_tokens"):
            return self.reject_unread_body(503,b'{"ok":false,"error":"Controls unavailable"}',
                             "application/json; charset=utf-8")
        marker=hashlib.sha256(token.encode()).hexdigest()
        now=time.monotonic()
        with self.server.control_lock:
            used=self.server.used_control_tokens
            for key,expires in list(used.items()):
                if expires<now: del used[key]
            if marker in used or len(used)>=256:
                return self.reject_unread_body(403,b'{"ok":false,"error":"Replay or rate limit"}',
                                 "application/json; charset=utf-8")
            used[marker]=now+100
        try:
            payload=json.loads(self.rfile.read(int(length)))
            result=process_actions.execute(payload)
            data=json.dumps(result,separators=(",",":")).encode()
            return self.send(200,data,"application/json; charset=utf-8")
        except (process_actions.ControlError,ValueError,TypeError,OSError) as error:
            # No untrusted commands or process arguments are sent to logs.
            data=json.dumps({"ok":False,"error":str(error)[:140]}).encode()
            return self.send(403,data,"application/json; charset=utf-8")

    def do_GET(self):
        uri=urlsplit(self.path).path
        if uri=="/healthz":
            return self.send(200,b"OK\n","text/plain; charset=utf-8")
        if uri=="/live":
            return dashboard_live.stream(self)
        if uri not in ("/","/dashboard","/live-token","/dashboard_live.js"):
            return self.send(404,b"Not found","text/plain; charset=utf-8")
        auth=self.headers.get("Authorization","")
        try:
            if not auth.startswith("Basic ") or len(auth)>512:
                raise ValueError("No auth")
            username,password=base64.b64decode(auth[6:],validate=True).decode().split(":",1)
            if not (hmac.compare_digest(username,"admin") and
                    verify(password,self.server.password_record)):
                raise ValueError("Invalid")
        except (ValueError,UnicodeError):
            return self.send(401,b"Authentication required","text/plain; charset=utf-8",True)
        if uri=="/live-token":
            if self.headers.get("Host","").lower() not in dashboard_live.ALLOWED_HOSTS:
                return self.send(403,b"Invalid dashboard host","text/plain; charset=utf-8")
            # The existing authenticated HTTPS location carries a safe
            # read-only fallback for browsers whose WebSocket Upgrade fails.
            # No Ubuntu/Hestia proxy changes or additional public routes.
            query=urlsplit(self.path).query
            if query=="snapshot=1":
                snapshot=self.server.live_state.wait(-1,0)[1]
                data=json.dumps(snapshot,separators=(",",":"),ensure_ascii=True).encode()
                return self.send(200,data,"application/json; charset=utf-8")
            if query:
                return self.send(400,b"Unknown live-token query",
                                 "text/plain; charset=utf-8")
            data=json.dumps({"token":dashboard_live.new_token(self.server.secret),
                             "control_token":dashboard_live.new_token("process-control:"+self.server.secret)},
                            separators=(",",":")).encode()
            return self.send(200,data,"application/json; charset=utf-8")
        if uri=="/dashboard_live.js":
            path=Path(__file__).with_name("dashboard_live.js")
            if path.is_symlink() or not path.is_file() or path.stat().st_size>65536:
                return self.send(503,b"Dashboard client asset unavailable",
                                 "text/plain; charset=utf-8")
            return self.send(200,path.read_bytes(),"text/javascript; charset=utf-8")
        snapshot=self.server.live_state.wait(-1,0)[1]
        m=snapshot.get("metrics",{})
        hardware=snapshot.get("hardware") or {
            "node_id":self.server.config["node_id"],
            "ram_bytes":client.memory_bytes(),
            "cpu_threads":max(1,os.cpu_count() or 1)}
        self.send(200,page(m,hardware,snapshot.get("jobs",[]),
                           chart(self.server.db),snapshot.get("sync","Collecting live data.")),
                  "text/html; charset=utf-8")


def configure_auth(server,password_record,auth_path=None):
    """Keep the persistent Basic verifier separate from per-process tokens.

    Every service restart retires the live/control token generation, without
    changing the administrator credential or weakening per-request Basic auth.
    dashboard_live.stream consumes server.secret, not the password record.
    """
    server.password_record=password_record
    server.secret=dashboard_live.new_session_secret(password_record,auth_path)


def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument("--check",action="store_true")
    parser.add_argument("--config",default="/etc/sirus-gentoo-node/config.json")
    parser.add_argument("--auth",default=AUTH)
    parser.add_argument("--db",default=DB)
    args=parser.parse_args(argv)
    if args.check:
        assert verify("correct-password-1234",make_hash("correct-password-1234"))
        assert not verify("wrong-password-1234",make_hash("correct-password-1234"))
        print("PASS private dashboard password and syntax checks")
        return 0
    config=client.validate_config(json.loads(Path(args.config).read_text()))
    auth_path=Path(args.auth)
    if not auth_path.is_file() or auth_path.lstat().st_mode & 0o077:
        raise PermissionError("Private dashboard credential file required")
    secret=auth_path.read_text().strip()
    db_path=Path(args.db)
    if db_path.is_symlink() or not db_path.parent.is_dir():
        raise ValueError("Unsafe monitoring database directory")
    stop=threading.Event()
    threading.Thread(target=sample_loop,args=(str(db_path),stop),daemon=True).start()
    server=ThreadingHTTPServer((HOST,PORT),Handler)
    server.config,server.db=config,str(db_path)
    configure_auth(server,secret,auth_path)
    server.pdf_key=client.load_key(config["key_file"])
    server.live_state=dashboard_live.LiveState()
    server.live_slots=threading.BoundedSemaphore(dashboard_live.MAX_CONNECTIONS)
    server.control_lock=threading.Lock()
    server.used_control_tokens={}
    threading.Thread(target=live_loop,args=(server,stop),daemon=True).start()
    print("Gentoo dashboard WebSocket listening on loopback-only port",PORT,flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
    return 0

if __name__=="__main__":
    raise SystemExit(main())
