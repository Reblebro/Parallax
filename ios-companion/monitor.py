"""Private, bounded host-side observation loop for Seth.iOS.

Never reads iPhone sensors; never collects prompts, raw logs, paths or credentials.
Sqlite stores CPU/RAM/GPU percentages and a fixed allowlist of event labels.
"""
from __future__ import annotations
from collections import deque
import math
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import stat
import threading
import time

"""Phone schema: bounded, permission-aware, no identifiers or raw sensor streams."""
PHONE_SCHEMA_VERSION = 1
SAMPLE_KEYS = {'schema', 'visible', 'online', 'standalone', 'viewport_w', 'viewport_h',
               'pixel_ratio', 'link_rtt_ms', 'frame_rate_hz', 'storage_used_mib',
               'storage_quota_mib', 'service_worker', 'failures', 'motion_api',
               'battery_api', 'connection_api', 'storage_api', 'camera_api', 'location_api', 'motion_rms', 'motion_samples'}
BOOLEAN_FIELDS = {'visible', 'online', 'standalone', 'service_worker', 'motion_api',
                  'battery_api', 'connection_api', 'storage_api', 'camera_api', 'location_api'}
RANGES = {'viewport_w': (200, 8192), 'viewport_h': (200, 8192),
          'pixel_ratio': (0.5, 8), 'link_rtt_ms': (0, 60000),
          'frame_rate_hz': (0, 240), 'storage_used_mib': (0, 131072),
          'storage_quota_mib': (0, 131072), 'failures': (0, 1000000), 'motion_rms': (0, 50), 'motion_samples': (0, 1000)}


def validate_phone(raw):
    if type(raw) is not dict or set(raw) != SAMPLE_KEYS or type(raw.get('schema')) is not int or raw['schema'] != PHONE_SCHEMA_VERSION:
        raise ValueError('invalid phone diagnostics schema')
    clean = {'schema': PHONE_SCHEMA_VERSION}
    for field in BOOLEAN_FIELDS:
        if type(raw[field]) is not bool:
            raise ValueError('invalid phone boolean')
        clean[field] = raw[field]
    for field, (low, high) in RANGES.items():
        value = raw[field]
        if value is None:
            clean[field] = None
            continue
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError('invalid phone metric')
        clean[field] = round(float(value), 1)
    return clean


def public_summary(data, now=None):
    if not data:
        return {'present':False, 'status':'No opted-in phone measurements received'}
    now = int(time.time() if now is None else now)
    age = max(0, now-int(data['received_at']))
    return {'present':True, 'fresh':age <= 20, 'age_seconds':age,
            'received_at':int(data['received_at']),
            'sample':{key:data[key] for key in SAMPLE_KEYS if key != 'schema'},
            'source':'Visible paired PWA; no phone system telemetry or background sampling guarantee'}


SAMPLE_SECONDS = 2
GPU_SECONDS = 10
REPORT_SECONDS = 30
RETENTION_SECONDS = 7 * 86400
MAX_EVENTS = 2000
MAX_QUERY_POINTS = 240
PHONE_INTERVAL = 5

