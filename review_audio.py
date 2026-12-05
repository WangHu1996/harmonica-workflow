"""将试听音轨映射到成片音轨的时间坐标，并按同一拍网格导出 MIDI。"""
import io
import math
import wave

import mido
import numpy as np

from alignment import RATE, audio_features, mapping, transpose
from pitch_only import decode

PPQ = 960
LISTEN_RATE = RATE
MIDI_SUBDIVISION = 8
# 单位是每拍八格。含常见附点，较长的音保留整拍或附点的标准写法。
MIDI_LENGTHS = (1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128)


def _warp(samples, source, target):
    # DTW 的两边都可以有平台。取同一目标时刻对应的源区间中点。
    unique, first, count = np.unique(target, return_index=True, return_counts=True)
    mids = (source[first] + source[first + count - 1]) * .5
    origin = max(0, math.ceil(unique[0] * RATE))
    end = math.floor(unique[-1] * RATE)
    if end <= origin:
        raise ValueError("原曲和伴奏的时间映射没有有效重叠。")

    # 波形相似叠接（WSOLA）。在映射位置附近找与上一窗尾部最接近的波形，
    # 再交叉淡化。这样变化的是局部速度，单个窗口内的采样率和音高照旧。
    hop = RATE // 50
    search = RATE // 80
    length = end - origin
    padded = np.pad(samples, (hop + search, 2 * hop + search))
    result = np.empty(length + hop, dtype=np.float32)
    fade = np.linspace(0, 1, hop, endpoint=False, dtype=np.float32)
    tail = None
    steps = np.arange(0, length, hop)
    expected = np.rint(np.interp((steps + origin) / RATE, unique, mids) * RATE).astype(int)
    for output, center in zip(steps, expected):
        nominal = int(np.clip(center, 0, len(samples)-1)) + hop + search
        start = nominal
        if tail is not None and np.dot(tail, tail) > 1e-8:
            region = padded[nominal-search:nominal+search+hop]
            power = np.r_[0., np.cumsum(region.astype(float)**2)]
            strength = np.correlate(region, tail, mode="valid") / np.sqrt(
                np.maximum(power[hop:] - power[:-hop], 1e-8) * np.dot(tail, tail))
            strength -= .12 * abs(np.arange(len(strength)) - search) / search
            start += int(strength.argmax()) - search
        clip = padded[start:start + 2*hop]
        result[output:output+hop] = clip[:hop] if tail is None else clip[:hop]*fade + tail*(1-fade)
        tail = clip[hop:]
    return origin / RATE, result[:length]


def audio_for_review(data, original, backing):
    """返回可播放波形与其零点在成片音轨中的位置。浏览器只播放重叠区。"""
    soundtrack = decode(backing)
    if not original.is_file():
        raise ValueError(f"找不到原曲：{original}")
    if original.samefile(backing):
        return soundtrack, None, 0., "single"
    raw = decode(original)
    relation = data.get("original_to_backing_map")
    if relation is not None:
        origin, aligned = _warp(raw, *map(np.asarray, relation))
        return soundtrack, aligned, origin, "warp"
    delta = data.get("common_offset_seconds")
    if delta is not None:
        return soundtrack, raw, float(delta), "offset"
    # 旧工程未保存 DTW 路径时，用旧时间表的原曲/伴奏对应点作为局部锚点。
    # 人工改过的音已不代表音轨映射，因此跳过这些点。
    edited = set(data.get("manually_reviewed", []))
    anchors = []
    for idx, note in enumerate(data["notes"], 1):
        if idx in edited or "original_start" not in note:
            continue
        source, target = note["original_start"], note["start"]
        if not (.08 < source < len(raw)/RATE-.08 and .08 < target < len(soundtrack)/RATE-.08):
            continue
        if not anchors or (source >= anchors[-1][0]+4 and target >= anchors[-1][1]+1):
            anchors.append((source, target))
    source, _ = audio_features(original)
    target, _ = audio_features(backing)
    relation = mapping(transpose(source, data.get("backing_shift", 0)), target, anchors)
    origin, aligned = _warp(raw, *relation)
    return soundtrack, aligned, origin, "warp"


