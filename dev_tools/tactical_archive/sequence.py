"""Bounded private RGB archive. Caller owns the session, foreground and stop policy."""

import hashlib
import os
import shutil
import struct
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass

import lz4.block
import numpy as np

from .media import local_path

_MAGIC = b"E7RGB01\n"
_HEADER = struct.Struct("<IQQI")  # ordinal, request and return (host monotonic ns), compressed size
_SHAPE = (720, 1280, 3)
_RAW = 720 * 1280 * 3
_MAX_BLOCK = _RAW + _RAW // 255 + 16
_NS = 1_000_000_000
_RESERVE = 2_415_919_104
_GAP_NS = 1_500_000_000


class FrameGate:
    """One recording, one producer. Only an approved sample can be used once.

    Recognition and planning are external and never hold the sampling lock.
    All guards and the final synchronous callback must be bounded by the owner.
    Diagnostics contain only phase names, clock readings and exception types.
    """

    def __init__(self, *, trace=None):
        self._lock = threading.Lock()
        self._owner = threading.local()
        self._latest = None
        self._closed = False
        self._last = None
        self._limit = None
        self.trace = trace

    @contextmanager
    def _exclusive(self):
        # A synchronous callback must not wait for its own sampling lock.
        if getattr(self._owner, "active", False):
            self._closed = True
            self._latest = None
            raise RuntimeError("Capture callback reentry")
        with self._lock:
            self._owner.active = True
            try:
                yield
            finally:
                self._owner.active = False

    def _start(self, clock, limit, guard):
        with self._exclusive():
            if self._closed or self._limit is not None:
                raise RuntimeError("Recording gate already used")
            self._clock, self._limit, self._guard = clock, limit, guard

    def close(self):
        with self._exclusive():
            self._closed = True
            self._latest = None

    @property
    def latest(self):
        with self._exclusive():
            return self._latest

    def _check(self):
        if self._closed or self._guard() is not True or self._closed:
            raise PermissionError("Session ended")
        if self._clock() >= self._limit:
            raise TimeoutError("Capture expired")

    def before_limit(self, now_ns):
        """Read the fixed recording deadline without reentering the dispatch lock."""
        return not self._closed and self._limit is not None and now_ns < self._limit

    @contextmanager
    def _locked(self, phase):
        row = dict(phase=phase, waiting_ns=self._clock())
        with self._exclusive():
            row["acquired_ns"] = self._clock()
            try:
                yield row
            except BaseException as exc:
                self._closed = True
                self._latest = None
                row["error"] = type(exc).__name__
                raise
            finally:
                row["leave_ns"] = self._clock()
                if self.trace is not None:
                    self.trace.append(row)

    def _capture(self, screenshot):
        with self._locked("capture") as row:
            self._latest = None
            self._check()
            if self._last is not None and self._clock() - self._last > _GAP_NS:
                row["reason"] = "before_request"
                raise TimeoutError("Frame interval exceeded")
            sample = capture_once(screenshot, clock=self._clock, timing=row,
                                  previous_ns=self._last, deadline_ns=self._limit)
            if sample.returned_ns - sample.requested_ns > _GAP_NS:
                row["reason"] = "backend_gap"
                raise TimeoutError("Stale screenshot")
            if self._last is not None:
                if sample.requested_ns < self._last or sample.returned_ns <= self._last:
                    raise ValueError("Nonmonotonic capture")
                row["interval_ns"] = sample.returned_ns - self._last
                if row["interval_ns"] > _GAP_NS:
                    row["reason"] = "return_gap"
                    raise TimeoutError("Frame interval exceeded")
            self._last = sample.returned_ns
            self._check()
            if self._clock() - sample.returned_ns > _GAP_NS:
                row["reason"] = "observer_stale"
                raise TimeoutError("Observation expired")
            return sample

    def _approve(self, sample, *, terminal):
        with self._exclusive():
            self._check()
            if self._clock() - sample.returned_ns > _GAP_NS:
                raise TimeoutError("Observation expired")
            if not terminal:
                self._latest = sample

    def dispatch(self, sample, *, foreground, send):
        """Commit one previously planned callback. No image analysis in this section."""
        if self._limit is None:
            return False
        with self._locked("dispatch") as row:
            row.update(called=False, acknowledged=False, accepted=False)
            if self._closed or sample is None or sample is not self._latest:
                row["reason"] = "closed" if self._closed else "superseded"
                return False
            self._latest = None
            row["foreground_ns"] = self._clock()
            visible = foreground() is True
            # A foreground query may itself block. Re-read authorization
            # (which includes foreground) and time after that last query.
            row["guard_ns"] = self._clock()
            allowed = self._guard() is True
            now = self._clock()
            row["decision_ns"] = now
            reasons = []
            if not visible:
                reasons.append("foreground")
            if not allowed or self._closed:
                reasons.append("cancelled")
            if now >= self._limit:
                reasons.append("deadline")
            if now < sample.returned_ns or now - sample.requested_ns > _GAP_NS:
                reasons.append("stale")
            if reasons:
                row["rejected"] = reasons
                self._closed = True
                return False
            row.update(send_ns=now, called=True)
            try:
                row["acknowledged"] = send() is True
            except BaseException:
                row["reason"] = "send_exception"
                raise
            finally:
                row["send_end_ns"] = self._clock()
            # Once called, even a rejected or late receipt may represent a
            # real effect. Never return this sample to the pending queue.
            if not row["acknowledged"]:
                reasons.append("delivery_unknown")
            if self._guard() is not True:
                reasons.append("cancelled")
            if self._closed:
                reasons.append("closed")
            checked = self._clock()
            row["receipt_check_ns"] = checked
            if checked >= self._limit:
                reasons.append("deadline")
            if checked < now or checked - sample.requested_ns > _GAP_NS:
                reasons.append("stale")
            if reasons:
                self._closed = True
                row["rejected"] = reasons
                return False
            row["accepted"] = True
            return True


