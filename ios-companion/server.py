#!/usr/bin/env python3
"""Parallax local-only PWA bridge. No untrusted command execution or remote inference."""
from __future__ import annotations

import argparse
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import re
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from mimetypes import guess_type
from urllib.parse import urlsplit, parse_qs
from monitor import Monitor, MobileDevQueue, validate_phone
from synapse import NodeRegistry, handshake as node_handshake, supervisor_observation

ROOT = Path(__file__).resolve().parent
def detect_repo():
    """Locate installed Seth without taking a path from an untrusted request."""
    explicit = os.environ.get("PARALLAX_NAROTH_REPO") or os.environ.get("SETH_IOS_REPO")
    if explicit:
        return Path(explicit).expanduser().resolve()
    for directory in (Path.home() / "Naroth", ROOT.parent, Path.home() / "Seth-Code", Path.home() / "Seth"):
        if (directory / "native_chat_adapter.py").is_file():
            return directory.resolve()
    return ROOT.parent


REPO = detect_repo()
REPORT_DIR = Path(os.environ.get("PARALLAX_REPORT_DIR",os.environ.get("SETH_IOS_REPORT_DIR", "~/Dropbox/Seth-Bridge"))).expanduser()
PROJECT_FILES = {"anubis": "anubis.json", "scale": "scale.json", "scale-build": "scale-build.json"}
PROJECT_FORMATS = {"anubis": "seth-report-bridge-v1", "scale": "seth-report-bridge-v1", "scale-build": "seth-build-report-v1"}
PROJECT_FIELDS = ("lines", "bytes", "matched_lines", "recognized_lines", "low_address_faults", "native_frame_count", "omitted_events", "reported_exit_code")
METRIC_LOCK = threading.Lock()
METRICS = deque(maxlen=120)
EVENT_LOCK = threading.Lock()
EVENTS = deque(maxlen=80)
EVENT_FINGERPRINTS = {}
EVENT_SEQUENCE = 0
MAX_BODY = 16 * 1024
STARTED = time.monotonic()
VERSION = "0.7.3"
MONITOR = None
DEV_QUEUE = None
DEV_WORKER = None
NODE_REGISTRY = None
STATUS_CACHE_LOCK = threading.Lock()
STATUS_CACHE = {"at": 0, "value": None}
REPORT_CACHE_LOCK = threading.Lock()
REPORT_CACHE = {"at": 0, "projects":None, "diagnostics":None}
ALLOWED_CLIENT_EVENTS = {"visible", "hidden", "online", "offline", "update-check", "update-ready", "update-applied", "slow-link", "app-error"}
CLIENT_EVENTS = deque(maxlen=100)
CLIENT_EVENT_LOCK = threading.Lock()
LAST_CLIENT_EVENT = {}
STATIC = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/style.css": "style.css", "/sw.js": "sw.js", "/manifest.webmanifest": "manifest.webmanifest", "/icon.svg": "icon.svg", "/icon-192.png": "icon-192.png", "/icon-512.png": "icon-512.png", "/update-manifest.json": "update-manifest.json"}
CPU_LOCK = threading.Lock()
CPU_PREV = None
CHAT_LOCK = threading.Lock()


def token_file():
    return Path(os.environ.get("PARALLAX_TOKEN_FILE",os.environ.get("SETH_IOS_TOKEN_FILE", "~/.config/parallax/token"))).expanduser()


def get_token():
    env = os.environ.get("PARALLAX_TOKEN") or os.environ.get("SETH_IOS_TOKEN")
    if env:
        if len(env) < 24:
            raise ValueError("Parallax pairing token must contain at least 24 characters")
        return env
    path = token_file()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Exclusive creation prevents accidental token rotation during concurrent startup.
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32) + "\n")
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ValueError("token file permissions must be private (0600), and not a symlink")
    value = path.read_text().strip()
    if len(value) < 24:
        raise ValueError("stored token is invalid")
    return value


def load_json(path: Path):
    """Only allowlisted, bounded fields from a safe regular-file open."""
    try:
        raw, _ = bounded_document(path)
        safe = {}
        for field in ("state", "version", "installed_baseline", "announced_version", "status",
                      "activated", "success", "passed", "failed", "checked_at", "last_checked"):
            value = raw.get(field)
            if type(value) in (int, float, bool):
                safe[field] = value
            elif type(value) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 _.:-]{0,59}', value):
                safe[field] = value
        return safe or {"present": True}
    except (OSError, ValueError, UnicodeError, TypeError):
        return None


