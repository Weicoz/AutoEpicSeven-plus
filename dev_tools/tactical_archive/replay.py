"""Offline review and rehearsal. Never dispatch input or save decoded screens."""

import argparse
import json
import sys
from copy import deepcopy
from pathlib import Path

import av
import cv2
import numpy as np

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dev_tools.tactical_archive.media import local_path, normalize, read_frames
from dev_tools.tactical_archive.video import FIELDS, analyze_frames, over_interval
from tasks.tactical_archive.engine import LINEUP, STAGE, validate_job


def load_review(document):
    """A global switch alone cannot approve untouched candidate rows."""
    job = deepcopy(document)
    if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
        raise TypeError("Invalid review")
    for number, step in enumerate(job["steps"], 1):
        checked = step.pop("confirmed", None) if isinstance(step, dict) else None
        if (
            not isinstance(checked, list)
            or len(checked) != len(FIELDS)
            or not all(field in checked for field in FIELDS)
        ):
            raise ValueError(f"Unconfirmed fields at step {number}")
        # Review notes describe the original clip, not the operator's decision.
        # Drop them only from this private execution copy. validate_job still
        # requires an actual value of the correct type for every checked field.
        step.pop("unknown", None)
        step.pop("review_flags", None)
    validate_job(job)
    return job


def draft(report):
    if report.get("stage") != STAGE:
        raise ValueError("录像报告缺少期次或与当前审核关卡不符")
    steps = [
        {
            **{key: row[key] for key in FIELDS},
            "confirmed": [],
            "require": [],
            "t_ms": row["t_ms"],
            "evidence": deepcopy(row["evidence"]),
            "unknown": list(row["unknown"]),
            "review_flags": list(row["review_flags"]),
        }
        for row in report["steps"]
    ]
    return {"stage": STAGE, "lineup": deepcopy(LINEUP), "reviewed": False, "steps": steps}


def _entry_frames(frames, receipt):
    """Bind a transport receipt to a verified sequence and two adjacent samples."""
    if not isinstance(receipt, dict):
        raise ValueError("Invalid entry receipt")
    keys = ("source_ns", "request_ns", "started_ns", "ended_ns", "response_ns", "next_request_ns")
    times = [receipt.get(k) for k in keys]
    digest = receipt.get("sequence_digest")
    if (receipt.get("stage") != STAGE or receipt.get("intent") != "entry"
            or receipt.get("exit_observed") is not True or not isinstance(digest, str)
            or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
            or any(type(t) is not int or t <= 0 for t in times)
            or any(a >= b for a, b in zip(times, times[1:]))):
        raise ValueError("Invalid entry receipt")
    first = previous = None
    bound = False
    for item in frames:
        start, end = item.get("request_ns"), item.get("return_ns")
        if (item.get("sequence_digest") != digest or type(start) is not int or type(end) is not int
                or start >= end or end - start > 1_500_000_000
                or (previous is not None and (start < previous or end <= previous))):
            raise ValueError("Wrong entry sequence")
        if first is None:
            first = end
        if item["t_ms"] != (end - first) // 1_000_000:
            raise ValueError("Wrong sequence clock")
        if not bound and end > times[0]:
            if previous != times[0] or start != times[-1]:
                raise ValueError("Unpaired entry receipt")
            bound = True
        yield item
        previous = end
    if not bound:
        raise ValueError("Missing entry frames")


