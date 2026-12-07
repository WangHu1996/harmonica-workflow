'use strict';

function startMidiVoice(context, output, tone, bank, pitch, start, duration = Infinity, elapsed = 0, speed = 1) {
  if (!tone.synth) return startMidiSample(context, output, bank, tone.sustain, pitch, start, duration, elapsed, speed);
  if (duration <= .001) return null;
  // 旧版口琴音色：三角波基频 + 低音量的二次正弦泛音，沿用旧版起落音包络。
  const hz = 440*2**((pitch-69)/12)*speed;
  const voices = [['triangle', hz, .31], ['sine', 2*hz, .075]].map(([type, frequency, volume]) => {
    const source = context.createOscillator(), gain = context.createGain();
    source.type = type;
    source.frequency.value = frequency;
    source.connect(gain).connect(output);
    source.start(start);
    gain.gain.setValueAtTime(0, start);
    gain.gain.linearRampToValueAtTime(volume, start+Math.min(.012, duration*.35));
    if (Number.isFinite(duration)) {
      const end = start+duration;
      gain.gain.setValueAtTime(volume, end-Math.min(.04, duration*.3));
      gain.gain.linearRampToValueAtTime(0, end);
      source.stop(end);
    }
    return {source, gain};
  });
  return {sources: voices.map(voice => voice.source), release() {
    const now = context.currentTime;
    for (const {source, gain} of voices) {
      gain.gain.cancelScheduledValues(now);
      gain.gain.setTargetAtTime(0, now, .012);
      source.stop(now+.045);
    }
  }};
}

// 本地音色库每两秒一个采样，从 C1 到 C8。选取最接近的采样后移调。
function startMidiSample(context, output, bank, sustain, pitch, start, duration = Infinity, elapsed = 0, speed = 1) {
  const octave = Math.max(0, Math.min(7, Math.round((pitch-24)/12)));
  const sampleStart = 2*octave, loopStart = .65, loopEnd = 1.65;
  const ratio = 2**((pitch-(24+12*octave))/12), rate = ratio*speed;
  let offset = elapsed*ratio;
  if (sustain && offset >= loopEnd) offset = loopStart + (offset-loopStart)%(loopEnd-loopStart);
  if (!sustain) duration = Math.min(duration, (2-offset)/rate);
  if (duration <= .001) return null;
  const source = context.createBufferSource(), gain = context.createGain();
  source.buffer = bank;
  source.playbackRate.value = rate;
  source.loop = sustain;
  if (sustain) {
    source.loopStart = sampleStart+loopStart;
    source.loopEnd = sampleStart+loopEnd;
  }
  gain.gain.setValueAtTime(0, start);
  gain.gain.linearRampToValueAtTime(.86, start+Math.min(.006, duration/4));
  source.connect(gain).connect(output);
  source.start(start, sampleStart+offset);
  if (Number.isFinite(duration)) {
    const end = start+duration;
    gain.gain.setValueAtTime(.86, end-Math.min(.04, duration/3));
    gain.gain.linearRampToValueAtTime(0, end);
    source.stop(end);
  }
  return {sources: [source], release() {
    const now = context.currentTime;
    gain.gain.cancelScheduledValues(now);
    gain.gain.setTargetAtTime(0, now, .012);
    source.stop(now+.045);
  }};
}
