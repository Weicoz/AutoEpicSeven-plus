"""Reviewed, manual Tactical Archive playback. No device or vision imports.

The caller supplies one fresh observation per feed(), or advance_time(t_ms)
alone when a source frame yields no observation. t_ms is monotonic across
attempts. battle_id is a non-personal attempt token bound by the caller after
preflight. Attach stage and lineup from the independently verified matchup,
never from the job. All point coordinates are in 1280 x 720 content space.

Execution needs stronger evidence than a video candidate. 'ready' means
unobstructed manual control, available maps slot numbers to bool. 'selected'
means the slot is highlighted, targets maps identities to current selectable
points (not badge numbers). soulburn_available means the selected skill can
be burned now. resource.mana is required for Psyche's transformation.
'cast' must match the original turn, actor, form and skill. If the caption
frame cannot show burn and target, correlate the prior verified selection
and dispatched point, never impute a tap when parsing an external video.
Optional effects are bools attributed
to effects_turn. A result requires evidence.result_confirmed and a matching
attempt. An ordinary transition, actor change or click proves none of these.

For live use pass armed=True AND guard(frame, action) AND dispatch(action).
Both must return exactly True. The guard must check freshness, binding,
exclusive control, authorization and a current control for that exact action.
Only target actions carry points. Resolve symbolic controls on the same frame
in the adapter and map content space to device space once. Never enqueue a
delayed tap. A successful dispatch proves delivery only. The host owns the
capture deadline and calls stop() on cancellation or loss of input.
"""

from copy import deepcopy
from time import monotonic

# Content identity, not a clock lookup: old recordings must remain replayable
# after rollover. A later season can reuse the chapter number and portraits.
EVENT_ID = "seasonal_battle_content_2026_12_10"
STAGE = f"global_cn/asia/tactical_archive/{EVENT_ID}/3/1"
# Matchup portrait order, not target numbers. enemy_upper is the second
# portrait on the opponent strip, deliberately not a guessed hero name.
LINEUP = {
    "allies": ["eda", "tamarinne", "laia", "psyche"],
    "enemies": ["charlotte", "enemy_upper", "ras", "doris"],
}
_EXPECTED = deepcopy(LINEUP)
# Only reviewed combinations. The transformation skills also need a self tap.
_SKILLS = {
    ("tamarinne", "base", 3): "tamarinne",
    ("tamarinne", "idol", 2): "psyche",
    ("eda", "base", 3): "charlotte",
    ("psyche", "base", 3): "psyche",
    ("psyche", "transcendent", 2): "charlotte",
    ("laia", "base", 2): "psyche",
}
# Conservative hit regions around the verified body positions. A mapping
# from a different slot cannot authorize a tap even if its label is correct.
_REGIONS = {
    "tamarinne": (260, 420, 350, 530),
    "psyche": (85, 315, 185, 430),
    "charlotte": (1100, 335, 1190, 450),
}
_FIELDS = {"actor", "form", "skill", "soulburn", "target"}
_RESULTS = ("victory", "defeat")
_CAPTIONS = {
    ("tamarinne", "base", 3): "CAST_STAR",
    ("tamarinne", "idol", 2): "CAST_CLIMAX",
    ("eda", "base", 3): "CAST_TRY",
    ("psyche", "base", 3): "CAST_END",
    ("psyche", "transcendent", 2): "CAST_TORRENT",
    ("laia", "base", 2): "CAST_SUPPORT",
}


def _natural(n):
    return type(n) is int and n >= 0


def _mapping(value):
    return value if isinstance(value, dict) else {}


