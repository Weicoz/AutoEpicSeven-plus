"""Offline regression tests for overseas sub-server reset times (ServerRegion)."""

from __future__ import annotations

import json
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from module.config import server
from module.config.config import AzurLaneConfig, name_to_function
from module.config.config_generated import GeneratedConfig
from module.config.config_updater import ConfigUpdater
from module.config.deep import deep_get
from module.config.utils import (
    LANGUAGES,
    get_server_last_monday_update,
    get_server_last_update,
    get_server_next_monday_update,
    get_server_next_month_update,
    get_server_next_update,
)
from module.local_api.server import _prepare_config_updates
from tasks.sanctuary.monthly_reminder import monthly_reminder_window

ROOT = Path(__file__).resolve().parents[2]


class ServerUpdateRegionTests(unittest.TestCase):
    def test_cn_official_always_stays_0300_regardless_of_region(self):
        for pkg in ("CN-Official", "com.zlongame.cn.epicseven"):
            for region in (None, "", "Asia", "Global", "Europe", "Korea", "Japan", "invalid"):
                with self.subTest(pkg=pkg, region=region):
                    self.assertEqual(server.get_server_update(pkg, region=region), "03:00")

    def test_oversea_default_and_asian_regions_stay_0200(self):
        for pkg in ("OVERSEA-Play", "com.stove.epic7.google"):
            self.assertEqual(server.get_server_update(pkg), "02:00")
            for region in (None, "", "   ", "Asia", "Korea", "Japan", "asia", " Korea "):
                with self.subTest(pkg=pkg, region=region):
                    self.assertEqual(server.get_server_update(pkg, region=region), "02:00")

    def test_oversea_global_and_europe_reset_times(self):
        for pkg in ("OVERSEA-Play", "com.stove.epic7.google"):
            for region, expected in (
                ("Global", "18:00"),
                ("global", "18:00"),
                (" Global ", "18:00"),
                ("Europe", "11:00"),
                ("europe", "11:00"),
                (" Europe ", "11:00"),
            ):
                with self.subTest(pkg=pkg, region=region):
                    self.assertEqual(server.get_server_update(pkg, region=region), expected)

    def test_invalid_or_missing_region_falls_back_safely_to_0200(self):
        for bad_region in (None, "", "   ", "Auto", "America", "Mars", 123, [], {}):
            with self.subTest(region=bad_region):
                self.assertEqual(server.normalize_oversea_region(bad_region), "Asia")
                self.assertEqual(server.get_server_update("OVERSEA-Play", region=bad_region), "02:00")

    def test_auto_and_unknown_package_do_not_apply_oversea_region(self):
        for pkg in ("auto", "unknown.package"):
            with self.subTest(pkg=pkg):
                self.assertEqual(server.get_server_update(pkg, region="Global"), "02:00")

    def test_empty_package_uses_global_server_state(self):
        with patch.object(server, "server", "OVERSEA-Play"):
            self.assertEqual(server.get_server_update("", region="Global"), "18:00")
            self.assertEqual(server.get_server_update("", region="Europe"), "11:00")
            self.assertEqual(server.get_server_update("", region=None), "02:00")
        with patch.object(server, "server", "CN-Official"):
            self.assertEqual(server.get_server_update("", region="Global"), "03:00")


