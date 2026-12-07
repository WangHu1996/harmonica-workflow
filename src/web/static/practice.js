'use strict';

const el = id => document.getElementById(id);
const canvas = el('fallingNotes');
const keys = [];
const tones = new Map(), attempts = new Map();
const keyLetters = 'SDFGHJKL';
const keyPitches = [60, 62, 64, 65, 67, 69, 71, 72];
let score, chart, audio, output, backingGain, game, backingBuffer, loading = false;

function status(text) { el('status').textContent = text; }
function attempt() { return attempts.get(chart?.key); }
function clock(run) { return (audio.currentTime-run.start)*run.speed; }
function duration(notes) { return notes.reduce((end, note) => Math.max(end, note.end), 0); }

function controls() {
  const locked = loading || !!game, ready = !!chart;
  for (const id of ['begin', 'reference', 'speed', 'phrase', 'lastPhrase', 'midiProgram']) el(id).disabled = locked || !ready;
  el('backing').disabled = locked || !ready || !score.has_backing;
  el('backingVolume').disabled = !ready || !score.has_backing || !el('backing').checked;
  el('replay').disabled = locked || !attempt()?.notes.length;
  el('stop').disabled = !game;
  keys.forEach(button => { button.disabled = game?.mode !== 'practice'; });
}

function chooseRange(wantedEnd = el('lastPhrase').value) {
  const first = el('phrase').selectedIndex;
  const available = first < 0 ? [] : (score?.phrases.slice(first) ?? []);
  el('lastPhrase').replaceChildren(...available.map(({id}, i) => new Option(`第 ${first+i+1} 句`, id)));
  const endIndex = available.findIndex(({id}) => String(id) === wantedEnd);
  el('lastPhrase').selectedIndex = available.length ? Math.max(0, endIndex) : -1;
  const range = available.slice(0, el('lastPhrase').selectedIndex+1);
  if (range.length) {
    const {id, start} = range[0], last = range[range.length-1].id;
    // 各句起点都来自伴奏时间轴。以首句为零后保留后续乐句原有的间隔。
    const notes = range.flatMap(phrase => {
      const offset = phrase.start-start;
      return phrase.notes.map(note => ({...note, start:note.start+offset, end:note.end+offset}));
    });
    chart = {key:`${id}:${last}`, first:id, last, start, end:duration(notes), notes};
    const hash = new URLSearchParams({phrase:id});
    el('reviewTab').href = './#'+hash;
    if (last !== id) hash.set('end', last);
    history.replaceState(null, '', '#'+hash);
  } else {
    chart = null;
    el('reviewTab').href = './';
  }
  renderResult();
  draw();
  controls();
}

async function loadScore() {
  const response = await fetch('practice-score');
  const fresh = await response.json();
  if (!response.ok) {
    score = null;
    attempts.clear();
    el('phrase').replaceChildren();
    chooseRange();
    throw Error(fresh.error);
  }
  if (score?.revision !== fresh.revision) {
    attempts.clear();
    const selection = new URLSearchParams(location.hash.slice(1));
    const wanted = selection.get('phrase');
    const program = el('midiProgram').value;
    if (!score) {
      el('backing').checked = fresh.has_backing;
      el('backingVolume').value = fresh.backing_level;
    }
    score = fresh;
    updateBackingVolume();
    el('songTitle').textContent = score.title;
    el('midiProgram').replaceChildren(...score.midi_tones.map(tone => new Option(tone.label, tone.program)));
    if (score.midi_tones.some(tone => String(tone.program) === program)) el('midiProgram').value = program;
    else if (score.midi_tones.some(tone => tone.program === score.midi_program)) el('midiProgram').value = score.midi_program;
    if (!score.has_backing) el('backing').checked = false;
    el('phrase').replaceChildren(...score.phrases.map(({id,notes}, index) =>
      new Option(`第 ${index+1} 句 · ${notes.length} 音`, String(id))));
    if (score.phrases.some(item => String(item.id) === wanted)) el('phrase').value = wanted;
    chooseRange(selection.get('end'));
  }
  if (!chart) throw Error('这个工程没有可练习的简谱音符。');
}

async function bank(program) {
  if (!tones.has(program)) {
    const loaded = fetch(`midi-tone/${program}`).then(async response => {
      if (!response.ok) throw Error('无法读取练习音色。');
      return audio.decodeAudioData(await response.arrayBuffer());
    }).catch(error => { tones.delete(program); throw error; });
    tones.set(program, loaded);
  }
  return tones.get(program);
}

