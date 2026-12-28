import re
from collections.abc import Callable
from copy import copy
from dataclasses import dataclass
from typing import Literal

import cv2

from module.base.button import ButtonWrapper, ClickButton
from module.base.timer import Timer
from module.base.utils import area_offset
from module.ocr.language import resolve_ocr_lang as resolve_ocr_lang
from module.ocr.ocr import Digit, DigitCounter, Ocr, OcrWhiteLetterOnComplexBackground

PurchaseQuantityStrategy = Literal["once", "target", "max"]
PurchaseAdjustAction = Literal["none", "min", "max", "plus", "minus"]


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
TRANSMIT_TITLES = TRANSMIT_SINGLE | TRANSMIT_MULTI


def _store_dialog_item(device, *, single=False, offset=(0, 0)) -> str | None:
    """Read the title and item from the same Simplified Chinese dialog."""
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
    if single:
        if item == '2个上级饰品强化石':
            item = '上级饰品强化石'
        return item if item in TRANSMIT_SINGLE.values() or item in {'5面旗帜', '魔罗戈拉'} else None
    if item == '2个下级饰品强化石':
        item = '下级饰品强化石'
    return item if item in TRANSMIT_MULTI.values() or item in {'混沌票券', '40点行动力'} else None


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
    return _read_number_strip(crop, name, (175, 175, 175), (255, 255, 255), full_width=True)


def _read_number_strip(crop, name, lower, upper, *, full_width=False):
    # Check every edge before either OCR pass. A clipped prefix can leave a
    # valid but much smaller amount, even with a high recognition score.
    x, y, width, height = cv2.boundingRect(cv2.inRange(crop, lower, upper))
    if not x or not y or x + width == crop.shape[1] or y + height == crop.shape[0]:
        return None
    # Preserve separators on the resource bar. Short balances can have more
    # padding than ink, so also allow the same tight crop used for prices.
    if full_width and (x > 6 or x + width + 6 < crop.shape[1]):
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


def verify_transmit_payment(device, *, single: bool, expected: str, total: int) -> bool:
    from tasks.store.assets.assets_store_transmit import SILVER_TRANSMIT_PRICE

    return _verify_payment(device, SILVER_TRANSMIT_PRICE, single, expected, total)


def verify_conquest_payment(device, *, single: bool, expected: str, total: int) -> bool:
    from tasks.store.assets.assets_store_actions import CONQUEST_POINT_PRICE

    return _verify_payment(device, CONQUEST_POINT_PRICE, single, expected, total)


def _verify_payment(device, currency, single, expected, total):
    from tasks.store.assets.assets_store_actions import (
        BUY_CONFIRM_MULTI,
        BUY_CONFIRM_SINGLE,
        OCR_STORE_PRICE_MULTI,
        OCR_STORE_PRICE_SINGLE,
    )

    confirm = BUY_CONFIRM_SINGLE if single else BUY_CONFIRM_MULTI
    if not confirm.match_template(device.image):
        return False
    offset = confirm.button_offset
    if _store_dialog_item(device, single=single, offset=offset) != expected:
        return False
    field = OCR_STORE_PRICE_SINGLE if single else OCR_STORE_PRICE_MULTI
    price = copy(currency.buttons[0])
    price.load_search(area_offset(field.search, offset))
    if not price.match_template_color(device.image):
        return False
    # The icon's right edge varies by currency. Include all ink between it
    # and the end of the price field before trimming the empty margins.
    _, top, right, bottom = area_offset(field.area, offset)
    strip = device.image[top:bottom, price.button[2]:right]
    return _read_number_strip(strip, 'StoreCost', (170, 130, 0), (255, 255, 170)) == total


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
        STORE_CANCEL_MULTI_SEARCH,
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
    if not single:
        cancel.load_search(STORE_CANCEL_MULTI_SEARCH.area)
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
            elif (other_page is not None and not has_controls()
                  and not cancel.match_template(device.image) and other_page()):
                return True
        return False

    dimmed = title_brightness()

    # Identical controls can belong to a different item by the next frame.
    # Never act on an unreadable or replaced modal, even to cancel it.
    previous = identify()
    if previous is None:
        return False
    device.screenshot()
    if shelf_visible(dimmed):
        return True
    if not STORE_CHECK.match_template(device.image) or identify() != previous:
        return False
    device.click(cancel)
    timeout = Timer(4, count=4).start()
    while True:
        device.screenshot()
        if shelf_visible(dimmed):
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
    _, _, total = counter
    return total > 0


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
