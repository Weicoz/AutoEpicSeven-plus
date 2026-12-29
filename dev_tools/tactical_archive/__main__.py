"""Command line for local Tactical Archive analysis."""

import argparse
import json
import sys
from pathlib import Path

import av
import cv2

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dev_tools.tactical_archive.media import local_path
from dev_tools.tactical_archive.video import analyze, preview_hints


def _recorded(path):
    observations = {}
    for row in json.loads(local_path(path).read_text(encoding='utf-8-sig')):
        if row['t_ms'] in observations or type(row['t_ms']) is not int:
            raise ValueError('回放观察需要唯一整数时标')
        observations[row['t_ms']] = row

    def replay(image, *, profile, t_ms):
        return observations.get(t_ms, {})

    return replay


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='本地解析战术档案录像，输出只供复核的候选步骤。',
        epilog='帧清单示例 {"frames":[{"file":"001.jpg","t_ms":123,"cut":false}]}。帧引用从零开始。',
    )
    parser.add_argument('source', help='本机视频或带毫秒时标的图片清单')
    parser.add_argument('--out', help='新建结果文件，省略则输出至终端')
    parser.add_argument('--max-gap-ms', type=int, default=1500, help='断开上下文的最大帧间隔，默认 1500 毫秒')
    parser.add_argument('--crop', type=int, nargs=4, metavar=('X', 'Y', 'RIGHT', 'BOTTOM'),
                        help='固定内容边界，默认按黑边识别，右下边界不含')
    parser.add_argument('--preview-hints', action='store_true', help='单列已有公开预览提示，不参与判定')
    parser.add_argument('--observations', help='改用已有观察列表，按毫秒时标匹配，仅供回放')
    args = parser.parse_args(argv)
    try:
        if args.observations:
            observer, profile = _recorded(args.observations), {}
        else:
            from module.config import server

            server.server, server.lang = 'OVERSEA-Play', 'global_cn'
            from tasks.tactical_archive import vision

            observer, profile = vision.observe, vision.DEFAULT_PROFILE

        report = analyze(args.source, observer=observer, profile=profile,
                         max_gap_ms=args.max_gap_ms, crop=args.crop)
        report['observer'] = 'recorded' if args.observations else 'vision'
        if args.preview_hints:
            report['preview'] = preview_hints()
        output = json.dumps(report, ensure_ascii=False, allow_nan=False)
        if args.out:
            with local_path(args.out).open('x', encoding='utf-8', newline='\n') as target:
                target.write(output + '\n')
        else:
            print(output)
    except FileExistsError:
        parser.error('输出文件已存在，请另选文件名')
    except (OSError, ValueError, KeyError, TypeError, ImportError, av.FFmpegError, cv2.error) as exc:
        parser.error(f'解析失败（{type(exc).__name__}），请检查文件、时标、内容边界和识别模块')


if __name__ == '__main__':
    main()
