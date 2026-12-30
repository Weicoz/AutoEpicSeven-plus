"""Read-only checks for the capture lease and both profiles on one trusted backend.

Only the backend takes the same lifecycle lock as ProcessManager.start().
Its live status is required even when the best-effort progress table is empty.
Progress and launch logs are independent vetoes, never proof of idleness.
"""

import http.client
import json
import math
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta

import psutil

_PROFILES = ("global_cn", "aes")
_STATES = {"running", "waiting", "error", "stopped", "completed"}


def _alive(pid, created):
    try:
        process = psutil.Process(pid)
        if abs(process.create_time() - created) >= 0.01:
            return None  # Reused pid: attribution is uncertain.
        return process.is_running()
    except psutil.NoSuchProcess:
        return False


def _unchanged(directory, since, now):
    day = since.date()
    while day <= now.date():
        for prefix in ("global", "aes"):
            try:
                info = (directory / f"{day}_{prefix}.txt").stat()
            except FileNotFoundError:
                continue
            if info.st_mtime_ns >= int(since.timestamp() * 1e9):
                return False
        day += timedelta(days=1)
    return True


def _progress(directory, acquired, alive):
    uri = (directory / "runtime-events.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as db:
        rows = db.execute(
            "SELECT config_name, state, pid, process_created, updated_at FROM progress "
            "WHERE config_name COLLATE NOCASE IN (?, ?)", _PROFILES
        ).fetchall()
    seen = set()
    for name, state, pid, created, updated in rows:
        if (name not in _PROFILES or name in seen or state not in _STATES
                or type(pid) is not int or pid < 1 or not math.isfinite(created)
                or not math.isfinite(updated) or not 0 < created <= updated < acquired.timestamp()
                or alive(pid, created) is not False):
            return None
        seen.add(name)
    return tuple(sorted(rows))


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous status")
    return result


def _idle(name, serial):
    """Only POST /v1/status on the configured loopback listener. Never log its inputs."""
    port = os.getenv("AES_CONTROL_PORT", "")
    token = os.getenv("AES_CONTROL_TOKEN", "")
    if (name not in _PROFILES or not re.fullmatch("[1-9][0-9]{0,4}", port)
            or int(port) > 65535 or not re.fullmatch("[0-9a-f]{64}", token)):
        return False
    body = json.dumps({"config": name, "serial": serial}).encode()
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    with closing(http.client.HTTPConnection("127.0.0.1", int(port), timeout=0.12)) as client:
        client.request("POST", "/v1/status", body, headers)
        with client.getresponse() as response:
            if (response.status != 200 or response.getheader("Content-Type") != "application/json"
                    or response.getheader("Transfer-Encoding") is not None):
                return False
            data = response.read(2049)
            if len(data) > 2048 or response.getheader("Content-Length") != str(len(data)):
                return False
            return json.loads(data.decode(), object_pairs_hook=_unique) == {"state": "idle", "device": "free"}


class CaptureStatus:
    """One instance per acquisition. No positive result is cached across checks."""

    def __init__(self, directory, serial, acquired):
        self.directory = directory
        self.serial = serial
        self.acquired = acquired
        self._baseline = None
        self._denied = False

    def check(self, lease, binding):
        if self._denied:
            return False
        self._denied = True
        start = time.monotonic()

        def check_both():
            acquired = self.acquired
            if (not isinstance(acquired, datetime) or acquired.utcoffset() is None
                    or not self.serial or binding() is not True):
                return False
            now = datetime.now(acquired.tzinfo)
            if now < acquired:
                return False
            rows = _progress(self.directory, acquired, _alive)
            if rows is None or self._baseline is not None and self._baseline != rows:
                return False
            for name in _PROFILES:
                if lease() is not True or _idle(name, self.serial) is not True:
                    return False
            if (not _unchanged(self.directory, acquired, datetime.now(acquired.tzinfo))
                    or _progress(self.directory, acquired, _alive) != rows or binding() is not True):
                return False
            self._baseline = rows
            return True

        if permitted(lease, check_both) and 0 <= time.monotonic() - start < 0.30:
            self._denied = False
            return True
        return False


def permitted(lease, target_stopped):
    """Both probes must return explicit booleans. Re-check the lease after I/O."""
    try:
        return lease() is True and target_stopped() is True and lease() is True
    except (OSError, psutil.Error, sqlite3.Error, ValueError, TypeError, KeyError, OverflowError,
            http.client.HTTPException, RecursionError):
        return False
