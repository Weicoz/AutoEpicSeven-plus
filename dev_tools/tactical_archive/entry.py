"""Observation-only ingress. No default driver, gameplay input or retry.

Supply a trusted, opaque ID shared with the battle host, an already verified
private destination, and bounded callbacks. The only permitted transmission is
one explicitly approved free entry. Never infer a receipt from the next image.
"""

import json
import os
import re
from hashlib import sha256
from threading import Event, Lock
from time import perf_counter_ns as monotonic_ns
from typing import NamedTuple

from tasks.tactical_archive import vision
from tasks.tactical_archive.engine import STAGE

from .capture import _CommandPermit, raw_screenshot
from .host import EntryReceipt, EntryRequest, _claim, _raw_point
from .media import local_path
from .sequence import FrameGate, read_sequence, record

_GAP = 1_500_000_000
_WAIT = 60_000_000_000
_TOTAL = 600_000_000_000


class EntryApproval(NamedTuple):
    attempt: str
    stage: str
    source_ns: int
    point: tuple[int, int]
    three_stars: bool
    free: bool
    no_resource_loss: bool
    safe_abandon: bool


class PreviewChecks(NamedTuple):
    """Independent, same-frame vetoes. Unknown is never a negative finding."""
    approval: EntryApproval
    cost: bool
    reward: bool
    account: bool
    unknown: bool


# Exact RGB templates, not OCR predictions. The owner supplies a separately
# reviewed manifest for this chapter, never digests learned from the live frame.
_REGIONS = ((0, 505, 320, 607), (500, 615, 780, 695), (410, 268, 870, 493))
_PREVIEW_LIMIT = 150_000_000

# Empty until independently reviewed artwork ships. A caller cannot approve
# three digests generated from the very screen it wants to send.
_REVIEWED_TEMPLATES = frozenset()


class PreviewTemplates(NamedTuple):
    three_stars: str
    reading: str
    versus: str

    def matches(self, image):
        if image.shape != (720, 1280, 3) or image.dtype.name != "uint8":
            return False
        for digest, (x, y, right, bottom) in zip(self, _REGIONS):
            if (type(digest) is not str or not re.fullmatch("[a-f0-9]{64}", digest)
                    or sha256(image[y:bottom, x:right].tobytes()).hexdigest() != digest):
                return False
        return True


class EntryCall(NamedTuple):
    request: EntryRequest
    point: tuple[int, int]


class EntryReply(NamedTuple):
    call: EntryCall
    delivered: bool


