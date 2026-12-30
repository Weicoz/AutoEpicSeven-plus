"""Synthetic observations from the two Dec 13 notes, not image recognition.

First run: errata v3 frames 16-64. Second: round2 frames 18-85 and input log.
Availability, no-burn flags, explicit cast correlation, point hit tests, retry
screens and relative playback time are simulations, not new pixel evidence.
"""
import unittest
from copy import deepcopy
from unittest.mock import patch

from tasks.tactical_archive.engine import LINEUP, STAGE, Engine, validate_job
from tests.support.offline import ControlledClock, record_action, record_frame


def step(actor, form, skill, target, burn=False, **kwargs):
    return dict(actor=actor, form=form, skill=skill, target=target, soulburn=burn, **kwargs)


TAMA = step("tamarinne", "base", 3, "tamarinne", require=["idol"])
BUFF = step("tamarinne", "idol", 2, "psyche")
EDA = step("eda", "base", 3, "charlotte")
PSYCHE = step("psyche", "base", 3, "psyche", require=["transcendent"])
LAIA = step("laia", "base", 2, "psyche")
FINISH = step("psyche", "transcendent", 2, "charlotte", True)


def job(*steps):
    return {"reviewed": True, "stage": STAGE, "lineup": deepcopy(LINEUP), "steps": deepcopy(list(steps))}


FIRST = job(TAMA, BUFF, EDA, PSYCHE, LAIA, BUFF, FINISH)
SECOND = job(EDA, PSYCHE, TAMA, BUFF, LAIA, BUFF, FINISH)

# Independently transcribed manual turns. Badge numbers are local to each
# selection. Points in run 1 are simulated. Run 2 uses the actual tap requests.
RUN_1 = [
    (1, "tamarinne", "base", 3, False, "tamarinne", 1, (305, 460)),
    (2, "tamarinne", "idol", 2, False, "psyche", 3, (140, 361)),
    (3, "eda", "base", 3, False, "charlotte", 3, (1150, 393)),
    (4, "psyche", "base", 3, False, "psyche", 2, (135, 362)),
    (5, "laia", "base", 2, False, "psyche", 4, (141, 357)),
    (8, "tamarinne", "idol", 2, False, "psyche", 2, (145, 370)),
    (9, "psyche", "transcendent", 2, True, "charlotte", 1, (1147, 399)),
]
RUN_2 = [
    (1, "eda", "base", 3, False, "charlotte", 3, (1146, 392)),
    (2, "psyche", "base", 3, False, "psyche", 3, (137, 366)),
    (3, "tamarinne", "base", 3, False, "tamarinne", 1, (301, 469)),
    (4, "tamarinne", "idol", 2, False, "psyche", 3, (139, 360)),
    (5, "laia", "base", 2, False, "psyche", 3, (139, 355)),
    (7, "tamarinne", "idol", 2, False, "psyche", 2, (138, 365)),
    (8, "psyche", "transcendent", 2, True, "charlotte", 2, (1149, 401)),
]


def frame(t, **values):
    f = {"t_ms": t, "battle_id": "A", "stage": STAGE, "lineup": deepcopy(LINEUP),
             "phase": "manual", "event": "ready", "turn": 1, "actor": "eda", "form": "base",
             "available": {3: True}, "soulburn": False, "skill": None, "target": None, "evidence": {}}
    f.update(values)
    record_frame(f"synthetic-archive:{t}:{f['event']}")
    return f


def selected(t=2, **values):
    return frame(t, **dict({"event": "selected", "skill": 3,
                                "targets": {"charlotte": (1140, 380)}}, **values))


def cast(t=3, **values):
    return frame(t, **dict({"event": "cast", "phase": "transition",
                                "skill": 3, "target": "charlotte"}, **values))


def result(t=10, event="victory", **values):
    return frame(t, **dict({"event": event, "phase": "result",
                                "evidence": {"result_confirmed": True}}, **values))


def retry(entry):
    return {"retry_entry": entry, "eligible": True, "same_stage": True, "free": True}


def engine(**kwargs):
    return Engine(job(EDA), battle_id="A", **kwargs)


def actions(run):
    return [a["action"] for a in run.actions]


