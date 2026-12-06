"""从人工定稿学习拍位与时值的频率，在规则节拍上辅助声学定时。"""
import json
import math
from pathlib import Path

import numpy as np

from quantize import DURATIONS

PROFILE = Path(__file__).with_name("rhythm_profile.json")


def fit_profile(projects):
    """逐曲统计再取均值，长歌与短歌各占一票。每格加一个伪计数。"""
    phase_rows, length_rows = [], []
    for data in projects:
        phase = np.ones(4)
        length = np.ones(len(DURATIONS))
        for note in data["notes"]:
            # 仅统计落在标准时值附近的定稿；自由演奏的小数不强行解释为某种节奏。
            slot = note["beat_start"] * 8
            if abs(slot - round(slot)) < .05:
                phase[round(slot) % 4] += 1
            value = note["beats"]
            i = min(range(len(DURATIONS)), key=lambda j: abs(DURATIONS[j] - value))
            if abs(DURATIONS[i] - value) < .02:
                length[i] += 1
        phase_rows.append(phase / phase.sum())
        length_rows.append(length / length.sum())
    if not phase_rows:
        raise ValueError("至少需要一首已校准歌曲。")
    return dict(songs=len(phase_rows), phase=np.mean(phase_rows, axis=0).round(8).tolist(),
                length=np.mean(length_rows, axis=0).round(8).tolist())


def load_profile():
    return json.loads(PROFILE.read_text(encoding="utf-8"))


def apply_profile(notes, beat, phase, duration, strength, profile):
    """返回是否采用统计量化。对弱节拍、复杂节奏或过密片段保留原算法。"""
    if strength < .30 or len(notes) < 8:
        return False
    positions = np.array([(n["start"] - phase) / beat for n in notes])
    half_distance = abs(positions * 2 - np.rint(positions * 2))
    if np.mean(half_distance <= .22) < .55:
        return False

    # 每音最多移动四分之一拍。小窗口动态规划避免相邻音挤在同一格；
    # 同一片段有较多细分音时，减弱半拍偏好，保留声学结果。
    left = max(0, math.ceil(-phase / beat * 8 - 1e-8))
    last = math.floor((duration - phase) / beat * 8 + 1e-8)
    probs = np.asarray(profile["phase"])
    penalty = .02 * np.minimum(4., np.log(probs.max() / probs))
    slots, parents = [], []
    for i, pos in enumerate(positions):
        ticks = np.arange(max(left, math.ceil(pos * 8 - 2)), min(last - 1, math.floor(pos * 8 + 2)) + 1)
        if not len(ticks):
            return False
        window = half_distance[max(0, i-4):i+5]
        cost = (ticks / 8 - pos) ** 2
        if np.mean(window <= .22) >= .5:
            cost += penalty[ticks % 4]
        if slots:
            path = np.where(slots[-1][:, None] < ticks, previous[:, None], np.inf)
            parent = np.argmin(path, axis=0)
            cost += path[parent, np.arange(len(ticks))]
            parents.append(parent)
        previous = cost
        slots.append(ticks)
    if not np.isfinite(previous).any():
        return False
    j = int(np.argmin(previous))
    chosen = []
    for i in reversed(range(len(slots))):
        chosen.append(slots[i][j])
        if i:
            j = parents[i-1][j]
    starts = chosen[::-1]

    # 句内只有短换气时用相邻起音辅助估计音长。遇到明确休止或句尾则按声学长短。
    probs = np.asarray(profile["length"])
    length_penalty = .02 * np.minimum(4., np.log(probs.max() / probs))
    for i, (note, tick) in enumerate(zip(notes, starts)):
        held = (note["end"] - note["start"]) / beat
        following = i + 1 < len(notes)
        room = ((starts[i+1] if following else last) - tick) / 8
        wanted = held
        if following and note["source_line"] == notes[i+1]["source_line"]:
            rest = (notes[i+1]["start"] - note["end"]) / beat
            if rest < .35:
                wanted = room
        options = [(abs(value - wanted) ** 2 + length_penalty[k], value)
                   for k, value in enumerate(DURATIONS) if value <= room]
        length = min(options)[1]
        note.update(start=round(float(phase + tick * beat / 8), 4),
                    end=round(float(phase + (tick / 8 + length) * beat), 4),
                    beat_start=float(tick / 8), beats=length)
    return True
