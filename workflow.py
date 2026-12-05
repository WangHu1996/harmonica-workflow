"""One-folder workflow for printed harmonica scores."""
import hashlib
import json
import math
import os
from contextlib import contextmanager
from pathlib import Path
import tempfile
import time

from pitch_only import align_recordings
from subtitles import make_ass, video


# 新建自动工程的排版预设，坐标基于 1920×1080。row_gap 是两行中心距，note_advance 是字号的倍数。
LAYOUT = dict(placement="center", font_size=60, y=873, row_gap=103, accidental_scale=.65, note_advance=.88)
AUDIO = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aif", ".aiff"}
IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
BACKGROUND_TAGS = ("封面", "背景", "cover", "background", "壁纸", "wallpaper")
SCORE_IMAGE_TAGS = ("谱", "tab", "score", "简谱", "吉他", "五线")
TAKE_TAGS = ("录音", "口琴", "harmonica", "take", "演奏")


# 向主程序注册 auto 和 review；生成工程与人工校时可以分两次运行。
def register(commands):
    auto = commands.add_parser("auto", help="song folder -> timed compact score and video, offline")
    auto.add_argument("folder", type=Path)
    auto.add_argument("--out", type=Path, help="default: 自动出谱 inside the song folder")
    for key in ("score", "original", "backing", "background"):
        auto.add_argument("--" + key, type=Path, help="input path, relative to song folder or absolute")
    auto.add_argument("--no-quantize", action="store_true", help="keep raw audio timing instead of snapping to the beat grid")
    auto.add_argument("--no-video", action="store_true", help="export timing, ASS and MIDI only")
    auto.add_argument("--reanalyze", action="store_true", help="recompute an automatic project without manual edits")
    auto.add_argument("--bpm", type=float, help="override detected count-in tempo")
    auto.add_argument("--source-shift", type=int, help="override detected score-to-recording shift in semitones")
    review = commands.add_parser("review", help="open the offline timing editor")
    review.add_argument("project", type=Path, help="output folder or notes.json")
    review.add_argument("--original", type=Path, help="reference recording for an older project without an original path")
    review.add_argument("--no-browser", action="store_true", help="print the local URL without opening it")


# 候选文件数量有歧义或缺文件时，提示使用者用对应参数指定。
def _one(files, role):
    if len(files) != 1:
        names = ", ".join(p.name for p in files) or "(none)"
        raise ValueError(f"Specify --{role} explicitly. Candidates: {names}")
    return files[0]


def _assets(args):
    root = args.folder.resolve()
    # 只扫描歌曲目录的顶层文件，避免把旧输出目录里的文本识别成输入谱。
    files = sorted(p for p in root.iterdir() if p.is_file())
    def explicit(path):
        asset = (root / path).resolve()
        if not asset.is_file():
            raise ValueError(f"Missing input file: {asset}")
        return asset
    def matches(extensions):
        return [p for p in files if p.suffix.lower() in extensions]
    score = explicit(args.score) if args.score else _one(matches({".txt"}), "score")
    audio = matches(AUDIO)
    backing = explicit(args.backing) if args.backing else None
    original = explicit(args.original) if args.original else None
    # 显式路径优先，其次用文件名标记识别伴奏，最后才在剩余音频中找原曲。
    if backing is None:
        candidates = [p for p in audio if p != original and
                      any(tag in p.stem.lower() for tag in ("伴奏", "backing", "off vocal", "karaoke"))]
        if candidates:
            backing = _one(candidates, "backing")
    if original is None:
        candidates = [p for p in audio if p != backing]
        named = [p for p in candidates if any(tag in p.stem.lower() for tag in ("原曲", "original"))]
        original = _one(named or candidates, "original")
    if backing is None and len(audio) > 1 and args.original is None:
        remaining = [p for p in audio if p != original]
        if remaining:
            raise ValueError("Multiple recordings: specify --original and --backing, or just --original to use it alone.")
    images = matches(IMAGES)
    # 曲谱扫描件常和背景图放在一起；优先名字带「封面/背景」的图，并排除文件名含「谱」的谱面扫描。
    named = [p for p in images if any(tag in p.stem.lower() for tag in BACKGROUND_TAGS)]
    rest = [p for p in images if p not in named and not any(tag in p.stem.lower() for tag in SCORE_IMAGE_TAGS)]
    picture = explicit(args.background) if args.background else (_one(named or rest, "background") if named or rest else None)
    # 单音轨曲目用原曲自身配音；对齐模块通过 samefile 识别此情况，避免抵消掉原曲。
    return score, original, backing or original, picture


def write_json(path, value):
    # 在目标目录写完 JSON，再用 replace 一次替换。临时文件写入失败时保留原时间表。
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        # Windows 上目标文件正被校时页或杀毒软件读取时，改名会短暂报“拒绝访问”，重试几次再放弃。
        for attempt in range(6):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                if attempt == 5:
                    raise ValueError(f"无法写入 {path}，请先关闭正在读取它的校时页或其他程序。") from None
                time.sleep(.2)
    finally:
        temporary.unlink(missing_ok=True)


