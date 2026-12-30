import re
from typing import Callable

import numpy as np

from module.base.base import ModuleBase
from module.base.button import ClickButton
from module.base.utils import color_similarity_2d, get_color
from module.exception import SessionInterrupted
from module.logger import logger
from module.ocr.language import resolve_ocr_lang
from module.ocr.ocr import Duration, OcrWhiteLetterOnComplexBackground
from tasks.base.assets.assets_base_page import BACK
from tasks.base.assets.assets_base_popup import *

# The startup "unable to connect to version server" dialog is captured on
# 2026-12-22 14:15 (global_cn 1280x720): title at (477,153)-(803,188) and its
# retry chevron at (640,560) matches the shared TOUCH_TO_CLOSE artwork.
VERSION_SERVER_ERROR_OCR_AREA = (440, 135, 840, 205)
VERSION_SERVER_ERROR_TEXTS = ("无法连接至版本服务器", "無法連接至版本伺服器")
VERSION_SERVER_ERROR_RETRY_INTERVAL_SECONDS = 5
_VERSION_SERVER_ERROR_STRIP_RE = re.compile(r"[\s。．.，,、!！?？:：;；()（）\[\]【】]+")


def normalize_version_server_error_text(text: str) -> str:
    return _VERSION_SERVER_ERROR_STRIP_RE.sub("", str(text or ""))


def match_active_close(image, similarity=0.85):
    """Require a usable panel cross, not just its shape behind a dim overlay."""
    if not AD_BUFF_X_CLOSE.match_template(image, similarity=similarity):
        return False
    # Forge transitions reach 70, while the visible panel icons start at 86.
    return min(get_color(image, AD_BUFF_X_CLOSE.button)) >= 75



