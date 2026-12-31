import re
from datetime import datetime, timedelta

import numpy as np

import module.config.server as server
from module.base.button import Button, ButtonWrapper, ClickButton
from module.base.timer import Timer
from module.base.utils import extract_white_letters
from module.exception import RequestHumanTakeover
from module.logger import logger
from module.ocr.ocr import (
    Digit,
    DigitCounter,
    Duration,
    OcrWhiteLetterOnComplexBackground,
)
from tasks.base.assets.assets_base_page import BACK
from tasks.base.assets.assets_base_popup import (
    AD_BUFF_X_CLOSE,
    POPUP_CONFIRM,
    TOUCH_TO_CLOSE,
)
from tasks.base.page import Page
from tasks.base.resource_bar import (
    RESOURCE_KIND_INT,
    OcrResourceBar,
    ResourceBarSpec,
    ResourceBarValue,
    parse_resource_bar_text,
)
from tasks.base.resource_scheduling import ResourceCoordinator
from tasks.base.stamina_reserve import local_now, stamina_reserve_floor
from tasks.dungeon.assets.assets_dungeon_repeat_battle import (
    OCR_REPEAT_COMBAT_TIMES,
    PRIORITIZE_OWNED_STAMINA_OFF,
    PRIORITIZE_OWNED_STAMINA_ON,
    REPEAT_COMBAT_TIMES_MAX,
    REPEAT_COMBAT_TIMES_MINIMUM,
    REPEAT_COMBAT_TIMES_MINUS,
    REPEAT_COMBAT_TIMES_PLUS,
    REPEAT_DUAL_LEIF_ICON,
    REPEAT_DUAL_LEIF_MINUS,
    REPEAT_DUAL_LEIF_PLUS,
    REPEAT_DUAL_LEIF_VALUE,
    REPEAT_DUAL_SLIDER_CHECK,
    REPEAT_DUAL_STAMINA_ICON,
    REPEAT_DUAL_STAMINA_MINUS,
    REPEAT_DUAL_STAMINA_PLUS,
    REPEAT_DUAL_STAMINA_VALUE,
)
from tasks.dungeon.assets.assets_dungeon_repeat_common import (
    OCR_REMAINING_TIME,
    OCR_REMAINING_TIME_DUAL,
    OCR_REPEAT_COMPLETION_COUNT,
    REPEAT_COMBAT_CHECK,
    REPEAT_COMBAT_MENU,
    REPEAT_COMBAT_MENU_CHECK,
    REPEAT_COMBAT_OVER,
    REPEAT_COMBAT_UNAVAILABLE,
    REPEAT_START,
    TAB_AUTO_BATTLE_SETTINGS,
    TAB_AUTO_BATTLE_SETTINGS_CHECK,
    TAB_AUTO_GEAR_SORT_SETTINGS,
    TAB_AUTO_GEAR_SORT_SETTINGS_CHECK,
)
from tasks.dungeon.assets.assets_dungeon_repeat_gear import (
    EQUIPMENT_SCORE_SLIDER,
    EXCLUDE_OTHERWORLD_LEGENDARY_OFF,
    EXCLUDE_OTHERWORLD_LEGENDARY_ON,
    FLAT_MAIN_STAT_EXCEPT_SPEED_OFF,
    FLAT_MAIN_STAT_EXCEPT_SPEED_ON,
    GEAR_EXTRACT_SELECTED,
    GEAR_EXTRACT_UNSELECTED,
    GEAR_SELL_SELECTED,
    GEAR_SELL_UNSELECTED,
    HERO_SPEED_FILTER_OFF,
    HERO_SPEED_FILTER_ON,
    HERO_SPEED_SLIDER,
    LEGENDARY_SPEED_FILTER_OFF,
    LEGENDARY_SPEED_FILTER_ON,
    LEGENDARY_SPEED_SLIDER,
    OCR_EQUIPMENT_SCORE,
    OCR_HERO_SPEED,
    OCR_LEGENDARY_SPEED,
)
from tasks.dungeon.assets.assets_dungeon_repeat_resource import (
    LEIF_ICON,
    OCR_STAMINA_BAR,
    SPECTRAL_CORE_ICON,
    STAMINA_ICON,
)
from tasks.dungeon.assets.assets_dungeon_repeat_settlement import (
    SETTLEMENT_CLOSE,
    SETTLEMENT_INTERRUPT,
    SETTLEMENT_PROCESSING,
    SETTLEMENT_SETTLE,
    SETTLEMENT_WINDOW_CHECK,
)
from tasks.dungeon.burnout import SERVER_REPEAT_LEIF_STAMINA
from tasks.dungeon.repeat_progress import read_repeat_combat_progress
from tasks.knights.world_boss_resources import world_boss_stamina_reserve

SERVER_REPEAT_RESOURCE_SPECS = {
    "stamina": ResourceBarSpec(key="stamina", kind=RESOURCE_KIND_INT),
    "spectral_core": ResourceBarSpec(key="spectral_core", kind=RESOURCE_KIND_INT),
    "leif": ResourceBarSpec(key="leif", kind=RESOURCE_KIND_INT),
}
SERVER_REPEAT_RESOURCE_ICONS = {
    "stamina": STAMINA_ICON,
    "spectral_core": SPECTRAL_CORE_ICON,
    "leif": LEIF_ICON,
}

# Origin 8.8 server-repeat popup displays held currencies in a dedicated
# "持有货币" row (y≈245..288) instead of the legacy top-bar strip (y≈60..87).
REPEAT_HELD_CURRENCY_LABEL_AREA: tuple[int, int, int, int] = (530, 240, 720, 290)
REPEAT_HELD_PRIMARY_VALUE_AREA: tuple[int, int, int, int] = (795, 245, 875, 288)
REPEAT_HELD_LEIF_VALUE_AREA: tuple[int, int, int, int] = (910, 245, 1005, 288)
REPEAT_HELD_CURRENCY_LABEL_BUTTON = ButtonWrapper(
    name="REPEAT_HELD_CURRENCY_LABEL",
    share=Button(
        file="",
        area=REPEAT_HELD_CURRENCY_LABEL_AREA,
        search=REPEAT_HELD_CURRENCY_LABEL_AREA,
        color=(0, 0, 0),
        button=REPEAT_HELD_CURRENCY_LABEL_AREA,
    ),
)
REPEAT_HELD_CURRENCY_KEYWORDS: tuple[str, ...] = (
    "持有货币",
    "持有貨幣",
    "ownedcurrency",
    "owned",
)

# The prepare page can expose a repeat button that is visibly unavailable
# (for example, no recorded clear or no pet). Resource inspection must report
# that state to the caller so a fast-combat run can finish without converting a
# normal eligibility condition into an immediate human takeover.
REPEAT_RESOURCE_SNAPSHOT_UNAVAILABLE = "__repeat_combat_unavailable__"


SERVER_REPEAT_LEIF_MAX = 50
SERVER_REPEAT_COUNTER_MAX_PER_STEP = 100


def calculate_server_repeat_leif_count(
    stamina: int,
    maximum: int | None = None,
) -> int:
    """Convert owned stamina into whole server-repeat Leif units."""
    owned = max(int(stamina), 0) // SERVER_REPEAT_LEIF_STAMINA
    if maximum is None:
        # The denominator belongs to this pet and is enforced when the repeat
        # counter is read; the owned budget itself is not capped here.
        return owned
    return min(owned, max(int(maximum), 0))


def calculate_server_repeat_stamina_budget(
    stamina: int,
    leif_count: int,
    prioritize_stamina: bool,
) -> tuple[int, int]:
    """Split current stamina between server repeat and fast combat."""
    stamina = max(int(stamina), 0)
    if not prioritize_stamina:
        return 0, stamina
    reserved = min(stamina, max(int(leif_count), 0) * SERVER_REPEAT_LEIF_STAMINA)
    return reserved, stamina - reserved


def plan_server_repeat_counter_action(
    current: int,
    target: int,
    maximum: int,
    step: int = 1,
) -> str:
    """Choose the counter route requiring the fewest clicks."""
    if step <= 0:
        raise ValueError(f"step must be positive, got {step}")
    costs = {
        "adjust": abs(target - current) // step,
        "minimum": 1 + (target - step) // step,
        "maximum": 1 + (maximum - target) // step,
    }
    return min(costs, key=costs.get)


class RepeatCombatDigit(Digit):
    def after_process(self, result):
        result = result.replace("O", "0").replace("o", "0")
        result = result.replace("I", "1").replace("l", "1").replace("|", "1")
        result = result.replace(" ", "").replace(",", "").replace("，", "")
        return super().after_process(result)


class RepeatCombatCounter(DigitCounter):
    def after_process(self, result):
        result = result.replace("O", "0").replace("o", "0")
        result = result.replace("I", "1").replace("l", "1").replace("|", "1")
        result = result.replace(" ", "")
        return super().after_process(result)


