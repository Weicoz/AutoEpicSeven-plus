"""Continue the selected side story; the player opens its list before starting."""

import re

import numpy as np

from module.base.button import ClickButton
from module.base.timer import Timer
from module.exception import RequestHumanTakeover
from module.execution_progress import report_task_progress
from module.logger import logger
from module.ocr.ocr import Ocr
from tasks.base.assets.assets_base_page import MAIN_GOTO_SIDE_STORY
from tasks.base.stamina_reserve import (
    evaluate_stamina_spend,
    local_now,
    log_stamina_decision,
    next_stamina_spendable_time,
)
from tasks.dungeon.assets.assets_dungeon_action import (
    AUTO_COMBAT,
    CHOOSE_TEAM,
    COMBAT_RESULT_CONFIRM,
    COMBAT_START,
)
from tasks.dungeon.assets.assets_dungeon_configs_side_story_entry import (
    SIDE_STORY_CHECK,
)
from tasks.dungeon.assets.assets_dungeon_repeat_common import REPEAT_COMBAT_MENU
from tasks.dungeon.assets.assets_dungeon_state import (
    COMBAT_RESULT_CLEAR,
    COMBAT_RESULT_FAILED,
)
from tasks.dungeon.assets.assets_dungeon_story_push_side_story import (
    OCR_SIDE_STORY_CHAPTER,
    OCR_SIDE_STORY_COST,
    SIDE_STORY_COMPLETE_CHECKMARK,
    SIDE_STORY_CURRENT,
    SIDE_STORY_LIST_CHECK,
    SIDE_STORY_READY,
    SIDE_STORY_WATCH,
)


