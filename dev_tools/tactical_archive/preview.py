"""Chapter preview diagnostics and a separate supervised same-frame check.

References are previously frozen, disjoint recordings. Do not infer consent,
risk, overlay absence, or verified artwork from a visual comparison. There is
deliberately no device, action or image output here.
"""

import re
from dataclasses import dataclass
from hashlib import sha256

import cv2
import numpy as np

from tasks.tactical_archive import vision

from .sequence import Sample


@dataclass(frozen=True)
class Review:
    """Independent full-frame findings. False is required for each veto."""
    source_ns: int
    digest: str
    cost: bool
    reward: bool
    account: bool
    private_content: bool
    overlay: bool
    abnormal: bool
    unknown: bool


@dataclass(frozen=True)
class Findings:
    outline: tuple
    phase: tuple
    changed: tuple
    vetoes: tuple

    def __bool__(self):
        raise TypeError("Diagnostics cannot authorize an entry")


# The fourth check includes every pixel outside the three original regions
# as well. A close whole-page match never replaces independent center checks.
_REGIONS = ((0, 505, 320, 607), (500, 615, 780, 695), (410, 268, 870, 493), (0, 0, 1280, 720))
_VETOES = ("cost", "reward", "account", "private_content", "overlay", "abnormal", "unknown")


def _check(sample):
    if (type(sample) is not Sample or type(sample.requested_ns) is not int
            or type(sample.returned_ns) is not int
            or not 0 < sample.requested_ns < sample.returned_ns
            or sample.returned_ns - sample.requested_ns >= 1_500_000_000
            or type(sample.image) is not np.ndarray or sample.image.flags.writeable
            or not sample.image.flags.c_contiguous or sample.image.dtype != np.uint8
            or sample.image.shape != (720, 1280, 3)):
        raise ValueError("Expected a bounded, immutable RGB sample")
    return sha256(sample.image).hexdigest()


def _edges(region):
    gray = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY)
    return cv2.Canny(gray, 65, 145) != 0


def _regions(image):
    return tuple(image[y:b, x:r] for x, y, r, b in _REGIONS)


def _outline(reference_edges, current):
    # Require a spatially stable stroke in each quadrant, including both
    # sides of the graphic. Preserve positions, without sliding or rescaling.
    fixed = np.logical_and.reduce(reference_edges)
    measured = _edges(current)
    coverage = []
    for y in (24, 78):
        for x in (160, 230):
            zone = np.s_[y:y + 54, x:x + 70]
            expected = fixed[zone]
            count = int(expected.sum())
            coverage.append((count, int((expected & measured[zone]).sum())))
    return tuple(coverage)


def _phase(templates, current):
    # A single reference phase must explain the entire region. A different
    # optimum per pixel could otherwise conceal a superimposed control.
    # Measure the worst local change as well as the total, including borders.
    results = []
    for index, template in enumerate(templates):
        red, green, blue = cv2.split(cv2.absdiff(template, current))
        delta = cv2.max(red, cv2.max(green, blue))
        changed = int(np.count_nonzero(delta > 12))
        energy = cv2.boxFilter(delta, cv2.CV_32F, (9, 9), normalize=True)
        results.append((float(energy.max()), changed, index))
    worst, changed, index = min(results)
    return (index, round(worst, 3)), changed


class PreviewStudy:
    """Compare disjoint inputs only. No fit or updates during evaluation."""

    def __init__(self, references):
        self._sources = set()
        self._digests = set()
        templates = []
        for source, sample, expected in references:
            digest = _check(sample)
            if (not isinstance(source, str) or not source.strip() or digest != expected
                    or digest in self._digests or not vision.verify_lineup(sample.image)):
                raise ValueError("Invalid or duplicate chapter reference")
            self._sources.add(source)
            self._digests.add(digest)
            snapshot = sample.image.copy()
            if sha256(snapshot).hexdigest() != digest:
                raise ValueError("Reference changed during evaluation")
            templates.append(_regions(snapshot))
        if len(self._sources) < 2:
            raise ValueError("Independent sources required")
        self._templates = tuple(zip(*templates))
        self._edges = tuple(_edges(region) for region in self._templates[2])

    def inspect(self, source, sample, *, review=None):
        digest = _check(sample)
        if (not isinstance(source, str) or not source.strip() or source in self._sources
                or digest in self._digests):
            raise ValueError("Reference and evaluation must be disjoint")
        vetoes = []
        if (type(review) is not Review or type(review.source_ns) is not int
                or review.source_ns != sample.returned_ns or review.digest != digest):
            vetoes.append("unverified_review")
        else:
            vetoes.extend(key for key in _VETOES if getattr(review, key) is not False)
        if not vision.verify_lineup(sample.image):
            return Findings((), (), (), (*vetoes, "chapter"))
        regions = _regions(sample.image)
        outline = _outline(self._edges, regions[2])
        if any(total < 20 or observed < 0.94 * total for total, observed in outline):
            vetoes.append("outline")
        phase, changed = zip(*(_phase(bank, region) for bank, region in zip(self._templates, regions)))
        if any(changed):
            vetoes.append("unexplained_pixels")
        # No trusted central artwork exists in the current engineering
        # inventory. Even a visually indistinguishable page remains unverified.
        vetoes.append("unreviewed_artwork")
        if _check(sample) != digest:
            raise ValueError("Frame changed during evaluation")
        return Findings(outline, phase, changed, tuple(vetoes))


