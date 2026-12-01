"""Parallax Synapse v1: scoped node enrollment and honest Naroth observations.

No code execution, generic shell, model invocation or production promotion is exposed.
Node secrets are random, hashed at rest, bounded in time and never logged.
SQLite storage is the pre-existing private Parallax monitor database.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

SCOPES = frozenset(("status:read", "task:observe", "task:review"))
NODE_ID = re.compile(r"[0-9a-f]{32}\Z")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}\Z")
HEX_SHA = re.compile(r"[0-9a-f]{40}\Z")
SUPERVISOR_FORMAT = "seth-development-supervisor-v1"
PROTOCOL = "parallax-naroth-node-v1"
TOKEN_TTL_SECONDS = 14 * 86400
PAIR_TTL_SECONDS = 300
PAIR_CODE = re.compile(r"pxp1_[A-Za-z0-9_-]{43}\Z")
FRESH_SECONDS = 10


class NodeRegistry:
    def __init__(self, monitor):
        self.monitor = monitor
        with self.monitor._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS parallax_nodes (
                node_id TEXT PRIMARY KEY,
                token_sha256 TEXT NOT NULL UNIQUE,
                label TEXT NOT NULL,
                scopes TEXT NOT NULL,
                issued_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                revoked_at INTEGER
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS parallax_pairing_grants (
                code_sha256 TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                scopes TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            )""")

    @staticmethod
    def _digest(token):
        return hashlib.sha256(token.encode("ascii")).hexdigest()

    @staticmethod
    def _validate_enrollment(label, scopes, review_allowed):
        if type(label) is not str or not LABEL.fullmatch(label):
            raise ValueError("invalid node label")
        if type(scopes) is not list or not scopes or len(scopes) > 3 \
                or len(set(map(str, scopes))) != len(scopes) \
                or any(type(s) is not str or s not in SCOPES for s in scopes):
            raise ValueError("invalid node scopes")
        if "status:read" not in scopes:
            raise ValueError("status:read is required for node recovery")
        if "task:review" in scopes and not review_allowed:
            raise PermissionError("owner review enrollment disabled")
    def _issue_locked(self, db, label, scopes, now):
        token = "px1_" + secrets.token_urlsafe(32)
        node_id = secrets.token_hex(16)
        db.execute("DELETE FROM parallax_nodes WHERE expires_at<? OR "
                   "(revoked_at IS NOT NULL AND revoked_at<?)",
                   (now-30*86400,now-30*86400))
        active = db.execute("SELECT COUNT(*) FROM parallax_nodes "
                            "WHERE revoked_at IS NULL AND expires_at>?", (now,)).fetchone()[0]
        if active >= 8:
            raise OverflowError("node enrollment limit")
        db.execute("INSERT INTO parallax_nodes "
                   "(node_id,token_sha256,label,scopes,issued_at,expires_at) VALUES (?,?,?,?,?,?)",
                   (node_id,self._digest(token),label,json.dumps(sorted(scopes)),now,now+TOKEN_TTL_SECONDS))
        return {"format":PROTOCOL,"node_id":node_id,"token":token,
                "scopes":sorted(scopes),"expires_at":now+TOKEN_TTL_SECONDS}

    def issue(self, label, scopes, review_allowed=False, now=None):
        self._validate_enrollment(label, scopes, review_allowed)
        now = int(time.time() if now is None else now)
        with self.monitor._db() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._issue_locked(db, label, scopes, now)

    def pairing_grant(self, label, scopes, review_allowed=False, now=None):
        """Owner creates an opaque 256-bit, five-minute, single-use grant."""
        self._validate_enrollment(label, scopes, review_allowed)
        now = int(time.time() if now is None else now)
        code = "pxp1_" + secrets.token_urlsafe(32)
        with self.monitor._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM parallax_pairing_grants WHERE expires_at<=?", (now,))
            if db.execute("SELECT COUNT(*) FROM parallax_pairing_grants").fetchone()[0] >= 8:
                raise OverflowError("pending pairing limit")
            db.execute("INSERT INTO parallax_pairing_grants VALUES (?,?,?,?)",
                       (self._digest(code), label, json.dumps(sorted(scopes)), now+PAIR_TTL_SECONDS))
        return {"pairing_code":code,"expires_at":now+PAIR_TTL_SECONDS}

    def redeem_pairing(self, code, review_allowed=False, now=None):
        """Consume and issue atomically; racing requests cannot enroll twice."""
        if type(code) is not str or not PAIR_CODE.fullmatch(code):
            return None
        now = int(time.time() if now is None else now)
        with self.monitor._db() as db:
            db.execute("BEGIN IMMEDIATE")
            digest = self._digest(code)
            row = db.execute("SELECT label,scopes FROM parallax_pairing_grants "
                             "WHERE code_sha256=? AND expires_at>?", (digest,now)).fetchone()
            if row is None:
                return None
            scopes = json.loads(row[1])
            self._validate_enrollment(row[0], scopes, review_allowed)
            issued = self._issue_locked(db, row[0], scopes, now)
            db.execute("DELETE FROM parallax_pairing_grants WHERE code_sha256=?", (digest,))
            return issued

    def authenticate(self, authorization, required="status:read", now=None):
        if type(authorization) is not str or len(authorization) > 180 \
                or not authorization.startswith("Bearer px1_"):
            return None
        token = authorization[7:]
        if len(token) < 30 or len(token) > 100:
            return None
        try:
            digest = self._digest(token)
        except (UnicodeEncodeError, ValueError):
            return None
        now = int(time.time() if now is None else now)
        with self.monitor._db() as db:
            row = db.execute("SELECT node_id,scopes,expires_at FROM parallax_nodes "
                             "WHERE token_sha256=? AND revoked_at IS NULL AND expires_at>?",
                             (digest,now)).fetchone()
        if not row:
            return None
        scopes = json.loads(row[1])
        if required not in scopes:
            return None
        return {"node_id":row[0],"scopes":scopes,"expires_at":row[2]}

    def active(self, node_id, now=None):
        if type(node_id) is not str or not NODE_ID.fullmatch(node_id):
            return False
        now = int(time.time() if now is None else now)
        with self.monitor._db() as db:
            row = db.execute("SELECT 1 FROM parallax_nodes "
                             "WHERE node_id=? AND revoked_at IS NULL AND expires_at>?",
                             (node_id,now)).fetchone()
        return bool(row)

    def revoke(self, node_id, now=None):
        if type(node_id) is not str or not NODE_ID.fullmatch(node_id):
            raise ValueError("invalid node identifier")
        now = int(time.time() if now is None else now)
        with self.monitor._db() as db:
            cur = db.execute("UPDATE parallax_nodes SET revoked_at=? "
                             "WHERE node_id=? AND revoked_at IS NULL",(now,node_id))
        return cur.rowcount == 1


