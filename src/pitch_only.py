"""Align a pitch sequence without assuming written durations or a beat grid."""
import re
import subprocess

import numpy as np

from alignment import RATE, audio_features, ffmpeg, mapping, pitch_shift, transpose


# 本模块逐音分析用 160 个采样点一帧（10 毫秒）；列 k 对应 MIDI 音高 BASE+k。
HOP = 160
STEP = HOP / RATE
BASE = 38
TOP = 96


def read_compact(path):
    """Keep the printed grouping and accidentals, including octave brackets."""
    notes = []
    # 谱首的调号（1=C、1=#C、1 = bB 等）不是音符，先整段剔除再逐字解析。
    text = path.read_text(encoding="utf-8-sig")
    text = re.sub(r"1\s*[=＝]\s*[#♯b♭]?\s*[A-Ga-g][0-9]?", " ", text)
    # 括号栈保存配对符号与八度偏移。(67) 两个音都降八度；写在某个数字前的升降号只作用一次。
    brackets = {"(": (")", -1), "（": ("）", -1), "[": ("]", 1), "【": ("】", 1)}
    for line_no, line in enumerate(text.splitlines(), 1):
        current, stack, prefix, accidental = [], [], "", ""
        spaces = 0
        for c in line.strip():
            if c.isspace() or c == "|":
                spaces += 1
            elif c in brackets:
                stack.append(brackets[c])
                prefix += c
            elif c in "）)]】":
                if not stack or stack.pop()[0] != c or not current or prefix or accidental:
                    raise ValueError(f"Unmatched octave bracket on line {line_no}.")
                current[-1]["label"] += c
                current[-1]["bracket_depth"] = len(stack)
            elif c in "#♯b♭":
                if accidental:
                    raise ValueError(f"Two accidentals on line {line_no}.")
                accidental = c
            elif c in "1234567":
                alter = int(accidental in ("#", "♯")) - int(accidental in ("b", "♭"))
                p = 60 + (0, 2, 4, 5, 7, 9, 11)[int(c) - 1] + alter + 12 * sum(item[1] for item in stack)
                # 同时保存可计算的 pitch 和可还原文本的 label。空格数附在后一个音上，供字幕使用。
                current.append(dict(pitch=p, label=prefix + accidental + c, source_line=line_no,
                                    word_start=not current or spaces > 0, space_before=spaces,
                                    bracket_depth=len(stack)))
                prefix, accidental, spaces = "", "", 0
            else:
                raise ValueError(f"Unexpected {c!r} on line {line_no}.")
        if stack or prefix or accidental:
            raise ValueError(f"Incomplete note or octave bracket on line {line_no}.")
        notes.extend(current)
    if not notes:
        raise ValueError("Empty pitch sequence.")
    return notes


def split_rows(notes, limit):
    # 显式要求拆行时先找可断开的音组。只有括号已闭合，空格或较长间奏才允许在组间断开。
    runs = []
    for i, n in enumerate(notes):
        prev = notes[i - 1] if i else None
        new_passage = (not prev or n["source_line"] != prev["source_line"]
                       or (not prev["bracket_depth"] and n["start"] - prev["end"] >= 1.3))
        if new_passage or (not prev["bracket_depth"] and (n["word_start"] or len(runs[-1][1]) >= limit)):
            runs.append((new_passage, []))
        runs[-1][1].append(n)
    row, used = 0, 0
    for new_passage, word in runs:
        if new_passage or used + len(word) > limit:
            row, used = row + 1, 0
        for n in word:
            n["phrase"] = row
        used += len(word)