_FIELDS = ((57, 515, 160, 542), (57, 544, 220, 570), (57, 572, 220, 600),
           (555, 632, 725, 678), (523, 83, 760, 128))
_RISK = re.compile(
    r"购|花费|支付|扣除|确认|取消|领取|兑换|费用|收费|消耗|体力|金币|天空石|钻石|充值|奖励|门票|"
    r"消息|聊天|角色名|邮件|好友|频道|玩家|公会|账号|帐号|昵称|通知|私聊|身份|用户|"
    r"[¥￥$@#]|\d{4,}|[a-zA-Z]{4,}"
)


def _known_field(text, x, y):
    if text.strip(" ·") == "Player":
        return min(abs(x - k) for k in (63, 1216)) < 14 and abs(y - 100) < 9
    if text in ("免费", "零消耗", "0消耗"):
        return 500 <= x < 780 and 615 <= y < 695
    if 410 <= x < 870 and 268 <= y < 493:
        # Animated ornament may or may not yield a short OCR fragment.
        # Its presence, score and similarity never supply positive evidence.
        return (abs(x - 640) < 50 and abs(y - 341) < 25
                and bool(re.fullmatch(r"[VSvsⅤＳｖｓ.· ]{1,4}", text)))
    if abs(y - 655) < 8 and abs(x - 640) < 8:
        return "阅览" in text and len(text) <= 6
    if 50 <= x < 245 and min(abs(y - c) for c in (529, 558, 585)) < 9:
        return "完成" in text and len(text) <= 20
    if 530 < x < 740 and 90 < y < 121:
        return "三级档案" in text and "章" in text
    if 65 < x < 190 and 15 < y < 55:
        return "战术档案" in text
    if 570 < x < 710 and abs(y - 502) < 9:
        return "战术" in text
    # Match the position of remaining fixed labels on both sides and
    # below the lineup. These are also checked for new pixels and risks.
    return (((x < 144 or x > 1136) and abs(y - 128) < 10 and len(text) <= 4)
            or (435 < x < 849 and abs(y - 571) < 9 and len(text) <= 28)
            or ((130 < x < 460 or 908 < x < 1240) and abs(y - 630) < 8 and len(text) <= 4))


def _risk(text):
    return _RISK.search(re.sub(r"\s+", "", text) if text not in ("零消耗", "0消耗") else "")


