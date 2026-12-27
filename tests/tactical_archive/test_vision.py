"""Exercise HUD components with detached, masked templates. No device or private captures."""

import unittest
from copy import deepcopy

import cv2
import numpy as np

from tasks.tactical_archive import vision
from tasks.tactical_archive.assets import assets_tactical_archive_vision as hud


def place(image, asset, at=None):
    button = asset.data_buttons["global_cn"]
    x, y = at or button.area[:2]
    h, w = button.image.shape[:2]
    image[y : y + h, x : x + w] = button.image


def frame(*items):
    image = np.zeros((720, 1280, 3), np.uint8)
    for item in items:
        place(image, item)
    return image


def battle(*items):
    return frame(
        hud.VERSUS,
        hud.LEAD_PSYCHE,
        hud.LEAD_CHARLOTTE,
        hud.TURN_LABEL,
        hud.MANUAL_TOGGLE,
        *items,
    )


def focus(image, slot):
    x = 1022 + 99 * (slot - 1)
    for y in [607, 711]:
        image[y : y + 7, x - 30 : x + 30] = [252, 250, 170]


def read(image):
    return vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=713)


class TestArchiveVision(unittest.TestCase):
    def test_matchup_requires_chapter_and_every_portrait(self):
        image = frame(hud.ARCHIVE_TITLE, hud.ARCHIVE_ALLIES, hud.ARCHIVE_ENEMIES)
        self.assertTrue(vision.verify_lineup(image))
        for left in (545, 133, 214, 295, 376, 916, 996, 1076, 1157):
            changed = image.copy()
            y = 90 if left == 545 else 618
            changed[y : y + 54, left : left + 78] = 0
            self.assertFalse(vision.verify_lineup(changed), left)

    def test_cn_preview_requires_chapter_number(self):
        image = frame(hud.ARCHIVE_ALLIES, hud.ARCHIVE_ENEMIES)
        title = hud.ARCHIVE_TITLE.data_buttons["cn"]
        x, y, u, v = title.area
        image[y:v, x:u] = title.image
        self.assertTrue(vision.verify_lineup(image))
        image[y:v, 686:707] = 0
        self.assertFalse(vision.verify_lineup(image))

    def test_supervised_stable_preview(self):
        from hashlib import sha256
        from unittest.mock import patch

        from dev_tools.tactical_archive import entry
        from dev_tools.tactical_archive.preview import SupervisedPreview
        from dev_tools.tactical_archive.sequence import Sample

        def sample(im):
            return Sample(1, 2, np.frombuffer(im.tobytes(), np.uint8).reshape(im.shape))

        base = frame(hud.ARCHIVE_TITLE, hud.ARCHIVE_ALLIES, hud.ARCHIVE_ENEMIES)
        for y in (529, 558, 585):
            cv2.circle(base, (42, y), 7, (255, 202, 20), -1)
        blue = base.copy()
        blue[311:384, 595:672] = (20, 115, 255)
        refs = [(name, sample(im), sha256(im).hexdigest()) for name, im in (("a", base), ("b", blue))]
        labels = {515: "完成", 544: "完成", 572: "完成", 632: "战术阅览", 83: "三级档案第1章"}
        fields = [("战术档案", 1, 118, 32), ("战术阅览", 1, 640, 655)]
        probe = SupervisedPreview(refs, read=lambda im, box: (labels[box[1]], 1),
                                  scan=lambda im: fields, unobstructed=lambda im: True)
        token = "a" * 32
        moving = base.copy()
        cv2.ellipse(moving, (635, 343), (29, 15), 20, 0, 360, (0, 95, 201), -1)
        current = sample(moving)

        def check(s=current, *, now=3, allowed=True, free=True, diagnostics=None):
            return probe.check(s, attempt=token, clock=lambda: now, authorized=lambda: allowed,
                               free_chapter_confirmed=free, diagnostics=diagnostics)

        owner = entry.EntryObservation("offline", attempt=token, authority=dict, foreground=bool,
                                       in_scope=bool, approve=check, enter=self.fail)
        with patch.object(entry, "monotonic_ns", return_value=3):
            owner._review_preview(current)
        self.assertEqual(owner._preview[2], (640, 655))
        self.assertEqual(owner._preview[1].approval.source_ns, 2)
        for text, x, y in (("VS", 640, 340), ("免费", 640, 682), ("0消耗", 640, 681),
                           ("Player", 63, 100)):
            fields.append((text, 1, x, y))
            self.assertFalse(any(check()[1:]))
            fields.pop()
        for text, x, y in (("收费", 630, 345), ("消耗10", 600, 671), ("确认", 640, 344),
                           ("账号", 640, 345), ("玩家", 61, 98), ("未知", 640, 345),
                           ("邮件", 635, 570), ("领取", 1125, 630), ("私聊", 640, 338),
                           ("VS", 512, 344), ("改名", 75, 103)):
            fields.append((text, 1, x, y))
            with self.subTest(text=text), self.assertRaises(PermissionError):
                check()
            fields.pop()
        for x, y in ((686, 88), (214, 618), (916, 618), (26, 520), (606, 340), (20, 10)):
            damaged = moving.copy()
            damaged[y:y + 48, x:x + 60] = (255, 0, 0)
            with self.subTest(x=x, y=y), self.assertRaises(PermissionError):
                check(sample(damaged))
        for y, wrong in ((83, "三级档案第2章"), (515, "未达成"), (572, "未完成")):
            with patch.dict(labels, {y: wrong}), self.assertRaises(PermissionError):
                check()
        with patch.object(probe, "_read", side_effect=AssertionError("duplicate read")):
            fields.extend([("三级档案第1章", 1, 640, 106), ("完成", 1, 106, 529),
                           ("完成", 1, 136, 558), ("完成", 1, 136, 585)])
            self.assertFalse(any(check()[1:]))
            del fields[2:]
        fields[1] = ("支付后阅览", 1, 640, 655)
        with self.assertRaises(PermissionError):
            check()
        fields[1] = ("战术阅览", 1, 640, 655)
        for options in ({"now": 1_500_000_001}, {"allowed": False}, {"free": None}, {"now": 1}):
            with self.assertRaises(PermissionError):
                check(**options)
        with self.assertRaises(PermissionError):
            check(refs[0][1])

        # Texture moves coherently. A new glass panel or erased strokes
        # in that same tile must still reject the frame.
        texture = np.random.default_rng(1).integers(140, 241, (80, 48, 3), dtype=np.uint8)
        for reference in (base, blue):
            reference[195:275, 130:178] = texture
        refs = [(name, sample(im), sha256(im).hexdigest()) for name, im in (("a", base), ("b", blue))]
        probe = SupervisedPreview(refs, read=lambda im, box: (labels[box[1]], 1),
                                  scan=lambda im: fields, unobstructed=lambda im: True)
        shifted = moving.copy()
        shifted[195:275, 158:206] = texture
        self.assertTrue(probe._additions(shifted, probe._low, probe._high).any())
        report = {}
        self.assertFalse(any(check(sample(shifted), diagnostics=report)[1:]))
        self.assertEqual(report["motion"], "registered")
        self.assertEqual(report["registered"], report["groups"])
        self.assertEqual(report["marks"], [1, 1, 1])
        self.assertEqual((report["source_ns"], report["capture_ns"], report["exit_age_ns"]), (2, 1, 2))
        self.assertTrue(report["accepted"])
        with self.assertRaises(ValueError):
            check(diagnostics=report)
        for step, change in (("controls", {"_clear": lambda im: None}),
                             ("fields", {"_scan": lambda im: fields + [("支付1234", 1, 640, 340)]})):
            failure = {}
            with patch.multiple(probe, **change), self.assertRaises(PermissionError):
                check(sample(shifted), diagnostics=failure)
            self.assertEqual(failure["stage"], step)
            self.assertFalse(failure["accepted"])
            self.assertNotIn("1234", str(failure))
            self.assertEqual(failure["exit_age_ns"], 2)
        self.assertTrue(failure["unsafe_field"])
        for trigger in ("withdraw", "expired"):
            active = iter((True, trigger != "withdraw"))
            times = iter((3, 1_500_000_001 if trigger == "expired" else 4, 1_500_000_002))
            failure = {}
            with self.assertRaises(PermissionError):
                probe.check(sample(shifted), attempt=token, clock=times.__next__, authorized=active.__next__,
                            free_chapter_confirmed=True, diagnostics=failure)
            self.assertFalse(failure["accepted"])
            self.assertEqual(failure["stage"], "final")
            self.assertEqual(failure["active"], trigger != "withdraw")
        rectangle = shifted.copy()
        rectangle[320:344, 598:665] = (0, 95, 201)
        failure = {}
        with self.assertRaises(PermissionError):
            check(sample(rectangle), diagnostics=failure)
        self.assertEqual((failure["stage"], failure["motion"]), ("overlay", "panel"))
        self.assertNotIn("marks", failure)
        self.assertTrue(failure["steady"]["verified"])
        self.assertFalse(failure["accepted"])
        self.assertEqual(failure["digest"], sha256(rectangle).hexdigest())
        self.assertEqual((failure["requested_ns"], failure["source_ns"]), (1, 2))
        # An independently successful label check can never override the
        # overlay. Mixed risks survive in the same receipt, without the text.
        for word, risk in (("支付1234", True), ("私聊1234", True), ("未知", False)):
            failure = {}
            with patch.object(probe, "_scan", return_value=fields + [(word, 1, 640, 340)]), \
                    self.assertRaises(PermissionError):
                check(sample(rectangle), diagnostics=failure)
            self.assertEqual(failure["stage"], "overlay")
            self.assertFalse(failure["steady"]["verified"])
            self.assertEqual(failure["steady"]["unsafe_field"], risk)
            self.assertNotIn(word, str(failure))
        failure = {}
        with patch.object(probe, "_scan", side_effect=AssertionError("revoked")), \
                self.assertRaises(PermissionError):
            probe.check(sample(rectangle), attempt=token, clock=lambda: 3,
                        authorized=iter((True, False)).__next__, free_chapter_confirmed=True, diagnostics=failure)
        self.assertNotIn("steady", failure)
        self.assertFalse(failure["active"])
        for alpha in (0.4, 1.0):
            glass = shifted.copy()
            glass[301:388, 565:718] = glass[301:388, 565:718] * (1 - alpha) + 255 * alpha
            with self.assertRaises(PermissionError):
                check(sample(glass))

        # A patch only a few rows from the edge still needs its whole
        # visible neighbourhood. It may not authorize a new solid strip.
        for reference in (base, blue):
            reference[-29:, 500:548] = texture[:29]
        refs = [(name, sample(im), sha256(im).hexdigest()) for name, im in (("a", base), ("b", blue))]
        probe = SupervisedPreview(refs, read=lambda im, box: (labels[box[1]], 1),
                                  scan=lambda im: fields, unobstructed=lambda im: True)
        edge = shifted.copy()
        edge[-29:, 536:584] = texture[:29]
        self.assertTrue(probe._moved(edge, 558, 715, 10, 5))
        self.assertFalse(any(check(sample(edge))[1:]))
        edge[-18:, 536:584] = (255, 0, 0)
        self.assertFalse(probe._moved(edge, 558, 715, 10, 5))
        with self.assertRaises(PermissionError):
            check(sample(edge))
        mixed = edge.copy()
        cv2.circle(mixed, (310, 225), 25, (255, 0, 0), -1)
        failure = {}
        with self.assertRaises(PermissionError):
            check(sample(mixed), diagnostics=failure)
        self.assertEqual(failure["motion"], "unexplained")
        self.assertEqual(failure["references"], tuple(ref[2] for ref in refs))
        self.assertEqual(len(failure["registration"]), failure["groups"])
        self.assertGreaterEqual(failure["groups"], 2)
        self.assertTrue(failure["steady"]["verified"])
        self.assertFalse(failure["accepted"])
        for group in failure["registration"]:
            if "stop" in group:
                self.assertFalse(group["supported"])
                continue
            _, _, w, h = group["window"]
            matches = group["matches"]
            supported = any(m["different"] <= w * h * 3 // 5 and m["residual"] == 0 for m in matches)
            self.assertEqual(supported, group["supported"])
            if not supported:
                self.assertEqual(len(matches), len(refs))

    def test_preview_diagnostics_do_not_authorize_entry(self):
        from dataclasses import replace
        from hashlib import sha256

        from dev_tools.tactical_archive.preview import PreviewStudy, Review
        from dev_tools.tactical_archive.sequence import Sample

        def capture(image, source_ns=100):
            frozen = np.frombuffer(image.tobytes(), dtype=np.uint8).reshape(image.shape)
            return Sample(1, source_ns, frozen)

        def review(sample):
            return Review(sample.returned_ns, sha256(sample.image).hexdigest(),
                          False, False, False, False, False, False, False)

        base = frame(hud.ARCHIVE_TITLE, hud.ARCHIVE_ALLIES, hud.ARCHIVE_ENEMIES)
        # Synthetic structure exercises all four quadrants. It is intentionally
        # not a real decoration, nor an input to the live approval registry.
        for x in (578, 651):
            for y in (304, 356):
                cv2.rectangle(base, (x, y), (x + 42, y + 29), (240, 190, 180), 3)
        other = base.copy()
        other[400:430, 500:510] = 180
        refs = [(name, capture(im), sha256(im).hexdigest())
                for name, im in (("a", base), ("b", other))]
        study = PreviewStudy(refs)
        with self.assertRaises(ValueError):
            PreviewStudy(refs[:1])
        with self.assertRaises(ValueError):
            PreviewStudy([refs[0], ("b", refs[1][1], refs[0][2])])
        with self.assertRaises(ValueError):
            study.inspect("third", capture(base))
        clean = other.copy()
        clean[0, 0] = 1
        sample = capture(clean)
        trusted = review(sample)
        with self.assertRaises(ValueError):
            study.inspect("b", sample)
        result = study.inspect("third", sample, review=trusted)
        self.assertEqual(result.changed, (0, 0, 0, 0))
        self.assertEqual(result.phase[2][0], 1)
        self.assertEqual(result.vetoes, ("unreviewed_artwork",))
        with self.assertRaises(TypeError):
            bool(result)
        for key in ("cost", "reward", "account", "private_content", "overlay", "abnormal", "unknown"):
            for value in (True, None, 0):
                with self.subTest(key=key, value=value):
                    flags = replace(trusted, **{key: value})
                    self.assertIn(key, study.inspect("third", sample, review=flags).vetoes)
        for flags in (None, replace(trusted, source_ns=99), replace(trusted, digest=refs[0][2])):
            self.assertIn("unverified_review", study.inspect("third", sample, review=flags).vetoes)
        for x, y, region in ((0, 505, 0), (779, 694, 1), (869, 492, 2),
                             (504, 414, 2), (1279, 719, 3), (15, 20, 3)):
            changed = clean.copy()
            changed[y, x] ^= 255
            probe = capture(changed)
            found = study.inspect("third", probe, review=review(probe))
            self.assertGreater(found.changed[region], 0)
            self.assertIn("unexplained_pixels", found.vetoes)
        for kind in ("blank", "period", "shift", "covered"):
            damaged = clean.copy()
            center = damaged[268:493, 410:870]
            if kind == "shift":
                center[:] = np.roll(center, 2, axis=1)
            elif kind == "covered":
                center[25:78, 160:230] = 130
            else:
                center[:] = 0
                if kind == "period":
                    center[69:73, 230:234] = 255
            self.assertIn("outline", study.inspect("third", capture(damaged)).vetoes)
        for wrong in (battle(hud.TURN_1), np.roll(clean, 60, axis=1)):
            self.assertIn("chapter", study.inspect("third", capture(wrong)).vetoes)
        for invalid in (Sample(1, 2, clean), replace(sample, returned_ns=1_500_000_001)):
            with self.assertRaises(ValueError):
                study.inspect("third", invalid)

    def test_wrong_profile_and_invalid_frames_abstain(self):
        profile = deepcopy(vision.DEFAULT_PROFILE)
        profile["lineup"]["allies"].reverse()
        for image in (
            None,
            np.zeros((720, 1280)),
            np.zeros((720, 1280, 4), np.uint8),
            np.zeros((720, 1440, 3), np.uint8),
            np.full((720, 1280, 3), 255, np.uint8),
        ):
            self.assertEqual(read(image)["phase"], "unknown")
        image = battle(hud.ARCHIVE_VICTORY, hud.ARCHIVE_RETURN)
        obs = vision.observe(image, profile=profile, t_ms=713)
        self.assertEqual(obs["event"], "unknown")
        self.assertEqual(obs["t_ms"], 713)

    def test_default_focus_and_partial_bar(self):
        image = battle(hud.ACTOR_TAMARINNE, hud.BAR_TAMARINNE, hud.TURN_1)
        place(image, hud.BADGE_3, (1065, 271))
        focus(image, 1)
        obs = read(image)
        self.assertEqual(
            (obs["actor"], obs["event"], obs["skill"]), ("tamarinne", "ready", None)
        )
        image[620:706, 1080:1164] = 0
        self.assertEqual(read(image)["phase"], "transition")
        self.assertEqual(read(image)["targets"], {})

    def test_selected_self_and_scale(self):
        image = battle(hud.ACTOR_TAMARINNE, hud.BAR_TAMARINNE, hud.TURN_1)
        place(image, hud.BADGE_1, (228, 358))
        focus(image, 3)
        for im in (image, cv2.resize(image, (960, 540), interpolation=cv2.INTER_AREA)):
            obs = read(im)
            self.assertEqual(
                (obs["event"], obs["skill"], obs["target"]),
                ("selected", 3, "tamarinne"),
            )
            self.assertIs(obs["soulburn"], False)
            self.assertEqual(obs["available"][3], True)
            self.assertEqual(obs["turn"], 1)
        image[340:400, 200:260] = 0
        self.assertEqual(read(image)["targets"], {})

    def test_group_does_not_invent_focus_target(self):
        image = battle(
            hud.ACTOR_TAMARINNE,
            hud.BAR_IDOL,
            hud.TURN_2,
            hud.BADGE_1,
            hud.BADGE_2,
            hud.BADGE_3,
            hud.BADGE_4,
        )
        focus(image, 2)
        obs = read(image)
        self.assertEqual(obs["event"], "selected")
        self.assertEqual(set(obs["targets"]), {"tamarinne", "psyche", "eda", "laia"})
        self.assertIsNone(obs["target"])

    def test_cast_requires_actor_and_matching_title(self):
        for actor, title, skill in (
            (hud.ACTOR_TAMARINNE, hud.CAST_STAR, 3),
            (hud.ACTOR_TAMARINNE, hud.CAST_CLIMAX, 2),
            (hud.ACTOR_EDA, hud.CAST_TRY, 3),
            (hud.ACTOR_PSYCHE, hud.CAST_END, 3),
            (hud.ACTOR_LAIA, hud.CAST_SUPPORT, 2),
            (hud.ACTOR_PSYCHE, hud.CAST_TORRENT, 2),
        ):
            image = battle(actor, hud.TURN_2)
            self.assertEqual(read(image)["event"], "unknown")
            place(image, title, (97, 78))
            obs = read(image)
            self.assertEqual((obs["event"], obs["skill"]), ("cast", skill), title.name)
            self.assertIsNone(obs["soulburn"])
            self.assertIsNone(obs["target"])
        self.assertEqual(read(battle(hud.ACTOR_EDA, hud.CAST_STAR))["event"], "unknown")

    def test_cast_turn_under_bright_strip(self):
        for number, digit in enumerate(vision._TURNS, 1):
            with self.subTest(number=number):
                image = battle(hud.ACTOR_TAMARINNE, digit)
                image[80:88, 1116:1216] = (251, 248, 239)
                self.assertIsNone(read(image)["turn"])
                place(image, hud.CAST_STAR, (97, 78))
                obs = read(image)
                self.assertEqual((obs["event"], obs["turn"]), ("cast", number))
                self.assertEqual(obs["evidence"]["turn_source"], "cast_lower_strokes")
                self.assertFalse(obs["targets"])
                self.assertIsNone(obs["target"])
                for area in ((88, 98, 1201, 1216), (88, 97, 1116, 1189), (80, 88, 1140, 1150)):
                    y, bottom, x, right = area
                    damaged = image.copy()
                    damaged[y:bottom, x:right] = 0
                    self.assertIsNone(read(damaged)["turn"])

        # Missing upper strokes alone, a counter, and a manual skill bar
        # must never receive a turn from the partial template.
        for actor, title in ((hud.ACTOR_RAS, hud.CAST_LIGHT), (hud.ACTOR_EDA, hud.CAST_STAR)):
            image = battle(actor, hud.TURN_2)
            place(image, title, (97, 78))
            image[80:88, 1116:1216] = 250
            self.assertIsNone(read(image)["turn"])
        image = battle(hud.ACTOR_TAMARINNE, hud.TURN_1, hud.BAR_TAMARINNE)
        focus(image, 3)
        place(image, hud.CAST_STAR, (97, 78))
        image[80:88, 1116:1216] = 250
        self.assertIsNone(read(image)["turn"])

    def test_counter_is_not_a_manual_cast(self):
        for actor in (hud.ACTOR_DORIS, hud.ACTOR_RAS):
            obs = read(battle(actor, hud.CAST_LIGHT))
            self.assertEqual(
                (obs["phase"], obs["event"], obs["actor"]),
                ("transition", "counter", "psyche"),
            )
            self.assertFalse(obs["targets"])
        self.assertEqual(
            read(battle(hud.ACTOR_PSYCHE, hud.CAST_LIGHT))["event"], "unknown"
        )

    def test_victory_precedes_remaining_hud(self):
        image = battle(hud.ARCHIVE_VICTORY, hud.TURN_9, hud.ACTOR_EDA, hud.BAR_EDA)
        self.assertNotEqual(read(image)["phase"], "result")
        place(image, hud.ARCHIVE_RETURN)
        obs = read(image)
        self.assertEqual((obs["phase"], obs["event"]), ("result", "victory"))
        self.assertTrue(obs["evidence"]["result_confirmed"])
        self.assertEqual(obs["targets"], {})

    def test_burn_requires_blue_icons_and_cancel_together(self):
        image = battle(hud.ACTOR_PSYCHE, hud.TURN_9, hud.BAR_BURNING, hud.BURN_CANCEL)
        place(image, hud.BADGE_1, (1065, 271))
        self.assertIsNone(read(image)["target"])
        for asset in (hud.CHARLOTTE_DUEL, hud.VACANT_FRONT, hud.VACANT_UPPER, hud.VACANT_MIDDLE):
            place(image, asset)
        obs = read(image)
        self.assertEqual(
            (obs["event"], obs["skill"], obs["target"]), ("selected", 2, "charlotte")
        )
        self.assertIs(obs["soulburn"], True)
        place(image, hud.BADGE_2, (935, 350))
        self.assertIsNone(read(image)["target"])
        image[620:714, 975:1170] = 0
        self.assertNotEqual(read(image)["phase"], "manual")

    def test_last_target_requires_identity_and_vacant_slots(self):
        for burning in (False, True):
            image = battle(hud.ACTOR_PSYCHE, hud.TURN_9, hud.BAR_BURNING if burning else hud.BAR_TRANSCENDENT,
                           hud.BURN_CANCEL if burning else hud.BURN_PROMPT, hud.CHARLOTTE_DUEL,
                           hud.VACANT_FRONT, hud.VACANT_UPPER, hud.VACANT_MIDDLE)
            place(image, hud.BADGE_1, (1065, 271))
            if not burning:
                focus(image, 2)
            obs = read(image)
            self.assertIs(obs["soulburn"], burning)
            self.assertEqual(vision.approved_position(image, obs, "charlotte"), (1147, 395))
            for fault in ("wrong", "twin", "other_pose", "hidden", "shift", "body", "upper",
                          "middle", "front", "skill", "adjacent", "badge"):
                with self.subTest(fault=fault, burning=burning):
                    changed = image.copy()
                    if fault == "wrong":
                        place(changed, hud.LEAD_PSYCHE, (1121, 322))
                    elif fault == "twin":
                        place(changed, hud.CHARLOTTE_DUEL, (1010, 325))
                    elif fault == "other_pose":
                        place(changed, hud.CHARLOTTE_FACE, (903, 420))
                    elif fault == "hidden":
                        changed[319:350, 1120:1168] = 0
                    elif fault == "shift":
                        place(changed, hud.CHARLOTTE_DUEL, (1114, 322))
                    elif fault == "body":
                        changed[376:435, 1113:1184] = 0
                    elif fault in ("upper", "middle", "front"):
                        asset = getattr(hud, "VACANT_" + fault.upper())
                        x, y, r, b = vision._button(asset).area
                        changed[y:b, x:r] = 25
                    elif fault == "skill":
                        changed[619:710, 1084:1165] = 0
                    elif fault == "adjacent":
                        changed[620:709, 980:1270] = 0
                        place(changed, hud.CAST_TORRENT, (97, 78))
                    else:
                        place(changed, hud.BADGE_2, (935, 350))
                    self.assertIsNone(read(changed)["target"])
                    self.assertIsNone(vision.approved_position(changed, obs, "charlotte"))

    def test_badge_identity_is_positional(self):
        for digit, marker in enumerate((hud.BADGE_1, hud.BADGE_2, hud.BADGE_3), 1):
            image = battle(hud.ACTOR_EDA, hud.TURN_1, hud.BAR_EDA)
            focus(image, 3)
            place(image, marker, (1065, 271))
            obs = read(image)
            self.assertEqual(obs["targets"]["charlotte"], [1147, 395])
            self.assertEqual(obs["evidence"]["badges"]["charlotte"]["digit"], digit)
            self.assertIs(obs["available"][2], False)
        place(image, hud.BADGE_3, (935, 350))
        self.assertNotEqual(read(image)["phase"], "manual")

    def test_magic_gauge_and_text_must_agree(self):
        image = battle(hud.ACTOR_PSYCHE, hud.TURN_4, hud.BAR_PSYCHE, hud.FULL_MAGIC)
        place(image, hud.BADGE_1, (1065, 271))
        focus(image, 1)
        image[695:700, 408:468] = [41, 104, 185]
        obs = read(image)
        self.assertEqual(obs["resource"]["mana"], 60)
        self.assertIs(obs["available"][2], False)
        image[695:700, 408:468] = [180, 180, 180]
        self.assertIsNone(read(image)["resource"]["mana"])

    def test_obscured_controls_and_manual_button_alone_do_not_authorize(self):
        image = battle(hud.ACTOR_EDA, hud.TURN_1, hud.BAR_EDA)
        self.assertEqual(read(image)["phase"], "transition")
        place(image, hud.BADGE_3, (1065, 271))
        focus(image, 1)
        focus(image, 3)
        self.assertEqual(read(image)["phase"], "transition")
        image[606:615, 976:1065] = 0
        self.assertEqual(read(image)["event"], "selected")
        image[10:81, 1005:1084] = 0
        self.assertFalse(read(image)["targets"])

    def test_enemy_caption_during_allied_turn_is_a_counter(self):
        image = battle(hud.ACTOR_EDA, hud.TURN_1)
        place(image, hud.CHARLOTTE_NAME, (91, 54))
        obs = read(image)
        self.assertEqual(
            (obs["phase"], obs["event"], obs["actor"]),
            ("transition", "counter", "charlotte"),
        )
        self.assertIsNone(obs["skill"])

    def test_only_combined_auto_markers_are_accepted(self):
        image = battle(hud.ACTOR_EDA, hud.TURN_1)
        for marker in (
            vision.AUTO_COMBAT_ENEMY_SELECT,
            vision.AUTO_COMBAT_SKILL_CLOSED,
        ):
            button = marker.data_buttons["share"]
            x, y, u, v = button.area
            image[y:v, x:u] = button.image
            if marker is vision.AUTO_COMBAT_ENEMY_SELECT:
                self.assertEqual(read(image)["phase"], "transition")
        self.assertEqual(read(image)["phase"], "auto")

    def test_missing_rank_or_chapter_is_not_a_match(self):
        for x, width in ((545, 27), (689, 15)):
            image = frame(hud.ARCHIVE_TITLE, hud.ARCHIVE_ALLIES, hud.ARCHIVE_ENEMIES)
            image[90:121, x : x + width] = image[90:121, x + width : x + width + 1]
            self.assertFalse(vision.verify_lineup(image))
            self.assertNotIn("lineup", read(image))

    def test_a_missing_rank_stroke_is_not_tier_three(self):
        image = frame(hud.ARCHIVE_TITLE, hud.ARCHIVE_ALLIES, hud.ARCHIVE_ENEMIES)
        image[102:108, 545:572] = 0
        self.assertFalse(vision.verify_lineup(image))
