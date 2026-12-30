import re
from collections.abc import Callable
from copy import copy
from dataclasses import dataclass
from typing import Literal

import cv2

from module.base.button import ButtonWrapper, ClickButton, match_template
from module.base.timer import Timer
from module.base.utils import area_offset
from module.ocr.language import resolve_ocr_lang as resolve_ocr_lang
from module.ocr.ocr import Digit, DigitCounter, Ocr, OcrWhiteLetterOnComplexBackground

PurchaseQuantityStrategy = Literal["once", "target", "max"]
PurchaseAdjustAction = Literal["none", "min", "max", "plus", "minus"]


def _valid_store_dialog_item(text: str) -> str | None:
    if not 2 <= len(text) <= 32:
        return None
    if not any(char.isalnum() for char in text):
        return None
    return text


def _is_same_dialog_item_for_cancel(previous: str | None, current: str | None) -> bool:
    """Compare two dialog item reads strictly for the POPUP_CANCEL path.

    Exact matches always pass. To tolerate a single trailing OCR noise glyph
    observed on real frames (e.g. ``下级神器强化石围`` vs ``下级神器强化石``),
    only a pure 1-character suffix insertion/deletion is accepted when the
    shorter read has at least 4 characters. All other differences—including
    prefix/middle edits, length deltas >= 2, and replaced items—are rejected.
    """
    if not previous or not current:
        return False
    if previous == current:
        return True
    shorter, longer = (previous, current) if len(previous) <= len(current) else (current, previous)
    if len(shorter) < 4:
        return False
    if len(longer) - len(shorter) == 1 and longer.startswith(shorter):
        return True
    return False


def store_card_title_area(area: tuple[int, int, int, int], width: int = 1280) -> tuple[int, int, int, int]:
    """Return the shelf card title OCR region above a matched item icon."""
    x1, y1, x2, _ = area
    cx = (x1 + x2) // 2
    return (max(0, cx - 92), max(0, y1 - 62), min(width, cx + 92), max(0, y1 - 24))


def verify_store_card_title(
    image,
    config,
    area: tuple[int, int, int, int],
    *,
    expected_keywords: tuple[str, ...] = (),
    forbidden_keywords: tuple[str, ...] = (),
) -> bool:
    """Verify the shelf card title above ``area`` before clicking to open it.

    Only enforced for Simplified Chinese (``cn``) OCR where the card title
    keywords are calibrated. Fail-closed on forbidden keywords or missing
    expected keywords.
    """
    if not expected_keywords and not forbidden_keywords:
        return True
    lang = resolve_ocr_lang(config)
    if lang != "cn":
        return True
    if image is None or area is None:
        return False
    height, width = image.shape[:2]
    title_area = store_card_title_area(area, width=width)
    if title_area[2] <= title_area[0] or title_area[3] <= title_area[1] or title_area[3] > height:
        return False
    ocr = OcrWhiteLetterOnComplexBackground(ClickButton(title_area, name="StoreCardTitle"), lang=lang)
    raw = ocr.ocr_single_line(image)
    text = "".join(raw.split()) if raw else ""
    if not text:
        return False
    if any(word in text for word in forbidden_keywords):
        return False
    if expected_keywords and not any(word in text for word in expected_keywords):
        return False
    return True


TRANSMIT_SINGLE = {
    'inheritance_reforging_stone_selection_chest': '装备炼制石选择箱',
    'inheritance_greater_artifact_charm': '上级神器强化石',
    'inheritance_greater_accessory_charm': '上级饰品强化石',
}
TRANSMIT_MULTI = {
    'inheritance_potential_fragments': '潜能开发碎片',
    'inheritance_morogora': '魔罗戈拉',
    'inheritance_lesser_artifact_charm': '下级神器强化石',
    'inheritance_lesser_accessory_charm': '下级饰品强化石',
}


