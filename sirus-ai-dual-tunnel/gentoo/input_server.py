#!/usr/bin/env python3
"""SirusSofts AI: persistent inbound task queue and GPU-preferred local router.

Only listens on Gentoo loopback. Ubuntu's AI input SSH tunnel is the caller.
Uses SQLite WAL for durable tasks and outbound events. No external modules.
"""
import argparse
import ctypes
from contextlib import contextmanager
from dataclasses import dataclass, asdict
import hashlib
import http.client
import http.server
import json
import math
import os
import platform
from pathlib import Path
import re
from urllib.parse import urlsplit
import sqlite3
import ssl
import stat
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid

def role_thread(role, func, *args):
    """Name Linux worker threads for the opt-in Gentoo CPU affinity policy.

    This does not change affinity by itself. The separate reviewed OpenRC CPU
    policy may pin 'sirus-learn' threads away from GUI/web/tunnel cores.
    """
    if role not in ('learn', 'web'):
        raise ValueError('Invalid CPU role')
    if sys.platform.startswith('linux'):
        try:
            # PR_SET_NAME=15; 15-byte Linux task name plus NUL terminator.
            label = b'sirus-learn' if role == 'learn' else b'sirus-web'
            ctypes.CDLL(None).prctl(15, ctypes.c_char_p(label), 0, 0, 0)
        except (OSError, AttributeError):
            pass
    return func(*args)


CPU = 'http://127.0.0.1:18482'
NVIDIA = 'http://127.0.0.1:18486'
AMD = 'http://127.0.0.1:18487'
LOCAL_WORKERS = {'nvidia': NVIDIA, 'amd': AMD, 'cpu': CPU}
MAC_RESEARCH = 'http://127.0.0.1:18588'
WINDOWS_CHAT = 'https://127.0.0.1:18589'
WINDOWS_PATHS = frozenset(('/health', '/v1/models', '/props', '/apply-template', '/tokenize', '/v1/chat/completions'))
WINDOWS_CHAT_CLIENT = None
MAC_ENABLE = Path('/etc/sirus-ai-dual/mac-research.enabled')
AMD2_RESEARCH = 'http://127.0.0.1:18488'
AMD2_ENABLE = Path('/etc/sirus-ai-dual/amd2-research.enabled')

def amd2_research_enabled():
    try:
        metadata = AMD2_ENABLE.lstat()
        return (stat.S_ISREG(metadata.st_mode) and metadata.st_uid == 0
                and not metadata.st_mode & 0o022)
    except OSError:
        return False

RESEARCH_WORKERS = dict(LOCAL_WORKERS, mac=MAC_RESEARCH)
# Opt-in independent second AMD endpoint; no extra slot on existing Gentoo.
if amd2_research_enabled():
    RESEARCH_WORKERS['amd2'] = AMD2_RESEARCH

def mac_research_enabled():
    # Explicit local operator opt-in, not a public API setting or URL.
    try:
        metadata=MAC_ENABLE.lstat()
        return (stat.S_ISREG(metadata.st_mode) and metadata.st_uid==0
                and not metadata.st_mode & 0o022)
    except OSError:
        return False

# One inference slot per independent endpoint. RLock allows the research
# dispatcher to reserve a slot before leasing a job and call chat on it.
WORKER_LOCKS = {url: threading.RLock() for url in RESEARCH_WORKERS.values()}
OUT = 'http://127.0.0.1:18084/internal/push'
MAX_BYTES = 128 * 1024
MAX_TEXT = 16000  # Existing input message validation; not an output limit.
OUTPUT_CHUNK_BYTES = 8192  # UTF-8 bytes; below the website's 16,000-byte event limit.
MAX_OUTPUT_ACK_BYTES = 256
MAX_CONTEXT_MESSAGES = 20
STALE_JOB_LIMIT = 30
VALID_ID = re.compile(r'^[a-f0-9]{32}$')
MODEL_ID = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_.:+/-]{0,127}$')
DEFAULT_MODEL = 'sirussofts-coder'

def detected_os():
    """Report the runtime's actual operating-system name, not a deployment label."""
    try:
        system = platform.system()
        if system == 'Linux':
            try:
                name = platform.freedesktop_os_release().get('NAME', '')
            except (AttributeError, OSError, ValueError):
                name = ''
        else:
            name = system
        name = name.strip() or system
        if re.fullmatch(r'[A-Za-z0-9 ._()+-]{1,48}',name):
            return name
    except (OSError, ValueError, TypeError):
        pass
    return None


def observed_worker_os(workers, coordinator_os):
    # These are physically local model listeners on the same operating system.
    # The names of enrolled remote endpoints are not OS attestations.
    return {n:coordinator_os if n in LOCAL_WORKERS else None for n in workers}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None

LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)

sys.path.insert(0,str(Path(__file__).resolve().parent))
from knowledge import KnowledgeManager,PROFILES
from deterministic_math import explicit_answer
from continuous_research import ContinuousResearch, chat_waits_for_worker, init_schema as init_continuous_schema
from research_evidence import EvidenceLedger, init_schema as init_evidence_schema
from research_admin_auth import verify as verify_research_admin, init_schema as init_admin_auth_schema, ADMIN_ROUTES
from relationship_scheduler import (index_if_idle as index_relationships_if_idle,
                                    recheck_if_idle as recheck_procedures_if_idle,
                                    discover_if_idle as discover_procedures_if_idle)
from manual_rag import INDEX as MANUAL_FTS_INDEX, scoped_followup_query
from research_loop import (validated_spec, read_source, pass_messages,
                           list_local_manuals, pdf_segments)
from manual_rag import (augment as augment_manuals, sync as sync_manuals,
                        repair_false_no_access, guard_manual_answer, include_source_manifest,
                        RetrievalUnavailable, resolve_index_selection)


@contextmanager
def db_connect(path):
    con = sqlite3.connect(path, timeout=15, isolation_level=None)
    try:
        con.execute('PRAGMA busy_timeout=15000')
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('PRAGMA synchronous=FULL')
        with con:
            yield con
    finally:
        con.close()


def log_chat_worker_failure(db_path, error):
    """Keep bounded private diagnostics when daemon stderr points to /dev/null."""
    path = Path(db_path).parent / 'router-worker-errors.log'
    record = (time.strftime('%Y-%m-%dT%H:%M:%SZ ', time.gmtime()) +
              ''.join(traceback.format_exception(type(error), error, error.__traceback__)))
    try:
        if path.is_symlink():
            return
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            # Strictly bound diagnostic growth without affecting durable job data.
            if os.fstat(fd).st_size >= 1024 * 1024:
                os.ftruncate(fd, 0)
            os.write(fd, record.encode('utf-8', 'replace')[:32768])
        finally:
            os.close(fd)
    except OSError:
        pass  # Logging must never kill a queue consumer.


