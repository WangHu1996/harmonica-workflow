import math
import shutil
import os
import subprocess
import tempfile
from itertools import groupby
from fractions import Fraction
from pathlib import Path

from alignment import ffmpeg


# ASS 的逻辑画布是 1920×1080；下面的字幕坐标、描边宽度与字号都以这套坐标为基准。
HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
ScaledBorderAndShadow: yes
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Notes,Arial,80,&H00F5F0E8,&H00F5F0E8,&H00332119,&H88000000,-1,0,0,0,100,100,0,0,1,3,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


# ASS 的事件时间精确到百分秒。动画标签的持续时间使用毫秒，需另行换算。
def clock(cs):
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def event(layer, a, b, tags, text):
    return f"Dialogue: {layer},{clock(a)},{clock(b)},Notes,,0,0,0,,{{{tags}}}{text}"


# 把时值拆成简谱记号：减时线条数、附点、延音线条数。录音里吸附不到标准值的时值不加记号。
def value_marks(beats):
    quarter = Fraction(beats).limit_denominator(64)
    if abs(float(quarter) - beats) > 0.018:
        return 0, 0, 0
    if quarter.denominator == 1 and quarter >= 2:
        return 0, 0, int(quarter) - 1
    if quarter == Fraction(3, 2):
        return 0, 1, 0
    for lines in range(4):
        base = Fraction(1, 2 ** lines)
        if quarter == base:
            return lines, 0, 0
        if quarter == base * Fraction(3, 2):
            return lines, 1, 0
    return 0, 0, 0