def supervisor_observation(state_dir, now=None):
    """Only a fresh, private, correctly typed supervisor heartbeat is observable.

    Source timestamps alone cannot authenticate an OS process or model inference.
    No path, raw field, prompt or log content is returned.
    """
    if state_dir is None:
        return {"state":"not_configured","reason":"no_supervisor_state"}
    folder = Path(state_dir)
    file = folder / "supervisor-status.json"
    if folder.is_symlink() or not folder.is_dir() or file.is_symlink():
        return {"state":"unavailable","reason":"unsafe_or_missing_state"}
    try:
        fd = os.open(file, os.O_RDONLY | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_NONBLOCK",0))
        with os.fdopen(fd,"rb") as source:
            meta = os.fstat(source.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() \
                    or meta.st_mode & 0o077 or meta.st_size > 4096:
                return {"state":"unavailable","reason":"unsafe_heartbeat"}
            raw = source.read(4097)
        if len(raw)>4096:
            return {"state":"unavailable","reason":"oversized_heartbeat"}
        record = json.loads(raw)
    except (OSError,ValueError,TypeError,UnicodeError):
        return {"state":"unavailable","reason":"missing_or_invalid_heartbeat"}
    if type(record) is not dict or record.get("format") != SUPERVISOR_FORMAT \
            or type(record.get("observed_at")) is not int \
            or record.get("backend") != "mutation" \
            or record.get("production_activated") is not False:
        return {"state":"unavailable","reason":"unsupported_supervisor_schema"}
    now = int(time.time() if now is None else now)
    age = now-record["observed_at"]
    if age < -2:
        return {"state":"unavailable","reason":"future_heartbeat"}
    if age > FRESH_SECONDS:
        return {"state":"stale","reason":"expired_heartbeat","age_seconds":age}
    phase = record.get("phase")
    if phase not in ("idle","observing","session_running","completed","paused",
                     "awaiting_review","blocked"):
        return {"state":"unavailable","reason":"unknown_supervisor_phase"}
    candidate = record.get("source_commit")
    return {"state":"recent_heartbeat","phase":phase,"age_seconds":max(0,age),
            "child_observed":record.get("child_observed") is True,
            "controller_running":phase=="session_running" and record.get("child_observed") is True,
            "backend":"deterministic_mutation","native_model_inference":False,
            "source_commit":candidate if type(candidate) is str and HEX_SHA.fullmatch(candidate) else None,
            "job_correlation":"unavailable_in_supervisor_v1",
            "liveness_scope":"recent_status_file_not_process_attestation"}


def handshake(subject, integration, supervisor, bridge_version, queue_present):
    scopes = subject["scopes"]
    return {"format":PROTOCOL,"protocol_version":1,
            "node":{"node_id":subject["node_id"],"scopes":scopes,
                    "expires_at":subject["expires_at"]},
            "bridge":{"state":"reachable_authenticated","version":bridge_version},
            "naroth":{"source":"owner_configured_local_repository",
                      "state":integration.get("main","unavailable"),
                      "supervisor":supervisor},
            "capabilities":{
                "host_status":True,
                "read_only_observation":bool(queue_present and "task:observe" in scopes),
                "development_review_intent":bool(queue_present and "task:review" in scopes
                                                    and integration.get("review_requests") is True),
                "development_execution":False,
                "release_approval":False,
                "native_model_inference":False},
            "production_release_authority":"owner_only"}
