"""Hall of Trials local overlay handling during navigation and main-page checks."""

from __future__ import annotations

from module.config import server
from module.logger import logger
from tasks.base.ui import UI
from tasks.hall_of_trials.assets.assets_hall_of_trials import (
    HALL_REWARDS_POPUP,
    HALL_SEASON_START_POPUP,
)


class HallOfTrialsEntry(UI):
    """Block underlying page detection whenever a Hall of Trials modal is open."""

    def _is_hall_overlay(self) -> bool:
        if server.lang != "global_cn":
            return False
        return (
            self.appear(HALL_SEASON_START_POPUP, interval=0)
            or self.appear(HALL_REWARDS_POPUP, interval=0)
        )

    def _handle_hall_entry(self) -> bool:
        if server.lang != "global_cn":
            return False
        if self.appear_then_click(HALL_SEASON_START_POPUP, interval=2):
            logger.info("Hall of Trials: start new boss season")
            return True
        if self.appear_then_click(HALL_REWARDS_POPUP, interval=2):
            logger.info("Hall of Trials: close rewards popup")
            return True
        return False

    def ui_page_appear(self, page, interval=0):
        if self._is_hall_overlay():
            return False
        return super().ui_page_appear(page, interval=interval)

    def ui_additional(self) -> bool:
        if self._is_hall_overlay():
            return self._handle_hall_entry()
        return super().ui_additional()

    def handle_popup_confirm(self, interval=2) -> bool:
        if self._is_hall_overlay():
            return False
        return super().handle_popup_confirm(interval=interval)

    def handle_popup_cancel(self, interval=2) -> bool:
        if self._is_hall_overlay():
            return False
        return super().handle_popup_cancel(interval=interval)