class ServerRegionSchemaAndConfigOverrideTests(unittest.TestCase):
    @contextmanager
    def memory_config(self, initial_data: dict):
        saved = [json.dumps(initial_data, default=str)]
        config = AzurLaneConfig("template-server-region-offline")

        def read_config(*args, **kwargs):
            return ConfigUpdater().config_update(json.loads(saved[0]))

        def write_config(name, data, mod_name=None):
            saved[0] = json.dumps(data, default=str)

        with patch.object(config, "read_file", side_effect=read_config), \
                patch.object(config, "write_file", side_effect=write_config):
            config.load()
            config.task = name_to_function("Knights")
            config.bind(config.task)
            config.auto_update = True
            yield config, saved

    def test_schema_template_generated_and_i18n_consistency(self):
        args = json.loads((ROOT / "module/config/argument/args.json").read_text(encoding="utf-8"))
        spec = args["Alas"]["Emulator"]["ServerRegion"]
        self.assertEqual(spec["type"], "select")
        self.assertEqual(spec["value"], "Asia")
        self.assertEqual(spec["option"], list(server.OVERSEA_SERVER_UPDATE.keys()))
        self.assertEqual(GeneratedConfig.Emulator_ServerRegion, "Asia")

        template = json.loads((ROOT / "config/template.json").read_text(encoding="utf-8"))
        self.assertEqual(template["Alas"]["Emulator"]["ServerRegion"], "Asia")

        for lang in LANGUAGES:
            i18n = json.loads((ROOT / f"module/config/i18n/{lang}.json").read_text(encoding="utf-8"))
            entry = i18n["Emulator"]["ServerRegion"]
            self.assertTrue(entry.get("name"))
            self.assertTrue(entry.get("help"))
            for opt in server.OVERSEA_SERVER_UPDATE:
                self.assertIn(opt, entry)
                self.assertTrue(entry[opt])

        prepared = _prepare_config_updates({"Alas": {"Emulator": {"ServerRegion": "Global"}}}, args)
        self.assertEqual(prepared, [(["Alas", "Emulator", "ServerRegion"], "Global")])
        with self.assertRaises(ValueError):
            _prepare_config_updates({"Alas": {"Emulator": {"ServerRegion": "Mars"}}}, args)

    def test_config_updater_defaults_preserves_and_hides_for_cn(self):
        updater = ConfigUpdater()
        legacy = updater.config_update({"Alas": {"Emulator": {"PackageName": "OVERSEA-Play"}}})
        self.assertEqual(deep_get(legacy, "Alas.Emulator.ServerRegion"), "Asia")

        preserved = updater.config_update({
            "Alas": {"Emulator": {"PackageName": "OVERSEA-Play", "ServerRegion": "Global"}},
        })
        self.assertEqual(deep_get(preserved, "Alas.Emulator.ServerRegion"), "Global")
        self.assertEqual(updater.config_update(preserved), preserved)

        for cn_pkg in ("CN-Official", "com.zlongame.cn.epicseven"):
            hidden = updater.get_hidden_args({"Alas": {"Emulator": {"PackageName": cn_pkg}}})
            self.assertIn("Alas.Emulator.ServerRegion", hidden)
        for visible_pkg in ("OVERSEA-Play", "com.stove.epic7.google", "auto"):
            hidden = updater.get_hidden_args({"Alas": {"Emulator": {"PackageName": visible_pkg}}})
            self.assertNotIn("Alas.Emulator.ServerRegion", hidden)

    def test_config_override_writes_1800_for_global_and_never_reverts_to_0200(self):
        initial = {
            "Alas": {"Emulator": {"PackageName": "OVERSEA-Play", "ServerRegion": "Global"}},
        }
        with self.memory_config(initial) as (config, saved):
            tasks_with_update = [
                task for task in config.data
                if deep_get(config.data, f"{task}.Scheduler.ServerUpdate", default=None) is not None
            ]
            self.assertGreater(len(tasks_with_update), 5)
            for _ in range(3):
                config.load()
                config.bind("Knights")
                self.assertEqual(config.Emulator_ServerRegion, "Global")
                self.assertEqual(config.Scheduler_ServerUpdate, "18:00")
                for task in tasks_with_update:
                    self.assertEqual(config.cross_get(f"{task}.Scheduler.ServerUpdate"), "18:00")

            # Mutating another setting triggers save + reload + config_override;
            # ServerUpdate must remain 18:00 on disk and in memory.
            config.Knights_WorldBoss = False
            persisted = json.loads(saved[0])
            for task in tasks_with_update:
                self.assertEqual(persisted[task]["Scheduler"]["ServerUpdate"], "18:00")

    def test_config_override_matrix_across_servers_and_regions(self):
        cases = (
            ("CN-Official", "Global", "03:00"),
            ("OVERSEA-Play", None, "02:00"),
            ("OVERSEA-Play", "Asia", "02:00"),
            ("OVERSEA-Play", "Korea", "02:00"),
            ("OVERSEA-Play", "Japan", "02:00"),
            ("OVERSEA-Play", "Global", "18:00"),
            ("OVERSEA-Play", "Europe", "11:00"),
            ("OVERSEA-Play", "InvalidRegion", "02:00"),
        )
        for pkg, region, expected in cases:
            with self.subTest(pkg=pkg, region=region):
                emulator = {"PackageName": pkg}
                if region is not None:
                    emulator["ServerRegion"] = region
                with self.memory_config({"Alas": {"Emulator": emulator}}) as (config, _):
                    self.assertEqual(config.Scheduler_ServerUpdate, expected)
                    self.assertEqual(config.cross_get("MissionReward.Scheduler.ServerUpdate"), expected)
                    self.assertEqual(config.cross_get("Knights.Scheduler.ServerUpdate"), expected)
                    self.assertEqual(config.cross_get("SanctuaryMonthly.Scheduler.ServerUpdate"), expected)

    def test_runtime_switching_region_updates_all_tasks_immediately(self):
        initial = {"Alas": {"Emulator": {"PackageName": "OVERSEA-Play", "ServerRegion": "Asia"}}}
        with self.memory_config(initial) as (config, saved):
            self.assertEqual(config.Scheduler_ServerUpdate, "02:00")
            config.Emulator_ServerRegion = "Global"
            self.assertEqual(config.Scheduler_ServerUpdate, "18:00")
            self.assertEqual(config.cross_get("MissionReward.Scheduler.ServerUpdate"), "18:00")
            persisted = json.loads(saved[0])
            self.assertEqual(persisted["Knights"]["Scheduler"]["ServerUpdate"], "18:00")
            self.assertEqual(persisted["Restart"]["Scheduler"]["ServerUpdate"], "18:00")