class EngineTests(unittest.TestCase):
    def replay(self, plan, rows, interrupts):
        run = Engine(plan, battle_id="A")
        expected = []
        for i, (turn, actor, form, skill, burn, target, badge, point) in enumerate(rows):
            t = 1000 * turn
            # Include repeats, unrelated transition frames and counters. These
            # never mutate the observation stream in response to an action.
            common = {"turn": turn, "actor": actor, "form": form, "available": {skill: True},
                          "resource": {"mana": 60 if form == "base" else 0}}
            ready = frame(t, **common)
            request = record_action(run.feed(ready))
            self.assertEqual((actor, form, skill), (request["actor"], request["form"], request["skill"]))
            self.assertIsNone(run.feed(ready))
            self.assertIsNone(run.feed(dict(ready, t_ms=t + 1)))
            self.assertIsNone(run.feed(frame(t + 2, phase="transition", event="unknown")))
            chosen = dict(common, event="selected", skill=skill, badge=badge,
                          targets={target: point}, soulburn_available=burn)
            request = record_action(run.feed(frame(t + 3, **chosen)))
            expected.append("skill")
            if burn:
                expected.append("soulburn")
                self.assertEqual("soulburn", request["action"])
                self.assertIsNone(run.feed(frame(t + 4, **chosen)))
                request = record_action(run.feed(frame(t + 5, **chosen, soulburn=True)))
            expected.append("target")
            self.assertEqual((target, point), (request["target"], request["point"]))
            self.assertEqual(i, run.completed)
            self.assertIsNone(run.feed(frame(t + 6, **chosen, soulburn=burn)))
            ack = cast(t + 7, **common, skill=skill, target=target, soulburn=burn)
            self.assertIsNone(run.feed(ack))
            if actor in ("tamarinne", "psyche") and skill == 3:
                self.assertEqual(i, run.completed)
                effect = "idol" if actor == "tamarinne" else "transcendent"
                self.assertIsNone(run.feed(frame(t + 8, phase="transition", event="unknown",
                                                 effects_turn=turn, effects={effect: True})))
            self.assertIsNone(run.feed(dict(ack, t_ms=t + 9)))
            for j, (enemy_turn, enemy, counter) in enumerate(interrupts.get(turn, ())):
                moment = t + 10 + 2 * j
                self.assertIsNone(run.feed(frame(moment, phase="transition", event="cast",
                                                 turn=enemy_turn, actor=enemy)))
                self.assertIsNone(run.feed(frame(moment + 1, event="counter",
                                                 turn=enemy_turn, actor=counter)))
            self.assertEqual(i + 1, run.completed)
            self.assertEqual(expected, actions(run))
        run.feed(result(t + 100, turn=turn))
        self.assertEqual(("victory", "matched", 7, 15),
                         (run.outcome, run.reason, run.completed, len(run.actions)))

    def test_first_notes_turn_nine_two_counters(self):
        self.replay(FIRST, RUN_1, {5: [(6, "doris", "psyche"), (7, "ras", "psyche")]})

    def test_second_notes_turn_eight_two_counters(self):
        self.replay(SECOND, RUN_2, {1: [(1, "eda", "charlotte")], 5: [(6, "doris", "psyche")]})

    def test_reject_unreviewed_incomplete_or_unverified_job(self):
        for bad in [{}, dict(FIRST, reviewed=1), dict(FIRST, stage="cn"),
                    dict(FIRST, lineup={}), dict(FIRST, executable=False), job(),
                    job(dict(EDA, actor="unknown")), job(dict(EDA, skill=3.0)),
                    job(dict(TAMA, target=None)), job(dict(EDA, soulburn=None)),
                    job(dict(EDA, soulburn=1)), job(dict(EDA, soulburn=True)),
                    job(dict(EDA, target="psyche")), job(dict(EDA, require=[None])),
                    job(dict(EDA, t_ms=20), dict(LAIA, t_ms=10)), job(dict(EDA, x=100))]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_job(bad)
        plan = job(dict(EDA, turn=2, t_ms=10, evidence={}))
        run = Engine(plan, battle_id="A")
        plan["steps"][0]["skill"] = 1
        self.assertEqual(3, run.feed(frame(1))["skill"])

    def test_first_turn_mismatch_no_skill_or_default_retries(self):
        for mode in ("strict", "clear"):
            run = Engine(FIRST, battle_id="A", mode=mode)
            run.feed(frame(1, auto_available=True, **retry("pause")))
            self.assertEqual(("stopped", "actor_or_form", []), (run.outcome, run.deviation, run.actions))
        run = Engine(SECOND, battle_id="A")
        run.feed(frame(1, actor="tamarinne"))
        self.assertEqual([], run.actions)

    def test_bad_scope_unknown_and_interruption(self):
        for values in ({"stage": "cn"}, {"lineup": {}}, {"interrupt": True}):
            run = engine()
            run.feed(frame(1, **values))
            self.assertEqual(("stopped", []), (run.outcome, run.actions))
        run = engine(wait_ms=50)
        for t, values in enumerate([{"actor": None}, {"available": {}}, {"form": None},
                                    {"stage": None}, {"phase": "unknown"}, {"soulburn": None},
                                    {"battle_id": "old"}, {"actor": "ras"}, {"turn": True}]):
            run.feed(frame(t, **values))
        run.feed(frame(50))
        self.assertEqual(("timeout", []), (run.reason, run.actions))

    def test_duplicate_and_stale_stream_is_bounded(self):
        run = engine()
        run.feed(frame(1))
        for _ in range(32):
            run.feed(selected(1))
        self.assertEqual(("stale_stream", ["skill"]), (run.reason, actions(run)))

    def test_clock_only_frames_never_dispatch_or_reset_wait(self):
        clock = ControlledClock()
        with patch("tasks.tactical_archive.engine.monotonic", lambda: clock.now):
            for first, options, expected in [
                (frame(110), {}, "skill"),
                (frame(110, actor="laia", auto_available=True), {"mode": "clear", "allow_auto": True}, "auto"),
                (result(110, "defeat", **retry("retry")), {"max_attempts": 2}, "retry"),
            ]:
                run = engine(wait_ms=20, **options)
                run.advance_time(100)
                run.feed(first)
                for t in (111, 120, 129):
                    self.assertIsNone(run.advance_time(t))
                    self.assertIsNone(run.outcome)
                run.advance_time(130)
                run.feed(result(131))
                run.advance_time(140)
                self.assertEqual((run.reason, run.history[-1]["t_ms"]), ("timeout", 130))
                self.assertEqual((actions(run), run.confirmations, run.attempt), ([expected], [], 1))

    def test_clock_only_global_and_wall_limits(self):
        clock = ControlledClock()
        with patch("tasks.tactical_archive.engine.monotonic", lambda: clock.now):
            run = engine(timeout_ms=10, wait_ms=9)
            run.advance_time(50)
            run.feed(frame(58))
            run.advance_time(59)
            self.assertIsNone(run.outcome)
            run.advance_time(60)
            self.assertEqual((run.reason, actions(run)), ("timeout", ["skill"]))
            for limits in [{"timeout_ms": 1000}, {"wait_ms": 1000}]:
                run = engine(**limits)
                run.advance_time(0)
                clock.advance(0.5)
                run.advance_time(1)
                self.assertIsNone(run.outcome)
                clock.advance(0.5)
                run.advance_time(2)
                self.assertEqual((run.reason, run.history[-1]["t_ms"], run.actions), ("timeout", 2, []))

    def test_only_verified_result_wins_at_deadline(self):
        for last, expected in [
            (result(50), "victory"), (result(50, "defeat"), "defeat"),
            (result(50, evidence={}), "stopped"), (result(50, battle_id="old"), "stopped"),
        ]:
            run = engine(wait_ms=50)
            run.advance_time(0)
            run.advance_time(49)
            run.feed(last)
            self.assertEqual((run.outcome, run.actions), (expected, []))
        run = engine(wait_ms=50, max_attempts=2)
        run.advance_time(0)
        run.feed(result(50, "defeat", **retry("retry")))
        self.assertEqual((run.reason, run.actions), ("timeout", []))

    def test_unverified_selection_and_unselectable_target(self):
        run = engine()
        run.feed(frame(1))
        for i, xy in enumerate([None, (0, 0), (132, 380), (1140, 720), (False, 380), "3"]):
            run.feed(selected(2 + i, targets={"charlotte": xy}))
        run.feed(selected(9, targets={"ras": (1140, 380)}, badge=3))
        run.feed(selected(10, soulburn=None))
        run.feed(selected(11, skill=None))
        self.assertEqual(["skill"], actions(run))
        run.feed(selected(12, skill=2))
        self.assertEqual(("wrong_selection", ["skill"]), (run.reason, actions(run)))

    def test_cast_requires_matching_manual_turn_and_all_fields(self):
        run = engine()
        run.feed(frame(1))
        run.feed(selected())
        for t, values in enumerate([{"skill": 1}, {"actor": "laia"}, {"turn": 2},
                                    {"form": None}, {"soulburn": None},
                                    {"target": None}, {"event": "counter"}], 3):
            run.feed(cast(t, **values))
            self.assertEqual(0, run.completed)
        run.feed(frame(12, turn=2))
        self.assertEqual(("unconfirmed_action", ["skill", "target"]), (run.reason, actions(run)))

    def test_cast_ownership_after_delivery(self):
        banner = cast(3, evidence={"caption": "CAST_TRY", "current": "eda"})

        def create(failure):
            def deliver(action):
                # A request logged just before the callback is still in flight.
                self.assertFalse(run.owns_cast(banner))
                return action["action"] != failure

            run = engine(armed=True, guard=lambda *_: True, dispatch=deliver)
            return run

        for failure in ("skill", "target", None):
            run = create(failure)
            run.feed(frame(1))
            run.feed(selected())
            self.assertEqual(run._turn, 0 if failure == "skill" else 1)
            self.assertEqual(run.owns_cast(banner), not failure)
            run.feed(banner)
            self.assertEqual(len(run.confirmations), int(not failure))
            if failure:
                run.feed(result())
                self.assertEqual(run.reason, "dispatch_failed")
                continue
            self.assertFalse(run.owns_cast(banner))
            self.assertTrue(run.owns_cast(dict(banner, t_ms=4)))
            for key, value in (("battle_id", "foreign"), ("actor", "laia"), ("form", "idol"),
                               ("skill", 2), ("turn", 2), ("skill", True)):
                self.assertFalse(run.owns_cast(dict(banner, t_ms=5, **{key: value})))
            run.actions[-1]["attempt"] += 1
            self.assertFalse(run.owns_cast(dict(banner, t_ms=6)))

    def test_correlate_caption_only_after_current_target_request(self):
        receipt = {"caption": "CAST_TRY", "current": "eda"}
        run = engine()
        run.feed(frame(1))
        run.feed(cast(2, evidence=receipt))
        self.assertEqual(0, run.completed)
        run.feed(selected(3))
        run.feed(cast(4, target=None, soulburn=None, evidence={"caption": "CAST_TRY"}))
        self.assertEqual(0, run.completed)
        run.feed(cast(5, target=None, soulburn=None, evidence=receipt))
        self.assertEqual(1, run.completed)
        self.assertEqual(3, run.confirmations[0]["target_request"]["t_ms"])
        self.assertIsNone(run.confirmations[0]["target_hit"])
        self.assertIsNone(run.confirmations[0]["gross_soul_cost"])
        for conflict in ({"target": "ras"}, {"soulburn": 0}, {"soulburn": True},
                         {"soulburn": None, "change": {"conflict": True}}):
            run = engine()
            run.feed(frame(1))
            run.feed(selected())
            run.feed(cast(3, evidence=receipt, **conflict))
            self.assertEqual(("cast_conflict", 0), (run.reason, run.completed))

    def test_unavailable_resource_and_form_deviations(self):
        for plan, values, reason in [
            (job(PSYCHE), {"actor": "psyche", "resource": {"mana": 59}}, "insufficient_mana"),
            (job(BUFF), {"actor": "tamarinne"}, "actor_or_form"),
            (job(EDA), {"available": {3: False}}, "skill_unavailable"),
            (job(EDA), {"alive": {"charlotte": False}}, "dead_target"),
        ]:
            run = Engine(plan, battle_id="A")
            run.feed(frame(1, **values))
            self.assertEqual((reason, []), (run.deviation, run.actions))

    def test_burn_requires_new_selected_target_and_confirmation(self):
        run = Engine(job(FINISH), battle_id="A")
        who = {"actor": "psyche", "form": "transcendent", "available": {2: True}}
        run.feed(frame(1, **who))
        run.feed(selected(2, **who, skill=2, soulburn_available=True))
        run.feed(selected(3, **who, skill=2, soulburn=None))
        run.feed(selected(4, **who, skill=2, soulburn=True, targets={}))
        self.assertEqual(["skill", "soulburn"], actions(run))
        run.feed(selected(5, **who, skill=2, soulburn=True, targets={"charlotte": [1147, 394]}))
        self.assertEqual((1147, 394), run.actions[-1]["point"])
        run = Engine(job(FINISH), battle_id="A")
        run.feed(frame(1, **who))
        run.feed(selected(2, **who, skill=2, soulburn_available=False))
        self.assertEqual(("insufficient_souls", ["skill"]), (run.deviation, actions(run)))

    def test_effect_needs_attribution_and_manual_control_before_diverting(self):
        run = Engine(job(dict(EDA, require=["silenced"])), battle_id="A", mode="clear", allow_auto=True)
        run.feed(frame(1))
        run.feed(selected())
        run.feed(cast(effects_turn=2, effects={"silenced": True}))
        run.feed(frame(4, turn=2, effects_turn=1, effects={"silenced": None}))
        self.assertEqual("effects", run.state)
        run.feed(frame(5, phase="transition", effects_turn=1, effects={"silenced": False}))
        self.assertEqual(("missing_effect", 0, ["skill", "target"]),
                         (run.deviation, run.completed, actions(run)))
        run.feed(frame(6, turn=2, auto_available=True))
        self.assertEqual(["skill", "target", "auto"], actions(run))

    def test_strict_restart_requires_each_gate_and_new_verified_battle(self):
        run = engine(max_attempts=2)
        run.feed(frame(1, actor="laia", **retry("pause")))
        run.feed(frame(2, phase="paused", **retry("restart")))
        run.feed(frame(3, phase="confirm", **retry("confirm")))
        run.feed(frame(4, phase="confirm", **retry("confirm")))
        run.feed(frame(5, new_battle=True))
        run.feed(frame(6, battle_id="B"))
        run.feed(frame(7, battle_id="B", new_battle=True, turn=2))
        self.assertEqual((1, ["pause", "restart", "confirm"]), (run.attempt, actions(run)))
        run.feed(frame(8, battle_id="B", new_battle=True))
        run.feed(result(9))
        self.assertEqual((2, "skill", None), (run.attempt, actions(run)[-1], run.outcome))
        run.feed(result(10, "defeat", battle_id="B", **retry("retry")))
        self.assertEqual(("defeat", "budget_exhausted", 4), (run.outcome, run.reason, len(run.actions)))

    def test_no_paid_unverified_or_wrong_stage_retry(self):
        for gate in ("same_stage", "free", "eligible", "retry_entry"):
            for bad in (False, None, 1):
                run = engine(max_attempts=2)
                run.feed(result(1, "defeat", **dict(retry("retry"), **{gate: bad})))
                self.assertEqual(("retry_not_verified", []), (run.reason, run.actions))
        run = engine(max_attempts=2)
        run.feed(frame(1, actor="laia", **retry("pause")))
        run.feed(frame(2, phase="paused", **dict(retry("restart"), free=None)))
        self.assertEqual(("retry_not_verified", ["pause"]), (run.reason, actions(run)))

    def test_armed_diversion_requires_free_stage_at_dispatch(self):
        for mode in ("strict", "clear"):
            for gate in ("same_stage", "eligible", "free", None):
                seen = []
                run = engine(mode=mode, allow_auto=mode == "clear", max_attempts=2,
                             armed=True, guard=lambda f, a: True,
                             dispatch=lambda action: seen.append(action["action"]) is None)
                scope = retry("pause")
                if gate:
                    scope.pop(gate)
                run.feed(frame(1, actor="laia", auto_available=True, **scope))
                if gate:
                    self.assertEqual([], seen)
                    self.assertEqual("retry_not_verified" if mode == "strict" else "auto_not_verified", run.reason)
                elif mode == "strict":
                    run.feed(frame(2, phase="paused", **dict(retry("restart"), free=False)))
                    self.assertEqual(["pause"], seen)
                    self.assertEqual("retry_not_verified", run.reason)
                else:
                    self.assertEqual(["auto"], seen)
                    self.assertEqual("auto_sent", run.state)

    def test_auto_one_request_confirmation_then_limited_retry(self):
        run = engine(mode="clear", max_attempts=2, allow_auto=True)
        for t in (1, 2, 3):
            run.feed(frame(t, actor="laia", auto_available=True))
        run.feed(frame(4, phase="auto", auto_enabled=None))
        self.assertEqual(("auto_sent", ["auto"]), (run.state, actions(run)))
        run.feed(frame(5, phase="auto", auto_enabled=True))
        self.assertEqual("auto", run.state)
        run.feed(result(6, "defeat", **retry("retry")))
        run.feed(result(7, "defeat", **retry("retry")))
        run.feed(frame(8, battle_id="B", new_battle=True))
        self.assertEqual(["auto", "retry", "skill"], actions(run))
        self.assertIsNone(run.deviation)

    def test_auto_forbidden_or_unconfirmed(self):
        for allowed, available in [(True, False), (False, True), (True, None)]:
            run = engine(mode="clear", allow_auto=allowed)
            run.feed(frame(1, actor="laia", auto_available=available))
            self.assertEqual(("auto_not_authorized", []), (run.reason, run.actions))
        run = engine(mode="clear", allow_auto=True, wait_ms=10)
        run.feed(frame(1, actor="laia", auto_available=True))
        run.feed(frame(11, actor="laia", auto_available=True))
        self.assertEqual(("timeout", ["auto"]), (run.reason, actions(run)))

    def test_result_requires_context_and_confirmed_victory_always_stops(self):
        run = engine(max_attempts=2)
        run.feed(result(1, evidence={}))
        run.feed(result(2, "defeat", battle_id="other", **retry("retry")))
        run.feed(result(3, phase="manual"))
        self.assertIsNone(run.outcome)
        run.feed(frame(4, actor="laia", **retry("pause")))
        run.feed(result(5, **retry("restart")))
        run.feed(result(6, "defeat", **retry("retry")))
        self.assertEqual(("victory", "off_axis", ["pause"]), (run.outcome, run.reason, actions(run)))

    def test_total_budget_survives_new_attempt(self):
        run = engine(max_attempts=2, timeout_ms=10)
        run.feed(result(1, "defeat", **retry("retry")))
        run.feed(frame(10, battle_id="B", new_battle=True))
        run.feed(selected(11, battle_id="B"))
        self.assertEqual(("timeout", ["retry", "skill"]), (run.reason, actions(run)))

    def test_live_is_opt_in_with_fail_closed_guard_and_no_action_retries(self):
        seen = []
        run = engine(dispatch=seen.append)
        run.feed(frame(1))
        self.assertEqual([], seen)
        with self.assertRaises(ValueError):
            engine(armed=True, dispatch=seen.append)
        for gate, reason in [(False, "guard_denied"), (True, "dispatch_failed")]:
            run = engine(armed=True, guard=lambda f, a, allowed=gate: allowed, dispatch=seen.append)
            run.feed(frame(1))
            run.feed(frame(2))
            self.assertEqual(reason, run.reason)
        self.assertEqual(1, len(seen))

    def test_adapter_receipt_is_not_a_cast(self):
        seen = []

        def dispatch(action):
            seen.append(action["action"])
            return True

        run = engine(armed=True, guard=lambda f, a: f["t_ms"] == a["t_ms"], dispatch=dispatch)
        run.feed(frame(1))
        run.feed(selected())
        self.assertEqual((["skill", "target"], 0), (seen, run.completed))
        run.stop()
        run.feed(cast())
        self.assertEqual(("cancelled", 0), (run.reason, run.completed))

    def test_dispatch_error_may_have_sent_the_action(self):
        def uncertain(action):
            raise TimeoutError

        run = engine(armed=True, guard=lambda f, a: True, dispatch=uncertain)
        run.feed(frame(1))
        run.feed(frame(2))
        self.assertEqual(("dispatch_failed", ["skill"]), (run.reason, actions(run)))

    def test_unexpected_auto_or_unconfirmed_manual_never_toggles(self):
        run = engine(mode="clear", allow_auto=True)
        run.feed(frame(1, actor="laia", available=None, auto_available=True))
        run.feed(frame(2, actor="laia", soulburn=None, auto_available=True))
        run.feed(frame(3, actor="laia", auto_enabled=True, auto_available=True))
        self.assertEqual(("unexpected_auto", []), (run.reason, run.actions))