class Monitor:
    def __init__(self, state_dir, sample, reports, event_snapshot, interval=SAMPLE_SECONDS):
        self.root = Path(state_dir).expanduser()
        self.sample = sample
        self.reports = reports
        self.event_snapshot = event_snapshot
        self.interval = max(2, int(interval))
        self.lock = threading.RLock()
        self.current = None
        self.points = deque(maxlen=120)
        self.stop_event = threading.Event()
        self.thread = None
        self.errors = 0
        self.last_error_at = None
        self.last_success_at = None
        self._last_event_id = 0
        self.started_at = None
        self.phone_lock = threading.RLock()
        self.phone_latest = None

    def _prepare(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.is_symlink() or self.root.stat().st_mode & 0o077:
            raise ValueError('private state directory must be mode 0700 and not a symlink')
        file = self.root / 'telemetry.sqlite3'
        if file.is_symlink():
            raise ValueError('refusing linked telemetry database')
        if file.exists() and (not stat.S_ISREG(file.stat().st_mode) or file.stat().st_mode & 0o077):
            raise ValueError('telemetry database must be a private regular file')
        return file

    @contextmanager
    def _db(self):
        path = self._prepare()
        connection = sqlite3.connect(path, timeout=3)
        os.chmod(path, 0o600)
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA busy_timeout=3000')
        connection.execute('PRAGMA secure_delete=ON')  # Overwrite deleted phone rows where SQLite permits.
        connection.execute('CREATE TABLE IF NOT EXISTS samples (t INTEGER PRIMARY KEY, cpu REAL, ram REAL, gpu REAL)')
        connection.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, t INTEGER, source TEXT, kind TEXT)')
        connection.execute('CREATE TABLE IF NOT EXISTS phone_samples (t INTEGER PRIMARY KEY, data TEXT NOT NULL)')
        connection.execute('CREATE TABLE IF NOT EXISTS phone_settings (name TEXT PRIMARY KEY, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))')
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def start(self):
        if self.thread is not None:
            return
        # Refuse to run without secured storage rather than quietly switching to plaintext logs.
        with self._db() as con:
            for row in con.execute('SELECT t, cpu, ram, gpu FROM samples ORDER BY t DESC LIMIT 120'):
                self.points.appendleft({'time':row[0], 'cpu':row[1], 'ram':row[2], 'gpu':row[3]})
        self.started_at = int(time.time())
        self.thread = threading.Thread(target=self._run, daemon=True, name='seth-ios-monitor')
        self.thread.start()

    def _run(self):
        last_gpu = 0
        last_reports = 0
        cached_gpu = None
        gpu_sample_at = None
        previous_cleanup = 0
        while not self.stop_event.is_set():
            cycle = time.monotonic()
            stamp = int(time.time())
            try:
                read_gpu = cycle - last_gpu >= GPU_SECONDS
                cpu, ram, gpu = self.sample(read_gpu)
                if read_gpu:
                    cached_gpu = gpu
                    last_gpu = cycle
                    gpu_sample_at = stamp if gpu is not None else None
                else:
                    gpu = cached_gpu
                entry = {'time':stamp, 'cpu':cpu, 'ram':ram.get('percent') if ram else None,
                         'gpu':gpu.get('percent') if read_gpu and gpu else None}
                with self._db() as con:
                    con.execute('INSERT OR REPLACE INTO samples(t,cpu,ram,gpu) VALUES (?,?,?,?)',
                                (stamp, entry['cpu'], entry['ram'], entry['gpu']))
                    if cycle - last_reports >= REPORT_SECONDS:
                        self.reports()
                        last_reports = cycle
                        for e in sorted(self.event_snapshot(), key=lambda e:e["id"]):
                            if e['id'] > self._last_event_id:
                                self._last_event_id = max(self._last_event_id, e['id'])
                                # Event bodies, private labels and raw diagnostics are never persisted.
                                con.execute('INSERT INTO events(t,source,kind) VALUES (?,?,?)',
                                            (int(e['timestamp']), str(e['source'])[:64], str(e['kind'])[:30]))
                    if cycle-previous_cleanup >= 600:
                        previous_cleanup = cycle
                        con.execute('DELETE FROM samples WHERE t < ?', (stamp-RETENTION_SECONDS,))
                        con.execute('DELETE FROM events WHERE t < ?', (stamp-RETENTION_SECONDS,))
                        con.execute('DELETE FROM phone_samples WHERE t < ?', (stamp-RETENTION_SECONDS,))
                        con.execute('DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT ?)', (MAX_EVENTS,))
                with self.lock:
                    self.current = {'cpu_percent':cpu, 'memory':ram, 'gpu':gpu, 'time':stamp,
                                    'gpu_measured_at':gpu_sample_at, 'gpu_age_seconds':
                                        max(0,stamp-gpu_sample_at) if gpu_sample_at is not None else None}
                    self.points.append(entry)
                    self.last_success_at = stamp
            except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError):
                with self.lock:
                    self.errors += 1
                    self.last_error_at = int(time.time())
            self.stop_event.wait(max(0.1, self.interval-(time.monotonic()-cycle)))

    def snapshot(self, now=None):
        """Show current observation age, not an old precomputed 'fresh' label.

        A running HTTP server does not imply a functioning collector. The UI and
        updater use this freshness gate to distinguish those states.
        """
        now = int(time.time() if now is None else now)
        with self.lock:
            current = dict(self.current) if self.current else None
            last = self.last_success_at
            if last is None and current is not None:
                last = current['time']
            age = max(0, now-last) if last is not None else None
            alive = bool(self.thread is not None and self.thread.is_alive() and not self.stop_event.is_set())
            healthy = bool(alive and age is not None and age <= max(10, self.interval*4))
            if current is not None:
                measured = current.get('gpu_measured_at')
                current['gpu_age_seconds'] = max(0, now-measured) if measured is not None else None
            return {'sample':current, 'collection':{
                'mode':'host background', 'interval_seconds':self.interval,
                'retention_days':RETENTION_SECONDS//86400,'monitor_started_at':self.started_at,
                'errors':self.errors,'last_error_at':self.last_error_at,
                'last_sample_at':last,'sample_age_seconds':age,
                'thread_alive':alive,'healthy':healthy}}

    def history(self, hours=24):
        hours = max(1,min(24,int(hours)))
        cutoff = int(time.time()) - hours*3600
        # Group by time bucket in sqlite to avoid sending thousands of samples to a small screen.
        seconds = max(10, (hours*3600)//MAX_QUERY_POINTS)
        try:
            with self._db() as con:
                rows = con.execute('SELECT MAX(t),ROUND(AVG(cpu),1),ROUND(AVG(ram),1),ROUND(AVG(gpu),1) '
                    'FROM samples WHERE t>=? GROUP BY CAST(t / ? AS INTEGER) ORDER BY 1 ASC LIMIT ?',
                    (cutoff, seconds, MAX_QUERY_POINTS)).fetchall()
        except (OSError, sqlite3.Error, ValueError):
            rows = []
        return {'points':[dict(time=t,cpu=cpu,ram=ram,gpu=gpu) for t,cpu,ram,gpu in rows],
                'hours':hours, 'interval_seconds':self.interval, 'retention_days':RETENTION_SECONDS//86400,
                'scope':'Host observation continues while the local service runs; never iPhone background execution'}

    def append_event(self, source, kind):
        """Store one prevalidated fixed classification, never arbitrary event text."""
        if source != 'phone:web' or kind not in {
            'visible','hidden','online','offline','update-check',
            'update-ready','update-applied','slow-link','app-error'}:
            raise ValueError('unknown client event')
        try:
            with self._db() as con:
                con.execute('INSERT INTO events(t,source,kind) VALUES (?,?,?)',
                            (int(time.time()), source, kind))
        except (OSError, sqlite3.Error) as exc:
            with self.lock:self.errors += 1
            raise RuntimeError('unable to persist client status event') from exc

    def recent_events(self, limit=40):
        try:
            with self._db() as con:
                rows = con.execute('SELECT t,source,kind FROM events ORDER BY id DESC LIMIT ?',
                                   (max(1,min(80,limit)),)).fetchall()
            return [dict(timestamp=t,source=s,kind=k) for t,s,k in rows]
        except (OSError, sqlite3.Error):
            return []

    def phone_consent(self, enabled):
        """Persist an explicit host-side gate, so late/out-of-order uploads stay revoked."""
        if type(enabled) is not bool:
            raise ValueError('phone consent must be boolean')
        with self.phone_lock:
            with self._db() as con:
                con.execute("INSERT INTO phone_settings(name,enabled) VALUES('phone',?) "
                            "ON CONFLICT(name) DO UPDATE SET enabled=excluded.enabled", (int(enabled),))
        return enabled

    def phone_record(self, data, now=None):
        """Store an explicitly enabled aggregate, throttled to one record/5s."""
        import json
        sample = validate_phone(data)
        stamp = int(time.time() if now is None else now)
        with self.phone_lock:
            with self._db() as con:
                gate = con.execute("SELECT enabled FROM phone_settings WHERE name='phone'").fetchone()
                if not gate or gate[0] != 1:
                    return None  # Host permission revoked. Never re-enable via an upload.
                latest = con.execute('SELECT MAX(t) FROM phone_samples').fetchone()[0]
                if latest is not None and stamp < latest + PHONE_INTERVAL:
                    return False
                con.execute('INSERT OR REPLACE INTO phone_samples(t,data) VALUES(?,?)',
                            (stamp, json.dumps(sample,sort_keys=True,separators=(",",":"))))
            self.phone_latest = dict(received_at=stamp, **sample)
        return True

    def phone_status(self, now=None):
        import json
        with self.phone_lock:
            latest = self.phone_latest
            if latest is None:
                try:
                    with self._db() as con:
                        row = con.execute('SELECT t,data FROM phone_samples ORDER BY t DESC LIMIT 1').fetchone()
                    if row:
                        latest = dict(received_at=row[0],**json.loads(row[1]))
                        self.phone_latest = latest
                except (OSError, sqlite3.Error, ValueError):
                    latest = None
            return public_summary(latest, now=now)

    def phone_clear(self):
        with self.phone_lock:
            with self._db() as con:
                con.execute("INSERT INTO phone_settings(name,enabled) VALUES('phone',0) "
                            "ON CONFLICT(name) DO UPDATE SET enabled=0")
                con.execute('DELETE FROM phone_samples')
            self.phone_latest = None
            # The logical delete is committed before the WAL checkpoint. This
            # also limits lingering deleted phone samples in the SQLite WAL.
            # Other backups/filesystem snapshots are outside this app's reach.
            with self._db() as con:
                busy, _, _ = con.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                if busy:
                    raise RuntimeError('phone rows deleted; database checkpoint is busy')

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=3)