def row_schedule(groups, total, lead, fade):
    # 两项分别保存上、下行最早可复用的百分秒。同一位置要等上上句淡出，另一位置可提前预读。
    free = [0, 0]
    lead_cs = round(lead * 100)
    for i, group in enumerate(groups):
        start, end = group[0][0], group[-1][1]
        preview = max(0, start - lead_cs)
        if i and start - groups[i - 1][-1][1] <= lead_cs:
            preview = min(preview, groups[i - 1][0][0])
        preview = max(preview, free[i % 2])
        # 行尾可延续到收音后以完成淡出，但还要给同一行位置的下一句腾出时间。
        tail = min(round(fade / 10), total - end)
        if i + 2 < len(groups):
            tail = min(tail, (groups[i + 2][0][0] - end) // 2)
        finish = end + tail
        free[i % 2] = finish
        yield preview, finish, min(fade, (start - preview) * 10), tail * 10


def rhythmic_row(group, beat, size, cx, max_width=None):
    """Reserve symbol space first, then distribute space by sounding time and rests."""
    available = 2 * min(cx - 80 - size, 1920 - cx - 80)
    if max_width is not None:
        available = min(available, max_width)
    # 无谱转写按起音间隔分配横向空间。先为符号预留最小宽度，再分配长音和休止所需空间。
    floor = [1.04] * (len(group)-1) + [.72]
    extra = []
    for i, (start, end, *_) in enumerate(group):
        until = group[i+1][0] if i+1 < len(group) else end
        beats = (until - start) / beat
        extra.append(max(0., .58 + 1.42 * beats - floor[i]))
    # 短句保留设定字号。长句先压缩可分配的空白，拟合宽度时也允许缩小字号。
    lead_in = .63
    fitted = min(size, math.floor(available / (lead_in + sum(floor) + .60*sum(extra))))
    if fitted < 18:
        raise ValueError("This lyric line cannot fit at a legible size. Adjust its timing or the horizontal centre.")
    slack = max(0., available/fitted - lead_in - sum(floor))
    scale = min(1., slack / sum(extra)) if any(extra) else 1.
    advances = [fitted * (minimum + scale * space) for minimum, space in zip(floor, extra)]
    width = lead_in*fitted + sum(advances)
    cursor = cx - width/2 + lead_in*fitted
    centers = []
    for advance in advances:
        centers.append(round(cursor))
        cursor += advance
    return fitted, centers, round(cursor)


def row_symbols(group, notes, beat_cs):
    """一行里的所有符号：音符，以及够长的休止（用 0 表示）。"""
    symbols = []
    for j, (a, b, *_) in enumerate(group):
        n = notes[j]
        symbols.append(dict(a=a, b=b, note=n, beats=n.get("beats", 1.),
                            spaces=n.get("space_before", 0), rest=False))
        if j+1 < len(group):
            gap = (group[j+1][0]-b)/beat_cs
            if gap >= .70:
                symbols.append(dict(a=b, b=group[j+1][0], note=None, beats=gap, spaces=0, rest=True))
    return symbols


def symbol_row(symbols, size, cx, available, note_advance=.94):
    """按时值排版：半拍挤在一起，长音按拍数拉开，附点再多占一点。"""
    def advance(sym):
        beats = min(max(float(sym["beats"]), .125), 4.0)
        _, dots, _ = value_marks(sym["beats"])
        # 基准宽度 + 每拍 0.55 个字号：两个半拍之间几乎没有空格，长音后面自然留出空隙。
        return .62 + .55 * beats + .30 * dots
    widths = [advance(sym) for sym in symbols]
    positions = [0.]
    for i in range(1, len(symbols)):
        positions.append(positions[-1] + widths[i-1])
    label = "" if symbols[0]["rest"] else str(symbols[0]["note"]["label"])
    first_left = .58 if any(c in label for c in "#♯b♭") else .29
    em_width = first_left + positions[-1] + widths[-1] + .31
    fitted = min(size, math.floor(available / em_width))
    if fitted < 18:
        raise ValueError("The printed row is too wide. Reduce the margins or set an explicit --max-notes.")
    width = fitted * em_width
    first = cx - width / 2 + first_left * fitted
    centers = [round(first + p * fitted) for p in positions]
    return fitted, centers, round(cx + width / 2)


# 简谱记号：减时线在数字与低八度点之间，附点是数字右侧的小圆，延音线是数字后面的短横线。
# 每个记号先画一圈放大的深色块再盖主色块，等于给细线加一圈黑边。
# 返回 (类别, 标签, 绘制指令)：矩形（减时线、延音线）可以横向扫色，圆点整颗变色。
def mark_glyphs(x, y, size, beats, color="&HFFFAF6&"):
    lines, dots, dashes = value_marks(beats)
    radius = max(2, round(size*.06))
    top = y + round(size*.40)
    items = []

    def block(x0, y0, w, h):
        items.append(("rect", rf"\an7\pos({x0-1},{y0-1})\p1\bord0\shad0\1c&H00332119&",
                      f"m 0 0 l {w+2} 0 {w+2} {h+2} 0 {h+2}"))
        items.append(("rect", rf"\an7\pos({x0},{y0})\p1\bord0\shad0\1c{color}",
                      f"m 0 0 l {w} 0 {w} {h} 0 {h}"))

    for level in range(lines):
        block(x-round(size*.30), top+round(size*.075*level), round(size*.60), max(2, round(size*.055)))
    for _ in range(dots):
        items.append(("dot", rf"\an7\pos({x+round(size*.34)-radius-1},{y-radius-1})\p1\bord0\shad0\1c&H00332119&",
                      circle_path(radius+1)))
        items.append(("dot", rf"\an7\pos({x+round(size*.34)-radius},{y-radius})\p1\bord0\shad0\1c{color}",
                      circle_path(radius)))
    for k in range(dashes):
        block(x+round(size*(.36+.48*k)), y-round(size*.028), round(size*.40), max(2, round(size*.056)))
    return items


# 用四段三次贝塞尔曲线画实心圆。倒数点和八度点共用几何形状，字号变化时按半径缩放。
def circle_path(radius):
    r = radius
    k = round(.5523*r)
    return (f"m {r} 0 b {r+k} 0 {2*r} {r-k} {2*r} {r} "
            f"b {2*r} {r+k} {r+k} {2*r} {r} {2*r} "
            f"b {r-k} {2*r} 0 {r+k} 0 {r} b 0 {r-k} {r-k} 0 {r} 0")


def compact_ass(groups, schedule, data, settings):
    size, cx, y = (settings.get(k, v) for k,v in (("font_size",56), ("x",960), ("y",854)))
    beat = round(settings.get("beat_seconds", .5)*100)
    if not 18 <= size <= 120 or beat <= 0:
        raise ValueError("Use a font size between 18 and 120 and a positive beat duration.")
    notes = data["notes"]
    printed = data["notation"] == "compact"
    placement = settings.get("placement", "center")
    if placement not in ("center", "karaoke"):
        raise ValueError("Use center or karaoke for the row placement.")
    half_width = min(cx, 1920-cx) - max(168, round(size*1.9))
    if half_width <= 0:
        raise ValueError("The rows extend outside the picture. Move --x towards the centre.")
    row_gap = settings.get("row_gap", round(size*2.27))
    accidental_scale = settings.get("accidental_scale", .51)
    if y < 1.65*size or y+row_gap+size > 1080:
        raise ValueError("The rows extend beyond the 1920x1080 canvas. Adjust size/y.")
    events = []
    offset = 0
    requested_size = size
    for i,(group,(preview,finish,fade_in,fade_out)) in enumerate(zip(groups,schedule)):
        symbols = None
        if printed:
            symbols = row_symbols(group, notes[offset:offset+len(group)], beat)
            size, centers, line_end = symbol_row(symbols, requested_size, cx, 2*half_width,
                                                 settings.get("note_advance", .94))
        else:
            size, centers, line_end = rhythmic_row(group, beat, requested_size, cx, 2*half_width)
        if placement == "karaoke":
            shift = max(0, cx + half_width - line_end)
            shift = -shift if i % 2 == 0 else shift
            centers = [x+shift for x in centers]
            line_end += shift
        row_y = y + (i%2)*row_gap
        if not printed:
            end_mark = (rf"\an7\pos({line_end},{row_y-round(size*.18)})\p1\bord1\shad0"
                        rf"\1c&HEAE5DF&\alpha&H65&\fad({fade_in},{fade_out})")
            height = round(size*.36)
            events.append(event(1,preview,finish,end_mark,f"m 0 0 l 3 0 3 {height} 0 {height}"))
        previous_end = groups[i-1][-1][1] if i else 0
        entrance = group[0][0]
        # 首句或前面留白达到 2.8 拍时显示入口提示。预览时间不足三拍时，只画来得及显示的点。
        if (not i or entrance-previous_end >= 2.8*beat) and beat >= 5:
            start = max(previous_end, preview, entrance - 4 * beat)
            radius = max(3, round(size * .12))
            for beats_left in (2, 1, 0):
                end = entrance - (beats_left + 1) * beat
                if end <= start:
                    continue
                # 和卡拉 OK 一样：最后一个点消失后再空一拍才起吹，不是点消失的瞬间起吹。
                x = centers[0] - round(size * (1.0 + .42 * beats_left)) - radius
                tags = (rf"\an7\pos({x},{row_y-radius})\p1\bord1.6\shad0\1c&HFFFAF6&"
                        rf"\fad(0,{min(60, (end-start)*10)})")
                events.append(event(3, start, end, tags, circle_path(radius)))
        if printed:
            # 原谱模式：数字按拍排布，长音写延音线、短音画减时线、附点写在数字右侧；够长的空当写成 0。
            for sym, x in zip(symbols, centers):
                a, b = sym["a"], sym["b"]
                if sym["rest"]:
                    rest = rf"\an5\pos({x},{row_y})\fs{size}\bord2\shad0\1c&H8FA3AD&"
                    events.append(event(2,preview,finish,rest+rf"\fad({fade_in},{fade_out})","0"))
                    for kind,geometry,text in mark_glyphs(x,row_y,size,sym["beats"],color="&H8FA3AD&"):
                        events.append(event(2,preview,finish,
                                            geometry+rf"\fad({fade_in},{fade_out})",text))
                    continue
                n = sym["note"]
                raw = str(n["label"]).strip("()（）[]【】")
                digit = next((c for c in raw if c in "1234567"), None)
                if digit is None:
                    raise ValueError(f"Expected a numbered pitch, found {raw!r}.")
                accidental = "♯" if any(c in raw for c in "#♯") else "♭" if any(c in raw for c in "b♭") else ""
                pitch = int(n.get("backing_pitch", n["pitch"]))
                if "\u0307" in raw or "\u0323" in raw:
                    octave = raw.count("\u0307")-raw.count("\u0323")
                else:
                    octave = (int(n["pitch"] if n.get("source_line") else pitch) - 60
                              - (0,2,4,5,7,9,11)[int(digit)-1] - (accidental=="♯") + (accidental=="♭")) // 12
                text_glyphs = [(rf"\an5\pos({x},{row_y})\fs{size}", digit)]
                if accidental:
                    text_glyphs.append((rf"\an5\pos({x-round(size*.40)},{row_y-round(size*.13)})\fs{round(size*accidental_scale)}", accidental))
                radius = max(5,round(size*.135))
                # 低八度点要落在减时线下面：有减时线时把点整体下移，让线在数字和点之间。
                lines, dots, dashes = value_marks(sym["beats"])
                low_dy = .66 + .06*max(0, lines-1)
                dot_glyphs = []
                for dot in range(abs(octave)):
                    dy = (round(size*low_dy) + dot*(2*radius+4)) if octave < 0 else -(round(size*.61) + dot*(2*radius+4))
                    dot_glyphs.append((rf"\an7\pos({x-radius},{row_y+dy-radius})\p1", circle_path(radius), x, row_y+dy))
                x0 = x-round(size*(.58 if accidental else .29))
                # 裁剪框要盖住延音线和附点，扫色才能把后面的记号也染上。
                x1 = x+round(size*(.31 + .48*dashes + .34*dots))
                span = max(1, x1-x0)

                def moment(cx):
                    return a + round(min(max((cx-x0)/span,0.),1.)*(b-a))

                extent = max(row_gap//2, abs(octave)*(2*radius+4)+size)
                y0,y1 = row_y-extent,row_y+extent
                sweep = rf"\clip({x0},{y0},{x0},{y1})\t(0,{(b-a)*10},\clip({x0},{y0},{x1},{y1}))"
                for geometry,text in text_glyphs:
                    base = geometry + rf"\bord2.5\shad0\1c&HFFFAF6&\fad({fade_in},{fade_out})"
                    events.append(event(2,preview,finish,base,text))
                    color = geometry + rf"\bord0\shad0\1c&H70DCFF&\fad(0,{fade_out})" + sweep
                    events.append(event(3,a,finish,color,text))
                # 圆点（八度点、附点）不跟着裁剪框切一半，扫到它时整颗变金。
                for geometry,text,dot_x,dot_y in dot_glyphs:
                    events.append(event(2,preview,finish,
                                        geometry+rf"\bord2.5\shad0\1c&HFFFAF6&\fad({fade_in},{fade_out})",text))
                    events.append(event(3,moment(dot_x),finish,
                                        geometry+rf"\bord0\shad0\1c&H70DCFF&\fad(0,{fade_out})",text))
                # 减时线和延音线随数字横扫；附点整颗变色。
                for kind,geometry,text in mark_glyphs(x,row_y,size,sym["beats"]):
                    events.append(event(2,preview,finish,
                                        geometry+rf"\fad({fade_in},{fade_out})",text))
                dot_x = x+round(size*.34)+max(2,round(size*.06))
                for kind,geometry,text in mark_glyphs(x,row_y,size,sym["beats"],color="&H70DCFF&"):
                    if kind == "dot":
                        events.append(event(3,moment(dot_x),finish,
                                            geometry+rf"\fad(0,{fade_out})",text))
                    else:
                        events.append(event(3,a,finish,
                                            geometry+rf"\fad(0,{fade_out})"+sweep,text))
            offset += len(group)
            continue
        for j,(a,b,*_) in enumerate(group):
            n = notes[offset+j]
            # 拆开数字、升降号与八度点独立定位。有谱模式按谱面 pitch 算八度，避免参考录音的移八度改变谱面。
            raw = str(n["label"]).strip("()（）[]【】")
            digit = next((c for c in raw if c in "1234567"), None)
            if digit is None:
                raise ValueError(f"Expected a numbered pitch, found {raw!r}.")
            accidental = "♯" if any(c in raw for c in "#♯") else "♭" if any(c in raw for c in "b♭") else ""
            pitch = int(n.get("backing_pitch", n["pitch"]))
            if "\u0307" in raw or "\u0323" in raw:
                octave = raw.count("\u0307")-raw.count("\u0323")
            else:
                octave = (int(n["pitch"] if n.get("source_line") else pitch) - 60
                          - (0,2,4,5,7,9,11)[int(digit)-1] - (accidental=="♯") + (accidental=="♭")) // 12
            x = centers[j]
            glyphs = [(rf"\an5\pos({x},{row_y})\fs{size}", digit)]
            if accidental:
                glyphs.append((rf"\an5\pos({x-round(size*.40)},{row_y-round(size*.13)})\fs{round(size*accidental_scale)}", accidental))
            radius = max(5,round(size*.135))
            for dot in range(abs(octave)):
                dy = (round(size*.61) + dot*(2*radius+4)) * (-1 if octave>0 else 1)
                glyphs.append((rf"\an7\pos({x-radius},{row_y+dy-radius})\p1", circle_path(radius)))
            x0 = x-round(size*(.58 if accidental else .29))
            x1 = x+round(size*.31)
            extent = max(row_gap//2, abs(octave)*(2*radius+4)+size)
            y0,y1 = row_y-extent,row_y+extent
            # 整行白色字形提前出现。从每音起点叠上金色副本，裁剪框在发声时长内横向展开；
            # 金色事件持续到整行退场，收音后不会跳回白色。数字、升降号和八度点使用同一个裁剪框。
            sweep = rf"\clip({x0},{y0},{x0},{y1})\t(0,{(b-a)*10},\clip({x0},{y0},{x1},{y1}))"
            for geometry,text in glyphs:
                base = geometry + rf"\bord2.5\shad0\1c&HFFFAF6&\fad({fade_in},{fade_out})"
                events.append(event(2,preview,finish,base,text))
                color = geometry + rf"\bord0\shad0\1c&H70DCFF&\fad(0,{fade_out})" + sweep
                events.append(event(3,a,finish,color,text))
        offset += len(group)
    return HEADER + "\n".join(events) + "\n"


def make_ass(data, lead, fade, layout=None):
    if not math.isfinite(lead) or lead < 0 or fade < 0:
        raise ValueError("Preview and fade must be nonnegative.")
    notes = data["notes"]
    if not notes:
        raise ValueError("No notes to render.")
    intro = data.get("intro_seconds", 0)
    if not math.isfinite(intro) or intro < 0:
        raise ValueError("The silent lead-in must be a finite, nonnegative duration.")
    checked, prior = [], 0
    for i, n in enumerate(notes, 1):
        # 先在成片音轨时间上舍入到百分秒并检查互不重叠，再对各音统一加片头静音。
        a, b = round(n["start"] * 100), round(n["end"] * 100)
        if a < prior or b <= a:
            raise ValueError(f"Check note {i}: invalid, overlapping or sub-centisecond interval.")
        label = str(n["label"])
        if not label or any(x in label for x in "{}\\\r\n"):
            raise ValueError(f"Check note {i}: use a plain text label.")
        checked.append((a + round(intro * 100), b + round(intro * 100), label,
                        n["phrase"], n.get("beats", 1), n.get("beat_start")))
        prior = b
    groups = [list(group) for _, group in groupby(checked, key=lambda n: n[3])]
    total = round(data["duration"] * 100) + round(intro * 100)
    if checked[-1][1] > total:
        raise ValueError("Last note ends after the backing track.")
    # 行调度共用；所有音符都交给 compact_ass 排版。
    schedule = list(row_schedule(groups, total, lead, fade))
    settings = {**data.get("layout", {}), **(layout or {}), "beat_seconds": data.get("beat_seconds", .5)}
    return compact_ass(groups, schedule, data, settings)


FIT_ALIASES = {"铺满（裁切）": "cover", "铺满": "cover", "完整（黑边）": "contain",
               "完整": "contain", "拉伸": "stretch", "模糊铺底": "blur", "模糊": "blur",
               "平铺": "tile"}


def _fit_name(fit):
    text = (fit or "cover").strip()
    return FIT_ALIASES.get(text, text.lower())


def _fit_chain(fit, width, height):
    """Background fitting: contain / cover / stretch / blur."""
    fit = _fit_name(fit)
    if fit == "stretch":
        return f"scale={width}:{height},setsar=1"
    if fit == "cover":
        return (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},setsar=1")
    if fit == "blur":
        return (f"split=2[bg0][fg0];"
                f"[bg0]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},gblur=sigma=24[bg];"
                f"[fg0]scale={width}:{height}:force_original_aspect_ratio=decrease[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")
    return (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")


def _tile_image(source, width, height, work):
    """平铺：把图片缩到半幅，重复 2×2 铺满画布，输出一张临时 PNG。"""
    from PIL import Image
    half = (max(2, width // 2), max(2, height // 2))
    tile = Image.open(source).convert("RGB").resize(half)
    canvas = Image.new("RGB", (width, height))
    for y in (0, half[1]):
        for x in (0, half[0]):
            canvas.paste(tile, (x, y))
    target = Path(work) / "tiled.png"
    canvas.save(target)
    return target


NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def _run_with_progress(cmd, total, progress, cwd):
    """Run ffmpeg and report real progress from -progress pipe:1."""
    if progress is None:
        subprocess.run(cmd, cwd=cwd, check=True, stdout=subprocess.DEVNULL, **NO_WINDOW)
        return
    full = cmd[:5] + ["-progress", "pipe:1", "-nostats"] + cmd[5:]
    proc = subprocess.Popen(full, cwd=cwd,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            **NO_WINDOW)
    for line in proc.stdout:
        key, _, value = line.strip().partition("=")
        if key in ("out_time_us", "out_time_ms") and total:
            try:
                done = int(value) / 1e6
            except ValueError:
                continue
            progress(min(1.0, max(0.0, done / total)))
        elif key == "out_time" and total:
            try:
                hours, minutes, seconds = value.split(":")
                done = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
            except ValueError:
                continue
            progress(min(1.0, max(0.0, done / total)))
    error = proc.stderr.read()
    if proc.wait() != 0:
        raise RuntimeError(f"FFmpeg 渲染失败：{error[-400:]}")


def video(ass, backing, output, duration, background=None, intro=0, alpha=False,
          preview=False, background_video=None, png=False, size="1920x1080", fps=30,
          fit="cover", progress=None):
    """Burn the score. alpha/preview renders a transparent score-only channel; otherwise an opaque MP4."""
    output = output.resolve()
    width, height = (int(v) for v in str(size).lower().split("x"))
    rate = int(fps)
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        shutil.copyfile(ass, Path(work) / "score.ass")
        if alpha or preview or png:
            # 纯谱子通道：透明画布上只画字，不混音；母版用 ProRes 4444，预览用 VP9。
            # libass 在透明画布上只写 RGB、不写 alpha；先画在黑底上，再用亮度做遮罩得到真正的 alpha。
            source = ["-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r={rate}"]
            graph = ("[0:v]ass=score.ass,split[base][matte];"
                     "[matte]format=gray,lutyuv=y='min(val*4,255)'[alpha];"
                     "[base][alpha]alphamerge[out]")
            if png:
                frames = Path(work) / "frames"
                frames.mkdir()
                _run_with_progress([ffmpeg(), "-v", "error", "-nostdin", "-y", *source,
                                    "-filter_complex", graph, "-map", "[out]",
                                    "-c:v", "png", "-pix_fmt", "rgba", "-compression_level", "3",
                                    "-start_number", "0", "-t", f"{duration+intro:.6f}",
                                    str(frames / "score_alpha_%05d.png")],
                                   duration + intro, progress, work)
                dest = Path(output)
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.move(str(frames), str(dest))
                return
            encoder = (["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-crf", "32", "-b:v", "0",
                        "-auto-alt-ref", "0"] if preview else
                       ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"])
            target = "alpha.webm" if preview else "alpha.mov"
            _run_with_progress([ffmpeg(), "-v", "error", "-nostdin", "-y", *source,
                                "-filter_complex", graph, "-map", "[out]", *encoder, "-an",
                                "-t", f"{duration+intro:.6f}", target],
                               duration + intro, progress, work)
            (Path(work) / target).replace(output)
            return
        # 先将成片音轨解码为临时 WAV；部分 MP3 末尾的标签会被旧版 FFmpeg 当作坏包，分开解码和封装更稳妥。
        subprocess.run([ffmpeg(), "-v", "error", "-nostdin", "-y", "-i", str(backing.resolve()),
                        "-map", "0:a:0", "-map_metadata", "-1", "-c:a", "pcm_f32le", "backing.wav"],
                       cwd=work, check=True, **NO_WINDOW)
        if background_video:
            # 动态背景：循环播放素材，缩放补边后与字幕合成。
            picture = ["-stream_loop", "-1", "-i", str(Path(background_video).resolve())]
            filters = _fit_chain(fit, width, height) + ",format=yuv420p,ass=score.ass"
        elif background:
            source = background
            if _fit_name(fit) == "tile":
                source = _tile_image(background, width, height, work)
                filters = f"scale={width}:{height},setsar=1,format=yuv420p,ass=score.ass"
            else:
                filters = _fit_chain(fit, width, height) + ",format=yuv420p,ass=score.ass"
            picture = ["-loop", "1", "-framerate", "30", "-i", str(source.resolve())]
        else:
            picture = ["-f", "lavfi", "-i", f"color=c=0x192631:s={width}x{height}:r={rate}"]
            filters = "ass=score.ass"
        # 片头静音通过移动音频时间戳并从零补齐来实现；视频总长同时加上 intro，音画使用同一偏移。
        delay = ["-af", f"asetpts=PTS-STARTPTS+{intro:.6f}/TB,aresample=first_pts=0"] if intro else []
        _run_with_progress([ffmpeg(), "-v", "error", "-nostdin", "-y", *picture, "-i", "backing.wav",
                            "-map", "0:v:0", "-map", "1:a:0", "-vf", filters,
                            "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
                            *delay, "-c:a", "aac", "-b:a", "256k", "-t", f"{duration+intro:.6f}",
                            "-movflags", "+faststart", "complete.mp4"],
                           duration + intro, progress, work)
        # 只有 FFmpeg 完整退出才替换目标视频；渲染中的半成品位于临时目录。
        (Path(work) / "complete.mp4").replace(output)


def preview(ass, output, time, background=None, background_video=None, size="1920x1080",
            fit="cover"):
    """Render one frame of the score for a quick look at the current style."""
    width, height = (int(v) for v in str(size).lower().split("x"))
    output = output.resolve()
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        shutil.copyfile(ass, Path(work) / "score.ass")
        if background_video:
            source = ["-ss", f"{time:.3f}", "-copyts", "-i", str(Path(background_video).resolve())]
            filters = _fit_chain(fit, width, height) + ",ass=score.ass"
        elif background:
            picture = background
            if _fit_name(fit) == "tile":
                picture = _tile_image(background, width, height, work)
                filters = f"scale={width}:{height},setsar=1,ass=score.ass"
            else:
                filters = _fit_chain(fit, width, height) + ",ass=score.ass"
            source = ["-itsoffset", f"{time:.3f}", "-loop", "1", "-framerate", "30", "-i",
                      str(picture.resolve())]
        else:
            source = ["-itsoffset", f"{time:.3f}", "-f", "lavfi", "-i", f"color=c=0x192631:s={size}:r=30"]
            filters = "ass=score.ass"
        subprocess.run([ffmpeg(), "-v", "error", "-nostdin", "-y", *source, "-vf", filters,
                        "-frames:v", "1", "preview.png"], cwd=work, check=True)
        (Path(work) / "preview.png").replace(output)


def badge_event(data, end_seconds):
    """常驻角标：♩=BPM · 1=调。由 layout.badge 控制，默认关闭。"""
    layout = data.get("layout") or {}
    if not layout.get("badge"):
        return ""
    bpm = float(data.get("bpm") or 0)
    if not bpm and data.get("beat_seconds"):
        bpm = 60 / float(data["beat_seconds"])
    names = ("C", "#C", "D", "#D", "E", "F", "#F", "G", "#G", "A", "#A", "B")
    key = names[int(data.get("source_shift") or 0) % 12]
    parts = [str(data.get("title") or ""), f"♩={bpm:.0f}" if bpm else "", f"1={key}"]
    text = " · ".join(part for part in parts if part)
    seconds = max(0.0, float(end_seconds))
    stamp = f"{int(seconds // 3600)}:{int(seconds % 3600 // 60):02d}:{seconds % 60:05.2f}"
    return (f"Dialogue: 0,0:00:00.00,{stamp},Default,,0,0,0,,"
            f"{{\\an7\\pos(40,40)\\fs34\\c&HFFFFFF&\\bord2}}{text}\n")