# 从第一条音轨解码出 16 kHz 单声道浮点样本。这里的采样率用于分析，成片仍读取原始音轨文件。
def decode(path):
    raw = subprocess.check_output([ffmpeg(), "-v", "error", "-nostdin", "-i", str(path),
                                   "-map", "0:a:0", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"])
    x = np.frombuffer(raw, dtype="<f4")
    if len(x) < RATE or not np.isfinite(x).all() or np.max(abs(x)) < 1e-6:
        raise ValueError(f"No usable audio in {path}")
    return x


def shared_offset(x, y):
    """Return target minus original in samples only for strongly coherent backing."""
    offsets = []
    n = RATE
    # 遍取 13 个位置，用一秒原曲片段在伴奏前后四秒内做归一化互相关，比较各处测得的偏移。
    for a in np.linspace(0, min(len(x), len(y)) - n, 13).astype(int):
        start = max(0, a - 4 * RATE)
        region = y[start:a + n + 4 * RATE].astype(float)
        query = x[a:a + n].astype(float)
        size = 1 << (len(region) + n - 1).bit_length()
        cc = np.fft.irfft(np.fft.rfft(region, size) * np.fft.rfft(query[::-1], size), size)[n-1:len(region)]
        energy = np.r_[0, np.cumsum(region ** 2)]
        score = cc / np.sqrt(np.maximum(energy[n:] - energy[:-n], 1e-6) * (sum_power(query) + 1e-6))
        j = int(np.argmax(score))
        if score[j] >= 0.54 and sum_power(query) / n > 1e-5:
            offsets.append(start + j - a)
    # 重复和弦或剪辑尾段可能给出少量错误峰。选择符合采样精度的多数簇，
    # 并要求它同时占有效匹配的多数，避免把两段不同偏移的尾奏当成全曲偏移。
    offsets = np.sort(offsets)
    support = np.searchsorted(offsets, offsets + 6, side="right") - np.arange(len(offsets))
    if len(support):
        first = int(support.argmax())
        count = int(support[first])
        if count >= 5 and count > len(offsets) / 2:
            return round(float(np.median(offsets[first:first + count])))
    return None


def sum_power(x):
    return np.dot(x, x)


def instrumental_intro(original, backing, offset):
    """Return a conservative lower bound for melody entry in original seconds."""
    # 只有开头连续与伴奏高度相似时才设下界。用 100 ms 局部归一化相关，
    # 让原曲与伴奏的音量差不影响判断；连续三个失配帧才视作可能入句。
    start = max(0, -offset)
    stop = min(len(original), len(backing) - offset, RATE * 60)
    hop = RATE // 10
    count = max(0, (stop - start) // hop)
    a = original[start:start + count * hop].reshape(count, hop)
    b = backing[start + offset:start + offset + count * hop].reshape(count, hop)
    ea = np.einsum("ij,ij->i", a, a)
    eb = np.einsum("ij,ij->i", b, b)
    corr = np.einsum("ij,ij->i", a, b) / np.sqrt(np.maximum(ea * eb, 1e-12))
    audible = (ea > hop * 1e-5) & (eb > hop * 1e-5)
    matched = np.flatnonzero(audible & (corr >= .97))
    if not len(matched) or matched[0] > 20:
        return 0.
    different = audible & (corr < .94)
    edges = np.flatnonzero(different[:-2] & different[1:-1] & different[2:])
    if not len(edges):
        return 0.
    edge = edges[0]
    evidence = matched[(matched >= matched[0]) & (matched < edge)]
    if edge - matched[0] < 20 or len(evidence) < .8 * (edge - matched[0]):
        return 0.
    return max(0., round(start / RATE + edge * .1 - .08, 2))


def salience(x, backing, offset):
    # 已知共底轨偏移时，先在频域估计伴奏增益并削弱共同成分；单轨或不同录音直接取原曲频谱。
    size, nfft = 1536, 4096
    def frames(audio):
        padded = np.pad(audio, (size // 2, size // 2))
        return np.lib.stride_tricks.sliding_window_view(padded, size)[::HOP]
    xf = frames(x)
    if offset is not None:
        aligned = np.zeros_like(x)
        a, b = max(0, -offset), min(len(x), len(backing) - offset)
        aligned[a:b] = backing[a + offset:b + offset]
        yf = frames(aligned)
    h = np.arange(1, 10)
    pitches = np.arange(BASE, TOP + 1)
    freq = 440 * 2.0 ** ((pitches - 69) / 12)
    bins = freq[:, None] * nfft / RATE
    def lookup(b):
        b = np.clip(b, 0, nfft // 2 - 1)
        return b.astype(int), b % 1
    # 对每个候选音高读取 1 至 9 次谐波，同时容忍小幅走音；半阶谐波采样用于扣除周围频谱背景。
    grid = [lookup(bins * h * 2 ** (j / 12)) for j in (-0.17, 0, 0.17)]
    offgrid = lookup(bins * (h - .5))
    window = np.hanning(size)
    ps, es, fs, last = [], [], [], None
    for i in range(0, len(xf), 192):
        X = np.fft.rfft(xf[i:i + 192] * window, nfft)
        if offset is not None:
            Y = np.fft.rfft(yf[i:i + 192] * window, nfft)
            gain = ((X * Y.conj()).real.sum(1) / (np.abs(Y ** 2).sum(1) + .001)).clip(.2, 2.)
            mag = np.maximum(np.abs(X - gain[:, None] * Y) - .09 * np.abs(Y), 0)
        else:
            mag = np.abs(X)
        running = np.pad(mag, ((0, 0), (17, 17)), mode="edge").cumsum(1)
        smoothed = (running[:, 34:] - np.column_stack([np.zeros(len(X)), running[:, :-35]])) / 35
        whitened = mag / np.sqrt(smoothed + .4)
        def sample(grid_pair):
            index, rem = grid_pair
            return whitened[:, index] * (1 - rem) + whitened[:, index + 1] * rem
        peaks = np.maximum.reduce([sample(g) for g in grid])
        ps.append((peaks - .65 * sample(offgrid)) @ (h ** -.72))
        es.append(np.sqrt(np.mean(mag[:, 20:1000] ** 2, axis=1)))
        spec = np.log1p(1.5 * mag[:, 16:950])
        fs.append(np.maximum(np.diff(spec, axis=0, prepend=spec[:1] if last is None else last), 0).mean(1))
        last = spec[-1:]
    # 三个输出的时间维一致，分别为逐帧各音高的谐波得分、频带能量和谱通量（新出现的频谱能量）。
    return np.concatenate(ps), np.concatenate(es), np.concatenate(fs)


# 返回滑动窗口最大值所在的原数组下标。分块前缀/后缀最大值可避免为每种候选音长重扫整段。
def rolling_best(values, width):
    """Argmax in [i-width+1, i], using maxima of adjacent fixed-width blocks."""
    n = len(values)
    padded = np.pad(values, (0, (-n) % width), constant_values=-np.inf).reshape(-1, width)
    idx = np.arange(padded.size).reshape(padded.shape)
    left = np.maximum.accumulate(padded, axis=1)
    left_id = np.maximum.accumulate(np.where(padded == left, idx, -1), axis=1).ravel()[:n]
    right = np.maximum.accumulate(padded[:, ::-1], axis=1)[:, ::-1]
    right_id = np.minimum.accumulate(np.where(padded == right, idx, padded.size)[:, ::-1], axis=1)[:, ::-1].ravel()
    if width <= n:
        candidates = right_id[:n - width + 1]
        other = left_id[width - 1:]
        left_id[width - 1:] = np.where(values[candidates] > values[other], candidates, other)
    return left_id


def note_times(notes, features, energy, flux, shift=0, anchors=(), mixed_track=False, earliest=0):
    """Ordered semi-Markov alignment with gaps and explicit repeated-note attacks."""
    count = len(energy)
    index = np.arange(count + 1)
    loud = np.clip(energy / max(.02, np.percentile(energy, 80) * .32), 0, 1)
    top = np.maximum(features.max(1), 1e-4)
    if mixed_track:
        # 混音里低音可能盖过高音旋律，以预测音区的局部峰值辅助归一化，同时保留全频峰值的下限。
        keys = [n["pitch"] + shift - BASE for n in notes]
        low, high = max(0, min(keys) - 2), min(features.shape[1], max(keys) + 3)
        if low < high:
            top = np.maximum(.25 * top, features[:, low:high].max(1))
    rel = np.clip(features / top[:, None], 0, 1)
    smooth = np.convolve(np.log1p(energy), np.ones(4) / 4, mode="same")
    rise = np.interp(index + 4, index[:-1], smooth) - np.interp(index - 4, index[:-1], smooth)
    attack = 2.4 * np.clip(rise, -.6, 1.6) + 1.4 * np.clip(np.r_[flux, 0] / max(.02, np.percentile(flux, 90)), 0, 2)
    parents = []
    prev = np.zeros(count + 1)
    fixed = {}
    previous = (0, -1)
    # 锚点给的是从 1 开始的谱音序号和原曲秒数；换成 10 毫秒帧号后固定该音的起点。
    for number, seconds in anchors:
        t = round(seconds / STEP)
        if (int(number) != number or not previous[0] < number <= len(notes)
                or not previous[1] < t < count):
            raise ValueError("Supply increasing pairs of 1-based note numbers and original seconds.")
        fixed[number] = t
        previous = number, t
    for number, note in enumerate(notes, 1):
        k = note["pitch"] + shift - BASE
        if not 1 <= k < rel.shape[1] - 1:
            raise ValueError(f"Pitch outside supported melody range: {note['pitch']}")
        match = np.maximum(rel[:, k], .60 * np.maximum(rel[:, k - 1], rel[:, k + 1]))
        for alt in (k - 12, k + 12):
            if 0 <= alt < rel.shape[1]:
                match = np.maximum(match, .68 * rel[:, alt])
        emission = (1.7 * match - .72) * loud - .75 * (1 - loud)
        # 区间得分来自前缀和之差。对每个可能的收音点，比较它与不同起音点之间的持续发声证据。
        integral = np.r_[0., np.cumsum(emission)]
        previous_best = np.maximum.accumulate(prev)
        end_idx = np.maximum.accumulate(np.where(prev == previous_best, index, 0))
        if number > 1:
            # 相邻音之间允许换气；跳过时间的惩罚设上限，以便跨过较长间奏再接回旋律。
            linear = prev + .08 * index
            envelope = np.maximum.accumulate(linear)
            nearby = np.maximum.accumulate(np.where(linear == envelope, index, 0))
            prefer_nearby = envelope - .08 * index >= previous_best - 5
            end_idx = np.where(prefer_nearby, nearby, end_idx)
            previous_best = np.maximum(envelope - .08 * index, previous_best - 5)
        base = previous_best + attack - integral
        if number == 1 and earliest:
            base[:round(earliest / STEP)] = -np.inf
        if number in fixed:
            base[index != fixed[number]] = -np.inf
        best = np.full(len(base), -np.inf)
        start_idx = np.zeros(len(base), dtype=np.int32)
        # 音长单位为帧。对四段候选音长分别求最优路径，并以软惩罚表达偏好，最后一个区间到 850 帧。
        for lo, hi, slope, intercept in ((6, 14, -.30, 4.2), (15, 48, 0., 0.),
                                         (49, 150, .014, -.672), (151, 850, .035, -3.822)):
            if count < lo:
                continue
            values = base + slope * index
            k0 = rolling_best(values, hi - lo + 1)[:len(values) - lo]
            candidate = values[k0] + integral[lo:] - slope * index[lo:] - intercept
            better = candidate > best[lo:]
            np.copyto(best[lo:], candidate, where=better)
            np.copyto(start_idx[lo:], k0.astype(np.int32), where=better)
        parents.append((start_idx, end_idx.astype(np.int32)))
        prev = best
    end = int(np.argmax(prev))
    if not np.isfinite(prev[end]):
        raise ValueError("The recording is too short for the supplied note sequence.")
    result = []
    # 从最佳终点倒推每个音的起止；strength 取该区间内目标音高的平均相对得分。
    for note, (starts, last) in zip(reversed(notes), reversed(parents)):
        start = starts[end]
        strength = rel[start:end, note["pitch"] + shift - BASE].mean()
        result.append((start * STEP, end * STEP, round(float(strength), 3)))
        end = last[start]
    return result[::-1]


def align_recordings(args, anchors, automatic=False):
    if args.do.upper() != "C4" or args.score_on_original:
        raise ValueError("Pitch-only mode uses fixed 1=C and obtains timing from the original audio.")
    if set(anchors) - {"note_to_original", "original_to_backing"}:
        raise ValueError("Pitch-only anchor keys: note_to_original and original_to_backing.")
    notes = read_compact(args.score)
    original = decode(args.original)
    # 同一文件既用来找旋律也用来配音时两条时间轴重合。下方传 None 给 salience，防止同轨相减。
    single_track = args.original.samefile(args.backing)
    backing = original if single_track else decode(args.backing)
    offset = 0 if single_track else shared_offset(original, backing)
    duration = len(backing) / RATE
    reference = len(original) / RATE
    target_map = None
    anchors_b = anchors.get("original_to_backing", [])
    if args.same_timeline and anchors_b:
        raise ValueError("Choose --same-timeline or original_to_backing anchors.")
    # 检测不到固定偏移时比较音级特征并求非线性时间映射；给出的原曲→伴奏锚点也走此分支。
    if (offset is None and not args.same_timeline) or anchors_b:
        orig_c, _ = audio_features(args.original)
        back_c, _ = audio_features(args.backing)
        back_shift = pitch_shift(args.backing_shift, orig_c, back_c)
        target_map = mapping(transpose(orig_c, back_shift), back_c, anchors_b)
    else:
        back_shift = 0 if args.backing_shift == "auto" else int(args.backing_shift)
    source_shift = -back_shift if args.source_shift == "auto" else int(args.source_shift)
    print("Common backing offset (samples at 16 kHz):", offset, flush=True)
    features, level, attacks = salience(original, backing, None if single_track else offset)
    fixed = anchors.get("note_to_original", [])
    uncertain = set()
    analysis = {}
    timing_metadata = {}
    if automatic:
        # 自动入口估计移调、拍长和逐音起点；build --pitch-only 入口使用给定 BPM 和可选锚点。
        from auto_align import estimate
        minimum_start = instrumental_intro(original, backing, offset) if not single_track and offset is not None else 0.
        fixed, source_shift, beat, weak, analysis = estimate(
            notes, original, backing, None if single_track else offset, features, args.source_shift,
            args.bpm if target_map is None else None, earliest=minimum_start)
        analysis["melody_search_start"] = minimum_start
        uncertain.update(weak)
        if target_map is not None:
            from features import beat_grid
            analysis["original_bpm"] = analysis["bpm"]
            beat, phase, periodicity = beat_grid(backing, args.bpm)
            analysis.update(bpm=round(60/beat, 2), beat_phase=phase, beat_strength=round(periodicity, 3))
        else:
            phase = analysis["beat_phase"] + (0 if args.same_timeline else (offset or 0) / RATE)
        timing_metadata["beat_phase"] = round(phase % beat, 6)
    else:
        minimum_start = 0.
        if not np.isfinite(args.bpm) or args.bpm <= 0:
            raise ValueError("BPM must be a positive number.")
        beat = 60 / args.bpm
    if automatic and not single_track and offset is not None:
        # 可抵消伴奏时再独立求一次声学定时。两路起音相差超过 0.16 秒列入复核；
        # 只有声学匹配较弱且另一候选有较强局部谐波证据时，才用新锚点重新对齐。
        acoustic = note_times(notes, features, level, attacks, source_shift, earliest=minimum_start)
        relative = features / np.maximum(features.max(axis=1, keepdims=True), .01)
        repairs = []
        for (number, onset), (start, _, strength) in zip(fixed, acoustic):
            if abs(onset - start) <= .16:
                continue
            uncertain.add(number)
            frame = round(onset / STEP)
            key = notes[number-1]["pitch"] + source_shift - BASE
            evidence = np.median(relative[frame:frame+12, key])
            if strength < .48 and evidence > max(.60, strength + .25):
                repairs.append((number, onset))
        fixed = repairs
        analysis["timing_method"] = "neural_and_isolated_melody"
    else:
        acoustic = None
    times = acoustic if acoustic is not None and not fixed else note_times(
        notes, features, level, attacks, source_shift, fixed, mixed_track=single_track, earliest=minimum_start)
    review = []
    for i, (note, (a, b, strength)) in enumerate(zip(notes, times)):
        if target_map is None:
            delay = 0 if args.same_timeline else (offset or 0) / RATE
            target = np.asarray([a + delay, b + delay])
        else:
            target = np.interp([a, b], *target_map)
            if automatic:
                lo, hi = max(0, a-1), min(reference, b+1)
                local = np.interp([lo, hi], *target_map)
                stretch = (local[1]-local[0]) / (hi-lo)
                if not .55 <= stretch <= 1.8:
                    uncertain.add(i+1)
        target = np.clip(target, 0, duration)
        # original_start/end 供原曲参考，start/end 供成片音轨试听和字幕；pitch 仍是输入谱音高。
        note.update(original_start=round(a, 4), original_end=round(b, 4),
                    start=round(float(target[0]), 4), end=round(float(target[1]), 4),
                    pitch_match=strength, backing_pitch=note["pitch"] + source_shift + back_shift)
        if strength < .50 or i + 1 in uncertain:
            review.append(i + 1)
    if automatic and target_map is not None:
        # DTW 可能把几个音头压到伴奏同一帧。按 ASS 百分秒精度为每音至少留一个单位，受调整的音加入待听。
        ends = np.array([[n["start"], n["end"]] for n in notes]).ravel()
        units = np.rint(ends * 100).astype(int)
        minimum = np.repeat(np.arange(len(notes)+1), 2)[1:-1]
        room = int(duration * 100) - len(notes)
        if room < 0:
            raise ValueError("The backing recording is too short for this score.")
        fitted = np.clip(np.maximum.accumulate(units - minimum), 0, room) + minimum
        for i in np.flatnonzero((fitted != units).reshape(-1, 2).any(axis=1)):
            notes[i]["start"], notes[i]["end"] = (fitted[2*i:2*i+2] / 100).tolist()
            review.append(int(i)+1)
        review = sorted(set(review))
    if args.max_notes is not None:
        split_rows(notes, args.max_notes)
    # 音频定时会带上拖拍和抢拍；按请求吸附到拍网格与标准时值，MIDI 与字幕都用这组标准拍位。
    if getattr(args, "quantize", True):
        from quantize import quantize as snap
        phase = float(timing_metadata.get("beat_phase", 0.))
        applied = False
        if automatic:
            from rhythm_prior import apply_profile, load_profile
            applied = apply_profile(notes, beat, phase, duration, analysis["beat_strength"], load_profile())
            analysis["quantization_method"] = "calibrated_rhythm_prior" if applied else "eighth_beat"
        if not applied:
            snap(notes, beat, phase)
        timing_metadata["rhythm_zero"] = round(phase, 4)
        timing_metadata["meter"] = 4.0
    for note in notes:
        if args.max_notes is None:
            note["phrase"] = note["source_line"]
        del note["bracket_depth"]
    if target_map is not None:
        timing_metadata["original_to_backing_map"] = [axis.tolist() for axis in target_map]
    return dict(version=1, notation="compact", duration=duration, original_duration=reference,
                **timing_metadata,
                beat_seconds=beat, **({"analysis": analysis} if analysis else {}),
                tonic_label="1 = C", source_shift=source_shift, backing_shift=back_shift,
                common_offset_seconds=None if offset is None else offset / RATE, review_notes=review,
                review_phrases=sorted({notes[i - 1]["phrase"] for i in review}), notes=notes)
