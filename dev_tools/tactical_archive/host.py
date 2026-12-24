"""Single-attempt integration. No device discovery, taps, scheduler or retry."""

from copy import deepcopy
from hashlib import sha256
from os import fsync
from pathlib import Path
from threading import Lock
from time import monotonic, monotonic_ns
from typing import NamedTuple

from tasks.tactical_archive import vision
from tasks.tactical_archive.tactical_archive import TacticalArchive

from .capture import BoundBattleCapture
from .replay import load_review


class Request(NamedTuple):
    attempt: str
    step: int
    turn: int
    actor: str
    form: str
    skill: int
    action: str
    target: str | None
    point: tuple[int, int]
    planned_burn: bool
    requested_ns: int
    returned_ns: int


class Receipt(NamedTuple):
    request: Request
    delivered: bool


class EntryRequest(NamedTuple):
    attempt: str
    stage: str
    intent: str
    source_ns: int
    request_ns: int


class EntryReceipt(NamedTuple):
    """One trusted, external ingress acknowledgement, never an input command."""
    attempt: str
    stage: str
    intent: str
    source_ns: int
    request_ns: int
    started_ns: int
    ended_ns: int
    response_ns: int
    next_request_ns: int
    delivered: bool


_CLAIM_ROOT = Path(__file__).resolve().parents[2] / ".cache/dev_tools/tactical_archive/claims-v1"


def _claim(attempt):
    """One durable reservation per trusted opaque battle ID in this local checkout.

    Exclusive creation is the decision, not later file contents or process liveness.
    Even a partial record after a crash blocks all later use of this ID.
    """
    path = _CLAIM_ROOT / (sha256(attempt.encode("utf-8")).hexdigest() + ".claim")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stream = path.open("xb")
    except FileExistsError:
        raise RuntimeError("Attempt already claimed") from None
    with stream:
        stream.write(b"reserved\n")
        stream.flush()
        fsync(stream.fileno())


def _raw_point(image, point):
    """The only supported capture is an unscaled, uncropped 1280 x 720 screen."""
    if (image.shape != (720, 1280, 3) or not all(type(v) is int for v in point)
            or not 0 <= point[0] < 1280 or not 0 <= point[1] < 720):
        raise ValueError("Unverified coordinate system")
    return point


