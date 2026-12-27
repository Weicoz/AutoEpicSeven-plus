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
        click = ClickButton(area=area, button=candidate.button, name=button.name)
        matched_file = candidate.file
        if not check_rows:
            break
    if click is not None:
        logger.info(f"UI route entry matched: {button.name}, asset={matched_file}, button={click.button}")
    return click
