"""命令组装：界面只负责收集字段，这里拼 argv，便于单测与复用。"""
FITS = ("cover", "contain", "stretch", "blur", "tile",
        "铺满（裁切）", "完整（黑边）", "拉伸", "模糊铺底", "平铺")


def _pair(argv, flag, value):
    if value is not None and str(value).strip() != "":
        argv += [flag, str(value)]
    return argv


def auto_argv(exe, root, out, *, score=None, original=None, backing=None,
              background=None, background_video=False, title=None,
              style="默认", font_size=None, fps="30", size="1920x1080", fit="cover",
              badge=False, export=None, record=None, no_video=False):
    """`auto` 的参数表；export 为逗号分隔的导出子集。"""
    argv = list(exe) + ["auto", str(root), "--out", str(out)]
    for flag, value in (("--score", score), ("--original", original), ("--backing", backing),
                        ("--title", title), ("--style", style), ("--font-size", font_size),
                        ("--fps", fps), ("--size", size), ("--fit", fit)):
        argv = _pair(argv, flag, value)
    if background:
        argv += ["--background-video" if background_video else "--background", str(background)]
    if badge:
        argv.append("--badge")
    if export:
        argv += ["--export", export]
    if record:
        argv += ["--record", str(record)]
    if no_video:
        argv.append("--no-video")
    return argv


def render_argv(exe, json_path, *, fps="30", size="1920x1080", fit="cover", badge=False,
                mode=None):
    """`render` 的参数表；mode 取 alpha/alpha_preview/alpha_png 之一。"""
    argv = list(exe) + ["render", str(json_path)]
    argv = _pair(argv, "--fps", fps)
    argv = _pair(argv, "--size", size)
    argv = _pair(argv, "--fit", fit)
    if badge:
        argv.append("--badge")
    if mode:
        argv.append("--" + mode.replace("_", "-"))
    return argv


def jianpu_argv(exe, out, *, pdf=False, title=None):
    argv = list(exe) + ["jianpu", str(out)]
    if pdf:
        argv.append("--pdf")
    return _pair(argv, "--title", title)


def preview_argv(exe, json_path, *, style="默认", font_size=None, size="1920x1080",
                 fit="cover", background=None, background_video=False, badge=False):
    argv = list(exe) + ["preview", str(json_path)]
    for flag, value in (("--style", style), ("--font-size", font_size),
                        ("--size", size), ("--fit", fit)):
        argv = _pair(argv, flag, value)
    if background:
        argv += ["--background-video" if background_video else "--background", str(background)]
    if badge:
        argv.append("--badge")
    return argv