def _store_dialog_item(device, *, single=False, offset=(0, 0)) -> str | None:
    """Return the verified Simplified Chinese purchase dialog item identity.

    The item name identifies this dialog across adjacent frames. It is not an
    allowlist: any readable item under the verified title is a valid identity,
    while an unreadable title or item must never authorize a cancel click.
    """
    from tasks.store.assets.assets_store_actions import (
        OCR_STORE_ITEM_MULTI,
        OCR_STORE_ITEM_SINGLE,
        OCR_STORE_TITLE_MULTI,
        OCR_STORE_TITLE_SINGLE,
    )
    lang = resolve_ocr_lang(getattr(device, "config", None))
    if lang != "cn":
        return None

    def read(name, field):
        button = ClickButton(area_offset(field.area, offset), name=name)
        ocr = OcrWhiteLetterOnComplexBackground(button, lang=lang)
        text = ocr.ocr_single_line(device.image)
        return "".join(text.split()) if text else ""

    if read("StoreDialogTitle", OCR_STORE_TITLE_SINGLE if single else OCR_STORE_TITLE_MULTI) != "购买商品":
        return None
    item = read("StoreDialogItem", OCR_STORE_ITEM_SINGLE if single else OCR_STORE_ITEM_MULTI)
    if single and item == '2个上级饰品强化石':
        item = '上级饰品强化石'
    elif not single and item == '2个下级饰品强化石':
        item = '下级饰品强化石'
    return _valid_store_dialog_item(item)


def read_transmit_balance(device) -> int | None:
    """Read the silver counter between its icon and gold on the open shelf."""
    from tasks.store.assets.assets_store_transmit import SILVER_TRANSMIT_BALANCE

    return _store_balance(device.image, SILVER_TRANSMIT_BALANCE, 'TransmitBalance')


def read_conquest_balance(device) -> int | None:
    from tasks.base.assets.assets_base_resource_bar import CONQUEST_POINT_ICON

    return _store_balance(device.image, CONQUEST_POINT_ICON, 'ConquestBalance')


def _store_balance(image, currency, name):
    from tasks.base.assets.assets_base_resource_bar import GOLD_ICON, OCR_RESOURCE_BAR

    bar = OCR_RESOURCE_BAR.area
    icon = copy(currency.buttons[0])
    icon.load_search(bar)
    if not icon.match_template(image):
        return None
    _, top, left, bottom = icon.button
    if bar[2] - left < 10 + GOLD_ICON.width:
        return None
    gold = copy(GOLD_ICON.buttons[0])
    gold.load_search((left, bar[1], bar[2], bar[3]))
    if not gold.match_template(image) or not 10 <= gold.button[0] - left <= 120:
        return None
    crop = image[top:bottom, left:gold.button[0]]
    # Check every edge before either OCR pass. A clipped prefix can leave a
    # valid but much smaller amount, even with a high recognition score.
    x, y, width, height = cv2.boundingRect(cv2.inRange(crop, (175, 175, 175), (255, 255, 255)))
    if not x or not y or x + width == crop.shape[1] or y + height == crop.shape[0]:
        return None
    # Short balances may have more padding than ink.
    if x > 6 or x + width + 6 < crop.shape[1]:
        value = _store_number(crop, name)
        if value is not None:
            return value
    return _store_number(crop[:, max(0, x - 6):x + width + 6], name)


_FULL_WIDTH_DIGITS = str.maketrans('０１２３４５６７８９', '0123456789')


def _store_number(crop, name):
    reader = Ocr(ClickButton((0, 0, crop.shape[1], crop.shape[0]), name=name), lang='cn')
    text, score = reader.ocr_multi_lines([crop])[0]
    text = text.strip().translate(_FULL_WIDTH_DIGITS)
    if score < 0.85 or not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', text):
        return None
    return int(text.replace(',', ''))


def verify_store_item(device, *, single: bool, expected: ButtonWrapper) -> bool:
    from tasks.store.assets.assets_store_actions import (
        BUY_CONFIRM_MULTI,
        BUY_CONFIRM_SINGLE,
        STORE_ITEM_MULTI_SEARCH,
        STORE_ITEM_SINGLE_SEARCH,
        STORE_MOBILITY_ICON,
    )
    from tasks.store.assets.assets_store_items import MOBILITY_40

    confirm = BUY_CONFIRM_SINGLE if single else BUY_CONFIRM_MULTI
    if not confirm.match_template(device.image):
        return False
    field = STORE_ITEM_SINGLE_SEARCH if single else STORE_ITEM_MULTI_SEARCH
    left, top, right, bottom = area_offset(field.area, confirm.button_offset)
    # The dialog renders shelf artwork at 128%. Exclude the stamina card's
    # purchase limit, which is not part of the item in the dialog.
    icon = STORE_MOBILITY_ICON if expected is MOBILITY_40 else expected
    template = cv2.resize(icon.buttons[0].image, None, fx=1.28, fy=1.28)
    return match_template(device.image[top:bottom, left:right], template)