@dataclass(frozen=True)
class Sample:
    requested_ns: int
    returned_ns: int
    image: np.ndarray

    def export_copy(self):
        """Only pass this detached copy to a separate, authorized redaction sink."""
        return self.image.copy()


def capture_once(screenshot, *, clock=time.monotonic_ns, timing=None,
                 previous_ns=None, deadline_ns=None):
    """One existing screenshot callback. The return time is not a device exposure time."""
    start = clock()
    if timing is not None:
        timing["requested_ns"] = start
    # Validate the exact value that would be serialized as the request,
    # rather than relying on the earlier preflight inside the sampling lock.
    if deadline_ns is not None and start >= deadline_ns:
        if timing is not None:
            timing["reason"] = "request_deadline"
        raise TimeoutError("Capture expired")
    if previous_ns is not None:
        if start < previous_ns:
            raise ValueError("Nonmonotonic request")
        if start - previous_ns > _GAP_NS:
            if timing is not None:
                timing["reason"] = "request_gap"
            raise TimeoutError("Frame interval exceeded")
    try:
        image = screenshot()
    finally:
        end = clock()
        if timing is not None:
            timing["backend_end_ns"] = end
    if (not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.shape != _SHAPE
            or type(start) is not int or type(end) is not int or not 0 <= start <= end):
        raise ValueError("Invalid RGB sample or host clock")
    # Device buffers can be reused, and the observer must not paint on the archive.
    raw = np.frombuffer(image.tobytes(), np.uint8).reshape(_SHAPE)
    if timing is not None:
        timing["copied_ns"] = clock()
    return Sample(start, end, raw)


def record(directory, screenshot, *, guard, observe, seconds=600, fps=12,
           clock=time.monotonic_ns, sleep=time.sleep, gate=None, on_approved=None,
           entry_only=False, stages=None):
    """Write one exclusive session. No device creation, settings, controls or export.

    All callbacks must be synchronous and bounded by the caller. guard() checks
    continued authorization and foreground. observe(sample) explicitly returns
    'keep' or 'result' for an in-scope frame, anything else aborts. A partial
    stream never becomes an input, even if the last write or sync overruns.
    An optional FrameGate exposes only fully written, approved, nonterminal
    frames. Pass its exact latest Sample to dispatch after planning outside
    the lock. on_approved runs after releasing the lock, before the next
    capture, even when there is no idle interval. The terminal sample also
    reaches this hook before publication, but can never authorize a dispatch.
    The hook must be bounded.
    Do not reenter the gate from a guard or send callback.
    Optional stages is a plain in-memory list of monotonic timestamps.
    Missing end timestamps identify an interrupted phase. Never log pixels.
    """
    if stages is not None and type(stages) is not list:
        raise TypeError("Expected an in-memory list")
    if not (type(seconds) is int and 1 <= seconds <= 600 and type(fps) is int and 1 <= fps <= 30):
        raise ValueError("Invalid recording bound")
    folder = local_path(directory)
    if guard() is not True:
        raise PermissionError("Capture not authorized")
    budget = (_HEADER.size + _MAX_BLOCK) * seconds * fps
    if shutil.disk_usage(folder.parent).free < max(5_295_919_104, budget + _RESERVE + 4096):
        raise OSError("Insufficient local space")
    folder.mkdir(mode=0o700)
    partial = folder / "raw.partial"
    complete = folder / ("entry.e7frames" if entry_only else "battle.e7frames")
    start = clock()
    limit = start + seconds * _NS
    gate = FrameGate() if gate is None else gate
    gate._start(clock, limit, guard)
    try:
        return _write_session(partial, complete, screenshot, observe, gate, start, limit,
                              seconds, fps, clock, sleep, on_approved, stages)
    finally:
        gate.close()


