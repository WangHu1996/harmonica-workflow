"""Offline harmonica karaoke: compact chart + original + backing -> timed notes, MIDI and video."""
import argparse
import subprocess
import sys
from pathlib import Path

from core import workflow
from core.project import read_project
from exports.subtitles import badge_event, make_ass, video


def main():
    # 双击启动和拖入一个目录优先进入独立窗口；其余参数交给命令行解析器。
    if len(sys.argv) == 1 or (len(sys.argv) == 2 and Path(sys.argv[1]).expanduser().is_dir()):
        from web.studio import serve
        return serve(sys.argv[1] if len(sys.argv) == 2 else "", desktop=True)
    parser = argparse.ArgumentParser(description="Offline numbered-notation karaoke for harmonica.")
    cmds = parser.add_subparsers(dest="action", required=True)
    workflow.register(cmds)
    studio = cmds.add_parser("studio", help="open the local workbench")
    studio.add_argument("folder", nargs="?", default="")
    display = studio.add_mutually_exclusive_group()
    display.add_argument("--no-browser", action="store_true", help="print the local URL without opening it")
    display.add_argument("--window", action="store_true", help="open a standalone WebView2 window on Windows")
    evaluate = cmds.add_parser("evaluate", help="compare automatic MIDI timing against calibrated songs")
    evaluate.add_argument("folder", type=Path, help="包含各歌曲文件夹的目录，例如 local")
    evaluate.add_argument("--save-profile", type=Path, help="用全部定稿拟合后写入指定 JSON")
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
    render.add_argument("--fps", type=int, default=30)
    render.add_argument("--size", default="1920x1080")
    render.add_argument("--badge", action="store_true")
    render.add_argument("--fit", choices=("cover", "contain", "stretch", "blur", "tile",
                             "铺满（裁切）", "完整（黑边）", "拉伸", "模糊铺底", "平铺"),
                        default="cover")
    sheet = cmds.add_parser("jianpu", help="export a printable numbered score (PNG pages)")
    sheet.add_argument("project", type=Path, help="project folder or notes.json")
    sheet.add_argument("--out", type=Path, help="default: next to notes.json")
    sheet.add_argument("--title", help="title on the sheet (default: song folder name)")
    sheet.add_argument("--pdf", action="store_true", help="also merge the pages into one PDF")
    pre = cmds.add_parser("preview", help="render one frame of the score for a quick style check")
    pre.add_argument("json", type=Path)
    pre.add_argument("--time", type=float, help="seconds (default: one second into the first phrase)")
    pre.add_argument("--style", choices=tuple(workflow.STYLES), default="默认")
    pre.add_argument("--font-size", type=int)
    pre.add_argument("--size", default="1920x1080")
    pre.add_argument("--badge", action="store_true")
    pre.add_argument("--fit", choices=("cover", "contain", "stretch", "blur", "tile",
                             "铺满（裁切）", "完整（黑边）", "拉伸", "模糊铺底", "平铺"),
                     default="cover")
    pre.add_argument("--background", type=Path)
    pre.add_argument("--background-video", type=Path)
    pre.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.action == "studio":
        from web.studio import serve
        return serve(args.folder, args.no_browser, desktop=args.window)
    if args.action == "evaluate":
        from audio.evaluate_timing import evaluate_folder
        return evaluate_folder(args.folder, args.save_profile)
    if args.action == "preview":
        from exports.subtitles import preview as preview_frame
        data = read_project(args.json)
        data.setdefault("title", args.json.parent.parent.name)
        layout = dict(workflow.STYLES.get(args.style, {}))
        if args.font_size:
            layout["font_size"] = int(args.font_size)
        if args.badge:
            layout["badge"] = True
        layout = layout or None
        ass = args.json.with_name("score.ass")
        body = make_ass(data, 2.4, 160, layout)
        badge_data = ({**data, "layout": {**(data.get("layout") or {}), "badge": True}}
                      if args.badge else data)
        body += badge_event(badge_data, data["duration"] + float(data.get("intro_seconds") or 0))
        ass.write_text(body, encoding="utf-8-sig")
        picture = args.background_video or args.background
        if not picture and data.get("background"):
            picture = args.json.parent / data["background"]
        is_video = args.background_video is not None or (
            picture is not None and picture.suffix.lower() in workflow.VIDEOS)
        moment = args.time if args.time is not None else min(n["start"] for n in data["notes"]) + 1.0
        target = args.out or args.json.with_name("样式预览.png")
        preview_frame(ass, target, moment,
                      None if is_video else picture, picture if is_video else None, args.size,
                      args.fit)
        print(target.resolve())
        return
    if args.action == "auto":
        return workflow.run(args)
    if args.action == "review":
        from web.review import serve
        return serve(args.project, args.no_browser, args.original, practice=args.practice)
    if args.action == "jianpu":
        from exports.jianpu import render_file
        source = args.project if args.project.suffix.lower() == ".json" else args.project / "notes.json"
        for path in render_file(source, args.out, args.title, pdf=args.pdf):
            print(path.resolve())
        return
    # render 只消费已有的时间表，不再分析音频。
    layout = {k: getattr(args, k) for k in ("font_size", "x", "y", "placement") if getattr(args, k) is not None}
    data = read_project(args.json)
    if args.intro_seconds is not None:
        data["intro_seconds"] = args.intro_seconds
    ass = args.output or args.json.with_name("score.ass")
    body = make_ass(data, args.lead, args.fade, layout)
    if getattr(args, "badge", False):
        body += badge_event({**data, "layout": {**(data.get("layout") or {}), "badge": True}},
                            data["duration"] + float(data.get("intro_seconds") or 0))
    ass.parent.mkdir(parents=True, exist_ok=True)
    ass.write_text(body, encoding="utf-8-sig")
    print(ass.resolve())
    title = data.get("title") or args.json.parent.parent.name
    intro = data.get("intro_seconds", 0)
    if args.alpha:
        master = ass.with_name(f"{title} 透明通道.mov")
        video(ass, None, master, data["duration"], intro=intro, alpha=True, size=args.size, fps=args.fps)
        print(master.resolve())
    if args.alpha_preview:
        preview = ass.with_name(f"{title} 透明通道.webm")
        video(ass, None, preview, data["duration"], intro=intro, preview=True, size=args.size, fps=args.fps)
        print(preview.resolve())
    if args.alpha_png:
        folder = ass.with_name(f"{title} PNG序列")
        video(ass, None, folder, data["duration"], intro=intro, png=True, size=args.size, fps=args.fps)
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
              background_video=background if is_video else None,
              size=args.size, fps=args.fps, fit=args.fit)
        print(mp4.resolve())


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, ZeroDivisionError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
