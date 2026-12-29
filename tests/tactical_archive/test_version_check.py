"""Read-only scheduler guard exercised with detached progress rows."""

import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from dev_tools.tactical_archive import version_check as checks
from dev_tools.tactical_archive.version_check import CaptureStatus, permitted


class RecorderAuthority(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.start = self.now - timedelta(minutes=1)
        self.log = Path.cwd() / "log"
        self.lease = Mock(return_value=True)
        self.alive = Mock(return_value=False)

        self.binding = Mock(return_value=True)

    @staticmethod
    def database(rows, connect=sqlite3.connect):
        db = connect(":memory:")
        db.execute("CREATE TABLE progress(config_name,state,pid,process_created,updated_at)")
        db.executemany("INSERT INTO progress VALUES (?,?,?,?,?)", rows)
        return db

    def check(self, rows, changed=False, *, replies=None, second=None, probe=None):
        idle = {"device": "free", "state": "idle"}
        replies = iter([idle, idle] if replies is None else replies)

        def reply():
            item = next(replies)
            if isinstance(item, Exception):
                raise item
            data = item if isinstance(item, bytes) else json.dumps(item).encode()
            response = BytesIO(data)
            response.status = 200
            response.getheader = {"Content-Length": str(len(data)), "Content-Type": "application/json"}.get
            return response

        def connect(*args, **kwargs):
            self.assertTrue(args[0].endswith("?mode=ro"))
            return self.database(next(snapshots))

        snapshots = iter([rows, rows if second is None else second])
        self.queried = []
        with (patch("sqlite3.connect", side_effect=connect),
              patch.object(checks, "_alive", self.alive),
              patch.object(checks.os, "getenv", side_effect={"AES_CONTROL_PORT": "1234",
                                                             "AES_CONTROL_TOKEN": "a" * 64}.get),
              patch.object(checks.http.client, "HTTPConnection") as client,
              patch.object(Path, "stat", side_effect=None if changed else FileNotFoundError) as stat):
            stat.return_value.st_mtime_ns = int(self.now.timestamp() * 1e9)
            client.return_value.getresponse.side_effect = reply
            probe = probe or CaptureStatus(self.log, "offline", self.start)
            ok = probe.check(self.lease, self.binding)
            for call in client.call_args_list:
                self.assertEqual(call.args, ("127.0.0.1", 1234))
            for call in client.return_value.request.call_args_list:
                self.assertEqual(call.args[:2], ("POST", "/v1/status"))
                body = json.loads(call.args[2])
                self.assertEqual(set(body), {"config", "serial"})
                self.assertEqual(body["serial"], "offline")
                self.queried.append(body["config"])
            return ok

    def test_only_target_profiles(self):
        with patch("psutil.process_iter", side_effect=AssertionError("unexpected enumeration")):
            self.assertTrue(self.check([("offline", "running", 9, 1, 2), ("web", "running", 8, 1, 2)]))
            self.assertEqual(self.queried, ["global_cn", "aes"])
            self.alive.assert_not_called()
            self.assertTrue(self.check([("global_cn", "waiting", 1, 2, 3), ("aes", "stopped", 2, 3, 4)]))
            self.assertEqual([call.args for call in self.alive.call_args_list], [(1, 2), (2, 3)] * 2)

    def test_lease_lost_or_not_confirmed(self):
        for answers in ([False], [True, False], [None], [True, None], [True, True, False],
                        [True, True, True, False]):
            self.lease.side_effect = answers
            self.assertFalse(self.check([]))
        for value in (None, 1, False):
            self.assertFalse(permitted(lambda: True, Mock(return_value=value)))
        self.assertFalse(permitted(lambda: True, Mock(side_effect=sqlite3.OperationalError)))
        self.lease.side_effect = None
        self.assertFalse(self.check([], probe=CaptureStatus(self.log, "offline", None)))
        self.assertFalse(self.check([], probe=CaptureStatus(self.log, "offline", self.now + timedelta(hours=1))))
        with patch.object(checks.os, "getenv", return_value=""), patch.object(checks.http.client, "HTTPConnection") as client:
            self.assertFalse(checks._idle("global_cn", "offline"))
            client.assert_not_called()
        self.binding.side_effect = [True, False]
        self.assertFalse(self.check([]))

    def test_active_unknown_or_new_target(self):
        for profile in ("global_cn", "aes"):
            for state in ("running", "waiting", "completed"):
                self.alive.return_value = True
                self.assertFalse(self.check([(profile, state, 1, 2, 3)]))
            self.alive.return_value = False
            for row in (("unknown", 1, 2, 3), ("running", None, 2, 3),
                        ("running", 1, 2, self.now.timestamp()), ("waiting", 1, None, 3)):
                self.assertFalse(self.check([(profile, *row)]))
            self.alive.side_effect = PermissionError
            self.assertFalse(self.check([(profile, "running", 1, 2, 3)]))
            self.alive.side_effect = None
        self.assertFalse(self.check([], changed=True))
        # Manager.start holds the lifecycle lock until the child is alive.
        # The progress publisher need not have run yet.
        free = {"state": "idle", "device": "free"}
        for refused in ({"state": "running", "device": "target"}, {"state": "starting"},
                        {"state": "idle", "device": "busy"}, {"state": "idle", "device": "unknown"},
                        {"state": "idle"}, {"state": "idle", "device": "free", "mode": "one_shot"},
                        b'{"state":"running","state":"idle","device":"free"}', b"{}", b"?", TimeoutError()):
            for replies in ([refused], [free, refused]):
                self.assertFalse(self.check([], replies=replies))
        prior = [("global_cn", "stopped", 1, 2, 3)]
        self.assertFalse(self.check(prior, second=[]))
        probe = CaptureStatus(self.log, "offline", self.start)
        self.assertTrue(self.check(prior, probe=probe))
        self.assertFalse(self.check(prior, probe=probe, replies=[free, TimeoutError()]))
        self.assertFalse(self.check(prior, probe=probe))
        self.assertEqual(self.queried, [])
