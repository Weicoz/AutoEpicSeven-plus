"""Offline regression tests for sensitive log redaction and runs.jsonl journal."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import module.local_api.server as local_api_server_mod
from module.alas import AzurLaneAutoScript
from module.config.config import TaskDeferred, TaskEnd
from module.exception import GameStuckError, ScriptError
from module.handler.sensitive_info import handle_sensitive_logs
from module.local_api.client import LocalApiClient, LocalApiError
from module.local_api.run_journal import (
    REPO_NAME,
    RUNS_LOG_ENV,
    SCHEMA_VERSION,
    append_run_record,
    redact_sensitive_logs,
    redact_sensitive_text,
)
from module.local_api.server import LocalApiServer
from module.webui.process_manager import ProcessManager

ROOT = Path(__file__).resolve().parents[2]
REQUIRED_SCHEMA_KEYS = frozenset(
    {
        "schema_version",
        "ts",
        "repo",
        "entry",
        "action",
        "branch",
        "duration_ms",
        "exit_code",
        "status",
        "error_code",
        "fault_id",
        "summary",
    }
)


class SensitiveLogsRedactionTests(unittest.TestCase):
    def test_redacts_uids_phones_emails_paths_tokens_and_private_ips(self) -> None:
        jwt_sample = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signatureTokenValue123"
        pem_begin = "-----" + "BEGIN RSA " + "PRIVATE " + "KEY" + "-----"
        pem_end = "-----" + "END RSA " + "PRIVATE " + "KEY" + "-----"
        lines = [
            "UID: 123456789 2026-12-19 19:08:38\n",
            '{"uid": "987654321", "user_id": "acct_887766"}\n',
            "玩家UID：55667788 角色ID='11223344' 账号ID: 99887766\n",
            "OCR watermark UID 667788990 and U1D-12345678\n",
            "联系手机号13812345678 或 +86 139-1234-5678 或 186 1234 5678\n",
            "Notify alice.dev+1@example.com failed\n",
            r"Path C:\Users\alice\AppData\Local\e7.log and /Users/bob/ws/a.py and /home/ubuntu/.ssh/config" + "\n",
            f"Authorization: Bearer {jwt_sample}\n",
            "Proxy https://user1:myPass99@10.0.0.12:7890 api_key=sk-abcdefghijklmnop1234\n",
            '密码："SuperSecret123!" 用户名: "alice_cn" AES_LOCAL_API_TOKEN=tok_secret_value_99\n',
            "LAN 192.168.1.50:5555 CGNAT 100.64.10.2:22669 IPv6 [fe80::1]:8080 fd12:3456:789a::1\n",
            f"{pem_begin}\n",
            "MIIEpAIBAAKCAQEAsecretKeyBodyLineShouldNotLeak1234567890\n",
            f"{pem_end}\n",
        ]

        redacted = handle_sensitive_logs(lines)
        self.assertIsInstance(redacted, list)
        self.assertEqual(len(redacted), len(lines))
        joined = "".join(redacted)

        forbidden_substrings = (
            "123456789",
            "987654321",
            "acct_887766",
            "55667788",
            "11223344",
            "99887766",
            "667788990",
            "12345678",
            "13812345678",
            "139-1234-5678",
            "186 1234 5678",
            "alice.dev+1@example.com",
            r"C:\Users\alice",
            "/Users/bob",
            "/home/ubuntu",
            jwt_sample,
            "user1:myPass99",
            "10.0.0.12",
            "sk-abcdefghijklmnop1234",
            "SuperSecret123!",
            "alice_cn",
            "tok_secret_value_99",
            "192.168.1.50",
            "100.64.10.2",
            "fe80::1",
            "fd12:3456:789a::1",
            "secretKeyBodyLineShouldNotLeak",
        )
        for leaked in forbidden_substrings:
            self.assertNotIn(leaked, joined, f"Sensitive fragment leaked: {leaked!r}")

        # Timestamp after UID is preserved; valid JSON quotes are preserved; line endings preserved.
        self.assertIn("2026-12-19 19:08:38", redacted[0])
        self.assertEqual(json.loads(redacted[1]), {"uid": "[UID_REDACTED]", "user_id": "[UID_REDACTED]"})
        for line in redacted:
            self.assertTrue(line.endswith("\n"))

        # Strictly idempotent on already-redacted logs.
        self.assertEqual(handle_sensitive_logs(redacted), redacted)

    def test_p1_user_paths_unicode_spaces_root_and_cjk_punctuation(self) -> None:
        cases = [
            (r"路径 C:\Users\张三\文档\e7.log，请检查", "路径 <USER_PATH>，请检查"),
            (r"File C:\Users\John Doe\AppData\Local\e7.log。", "File <USER_PATH>。"),
            (r"C:\Users\user\config.json and C:\Users\user-pc\e7.log", "<USER_PATH> and <USER_PATH>"),
            (r"C:\Users\alice and C:\Users\bob\x.txt", "<USER_PATH> and <USER_PATH>"),
            (r"C:\Users\alice in /Users/bob/a.py", "<USER_PATH> in <USER_PATH>"),
            ("/Users/张三/ws/a.py，请检查", "<USER_PATH>，请检查"),
            ("/home/John Doe/.config/a.json", "<USER_PATH>"),
            ("/root/.ssh/id_rsa and /root/ and /root，end", "<USER_PATH> and <USER_PATH> and <USER_PATH>，end"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                got = redact_sensitive_text(raw)
                self.assertEqual(got, expected)
                self.assertEqual(redact_sensitive_text(got), got)

        # Placeholders and non-/root prefixes stay untouched.
        for safe in (
            r"C:\Users\<user>\e7.log",
            r"C:\Users\example\e7.log",
            r"C:\Users\placeholder\e7.log",
            "/Users/<user>/a.py",
            "/home/example/a.py",
            "/rootkit/check",
        ):
            with self.subTest(safe=safe):
                self.assertEqual(redact_sensitive_text(safe), safe)

    def test_p1_pem_unclosed_same_line_multi_block_and_linear_time(self) -> None:
        pem_begin = "-----" + "BEGIN RSA " + "PRIVATE " + "KEY" + "-----"
        pem_end = "-----" + "END RSA " + "PRIVATE " + "KEY" + "-----"

        # Unclosed BEGIN must redact the entire trailing secret body.
        unclosed = f"prefix {pem_begin}\nMIIEpAIBAAKCAQEAsecretBody1\nsecretBody2"
        redacted_unclosed = redact_sensitive_text(unclosed)
        self.assertEqual(redacted_unclosed, "prefix [REDACTED_PRIVATE_KEY]")
        self.assertNotIn("secretBody1", redacted_unclosed)
        self.assertNotIn("secretBody2", redacted_unclosed)

        # Streaming list: END followed by a new BEGIN on the SAME line must redact middle UID and second key body.
        stream = [
            f"{pem_begin}\n",
            "firstSecretBodyLine\n",
            f"{pem_end} UID: 12345678 {pem_begin}inlineSecondSecret\n",
            "secondSecretBodyLine\n",
            f"{pem_end} done\n",
        ]
        cleaned = handle_sensitive_logs(stream)
        joined = "".join(cleaned)
        for leak in ("firstSecretBodyLine", "12345678", "inlineSecondSecret", "secondSecretBodyLine"):
            self.assertNotIn(leak, joined)
        self.assertIn("done\n", cleaned[-1])
        self.assertEqual(handle_sensitive_logs(cleaned), cleaned)

        # Repeated BEGIN (n=2000) must run in linear O(N) time (< 0.15s).
        adversarial = (f"{pem_begin}\n") * 2000
        t0 = time.perf_counter()
        out = redact_sensitive_text(adversarial)
        elapsed = time.perf_counter() - t0
        self.assertEqual(out, "[REDACTED_PRIVATE_KEY]")
        self.assertLess(elapsed, 0.15, f"PEM redaction took too long: {elapsed:.3f}s")

    def test_p1_kv_camelcase_unlimited_prefix_cookie_and_identity_keys(self) -> None:
        raw = (
            'accessToken=tok111 clientSecret: sec222 refreshToken="ref333" '
            'a_b_c_d_e_f_token=deep444 user_name=bob username="bob2" '
            "openid=ox55555 stove_id=887766\n"
            "Cookie: sid=abc; theme=dark; token=xyz\n"
            "Set-Cookie: session=999; Path=/; HttpOnly\n"
        )
        got = redact_sensitive_text(raw)
        for leak in ("tok111", "sec222", "ref333", "deep444", "bob", "bob2", "ox55555", "887766", "sid=abc", "theme=dark", "token=xyz", "session=999", "HttpOnly"):
            self.assertNotIn(leak, got, f"Leaked {leak!r} in {got!r}")
        self.assertEqual(redact_sensitive_text(got), got)

        # Business terms like SecretShop must stay completely untouched.
        for safe in (
            "SecretShop: refresh=12 covenant=2",
            "secret_shop_count=5",
            "secretShopEnabled=true",
        ):
            self.assertEqual(redact_sensitive_text(safe), safe)

    def test_p1_ipv4_mapped_ipv6_and_sentence_ending_ipv4(self) -> None:
        raw = (
            "peer ::ffff:192.168.1.50 and [::ffff:192.168.1.50]:8080 "
            "and Connect to 192.168.1.50. loopback ::ffff:127.0.0.1"
        )
        got = redact_sensitive_text(raw)
        self.assertEqual(
            got,
            "peer [REDACTED_IP] and [REDACTED_IP] and Connect to [REDACTED_IP]. loopback ::ffff:127.0.0.1",
        )
        self.assertEqual(redact_sensitive_text(got), got)
        # 5-segment dotted numbers must not be falsely redacted.
        self.assertEqual(redact_sensitive_text("ver 1.192.168.1.50 or 192.168.1.50.1"), "ver 1.192.168.1.50 or 192.168.1.50.1")

    def test_p2_url_uid_phone_api_keys_bearer_idempotency_and_iterables(self) -> None:
        # P2-6: URL authority excludes ?/# and greedily consumes up to last @.
        self.assertEqual(
            redact_sensitive_text("https://example.com?email=a@b.com"),
            "https://example.com?email=[EMAIL_REDACTED]",
        )
        self.assertEqual(
            redact_sensitive_text("http://u:p@ss@10.0.0.1/api"),
            "http://[REDACTED]@[REDACTED_IP]/api",
        )

        # P2-7: 16-digit UID, UID(...), Chinese space UID, 0086 phone, and currency-key guard.
        uid_phone = redact_sensitive_text(
            "UID 1234567890123456 UID(12345678) 账号ID 88776655 008613812345678 0086-139-1234-5678"
        )
        for leak in ("1234567890123456", "12345678", "88776655", "13812345678", "139-1234-5678"):
            self.assertNotIn(leak, uid_phone)
        self.assertEqual(redact_sensitive_text(uid_phone), uid_phone)
        self.assertEqual(redact_sensitive_text("gold=15012345678 damage: 13812345678"), "gold=15012345678 damage: 13812345678")

        # P2-8: Cloud/GitLab API keys + Bearer [REDACTED] idempotency + generator/set/dict containers.
        cloud_keys = "LTAI5tAbCdEfGhIj1234 AKID1234567890abcdef glpat-abcdefghijklmnop1234"
        redacted_keys = redact_sensitive_text(cloud_keys)
        self.assertEqual(redacted_keys, "[REDACTED_SECRET] [REDACTED_SECRET] [REDACTED_SECRET]")
        self.assertEqual(redact_sensitive_text("Authorization: Bearer [REDACTED]"), "Authorization: Bearer [REDACTED]")
        self.assertEqual(redact_sensitive_text("Bearer [REDACTED]"), "Bearer [REDACTED]")

        gen_out = handle_sensitive_logs(line for line in ["UID: 12345678\n", "ok\n"])
        self.assertEqual(gen_out, ["UID: [UID_REDACTED]\n", "ok\n"])
        set_out = handle_sensitive_logs({"UID: 12345678"})
        self.assertEqual(set_out, {"UID: [UID_REDACTED]"})
        fset_out = handle_sensitive_logs(frozenset({"手机号13812345678"}))
        self.assertEqual(fset_out, frozenset({"手机号[PHONE_REDACTED]"}))
        dict_out = handle_sensitive_logs({"msg": "UID: 12345678"})
        self.assertEqual(dict_out, {"msg": "UID: [UID_REDACTED]"})

    def test_r2_url_redos_long_prefix_cookie_header_and_digest_auth(self) -> None:
        # R2 P1: 'a'*20000 and token='a'*20000 must stay linear (< 0.1s).
        for payload in ("a" * 20000, "token=" + "a" * 20000, ("a_" * 40) + "token=secret_long_prefix_val"):
            t0 = time.perf_counter()
            out = redact_sensitive_text(payload)
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 0.1, f"Redaction too slow ({elapsed:.3f}s) on len={len(payload)}")
            if "secret_long_prefix_val" in payload:
                self.assertNotIn("secret_long_prefix_val", out)
                self.assertEqual(redact_sensitive_text(out), out)

        # R2 P2-2: cookie_header and Authorization: Digest ... response="..."
        raw = (
            "cookie_header=sid=abc; other=def\n"
            'Authorization: Digest username="Mufasa", realm="test", nonce="dcd98b71", response="6629fae49393a05397450978507c4ef1"\n'
            "SHA256 digest mismatch ok\n"
        )
        got = redact_sensitive_text(raw)
        for leak in ("sid=abc", "other=def", "Mufasa", "dcd98b71", "6629fae49393a05397450978507c4ef1"):
            self.assertNotIn(leak, got)
        self.assertIn("Authorization: Digest [REDACTED_TOKEN]\n", got)
        self.assertIn("SHA256 digest mismatch ok\n", got)
        self.assertEqual(redact_sensitive_text(got), got)

    def test_zero_false_positives_on_normal_game_logs(self) -> None:
        safe_lines = [
            "2026-12-19 19:08:38.123 | INFO | Scheduler: Start task `SecretShop`\n",
            "2026-12-19 19:08:39.000 | INFO | SecretShop: refresh=12 covenant=2 mystic=1 skystone=8450\n",
            "2026-12-19 19:08:40.000 | INFO | Episode 13-10 stage_id: 10-10 battle_time=01:25 (00:45:12)\n",
            "2026-12-19 19:08:41.000 | INFO | Hunt Hell repeat=2/74 stamina=150/180 leif=42 gold=12345678\n",
            "2026-12-19 19:08:42.000 | INFO | Hero HP=15382 CP=185420 damage=999999 floor=25 ts=1766142518 ms=1766142518123\n",
            "2026-12-19 19:08:43.000 | INFO | ADB 127.0.0.1:16384 LocalAPI http://[::1]:22670 bind 0.0.0.0\n",
            "2026-12-19 19:08:44.000 | INFO | task_id: 12345678 fault_id: err_001 UUID: 550e8400-e29b-41d4-a716-446655440000\n",
            "2026-12-19 19:08:45.000 | INFO | commit a13812345678f version v0.0.1-plus-20261219 pair 138 12345678\n",
        ]
        self.assertEqual(handle_sensitive_logs(safe_lines), safe_lines)
        # Never match phone numbers split across newlines.
        multiline = "count=138\n1234\n5678\n"
        self.assertEqual(redact_sensitive_text(multiline), multiline)

    def test_backward_compatible_types_and_non_string_items(self) -> None:
        self.assertEqual(handle_sensitive_logs([]), [])
        self.assertIsNone(handle_sensitive_logs(None))
        self.assertEqual(handle_sensitive_logs("UID: 12345678"), "UID: [UID_REDACTED]")
        mixed_list = ["UID: 12345678\n", None, 42, b"raw-bytes"]
        out_list = handle_sensitive_logs(mixed_list)
        self.assertEqual(out_list, ["UID: [UID_REDACTED]\n", None, 42, b"raw-bytes"])
        self.assertEqual(handle_sensitive_logs(out_list), out_list)
        out_tuple = redact_sensitive_logs(("手机号: 13812345678", 7))
        self.assertIsInstance(out_tuple, tuple)
        self.assertEqual(out_tuple, ("手机号: [PHONE_REDACTED]", 7))

    def test_save_error_log_writes_redacted_log_txt(self) -> None:
        from module.logger import error as logger_error

        with tempfile.TemporaryDirectory() as tmpdir:
            src_log = Path(tmpdir) / "runtime.txt"
            src_log.write_text(
                "2026-12-19 19:00:00 | INFO | header\n"
                "════════════════════════════\n"
                "2026-12-19 19:00:01 | INFO | UID: 123456789 手机号13812345678\n"
                r"2026-12-19 19:00:02 | ERROR | C:\Users\alice\secret.txt Bearer secretToken12345"
                + "\n"
                "2026-12-19 19:00:03 | INFO | Hunt Hell repeat=2/74 stamina=150/180\n",
                encoding="utf-8",
            )
            fake_config = SimpleNamespace(Error_SaveError=True)
            fake_device = SimpleNamespace(screenshot_deque=[], screenshot_tracking=[])
            fake_logger = SimpleNamespace(log_file=str(src_log), warning=Mock())
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                with patch.object(logger_error, "logger", fake_logger):
                    logger_error.save_error_log(fake_config, fake_device)
            finally:
                os.chdir(orig_cwd)

            error_logs = list((Path(tmpdir) / "log" / "error").glob("*/log.txt"))
            self.assertEqual(len(error_logs), 1)
            written = error_logs[0].read_text(encoding="utf-8")
            self.assertNotIn("123456789", written)
            self.assertNotIn("13812345678", written)
            self.assertNotIn(r"C:\Users\alice", written)
            self.assertNotIn("secretToken12345", written)
            self.assertIn("Hunt Hell repeat=2/74 stamina=150/180", written)


class RunJournalTests(unittest.TestCase):
    def test_append_run_record_schema_env_override_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "nested" / "runs.jsonl"
            with patch.dict(os.environ, {RUNS_LOG_ENV: str(log_file)}):
                rec = append_run_record(
                    entry="alas.run",
                    action="Arena",
                    duration_ms=1234.6,
                    exit_code=1,
                    status="error",
                    error_code="GameStuckError",
                    fault_id=None,
                    summary=r"failed for UID: 123456789 at C:\Users\alice\e7.log phone=13812345678",
                )
            self.assertIsNotNone(rec)
            assert rec is not None
            self.assertEqual(set(rec.keys()), REQUIRED_SCHEMA_KEYS)
            self.assertEqual(rec["schema_version"], SCHEMA_VERSION)
            self.assertEqual(rec["repo"], REPO_NAME)
            self.assertTrue(rec["ts"].endswith("+08:00"))
            self.assertEqual(rec["duration_ms"], 1235)
            self.assertEqual(rec["exit_code"], 1)
            self.assertEqual(rec["error_code"], "GameStuckError")
            self.assertIsNone(rec["fault_id"])
            self.assertNotIn("123456789", rec["summary"])
            self.assertNotIn(r"C:\Users\alice", rec["summary"])
            self.assertNotIn("13812345678", rec["summary"])

            lines = log_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            parsed = json.loads(lines[0])
            self.assertEqual(parsed, rec)

    def test_rotation_and_fail_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "runs.jsonl"
            for idx in range(6):
                rec = append_run_record(
                    entry="test",
                    action=f"Step{idx}",
                    duration_ms=idx,
                    summary="x" * 120,
                    log_path=log_file,
                    max_bytes=350,
                )
                self.assertIsNotNone(rec)
            rotated = log_file.with_name("runs.jsonl.1")
            self.assertTrue(log_file.is_file())
            self.assertTrue(rotated.is_file())
            # Both files must contain valid JSONL lines.
            for p in (log_file, rotated):
                rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertGreaterEqual(len(rows), 1)

            # Fail-Safe: unwritable directory path must swallow errors and return None.
            bad_dir = Path(tmpdir) / "is_a_directory"
            bad_dir.mkdir()
            self.assertIsNone(
                append_run_record(
                    entry="test",
                    action="FailSafe",
                    duration_ms=5,
                    log_path=bad_dir,
                )
            )

    def test_p1_cross_process_locked_rotation_and_append(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "runs.jsonl"
            worker_code = (
                "import sys; "
                "from module.local_api.run_journal import append_run_record; "
                "tag = sys.argv[1]; path = sys.argv[2]; "
                "results = [append_run_record(entry='mp', action=f'{tag}-{i}', duration_ms=i, "
                "summary='s' * 120, log_path=path, max_bytes=900) for i in range(12)]; "
                "assert all(r is not None for r in results)"
            )
            env = {**os.environ, "PYTHONPATH": str(ROOT)}
            procs = [
                subprocess.Popen(
                    [sys.executable, "-c", worker_code, f"w{idx}", str(log_file)],
                    cwd=str(ROOT),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for idx in range(2)
            ]
            for proc in procs:
                out, err = proc.communicate(timeout=30)
                self.assertEqual(proc.returncode, 0, f"Worker failed: {out}\n{err}")

            rotated = log_file.with_name("runs.jsonl.1")
            self.assertTrue(log_file.is_file())
            self.assertTrue(rotated.is_file())
            for p in (log_file, rotated):
                rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertGreaterEqual(len(rows), 1)
                for row in rows:
                    self.assertEqual(set(row.keys()), REQUIRED_SCHEMA_KEYS)


class AlasAndLocalApiJournalHookTests(unittest.TestCase):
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
        runner.save_error_log = Mock()
        runner.error_postprocess = Mock()
        return runner

    def test_alas_run_hooks_record_ok_deferred_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "runs.jsonl"
            with (
                patch.dict(os.environ, {RUNS_LOG_ENV: str(log_file)}),
                patch("module.alas.logger"),
                patch("module.alas.handle_notify"),
            ):
                runner = self._make_runner()
                runner.sample_ok = Mock(return_value=True)
                self.assertTrue(runner.run("sample_ok"))

                runner.sample_end = Mock(side_effect=TaskEnd)
                self.assertTrue(runner.run("sample_end"))

                runner.sample_defer = Mock(side_effect=TaskDeferred("maintenance"))
                self.assertIsNone(runner.run("sample_defer"))

                runner.sample_stuck = Mock(side_effect=GameStuckError("UID: 99887766 stuck"))
                self.assertFalse(runner.run("sample_stuck"))
                runner.save_error_log.assert_called_once_with()

                runner.sample_script_err = Mock(side_effect=ScriptError("token=mySecretToken999"))
                with self.assertRaises(SystemExit) as ctx:
                    runner.run("sample_script_err")
                self.assertEqual(ctx.exception.code, 1)

            rows = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 5)
            self.assertEqual(
                [(r["action"], r["status"], r["exit_code"], r["error_code"]) for r in rows],
                [
                    ("SampleOk", "ok", 0, None),
                    ("SampleEnd", "ok", 0, None),
                    ("SampleDefer", "deferred", 0, None),
                    ("SampleStuck", "error", 1, "GameStuckError"),
                    ("SampleScriptErr", "error", 1, "ScriptError"),
                ],
            )
            self.assertNotIn("99887766", rows[3]["summary"])
            self.assertNotIn("mySecretToken999", rows[4]["summary"])
            for row in rows:
                self.assertEqual(set(row.keys()), REQUIRED_SCHEMA_KEYS)
                self.assertEqual(row["entry"], "alas.run")
                self.assertGreaterEqual(row["duration_ms"], 0)

    def test_local_api_journal_skips_healthy_polls_and_logs_mutations_and_errors(self) -> None:
        token = "journal-test-token-0123456789abcdef"
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "runs.jsonl"
            cfg_path = Path(tmpdir) / "e7_global.json"
            sample = json.loads((ROOT / "config" / "template.json").read_text(encoding="utf-8"))
            cfg_path.write_text(json.dumps(sample), encoding="utf-8")

            fake_mgr = SimpleNamespace(alive=False, state=2, current_func="", start=Mock(), stop=Mock())
            server = LocalApiServer(host="127.0.0.1", port=0, token=token)
            server.start()
            client = LocalApiClient(base_url=server.url, token=token)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with (
                    patch.dict(os.environ, {RUNS_LOG_ENV: str(log_file)}),
                    patch.dict(local_api_server_mod._AUTH_DENIAL_STATE, {}, clear=True),
                    patch("module.local_api.server._list_instances", return_value=["e7_global"]),
                    patch("module.local_api.server.filepath_config", return_value=str(cfg_path)),
                    patch.object(ProcessManager, "get_manager", return_value=fake_mgr),
                    patch.dict(ProcessManager._processes, {"e7_global": fake_mgr}, clear=True),
                ):
                    # High-frequency healthy polls should NOT write journal rows.
                    req_ok = urllib.request.Request(
                        f"{server.url}/api/v1/health",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    with opener.open(req_ok) as resp:
                        self.assertEqual(resp.status, 200)
                    _ = client.status(config="e7_global")
                    self.assertFalse(log_file.exists())

                    # Unauthorized health poll (401) MUST write an error row without leaking token.
                    with self.assertRaises(urllib.error.HTTPError) as unauth:
                        opener.open(f"{server.url}/api/v1/health")
                    self.assertEqual(unauth.exception.code, 401)

                    # Mutating action (POST /api/v1/run) and invalid mutation (400) MUST write rows.
                    client.run_task("Episode", config="e7_global")
                    with self.assertRaises(LocalApiError) as bad_req:
                        client.run_task("NoSuchTask", config="e7_global")
                    self.assertEqual(bad_req.exception.status, 400)
            finally:
                client.close()
                server.stop()

            rows = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 3)
            self.assertEqual(
                [(r["entry"], r["action"], r["status"], r["exit_code"], r["error_code"]) for r in rows],
                [
                    ("local_api", "GET /api/v1/health", "error", 1, "HTTP_401"),
                    ("local_api", "POST /api/v1/run", "ok", 0, None),
                    ("local_api", "POST /api/v1/run", "error", 1, "HTTP_400"),
                ],
            )
            for row in rows:
                self.assertNotIn(token, json.dumps(row))
                self.assertEqual(set(row.keys()), REQUIRED_SCHEMA_KEYS)

    def test_p2_local_api_auth_denial_rate_limit_and_aggregation(self) -> None:
        token = "ratelimit-test-token-0123456789abcdef"
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "runs.jsonl"
            server = LocalApiServer(host="127.0.0.1", port=0, token=token)
            server.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with (
                    patch.dict(os.environ, {RUNS_LOG_ENV: str(log_file)}),
                    patch.dict(local_api_server_mod._AUTH_DENIAL_STATE, {}, clear=True),
                    patch.object(local_api_server_mod, "_AUTH_DENIAL_BURST", 2),
                    patch.object(local_api_server_mod, "_AUTH_DENIAL_WINDOW_SEC", 60.0),
                ):
                    for _ in range(7):
                        with self.assertRaises(urllib.error.HTTPError) as err:
                            opener.open(f"{server.url}/api/v1/health")
                        self.assertEqual(err.exception.code, 401)

                    # Force window expiry and trigger one more 401 -> emits aggregated suppressed count.
                    key = ("GET", "/api/v1/health", 401)
                    win_start, emitted, suppressed = local_api_server_mod._AUTH_DENIAL_STATE[key]
                    self.assertEqual((emitted, suppressed), (2, 5))
                    local_api_server_mod._AUTH_DENIAL_STATE[key] = (win_start - 120.0, emitted, suppressed)
                    with self.assertRaises(urllib.error.HTTPError) as err2:
                        opener.open(f"{server.url}/api/v1/health")
                    self.assertEqual(err2.exception.code, 401)

                    # R2 P2-1: Spraying distinct unknown paths must share "<unmatched>" bucket and not evict known keys.
                    for idx in range(10):
                        with self.assertRaises(urllib.error.HTTPError) as err3:
                            opener.open(f"{server.url}/api/v1/unknown-spray-{idx}")
                        self.assertEqual(err3.exception.code, 401)
                    self.assertIn(key, local_api_server_mod._AUTH_DENIAL_STATE)
                    self.assertIn(("GET", "<unmatched>", 401), local_api_server_mod._AUTH_DENIAL_STATE)
                    self.assertEqual(local_api_server_mod._AUTH_DENIAL_STATE[("GET", "<unmatched>", 401)][1:], (2, 8))
            finally:
                server.stop()

            rows = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 5)
            self.assertIn("suppressed=5", rows[2]["summary"])


class AuditR1RedactionRegressionTests(unittest.TestCase):
    def test_authorization_scheme_mixed_slash_path_camel_keys_and_int_phone(self) -> None:
        from module.local_api.run_journal import _PHONE_REDACTED, _sanitize_fault_value

        auth_secret = "secret_tok_987654321"
        auth = "Authorization: CustomScheme " + auth_secret
        got_auth = redact_sensitive_text(auth)
        self.assertNotIn(auth_secret, got_auth)
        self.assertEqual(redact_sensitive_text(got_auth), got_auth)
        self.assertNotIn(
            auth_secret,
            redact_sensitive_text('"Authorization": "CustomScheme ' + auth_secret + '"'),
        )

        mixed_path = r"X:\Users/sample_u/AppData/Local/secret.json"
        got_path = redact_sensitive_text(mixed_path)
        self.assertEqual(got_path, "<USER_PATH>")
        self.assertNotIn("sample_u", got_path)
        self.assertNotIn("secret.json", got_path)
        self.assertEqual(redact_sensitive_text(got_path), got_path)

        sanitized = _sanitize_fault_value(
            {
                "accessToken": "tok_camel_1",
                "playerUid": "uid_camel_2",
                "cookies": "session=camel_3",
                "filePath": r"D:\Users\camel_u\file.json",
                "phoneNumber": "camel_4",
                "homeDir": r"D:\Users\camel_u",
                "ocr_number": 13812345678,
                "gold": 13812345679,
            }
        )
        serialized = json.dumps(sanitized, ensure_ascii=False)
        for leaked in (
            "tok_camel_1",
            "uid_camel_2",
            "camel_3",
            "camel_u",
            "camel_4",
        ):
            self.assertNotIn(leaked, serialized)
        self.assertEqual(sanitized["ocr_number"], _PHONE_REDACTED)
        self.assertEqual(sanitized["gold"], 13812345679)
        self.assertNotIn("13812345678", serialized)


class AuditR2RedactionRegressionTests(unittest.TestCase):
    def test_p1_fault_compact_roots_keep_normal_english_keys(self) -> None:
        from module.local_api.run_journal import _sanitize_fault_value

        normal = {
            "direction": "left",
            "swipe_direction": "right",
            "redirect_count": 3,
            "direct_click": True,
            "profile": "global_cn",
            "telemetry_ms": 120,
            "guide_step": 4,
            "fluid_mode": True,
        }
        self.assertEqual(_sanitize_fault_value(dict(normal)), normal)

        redacted = _sanitize_fault_value(
            {
                "accessToken": "camel_secret_1",
                "playerUid": "camel_secret_2",
                "cookies": "camel_secret_3",
                "filePath": "camel_secret_4",
                "phoneNumber": "camel_secret_5",
                "homeDir": "camel_secret_6",
                "access_token": "camel_secret_7",
                "refreshToken": "camel_secret_8",
                "email": "camel_secret_9",
                "mobile": "camel_secret_10",
                "emailAddress": "camel_secret_11",
                "mobileNumber": "camel_secret_12",
                "emailaddress": "camel_secret_13",
                "mobilephone": "camel_secret_14",
            }
        )
        for key, value in redacted.items():
            self.assertEqual(value, "[REDACTED]", msg=key)
        serialized = json.dumps(redacted, ensure_ascii=False)
        for leaked in (
            "camel_secret_1", "camel_secret_2", "camel_secret_3", "camel_secret_4",
            "camel_secret_5", "camel_secret_6", "camel_secret_7", "camel_secret_8",
            "camel_secret_9", "camel_secret_10", "camel_secret_11", "camel_secret_12",
            "camel_secret_13", "camel_secret_14",
        ):
            self.assertNotIn(leaked, serialized)

    def test_p1_authorization_escaped_quotes_bearer_tail_and_nested_json(self) -> None:
        # 1) JSON escaped quotes must be fully redacted without corrupting JSON.
        raw_quoted = r'{"Authorization": "CustomScheme \"quoted\" tok_999", "status": 200}'
        out_quoted = redact_sensitive_text(raw_quoted)
        self.assertEqual(
            out_quoted, '{"Authorization": "[REDACTED_TOKEN]", "status": 200}'
        )
        self.assertEqual(json.loads(out_quoted)["status"], 200)
        self.assertNotIn("tok_999", out_quoted)
        self.assertEqual(redact_sensitive_text(out_quoted), out_quoted)

        # 2) Bearer with a redacted-looking prefix plus trailing secret must not escape.
        raw_tail = "Authorization: Bearer [REDACTED_TOKEN] extra_secret_999"
        out_tail = redact_sensitive_text(raw_tail)
        self.assertEqual(out_tail, "Authorization: [REDACTED_TOKEN]")
        self.assertNotIn("extra_secret_999", out_tail)
        self.assertEqual(redact_sensitive_text(out_tail), out_tail)

        # 3) Nested JSON object value must stay parseable and keep sibling fields.
        raw_nested = (
            '{"Authorization": {"scheme": "Token", "secret": "TOPSECRET_999"}, "status": 200}'
        )
        out_nested = redact_sensitive_text(raw_nested)
        self.assertEqual(
            json.loads(out_nested),
            {"Authorization": "[REDACTED_TOKEN]", "status": 200},
        )
        self.assertNotIn("TOPSECRET_999", out_nested)
        self.assertEqual(redact_sensitive_text(out_nested), out_nested)

        # Deeper object / quoted strings with braces still stay valid JSON.
        raw_deep = (
            '{"Authorization": {"outer": {"note": "a}b"}, "secret": "DEEP_999"}, "status": 200}'
        )
        out_deep = redact_sensitive_text(raw_deep)
        self.assertEqual(json.loads(out_deep)["status"], 200)
        self.assertNotIn("DEEP_999", out_deep)
        self.assertEqual(redact_sensitive_text(out_deep), out_deep)

    def test_p2_unicode_header_space_and_redacted_marker_idempotence(self) -> None:
        raw = "Authorization\u00a0: Token secret_nbsp_456"
        out = redact_sensitive_text(raw)
        self.assertEqual(out, "Authorization\u00a0: [REDACTED_TOKEN]")
        self.assertNotIn("secret_nbsp_456", out)
        self.assertEqual(redact_sensitive_text(out), out)

        bearer = "Bearer\u00a0secret_nbsp_789"
        out_bearer = redact_sensitive_text(bearer)
        self.assertEqual(out_bearer, "Bearer\u00a0[REDACTED_TOKEN]")
        self.assertEqual(redact_sensitive_text(out_bearer), out_bearer)

        # A redacted marker followed by extra text must not be treated as complete.
        tail = "Authorization: Bearer [REDACTED_TOKEN] trailing_secret_1"
        self.assertNotIn("trailing_secret_1", redact_sensitive_text(tail))


if __name__ == "__main__":
    unittest.main()