def playback_grid(data, soundtrack):
    beat = data.get("beat_seconds", .5)
    phase = data.get("beat_phase")
    if phase is None:
        try:
            from features import beat_grid
            _, phase, _ = beat_grid(soundtrack, 60 / beat)
        except ImportError:
            phase = 0.
    return {"bpm": 60 / beat, "phase": phase % beat if "beat_phase" not in data else phase,
            "adjustment": data.get("review_sync_seconds", 0.)}


def wav_bytes(samples):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, LISTEN_RATE, 0, "NONE", "PCM"))
        wav.writeframes((np.clip(samples, -1., 1.) * 32767).astype("<i2").tobytes())
    return stream.getvalue()


def midi_pitch(note):
    return int(note.get("backing_pitch", note["pitch"]))


def _ordered_grid(values, last):
    # 减去音符序号，把「每个音至少隔一格」转成单调拟合。
    # 合并相邻冲突块比把每次冲突都向后挤更能保留原有节奏位置。
    blocks = []
    for i, value in enumerate(values):
        blocks.append((value-i, 1))
        while len(blocks) > 1 and blocks[-2][0]/blocks[-2][1] > blocks[-1][0]/blocks[-1][1]:
            right, n = blocks.pop()
            left, m = blocks.pop()
            blocks.append((left+right, m+n))
    base = [max(0, min(last-len(values)+1, round(total/count)))
            for total, count in blocks for _ in range(count)]
    return [value+i for i, value in enumerate(base)]


def _separate_repeats(events, beat, step):
    """相邻同音之间留一点缝隙，让试听和导出都能听出重新起音；谱面时值不变。"""
    for a, b in zip(events, events[1:]):
        if a["pitch"] != b["pitch"] or b["start"] - a["end"] > .02:
            continue
        gap = min(.025, .2*(b["start"]-a["start"]))
        end = b["start"]-gap
        if end <= a["start"]+.02:
            continue
        a["end"] = end
        if "ticks" in a:
            a["ticks"] = max(1, round((end-a["start"])*PPQ/beat))
        else:
            a["length"] = max(1, round((end-a["start"])/step))
            a["end"] = a["start"]+a["length"]*step


