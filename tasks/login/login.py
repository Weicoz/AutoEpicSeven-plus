"""
Epic Seven 登录模块

功能:
    - 启动游戏并等待加载完成
    - 处理登录错误（重试一次）
    - 处理维护公告（OCR剩余时间，调整调度器）
    - 处理热更新（等待下载完成）
    - 处理版本更新（跳转 Google Play）
    - 点击进入游戏
    - 处理登录后弹窗直到到达主界面

流程:
    启动游戏 → 等待5秒；恢复登录直接进入单循环轮询:
      终止条件: is_in_main() = True（主界面 + 无遮罩）
      - LOGGED_OUT → 掉登录了直接报错
      - LOGIN_ERROR / 网络错误 10001、10002 → 共用一次重启机会，再出现则报错
      - handle_network_error() → 网络错误弹窗
      - 维护公告(ANNOUNCEMENT_CLOSE) → UNDER_MAINTENANCE → 调度 → 退出
      - GAME_UPGRADE_AVAILABLE → 跳转 Google Play → 更新 → 重启
      - PATCH_APPLY → 等待热更新完成
      - LOGIN_LOADING → 等待加载中
      - LOGIN_AGREEMENT_UNCHECKED → 国服首次启动勾选协议
      - LOGIN_CONFIRM → 点击进入
      - ui_additional() → 签到/新角色/buff/礼包等弹窗
      - handle_login_popup() → special activity popups
"""
if __name__ == "__main__":
    if not __package__:
        import sys
        from pathlib import Path as _Path

        sys.path[0] = str(_Path(__file__).resolve().parents[2])
    from dev_tools.testing.task_debug import run_step

    def _add_login_args(parser):
        parser.add_argument(
            "--action",
            choices=("maintenance", "login", "start"),
            default="maintenance",
            help=(
                "执行动作：maintenance 维护页读倒计时（默认，不改排期）；"
                "login 对已运行游戏清弹窗进大厅（常规流程不主动重启、不启动日常调度，遇维护或登录异常仍沿用内置保护）；"
                "start 拉起游戏并登录进大厅。login 和 start 均跳过入口预截图，设备初始化自动测速仍可能截图。"
            ),
        )

    run_step(
        "tasks.login.login",
        "Restart",
        "登录调试入口：默认在维护页读取剩余分钟；支持 --action login（清弹窗进大厅）与 --action start（拉起游戏进大厅），均不启动日常调度。",
        configure_parser=_add_login_args,
        screenshot=lambda args: args.action == "maintenance",
    )
    raise SystemExit(0)

import collections
from datetime import datetime, timedelta

import module.config.server as server_
from module.base.timer import Timer
from module.config.config import TaskDeferred
from module.config.deep import deep_get
from module.exception import GameNotRunningError, RequestHumanTakeover
from module.logger import logger
from module.ocr.ocr import Duration, OcrWhiteLetterOnComplexBackground
from tasks.base.assets.assets_base_popup import (
    AD_BUFF_X_CLOSE,
    NETWORK_ERROR_ABNORMAL,
    NETWORK_ERROR_DISCONNECT,
    TOUCH_TO_CLOSE,
)
from tasks.base.page import BACK
from tasks.base.popup import match_active_close
from tasks.base.ui import UI
from tasks.login.assets.assets_login import (
    GAME_UPGRADE_AVAILABLE,
    LOGGED_OUT,
    LOGIN_AGREEMENT_UNCHECKED,
    LOGIN_ANNOUNCEMENT_CLOSE,
    LOGIN_CONFIRM,
    LOGIN_ERROR,
    LOGIN_LOADING,
    PATCH_APPLY,
    PATCH_PERCENT_SIGN,
    UNDER_MAINTENANCE,
    VERIFYING,
)
from tasks.login.assets.assets_login_maintenance import (
    ANNOUNCEMENT_CLOSE,
    OCR_MAINTENANCE_TIME,
)
from tasks.login.assets.assets_login_popup import (
    ACTIVITY_2026SUMMER,
    ADVERTISE_RHIANNALUCIELLA,
    ADVERTISE_STATUE,
    EPISODE_UPDATE,
    RETURN_ADVENTURE,
    RETURN_CHECK_IN,
    RETURN_CHECK_IN_CONFIRM,
    RETURN_STORY,
    RETURN_STORY_SKIP,
    STORY_SKIP_CONFIRM,
    STORY_SKIP_PROMPT,
)
from tasks.login.assets.assets_login_update import PATCH_CHECKING, PATCH_DOWNLOADING
from tasks.login.update import UpdateHandler