class ReviewedBattle:
    """Single synchronous owner of the capture and the reviewed decision stream.

    authority() is a fast, nonblocking snapshot, including during locked checks.
    The authority owner must call cancel on revocation, even a transient one.
    No user callback may reenter capture or dispatch. Only cancel is lock-free.
    A transport must consume exactly the immutable request and acknowledge that
    same object synchronously. This adapter has no built-in input transport.
    """

    def __init__(self, serial, *, review, attempt, authority, foreground, in_scope,
                 transport, mode="strict", trace=None, entry=None, entry_request=None):
        if type(attempt) is not str or not attempt.strip() or attempt.strip() != attempt or not all(
                callable(cb) for cb in (authority, foreground, in_scope, transport)):
            raise ValueError("Explicit attempt and bounded callbacks required")
        self._job = load_review(review)
        self._entry = entry
        self._entry_request = entry_request
        self._entry_frame = None
        self._match_ns = None
        self._entered = False
        self._burn_options = None
        self._once = Lock()
        self._finished = False
        self._attempt = attempt
        self._authority = authority
        self._transport = transport
        self._origin = self._sample = self._deadline = self._pending = None
        self._frame = -1
        self._accepted = []
        self._receipts = []
        self._capture = BoundBattleCapture(serial, authorized=foreground, guard=self._allowed,
                                           in_scope=in_scope, trace=trace)
        self._planner = TacticalArchive(self._job, mode=mode, armed=True,
                                        guard=self._plan, dispatch=self._commit)

    def cancel(self):
        self._capture.cancel()

    def _allowed(self):
        # Never ask the producer for the latest frame here: this is also
        # called under its sampling lock, after foreground and after send.
        try:
            state = self._authority()
            ok = (isinstance(state, dict) and state.get("attempt") == self._attempt
                  and state.get("private") is True and state.get("authorized") is True
                  and (self._deadline is None or monotonic() < self._deadline))
        except BaseException:
            self.cancel()
            raise
        if not ok:
            self.cancel()
        return ok

    def _plan(self, obs, action):
        run = self._planner.engine
        name, index = action["action"], run.completed
        if (not self._entered or index >= len(self._job["steps"]) or action["step"] != index + 1
                or action["attempt"] != 1 or action["battle_id"] != "single"
                or len(self._accepted) != len(run.actions) or obs["phase"] != "manual"
                or type(obs["turn"]) is not int or not vision.matches_full_bar(obs)):
            return False
        step = self._job["steps"][index]
        actor, form, skill = (step[k] for k in ("actor", "form", "skill"))
        if (actor != obs["actor"] or form != obs["form"] or obs["available"].get(skill) is not True
                or step.get("turn", obs["turn"]) != obs["turn"]):
            return False
        previous = self._accepted[-1] if self._accepted else None
        profile = vision.DEFAULT_PROFILE
        target = None
        if name == "skill":
            if (obs["event"] != "ready" or obs["soulburn"] is not False
                    or len(run.confirmations) != index
                    or obs["turn"] != self._planner.next_manual_turn(previous.turn if previous else 0)
                    or previous and (previous.action != "target" or previous.step != index)
                    or (action["actor"], action["form"], action["skill"]) != (actor, form, skill)):
                return False
            point = tuple(profile["skills"][skill - 1])
        elif name in ("target", "soulburn"):
            target = step["target"]
            x, y, right, bottom = profile["areas"][target]
            point = ((x + right) // 2, (y + bottom) // 2)
            burning = name == "target" and step["soulburn"]
            if (not previous or (previous.turn, previous.step) != (obs["turn"], index + 1)
                    or previous.action != ("soulburn" if burning else "skill")
                    or obs["event"] != "selected" or obs["skill"] != skill
                    or obs["soulburn"] is not burning
                    or vision.approved_position(self._sample.image, obs, target,
                                                job=self._job, step_index=index) != point):
                return False
            if name == "soulburn":
                if not step["soulburn"] or obs.get("soulburn_available") is not True:
                    return False
                self._burn_options = frozenset(obs["targets"])
                point = tuple(profile["burn"])
            elif (action["target"] != target or action["soulburn"] is not burning
                  or burning and self._burn_options != frozenset(obs["targets"])):
                return False
        else:
            return False
        if action["point"] != point:
            return False
        sample = self._sample
        request = Request(self._attempt, index + 1, obs["turn"], actor, form, skill, name,
                          target, _raw_point(sample.image, point), step["soulburn"],
                          sample.requested_ns, sample.returned_ns)
        self._pending = (sample, dict(action), request)
        self._deadline = run.decision_deadline()
        return True

    def _commit(self, action):
        sample, approved, request = self._pending
        self._pending = None
        if action != approved or self._sample is not sample:
            return False
        row = dict(step=request.step, action=request.action, frame=self._frame,
                   sample_ns=sample.requested_ns, source_ns=sample.returned_ns,
                   called=False, acknowledged=False, accepted=False)
        self._receipts.append(row)

        def send(current):
            if current is not sample or row["called"] or not self._capture._allowed():
                return False
            start = monotonic_ns()
            row["checked_ns"] = start
            if (not sample.returned_ns <= start <= sample.requested_ns + 1_500_000_000
                    or not self._capture._gate.before_limit(start)
                    or start / 1e9 >= self._deadline):
                return False
            row.update(called=True, call_ns=start)
            try:
                receipt = self._transport(request)
            finally:
                row["end_ns"] = monotonic_ns()
            row["acknowledged"] = (type(receipt) is Receipt and receipt.request is request
                                   and receipt.delivered is True)
            return row["acknowledged"] and row["end_ns"] >= start

        try:
            ok = self._capture.dispatch(expected=sample, validate=lambda s: s is sample and self._allowed(),
                                        send=send)
            if ok:
                self._accepted.append(request)
                row["accepted"] = True
            return ok
        finally:
            self._deadline = None

    def _check_entry(self, sample):
        if self._entry is None:
            return
        # Snapshot the retained request first. The receipt provider cannot
        # create it retroactively while reporting a positive result.
        request = (self._entry_request() if self._entry_request and not self._entered
                   and self._match_ns is not None else None)
        ack = self._entry(sample)
        if ack is None:
            return
        if (type(ack) is not EntryReceipt or self._entered or type(ack.attempt) is not str
                or ack.attempt != self._attempt
                or ack.stage != self._job["stage"] or ack.intent != "entry" or ack.delivered is not True
                or ack.source_ns != self._match_ns or ack.next_request_ns != sample.requested_ns):
            self._planner.stop("invalid_entry")
            return
        times = (ack.source_ns, ack.request_ns, ack.started_ns, ack.ended_ns,
                 ack.response_ns, ack.next_request_ns, sample.returned_ns)
        if (any(type(t) is not int or t <= 0 for t in times)
                or any(a >= b for a, b in zip(times, times[1:]))
                or sample.returned_ns - ack.source_ns > 1_500_000_000):
            self._planner.stop("invalid_entry")
            return
        # The transport receipt cannot certify its own request. Read the
        # independently retained ingress intent. Both lookups are read-only.
        if (type(request) is not EntryRequest or type(request.request_ns) is not int
                or type(request.source_ns) is not int or request != ack[:5]):
            self._planner.stop("unpaired_entry")
            return
        self._entered = self._planner.confirm_entry(ack.source_ns)
        if self._entered:
            self._entry_frame = self._frame

    def _approved(self, sample):
        self._frame += 1
        if self._origin is None:
            self._origin = sample.returned_ns
        if self._accepted and sample.requested_ns <= self._receipts[-1]["end_ns"]:
            self._planner.stop("in_flight_frame")
            self.cancel()
            return
        self._sample = sample
        try:
            self._check_entry(sample)
            if self._planner.engine.outcome or not self._capture._allowed():
                self.cancel()
                return
            obs = self._planner.feed(sample.image, t_ms=(sample.returned_ns - self._origin) // 1_000_000,
                                     return_ns=sample.returned_ns)
            self._match_ns = sample.returned_ns if obs["evidence"].get("lineup_verified") is True else None
        finally:
            self._sample = None
            self._pending = None
        if self._planner.engine.outcome == "stopped":
            self.cancel()

    def run(self, directory, *, seconds=600, fps=12):
        """Publish only a verified result. On failure, inspect summary separately."""
        if not self._once.acquire(blocking=False):
            raise RuntimeError("Attempt already used")
        try:
            _claim(self._attempt)
            return self._capture._run(directory, seconds, fps, self._approved)
        except BaseException:
            self._planner.stop("capture_aborted")
            raise
        finally:
            self._finished = True

    def summary(self):
        """Read only after run. Requests and receipts are not impacts."""
        if not self._finished:
            raise RuntimeError("Attempt not finished")
        return deepcopy(dict(self._planner.finish(), receipts=self._receipts,
                             entry_frame=self._entry_frame, enemy_waits=self._planner.enemy_waits))
