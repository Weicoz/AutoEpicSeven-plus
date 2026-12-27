"""International Chinese archive, tier 3 chapter 1. Pure, single RGB frame.

The caller verifies the account, region and matchup before combat. A battle
frame only identifies the two leads, not the chapter or the entire roster.
Coordinates in the output always refer to the 1280 x 720 content rectangle.
No tap, state, order, previous selection or successful execution is assumed.
"""

from copy import deepcopy
from functools import lru_cache

import cv2
import numpy as np

from tasks.dungeon.assets.assets_dungeon_action import AUTO_COMBAT_ENEMY_SELECT
from tasks.dungeon.assets.assets_dungeon_state import (
    AUTO_COMBAT_SKILL_CLOSED,
    AUTO_COMBAT_SKILL_OPENED,
)
from tasks.tactical_archive.assets import assets_tactical_archive_party as party
from tasks.tactical_archive.assets import assets_tactical_archive_vision as hud
from tasks.tactical_archive.engine import STAGE as _STAGE

_LINEUP = {
    "allies": ["eda", "tamarinne", "laia", "psyche"],
    "enemies": ["charlotte", "enemy_upper", "ras", "doris"],
}
# Body rectangles stay fixed. The badge follows the HP bar, including the
# upwards shift when Psyche transforms. Badge digits are never actor IDs.
_SLOTS = {
    "tamarinne": ((278, 431, 330, 506), ((241, 370),)),
    "psyche": ((107, 329, 165, 412), ((79, 244), (79, 179))),
    "laia": ((241, 254, 285, 320), ((208, 192),)),
    "eda": ((401, 357, 449, 428), ((370, 282),)),
    "charlotte": ((1120, 355, 1174, 435), ((1078, 283),)),
    "ras": ((975, 433, 1027, 513), ((948, 362),)),
    "doris": ((827, 371, 874, 442), ((786, 297),)),
    "enemy_upper": ((951, 259, 990, 315), ((916, 220),)),
}
# Calibrated on the original chapters, e.g. Psyche at 1/25 vs 1/36,
# checked separately on 2/27. The acting character's self-cast mark
# must not become another allowable position for an ally's selection.
_PARTY_MARKS = {
    "tamarinne": ((241, 367),),
    "psyche": ((79, 243), (79, 179)),
    "laia": ((209, 191),),
    "eda": ((371, 283),),
}
_ACTIVE_MARKS = {
    ("psyche", "base", 3): (79, 246),
    ("tamarinne", "base", 3): (241, 370),
    ("laia", "base", 2): (209, 195),
}
DEFAULT_PROFILE = {
    "stage": _STAGE,
    "lineup": deepcopy(_LINEUP),
    "areas": {key: list(value[0]) for key, value in _SLOTS.items()},
    "skills": [[1022, 662], [1121, 662], [1220, 662]],
    "burn": [689, 660],
}

_ACTORS = {
    "tamarinne": hud.ACTOR_TAMARINNE,
    "eda": hud.ACTOR_EDA,
    "psyche": hud.ACTOR_PSYCHE,
    "laia": hud.ACTOR_LAIA,
    "doris": hud.ACTOR_DORIS,
    "ras": hud.ACTOR_RAS,
}
# A disabled/passive slot must still match its icon. These are observations
# of specific bar states, not a cooldown simulation. Other states abstain.
_BARS = {
    "tamarinne": [
        ("base", hud.BAR_TAMARINNE, [True, True, True]),
        ("idol", hud.BAR_IDOL, [True, True]),
    ],
    "eda": [("base", hud.BAR_EDA, [True, False, True])],
    "psyche": [
        ("base", hud.BAR_PSYCHE, [True, False, True]),
        ("transcendent", hud.BAR_TRANSCENDENT, [True, True]),
    ],
    "laia": [("base", hud.BAR_LAIA, [True, True, False])],
}
_CAPTIONS = {
    hud.CAST_STAR: ("tamarinne", "base", 3),
    hud.CAST_CLIMAX: ("tamarinne", "idol", 2),
    hud.CAST_TRY: ("eda", "base", 3),
    hud.CAST_END: ("psyche", "base", 3),
    hud.CAST_SUPPORT: ("laia", "base", 2),
    hud.CAST_TORRENT: ("psyche", "transcendent", 2),
    hud.CAST_LIGHT: ("psyche", "transcendent", 1),
}
_TURNS = (
    hud.TURN_1,
    hud.TURN_2,
    hud.TURN_3,
    hud.TURN_4,
    hud.TURN_5,
    hud.TURN_6,
    hud.TURN_7,
    hud.TURN_8,
    hud.TURN_9,
)
_BADGES = (hud.BADGE_1, hud.BADGE_2, hud.BADGE_3, hud.BADGE_4)


def _button(asset):
    # Explicit locale also permits standalone video decoding without changing
    # the process-wide server. Matching never mutates shared button offsets.
    return asset.data_buttons.get("share") or asset.data_buttons["global_cn"]


def _match(region, template):
    _, score, _, point = cv2.minMaxLoc(
        cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED)
    )
    return round(score, 3), point


def _score(image, asset, pad=3):
    button = _button(asset)
    x, y, u, v = button.area
    region = image[max(0, y - pad) : v + pad, max(0, x - pad) : u + pad]
    score = _match(region, button.image)[0]
    if score < 0.94 and asset in (hud.TURN_LABEL, hud.ARCHIVE_RETURN, party.ARCHIVE_PARTY_TITLE, party.TRIAL_EDA_NAME):
        return max(score, _match(region, asset.data_buttons["cn"].image)[0])
    return score


def _field(image, asset, count):
    button = _button(asset)
    x, y, u, v = button.area
    w = (u - x) // count
    return [
        _match(
            image[y - 3 : v + 3, x + w * i - 3 : x + w * (i + 1) + 3],
            button.image[:, w * i : w * (i + 1)],
        )[0]
        for i in range(count)
    ]


def _normalize(image):
    if (
        not isinstance(image, np.ndarray)
        or image.dtype != np.uint8
        or image.ndim != 3
        or image.shape[2] != 3
    ):
        return None
    h, w = image.shape[:2]
    if h < 360 or abs(9 * w - 16 * h) > 9:
        return None
    if (h, w) == (720, 1280):
        return image
    return cv2.resize(
        image,
        (1280, 720),
        interpolation=cv2.INTER_AREA if h > 720 else cv2.INTER_LINEAR,
    )