class Login(UI):
    """
    Epic Seven 登录处理

    继承 UI 以使用 is_in_main() 和 ui_additional()
    单循环模式：从游戏启动到进入主界面一气呵成
    """
    LOGIN_DOMAIN_POPUP_TIMEOUT_SECONDS = 12
    LOGIN_NETWORK_ERROR_LIMIT = 12
    LOGIN_VERSION_SERVER_DEFER_LIMIT = 3
    LOGIN_NETWORK_RETRY_INTERVAL_SECONDS = 5
    _owns_login_flow = True
    _maintenance_backup = None

    def _login_click_would_trip_guard(self, button) -> bool:
        """Predict Device.click_record_check before issuing another retry click."""
        record = getattr(self.device, "click_record", None)
        if record is None:
            return False
        items = list(record)
        maxlen = getattr(record, "maxlen", None)
        items.append(str(button))
        if maxlen is not None and len(items) > maxlen:
            items = items[-maxlen:]
        first15 = items[:15]
        count = collections.Counter(first15).most_common(2)
        if count[0][1] >= self.LOGIN_NETWORK_ERROR_LIMIT:
            if "CHOOSE_OPTION_CONFIRM" in items and "BLESSING_CONFIRM" in items:
                full_count = collections.Counter(items).most_common(2)
                if full_count[0][0] == "BLESSING_CONFIRM" and full_count[0][1] < 25:
                    return False
            return True
        return len(count) >= 2 and count[0][1] >= 6 and count[1][1] >= 6

    def _should_defer_login_retry(self, retry_button) -> bool:
        """Only pre-empt a retry click after its throttle interval has elapsed."""
        if not self.interval_is_reached(
            retry_button, interval=self.LOGIN_NETWORK_RETRY_INTERVAL_SECONDS
        ):
            return False
        return self._login_click_would_trip_guard(TOUCH_TO_CLOSE)

    @staticmethod
    def _select_login_retry_button(disconnected: bool, version_error: bool):
        """Pick the retry control whose cooldown matches the observed popup."""
        if disconnected:
            return NETWORK_ERROR_DISCONNECT
        if version_error:
            return TOUCH_TO_CLOSE
        return NETWORK_ERROR_ABNORMAL

    def _defer_login_network_error(self, version_error: bool) -> None:
        if version_error:
            logger.warning('Version server unreachable during login, fallback to retry delay')
            maintenance_minutes = 30
        else:
            logger.warning('Too many network popups during login, fallback to maintenance delay')
            maintenance_minutes = self._ocr_maintenance_minutes()
            maintenance_minutes = max(maintenance_minutes, 30)
        self._delay_tasks_during_maintenance(maintenance_minutes)
        self.device.app_stop()
        deferred = TaskDeferred(
            f'{"Version server unreachable" if version_error else "Too many network popups"}, '
            f'waiting {maintenance_minutes} minutes'
        )
        if version_error:
            deferred.max_consecutive = self.LOGIN_VERSION_SERVER_DEFER_LIMIT
        deferred.app_stopped = True
        raise deferred

    def _handle_login_domain_popup(self, interval=2) -> bool:
        """
        Handle popups that only belong to the login domain.

        Most login-domain popups stay here. CN startup announcement is also
        tolerated by global `ui_additional()` as a late fallback because it
        appears very frequently outside dedicated login loops.
        """
        if self.appear_then_click(ANNOUNCEMENT_CLOSE, interval=interval):
            logger.info('Closed announce popup')
            return True

        if server_.is_cn_server(self.config.Emulator_PackageName) and self.appear_then_click(
            LOGIN_ANNOUNCEMENT_CLOSE, interval=interval
        ):
            logger.info('Closed CN startup announcement')
            return True

        return False

    def _is_login_domain_popup_present(self) -> bool:
        if self.appear(ANNOUNCEMENT_CLOSE, interval=0):
            return True

        return server_.is_cn_server(self.config.Emulator_PackageName) and self.appear(
            LOGIN_ANNOUNCEMENT_CLOSE, interval=0
        )

    def _is_login_progress_state(self) -> bool:
        return (
            self.is_in_main(interval=0)
            or self.appear(LOGGED_OUT, interval=0)
            or self.appear(LOGIN_ERROR, interval=0)
            or self.is_in_login_confirm(interval=0, use_luma=False)
            or (
                server_.is_cn_server(self.config.Emulator_PackageName)
                and self.appear(LOGIN_AGREEMENT_UNCHECKED, interval=0)
            )
            or self.appear(LOGIN_LOADING, interval=0, similarity=0.75)
            or self.appear(VERIFYING, interval=0)
            or self.appear(PATCH_APPLY, interval=0)
            or self.appear(PATCH_PERCENT_SIGN, interval=0)
            or self.appear(PATCH_CHECKING)
            or self.appear(PATCH_DOWNLOADING)
            or UpdateHandler._is_cn_app_update(self)
            or self.appear(UNDER_MAINTENANCE, interval=0)
            or (
                server_.is_oversea_server(self.config.Emulator_PackageName)
                and self.appear(GAME_UPGRADE_AVAILABLE, interval=0)
            )
            or (
                    server_.is_cn_server(self.config.Emulator_PackageName)
                    and self.appear(LOGIN_ANNOUNCEMENT_CLOSE, interval=0)
            )
        )

    def _handle_login_domain_popup_flow(self, skip_first_screenshot=True) -> str | int | None:
        """
        Once login-domain popup appears, keep handling that popup layer until we
        positively reach another login progress state.

        Returns:
            None: login-domain popup not present.
            "handled": popup layer was resolved and flow advanced.
            "restart": popup flow stalled and login should be restarted.
            int: Native network error code (10001 / 10002) that interrupted the popup flow.
            "network_error": version-server retry dialog belongs to the main loop.
        """
        if not self._is_login_domain_popup_present():
            return None

        logger.info('Login domain popup appeared, enter popup flow')
        timeout = Timer(self.LOGIN_DOMAIN_POPUP_TIMEOUT_SECONDS, count=36).start()

        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if code := self._login_network_error_code():
                return code

            if self.is_version_server_error():
                logger.info('Login popup flow yielded to version server error handling')
                return 'network_error'

            if self._handle_login_domain_popup(interval=1):
                timeout.reset()
                continue

            if self.handle_network_error(interval=1):
                timeout.reset()
                continue

            if self.handle_touch_to_close(interval=1):
                logger.info('Login popup flow closed touch-to-close')
                timeout.reset()
                continue

            if self._is_login_progress_state():
                logger.info('Login popup flow reached next login state')
                return 'handled'

            if timeout.reached():
                logger.warning('Login popup flow timeout, restart login app flow')
                return 'restart'

    def handle_login_popup(self):
        """
        For game advertisements & activities.

        Returns:
            bool: If clicked
        """
        if server_.is_cn_server(self.config.Emulator_PackageName):
            # The skip dialog overlays the story. Never click through a dimmed
            # control or use the Episode banner's “立即前往” as a dismiss button.
            for title, action in (
                (STORY_SKIP_PROMPT, STORY_SKIP_CONFIRM),
                (RETURN_CHECK_IN, RETURN_CHECK_IN_CONFIRM),
                (RETURN_STORY, RETURN_STORY_SKIP),
            ):
                if self.match_template_color(title, similarity=0.9):
                    if self.match_template_color(action, interval=2, similarity=0.9):
                        self.device.click(action)
                        return True
                    return False
            if self.match_template_color(EPISODE_UPDATE, similarity=0.9):
                if match_active_close(self.device.image, similarity=0.9) and self.interval_is_reached(
                    AD_BUFF_X_CLOSE, interval=2
                ):
                    self.device.click(AD_BUFF_X_CLOSE)
                    self.interval_reset(AD_BUFF_X_CLOSE, interval=2)
                    return True
                return False
            if self.match_template_color(RETURN_ADVENTURE, interval=2, similarity=0.9):
                self.device.click(BACK)
                return True
            if self.appear_then_click(ADVERTISE_STATUE, interval=2):
                return True

        # (cn-26.6.25)
        # Triggers upon initial login post-update.
        if self.match_template_luma(ADVERTISE_RHIANNALUCIELLA, interval=2):
            logger.info(f'{ADVERTISE_RHIANNALUCIELLA} -> {BACK}')
            self.device.click(BACK)
            return True

        # (global-26.6.25)
        # Triggers upon initial daily login.
        if self.match_template_luma(ACTIVITY_2026SUMMER, interval=2):
            logger.info(f'{ACTIVITY_2026SUMMER} -> {BACK}')
            self.device.click(BACK)
            return True

        return False

    def _handle_app_login(self, *, wait_startup=False):
        """
        处理游戏启动到进入主界面的完整过程

        单循环设计：
        1. 等待加载，处理启动阶段的错误/维护/更新
        2. 点击进入游戏
        3. 处理登录后弹窗（签到、新角色、buff、礼包等）
        4. 检测到主界面且无遮罩后退出

        Args:
            wait_startup: 是否刚启动游戏，需要等待5秒启动动画。

        Pages:
            in: 游戏启动中或恢复登录
            out: 游戏主界面（无弹窗）

        Raises:
            GameNotRunningError: 游戏未运行或启动失败
            TaskDeferred: 服务器维护中或网络弹窗反复出现
        """
        logger.hr('App login')

        # 计时器
        orientation_timer = Timer(5)
        # Only a newly started process needs the unskippable launch animation.
        # Recovery already has a login screen or popup and must inspect its first
        # fresh frame immediately. Leave this timer unstarted for recovery, but
        # keep resetting it after both internal app_start() branches below:
        # those really restart the process and must restore the five-second gate.
        startup_timer = Timer(5)
        if wait_startup:
            startup_timer.start()
        app_timer = Timer(5).start()  # 检查游戏是否存活
        timeout = Timer(120, count=120).start()  # 总超时
        main_confirm = Timer(1.5, count=4).start()  # 主界面稳定确认，防止突然闪现的正常一帧
        network_error_window = Timer(120, count=0).start()
        network_error_count = 0
        disconnect_retries = 0
        version_retry_grace = Timer(10)

        # 状态
        start_success = False
        login_success = False
        error_retried = False

        self.device.stuck_record_clear()

        while 1:
            # 检查游戏是否存活
            if app_timer.reached():
                if self.device.app_is_running():
                    start_success = True
                else:
                    if start_success:
                        logger.error('Game died during launch')
                        raise GameNotRunningError('Game not running')
                    else:
                        if timeout.reached():
                            logger.error('Game not started after timeout')
                            raise GameNotRunningError('Game not running')
                app_timer.reset()

            # Watch device rotation
            if not login_success and orientation_timer.reached():
                self.device.get_orientation()
                orientation_timer.reset()

            self.device.screenshot()

            # 总超时检查
            if timeout.reached():
                logger.error('Login timeout')
                raise GameNotRunningError('Login timeout')

            # 仅在实际启动或重启游戏后等待5秒动画，再开始检测
            if not startup_timer.reached():
                continue

            # ==========================================
            # 终止条件：到达主界面且无弹窗遮罩
            # ==========================================
            if self.is_in_main():
                if main_confirm.reached():
                    logger.info('Login to main confirm')
                    break
            else:
                main_confirm.reset()

            # ==========================================
            # 错误状态（优先级最高）
            # ==========================================

            # 掉登录，救不回来
            if self.appear(LOGGED_OUT, interval=5):
                logger.critical('Account logged out, please log in again.')
                raise RequestHumanTakeover

            # Both login error screens share one restart allowance.
            network_login_error = self._login_network_error_code()
            login_error = not network_login_error and self.appear(LOGIN_ERROR, interval=5)
            # Retry arrows also match TOUCH_TO_CLOSE. Keep the whole dialog
            # exclusive while the retry button cools down, otherwise generic
            # clicks reset the flood counter and exhaust the device click guard.
            stalled_disconnect = False
            disconnected = self.appear(NETWORK_ERROR_DISCONNECT)
            version_error = self.is_version_server_error()
            retrying_network = disconnected or version_error
            # Count only consecutive retries on a visible disconnect. A
            # transient network error can use the same arrow, but is not
            # evidence that this dialog survived any previous retry.
            # The version-server retry arrow can disappear for one frame while
            # the client reconnects. Keep the streak during a short grace
            # window instead of resetting it and losing the restart.
            if network_login_error or login_error or (
                not retrying_network
                and (
                    not version_retry_grace.started()
                    or version_retry_grace.reached()
                )
            ):
                disconnect_retries = 0
            if not (network_login_error or login_error) and (
                retrying_network or self.appear(NETWORK_ERROR_ABNORMAL)
            ):
                main_confirm.reset()
                if network_error_window.reached():
                    network_error_window.reset()
                    network_error_count = 0
                    disconnect_retries = 0
                # Give the third retry its full interval to take effect. A
                # persistent lost session shares the login-error restart, but
                # the network flood budget survives that process transition.
                retry_button = self._select_login_retry_button(disconnected, version_error)
                stalled_disconnect = (retrying_network and not error_retried and disconnect_retries >= 3
                                      and self.interval_is_reached(retry_button))
                if not stalled_disconnect:
                    # Never issue a click that would trip the device's 12-click
                    # guard before the bounded login deferral can run.
                    if self._should_defer_login_retry(retry_button):
                        logger.warning(
                            f'Login retry click guard budget reached at '
                            f'{network_error_count} retries; defer before clicking'
                        )
                        self._defer_login_network_error(version_error)
                    if not self.handle_network_error():
                        continue
                    if retrying_network:
                        disconnect_retries += 1
                    if version_error:
                        version_retry_grace.reset()
                    network_error_count += 1
                    logger.warning(f'Network popup count in current window: {network_error_count}')

                    if network_error_count >= self.LOGIN_NETWORK_ERROR_LIMIT:
                        self._defer_login_network_error(version_error)

                    timeout.reset()
                    continue

            popup_result = None
            if not (network_login_error or login_error or stalled_disconnect):
                popup_result = self._handle_login_domain_popup_flow(skip_first_screenshot=True)
                if isinstance(popup_result, int):
                    network_login_error = popup_result
            if popup_result == 'network_error':
                continue

            if network_login_error or login_error:
                reason = f'Login network error {network_login_error}' if network_login_error else 'Login error'
                if error_retried:
                    logger.error(f'{reason} after login restart, stopping')
                    self.device.app_stop()
                    raise GameNotRunningError(reason)
                logger.warning(f'{reason}, restarting game')
                error_retried = True

            if stalled_disconnect:
                logger.warning('Disconnect persisted after three retries, restarting game')
                error_retried = True
            if network_login_error or login_error or stalled_disconnect or popup_result == 'restart':
                self.device.app_stop()
                self.device.app_start()
                start_success = False
                login_success = False
                self.device.click_record_clear()
                if not stalled_disconnect:
                    network_error_count = 0
                    disconnect_retries = 0
                startup_timer.reset()
                app_timer.reset()
                timeout.reset()
                main_confirm.reset()
                self.device.stuck_record_clear()
                continue
            if popup_result == 'handled':
                network_error_count = 0
                disconnect_retries = 0
                timeout.reset()
                main_confirm.reset()
                continue

            # 维护中
            if self.appear(UNDER_MAINTENANCE, interval=5):
                logger.warning('Server under maintenance')
                self._handle_maintenance()
                # _handle_maintenance 会抛出异常，不会执行到这里

            # CN SDK updates can leave the game and rotate into Android's
            # installer. Let the bounded updater own those frames before the
            # next liveness check can mistake that transition for a crash.
            if UpdateHandler._is_cn_app_update(self):
                UpdateHandler._handle_cn_app_update(self)
                self.app_restart()
                return True

            # 版本更新（跳转 Google Play）
            if server_.is_oversea_server(self.config.Emulator_PackageName) and self.appear(
                GAME_UPGRADE_AVAILABLE, interval=0
            ):
                logger.warning('Game update available')
                UpdateHandler._handle_google_play_update(self)
                self.app_restart()
                return True

            # ==========================================
            # 加载状态
            # ==========================================

            # 热更新下载中
            # 开始下载
            if self.appear_then_click(PATCH_APPLY, interval=3):
                logger.info('Patch start...')
                network_error_count = 0
                disconnect_retries = 0
                timeout.reset()
                continue

            # 下载中
            # The new client checks/scans files before offering Proceed, then
            # downloads on the splash screen. These are read-only observations:
            # do not gate them on a click interval or let a long scan trigger the
            # unknown-screen watchdog. The confirmation is checked above so its
            # first actionable frame is handled immediately.
            if self.appear(PATCH_CHECKING) or self.appear(PATCH_DOWNLOADING):
                network_error_count = 0
                disconnect_retries = 0
                timeout.reset()
                self.device.stuck_record_clear()
                continue

            if self.appear(PATCH_PERCENT_SIGN, interval=3):
                logger.info('Patch downloading...')
                network_error_count = 0
                disconnect_retries = 0
                timeout.reset()
                continue

            # 加载中
            if self.appear(LOGIN_LOADING, interval=5, similarity=0.75)\
                    or self.appear(VERIFYING, interval=5):
                logger.info('Game loading...')
                network_error_count = 0
                disconnect_retries = 0
                self.device.stuck_record_clear()
                continue

            # ==========================================
            # 进入游戏
            # ==========================================

            # CN first launch requires consent. Only the empty box is clickable
            # here; verify the green check on a fresh screenshot before entering.
            # Leave the total timeout running so repeated failed checkbox clicks
            # cannot keep login alive indefinitely.
            if server_.is_cn_server(self.config.Emulator_PackageName) and self.appear_then_click(
                LOGIN_AGREEMENT_UNCHECKED, interval=2
            ):
                logger.info('Selecting CN login agreement')
                network_error_count = 0
                disconnect_retries = 0
                main_confirm.reset()
                continue

            # Both the CN agreement check and the text-only title use the
            # same empty click area: clicking the checkbox would revoke consent.
            if self.is_in_login_confirm(interval=2, use_luma=False):
                self.device.click(LOGIN_CONFIRM)
                logger.info('Clicking to enter game')
                login_success = True
                network_error_count = 0
                disconnect_retries = 0
                self.device.stuck_record_clear()
                timeout.reset()
                main_confirm.reset()
                continue

            # ==========================================
            # 登录后弹窗处理
            # ui_additional() 包含：签到/新角色/buff/礼包/通用弹窗
            # ==========================================

            if self.ui_additional():
                network_error_count = 0
                disconnect_retries = 0
                timeout.reset()
                main_confirm.reset()
                continue

            # popups
            if self.handle_login_popup():
                network_error_count = 0
                disconnect_retries = 0
                timeout.reset()
                main_confirm.reset()
                continue

        logger.info('Login completed')
        if self._maintenance_backup is not None:
            self._maintenance_backup.recover()
            self._maintenance_backup = None

        from tasks.activity.entry import SpecialActivityEntry

        if not SpecialActivityEntry(
            config=self.config,
            device=self.device,
            task="SpecialActivity",
        ).run_login_daily_reward():
            logger.warning('SpecialActivity: post-login reward failed')
        return True

    def _handle_maintenance(self):
        """
        处理维护公告

        流程:
            1. 关闭广告弹窗
            2. OCR 剩余维护时间
            3. 调整调度器
            4. 退出游戏并抛出异常

        Raises:
            TaskDeferred: 维护中，推迟当前任务
        """
        # 尝试关闭公告弹窗（不知道会不会出现1个以上弹窗的情况）
        if self.appear_then_click(ANNOUNCEMENT_CLOSE, interval=2):
            logger.info('Closed advertise popup')

        logger.hr('Handle maintenance')

        maintenance_minutes = self._ocr_maintenance_minutes()

        logger.info(f'Setting delay for {maintenance_minutes} minutes')
        self._delay_tasks_during_maintenance(maintenance_minutes)

        self.device.app_stop()

        deferred = TaskDeferred(
            f'Server under maintenance, waiting {maintenance_minutes} minutes'
        )
        deferred.app_stopped = True
        raise deferred

    def _ocr_maintenance_minutes(self) -> int:
        """
        OCR 维护剩余时间，失败则回退到 60 分钟
        """
        lang = self.config.Emulator_GameLanguage
        if lang == 'auto' or not lang:
            lang = 'cn'

        ocr = OcrWhiteLetterOnComplexBackground(
            OCR_MAINTENANCE_TIME, lang=lang, name='MaintenanceOCR'
        )
        duration = Duration(OCR_MAINTENANCE_TIME, lang=lang, name='MaintenanceDuration')
        timeout = Timer(8, count=16).start()

        while 1:
            self.device.screenshot()

            # 维护页有时先出现公告弹窗，先尝试关闭
            if self.appear_then_click(ANNOUNCEMENT_CLOSE, interval=2):
                continue

            text = ocr.ocr_single_line(self.device.image)
            td = duration.format_result(text)
            if td.total_seconds() > 0:
                minutes = max(1, int(td.total_seconds() // 60) + 1)
                logger.info(f'Maintenance OCR: {text} -> {minutes} minutes')
                return minutes

            if timeout.reached():
                break

        logger.warning('Maintenance OCR failed, fallback 60 minutes')
        return 60

    def _delay_tasks_during_maintenance(self, minutes: int):
        """
        Delay all enabled tasks whose next_run is within maintenance window.
        Re-schedule them sequentially starting from maintenance end.
        """
        now = datetime.now().replace(microsecond=0)
        delta = timedelta(minutes=minutes)
        limit = now + delta

        tasks = []
        for task_name, task_data in self.config.data.items():
            enable = deep_get(task_data, keys='Scheduler.Enable', default=False)
            next_run = deep_get(task_data, keys='Scheduler.NextRun', default=None)
            if not enable or not isinstance(next_run, datetime):
                continue
            if next_run <= limit:
                tasks.append((next_run, task_name))

        tasks.sort(key=lambda item: item[0])
        if tasks:
            scheduled = limit
            for _, task_name in tasks:
                self.config.modified[f'{task_name}.Scheduler.NextRun'] = scheduled
                scheduled = scheduled + timedelta(seconds=1)
            logger.info(f'Maintenance delay: rescheduled {len(tasks)} tasks starting at {limit}')
            self.config.update()

    def handle_app_login(self, *, wait_startup=False):
        """
        登录入口（带截图间隔调整），恢复登录默认立即检查。

        Args:
            wait_startup: 仅在刚启动或重启游戏进程后传入 True。
        """
        logger.info('handle_app_login')
        self.device.screenshot_interval_set(0.5)
        self.device.stuck_timer = Timer(300, count=300).start()
        try:
            self._handle_app_login(wait_startup=wait_startup)
        finally:
            self.device.screenshot_interval_set()
            self.device.stuck_timer = Timer(60, count=60).start()

    def app_stop(self):
        """停止游戏"""
        logger.hr('App stop')
        self.device.app_stop()

    def app_start(self):
        """启动游戏"""
        logger.hr('App start')
        self.device.app_start()
        self.handle_app_login(wait_startup=True)

    def app_restart(self):
        """重启游戏"""
        logger.hr('App restart')
        self.device.app_stop()
        self.device.app_start()
        self.handle_app_login(wait_startup=True)


def debug_step(config, device, args=None):
    action = "maintenance" if args is None else args.action
    task = Login(config, device=device)
    if action == "login":
        task.handle_app_login(wait_startup=False)
        return
    if action == "start":
        task.app_start()
        return
    if not task.appear(UNDER_MAINTENANCE, interval=0):
        raise SystemExit("请先打开维护页")
    print("维护剩余分钟（含超时估值）", task._ocr_maintenance_minutes())
