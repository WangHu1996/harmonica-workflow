"""Export a timed project as a printable numbered (简谱) score.

The rhythm uses the same `beat_start`/`beats` fields as the video and MIDI, so the printed
sheet matches what is heard. Output is one PNG per A4 page, drawn with Pillow.
"""
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from subtitles import value_marks

PAGE = (1240, 1754)          # A4 at 150 dpi
MARGIN = 84
EM = 54                      # digit size in pixels
SMALL = 24
TITLE = 44

FONTS = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    r"C:\Windows\Fonts\arial.ttf",
)


def font(size):
    for path in FONTS:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def label(note):
    raw = str(note.get("label", "")).strip("()（）[]【】")
    digit = next((c for c in raw if c in "1234567"), "0")
    # 系统字体不一定含 ♯/♭，谱面统一用 ASCII 的 # / b，避免显示成方框。
    acc = "#" if any(c in raw for c in "#♯") else "b" if any(c in raw for c in "b♭") else ""
    degrees = (0, 2, 4, 5, 7, 9, 11)
    pitch = int(note.get("pitch", 60))
    octave = (pitch - 60 - degrees[int(digit) - 1] - (acc == "#") + (acc == "b")) // 12
    return digit, acc, octave


def split_at_bars(start, duration, meter):
    pos, remain = start, duration
    while remain > 1e-6:
        bar_end = (int(pos // meter) + 1) * meter
        part = min(remain, bar_end - pos)
        if part <= 1e-6:
            break
        yield pos, part
        pos += part
        remain -= part


def rest_values(duration):
    table = (4.0, 3.0, 2.0, 1.5, 1.0, .75, .5, .375, .25, .125)
    out, left = [], duration
    while left > .124:
        value = next((v for v in table if v <= left + 1e-6), .125)
        out.append(value)
        left -= value
    return out


def symbols(notes, meter):
    """Bars of symbols, gaps written as rests and long notes split at bar lines."""
    bars = {}
    beat = 0.0
    for note in notes:
        seconds = float(note.get("beat_seconds") or 0.)
        start = float(note["beat_start"]) if "beat_start" in note else note["start"] / seconds
        if start - beat > .24:
            for piece_start, piece in split_at_bars(beat, start - beat, meter):
                cursor = piece_start
                for value in rest_values(piece):
                    bars.setdefault(int(piece_start // meter), []).append(
                        {"digit": "0", "acc": "", "oct": 0, "beats": value, "tie": False})
                    cursor += value
        digit, acc, octave = label(note)
        length = float(note.get("beats") or 1.0)
        pieces = list(split_at_bars(start, length, meter))
        for index, (piece_start, piece) in enumerate(pieces):
            bars.setdefault(int(piece_start // meter), []).append(
                {"digit": digit, "acc": acc, "oct": octave, "beats": piece,
                 "tie": index < len(pieces) - 1})
        beat = start + length
    return bars


def symbol_width(sym):
    lines, dots, dashes = value_marks(sym["beats"])
    return .95 + .55 * dashes + .30 * dots + (.34 if sym["acc"] else 0.)


def draw_symbol(draw, x, y, em, sym):
    """Draw one numbered symbol centred at x, baseline centred at y. Returns its width."""
    lines, dots, dashes = value_marks(sym["beats"])
    w = em * symbol_width(sym)
    cx = x + em * .48
    if sym["acc"]:
        draw.text((cx - em * .44, y), sym["acc"], font=font(round(em * .55)), fill=(20, 20, 20), anchor="mm")
    draw.text((cx, y), sym["digit"], font=font(round(em)), fill=(20, 20, 20), anchor="mm")
    r = max(2, round(em * .07))
    for k in range(abs(sym["oct"])):
        dy = (y - em * .60 - k * (2 * r + 3)) if sym["oct"] > 0 else (y + em * .74 + k * (2 * r + 3))
        draw.ellipse((cx - r, dy - r, cx + r, dy + r), fill=(20, 20, 20))
    for k in range(lines):
        top = y + em * .50 + k * em * .09
        draw.rectangle((cx - em * .24, top, cx + em * .24, top + max(2, em * .05)), fill=(20, 20, 20))
    if dots:
        draw.ellipse((cx + em * .36, y - em * .02, cx + em * .36 + max(2, em * .10), y - em * .02 + max(2, em * .10)),
                     fill=(20, 20, 20))
    for k in range(dashes):
        left = cx + em * (.44 + .55 * k)
        draw.rectangle((left, y - em * .05, left + em * .42, y + em * .02), fill=(20, 20, 20))
    if sym.get("tie"):
        draw.arc((cx - em * .12, y - em * .70, cx + em * .22, y - em * .30), 200, 340, fill=(20, 20, 20), width=2)
    return w


def render(data, out_dir, title=None):
    meter = float(data.get("meter") or 4.0)
    beat_seconds = float(data.get("beat_seconds") or .5)
    notes = sorted(data["notes"], key=lambda n: n["start"])
    # 从第一个音所在的小节开始排，练习谱不需要前面十几秒的空白。
    first = float(notes[0].get("beat_start") or 0.)
    offset = (int(first // meter)) * meter
    notes = [{**n, "beat_start": float(n.get("beat_start") or 0.) - offset} for n in notes]
    bars = symbols(notes, meter)
    last = max(bars) if bars else 0
    title = title or "简谱"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    em = float(EM)
    avail = PAGE[0] - 2 * MARGIN - 60
    pages = []
    page_no = 1

    def new_page(first=False):
        img = Image.new("RGB", PAGE, "white")
        draw = ImageDraw.Draw(img)
        if first:
            # 歌名居中放大，调号/速度/拍号另起一行小字靠左，再留出一段空白给正曲。
            draw.text((PAGE[0] / 2, 62), title, font=font(TITLE + 16), fill=(15, 15, 15), anchor="mt")
            names = ("C", "#C", "D", "#D", "E", "F", "#F", "G", "#G", "A", "#A", "B")
            tonic = names[int(data.get("source_shift") or 0) % 12]
            meta = f"1 = {tonic}        速度 {60 / beat_seconds:.0f}        {int(meter)}/4"
            draw.text((MARGIN, 170), meta, font=font(SMALL), fill=(60, 60, 60))
            return img, draw, 292
        draw.text((MARGIN, 34), title, font=font(SMALL), fill=(110, 110, 110))
        draw.text((PAGE[0] - MARGIN - 130, 34), f"第 {page_no} 页", font=font(SMALL), fill=(110, 110, 110))
        return img, draw, MARGIN + 50

    img, draw, y = new_page(first=True)
    line, width = [], 0.
    for bar_no in range(last + 1):
        bar_w = (.7 + sum(symbol_width(s) for s in bars.get(bar_no, []))) * em
        if line and width + bar_w > avail:
            y = draw_line(draw, bars, line, MARGIN, y, em)
            line, width = [], 0.
            if y > PAGE[1] - MARGIN - em * 2.2:
                path = out_dir / f"{title} 简谱_{page_no}.png"
                img.save(path)
                pages.append(path)
                page_no += 1
                img, draw, y = new_page()
        line.append(bar_no)
        width += bar_w
    if line:
        y = draw_line(draw, bars, line, MARGIN, y, em)

    path = out_dir / f"{title} 简谱_{page_no}.png"
    img.save(path)
    pages.append(path)
    return pages


def draw_line(draw, bars, bar_numbers, left, y, em):
    x = left + 40
    draw.text((left, y), str(bar_numbers[0] + 1), font=font(round(em * .40)),
              fill=(130, 130, 130), anchor="lm")
    for bar_no in bar_numbers:
        for sym in bars.get(bar_no, []):
            x += draw_symbol(draw, x, y, em, sym)
        draw.line((x + em * .18, y - em * .70, x + em * .18, y + em * .70), fill=(45, 45, 45), width=2)
        x += em * .55
    return y + em * 2.25


def render_file(json_path, out_dir=None, title=None, pdf=False):
    path = Path(json_path)
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    title = title or data.get("title") or path.parent.parent.name
    pages = render(data, out_dir or path.parent, title)
    if pdf and pages:
        # 多页 PNG 合并成一个 PDF，方便打印或发给别人。
        first = Image.open(pages[0]).convert("RGB")
        rest = [Image.open(p).convert("RGB") for p in pages[1:]]
        target = Path(pages[0]).parent / f"{title} 简谱.pdf"
        first.save(target, save_all=True, append_images=rest)
        pages = pages + [target]
    return pages