def replay(frames, *, review=None, matchup=None, mode="strict", allow_auto=False, max_gap_ms=1500, crop=None,
           entry=None):
    """One observer for candidate extraction and a separate, optional planner.

    Never join candidates to the job by index. Truncated input can have a
    missing first step. The planner only sees current, verified observations.
    """
    from tasks.tactical_archive import vision
    from tasks.tactical_archive.tactical_archive import TacticalArchive

    if mode == "both" and review is None:
        raise ValueError("Dual rehearsal requires a reviewed job")
    if entry is not None and (review is None or matchup is not None or crop is not None or max_gap_ms != 1500):
        raise ValueError("Entry requires an unmodified sequence, reviewed job and default intervals")
    modes = ("strict", "clear") if mode == "both" else (mode,)
    plans = [TacticalArchive(
        load_review(review) if review is not None else None, mode=name,
        allow_auto=allow_auto and (mode != "both" or name == "clear"), max_gap_ms=max_gap_ms,
    ) for name in modes]
    if matchup is not None:
        for plan in plans:
            plan.preflight(matchup)
    details = {}
    index = None
    observed_index = None
    ack_index = None
    current_image = None
    views = vision.SceneHistory()

    def stream():
        nonlocal index, ack_index, current_image
        previous = None
        last_frame = None
        inputs = frames if entry is None else _entry_frames(frames, entry)
        for index, item in enumerate(inputs):
            if entry is not None and item["return_ns"] == entry["source_ns"]:
                if not vision.verify_lineup(item["image"]):
                    raise ValueError("Entry source is not the verified matchup")
                ack_index = index + 1
            for plan in plans:
                if last_frame is not None and over_interval(item, last_frame, max_gap_ms):
                    plan.stop("time_gap")
                plan.note_time(item["t_ms"], return_ns=item.get("return_ns"))
                if item.get("cut"):
                    plan.stop("cut")
            if any(p.engine and not p.engine.outcome for p in plans):
                image = item.get("image")
                if image is None or item.get("corrupt"):
                    for plan in plans:
                        plan.stop("invalid_frame")
                else:
                    _, bounds = normalize(image, crop, previous=previous)
                    if not bounds:
                        for plan in plans:
                            plan.stop("invalid_frame")
                    elif previous is not None and previous != bounds:
                        for plan in plans:
                            plan.stop("layout_change")
                    previous = bounds
            for plan in plans:
                if plan.engine and plan.engine.outcome:
                    plan.engine.history[-1].setdefault("trigger_ms", item["t_ms"])
            last_frame = item
            current_image = item.get("image")
            yield item
            # The analyzer requests the next item only after deciding whether
            # to observe this one. Count skipped frames, including the last
            # duplicate before EOF. Never preempt a fresh same-frame result.
            for plan in plans:
                if plan.engine and observed_index != index:
                    plan.engine.advance_time(item["t_ms"])
                    if plan.engine.outcome:
                        plan.engine.history[-1].setdefault("trigger_ms", item["t_ms"])

    def accept(obs):
        nonlocal observed_index, ack_index
        observed_index = index
        acknowledged = ack_index is not None and index >= ack_index
        if acknowledged:
            ack_index = None
        # A subtitle and an otherwise frozen scene can survive small unrelated
        # pixel changes. Compare to accepted scenes of the same turn.
        if entry is not None and any(p.engine and not p.engine.outcome for p in plans):
            obs = views.mark(current_image, obs)
        primary = plans[0].rehearse(obs, entry_ack=acknowledged, image=current_image)
        for plan in plans[1:]:
            plan.rehearse(obs, entry_ack=acknowledged, image=current_image)
        for plan in plans:
            if plan.engine and plan.engine.reason and plan.engine.history:
                plan.engine.history[-1].setdefault("trigger_ms", obs["t_ms"])
        evidence = obs["evidence"]
        if obs["event"] != "unknown" or evidence.get("current") == "psyche" or any(key in evidence for key in (
                "matchup", "victory_pending", "loading_gate", "burn_indicators", "cinematic")):
            details[index] = {
                key: evidence[key]
                for key in (
                    "matchup",
                    "loading_gate",
                    "cinematic",
                    "burn_indicators",
                    "trio_check",
                    "position_check",
                    "bar_rejected",
                    "icons",
                    "lineup_verified",
                    "badges",
                    "focus",
                    "charlotte_face",
                    "charlotte_score",
                    "caption",
                    "caption_score",
                    "current",
                    "cancel",
                    "burn_prompt",
                    "victory_pending",
                    "result_confirmed",
                )
                if key in evidence
            }
            for key in ("targets", "resource", "effects", "soulburn_available"):
                if primary.get(key) is not None:
                    details[index][key] = primary[key]

    try:
        report = analyze_frames(
            stream(), observer=vision.observe, profile=plans[0].profile,
            max_gap_ms=max_gap_ms, crop=crop, on_observation=accept
        )
    finally:
        # A victory can stop observation before EOF. Close the source here
        # so that sequence tail errors also reach direct library callers.
        close = getattr(frames, "close", None)
        if callable(close):
            close()
    for i, detail in details.items():
        report["frames"][i]["detail"] = detail
    # Leave candidates identical to the video command, including all flags.
    # Per-frame details and the rehearsal are separate sources of information.
    report.update(stage=STAGE, matchup=plans[0].matchup, rehearsal=plans[0].finish(), observer="vision")
    if entry is not None:
        if not any(f.get("request_ns") == entry["next_request_ns"] for f in report["frames"]):
            raise ValueError("Missing post-entry sample")
        report["entry"] = {"source_ns": entry["source_ns"], "next_request_ns": entry["next_request_ns"],
                           "sequence_digest": entry["sequence_digest"]}
    if mode == "both":
        report["rehearsals"] = {"strict": report["rehearsal"], "clear": plans[1].finish()}
    return report