def init_db(path):
    with db_connect(path) as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS jobs (
          id TEXT PRIMARY KEY, messages TEXT NOT NULL, target TEXT NOT NULL,
          state TEXT NOT NULL, created REAL NOT NULL, worker TEXT DEFAULT '',
           profile TEXT NOT NULL DEFAULT 'auto', model_id TEXT NOT NULL DEFAULT 'sirussofts-coder',
          skip_knowledge INTEGER NOT NULL DEFAULT 0, max_tokens INTEGER,
          use_manuals INTEGER NOT NULL DEFAULT 0, manual_query TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS outbox (
          job_id TEXT NOT NULL, seq INTEGER NOT NULL, type TEXT NOT NULL,
          content TEXT NOT NULL, worker TEXT NOT NULL DEFAULT '',
          acked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(job_id,seq)
        );
        CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(acked,job_id,seq);
        -- Equality on acked leaves SQLite's rowid tie-breaker in insert order.
        CREATE INDEX IF NOT EXISTS outbox_fifo_pending ON outbox(acked) WHERE acked=0;
        CREATE TABLE IF NOT EXISTS research_jobs (
          id TEXT PRIMARY KEY, spec TEXT NOT NULL, target TEXT NOT NULL,
          model_id TEXT NOT NULL, state TEXT NOT NULL
            CHECK(state IN ('queued','running','completed','error','canceled')),
          source_url TEXT NOT NULL DEFAULT '',
          source_sha256 TEXT NOT NULL DEFAULT '',
          source_text TEXT NOT NULL DEFAULT '',
          last_notes TEXT NOT NULL DEFAULT '',
          error TEXT NOT NULL DEFAULT '',
          pass_completed INTEGER NOT NULL DEFAULT 0,
          section_completed INTEGER NOT NULL DEFAULT 0,
          sections_per_pass INTEGER NOT NULL DEFAULT 0,
          source_updated_at INTEGER NOT NULL DEFAULT 0,
          source_pages TEXT NOT NULL DEFAULT '',
          cancel_requested INTEGER NOT NULL DEFAULT 0,
          worker TEXT NOT NULL DEFAULT '',
          created REAL NOT NULL, updated REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS research_jobs_queue
          ON research_jobs(state,created);
        CREATE TABLE IF NOT EXISTS research_passes (
          job_id TEXT NOT NULL REFERENCES research_jobs(id),
          pass_number INTEGER NOT NULL, notes TEXT NOT NULL,
          sha256 TEXT NOT NULL, created REAL NOT NULL,
          PRIMARY KEY(job_id,pass_number)
        );
        CREATE TABLE IF NOT EXISTS research_sections (
          job_id TEXT NOT NULL REFERENCES research_jobs(id),
          pass_number INTEGER NOT NULL,
          section_number INTEGER NOT NULL,
          pages TEXT NOT NULL DEFAULT '',
          notes TEXT NOT NULL,
          sha256 TEXT NOT NULL, created REAL NOT NULL,
          PRIMARY KEY(job_id,pass_number,section_number)
        );
        ''')
        if 'profile' not in {col[1] for col in con.execute('PRAGMA table_info(jobs)')}:
            con.execute("ALTER TABLE jobs ADD COLUMN profile TEXT NOT NULL DEFAULT 'auto'")
        if 'model_id' not in {col[1] for col in con.execute('PRAGMA table_info(jobs)')}:
            con.execute("ALTER TABLE jobs ADD COLUMN model_id TEXT NOT NULL DEFAULT 'sirussofts-coder'")
        cols={col[1] for col in con.execute('PRAGMA table_info(jobs)')}
        if 'skip_knowledge' not in cols:
            con.execute('ALTER TABLE jobs ADD COLUMN skip_knowledge INTEGER NOT NULL DEFAULT 0')
        if 'max_tokens' not in cols:
            con.execute('ALTER TABLE jobs ADD COLUMN max_tokens INTEGER')
        if 'use_manuals' not in cols:
            con.execute("ALTER TABLE jobs ADD COLUMN use_manuals INTEGER NOT NULL DEFAULT 0")
        if 'manual_query' not in cols:
            con.execute("ALTER TABLE jobs ADD COLUMN manual_query TEXT NOT NULL DEFAULT ''")
        # If Gentoo reboots mid-inference, retry the task from the beginning.
        con.execute("UPDATE jobs SET state='queued' WHERE state='running'")
        # Resume interrupted multi-pass analysis from the last committed pass.
        con.execute("UPDATE research_jobs SET state='queued' WHERE state='running'")
    init_continuous_schema(path)
    init_evidence_schema(path)
    init_admin_auth_schema(path)


def assert_local_worker_url(url):
    if url == WINDOWS_CHAT and WINDOWS_CHAT_CLIENT is not None:
        return
    parts = urlsplit(url)
    if (parts.scheme != 'http' or parts.hostname != '127.0.0.1'
            or parts.username or parts.password or parts.path or parts.query or not parts.port):
        raise ValueError('Only explicit IPv4 localhost inference workers are allowed')


def read_windows_chat_key(path):
    # No symlinks, device reads, or world-accessible keys. Read from the
    # descriptor we validated; a changed pathname cannot substitute content.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as key_file:
        meta = os.fstat(key_file.fileno())
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid not in (0, os.geteuid())
                or meta.st_mode & 0o037):
            raise ValueError('Unsafe Windows inference key permissions')
        key = key_file.read(67)
        if not re.fullmatch(rb'[a-fA-F0-9]{64}(?:\r?\n)?', key):
            raise ValueError('Invalid Windows inference key')
        return key.decode('ascii').rstrip('\r\n')


class WindowsChatClient:
    def __init__(self, cert, key_file, ready_file):
        # Trust only the enrolled worker certificate, not system CAs. Verify
        # the loopback IP SAN; a process taking the port cannot receive a key.
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_verify_locations(cafile=cert)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                  NoRedirect, urllib.request.HTTPSHandler(context=tls))
        self.key = read_windows_chat_key(key_file)
        self.ready_file = Path(ready_file)

    def available(self):
        # A local operator-controlled lease is not SSINC telemetry. No lease,
        # elapsed lease, or questionable ownership means Windows gets no job.
        try:
            meta = self.ready_file.lstat()
            age = time.time() - meta.st_mtime
            return (stat.S_ISREG(meta.st_mode) and meta.st_uid == 0
                    and not meta.st_mode & 0o022 and 0 <= age <= 30)
        except OSError:
            return False

    def open(self, url, data, timeout):
        if url not in {WINDOWS_CHAT + path for path in WINDOWS_PATHS}:
            raise ValueError('Unavailable Windows inference endpoint')
        if not self.available():
            raise RuntimeError('Windows inference is not currently available')
        headers = {'Authorization': 'Bearer ' + self.key}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method='POST' if data is not None else 'GET')
        return self.opener.open(req, timeout=timeout)


def local_open(url, *, data=None, timeout=3):
    parts = urlsplit(url)
    if parts.scheme == 'https' and parts.netloc == '127.0.0.1:18589':
        if WINDOWS_CHAT_CLIENT is None:
            raise ValueError('Windows inference is not enrolled')
        return WINDOWS_CHAT_CLIENT.open(url, data, timeout)
    if parts.scheme != 'http' or parts.hostname != '127.0.0.1':
        raise ValueError('External inference endpoints are forbidden')
    req = urllib.request.Request(url, data=data,
        headers={'Content-Type':'application/json'} if data is not None else {},
        method='POST' if data is not None else 'GET')
    return LOCAL_OPENER.open(req, timeout=timeout)


def worker_slot(url):
    """A re-entrant slot for all work-bearing operations on one local worker."""
    assert_local_worker_url(url)
    return WORKER_LOCKS.setdefault(url, threading.RLock())


def local_model_ids(url, timeout=1.5):
    assert_local_worker_url(url)
    try:
        with local_open(url + '/v1/models', timeout=timeout) as response:
            raw=response.read(65537)
        if len(raw)>65536: return []
        parsed=json.loads(raw)
        rows=parsed.get('data') if isinstance(parsed,dict) else None
        if not isinstance(rows,list): return []
        ids=[item.get('id') for item in rows[:16] if isinstance(item,dict)]
        return sorted({mid for mid in ids if isinstance(mid,str) and MODEL_ID.fullmatch(mid)})
    except (OSError, ValueError, RuntimeError, TimeoutError, urllib.error.URLError):
        return []


def worker_healthy(url, timeout=0.7):
    try:
        with local_open(url + '/health', timeout=timeout) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError, TimeoutError, RuntimeError):
        return False


def choose_worker(job_id, target, gpu_percent=90, probe=worker_healthy, model_id=None,
                  preferred_gpu=None, *, gpu_only=False, interactive_amd2=False, exclude=(), serialize_probes=False):
    workers = {'nvidia': NVIDIA, 'amd': AMD, 'cpu': CPU}
    # The existing root-owned AMD2 switch is still required. No request can
    # enable an endpoint, set its URL, or bypass its normal inference lock.
    if (interactive_amd2 and 'amd2' in RESEARCH_WORKERS
            and AMD2_RESEARCH in WORKER_LOCKS and amd2_research_enabled()):
        workers['amd2'] = AMD2_RESEARCH
    if gpu_only:
        workers.pop('cpu')
    if target not in ('auto', *LOCAL_WORKERS):
        raise ValueError('Unrecognized compute worker')
    for endpoint in workers.values():
        assert_local_worker_url(endpoint)
    if model_id is not None and (not isinstance(model_id, str) or not MODEL_ID.fullmatch(model_id)):
        raise ValueError('Invalid local model ID')

    def usable(name):
        endpoint = workers.get(name)
        if endpoint is None or name in exclude:
            return False
        def matches():
            return probe(endpoint) and (model_id is None or model_id in local_model_ids(endpoint))
        if serialize_probes:
            with worker_slot(endpoint):
                return matches()
        return matches()

    if target != 'auto':
        if not usable(target):
            raise RuntimeError(target.upper() + ' worker is unavailable or ineligible')
        return target, workers[target]
    if preferred_gpu is not None:
        if preferred_gpu == 'nvidia':
            # Keep the existing one-off/autonomous research role policy.
            order = ('nvidia',)
        elif preferred_gpu == 'amd':
            order = ('amd', 'amd2', 'nvidia', 'cpu')
        else:
            raise ValueError('Invalid preferred local GPU')
        for name in order:
            if usable(name):
                return name, workers[name]
        raise RuntimeError(preferred_gpu.upper() + ' role worker is unavailable')
    gpu = [w for w in ('nvidia', 'amd', 'amd2') if usable(w)]
    has_cpu = usable('cpu')
    dice = int.from_bytes(hashlib.sha256(job_id.encode('ascii')).digest()[:4], 'big') % 100
    if gpu and (dice < gpu_percent or not has_cpu):
        weighted = (['nvidia'] if 'nvidia' in gpu and len(gpu) > 1 else []) + gpu
        chosen = weighted[int(hashlib.sha256((job_id + 'gpu').encode()).hexdigest(), 16)
                          % len(weighted)]
        return chosen, workers[chosen]
    if has_cpu:
        return 'cpu', workers['cpu']
    raise RuntimeError('All eligible inference workers are offline')


def choose_mac_chat_worker(target, model_id):
    # This is a private listener established by the separately enrolled Mac.
    # Do not probe or fall back to any local GPU in Mac-only mode.
    if target != 'auto':
        raise ValueError('Mac-only chat requires the auto worker target')
    with worker_slot(MAC_RESEARCH):
        if not worker_healthy(MAC_RESEARCH) or model_id not in local_model_ids(MAC_RESEARCH):
            raise RuntimeError('Private Mac chat worker is unavailable or has the wrong model')
    return 'mac', MAC_RESEARCH


def choose_windows_chat_worker(target, model_id, use_manuals, has_extra_knowledge,
                               *, windows_approved_manuals=False, wait=True):
    # Only an enrolled, currently available worker; separately configured
    # private knowledge stays local. Never wait behind a background lease
    # in hybrid mode when another local worker can handle chat.
    if (target != 'auto' or (use_manuals and windows_approved_manuals is not True)
            or has_extra_knowledge or WINDOWS_CHAT_CLIENT is None
            or not WINDOWS_CHAT_CLIENT.available()):
        return None
    lock = worker_slot(WINDOWS_CHAT)
    if not lock.acquire(blocking=wait):
        return None
    try:
        if worker_healthy(WINDOWS_CHAT) and model_id in local_model_ids(WINDOWS_CHAT):
            return 'windows', WINDOWS_CHAT
    finally:
        lock.release()
    return None


def choose_private_chat_worker(target, model_id, use_manuals, has_extra_knowledge,
                               *, windows_approved_manuals=False):
    selected = choose_windows_chat_worker(
        target, model_id, use_manuals, has_extra_knowledge,
        windows_approved_manuals=windows_approved_manuals)
    return selected or choose_mac_chat_worker(target, model_id)


def add_event(con, job_id, seq, kind, content='', worker=''):
    con.execute('INSERT OR IGNORE INTO outbox(job_id,seq,type,content,worker) VALUES(?,?,?,?,?)',
                (job_id, seq, kind, content, worker))


def add_completed_events(con, job_id, answer, worker):
    """Durable, ordered output fragments for arbitrarily long model answers.

    Preserve the v1 one-event completion for short responses, while long
    responses use sequential chunk events and a final completed sentinel.
    The output gateway must support chunks before this agent is deployed.
    """
    try:
        encoded = answer.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise ValueError('Model answer is not valid UTF-8.') from exc
    if len(encoded) <= OUTPUT_CHUNK_BYTES:
        add_event(con, job_id, 3, 'completed', answer, worker)
        return
    seq, offset = 3, 0
    while offset < len(encoded):
        end = min(offset + OUTPUT_CHUNK_BYTES, len(encoded))
        # Do not split a UTF-8 code point. Retain the original exact bytes;
        # do not drop text, insert replacements or change normalization.
        while end < len(encoded) and (encoded[end] & 0xc0) == 0x80:
            end -= 1
        add_event(con, job_id, seq, 'chunk', encoded[offset:end].decode('utf-8'), worker)
        seq += 1
        offset = end
    add_event(con, job_id, seq, 'completed', '', worker)


def model_token_metrics(response):
    """Capture only real usage supplied by the local llama.cpp response."""
    usage=response.get("usage") if isinstance(response.get("usage"),dict) else {}
    timings=response.get("timings") if isinstance(response.get("timings"),dict) else {}
    def count(usage_key,timing_key):
        value=usage.get(usage_key)
        if value is None:
            value=timings.get(timing_key)
        return value if type(value) is int and 0<=value<=10_000_000 else None
    rate=timings.get("predicted_per_second")
    if type(rate) not in (int,float) or not math.isfinite(rate) or not 0<rate<=1_000_000:
        rate=None
    return {"prompt_tokens":count("prompt_tokens","prompt_n"),
            "completion_tokens":count("completion_tokens","predicted_n"),
            "generation_tps":rate}


@dataclass(frozen=True)
class SamplingProfile:
    """Operator-only interactive sampling; omit unset server defaults.

    Bounds match the separately reviewed local evaluator. Unlike a repeatable
    benchmark, a normal interactive request does not set a seed by default.
    Explicit reasoning effort is permitted only when the selected local model
    advertises the exact level.
    """
    temperature: float = 0.55
    top_k: int | None = None
    top_p: float | None = None
    min_p: float | None = None
    seed: int | None = None
    reasoning_effort: str | None = None

    def __post_init__(self):
        for name, value, low, high in (
                ('temperature', self.temperature, 0, 2),
                ('top_p', self.top_p, 0.01, 1),
                ('min_p', self.min_p, 0, 1)):
            if value is None and name != 'temperature':
                continue
            if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
                raise ValueError('Invalid sampling ' + name)
        if self.top_k is not None and (type(self.top_k) is not int or not 0 <= self.top_k <= 200):
            raise ValueError('Invalid sampling top_k')
        if self.seed is not None and (type(self.seed) is not int or not 0 <= self.seed <= 2**31 - 1):
            raise ValueError('Invalid sampling seed')
        if self.reasoning_effort is not None and (
                not isinstance(self.reasoning_effort, str)
                or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', self.reasoning_effort)):
            raise ValueError('Invalid reasoning effort')

    def parameters(self):
        return {key: value for key, value in asdict(self).items() if value is not None}


DEFAULT_SAMPLING = SamplingProfile()
MAX_PROPS_BYTES = 1024 * 1024


def require_reasoning_effort(url, model_id, effort, timeout):
    # /props returns capabilities for the active local model, not every model
    # that might be listed. Never reuse a capability snapshot across workers.
    assert_local_worker_url(url)
    with local_open(url + '/props', timeout=min(timeout, 5)) as response:
        raw = response.read(MAX_PROPS_BYTES + 1)
    if len(raw) > MAX_PROPS_BYTES:
        raise ValueError('Local model properties exceed limit')
    props = json.loads(raw)
    caps = props.get('chat_template_caps') if isinstance(props,dict) else None
    if (not isinstance(caps,dict) or props.get('model_alias') != model_id
            or caps.get('supports_reasoning_effort') is not True):
        raise ValueError('Selected model does not advertise reasoning effort')
    levels = caps.get('reasoning_effort_levels')
    if (not isinstance(levels,list) or not 1 <= len(levels) <= 16
            or any(not isinstance(v,str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}',v) for v in levels)
            or effort not in levels):
        raise ValueError('Reasoning effort not advertised by selected local template')


def worker_json(url, suffix, data=None):
    """Read local model metadata or tokenize; never generate or use a remote service."""
    assert_local_worker_url(url)
    body = None if data is None else json.dumps(data).encode()
    try:
        with local_open(url + suffix, data=body, timeout=10) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("oversized response")
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError("invalid response")
        return obj
    except (OSError, TimeoutError, ValueError, urllib.error.URLError) as exc:
        raise RuntimeError("Local worker context measurement unavailable") from exc


def worker_context_size(url):
    props = worker_json(url, '/props')
    settings = props.get('default_generation_settings')
    size = settings.get('n_ctx') if isinstance(settings, dict) else None
    if type(size) is not int or not 128 <= size <= 1048576:
        raise RuntimeError("Local worker did not report a valid context size")
    return size


def worker_prompt_tokens(url, messages):
    rendered = worker_json(url, '/apply-template', {'messages': messages}).get('prompt')
    if not isinstance(rendered, str):
        raise RuntimeError("Local worker did not return its chat template")
    tokens = worker_json(url, '/tokenize', {
        'content': rendered, 'add_special': True, 'parse_special': True,
    }).get('tokens')
    if not isinstance(tokens, list) or not tokens or any(type(t) is not int for t in tokens):
        raise RuntimeError("Local worker did not return valid prompt tokens")
    return len(tokens)


def fit_interactive_prompt(url, raw_messages, build, max_tokens=None, *, use_manuals=False):
    """Fit complete turns and retrieved evidence into the worker's actual capacity."""
    capacity = worker_context_size(url)
    requested = 8192 if max_tokens is None else max_tokens
    # Keep a small margin for generation-specific template/BOS differences.
    margin = 32
    reserve = min(requested, 256)
    history = list(raw_messages)
    prompt = build(history, None)
    def manual_reference_present(messages):
        return any(m.get('role') == 'system' and
                   m.get('content', '').startswith('LOCAL MANUAL RETRIEVAL:') and
                   '\n[M1] ' in m['content'] for m in messages)
    initially_grounded = use_manuals and manual_reference_present(prompt)
    # The generated system contexts precede the raw conversation. Preserve
    # them verbatim while discarding only whole oldest conversation turns.
    prefix = prompt[:-len(history)]
    while True:
        remaining = capacity - worker_prompt_tokens(url, prompt) - margin
        if remaining >= reserve:
            return prompt, min(requested, remaining)
        if len(history) <= 1:
            break
        history = history[1:]
        while len(history) > 1 and history[0].get('role') != 'user':
            history = history[1:]
        prompt = prefix + history
    # Retain evidence by rebuilding it at smaller bounded budgets, rather than
    # slicing its source headings or presenting references the model never saw.
    if use_manuals:
        for budget in (4800, 3600, 2600, 1800, 1300, 1000):
            candidate = build(history, budget)
            if initially_grounded and not manual_reference_present(candidate):
                continue
            remaining = capacity - worker_prompt_tokens(url, candidate) - margin
            if remaining >= reserve:
                if initially_grounded and remaining >= requested and candidate[-len(history):] == history:
                    # The first fit discarded earlier turns before compacting
                    # evidence. Restore only the immediately preceding complete
                    # turn, using a single optional count and the same evidence.
                    end = len(raw_messages) - len(history)
                    start = end - 1
                    while start >= 0 and raw_messages[start].get('role') == 'assistant':
                        start -= 1
                    if 0 <= start < end - 1 and raw_messages[start].get('role') == 'user':
                        restored = candidate[:-len(history)] + list(raw_messages[start:end]) + history
                        try:
                            tokens = worker_prompt_tokens(url, restored)
                        except RuntimeError:
                            pass  # Keep the candidate whose fit is already verified.
                        else:
                            if capacity - tokens - margin >= requested:
                                return restored, requested
                return candidate, min(requested, remaining)
    raise RuntimeError("Question and approved context exceed the local model window; shorten the question or start a new conversation")


class GenerationResponseError(RuntimeError):
    """A submitted generation returned no usable answer; never resubmit it."""


class _LengthCappedAnswer(str):
    """Keep the legacy string interface while carrying the model's length signal."""


_INCOMPLETE_ANSWER_NOTICE = 'Incomplete answer: the model reached its output limit.'


def chat(url, messages, timeout=None, model_id=DEFAULT_MODEL, max_tokens=None,
         *, include_metrics=False, sampling_profile=DEFAULT_SAMPLING):
    # Context capacity is chosen by the model server, not fixed to 768 tokens here.
    # Long generations need a configurable timeout; this is not an output cap.
    if timeout is None:
        timeout = int(os.environ.get('SIRUS_AI_REQUEST_TIMEOUT', '1800'))
    if timeout <= 0:
        raise ValueError('SIRUS_AI_REQUEST_TIMEOUT must be positive')
    assert_local_worker_url(url)
    if not isinstance(model_id,str) or not MODEL_ID.fullmatch(model_id):
        raise ValueError('Invalid local model ID')
    if type(sampling_profile) is not SamplingProfile:
        raise ValueError('Invalid local sampling profile')
    request={'model': model_id, 'messages': messages,
             **sampling_profile.parameters(), 'stream': False}
    if max_tokens is not None:
        if type(max_tokens) is not int or not 64 <= max_tokens <= 8192:
            raise ValueError('Invalid output-token limit')
        request['max_tokens']=max_tokens
    payload=json.dumps(request).encode()
    # Trusted internal callers and offline integration tests may use another
    # validated loopback port. Preserve that existing API while sharing a lock
    # for every endpoint. Browser requests cannot supply a worker URL.
    with worker_slot(url):
        if model_id not in local_model_ids(url):
            raise RuntimeError('Selected local model is not loaded on worker')
        if sampling_profile.reasoning_effort is not None:
            require_reasoning_effort(url, model_id, sampling_profile.reasoning_effort, timeout)
        with local_open(url + '/v1/chat/completions', data=payload, timeout=timeout) as r:
            try:
                data = json.load(r)
            except ValueError as exc:
                raise GenerationResponseError('Model returned an unreadable response.') from exc
    try:
        choice = data['choices'][0]
        content = choice['message']['content']
        length_capped = choice.get('finish_reason') == 'length'
    except (IndexError, KeyError, TypeError) as exc:
        raise GenerationResponseError('Model returned an unreadable response.') from exc
    if not isinstance(content, str) or not content.strip():
        reason = ('The model reached its output limit before returning answer text.'
                  if length_capped else 'The model returned no answer text.')
        raise GenerationResponseError(reason)
    if include_metrics:
        return content,model_token_metrics(data)
    return _LengthCappedAnswer(content) if length_capped else content


class OutputDispatchStatus:
    """Small, in-memory delivery snapshot; health requests never read SQLite."""
    STALE_AFTER_SECONDS = 35.0

    def __init__(self):
        self.lock = threading.Lock()
        self.phase = 'starting'
        self.pending = None
        self.observed_at = None

    def record(self, phase, pending):
        with self.lock:
            self.phase = phase
            self.pending = pending
            self.observed_at = time.monotonic()

    def snapshot(self):
        with self.lock:
            if (self.observed_at is not None and
                    time.monotonic() - self.observed_at >= self.STALE_AFTER_SECONDS):
                return {'state': 'stale', 'ready': False, 'backlog': None}
            return {'state': self.phase, 'ready': self.phase in ('idle', 'draining'),
                    'backlog': self.pending}


class Engine:
    def __init__(self, db, secret, gpu_percent=90, knowledge_file=None, *,
                 gpu_only=False, interactive_amd2=False, sampling_profile=DEFAULT_SAMPLING,
                 manual_index=None, mac_chat_only=False, windows_approved_manuals=False,
                 windows_hybrid=False):
        if mac_chat_only and (gpu_only or interactive_amd2 or windows_hybrid):
            raise ValueError('Mac-only chat is incompatible with GPU-only, interactive AMD2 or hybrid Windows')
        if windows_approved_manuals and not (mac_chat_only or windows_hybrid):
            raise ValueError('Approved Windows manuals require private chat mode')
        self.windows_hybrid = windows_hybrid
        self.windows_approved_manuals = windows_approved_manuals
        if type(sampling_profile) is not SamplingProfile:
            raise ValueError('Invalid local sampling profile')
        self.sampling_profile = sampling_profile
        self.manual_index = manual_index
        self.db = db
        self.secret = Path(secret).read_text().strip()
        if len(self.secret) < 32:
            raise RuntimeError('Shared output authentication secret is missing')
        self.gpu_percent = gpu_percent
        self.gpu_only = gpu_only
        self.interactive_amd2 = interactive_amd2
        self.mac_chat_only = mac_chat_only
        self.stop = threading.Event()
        self.knowledge = KnowledgeManager(knowledge_file) if knowledge_file else None
        self.continuous = ContinuousResearch(self.db)
        self.evidence = EvidenceLedger(self.continuous)

    def enqueue(self, messages, target, profile='auto', model_id=DEFAULT_MODEL,
                skip_knowledge=False, max_tokens=None, use_manuals=False, manual_query=''):
        if not isinstance(model_id,str) or not MODEL_ID.fullmatch(model_id):
            raise ValueError('Invalid local model ID')
        if getattr(self, 'mac_chat_only', False) and target != 'auto':
            raise ValueError('Mac-only chat requires the auto worker target')
        if type(skip_knowledge) is not bool:
            raise ValueError('Invalid local knowledge policy')
        if max_tokens is not None and (type(max_tokens) is not int or not 64 <= max_tokens <= 8192):
            raise ValueError('Invalid token budget')
        if type(use_manuals) is not bool or not isinstance(manual_query, str):
            raise ValueError('Invalid manual retrieval policy')
        if use_manuals and not 0 < len(manual_query) <= MAX_TEXT:
            raise ValueError('Invalid manual search query')
        if not use_manuals and manual_query:
            raise ValueError('Unexpected manual query without permission')
        job_id = uuid.uuid4().hex
        encoded_messages = json.dumps(messages)
        with db_connect(self.db) as con:
            # Serialize admission with other submits and worker state changes.
            # The initial queued event must commit with the admitted job.
            con.execute('BEGIN IMMEDIATE')
            queue_size = con.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]
            if queue_size >= STALE_JOB_LIMIT:
                raise RuntimeError('Inference queue full; try again after current tasks finish')
            con.execute('''INSERT INTO jobs
                (id,messages,target,state,created,worker,profile,model_id,
                 skip_knowledge,max_tokens,use_manuals,manual_query)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                (job_id,encoded_messages,target,'queued',time.time(),'',
                 profile,model_id,int(skip_knowledge),max_tokens,
                 int(use_manuals),manual_query))
            add_event(con, job_id, 1, 'queued')
        return job_id

    def enqueue_research(self, raw, target, model_id):
        spec=validated_spec(raw)
        if target not in ('auto','cpu','nvidia','amd'):
            raise ValueError('Invalid research worker')
        if not isinstance(model_id,str) or not MODEL_ID.fullmatch(model_id):
            raise ValueError('Invalid research model ID')
        job_id=uuid.uuid4().hex
        with db_connect(self.db) as con:
            con.execute('BEGIN IMMEDIATE')
            busy=con.execute("SELECT count(*) FROM research_jobs WHERE state IN ('queued','running')").fetchone()[0]
            if busy:
                raise RuntimeError('Another research job is queued or running; finish or cancel it first.')
            now=time.time()
            con.execute("""INSERT INTO research_jobs
                (id,spec,target,model_id,state,created,updated)
                VALUES(?,?,?,?,'queued',?,?)""",
                (job_id,json.dumps(spec),target,model_id,now,now))
        return job_id

    def research_status(self, job_id):
        if not VALID_ID.fullmatch(job_id):
            raise ValueError('Invalid research job ID')
        with db_connect(self.db) as con:
            row=con.execute("""SELECT spec,state,source_url,source_sha256,
                pass_completed,last_notes,error,cancel_requested,worker,created,updated,
                section_completed,sections_per_pass,source_pages
                FROM research_jobs WHERE id=?""",(job_id,)).fetchone()
            if row is None:
                raise ValueError('Research job not found')
        spec=json.loads(row[0])
        return {'id':job_id,'title':spec['title'],'source_type':spec['source_type'],
                'source_url':row[2] or spec['url'],'source_sha256':row[3],
                'focus':spec['focus'],'passes':spec['passes'],'completed':row[4],
                'state':row[1],'latest_notes':row[5], 'error':row[6],
                'cancel_requested':bool(row[7]),'worker':row[8],
                'created':row[9],'updated':row[10],'reviewed':False,
                'weight_training':False,'section_completed':row[11],
                'sections_per_pass':row[12],'source_pages':row[13],
                'pdf_sha256':spec['pdf_sha256'],'page_start':spec['page_start'],
                'page_end':spec['page_end']}

    def research_sections(self, job_id, offset=0):
        if not isinstance(job_id,str) or not VALID_ID.fullmatch(job_id):
            raise ValueError('Invalid research job ID')
        if type(offset) is not int or not 0 <= offset <= 999999:
            raise ValueError('Invalid research section offset')
        with db_connect(self.db) as con:
            if con.execute('SELECT 1 FROM research_jobs WHERE id=?',(job_id,)).fetchone() is None:
                raise ValueError('Research job not found')
            rows=con.execute("""SELECT pass_number,section_number,pages,notes,sha256,created
                FROM research_sections WHERE job_id=?
                ORDER BY pass_number DESC,section_number DESC LIMIT 13 OFFSET ?""",
                (job_id,offset)).fetchall()
        results=[]
        for pass_no,section_no,pages,notes,sha,created in rows[:12]:
            results.append({'pass':pass_no,'section':section_no,
                            'pages':json.loads(pages),'notes':notes,
                            'sha256':sha,'created':created})
        return {'id':job_id,'offset':offset,'sections':results,'has_more':len(rows)>12}

    def cancel_research(self, job_id):
        if not VALID_ID.fullmatch(job_id):
            raise ValueError('Invalid research job ID')
        with db_connect(self.db) as con:
            con.execute('BEGIN IMMEDIATE')
            row=con.execute('SELECT state FROM research_jobs WHERE id=?',(job_id,)).fetchone()
            if row is None:
                raise ValueError('Research job not found')
            if row[0] in ('queued','running'):
                new_state='canceled' if row[0]=='queued' else 'running'
                con.execute('UPDATE research_jobs SET cancel_requested=1,state=?,updated=? WHERE id=?',
                            (new_state,time.time(),job_id))
        return self.research_status(job_id)

    def run_research_one(self):
        with db_connect(self.db) as con:
            con.execute('BEGIN IMMEDIATE')
            row=con.execute("""SELECT id,spec,target,model_id,source_url,source_sha256,
                source_text,last_notes,pass_completed,section_completed,sections_per_pass,
                source_updated_at FROM research_jobs
                WHERE state='queued' ORDER BY created LIMIT 1""").fetchone()
            if row is None:
                return False
            # Explicit research takes precedence over autonomous work. Fenced
            # background leases prevent two research engines sharing one model.
            if con.execute("SELECT 1 FROM cr_jobs WHERE state='leased' LIMIT 1").fetchone():
                return False
            (job_id,raw,target,model_id,src_url,src_sha,src_text,notes,
             completed,section_completed,sections_per_pass,source_stamp)=row
            con.execute("UPDATE research_jobs SET state='running',updated=? WHERE id=?",
                        (time.time(),job_id))
        try:
            spec=json.loads(raw)
            if spec['source_type']=='pdf':
                # No raw PDF upload or original binary access. Use the existing
                # Gentoo extracted text database, read-only and page-attributed.
                meta,segments=pdf_segments(spec)
                if source_stamp and meta['updated_at']!=source_stamp:
                    raise RuntimeError('PDF source changed during analysis. Rerun to use the new revision.')
                if sections_per_pass and sections_per_pass!=len(segments):
                    raise RuntimeError('PDF extraction changed its section count. Start a new run.')
                src_sha=meta['sha256']
                src_url='manual:'+src_sha
                src_text=''
                source_stamp=meta['updated_at']
                pages=str(meta['page_start'])+'-'+str(meta['page_end'])
                with db_connect(self.db) as con:
                    con.execute("""UPDATE research_jobs SET source_url=?,source_sha256=?,
                        sections_per_pass=?,source_updated_at=?,source_pages=?,updated=?
                        WHERE id=?""",(src_url,src_sha,len(segments),source_stamp,pages,
                                       time.time(),job_id))
            else:
                if not src_text:
                    src_url,src_text,src_sha=read_source(spec)
                    with db_connect(self.db) as con:
                        con.execute("""UPDATE research_jobs SET source_url=?,source_text=?,
                            source_sha256=?,sections_per_pass=1,updated=? WHERE id=?""",
                            (src_url,src_text,src_sha,time.time(),job_id))
                segments=[{'text':src_text,'pages':[]}]
                if sections_per_pass and sections_per_pass!=1:
                    raise RuntimeError('Unexpected research checkpoint section count.')
            worker,endpoint=choose_worker(job_id,target,self.gpu_percent,model_id=model_id,
                                          preferred_gpu='nvidia',gpu_only=getattr(self,'gpu_only',False))
            with db_connect(self.db) as con:
                con.execute('UPDATE research_jobs SET worker=?,updated=? WHERE id=?',
                            (worker,time.time(),job_id))
            for pass_no in range(completed+1,spec['passes']+1):
                start_section=section_completed if pass_no==completed+1 else 0
                for section_no in range(start_section+1,len(segments)+1):
                    with db_connect(self.db) as con:
                        cancel=con.execute('SELECT cancel_requested FROM research_jobs WHERE id=?',
                                           (job_id,)).fetchone()[0]
                        if cancel:
                            con.execute("UPDATE research_jobs SET state='canceled',updated=? WHERE id=?",
                                        (time.time(),job_id))
                            return True
                    segment=segments[section_no-1]
                    messages=pass_messages(spec,segment['text'],src_sha,pass_no,notes)
                    if spec['source_type']=='pdf':
                        messages[-1]['content']+=(
                            "\\nPDF pages in this section: "+",".join(map(str,segment['pages']))+
                            "\\nSection "+str(section_no)+" of "+str(len(segments))+
                            ". Cite the actual PDF page labels. This section is not the entire PDF.")
                    answer=chat(endpoint,messages,model_id=model_id,max_tokens=2048)
                    if not isinstance(answer,str) or not answer.strip() or len(answer)>24000:
                        raise RuntimeError('Local model returned invalid or oversized notes')
                    notes=answer.strip()
                    now=time.time()
                    with db_connect(self.db) as con:
                        con.execute('BEGIN IMMEDIATE')
                        con.execute("""INSERT OR IGNORE INTO research_sections
                            (job_id,pass_number,section_number,pages,notes,sha256,created)
                            VALUES(?,?,?,?,?,?,?)""",
                            (job_id,pass_no,section_no,
                             json.dumps(segment['pages']),notes,
                             hashlib.sha256(notes.encode()).hexdigest(),now))
                        con.execute("""UPDATE research_jobs
                            SET section_completed=?,last_notes=?,updated=?
                            WHERE id=?""",(section_no,notes,now,job_id))
                now=time.time()
                with db_connect(self.db) as con:
                    con.execute('BEGIN IMMEDIATE')
                    con.execute("""INSERT OR IGNORE INTO research_passes
                        (job_id,pass_number,notes,sha256,created) VALUES(?,?,?,?,?)""",
                        (job_id,pass_no,notes,hashlib.sha256(notes.encode()).hexdigest(),now))
                    con.execute("""UPDATE research_jobs
                        SET pass_completed=?,section_completed=0,last_notes=?,updated=?
                        WHERE id=?""",(pass_no,notes,now,job_id))
                section_completed=0
            with db_connect(self.db) as con:
                con.execute("UPDATE research_jobs SET state='completed',updated=? WHERE id=?",
                            (time.time(),job_id))
        except Exception as exc:
            with db_connect(self.db) as con:
                con.execute("UPDATE research_jobs SET state='error',error=?,updated=? WHERE id=?",
                            (str(exc)[:350],time.time(),job_id))
        return True

    def continuous_inventory_loop(self):
        while not self.stop.is_set():
            try:
                refreshed=self.continuous.scan_if_due()
                if refreshed:
                    self.evidence.reconcile()
                with db_connect(self.db) as con:
                    enabled=con.execute("SELECT mode FROM cr_config WHERE id=1").fetchone()[0]=="running"
                    interactive=con.execute("""SELECT 1 FROM jobs WHERE state IN
                        ('queued','running') LIMIT 1""").fetchone() is not None
                if enabled:
                    self.continuous.sample_resources()
                if enabled and not interactive:
                    self.evidence.index_batch(32)
                    self.evidence.compare_batch(64)
                    # Derived original-source relationships refresh only when
                    # the opt-in controller runs and interactive chat is idle.
                    # Never copy source PDFs to Ubuntu or promote LLM drafts.
                    index_relationships_if_idle(
                        enabled=enabled,interactive=interactive,
                        source=self.continuous.source,
                        index=MANUAL_FTS_INDEX.with_name("manual_relationships.sqlite3"))
                    # Explicitly registered review targets only; one due
                    # citation check per idle inventory pass, never model
                    # inference or implicit cross-vehicle source expansion.
                    recheck_procedures_if_idle(
                        enabled=enabled,interactive=interactive,
                        source=self.continuous.source,
                        index=MANUAL_FTS_INDEX.with_name("manual_relationships.sqlite3"),
                        queue=MANUAL_FTS_INDEX.with_name("procedure_reviews.sqlite3"))
                    # Only operator-created discovery seeds are scanned.
                    # Persist private suggestions; never register a review
                    # target or infer machine applicability automatically.
                    discover_procedures_if_idle(
                        enabled=enabled,interactive=interactive,
                        source=self.continuous.source,
                        index=MANUAL_FTS_INDEX.with_name("manual_relationships.sqlite3"),
                        queue=MANUAL_FTS_INDEX.with_name("procedure_reviews.sqlite3"),
                        research_db=self.db)
            except (OSError,sqlite3.Error,RuntimeError,ValueError) as exc:
                # Never leak private PDF text or paths to shared service logs.
                print("Continuous inventory unavailable:",type(exc).__name__,file=sys.stderr)
            self.stop.wait(30)

    def continuous_loop(self):
        # One dispatcher per actual model endpoint, not four copies of the
        # NVIDIA dispatcher. Existing global admission/concurrency gates apply.
        workers = [threading.Thread(target=role_thread,
                    args=('learn', self._continuous_worker, name), daemon=True)
                   for name in RESEARCH_WORKERS
                   if not self.gpu_only or name not in ('cpu','mac')]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

    def _continuous_worker(self, worker):
        while not self.stop.is_set():
            try:
                if self._continuous_step(worker):
                    continue
            except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
                print("Research dispatcher unavailable:",worker,type(exc).__name__,
                      file=sys.stderr,flush=True)
            self.stop.wait(2)

    def _continuous_step(self, worker):
        if getattr(self,'gpu_only',False) and worker in ('cpu','mac'):
            return False
        if worker=='mac' and not mac_research_enabled():
            return False
        if worker=='amd2' and not amd2_research_enabled():
            return False
        if worker=='windows' and not (getattr(self,'windows_hybrid',False)
                and WINDOWS_CHAT_CLIENT is not None and WINDOWS_CHAT_CLIENT.available()):
            return False
        endpoint=RESEARCH_WORKERS[worker]
        # An occupied interactive/explicit research endpoint is not eligible
        # for another background lease. Never queue multiple passes on it.
        lock=WORKER_LOCKS[endpoint]
        if not lock.acquire(blocking=False):
            return False
        try:
            with db_connect(self.db) as con:
                mode,target,model=con.execute(
                    "SELECT mode,target,model_id FROM cr_config WHERE id=1").fetchone()
                if chat_waits_for_worker(con,worker):
                    return False
            if mode!='running' or target not in ('auto',worker):
                return False
            # Avoid consuming attempts on an offline or wrong-model endpoint.
            if not worker_healthy(endpoint) or model not in local_model_ids(endpoint):
                return False
            return self.continuous.run_once(self._continuous_infer,
                                            worker=worker,model_id=model)
        finally:
            lock.release()

    def _continuous_infer(self, messages, target, model_id, job_id):
        if getattr(self,'gpu_only',False) and target in ('cpu','mac'):
            raise RuntimeError('CPU research workers are ineligible')
        if target=='amd2':
            if not amd2_research_enabled() or 'amd2' not in RESEARCH_WORKERS:
                raise RuntimeError('Second AMD research opt-in was revoked')
            worker,endpoint='amd2',AMD2_RESEARCH
        elif target=='mac':
            if not mac_research_enabled():
                raise RuntimeError('Mac research opt-in was revoked')
            worker,endpoint='mac',MAC_RESEARCH
        elif target=='windows':
            if not (getattr(self,'windows_hybrid',False)
                    and RESEARCH_WORKERS.get('windows') == WINDOWS_CHAT
                    and WINDOWS_CHAT_CLIENT is not None and WINDOWS_CHAT_CLIENT.available()):
                raise RuntimeError('Windows research is not currently admitted')
            worker,endpoint='windows',WINDOWS_CHAT
        else:
            worker,endpoint=choose_worker(job_id,target,self.gpu_percent,model_id=model_id,
                                          preferred_gpu='nvidia',gpu_only=getattr(self,'gpu_only',False))
        budget=2048
        if worker=='windows':
            # The enrolled worker may run a smaller context than Gentoo.
            # Do not silently truncate source text or ask for more output
            # than the measured remaining window.
            budget=min(budget,worker_context_size(endpoint)-worker_prompt_tokens(endpoint,messages)-32)
            if budget<256:
                raise RuntimeError('Windows research context cannot fit the complete source section')
        content,metrics=chat(endpoint,messages,timeout=180,model_id=model_id,
                             max_tokens=budget,include_metrics=True)
        return content,worker,metrics

    def research_loop(self):
        while not self.stop.is_set():
            if not self.run_research_one():
                self.stop.wait(1)

    def run_one(self):
        with db_connect(self.db) as con:
            # Do not reserve the writer lock while chat is idle. Continuous
            # research can hold legitimate write transactions over a large
            # durable backlog; two idle chat threads must not compete with it.
            # Repeat the selection under BEGIN IMMEDIATE to claim atomically.
            if not con.execute("SELECT 1 FROM jobs WHERE state='queued' LIMIT 1").fetchone():
                return False
            con.execute('BEGIN IMMEDIATE')
            row = con.execute("SELECT id,messages,target,profile,model_id,skip_knowledge,max_tokens,use_manuals,manual_query FROM jobs WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
            if not row:
                con.execute('COMMIT')
                return False
            job_id,raw_messages,target,profile,model_id,skip_knowledge,max_tokens,use_manuals,manual_query = row
            con.execute("UPDATE jobs SET state='running' WHERE id=?", (job_id,))
            con.execute('COMMIT')
        worker = ''
        try:
            original_messages=json.loads(raw_messages)
            from live_web_search import explicit_query, search as google_search, prompt as web_prompt, source_manifest, ground_explicit_search_answer
            google_query = explicit_query(original_messages)
            web_sources = None
            if google_query is not None:
                # Explicit search is a distinct public-evidence turn. Never
                # transmit conversation history, approved manuals, or local knowledge.
                web_sources = google_search(google_query, self.db)
                if not web_sources:
                    with db_connect(self.db) as con:
                        con.execute('BEGIN IMMEDIATE')
                        con.execute("UPDATE jobs SET state='completed' WHERE id=?", (job_id,))
                        add_event(con, job_id, 2, 'started')
                        add_completed_events(con, job_id,
                            'Google returned no usable search snippets. No other engine was used.', '')
                    return True
                web_system, web_user = web_prompt(google_query, web_sources)
                original_messages = [web_user]
                use_manuals = False
                skip_knowledge = True
            calculation = None
            if use_manuals:
                from manual_page_compare import answer as compare_approved_pages
                calculation = compare_approved_pages(manual_query, original_messages)
            if calculation is None and web_sources is None:
                calculation = explicit_answer(original_messages)
            if calculation is not None:
                with db_connect(self.db) as con:
                    con.execute('BEGIN IMMEDIATE')
                    con.execute("UPDATE jobs SET state='completed' WHERE id=?", (job_id,))
                    add_event(con, job_id, 2, 'started')
                    add_completed_events(con, job_id, calculation, '')
                    con.execute('COMMIT')
                return True
            retrieval_query = (scoped_followup_query(manual_query, original_messages)
                               if use_manuals else manual_query)

            def build_prompt(messages, manual_budget):
                # FTS and template measurement stay in the background job.
                if web_sources is not None:
                    return [web_system] + messages
                if use_manuals:
                    try:
                        kwargs = {}
                        index = getattr(self, "manual_index", None)
                        if index is not None:
                            kwargs["index"] = index
                        if manual_budget is not None:
                            kwargs["max_context"] = manual_budget
                        messages=augment_manuals(messages,retrieval_query,**kwargs)
                    except (RetrievalUnavailable,sqlite3.Error,OSError) as exc:
                        raise RuntimeError('Approved local manual retrieval unavailable') from exc
                if self.knowledge and not skip_knowledge:
                    messages=self.knowledge.augment_messages(messages,profile)
                return messages
            policy = dict(model_id=model_id,preferred_gpu='amd',gpu_only=self.gpu_only,
                          interactive_amd2=self.interactive_amd2,serialize_probes=True)
            if getattr(self, 'mac_chat_only', False):
                worker, url = choose_private_chat_worker(
                    target, model_id, use_manuals, self.knowledge is not None and not skip_knowledge,
                    windows_approved_manuals=getattr(self, 'windows_approved_manuals', False))
            else:
                selected = None
                if getattr(self,'windows_hybrid',False):
                    selected = choose_windows_chat_worker(
                        target, model_id, use_manuals, self.knowledge is not None and not skip_knowledge,
                        windows_approved_manuals=getattr(self,'windows_approved_manuals',False),
                        wait=False)
                worker, url = selected or choose_worker(job_id, target, self.gpu_percent, **policy)
            with db_connect(self.db) as con:
                con.execute('UPDATE jobs SET worker=? WHERE id=?', (worker, job_id))
                add_event(con, job_id, 2, 'started', '', worker)
            sampling_profile = getattr(self, 'sampling_profile', DEFAULT_SAMPLING)
            fit_completed = False
            try:
                with worker_slot(url):
                    prompt_messages, token_cap = fit_interactive_prompt(
                        url,original_messages,build_prompt,max_tokens,use_manuals=use_manuals)
                    fit_completed = True
                    answer = chat(url,prompt_messages,model_id=model_id,max_tokens=token_cap,
                                  sampling_profile=sampling_profile)
            except GenerationResponseError:
                # The inference call already returned; a different worker
                # must not generate a second reply for the same job.
                raise
            except (TimeoutError, OSError, urllib.error.URLError, ValueError, KeyError, RuntimeError) as exc:
                if worker == 'windows':
                    # Fail over only before generation was attempted. On an
                    # ambiguous timeout, never duplicate a submitted job.
                    if fit_completed:
                        raise RuntimeError('Windows inference did not complete') from exc
                    if getattr(self,'mac_chat_only',False):
                        worker, url = choose_mac_chat_worker(target, model_id)
                    else:
                        worker, url = choose_worker(job_id,target,self.gpu_percent,**policy)
                else:
                    if not fit_completed:
                        raise
                    if target != 'auto' or worker in ('cpu', 'mac'):
                        raise RuntimeError('Inference request failed on ' + worker) from exc
                    worker, url = choose_worker(job_id, target, self.gpu_percent,
                                                exclude=(worker,), **policy)
                with db_connect(self.db) as con:
                    con.execute('UPDATE jobs SET worker=? WHERE id=?', (worker, job_id))
                with worker_slot(url):
                    prompt_messages, token_cap = fit_interactive_prompt(
                        url,original_messages,build_prompt,max_tokens,use_manuals=use_manuals)
                    answer = chat(url,prompt_messages,model_id=model_id,max_tokens=token_cap,
                                  sampling_profile=sampling_profile)
            # The retrieved source list is independently verified. A weak local
            # model must not falsely deny all manual access when those excerpts
            # were included. Do not manufacture missing repair steps.
            length_capped = isinstance(answer, _LengthCappedAnswer)
            answer = repair_false_no_access(answer, prompt_messages)
            answer = guard_manual_answer(answer, prompt_messages)
            answer = include_source_manifest(answer, prompt_messages)
            if web_sources is not None:
                answer = ground_explicit_search_answer(answer, web_sources) + source_manifest(web_sources)
            if length_capped:
                # Completion is a transport sentinel, not a claim that the
                # model fully answered. Put this before any streamed fragments.
                answer = _INCOMPLETE_ANSWER_NOTICE + '\n\n' + answer
            with db_connect(self.db) as con:
                # Stage the entire result and its terminal state together.
                # A failed later fragment must not leave an undeliverable job.
                con.execute('BEGIN IMMEDIATE')
                con.execute("UPDATE jobs SET state='completed' WHERE id=?", (job_id,))
                add_completed_events(con, job_id, answer, worker)
        except Exception as exc:
            with db_connect(self.db) as con:
                con.execute('BEGIN IMMEDIATE')
                con.execute("UPDATE jobs SET state='error' WHERE id=?", (job_id,))
                add_event(con, job_id, 3, 'error', str(exc)[:500], worker)
        return True

    def worker_loop(self):
        # A busy SQLite writer or temporary filesystem failure must not
        # permanently kill a daemon thread while /api/in/health stays green.
        while not self.stop.is_set():
            try:
                processed = self.run_one()
            except Exception as exc:
                log_chat_worker_failure(self.db, exc)
                self.stop.wait(1)
                continue
            if not processed:
                self.stop.wait(0.7)

    def _dispatch_once(self):
        """One FIFO attempt. Keep an event pending until its receiver acknowledges."""
        try:
            with db_connect(self.db) as con:
                row = con.execute('''SELECT job_id,seq,type,content,worker
                    FROM outbox INDEXED BY outbox_fifo_pending
                    WHERE acked=0 ORDER BY rowid LIMIT 1''').fetchone()
        except (sqlite3.Error, OSError):
            return 'database_unavailable', None

        if row is None:
            # An empty local queue says nothing about the remote tunnel.
            return 'idle', False
        job_id, seq, kind, content, worker = row
        data = json.dumps({'job_id': job_id, 'seq': seq, 'type': kind,
                           'content': content, 'worker': worker}).encode()
        req = urllib.request.Request(OUT, data=data, method='POST', headers={
            'Content-Type': 'application/json', 'X-Sirus-AI-Token': self.secret})
        try:
            with LOCAL_OPENER.open(req, timeout=4) as r:
                if r.status != 200 or r.headers.get_content_type() != 'application/json':
                    return 'delivery_unavailable', True
                # A wrong listener can return HTTP 200 without having stored
                # this event. Only the gateway's bounded positive ACK permits
                # the local state change; redelivery remains idempotent.
                length = r.headers.get('Content-Length')
                raw = r.read(MAX_OUTPUT_ACK_BYTES + 1)
                if (not 0 < len(raw) <= MAX_OUTPUT_ACK_BYTES or
                    (length is not None and length != str(len(raw)))):
                    return 'delivery_unavailable', True
                fields = json.loads(raw.decode('utf-8'), object_pairs_hook=tuple)
                if (type(fields) is not tuple or len(fields) != 1 or
                    fields[0][0] != 'ok' or fields[0][1] is not True):
                    return 'delivery_unavailable', True
        except (OSError, TimeoutError, urllib.error.URLError, http.client.HTTPException, ValueError):
            return 'delivery_unavailable', True

        try:
            with db_connect(self.db) as con:
                acknowledged = con.execute('''UPDATE outbox SET acked=1
                    WHERE job_id=? AND seq=? AND type=? AND content=? AND worker=?''',
                    (job_id, seq, kind, content, worker))
                if acknowledged.rowcount != 1:
                    # A retained response must not certify a different local
                    # event selected after the request was sent.
                    return 'delivery_unavailable', True
                pending = con.execute('''SELECT 1 FROM outbox INDEXED BY
                    outbox_fifo_pending WHERE acked=0 LIMIT 1''').fetchone() is not None
        except (sqlite3.Error, OSError):
            # A failed local ACK can result in redelivery. The receiver
            # accepts identical (job_id, seq) replays; never drop the event locally.
            return 'database_unavailable', None
        return ('draining' if pending else 'idle'), pending

    def dispatch_loop(self):
        self.output_dispatch_status = OutputDispatchStatus()
        database_backoff = 1
        while not self.stop.is_set():
            phase, pending = self._dispatch_once()
            self.output_dispatch_status.record(phase, pending)
            if phase == 'database_unavailable':
                self.stop.wait(database_backoff)
                database_backoff = min(database_backoff * 2, 8)
                continue
            database_backoff = 1
            if phase == 'idle':
                self.stop.wait(1)
            elif phase == 'delivery_unavailable':
                self.stop.wait(2)


class Handler(http.server.BaseHTTPRequestHandler):
    private_research_admin = False
    server_version = 'SirusAI-Input/1.0'

    def log_message(self, fmt, *args):
        pass

    def respond(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        # Only the distinct, opt-in private listener accepts signed admin routes.
        if self.private_research_admin and self.path not in ADMIN_ROUTES:
            return self.respond(404, {'error': 'Not found'})
        if self.path in ADMIN_ROUTES and not self.private_research_admin:
            return self.respond(403, {'error': 'Private administration required'})
        if self.path in ('/healthz', '/api/in/health'):
            mac_only = getattr(self.server.engine, 'mac_chat_only', False) is True
            workers = {'mac': MAC_RESEARCH} if mac_only else {'cpu': CPU, 'nvidia': NVIDIA, 'amd': AMD}
            if (mac_only or getattr(self.server.engine,'windows_hybrid',False)) and WINDOWS_CHAT_CLIENT is not None:
                workers['windows'] = WINDOWS_CHAT
            healthy={key:worker_healthy(url) for key,url in workers.items()}
            models={key:local_model_ids(url) if healthy[key] else [] for key,url in workers.items()}
            dispatcher = getattr(self.server.engine, 'output_dispatch_status', None)
            delivery = (dispatcher.snapshot() if dispatcher is not None else
                        {'state': 'starting', 'ready': False, 'backlog': None})
            allowed_workers = tuple(w for w in workers if w in ('nvidia','amd','windows')) if getattr(self.server.engine, 'gpu_only', False) else workers
            ready = any(models[worker] for worker in allowed_workers) and delivery['ready']
            # Keep the inventory/liveness HTTP contract for existing CMS clients.
            status = 'ok' if self.path == '/healthz' or ready else 'degraded'
            coordinator_os=detected_os()
            self.respond(200, {'status':status, 'channel':'input', 'workers':healthy,
                'models':models, 'local_only':True,
                'coordinator_os':coordinator_os,
                'worker_os':observed_worker_os(workers,coordinator_os),
                'inference_host': ('Private enrolled workers via coordinator loopback'
                    if mac_only or getattr(self.server.engine,'windows_hybrid',False) else 'Private local model listeners'),
                'gpu_task_target_percent':self.server.engine.gpu_percent,
                'ready':ready, 'output_dispatcher':delivery,
                'chat_only':getattr(self.server.engine, 'chat_only', False)})
        elif self.path == '/api/in/research/continuous':
            if not verify_research_admin(self.headers,self.path,b"",self.server.engine.db):
                return self.respond(403,{'error':'Administrative bridge authorization required'})
            self.respond(200,self.server.engine.continuous.status())
        elif self.path == '/api/in/research/evidence':
            if not verify_research_admin(self.headers,self.path,b"",self.server.engine.db):
                return self.respond(403,{'error':'Administrative bridge authorization required'})
            self.respond(200,self.server.engine.evidence.status())
        elif self.path == '/api/in/research/procedures':
            if not verify_research_admin(self.headers,self.path,b"",self.server.engine.db):
                return self.respond(403,{'error':'Administrative bridge authorization required'})
            from procedure_review_admin import overview
            try:
                self.respond(200,overview(
                    queue=MANUAL_FTS_INDEX.with_name("procedure_reviews.sqlite3"),
                    source=self.server.engine.continuous.source,
                    index=MANUAL_FTS_INDEX.with_name("manual_relationships.sqlite3"),
                    research_db=self.server.engine.db))
            except (ValueError,OSError,sqlite3.Error):
                self.respond(503,{'error':'Private procedure review unavailable'})
        elif self.path.startswith('/api/in/research/manuals'):
            from urllib.parse import parse_qs
            parsed=urlsplit(self.path)
            if parsed.path!='/api/in/research/manuals':
                return self.respond(404,{'error':'Not found'})
            try:
                q=parse_qs(parsed.query).get('q',[''])[0]
                self.respond(200,{'manuals':list_local_manuals(q)})
            except (ValueError,RetrievalUnavailable,sqlite3.Error) as exc:
                self.respond(400,{'error':str(exc)[:180]})
        elif re.fullmatch(r'/api/in/research/[a-f0-9]{32}/sections/[0-9]{1,6}',self.path):
            try:
                pieces=self.path.split('/')
                self.respond(200,self.server.engine.research_sections(pieces[4],int(pieces[6])))
            except ValueError as exc:
                self.respond(404,{'error':str(exc)[:150]})
        elif re.fullmatch(r'/api/in/research/[a-f0-9]{32}',self.path):
            try:
                self.respond(200,self.server.engine.research_status(self.path.rsplit('/',1)[-1]))
            except ValueError as exc:
                self.respond(404,{'error':str(exc)[:150]})
        else:
            self.respond(404, {'error': 'Not found'})

    def do_POST(self):
        # Only the distinct, opt-in private listener accepts signed admin routes.
        if self.private_research_admin and self.path not in ADMIN_ROUTES:
            return self.respond(404, {'error': 'Not found'})
        if self.path in ADMIN_ROUTES and not self.private_research_admin:
            return self.respond(403, {'error': 'Private administration required'})
        research_create=self.path=='/api/in/research'
        continuous_control=self.path=='/api/in/research/continuous/control'
        continuous_history=self.path=='/api/in/research/continuous/history'
        evidence_control=self.path=='/api/in/research/evidence/control'
        procedure_control=self.path=='/api/in/research/procedures/control'
        research_cancel=re.fullmatch(r'/api/in/research/[a-f0-9]{32}/cancel',self.path)
        if self.path!='/api/in/jobs' and not research_create and not research_cancel and not continuous_control and not continuous_history and not evidence_control and not procedure_control:
            return self.respond(404, {'error': 'Not found'})
        if research_create and getattr(self.server.engine, "chat_only", False):
            return self.respond(503, {'error': 'Research is disabled in chat-only mode'})
        origin = self.headers.get('Origin')
        if origin and origin != 'https://sirussofts.com':
            return self.respond(403, {'error': 'Origin rejected'})
        if self.headers.get('Sec-Fetch-Site', '') == 'cross-site':
            return self.respond(403, {'error': 'Cross-site request rejected'})
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            return self.respond(415, {'error': 'Expected JSON'})
        try:
            n = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            return self.respond(400, {'error': 'Invalid request length'})
        if not 0 < n <= MAX_BYTES:
            return self.respond(413, {'error': 'Request too large'})
        try:
            raw_request=self.rfile.read(n)
            if continuous_control or continuous_history or evidence_control or procedure_control:
                if not verify_research_admin(self.headers,self.path,raw_request,
                                             self.server.engine.db):
                    self.respond(403,{'error':'Administrative bridge authorization required'})
                    return
            data = json.loads(raw_request)
            if not isinstance(data,dict):
                raise ValueError('Expected JSON object')
            if continuous_history:
                if data.get('local_only') is not True:
                    raise ValueError('Local-only research history required')
                self.respond(200,self.server.engine.continuous.history(
                    data.get('source_id'),data.get('offset',0),
                    audit_offset=data.get('audit_offset',0)))
                return
            if procedure_control:
                from procedure_review_admin import control
                self.respond(200,control(data,
                    queue=MANUAL_FTS_INDEX.with_name("procedure_reviews.sqlite3"),
                    source=self.server.engine.continuous.source,
                    index=MANUAL_FTS_INDEX.with_name("manual_relationships.sqlite3"),
                    research_db=self.server.engine.db))
                return
            if evidence_control:
                if data.get('local_only') is not True:
                    raise ValueError('Local-only evidence administration required')
                action=data.get('action')
                ledger=self.server.engine.evidence
                if action=='index':
                    response=ledger.index_batch(32)
                elif action=='scope':
                    response=ledger.set_scope(data.get('source_id'),
                                              data.get('applicability'),
                                              data.get('reviewer'))
                elif action=='review':
                    response=ledger.review(data.get('id'),data.get('quote_sha'),
                                           data.get('revision'),data.get('reviewer'),
                                           data.get('review_action'),data.get('reason',''),
                                           expected_scope=data.get('expected_scope'))
                elif action=='dismiss':
                    response=ledger.dismiss_conflict(data.get('id'),
                                                     data.get('reviewer'))
                else:
                    raise ValueError('Unsupported evidence operation')
                self.respond(200,response)
                return
            if continuous_control:
                if data.get('local_only') is not True:
                    raise ValueError('Local-only administration required')
                self.respond(200,self.server.engine.continuous.control(
                    data.get('action'),source_id=data.get('source_id',''),
                    value=data.get('value'),job_id=data.get('job_id',''),
                    actor=data.get('actor','')))
                return
            if research_cancel:
                self.respond(200,self.server.engine.cancel_research(self.path.split('/')[4]))
                return
            if research_create:
                if data.get('local_only') is not True:
                    raise ValueError('Local-only research required')
                job_id=self.server.engine.enqueue_research(
                    data.get('source'),data.get('target','auto'),
                    data.get('model_id',DEFAULT_MODEL))
                self.respond(202,{'job_id':job_id,'status':'queued',
                                  'local_only':True,'weight_training':False})
                return
            messages, target = data['messages'], data.get('target', 'auto')
            profile=data.get('profile','auto')
            model_id=data.get('model_id', DEFAULT_MODEL)
            skip_knowledge=data.get('skip_knowledge',False)
            max_tokens=data.get('max_tokens')
            if type(skip_knowledge) is not bool or (max_tokens is not None and
                (type(max_tokens) is not int or not 64 <= max_tokens <= 8192)):
                raise ValueError('Invalid token cap or knowledge policy')
            if data.get('local_only',True) is not True:
                raise ValueError('External LLM services are forbidden')
            if not isinstance(model_id,str) or not MODEL_ID.fullmatch(model_id):
                raise ValueError('Invalid or unknown local model ID')
            if profile not in PROFILES:raise ValueError('Invalid AI specialization')
            if target not in ('auto', 'cpu', 'nvidia', 'amd'):
                raise ValueError('Unrecognized worker')
            if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_CONTEXT_MESSAGES:
                raise ValueError('Supply 1 to 20 messages')
            if not all(isinstance(x, dict) and x.get('role') in ('user', 'assistant') and
                       isinstance(x.get('content'), str) and 0 < len(x['content']) <= MAX_TEXT
                       for x in messages):
                raise ValueError('Invalid message format')
            if messages[-1]['role'] != 'user':
                raise ValueError('Last message must be from the user')
            use_manuals=data.get('use_manuals',False)
            if type(use_manuals) is not bool:
                raise ValueError('Invalid manual retrieval policy')
            question=''
            if use_manuals:
                question=data.get('manual_query',messages[-1]['content'])
                if not isinstance(question,str) or not 0<len(question)<=MAX_TEXT:
                    raise ValueError('Invalid manual search query')
                # The exact query is stored for the background worker to
                # retrieve approved manuals; the HTTP handler never blocks on FTS.
            job_id = self.server.engine.enqueue(
                messages,target,profile,model_id,skip_knowledge,max_tokens,
                use_manuals=use_manuals,manual_query=question)
            self.respond(202, {'job_id':job_id, 'status':'queued', 'model_id':model_id, 'local_only':True, 'output':'separate-output-tunnel'})
        except (ValueError, KeyError, TypeError) as e:
            self.respond(400, {'error': str(e)[:150]})
        except RuntimeError as e:
            self.respond(503, {'error': str(e)[:150]})


class PrivateResearchAdminHandler(Handler):
    private_research_admin = True


class PrivateResearchAdminServer(http.server.ThreadingHTTPServer):
    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(5)
        return sock, address


def manual_index_loop(stop, index=None):
    # Never write to the ingest database; the private FTS sidecar is derived
    # and can be recreated. Newly approved sources appear after next sync.
    while not stop.is_set():
        try:
            if index is None:
                sync_manuals(batch_limit=20)
            else:
                sync_manuals(index=index, batch_limit=20)
        except (OSError, sqlite3.Error, RetrievalUnavailable, ValueError) as error:
            print('Manual index sync unavailable:',type(error).__name__,file=sys.stderr,flush=True)
        stop.wait(60)


def main():
    global WINDOWS_CHAT_CLIENT
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=18082)
    ap.add_argument('--research-admin-port', type=int, default=None,
                    help='Opt-in dedicated loopback-only signed research administration listener')
    ap.add_argument('--db', default='/var/lib/sirus-ai-dual/input.sqlite3')
    ap.add_argument('--secret', default='/etc/sirus-ai-dual/secret')
    ap.add_argument('--gpu-percent', type=int, default=90)
    ap.add_argument('--chat-only', action='store_true',
                    help='Serve interactive chat without background research or indexing')
    ap.add_argument('--gpu-only', action='store_true', help='Disallow CPU inference and research')
    ap.add_argument('--mac-chat-only', action='store_true',
                    help='Use only the private Mac chat worker; requires --chat-only and --workers 1')
    ap.add_argument('--windows-chat-key-file', help='Private Windows worker bearer-key file')
    ap.add_argument('--windows-chat-cert', help='Enrolled Windows worker TLS certificate')
    ap.add_argument('--windows-chat-ready-file', help='Trusted, short-lived Windows availability lease')
    ap.add_argument('--windows-hybrid', action='store_true',
                    help='Opt in enrolled Windows for automatic chat and continuous research alongside local workers')
    ap.add_argument('--windows-approved-manuals', action='store_true',
                    help='Allow the enrolled Windows chat worker to receive approved manual excerpts')
    ap.add_argument('--interactive-amd2', action='store_true',
                    help='Allow the locally enrolled second AMD worker as an interactive fallback')
    ap.add_argument('--workers', type=int, default=2)
    ap.add_argument('--knowledge-file',default=os.environ.get('SIRUS_AI_KNOWLEDGE_FILE',''),
                    help='Optional local reviewed JSONL knowledge file')
    ap.add_argument('--manual-index-revision', help='Exact commit of an already staged derived index')
    ap.add_argument('--sampling-temperature', type=float, default=0.55)
    ap.add_argument('--sampling-top-k', type=int)
    ap.add_argument('--sampling-top-p', type=float)
    ap.add_argument('--sampling-min-p', type=float)
    ap.add_argument('--sampling-seed', type=int)
    ap.add_argument('--reasoning-effort', help='Exact advertised local model reasoning effort')
    args = ap.parse_args()
    if args.research_admin_port is not None and (not 1024 <= args.research_admin_port <= 65535
            or args.research_admin_port == args.port):
        ap.error('Research admin requires a distinct unprivileged loopback port')
    if args.mac_chat_only and (not args.chat_only or args.workers != 1
                               or args.gpu_only or args.interactive_amd2):
        ap.error('--mac-chat-only requires --chat-only --workers 1 and no GPU-only or AMD2 option')
    windows_options = (args.windows_chat_cert, args.windows_chat_key_file, args.windows_chat_ready_file)
    if args.windows_hybrid and (args.mac_chat_only or args.chat_only or not all(windows_options)):
        ap.error('Windows hybrid requires local research mode and all three Windows enrollment settings')
    if args.windows_approved_manuals and not all(windows_options):
        ap.error('Approved Windows manuals require all three Windows enrollment options')
    if any(windows_options):
        if not all(windows_options) or not (args.mac_chat_only or args.windows_hybrid):
            ap.error('Windows enrollment requires Mac-only chat or explicit hybrid mode and all three Windows settings')
        try:
            WINDOWS_CHAT_CLIENT = WindowsChatClient(*windows_options)
        except (OSError, ValueError):
            ap.error('Windows chat enrollment cannot be loaded')
        if args.windows_hybrid:
            RESEARCH_WORKERS['windows'] = WINDOWS_CHAT
            WORKER_LOCKS.setdefault(WINDOWS_CHAT,threading.RLock())
    try:
        sampling = SamplingProfile(args.sampling_temperature, args.sampling_top_k,
                                   args.sampling_top_p, args.sampling_min_p, args.sampling_seed,
                                   args.reasoning_effort)
    except ValueError as error:
        ap.error(str(error))
    if not (0 <= args.gpu_percent <= 100 and 1 <= args.workers <= 4):
        ap.error('Invalid GPU percentage or worker count')
    try:
        manual_index = resolve_index_selection(args.manual_index_revision)
    except (ValueError, OSError, sqlite3.Error, RetrievalUnavailable):
        ap.error('Staged manual index unavailable')
    init_db(args.db)
    engine = Engine(args.db,args.secret,args.gpu_percent,args.knowledge_file,
                    gpu_only=args.gpu_only,interactive_amd2=args.interactive_amd2,
                    sampling_profile=sampling, manual_index=manual_index, mac_chat_only=args.mac_chat_only,
                    windows_approved_manuals=args.windows_approved_manuals,windows_hybrid=args.windows_hybrid)
    engine.chat_only = args.chat_only
    for _ in range(args.workers):
        threading.Thread(target=engine.worker_loop, daemon=True).start()
    threading.Thread(target=engine.dispatch_loop, daemon=True).start()
    if not args.chat_only:
        threading.Thread(target=role_thread, args=('learn',engine.research_loop), daemon=True).start()
        threading.Thread(target=role_thread, args=('learn',engine.continuous_loop), daemon=True).start()
        threading.Thread(target=role_thread, args=('learn',engine.continuous_inventory_loop), daemon=True).start()
        threading.Thread(target=role_thread,args=('learn',manual_index_loop,engine.stop,manual_index),daemon=True).start()
    server = http.server.ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    server.engine = engine
    admin_server = None
    admin_thread = None
    try:
        if args.research_admin_port is not None:
            try:
                admin_server = PrivateResearchAdminServer(
                    ('127.0.0.1', args.research_admin_port), PrivateResearchAdminHandler)
            except OSError:
                print('Private research admin listener unavailable; public chat remains active',
                      file=sys.stderr, flush=True)
            else:
                admin_server.engine = engine
                admin_thread = threading.Thread(target=admin_server.serve_forever, daemon=True)
                admin_thread.start()
                print('Private signed research admin listening on loopback', flush=True)
        print('Sirus AI INPUT listening on 127.0.0.1:%s' % args.port, flush=True)
        server.serve_forever(poll_interval=0.5)
    finally:
        engine.stop.set()
        if admin_server is not None:
            if admin_thread is not None and admin_thread.is_alive():
                admin_server.shutdown()
                admin_thread.join(timeout=2)
            admin_server.server_close()
        server.server_close()


if __name__ == '__main__':
    main()