def validate_job(job):
    """Return a private copy of reviewed steps. Never execute raw candidates."""
    if not isinstance(job, dict) or set(job) != {"stage", "lineup", "reviewed", "steps"}:
        raise ValueError("Expected stage, lineup, reviewed and steps")
    if job["stage"] != STAGE or job["lineup"] != _EXPECTED or job["reviewed"] is not True:
        raise ValueError("Unreviewed job or unsupported matchup")
    steps = job["steps"]
    if not isinstance(steps, list) or not steps:
        raise ValueError("Expected reviewed manual steps")
    last = -1
    for i, step in enumerate(steps, 1):
        if (not isinstance(step, dict) or not _FIELDS <= step.keys()
                or step.keys() - _FIELDS - {"t_ms", "turn", "evidence", "require"}):
            raise ValueError(f"Invalid fields at step {i}")
        actor, form, skill = step["actor"], step["form"], step["skill"]
        if (not isinstance(actor, str) or not isinstance(form, str) or not _natural(skill)
                or not isinstance(step["target"], str)
                or _SKILLS.get((actor, form, skill)) != step["target"]
                or type(step["soulburn"]) is not bool
                or (step["soulburn"] and (actor, form) != ("psyche", "transcendent"))):
            raise ValueError(f"Unverified skill, burn or target at step {i}")
        required = step.get("require", [])
        if (not isinstance(required, list)
                or any(not isinstance(k, str) or not k.isidentifier() for k in required)
                or len(required) != len(set(required))
                or not isinstance(step.get("evidence", {}), dict)
                or ("turn" in step and (not _natural(step["turn"]) or not step["turn"]))):
            raise ValueError(f"Invalid effects or evidence at step {i}")
        if "t_ms" in step:
            if not _natural(step["t_ms"]) or step["t_ms"] <= last:
                raise ValueError(f"Invalid timestamp at step {i}")
            last = step["t_ms"]
    return deepcopy(steps)


def _position(target, xy):
    if not isinstance(xy, (tuple, list)) or len(xy) != 2 or not all(map(_natural, xy)):
        return None
    x, y = xy
    left, top, right, bottom = _REGIONS[target]
    return (x, y) if left <= x <= right and top <= y <= bottom else None