def standard_midi(data, bpm, phase):
    """返回试听和导出共用的起音格、标准音长和音高。"""
    # 参考谱给出的拍位是精确时值，直接采用；其余工程才按拍格量化起音并猜音长。
    if data.get("rhythm_zero") is not None and all("beat_start" in n and "beats" in n for n in data["notes"]):
        beat = 60/bpm
        origin = float(data["rhythm_zero"])
        notes = data["notes"]
        events = []
        for i, note in enumerate(notes):
            tick = round(note["beat_start"]*PPQ)
            following = round(notes[i+1]["beat_start"]*PPQ)-tick if i+1<len(notes) else round(note["beats"]*PPQ)
            ticks = max(0, min(round(note["beats"]*PPQ), following))
            start = origin+tick*beat/PPQ
            events.append(dict(start=start, end=start+ticks*beat/PPQ, beats=ticks/PPQ,
                               tick=tick, ticks=ticks, pitch=midi_pitch(note)))
        _separate_repeats(events, beat, beat/MIDI_SUBDIVISION)
        return dict(origin=origin, beat_index=0, events=events, exact=True,
                    lead_beats=max(1, round(float(data.get("meter", 4)))))
    beat = 60 / bpm
    step = beat/MIDI_SUBDIVISION
    first_beat = phase % beat
    if min(first_beat, beat-first_beat) < 1e-7:
        first_beat = 0.
    subbeats = math.floor(first_beat/step+1e-7)
    origin = max(0., first_beat - subbeats*step)
    if origin < 1e-7:
        origin = 0.
    notes = data["notes"]
    slots = max(1, math.floor((data["duration"]-origin)/step+1e-7))
    if len(notes) > slots:
        raise ValueError("全曲的拍格不足以容纳所有音符，请先核对 BPM。")
    starts = _ordered_grid([(n["start"]-origin)/step for n in notes], slots-1)
    events = []
    for i, (note, tick) in enumerate(zip(notes, starts)):
        next_tick = starts[i+1] if i+1<len(starts) else slots
        space = next_tick-tick
        held = (note["end"]-note["start"])/step
        same_phrase = i+1<len(notes) and note["phrase"] == notes[i+1]["phrase"]
        rest = (notes[i+1]["start"]-note["end"])/beat if same_phrase else 0.
        # 句中以相邻起音的间隔为主。只有两拍以上的明确空白才按收音留休止。
        # 句尾据原有音长取最接近的标准值，且不能延伸到后一句的起点。
        wanted = space if same_phrase and rest < 2 else held
        length = min((n for n in MIDI_LENGTHS if n<=space), key=lambda n:(abs(n-wanted), n))
        start = origin+tick*step
        events.append(dict(start=start, end=start+length*step, beats=length/MIDI_SUBDIVISION,
                           grid=tick, length=length, pitch=midi_pitch(note)))
    _separate_repeats(events, beat, step)
    return dict(origin=origin, beat_index=subbeats, events=events)


def midi_bytes(data, bpm, phase):
    """保留音轨零点。第一格前如有少量留白，以短速度段接到正常拍网格。"""
    plan = standard_midi(data, bpm, phase)
    step_ticks = PPQ//MIDI_SUBDIVISION
    lead = plan["origin"]
    exact = plan.get("exact", False)
    beat_index = plan["beat_index"]
    # 有谱面拍位时把前奏压缩成整数小节，之后每个小节线都落在整小节上。
    first_tick = plan["lead_beats"]*PPQ if exact and lead else (PPQ - beat_index*step_ticks if lead else 0)
    midi = mido.MidiFile(ticks_per_beat=PPQ)
    clock = midi.add_track("Tempo")
    markers = []
    if exact:
        clock.append(mido.MetaMessage("time_signature", numerator=max(1, round(float(data.get("meter", 4)))),
                                      denominator=4))
    if lead:
        clock.append(mido.MetaMessage("set_tempo", tempo=max(1, round(lead*1e6*PPQ/first_tick))))
    clock.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm), time=first_tick))
    if exact:
        markers.append((first_tick, "Bar 1"))
        meter = max(1, round(float(data.get("meter", 4))))
        for name, bar in data.get("rhythm_marks", []):
            markers.append((first_tick + (bar-1)*meter*PPQ, f"Bar {bar} {name}"))
    else:
        markers.append((first_tick + beat_index*step_ticks, "First full beat"))
    markers.sort()
    last = first_tick
    for tick, text in markers:
        clock.append(mido.MetaMessage("marker", text=text, time=tick-last))
        last = tick
    part = midi.add_track("Harmonica")
    part.append(mido.Message("program_change", program=22))
    last = 0
    for note in plan["events"]:
        if exact:
            start, end = first_tick + note["tick"], first_tick + note["tick"] + note["ticks"]
        else:
            start = first_tick + note["grid"]*step_ticks
            end = start + note["length"]*step_ticks
        pitch = note["pitch"]
        if not 0 <= pitch <= 127:
            raise ValueError("谱面音高超出 MIDI 可表示的范围。")
        part.append(mido.Message("note_on", note=pitch, velocity=82, time=start-last))
        part.append(mido.Message("note_off", note=pitch, time=end-start))
        last = end
    output = io.BytesIO()
    midi.save(file=output)
    return output.getvalue()