class SupervisedPreview:
    """Trusted callbacks read the supplied image, never a previous observation.

    References bound the appearance of overlays, not the identity of the
    moving logo. Entry still requires the owner's independent scope, lease,
    foreground, cancellation and frame checks immediately before dispatch.
    """

    def __init__(self, references, *, read, scan, unobstructed):
        samples = list(references)
        bank = PreviewStudy(samples)
        self._digests = frozenset(bank._digests)
        self._ordered_digests = tuple(expected for _, _, expected in samples)
        self._read, self._scan, self._clear = read, scan, unobstructed
        images = bank._templates[-1]
        self._images = images
        self._corners = cv2.dilate(np.maximum.reduce([self._panel_corners(im) for im in images]),
                                   np.ones((5, 5), np.uint8))
        kernel = np.ones((7, 7), np.uint8)
        self._low = cv2.erode(np.minimum.reduce(images), kernel)
        self._high = cv2.dilate(np.maximum.reduce(images), kernel)

    @staticmethod
    def _panel_corners(image):
        edges = cv2.Canny(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY), 45, 110)
        near = np.ones((7, 7), np.uint8)
        horizontal = cv2.morphologyEx(edges, cv2.MORPH_OPEN, np.ones((1, 19), np.uint8))
        vertical = cv2.morphologyEx(edges, cv2.MORPH_OPEN, np.ones((19, 1), np.uint8))
        return cv2.dilate(horizontal, near) & cv2.dilate(vertical, near)

    @staticmethod
    def _additions(image, low, high):
        delta = cv2.max(cv2.subtract(low, image), cv2.subtract(image, high))
        r, g, b = cv2.split(delta)
        excess = cv2.max(r, cv2.max(g, b))
        mask = (excess > 40).astype(np.uint8)
        found = (cv2.boxFilter(mask, cv2.CV_32F, (25, 25)) > 0.6).astype(np.uint8)
        for height, width in ((2, 65), (65, 2)):
            found |= cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((height, width), np.uint8))
        return found

    def _moved(self, image, x, y, w, h, *, evidence=None):
        # A complete textured patch must travel together. Register it to
        # ONE old frame and reapply the same pixel and local area vetoes.
        # This never moves the chapter, portrait or input coordinates.
        # At a screen boundary take the missing context from the visible
        # side. Do not invent pixels by padding or clip the changed group.
        rows, cols = image.shape[:2]
        height, width = int(h) + 24, int(w) + 24
        if height > min(192, rows) or width > min(192, cols):
            if evidence is not None:
                evidence["stop"] = "extent"
            return False
        left = min(max(0, x - 12), cols - width)
        top = min(max(0, y - 12), rows - height)
        tile = image[top:top + height, left:left + width]
        if evidence is not None:
            evidence.update(window=[int(left), int(top), width, height], matches=[])
        if not _edges(tile).any():
            if evidence is not None:
                evidence["stop"] = "texture"
            return False
        kernel = np.ones((7, 7), np.uint8)
        for prior in self._images:
            x0, y0 = max(0, left - 48), max(0, top - 48)
            area = prior[y0:top + height + 48, x0:left + width + 48]
            _, _, (u, v), _ = cv2.minMaxLoc(cv2.matchTemplate(area, tile, cv2.TM_SQDIFF))
            ref = area[v:v + tile.shape[0], u:u + tile.shape[1]]
            # Require local color support, without a similarity score for
            # the ornament. Enforce the original channel difference bound.
            different = int(np.count_nonzero(cv2.absdiff(tile, ref) > 40))
            if evidence is not None:
                match = {"dx": int(x0 + u - left), "dy": int(y0 + v - top), "different": different}
                evidence["matches"].append(match)
            if different > tile.size // 5:
                continue
            residual = self._additions(tile, cv2.erode(ref, kernel), cv2.dilate(ref, kernel))
            if evidence is not None:
                match["residual"] = int(np.count_nonzero(residual))
            if not residual.any():
                return True
        return False

    def _overlay(self, image, report=None):
        audit = report is not None
        if report is None:
            report = {}
        added = self._panel_corners(image) & ~self._corners
        report["corners"] = 0
        if added.any():
            # A panel has aligned corners. Isolated intersections can
            # arise from two independently moving strokes.
            points = cv2.connectedComponentsWithStats(added)[3][1:]
            report["corners"] = len(points)
            if len(points) > 24:
                report["motion"] = "excess_corners"
                return True
            for i, point in enumerate(points):
                offset = np.abs(points[:i] - point)
                if np.any((offset.min(axis=1) < 5) & (offset.max(axis=1) >= 20)):
                    report["motion"] = "panel"
                    return True
        found = self._additions(image, self._low, self._high)
        if not found.any():
            report.update(groups=0, motion="within_bounds")
            return False
        groups = cv2.connectedComponentsWithStats(found)[2][1:]
        report.update(groups=len(groups), registered=0, motion="unexplained", boxes=groups[:8].tolist())
        if len(groups) > 8:
            return True
        if audit:
            report.update(references=self._ordered_digests, registration=[])
        for x, y, w, h, _ in groups:
            evidence = {} if audit else None
            supported = self._moved(image, x, y, w, h, evidence=evidence)
            if audit:
                evidence["supported"] = supported
                report["registration"].append(evidence)
            if not supported and not audit:
                return True
            report["registered"] += int(supported)
        if report["registered"] != len(groups):
            return True
        report["motion"] = "registered"
        return False

    def _labels(self, image, rows):
        # Reuse full-frame OCR only within this call, never across frames.
        # An ambiguous or weak localization still requires a separate crop.
        anchors = (("完成", 529), ("完成", 558), ("完成", 585), ("阅览", 655), ("三级档案第1章", 106))
        words = []
        for box, (word, center) in zip(_FIELDS, anchors):
            found = [(t, c) for t, c, x, y in rows
                     if box[0] <= x < box[2] and abs(center - y) < 8]
            if (len(found) == 1 and word in found[0][0]
                    and 0.9 < found[0][1] <= 1):
                words.append(found[0])
            else:
                words.append(self._read(image, box))
        return words

    def check(self, sample, *, attempt, clock, authorized, free_chapter_confirmed, diagnostics=None):
        """One sample only. Report numeric findings without retaining text or images.

        Missing findings are unevaluated. Neither a registered moving patch
        nor an earlier observation can authorize the next frame.
        """
        if diagnostics is not None and (type(diagnostics) is not dict or diagnostics):
            raise ValueError("Provide a fresh diagnostic record")
        report = {"stage": "sample", "accepted": False}
        try:
            return self._evaluate(sample, attempt, clock, authorized, free_chapter_confirmed, report)
        finally:
            if diagnostics is not None:
                if type(sample) is Sample and type(sample.requested_ns) is int:
                    report["exit_age_ns"] = clock() - sample.requested_ns
                diagnostics.update(report)

    def _evaluate(self, sample, attempt, clock, authorized, free_chapter_confirmed, report):
        from .entry import STAGE, EntryApproval, PreviewChecks

        digest = _check(sample)

        def current():
            active = authorized() is True
            age = clock() - sample.requested_ns
            report.update(active=active, age_ns=age)
            return active and report["capture_ns"] <= age < 1_500_000_000

        report.update(stage="authority", source_ns=sample.returned_ns, requested_ns=sample.requested_ns, digest=digest,
                      capture_ns=sample.returned_ns - sample.requested_ns,
                      scope=free_chapter_confirmed is True, reference=digest in self._digests)
        if not report["scope"] or not current() or report["reference"]:
            raise PermissionError("Unavailable frame")
        image = sample.image
        report["stage"] = "lineup"
        report["lineup"] = vision.verify_lineup(image)
        if not report["lineup"]:
            raise PermissionError("Chapter or lineup")
        report["stage"] = "controls"
        report["clear"] = self._clear(image) is True
        if not report["clear"]:
            raise PermissionError("Unverified controls")
        report["stage"] = "overlay"
        blocked = self._overlay(image, report)
        # The veto is irrevocable. Independently describe the steady fields
        # on this same sample, never by capturing again or saving OCR strings.
        if blocked:
            if current():
                findings = {}
                report["steady"] = findings
                try:
                    self._steady(image, findings)
                except PermissionError:
                    findings["verified"] = False
                else:
                    findings["verified"] = True
                if _check(sample) != digest:
                    report.pop("steady")
                    raise PermissionError("Changed preview")
            raise PermissionError("Unverified overlay")
        self._steady(image, report)
        if _check(sample) != digest or not current():
            raise PermissionError("Unverified or expired preview")
        report.update(stage="checked", accepted=True)
        return PreviewChecks(EntryApproval(attempt, STAGE, sample.returned_ns, (640, 655),
                                           True, True, True, True), False, False, False, False)

    def _steady(self, image, report):
        report.update(stage="stars", marks=[])
        stars = cv2.inRange(cv2.cvtColor(image[:, 26:59], cv2.COLOR_RGB2HSV),
                            np.array([10, 90, 145]), np.array([43, 255, 255]))
        for y in (529, 558, 585):
            mark = stars[y - 9:y + 10]
            components = cv2.connectedComponentsWithStats(mark)[2][1:]
            count = sum(n > 35 and 8 <= w <= 23 and 8 <= h <= 19 for _, _, w, h, n in components)
            report["marks"].append(int(count))
            if count != 1:
                raise PermissionError("Missing star")
        report["stage"] = "labels"
        rows = list(self._scan(image))
        words = self._labels(image, rows)
        report.update(completed=[bool("完成" in t and "未完成" not in t and 0.8 < c <= 1) for t, c in words[:3]],
                      entrance=bool("阅览" in words[3][0] and 0.9 < words[3][1] <= 1),
                      chapter=bool("三级档案第1章" in words[4][0].replace(" ", "") and 0.8 < words[4][1] <= 1),
                      unsafe_label=any(_risk(t) for t, _ in words))
        if not all(report["completed"]) or not report["entrance"] or not report["chapter"] or report["unsafe_label"]:
            raise PermissionError("Unverified labels")
        report["stage"] = "fields"
        menu = entry = symbols = 0
        for text, score, x, y in rows:
            unsafe = bool(_risk(text) and text.strip(" ·") != "Player") if text else True
            if (not text or "未完成" in text or not 0.5 <= score <= 1 or not (0 <= x < 1280 and 0 <= y < 720)
                    or not _known_field(text, x, y) or unsafe):
                report["unsafe_field"] = unsafe
                raise PermissionError("Unknown or unsafe field")
            menu += int(text == "战术档案" and y < 55 and score > 0.8)
            entry += int("阅览" in text and abs(y - 655) < 8 and score > 0.9)
            symbols += int(268 <= y < 493)
        report.update(stage="final", menu=menu, entry=entry, symbols=symbols)
        if menu != 1 or entry != 1 or symbols > 1:
            raise PermissionError("Unverified preview fields")