def _chapter_digit(image, button):
    # Do not let the shared prefix or final glyph outvote a different
    # chapter number. The leading rank also has to match independently.
    # The blue ribbon sweeps across the title. Test the three distinct
    # horizontal white strokes in the red channel, where the ribbon is dark.
    ink = image[90:121, 545:572, 0] > 164
    rows = np.count_nonzero(ink, axis=1) >= 10
    if not all(rows[start:end].any() for start, end in ((3, 9), (12, 18), (21, 28))):
        return 0.0
    rank = _match(_detail(image[87:124, 542:575]), _detail(button.image[:, :27]))[0]
    strokes = (button.image[:, :27, 0] > 164).astype(np.uint8)
    rank = max(rank, _match(ink.astype(np.uint8), strokes)[0])
    number = _match(image[87:124, 686:707], button.image[:, 144:159])[0]
    return min(rank, number)


def _matchup(image):
    button = _button(hud.ARCHIVE_TITLE)
    title = _score(image, hud.ARCHIVE_TITLE)
    if title < 0.73:
        button = hud.ARCHIVE_TITLE.data_buttons["cn"]
        x, y, u, v = button.area
        title = _match(image[y - 3:v + 3, x - 3:u + 3], button.image)[0]
    # Require the full title, the rank and chapter digits, and all eight
    # portraits independently despite the animated glow.
    if title < 0.73 or _chapter_digit(image, button) < 0.66:
        return {"title": title}
    return {
        "title": title,
        "allies": _field(image, hud.ARCHIVE_ALLIES, 4),
        "enemies": _field(image, hud.ARCHIVE_ENEMIES, 4),
    }


def verify_lineup(image):
    """Validate the chapter title and all eight portraits on the versus page."""
    image = _normalize(image)
    if image is None:
        return False
    scores = _matchup(image)
    return "allies" in scores and min(scores["allies"] + scores["enemies"]) >= 0.82


def _digit(region, templates):
    results = sorted(
        [(*_match(region, _button(t).image), d) for d, t in enumerate(templates, 1)],
        reverse=True,
    )
    score, delta, digit = results[0]
    return (
        (digit if score >= 0.79 and score - results[1][0] >= 0.05 else None),
        score,
        delta,
    )


def _badges(image, *, reject_multiple=False):
    badges = {}
    for name, (_, positions) in _SLOTS.items():
        for x, y in positions:
            digit, score, (dx, dy) = _digit(
                image[y - 19 : y + 18, x - 20 : x + 20], _BADGES
            )
            if digit is not None:
                if reject_multiple and name in badges:
                    return {}
                badges[name] = {
                    "digit": digit,
                    "center": [x + dx - 7, y + dy - 7],
                    "score": score,
                }
                if not reject_multiple:
                    break
    return badges


class SceneHistory:
    """Track titles separately from battlefield motion. Never renew on eviction."""

    def __init__(self):
        self.views = {}
        self.count = 0
        self._seen_zero = set()
        self._fields = {}
        self._last_reading = None

    def mark(self, image, obs):
        evidence = obs["evidence"]
        previous, self._last_reading = self._last_reading, None
        # The scene thumbnail can miss a small gauge change. Track the
        # first actual zero independently of the title and thumbnail, so a
        # previously readable zero cannot later masquerade as new evidence.
        mana = obs.get("resource", {}).get("mana")
        if type(mana) is int and mana == 0 and type(obs.get("turn")) is int:
            owner = obs["turn"], evidence.get("current")
            if owner not in self._seen_zero:
                self._seen_zero.add(owner)
                obs = dict(obs, first_zero=True)
        if not evidence.get("caption") and obs["phase"] != "transition":
            return obs
        key = (obs["turn"], evidence.get("current"), evidence.get("caption"))
        scene = cv2.resize(image, (32, 18), interpolation=cv2.INTER_AREA)
        if not self._remember(self.views, key, scene):
            obs = dict(obs, repeated_scene=True)
        if obs["phase"] == "transition":
            # Compare the same 40px cells across titles. Exclude the top
            # banner/turn strip and bottom gauges, without rescaling the
            # remaining field or changing the required number of cells.
            if not self._remember(self._fields, key[:2], scene[3:15]):
                obs = dict(obs, repeated_field=True)
            if key[2] is None and type(mana) is int and mana == 0:
                reading = (key, obs["resource"].get("souls"))
                self._last_reading = reading, scene
                if previous and previous[0] == reading and self._similar(previous[1], scene):
                    obs = dict(obs, same_reading=True)
        return obs

    def distinct(self, key, image):
        """Keep the same near-duplicate rule across the entire observation."""
        scene = cv2.resize(image, (32, 18), interpolation=cv2.INTER_AREA)
        return self._remember(self.views, key, scene)

    @staticmethod
    def _similar(old, scene):
        return np.count_nonzero(cv2.absdiff(old, scene).max(axis=2) > 15) < 32

    def _remember(self, store, key, scene):
        history = store.setdefault(key, [])
        if self.count >= 18_000 or any(self._similar(old, scene) for old in history):
            return False
        history.append(scene)
        if store is self.views:
            self.count += 1
        return True

    def new_matchup_view(self, image):
        """Only after lineup verification. Ignore everything outside the eight portraits."""
        panels = []
        for asset in (hud.ARCHIVE_ALLIES, hud.ARCHIVE_ENEMIES):
            x, y, u, v = _button(asset).area
            panels.append(image[y:v, x:u])
        return self.distinct("matchup", np.hstack(panels))