async function loadBacking() {
  if (!backingBuffer) {
    backingBuffer = fetch('soundtrack').then(async response => {
      if (!response.ok) throw Error('无法读取伴奏音轨。');
      return audio.decodeAudioData(await response.arrayBuffer());
    }).catch(error => { backingBuffer = null; throw error; });
  }
  return backingBuffer;
}

function startBacking(run, buffer) {
  // 伴奏使用校准工程中的绝对时间。乐句音符则以首音为零，两者共享同一个播放时钟。
  const offset = Math.max(0, run.chart.start + Math.min(0, run.notes[0].start));
  const end = Math.min(buffer.duration, run.chart.start + run.end);
  if (end <= offset) return;
  const track = audio.createBufferSource();
  track.buffer = buffer;
  track.playbackRate.value = run.speed;
  track.connect(backingGain);
  track.start(run.start + (offset-run.chart.start)/run.speed, offset, end-offset);
  run.nodes.push(track);
}

function updateBackingVolume() {
  const level = Number(el('backingVolume').value);
  el('backingLevel').value = level+'%';
  if (backingGain) backingGain.gain.setTargetAtTime(level/100, audio.currentTime, .015);
}

function clickAt(time, strong) {
  const oscillator = audio.createOscillator(), gain = audio.createGain();
  oscillator.frequency.value = strong ? 1175 : 880;
  gain.gain.setValueAtTime(.14, time);
  gain.gain.exponentialRampToValueAtTime(.001, time+.055);
  oscillator.connect(gain).connect(output);
  oscillator.start(time);
  oscillator.stop(time+.06);
  return oscillator;
}

async function start(mode) {
  if (game || loading || !chart) return;
  loading = true;
  controls();
  status('正在准备音色…');
  try {
    if (!audio) {
      audio = new AudioContext();
      output = audio.createDynamicsCompressor();
      output.connect(audio.destination);
      backingGain = audio.createGain();
      backingGain.connect(output);
      updateBackingVolume();
    }
    await Promise.all([audio.resume(), loadScore()]);
    const last = attempt();
    if (mode === 'replay' && !last?.notes.length) {
      status('请先完成一次练习。');
      return;
    }
    const tone = score.midi_tones.find(tone => tone.program === Number(el('midiProgram').value));
    const [sample, backing] = await Promise.all([
      tone.synth ? null : bank(tone.program), el('backing').checked ? loadBacking() : null
    ]);
    const notes = mode === 'replay' ? last.notes : chart.notes;
    const speed = mode === 'replay' ? last.speed : Number(el('speed').value);
    const lead = mode === 'practice' ? 3*score.beat : Math.max(0, -notes[0].start);
    const end = Math.max(chart.end, duration(notes));
    game = {mode, chart, notes, speed, start:audio.currentTime+.08+lead/speed, sample, tone, end,
            deadline:end+(mode === 'practice' ? .45 : .06)*speed,
            nodes:[], held:new Map(), hits:new Set(), recorded:[], frame:null};
    if (backing) startBacking(game, backing);
    if (mode === 'practice') {
      for (let beat = 3; beat > 0; beat--) game.nodes.push(clickAt(game.start-beat*score.beat/speed, beat === 3));
      canvas.focus({preventScroll:true});
    } else {
      for (const note of notes) {
        const voice = startMidiVoice(audio, output, tone, sample, note.pitch,
          game.start + note.start/speed, (note.end-note.start)/speed, 0, speed);
        if (voice) game.nodes.push(...voice.sources);
      }
    }
    game.frame = requestAnimationFrame(step);
  } catch (error) {
    stop();
    status(error.message);
  } finally {
    loading = false;
    controls();
  }
}