def _save(path, data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    with path.open("xb") as stream:
        if stream.write(raw) != len(raw):
            raise OSError("Short ingress record")
        stream.flush()
        os.fsync(stream.fileno())
    return sha256(raw).hexdigest()


def _digest(path):
    h = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class _Opening:
    """Positive loading evidence allows waiting only. Nothing here sends input."""

    def __init__(self):
        self.origin = self.previous = self.last_positive = None
        self.gate = self.hud = False
        self.ready = None
        self.views = vision.SceneHistory()
        self.index = -1
        self.receipt = None

    def begin_loading(self, saved_ns):
        # The receipt is an ordering barrier, not a new visual observation.
        if (self.index != 0 or self.receipt is not None or type(saved_ns) is not int
                or not self.previous < saved_ns <= self.previous + _GAP):
            raise ValueError("Invalid loading boundary")
        self.receipt = saved_ns

    def before_next(self, start):
        if self.receipt is not None:
            if start <= self.receipt:
                raise ValueError("Unpaired entry sample")
            if start - self.last_positive > _GAP:
                raise TimeoutError("Opening continuity lost")

    def accept(self, image, start, end):
        self.before_next(start)
        self.index += 1
        if not 0 < start < end or end - start > _GAP:
            raise TimeoutError("Invalid sample")
        if not self.index:
            if not vision.verify_lineup(image):
                raise ValueError("Unverified opening")
            self.views.new_matchup_view(image)
            self.origin = self.previous = self.last_positive = end
            return "matchup"
        if (start < self.previous or end - self.previous > _GAP or end - self.last_positive > _GAP
                or end - self.origin >= _WAIT):
            raise TimeoutError("Opening continuity lost")
        self.previous = end
        obs = vision.observe(image, profile=vision.DEFAULT_PROFILE, t_ms=(end - self.origin) // 1_000_000)
        e = obs["evidence"]
        if "lineup_verified" in e:
            if not e["lineup_verified"] or self.gate or self.hud:
                raise ValueError("Matchup changed")
            if not self.views.new_matchup_view(image):
                return "repeated_matchup"
            # Even a shifted portrait is still the static page after delivery.
            if self.receipt is None:
                self.last_positive = end
            return "waiting"
        if obs["phase"] == "unknown":
            if self.ready or e.get("cinematic"):
                raise ValueError("Opening interrupted")
            if e.get("loading_gate") is True:
                if self.hud:
                    raise ValueError("Late gate")
                # One recognisable landmark, not an ordered sequence of
                # distinct stages. Another sighting cannot renew the clock.
                if self.gate:
                    return "repeated_gate"
                self.gate = True
                self.last_positive = end
                return "gate"
            return "unknown"
        if not self.gate or obs.get("turn") not in (None, 1):
            raise ValueError("Missing gate or first turn")
        self.hud = True
        if obs["phase"] == "transition" and obs["event"] == "unknown" and not self.ready:
            # The profile supplies chapter/lineup here, not the image.
            # Never infer a fresh same-session anchor from these values.
            return "transition"
        if (obs["phase"] != "manual" or obs["event"] != "ready" or obs["turn"] != 1
                or not obs["actor"] or not obs["form"] or not obs["targets"]
                or obs["soulburn"] is not False or not vision.matches_full_bar(obs)):
            raise ValueError("Not a verified opening control")
        state = (obs["actor"], obs["form"], obs["available"], obs["targets"])
        if not self.views.distinct("manual", image):
            raise ValueError("Repeated opening control")
        if self.ready is None:
            self.ready = state
            self.last_positive = end
            return "first"
        if self.ready != state:
            raise ValueError("Control changed")
        return "stable"


class EntryObservation:
    """One owner and one pre-approved free ingress. No generic action callback.

    authority() must pin binding, original account, region, occupancy and privacy
    throughout. Call cancel() even for transient revocation. approve(sample)
    validates the entry button, costs, stars and exit route on that exact frame.
    in_scope must reject unapproved overlays before any pixel is archived.
    In both modes approve returns PreviewChecks, never OCR text. The owner
    must independently pin the templates and positively establish screen safety.
    live() is optional and requires a continuously armed, fail-closed monitor.
    It must report changes even during dispatch, synchronously call cancel on
    loss, and advance generation on any interruption. Never supply a cached
    poll. Each source sample has its own monotonic source_ns and increasing
    source_seq, independent of the reader's checked_ns. Without that source,
    omit live and keep the full external checks. Provide valid_until_ns
    from the authority in that case, on the same monotonic clock.
    All callbacks are synchronous and must enforce their own deadlines.
    """

    def __init__(self, serial, *, attempt, authority, foreground, in_scope, approve, enter,
                 live=None, templates=None):
        if (type(attempt) is not str or not re.fullmatch("[a-f0-9]{32}", attempt)
                or not all(callable(fn) for fn in (authority, foreground, in_scope, approve, enter))):
            raise ValueError("Trusted attempt and bounded callbacks required")
        if live is not None and not callable(live):
            raise ValueError("Continuous monitoring required")
        if templates is not None and type(templates) is not PreviewTemplates:
            raise ValueError("Reviewed preview templates required")
        self._live, self._templates = live, templates
        self._generation = self._live_limit = self._source_seq = None
        self._preview = None
        self._attempt, self._serial = attempt, serial
        self._authority, self._foreground, self._scope = authority, foreground, in_scope
        self._approve, self._enter = approve, enter
        self._once, self._cancel = Lock(), Event()
        self.trace = []
        self._gate = FrameGate(trace=self.trace)
        self._opening = _Opening()
        self._frames = []
        self._response = None

    def cancel(self):
        self._cancel.set()

    def _authority_ok(self, state):
        return (type(state) is dict and state.get("attempt") == self._attempt
                and all(state.get(k) is True for k in ("authorized", "private", "exclusive", "bound")))

    def _allowed(self):
        if self._cancel.is_set():
            return False
        # Only a continuously supervised host can replace repeated polling.
        # Read the monitor on EVERY check. Generation changes are terminal,
        # even when the most recent foreground/permission looks good again.
        requested = monotonic_ns() if self._live is not None else None
        state = self._authority() if self._live is None else self._live()
        now = monotonic_ns()
        if (not self._authority_ok(state) or now >= self._limit or now - self._start >= _WAIT):
            self.cancel()
        elif self._live is None:
            self._live_limit = state.get("valid_until_ns")
            if type(self._live_limit) is not int or now >= self._live_limit:
                self.cancel()
        else:
            generation = state.get("generation")
            limit = state.get("valid_until_ns")
            checked = state.get("checked_ns")
            source = state.get("source_ns")
            seq = state.get("source_seq")
            if (type(checked) is not int or type(source) is not int
                    or not requested <= source <= checked <= now or now - source > _GAP
                    or type(seq) is not int or seq < 0
                    or (self._source_seq is not None and seq <= self._source_seq)
                    or type(generation) is not int or generation < 0
                    or self._generation not in (None, generation)
                    or type(limit) is not int or now >= limit
                    or state.get("serial") != self._serial
                    or any(state.get(k) is not True for k in
                           ("foreground", "idle", "lease", "stopped", "watching"))):
                self.cancel()
            else:
                self._generation, self._live_limit, self._source_seq = generation, limit, seq
        return not self._cancel.is_set()

    def _visible(self, serial):
        if serial != self._serial or not self._allowed():
            return False
        if self._live is not None and (not self._authority_ok(self._authority()) or not self._allowed()):
            self.cancel()
            return False
        return self._foreground(serial) is True and self._allowed()

    def _capture(self):
        opening = self._opening
        opening.before_next(monotonic_ns())
        until = min(self._limit, self._start + _WAIT)
        if opening.previous is not None:
            until = min(until, opening.previous + _GAP, opening.last_positive + _GAP)

        def command_guard():
            allowed = self._allowed() if self._live is not None else self._visible(self._serial)
            if not allowed:
                raise PermissionError("Entry transport revoked")
            return _CommandPermit(self._live_limit, self._cancel)

        return raw_screenshot(self._serial, authorized=self._visible, trace=self.trace,
                              high_resolution=True, entry_deadline_ns=until, command_guard=command_guard)

    def _valid(self, proof, sample):
        return (type(proof) is EntryApproval and proof.attempt == self._attempt and proof.stage == STAGE
                and type(proof.source_ns) is int and proof.source_ns == sample.returned_ns
                and type(proof.point) is tuple and len(proof.point) == 2
                and all(type(x) is int for x in proof.point) and all(v is True for v in proof[4:]))

    def _review_preview(self, sample):
        # Independent safety checks veto even an exact three-region match.
        start = monotonic_ns()
        flags = self._approve(sample)
        if (type(flags) is not PreviewChecks or any(x is not False for x in flags[1:])
                or not self._valid(flags.approval, sample)):
            raise PermissionError("Preview unverified")
        point = _raw_point(sample.image, flags.approval.point)
        if self._templates is not None and (self._templates not in _REVIEWED_TEMPLATES
                or flags.approval.point != (640, 655) or not self._templates.matches(sample.image)):
            raise PermissionError("Unreviewed preview")
        end = monotonic_ns()
        if self._templates is not None and not sample.returned_ns <= start <= end < start + _PREVIEW_LIMIT:
            raise TimeoutError("Preview review expired")
        self._preview = (sample, flags, point, start, end)

    def _observe(self, sample):
        start, end = sample.requested_ns, sample.returned_ns
        if not self._allowed() or self._scope(sample) is not True or not self._allowed():
            raise PermissionError("Scope withdrawn")
        if self._frames and (not self._response or start <= self._response):
            raise ValueError("Unpaired entry sample")
        stage = self._opening.accept(sample.image, start, end)
        if not self._frames:
            self._review_preview(sample)
            if (not self._allowed() or self._scope(sample) is not True or not self._allowed()
                    or monotonic_ns() - start > _GAP):
                raise PermissionError("Preview no longer valid")
        self._frames.append(dict(request_ns=start, return_ns=end, phase=stage))
        return "result" if stage == "stable" else "keep"

    def _approved(self, sample):
        if self._opening.index != 0:
            return
        reviewed, flags, point, start, end = self._preview
        self._preview = None
        proof = flags.approval
        if (reviewed is not sample or not self._valid(proof, sample) or not self._allowed()
                or self._scope(sample) is not True or not self._allowed()):
            raise PermissionError("Unverified entry conditions")
        extra = dict(preview=dict(templates=self._templates._asdict() if self._templates else None,
                                  start_ns=start, end_ns=end, vetoes=flags[1:]))
        req = EntryRequest(self._attempt, STAGE, "entry", sample.returned_ns, monotonic_ns())
        call = EntryCall(req, point)
        request_hash = _save(self._folder / "request.json", dict(request=req._asdict(), point=point,
                                                               approval=proof._asdict(), **extra))
        saved = monotonic_ns()

        def transmit():
            if not self._allowed():
                return False
            started = monotonic_ns()
            if (not req.source_ns < req.request_ns < saved < started
                    or started >= self._live_limit
                    or started - sample.requested_ns > _GAP or not self._gate.before_limit(started)
                    or started - self._start >= _WAIT or started >= self._limit or self._cancel.is_set()):
                return False
            reply = None
            try:
                reply = self._enter(call)
            finally:
                ended = monotonic_ns()
                ok = type(reply) is EntryReply and reply.call is call and reply.delivered is True
                response = monotonic_ns()
                _save(self._folder / "response.json", dict(request_hash=request_hash, saved_ns=saved,
                      started_ns=started, ended_ns=ended, response_ns=response, delivered=ok))
                self._response = monotonic_ns()
            return ok and started < ended < response < self._response

        def visible():
            return self._visible(self._serial)

        # Heavy checks outside the dispatch lock. A live guard runs again
        # inside it, at the decision, at transmission and after the receipt.
        if self._live is not None and not visible():
            raise PermissionError("Entry authority withdrawn")
        if not self._gate.dispatch(sample, foreground=visible if self._live is None else self._allowed,
                                   send=transmit):
            raise PermissionError("Unconfirmed entry")
        self._opening.begin_loading(self._response)

    def run(self, directory):
        """Return only an integrity seal. Verify the private segment separately."""
        if not self._once.acquire(False):
            self.cancel()
            raise RuntimeError("Entry observation already used")
        self._start = monotonic_ns()
        self._limit = self._start + _TOTAL
        self._folder = local_path(directory)
        if not self._allowed():
            raise PermissionError("Not authorized")
        _claim(self._attempt)
        self._folder.mkdir(mode=0o700)
        root = self._folder
        try:
            record(root / "private", self._capture, guard=self._allowed, observe=self._observe, seconds=60, fps=12,
                   clock=monotonic_ns, gate=self._gate, on_approved=self._approved, entry_only=True)
            _save(root / "samples.json", dict(start_ns=self._start, saved_response_ns=self._response,
                                              clock="perf_counter_ns", samples=self._frames, trace=self.trace))
            manifest = {p: _digest(root / p) for p in _FILES}
            if not self._visible(self._serial):
                raise PermissionError("Expired observation")
            seal = _save(root / "seal.json", manifest)
            if not self._allowed():
                raise PermissionError("Revoked during sealing")
            return seal
        except BaseException as exc:
            _save(root / "rejected.json", dict(reason=type(exc).__name__, trace=self.trace,
                                                samples=self._frames, saved_response_ns=self._response))
            raise
        finally:
            self._preview = None
            self.cancel()


_FILES = ("request.json", "response.json", "samples.json", "private/entry.e7frames")


def _verify_preview(intent, templates, approval, req):
    preview = intent.get("preview")
    if (type(preview) is not dict or "templates" not in preview
            or type(preview.get("vetoes")) is not list or len(preview["vetoes"]) != 4
            or any(value is not False for value in preview["vetoes"])
            or any(type(preview.get(k)) is not int for k in ("start_ns", "end_ns"))
            or not req.source_ns <= preview["start_ns"] <= preview["end_ns"] < req.request_ns):
        raise ValueError("Unbound preview")
    if templates is not None or preview["templates"] is not None:
        if (type(templates) is not PreviewTemplates or templates not in _REVIEWED_TEMPLATES
                or preview["templates"] != templates._asdict() or approval.point != [640, 655]
                or preview["end_ns"] - preview["start_ns"] >= _PREVIEW_LIMIT):
            raise ValueError("Unreviewed preview")


def verify_entry(directory, *, seal, attempt, templates=None):
    """Require an independently retained digest and ID. Return anonymous phases only."""
    root = local_path(directory)
    if (root / "rejected.json").exists() or _digest(root / "seal.json") != seal:
        raise ValueError("Unsealed or rejected entry")
    manifest = json.loads((root / "seal.json").read_bytes())
    if manifest != {p: _digest(root / p) for p in _FILES}:
        raise ValueError("Evidence changed")
    intent, reply, samples = [json.loads((root / p).read_bytes()) for p in _FILES[:3]]
    req = EntryRequest(**intent["request"])
    approval = EntryApproval(**intent["approval"])
    frames = samples["samples"]
    if len(frames) < 4 or samples.get("clock") != "perf_counter_ns":
        raise ValueError("Incomplete evidence")
    calls = [row for row in samples["trace"] if row["phase"] == "dispatch"]
    captures = [row for row in samples["trace"] if row["phase"] == "capture"]
    if len(calls) != 1 or len(captures) != len(frames):
        raise ValueError("Missing or repeated ingress")
    call = calls[0]
    ack = EntryReceipt(*req, reply["started_ns"], reply["ended_ns"], reply["response_ns"],
                       frames[1]["request_ns"], reply["delivered"])
    times = (samples["start_ns"], frames[0]["request_ns"], req.source_ns, req.request_ns,
             reply["saved_ns"], ack.started_ns, ack.ended_ns, ack.response_ns,
             samples["saved_response_ns"], ack.next_request_ns, frames[1]["return_ns"])
    if (type(attempt) is not str or not re.fullmatch("[a-f0-9]{32}", attempt)
            or req.attempt != attempt or req.stage != STAGE or req.intent != "entry"
            or approval[:3] != (attempt, STAGE, req.source_ns) or any(x is not True for x in approval[4:])
            or approval.point != intent["point"] or reply["request_hash"] != manifest["request.json"]
            or len(approval.point) != 2 or any(type(x) is not int or not 0 <= x < bound
                                               for x, bound in zip(approval.point, (1280, 720)))
            or any(call.get(k) is not True for k in ("called", "acknowledged", "accepted"))
            or not (reply["saved_ns"] <= call["send_ns"] <= ack.started_ns
                    and samples["saved_response_ns"] <= call["send_end_ns"] <= call["receipt_check_ns"]
                    <= call["leave_ns"] <= ack.next_request_ns)
            or ack.delivered is not True or frames[0]["return_ns"] != req.source_ns
            or any(type(t) is not int or t <= 0 for t in times)
            or any(a >= b for a, b in zip(times, times[1:]))
            or call["receipt_check_ns"] - frames[0]["request_ns"] > _GAP):
        raise ValueError("Unpaired receipt")
    _verify_preview(intent, templates, approval, req)
    checks = _Opening()
    stages = []
    for i, item in enumerate(read_sequence(root / _FILES[-1])):
        if i >= len(frames) or stages and stages[-1] == "stable":
            raise ValueError("Unexpected trailing frame")
        start, end = item["request_ns"], item["return_ns"]
        if (i >= len(frames) or (start, end) != (frames[i]["request_ns"], frames[i]["return_ns"])
                or (start, end) != (captures[i]["requested_ns"], captures[i]["backend_end_ns"])
                or end - times[0] >= _WAIT):
            raise ValueError("Unbound sample")
        stage = checks.accept(item["image"], start, end)
        if i == 0:
            if templates is not None and not templates.matches(item["image"]):
                raise ValueError("Unverified preview")
            checks.begin_loading(samples["saved_response_ns"])
        if stage != frames[i]["phase"]:
            raise ValueError("Recognition changed")
        stages.append(stage)
    if (len(stages) != len(frames) or stages[-1] != "stable"
            or (root / "rejected.json").exists() or _digest(root / "seal.json") != seal
            or manifest != {p: _digest(root / p) for p in _FILES}):
        raise ValueError("Incomplete or changed entry")
    return dict(phases=stages, first_control_ns=frames[-2]["return_ns"], samples=len(frames))
