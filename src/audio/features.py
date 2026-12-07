"""Shared audio helpers: accompaniment cancellation, Basic Pitch features and beat estimation.

These three functions are used by auto_align (tempo/shift search), pitch_only (beat grid)
and review_audio (playback grid). They live here so the timing pipeline no longer depends
on the audio-to-score transcription module.
"""
from pathlib import Path

import numpy as np
from scipy import signal

from .alignment import RATE
from .pitch_only import STEP


BASIC_PITCH_MODEL = Path(__file__).resolve().parent / "models" / "basic_pitch" / "nmp.onnx"


def difference_audio(original, backing, offset):
    """Cancel coherent accompaniment, compensating for gain and sub-sample delay."""
    if offset is None:
        return original
    aligned = np.zeros_like(original)
    a, b = max(0, -offset), min(len(original), len(backing) - offset)
    aligned[a:b] = backing[a + offset:b + offset]
    _, _, x = signal.stft(original, RATE, nperseg=1024, noverlap=768)
    _, _, y = signal.stft(aligned, RATE, nperseg=1024, noverlap=768)
    # 在多个时间片上估计每个频率的复数增益，兼顾幅度和相位；取中位数可减小人声与伴奏同频时的干扰。
    sample = y[:, ::8]
    valid = abs(sample) > np.maximum(np.percentile(abs(sample), 60, axis=1)[:, None], 1e-5)
    ratio = np.where(valid, x[:, ::8] * sample.conj() / np.maximum(abs(sample)**2, 1e-12), np.nan)
    transfer = np.nanmedian(ratio.real, axis=1) + 1j * np.nanmedian(ratio.imag, axis=1)
    transfer = np.nan_to_num(transfer, nan=1.)
    residual = x - transfer[:, None] * y
    # 伴奏特别强的频点即使相减也有残留，再按伴奏幅度抑制这些成分，最后逆变换回波形。
    residual *= np.maximum(0., 1 - .15 * abs(y) / np.maximum(abs(residual), 1e-7))
    _, wave = signal.istft(residual, RATE, nperseg=1024, noverlap=768)
    return wave[:len(original)].astype(np.float32)


def model_features(wave, times):
    import onnxruntime as ort

    if not BASIC_PITCH_MODEL.is_file():
        raise ValueError(f"找不到随程序分发的 Basic Pitch 模型：{BASIC_PITCH_MODEL}")

    # 使用仓库附带的模型在 CPU 上推理。输入从 16 kHz 重采样至模型的 22.05 kHz。
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    session = ort.InferenceSession(str(BASIC_PITCH_MODEL), options, providers=["CPUExecutionProvider"])
    audio = signal.resample_poly(wave, 441, 320).astype(np.float32)
    # 每个推理窗仅保留中间 142 帧。滑窗的步长按模型的 256 采样点帧移计算，避免拼接误差随曲长累积。
    count, pad, hop = 43844, 15 * 256, 142 * 256
    padded = np.pad(audio, (pad, count))
    frame_rows, onset_rows = [], []
    for start in range(0, len(audio), hop):
        batch = padded[None, start:start + count, None]
        frame, attack = session.run(["StatefulPartitionedCall:1", "StatefulPartitionedCall:2"],
                                    {session.get_inputs()[0].name: batch})
        frame_rows.append(frame[0, 15:157])
        onset_rows.append(attack[0, 15:157])
    # 模型输出相邻帧隔 256/22050 秒；分别插值持续音和起音两组输出，以对齐调用方的声学帧。
    pos = times * 22050 / 256
    result = []
    for rows in (frame_rows, onset_rows):
        all_rows = np.concatenate(rows)
        indices = np.arange(len(all_rows))
        result.append(np.column_stack([np.interp(pos, indices, col) for col in all_rows.T]))
    return result


def beat_grid(backing, bpm=None):
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(backing, (256, 256)), 512)[::160]
    spec = np.log1p(abs(np.fft.rfft(frames * np.hanning(512))) * 4)
    onset = np.maximum(np.diff(spec, axis=0), 0).mean(1)
    env = onset - onset.mean()
    # 用谱通量包络的自相关估计拍长，再用半拍周期上的复数投影估计相位。返回秒/拍、相位秒数、周期强度。
    corr = signal.correlate(env, env, mode="full", method="fft")[len(env)-1:]
    lags = np.arange(33, min(87, len(corr) // 3))
    if not len(lags) or corr[0] <= 0:
        return (60 / bpm if bpm is not None else .5), 0., 0.
    coarse = lags[np.argmax((corr[lags] + .6 * corr[2*lags]) * np.exp(-.3 * abs(np.log(lags / 50))))]
    candidates = np.array([60 / bpm]) if bpm is not None else (coarse + np.arange(-.8, .81, .02)) / 100
    t = (np.arange(len(env)) + .5) * STEP
    z = np.array([np.sum(env * np.exp(4j*np.pi*t/p)) for p in candidates])
    j = abs(z).argmax()
    phase = np.angle(z[j]) * candidates[j] / (4*np.pi)
    return float(candidates[j]), float(phase), float(corr[coarse] / corr[0])