# Task receipts are deliberately not instructions to execute arbitrary code.
# The trusted host processes only enumerated, read-only development observations.
import json as _json
import re as _re
import uuid as _uuid

DEV_KINDS = frozenset(('inspect_mobile_source', 'observe_self_development', 'request_development_review'))
DEV_IDS = _re.compile(r'[0-9a-f]{32}\Z')
DEV_TTL = 24 * 3600

class MobileDevQueue:
    """Durable idempotent requests. The bearer token authenticates the caller;
    request IDs are correlation keys, not device authentication credentials.
    The queue never stores prompts, phone telemetry, or executable commands.
    """
    def __init__(self, monitor):
        self.monitor = monitor
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS mobile_dev_tasks (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, created INTEGER NOT NULL,
                expires INTEGER NOT NULL, state TEXT NOT NULL, finished INTEGER,
                result TEXT, CHECK(length(id)=32))""")
            # Existing owner installations retain their task receipts across this migration.
            columns={r[1] for r in db.execute('PRAGMA table_info(mobile_dev_tasks)')}
            if 'node_id' not in columns:
                db.execute('ALTER TABLE mobile_dev_tasks ADD COLUMN node_id TEXT')
            # A restarted worker must not imply that an abandoned task is running.
            db.execute("UPDATE mobile_dev_tasks SET state='interrupted',finished=? WHERE state='processing'", (int(time.time()),))

    @contextmanager
    def _db(self):
        with self.monitor._db() as db:
            yield db

    @staticmethod
    def clean_id(value):
        if type(value) is not str or not DEV_IDS.fullmatch(value):
            raise ValueError('invalid request ID')
        return value

    @staticmethod
    def row(value):
        if value is None: return None
        rid,kind,created,expires,state,finished,result=value[:7]
        node_id=value[7] if len(value)>7 else None
        parsed=_json.loads(result) if result else None
        return {'request_id':rid,'kind':kind,'created_at':created,'expires_at':expires,
                'state':state,'finished_at':finished,'result':parsed,'node_id':node_id}

    def submit(self,request_id,kind,now=None,node_id=None):
        rid=self.clean_id(request_id)
        if node_id is not None:self.clean_id(node_id)
        if type(kind) is not str or kind not in DEV_KINDS:raise ValueError('unsupported development task')
        now=int(time.time() if now is None else now)
        with self._db() as db:
            # Serialize check-and-insert across concurrent enrolled devices.
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM mobile_dev_tasks WHERE id=?',(rid,)).fetchone()
            if row is not None:
                if row[1]!=kind or row[7]!=node_id:raise ValueError('request ID belongs to a different node or action')
                return dict(self.row(row),duplicate=True)
            if node_id is not None:
                retained=db.execute("SELECT count(*) FROM mobile_dev_tasks WHERE node_id=?", (node_id,)).fetchone()[0]
                if retained>=512:raise OverflowError('node receipt capacity reached')
            count=db.execute("SELECT count(*) FROM mobile_dev_tasks WHERE state IN ('queued','processing')").fetchone()[0]
            if count>=24:raise OverflowError('queue capacity reached')
            db.execute('INSERT INTO mobile_dev_tasks(id,kind,created,expires,state,node_id) VALUES (?,?,?,?,?,?)',
                       (rid,kind,now,now+DEV_TTL,'queued',node_id))
            return dict(self.row(db.execute('SELECT * FROM mobile_dev_tasks WHERE id=?',(rid,)).fetchone()),duplicate=False)

    def read(self,request_id,node_id=None):
        rid=self.clean_id(request_id)
        if node_id is not None:self.clean_id(node_id)
        with self._db() as db:
            if node_id is None:
                row=db.execute('SELECT * FROM mobile_dev_tasks WHERE id=?',(rid,)).fetchone()
            else:
                row=db.execute('SELECT * FROM mobile_dev_tasks WHERE id=? AND node_id=?',(rid,node_id)).fetchone()
            return self.row(row)

    def list_recent(self,limit=8):
        if type(limit) is not int or not 1<=limit<=20:raise ValueError('invalid limit')
        with self._db() as db:
            return [self.row(r) for r in db.execute('SELECT * FROM mobile_dev_tasks ORDER BY created DESC,id DESC LIMIT ?', (limit,))]

    def node_history(self,node_id,limit=20):
        self.clean_id(node_id)
        if type(limit) is not int or not 1<=limit<=20:raise ValueError('invalid limit')
        with self._db() as db:
            return [self.row(r) for r in db.execute(
                'SELECT * FROM mobile_dev_tasks WHERE node_id=? ORDER BY created DESC,id DESC LIMIT ?',
                (node_id,limit))]

    def cancel(self,request_id,node_id=None):
        rid=self.clean_id(request_id)
        if node_id is not None:self.clean_id(node_id)
        with self._db() as db:
            if node_id is None:
                db.execute("UPDATE mobile_dev_tasks SET state='cancelled',finished=? WHERE id=? AND state='queued'",
                           (int(time.time()),rid))
                row=db.execute('SELECT * FROM mobile_dev_tasks WHERE id=?',(rid,)).fetchone()
            else:
                db.execute("UPDATE mobile_dev_tasks SET state='cancelled',finished=? "
                           "WHERE id=? AND node_id=? AND state='queued'",
                           (int(time.time()),rid,node_id))
                row=db.execute('SELECT * FROM mobile_dev_tasks WHERE id=? AND node_id=?',
                               (rid,node_id)).fetchone()
            return self.row(row)

    def claim(self,now=None):
        now=int(time.time() if now is None else now)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE mobile_dev_tasks SET state='expired',finished=? WHERE state='queued' AND expires<=?",(now,now))
            row=db.execute("SELECT * FROM mobile_dev_tasks WHERE state='queued' ORDER BY created,id LIMIT 1").fetchone()
            if row is None:return None
            db.execute("UPDATE mobile_dev_tasks SET state='processing' WHERE id=? AND state='queued'",(row[0],))
            return self.row(db.execute('SELECT * FROM mobile_dev_tasks WHERE id=?',(row[0],)).fetchone())

    def finish(self,request_id,state,result,now=None):
        rid=self.clean_id(request_id)
        if state not in ('completed','failed','awaiting_authorization'):raise ValueError('invalid terminal state')
        if type(result) is not dict or len(_json.dumps(result))>2048:
            raise ValueError('invalid bounded result')
        now=int(time.time() if now is None else now)
        with self._db() as db:
            cursor=db.execute("UPDATE mobile_dev_tasks SET state=?,finished=?,result=? WHERE id=? AND state='processing'",
                              (state,now,_json.dumps(result,sort_keys=True),rid))
            if cursor.rowcount!=1:raise ValueError('task is not actively processing')
            return self.row(db.execute('SELECT * FROM mobile_dev_tasks WHERE id=?',(rid,)).fetchone())

    def prune(self,now=None):
        now=int(time.time() if now is None else now)
        with self._db() as db:
            db.execute("UPDATE mobile_dev_tasks SET state='expired',finished=? WHERE state='queued' AND expires<=?",(now,now))
            # Native receipts outlive the 14-day credential; a late retry cannot
            # recreate a completed operation during the same credential lifetime.
            db.execute("DELETE FROM mobile_dev_tasks WHERE state NOT IN ('queued','processing') "
                       "AND finished < ? AND node_id IS NULL",(now-7*86400,))
            db.execute("DELETE FROM mobile_dev_tasks WHERE state NOT IN ('queued','processing') "
                       "AND finished < ? AND node_id IS NOT NULL",(now-15*86400,))
