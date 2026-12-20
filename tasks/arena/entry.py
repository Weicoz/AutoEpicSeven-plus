from datetime import datetime, time, timedelta, timezone

from module.base.decorator import Config
from module.base.timer import Timer
from module.config.server import get_server_update
from module.logger import logger
from tasks.arena.assets.assets_arena import (
    ARENA_CHECK,
    ARENA_COMMON_ENTRY,
    SETTLING_INFO_ICON,
)
from tasks.arena.assets.assets_arena_weekly_rewards import WEEKLY_REWARDS_SKYSTONE
from tasks.arena.weekly_rewards import ArenaWeeklyRewardsMixin
from tasks.base.page import page_arena_hub

ARENA_SETTLING_TIMEZONE = timezone(timedelta(hours=8), name="UTC+8")
ARENA_DEFAULT_SERVER_UPDATE = "02:00"
ARENA_SETTLING_WINDOW = timedelta(hours=6)


def _normalize_arena_time(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(ARENA_SETTLING_TIMEZONE)
    if now.tzinfo is None:
        return now.replace(tzinfo=ARENA_SETTLING_TIMEZONE)
    return now.astimezone(ARENA_SETTLING_TIMEZONE)


def _parse_server_update(server_update: str | list[str] | tuple[str, ...] | None) -> time:
    raw = server_update
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else None
    token = str(raw or ARENA_DEFAULT_SERVER_UPDATE).replace(" ", "").split(",")[0]
    try:
        hour_text, minute_text = token.split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
    except (TypeError, ValueError):
        hour, minute = 2, 0
    if not (0 <= hour < 24 and 0 <= minute < 60):
        hour, minute = 2, 0
    return time(hour, minute)


def arena_settlement_window(
    now: datetime | None = None,
    server_update: str | list[str] | tuple[str, ...] | None = None,
) -> tuple[datetime, datetime]:
    """Return the six hours before this server's weekly Monday reset (UTC+8)."""
    local = _normalize_arena_time(now)
    return _settlement_window_for(local, server_update)


def _settlement_window_for(
    local: datetime,
    server_update: str | list[str] | tuple[str, ...] | None = None,
) -> tuple[datetime, datetime]:
    reset_time = _parse_server_update(server_update)
    monday = local.date() - timedelta(days=local.weekday())
    reset = datetime.combine(monday, reset_time, tzinfo=ARENA_SETTLING_TIMEZONE)
    if local >= reset:
        reset += timedelta(days=7)
    return reset - ARENA_SETTLING_WINDOW, reset


def is_arena_settling_period(
    now: datetime | None = None,
    server_update: str | list[str] | tuple[str, ...] | None = None,
) -> bool:
    """Return whether `now` falls in the weekly settlement window for this server reset."""
    local = _normalize_arena_time(now)
    start, end = _settlement_window_for(local, server_update)
    return start <= local < end


class ArenaEntryMixin(ArenaWeeklyRewardsMixin):
    ARENA_ENTRY_TIMEOUT_SECONDS = 45
    ARENA_SETTLING_MAX_ACTIONS = 8
    ARENA_SETTLING_MAX_COMMON_ENTRY_CLICKS = 3
    ARENA_CHECK_LUMA_SIMILARITY = 0.8
    ARENA_CHECK_COLOR_THRESHOLD = 5
    ARENA_SETTLING_CHECK_LUMA_SIMILARITY = 0.8
    ARENA_SETTLING_CHECK_COLOR_THRESHOLD = 5

    def _arena_server_update(self):
        update = getattr(self.config, "Scheduler_ServerUpdate", None)
        if update:
            return update
        package = getattr(self.config, "Emulator_PackageName", "")
        region = getattr(self.config, "Emulator_ServerRegion", None)
        return get_server_update(package, region=region)

    def _is_arena_settling_active(self) -> bool:
        return is_arena_settling_period(server_update=self._arena_server_update())

    def _is_arena_page_ready(self, interval=0) -> bool:
        """
        ARENA_CHECK uses luma + color double check:
            avoid false-positive when weekly rewards popup overlays arena page.
        """
        self.device.stuck_record_add(ARENA_CHECK)

        if interval and not self.interval_is_reached(ARENA_CHECK, interval=interval):
            return False

        appear = False
        if ARENA_CHECK.match_template_luma(
            self.device.image, similarity=self.ARENA_CHECK_LUMA_SIMILARITY
        ):
            if ARENA_CHECK.match_color(
                self.device.image, threshold=self.ARENA_CHECK_COLOR_THRESHOLD
            ):
                appear = True

        if appear and interval:
            self.interval_reset(ARENA_CHECK, interval=interval)

        return appear

    def _is_settling_npc_page_ready(self) -> bool:
        """
        Confirm the settlement-only NPC page without accepting a dimmed frame.

        The weekly ranking reward popup may leave the page marker visible
        underneath its overlay. The color check keeps that blocked frame from
        being accepted as an actionable NPC page.
        """
        self.device.stuck_record_add(SETTLING_INFO_ICON)

        if not SETTLING_INFO_ICON.match_template_luma(
            self.device.image,
            similarity=self.ARENA_SETTLING_CHECK_LUMA_SIMILARITY,
        ):
            return False

        return SETTLING_INFO_ICON.match_color(
            self.device.image,
            threshold=self.ARENA_SETTLING_CHECK_COLOR_THRESHOLD,
        )

    def _is_arena_combat_home_ready(self) -> bool:
        return (
            self._is_arena_page_ready(interval=0) or self._is_settling_npc_page_ready()
        )

    def _ensure_arena_entry_surface(self, skip_first_screenshot=True) -> str:
        """
        Route to the arena entry boundary before running arena-specific logic.

        Keep the routing target abstract so page-graph navigation stays local
        to the correct server shape. The follow-up click into common arena is
        still handled by arena-specific state loops because weekly rewards /
        settling branches can interrupt that last hop.

        Returns:
            str: "arena" if already inside arena, "surface" otherwise.
        """
        if self._is_arena_page_ready(interval=0):
            logger.info("Arena: already in arena page")
            return "arena"

        if self.ui_page_appear(page_arena_hub, interval=0):
            logger.info("Arena: already in arena hub")
            return "surface"

        logger.info("Arena: goto arena hub")
        self.ui_goto(page_arena_hub, skip_first_screenshot=skip_first_screenshot)
        return "surface"

    @Config.when(Emulator_PackageName="OVERSEA-Play")
    def _enter_arena_from_entry_surface(self, skip_first_screenshot=True) -> str:
        """
        arena entry is now a formal page instead of an overlay popup.

        Important behavioral differences from the old popup flow:
        1. BACK now returns to page_main, so ui_goto() must treat this as a
           normal page in the static graph.
        2. The top-right toolbar remains active on the hub page.
        3. The final click from hub -> common arena can still be interrupted by
           weekly rewards or settling states, so it stays in a dedicated loop.
        """
        logger.info("Arena: enter from arena hub")
        timeout = Timer(self.ARENA_ENTRY_TIMEOUT_SECONDS, count=180).start()

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning("Arena entry timeout")
                return "failed"

            if self._is_arena_page_ready(interval=1):
                logger.info("Arena page reached")
                return "entered"

            if self.appear(WEEKLY_REWARDS_SKYSTONE):
                if self._handle_weekly_rewards_popup():
                    timeout.reset()
                continue

            if self.appear_then_click(ARENA_COMMON_ENTRY, interval=1):
                logger.info("Arena hub: choose common arena")
                timeout.reset()
                continue

            if self.ui_additional():
                timeout.reset()
                continue
            if self.handle_touch_to_close(interval=0.5):
                timeout.reset()
                continue
            if self.handle_network_error():
                timeout.reset()
                continue

    def _enter_settling_arena(self, skip_first_screenshot=True) -> str:
        """
        Enter the NPC-only arena page during weekly rank settlement.

        Pages:
            in: any page
            out: settlement-only arena NPC page, normal arena page, or
                "settling_unavailable" when the settlement route is blocked
        """
        if self._is_settling_npc_page_ready():
            logger.info("Arena: already in settlement NPC page")
            return "settling_npc"
        if self._is_arena_page_ready(interval=0):
            logger.info("Arena: already in normal arena page during settlement window")
            return "entered"

        self.ui_goto(page_arena_hub, skip_first_screenshot=skip_first_screenshot)
        timeout = Timer(self.ARENA_ENTRY_TIMEOUT_SECONDS, count=180).start()
        skip_first_screenshot = True
        common_entry_clicks = 0
        actions = 0

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning(
                    "Arena settlement entry timeout: page=%s arena=%s settling_npc=%s "
                    "hub=%s weekly_rewards=%s common_entry_clicks=%d actions=%d",
                    getattr(getattr(self, "ui_current", None), "name", "unknown"),
                    self._is_arena_page_ready(interval=0),
                    self._is_settling_npc_page_ready(),
                    self.ui_page_appear(page_arena_hub, interval=0),
                    self.appear(WEEKLY_REWARDS_SKYSTONE, interval=0),
                    common_entry_clicks,
                    actions,
                )
                return "settling_unavailable"

            if self._is_settling_npc_page_ready():
                logger.info("Arena settlement NPC page reached")
                return "settling_npc"
            if self._is_arena_page_ready(interval=0):
                logger.info("Arena normal page reached during settlement window")
                return "entered"

            if self.appear(WEEKLY_REWARDS_SKYSTONE):
                if actions < self.ARENA_SETTLING_MAX_ACTIONS and self._handle_weekly_rewards_popup():
                    actions += 1
                continue

            if (
                common_entry_clicks < self.ARENA_SETTLING_MAX_COMMON_ENTRY_CLICKS
                and actions < self.ARENA_SETTLING_MAX_ACTIONS
                and self.appear_then_click(ARENA_COMMON_ENTRY, interval=1)
            ):
                logger.info("Arena hub: choose common arena during settlement")
                common_entry_clicks += 1
                actions += 1
                continue

            if actions < self.ARENA_SETTLING_MAX_ACTIONS and self.ui_additional():
                actions += 1
                continue
            if actions < self.ARENA_SETTLING_MAX_ACTIONS and self.handle_touch_to_close(interval=0.5):
                actions += 1
                continue
            if actions < self.ARENA_SETTLING_MAX_ACTIONS and self.handle_network_error():
                actions += 1
                continue

    def _enter_arena(self, skip_first_screenshot=True) -> str:
        surface = self._ensure_arena_entry_surface(
            skip_first_screenshot=skip_first_screenshot
        )
        if surface == "arena":
            return "entered"
        return self._enter_arena_from_entry_surface(skip_first_screenshot=True)

    def arena_goto(self, skip_first_screenshot=True) -> str:
        """
        Route to the currently available arena surface.

        Pages:
            in: any page
            out: normal arena page or settlement-only arena NPC page
        """
        if self._is_arena_settling_active():
            logger.info("Arena: weekly settlement window active (UTC+8)")
            return self._enter_settling_arena(
                skip_first_screenshot=skip_first_screenshot
            )

        return self._enter_arena(skip_first_screenshot=skip_first_screenshot)
