"""Offline harmonica karaoke: compact chart + original + backing -> timed notes, MIDI and video."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from subtitles import make_ass, video
import workflow


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def main():
    # 双击启动和拖入一个目录进入桌面界面；其余参数交给命令行解析器。
    if len(sys.argv) == 1 or (len(sys.argv) == 2 and Path(sys.argv[1]).is_dir()):
        from launcher import start
        return start(sys.argv[1] if len(sys.argv) == 2 else "")
    parser = argparse.ArgumentParser(description="Offline numbered-notation karaoke for harmonica.")
    cmds = parser.add_subparsers(dest="action", required=True)
    workflow.register(cmds)
    render = cmds.add_parser("render", help="edited notes.json -> ASS/MP4, without realigning")
    render.add_argument("json", type=Path)
    render.add_argument("--output", type=Path, help="default: score.ass next to notes.json")
    render.add_argument("--backing", type=Path, help="override saved backing path for video export")
    render.add_argument("--placement", choices=("center", "karaoke"),
                        help="centre both rows or alternate upper-left / lower-right")
    render.add_argument("--font-size", type=int, help="compact score size in 1080p pixels")
    render.add_argument("--x", type=int, help="centre of the note grid (default 960)")
    render.add_argument("--y", type=int, help="centre of the upper row")
    render.add_argument("--background", type=Path, help="still background image for MP4 export")
    render.add_argument("--intro-seconds", type=float, help="add silent lead-in before the source audio")
    render.add_argument("--lead", type=float, default=2.0, help="seconds of preview when the slot is free")
    render.add_argument("--fade", type=int, default=160, help="row transition in milliseconds")
    render.add_argument("--video", action="store_true", help="also burn an MP4")
    render.add_argument("--background-video", type=Path, help="looping video background")
    render.add_argument("--alpha", action="store_true", help="export score_alpha.mov (ProRes 4444 + alpha)")
    render.add_argument("--alpha-preview", action="store_true", help="export score_alpha.webm (VP9 + alpha)")
    render.add_argument("--alpha-png", action="store_true", help="export a PNG sequence with alpha")
    sheet = cmds.add_parser("jianpu", help="export a printable numbered score (PNG pages)")
    sheet.add_argument("project", type=Path, help="project folder or notes.json")
    sheet.add_argument("--out", type=Path, help="default: next to notes.json")
    sheet.add_argument("--title", help="title on the sheet (default: song folder name)")
    sheet.add_argument("--pdf", action="store_true", help="also merge the pages into one PDF")
    args = parser.parse_args()
    if args.action == "auto":
        return workflow.run(args)
    if args.action == "review":
        from review import serve
        return serve(args.project, args.no_browser, args.original)
    if args.action == "jianpu":
        from jianpu import render_file
        source = args.project if args.project.suffix.lower() == ".json" else args.project / "notes.json"
        for path in render_file(source, args.out, args.title, pdf=args.pdf):
            print(path.resolve())
        return
    # render 只消费已有的时间表，不再分析音频。
    layout = {k: getattr(args, k) for k in ("font_size", "x", "y", "placement") if getattr(args, k) is not None}
    data = read_json(args.json)
    if args.intro_seconds is not None:
        data["intro_seconds"] = args.intro_seconds
    ass = args.output or args.json.with_name("score.ass")
    body = make_ass(data, args.lead, args.fade, layout)
    ass.parent.mkdir(parents=True, exist_ok=True)
    ass.write_text(body, encoding="utf-8-sig")
    print(ass.resolve())
    title = data.get("title") or args.json.parent.parent.name
    intro = data.get("intro_seconds", 0)
    if args.alpha:
        master = ass.with_name(f"{title} 透明通道.mov")
        video(ass, None, master, data["duration"], intro=intro, alpha=True)
        print(master.resolve())
    if args.alpha_preview:
        preview = ass.with_name(f"{title} 透明通道.webm")
        video(ass, None, preview, data["duration"], intro=intro, preview=True)
        print(preview.resolve())
    if args.alpha_png:
        folder = ass.with_name(f"{title} PNG序列")
        video(ass, None, folder, data["duration"], intro=intro, png=True)
        print(folder.resolve())
    if args.video:
        asset_root = args.json.parent
        backing = args.backing or (asset_root / data["backing"])
        mp4 = ass.with_suffix(".mp4")
        background = args.background_video or args.background
        if not background and data.get("background"):
            background = asset_root / data["background"]
        is_video = background is not None and background.suffix.lower() in workflow.VIDEOS
        video(ass, backing, mp4, data["duration"],
              None if is_video else background, intro,
              background_video=background if is_video else None)
        print(mp4.resolve())


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, ZeroDivisionError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