class Engine:
    """One-shot requests. Inspect state, outcome, reason, actions and history."""

    def __init__(self, job, *, battle_id, mode="strict", max_attempts=1,
                 allow_auto=False, timeout_ms=600_000, wait_ms=60_000,
                 armed=False, guard=None, dispatch=None):
        self._steps = validate_job(job)
        if not isinstance(battle_id, str) or not battle_id.strip():
            raise ValueError("Expected initial battle_id")
        if (mode not in ("strict", "clear") or type(allow_auto) is not bool
                or not _natural(max_attempts) or not max_attempts
                or not _natural(timeout_ms) or not timeout_ms
                or not _natural(wait_ms) or not wait_ms):
            raise ValueError("Invalid mode or budget")
        if type(armed) is not bool or (armed and not (callable(guard) and callable(dispatch))):
            raise ValueError("Live execution requires both guard and dispatch")
        self.mode, self.allow_auto = mode, allow_auto
        self.max_attempts, self.timeout_ms, self.wait_ms = max_attempts, timeout_ms, wait_ms
        self._guard, self._dispatch = (guard, dispatch) if armed else (None, None)
        self.actions, self.history = [], []
        self._accepted_count = 0
        self.confirmations = []
        self.outcome = self.reason = None
        self._start = self._progress = self._now = None
        self._wall_start = self._wall_progress = monotonic()
        self._duplicates = 0
        self._seen = set()
        self._new_attempt(battle_id)

    def _new_attempt(self, battle_id):
        self.battle_id = battle_id
        self._seen.add(battle_id)
        self.attempt = len(self._seen)
        self.completed = self._turn = 0
        self.deviation = None
        self._enter("ready")

    def _enter(self, state):
        self.state = state
        self._progress = self._now
        self._wall_progress = monotonic()
        self.history.append({"t_ms": self._now, "attempt": self.attempt, "state": state,
                                 "completed": self.completed, "deviation": self.deviation})

    def _finish(self, outcome, reason):
        if self.outcome is None:
            self.outcome, self.reason = outcome, reason
            self._enter("finished")

    def stop(self, reason="cancelled"):
        self._finish("stopped", reason)

    def _expired(self):
        now = monotonic()
        return (self._now - self._start >= self.timeout_ms
                or self._now - self._progress >= self.wait_ms
                or now >= self._wall_start + self.timeout_ms / 1000
                or now >= self._wall_progress + self.wait_ms / 1000)

    def decision_deadline(self):
        """Snapshot before _enter resets progress for a pending request."""
        return min(self._wall_start + self.timeout_ms / 1000, self._wall_progress + self.wait_ms / 1000)

    def _request(self, f, name, pending, **data):
        action = dict(action=name, t_ms=self._now, attempt=self.attempt,
                      battle_id=self.battle_id, step=self.completed + 1, **data)
        if self._guard is not None:
            try:
                if self._guard(deepcopy(f), action.copy()) is not True:
                    return self.stop("guard_denied")
            except (OSError, RuntimeError):
                return self.stop("guard_failed")
            except Exception:
                self.stop("guard_failed")
                raise
        if self.outcome or self._expired():
            return self.stop("timeout")
        self._enter(pending)
        self.actions.append(action.copy())
        if self._dispatch is not None:
            try:
                if self._dispatch(action.copy()) is not True:
                    return self.stop("dispatch_failed")
            except (OSError, RuntimeError):
                return self.stop("dispatch_failed")
            except Exception:
                self.stop("dispatch_failed")
                raise
        # actions also records attempts with uncertain delivery. Only a
        # returned, accepted request can become evidence for an observation.
        if not self.outcome:
            self._accepted_count = len(self.actions)
        return action

    def _accept_time(self, t):
        if not _natural(t):
            self.stop("invalid_timestamp")
            return False
        if self._start is None:
            self._start = self._progress = t
        elif t <= self._now:
            self._duplicates += 1
            if self._duplicates >= 32 or self._expired():
                self.stop("stale_stream")
            return False
        self._now, self._duplicates = t, 0
        return True

    def advance_time(self, t_ms):
        """Check a frame without new evidence. Never refresh progress or dispatch."""
        if not self.outcome and self._accept_time(t_ms) and self._expired():
            self.stop("timeout")

    def feed(self, frame):
        """Consume one observation and return at most one request, or None."""
        if self.outcome:
            return
        f = _mapping(frame)
        if f.get("interrupt") is True:
            return self.stop()
        # A verified result on a fresh frame precedes expiration. Do not call
        # advance_time on that frame before its observation has been checked.
        if not self._accept_time(f.get("t_ms")):
            return
        phase, event = f.get("phase"), f.get("event")
        bid = f.get("battle_id")
        valid = f.get("stage") == STAGE and f.get("lineup") == _EXPECTED
        # Even after requesting a restart the old victory takes precedence.
        # Do not accept results from a prior attempt after a new one begins.
        if (valid and bid == self.battle_id and phase == "result" and event in _RESULTS
                and _mapping(f.get("evidence")).get("result_confirmed") is True):
            if event == "victory":
                exact = self.completed == len(self._steps) and not self.deviation
                return self._finish("victory", "matched" if exact else "off_axis")
            if self.attempt >= self.max_attempts:
                return self._finish("defeat", "budget_exhausted")
            if self._expired():
                return self.stop("timeout")
            if self.state not in ("retry_sent", "confirm_sent"):
                return self._retry(f, "retry")
            if self.state == "retry_sent" and f.get("retry_entry") == "confirm":
                return self._retry(f, "confirm")
            return
        if self._expired():
            return self.stop("timeout")
        if not valid:
            if f.get("stage") not in (None, STAGE) or f.get("lineup") not in (None, _EXPECTED):
                self.stop("wrong_matchup")
            return
        if not isinstance(bid, str) or not bid.strip():
            return
        if bid != self.battle_id:
            if self.state not in ("retry_sent", "confirm_sent") or bid in self._seen:
                return
            if (phase != "manual" or event != "ready" or f.get("new_battle") is not True
                    or not _natural(f.get("turn")) or f["turn"] != 1):
                return
            self._new_attempt(bid)
        if phase in ("result", "unknown", None) or event in (*_RESULTS, "counter"):
            return
        if self.state in ("retry_sent", "confirm_sent", "pause_sent"):
            if self.state == "pause_sent" and phase == "paused":
                return self._retry(f, "restart")
            if self.state == "retry_sent" and phase == "confirm":
                return self._retry(f, "confirm")
            return
        if self.state == "auto_sent" and phase == "auto" and f.get("auto_enabled", True) is True:
            self._enter("auto")
            return
        if self.state == "auto" and phase == "manual" and f.get("auto_enabled") is False:
            return self.stop("auto_disabled")
        if self.state in ("auto_sent", "auto"):
            return
        if phase == "auto" or f.get("auto_enabled") is True:
            return self.stop("unexpected_auto")
        if self.state == "cast" and event == "cast" and phase in ("manual", "transition"):
            return self._cast(f)
        if self.state == "effects":
            self._effects(f)
            if self.state == "effects":
                return
        if phase == "manual" and event in ("ready", "selected"):
            return self._manual(f)

    def _retry(self, f, entry):
        # A menu entry alone cannot establish same-stage eligibility or cost.
        if (self.attempt >= self.max_attempts or f.get("retry_entry") != entry
                or f.get("same_stage") is not True or f.get("free") is not True
                or f.get("eligible") is not True):
            return self.stop("retry_not_verified")
        pending = {"pause": "pause_sent", "confirm": "confirm_sent"}.get(entry, "retry_sent")
        return self._request(f, entry, pending)

    def _divert(self, f, reason):
        self.deviation = reason
        if self.mode == "clear":
            if not self.allow_auto or f.get("auto_available") is not True:
                return self.stop("auto_not_authorized")
            if self._dispatch is not None and not all(
                    f.get(key) is True for key in ("same_stage", "eligible", "free")):
                return self.stop("auto_not_verified")
            return self._request(f, "auto", "auto_sent")
        if self.attempt >= self.max_attempts:
            return self.stop("budget_exhausted")
        return self._retry(f, "pause")

    def _manual(self, f):
        actor, form, turn = f.get("actor"), f.get("form"), f.get("turn")
        if (actor not in _EXPECTED["allies"] or not _natural(turn) or turn == 0
                or (actor, form) not in [(a, b) for a, b, _ in _SKILLS]):
            return
        if self.state == "ready":
            if turn <= self._turn or f["event"] != "ready":
                return
            if f.get("skill") is not None or f.get("soulburn") is not False:
                return
            if not any(type(v) is bool for v in _mapping(f.get("available")).values()):
                return
            if self.deviation or self.completed == len(self._steps):
                return self._divert(f, self.deviation or "extra_turn")
        elif turn != self._turn:
            if turn > self._turn:
                self.stop("unconfirmed_action")
            return
        step = self._steps[self.completed]
        if actor != step["actor"] or form != step["form"]:
            if self.state == "ready":
                return self._divert(f, "actor_or_form")
            return self.stop("control_changed")
        if self.state == "cast":
            return
        skill, target = step["skill"], step["target"]
        if _mapping(f.get("alive")).get(target) is False:
            return self._divert(f, "dead_target")
        if self.state == "ready":
            available = _mapping(f.get("available")).get(skill)
            if available is False:
                return self._divert(f, "skill_unavailable")
            if available is not True:
                return
            if actor == "psyche" and form == "base":
                mana = _mapping(f.get("resource")).get("mana")
                if not _natural(mana) or mana > 60:
                    return
                if mana < 60:
                    return self._divert(f, "insufficient_mana")
            request = self._request(f, "skill", "selected", actor=actor, form=form, skill=skill)
            if request and not self.outcome:
                self._turn = turn
            return request
        if f["event"] != "selected" or not _natural(f.get("skill")):
            return
        if f["skill"] != skill:
            return self.stop("wrong_selection")
        if _mapping(f.get("available")).get(skill) is not True:
            return
        if f.get("target") is not None and f["target"] != target:
            return self.stop("wrong_target")
        xy = _position(target, _mapping(f.get("targets")).get(target))
        if xy is None or type(f.get("soulburn")) is not bool:
            return
        if self.state == "selected" and step["soulburn"]:
            if f["soulburn"]:
                return self.stop("unexpected_burn")
            if f.get("soulburn_available") is False:
                return self._divert(f, "insufficient_souls")
            if f.get("soulburn_available") is True:
                return self._request(f, "soulburn", "burn")
            return
        if f["soulburn"] != step["soulburn"]:
            if f["soulburn"]:
                self.stop("unexpected_burn")
            return
        return self._request(f, "target", "cast", target=target, point=xy, soulburn=f["soulburn"])

    @staticmethod
    def _cast_delta(step, change):
        return (change.get("confirmed") is True and change.get("bar_dismissed") is True
                and change.get("selected") is True and step["actor"] == "psyche"
                and (step["form"], step["skill"], change.get("meter"), change.get("net")) in (
                    ("base", 3, "mana", -60), ("transcendent", 2, "souls", -10)))

    def owns_cast(self, f, *, effect_only=False, after_delta=False):
        """Bind a banner or measured change to the last accepted target request.

        Used by the receipt-bound observer before crediting any time. Actual
        confirmation still requires _cast, including the resource checks.
        """
        if (self.outcome or self._accepted_count != len(self.actions)
                or self.state not in ("cast", "effects", "ready")
                or not self.actions or self.actions[-1]["action"] != "target"
                or f.get("battle_id") != self.battle_id or f.get("stage") != STAGE
                or f.get("lineup") != _EXPECTED or f.get("phase") != "transition"
                or f.get("event") != "cast" or not _natural(f.get("turn"))
                or f["turn"] != self._turn or not _natural(f.get("skill"))):
            return False
        target = self.actions[-1]
        pending = self.state == "cast"
        index = self.completed if pending else len(self.confirmations) - 1
        if index < 0 or index >= len(self._steps):
            return False
        step = self._steps[index]
        order = ("skill", "soulburn", "target") if step["soulburn"] else ("skill", "target")
        requests = self.actions[-len(order):]
        if (tuple(a["action"] for a in requests) != order
                or any(a["step"] != index + 1 or a["attempt"] != self.attempt
                       or a["battle_id"] != self.battle_id for a in requests)
                or not all(a["t_ms"] < b["t_ms"] for a, b in zip(requests, [*requests[1:], f]))
                or target.get("target") != step["target"] or target.get("soulburn") is not step["soulburn"]
                or not all(requests[0].get(k) == f.get(k) == step[k] for k in ("actor", "form", "skill"))
                or _mapping(f.get("evidence")).get("current") != step["actor"]):
            return False
        caption = f["evidence"].get("caption")
        change = _mapping(f.get("change"))
        # The effect-only query is a read-only probe before the cinematic
        # return guard. Let that guard own the first rejection. Without a
        # cinematic, the regular cast check still reports either conflict.
        if caption is not None and caption != _CAPTIONS[step["actor"], step["form"], step["skill"]]:
            if not effect_only:
                self.stop("wrong_caption")
            return False
        if change.get("conflict") or any(
                f.get(k) is not None and (type(f[k]) is not type(step[k]) or f[k] != step[k])
                for k in ("target", "soulburn")):
            if not effect_only:
                self.stop("cast_conflict")
            return False
        if caption is None and not self._cast_delta(step, change):
            return False
        if pending:
            return not (effect_only or after_delta) and len(self.confirmations) == index
        receipt = self.confirmations[-1]
        if (receipt["target_request"] != target or receipt["turn"] != self._turn
                or receipt["step"] != index + 1 or receipt["attempt"] != self.attempt
                or not target["t_ms"] < receipt["t_ms"] < f["t_ms"]):
            return False
        if after_delta:
            # A title observed after the independent resource proof is
            # evidence for the animation only. Keep the original, untitled
            # confirmation and its selection window intact.
            prior = _mapping(receipt.get("change"))
            mana = _mapping(f.get("resource")).get("mana")
            return (not effect_only and self.state == "ready" and self.completed == index + 1
                    and caption is not None and receipt["caption"] is None
                    and self._cast_delta(step, prior) and not prior.get("conflict")
                    and prior.get("inferred") is True and prior.get("meter") == "mana"
                    and _natural(prior.get("before")) and prior["before"] == 60
                    and _natural(prior.get("after")) and prior["after"] == 0
                    and _natural(prior.get("before_ms")) and _natural(prior.get("after_ms"))
                    and target["t_ms"] <= prior["before_ms"] < receipt["t_ms"] == prior.get("after_ms")
                    and (mana is None or _natural(mana) and mana == 0))
        if not effect_only:
            return receipt["caption"] == caption
        # The resource gauge and the title need not be readable together.
        # A late measurement belongs only to the still outstanding effect:
        # the selected baseline precedes the confirmed title, the zero is
        # read now. Never substitute this for another caption or receipt.
        return (self.state == "effects" and self.completed == index
                and "mana_zero" in step["require"]
                and receipt["caption"] == _CAPTIONS[step["actor"], step["form"], step["skill"]]
                and self._cast_delta(step, change) and change["meter"] == "mana"
                and _natural(change.get("before_ms"))
                and target["t_ms"] <= change["before_ms"] < receipt["t_ms"]
                and _natural(change.get("after_ms")) and change["after_ms"] == f["t_ms"]
                and _natural(change.get("before")) and change["before"] == 60
                and _natural(change.get("after")) and change["after"] == 0
                and type(_mapping(f.get("resource")).get("mana")) is int and f["resource"]["mana"] == 0)

    def _cast(self, f):
        if self._accepted_count != len(self.actions) or not _natural(f.get("turn")) or f["turn"] != self._turn:
            return
        step = self._steps[self.completed]
        if (not _natural(f.get("skill"))
                or not all(f.get(k) == step[k] for k in ("actor", "form", "skill"))):
            return
        evidence = _mapping(f.get("evidence"))
        caption = evidence.get("caption")
        expected = _CAPTIONS[step["actor"], step["form"], step["skill"]]
        if caption is not None and caption != expected:
            return self.stop("wrong_caption")
        change = _mapping(f.get("change"))
        if change.get("conflict") is True:
            return self.stop("cast_conflict")
        by_delta = self._cast_delta(step, change)
        correlated = (caption == expected or by_delta) and evidence.get("current") == step["actor"]
        for field in ("target", "soulburn"):
            value = f.get(field)
            if value is None:
                if not correlated:
                    return
            elif type(value) is not type(step[field]) or value != step[field]:
                return self.stop("cast_conflict")
        self.confirmations.append({
            "attempt": self.attempt, "step": self.completed + 1, "turn": self._turn,
            "t_ms": self._now, "caption": caption, "target_request": self.actions[-1].copy(),
            # A correlated cast provides neither impact nor gross resource cost.
            "target_hit": None, "gross_soul_cost": None,
            **({"change": dict(change)} if change else {}),
        })
        if step.get("require"):
            self._enter("effects")
            self._effects(f)
        else:
            self.completed += 1
            self._enter("ready")

    def _effects(self, f):
        if not _natural(f.get("effects_turn")) or f["effects_turn"] != self._turn:
            return
        effects = _mapping(f.get("effects"))
        values = [effects.get(k) for k in self._steps[self.completed]["require"]]
        if any(v is False for v in values):
            self.deviation = "missing_effect"
        elif all(v is True for v in values):
            self.completed += 1
        else:
            return
        self._enter("ready")