def _store_shelf_has_content(image) -> bool:
    """Confirm both a selected category and visible stock or a cooldown."""
    from module.config import server
    from tasks.store.assets import assets_store_items as items
    from tasks.store.assets.assets_store_entries import (
        COMMON_STORE_CHECK,
        CONQUEST_POINTS_STORE_CHECK,
        SUB_STORE_ENTRY,
    )

    def visible(asset, area):
        # The sidebar and cards move when tabs are inserted. Do not change the
        # search area or click offset used by the store's purchase workflow.
        probe = copy(asset.buttons[0])
        probe.load_search(area)
        return probe.match_template_color(image)

    if not any(visible(tab, SUB_STORE_ENTRY.area) for tab in (COMMON_STORE_CHECK, CONQUEST_POINTS_STORE_CHECK)):
        return False

    # A sold-out card can still prove that the shelf has rendered.
    markers = (
        items.ITEM_IN_CD, items.DAILY_FREE_ITEM, items.ARENA_FLAG, items.MOBILITY_40,
        items.MOROGORA, items.POTENTIAL_FRAGMENTS, items.EQUIPMENT_REFORGING_STONE_SELECTION_CHEST,
        items.LESSER_ACCESSORY_CHARM, items.GREATER_ACCESSORY_CHARM,
        items.LESSER_ARTIFACT_CHARM, items.GREATER_ARTIFACT_CHARM,
    )
    if server.lang == 'global_cn':
        from tasks.store.assets.assets_store_friendship_gift import FRIENDSHIP_GIFT_ITEM
        markers += (FRIENDSHIP_GIFT_ITEM,)
    return any(visible(item, items.STORE_ITEMS_SEARCH.area) for item in markers)


def dismiss_store_purchase(device, *, other_page: Callable[[], bool] | None = None) -> bool:
    """Cancel a leftover purchase dialog once before leaving the store.

    Pages:
        in: current screenshot, possibly a blocked store
        out: unobstructed store, unchanged unrelated page, or explicit failure
    """
    from tasks.base.assets.assets_base_page import BACK
    from tasks.base.assets.assets_base_popup import POPUP_CANCEL
    from tasks.store.assets.assets_store_actions import (
        BUY_CONFIRM_MULTI,
        BUY_CONFIRM_SINGLE,
        BUY_MAX,
        BUY_MIN,
    )
    from tasks.store.assets.assets_store_entries import STORE_CHECK

    def has_controls():
        return any(button.match_template(device.image) for button in
                   (BUY_CONFIRM_MULTI, BUY_MIN, BUY_MAX, BUY_CONFIRM_SINGLE))

    # The store title is still detectable under the overlay. Neither BACK
    # nor the toolbar can dismiss it. Pin the layout across the fresh-frame
    # check: a single-item dialog has a different cancel row and no slider.
    single = BUY_CONFIRM_SINGLE.match_template_color(device.image)
    cancel = copy(POPUP_CANCEL.buttons[0])
    x1, y1, x2, y2 = STORE_CHECK.area

    def identify():
        if single:
            if BUY_CONFIRM_SINGLE.match_template_color(device.image) and cancel.match_template_color(device.image):
                return _store_dialog_item(device, single=True, offset=BUY_CONFIRM_SINGLE.button_offset)
            return None
        if (BUY_CONFIRM_MULTI.match_template(device.image)
                and (BUY_MIN.match_template(device.image) or BUY_MAX.match_template(device.image))
                and cancel.match_template_color(device.image)):
            return _store_dialog_item(device, offset=BUY_CONFIRM_MULTI.button_offset)
        return None

    def title_brightness():
        return device.image[y1:y2, x1:x2].mean()

    def shelf_visible(dimmed=None):
        # A bright header can survive a blank or noisy panel.
        return (STORE_CHECK.match_template(device.image) and not has_controls()
                and not cancel.match_template(device.image)
                and BACK.match_template_color(device.image)
                and (dimmed is None or title_brightness() > 2 * dimmed)
                and _store_shelf_has_content(device.image))

    def other_page_visible():
        return (other_page is not None and not has_controls()
                and not cancel.match_template(device.image) and other_page())

    def clear_page(dimmed=None):
        return shelf_visible(dimmed) or other_page_visible()

    if not STORE_CHECK.match_template(device.image) or not has_controls():
        # A missing marker does not establish a clear page. Never carry a cancel
        # across an unidentified frame, even if a dialog appears on a later one.
        for attempt in range(3):
            if attempt:
                device.screenshot()
            if not device.image.any():
                continue
            if STORE_CHECK.match_template(device.image):
                if shelf_visible():
                    return True
            elif other_page_visible():
                return True
        return False

    dimmed = title_brightness()

    # Identical controls can belong to a different item by the next frame.
    # Never act on an unreadable or replaced modal, even to cancel it.
    previous = identify()
    if previous is None:
        return False
    device.screenshot()
    if clear_page(dimmed):
        return True
    if not STORE_CHECK.match_template(device.image) or not _is_same_dialog_item_for_cancel(previous, identify()):
        return False
    device.click(cancel)
    timeout = Timer(4, count=4).start()
    while True:
        device.screenshot()
        if clear_page(dimmed):
            return True
        if timeout.reached():
            return False