def _write(path, obj):
    with local_path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(obj, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description="战术档案本地复核与离线演练，不发送设备输入")
    parser.add_argument("source", help="本地视频或带毫秒时标的图片清单")
    parser.add_argument("--out", required=True, help="新建解析报告")
    parser.add_argument("--matchup", help="另附同局对阵页，仅使用已裁好的十六比九内容区")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--draft", help="新建待逐项确认的作业")
    choice.add_argument("--job", help="读取已逐项确认的作业，按本次画面演练")
    parser.add_argument("--mode", choices=("strict", "clear", "both"), default="strict")
    parser.add_argument("--allow-auto", action="store_true", help="只模拟一次自动请求")
    parser.add_argument("--max-gap-ms", type=int, default=1500)
    parser.add_argument("--entry", help="同一无损序列的入场回执，仅用于对阵后加载等待")
    parser.add_argument("--crop", type=int, nargs=4)
    args = parser.parse_args(argv)
    if args.allow_auto and (not args.job or args.mode == "strict"):
        parser.error("模拟自动需指定通关优先模式和作业")
    from module.config import server

    server.server, server.lang = "OVERSEA-Play", "global_cn"
    cv2.setNumThreads(1)
    try:
        out = local_path(args.out)
        if out.exists() or (
            args.draft and (local_path(args.draft).exists() or local_path(args.draft) == out)
        ):
            parser.error("输出文件已存在或重名")
        review = json.loads(local_path(args.job).read_text(encoding="utf-8-sig")) if args.job else None
        if args.job and not isinstance(review, dict):
            raise ValueError("Missing job")
        image = None
        if args.matchup:
            data = local_path(args.matchup).read_bytes()
            image = cv2.cvtColor(cv2.imdecode(np.frombuffer(data, np.uint8), 1), cv2.COLOR_BGR2RGB)
        frames = read_frames(args.source)
        try:
            result = replay(
                frames,
                review=review,
                matchup=image,
                mode=args.mode,
                allow_auto=args.allow_auto,
                max_gap_ms=args.max_gap_ms,
                entry=json.loads(local_path(args.entry).read_text(encoding="utf-8-sig")) if args.entry else None,
                crop=args.crop,
            )
        finally:
            frames.close()
        _write(out, result)
        if args.draft:
            _write(args.draft, draft(result))
        summary = result["rehearsal"]
        print(f"候选 {len(result['steps'])} 手，待查片段 {len(result['gaps'])} 项")
        if summary:
            if "rehearsals" in result:
                for name, run in result["rehearsals"].items():
                    print(f"{name} 确认 {run['completed']} 手，结束原因 {run['reason']}")
                return int(any(run["reason"] != "matched" for run in result["rehearsals"].values()))
            print(f"演练确认 {summary['completed']} 手，结束原因 {summary['reason']}")
            return 0 if summary["reason"] == "matched" else 1
        return 0
    except (OSError, ValueError, KeyError, TypeError, ImportError, av.FFmpegError, cv2.error) as exc:
        parser.error(f"输入或输出无效（{type(exc).__name__}），请检查文件、对阵页、作业确认和时标")


if __name__ == "__main__":
    raise SystemExit(main())
