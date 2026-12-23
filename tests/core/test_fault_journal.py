"""Offline regression tests for the structured redacted fault ledger."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from module.alas import AzurLaneAutoScript
from module.config.config import TaskDeferred
from module.exception import GameStuckError, ScriptError
from module.local_api.run_journal import (
    FAULTS_LOG_ENV,
    RUNS_LOG_ENV,
    compute_fault_fingerprint,
    record_fault,
)

REQUIRED_FAULT_KEYS = frozenset(
    {
        "schema_version",
        "fault_id",
        "fingerprint",
        "ts",
        "first_seen",
        "last_seen",
        "occurrences",
        "status",
        "task",
        "error_code",
        "summary",
        "page_state",
        "task_state",
        "snapshot_dir",
        "log_file",
        "repro",
    }
)


class FaultJournalTests(unittest.TestCase):
    def test_record_fault_redacts_deduplicates_and_aggregates(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            runs_file = Path(tmpdir) / "runs.jsonl"
            faults_file = Path(tmpdir) / "faults.jsonl"
            env = {RUNS_LOG_ENV: str(runs_file)}
            secret_summary = (
                "UID: 123456789 phone=13812345678 email=alice@example.com "
                r"path=C:\Users\alice\secret.txt token=abcSecretToken999"
            )
            with patch.dict(os.environ, env):
                first = record_fault(
                    task="Arena",
                    error_code="TaskFailed",
                    summary=secret_summary,
                    page_state={
                        "page": "page_arena_hub",
                        "detail": r"C:\Users\alice\module\arena.py",
                    },
                    task_state={"reason": "settlement_timeout", "clicks": 2},
                    snapshot_dir=r".\log\error\1797784719442",
                    log_file=r"C:\Users\alice\log\2026-12-21_e7.txt",
                    repro="python aesctl.py -c e7_global run arena",
                )
                self.assertIsNotNone(first)
                assert first is not None
                self.assertEqual(set(first.keys()), REQUIRED_FAULT_KEYS)
                self.assertEqual(first["schema_version"], "1.0.0")
                self.assertEqual(len(first["fingerprint"]), 16)
                self.assertEqual(first["fault_id"], f"fault-{first['fingerprint']}")
                self.assertEqual(first["occurrences"], 1)
                self.assertEqual(first["snapshot_dir"], "log/error/1797784719442")
                self.assertNotIn("alice", json.dumps(first, ensure_ascii=False))
                self.assertNotIn("123456789", json.dumps(first, ensure_ascii=False))
                self.assertNotIn("13812345678", json.dumps(first, ensure_ascii=False))
                self.assertNotIn("abcSecretToken999", json.dumps(first, ensure_ascii=False))
                self.assertTrue(faults_file.is_file())

                second = record_fault(
                    task="Arena",
                    error_code="TaskFailed",
                    summary=secret_summary,
                    page_state={
                        "page": "page_arena_hub",
                        "detail": r"C:\Users\alice\module\arena.py",
                    },
                    task_state={"reason": "settlement_timeout", "clicks": 3},
                    snapshot_dir=r".\log\error\1797784719443",
                    log_file=r"C:\Users\alice\log\2026-12-21_e7.txt",
                    repro="python aesctl.py -c e7_global run arena",
                )
                self.assertIsNotNone(second)
                assert second is not None
                self.assertEqual(second["fault_id"], first["fault_id"])
                self.assertEqual(second["fingerprint"], first["fingerprint"])
                self.assertEqual(second["occurrences"], 2)
                self.assertEqual(second["first_seen"], first["first_seen"])
                self.assertEqual(second["snapshot_dir"], "log/error/1797784719443")

                third = record_fault(
                    task="Arena",
                    error_code="TaskFailed",
                    summary="Arena entry failed for a different reason",
                    page_state={"page": "page_arena_hub"},
                )
                self.assertIsNotNone(third)
                assert third is not None
                self.assertNotEqual(third["fingerprint"], first["fingerprint"])
                self.assertEqual(third["occurrences"], 1)

            rows = [
                json.loads(line)
                for line in faults_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(rows), 2)
            self.assertEqual({row["fingerprint"] for row in rows}, {
                first["fingerprint"], third["fingerprint"],
            })
            by_id = {row["fault_id"]: row for row in rows}
            self.assertEqual(by_id[first["fault_id"]]["occurrences"], 2)

    def test_fault_fingerprint_is_stable_and_redacted(self) -> None:
        first = compute_fault_fingerprint(
            task="Combat",
            error_code="GameStuckError",
            summary="UID: 99887766 Wait too long at C:\\Users\\alice\\e7.log",
            page_state={"page": "page_combat"},
        )
        second = compute_fault_fingerprint(
            task="Combat",
            error_code="GameStuckError",
            summary="UID: 11223344 Wait too long at C:\\Users\\alice\\e7.log",
            page_state={"page": "page_combat"},
        )
        self.assertEqual(first, second)
        self.assertRegex(first, r"^[0-9a-f]{16}$")

    def test_structured_sensitive_keys_and_non_user_paths_are_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            faults_file = Path(tmpdir) / "faults.jsonl"
            with patch.dict(os.environ, {FAULTS_LOG_ENV: str(faults_file)}):
                rec = record_fault(
                    task="Arena",
                    error_code="TaskFailed",
                    summary=r"failed at D:\secret\logs\run.txt and /var/lib/private/data",
                    page_state={
                        "page": "page_arena_hub",
                        "uid": "123456789",
                        "phone": "13812345678",
                        "email": "alice@example.com",
                        "token": "abcSecretToken999",
                        "password": "pwValue456",
                        "cookie": "cookieValue789",
                        "nested": {"uid": "55667788"},
                    },
                    task_state={"credential": "topSecretValue", "clicks": 3},
                    snapshot_dir="/opt/secret/error",
                    log_file=r"D:\secret\e7.log",
                )
            self.assertIsNotNone(rec)
            assert rec is not None
            serialized = json.dumps(rec, ensure_ascii=False)
            for secret in (
                "123456789", "13812345678", "alice@example.com",
                "abcSecretToken999", "pwValue456", "cookieValue789",
                "55667788", "topSecretValue", r"D:\secret", "/var/lib",
                "/opt/secret",
            ):
                self.assertNotIn(secret, serialized)
            self.assertEqual(rec["snapshot_dir"], "<HOST_PATH>")
            self.assertEqual(rec["log_file"], "<HOST_PATH>")
            self.assertEqual(rec["page_state"]["page"], "page_arena_hub")
            self.assertEqual(rec["page_state"]["uid"], "[REDACTED]")
            self.assertEqual(rec["task_state"]["clicks"], 3)

    def test_record_fault_env_override_and_fail_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            explicit_file = Path(tmpdir) / "nested" / "custom-faults.jsonl"
            with patch.dict(os.environ, {FAULTS_LOG_ENV: str(explicit_file)}):
                rec = record_fault(
                    task="DataUpdate",
                    error_code="TaskFailed",
                    summary="resource observation incomplete",
                )
            self.assertIsNotNone(rec)
            self.assertTrue(explicit_file.is_file())
            bad_dir = Path(tmpdir) / "faults.jsonl"
            bad_dir.mkdir()
            self.assertIsNone(
                record_fault(
                    task="DataUpdate",
                    error_code="TaskFailed",
                    summary="bad path",
                    log_path=bad_dir,
                )
            )


class AlasFaultHookTests(unittest.TestCase):
    def _make_runner(self) -> AzurLaneAutoScript:
        runner = object.__new__(AzurLaneAutoScript)
        runner.config_name = "offline-test"
        runner.config = SimpleNamespace(
            Error_OnePushConfig="provider: telegram",
            Error_SystemNotification=False,
            task_call=Mock(),
            task_delay=Mock(),
            cross_get=Mock(return_value=None),
        )
        runner.device = SimpleNamespace(
            screenshot=Mock(),
            screenshot_tracking=[],
            package="offline.pkg",
            sleep=Mock(),
        )
        runner.checker = SimpleNamespace(
            check_now=Mock(),
            is_available=Mock(return_value=True),
            wait_until_available=Mock(),
        )
        runner.execution_progress = None
        runner._scheduler_active = False
        runner.idle_window = None
        runner.save_error_log = Mock(return_value="./log/error/1797784719442")
        runner.error_postprocess = Mock()
        return runner

    def test_alas_run_backfills_fault_id_for_task_failed_and_exceptions(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            runs_file = Path(tmpdir) / "runs.jsonl"
            faults_file = Path(tmpdir) / "faults.jsonl"
            with (
                patch.dict(os.environ, {RUNS_LOG_ENV: str(runs_file)}),
                patch("module.alas.logger"),
                patch("module.alas.handle_notify"),
                patch("module.alas.get_current_ui_page", return_value="page_arena_hub"),
            ):
                    runner = self._make_runner()
                    runner.sample_ok = Mock(return_value=True)
                    self.assertTrue(runner.run("sample_ok"))

                    runner.sample_fail = Mock(return_value=False)
                    self.assertFalse(runner.run("sample_fail"))

                    runner.sample_stuck = Mock(
                        side_effect=[
                            GameStuckError("Wait too long UID: 99887766"),
                            GameStuckError("Wait too long UID: 11223344"),
                        ]
                    )
                    self.assertFalse(runner.run("sample_stuck"))
                    self.assertFalse(runner.run("sample_stuck"))

                    runner.sample_script_err = Mock(
                        side_effect=ScriptError(
                            "token=abcSecretToken999 at C:\\Users\\alice\\e7.log"
                        )
                    )
                    with self.assertRaises(SystemExit):
                        runner.run("sample_script_err")

            runs = [
                json.loads(line)
                for line in runs_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            faults = [
                json.loads(line)
                for line in faults_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]

        self.assertEqual(len(runs), 5)
        self.assertIsNone(runs[0]["fault_id"])
        self.assertTrue(runs[1]["fault_id"].startswith("fault-"))
        self.assertEqual(runs[1]["error_code"], "TaskFailed")
        self.assertEqual(runs[2]["fault_id"], runs[3]["fault_id"])
        self.assertEqual(runs[2]["error_code"], "GameStuckError")
        self.assertEqual(runs[4]["error_code"], "ScriptError")
        self.assertTrue(runs[4]["fault_id"].startswith("fault-"))

        by_id = {row["fault_id"]: row for row in faults}
        self.assertEqual(len(faults), 3)
        self.assertEqual(by_id[runs[1]["fault_id"]]["error_code"], "TaskFailed")
        self.assertEqual(by_id[runs[2]["fault_id"]]["error_code"], "GameStuckError")
        self.assertEqual(by_id[runs[2]["fault_id"]]["occurrences"], 2)
        self.assertEqual(by_id[runs[2]["fault_id"]]["page_state"]["page"], "page_arena_hub")
        self.assertEqual(by_id[runs[2]["fault_id"]]["snapshot_dir"], "log/error/1797784719442")
        self.assertEqual(
            by_id[runs[2]["fault_id"]]["repro"],
            "python aesctl.py -c offline-test run SampleStuck",
        )
        self.assertEqual(by_id[runs[4]["fault_id"]]["error_code"], "ScriptError")
        serialized = json.dumps(faults, ensure_ascii=False)
        self.assertNotIn("99887766", serialized)
        self.assertNotIn("11223344", serialized)
        self.assertNotIn("abcSecretToken999", serialized)
        self.assertNotIn("alice", serialized)
        for row in faults:
            self.assertEqual(set(row.keys()), REQUIRED_FAULT_KEYS)

    def test_bounded_consecutive_deferrals_trip_into_single_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            runs_file = Path(tmpdir) / "runs.jsonl"
            faults_file = Path(tmpdir) / "faults.jsonl"
            with (
                patch.dict(os.environ, {RUNS_LOG_ENV: str(runs_file)}),
                patch("module.alas.logger"),
                patch("module.alas.handle_notify"),
            ):
                runner = self._make_runner()
                error = TaskDeferred("Daily observation incomplete: test")
                error.max_consecutive = 2
                runner.sample_defer_limit = Mock(side_effect=[error, error])
                self.assertIsNone(runner.run("sample_defer_limit"))
                self.assertFalse(runner.run("sample_defer_limit"))
            runs = [
                json.loads(line)
                for line in runs_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            faults = [
                json.loads(line)
                for line in faults_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        self.assertEqual([row["status"] for row in runs], ["deferred", "error"])
        self.assertEqual(runs[1]["error_code"], "TaskDeferred")
        self.assertEqual(len(faults), 1)
        self.assertEqual(faults[0]["error_code"], "TaskDeferred")


class AuditR1FaultReopenTests(unittest.TestCase):
    def test_resolved_fault_reopens_as_open_and_archives_resolution_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fault_path = Path(tmpdir) / "faults.jsonl"
            first = record_fault(
                task="Arena",
                error_code="GameTooManyClickError",
                summary="entry retry guard tripped",
                log_path=fault_path,
            )
            self.assertIsNotNone(first)
            assert first is not None
            self.assertEqual(first["status"], "open")

            rows = [
                json.loads(line)
                for line in fault_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            rows[0].update(
                {
                    "status": "resolved",
                    "resolved_at": "2026-12-23T05:14:31+08:00",
                    "resolution_commit": "4520c602",
                    "resolution_summary": "fixed retry guard",
                }
            )
            fault_path.write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                encoding="utf-8",
            )

            reopened = record_fault(
                task="Arena",
                error_code="GameTooManyClickError",
                summary="entry retry guard tripped",
                log_path=fault_path,
            )
            self.assertIsNotNone(reopened)
            assert reopened is not None
            self.assertEqual(reopened["occurrences"], 2)
            self.assertEqual(reopened["status"], "open")
            self.assertEqual(reopened.get("reopened_at"), reopened["last_seen"])
            self.assertNotIn("resolved_at", reopened)
            self.assertNotIn("resolution_commit", reopened)
            self.assertNotIn("resolution_summary", reopened)
            self.assertEqual(
                reopened["resolution_history"][-1]["resolution_commit"], "4520c602"
            )

            again = record_fault(
                task="Arena",
                error_code="GameTooManyClickError",
                summary="entry retry guard tripped",
                log_path=fault_path,
            )
            self.assertIsNotNone(again)
            assert again is not None
            self.assertEqual(again["occurrences"], 3)
            self.assertEqual(again["status"], "open")

    def test_p2_empty_or_null_status_recovers_to_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fault_path = Path(tmpdir) / "faults.jsonl"
            first = record_fault(
                task="Arena",
                error_code="TaskFailed",
                summary="empty status recovery",
                log_path=fault_path,
            )
            self.assertIsNotNone(first)
            for index, broken in enumerate(("", None), start=2):
                rows = [
                    json.loads(line)
                    for line in fault_path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
                rows[0]["status"] = broken
                fault_path.write_text(
                    "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                    encoding="utf-8",
                )
                recovered = record_fault(
                    task="Arena",
                    error_code="TaskFailed",
                    summary="empty status recovery",
                    log_path=fault_path,
                )
                self.assertIsNotNone(recovered)
                assert recovered is not None
                self.assertEqual(recovered["status"], "open")
                self.assertEqual(recovered["occurrences"], index)
