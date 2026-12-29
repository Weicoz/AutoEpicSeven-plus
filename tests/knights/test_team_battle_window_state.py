"""Unit tests for PR-5a: Knights team battle 240-min reminder option and gvg_window_state.json v1."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from tasks.knights.team_battle_status import (
    GVG_WINDOW_STATE_SCHEMA_VERSION,
    GVG_WINDOW_STATE_SOURCE,
    KnightsTeamBattleStatusMixin,
    TeamBattleCrestStatus,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CST = timezone(timedelta(hours=8))


class _DummyTeamBattle(KnightsTeamBattleStatusMixin):
    def __init__(self, state_path: Path):
        self.config = SimpleNamespace(
            stored=SimpleNamespace(TeamBattle=SimpleNamespace(value="")),
            KnightsTeamBattle_Reminder=False,
            KnightsTeamBattle_ReminderLeadMinutes=240,
            KnightsTeamBattle_ReminderLastEnd="",
            Error_OnePushConfig="",
        )
        self._gvg_window_state_path = state_path
        self._team_battle_next_delay_target = None


class TeamBattleWindowStateTests(unittest.TestCase):
    def test_reminder_lead_minutes_240_in_schema_and_i18n(self):
        argument_yaml = yaml.safe_load(
            (REPO_ROOT / "module/config/argument/argument.yaml").read_text(encoding="utf-8")
        )
        lead_yaml = argument_yaml["KnightsTeamBattle"]["ReminderLeadMinutes"]
        self.assertEqual(lead_yaml["value"], 60)
        self.assertIn(240, lead_yaml["option"])

        args_json = json.loads(
            (REPO_ROOT / "module/config/argument/args.json").read_text(encoding="utf-8")
        )
        lead_json = args_json["Knights"]["KnightsTeamBattle"]["ReminderLeadMinutes"]
        self.assertEqual(lead_json["value"], 60)
        self.assertIn(240, lead_json["option"])

        for lang in ("zh-CN", "zh-TW", "en-US", "ja-JP", "es-ES"):
            i18n = json.loads(
                (REPO_ROOT / f"module/config/i18n/{lang}.json").read_text(encoding="utf-8")
            )
            self.assertIn("240", i18n["KnightsTeamBattle"]["ReminderLeadMinutes"])

    def test_active_war_exports_v1_schema_within_and_outside_last_4h(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "gvg_window_state.json"
            dummy = _DummyTeamBattle(state_path)

            # Tue 2026-12-29 08:00+08:00 -> war ends Tue 2026-12-29 11:00+08:00 (180 min left).
            now_within = datetime(2026, 12, 29, 8, 0, 0, tzinfo=CST)
            with patch("tasks.knights.team_battle_status.datetime") as dt_mock:
                dt_mock.now.return_value = now_within
                dummy._update_team_battle_dashboard_counter(
                    TeamBattleCrestStatus(current=3, remain=3, total=3)
                )

            data = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(data["schema_version"], GVG_WINDOW_STATE_SCHEMA_VERSION)
            self.assertEqual(data["updated_at"], "2026-12-29T08:00:00+08:00")
            self.assertTrue(data["active_war"])
            self.assertEqual(data["war_end_at"], "2026-12-29T11:00:00+08:00")
            self.assertEqual(data["remaining_minutes"], 180.0)
            self.assertEqual(data["crests_remain"], 3)
            self.assertEqual(data["crests_total"], 3)
            self.assertTrue(data["within_last_4h"])
            self.assertEqual(data["source"], GVG_WINDOW_STATE_SOURCE)
            self.assertFalse(state_path.with_suffix(".json.tmp").exists())

            # Tue 2026-12-29 06:00+08:00 -> 300 min left, 0 crests remain.
            now_outside = datetime(2026, 12, 29, 6, 0, 0, tzinfo=CST)
            with patch("tasks.knights.team_battle_status.datetime") as dt_mock:
                dt_mock.now.return_value = now_outside
                dummy._update_team_battle_dashboard_counter(
                    TeamBattleCrestStatus(current=0, remain=0, total=3)
                )

            data = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertTrue(data["active_war"])
            self.assertEqual(data["updated_at"], "2026-12-29T06:00:00+08:00")
            self.assertEqual(data["war_end_at"], "2026-12-29T11:00:00+08:00")
            self.assertEqual(data["remaining_minutes"], 300.0)
            self.assertEqual(data["crests_remain"], 0)
            self.assertEqual(data["crests_total"], 3)
            self.assertFalse(data["within_last_4h"])

    def test_inactive_states_export_active_war_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "gvg_window_state.json"
            dummy = _DummyTeamBattle(state_path)

            for action in (
                dummy._update_team_battle_dashboard_locked,
                dummy._update_team_battle_dashboard_not_enough_people,
            ):
                with patch("tasks.knights.team_battle_status.datetime") as dt_mock:
                    dt_mock.now.return_value = datetime(2026, 12, 29, 13, 30, 0, tzinfo=CST)
                    action()
                data = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(data["schema_version"], 1)
                self.assertFalse(data["active_war"])
                self.assertIsNone(data["war_end_at"])
                self.assertIsNone(data["remaining_minutes"])
                self.assertEqual(data["crests_remain"], 0)
                self.assertEqual(data["crests_total"], 3)
                self.assertFalse(data["within_last_4h"])
                self.assertTrue(data["updated_at"].endswith("+08:00"))

            # Valid counter read outside active war schedule (Tue 13:30+08:00).
            with patch("tasks.knights.team_battle_status.datetime") as dt_mock:
                dt_mock.now.return_value = datetime(2026, 12, 29, 13, 30, 0, tzinfo=CST)
                dummy._update_team_battle_dashboard_counter(
                    TeamBattleCrestStatus(current=3, remain=3, total=3)
                )
            data = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertFalse(data["active_war"])
            self.assertIsNone(data["war_end_at"])
            self.assertIsNone(data["remaining_minutes"])
            self.assertEqual(data["crests_remain"], 0)
            self.assertEqual(data["crests_total"], 3)
            self.assertFalse(data["within_last_4h"])

    def test_invalid_ocr_does_not_overwrite_existing_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "gvg_window_state.json"
            sentinel = {"schema_version": 1, "active_war": True, "marker": "keep"}
            state_path.write_text(json.dumps(sentinel), encoding="utf-8")
            dummy = _DummyTeamBattle(state_path)

            dummy._update_team_battle_dashboard_invalid()
            self.assertEqual(json.loads(state_path.read_text(encoding="utf-8")), sentinel)

            dummy._update_team_battle_dashboard_counter(
                TeamBattleCrestStatus(current=3, remain=3, total=34)
            )
            self.assertEqual(json.loads(state_path.read_text(encoding="utf-8")), sentinel)

            self.assertFalse(TeamBattleCrestStatus(current=2, remain=-1, total=3).is_valid())
            self.assertFalse(TeamBattleCrestStatus(current=2, remain=4, total=3).is_valid())

    def test_write_error_logs_warning_and_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "gvg_window_state.json"
            dummy = _DummyTeamBattle(state_path)
            with (
                patch("tasks.knights.team_battle_status._write_json_atomic", side_effect=OSError("disk full")),
                patch("tasks.knights.team_battle_status.logger.warning") as warn_mock,
            ):
                dummy._update_team_battle_dashboard_locked()
            warn_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