function press(key) {
  const run = game;
  if (run?.mode !== 'practice' || run.held.has(key)) return;
  const time = clock(run), window = .21*run.speed;
  if (time < -window || time >= run.deadline) return;
  let hit = -1, best = window;
  let sameKey, nearest = Infinity;
  run.chart.notes.forEach((note, index) => {
    if (note.key !== key) return;
    const error = Math.abs(note.start-time);
    if (error < nearest) { sameKey = note; nearest = error; }
    if (!run.hits.has(index) && error <= best) { hit = index; best = error; }
  });
  if (hit >= 0) run.hits.add(hit);
  const pitch = run.chart.notes[hit]?.pitch ?? sameKey?.pitch ?? keyPitches[key-1];
  const voice = startMidiVoice(audio, output, run.tone, run.sample, pitch, audio.currentTime, Infinity, 0, run.speed);
  const played = {key, pitch, label:run.chart.notes[hit]?.label ?? String(key), start:time, end:time, hit};
  run.recorded.push(played);
  run.held.set(key, {played, voice});
  keys[key-1].setAttribute('aria-pressed', 'true');
}

function release(key) {
  const held = game?.held.get(key);
  if (!held) return;
  held.played.end = Math.max(held.played.start, clock(game));
  held.voice?.release();
  game.held.delete(key);
  keys[key-1].setAttribute('aria-pressed', 'false');
}

function stop(completed = false) {
  if (!game) return;
  const run = game;
  for (const key of run.held.keys()) release(key);
  cancelAnimationFrame(run.frame);
  run.nodes.forEach(node => node.stop());
  game = null;
  if (completed && run.mode === 'practice') {
    attempts.set(run.chart.key, {notes:run.recorded, speed:run.speed, hits:run.hits.size});
    renderResult();
  }
  status(completed && run.mode === 'practice' ? '练习完成。' : completed ? '播放完成。' : '已停止。');
  controls();
  draw();
  drawComparison();
}

function step() {
  if (!game) return;
  const time = clock(game);
  if (time >= game.deadline) { stop(true); return; }
  if (game.mode === 'practice') {
    const text = time < 0 ? `倒数 ${Math.min(3, Math.ceil(-time/score.beat))}` : '跟着落块按键';
    if (el('status').textContent !== text) status(text);
  } else {
    const text = game.mode === 'reference' ? '正在播放基准' : '正在回放我的演奏';
    if (el('status').textContent !== text) status(text);
  }
  draw();
  if (game.mode !== 'practice') drawComparison();
  game.frame = requestAnimationFrame(step);
}

function surface(element) {
  const {width, height} = element.getBoundingClientRect(), ratio = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(width*ratio)), h = Math.max(1, Math.round(height*ratio));
  if (element.width !== w || element.height !== h) { element.width = w; element.height = h; }
  const paint = element.getContext('2d');
  paint.setTransform(ratio,0,0,ratio,0,0);
  paint.clearRect(0,0,width,height);
  return {paint, width, height};
}

function draw() {
  const {paint, width, height} = surface(canvas);
  const lane = width/keyLetters.length, line = height-31;
  const time = game ? clock(game) : -1.25, scale = (line-12)/(2.1*(game?.speed || 1));
  for (let i = 0; i < keyLetters.length; i++) {
    paint.fillStyle = game?.held.has(i+1) ? '#2c5659' : i%2 ? '#203a44' : '#1b323b';
    paint.fillRect(i*lane,0,lane,height);
    paint.fillStyle = '#455f68';
    paint.fillRect(i*lane,0,1,height);
  }
  paint.save();
  paint.beginPath(); paint.rect(0,0,width,line+7); paint.clip();
  for (const [i,note] of (game?.notes ?? chart?.notes ?? []).entries()) {
    const bottom = line-(note.start-time)*scale, top = line-(note.end-time)*scale;
    if (bottom < 0 || top > line+7) continue;
    const x = (note.key-1)*lane+6;
    paint.fillStyle = game?.hits.has(i) ? '#a9dab4' : '#80cdbb';
    paint.fillRect(x, top, Math.max(2,lane-12), Math.max(3,bottom-top));
    if (bottom-top > 15) {
      paint.fillStyle = '#112d36'; paint.font = 'bold 13px sans-serif'; paint.textAlign = 'center';
      paint.fillText(note.label, x+(lane-12)/2, bottom-4, Math.max(1,lane-16));
    }
  }
  paint.restore();
  paint.fillStyle = '#f4d47a'; paint.fillRect(0,line,width,2);
}