@dataclass(frozen=True)
class PurchaseCounterPreset:
    name: str
    area: tuple[int, int, int, int]

    def to_button(self) -> ClickButton:
        return ClickButton(self.area, name=self.name)


@dataclass(frozen=True)
class ItemPurchasePlan:
    name: str
    asset: ButtonWrapper
    desired_quantity: int = 1
    quantity_strategy: PurchaseQuantityStrategy = "once"
    direct_click: bool = False
    scroll_before: bool = False
    counter_preset: PurchaseCounterPreset | None = None
    purchase_limit: int = 1
    remaining_counter_preset: PurchaseCounterPreset | None = None
    requires_reward_popup: bool = False
    # Rising-price gifts fulfill the period target through separate payments.
    single_purchase: bool = False
    # Optional shelf card title guard (cn OCR) checked before opening a card.
    expected_title_keywords: tuple[str, ...] = ()
    forbidden_title_keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class PurchaseResult:
    success: bool
    quantity: int = 0
    counter: tuple[int, int, int] = (0, 0, 0)
    quantity_source: str = "default"


@dataclass(frozen=True)
class PurchaseSelection:
    quantity: int = 1
    action: PurchaseAdjustAction = "none"
    counter: tuple[int, int, int] = (0, 0, 0)
    source: str = "default"


class StorePurchaseCounterOcr(DigitCounter):
    def after_process(self, result):
        return normalize_purchase_counter_text(result)


class StoreRemainingPurchaseTimesOcr(Digit):
    def after_process(self, result):
        return normalize_purchase_counter_text(result)


def normalize_purchase_counter_text(result: str) -> str:
    result = result.strip()
    result = result.replace(" ", "")
    result = result.replace(",", "").replace("，", "")
    result = result.replace("。", "").replace("：", ":")
    result = result.replace("／", "/")
    result = result.replace("I", "1").replace("l", "1").replace("|", "1")
    result = result.replace("O", "0").replace("o", "0")
    result = result.replace("S", "5").replace("s", "5")
    return result


def parse_purchase_counter_text(result: str) -> tuple[int, int, int]:
    result = normalize_purchase_counter_text(result)
    matched = re.search(r"(\d+)\s*/\s*(\d+)", result)
    if matched is None:
        return 0, 0, 0

    current = int(matched.group(1))
    total = int(matched.group(2))
    if total <= 0 or current < 0 or current > total:
        return 0, 0, 0
    return current, total - current, total


def counter_to_text(counter: tuple[int, int, int]) -> str:
    current, _, total = counter
    return f"{current}/{total}"


