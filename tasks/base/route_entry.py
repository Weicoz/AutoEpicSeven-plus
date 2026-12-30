from module.base.button import ButtonWrapper, ClickButton
from module.base.utils import area_offset
from module.logger import logger
from tasks.base.assets.assets_base_page import MAIN_GOTO_COMMON_ACTIVITY, MAIN_GOTO_SECRET_SHOP


def match_route_entry(button: ButtonWrapper, image) -> ClickButton | None:
    """Locate an entry and return a snapshot of this frame's click coordinates."""
    # The pass and milestone can occupy different rows at the same rank.
    # Match each destination independently and wait out ambiguous frames.
    check_rows = button is MAIN_GOTO_COMMON_ACTIVITY or button is MAIN_GOTO_SECRET_SHOP
    click = None
    for candidate in button.buttons:
        if not candidate.match_template_luma(image):
            continue
        if click is not None:
            return None
        # Do not click the shared wrapper: it may still select a different asset
        # from an earlier frame. Freeze the successful candidate's coordinates
        # now; later matching attempts can mutate Button offsets even on failure.
        area = area_offset(candidate.area, candidate._button_offset)
        bx1, by1, bx2, by2 = candidate.button
        if hasattr(image, "shape") and len(image.shape) >= 2:
            height, width = image.shape[:2]
            bx1 = max(0, min(int(bx1), width - 1))
            by1 = max(0, min(int(by1), height - 1))
            bx2 = max(bx1 + 1, min(int(bx2), width))
            by2 = max(by1 + 1, min(int(by2), height))
        click = ClickButton(area=area, button=(bx1, by1, bx2, by2), name=button.name)
        matched_file = candidate.file
        if not check_rows:
            break
    if click is not None:
        logger.info(f"UI route entry matched: {button.name}, asset={matched_file}, button={click.button}")
    return click