function drawComparison() {
  const last = attempt(), target = chart;
  if (!last || !target) return;
  const {paint, width} = surface(el('comparison'));
  const left = 82, start = Math.min(0, last.notes[0]?.start ?? 0);
  const end = Math.max(duration(last.notes), target.end, .1);
  const x = t => left + (t-start)*(width-left-8)/(end-start);
  for (const [label, notes, top, color] of [['基准',target.notes,15,'#244f63'], ['我的演奏',last.notes,52,'#35786d']]) {
    paint.font = '13px sans-serif'; paint.fillStyle = '#24434f';
    paint.fillText(label,9,top+15);
    paint.fillStyle = color;
    for (const note of notes) paint.fillRect(x(note.start),top,Math.max(2,x(note.end)-x(note.start)),20);
  }
  paint.fillStyle = '#617a84'; paint.fillRect(x(0),7,1,72);
  if (game && game.mode !== 'practice') {
    paint.fillStyle = '#c56933';
    paint.fillRect(x(clock(game)),7,2,72);
  }
}

function renderResult() {
  const last = attempt();
  el('results').hidden = !last;
  if (!last) return;
  const target = chart.notes, suggestions = [];
  const extra = last.notes.length-last.hits, missed = target.length-last.hits;
  el('summary').textContent = `命中 ${last.hits} / ${target.length} · 漏按 ${missed} · 多按 ${extra}`;
  const issues = [];
  for (const note of last.notes) {
    if (note.hit < 0) continue;
    const reference = target[note.hit];
    const onset = (note.start-reference.start)*1000/last.speed;
    const length = (note.end-note.start-reference.end+reference.start)*1000/last.speed;
    if (Math.abs(onset) >= 60) issues.push([Math.abs(onset), `第 ${note.hit+1} 音${onset < 0 ? '抢' : '晚'}了约 ${Math.round(Math.abs(onset))} 毫秒。`]);
    if (Math.abs(length) >= 90) issues.push([Math.abs(length), `第 ${note.hit+1} 音按得偏${length < 0 ? '短' : '长'}，约差 ${Math.round(Math.abs(length))} 毫秒。`]);
  }
  if (missed) suggestions.push(`有 ${missed} 个音未命中，可先听基准，或降速再练。`);
  suggestions.push(...issues.sort((a,b) => b[0]-a[0]).slice(0,4).map(issue => issue[1]));
  if (extra) suggestions.push(`有 ${extra} 次额外按键，留意数字和落块到线的时机。`);
  if (!suggestions.length) suggestions.push('起音和按键时长都在判定容差内。');
  el('suggestions').replaceChildren(...suggestions.map(text => {
    const item = document.createElement('li'); item.textContent = text; return item;
  }));
  drawComparison();
}

for (let key = 1; key <= keyLetters.length; key++) {
  const button = document.createElement('button');
  const letter = keyLetters[key-1], degree = key === 8 ? '1̇' : String(key);
  button.textContent = `${letter} · ${degree}`;
  button.setAttribute('aria-label', `${letter} 键，${key === 8 ? '高音 1' : degree}`);
  button.disabled = true;
  button.setAttribute('aria-pressed', 'false');
  button.onpointerdown = event => {
    if (event.button !== 0) return;
    button.setPointerCapture(event.pointerId);
    press(key);
  };
  button.onpointerup = button.onpointercancel = button.onlostpointercapture = () => release(key);
  el('keys').append(button);
  keys.push(button);
}

function keyboardKey(event) {
  return event.code.startsWith('Key') && event.code.length === 4 ? keyLetters.indexOf(event.code[3])+1 : 0;
}
document.addEventListener('keydown', event => {
  if (game?.mode !== 'practice' || event.ctrlKey || event.metaKey || event.altKey) return;
  const key = keyboardKey(event);
  if (key) { event.preventDefault(); if (!event.repeat) press(key); }
});
document.addEventListener('keyup', event => { const key = keyboardKey(event); if (key) release(key); });
window.addEventListener('blur', () => { for (const key of game?.held.keys() ?? []) release(key); });
el('phrase').onchange = () => chooseRange(chart?.first === chart?.last ? '' : el('lastPhrase').value);
el('lastPhrase').onchange = () => chooseRange();
el('backing').onchange = controls;
el('backingVolume').oninput = updateBackingVolume;
el('begin').onclick = () => start('practice');
el('reference').onclick = () => start('reference');
el('replay').onclick = () => start('replay');
el('stop').onclick = () => stop();
new ResizeObserver(() => { draw(); drawComparison(); }).observe(canvas);
loadScore().then(() => status('选好起始乐句、结束乐句和速度，开始练习。')).catch(error => status(error.message));