def is_valid_purchase_counter(counter: tuple[int, int, int]) -> bool:
    current, remain, total = counter
    return total > 0 and 0 <= current <= total and remain == total - current


def normalize_config_purchase_quantity(value, maximum: int = 1) -> int:
    """
    Normalize limited-purchase config value into a bounded quantity.

    Quantity fields are expected to come from select/input values only.
    Stale bool values are treated as invalid so old configs cannot silently buy
    1 item after schema changes.
    """
    if isinstance(value, bool):
        return 0
    if value in (None, ""):
        return 0
    try:
        value = int(value)
    except (TypeError, ValueError):
        return 0
    value = max(value, 0)
    maximum = max(int(maximum), 0)
    if maximum > 0:
        value = min(value, maximum)
    return value


def ocr_purchase_counter(image, config, preset: PurchaseCounterPreset) -> tuple[int, int, int]:
    return StorePurchaseCounterOcr(
        preset.to_button(),
        lang=resolve_ocr_lang(config),
        name=preset.name,
    ).ocr_single_line(image)


def ocr_purchase_counter_white_fallback(
    image, config, preset: PurchaseCounterPreset
) -> tuple[int, int, int]:
    """Retry counter OCR with white-letter filtering to suppress translucent background bleed."""
    text = OcrWhiteLetterOnComplexBackground(
        preset.to_button(),
        lang=resolve_ocr_lang(config),
        name=f'{preset.name}White',
    ).ocr_single_line(image)
    return parse_purchase_counter_text(str(text))


def ocr_remaining_buy_times(image, config, preset: PurchaseCounterPreset) -> int:
    return StoreRemainingPurchaseTimesOcr(
        preset.to_button(),
        lang=resolve_ocr_lang(config),
        name=preset.name,
    ).ocr_single_line(image)


def resolve_period_purchase_quantity(
    desired_total: int,
    purchase_limit: int,
    remaining_times: int,
) -> tuple[int, int]:
    purchase_limit = max(int(purchase_limit), 0)
    if purchase_limit <= 0:
        return 0, 0

    desired_total = normalize_config_purchase_quantity(
        desired_total,
        maximum=purchase_limit,
    )
    remaining_times = max(int(remaining_times), 0)
    remaining_times = min(remaining_times, purchase_limit)

    already_bought = max(purchase_limit - remaining_times, 0)
    need_to_buy = max(desired_total - already_bought, 0)
    need_to_buy = min(need_to_buy, remaining_times)
    return already_bought, need_to_buy


def resolve_purchase_quantity(
    strategy: PurchaseQuantityStrategy,
    counter: tuple[int, int, int],
    desired_quantity: int = 1,
    fallback: int = 1,
) -> tuple[int, str]:
    fallback = max(fallback, 1)
    desired_quantity = max(desired_quantity, 1)
    if strategy == "max":
        if is_valid_purchase_counter(counter):
            _, _, total = counter
            return total, "counter"
        return fallback, "fallback"
    if strategy == "target":
        if is_valid_purchase_counter(counter):
            _, _, total = counter
            return min(desired_quantity, total), "counter"
        return min(desired_quantity, fallback), "fallback"
    return fallback, "default"


def plan_purchase_selection(
    strategy: PurchaseQuantityStrategy,
    counter: tuple[int, int, int],
    desired_quantity: int = 1,
    fallback: int = 1,
) -> PurchaseSelection:
    quantity, source = resolve_purchase_quantity(
        strategy=strategy,
        counter=counter,
        desired_quantity=desired_quantity,
        fallback=fallback,
    )
    if strategy == "once" or not is_valid_purchase_counter(counter):
        return PurchaseSelection(quantity=quantity, counter=counter, source=source)

    current, _, total = counter
    if current == quantity:
        return PurchaseSelection(quantity=quantity, counter=counter, source=source)
    if quantity <= 1:
        action: PurchaseAdjustAction = "min"
    elif quantity >= total:
        action = "max"
    elif current < quantity:
        action = "plus"
    else:
        action = "minus"
    return PurchaseSelection(
        quantity=quantity,
        action=action,
        counter=counter,
        source=source,
    )
