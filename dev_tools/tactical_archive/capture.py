"""Private single-session capture. Caller supplies one bounded, pre-bound RGB backend."""

import socket
import struct
import threading
import time
from typing import NamedTuple

import numpy as np

from tasks.tactical_archive import vision

from .sequence import FrameGate, record


def target_check(*, review, step_index, turn, attempt, scope):
    """Build an additional veto for a reviewed target, never an authorization.

    The caller owns current-step and preceding action receipts. scope(sample)
    must independently return the current non-personal attempt token and local
    privacy decision. Do not infer those from a profile or the visible turn.
    """
    from .replay import load_review

    steps = load_review(review)["steps"]
    if (type(step_index) is not int or not 0 <= step_index < len(steps)
            or type(turn) is not int or turn < 1 or type(attempt) is not str or not attempt.strip()):
        raise ValueError("Missing step, turn or attempt")
    step = steps[step_index]
    actor, form, slot = step["actor"], step["form"], step["skill"]
    target = step["target"]
    left, top, right, bottom = vision.DEFAULT_PROFILE["areas"][target]
    point = [(left + right) // 2, (top + bottom) // 2]

    def validate(sample):
        obs = vision.observe(sample.image, profile=vision.DEFAULT_PROFILE, t_ms=0)
        current = scope(sample)
        if (not isinstance(current, dict) or current.get("attempt") != attempt
                or current.get("private") is not True):
            return False
        return (obs.get("phase") == "manual" and obs.get("event") == "selected"
                and type(obs.get("turn")) is int and obs["turn"] == turn
                and obs.get("actor") == actor and obs.get("form") == form
                and type(obs.get("skill")) is int and obs["skill"] == slot
                and obs.get("soulburn") is step["soulburn"]
                and vision.matches_full_bar(obs)
                and obs["available"].get(slot) is True
                and obs.get("target") == target
                and obs.get("targets", {}).get(target) == point
                and vision.approved_position(sample.image, obs, target) == tuple(point))

    return validate


class _CommandPermit(NamedTuple):
    """One command only. No external callback after the final timeout setter."""
    valid_until_ns: int
    cancelled: threading.Event

    def check(self, now, deadline):
        if now >= deadline:
            raise TimeoutError("Stale screenshot")
        if now >= self.valid_until_ns or self.cancelled.is_set():
            raise PermissionError("Entry transport revoked")


def raw_screenshot(serial, *, authorized, timeout_ms=1500, trace=None, high_resolution=False,
                   entry_deadline_ns=None, command_guard=None):
    """Single raw screencap through an existing local ADB server.

    Check binding, consent and foreground before transfer, before copying and
    before returning. No daemon startup, reconnection, fallback or input.
    """
    if (not isinstance(serial, str) or not serial.isascii() or not serial.isprintable()
            or not 1 <= len(serial) <= 128 or serial.strip() != serial
            or type(timeout_ms) is not int or not 1 <= timeout_ms <= 1500):
        raise ValueError("Explicit binding and bounded timeout required")
    clock = time.perf_counter_ns if high_resolution else time.monotonic_ns
    start = clock()
    deadline = start + timeout_ms * 1_000_000
    if (entry_deadline_ns is not None or command_guard is not None) and (
            not high_resolution or type(entry_deadline_ns) is not int or not callable(command_guard)):
        raise ValueError("Entry requires a bounded high-resolution guard")

    def expired(now):
        # Arrival exactly on a continuity boundary is valid. A new transfer
        # requires positive remaining time and the raw deadline is exclusive.
        return now >= deadline or (entry_deadline_ns is not None and now > entry_deadline_ns)

    row = {"phase": "precheck", "start_ns": start}
    try:
        if authorized(serial) is not True:
            raise PermissionError("Capture denied")
        row["phase"] = "transfer"
        if entry_deadline_ns is not None:
            # No positive wait remains at equality. Do not even open a channel.
            until = min(deadline, entry_deadline_ns)
            row["deadline_ns"] = until
            row["transfer_check_ns"] = clock()
            if row["transfer_check_ns"] >= until:
                raise TimeoutError("Entry transport expired")
            row["transfer_ns"] = row["transfer_check_ns"]
            data = _read_rgba(serial, until, clock, command_guard=command_guard)
        else:
            if trace is not None:
                row["transfer_ns"] = clock()
            data = _read_rgba(serial, deadline, clock) if high_resolution else _read_rgba(serial, deadline)
        row["phase"] = "recheck"
        if trace is not None:
            row["recheck_ns"] = clock()
        if authorized(serial) is not True:
            raise PermissionError("Session changed")
        row["phase"] = "before_copy"
        row["before_copy_ns"] = clock()
        if expired(row["before_copy_ns"]):
            raise TimeoutError("Stale screenshot")
        row["phase"] = "copy"
        if trace is not None:
            row["copy_ns"] = row["before_copy_ns"]
        image = np.frombuffer(data, np.uint8).reshape(720, 1280, 4)[:, :, :3].copy()
        row["phase"] = "final_check"
        row["check_ns"] = clock()
        if expired(row["check_ns"]):
            raise TimeoutError("Stale screenshot")
        allowed = authorized(serial)
        row["verified_ns"] = clock()
        if allowed is not True:
            raise PermissionError("Session changed")
        if expired(row["verified_ns"]):
            raise TimeoutError("Stale screenshot")
        return image
    except BaseException as exc:
        row["error"] = type(exc).__name__
        raise
    finally:
        if trace is not None:
            row["finish_ns"] = clock()
            trace.append(row)


def _read_rgba(serial, deadline, clock=None, *, command_guard=None):

    def remaining():
        left = deadline - (clock or time.monotonic_ns)()
        if left <= 0:
            raise TimeoutError("Stale screenshot")
        return left / 1e9

    with socket.create_connection(("127.0.0.1", 5037), timeout=remaining()) as channel:
        def receive(count):
            data = bytearray(count)
            view = memoryview(data)
            while view:
                channel.settimeout(remaining())
                n = channel.recv_into(view)
                if not n:
                    raise ValueError("Truncated raw screenshot")
                view = view[n:]
            return data

        for command in (f"host:transport:{serial}", "exec:screencap"):
            payload = f"{len(command):04x}{command}".encode("ascii")
            channel.settimeout(remaining())
            if command_guard is not None:
                # Account for connection, transport selection and the final
                # guard itself. Never grant a fresh timeout to the command.
                remaining()
                permit = command_guard()
                if type(permit) is not _CommandPermit or type(permit.valid_until_ns) is not int:
                    raise PermissionError("Entry transport revoked")
                now = clock()
                permit.check(now, deadline)
                channel.settimeout((min(deadline, permit.valid_until_ns) - now) / 1e9)
                # settimeout itself can yield. Only local reads until sendall.
                permit.check(clock(), deadline)
            channel.sendall(payload)
            if receive(4) != b"OKAY":
                raise OSError("Bound screenshot backend refused")
        if struct.unpack_from("<III", receive(16)) != (1280, 720, 1):
            raise ValueError("Unexpected raw frame layout")
        data = receive(1280 * 720 * 4)
        channel.settimeout(remaining())
        if channel.recv(1):
            raise ValueError("Unexpected frame suffix")
    return data


class BoundBattleCapture:
    """One pre-bound raw source, a single recording and optional supervised input.

    The caller provides bounded session/ownership checks and an independent screen
    scope check. No device discovery, navigation, plan, input driver or retry here.
    cancel() is sticky and never waits on the sampling lock.
    """

    def __init__(self, serial, *, authorized, guard, in_scope, trace=None):
        self._serial = serial
        self._authorized = authorized
        self._guard = guard
        self._in_scope = in_scope
        self._trace = trace
        self._gate = FrameGate(trace=trace)
        self._cancelled = threading.Event()
        self._dispatching = threading.local()
        self._once = threading.Lock()
        self._manual = None

    def cancel(self):
        self._cancelled.set()

    def _allowed(self):
        return (not self._cancelled.is_set() and self._guard() is True
                and not self._cancelled.is_set())

    def _visible(self, serial):
        return (serial == self._serial and self._allowed()
                and self._authorized(serial) is True and self._allowed())

    def _take(self):
        return raw_screenshot(self._serial, authorized=self._visible, trace=self._trace)

    def _mark_manual(self, sample):
        self._manual = sample

    def run(self, directory, *, seconds=600, fps=12, on_manual=None):
        """Optionally notify an independently authorized owner after a manual frame.

        No action is implicit. The bounded callback runs outside the sampling
        lock and its entire cost counts towards the next frame interval.
        """
        def notify(sample):
            if self._manual is sample and not self._cancelled.is_set():
                on_manual(sample)

        return self._run(directory, seconds, fps, notify if on_manual is not None else None)

    def _run(self, directory, seconds, fps, approved):
        if not self._once.acquire(blocking=False):
            raise RuntimeError("Bound capture already used")
        try:
            return _record_battle(directory, self._take, guard=self._allowed,
                                  in_scope=self._in_scope, seconds=seconds, fps=fps,
                                  gate=self._gate, manual=self._mark_manual,
                                  on_approved=approved)
        finally:
            self.cancel()
            self._gate.close()
            self._manual = None

    def dispatch(self, *, validate, send, expected=None):
        """Validate just this sample outside the lock, then recheck before sending.

        The owner must verify the full intended operation on the supplied sample.
        A negative result is never a retry instruction. See the gate trace to
        distinguish obsolete plans from unconfirmed synchronous calls.
        """
        if getattr(self._dispatching, "active", False):
            self.cancel()
            raise RuntimeError("Capture callback reentry")
        self._dispatching.active = True
        try:
            return self._dispatch(validate, send, expected)
        finally:
            self._dispatching.active = False

    def _dispatch(self, validate, send, expected):
        sample = self._gate.latest
        if expected is not None and sample is not expected:
            return False
        if sample is None or sample is not self._manual or self._cancelled.is_set():
            return False
        try:
            # The first scope decision only authorized recording. The host
            # may withdraw privacy/ownership while recognition is in progress.
            # Reassess the exact sample outside the lock. The fast guard
            # rechecks live authorization under lock after the foreground call.
            if validate(sample) is not True or not self._allowed() or self._in_scope(sample) is not True:
                self.cancel()
                return False
            return self._gate.dispatch(sample, foreground=lambda: self._visible(self._serial),
                                       send=lambda: send(sample))
        except BaseException:
            self.cancel()
            raise


def record_battle(directory, screenshot, *, guard, in_scope, seconds=600, fps=12, trace=None):
    """Record from a verified matchup to a verified result, with no input or export.

    The owner must check identity, foreground, ownership, cancellation and
    privacy. in_scope(sample) must independently approve each screen, including
    loading and animation frames. No project device, retries or scheduler here.
    """
    return _record_battle(directory, screenshot, guard=guard, in_scope=in_scope,
                          seconds=seconds, fps=fps, gate=FrameGate(trace=trace))


def _record_battle(directory, screenshot, *, guard, in_scope, seconds, fps, gate, manual=None,
                   on_approved=None):
    origin = None
    in_battle = False

    def classify(sample):
        nonlocal origin, in_battle
        if manual is not None:
            manual(None)
        if in_scope(sample) is not True:
            return "stop"
        if origin is None:
            if not vision.verify_lineup(sample.image):
                return "stop"
            origin = sample.returned_ns
            return "keep"
        obs = vision.observe(sample.image, profile=vision.DEFAULT_PROFILE,
                             t_ms=(sample.returned_ns - origin) // 1_000_000)
        evidence = obs["evidence"]
        if "lineup_verified" in evidence and (in_battle or not evidence["lineup_verified"]):
            return "stop"
        if obs["phase"] == "auto":
            return "stop"
        if obs["phase"] == "manual" and obs["event"] == "ready":
            if not in_battle and obs["turn"] != 1:
                return "stop"
            in_battle = True
        if (manual is not None and in_battle and obs["phase"] == "manual"
                and obs["event"] in ("ready", "selected")):
            manual(sample)
        if obs["phase"] == "result":
            return "result" if in_battle and evidence.get("result_confirmed") is True else "stop"
        return "keep"

    return record(directory, screenshot, guard=guard, observe=classify, seconds=seconds, fps=fps,
                  gate=gate, on_approved=on_approved)