class SideStoryPushMixin:
    MAX_SIDE_STORY_STAMINA_COST = 99
    WATCH_RETRY_TIMEOUT = 10
    WATCH_MAX_RETRIES = 2
    MAX_CONSECUTIVE_AUTO_COMBAT_CLICKS = 6
    SIDE_STORY_OVERVIEW_TIMEOUT = 15

    def _is_side_story_overview(self):
        return self.match_template_luma(SIDE_STORY_CHECK, similarity=self.COMBAT_CHECK_SIMILARITY)

    def _goto_side_story_overview(self, skip_first_screenshot=True):
        """Navigate safely from the lobby to the side-story overview page only.

        Never clicks event cards, shops, gacha banners, or paid actions.
        """
        timeout = Timer(self.SIDE_STORY_OVERVIEW_TIMEOUT, count=0).start()
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()
            if self._handle_dungeon_network_error(interval=self.ACTION_INTERVAL):
                timeout.reset()
                continue
            if self._is_side_story_overview():
                return True
            if self._side_story_list_ready() or self._side_story_complete():
                return True
            if timeout.reached():
                return False
            if self.is_in_main(interval=0) and self.appear(MAIN_GOTO_SIDE_STORY):
                self._click(MAIN_GOTO_SIDE_STORY)

    def preflight_side_story(self, navigate_from_main=False, skip_first_screenshot=True):
        """Check Episode(Side) configuration and current page before pushing.

        When ``navigate_from_main=True`` and the device is on the lobby, navigate
        only as far as the side-story overview and stop with an actionable hint.
        """
        from module.config import server

        issues = []
        mode = getattr(self.config, 'Episode_Mode', None)
        raw_limit = getattr(self.config, 'Episode_MaxStages', 0)
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            limit = -1
        if server.lang != 'global_cn':
            issues.append(f'unsupported_lang:{server.lang}')
        if mode != 'Side':
            issues.append(f'mode_not_side:{mode}')
        if limit < 0:
            issues.append(f'invalid_max_stages:{raw_limit}')

        if not skip_first_screenshot:
            self.device.screenshot()

        def _detect_page():
            if self._side_story_complete():
                return 'side_story_complete'
            if self._side_story_list_ready():
                return 'side_story_list'
            if self._story_visible():
                return 'story'
            if self.match_template_color(
                REPEAT_COMBAT_MENU, similarity=self.COMBAT_CHECK_SIMILARITY, threshold=25,
            ):
                return 'prepare'
            if self._is_episode_supporter_page():
                return 'supporter'
            if self.appear(COMBAT_RESULT_CONFIRM) or self.appear(COMBAT_RESULT_CLEAR):
                return 'result'
            if self._story_auto_state() is not None:
                return 'battle'
            if self._is_side_story_overview():
                return 'side_story_overview'
            if self.is_in_main(interval=0):
                return 'main'
            if self._map_ready():
                return 'episode_map'
            if self._is_episode_selector():
                return 'episode_selector'
            return 'unknown'

        page = _detect_page()
        navigated = False
        if page == 'main' and navigate_from_main and not issues:
            navigated = self._goto_side_story_overview(skip_first_screenshot=True)
            page = _detect_page()

        ready_pages = ('side_story_list', 'story', 'prepare', 'supporter', 'battle', 'result')
        if page in ready_pages and not issues:
            return {
                'ready': True,
                'page': page,
                'navigated': navigated,
                'issues': issues,
                'message': f'支线前置自检通过（page={page}, Mode={mode}, MaxStages={limit}）',
            }
        if page == 'side_story_overview':
            msg = '已停在支线总览：请手动进入目标活动剧情列表后再启动推进（禁止盲点活动入口或消费/抽卡页）'
        elif page == 'side_story_complete':
            msg = '当前支线列表已完成，无需继续推进'
        elif page == 'main':
            if navigate_from_main and not issues:
                msg = '当前仍在大厅：自动导航至支线总览超时，请检查大厅界面或手动进入支线列表'
            else:
                msg = '当前在大厅：未启用自动导航，请设置 Mode=Side 后使用 navigate_from_main=True 或手动进入支线列表'
        else:
            msg = f'支线前置自检未就绪（page={page}, issues={issues}）'
        return {
            'ready': False,
            'page': page,
            'navigated': navigated,
            'issues': issues,
            'message': msg,
        }

    def _side_story_complete(self):
        # The final selected node retains a green completion badge. Earlier
        # completed rows carry the same badge, so its position must belong to
        # the CURRENT selected icon, located again in this frame. Reassign the
        # search on every call; never reuse the previous row after scrolling.
        # The finished list has a different watch-button layout and no cost;
        # do not require the ordinary actionable-list guard or OCR to exit.
        if not self.match_template_luma(SIDE_STORY_LIST_CHECK) or not self.appear(SIDE_STORY_CURRENT):
            return False
        SIDE_STORY_COMPLETE_CHECKMARK.load_search(SIDE_STORY_CURRENT.button)
        return self.match_template_color(SIDE_STORY_COMPLETE_CHECKMARK, threshold=25)

    def _side_story_list_ready(self):
        # The transparent header follows each story's background. Its color
        # cannot identify an unobscured page; the bright action owns that guard.
        return self.match_template_luma(SIDE_STORY_LIST_CHECK) and (
            self.match_template_color(SIDE_STORY_WATCH, threshold=25)
            or self.match_template_color(SIDE_STORY_READY, threshold=25)
        )

    def _side_story_identity(self):
        # The blue selected marker is translucent over the story art. Match
        # its shape here; list_ready already confirms an unobscured action.
        if not self.appear(SIDE_STORY_CURRENT):
            return None
        # Wrapper.area is the source rectangle; the matched button carries
        # this frame's translated row. Never reuse the source row on scroll.
        _, top, _, bottom = SIDE_STORY_CURRENT.button
        center = (top + bottom) // 2
        title_area = ClickButton((960, max(135, center - 25), 1183, min(614, center + 25)),
                                 name='SIDE_STORY_CURRENT_TITLE')
        lang = self._ocr_lang()
        # Recheck the selected marker and the complete chapter/title glyphs on
        # every usable list frame. Background art, stamina and button animation
        # do not change node identity and must not cause another OCR request.
        # In particular, OCR spelling jitter on an unchanged paid-watch node
        # must not masquerade as selection advancement. Geometry is captured
        # from this frame above, so scrolling still observes the selected row.
        view = (lang, *(np.all(self.image_crop(area, copy=False) > 180, axis=2).tobytes()
                        for area in (OCR_SIDE_STORY_CHAPTER, title_area)))
        cached = getattr(self, '_side_story_identity_cache', None)
        if cached is not None and cached[0] == view:
            return cached[1]
        chapter = Ocr(OCR_SIDE_STORY_CHAPTER, lang=lang).ocr_single_line(self.device.image)
        title = Ocr(title_area, lang=lang).ocr_single_line(self.device.image)
        chapter, title = re.sub(r'\s+', '', chapter), re.sub(r'\s+', '', title)
        logger.attr('SideStoryCurrent', (chapter, title))
        identity = (chapter, title) if re.fullmatch(r'第\d+章', chapter) and title else None
        # Never cache failed reads: the same pixels may become readable on a
        # later recognition attempt. The old text cannot authorize changed art.
        self._side_story_identity_cache = (view, identity) if identity is not None else None
        return identity

    def _side_story_cost(self):
        text = Ocr(OCR_SIDE_STORY_COST, lang=self._ocr_lang()).ocr_single_line(self.device.image)
        logger.attr('SideStoryCostAvailable', text)
        found = re.fullmatch(r'\s*(\d+)\s*/\s*(\d+)\s*', text)
        return (
            (int(found[1]), int(found[2]))
            if found and 0 < int(found[1]) <= self.MAX_SIDE_STORY_STAMINA_COST
            else None
        )

    def _push_side_story(self, limit=0, skip_first_screenshot=True):
        """Advance the game's current selection without entering activity menus.

        Pages:
            in: an opened story list, or its interrupted story/prepare/battle
            out: completed/next selected list at the node limit, or a blocking state
        """
        self._reset_story_intro()
        self._side_story_identity_cache = None
        self._stamina_deferred_target = None
        timeout = Timer(self.NAVIGATION_TIMEOUT, count=0).start()
        cost_timeout = Timer(12, count=0).clear()
        watch_retry = Timer(self.WATCH_RETRY_TIMEOUT, count=0).clear()
        watch_dispatched_available = None
        watch_retries = 0
        watch_low_stamina_count = 0
        pending = None
        entered = False
        result_seen = False
        completed = set()
        stamina_values = None
        stamina_matches = 0
        auto_combat_clicks = 0

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self._handle_dungeon_network_error(interval=self.ACTION_INTERVAL):
                timeout.reset()
                continue
            self._raise_if_package_full()
            if self.appear(COMBAT_RESULT_FAILED):
                raise RequestHumanTakeover('Story: battle failed; adjust the team before continuing')
            if self._auto_combat_unavailable():
                raise RequestHumanTakeover('Story: automatic combat is unavailable; complete the battle manually')

            if self._side_story_complete():
                auto_combat_clicks = 0
                self._reset_story_intro()
                self._side_story_identity_cache = None
                # The badge is positive completion evidence even though the
                # final node remains selected. Count only a node whose entry
                # was observed in this loop; starting on an already completed
                # list or invoking the loop again must not invent another clear.
                if entered:
                    self.completed_stages += 1
                    self._finish_story_skips()
                    report_task_progress('Episode', stages=(self.completed_stages, None))
                return 'story_complete'

            if self._side_story_list_ready():
                auto_combat_clicks = 0
                self._reset_story_intro()
                identity = self._side_story_identity()
                if identity is None:
                    if timeout.reached():
                        return 'unreadable_story'
                    continue
                # The game selects the next node after both plain stories and
                # battles. That changed, fully read list identity is completion
                # evidence even if no reward/CLEAR frame was sampled. A click
                # alone, repeated old list, or changed animation is not enough.
                # Keep the original request through delayed frames; resetting
                # it on every click would repeat paid watches or double-count.
                if entered and (pending is None or identity != pending or result_seen):
                    if pending is not None:
                        completed.add(pending)
                    self.completed_stages += 1
                    self._finish_story_skips()
                    report_task_progress('Episode', stages=(self.completed_stages, None))
                    pending, entered, result_seen = None, False, False
                    watch_retry.clear()
                    watch_dispatched_available = None
                    watch_retries = 0
                    watch_low_stamina_count = 0
                    timeout.reset()
                    if limit and self.completed_stages >= limit:
                        return 'stage_limit'
                if identity in completed:
                    return 'story_complete'
                if entered:
                    if timeout.reached():
                        return 'result_unconfirmed'
                    continue
                if pending is not None and identity != pending:
                    # A different selection without observing story/battle
                    # entry cannot prove completion of the submitted request.
                    if timeout.reached():
                        return 'result_unconfirmed'
                    continue
                if timeout.reached():
                    return 'navigation_timeout'
                if self.match_template_color(SIDE_STORY_WATCH, threshold=25):
                    # After dispatch, even a zero/unreadable balance can be
                    # the successful debit arriving before the story opens.
                    # Cost authorizes a NEW request only; never re-evaluate it
                    # before the retry window elapses, and only retry if the
                    # balance stayed strictly unchanged (swallowed click).
                    if pending is not None:
                        if (
                            watch_dispatched_available is not None
                            and watch_retries < self.WATCH_MAX_RETRIES
                            and watch_retry.started()
                            and watch_retry.reached()
                        ):
                            cost = self._side_story_cost()
                            allowed = False
                            if cost is not None:
                                decision = evaluate_stamina_spend(
                                    cost[1], cost[0], self.config, local_now(),
                                    label="SideStory",
                                )
                                allowed = decision.allowed
                            if (
                                cost is not None
                                and cost[1] == watch_dispatched_available
                                and cost[1] >= cost[0]
                                and allowed
                            ):
                                if self._click(SIDE_STORY_WATCH):
                                    watch_retries += 1
                                    watch_retry.reset()
                                    timeout.reset()
                                    logger.warning(
                                        f'SideStory: watch click unentered after {self.WATCH_RETRY_TIMEOUT}s '
                                        f'with unchanged stamina {cost[1]}, retry {watch_retries}/{self.WATCH_MAX_RETRIES}'
                                    )
                            else:
                                watch_dispatched_available = None
                                watch_retry.clear()
                        continue
                    cost = self._side_story_cost()
                    if cost is None:
                        watch_low_stamina_count = 0
                        if not cost_timeout.started():
                            cost_timeout.start()
                        elif cost_timeout.reached():
                            return 'unreadable_stamina'
                        continue
                    cost_timeout.clear()
                    now = local_now()
                    decision = evaluate_stamina_spend(
                        cost[1], cost[0], self.config, now, label="SideStory"
                    )
                    log_stamina_decision(decision, "SideStory")
                    if cost[1] < cost[0] or not decision.allowed:
                        watch_low_stamina_count += 1
                        if watch_low_stamina_count >= 2:
                            self._stamina_deferred_target = next_stamina_spendable_time(
                                cost[1], cost[0], self.config, now=now
                            )
                            return 'no_stamina'
                        continue
                    watch_low_stamina_count = 0
                    if pending is None and self._click(SIDE_STORY_WATCH):
                        # Watching spends stamina immediately. Dispatch once
                        # and await a story/list change; a repeated old frame
                        # cannot prove that the debit did not happen.
                        pending = identity
                        watch_dispatched_available = cost[1]
                        watch_retries = 0
                        watch_retry.reset()
                elif self.match_template_color(SIDE_STORY_READY, threshold=25):
                    watch_low_stamina_count = 0
                    if self._click(SIDE_STORY_READY):
                        pending = identity
                        watch_dispatched_available = None
                        watch_retry.clear()
                continue

            if self._story_visible():
                # A positive departure ends this list visit. Unknown frames
                # and ignored entry clicks alone do not invalidate its text.
                auto_combat_clicks = 0
                self._side_story_identity_cache = None
                watch_retry.clear()
                watch_dispatched_available = None
                watch_low_stamina_count = 0
                entered = True
                self._handle_story_skip()
                continue
            if self.appear(COMBAT_RESULT_CONFIRM) or self.appear(COMBAT_RESULT_CLEAR):
                auto_combat_clicks = 0
                self._side_story_identity_cache = None
                self._reset_story_intro()
                if not result_seen:
                    timeout.reset()
                entered, result_seen = True, True
                button = COMBAT_RESULT_CONFIRM if self.appear(COMBAT_RESULT_CONFIRM) else COMBAT_RESULT_CLEAR
                self._click(button)
                continue

            prepare = self.match_template_color(
                REPEAT_COMBAT_MENU, similarity=self.COMBAT_CHECK_SIMILARITY, threshold=25,
            )
            if not prepare:
                stamina_values, stamina_matches = None, 0
                cost_timeout.clear()
            if prepare:
                auto_combat_clicks = 0
                self._side_story_identity_cache = None
                self._reset_story_intro()
                # Side-story mode intentionally has no main-story star/team
                # condition OCR. Affordability still belongs to this exact
                # prepare view and is invalidated as soon as that view ends.
                if stamina_matches < 3:
                    cost = self._prepare_stamina()
                    if cost is None:
                        stamina_values, stamina_matches = None, 0
                    else:
                        stamina_matches = stamina_matches + 1 if cost == stamina_values else 1
                        stamina_values = cost
                    if stamina_matches < 3:
                        if not cost_timeout.started():
                            cost_timeout.start()
                        elif cost_timeout.reached():
                            return 'unreadable_stamina'
                        continue
                    cost_timeout.clear()
                now = local_now()
                decision = evaluate_stamina_spend(
                    stamina_values[1], stamina_values[0], self.config, now,
                    label="SideStory",
                )
                log_stamina_decision(decision, "SideStory")
                if stamina_values[1] < stamina_values[0] or not decision.allowed:
                    self._stamina_deferred_target = next_stamina_spendable_time(
                        stamina_values[1], stamina_values[0], self.config, now=now
                    )
                    return 'no_stamina'
                entered = True
                if self.appear(COMBAT_START):
                    self._click(COMBAT_START)
                continue
            if self._is_episode_supporter_page():
                auto_combat_clicks = 0
                self._side_story_identity_cache = None
                self._reset_story_intro()
                if self.appear(CHOOSE_TEAM):
                    self._click(CHOOSE_TEAM)
                continue
            auto = self._story_auto_state()
            if auto is not None:
                self._finish_story_skips()
                self._side_story_identity_cache = None
                self._reset_story_intro()
                entered = True
                if auto is True:
                    auto_combat_clicks = 0
                    self.device.stuck_record_clear()
                    continue
                if auto_combat_clicks >= self.MAX_CONSECUTIVE_AUTO_COMBAT_CLICKS:
                    logger.warning(
                        f'SideStory: AUTO_COMBAT clicked {auto_combat_clicks} consecutive times '
                        'without leaving manual state; stopping to avoid infinite clicks'
                    )
                    return 'auto_combat_stuck'
                self.device.stuck_record_clear()
                self.device.click_record_remove(AUTO_COMBAT)
                if self._click(AUTO_COMBAT):
                    auto_combat_clicks += 1
                continue
            if self.is_in_main(interval=0) or self._map_ready() or self._is_episode_selector():
                if entered or pending is not None or result_seen:
                    logger.warning(
                        f'SideStory: left story flow to an unsupported page '
                        f'(entered={entered}, pending={pending is not None}, result_seen={result_seen})'
                    )
                    return 'unexpected_exit_page'
                return 'wrong_start_page'
            if not entered and timeout.reached():
                return 'navigation_timeout'