# 分块计算文件内容的 SHA-256；只改文件名或移动目录不会改变内容指纹。
def _fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def project_lock(directory):
    # 锁由操作系统持有，句柄关闭时释放；磁盘上留有 .workflow.lock 并不表示仍有任务运行。
    with (directory / ".workflow.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise BlockingIOError("工程正在生成或保存，请完成后重试。") from exc
        else:
            import fcntl
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BlockingIOError("工程正在生成或保存，请完成后重试。") from exc
        yield


def run(args):
    args.quantize = not getattr(args, "no_quantize", False)
    inputs = _assets(args)
    if args.bpm is not None and (not math.isfinite(args.bpm) or args.bpm <= 0):
        raise ValueError("BPM must be positive.")
    out = (args.out or args.folder / "自动出谱").resolve()
    out.mkdir(parents=True, exist_ok=True)
    # 生成过程与校时页的保存请求使用同一把工程锁。
    with project_lock(out):
        _generate(args, inputs, out)


def _generate(args, inputs, out):
    score, original, backing, background = inputs
    hashes = {p: _fingerprint(p) for p in {score, original, backing, background} if p is not None}
    # 签名按谱、原曲、成片音轨、背景的固定顺序记录内容指纹，还记录 BPM 与移调覆盖值。
    signature = dict(files=[hashes.get(p) for p in (score, original, backing, background)],
                     bpm=args.bpm, source_shift=args.source_shift)
    doc = out / "notes.json"
    saved = doc.exists()
    if saved:
        data = json.loads(doc.read_text(encoding="utf-8-sig"))
        if args.reanalyze and ("auto_inputs" not in data or data.get("manually_reviewed")):
            raise ValueError("Keep the edited timing: choose a new --out for fresh analysis.")
        if not args.reanalyze and data.get("auto_inputs") != signature:
            # 只多了参考谱、又没有人工校时记录时，直接按新拍轴重算，不要求另建目录。
            old = data.get("auto_inputs") or {}
            same_inputs = all(old.get(key) == signature.get(key) for key in ("files", "bpm", "source_shift"))
            if same_inputs and old.get("files") and not data.get("manually_reviewed"):
                print("Inputs changed: recomputing timing.", flush=True)
                args.reanalyze = True
            else:
                raise ValueError("Inputs or settings differ from the saved project. Choose a new --out directory.")
    # 已有匹配工程直接使用保存的起止时间；重新分析前会检查手工核对记录。
    reuse = saved and not args.reanalyze
    if reuse:
        print("Using saved timing and manual edits.", flush=True)
    else:
        args.score, args.original, args.backing = score, original, backing
        args.do, args.score_on_original, args.max_notes = "C4", False, None
        args.same_timeline, args.backing_shift = original == backing, "auto"
        args.source_shift = "auto" if args.source_shift is None else str(args.source_shift)
        print("Estimating tempo, register and note times locally...", flush=True)
        try:
            data = align_recordings(args, {}, automatic=True)
        except (ImportError, FileNotFoundError) as exc:
            raise ValueError(f"Check the local automatic-mode dependencies in README.md: {exc}") from exc
        data.update(auto_inputs=signature, layout=LAYOUT.copy())
        # 只补足首音前缺少的倒数时间。如果音频前奏已经有三拍，新增静音为零。
        data["intro_seconds"] = max(0., round(3*data["beat_seconds"] - data["notes"][0]["start"], 2))
    assets = {"backing": backing, "original": original}
    if background:
        assets["background"] = background
    moved = False
    for key, path in assets.items():
        try:
            relative = os.path.relpath(path, out)
        except ValueError:  # different Windows volumes
            relative = str(path)
        moved |= data.get(key) != relative
        data[key] = relative
    # lead 指字幕预显，intro_seconds 指新增静音。后者同时参与字幕时间和音频延迟计算。
    lead = max(2.4, 3*data["beat_seconds"])
    ass = out / "score.ass"
    body = make_ass(data, lead, 160)
    if not reuse or moved:
        write_json(doc, data)
    ass.write_text(body, encoding="utf-8-sig")
    # 自动工程也导出与成片音轨同零点的 MIDI；有参考谱时按谱面拍位写精确时值。
    from review_audio import midi_bytes
    (out / "melody.mid").write_bytes(midi_bytes(data, 60/data["beat_seconds"], data.get("beat_phase", 0.)))
    print(f"BPM {60/data['beat_seconds']:.2f}, source shift {data['source_shift']:+d}, "
          f"{len(data['review_notes'])}/{len(data['notes'])} notes flagged.\n{doc}", flush=True)
    print(out / "melody.mid", flush=True)
    if not args.no_video:
        video(ass, backing, ass.with_suffix(".mp4"), data["duration"], background, data["intro_seconds"])
        print(ass.with_suffix(".mp4"), flush=True)


