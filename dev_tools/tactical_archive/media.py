"""Local, presentation-ordered RGB frames. No screenshots or media are written."""

import json
from pathlib import Path, PureWindowsPath

import av
import cv2
import numpy as np


def local_path(value):
    name = str(value)
    if '://' in name or name.replace('\\', '/').startswith('//') or ':' in PureWindowsPath(name).name:
        raise ValueError('仅支持本机文件')
    path = Path(value).resolve()
    if path.as_posix().startswith('//'):
        raise ValueError('仅支持本机文件')
    return path


def _open_video(stream):
    """Read file-like bytes only. Disable nested playlist and external protocol access."""
    options = {'format_whitelist': 'mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,flv,mpegts',
               'protocol_whitelist': 'none'}
    return av.open(stream, mode='r', options=options)


def sample_video(source, times, size):
    """Sparse guide markers, not a continuous replay: never infer intervening inputs."""
    with local_path(source).open('rb') as stream, _open_video(stream) as container:
        if not container.streams.video:
            raise ValueError('缺少视频轨道')
        video = container.streams.video[0]
        video.thread_count = 1
        previous = None
        for at in times:
            if previous is None or at - previous > 2000:
                container.seek(int(at / 1000 / video.time_base), stream=video)
                frames = container.decode(video)
            for frame in frames:
                if frame.pts is None or frame.is_corrupt:
                    raise ValueError(f'{at}ms：缺少呈现时标或画面损坏')
                stamp = round(frame.pts * frame.time_base * 1000)
                if stamp >= at:
                    if stamp - at > 40 or (frame.width, frame.height) != tuple(size):
                        raise ValueError(f'{at}ms：时标或画幅与来源不符')
                    yield frame.to_ndarray(format='rgb24')
                    previous = stamp
                    break
            else:
                raise ValueError(f'{at}ms：录像提前结束')


def decode(stream):
    with _open_video(stream) as container:
        if not container.streams.video:
            raise ValueError('缺少视频轨道')
        for frame in container.decode(video=0):
            if frame.pts is None or frame.time_base is None:
                raise ValueError('视频缺少呈现时标，无法按帧率推算')
            yield {
                't_ms': round(frame.pts * frame.time_base * 1000),
                'pts': frame.pts,
                'time_base': str(frame.time_base),
                'image': frame.to_ndarray(format='rgb24'),
                'corrupt': frame.is_corrupt,
            }


def read_frames(source):
    """JSON manifests contain frames [{file, t_ms, cut?}] relative to the manifest."""
    path = local_path(source)
    if path.suffix.lower() == '.partial':
        raise ValueError('不读取未完成的帧序列')
    if path.suffix.lower() == '.e7frames':
        from .sequence import read_sequence
        yield from read_sequence(path)
        return
    if path.suffix.lower() != '.json':
        with path.open('rb') as stream:
            yield from decode(stream)
        return

    entries = json.loads(path.read_text(encoding='utf-8-sig'))['frames']
    if not isinstance(entries, list):
        raise TypeError('帧清单应为有序列表')
    for item in entries:
        name = item['file']
        relative = PureWindowsPath(name)
        if relative.anchor or '..' in relative.parts or ':' in name:
            raise ValueError('图片应位于清单目录内')
        file = local_path(path.parent / name)
        if not file.is_relative_to(path.parent) or file.suffix.lower() not in ('.png', '.jpg', '.jpeg', '.webp'):
            raise ValueError('请使用清单目录内的本地图片')
        data = file.read_bytes()
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
        yield {'t_ms': item['t_ms'], 'cut': item.get('cut', False),
               'image': None if image is None else cv2.cvtColor(image, cv2.COLOR_BGR2RGB)}


def _aspect_ok(width, height):
    return width > 0 and height > 0 and abs(width - height * 16 / 9) <= max(2, width * 0.008)


def normalize(image, crop=None, *, previous=None):
    """Return a 1280x720 RGB image and exclusive source bounds. Reject stretched layouts."""
    if image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError('需要三通道八位彩色数组')
    height, width = image.shape[:2]
    if crop is not None:
        x, y, right, bottom = crop
        if not (0 <= x < right <= width and 0 <= y < bottom <= height and _aspect_ok(right - x, bottom - y)):
            raise ValueError('内容区超出画面或宽高比不符')
    else:
        # A dark scene must not move the HUD. Use the visible box only if it matches
        # the game aspect and has near-black margins. Otherwise trust native 16:9.
        x, y, right, bottom = 0, 0, width, height
        lit = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY) > 20
        if not (lit[0].any() and lit[-1].any() and lit[:, 0].any() and lit[:, -1].any()):
            box = cv2.boundingRect(lit.view(np.uint8))
            left, top, w, h = box
            # In a padded recording a dark banner can also eat into the
            # detected content. Reuse geometry only when this frame still
            # has the same black exterior and almost the same lit bounds.
            # Never reuse any observation from inside the previous frame.
            if previous is not None and previous != [0, 0, width, height]:
                px, py, pr, pb = previous
                slack = round(0.025 * min(width, height))
                margins = (left - px, top - py, pr - left - w, pb - top - h)
                if all(0 <= delta <= slack for delta in margins):
                    return normalize(image, crop=previous)
            # A skill banner can dim the last few rows of a native frame.
            # Cropping those rows shifts tiny caption templates and splits the
            # control window. Require four real margins on a 16:9 canvas.
            inset = min(left, top, width - left - w, height - top - h)
            if _aspect_ok(w, h) and w >= 160 and (
                not _aspect_ok(width, height) or inset >= max(4, round(height * 0.015))
            ):
                x, y, right, bottom = left, top, left + w, top + h
        if not _aspect_ok(right - x, bottom - y):
            return None, None
    area = image[y:bottom, x:right]
    if area.shape[:2] != (720, 1280):
        interpolation = cv2.INTER_AREA if area.shape[1] > 1280 else cv2.INTER_LINEAR
        area = cv2.resize(area, (1280, 720), interpolation=interpolation)
    return np.ascontiguousarray(area), [x, y, right, bottom]