class CombatRepeatMixin:
    REPEAT_MENU_TIMEOUT_SECONDS = 30
    REPEAT_SETTING_COLOR_THRESHOLD = 12
    REPEAT_AVAILABILITY_COLOR_THRESHOLD = 8
    REPEAT_SLIDER_MAX_PASSES = 2
    REPEAT_STAMINA_TOGGLE_MAX_CLICKS = 3
    REPEAT_DUAL_SLIDER_ICON_SIMILARITY = 0.85
    REPEAT_DUAL_SLIDER_MAX_OCR_FAILURES = 3
    REPEAT_DUAL_SLIDER_MAX_CLICK_RETRIES = 2
    REPEAT_DUAL_SLIDER_BUTTON_MISS_LIMIT = 5
    REPEAT_DUAL_SLIDER_MAX_PASSES = 8
    REPEAT_DUAL_SLIDER_MAX_BATCH_CLICKS = 25
    REPEAT_DUAL_SLIDER_MAX_OVERSHOOT_RETRIES = 2
    REPEAT_DUAL_SLIDER_MULTI_CLICK_INTERVAL = (0.06, 0.1)
    REPEAT_DUAL_OUTCOME_READY = "ready"
    REPEAT_DUAL_OUTCOME_PENDING = "pending"
    REPEAT_DUAL_OUTCOME_FAILED = "failed"
    _SPEED_RETRY_SECONDS = 3.5
    REPEAT_FINISH_BUFFER_MINUTES = 1

    # Insets locate the endpoint dots. The label and numeric value on either
    # side of a speed track also toggle its checkbox.
    REPEAT_SLIDER_GEOMETRY = {
        "equipment_score": (EQUIPMENT_SCORE_SLIDER, 4, 4, 6),
        "hero_speed": (HERO_SPEED_SLIDER, 5, 6, 3),
        "legendary_speed": (LEGENDARY_SPEED_SLIDER, 5, 4, 4),
    }

    def _uses_server_repeat_combat(self) -> bool:
        return server.lang in ("cn", "global_cn")

    def _repeat_leif_step(self) -> int:
        if self._dungeon_domain() == "Hunt" and self._combat_grade() == "Dimensional":
            return 2
        return 1

    def _repeat_leif_budget_max(self) -> int:
        return SERVER_REPEAT_LEIF_MAX * self._repeat_leif_step()

    def _repeat_leif_counter_max(self) -> int:
        return SERVER_REPEAT_COUNTER_MAX_PER_STEP * self._repeat_leif_step()

    def _repeat_combat_leif_count(self) -> int:
        value = getattr(self.config, "Combat_RepeatCombatLeifCount", 1)
        step = self._repeat_leif_step()
        count = self._sanitize_combat_count(
            value,
            default=1,
            max_value=self._repeat_leif_budget_max(),
            name="RepeatCombatLeifCount",
            min_value=0,
        )
        # <= 0 explicitly forbids Leif consumption; never bump 0 to 1 or step.
        if count <= 0:
            return 0
        # The configured value is a Leif budget, not a count of button clicks.
        # Dimensional Hunt starts at two and each +/-1 click changes it by two.
        # Honor the agreed minimum of two, but round larger odd budgets down
        # so a partial run never adds an unrequested pair of Leifs.
        return max(count, step) // step * step

    def _repeat_prioritize_stamina(self) -> bool:
        if self._uses_server_repeat_combat() and self._combat_burnout_enabled() and self._repeat_leif_step() == 1:
            return True
        return bool(getattr(self.config, "Combat_RepeatCombatPrioritizeStamina", True))

    def _repeat_owned_resource_label(self) -> str:
        if self._dungeon_domain() == "Hunt" and self._combat_grade() == "Dimensional":
            return "owned spectral core"
        return "owned stamina"

    def _server_repeat_target_leif_count(self, stamina: int | None) -> int:
        if self._combat_burnout_enabled() and self._repeat_leif_step() == 1 and stamina is not None:
            return calculate_server_repeat_leif_count(stamina)
        protected_reserve = (
            world_boss_stamina_reserve(self.config) > 0
            or stamina_reserve_floor(self.config, local_now()) > 0
        )
        if (self._repeat_leif_step() == 1 and self._repeat_prioritize_stamina()
                and protected_reserve and stamina is not None):
            return min(self._repeat_combat_leif_count(), calculate_server_repeat_leif_count(stamina))
        return self._repeat_combat_leif_count()

    def _repeat_combat_stamina_cost(self) -> int:
        """Ordinary stamina consumed by one prepared server-repeat batch."""
        if self._repeat_leif_step() == 2:
            # Dimensional Hunt consumes spectral cores / Leifs, not stamina.
            return 0
        dual_stamina = getattr(
            self, "_repeat_combat_prepared_dual_stamina", None
        )
        if dual_stamina is not None and (
            getattr(self, "_repeat_combat_dual_slider_verified", False)
            or getattr(self, "_repeat_combat_dual_slider_layout", False)
        ):
            # Read the verified dual-slider value before the leaf-mode early
            # return: an inconsistent prioritize=False with nonzero stamina
            # must never under-report the actual blade consumption.
            return int(dual_stamina)
        prioritize = getattr(
            self, "_repeat_combat_prepared_prioritize_stamina", None
        )
        if prioritize is None:
            prioritize = self._repeat_prioritize_stamina()
        if not prioritize:
            # Leaf-funded batch: the floor check still requires current > floor,
            # but the Energy balance itself is not debited.
            return 0
        count = getattr(self, "_repeat_combat_prepared_leif_count", 0) or 0
        if count <= 0:
            count = self._repeat_combat_leif_count()
        return int(count) * SERVER_REPEAT_LEIF_STAMINA

    def _authorize_repeat_combat_start(self, label="RepeatCombat") -> bool:
        if self._repeat_leif_step() == 2:
            return self._combat_stamina_click_allowed(
                0, label=label, non_stamina=True
            )
        cost = self._repeat_combat_stamina_cost()
        if self._combat_stamina_click_allowed(cost, label=label):
            return True
        logger.info(
            "Combat: stamina reserve floor blocks server repeat start "
            f"(cost={cost}), defer current round"
        )
        self._combat_stamina_deferred = True
        return False

    def _server_repeat_stamina_budget(
        self,
        stamina: int,
        leif_count: int,
        prioritize_stamina: bool,
    ) -> tuple[int, int]:
        # Dimensional batches consume spectral cores / Leifs. Their Leif
        # count must never reserve ordinary stamina using the 80-point rate.
        if self._repeat_leif_step() == 2:
            return 0, max(int(stamina), 0)
        stamina = max(int(stamina), 0)
        dual_stamina = getattr(
            self, "_repeat_combat_prepared_dual_stamina", None
        )
        if dual_stamina is not None and getattr(
            self, "_repeat_combat_dual_slider_verified", False
        ):
            reserved = min(stamina, max(int(dual_stamina), 0))
            return reserved, stamina - reserved
        accounted = getattr(
            self, "_repeat_combat_dual_reserved_stamina", None
        )
        if accounted is not None:
            reserved = min(stamina, max(int(accounted), 0))
            return reserved, stamina - reserved
        return calculate_server_repeat_stamina_budget(
            stamina,
            leif_count,
            prioritize_stamina,
        )

    def _repeat_gear_mode(self) -> str:
        value = str(getattr(self.config, "Combat_RepeatCombatGearMode", "Extract"))
        if value not in ("Sell", "Extract"):
            logger.warning(
                f"Combat: invalid RepeatCombatGearMode={value}, fallback to Extract"
            )
            return "Extract"
        return value

    def _repeat_equipment_score(self) -> int:
        return self._repeat_setting_int("RepeatCombatEquipmentScore", 28)

    def _repeat_hero_speed(self) -> int:
        return self._repeat_setting_int("RepeatCombatHeroSpeed", 4)

    def _repeat_legendary_speed(self) -> int:
        return self._repeat_setting_int("RepeatCombatLegendarySpeed", 4)

    def _repeat_setting_int(self, name: str, default: int) -> int:
        value = getattr(self.config, f"Combat_{name}", default)
        try:
            return int(value)
        except (TypeError, ValueError):
            logger.warning(f"Combat: invalid {name}={value}, fallback to {default}")
            return default

    def _is_prepare_page(self) -> bool:
        return self.match_template_luma(
            REPEAT_COMBAT_MENU,
            similarity=self.COMBAT_CHECK_SIMILARITY,
        ) or self.match_template_luma(
            REPEAT_COMBAT_UNAVAILABLE,
            similarity=self.COMBAT_CHECK_SIMILARITY,
        )

    def _is_repeat_combat_unavailable(self) -> bool:
        if not self._uses_server_repeat_combat():
            return False
        return self.match_color(
            REPEAT_COMBAT_UNAVAILABLE,
            threshold=self.REPEAT_AVAILABILITY_COLOR_THRESHOLD,
        )

    def _raise_if_repeat_combat_unavailable(self) -> None:
        if not self._is_repeat_combat_unavailable():
            return
        message = (
            "Combat: server repeat combat unavailable. "
            "Complete this stage manually at least once before enabling repeat combat."
        )
        logger.critical(message)
        raise RequestHumanTakeover(message)

    def _is_repeat_menu_open(self) -> bool:
        return self.match_template_luma(
            REPEAT_COMBAT_MENU_CHECK,
            similarity=self.COMBAT_CHECK_SIMILARITY,
        )

    def _is_repeat_battle_tab(self) -> bool:
        return self.match_template_luma(
            TAB_AUTO_BATTLE_SETTINGS_CHECK,
            similarity=self.COMBAT_CHECK_SIMILARITY,
        )

    def _is_repeat_gear_tab(self) -> bool:
        return self.match_template_luma(
            TAB_AUTO_GEAR_SORT_SETTINGS_CHECK,
            similarity=self.COMBAT_CHECK_SIMILARITY,
        )

    def _ensure_repeat_toggle(
        self,
        enabled: bool,
        on_button: ButtonWrapper,
        off_button: ButtonWrapper,
        label: str,
        interval: float = 1,
        *,
        click_state: dict[str, int] | None = None,
        max_clicks: int | None = None,
        fail_on_unchanged: bool = False,
    ) -> bool:
        expected = on_button if enabled else off_button
        opposite = off_button if enabled else on_button
        if self.match_color(expected, threshold=self.REPEAT_SETTING_COLOR_THRESHOLD):
            return True
        if self.match_color(opposite, threshold=self.REPEAT_SETTING_COLOR_THRESHOLD):
            if self.interval_is_reached(opposite, interval=interval):
                clicks = 0 if click_state is None else click_state.get(label, 0)
                if max_clicks is not None and clicks >= max_clicks:
                    if fail_on_unchanged:
                        logger.warning(
                            f"Combat: {label} toggle unchanged after {clicks} clicks "
                            "(likely disabled/grayed), fail closed to prevent leaf spend"
                        )
                        if click_state is not None:
                            click_state[f"{label}:failed"] = clicks
                        return False
                    logger.warning(
                        f"Combat: {label} toggle unchanged after {clicks} clicks "
                        "(likely disabled/grayed), continue without changing"
                    )
                    return True
                logger.info(f"Combat: set {label}={enabled}")
                self.device.click(opposite)
                self.interval_reset(opposite, interval=interval)
                if click_state is not None:
                    click_state[label] = clicks + 1
            return False
        return False

    def _ensure_repeat_gear_mode(self) -> bool:
        mode = self._repeat_gear_mode()
        if mode == "Sell":
            selected, unselected = GEAR_SELL_SELECTED, GEAR_SELL_UNSELECTED
        else:
            selected, unselected = GEAR_EXTRACT_SELECTED, GEAR_EXTRACT_UNSELECTED

        if self.match_color(selected, threshold=self.REPEAT_SETTING_COLOR_THRESHOLD):
            return True
        if self.match_color(unselected, threshold=self.REPEAT_SETTING_COLOR_THRESHOLD):
            if self.interval_is_reached(unselected, interval=1):
                logger.info(f"Combat: set repeat gear mode={mode}")
                self.device.click(unselected)
                self.interval_reset(unselected, interval=1)
            return False
        return False

    @classmethod
    def _repeat_slider_points(cls, key: str) -> list[ClickButton]:
        slider, left_inset, right_inset, count = cls.REPEAT_SLIDER_GEOMETRY[key]
        x1, y1, x2, y2 = slider.area
        start = x1 + left_inset
        end = x2 - right_inset
        center_y = (y1 + y2) // 2
        points = []
        for index in range(count):
            divisor = count - 1
            x = start + ((end - start) * index + divisor // 2) // divisor
            if key != "equipment_score":
                x = min(end - 10, max(start + 10, x))
            points.append(
                ClickButton(
                    area=(x - 2, center_y - 2, x + 3, center_y + 3),
                    name=f"REPEAT_{key.upper()}_{index}",
                )
            )
        return points

    def _ensure_repeat_slider(
        self,
        key: str,
        target: int,
        ocr_button: ButtonWrapper,
        scan_state: dict[str, int],
    ) -> bool:
        speed = key != "equipment_score"
        settle = getattr(self, "_repeat_slider_settle", None)
        waiting = settle is not None and not settle.reached()
        if waiting and not speed:
            return False

        value = RepeatCombatDigit(
            ocr_button,
            lang=self._ocr_lang(),
            name=f"RepeatCombat.{key}",
        ).ocr_single_line(self.device.image)
        if value == target:
            logger.attr(f"RepeatCombat.{key}.Ready", value)
            scan_state.pop(key, None)
            self._repeat_slider_settle = None
            return True
        if waiting:
            return False

        points = self._repeat_slider_points(key)
        if speed:
            # Both speed scales start at 2 and advance by one per stop.
            if not 2 <= target < 2 + len(points):
                raise RequestHumanTakeover(f"Combat: invalid {key} target {target}")
            points = [points[target - 2]]
        attempt = scan_state.get(key, 0)
        maximum_attempts = len(points) * self.REPEAT_SLIDER_MAX_PASSES
        if attempt >= maximum_attempts:
            message = f"Combat: repeat {key} target {target} not confirmed, last read {value}"
            logger.critical(message)
            raise RequestHumanTakeover(message)

        point = points[attempt % len(points)]
        if self.interval_is_reached(point, interval=0.6):
            logger.info(
                f"Combat: scan repeat {key} slider "
                f"({attempt % len(points) + 1}/{len(points)}), target={target}"
            )
            self.device.click(point)
            self.interval_reset(point, interval=0.6)
            scan_state[key] = attempt + 1
            self._repeat_slider_settle = Timer(self._SPEED_RETRY_SECONDS if speed else 0.6, count=2).start()
        return False

    def _ensure_repeat_speed(self, key: str, scan_state: dict[str, int]) -> bool:
        if key == "hero_speed":
            enabled = bool(getattr(self.config, "Combat_RepeatCombatHeroSpeedFilter", True))
            on, off, digit = HERO_SPEED_FILTER_ON, HERO_SPEED_FILTER_OFF, OCR_HERO_SPEED
            target = self._repeat_hero_speed()
        else:
            enabled = bool(getattr(self.config, "Combat_RepeatCombatLegendarySpeedFilter", True))
            on, off, digit = LEGENDARY_SPEED_FILTER_ON, LEGENDARY_SPEED_FILTER_OFF, OCR_LEGENDARY_SPEED
            target = self._repeat_legendary_speed()
        if not self._ensure_repeat_toggle(
            enabled, on, off, f"{key} filter", interval=self._SPEED_RETRY_SECONDS
        ):
            return False
        return not enabled or self._ensure_repeat_slider(key, target, digit, scan_state)

    def _ocr_repeat_leif_counter(self) -> tuple[int, int]:
        current, _, total = RepeatCombatCounter(
            OCR_REPEAT_COMBAT_TIMES,
            lang=self._ocr_lang(),
            name="RepeatCombatLeifCount",
        ).ocr_single_line(self.device.image)
        logger.attr("RepeatCombatLeifCurrent", current)
        logger.attr("RepeatCombatLeifMaximum", total)
        return current, total

    def _is_repeat_dual_slider_layout(self) -> bool:
        """Detect Origin 8.8 2026-12-30 ``使用货币`` dual currency sliders."""
        return self.match_template_luma(
            REPEAT_DUAL_SLIDER_CHECK,
            similarity=self.REPEAT_DUAL_SLIDER_ICON_SIMILARITY,
        )

    def _repeat_dual_slider_icons_confirmed(self) -> bool:
        stamina_icon = self.match_template_luma(
            REPEAT_DUAL_STAMINA_ICON,
            similarity=self.REPEAT_DUAL_SLIDER_ICON_SIMILARITY,
        )
        leif_icon = self.match_template_luma(
            REPEAT_DUAL_LEIF_ICON,
            similarity=self.REPEAT_DUAL_SLIDER_ICON_SIMILARITY,
        )
        if not (stamina_icon and leif_icon):
            logger.warning(
                "Combat: dual currency row icons not confirmed "
                f"(stamina={stamina_icon}, leif={leif_icon}), fail closed"
            )
        return bool(stamina_icon and leif_icon)

    def _ocr_repeat_dual_slider_value(self, row: str) -> int | None:
        button = (
            REPEAT_DUAL_STAMINA_VALUE
            if row == "stamina"
            else REPEAT_DUAL_LEIF_VALUE
        )
        area = button.area
        crop_image = self.image_crop(area, copy=False)
        white = extract_white_letters(crop_image, threshold=255)
        ys, xs = np.where(white < 128)
        if len(xs):
            pad = 4
            x1 = max(0, int(xs.min()) - pad)
            y1 = max(0, int(ys.min()) - pad)
            x2 = min(area[2] - area[0], int(xs.max()) + 1 + pad)
            y2 = min(area[3] - area[1], int(ys.max()) + 1 + pad)
            ocr_button = ClickButton(
                area=(area[0] + x1, area[1] + y1, area[0] + x2, area[1] + y2),
                name=button.name,
            )
        else:
            ocr_button = button
        raw_text = OcrWhiteLetterOnComplexBackground(
            ocr_button,
            lang=self._ocr_lang(),
            name=f"RepeatCombatDual.{row}",
        ).ocr_single_line(self.device.image)
        if not isinstance(raw_text, str):
            logger.warning(
                f"Combat: dual slider {row} OCR returned no text, fail closed"
            )
            return None
        compact = re.sub(r"\s+", "", raw_text)
        if not compact or not re.fullmatch(
            r"0|[1-9]\d*|[1-9]\d{0,2}(?:[,，]\d{3})+",
            compact,
        ):
            logger.warning(
                f"Combat: dual slider {row} OCR unreadable {raw_text!r}, fail closed"
            )
            return None
        normalized = compact.replace(",", "").replace("，", "")
        if not normalized.isdigit():
            logger.warning(
                f"Combat: dual slider {row} OCR unreadable {raw_text!r}, fail closed"
            )
            return None
        value = int(normalized)
        logger.attr(f"RepeatCombatDual.{row}.Value", value)
        return value

    def _repeat_dual_slider_zero_leif_required(
        self,
        prioritize_stamina: bool,
        configured_leif_count: int,
    ) -> bool:
        return bool(prioritize_stamina) or int(configured_leif_count) <= 0

    def _repeat_dual_slider_available_stamina(
        self,
        available_stamina: int | None,
    ) -> int | None:
        if available_stamina is not None:
            return max(int(available_stamina), 0)
        raw = getattr(self, "_combat_stamina_raw", None)
        if raw is None:
            return None
        required_reserve = getattr(self, "_combat_stamina_required_reserve", None)
        if callable(required_reserve):
            reserve = int(required_reserve()[0])
        else:
            reserve = max(
                world_boss_stamina_reserve(self.config),
                stamina_reserve_floor(self.config, local_now()),
            )
        return max(int(raw) - reserve, 0)

    def _plan_repeat_dual_slider_targets(
        self,
        requested_leif_count: int,
        prioritize_stamina: bool,
        configured_leif_count: int,
        available_stamina: int | None = None,
    ) -> tuple[int, int] | None:
        """Return ``(stamina_target, leif_target)`` bounded by reserve budget."""
        requested = max(int(requested_leif_count), 0)
        if requested <= 0:
            return None
        if not self._repeat_dual_slider_zero_leif_required(
            prioritize_stamina, configured_leif_count
        ):
            return 0, requested
        available = self._repeat_dual_slider_available_stamina(available_stamina)
        if available is None:
            logger.warning(
                "Combat: dual slider stamina budget unavailable, fail closed"
            )
            return None
        stamina_cost = self._combat_stage_stamina_cost()
        if stamina_cost is None or isinstance(stamina_cost, bool) or int(stamina_cost) <= 0:
            logger.warning(
                f"Combat: dual slider stamina cost unknown ({stamina_cost}), fail closed"
            )
            return None
        stamina_cost = int(stamina_cost)
        budget = min(requested * SERVER_REPEAT_LEIF_STAMINA, available)
        stamina_target = (budget // stamina_cost) * stamina_cost
        if stamina_target <= 0:
            logger.warning(
                "Combat: dual slider stamina target below one run "
                f"(available={available}, cost={stamina_cost}), fail closed"
            )
            return None
        return stamina_target, 0

    def _ensure_repeat_dual_slider_value(
        self,
        row: str,
        target: int,
        minus_button: ButtonWrapper,
        plus_button: ButtonWrapper,
        state: dict[str, dict],
        *,
        zero_required: bool = False,
        allow_cap: bool | None = None,
        unit_cost: int | None = None,
    ) -> str:
        """Drive one dual-slider row toward an exact target and read it back."""
        try:
            target_value = int(target)
        except (TypeError, ValueError):
            return self.REPEAT_DUAL_OUTCOME_FAILED
        if target_value < 0 or (zero_required and target_value != 0):
            logger.warning(
                f"Combat: invalid dual slider {row} target {target_value} "
                f"(zero_required={zero_required}), fail closed"
            )
            return self.REPEAT_DUAL_OUTCOME_FAILED
        row_state = state.setdefault(row, {})
        if row_state.get("requested_target") != target_value:
            row_state["requested_target"] = target_value
            row_state.pop("goal", None)
            row_state.pop("overshoot_retries", None)
            row_state.pop("achieved_value", None)
            row_state.pop("capped", None)
        goal_value = int(row_state.get("goal", target_value))
        if allow_cap is None:
            allow_cap = row == "stamina"
        if allow_cap and unit_cost is None and row == "stamina":
            try:
                stage_cost = self._combat_stage_stamina_cost()
                if (
                    isinstance(stage_cost, int)
                    and not isinstance(stage_cost, bool)
                    and stage_cost > 0
                ):
                    unit_cost = stage_cost
            except (AttributeError, KeyError, TypeError, ValueError):
                unit_cost = None
        current = self._ocr_repeat_dual_slider_value(row)
        if current is None:
            failures = row_state.get("ocr_failures", 0) + 1
            row_state["ocr_failures"] = failures
            if failures >= self.REPEAT_DUAL_SLIDER_MAX_OCR_FAILURES:
                logger.warning(
                    f"Combat: dual slider {row} OCR failed {failures} times, fail closed"
                )
                return self.REPEAT_DUAL_OUTCOME_FAILED
            return self.REPEAT_DUAL_OUTCOME_PENDING
        row_state["ocr_failures"] = 0
        if zero_required and current != 0:
            logger.attr(f"RepeatCombatDual.{row}.NonZero", current)
        if current == goal_value:
            if zero_required and current != 0:
                logger.warning(
                    f"Combat: dual slider {row} must be 0 but read {current}, fail closed"
                )
                return self.REPEAT_DUAL_OUTCOME_FAILED
            row_state["clicked"] = False
            row_state["drops"] = 0
            row_state["pending_clicks"] = 0
            row_state["last_value"] = current
            row_state["achieved_value"] = current
            logger.attr(f"RepeatCombatDual.{row}.Verified", current)
            return self.REPEAT_DUAL_OUTCOME_READY

        previous = row_state.get("last_value")
        if row_state.get("clicked") and previous is not None:
            clicked_button = row_state.get("clicked_button")
            if clicked_button is None:
                clicked_button = plus_button if goal_value > previous else minus_button
            if current == previous:
                # Wait for the game UI to finish rendering before treating a
                # click as dropped. Real screenshots arrive every 0.15-0.30s,
                # well inside the 0.8s click throttle window.
                if not self.interval_is_reached(clicked_button, interval=0.8):
                    return self.REPEAT_DUAL_OUTCOME_PENDING
                row_state["clicked"] = False
                drops = row_state.get("drops", 0) + 1
                row_state["drops"] = drops
                if drops >= self.REPEAT_DUAL_SLIDER_MAX_CLICK_RETRIES:
                    cap_unit_cost = unit_cost
                    if cap_unit_cost is None:
                        observed_step = row_state.get("step")
                        if (
                            isinstance(observed_step, int)
                            and not isinstance(observed_step, bool)
                            and observed_step > 0
                        ):
                            cap_unit_cost = observed_step
                    if (
                        allow_cap
                        and goal_value > current
                        and current > 0
                        and current <= target_value
                        and cap_unit_cost is not None
                        and int(cap_unit_cost) > 0
                        and current % int(cap_unit_cost) == 0
                    ):
                        logger.warning(
                            f"Combat: dual slider {row} capped at {current} "
                            f"below target {target_value} (whole-run unit "
                            f"{cap_unit_cost}); accept actual readback"
                        )
                        row_state["goal"] = current
                        row_state["achieved_value"] = current
                        row_state["capped"] = True
                        row_state["drops"] = 0
                        row_state["pending_clicks"] = 0
                        row_state["last_value"] = current
                        return self.REPEAT_DUAL_OUTCOME_READY
                    logger.warning(
                        f"Combat: dual slider {row} unchanged after {drops} clicks, fail closed"
                    )
                    return self.REPEAT_DUAL_OUTCOME_FAILED
            else:
                row_state["clicked"] = False
                row_state["drops"] = 0
                sent_clicks = max(int(row_state.get("pending_clicks", 1) or 1), 1)
                row_state["pending_clicks"] = 0
                row_state["last_value"] = current
                delta = abs(current - previous)
                if delta > 0 and row_state.get("step") is None:
                    if sent_clicks == 1:
                        row_state["step"] = delta
                        logger.info(
                            f"Combat: dual slider {row} observed increment step={delta}"
                        )
                    else:
                        logger.warning(
                            f"Combat: dual slider {row} ignored contaminated "
                            f"multi-click delta={delta} after {sent_clicks} clicks; "
                            "re-learn with a single click"
                        )
                if (previous < goal_value < current) or (
                    current < goal_value < previous
                ):
                    retries = row_state.get("overshoot_retries", 0) + 1
                    row_state["overshoot_retries"] = retries
                    if retries > self.REPEAT_DUAL_SLIDER_MAX_OVERSHOOT_RETRIES:
                        logger.warning(
                            f"Combat: dual slider {row} overshot target "
                            f"{goal_value} ({previous}->{current}) {retries} "
                            "times, fail closed"
                        )
                        return self.REPEAT_DUAL_OUTCOME_FAILED
                    logger.warning(
                        f"Combat: dual slider {row} overshot target {goal_value} "
                        f"({previous}->{current}), correcting "
                        f"{retries}/{self.REPEAT_DUAL_SLIDER_MAX_OVERSHOOT_RETRIES}"
                    )

        goal_value = int(row_state.get("goal", target_value))
        ascending = goal_value > current
        button = plus_button if ascending else minus_button
        direction = "plus" if ascending else "minus"
        remaining = abs(goal_value - current)
        step = row_state.get("step")
        if step is not None:
            if step <= 0:
                logger.warning(
                    f"Combat: dual slider {row} invalid step {step}, fail closed"
                )
                return self.REPEAT_DUAL_OUTCOME_FAILED
            if remaining % step != 0:
                if ascending:
                    aligned = current + (remaining // step) * step
                    if aligned <= current:
                        logger.warning(
                            f"Combat: dual slider {row} target {goal_value} "
                            f"unreachable from {current} with step {step}, fail closed"
                        )
                        return self.REPEAT_DUAL_OUTCOME_FAILED
                    logger.warning(
                        f"Combat: dual slider {row} target {goal_value} not "
                        f"divisible by step {step} from {current}; down-align "
                        f"to {aligned}"
                    )
                    row_state["goal"] = goal_value = aligned
                    remaining = aligned - current
                else:
                    logger.warning(
                        f"Combat: dual slider {row} target {goal_value} "
                        f"unreachable from {current} with step {step}, fail closed"
                    )
                    return self.REPEAT_DUAL_OUTCOME_FAILED
            clicks = remaining // step
            if row_state.get("drops", 0) > 0:
                clicks = 1
            clicks = min(clicks, self.REPEAT_DUAL_SLIDER_MAX_BATCH_CLICKS)
        else:
            clicks = 1
        if clicks <= 0:
            return self.REPEAT_DUAL_OUTCOME_FAILED
        passes = row_state.get("passes", 0) + 1
        if passes > self.REPEAT_DUAL_SLIDER_MAX_PASSES:
            logger.warning(
                f"Combat: dual slider {row} exceeded {passes} adjustment passes, fail closed"
            )
            return self.REPEAT_DUAL_OUTCOME_FAILED
        if not self.appear(button):
            misses = row_state.get("misses", 0) + 1
            row_state["misses"] = misses
            if misses >= self.REPEAT_DUAL_SLIDER_BUTTON_MISS_LIMIT:
                logger.warning(
                    f"Combat: dual slider {row} {direction} button missing "
                    f"{misses} times, fail closed"
                )
                return self.REPEAT_DUAL_OUTCOME_FAILED
            return self.REPEAT_DUAL_OUTCOME_PENDING
        row_state["misses"] = 0
        if not self.interval_is_reached(button, interval=0.8):
            return self.REPEAT_DUAL_OUTCOME_PENDING
        row_state["passes"] = passes
        logger.info(
            f"Combat: adjust dual slider {row} {current}->{goal_value} "
            f"({direction} x{clicks})"
        )
        if clicks == 1:
            self.device.click(button)
        else:
            self.device.multi_click(
                button,
                n=clicks,
                interval=self.REPEAT_DUAL_SLIDER_MULTI_CLICK_INTERVAL,
            )
        self.interval_reset(button, interval=0.8)
        row_state["last_value"] = current
        row_state["clicked"] = True
        row_state["clicked_button"] = button
        row_state["pending_clicks"] = (
            int(row_state.get("pending_clicks", 0) or 0) + clicks
        )
        return self.REPEAT_DUAL_OUTCOME_PENDING

    def _repeat_combat_dual_start_allowed(self) -> bool:
        prioritize = getattr(
            self, "_repeat_combat_prepared_prioritize_stamina", None
        )
        if prioritize is None:
            prioritize = self._repeat_prioritize_stamina()
        prioritize = bool(prioritize)
        configured_leif_count = self._repeat_combat_leif_count()
        zero_required = self._repeat_dual_slider_zero_leif_required(
            prioritize,
            configured_leif_count,
        )
        guarded = self._repeat_leif_step() == 1 or zero_required
        if guarded and getattr(self, "_repeat_combat_prepare_token", None) is None:
            logger.warning(
                "Combat: server repeat start requires this round's one-time "
                "preparation credential; refuse to start"
            )
            return False
        dual_layout = bool(
            getattr(self, "_repeat_combat_dual_slider_layout", False)
        )
        if not dual_layout:
            dual_layout = self._is_repeat_dual_slider_layout()
        if not dual_layout:
            return True
        if not getattr(self, "_repeat_combat_dual_slider_verified", False):
            logger.warning(
                "Combat: dual currency sliders not verified; refuse to start "
                "(leaf=0 readback required)"
            )
            return False
        leif_value = getattr(self, "_repeat_combat_prepared_dual_leif", None)
        stamina_value = getattr(
            self, "_repeat_combat_prepared_dual_stamina", None
        )
        if leif_value is None or stamina_value is None:
            logger.warning(
                "Combat: dual currency slider readback missing; refuse to start"
            )
            return False
        if zero_required and int(leif_value) != 0:
            logger.warning(
                f"Combat: dual currency leif slider read {leif_value} "
                "while zero leif is required; refuse to start"
            )
            return False
        if zero_required and prioritize and int(stamina_value) <= 0:
            logger.warning(
                "Combat: dual currency stamina slider is not positive while "
                "owned stamina is prioritized; refuse to start"
            )
            return False
        if not zero_required and int(stamina_value) != 0:
            logger.warning(
                f"Combat: dual currency stamina slider read {stamina_value} "
                "in leaf-funded mode; refuse to start"
            )
            return False
        if not zero_required and int(leif_value) <= 0:
            logger.warning(
                f"Combat: dual currency leif slider read {leif_value} "
                "in leaf-funded mode; refuse to start"
            )
            return False
        return True

    def _repeat_combat_dual_guard_required(self) -> bool:
        prioritize = getattr(
            self, "_repeat_combat_prepared_prioritize_stamina", None
        )
        if prioritize is None:
            prioritize = self._repeat_prioritize_stamina()
        return (
            self._repeat_leif_step() == 1
            or self._repeat_dual_slider_zero_leif_required(
                bool(prioritize),
                self._repeat_combat_leif_count(),
            )
        )

    def _clear_repeat_combat_dual_prepare_gate(self) -> None:
        self._repeat_combat_dual_slider_verified = False
        self._repeat_combat_prepared_dual_stamina = None
        self._repeat_combat_prepared_dual_leif = None
        self._repeat_combat_prepare_token = None

    def _invalidate_repeat_combat_dual_state(self) -> None:
        self._clear_repeat_combat_dual_prepare_gate()
        self._repeat_combat_dual_slider_layout = False
        self._repeat_combat_dual_reserved_stamina = None
        self._repeat_combat_prepared_leif_count = 0
        self._repeat_combat_estimated_duration = timedelta()

    def _ensure_repeat_leif_count(self, requested: int) -> bool:
        if requested <= 0:
            logger.warning(
                f"Combat: refuse to configure non-positive repeat leif count ({requested})"
            )
            return False
        current, maximum = self._ocr_repeat_leif_counter()
        step = self._repeat_leif_step()
        # The denominator belongs to this pet. Re-read it after every click
        # and cap this batch without changing the user's remaining allowance.
        if (
            not step <= current <= maximum <= self._repeat_leif_counter_max()
            or current % step
        ):
            return False

        # Clamp in Leif units, then remove an incomplete run at the upper
        # boundary. Never accept an odd Dimensional OCR value or translate a
        # two-Leif difference into two clicks: that would overshoot the budget.
        maximum = maximum // step * step
        target = min(max(requested, step), maximum) // step * step
        if current == target:
            logger.attr("RepeatCombatLeifTarget", target)
            self._repeat_combat_prepared_leif_count = target
            return True

        # MINIMUM/MAX are not just endpoint buttons. They are shortcuts into a
        # nearer part of the counter when the current value is far away from
        # the target. Re-evaluating after every screenshot keeps this retryable
        # when a shortcut click is dropped by the emulator.
        action = plan_server_repeat_counter_action(current, target, maximum, step)
        if action == "minimum":
            if self.appear_then_click(REPEAT_COMBAT_TIMES_MINIMUM, interval=1):
                logger.info(
                    f"Combat: use minimum shortcut for repeat leif count {current}->{target}"
                )
            return False
        if action == "maximum":
            if self.appear_then_click(REPEAT_COMBAT_TIMES_MAX, interval=1):
                logger.info(
                    f"Combat: use maximum shortcut for repeat leif count {current}->{target}"
                )
            return False

        diff = target - current
        button = REPEAT_COMBAT_TIMES_PLUS if diff > 0 else REPEAT_COMBAT_TIMES_MINUS
        if self.appear(button) and self.interval_is_reached(button, interval=0.8):
            logger.info(f"Combat: adjust repeat leif count {current}->{target}")
            self.device.multi_click(button, n=abs(diff) // step, interval=(0.2, 0.3))
            self.interval_reset(button, interval=0.8)
        return False

    def _ocr_repeat_remaining_duration(self) -> timedelta:
        dual_layout = bool(
            getattr(self, "_repeat_combat_dual_slider_layout", False)
        ) or self._is_repeat_dual_slider_layout()
        button = OCR_REMAINING_TIME_DUAL if dual_layout else OCR_REMAINING_TIME
        duration = Duration(
            button,
            lang=self._ocr_lang(),
            name="RepeatCombatRemainingTime",
        ).ocr_single_line(self.device.image)
        logger.attr("RepeatCombatRemainingSeconds", int(duration.total_seconds()))
        return duration

    def _ocr_repeat_expected_runs(self) -> int | None:
        try:
            raw_text = OcrWhiteLetterOnComplexBackground(
                OCR_REPEAT_COMPLETION_COUNT,
                lang=self._ocr_lang(),
                name="RepeatCombatExpectedRuns",
            ).ocr_single_line(self.device.image)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            logger.warning(
                "Combat: repeat expected completion OCR failed, fail closed"
            )
            return None
        if not isinstance(raw_text, str):
            logger.warning(
                "Combat: repeat expected completion OCR returned no text"
            )
            return None
        compact = re.sub(r"\s+", "", raw_text)
        matched = re.fullmatch(r"预计完成[:：]约(\d+)次", compact)
        if matched is None:
            logger.warning(
                f"Combat: repeat expected completion OCR unreadable {raw_text!r}"
            )
            return None
        value = int(matched.group(1))
        logger.attr("RepeatCombatExpectedRuns", value)
        return value

    def _match_repeat_resource_icon(self, key: str) -> tuple[int, int] | None:
        icon = SERVER_REPEAT_RESOURCE_ICONS[key]
        icon.load_search(OCR_STAMINA_BAR.area)
        # These are intentionally tiny, unique glyphs. A 0.75 threshold keeps
        # matching stable across the bright and dim menu variants while the
        # strict left-to-right layout check below prevents slot confusion.
        if not icon.match_template(self.device.image, similarity=0.75):
            return None
        return tuple(int(value) for value in icon.button_offset)

    def _ocr_server_repeat_held_currency_row(
        self,
    ) -> dict[str, ResourceBarValue] | None:
        """Read Origin 8.8 repeat-popup held-currency row (``持有货币``) fail-closed."""
        label_ocr = OcrWhiteLetterOnComplexBackground(
            REPEAT_HELD_CURRENCY_LABEL_BUTTON,
            lang=self._ocr_lang(),
            name="RepeatCombatHeldCurrencyLabel",
        )
        label_results = label_ocr.detect_and_ocr(self.device.image)
        label_text = " ".join(
            str(getattr(row, "ocr_text", "") or "").strip()
            for row in label_results
            if str(getattr(row, "ocr_text", "") or "").strip()
        )
        compact_label = "".join(label_text.split()).lower()
        if not compact_label or "消耗" in compact_label:
            return None
        if not any(kw in compact_label for kw in REPEAT_HELD_CURRENCY_KEYWORDS):
            return None

        primary_key = (
            "spectral_core"
            if self._dungeon_domain() == "Hunt" and self._combat_grade() == "Dimensional"
            else "stamina"
        )
        parsed: dict[str, ResourceBarValue] = {}
        raw_texts: list[str] = []
        for key, area in (
            (primary_key, REPEAT_HELD_PRIMARY_VALUE_AREA),
            ("leif", REPEAT_HELD_LEIF_VALUE_AREA),
        ):
            crop = self.image_crop(area, copy=False)
            text = OcrResourceBar(
                OCR_STAMINA_BAR,
                lang=self._ocr_lang(),
                name=f"RepeatCombatResource.{key}",
            ).ocr_single_line(crop, direct_ocr=True)
            raw_texts.append(f"{key}={text}")
            value = parse_resource_bar_text(text, SERVER_REPEAT_RESOURCE_SPECS[key])
            if value is None:
                logger.attr("RepeatCombatResourceMode", "held_currency_row_failed")
                logger.attr("RepeatCombatResourceTexts", raw_texts)
                return None
            parsed[key] = value

        logger.attr("RepeatCombatResourceMode", "held_currency_row")
        logger.attr("RepeatCombatResourceTexts", raw_texts)
        return parsed

    def _ocr_server_repeat_resources(self) -> dict[str, ResourceBarValue] | None:
        offsets = {
            key: self._match_repeat_resource_icon(key)
            for key in ("stamina", "spectral_core", "leif")
        }
        primary = [
            key for key in ("stamina", "spectral_core") if offsets[key] is not None
        ]
        icon_log = [
            f"{key}={offsets[key] if offsets[key] is not None else 'miss'}"
            for key in offsets
        ]
        if len(primary) != 1 or offsets["leif"] is None:
            held_parsed = self._ocr_server_repeat_held_currency_row()
            if held_parsed is not None:
                return held_parsed
            logger.attr("RepeatCombatResourceIcons", icon_log)
            return None

        layout = (primary[0], "leif")
        parsed = {}
        raw_texts = []
        for index, key in enumerate(layout):
            icon = SERVER_REPEAT_RESOURCE_ICONS[key]
            offset = offsets[key]
            assert offset is not None
            icon_area = tuple(
                value + delta for value, delta in zip(icon.area, (*offset, *offset))
            )
            left = max(OCR_STAMINA_BAR.area[0], icon_area[2] - 2)
            if index + 1 < len(layout):
                next_key = layout[index + 1]
                next_icon = SERVER_REPEAT_RESOURCE_ICONS[next_key]
                next_offset = offsets[next_key]
                assert next_offset is not None
                next_area = tuple(
                    value + delta
                    for value, delta in zip(
                        next_icon.area, (*next_offset, *next_offset)
                    )
                )
                right = next_area[0] - 6
            else:
                right = OCR_STAMINA_BAR.area[2]

            if right <= left:
                logger.attr("RepeatCombatResourceIcons", icon_log)
                return None

            crop = self.image_crop(
                (left, OCR_STAMINA_BAR.area[1], right, OCR_STAMINA_BAR.area[3]),
                copy=False,
            )
            text = OcrResourceBar(
                OCR_STAMINA_BAR,
                lang=self._ocr_lang(),
                name=f"RepeatCombatResource.{key}",
            ).ocr_single_line(crop, direct_ocr=True)
            raw_texts.append(f"{key}={text}")
            value = parse_resource_bar_text(text, SERVER_REPEAT_RESOURCE_SPECS[key])
            if value is None:
                logger.attr("RepeatCombatResourceIcons", icon_log)
                logger.attr("RepeatCombatResourceTexts", raw_texts)
                return None
            parsed[key] = value

        logger.attr("RepeatCombatResourceIcons", icon_log)
        logger.attr("RepeatCombatResourceTexts", raw_texts)
        return parsed

    def _update_prepare_resource_snapshot(self, skip_first_screenshot=True):
        logger.hr("Combat Prepare Resources", level=2)
        timeout = Timer(self.COMBAT_PREPARE_TIMEOUT_SECONDS, count=90).start()

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning("Combat: server repeat resource snapshot timeout")
                return None

            if self._is_prepare_page():
                if self._is_repeat_combat_unavailable():
                    logger.info(
                        "Combat: server repeat combat is locked for this stage; "
                        "skip repeat setup for the current run"
                    )
                    return {REPEAT_RESOURCE_SNAPSHOT_UNAVAILABLE: True}
                if self.appear_then_click(REPEAT_COMBAT_MENU, interval=1):
                    logger.info("Combat: open server repeat menu for resource snapshot")
                    timeout.reset()
                    continue

            if self._is_repeat_menu_open():
                parsed = self._ocr_server_repeat_resources()
                if parsed is not None:
                    self.write_resource_bar_status(parsed, source="server_repeat")
                    # Resource OCR and repeat settings share this window. Keep
                    # it open so the next state loop can continue directly on
                    # the battle-settings tab instead of closing and reopening
                    # the exact same overlay.
                    return parsed

            if self._handle_repeat_count_overlay_additional():
                timeout.reset()
                continue

    def _prepare_repeat_combat(
        self,
        skip_first_screenshot=True,
        use_max=False,
        clamp_to_counter=False,
        affordable_count: int | None = None,
        completed_count: int = 0,
        leif_count: int | None = None,
        prioritize_stamina: bool | None = None,
        available_stamina: int | None = None,
    ) -> bool:
        """Configure resources, read duration, then leave gear settings ready.

        Pages:
            in: prepare page or either server-repeat settings tab.
            out: gear settings tab with all requested options confirmed.
        """
        logger.hr("Combat Prepare Server Repeat", level=2)
        timeout = Timer(self.REPEAT_MENU_TIMEOUT_SECONDS, count=120).start()
        duration_retry = Timer(3, count=8).clear()
        stage = "open"
        slider_scan: dict[str, int] = {}
        toggle_clicks: dict[str, int] = {}
        dual_state: dict[str, dict] = {}
        dual_targets: tuple[int, int] | None = None
        self._repeat_combat_estimated_duration = timedelta()
        self._repeat_combat_prepared_leif_count = 0
        self._repeat_combat_dual_slider_layout = False
        self._repeat_combat_dual_slider_verified = False
        self._repeat_combat_prepared_dual_stamina = None
        self._repeat_combat_prepared_dual_leif = None
        self._repeat_combat_prepare_token = None
        self._repeat_combat_dual_reserved_stamina = None
        effective_prioritize_stamina = (
            self._repeat_prioritize_stamina()
            if prioritize_stamina is None
            else bool(prioritize_stamina)
        )
        self._repeat_combat_prepared_prioritize_stamina = effective_prioritize_stamina
        configured_leif_count = self._repeat_combat_leif_count()
        requested_leif_count = (
            configured_leif_count if leif_count is None else leif_count
        )
        if requested_leif_count <= 0:
            logger.info(
                "Combat: requested repeat leif count <= 0, refuse to prepare server repeat"
            )
            return False
        if configured_leif_count <= 0 and not effective_prioritize_stamina:
            logger.warning(
                "Combat: RepeatCombatLeifCount <= 0 forbids leaf-funded server repeat, refuse to prepare"
            )
            return False
        strict_prioritize_stamina = effective_prioritize_stamina and (
            prioritize_stamina is True or configured_leif_count <= 0
        )
        dual_zero_leif_required = self._repeat_dual_slider_zero_leif_required(
            effective_prioritize_stamina,
            configured_leif_count,
        )

        def invalidate_popup_progress() -> None:
            nonlocal stage, dual_targets
            self._invalidate_repeat_combat_dual_state()
            dual_state.clear()
            dual_targets = None
            slider_scan.clear()
            toggle_clicks.clear()
            duration_retry.clear()
            stage = "battle_tab"

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning(
                    f"Combat: configure server repeat timeout at stage={stage}"
                )
                return False

            if self._is_prepare_page():
                self._raise_if_repeat_combat_unavailable()
                invalidate_popup_progress()
                if self.appear_then_click(REPEAT_COMBAT_MENU, interval=1):
                    logger.info("Combat: open server repeat settings")
                    timeout.reset()
                    continue

            if not self._is_repeat_menu_open():
                if self._handle_repeat_count_overlay_additional():
                    invalidate_popup_progress()
                    timeout.reset()
                elif stage not in ("open", "battle_tab"):
                    invalidate_popup_progress()
                continue

            if self._handle_repeat_count_overlay_additional():
                invalidate_popup_progress()
                timeout.reset()
                continue

            if stage == "open":
                stage = "battle_tab"

            if stage == "battle_tab":
                if self._is_repeat_battle_tab():
                    if self._is_repeat_dual_slider_layout():
                        if self._repeat_leif_step() != 1:
                            logger.warning(
                                "Combat: dual currency slider layout is not verified "
                                "for two-step hunt, fail closed"
                            )
                            return False
                        if not self._repeat_dual_slider_icons_confirmed():
                            return False
                        self._repeat_combat_dual_slider_layout = True
                        stage = "dual_currency"
                    else:
                        stage = "stamina"
                    continue
                if self.appear_then_click(TAB_AUTO_BATTLE_SETTINGS, interval=1):
                    timeout.reset()
                    continue

            if stage == "dual_currency":
                if dual_targets is None:
                    dual_targets = self._plan_repeat_dual_slider_targets(
                        requested_leif_count=requested_leif_count,
                        prioritize_stamina=effective_prioritize_stamina,
                        configured_leif_count=configured_leif_count,
                        available_stamina=available_stamina,
                    )
                    if dual_targets is None:
                        return False
                    logger.attr("CombatRepeatDualStaminaTarget", dual_targets[0])
                    logger.attr("CombatRepeatDualLeifTarget", dual_targets[1])
                leif_outcome = self._ensure_repeat_dual_slider_value(
                    "leif",
                    dual_targets[1],
                    REPEAT_DUAL_LEIF_MINUS,
                    REPEAT_DUAL_LEIF_PLUS,
                    dual_state,
                    zero_required=dual_zero_leif_required,
                )
                if leif_outcome == self.REPEAT_DUAL_OUTCOME_FAILED:
                    return False
                if leif_outcome != self.REPEAT_DUAL_OUTCOME_READY:
                    if dual_state.get("leif", {}).get("clicked"):
                        timeout.reset()
                    continue
                stamina_outcome = self._ensure_repeat_dual_slider_value(
                    "stamina",
                    dual_targets[0],
                    REPEAT_DUAL_STAMINA_MINUS,
                    REPEAT_DUAL_STAMINA_PLUS,
                    dual_state,
                    allow_cap=dual_zero_leif_required,
                )
                if stamina_outcome == self.REPEAT_DUAL_OUTCOME_FAILED:
                    return False
                if stamina_outcome != self.REPEAT_DUAL_OUTCOME_READY:
                    if dual_state.get("stamina", {}).get("clicked"):
                        timeout.reset()
                    continue
                if dual_zero_leif_required and dual_targets[1] != 0:
                    logger.warning(
                        "Combat: dual currency zero-leif target mismatch, fail closed"
                    )
                    return False
                actual_leif = int(
                    dual_state.get("leif", {}).get(
                        "achieved_value", dual_targets[1]
                    )
                )
                actual_stamina = int(
                    dual_state.get("stamina", {}).get(
                        "achieved_value", dual_targets[0]
                    )
                )
                if dual_zero_leif_required and actual_leif != 0:
                    logger.warning(
                        f"Combat: dual currency leif readback {actual_leif} "
                        "is nonzero; fail closed"
                    )
                    return False
                if dual_zero_leif_required:
                    stamina_cost = self._combat_stage_stamina_cost()
                    available = self._repeat_dual_slider_available_stamina(
                        available_stamina
                    )
                    expected_runs = (
                        actual_stamina // int(stamina_cost)
                        if isinstance(stamina_cost, int)
                        and not isinstance(stamina_cost, bool)
                        and stamina_cost > 0
                        else None
                    )
                    observed_runs = self._ocr_repeat_expected_runs()
                    if (
                        observed_runs is None
                        or expected_runs is None
                        or observed_runs != expected_runs
                        or observed_runs <= 0
                        or available is None
                        or observed_runs * int(stamina_cost) > available
                    ):
                        checks = dual_state.get("_expected_runs_checks", 0) + 1
                        dual_state["_expected_runs_checks"] = checks
                        logger.warning(
                            "Combat: dual slider expected completion "
                            f"mismatch (observed={observed_runs}, "
                            f"planned={expected_runs}, cost={stamina_cost}, "
                            f"available={available}), retry {checks}/"
                            f"{self.REPEAT_DUAL_SLIDER_MAX_OCR_FAILURES}"
                        )
                        if checks >= self.REPEAT_DUAL_SLIDER_MAX_OCR_FAILURES:
                            return False
                        continue
                    logger.attr(
                        "CombatRepeatDualExpectedRuns", observed_runs
                    )
                self._repeat_combat_dual_slider_verified = True
                self._repeat_combat_prepared_dual_stamina = actual_stamina
                self._repeat_combat_prepared_dual_leif = actual_leif
                self._repeat_combat_dual_reserved_stamina = actual_stamina
                if dual_zero_leif_required:
                    self._repeat_combat_prepared_leif_count = max(
                        1, actual_stamina // SERVER_REPEAT_LEIF_STAMINA
                    )
                else:
                    self._repeat_combat_prepared_leif_count = max(
                        actual_leif, 1
                    )
                duration_retry.reset()
                stage = "duration"
                continue

            if stage == "stamina":
                toggle_label = f"prioritize {self._repeat_owned_resource_label()}"
                if self._ensure_repeat_toggle(
                    effective_prioritize_stamina,
                    PRIORITIZE_OWNED_STAMINA_ON,
                    PRIORITIZE_OWNED_STAMINA_OFF,
                    toggle_label,
                    click_state=toggle_clicks,
                    max_clicks=self.REPEAT_STAMINA_TOGGLE_MAX_CLICKS,
                    fail_on_unchanged=strict_prioritize_stamina,
                ):
                    stage = "leif"
                elif f"{toggle_label}:failed" in toggle_clicks:
                    return False
                continue

            if stage == "leif":
                if self._ensure_repeat_leif_count(requested_leif_count):
                    # The duration belongs to the confirmed resource settings
                    # on this tab. Read it before leaving: the same start
                    # control is available on the gear tab, so returning here
                    # after gear configuration only adds a redundant click.
                    duration_retry.reset()
                    stage = "duration"
                continue

            if stage == "duration":
                duration = self._ocr_repeat_remaining_duration()
                if duration.total_seconds() > 0:
                    self._repeat_combat_estimated_duration = duration
                    logger.info(f"Combat: server repeat estimated duration={duration}")
                    stage = "gear_tab"
                elif duration_retry.reached():
                    logger.warning(
                        "Combat: repeat remaining time OCR failed, use short polling"
                    )
                    stage = "gear_tab"
                else:
                    continue

            if stage == "gear_tab":
                if self._is_repeat_gear_tab():
                    stage = "gear_mode"
                    continue
                if self.appear_then_click(TAB_AUTO_GEAR_SORT_SETTINGS, interval=1):
                    timeout.reset()
                    continue

            if stage == "gear_mode":
                if self._ensure_repeat_gear_mode():
                    stage = "equipment_score"
                continue

            if stage == "equipment_score":
                if self._ensure_repeat_slider(
                    "equipment_score",
                    self._repeat_equipment_score(),
                    OCR_EQUIPMENT_SCORE,
                    slider_scan,
                ):
                    stage = "hero_filter"
                continue

            if stage == "hero_filter":
                if self._ensure_repeat_speed("hero_speed", slider_scan):
                    stage = "legendary_filter"
                continue

            if stage == "legendary_filter":
                if self._ensure_repeat_speed("legendary_speed", slider_scan):
                    stage = "flat_main_stat"
                continue

            if stage == "flat_main_stat":
                enabled = bool(
                    getattr(
                        self.config, "Combat_RepeatCombatFlatMainStatExceptSpeed", True
                    )
                )
                if self._ensure_repeat_toggle(
                    enabled,
                    FLAT_MAIN_STAT_EXCEPT_SPEED_ON,
                    FLAT_MAIN_STAT_EXCEPT_SPEED_OFF,
                    "flat main stat except speed",
                ):
                    stage = "otherworld_legendary"
                continue

            if stage == "otherworld_legendary":
                enabled = bool(
                    getattr(
                        self.config,
                        "Combat_RepeatCombatExcludeOtherworldLegendary",
                        False,
                    )
                )
                if self._ensure_repeat_toggle(
                    enabled,
                    EXCLUDE_OTHERWORLD_LEGENDARY_ON,
                    EXCLUDE_OTHERWORLD_LEGENDARY_OFF,
                    "exclude otherworld legendary",
                ):
                    self._repeat_combat_prepare_token = object()
                    return True
                continue

    def _run_repeat_combat(self, skip_first_screenshot=True) -> bool:
        logger.info("Combat: start server repeat combat")
        timeout = Timer(self.COMBAT_RUN_TIMEOUT_SECONDS, count=240).start()
        rejection_confirm = Timer(3, count=2).clear()
        start_clicked = False
        self._repeat_combat_start_rejected = False

        try:
            while 1:
                if skip_first_screenshot:
                    skip_first_screenshot = False
                else:
                    self.device.screenshot()

                if timeout.reached():
                    logger.warning("Combat: start server repeat combat timeout")
                    return False

                self._raise_if_package_full()

                if start_clicked and self._has_repeat_combat_check():
                    duration = getattr(
                        self, "_repeat_combat_estimated_duration", timedelta()
                    )
                    if duration.total_seconds() > 0:
                        self._repeat_combat_expected_finish_at = (
                            datetime.now()
                            + duration
                            + timedelta(minutes=self.REPEAT_FINISH_BUFFER_MINUTES)
                        )
                    else:
                        self._repeat_combat_expected_finish_at = None
                    logger.info("Combat: server repeat combat accepted")
                    return True

                if self._is_repeat_menu_open() and self.match_template_color(
                        REPEAT_START,
                        interval=self.COMBAT_START_INTERVAL_SECONDS,
                        threshold=self.COMBAT_STATE_COLOR_THRESHOLD,
                    ):
                    if not self._repeat_combat_dual_start_allowed():
                        return False
                    if not self._authorize_repeat_combat_start("RepeatCombatStart"):
                        return False
                    # Preparation is read-only with respect to currencies.
                    # Only this potentially consuming action invalidates the
                    # snapshot, before dispatch so interrupted runs stay safe.
                    ResourceCoordinator(self.config).invalidate("stamina", "leif")
                    self.device.click(REPEAT_START)
                    logger.info("Combat: request server repeat combat")
                    self._record_combat_stamina_spend(
                        self._repeat_combat_stamina_cost()
                    )
                    start_clicked = True
                    timeout.reset()
                    continue

                if self.appear(POPUP_CONFIRM, interval=1):
                    if self._repeat_combat_dual_guard_required() and not start_clicked:
                        logger.warning(
                            "Combat: confirmation popup recovered before REPEAT_START "
                            "in this round (sliders obscured); refuse to confirm"
                        )
                        return False
                    if not self._repeat_combat_dual_start_allowed():
                        return False
                    if not start_clicked:
                        if not self._authorize_repeat_combat_start(
                            "RepeatCombatConfirm"
                        ):
                            return False
                        self._record_combat_stamina_spend(
                            self._repeat_combat_stamina_cost()
                        )
                    # A resumed Dimensional invocation may begin at the
                    # confirmation dialog; guarded step-1/zero-leif runs must
                    # have clicked REPEAT_START in this invocation first.
                    ResourceCoordinator(self.config).invalidate("stamina", "leif")
                    self.device.click(POPUP_CONFIRM)
                    logger.info("Combat: confirm server repeat combat")
                    start_clicked = True
                    timeout.reset()
                    continue

                if self.handle_ui_recovery():
                    timeout.reset()
                    continue
                if self._repeat_combat_start_rejected:
                    if rejection_confirm.reached():
                        logger.warning(
                            "Combat: server repeat start rejected by dialog; defer retry"
                        )
                        return False
                    continue
                if self.appear(TOUCH_TO_CLOSE):
                    if self.handle_touch_to_close(interval=1):
                        logger.warning(
                            "Combat: server repeat start rejected by dialog; "
                            "close popup and confirm next frame"
                        )
                        self._repeat_combat_start_rejected = True
                        rejection_confirm.reset()
                        continue
                    continue
        finally:
            self._clear_repeat_combat_dual_prepare_gate()

    def _is_repeat_result_window(self) -> bool:
        return self.match_template_luma(
            SETTLEMENT_WINDOW_CHECK,
            similarity=self.COMBAT_CHECK_SIMILARITY,
        )

    def _is_repeat_combat_running_window(self) -> bool:
        # The running detail and completed result share the same window title.
        # Only the Interrupt control proves this is still an active run; it is
        # a state marker here and must never be clicked to dismiss the window.
        return (
            self._uses_server_repeat_combat()
            and self._is_repeat_result_window()
            and self.match_template_luma(
                SETTLEMENT_INTERRUPT,
                similarity=self.COMBAT_CHECK_SIMILARITY,
            )
        )

    def _is_repeat_combat_over(self) -> bool:
        return self.match_template_luma(
            REPEAT_COMBAT_OVER,
            similarity=self.COMBAT_CHECK_SIMILARITY,
        )

    def _has_repeat_combat_check(self) -> bool:
        return self.match_template_luma(
            REPEAT_COMBAT_CHECK,
            similarity=self.COMBAT_CHECK_SIMILARITY,
        )

    def _repeat_combat_return_page(self):
        """Recognize a page that can open the background-repeat overlay.

        Callers must check result/reward overlays first: a page's own marker
        can remain visible behind them. Use the same explicit page capability
        as startup precheck, including the shop, instead of assuming that
        closing settlement always returns to main. Re-read the current image;
        ui_current may refer to a page visited by an earlier task.
        """
        for page in Page.iter_pages():
            if page.background_repeat_check and self.ui_page_appear(page, interval=0):
                return page
        return None

    def _refresh_repeat_combat_progress(self) -> bool:
        progress = read_repeat_combat_progress(self.device.image, self._ocr_lang())
        if progress is None:
            return False

        session = dict(self._combat_runtime_session())
        now = datetime.now()
        session["progress"] = {
            "completed": progress.completed,
            "total": progress.total,
            "elapsed_seconds": int(progress.elapsed.total_seconds()),
            "observed_at": now.isoformat(timespec="seconds"),
        }
        remaining = progress.estimated_remaining
        if remaining is not None:
            target = now + remaining + timedelta(minutes=self.REPEAT_FINISH_BUFFER_MINUTES)
            session["expected_finish_at"] = target.isoformat(timespec="seconds")
            logger.attr("RepeatCombatEstimatedRemaining", remaining)
            logger.attr("CombatRepeatExpectedFinishAt", target)
        else:
            session.pop("expected_finish_at", None)
            logger.info("Combat: repeat progress has no timing sample, use short polling")
        # Preserve ownership, urgent-task continuation and active status.
        # Neither a full counter nor a zero time may settle or clear a run.
        self._combat_runtime_set(session)
        return True

    def _repeat_combat_future_finish(self) -> datetime | None:
        raw = self._combat_runtime_session().get("expected_finish_at")
        if isinstance(raw, str):
            try:
                target = datetime.fromisoformat(raw)
            except ValueError:
                return None
            if target.tzinfo is None and target > datetime.now():
                return target
        return None

    def _watch_repeat_combat(self, skip_first_screenshot=True) -> str:
        """Settle a background run and confirm its underlying page is usable.

        Pages:
            in: A background-repeat toolbar page, or its settlement overlay.
            out: A recognized toolbar page after settlement, or an unfinished
                state when returning running/lost for the caller to handle.
        """
        logger.info("Combat: watch server repeat combat")
        timeout = Timer(self.COMBAT_WATCH_TIMEOUT_SECONDS, count=60).start()
        stage = "watch"
        processing_seen = False
        progress_read = False
        progress_retry = Timer(3, count=8).clear()
        finish_confirm = Timer(0.4, count=2).clear()
        missing_check_confirm = Timer(
            self.COMBAT_MISSING_CHECK_CONFIRM_SECONDS, count=2
        ).clear()

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning(
                    "Combat: server repeat watch timeout, keep session active"
                )
                return "running"

            if self._handle_dungeon_network_error(interval=1):
                # Keep the active session and original deadline. The first
                # clear frame can show settlement, the battle, or the title.
                finish_confirm.clear()
                missing_check_confirm.clear()
                continue

            # The same window title is used while running and after finishing.
            # Handle the positive Interrupt marker before any settlement click;
            # never press Interrupt and never infer completion from OCR alone.
            if self._is_repeat_combat_running_window():
                if self.appear(TOUCH_TO_CLOSE):
                    self.appear_then_click(TOUCH_TO_CLOSE, interval=1)
                    continue
                if stage != "running_detail":
                    stage = "running_detail"
                    progress_read = False
                    progress_retry.reset()
                    timeout.reset()
                finish_confirm.clear()
                missing_check_confirm.clear()
                if not progress_read:
                    progress_read = self._refresh_repeat_combat_progress()
                    if not progress_read and not progress_retry.reached():
                        continue
                    if not progress_read:
                        logger.warning("Combat: repeat progress OCR failed, keep existing schedule")
                        progress_read = True
                # This generic X is valid here only after the active-run
                # window is positively identified. Do not use it for rewards.
                if self.appear_then_click(AD_BUFF_X_CLOSE, interval=1):
                    logger.info("Combat: close running repeat detail")
                continue

            # The full 结算中 label also matches the shorter 结算 template,
            # even through the loading overlay. It owns the frame, including
            # when resuming a detail or waiting for the result to close. Once
            # accepted, this session must not resubmit on stale frames, nor
            # can repeated processing frames extend the watch indefinitely.
            if self.appear(SETTLEMENT_PROCESSING):
                if not processing_seen:
                    processing_seen = True
                    timeout.reset()
                stage = "settlement"
                finish_confirm.clear()
                continue

            if stage == "running_detail":
                if self._is_repeat_result_window() or self._is_repeat_combat_over():
                    stage = "settlement"
                    continue
                if (
                    self._has_repeat_combat_check()
                    and self._repeat_combat_return_page() is not None
                ):
                    return "running"
                continue

            if stage in ("watch", "open_detail"):
                if self.appear_then_click(REPEAT_COMBAT_OVER, interval=1):
                    logger.info("Combat: server repeat complete, open settlement")
                    stage = "settlement"
                    timeout.reset()
                    continue
                if self._is_repeat_result_window():
                    stage = "settlement"
                    timeout.reset()
                    continue
                if self._is_repeat_combat_running():
                    missing_check_confirm.clear()
                    if stage == "watch" and self._repeat_combat_future_finish() is not None:
                        logger.info("Combat: server repeat combat still running")
                        return "running"
                    # Adopted sessions have no menu duration; expired estimates
                    # also need a fresh sample. Keep screenshotting until the
                    # detail opens, including when a click is dropped.
                    if self.appear_then_click(REPEAT_COMBAT_CHECK, interval=1):
                        logger.info("Combat: open running repeat detail for progress")
                        stage = "open_detail"
                    continue
                if self.appear(TOUCH_TO_CLOSE):
                    missing_check_confirm.clear()
                    if self.handle_touch_to_close(interval=1):
                        timeout.reset()
                    continue
                # Opening the detail can temporarily hide both the toolbar
                # marker and the window title. A visible underlying page is
                # not evidence that this known active session disappeared.
                if stage == "open_detail":
                    continue
                if self._repeat_combat_return_page() is not None:
                    if not missing_check_confirm.started():
                        missing_check_confirm.start()
                    elif missing_check_confirm.reached():
                        logger.warning("Combat: server repeat marker disappeared")
                        return "lost"
                else:
                    missing_check_confirm.clear()
                if self._handle_dungeon_additional():
                    timeout.reset()
                    continue

            if stage == "settlement":
                # Only the enabled button may be retried before acceptance.
                if not processing_seen and self.match_template_color(SETTLEMENT_SETTLE, interval=1):
                    self.device.click(SETTLEMENT_SETTLE)
                    logger.info("Combat: settle server repeat rewards")
                    timeout.reset()
                    continue
                if self.handle_touch_to_close(interval=1):
                    logger.info("Combat: close server repeat settlement summary")
                    timeout.reset()
                    continue
                if self.appear_then_click(SETTLEMENT_CLOSE, interval=1):
                    logger.info("Combat: close server repeat settlement")
                    stage = "finish"
                    timeout.reset()
                    continue
                if self.appear_then_click(REPEAT_COMBAT_OVER, interval=1):
                    timeout.reset()
                    continue
                # Keep the settlement state scoped to the known result
                # controls and TOUCH_TO_CLOSE; generic popup handling may
                # incorrectly click an advertisement close asset here.

            if stage == "finish":
                # Recognition must remain active during a click cooldown.
                # The shop marker can still match behind a reward popup; a
                # throttled close click is not evidence that it disappeared.
                # Any visible overlay also invalidates earlier clean frames.
                if self.appear(TOUCH_TO_CLOSE):
                    finish_confirm.clear()
                    if self.handle_touch_to_close(interval=1):
                        logger.info("Combat: close server repeat settlement summary")
                        timeout.reset()
                    continue
                if self.appear(SETTLEMENT_SETTLE):
                    finish_confirm.clear()
                    stage = "settlement"
                    continue
                if self._is_repeat_result_window() or self.appear(SETTLEMENT_CLOSE):
                    finish_confirm.clear()
                    if self.appear_then_click(SETTLEMENT_CLOSE, interval=1):
                        timeout.reset()
                    continue
                if self._is_repeat_combat_over():
                    finish_confirm.clear()
                    stage = "settlement"
                    continue
                if self._is_repeat_combat_running():
                    return "running"
                return_page = self._repeat_combat_return_page()
                if return_page is not None:
                    if not finish_confirm.started():
                        finish_confirm.start()
                    elif finish_confirm.reached():
                        logger.info(f"Combat: server repeat settlement finished on {return_page}")
                        return "finished"
                    continue
                else:
                    finish_confirm.clear()
                if self._is_in_dungeon_context() and self.appear_then_click(
                    BACK, interval=1
                ):
                    timeout.reset()
                    continue

    def _combat_runtime_build(self) -> dict:
        session = super()._combat_runtime_build()
        if not self._uses_server_repeat_combat():
            return session
        session["mode"] = "repeat_server"
        expected = getattr(self, "_repeat_combat_expected_finish_at", None)
        if isinstance(expected, datetime):
            session["expected_finish_at"] = expected.isoformat(timespec="seconds")
        return session

    def _combat_runtime_build_detected_existing(self) -> dict:
        session = super()._combat_runtime_build_detected_existing()
        if self._uses_server_repeat_combat():
            session["mode"] = "repeat_server"
        return session

    def _delay_running_repeat_combat(self) -> None:
        if not self._uses_server_repeat_combat():
            self.config.task_delay(minute=self.COMBAT_BACKGROUND_CHECK_MINUTES)
            return

        target = self._repeat_combat_future_finish()
        if target is not None:
            logger.attr("CombatRepeatExpectedFinishAt", target)
            self.config.task_delay(target=target)
            return

        self.config.task_delay(minute=self.COMBAT_BACKGROUND_CHECK_MINUTES)