class Global1800SchedulingConsumersTests(unittest.TestCase):
    @staticmethod
    @contextmanager
    def frozen_utils_time(now: datetime, offset: timedelta = timedelta()):
        with patch("module.config.utils.datetime", wraps=datetime) as clock, \
                patch("module.config.utils.server_time_offset", return_value=offset):
            clock.now.return_value = now
            yield

    def test_knights_shop_weekly_and_monthly_boundaries_at_1800(self):
        from tasks.knights.shop import ITEMS, KnightsShop, shop_period

        weekly_item = next(item for item in ITEMS if item.option.startswith("KnightsShopWeekly_"))
        monthly_item = next(item for item in ITEMS if item.option.endswith("EpicSpiritBloom"))

        # 2026-10-05 is Monday; 2026-10-01 is first day of month; 2027-01-01 is New Year.
        cases = (
            (weekly_item, datetime(2026, 10, 5, 17, 59, 59), "week:2026-09-28"),
            (weekly_item, datetime(2026, 10, 5, 18, 0, 0), "week:2026-10-05"),
            (monthly_item, datetime(2026, 10, 1, 17, 59, 59), "month:2026-09"),
            (monthly_item, datetime(2026, 10, 1, 18, 0, 0), "month:2026-10"),
            (monthly_item, datetime(2027, 1, 1, 17, 59, 59), "month:2026-12"),
            (monthly_item, datetime(2027, 1, 1, 18, 0, 0), "month:2027-01"),
        )
        for item, now, expected in cases:
            with self.subTest(option=item.option, now=now):
                self.assertEqual(shop_period(item, now, "18:00", timedelta()), expected)
                # Non-zero local-minus-server timezone offset shifts local clock identically.
                offset = timedelta(hours=-5)
                self.assertEqual(shop_period(item, now + offset, "18:00", offset), expected)

        # Verify KnightsShopMixin._shop_record_context and _pending_shop_purchases with 18:00.
        task = KnightsShop.__new__(KnightsShop)
        task.config = cast(Any, SimpleNamespace(
            Emulator_PackageName="OVERSEA-Play",
            Emulator_ServerRegion="Global",
            Scheduler_ServerUpdate="18:00",
            **{weekly_item.option: 1, monthly_item.option: 2},
        ))
        with patch("tasks.knights.shop.server_time_offset", return_value=timedelta()):
            scope, trigger, offset = task._shop_record_context()
            self.assertEqual((scope, trigger, offset), ("OVERSEA-Play|18:00", "18:00", timedelta()))

            task._record_shop_purchase(weekly_item, 1, datetime(2026, 9, 30, 20, 0))
            task._record_shop_purchase(monthly_item, 2, datetime(2026, 9, 30, 20, 0))
            # At 02:00 (Asia reset), Global 18:00 records must NOT expire yet.
            self.assertEqual(task._pending_shop_purchases(datetime(2026, 10, 1, 2, 0)), [])
            self.assertEqual(task._pending_shop_purchases(datetime(2026, 10, 1, 17, 59)), [])
            # At 18:00 on Oct 1, monthly expires while weekly stays valid.
            self.assertEqual(
                task._pending_shop_purchases(datetime(2026, 10, 1, 18, 0)),
                [(monthly_item, 2)],
            )
            task._record_shop_purchase(monthly_item, 2, datetime(2026, 10, 1, 19, 0))
            # On Monday Oct 5: still valid at 02:00 and 17:59, expires at 18:00.
            self.assertEqual(task._pending_shop_purchases(datetime(2026, 10, 5, 2, 0)), [])
            self.assertEqual(task._pending_shop_purchases(datetime(2026, 10, 5, 17, 59)), [])
            self.assertEqual(
                task._pending_shop_purchases(datetime(2026, 10, 5, 18, 0)),
                [(weekly_item, 1)],
            )

            # Fallback when Scheduler_ServerUpdate is unbound still honors Emulator_ServerRegion.
            fallback_task = KnightsShop.__new__(KnightsShop)
            fallback_task.config = cast(Any, SimpleNamespace(
                Emulator_PackageName="OVERSEA-Play",
                Emulator_ServerRegion="Global",
            ))
            self.assertEqual(
                fallback_task._shop_record_context(),
                ("OVERSEA-Play|18:00", "18:00", timedelta()),
            )

    def test_utils_and_monthly_reminder_consume_1800(self):
        # Before Monday 18:00 reset
        with self.frozen_utils_time(datetime(2026, 10, 5, 17, 59, 59)):
            self.assertEqual(get_server_next_update("18:00"), datetime(2026, 10, 5, 18, 0))
            self.assertEqual(get_server_last_update("18:00"), datetime(2026, 10, 4, 18, 0))
            self.assertEqual(get_server_next_monday_update("18:00"), datetime(2026, 10, 5, 18, 0))
            self.assertEqual(get_server_last_monday_update("18:00"), datetime(2026, 9, 28, 18, 0))

        # After Monday 18:00 reset
        with self.frozen_utils_time(datetime(2026, 10, 5, 18, 0, 1)):
            self.assertEqual(get_server_next_update("18:00"), datetime(2026, 10, 6, 18, 0))
            self.assertEqual(get_server_last_update("18:00"), datetime(2026, 10, 5, 18, 0))
            self.assertEqual(get_server_next_monday_update("18:00"), datetime(2026, 10, 12, 18, 0))
            self.assertEqual(get_server_last_monday_update("18:00"), datetime(2026, 10, 5, 18, 0))

        # Month rollover at 18:00
        with self.frozen_utils_time(datetime(2026, 10, 1, 17, 59, 59)):
            self.assertEqual(get_server_next_month_update("18:00"), datetime(2026, 10, 1, 18, 0))
        with self.frozen_utils_time(datetime(2026, 10, 1, 18, 0, 0)):
            self.assertEqual(get_server_next_month_update("18:00"), datetime(2026, 11, 1, 18, 0))

        # Sanctuary monthly reminder window at 18:00
        before_reset = monthly_reminder_window(datetime(2026, 10, 1, 17, 59), "18:00", timedelta(), 3)
        self.assertEqual(before_reset.end, datetime(2026, 10, 1, 18, 0))
        after_reset = monthly_reminder_window(datetime(2026, 10, 1, 18, 0), "18:00", timedelta(), 3)
        self.assertEqual(after_reset.end, datetime(2026, 11, 1, 18, 0))


if __name__ == "__main__":
    unittest.main()
