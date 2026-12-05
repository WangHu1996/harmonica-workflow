"""把演奏得到的起止时间吸附到拍网格与标准时值。"""
# 时值表与 MIDI 导出的 1/8 拍格一致：0.125 拍起，直到整小节甚至更长。
DURATIONS = (0.125, 0.25, 0.375, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0)


def standard_length(beats, minimum=.125):
    """取最接近的标准时值，短于最小格时按一格算。"""
    return min(DURATIONS, key=lambda value: (abs(value-beats), value)) if beats > minimum else minimum


def quantize(notes, beat, phase, subdivision=8):
    """把每个音的起点对齐到 1/subdivision 拍网格，时值取标准值，并保持相邻不重叠。"""
    if not notes:
        return
    step = beat/subdivision
    starts = [phase+round((note["start"]-phase)/step)*step for note in notes]
    # 两个音被吸到同一格时，后一个顺延一格，保证严格递增。
    for i in range(1, len(starts)):
        starts[i] = max(starts[i], starts[i-1]+step)
    for i, note in enumerate(notes):
        wanted = standard_length((note["end"]-note["start"])/beat)
        # 时值只能取标准值；放不下时退到能放下的最长标准值，剩下的是休止。
        limit = (starts[i+1]-starts[i])/beat if i+1 < len(starts) else max(DURATIONS)
        fitted = [value for value in DURATIONS if value <= limit+1e-9]
        length = min(fitted, key=lambda value: (abs(value-wanted), value)) if fitted else limit
        end = starts[i]+length*beat
        note["start"] = round(float(starts[i]), 4)
        note["end"] = round(float(end), 4)
        note["beat_start"] = round(float((starts[i]-phase)/beat), 6)
        note["beats"] = round(float(length), 6)