def _charlotte_face(image):
    # Check for another spatially separate peak, not just the global maximum.
    template = _button(hud.CHARLOTTE_FACE).image
    scores = cv2.matchTemplate(image[302:397, 1060:1230], template, cv2.TM_CCOEFF_NORMED)
    _, peak, _, (dx, dy) = cv2.minMaxLoc(scores)
    score = round(peak, 3)
    ys, xs = np.where(scores >= 0.7995)
    unique = not np.any((abs(xs - dx) >= template.shape[1] // 2)
                        | (abs(ys - dy) >= template.shape[0] // 2))
    return [1060 + dx, 302 + dy], score, unique


def _verified_charlotte(face, score, unique):
    return unique and score >= 0.8 and 1121 <= face[0] <= 1122 and 319 <= face[1] <= 322


def _sole_charlotte(image, obs):
    """Check the final selection independently of earlier turns and missing badges."""
    e = obs["evidence"]
    marks = e["badges"]
    if (obs["actor"] != "psyche" or obs["form"] != "transcendent"
            or obs["skill"] != 2 or obs["event"] != "selected"
            or not matches_full_bar(obs) or set(marks) != {"charlotte"}
            or marks["charlotte"]["digit"] != 1
            or not (obs["soulburn"] or obs["soulburn_available"])
            or any(_enemy_present(image, k) for k in ("ras", "doris", "enemy_upper"))):
        return False

    # Match visible scenery across each other level block and its surround.
    for asset in (hud.VACANT_FRONT, hud.VACANT_UPPER, hud.VACANT_MIDDLE):
        button = _button(asset)
        x, y, r, b = button.area
        patch = image[y:b, x:r]
        if (_match(patch, button.image)[0] < 0.88
                or cv2.absdiff(patch, button.image).mean() > 24):
            return False

    # The one-enemy pose is sampled independently from the four-enemy face.
    # Both the head and the lower costume must align at one translation.
    portrait = _button(hud.CHARLOTTE_DUEL).image
    head = portrait[:53, 9:59]
    score, (dx, dy) = _match(image[302:397, 1060:1230], head)
    x, y = 1060 + dx, 302 + dy
    if score < 0.88 or not (1121 <= x <= 1122 and 319 <= y <= 322):
        return False
    patch = image[y:y + 117, x - 9:x + 64]
    if (_match(patch[53:], portrait[53:])[0] < 0.85
            or any(_match(a, b)[0] < 0.8 for a, b in zip(
                np.array_split(patch[:53, 9:59], 2), np.array_split(head, 2)))):
        return False
    # A low-scoring first template has no useful uniqueness result. Search
    # both poses across the opposing formation, including between the slots.
    for template in (head, _button(hud.CHARLOTTE_FACE).image):
        scores = cv2.matchTemplate(image[160:560, 700:1270], template, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(scores >= 0.7995)
        if np.any((abs(xs + 700 - x) >= 25) | (abs(ys + 160 - y) >= 26)):
            return False
    return True


def _badge_outline(region, *, solid_rim=False, trio_front=False):
    """Locate a single full red surround. No glyph, expected point or actor input."""
    r, g, b = cv2.split(region.astype(np.int16))
    red = ((r > 130) & (r - g > 50) & (r - b > 50)).astype(np.uint8)
    contours, _ = cv2.findContours(red, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    matches = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        # The compressed front rim in the three-opponent scene can lose
        # its top row. Never change the centre tolerance or infer a rim.
        size_ok = 32 <= w <= 35 and 29 <= h <= 32
        if (not (size_ok or (trio_front and (w, h) == (33, 28)))
                or x == 0 or y == 0 or x + w == region.shape[1] or y + h == region.shape[0]):
            continue
        area = cv2.contourArea(contour)
        if solid_rim:
            # JPEG edges of the small self marker are jagged. Require a
            # solid silhouette before measuring the outer envelope.
            hull = cv2.contourArea(cv2.convexHull(contour))
            # Fill isolated compression gaps only inside the measured
            # silhouette. The original bounding box remains authoritative.
            if hull and area < 0.90 * hull:
                mask = np.zeros_like(red)
                cv2.drawContours(mask, [contour], 0, 1, -1)
                closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
                filled, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                if len(filled) == 1 and cv2.boundingRect(filled[0]) == (x, y, w, h):
                    area = cv2.contourArea(filled[0])
            if not hull or area < 0.90 * hull:
                continue
            area = hull
        fill = area / (w * h)
        if 0.74 <= fill <= 0.85:
            matches.append(((x + w // 2, y + h // 2), (w, h), round(fill, 4)))
    return matches[0] if len(matches) == 1 else None


def _enemy_outlines(image, *, trio=False):
    # Search windows only. Measure the unclipped contour before checking residuals.
    result = {}
    for name in _LINEUP["enemies"]:
        x, y = _SLOTS[name][1][0]
        sample = _badge_outline(image[y - 22:y + 22, x - 23:x + 23],
                                trio_front=trio and name == "ras")
        if sample is None:
            continue
        (u, v), size, fill = sample
        result[name] = {"center": [x - 23 + u, y - 22 + v], "size": size, "fill": fill}
    return result


_TRIO = {"charlotte", "doris", "ras"}


def _aligned_costume(image, ref, dx, dy):
    """Refine a valid integer head match within the same one-pixel cell.

    Use one translation for the full sprite. Every pixel is included, and
    neither half of the costume can be carried by the other half's score.
    """
    x, y, r, b = ref.area
    template = ref.image
    for sx in (dx - 0.5, dx, dx + 0.5):
        for sy in (dy - 0.5, dy, dy + 0.5):
            if abs(sx) > 1 or abs(sy) > 3 or (sx, sy) == (dx, dy):
                continue
            center = ((x + r - 1) / 2 + sx, (y + b - 1) / 2 + sy)
            patch = cv2.getRectSubPix(image, (r - x, b - y), center)
            upper = _match(patch[:53], template[:53])[0]
            lower = _match(patch[53:], template[53:])[0]
            if min(upper, lower) < 0.8:
                continue
            halves = [_match(a, b)[0] for a, b in zip(
                np.array_split(patch[53:], 2, axis=1), np.array_split(template[53:], 2, axis=1))]
            whole = _match(patch, template)[0]
            if min(whole, *halves) >= 0.8:
                return {"offset": [sx, sy], "upper": upper, "lower": lower, "halves": halves, "whole": whole}
    return None


def _trio_pose(image, assets, *, boss=False, checks=None, refine=False):
    # Keep the same pose. Idle movement can shift the costume by one pixel.
    for asset in assets:
        ref = _button(asset)
        x, y, r, b = ref.area
        template = ref.image
        upper = template[:53, 9:59] if boss else template[:53]
        left = x + 9 if boss else x
        score, (dx, dy) = _match(image[y - 6:y + 59, left - 6:left + upper.shape[1] + 6], upper)
        dx, dy = dx - 6, dy - 6
        measure = {"upper": score, "offset": [dx, dy]}
        if checks is not None:
            checks.append(measure)
        if score < 0.8 or abs(dx) > 1 or abs(dy) > 3:
            continue
        if boss and not (1121 <= left + dx <= 1122 and 319 <= y + dy <= 322):
            continue
        region = image[y + dy + 52:b + dy + 1, x + dx - 1:r + dx + 1]
        lower, (u, w) = _match(region, template[53:])
        measure.update(lower=lower, lower_offset=[dx + u - 1, dy + w - 1])
        if lower >= 0.8 and abs(dx + u - 1) <= 1 and abs(dy + w - 1) <= 3:
            return True
        # Never rescue a displaced peak, a different actor, or a missing
        # upper match. Keep the original integer proof before committing
        # to soulburn. Refine only the post-burn check of the same lineup.
        if (refine and (asset is hud.TRIO_DORIS or asset is hud.TRIO_DORIS_IDLE)
                and lower < 0.8 and (u, w) == (1, 1)):
            aligned = _aligned_costume(image, ref, dx, dy)
            if aligned:
                measure["aligned"] = aligned
                return True
    return False


def _reviewed_trio(image, obs, job, step_index):
    from tasks.tactical_archive.engine import validate_job

    # Output only. A previous diagnosis never participates in a new check.
    check = {"gate": "review"}
    obs["evidence"]["trio_check"] = check

    try:
        steps = validate_job(job)
    except ValueError:
        return False
    if (type(step_index) is not int or step_index != 6 or len(steps) != 7
            or [(s["actor"], s["skill"]) for s in steps] != [
                ("eda", 3), ("psyche", 3), ("tamarinne", 3), ("tamarinne", 2),
                ("laia", 2), ("tamarinne", 2), ("psyche", 2)]
            or any(s["soulburn"] for s in steps[:-1]) or not steps[-1]["soulburn"]
            or steps[-1]["target"] != "charlotte" or steps[-1].get("turn", 8) != 8):
        return False
    # A recording of this frame has three candidates and no known tap.
    current = observe(image, profile=DEFAULT_PROFILE, t_ms=0)
    check.update(gate="control", bar=matches_full_bar(current), burn=current["soulburn"],
                 prompt=current.get("soulburn_available"))
    if (current["phase"] != "manual" or current["event"] != "selected"
            or current["actor"] != "psyche" or current["form"] != "transcendent"
            or current["turn"] != 8 or current["skill"] != 2
            or set(current["targets"]) != _TRIO or current["target"] is not None
            or not matches_full_bar(current) or not current["available"].get(2)
            or not (current["soulburn"] or current["soulburn_available"])
            or any(current[k] != obs.get(k) for k in (
                "actor", "turn", "form", "skill", "soulburn", "soulburn_available",
                "targets", "target", "available"))):
        return False
    souls = current["resource"].get("souls")
    if not current["soulburn"] and (type(souls) is not int or souls < 10):
        check["gate"] = "souls"
        return False
    return _trio_visible(image, current["soulburn"], check)


def _trio_visible(image, burning, check):
    vacant = _button(hud.VACANT_UPPER)
    x, y, r, b = vacant.area
    present = {k: _enemy_present(image, k) for k in _LINEUP["enemies"]}
    similarity = _score(image, hud.VACANT_UPPER, 0)
    error = float(cv2.absdiff(image[y:b, x:r], vacant.image).mean())
    check.update(gate="occupancy", present=present, vacant=similarity, error=round(error, 4))
    if (present["enemy_upper"] or not all(present[k] for k in _TRIO)
            or similarity < 0.90 or error > 24):
        return False
    bosses = (hud.TRIO_CHARLOTTE, hud.TRIO_CHARLOTTE_ALT, hud.TRIO_CHARLOTTE_IDLE)
    check["poses"] = {}
    for name, assets in (("charlotte", bosses),
                         ("ras", (hud.TRIO_RAS, hud.TRIO_RAS_ALT, hud.TRIO_RAS_IDLE)),
                         ("doris", (hud.TRIO_DORIS, hud.TRIO_DORIS_IDLE))):
        check["gate"] = name
        if not _trio_pose(image, assets, boss=name == "charlotte", checks=check["poses"].setdefault(name, []),
                          refine=burning is True and name == "doris"):
            return False
    check["gate"] = "duplicate"
    for asset in (*bosses, hud.CHARLOTTE_DUEL, hud.CHARLOTTE_FACE):
        ref = _button(asset).image
        head = ref if asset is hud.CHARLOTTE_FACE else ref[:53, 9:59]
        scores = cv2.matchTemplate(image[160:560, 700:1270], head, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(scores >= 0.7995)
        if np.any((abs(xs + 700 - 1121) >= 25) | (abs(ys + 160 - 320) >= 26)):
            return False
    check["gate"] = "verified"
    return True


def _boss_visible(image, face, score, unique):
    poses = (hud.TRIO_CHARLOTTE, hud.TRIO_CHARLOTTE_ALT, hud.TRIO_CHARLOTTE_IDLE, hud.CHARLOTTE_DUEL)
    return unique and (_verified_charlotte(face, score, unique) or _trio_pose(image, poses, boss=True))


def late_basic(image, obs, cooling_skill):
    """Extra turn before the finisher: planned skill cooling down, S1 already selected."""
    e = obs["evidence"]
    icons = e.get("icons", ())
    # The plan decides when an extra attack is useful. Vision only knows
    # these two calibrated cooldown overlays, never a generic dark icon.
    if (e.get("current"), cooling_skill) not in (("eda", 3), ("laia", 2)):
        return None
    cooling = cooling_skill - 1
    if (obs["phase"] != "transition" or obs["event"] != "unknown" or not obs["turn"]
            or e["actor_score"] < .85 or abs(e["actor_offset"]) > 3
            or min(e["leads"]) < .8 or e.get("bar_rejected") != "icons"
            or len(icons) != 3 or icons[0] < .85 or icons[3 - cooling] < .8 or icons[cooling] >= .7
            or _score(image, hud.MANUAL_TOGGLE) < .85
            or _glow(image, 1022) < 211 or max(_glow(image, 1121), _glow(image, 1220)) >= 196):
        return None
    marks = _badges(image, reject_multiple=True)
    if ("charlotte" not in marks or not marks.keys() <= set(_LINEUP["enemies"])
            or len({mark["digit"] for mark in marks.values()}) != len(marks)
            or (len(marks) == 3 and (marks.keys() != _TRIO or not _trio_visible(image, False, {})))
            or not _boss_visible(image, *_charlotte_face(image))):
        return None
    (x, y, right, bottom), ((cx, cy),) = _SLOTS["charlotte"]
    a, b = marks["charlotte"]["center"]
    if abs(cx - a) <= 3 and abs(cy - b) <= 3:
        return (x + right) // 2, (y + bottom) // 2


def live_position(image, obs, target):
    """Resolve the intended recipient on a fresh, already bound manual control.

    Unlike video analysis we know who requested the skill. Other characters'
    moving outlines do not decide whether the requested recipient is visible.
    """
    if (obs["phase"] != "manual" or obs["event"] != "selected" or not matches_full_bar(obs)
            or obs["stage"] != _STAGE or obs["lineup"] != _LINEUP
            or obs["target"] not in (None, target) or target not in obs["targets"]):
        return None
    marks = _badges(image, reject_multiple=True)
    if (marks != obs["evidence"]["badges"] or marks.keys() != obs["targets"].keys()
            or len({mark["digit"] for mark in marks.values()}) != len(marks)):
        return None
    (x, y, right, bottom), anchors = _SLOTS[target]
    a, b = marks[target]["center"]
    if not any(abs(a - i) <= 3 and abs(b - j) <= 3 for i, j in anchors):
        return None
    if target == "charlotte":
        e = obs["evidence"]
        if (not marks.keys() <= set(_LINEUP["enemies"])
                or (len(marks) == 3 and (marks.keys() != _TRIO or not _trio_visible(image, obs["soulburn"], {})))
                or not _boss_visible(image, e["charlotte_face"], e["charlotte_score"], e["charlotte_unique"])):
            return None
    elif target == obs["actor"]:
        if len(marks) != 1 or obs["target"] != target:
            return None
    elif target != "psyche" or marks.keys() != _PARTY_MARKS.keys():
        return None
    return (x + right) // 2, (y + bottom) // 2


def approved_position(image, obs, target, *, reasons=None, job=None, step_index=None):
    """Resolve a reviewed position, never infer which target a player chose."""
    evidence = obs.get("evidence")
    if isinstance(evidence, dict):
        evidence.pop("trio_check", None)
        evidence.pop("position_check", None)

    def reject(reason):
        if isinstance(evidence, dict):
            evidence["position_check"] = reason
        if reasons is not None:
            reasons.append(reason)

    if (obs.get("event") != "selected" or obs.get("target") not in (None, target)
            or obs.get("stage") != _STAGE or obs.get("lineup") != _LINEUP
            or not matches_full_bar(obs)):
        return reject("selection_or_bar")
    badges = _badges(image, reject_multiple=True)
    options = obs.get("targets", {})
    if (target not in badges or badges != obs["evidence"].get("badges")
            or badges.keys() != options.keys()
            or len({b["digit"] for b in badges.values()}) != len(badges)):
        return reject("badges")
    actor = obs["actor"]
    trio = badges.keys() == _TRIO
    if actor in ("laia", "tamarinne") and obs["skill"] == 2:
        if set(badges) != set(_LINEUP["allies"]):
            return reject("ally_group")
    elif actor == "eda" or len(badges) > 1:
        if target != "charlotte" or not (trio or set(badges) == set(_LINEUP["enemies"])):
            return reject("enemy_group")
    elif obs.get("target") != target:
        return reject("single")
    unresolved_face = False
    if target == "charlotte":
        face, score, unique = _charlotte_face(image)
        if (face != obs["evidence"].get("charlotte_face")
                or score != obs["evidence"].get("charlotte_score")
                or unique != obs["evidence"].get("charlotte_unique")):
            return reject("face_changed")
        if unique is not True:
            return reject("face_ambiguous")
        if trio:
            if not _reviewed_trio(image, obs, job, step_index):
                return reject("unverified_trio")
        elif len(badges) == 1:
            current = observe(image, profile=DEFAULT_PROFILE, t_ms=0)
            if current["target"] != target or any(
                    current[k] != obs[k] for k in (
                        "actor", "form", "skill", "turn", "soulburn", "soulburn_available")):
                return reject("single")
        elif not _verified_charlotte(face, score, unique):
            if not (1121 <= face[0] <= 1122 and 319 <= face[1] <= 322):
                return reject("face_location")
            # A low peak never establishes identity. Check every marker and
            # body position before calling this the only unresolved evidence.
            unresolved_face = True
    anchors_by_name = {}
    if badges.keys() <= _PARTY_MARKS.keys():
        if obs.get("soulburn") is not False:
            return reject("selection_or_bar")
        anchors_by_name = _PARTY_MARKS.copy()
        active = _ACTIVE_MARKS.get((actor, obs.get("form"), obs["skill"]))
        if active is not None:
            anchors_by_name[actor] = (active,)
        positions = {}
        for name in badges:
            for x, y in anchors_by_name[name]:
                outline = _badge_outline(image[y - 22:y + 22, x - 23:x + 23], solid_rim=True)
                if outline is None:
                    continue
                if name in positions:
                    return reject("badge_outline")
                (u, v), _, _ = outline
                positions[name] = {"center": (x - 23 + u, y - 22 + v)}
            if name not in positions:
                return reject("badge_outline")
    elif trio or badges.keys() == set(_LINEUP["enemies"]):
        positions = _enemy_outlines(image, trio=trio)
        if positions.keys() != badges.keys():
            return reject("badge_outline")
    else:
        positions = badges
    for name, mark in positions.items():
        (x, y, u, v), anchors = _SLOTS[name]
        anchors = anchors_by_name.get(name, anchors)
        a, b = mark["center"]
        if not any(abs(a - i) <= 1 and abs(b - j) <= 1 for i, j in anchors):
            return reject("badge_position")
        if options[name] != [(x + u) // 2, (y + v) // 2]:
            return reject("body_position")
    if unresolved_face:
        return reject("face_score")
    evidence["position_check"] = "verified"
    return tuple(options[target])


# Two full-portrait gradient signatures from an independent Doris turn.
# These identify the alternate lead rendering, never the acting character.
_LEAD_VARIANTS = (
    (0x8E301638267892F8AECEA98EB39CFF90FFB2DFF23FF23FED7FCEAF9EF79C,
     0xC1FE9C190B1872E62F07804C701E2008304007E001CC00A4002400800000, (165, 146, 136)),
    (0x8E301638267892F8AECEA98EB39CFF90FFB2DFF2BFF2BFEDFFCEEF9EF79C,
     0xC1FE9C190B1872E62F07804C701E20083040078001CC00A4002000800000, (163, 145, 136)),
)


def _turn_leads(image, evidence):
    ally, enemy = evidence["leads"]
    if enemy < 0.8:
        return False
    if ally >= 0.8:
        return True
    if evidence.get("current") != "doris":
        return False
    portrait = _button(hud.LEAD_PSYCHE)
    x, y, u, b = portrait.area
    patch = image[y:b, x:u]
    # Require the original top detail as well as the whole alternate rendering.
    if _match(patch[:18], portrait.image[:18])[0] < 0.95:
        return False
    gray = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)
    cells = cv2.resize(gray, (17, 15), interpolation=cv2.INTER_AREA)
    dx = int.from_bytes(np.packbits(cells[:, 1:] > cells[:, :-1]), "big")
    dy = int.from_bytes(np.packbits(cells[1:, :] > cells[:-1, :]), "big")
    rgb = cv2.mean(patch)[:3]
    return any((dx ^ a).bit_count() + (dy ^ b).bit_count() <= 8
               and max(abs(p - q) for p, q in zip(rgb, color)) <= 3
               for a, b, color in _LEAD_VARIANTS)


def turn_transition(image, obs):
    """A control-free transition may wait briefly, but cannot prove a turn."""
    e = obs["evidence"]
    return (obs.get("phase") == "transition" and obs.get("event") in ("unknown", "counter")
            and obs.get("stage") == _STAGE and obs.get("lineup") == _LINEUP
            and e["versus"] >= 0.78 and _turn_leads(image, e)
            and not _badges(image) and _score(image, hud.BURN_CANCEL) < 0.8
            and _score(image, hud.BAR_BURNING) < 0.70
            and _score(image, hud.BURN_PROMPT) < 0.84
            and not any(_score(image, asset) >= 0.70
                        for bars in _BARS.values() for _, asset, _ in bars))


def enemy_turn_visible(image, obs):
    """Only the current red-side actor can attest a turn, not the counter title."""
    return turn_transition(image, obs) and enemy_name_visible(obs)


def enemy_name_visible(obs):
    e = obs["evidence"]
    return (e.get("current") in ("doris", "ras") and e.get("actor_score", 0) >= 0.78
            and abs(e["actor_offset"]) <= 3)


def _actor(image):
    scores = []
    for name, asset in _ACTORS.items():
        button = _button(asset)
        x, y, u, v = button.area
        region = image[y - 4 : v + 4, x - 64 : u + 25]
        score, (dx, _) = _match(region, button.image)
        scores.append((score, name, dx - 64))
        cn = asset.data_buttons.get("cn")
        if cn is not None:
            score, (dx, _) = _match(region, cn.image)
            scores.append((score, name, dx - 64))
    stable = _score(image, hud.DORIS_NAME, 5)
    scores.append((stable, "doris", 0))
    return max(scores)


def _detail(image):
    # The cast title slides over a portrait. Use the lower strokes, below
    # the portrait rim. Remove broad gradients so faded titles still match.
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY).astype(np.float32)
    return gray - cv2.GaussianBlur(gray, (7, 7), 1.5)


@lru_cache(None)
def _strokes(asset):
    return _detail(_button(asset).image)[8:-1]


def _caption(image, actor, evidence):
    strip = _detail(image[74:102, 83:300])
    options = []
    for asset, (caster, form, skill) in _CAPTIONS.items():
        if asset is hud.CAST_LIGHT and actor not in ("ras", "doris"):
            continue
        if actor != caster and asset is not hud.CAST_LIGHT:
            continue
        score, (x, _) = _match(strip, _strokes(asset))
        options.append((score, x + 83, asset.name, caster, form, skill))
    if not options:
        return None
    score, x, name, caster, form, skill = max(options)
    evidence.update(caption_score=score, caption_x=x)
    # During slide-in the last title can be translucent. Only accept
    # its strokes at the leading edge with a full actor match and zero mana.
    faint = (
        name == "CAST_TORRENT"
        and score >= 0.55
        and x >= 190
        and evidence["actor_score"] >= 0.85
        and _mana(image) == 0
    )
    if score >= 0.62 or faint:
        evidence.update(caption=name)
        return caster, form, skill


def _obscured_cast_turn(image, evidence):
    """Read the exposed label and digit together, never infer a turn from a request."""
    # A bright strip can cover the upper strokes for the entire cast.
    # Do not search for a convenient offset or reuse these partial readings
    # for a controllable frame, an enemy action, a counter or a result.
    if (not evidence.get("bar_absent") or evidence["actor_score"] < 0.78
            or abs(evidence["actor_offset"]) > 3 or evidence["caption_score"] < 0.8
            or np.min(image[80:88, 1116:1216]) < 230):
        return None

    def lower_score(asset):
        button = _button(asset)
        x, y, right, bottom = button.area
        return _match(image[88:bottom, x:right], button.image[88 - y:])[0]

    label = lower_score(hud.TURN_LABEL)
    if label < 0.94:
        return None
    scores = sorted((lower_score(asset), n) for n, asset in enumerate(_TURNS, 1))
    score, digit = scores[-1]
    if score < 0.95 or score - scores[-2][0] < 0.10:
        return None
    evidence.update(turn_source="cast_lower_strokes", turn_score=score, lower_label=label,
                    turn_runner_up=scores[-2][0])
    return digit


def _boss_counter(image, evidence):
    # A red-side action banner during an allied turn. Match the boss
    # name from the versus HUD, without deriving a skill from a turn number.
    title = _button(hud.CHARLOTTE_NAME).image
    score = max(
        _match(image[48:79, 83:226], template)[0]
        for template in (title, cv2.resize(title, None, fx=1.03, fy=1.03))
    )
    evidence["counter_name_score"] = score
    return score >= 0.74


def _enemy_present(image, name):
    x, y = _SLOTS[name][1][0]
    # The level block sits immediately to the right of the badge.
    block = image[y - 14 : y + 10, x + 19 : x + 46]
    return bool(np.count_nonzero(np.min(block, axis=2) > 176) > 20)


def _mana(image):
    # The 0/60 suffix occurs in both readings. Check the blue gauge as well.
    gauge = image[695:700, 408:468].mean(axis=(0, 1))
    if _score(image, hud.FULL_MAGIC) > 0.78 and gauge[2] - gauge[0] > 80:
        return 60
    if _score(image, hud.EMPTY_MAGIC) > 0.78 and gauge.max() < 95:
        return 0


def _glow(image, x):
    top = image[607:614, x - 30 : x + 30].mean(axis=(0, 1))
    bottom = image[711:718, x - 30 : x + 30].mean(axis=(0, 1))
    return (
        round(float(min(top[0], top[1])))
        if bottom[0] > 135 and bottom[0] - bottom[2] > 12
        else 0
    )


def _souls(image):
    """Chapter 1 HUD, zero or one full orb and ten fractional cells."""
    if not (30 <= image[693:695, 864:870].mean() <= 46
            and 74 <= image[701:704, 864:870].mean() <= 116):
        return None

    def blue(area):
        red, _, b = cv2.split(area.astype(np.int16))
        return ((b - red > 65) & (b > 145)).mean()

    def empty_orb(area):
        contrast = area[16:23, :, 1].mean() - area[33:40, :, 1].mean()
        return blue(area) < 0.03 and 30 < contrast < 145

    # A second lit orb, a washed out icon or a partially filled cell
    # is outside the calibrated range. Never round it down to zero.
    if not empty_orb(image[636:680, 549:569]):
        return None
    first = image[636:680, 517:537]
    if blue(first) >= 0.9:
        whole = 10
    elif empty_orb(first):
        whole = 0
    else:
        return None
    points = 0
    for i in range(10):
        x = 521 + round(36.35 * i)
        cell = image[696:700, x:x + 16]
        ratio = blue(cell)
        if ratio > 0.85 and i == points:
            points += 1
        elif ratio > 0.03 or not 20 <= cell.mean() <= 65:
            return None
    return whole + points if points < 10 else None


# Coarse whole-frame gradient signs and mean RGB from prior, independent
# post-banner samples. The signatures identify artwork, never a battle, a
# turn, an input or a cast. Only ordered, distinct landmarks can add evidence.
_CINEMATICS = (
    ("CAST_END", 1, 0x6B6B696B89579EF49E7498F89D785FF3DFF39FE31BF39B778F27CB879987,
     0x669FA034D2DFD183E367C19FE20FE09DF047F8763C056E02780B4E024040, (96, 86, 110)),
    ("CAST_END", 2, 0xFBFADFBBDFAEDF9C7A38783969FB66CA0DC61B4419EC4CCCF988FD8CF584,
     0xFFE4FBF1FDF3FBA39FC04FC7FF8FCD8FA48FC2672A3EC80F98873808C004, (195, 184, 189)),
    ("CAST_END", 3, 0x79AD691978B76CE44CD66F9DC78DE31EFF3875697D6D7DEC39B41DB61AFB,
     0x17EC078DC5FC14140D1E2B40007FBE06BC88008311001FE0892A081FC82C, (166, 149, 156)),
    ("CAST_STAR", 1, 0x1DC41F081F001D1038027900FA81FC02BC62BC88AC80E760641173233363,
     0x1FFC07CCC783C3802304020806004E9022506E8C3D462E33C19CC10601CC, (175, 203, 210)),
    # Alternate samples of the same bright cutaway, independently bracketed
    # by the base cast and the idol return. At most one time credit in total.
    ("CAST_STAR", 1, 0xFC8C3CA4B8A4F904F804F804E0049C45F640EEA0DF41BB415B22E314F318,
     0xD77A3A40C2606AA19FA02FC1FF00863020145CB0517120F6002180207030, (202, 216, 233)),
    ("CAST_STAR", 1, 0xFB00FB04EC06FC0648061806186208661864B804B000B008F810E800E900,
     0xFBF37990FF037F83F0A27845E0022810A418422C222C0306010B03050020, (189, 206, 223)),
)


def _cinematic(image):
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    cells = cv2.resize(gray, (17, 15), interpolation=cv2.INTER_AREA)
    x = int.from_bytes(np.packbits(cells[:, 1:] > cells[:, :-1]), "big")
    y = int.from_bytes(np.packbits(cells[1:, :] > cells[:-1, :]), "big")
    for caption, landmark, dx, dy, rgb in _CINEMATICS:
        distance = (x ^ dx).bit_count() + (y ^ dy).bit_count()
        if distance > 24:
            continue
        mean = cv2.mean(image)[:3]
        if (max(abs(a - b) for a, b in zip(mean, rgb)) > 8
                or (mean[0] - mean[2]) * (rgb[0] - rgb[2]) <= 0):
            continue
        # Never let a recognizable control overlaid on a similar scene count
        # as a continuation of the animation.
        if (_score(image, hud.MANUAL_TOGGLE) >= 0.80 or _badges(image)
                or _score(image, hud.BURN_CANCEL) >= 0.80
                or _score(image, hud.BURN_PROMPT) >= 0.84
                or _score(image, hud.TURN_LABEL) >= 0.78
                or _actor(image)[0] >= 0.57
                or any(_score(image, asset) >= 0.70 for bars in _BARS.values() for _, asset, _ in bars)):
            return None
        return {"caption": caption, "landmark": landmark, "distance": distance}
    return None


def _loading_gate(image):
    """Closed, engraved double doors. Neither a flash nor a scene change suffices."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    panels = gray[205:510, 260:1020]
    center = panels[:, 338:422].mean()
    if not (center > max(panels[:, :170].mean(), panels[:, -170:].mean()) + 35):
        return False
    texture = gray[240:458, 420:860].astype(np.int16)
    if any((np.abs(np.diff(texture, axis=axis)) > 24).mean() < 0.07 for axis in (0, 1)):
        return False
    left = gray[300:410, 420:636]
    right = gray[300:410, 644:860][:, ::-1]
    if cv2.matchTemplate(left, right, cv2.TM_CCOEFF_NORMED)[0, 0] <= 0.75:
        return False
    # 128 horizontal gradient signs of the closed doors in the earlier
    # interrupted capture. Symmetric texture alone is insufficient.
    cells = cv2.resize(panels, (17, 8), interpolation=cv2.INTER_AREA)
    signature = int.from_bytes(np.packbits(cells[:, 1:] > cells[:, :-1]), "big")
    return (signature ^ 0x855E4B6C1B263A933E8397061B258D4E).bit_count() <= 20


_BURNING_BAR = ("transcendent", hud.BAR_BURNING, [False, True])


def _bar(image, actor, burn, evidence):
    candidates = _BARS[actor]
    if burn:
        if actor != "psyche":
            return None
        candidates = [_BURNING_BAR]
    scored = []
    for form, asset, available in candidates:
        template = _button(asset).image
        scores = []
        for i in range(len(available)):
            x = 981 + 99 * i
            scores.append(
                _match(
                    image[620:707, x - 3 : x + 85], template[:, 99 * i : 99 * i + 82]
                )[0]
            )
        scored.append((min(scores), scores, form, available))
    low, scores, form, available = max(scored)
    evidence["icons"] = scores
    if burn:
        # Cancel alone is insufficient. The darkened first icon and the bright
        # cyan burn effect around the second must both be present.
        blue = image[603:718, 1074:1168].astype(np.int16)
        lit = (blue[:, :, 2] > 210) & (blue[:, :, 2] - blue[:, :, 0] > 22)
        evidence["burn_indicators"] = {
            "blue_fraction": round(float(lit.mean()), 4),
            "first_dark": bool(image[627:700, 988:1055].mean() <= 140),
            "markers": _badges(image),
        }
        if low < 0.51 or lit.mean() < 0.15 or image[627:700, 988:1055].mean() > 140:
            evidence["bar_rejected"] = "burn_icons" if low < 0.51 else "burn_light_or_dark"
            return None
    elif low < 0.70:
        evidence["bar_rejected"] = "icons"
        return None
    glow = [_glow(image, 1022 + 99 * i) for i in range(len(available))]
    evidence["glow"] = glow
    if burn:
        slot = 2
    else:
        if max(glow) < 211 or max(glow) - sorted(glow)[-2] < 15:
            evidence["bar_rejected"] = "focus"
            return None
        slot = glow.index(max(glow)) + 1
    if available[slot - 1]:
        return form, slot, dict(enumerate(available, 1))


def matches_full_bar(obs):
    """Check the entire recognized bar, including disabled slots, before a target."""
    actor, form = obs.get("actor"), obs.get("form")
    available, evidence = obs.get("available"), obs.get("evidence")
    if not isinstance(available, dict) or not isinstance(evidence, dict):
        return False
    if obs.get("soulburn") is True:
        if (actor, form) != ("psyche", "transcendent"):
            return False
        expected = _BURNING_BAR[2]
    else:
        expected = next((slots for name, _, slots in _BARS.get(actor, ()) if name == form), None)
    return (expected is not None and len(evidence.get("icons", ())) == len(expected)
            and evidence.get("focus") == (1 if obs.get("event") == "ready" else obs.get("skill"))
            and len(available) == len(expected)
            and all(available.get(i) is enabled for i, enabled in enumerate(expected, 1)))


def observe(image, *, profile, t_ms):
    """Observe a frame. A cast names the skill, never the user's finger position.

    'ready' means default first-slot focus, not confirmation of a basic attack.
    target is non-null only for unambiguous selectable targets. 'targets' is
    the set of detected options, not an action log. A caller may supply its
    own battle_id after verifying the lineup, never inferred from frame time.
    """
    if type(t_ms) is not int:
        raise TypeError("t_ms must be integer milliseconds")
    evidence = {}
    out = {
        "t_ms": t_ms,
        "phase": "unknown",
        "actor": None,
        "form": None,
        "skill": None,
        "soulburn": None,
        "target": None,
        "event": "unknown",
        "turn": None,
        "targets": {},
        "available": {},
        "resource": {},
        "evidence": evidence,
    }
    image = _normalize(image)
    if (
        image is None
        or not isinstance(profile, dict)
        or profile.get("stage") != _STAGE
        or profile.get("lineup") != _LINEUP
    ):
        evidence["rejected"] = "frame_or_profile"
        return out

    victory = _score(image, hud.ARCHIVE_VICTORY)
    versus = _score(image, hud.VERSUS)
    leads = [_score(image, asset) for asset in (hud.LEAD_PSYCHE, hud.LEAD_CHARLOTTE)]
    evidence.update(versus=versus, leads=leads)
    if (
        victory >= 0.82
        and _score(image, hud.ARCHIVE_RETURN) > 0.80
        and min(leads) > 0.78
    ):
        out.update(phase="result", event="victory")
        evidence.update(result_confirmed=True, victory=victory)
    elif victory >= 0.82:
        # Result animation can precede the return control by several frames.
        evidence["victory_pending"] = True
        return out
    elif versus < 0.78:
        matchup = _matchup(image)
        if "allies" in matchup:
            evidence.update(
                matchup=matchup,
                lineup_verified=min(matchup["allies"] + matchup["enemies"]) >= 0.82,
            )
            if evidence["lineup_verified"]:
                out.update(stage=_STAGE, lineup=deepcopy(_LINEUP))
        elif _loading_gate(image):
            evidence["loading_gate"] = True
        elif max(leads) < 0.47:
            landmark = _cinematic(image)
            if landmark:
                evidence["cinematic"] = landmark
        return out
    else:
        out["phase"] = "transition"
    out.update(
        stage=_STAGE, lineup=deepcopy(_LINEUP), battle_id=profile.get("battle_id")
    )
    evidence["lineup_source"] = "profile"
    # The result overlay dims the label. Read only a sharp, unambiguous
    # digit on that screen. Never infer the final count from step count.
    label = _score(image, hud.TURN_LABEL)
    if label > 0.78 or (out["phase"] == "result" and label > 0.72):
        out["turn"], evidence["turn_score"], _ = _digit(
            image[76:100, 1199:1219], _TURNS
        )
        if label <= 0.78 and evidence["turn_score"] < 0.90:
            out["turn"] = None
    if out["phase"] == "result":
        return out

    if leads[1] < 0.76 and not (leads[0] > 0.47 and versus > 0.84):
        return out
    actor_score, actor, offset = _actor(image)
    evidence.update(actor_score=actor_score, actor_offset=offset)
    # Flashing backgrounds wash out the name while the matched banner
    # remains sharp. This exception cannot enable manual control.
    if actor_score < 0.57:
        if actor_score < 0.42 or abs(offset) > 2 or out["turn"] is None:
            return out
        if not _caption(image, actor, evidence) or evidence["caption_score"] < 0.8:
            return out
    evidence["current"] = actor
    if actor == "psyche":
        out["resource"]["mana"] = _mana(image)
        out["resource"]["souls"] = _souls(image)
    if actor in ("doris", "ras"):
        evidence["counter_notice"] = _match(
            image[200:346, 120:445], _button(hud.COUNTER_NOTICE).image
        )[0]
        caption = _caption(image, actor, evidence)
        if caption:
            out.update(
                actor=caption[0], form=caption[1], skill=caption[2], event="counter"
            )
        return out

    cancel = _score(image, hud.BURN_CANCEL)
    evidence["cancel"] = cancel
    bar = _bar(image, actor, cancel >= 0.8, evidence)
    if not bar:
        evidence["bar_absent"] = max(evidence.get("icons", [1])) < 0.55
        caption = _caption(image, actor, evidence)
        if caption:
            out.update(actor=actor, form=caption[1], skill=caption[2], event="cast")
            if label <= 0.78 and out["turn"] is None:
                out["turn"] = _obscured_cast_turn(image, evidence)
        elif _boss_counter(image, evidence):
            out.update(actor="charlotte", event="counter")
        elif (
            min(leads) > 0.80
            and _score(image, AUTO_COMBAT_ENEMY_SELECT, 12) > 0.9
            and max(
                _score(image, a, 12)
                for a in (AUTO_COMBAT_SKILL_CLOSED, AUTO_COMBAT_SKILL_OPENED)
            )
            > 0.88
        ):
            out["phase"] = "auto"
        return out

    if (
        actor_score < 0.78
        or abs(offset) > 3
        or min(leads) < 0.8
        or _score(image, hud.MANUAL_TOGGLE) < 0.80
    ):
        return out
    form, slot, available = bar
    badges = _badges(image)
    evidence.update(badges=badges, focus=slot)
    if not badges or len({v["digit"] for v in badges.values()}) != len(badges):
        return out
    friendly = set(badges) <= set(_LINEUP["allies"])
    hostile = set(badges) <= set(_LINEUP["enemies"])
    if not (friendly or hostile):
        return out
    if slot == 1 and not hostile:
        return out
    if "charlotte" in badges:
        face, score, unique = _charlotte_face(image)
        evidence.update(charlotte_face=face, charlotte_score=score, charlotte_unique=unique)
    if slot > 1:
        if (actor, form, slot) in (("tamarinne", "base", 3), ("psyche", "base", 3)):
            if set(badges) != {actor}:
                return out
            out["target"] = actor
        elif (
            actor in ("tamarinne", "laia")
            and not friendly
            or actor in ("eda", "psyche")
            and not hostile
        ):
            return out
    targets = {}
    for name in badges:
        (x, y, u, v), _ = _SLOTS[name]
        targets[name] = [(x + u) // 2, (y + v) // 2]
    prompt = _score(image, hud.BURN_PROMPT)
    evidence.update(cancel=cancel, burn_prompt=prompt)
    out.update(
        phase="manual",
        event="ready" if slot == 1 else "selected",
        actor=actor,
        form=form,
        skill=None if slot == 1 else slot,
        available=available,
        targets=targets,
        soulburn=cancel >= 0.80,
        soulburn_available=True if prompt >= 0.84 else None,
        auto_available=True,
    )
    if hostile and _sole_charlotte(image, out):
        out["target"] = "charlotte"
    return out