def _write_session(partial, complete, screenshot, observe, gate, start, limit, seconds, fps, clock, sleep,
                   on_approved, stages=None):
    check = gate._check

    digest = hashlib.sha256()
    due = start
    with partial.open("xb") as stream:
        def write(data):
            check()
            if stream.write(data) != len(data):
                raise OSError("Incomplete sequence write")

        write(_MAGIC)
        for index in range(seconds * fps):
            check()
            if stages is not None:
                row = {"index": index, "due_ns": due, "pace_start": clock()}
                stages.append(row)
            wait = due - clock()
            if wait > 0:
                sleep(wait / _NS)
            if stages is not None:
                row.update(wait_ns=max(0, wait), pace_end=clock())
            check()
            if stages is not None:
                row["space_start"] = clock()
            free = shutil.disk_usage(partial.parent).free
            if stages is not None:
                row["space_end"] = clock()
            if free < _RESERVE + _MAX_BLOCK + 4096:
                raise OSError("Capture reserve reached")
            check()
            sample = gate._capture(screenshot)
            if sample.requested_ns < start:
                raise ValueError("Nonmonotonic capture")
            if stages is not None:
                row["observe_start"] = clock()
            verdict = observe(sample)
            if stages is not None:
                row["observe_end"] = clock()
            if verdict not in ("keep", "result"):
                raise PermissionError("Out of scope")
            check()
            if stages is not None:
                row["write_start"] = clock()
            block = lz4.block.compress(sample.image, store_size=False)
            header = _HEADER.pack(index, sample.requested_ns, sample.returned_ns, len(block))
            write(header)
            write(block)
            digest.update(header)
            digest.update(block)
            if stages is not None:
                row["write_end"] = clock()
            gate._approve(sample, terminal=verdict == "result")
            if stages is not None:
                row["approved_ns"] = clock()
            if on_approved is not None:
                check()
                if stages is not None:
                    row["callback_start"] = clock()
                on_approved(sample)
                if stages is not None:
                    row["callback_end"] = clock()
                check()
            if verdict == "result":
                write(_HEADER.pack(index + 1, start, limit, 0))
                digest.update(_HEADER.pack(index + 1, start, limit, 0))
                write(digest.digest())
                stream.flush()
                os.fsync(stream.fileno())
                break
            # No catch-up burst after a slow backend call.
            due = max(due + _NS // fps, clock())
        else:
            raise TimeoutError("No verified result within frame budget")
    check()
    # Windows rename is exclusive. On POSIX publish by exclusive link inside
    # the same private directory, never by a potentially replacing rename.
    if os.name == "nt":
        os.rename(partial, complete)
    else:
        os.link(partial, complete)
    return complete


def _entries(stream, *, manifest, verify):
    if stream.read(len(_MAGIC)) != _MAGIC:
        raise ValueError("Invalid sequence header")
    digest = hashlib.sha256()
    first = last = begin = None
    for index in range(18_001):
        header = stream.read(_HEADER.size)
        if len(header) != _HEADER.size:
            raise ValueError("Truncated sequence")
        ordinal, start, end, size = _HEADER.unpack(header)
        digest.update(header)
        if ordinal != index:
            raise ValueError("Missing or repeated frame")
        if not size:
            if (not index or not start <= begin <= last < end or end - start > 600 * _NS
                    or stream.read(32) != digest.digest() or stream.read(1)):
                raise ValueError("Invalid sequence trailer")
            if verify:
                manifest.append(digest.digest())
            elif index + 1 != len(manifest) or manifest[-1] != digest.digest():
                raise ValueError("Sequence changed during replay")
            return
        if not 0 < size <= _MAX_BLOCK or start > end or (
                last is not None and (start < last or end <= last)):
            raise ValueError("Invalid frame header")
        block = stream.read(size)
        if len(block) != size:
            raise ValueError("Truncated frame")
        digest.update(block)
        if index == 0:
            begin, first = start, end
        last = end
        if verify:
            manifest.append(digest.digest())
        elif index >= len(manifest) - 1 or digest.digest() != manifest[index]:
            raise ValueError("Sequence changed during replay")
        try:
            raw = lz4.block.decompress(block, uncompressed_size=_RAW)
        except lz4.block.LZ4BlockError as exc:
            raise ValueError("Invalid compressed frame") from exc
        if len(raw) != _RAW:
            raise ValueError("Invalid pixel count")
        if not verify:
            yield {"image": np.frombuffer(raw, np.uint8).reshape(_SHAPE),
                   "sequence_digest": manifest[-1].hex(),
                   "t_ms": (end - first) // 1_000_000, "request_ns": start, "return_ns": end}
    raise ValueError("Sequence too long")


def read_sequence(source):
    path = local_path(source)
    if path.suffix.lower() != ".e7frames":
        raise ValueError("Only published sequences may be read")
    with path.open("rb") as stream:
        # Verify *pixels* too. A correctly hashed but invalid final block must
        # fail before even the first observation, including on early victory.
        manifest = []
        for _ in _entries(stream, manifest=manifest, verify=True):
            pass
        stream.seek(0)
        decoded = _entries(stream, manifest=manifest, verify=False)
        try:
            for frame in decoded:
                yield frame
        finally:
            # When an observer exits at the result, validate the remaining
            # packets against the same first pass without forwarding images.
            for _ in decoded:
                pass