def bounded_document(path: Path, limit=128 * 1024):
    """Open a small, regular file only, refusing symlinks and special files."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("report not a bounded regular file")
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("report exceeds limit")
    document = json.loads(raw)
    if type(document) is not dict:
        raise ValueError("unexpected report type")
    return document, info.st_mtime


def bounded_int(value, max_value=2**31 - 1):
    return value if type(value) is int and 0 <= value <= max_value else None


def project_summary(project, folder=None, now=None):
    """Read only selected report bridge fields, never raw log excerpts or paths."""
    if project not in PROJECT_FILES:
        raise ValueError("unknown project")
    folder = REPORT_DIR if folder is None else Path(folder)
    now = time.time() if now is None else now
    try:
        report, modified = bounded_document(folder / PROJECT_FILES[project])
        if report.get("format") != PROJECT_FORMATS[project] or report.get("project") != project:
            raise ValueError("incorrect report identity")
        age = max(0, int(now-modified))
        result = {"present": True, "updated_at": int(modified), "age_seconds": age,
                  "freshness": "recent" if age <= 7200 else "stale"}
        repo = report.get("repository")
        if type(repo) is dict:
            sha = repo.get("head")
            if type(sha) is str and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
                result["revision"] = sha[:10]
        diag = report.get("diagnostics")
        if type(diag) is dict:
            fields = {k: bounded_int(diag[k]) for k in PROJECT_FIELDS if k in diag}
            result["metrics"] = {k:v for k,v in fields.items() if v is not None}
            kinds = diag.get("kinds")
            if type(kinds) is dict:
                allowed = {"error", "exception", "missing_dependency", "signal", "unavailable", "unimplemented", "fatal error", "warning", "note", "linker"}
                result["kinds"] = {k:n for k,v in kinds.items() if k in allowed if (n := bounded_int(v)) is not None}
        code = bounded_int(report.get("reported_exit_code"), 255)
        if code is not None:
            result["metrics"] = {**result.get("metrics", {}), "reported_exit_code": code}
        return result
    except (OSError, ValueError, UnicodeError, TypeError, RecursionError):
        return {"present": False, "freshness": "unavailable"}


def receipt_summary(folder=None, now=None):
    folder = REPORT_DIR if folder is None else Path(folder)
    now = time.time() if now is None else now
    try:
        doc, modified = bounded_document(folder / "mailbox-receipt.json")
        if doc.get("format") != "seth-receipt-v1" or type(doc.get("replies")) is not list:
            raise ValueError("unexpected receipt format")
        statuses = {}
        for entry in doc["replies"][:16]:
            if type(entry) is not dict:
                continue
            status = entry.get("status")
            if status in ("ok", "missing", "unavailable", "received_not_interpreted"):
                statuses[status] = statuses.get(status, 0)+1
        age = max(0, int(now-modified))
        return {"present": True, "updated_at": int(modified), "age_seconds":age,
                "freshness":"recent" if age <= 7200 else "stale",
                "requests":sum(statuses.values()), "statuses":statuses}
    except (OSError, ValueError, UnicodeError, TypeError, RecursionError):
        return {"present": False, "freshness":"unavailable"}


def snapshot_event(source, body, label=None):
    """Track safe changes observed through API polls; no untrusted text is kept."""
    global EVENT_SEQUENCE
    stable = {k:body.get(k) for k in ("present", "state", "status", "version", "installed_baseline", "announced_version", "activated", "success", "passed", "failed", "updated_at", "revision", "metrics", "kinds", "statuses") if k in body}
    digest = hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()
    with EVENT_LOCK:
        previous = EVENT_FINGERPRINTS.get(source)
        if previous == digest:
            return
        EVENT_FINGERPRINTS[source] = digest
        EVENT_SEQUENCE += 1
        kind = "first observed" if previous is None else "changed"
        if body.get("present") is False:
            kind = "unavailable" if previous is not None else "not found"
        EVENTS.appendleft({"id":EVENT_SEQUENCE, "timestamp":int(time.time()), "source":source,
                           "kind":kind, "detail":label or (str(body.get("status") or body.get("state") or body.get("freshness") or "updated")[:50])})


def projects_snapshot():
    projects = {key:project_summary(key) for key in PROJECT_FILES}
    projects["mailbox"] = receipt_summary()
    for name, payload in projects.items():
        snapshot_event("project:"+name, payload, payload.get("freshness"))
    return {"projects":projects, "scope":"Selected local project reports only; not live build or model activity", "time":int(time.time())}


def diagnostics_snapshot():
    home = Path.home()
    records = {"updater":load_json(home / ".local/share/seth-updates/status.json"),
               "verification":load_json(home / ".local/share/seth-updates/verification.json"),
               "activation":load_json(REPO / "collaboration/runtime-activation.json")}
    for name, report in records.items():
        snapshot_event("system:"+name, report or {"present":False})
    return {"scope":"Selected structured summary records only; no raw logs", **records, "time":int(time.time())}


def record_telemetry(cpu, ram, video, stamp):
    with METRIC_LOCK:
        if not METRICS or stamp - METRICS[-1]["time"] >= 2:
            METRICS.append({"time":stamp, "cpu":cpu,
                            "ram":ram.get("percent") if ram else None,
                            "gpu":video.get("percent") if video else None})


def telemetry_history():
    with METRIC_LOCK:
        return {"points":list(METRICS), "scope":"Samples collected only while clients request live overview"}


def monitor_sample(query_gpu=True):
    return cpu_percent(), memory(), gpu() if query_gpu else None


def monitor_reports():
    projects = projects_snapshot()
    diagnostics = diagnostics_snapshot()
    with REPORT_CACHE_LOCK:
        REPORT_CACHE.update(at=time.monotonic(),projects=projects,diagnostics=diagnostics)


def cached_reports():
    with REPORT_CACHE_LOCK:
        fresh = REPORT_CACHE['projects'] is not None and time.monotonic()-REPORT_CACHE['at']<35
        if fresh:
            return REPORT_CACHE['projects'], REPORT_CACHE['diagnostics']
    monitor_reports()
    with REPORT_CACHE_LOCK:
        return REPORT_CACHE['projects'], REPORT_CACHE['diagnostics']


def monitor_events():
    with EVENT_LOCK:
        return list(EVENTS)


def runtime_release_integrity(root=None):
    """Check real release bytes, not merely whether files exist.

    Intentionally cheap: the allowlisted release is only ~120 KB, so hashing
    it requires no GPU query, subprocess, or database I/O. Called by both the
    updater readiness probe and Seth.Main's diagnostic inventory.
    """
    import updater
    root = ROOT if root is None else Path(root)
    try:
        manifest=updater.verify_manifest((root/updater.MANIFEST).read_bytes())
        if manifest['version'] != VERSION:return False
        for name,expected in manifest['files'].items():
            path=root/name
            if path.is_symlink() or not path.is_file() or path.stat().st_size > updater.LIMITS[name]:
                return False
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                return False
        return True
    except (OSError,ValueError,KeyError,TypeError,UnicodeError):
        return False


def readiness_snapshot():
    """Live collector AND authenticated-release integrity must both be healthy.

    This is a local service check, not proof the phone has received an update.
    """
    files_ok = runtime_release_integrity()
    collecting = MONITOR.snapshot()['collection'] if MONITOR is not None else None
    healthy = bool(collecting is not None and collecting.get('healthy'))
    return {'version': VERSION, 'ready': bool(files_ok and healthy),
            'collector': 'healthy' if healthy else 'unavailable',
            'app_shell': 'present' if files_ok else 'incomplete',
            'release_integrity': 'verified' if files_ok else 'failed'}


def live_overview():
    if MONITOR is not None:
        data = MONITOR.snapshot()
        entry = data['sample'] or {'cpu_percent':None,'memory':None,'gpu':None,'time':None}
        collecting = data['collection']
    else:
        # Unit tests or manual embedding without a started background collector.
        cpu, ram, video = monitor_sample()
        entry = {'cpu_percent':cpu,'memory':ram,'gpu':video,'time':int(time.time())}
        collecting = {'mode':'on demand','last_sample_at':entry['time']}
    return {'version':VERSION, 'uptime_seconds':round(time.monotonic()-STARTED),
            **entry, 'chat':cached_chat_status(), 'host':'Seth.main host',
            'device_scope':'Host diagnostics; not iPhone system diagnostics',
            'collection':collecting}


def cached_chat_status():
    with STATUS_CACHE_LOCK:
        if STATUS_CACHE['value'] is not None and time.monotonic()-STATUS_CACHE['at'] < 60:
            return STATUS_CACHE['value']
        value = chat_status()
        STATUS_CACHE.update(at=time.monotonic(),value=value)
        return value


def client_event(name):
    if type(name) is not str or name not in ALLOWED_CLIENT_EVENTS:
        raise ValueError('invalid event')
    now = int(time.time())
    with CLIENT_EVENT_LOCK:
        # No IDs, IPs, messages, user agents, stack traces or fingerprinting details.
        if now-LAST_CLIENT_EVENT.get(name,0) < 10:
            return False
        LAST_CLIENT_EVENT[name] = now
        CLIENT_EVENTS.appendleft({'timestamp':now, 'source':'phone:web', 'kind':name})
    if MONITOR is not None:
        try: MONITOR.append_event('phone:web',name)
        except (OSError, RuntimeError, ValueError): pass
    return True


def cpu_percent():
    global CPU_PREV
    try:
        fields = Path("/proc/stat").read_text().splitlines()[0].split()[1:9]
        values = [int(v) for v in fields]
        total, idle = sum(values), values[3] + values[4]
        with CPU_LOCK:
            prior = CPU_PREV
            CPU_PREV = (total, idle)
        if prior is None or total <= prior[0]:
            return None
        return round(max(0.0, min(100.0, 100 * (1 - (idle-prior[1])/(total-prior[0])))), 1)
    except (OSError, ValueError, IndexError, ZeroDivisionError):
        return None


def memory():
    try:
        data = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, rest = line.split(":", 1)
            if key in {"MemTotal", "MemAvailable"}:
                data[key] = int(rest.strip().split()[0]) * 1024
        total = data["MemTotal"]
        used = total-data["MemAvailable"]
        return {"used_gib": round(used/2**30, 2), "total_gib": round(total/2**30, 2), "percent": round(100*used/total, 1)}
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        return None


def gpu():
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"],
                                capture_output=True, text=True, timeout=2, check=False)
        if result.returncode:
            return None
        fields = result.stdout.splitlines()[0].split(",")
        load, used, total, temp = [int(s.strip()) for s in fields[:4]]
        return {"percent": load, "vram_used_mib": used, "vram_total_mib": total, "temp_c": temp}
    except (OSError, subprocess.TimeoutExpired, IndexError, ValueError):
        return None


def chat_module(name):
    if name not in ("native_chat_adapter", "exploration_chat"):
        return None
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    try:
        return __import__(name)
    except (ImportError, OSError, RuntimeError, SyntaxError):
        return None


def chat_status():
    native = chat_module("native_chat_adapter")
    ollama = chat_module("exploration_chat")
    status = {"native": {"available": False, "model": "seth-native-experimental"},
              "ollama": {"available": False, "model": None}}
    if native:
        try:
            s = native.status()
            status["native"] = {"available": bool(s.get("available")), "model": str(s.get("model", "native"))[:100], "scope": str(s.get("scope", ""))[:160]}
        except Exception:
            pass
    if ollama:
        try:
            s = ollama.status()
            status["ollama"] = {"available": bool(s.get("available")), "model": s.get("model"), "state": s.get("state")}
        except Exception:
            pass
    return status


def respond_chat(req):
    if type(req) is not dict:
        raise ValueError("expected JSON object")
    message = req.get("message")
    mode = req.get("mode", "native")
    history = req.get("history", [])
    if not isinstance(message, str) or not message.strip() or len(message.encode("utf-8")) > 4096:
        raise ValueError("message must be 1 to 4096 UTF-8 bytes")
    if mode not in ("native", "chat", "explore", "challenge"):
        raise ValueError("unknown mode")
    if type(history) is not list or len(history) > 12:
        raise ValueError("invalid history")
    total = len(message.encode("utf-8"))
    for item in history:
        if type(item) is not dict or set(item.keys()) != {"role", "content"} or item["role"] not in ("user", "assistant") or not isinstance(item["content"], str):
            raise ValueError("invalid history entry")
        total += len(item["content"].encode("utf-8"))
        if total > 12288:
            raise ValueError("conversation too large")
    if not CHAT_LOCK.acquire(blocking=False):
        return {"status": "busy", "answer": "Seth is already working on another message.", "engine": "none"}
    try:
        if mode == "native":
            mod = chat_module("native_chat_adapter")
            if mod is None:
                return {"status": "unavailable", "answer": "Native Seth adapter is not installed here.", "engine": "native"}
            raw = mod.reply(message)
            return {"engine": "native", "model": raw.get("model"), "status": raw.get("status", "unknown"), "answer": str(raw.get("answer", ""))[:32000], "verified": False}
        mod = chat_module("exploration_chat")
        if mod is None:
            return {"status": "unavailable", "answer": "The conversational engine is not installed here.", "engine": "ollama"}
        raw = mod.reply(message, history=history, mode=mode)
        return {"engine": "ollama", "model": raw.get("model"), "status": raw.get("status", "unknown"), "answer": str(raw.get("answer", ""))[:32000], "verified": False}
    except Exception:
        return {"status": "error", "answer": "Seth encountered an internal inference error.", "engine": "native" if mode == "native" else "ollama"}
    finally:
        CHAT_LOCK.release()


# Managed releases consist only of the hash-verified allowlist. Operator-owned
# integration settings live outside versioned release folders and survive rollback.
INTEGRATION_FORMAT = 'seth-mobile-integration-v1'
INTEGRATION_KEYS = {'format','main_repo','selfdev_state','waypoint_db','review_requests_enabled'}
INTEGRATION_FILE = Path(os.environ.get('PARALLAX_INTEGRATION_FILE',os.environ.get('SETH_IOS_INTEGRATION_FILE',
                           '~/.config/parallax/integration.json'))).expanduser()

def integration_config():
    if not INTEGRATION_FILE.exists() and not INTEGRATION_FILE.is_symlink():
        return {'state':'not_configured'}
    try:
        if INTEGRATION_FILE.is_symlink():raise ValueError('linked integration config')
        meta=INTEGRATION_FILE.stat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise ValueError('unsafe integration config permissions')
        doc,_=bounded_document(INTEGRATION_FILE,limit=4096)
        if set(doc)!=INTEGRATION_KEYS or doc.get('format')!=INTEGRATION_FORMAT or type(doc.get('review_requests_enabled')) is not bool:
            raise ValueError('invalid integration config schema')
        for key in ('main_repo','selfdev_state','waypoint_db'):
            value=doc.get(key)
            if type(value) is not str or len(value)>1024 or not value.startswith('/') or '\x00' in value:
                raise ValueError('invalid configured path')
            if Path(value).is_symlink():raise ValueError('linked configured path')
        return dict(doc,state='configured')
    except (OSError,ValueError,TypeError,UnicodeError):
        return {'state':'invalid_configuration'}

def operator_paths():
    config=integration_config()
    # Environment variables remain supported for existing installations. The
    # persisted configuration is the default for a managed systemd service.
    if config['state']=='configured':
        return {'repo':Path(os.environ.get('SETH_IOS_REPO',config['main_repo'])).expanduser(),
                'state':Path(os.environ.get('SETH_SELFDEV_STATE',config['selfdev_state'])).expanduser(),
                'db':Path(os.environ.get('SETH_MOBILE_WAYPOINT_DB',config['waypoint_db'])).expanduser(),
                'review':config['review_requests_enabled'],'config':config['state']}
    return {'repo':Path(os.environ.get('SETH_IOS_REPO',str(REPO))).expanduser(),
            'state':Path(os.environ['SETH_SELFDEV_STATE']).expanduser() if os.environ.get('SETH_SELFDEV_STATE') else None,
            'db':Path(os.environ['SETH_MOBILE_WAYPOINT_DB']).expanduser() if os.environ.get('SETH_MOBILE_WAYPOINT_DB') else None,
            'review':False,'config':config['state']}

def integration_preflight():
    paths=operator_paths();source=paths['repo'];state=paths['state'];database=paths['db']
    if paths['config']=='invalid_configuration':return {'state':'invalid_configuration','main':'unavailable','waypoints':'unavailable','review_requests':False}
    def trusted_main(root):
        return bool(root and root.is_dir() and not root.is_symlink() and
                    (root/'topics.py').is_file() and (root/'self_evolve97.py').is_file())
    main='available' if trusted_main(source) else 'main_absent'
    if state is None:controller='unconfigured'
    elif state.is_symlink():controller='invalid_state'
    elif not state.is_dir():controller='state_absent'
    elif (state/'summary.json').is_file() or (state/'last.json').is_file():controller='evidence_present'
    else:controller='no_evidence'
    if database is None:waypoints='unconfigured'
    elif database.is_symlink():waypoints='invalid_path'
    elif main!='available':waypoints='main_unavailable'
    elif not database.parent.is_dir():waypoints='directory_absent'
    else:waypoints='configured'
    return {'state':paths['config'],'main':main,'controller':controller,'waypoints':waypoints,
            'review_requests':bool(paths['review'] and main=='available'),
            'execution':'unavailable_no_trusted_supervisor'}

def configure_integration(main_repo,state,database,allow_review=False):
    paths=(Path(main_repo).expanduser().resolve(strict=True),
           Path(state).expanduser().resolve(strict=True),Path(database).expanduser().absolute())
    if not paths[0].is_dir() or any(not (paths[0]/f).is_file() for f in ('self_evolve97.py','topics.py','waypoints.py')):
        raise ValueError('configured main repository lacks trusted modules')
    if not paths[1].is_dir() or any(x.is_symlink() for x in paths[:2]) or paths[2].is_symlink():
        raise ValueError('invalid state or Waypoint location')
    if not paths[2].parent.is_dir():raise ValueError('Waypoint directory is absent')
    value={'format':INTEGRATION_FORMAT,'main_repo':str(paths[0]),'selfdev_state':str(paths[1]),
           'waypoint_db':str(paths[2]),'review_requests_enabled':bool(allow_review)}
    path=INTEGRATION_FILE
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if path.parent.is_symlink() or (path.exists() and path.is_symlink()):raise ValueError('unsafe integration config path')
    if path.parent.stat().st_mode & 0o077:raise ValueError('integration config directory must be private')
    import tempfile
    with tempfile.NamedTemporaryFile(dir=path.parent,prefix='.integration-',mode='w',delete=False) as stream:
        tmp=Path(stream.name);os.chmod(tmp,0o600)
        json.dump(value,stream,sort_keys=True);stream.write('\n');stream.flush();os.fsync(stream.fileno())
    os.replace(tmp,path)
    return integration_preflight()

# The host is the source of truth. Reading a historic selfdev receipt does not
# run inference or establish that an experiment is currently processing.
SELFDEV_STATUSES = frozenset(('verified_candidate','no_measured_improvement','rejected',
    'infrastructure_unavailable','no_defect_in_approved_probes','experimental_rollback',
    'baseline_regression','candidate_failed','model_unavailable','worker_unavailable',
    'no_eligible_opportunity','no_reproduced_public_defect','no_candidate','budget_exhausted',
    'interrupted','error','paused','regression','target_unfixed'))
OID40 = re.compile(r'[0-9a-f]{40}\Z')
ID32 = re.compile(r'[0-9a-f]{32}\Z')
LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}\Z')

def safe_label(value):
    return value if type(value) is str and LABEL.fullmatch(value) else None

def safe_sha(value):
    return value[:12] if type(value) is str and OID40.fullmatch(value) else None

def self_development_evidence(folder=None,now=None):
    """Strict, historical, sanitized v96/v97 adapter. Not a liveness detector."""
    configured=operator_paths()['state'] if folder is None else Path(folder)
    if configured is None:return {'state':'not_configured','source':'Seth.Main','active':False}
    folder=Path(configured);now=time.time() if now is None else now
    if folder.is_symlink() or not folder.is_dir():
        return {'state':'unavailable','source':'Seth.Main','active':False,'reason':'invalid_state'}
    try:
        summary,summary_stamp=bounded_document(folder/'summary.json',limit=131072)
    except FileNotFoundError:
        summary=None;summary_stamp=None
    except (OSError,ValueError,TypeError,UnicodeError,RecursionError):
        return {'state':'unavailable','source':'Seth.Main','active':False,'reason':'malformed_summary'}
    if summary is not None and summary.get('format')=='seth-development-status-v2':
        try:
            if (type(summary.get('cycles')) is not int or not 0<=summary['cycles']<=8 or
                type(summary.get('verified')) is not int or not 0<=summary['verified']<=summary['cycles'] or
                type(summary.get('statuses')) is not list or len(summary['statuses'])!=summary['cycles'] or
                any(type(x) is not str or x not in SELFDEV_STATUSES for x in summary['statuses']) or
                summary.get('backend') not in ('mutation','ollama') or
                type(summary.get('production_activated')) is not bool or
                type(summary.get('source_advanced')) is not bool or
                not OID40.fullmatch(summary.get('experimental_head',''))):
                raise ValueError('unsupported summary')
            doc,stamp=bounded_document(folder/'last.json',limit=131072)
            if doc.get('policy')!='selfdev-v2-review-only' or doc.get('status') not in SELFDEV_STATUSES:
                raise ValueError('unexpected v97 receipt')
            ident=doc.get('id');finish=doc.get('finished_at')
            if not (type(ident) is str and ID32.fullmatch(ident) and type(finish) is int and finish>0 and finish<=now+120):
                raise ValueError('invalid v97 identity')
            status=doc['status']
            if (summary['statuses'] and summary['statuses'][-1]!=status and
                    # The last receipt can describe a prior session if the newest
                    # session deliberately ran no cycles.
                    summary['cycles']>0):
                return {'state':'inconsistent','source':'self_evolve97','active':False,'reason':'summary_receipt_status_mismatch'}
            result={'state':'historical_receipt','source':'self_evolve97','controller':'v97','active':False,
                'status':status,'backend':summary['backend'],'engine_origin':'deterministic_mutation' if summary['backend']=='mutation' else 'external_ollama',
                'experiment_id':ident,'observed_at':finish,'age_seconds':max(0,int(now-finish)),
                'cycles':summary['cycles'],'verified_cycles':summary['verified'],
                'experimental_head':safe_sha(summary['experimental_head']),
                'source_advanced':summary['source_advanced'],
                'production_activated':False,'last_verified_outcome':status=='verified_candidate'}
            for k in ('baseline','next_baseline','candidate_commit'):
                v=safe_sha(doc.get(k))
                if v:result[k]=v
            for k in ('target','component'):
                v=safe_label(doc.get(k))
                if v:result[k]=v
            cp=doc.get('waypoint_checkpoint')
            if type(cp) is int and 0<cp<2**31:result['waypoint_checkpoint']=cp
            try:
                obs,_=bounded_document(folder/'observation.json',limit=8192)
                if (obs.get('format')=='seth-development-observation-v2' and
                    obs.get('policy')=='selfdev-v2-review-only' and
                    obs.get('status')==status and safe_sha(obs.get('baseline'))==result.get('baseline')):
                    phase=safe_label(obs.get('phase'))
                    if phase:result['phase']=phase
            except (OSError,ValueError,TypeError,UnicodeError):pass
            # active.json is a marker only. Without an independently verified
            # supervisor heartbeat, this MUST NOT imply live inference.
            try:
                marker,when=bounded_document(folder/'active.json',limit=8192)
                if type(marker.get('id')) is str and ID32.fullmatch(marker['id']):
                    result['activity']='unverified_marker' if now-when<=180 else 'stale_marker'
            except (OSError,ValueError,TypeError,UnicodeError):pass
            return result
        except FileNotFoundError:
            # A valid summary can exist without a last receipt for audit-only
            # sessions. Do not manufacture a last experiment identity.
            return {'state':'historical_summary','source':'self_evolve97','controller':'v97',
                'active':False,'backend':summary.get('backend'),
                'cycles':summary['cycles'],'verified_cycles':summary['verified'],
                'observed_at':int(summary_stamp),'age_seconds':max(0,int(now-summary_stamp))}
        except (OSError,ValueError,TypeError,UnicodeError,RecursionError):
            return {'state':'unavailable','source':'self_evolve97','active':False,'reason':'malformed_v97_receipt'}
    if summary is not None and summary.get('format') not in (None,'seth-development-status-v2'):
        return {'state':'unsupported_schema','source':'Seth.Main','active':False}
    try:
        doc,stamp=bounded_document(folder/'last.json',limit=131072)
        if doc.get('policy')!='selfdev-v1-review-only':
            return {'state':'unsupported_schema','source':'Seth.Main','active':False}
        status=doc.get('status')
        if status not in SELFDEV_STATUSES:status='unrecognized'
        result={'state':'historical_receipt','source':'self_develop96','controller':'v96',
                'status':status,'observed_at':int(stamp),'age_seconds':max(0,int(now-stamp)),
                'active':False,'production_activated':False}
        cp=doc.get('waypoint_checkpoint')
        if type(cp) is int and 0<cp<2**31:result['waypoint_checkpoint']=cp
        for k in ('baseline','experimental_head'):
            v=safe_sha(doc.get(k))
            if v:result[k]=v
        return result
    except FileNotFoundError:
        return {'state':'no_evidence','source':'Seth.Main','active':False}
    except (OSError,ValueError,TypeError,UnicodeError,RecursionError):
        return {'state':'unavailable','source':'Seth.Main','active':False,'reason':'malformed_v96_receipt'}


def mobile_waypoint(kind,source_digest,summary):
    """Record compact, stable evidence in the actual Seth.Main topics DB."""
    options=operator_paths();db_path=options['db'];main=options['repo']
    if db_path is None:return {'state':'not_configured'}
    if not (main/'topics.py').is_file() or not (main/'waypoints.py').is_file():
        return {'state':'main_module_unavailable'}
    if not re.fullmatch('[a-f0-9]{64}',source_digest):return {'state':'unavailable'}
    try:
        if str(main) not in sys.path:sys.path.insert(0,str(main))
        import topics
        db=Path(db_path).expanduser()
        topic='Seth.Mobile development'
        topics.create(db,topic)
        # A verified mobile release source is the canonical evidence root.
        # Register it once, avoiding full source reindexing on each poll.
        if str(ROOT.resolve()) not in topics.show(db,topic)['roots']:
            topics.register(db,topic,ROOT)
        # Exclude volatile freshness fields; otherwise re-observing the same
        # experiment would create a different canonical knowledge blob.
        canonical_evidence={k:v for k,v in summary.items() if k not in
                            ('age_seconds','observed_at','activity')}
        body=json.dumps({'format':'seth-mobile-development-checkpoint-v1','kind':kind,
                         'source_sha256':source_digest,'evidence':canonical_evidence},sort_keys=True)
        note_id=topics.note(db,topic,'test',kind+' '+source_digest[:12],body)
        checkpoint=topics.checkpoint(db,topic,'Mobile '+kind+' '+source_digest[:12],
                        'Inspect next verified evidence; do not treat observation as candidate approval')
        # Verify readback from canonical storage before reporting success.
        entry=topics.read_checkpoint(db,checkpoint)
        if note_id not in entry['knowledge']:raise ValueError('checkpoint missing evidence')
        return {'state':'recorded','checkpoint':checkpoint,'knowledge':note_id}
    except (OSError,ValueError,TypeError,ImportError,RuntimeError,AttributeError,sqlite3.Error):
        return {'state':'unavailable'}

def stable_evidence_digest(kind,evidence):
    """Exclude observation age and timestamps unrelated to experiment identity."""
    stable={k:v for k,v in evidence.items() if k not in ('age_seconds','observed_at','activity')}
    return hashlib.sha256(json.dumps({'kind':kind,'evidence':stable},sort_keys=True).encode()).hexdigest()

def process_mobile_dev_task(kind):
    """Read-only tasks plus an inert, owner-authorized review request."""
    if kind=='request_development_review':
        # No trusted local supervisor accepts remote scheduling yet. Recording
        # intent is not authorization to run a model, Docker or commands.
        return {'handoff':'awaiting_host_authorization','executed':False,
                'reason':'trusted_supervisor_not_configured','waypoint':{'state':'not_recorded'}}
    if kind=='inspect_mobile_source':
        import updater
        inspection=updater.inspect_source(ROOT)
        evidence={'version':inspection['version'],'sequence':inspection['sequence'],
                  'integrity':inspection['integrity'],'file_count':len(inspection['files'])}
    elif kind=='observe_self_development':
        evidence=self_development_evidence()
    else:raise ValueError('unsupported task kind')
    digest=stable_evidence_digest(kind,evidence)
    checkpoint=mobile_waypoint(kind,digest,evidence)
    return {'source_sha256':digest,'evidence':evidence,'waypoint':checkpoint,
            'scope':'Read-only verified observation; no candidate generation or activation'}


def run_dev_worker(queue,stop):
    next_cleanup=0
    while not stop.is_set():
        try:
            if time.monotonic()>=next_cleanup:
                queue.prune()
                next_cleanup=time.monotonic()+600
            item=queue.claim()
            if item is None:
                stop.wait(1.0);continue
            try:
                # Check revocation again at dispatch, not merely at HTTP submission.
                if item.get('node_id') and (NODE_REGISTRY is None or not NODE_REGISTRY.active(item['node_id'])):
                    queue.finish(item['request_id'],'failed',{'reason':'origin_node_revoked_or_expired'})
                    continue
                result=process_mobile_dev_task(item['kind'])
                queue.finish(item['request_id'],'awaiting_authorization' if item['kind']=='request_development_review' else 'completed',result)
            except (OSError,ValueError,TypeError,RuntimeError,ImportError,SyntaxError):
                queue.finish(item['request_id'],'failed',{'reason':'trusted observation failed'})
        except (OSError,ValueError,RuntimeError,sqlite3.Error):
            stop.wait(2.0)


def development_snapshot():
    integration=integration_preflight()
    return {'format':'seth-mobile-dev-status-v2','version':VERSION,
            'tasks':DEV_QUEUE.list_recent() if DEV_QUEUE else [],
            'self_development':self_development_evidence(),
            'integration':integration,
            'capabilities':{'task_queue':DEV_QUEUE is not None,
                'read_only_inspection':True,'candidate_execution':False,
                'development_review_request':integration['review_requests'],
                'automatic_model_generation':False,'waypoints_configured':integration['waypoints']=='configured'},
            'observed_at':int(time.time()),'connection':'authenticated_http_not_inference'}

def strict_json(raw):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate JSON key")
            obj[key] = value
        return obj
    def reject_constant(value):
        raise ValueError("non-finite JSON constant")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject_constant)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Seth-iOS/0.7.3"

    def log_message(self, fmt, *args):
        # Never print authorization tokens, URL query strings or message contents.
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def send_bytes(self, code, data, mime, cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), display-capture=()")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, code, obj):
        self.send_bytes(code, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), "application/json; charset=utf-8")

    def authorized(self):
        auth = self.headers.get("Authorization", "")
        expected = "Bearer " + self.server.auth_token
        return len(auth) <= 256 and secrets.compare_digest(auth, expected)

    def safe_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True  # Authorization header is non-simple; browser won't attach it cross-site.
        return origin == "http://" + self.headers.get("Host", "") or origin == "https://" + self.headers.get("Host", "")

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == '/api/healthz':
            # Compatibility gate for v0.4's updater, which verifies this route.
            # It must not accept a release whose collector never started.
            if not readiness_snapshot()['ready']:
                return self.send_json(503, {'status':'starting','version':VERSION})
            return self.send_json(200, {'status':'ok','version':VERSION})
        if path in STATIC:
            file = ROOT / STATIC[path]
            try:
                body = file.read_bytes()
            except OSError:
                return self.send_json(404, {"error": "asset missing"})
            mime = "application/manifest+json" if path.endswith("webmanifest") else guess_type(file.name)[0] or "application/octet-stream"
            cache = "no-store" if path in ("/", "/index.html", "/sw.js", "/app.js", "/style.css") else "public, max-age=86400"
            return self.send_bytes(200, body, mime, cache)
        if path in ("/api/node/handshake","/api/node/task","/api/node/status","/api/node/history"):
            if parsed.query and path!="/api/node/task":
                return self.send_json(400,{'error':'unexpected_query'})
            if NODE_REGISTRY is None:return self.send_json(503,{'error':'node_registry_unavailable'})
            try:subject=NODE_REGISTRY.authenticate(self.headers.get("Authorization",""))
            except (OSError,sqlite3.Error):
                return self.send_json(503,{'error':'node_registry_unavailable'})
            if subject is None:return self.send_json(401,{'error':'node_credential_required'})
            if path=="/api/node/handshake":
                try:
                    integration=integration_preflight()
                    status=supervisor_observation(operator_paths()['state'])
                    return self.send_json(200,node_handshake(subject,integration,status,VERSION,DEV_QUEUE is not None))
                except (OSError,sqlite3.Error):
                    return self.send_json(503,{'error':'controller_status_unavailable'})
            if path=="/api/node/status":
                snapshot=MONITOR.snapshot() if MONITOR is not None else {}
                sample=snapshot.get('sample') or {}
                memory=sample.get('memory') or {}
                gpu=sample.get('gpu') or {}
                collection=snapshot.get('collection') or {}
                return self.send_json(200,{'format':'parallax-native-status-v1',
                    'bridge_version':VERSION,'observed_at':int(time.time()),
                    'sample_at':sample.get('time'),'collector_healthy':collection.get('healthy',False),
                    'cpu_percent':sample.get('cpu_percent'),'memory_percent':memory.get('percent'),
                    'gpu_percent':gpu.get('percent'),'gpu_measured_at':sample.get('gpu_measured_at'),
                    'scope':'host_only','chat_available':False})
            if not set(subject['scopes']).intersection(('task:observe','task:review')):
                return self.send_json(403,{'error':'node_scope_or_credential_denied'})
            if path=="/api/node/history":
                if DEV_QUEUE is None:return self.send_json(503,{'error':'task_queue_unavailable'})
                try:entries=DEV_QUEUE.node_history(subject['node_id'])
                except (OSError,sqlite3.Error):
                    return self.send_json(503,{'error':'task_queue_unavailable'})
                return self.send_json(200,{'receipts':entries})
            query=parse_qs(parsed.query,keep_blank_values=True)
            if set(query)!={'id'} or len(query['id'])!=1:
                return self.send_json(400,{'error':'invalid_request_id'})
            if DEV_QUEUE is None:return self.send_json(503,{'error':'task_queue_unavailable'})
            try:receipt=DEV_QUEUE.read(query['id'][0],node_id=subject['node_id'])
            except ValueError:return self.send_json(400,{'error':'invalid_request_id'})
            except (OSError,sqlite3.Error):
                return self.send_json(503,{'error':'task_queue_unavailable'})
            return self.send_json(200,receipt) if receipt else self.send_json(404,{'error':'receipt_not_found'})
        if path not in ("/api/overview", "/api/diagnostics", "/api/version", "/api/projects", "/api/events", "/api/telemetry", "/api/snapshot", "/api/update", "/api/phone", "/api/readiness", "/api/self-audit", "/api/dev/status", "/api/dev/task"):
            return self.send_json(404, {"error": "not found"})
        if not self.authorized():
            return self.send_json(401, {"error": "pairing token required"})
        if path == "/api/dev/status":
            try:return self.send_json(200,development_snapshot())
            except (OSError,sqlite3.Error):return self.send_json(503,{'error':'development state unavailable'})
        if path == "/api/dev/task":
            if DEV_QUEUE is None:return self.send_json(503, {'error':'host task queue unavailable'})
            values=parse_qs(parsed.query)
            if set(values)!={'id'} or len(values['id'])!=1:
                return self.send_json(400,{'error':'invalid task ID'})
            try:entry=DEV_QUEUE.read(values['id'][0])
            except ValueError:return self.send_json(400,{'error':'invalid task ID'})
            except (OSError,sqlite3.Error):return self.send_json(503,{'error':'development state unavailable'})
            return self.send_json(200,entry) if entry else self.send_json(404,{'error':'not found'})
        if path == "/api/readiness":
            readiness = readiness_snapshot()
            return self.send_json(200 if readiness["ready"] else 503, readiness)
        if path == "/api/self-audit":
            # A read-only, authenticated source checkpoint for Seth.Main and
            # the local owner. Never exposes files, tokens, paths, or tests.
            import updater
            try:
                report=updater.inspect_source(ROOT)
                report['runtime']=readiness_snapshot()
            except (OSError,ValueError,SyntaxError,RuntimeError):
                return self.send_json(503,{'format':'seth-ios-source-inspection-v1',
                                           'version':VERSION,'integrity':'failed'})
            return self.send_json(200,report)
        if path == "/api/version":
            return self.send_json(200, {"version": VERSION, "build": "parallax-v0.7.3", "update_channel":"GitHub via local updater"})
        if path == "/api/overview":
            return self.send_json(200, live_overview())
        if path == "/api/telemetry":
            query = parse_qs(parsed.query)
            hours = query.get('hours',['24'])[0]
            if hours not in ('1','3','6','12','24'):
                return self.send_json(400, {'error':'unsupported range'})
            return self.send_json(200, MONITOR.history(int(hours)) if MONITOR else telemetry_history())
        if path == "/api/phone":
            return self.send_json(200, MONITOR.phone_status() if MONITOR else {"present":False})
        if path == "/api/projects":
            return self.send_json(200, cached_reports()[0])
        if path == "/api/diagnostics":
            return self.send_json(200, cached_reports()[1])
        if path == "/api/update":
            return self.send_json(200, {'installed':VERSION,'deployment':load_json(Path.home()/'.local/share/parallax/updates/status.json'),
                            'auto_update':'systemd timer (if installed)', 'app_shell':'service worker (on open)'})
        if path == '/api/snapshot':
            overview = live_overview()
            projects, diagnostics = cached_reports()
            telemetry = MONITOR.history(1) if MONITOR else telemetry_history()
            with EVENT_LOCK:
                recent = list(EVENTS)
            return self.send_json(200, {'overview':overview,'diagnostics':diagnostics,'projects':projects,
                                       'telemetry':telemetry,'events':{'events':recent[:30]},
                                       'update':{'installed':VERSION,'deployment':load_json(Path.home()/'.local/share/seth-ios/updates/status.json')},
                                       'phone':MONITOR.phone_status() if MONITOR else {'present':False},
                                       'time':int(time.time())})
        with EVENT_LOCK:
            recent = list(EVENTS)
        with CLIENT_EVENT_LOCK:
            clients = list(CLIENT_EVENTS)
        stored = MONITOR.recent_events(30) if MONITOR else []
        return self.send_json(200, {"events":(clients+recent+stored)[:60],
              "scope":"Recent structured observations; no messages, private paths or sensitive phone data"})

    def do_POST(self):
        # A rejected request may leave unread bytes; never parse them as a new
        # request on this connection. Reject ambiguous message framing.
        self.close_connection = True
        if self.headers.get_all("Transfer-Encoding") or len(self.headers.get_all("Content-Length",[])) != 1:
            return self.send_json(400,{"error":"invalid_message_framing"})
        parsed = urlsplit(self.path)
        path = parsed.path
        if path.startswith("/api/node/") and parsed.query:
            return self.send_json(400,{"error":"unexpected_query"})
        if path not in ("/api/chat", "/api/client-event", "/api/phone-sample", "/api/phone-clear", "/api/phone-consent", "/api/dev/task", "/api/dev/cancel", "/api/node/enroll", "/api/node/revoke", "/api/node/task", "/api/node/cancel", "/api/node/pairing-grant", "/api/node/pair", "/api/node/logout"):
            return self.send_json(404, {"error": "not found"})
        if not self.safe_origin():
            return self.send_json(403,{"error":"origin_not_authorized"})
        if path in ("/api/node/task","/api/node/cancel","/api/node/pair","/api/node/logout"):
            if NODE_REGISTRY is None:return self.send_json(503,{'error':'node_registry_unavailable'})
        elif not self.authorized():
            return self.send_json(403, {"error": "not authorized"})
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return self.send_json(415, {"error": "expected JSON"})
        try:
            n = int(self.headers.get("Content-Length", "-1"))
            if not 0 < n <= MAX_BODY:
                return self.send_json(413, {"error": "request too large"})
            body = self.rfile.read(n)
            if len(body)!=n:raise ValueError("truncated body")
            req = strict_json(body)
            if path == "/api/node/pairing-grant":
                if NODE_REGISTRY is None:return self.send_json(503,{'error':'node_registry_unavailable'})
                if n>512 or type(req) is not dict or set(req)!={'label','scopes'}:
                    raise ValueError('invalid pairing grant')
                try:grant=NODE_REGISTRY.pairing_grant(req['label'],req['scopes'],
                            review_allowed=integration_preflight()['review_requests'])
                except PermissionError:return self.send_json(403,{'error':'review_enrollment_disabled'})
                except OverflowError:return self.send_json(429,{'error':'pairing_limit_reached'})
                return self.send_json(201,grant)
            if path == "/api/node/pair":
                if n>256 or type(req) is not dict or set(req)!={'pairing_code'}:
                    raise ValueError('invalid pairing')
                try:issued=NODE_REGISTRY.redeem_pairing(req['pairing_code'],
                            review_allowed=integration_preflight()['review_requests'])
                except PermissionError:return self.send_json(403,{'error':'pairing_denied'})
                except OverflowError:return self.send_json(429,{'error':'node_limit_reached'})
                return self.send_json(201,issued) if issued else self.send_json(403,{'error':'pairing_denied'})
            if path == "/api/node/logout":
                if req!={}:raise ValueError('invalid logout')
                subject=NODE_REGISTRY.authenticate(self.headers.get("Authorization",""))
                if subject is None:return self.send_json(401,{'error':'node_credential_required'})
                return self.send_json(200,{'revoked':NODE_REGISTRY.revoke(subject['node_id'])})
            if path == "/api/node/enroll":
                if NODE_REGISTRY is None:return self.send_json(503,{'error':'node_registry_unavailable'})
                if n>512 or type(req) is not dict or set(req)!={'label','scopes'}:
                    raise ValueError('invalid enrollment')
                try:issued=NODE_REGISTRY.issue(req['label'],req['scopes'],
                                               review_allowed=integration_preflight()['review_requests'])
                except PermissionError:return self.send_json(403,{'error':'review_enrollment_disabled'})
                except OverflowError:return self.send_json(429,{'error':'node_limit_reached'})
                return self.send_json(201,issued)
            if path == "/api/node/revoke":
                if NODE_REGISTRY is None:return self.send_json(503,{'error':'node_registry_unavailable'})
                if n>256 or type(req) is not dict or set(req)!={'node_id'}:
                    raise ValueError('invalid revocation')
                return self.send_json(200,{'revoked':NODE_REGISTRY.revoke(req['node_id'])})
            if path == "/api/node/cancel":
                if n>256 or type(req) is not dict or set(req)!={'request_id'}:
                    raise ValueError('invalid node cancellation')
                bearer=self.headers.get('Authorization','')
                subject=NODE_REGISTRY.authenticate(bearer,required='task:observe')
                if subject is None:subject=NODE_REGISTRY.authenticate(bearer,required='task:review')
                if subject is None:return self.send_json(403,{'error':'node_scope_or_credential_denied'})
                if DEV_QUEUE is None:return self.send_json(503,{'error':'task_queue_unavailable'})
                result=DEV_QUEUE.cancel(req['request_id'],node_id=subject['node_id'])
                return self.send_json(200,result) if result else self.send_json(404,{'error':'receipt_not_found'})
            if path == "/api/node/task":
                if n>512 or type(req) is not dict or set(req)!={'request_id','kind'}:
                    raise ValueError('invalid node task')
                kind=req['kind']
                if kind not in ('inspect_mobile_source','observe_self_development','request_development_review'):
                    raise ValueError('unsupported node task')
                scope='task:review' if kind=='request_development_review' else 'task:observe'
                subject=NODE_REGISTRY.authenticate(self.headers.get('Authorization',''),required=scope)
                if subject is None:return self.send_json(403,{'error':'node_scope_or_credential_denied'})
                if kind=='request_development_review' and not integration_preflight()['review_requests']:
                    return self.send_json(403,{'error':'host_review_requests_disabled'})
                if DEV_QUEUE is None:return self.send_json(503,{'error':'task_queue_unavailable'})
                try:result=DEV_QUEUE.submit(req['request_id'],kind,node_id=subject['node_id'])
                except OverflowError:return self.send_json(429,{'error':'task_queue_full'})
                return self.send_json(202,result)
            if path == "/api/dev/task":
                if type(req) is not dict or set(req)!={'request_id','kind'}:
                    raise ValueError('invalid task payload')
                if DEV_QUEUE is None:return self.send_json(503,{'error':'host task queue unavailable'})
                if req['kind']=='request_development_review' and not integration_preflight()['review_requests']:
                    return self.send_json(403,{'error':'host development review requests are disabled'})
                try:result=DEV_QUEUE.submit(req['request_id'],req['kind'])
                except OverflowError:return self.send_json(429,{'error':'task queue full'})
                return self.send_json(202,result)
            if path == "/api/dev/cancel":
                if type(req) is not dict or set(req)!={'request_id'}:
                    raise ValueError('invalid cancel payload')
                if DEV_QUEUE is None:return self.send_json(503,{'error':'host task queue unavailable'})
                entry=DEV_QUEUE.cancel(req['request_id'])
                return self.send_json(200,entry) if entry else self.send_json(404,{'error':'not found'})
            if path == "/api/phone-sample":
                if n > 2048 or MONITOR is None:
                    return self.send_json(413 if n > 2048 else 503, {"error":"phone telemetry not accepted"})
                validate_phone(req)
                accepted = MONITOR.phone_record(req)
                if accepted is None:
                    return self.send_json(409, {"error":"phone sharing is disabled on Seth.main"})
                result = {"status":"accepted" if accepted else "throttled"}
            elif path == "/api/phone-consent":
                if type(req) is not dict or set(req) != {"enabled"} or type(req["enabled"]) is not bool or MONITOR is None:
                    raise ValueError("invalid phone consent")
                MONITOR.phone_consent(req["enabled"])
                result = {"status":"enabled" if req["enabled"] else "disabled"}
            elif path == "/api/phone-clear":
                if req != {"confirm":True} or MONITOR is None:
                    raise ValueError("invalid clear request")
                MONITOR.phone_clear()
                result = {"status":"cleared"}
            elif path == "/api/client-event":
                if type(req) is not dict or set(req) != {'event'}:
                    raise ValueError('invalid event body')
                client_event(req['event'])
                result = {'status':'accepted'}
            else:
                result = respond_chat(req)
        except (ValueError, UnicodeError, TypeError, RecursionError):
            return self.send_json(400, {"error": "invalid request"})
        except (OSError,sqlite3.Error):
            return self.send_json(503, {"error": "development state unavailable"})
        self.send_json(200, result)


def main(argv=None):
    global MONITOR, DEV_QUEUE, DEV_WORKER, NODE_REGISTRY, REPO
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1", help="Default loopback-only; use an authenticated HTTPS reverse proxy for iPhone")
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--integration-status", action="store_true", help="Read-only local integration preflight")
    ap.add_argument("--configure-integration", action="store_true", help="Owner-only: save trusted host paths")
    ap.add_argument("--main-source",type=Path)
    ap.add_argument("--selfdev-state",type=Path)
    ap.add_argument("--waypoint-db",type=Path)
    ap.add_argument("--allow-review-requests",action="store_true",help="Record owner review intent; never executes code")
    args = ap.parse_args(argv)
    if args.configure_integration:
        if not all((args.main_source,args.selfdev_state,args.waypoint_db)):
            ap.error('configuration requires --main-source, --selfdev-state and --waypoint-db')
        try:result=configure_integration(args.main_source,args.selfdev_state,args.waypoint_db,args.allow_review_requests)
        except (OSError,ValueError) as exc:ap.error(str(exc))
        print(json.dumps(result,sort_keys=True));return 0
    if args.integration_status:
        print(json.dumps(integration_preflight(),sort_keys=True));return 0
    # This is a host-owned local decision. Phone requests cannot change it.
    REPO=operator_paths()['repo']
    if not 1024 <= args.port <= 65535:
        ap.error("port must be 1024-65535")
    token = get_token()
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        ap.error('The companion must bind to loopback; use private HTTPS reverse proxy for iPhone access')
    state_dir = Path(os.environ.get('PARALLAX_STATE_DIR',os.environ.get('SETH_IOS_STATE_DIR','~/.local/share/parallax/state'))).expanduser()
    MONITOR = Monitor(state_dir, monitor_sample, monitor_reports, monitor_events)
    MONITOR.start()
    DEV_QUEUE = MobileDevQueue(MONITOR)
    NODE_REGISTRY = NodeRegistry(MONITOR)
    DEV_WORKER = threading.Event()
    dev_thread = threading.Thread(target=run_dev_worker,args=(DEV_QUEUE,DEV_WORKER),
                                  daemon=True,name='seth-mobile-observer')
    dev_thread.start()
    with ThreadingHTTPServer((args.host, args.port), Handler) as httpd:
        httpd.auth_token = token
        print(f"Parallax v{VERSION}: http://{args.host}:{args.port}/", flush=True)
        print("Pair locally with: cat ~/.config/parallax/token (never share it publicly)", flush=True)
        try:
            httpd.serve_forever(poll_interval=0.5)
        finally:
            DEV_WORKER.set()
            dev_thread.join(timeout=3)
            MONITOR.stop()


if __name__ == "__main__":
    main()