class PopupHandler(ModuleBase):
    # Login owns its startup loop. Other tasks must unwind when the game has
    # lost its session, even when an inner page handler initiated the retry.
    _owns_login_flow = False
    VERSION_SERVER_ERROR_RETRY_INTERVAL_SECONDS = VERSION_SERVER_ERROR_RETRY_INTERVAL_SECONDS

    # def reward_appear(self) -> bool:
    #     for button in GET_REWARD.buttons:
    #         image = self.image_crop(button.search, copy=False)
    #         image = color_similarity_2d(image, color=(203, 181, 132))
    #         if button.match_template(image, direct_match=True):
    #             return True
    #     return False
    #
    # def handle_reward(self, interval=5, click_button: ButtonWrapper = None) -> bool:
    #     """
    #     Args:
    #         interval:
    #         click_button: Set a button to click
    #
    #     Returns:
    #         If handled.
    #     """
    #     # Same as ModuleBase.match_template()
    #     self.device.stuck_record_add(GET_REWARD)
    #
    #     if interval and not self.interval_is_reached(GET_REWARD, interval=interval):
    #         return False
    #
    #     appear = self.reward_appear()
    #
    #     if click_button is None:
    #         if appear:
    #             self.device.click(GET_REWARD)
    #     else:
    #         if appear:
    #             logger.info(f'{GET_REWARD} -> {click_button}')
    #             self.device.click(click_button)
    #
    #     if appear and interval:
    #         self.interval_reset(GET_REWARD, interval=interval)
    #
    #     return appear
    #
    # def handle_battle_pass_notification(self, interval=5) -> bool:
    #     """
    #     Popup notification that you enter battle pass the first time.
    #
    #     Args:
    #         interval:
    #
    #     Returns:
    #         If handled.
    #     """
    #     if self.appear_then_click(BATTLE_PASS_NOTIFICATION, interval=interval):
    #         return True
    #     if self.appear(POPUP_BATTLE_PASS_UPDATE, interval=interval):
    #         logger.info(f'{POPUP_BATTLE_PASS_UPDATE} -> {BATTLE_PASS_NOTIFICATION}')
    #         self.device.click(BATTLE_PASS_NOTIFICATION)
    #         return True
    #
    #     return False
    #
    # def handle_monthly_card_reward(self, interval=1) -> bool:
    #     """
    #     Popup at 04:00 server time if you have purchased the monthly card.
    #
    #     Args:
    #         interval:
    #
    #     Returns:
    #         If handled.
    #     """
    #     if self.appear_then_click(MONTHLY_CARD_REWARD, interval=interval):
    #         return True
    #     if self.appear_then_click(MONTHLY_CARD_GET_ITEM, interval=interval):
    #         return True
    #
    #     return False
    #
    def handle_popup_cancel(self, interval=2) -> bool:
        """
        Args:
            interval:

        Returns:
            If handled.
        """
        if self.appear_then_click(POPUP_CANCEL, interval=interval):
            return True

        return False

    def handle_popup_confirm(self, interval=2) -> bool:
        """
        Args:
            interval:

        Returns:
            If handled.
        """
        if self.appear_then_click(POPUP_CONFIRM, interval=interval):
            return True

        return False

    def handle_broadcast(self, interval=1) -> bool:
        """
        Handle chained broadcast popups.

        Flow:
            1) Click BROADCAST entry button to open detail.
            2) Click POPUP_CONFIRM to close the current detail.
            3) If there are more broadcast details, outer state loop will call this
               again and continue until all are cleared.

        Returns:
            If handled.
        """
        if not hasattr(self, '_broadcast_confirm_pending'):
            self._broadcast_confirm_pending = False
        # if not hasattr(self, '_broadcast_ocr_logged'):
        #     self._broadcast_ocr_logged = False

        if self.appear_then_click(BROADCAST, interval=interval):
            self._broadcast_confirm_pending = True
            # self._broadcast_ocr_logged = False
            logger.info('Broadcast opened')
            return True

        if self._broadcast_confirm_pending:
            # if not self._broadcast_ocr_logged:
            #     self.log_broadcast_ocr()
            #     self._broadcast_ocr_logged = True

            if self.appear_then_click(POPUP_CONFIRM, interval=interval):
                # self._broadcast_ocr_logged = False
                logger.info('Broadcast confirmed')
                return True

            if not self.appear(BROADCAST) and not self.appear(POPUP_CONFIRM):
                self._broadcast_confirm_pending = False

        return False

    def _broadcast_ocr_lang(self) -> str:
        lang = getattr(self.config, 'Emulator_GameLanguage', 'cn')
        if lang in ('auto', '', None):
            return 'cn'
        if lang in ('global_cn', 'zh', 'zh_cn'):
            return 'cn'
        if lang in ('global_en', 'en_us', 'en'):
            return 'en'
        return 'cn'

    def log_broadcast_ocr(self):
        lang = self._broadcast_ocr_lang()

        content_ocr = OcrWhiteLetterOnComplexBackground(
            OCR_BROADCAST_CONTENT, lang=lang, name='BroadcastContentOCR'
        )
        content = content_ocr.ocr_single_line(self.device.image)

        remain_ocr = OcrWhiteLetterOnComplexBackground(
            OCR_BROADCAST_REMAIN_TIME, lang=lang, name='BroadcastRemainOCR'
        )
        remain_text = remain_ocr.ocr_single_line(self.device.image)
        remain_duration = Duration(
            OCR_BROADCAST_REMAIN_TIME, lang=lang, name='BroadcastRemainDuration'
        ).format_result(remain_text)
        remain_minutes = int(remain_duration.total_seconds() // 60)

        logger.info(f'Broadcast OCR content: {content}')
        if remain_duration.total_seconds() > 0:
            logger.info(f'Broadcast OCR remain: {remain_text} ({remain_minutes} min)')
        else:
            logger.info(f'Broadcast OCR remain: {remain_text}')
    #
    # def handle_popup_single(self, interval=2) -> bool:
    #     """
    #     Popup with one single confirm button in the middle.
    #
    #     Args:
    #         interval:
    #
    #     Returns:
    #         If handled.
    #     """
    #     if self.appear_then_click(POPUP_SINGLE, interval=interval):
    #         return True
    #
    #     return False
    #
    # def handle_get_light_cone(self, interval=2) -> bool:
    #     """
    #     Popup when getting a light cone from Echo of War.
    #
    #     Args:
    #         interval:
    #
    #     Returns:
    #         If handled.
    #     """
    #     if self.appear(GET_LIGHT_CONE, interval=interval):
    #         logger.info(f'{GET_LIGHT_CONE} -> {GET_REWARD}')
    #         self.device.click(GET_REWARD)
    #         return True
    #
    #     return False
    #
    # def handle_get_character(self, interval=2) -> bool:
    #     """
    #     Popup when getting a character from rogue rewards.
    #
    #     Args:
    #         interval:
    #
    #     Returns:
    #         If handled.
    #     """
    #     if self.appear(GET_CHARACTER, interval=interval):
    #         logger.info(f'{GET_CHARACTER} -> {GET_REWARD}')
    #         self.device.click(GET_REWARD)
    #         return True
    #
    #     return False
    #
    # def handle_forgotten_hall_buff(self, interval=2):
    #     """
    #     Handle buff popups when entering forgotten hall
    #
    #     Returns:
    #         bool: If handled.
    #     """
    #     if self.match_template_luma(BUFF_Forgotten_Hall, interval=interval):
    #         logger.info(f'{BUFF_Forgotten_Hall} -> {BUFF_CLICK}')
    #         self.device.click(BUFF_CLICK)
    #         return True
    #     if self.match_template_luma(BUFF_Pure_Fiction, interval=interval):
    #         logger.info(f'{BUFF_Pure_Fiction} -> {BUFF_CLICK}')
    #         self.device.click(BUFF_CLICK)
    #         return True
    #     if self.match_template_luma(BUFF_Apocalyptic_Shadow, interval=interval):
    #         logger.info(f'{BUFF_Apocalyptic_Shadow} -> {BUFF_CLICK}')
    #         self.device.click(BUFF_CLICK)
    #         return True
    #     return False

    # def handle_ui_close(self, appear_button: ButtonWrapper | Callable, interval=2) -> bool:
    #     """
    #     Args:
    #         appear_button: Click if button appears
    #         interval:
    #
    #     Returns:
    #         If handled.
    #     """
    #     if callable(appear_button):
    #         if self.interval_is_reached(appear_button, interval=interval) and appear_button():
    #             logger.info(f'{appear_button.__name__} -> {CLOSE}')
    #             self.device.click(CLOSE)
    #             self.interval_reset(appear_button, interval=interval)
    #             return True
    #     else:
    #         if self.appear(appear_button, interval=interval):
    #             logger.info(f'{appear_button} -> {CLOSE}')
    #             self.device.click(CLOSE)
    #             return True
    #
    #     return False
    #
    def handle_ui_back(self, appear_button: ButtonWrapper | Callable, interval=2) -> bool:
        """
        Args:
            appear_button: Click if button appears
            interval:

        Returns:
            If handled.
        """
        if callable(appear_button):
            if self.interval_is_reached(appear_button, interval=interval) and appear_button():
                logger.info(f'{appear_button.__name__} -> {BACK}')
                self.device.click(BACK)
                self.interval_reset(appear_button, interval=interval)
                return True
        else:
            if self.appear(appear_button, interval=interval):
                logger.info(f'{appear_button} -> {BACK}')
                self.device.click(BACK)
                return True

        return False

    # E7
    def _version_server_error_title(self) -> str:
        image = getattr(self.device, "image", None)
        if not isinstance(image, np.ndarray):
            return ""
        cached = getattr(self, "_version_server_error_cache", None)
        if cached is not None and cached[0] is image:
            return cached[1]
        ocr = OcrWhiteLetterOnComplexBackground(
            ClickButton(VERSION_SERVER_ERROR_OCR_AREA, name="VersionServerErrorTitle"),
            lang=resolve_ocr_lang(self.config),
            name="VersionServerErrorTitle",
        )
        text = ocr.ocr_single_line(image) or ""
        self._version_server_error_cache = (image, text)
        return text

    def is_version_server_error(self) -> bool:
        """
        Detect the startup '无法连接至版本服务器' retry dialog.

        Its retry chevron matches TOUCH_TO_CLOSE, so it must be handled as a
        network failure instead of a generic touch-to-close popup.
        """
        image = getattr(self.device, "image", None)
        if not isinstance(image, np.ndarray):
            return False
        if not self.appear(TOUCH_TO_CLOSE, interval=0):
            return False
        text = normalize_version_server_error_text(self._version_server_error_title())
        return any(phrase in text for phrase in VERSION_SERVER_ERROR_TEXTS)

    def handle_touch_to_close(self, interval=2) -> bool:
        """
        Handle "Touch to close" popup in Epic Seven.

        Common popup that appears in various situations:
        - Game update notification
        - Network errors
        - Friendship points arrival

        Args:
            interval:

        Returns:
            If handled.
        """
        # The version-server retry chevron shares this artwork but retries a
        # network request, not closes a popup.
        if self.is_version_server_error():
            return False
        return bool(self.appear_then_click(TOUCH_TO_CLOSE, interval=interval))

    def handle_network_error(self, interval=5) -> bool:
        """
        Handle network error popups in Epic Seven.

        Case 1: "与服务器的连接已中断" (Server connection lost)
            -> Click retry -> Interrupt the current task for login recovery
        Case 2: "网络连接异常" (Network connection abnormal)
        这里我为了偷懒，把 “设备时间异常” 作为同样逻辑处理了，反正都是需要踢回来到登录界面的
            -> Wait 3s -> Click retry -> Stay in place

        Args:
            interval:

        Returns:
            If handled.
        """
        # Case 0: Startup version-server connection failure.
        if self.is_version_server_error():
            retry_interval = max(interval, self.VERSION_SERVER_ERROR_RETRY_INTERVAL_SECONDS)
            if not self.interval_is_reached(TOUCH_TO_CLOSE, interval=retry_interval):
                return False
            logger.warning('Unable to connect to version server, clicking retry')
            if not self.appear(TOUCH_TO_CLOSE):
                TOUCH_TO_CLOSE.clear_offset()
            self.interval_reset(TOUCH_TO_CLOSE, interval=retry_interval)
            self.device.click(TOUCH_TO_CLOSE)
            if not self._owns_login_flow:
                raise SessionInterrupted('version server unreachable')
            return True

        # Case 1: Server connection lost
        if self.appear(NETWORK_ERROR_DISCONNECT, interval=interval):
            logger.warning('Network disconnected, clicking retry')
            # The retry arrow can be much higher than the default close area.
            # Never reuse an offset left by an unrelated popup or a failed match.
            if not self.appear(TOUCH_TO_CLOSE):
                TOUCH_TO_CLOSE.clear_offset()
            self.device.click(TOUCH_TO_CLOSE)
            if not self._owns_login_flow:
                raise SessionInterrupted('server connection lost')
            return True

        # Case 2: Network abnormal (need to wait before retry)
        if self.appear(NETWORK_ERROR_ABNORMAL, interval=interval):
            logger.warning('Network abnormal, waiting 3s before retry')
            self.device.sleep(3)
            self.device.click(TOUCH_TO_CLOSE)
            return True

        return False

    def handle_popup_close(self, interval=2) -> bool:
        """Keep a foreground hint exclusive even while its click is on cooldown."""
        # The version-server retry chevron shares TOUCH_TO_CLOSE artwork but
        # retries a network request instead of closing a hint; never consume it
        # as a generic popup close.
        if self.is_version_server_error():
            return False
        if not self.appear(TOUCH_TO_CLOSE):
            return self.handle_ad_buff_x_close(interval=interval)
        if not interval or self.interval_is_reached(TOUCH_TO_CLOSE, interval=interval):
            self.device.click(TOUCH_TO_CLOSE)
            if interval:
                self.interval_reset(TOUCH_TO_CLOSE, interval=interval)
        return True

    def handle_ad_buff_x_close(self, interval=2) -> bool:
        """
        Handle common ad/buff popup that has an "X" close button.

        Returns:
            If handled.
        """
        if self.appear_then_click(AD_BUFF_X_CLOSE, interval=interval):
            return True
        return False

    def handle_skip_tutorial(self, interval=2) -> bool:
        """
        Handle "Skip tutorial" popup new accounts and new functions.

        Returns:
            If handled.
        """
        if self.appear_then_click(SKIP_TUTORIAL, interval=interval):
            return True
        return False
