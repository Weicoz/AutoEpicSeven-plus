"""Single-battle adapter. No scheduler, device construction or start/retry UI.

Call feed with fresh 1280 x 720 RGB content, beginning on the matchup page.
The host must verify Asian server and language independently. A live guard
must also verify foreground, binding, consent, input ownership and frame age.
The dispatch callback receives an action with a content-space point; it must
transform it exactly once, send synchronously and return True on delivery.
"""

from copy import deepcopy

import numpy as np

from tasks.tactical_archive import vision
from tasks.tactical_archive.changes import Changes
from tasks.tactical_archive.engine import LINEUP, STAGE, Engine


def validate_effects(steps):
    """Only accept required effects that this pixel adapter can observe in time."""
    supported = {("tamarinne", "base", 3): "idol", ("psyche", "base", 3): "mana_zero"}
    for step in steps:
        key = step["actor"], step["form"], step["skill"]
        if any(effect != supported.get(key) for effect in step.get("require", [])):
            raise ValueError("Unsupported required effect for this skill")


class TacticalArchive:
    def __init__(
        self,
        job=None,
        *,
        mode="strict",
        allow_auto=False,
        max_gap_ms=1500,
        armed=False,
        guard=None,
        dispatch=None,
    ):
        self.profile = deepcopy(vision.DEFAULT_PROFILE)
        if self.profile["stage"] != STAGE or self.profile["lineup"] != LINEUP:
            raise ValueError("Incompatible chapter profile")
        if type(max_gap_ms) is not int or max_gap_ms <= 0:
            raise ValueError("Invalid frame interval")
        if type(armed) is not bool or (
            armed and (job is None or not callable(guard) or not callable(dispatch) or allow_auto)
        ):
            raise ValueError("Live mode requires a job, guard and dispatch, without auto")
        self.max_gap_ms = max_gap_ms
        self.matchup = None
        self.first_error = None
        self._time = None
        self._previous_time = None
        self._unseen_since = None
        self._last_return_ns = None
        self._prior_return_ns = None
        self._unseen_ns = None
        self._in_battle = False
        self._entry_ack = False
        self._enemy_turn = self._enemy_ns = self._enemy_actor = None
        self._incoming = None
        self.enemy_waits = []
        self._selection_wait = None
        self._burn_options = None
        self._enemy_views = vision.SceneHistory()
        self._control_views = vision.SceneHistory()
        self._finish_views = vision.SceneHistory()
        self._enemy_proof = []
        self._job = deepcopy(job)
        self._loading = False
        self._banner = None
        self._banner_ns = None
        self._delta_receipt = None
        self._views = vision.SceneHistory()
        self._last_pixels = self._last_fields = None
        self._landmark = 0
        self._hud_restored = False
        self._return_turn = None
        self._wait_evidence = []
        self._turn = 0
        self._changes = Changes()
        self._guard = guard
        self._dispatch = dispatch if armed else None
        self.engine = (
            None
            if job is None
            else Engine(
                job,
                battle_id="single",
                mode=mode,
                allow_auto=allow_auto,
                armed=armed,
                guard=self._authorize,
                dispatch=self._send,
            )
        )
        if self.engine:
            validate_effects(job["steps"])
            self._order = tuple((s["actor"], s["form"]) for s in job["steps"])

    def _resolve(self, action):
        name = action["action"]
        if name == "skill":
            point = self.profile["skills"][action["skill"] - 1]
        elif name == "soulburn":
            point = self.profile["burn"]
        elif name == "target":
            point = action["point"]
            x, y, u, v = self.profile["areas"][action["target"]]
            if not (x <= point[0] < u and y <= point[1] < v):
                raise ValueError("Target outside its verified slot")
        else:
            raise ValueError("Unverified control")
        return dict(action, point=tuple(point))

    def _authorize(self, observation, action):
        return self.matchup is not None and self._guard(observation, self._resolve(action)) is True

    def _send(self, action):
        return self._dispatch(self._resolve(action))

    def stop(self, reason="cancelled"):
        if self.engine and not self.engine.outcome:
            self.engine.stop(reason)

    def preflight(self, image):
        """Optional separate matchup image from the same recording session."""
        if self._time is not None or self.matchup is not None or not vision.verify_lineup(image):
            self.stop("wrong_matchup")
            raise ValueError("Unverified or late matchup")
        self.matchup = {"source": "separate"}
        self.profile["battle_id"] = "single"

    def note_time(self, t_ms, *, return_ns=None):
        """Check continuity before recognition, without preempting a result at the deadline."""
        if type(t_ms) is not int or t_ms < 0:
            self.stop("invalid_timestamp")
            raise ValueError("Invalid timestamp")
        if self._time is not None:
            if t_ms < self._time:
                self.stop("time_reversal")
            elif t_ms - self._time > self.max_gap_ms:
                self.stop("time_gap")
        if self._unseen_since is not None and t_ms - self._unseen_since > self.max_gap_ms:
            self.stop("control_gap")
        if return_ns is not None:
            if self._unseen_ns is not None and return_ns - self._unseen_ns > self.max_gap_ms * 1_000_000:
                self.stop("control_gap")
            self._prior_return_ns, self._last_return_ns = self._last_return_ns, return_ns
        if self._time != t_ms:
            self._previous_time = self._time
        self._time = t_ms

    def feed(self, image, *, t_ms, return_ns=None):
        self.note_time(t_ms, return_ns=return_ns)
        obs = vision.observe(image, profile=self.profile, t_ms=t_ms)
        if self._dispatch and self._entry_ack and not self.engine.outcome:
            # The host has checked this sample's authority, scope, foreground
            # and ordering, and note_time has charged it to the original gap.
            # As in video playback, an adjacent copy only advances time. In
            # particular, re-running Changes on the same zero gauge would
            # consume the already confirmed delta as an unrelated transition.
            # Snapshot pixels (capture buffers can be reused) and require
            # unchanged raw observations as well. Never skip a new conflict.
            fields = {k: v for k, v in obs.items() if k != "t_ms"}
            if (isinstance(image, np.ndarray) and self._last_pixels is not None
                    and image.dtype == self._last_pixels.dtype and np.array_equal(image, self._last_pixels)
                    and fields == self._last_fields):
                self.engine.advance_time(t_ms)
                return obs
            self._last_pixels = image.copy() if isinstance(image, np.ndarray) else None
            self._last_fields = deepcopy(fields)
            obs = self._views.mark(image, obs)
        return self._consume(self._changes.observe(obs, t_ms), image)

    def next_manual_turn(self, previous):
        """Only a contiguous witnessed chain can extend the last confirmed turn."""
        return max(previous, self._enemy_turn or 0) + 1

    def _check_intervening_turn(self, image, obs, now):
        run = self.engine
        if (run.state != "ready" or not run.confirmations or run.completed != len(run.confirmations)
                or run.completed == len(self._order)):
            return
        previous = run.confirmations[-1]["turn"]
        turn = obs["turn"]
        waiting = self._enemy_turn is not None and self._enemy_turn > previous
        if not waiting and not self._incoming and (turn is None or turn <= previous or obs["phase"] == "result"):
            return
        anchor = self._enemy_ns if waiting else self._evidence_time()
        if self._incoming:
            pending_turn, pending_actor, anchor = self._incoming
            if turn != pending_turn:
                return self.stop("unverified_intervening_turn")
        else:
            pending_actor = None
        if (image is None or type(now) is not int or type(turn) is not int or type(anchor) is not int
                or obs.get("battle_id") != run.battle_id or not 0 < now - anchor <= self.max_gap_ms * 1_000_000):
            return self.stop("enemy_gap")
        expected = self.next_manual_turn(previous)
        e = obs["evidence"]
        actor = e.get("current")
        if pending_actor and actor != pending_actor:
            return self.stop("enemy_changed")
        if obs["event"] == "ready" and obs["phase"] == "manual":
            if turn != expected or actor != obs["actor"]:
                return self.stop("guard_denied")
            self._incoming = None
            return
        if turn != expected and not (waiting and turn == self._enemy_turn):
            return self.stop("unverified_intervening_turn")
        if turn == self._enemy_turn and actor != self._enemy_actor:
            return self.stop("enemy_changed")
        if actor in LINEUP["allies"]:
            # Badges or the bar can arrive before complete manual control.
            # Only the same actor's ready frame may resolve this exact turn.
            if (obs["phase"] != "transition" or obs["event"] != "unknown"
                    or e["actor_score"] < 0.78 or abs(e["actor_offset"]) > 3
                    or min(e["leads"]) < 0.8 or e["versus"] < 0.78):
                return self.stop("unverified_intervening_turn")
            self._incoming = (turn, actor, anchor)
            return
        if not vision.turn_transition(image, obs):
            return self.stop("unverified_intervening_turn")
        # A changed digit or counter caption alone is not another actor proof.
        if (obs.get("repeated_scene") or not vision.enemy_name_visible(obs)
                or not self._enemy_views.distinct(actor, image)):
            # A partial name, turn digit or counter is never a time credit.
            if turn == expected:
                self._incoming = (turn, actor, anchor)
            return
        self._incoming = None
        self._enemy_ns = now
        self._enemy_proof.append({"turn": turn, "actor": actor, "return_ns": now,
                                  "since_ns": now - anchor, "alternate": e["leads"][0] < 0.8})
        if turn == self._enemy_turn:
            return
        self._enemy_actor, self._enemy_turn = actor, turn
        self.enemy_waits.append(dict(turn=turn, t_ms=obs["t_ms"], after=previous))

    def confirm_entry(self, source_ns):
        """Host verified external delivery between this matchup and the next sample."""
        if (not self._dispatch or self._entry_ack or self._in_battle or self.engine.actions
                or self.engine.state != "ready" or type(source_ns) is not int
                or self._last_return_ns != source_ns or not self.matchup
                or self.matchup["source"] != "video"):
            self.stop("invalid_entry")
            return False
        self._entry_ack = True
        return True

    def rehearse(self, obs, *, entry_ack=False, image=None):
        """Share an observation between offline planners, never an input sender."""
        if self._dispatch is not None:
            raise ValueError("Offline observations only")
        self.note_time(obs["t_ms"])
        if entry_ack:
            if self._in_battle or self._entry_ack or not self.matchup or self.matchup["source"] != "video":
                self.stop("invalid_entry")
            else:
                self._entry_ack = True
        return self._consume(dict(obs), image)

    def _bound_control(self, image, obs):
        """One eligibility check for receipt-bound planning. Host still rechecks at dispatch."""
        run = self.engine
        pending = self._selection_wait
        if pending and (obs["phase"] != "manual" or obs["event"] != "selected"):
            return self.stop("selection_changed")
        if obs["phase"] != "manual" or run.completed >= len(self._order):
            return
        step = self._job["steps"][run.completed]
        if run.state in ("ready", "effects") and obs["event"] == "ready":
            # Engine can confirm an effect and request a skill on this very
            # frame. Validate the new control before either transition.
            if run.state == "effects":
                receipt = run.confirmations[-1]
                if (obs["evidence"].get("current") != obs["actor"]
                        or obs.get("battle_id") != run.battle_id or obs.get("stage") != STAGE
                        or obs.get("lineup") != LINEUP or not obs.get("targets")
                        or obs.get("skill") is not None or obs.get("soulburn") is not False
                        or type(obs["turn"]) is not int or obs["turn"] != receipt["turn"] + 1):
                    return self.stop("unconfirmed_effect")
            if not vision.matches_full_bar(obs):
                return self.stop("guard_denied")
            return
        if run.state not in ("selected", "burn") or obs["event"] != "selected":
            return
        if not all(obs.get(k) == step[k] for k in ("actor", "form", "skill")):
            if pending:
                self.stop("selection_changed")
            return  # Engine reports a different skill or actor.
        burning = run.state == "burn"
        options = frozenset(obs["targets"])
        if burning and options != self._burn_options:
            return self.stop("guard_denied")
        if burning and obs["soulburn"] is False:
            return  # Engine is waiting for the burn acknowledgement.
        skill = run.actions[-2 if burning else -1]
        if (image is None or obs.get("battle_id") != run.battle_id
                or obs["turn"] != self._turn or skill["action"] != "skill"
                or skill["step"] != run.completed + 1 or obs["soulburn"] is not burning
                or obs["available"].get(step["skill"]) is not True):
            return self.stop("guard_denied")
        badges = obs["evidence"].get("badges", {})
        key = (run.completed, obs["turn"], frozenset((k, v["digit"]) for k, v in badges.items()))
        if pending and key != pending:
            return self.stop("selection_changed")
        if step["target"] not in options:
            return self.stop("missing_selection")
        if (step["soulburn"] and not burning and obs.get("soulburn_available") is None
                and vision.matches_full_bar(obs)):
            return self._wait_selection(key, obs)
        why = []
        point = vision.approved_position(image, obs, step["target"], reasons=why,
                                         job=self._job, step_index=run.completed)
        if point is None:
            if (why == ["face_score"] and not step["soulburn"] and not burning
                    and options == frozenset(LINEUP["enemies"])):
                return self._wait_selection(key, obs)
            return self.stop("guard_denied")
        self._selection_wait = None
        if step["soulburn"] and not burning:
            self._burn_options = options

    def _wait_selection(self, key, obs):
        if self._prior_return_ns is None:
            return self.stop("guard_denied")
        if not self._selection_wait:
            self._selection_wait = key
            self._start_gap(obs["t_ms"])
        self.engine.advance_time(obs["t_ms"])

    def _evidence_time(self):
        return self._unseen_ns if self._unseen_ns is not None else self._prior_return_ns

    def _start_gap(self, now):
        """Changing the kind of missing evidence cannot change its origin."""
        if self._unseen_since is None:
            self._unseen_since = self._previous_time if self._previous_time is not None else now
            self._unseen_ns = self._prior_return_ns

    def _witness(self, now):
        self._unseen_since = now
        self._unseen_ns = self._last_return_ns

    def _field_motion(self, image):
        """Remember both sides before AND after confirmation, even on non-crediting frames."""
        if image is None:
            return False
        prior = self._finish_views.count
        left = self._finish_views.distinct("left", image[100:590, 100:640])
        right = self._finish_views.distinct("right", image[100:590, 640:1180])
        return prior > 0 and left and right

    def _continuous_view(self, image, obs, motion):
        """Only visible, fresh controls or a witnessed same-turn scene can end a gap."""
        run = self.engine
        e = obs["evidence"]
        if (image is None or obs.get("battle_id") != run.battle_id or obs.get("stage") != STAGE
                or obs.get("lineup") != LINEUP or obs["turn"] != self._turn):
            return False
        if obs["event"] == "ready" and run.state == "selected":
            skill = run.actions[-1]
            return (obs["phase"] == "manual" and e.get("current") == obs["actor"] == skill["actor"]
                    and obs["form"] == skill["form"] and vision.matches_full_bar(obs)
                    and self._control_views.distinct(self._turn, image))
        if obs["phase"] != "transition":
            return False
        if obs["event"] == "cast":
            return (run.state in ("cast", "ready", "effects") and not obs.get("repeated_scene")
                    and e.get("current") == obs["actor"]
                    and e.get("bar_absent") is True and e.get("caption") is not None)
        if run.state not in ("ready", "effects") or not run.confirmations:
            return False
        if obs["event"] == "counter":
            # The counter banner covers one lead. It can show continuing
            # motion on the confirmed ally's turn, never a new turn or cast.
            return (not obs.get("repeated_scene") and e.get("bar_absent") is True
                    and run.confirmations[-1]["turn"] == self._turn
                    and e.get("current") == run.actions[-2].get("actor")
                    and e.get("actor_score", 0) >= 0.78 and abs(e["actor_offset"]) <= 3
                    and e.get("counter_name_score", 0) >= 0.74)
        if not vision.turn_transition(image, obs):
            return False
        # A transition carries no new control. A name from another hand
        # cannot extend this one's clock, even with the same turn digit.
        # Bind to the confirmed step rather than a relative action index:
        # a soulburn adds an extra request between the skill and target.
        receipt = run.confirmations[-1]
        actor, form = self._order[receipt["step"] - 1]
        if (receipt["turn"] != self._turn or receipt["target_request"] != run.actions[-1]
                or e.get("current") not in (None, actor) or obs.get("actor") not in (None, actor)
                or obs.get("form") not in (None, form)):
            return False
        if run.completed == len(self._order):
            # The actors' names disappear during the last animation. Check
            # independent motion on BOTH sides of the battlefield, excluding
            # the turn label, banners and controls. Never use this to act.
            return motion
        return (e.get("current") == actor and e.get("bar_absent") is True
                and not obs.get("repeated_scene") and not obs.get("repeated_field"))

    def _same_closed_reading(self, obs):
        """A noisy copy of the last confirmed meter cannot change ownership."""
        run = self.engine
        if (not (self._delta_receipt or self._banner) or not obs.get("same_reading")
                or not obs.get("repeated_scene") or not obs.get("repeated_field")
                or run.state != "ready" or not run.confirmations or not run.actions):
            return False
        receipt = run.confirmations[-1]
        e = obs["evidence"]
        actor, _ = self._order[receipt["step"] - 1]
        return (
            receipt["attempt"] == run.attempt and receipt["target_request"] == run.actions[-1]
            and (self._delta_receipt is None or self._delta_receipt == receipt)
            and obs.get("battle_id") == run.battle_id and obs.get("stage") == STAGE
            and obs.get("lineup") == LINEUP and obs["turn"] == receipt["turn"] == self._turn
            and obs["phase"] == "transition" and obs["event"] == "unknown"
            and e.get("current") == actor and e.get("bar_absent") is True
            and len(e.get("leads") or []) == 2 and min(e["leads"]) >= 0.8 and e.get("versus", 0) >= 0.78
            and not obs.get("available") and not obs.get("targets") and not obs.get("change")
            and all(obs.get(k) is None for k in ("actor", "skill", "form", "target", "soulburn"))
            and e.get("caption") is None and e.get("focus") is None and not e.get("badges")
            and e.get("cancel", 1) < 0.8
        )

    def _matches_banner(self, obs, banner, *, already_linked=False):
        """Bind a visible title to this exact hand, before or after its cutaway."""
        run = self.engine
        if not run.confirmations or len(run.actions) < 2:
            return False
        receipt = run.confirmations[-1]
        skill, target = run.actions[-2:]
        evidence = obs["evidence"]
        caption, turn, actor = banner
        after_delta = self._delta_receipt is not None
        return (
            obs["phase"] == "transition" and obs["event"] == "cast"
            and type(obs["turn"]) is int and obs["turn"] == turn == receipt["turn"]
            and evidence.get("caption") == caption
            and (receipt == self._delta_receipt if after_delta else caption == receipt["caption"])
            and obs["actor"] == actor == evidence.get("current") == skill.get("actor")
            and obs["form"] == skill.get("form") and obs["skill"] == skill.get("skill")
            and skill["action"] == "skill" and target["action"] == "target"
            and target == receipt["target_request"] and target["battle_id"] == run.battle_id
            and skill["step"] == target["step"] == receipt["step"]
            and skill["attempt"] == target["attempt"] == receipt["attempt"] == run.attempt
            and skill["t_ms"] < target["t_ms"] < receipt["t_ms"] < obs["t_ms"]
            and evidence.get("bar_absent") is True and not obs.get("available")
            and evidence.get("focus") is None and not evidence.get("badges") and evidence.get("cancel", 1) < 0.8
            and not obs.get("targets") and obs.get("target") is None and obs.get("soulburn") is None
            and not obs.get("change", {}).get("conflict")
            and len(evidence.get("leads") or []) == 2
            and (already_linked or self._hud_restored or not obs.get("repeated_scene"))
        )

    def _observe_late_title(self, obs):
        """Only the first fresh, matching title may associate the next landmark.

        A resource-only confirmation already advanced the hand. Do not
        replay it, reset either clock or allow an intervening actor to
        leave the previous receipt available for a later title.
        """
        run = self.engine
        e = obs["evidence"]
        candidate = (e.get("caption"), obs["turn"], e.get("current"))
        # Check request conflicts before considering the visual link. During
        # the cutaway the order is reversed: the return guard owns first stop.
        if (run.owns_cast(obs, after_delta=True)
                and self._matches_banner(obs, candidate, already_linked=self._banner == candidate)
                and min(e["leads"]) >= 0.80 and e.get("versus", 0) >= 0.78
                and self._banner_ns is not None
                and 0 < self._last_return_ns - self._banner_ns <= self.max_gap_ms * 1_000_000):
            self._banner = candidate
        else:
            self._delta_receipt = self._banner = None
        run.advance_time(obs["t_ms"])

    def _cinematic_wait(self, obs, *, effect_only=False):
        """A fresh artwork match can bridge a confirmed cast, never issue input.

        Only a receipt-bound session may use these landmarks. Keep the
        last positive time through blank and duplicate frames until the same
        turn and both leads reappear. No engine progress is credited here.
        """
        run = self.engine
        evidence = obs["evidence"]
        scene = evidence.get("cinematic")
        if not self._entry_ack or self._last_return_ns is None:
            return False
        if (self._delta_receipt is not None and (scene or self._landmark)
                and (not run.confirmations or run.confirmations[-1] != self._delta_receipt
                     or not run.actions or run.actions[-1] != self._delta_receipt["target_request"]
                     or self._delta_receipt["attempt"] != run.attempt
                     or self._delta_receipt["target_request"]["battle_id"] != run.battle_id)):
            self.stop("cinematic_conflict")
            return True
        if scene:
            if not self._banner or run.state not in ("ready", "effects"):
                self.stop("unconfirmed_cinematic")
                return True
            caption, turn, _ = self._banner
            if (not self._landmark and (self._banner_ns is None
                    or self._last_return_ns - self._banner_ns > self.max_gap_ms * 1_000_000)):
                self.stop("control_gap")
                return True
            if (scene["caption"] != caption or self._hud_restored
                    or obs["phase"] != "unknown" or obs["event"] != "unknown"
                    or obs.get("targets") or obs.get("skill") is not None):
                self.stop("cinematic_conflict")
                return True
            if scene["landmark"] < self._landmark:
                self.stop("cinematic_reversal")
                return True
            if scene["landmark"] > self._landmark:
                self._landmark = scene["landmark"]
                self._witness(obs["t_ms"])
                self._wait_evidence.append(dict(scene, t_ms=obs["t_ms"], turn=turn))
            run.advance_time(obs["t_ms"])
            return True
        if not self._landmark:
            return False
        caption, turn, actor = self._banner
        if obs["phase"] == "result":
            return False
        if obs["phase"] == "unknown":
            run.advance_time(obs["t_ms"])
            return True
        if (obs.get("battle_id") != run.battle_id or obs.get("stage") != STAGE
                or obs.get("lineup") != LINEUP or obs["turn"] not in (turn, turn + 1)
                or min(evidence.get("leads") or [0]) < 0.80 or evidence.get("versus", 0) < 0.78
                or (obs["event"] not in ("unknown", "ready") and not effect_only
                    and not (self._matches_banner(obs, self._banner)
                             and run.owns_cast(obs, after_delta=self._delta_receipt is not None)))):
            self.stop("cinematic_conflict")
            return True
        if obs["phase"] == "transition":
            if not self._hud_restored:
                if (obs["turn"] != turn or evidence.get("current") != actor
                        or evidence.get("bar_absent") is not True):
                    self.stop("unverified_return")
                    return True
                # A previously seen HUD is not a return witness. Keep the
                # landmark pending for a fresh view. A near-duplicate may
                # independently prove a newly readable required effect, but
                # disappearance of a reading, noise or a replayed zero cannot.
                # This exception neither grants extra time nor issues input.
                if ((obs.get("repeated_scene") or obs.get("repeated_field"))
                        and not (effect_only and obs.get("first_zero"))):
                    run.advance_time(obs["t_ms"])
                    return True
                self._hud_restored = True
                self._wait_evidence.append(dict(restored=caption, t_ms=obs["t_ms"], turn=turn))
            if ((self._return_turn is not None and obs["turn"] < self._return_turn)
                    or (obs["turn"] == turn and evidence.get("current") not in (actor, None))):
                self.stop("cinematic_conflict")
                return True
            self._return_turn = obs["turn"]
            if effect_only:
                # Process the measured effect at its own time, without
                # treating it as a fresh landmark or a repeated title.
                return False
            if (not obs.get("repeated_scene") and not obs.get("repeated_field")
                    and evidence.get("current") is not None
                    and evidence.get("bar_absent") is True
                    and (obs["turn"] == turn or self._expected_return(evidence["current"]))):
                self._witness(obs["t_ms"])
            run.advance_time(obs["t_ms"])
            return True
        if (not self._hud_restored or obs["phase"] != "manual" or obs["event"] != "ready"
                or obs["turn"] != turn + 1 or not obs["form"] or not obs["targets"]
                or evidence.get("current") != obs["actor"] or not obs.get("available")
                or not self._expected_return(obs["actor"], obs["form"])):
            self.stop("unverified_return")
            return True
        self._landmark = 0
        self._hud_restored = False
        self._return_turn = None
        self._banner = None
        self._delta_receipt = None
        return False

    def _expected_return(self, actor, form=None):
        # The form change is verified by the first actual ready frame. While
        # that effect is outstanding it still belongs to the preceding step.
        index = self.engine.completed + int(self.engine.state == "effects")
        return (index < len(self._order) and actor == self._order[index][0]
                and (form is None or form == self._order[index][1]))

    def _bound_result(self, obs):
        """A terminal HUD has no current actor. Keep the outstanding evidence deadline."""
        run = self.engine
        turn = obs["turn"]
        if (obs.get("battle_id") != run.battle_id or obs.get("stage") != STAGE
                or obs.get("lineup") != LINEUP or obs["evidence"].get("result_confirmed") is not True
                or obs["event"] not in ("victory", "defeat") or obs.get("repeated_scene")
                or type(turn) is not int or turn < max(1, self._turn, self._return_turn or 0)):
            return self.stop("unverified_result")
        anchor = self._prior_return_ns
        expected = None
        if self._incoming:
            expected, _, anchor = self._incoming
        elif self._enemy_turn is not None and self._enemy_turn > self._turn:
            expected, anchor = self._enemy_turn, self._enemy_ns
        elif self._selection_wait:
            expected, anchor = self._turn, self._unseen_ns
        # A terminal may itself be the next turn, never evidence for a
        # missing intermediate turn. A pending turn pins it more tightly.
        if (expected is not None and turn != expected) or (expected is None and turn > self._turn + 1):
            return self.stop("unverified_result")
        if (type(self._last_return_ns) is not int or any(
                type(t) is not int or not 0 < self._last_return_ns - t <= self.max_gap_ms * 1_000_000
                for t in (anchor, self._prior_return_ns))):
            return self.stop("result_gap")
        # Engine owns freshness, result precedence and the retry budget. No
        # intervening turn, effect or cast is credited by a result.
        run.feed(obs)

    def _consume(self, obs, image=None):
        t_ms = obs["t_ms"]
        evidence = obs["evidence"]
        if "lineup_verified" in evidence:
            self._unseen_since = None
            self._unseen_ns = None
            if self._in_battle or self._loading or evidence["lineup_verified"] is not True:
                self.stop("wrong_matchup")
            else:
                if self.matchup is None:
                    self.matchup = {"source": "video", "t_ms": t_ms}
                    self.profile["battle_id"] = "single"
                # The matchup starts the media clock but is not a battle action.
                if self.engine:
                    self.engine.advance_time(t_ms)
            return obs

        run = self.engine
        if obs["phase"] in ("manual", "auto", "transition", "result"):
            self._in_battle = True
            if self.matchup is None:
                self.stop("missing_matchup")
                return obs
        if not run or run.outcome:
            return obs
        motion = self._entry_ack and self._field_motion(image)
        if self._entry_ack and obs["phase"] == "result":
            self._bound_result(obs)
            return obs
        if self._entry_ack and not self._landmark:
            self._check_intervening_turn(image, obs, self._last_return_ns)
            if run.outcome:
                return obs
        effect_only = (self._entry_ack and run.state == "effects" and obs["event"] == "cast"
                       and evidence.get("bar_absent") is True and not obs.get("available")
                       and not obs.get("targets") and evidence.get("focus") is None
                       and not evidence.get("badges") and evidence.get("cancel", 1) < 0.8
                       and run.owns_cast(obs, effect_only=True))
        if self._cinematic_wait(obs, effect_only=effect_only):
            return obs
        if effect_only:
            # Only the pending effect changes here. Preserve the original
            # confirmation, cinematic and observation clocks and never
            # reuse this transition as a manual control.
            obs.update(effects_turn=obs["turn"], effects={"mana_zero": True})
            run.feed(obs)
            return obs
        if self._entry_ack:
            self._bound_control(image, obs)
            if run.outcome or self._selection_wait:
                return obs
            if self._same_closed_reading(obs):
                run.advance_time(t_ms)
                return obs
            if obs["event"] == "cast" and run.actions and run.state in ("cast", "ready", "effects"):
                # An unrelated banner cannot move the result window, supply
                # effects, refresh a cinematic, or settle a pending target.
                if (obs.get("battle_id") != run.battle_id or obs.get("stage") != STAGE
                        or obs.get("lineup") != LINEUP):
                    self.stop("wrong_matchup")
                    return obs
                if type(obs["turn"]) is int and obs["turn"] != self._turn:
                    self.stop("turn_reversal" if obs["turn"] < self._turn else "unconfirmed_action")
                    return obs
                if self._delta_receipt is not None:
                    self._observe_late_title(obs)
                    return obs
                if not run.owns_cast(obs):
                    run.advance_time(t_ms)
                    return obs
            if self._delta_receipt is not None and obs["phase"] != "unknown":
                self._delta_receipt = self._banner = None
        if (self._banner and obs.get("repeated_scene") and obs["event"] == "cast"
                and run.state in ("ready", "effects")
                and (evidence.get("caption"), obs["turn"], evidence.get("current")) == self._banner):
            run.advance_time(t_ms)
            return obs

        if (self._entry_ack and not self._in_battle and run.state == "ready"
                and not run.actions and obs["phase"] == obs["event"] == "unknown"
                and evidence.get("loading_gate") is True):
            # This visible gate permits waiting only. No progress, request or
            # clock reset. Blanks, missing samples and post-HUD gaps still count.
            self._loading = True
            self._unseen_since = None
            self._unseen_ns = None
            run.advance_time(t_ms)
            return obs

        # Once bound, keep the evidence timestamp across skipped duplicates
        # and changes of wait state. Enemy waits own their original anchor.
        pending = run.state in ("selected", "burn", "cast")
        hidden = obs["phase"] == "unknown" or (pending and obs["event"] == "unknown")
        if self._entry_ack and run.actions and not (self._incoming or (self._enemy_turn or 0) > self._turn):
            if self._continuous_view(image, obs, motion):
                self._witness(t_ms)
            else:
                self._start_gap(t_ms)
        elif self.matchup and hidden:
            self._start_gap(t_ms)
        else:
            self._unseen_since = None
            self._unseen_ns = None

        turn = obs["turn"]
        if self._entry_ack and not run.actions and turn is not None and turn != 1 and obs["phase"] != "result":
            self.stop("missing_opening")
            return obs
        if obs["event"] in ("ready", "selected", "cast") and turn is not None:
            if turn < self._turn:
                self.stop("turn_reversal")
                return obs
            if not self._entry_ack:
                self._turn = turn
            if run.state == "ready" and run.completed == 0 and turn != 1:
                self.stop("missing_opening")
                return obs
            # Repeated caption frames after an acknowledged cast are normal.
            if (
                run.state == "ready"
                and obs["event"] in ("selected", "cast")
                and (not run.confirmations or turn > run.confirmations[-1]["turn"])
            ):
                self.stop("missing_ready")
                return obs
            if run.state in ("selected", "burn") and obs["event"] == "cast":
                self.stop("missing_selection" if run.state == "selected" else "missing_burn")
                return obs

        # The ready-frame mana check belongs to Engine. This is independent
        # post-cast evidence, not an inference about hits or actual soul cost.
        if (
            obs["event"] == "cast"
            and (not self._entry_ack or run.state == "cast")
            and (evidence.get("caption") == "CAST_END" or (
                obs.get("change", {}).get("confirmed") and obs["change"]["meter"] == "mana"))
            and turn is not None
            and obs["resource"].get("mana") == 0
        ):
            obs.update(effects_turn=turn, effects={"mana_zero": True})

        # No elapsed time or later victory is a substitute for observing the form.
        if run.state == "effects" and obs["phase"] == "manual" and obs["event"] == "ready":
            receipt = run.confirmations[-1]
            if turn is not None and turn > receipt["turn"]:
                if (receipt["caption"] == "CAST_STAR" and obs["actor"] == "tamarinne" and obs["form"]
                        and (not self._entry_ack or obs["form"] == "idol")):
                    obs.update(effects_turn=receipt["turn"], effects={"idol": obs["form"] == "idol"})
                else:
                    self.stop("unconfirmed_effect")
                    return obs

        if run.state == "cast" and obs["event"] == "cast" and obs["actor"] == "psyche":
            change = obs.get("change", {})
            if change.get("conflict"):
                self.stop("cast_conflict")
                return obs
            if run.actions[-1].get("soulburn") and not (
                    change.get("confirmed") and change.get("meter") == "souls"):
                run.advance_time(t_ms)
                return obs

        before = run.deviation
        confirmed = len(run.confirmations)
        request = run.feed(obs)
        if self._entry_ack and not run.outcome and (request or len(run.confirmations) > confirmed):
            self._witness(t_ms)
            if request and request["action"] == "skill":
                self._turn = turn
                self._control_views.distinct(self._turn, image)
        if self._entry_ack and len(run.confirmations) > confirmed:
            caption = run.confirmations[-1]["caption"]
            self._delta_receipt = (deepcopy(run.confirmations[-1])
                                   if caption is None and obs.get("change", {}).get("meter") == "mana"
                                   else None)
            self._banner = ((caption, turn, obs["actor"])
                            if caption in ("CAST_END", "CAST_STAR") and evidence.get("current") == obs["actor"]
                            else None)
            self._banner_ns = self._last_return_ns
        elif self._banner and not run.outcome and obs["phase"] != "unknown":
            if (turn == self._banner[1] and obs["event"] == "cast"
                    and evidence.get("caption") == self._banner[0]
                    and evidence.get("current") == self._banner[2]):
                self._banner_ns = self._last_return_ns
            else:
                self._banner = None
        if self._banner and self._banner_ns == self._last_return_ns and not run.outcome:
            self._witness(t_ms)
        if not before and run.deviation:
            self.first_error = {
                "t_ms": t_ms,
                "step": run.completed + 1,
                "reason": run.deviation,
                "actor": obs["actor"],
                "turn": turn,
                "form": obs["form"],
            }
        return obs

    def finish(self):
        run = self.engine
        if not run:
            return None
        if not run.outcome:
            self.stop("missing_matchup" if self.matchup is None else "end_while_" + run.state)
        return {
            "offline": self._dispatch is None,
            "mode": run.mode,
            "outcome": run.outcome,
            "reason": run.reason,
            "completed": run.completed,
            "first_deviation": self.first_error,
            "actions": [self._resolve(a) if a["action"] != "auto" else a for a in run.actions],
            "confirmations": run.confirmations,
            "history": run.history,
            "cinematic_waits": self._wait_evidence,
            "enemy_proof": self._enemy_proof,
        }
