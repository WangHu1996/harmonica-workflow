'use strict';

const el = id => document.getElementById(id);
const canvas = el('fallingNotes');
const keys = [];
const tones = new Map(), attempts = new Map();
const keyLetters = 'SDFGHJKL';
const keyPitches = [60, 62, 64, 65, 67, 69, 71, 72];
const keyColors = ['#ff929f', '#ffba75', '#ffe27d', '#b9df77', '#6fdcba', '#7ccfff', '#a7b3ff', '#e8a6f5'];
const timingGrades = ['Perfect', 'Good', 'Normal'];
const headWindows = [35, 80, 150];
const tailWindows = [90, 150, 220];
const tapBeats = 1;
const headWeight = 80, tailWeight = 20, extraPenalty = 5;
const maximumScore = 1_000_000;
const judgementValues = {Perfect: 1, Good: .75, Normal: .5, Miss: 0};
const judgementColors = {Perfect: '#ffe287', Good: '#9deacf', Normal: '#bfceff', Miss: '#ff9da6'};
const ranks = [[.98, 'SSS'], [.95, 'SS'], [.9, 'S'], [.8, 'A'], [.7, 'B'], [.6, 'C'], [0, 'D']];
const scoreFormat = new Intl.NumberFormat('zh-CN');
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
let score, chart, audio, output, backingGain, game, backingBuffer, loading = false;

function status(text) { el('status').textContent = text; }
function attempt() { return attempts.get(chart?.key); }
function clock(run, eventTime = performance.now()) {
  // 对准实际播放到的采样位置，供落块和按键共用。
  const stamp = audio.getOutputTimestamp?.();
  const now = stamp?.performanceTime > 0 && audio.state === 'running'
    ? stamp.contextTime + (eventTime-stamp.performanceTime)/1000 : audio.currentTime;
  return (now-run.start)*run.speed;
}
function duration(notes) { return notes.reduce((end, note) => Math.max(end, note.end), 0); }

function timingGrade(delta, windows) {
  const index = windows.findIndex(limit => Math.abs(delta) <= limit);
  return timingGrades[index] ?? 'Miss';
}

function scoreTotal(grading) {
  if (!grading) return 0;
  const points = grading.points - extraPenalty*grading.extra;
  return Math.round(maximumScore*Math.max(0, points)/((headWeight+tailWeight)*grading.heads.length));
}

function renderLiveScore(grading = attempt()?.grading) {
  el('liveScore').textContent = scoreFormat.format(scoreTotal(grading));
  el('liveCombo').textContent = grading?.combo ?? 0;
}

function clearJudgements() {
  for (const id of ['headJudgement', 'tailJudgement']) {
    const display = el(id);
    display.getAnimations().forEach(animation => animation.cancel());
    display.hidden = true;
  }
}

function feedback(run, kind, grade, key, detail) {
  const display = el(`${kind}Judgement`);
  display.getAnimations().forEach(animation => animation.cancel());
  display.dataset.judgement = grade;
  display.firstElementChild.textContent = (kind === 'tail' ? '收音 ' : '') + grade.toUpperCase();
  display.lastElementChild.textContent = detail;
  display.hidden = false;
  const entry = reducedMotion.matches ? {opacity: 1} : {opacity: .55, transform: 'scale(1.12)'};
  const animation = display.animate([entry, {opacity: 1, offset: .17}, {opacity: 1, offset: .68}, {opacity: 0}],
    {duration: kind === 'head' ? 700 : 540});
  animation.onfinish = () => { display.hidden = true; };
  run.grading.flashes[key-1] = {color: judgementColors[grade], until: performance.now()+280};
}

function timingDetail(delta) {
  const ms = Math.round(Math.abs(delta));
  return ms ? `${delta < 0 ? '早' : '晚'} ${ms} ms` : '对拍';
}

function judgeHead(run, index, grade, detail) {
  const grading = run.grading;
  grading.heads[index] = grade;
  grading.counts[grade]++;
  grading.combo = grade === 'Miss' ? 0 : grading.combo+1;
  grading.maxCombo = Math.max(grading.combo, grading.maxCombo);
  const weight = run.notes[index].hold ? headWeight : headWeight+tailWeight;
  grading.points += weight*judgementValues[grade];
  feedback(run, 'head', grade, run.notes[index].key, detail);
  renderLiveScore(grading);
}

function missOverdueHeads(run, time) {
  const grading = run.grading;
  while (grading.nextMiss < run.notes.length) {
    const index = grading.nextMiss;
    if ((time-run.notes[index].start)*1000/run.speed <= headWindows.at(-1)) break;
    grading.nextMiss++;
    if (!grading.heads[index]) judgeHead(run, index, 'Miss', '漏按');
  }
}

function judgeTail(run, held, grade, detail) {
  held.tailJudged = true;
  run.grading.points += tailWeight*judgementValues[grade];
  feedback(run, 'tail', grade, held.played.key, detail);
  renderLiveScore(run.grading);
}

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
      return phrase.notes.map(note => ({
        ...note, start:note.start+offset, end:note.end+offset,
        // 用谱面拍长分类，降速练习时同一个音仍然是点按或长按。
        hold: note.end-note.start > score.beat*tapBeats + 1e-6
      }));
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
  clearJudgements();
  renderLiveScore();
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
            nodes:[], held:new Map(), recorded:[], frame:null};
    clearJudgements();
    if (backing) startBacking(game, backing);
    if (mode === 'practice') {
      game.grading = {heads: Array(notes.length).fill(null), nextMiss: 0,
        counts: {Perfect: 0, Good: 0, Normal: 0, Miss: 0}, points: 0, extra: 0, combo: 0, maxCombo: 0, flashes: []};
      renderLiveScore(game.grading);
      el('results').hidden = true;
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

function press(key, eventTime) {
  const run = game;
  if (run?.mode !== 'practice' || run.held.has(key)) return;
  const time = clock(run, eventTime), window = headWindows.at(-1);
  if (time*1000/run.speed < -window || time >= run.deadline) return;
  missOverdueHeads(run, time);
  let hit = -1, best = Infinity;
  let sameKey, nearest = Infinity;
  run.chart.notes.forEach((note, index) => {
    if (note.key !== key) return;
    const error = Math.abs((time-note.start)*1000/run.speed);
    if (error < nearest) { sameKey = note; nearest = error; }
    if (!run.grading.heads[index] && error <= window && error < best) { hit = index; best = error; }
  });
  if (hit >= 0) {
    const delta = (time-run.notes[hit].start)*1000/run.speed;
    judgeHead(run, hit, timingGrade(delta, headWindows), timingDetail(delta));
  } else {
    run.grading.extra++;
    run.grading.combo = 0;
    feedback(run, 'head', 'Miss', key, '多按');
    renderLiveScore(run.grading);
  }
  const target = run.notes[hit];
  const pitch = target?.pitch ?? sameKey?.pitch ?? keyPitches[key-1];
  const voice = startMidiVoice(audio, output, run.tone, run.sample, pitch, audio.currentTime, Infinity, 0, run.speed);
  const played = {key, pitch, label:target?.label ?? String(key), start:time, end:time, hit, hold:target?.hold};
  run.recorded.push(played);
  run.held.set(key, {played, voice});
  keys[key-1].setAttribute('aria-pressed', 'true');
}

function release(key, eventTime, scoreRelease = true) {
  const run = game, held = run?.held.get(key);
  if (!held) return;
  held.played.end = Math.max(held.played.start, clock(run, eventTime));
  held.voice?.release();
  run.held.delete(key);
  keys[key-1].setAttribute('aria-pressed', 'false');
  if (scoreRelease && !held.tailJudged && held.played.hold) {
    const delta = (held.played.end-run.notes[held.played.hit].end)*1000/run.speed;
    judgeTail(run, held, timingGrade(delta, tailWindows), timingDetail(delta));
  }
}

function stop(completed = false) {
  if (!game) return;
  const run = game;
  for (const key of run.held.keys()) release(key, undefined, false);
  cancelAnimationFrame(run.frame);
  run.nodes.forEach(node => node.stop());
  game = null;
  if (completed && run.mode === 'practice') {
    attempts.set(run.chart.key, {notes:run.recorded, speed:run.speed, grading:run.grading});
  }
  if (!completed) clearJudgements();
  renderLiveScore();
  renderResult();
  status(completed && run.mode === 'practice' ? '练习完成。' : completed ? '播放完成。' : '已停止。');
  controls();
  draw();
}

function step() {
  if (!game) return;
  const time = clock(game);
  if (game.mode === 'practice') {
    missOverdueHeads(game, time);
    for (const held of game.held.values()) {
      if (held.tailJudged || !held.played.hold) continue;
      const delta = (time-game.notes[held.played.hit].end)*1000/game.speed;
      if (delta > tailWindows.at(-1)) judgeTail(game, held, 'Miss', '松键过晚');
    }
  }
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
  const flashes = game?.grading?.flashes, now = performance.now();
  for (let i = 0; i < keyLetters.length; i++) {
    paint.fillStyle = game?.held.has(i+1) ? '#2c5659' : i%2 ? '#203a44' : '#1b323b';
    paint.fillRect(i*lane,0,lane,height);
    paint.fillStyle = '#455f68';
    paint.fillRect(i*lane,0,1,height);
    const flash = flashes?.[i];
    if (flash?.until > now) {
      paint.fillStyle = flash.color;
      paint.globalAlpha = .58*(flash.until-now)/280;
      paint.fillRect(i*lane+1,line-13,lane-1,height-line+13);
      paint.globalAlpha = 1;
    }
  }
  paint.save();
  paint.beginPath(); paint.rect(0,0,width,line+7); paint.clip();
  for (const [i,note] of (game?.notes ?? chart?.notes ?? []).entries()) {
    const bottom = line-(note.start-time)*scale;
    const length = Math.max(3, (note.end-note.start)*scale);
    const height = note.hold ? length : Math.min(20, length);
    const top = bottom-height;
    if (bottom < 0 || top > line+7) continue;
    const x = (note.key-1)*lane+6, blockWidth = Math.max(2,lane-12);
    const grade = game?.grading?.heads[i];
    paint.globalAlpha = grade === 'Miss' ? .45 : 1;
    paint.fillStyle = keyColors[note.key-1];
    paint.fillRect(x, top, blockWidth, height);
    if (note.hold) {
      paint.fillStyle = '#eff5f4';
      paint.fillRect(x, top, blockWidth, 2);
    }
    if (height > 15) {
      paint.fillStyle = '#112d36'; paint.font = 'bold 13px sans-serif'; paint.textAlign = 'center';
      paint.fillText(note.label, x+(lane-12)/2, bottom-4, Math.max(1,lane-16));
    }
    paint.globalAlpha = 1;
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
  for (const [label, notes, top] of [['基准',target.notes,15], ['我的演奏',last.notes,52]]) {
    paint.font = '13px sans-serif'; paint.fillStyle = '#24434f';
    paint.fillText(label,9,top+15);
    for (const note of notes) {
      paint.fillStyle = keyColors[note.key-1];
      paint.fillRect(x(note.start),top,Math.max(2,x(note.end)-x(note.start)),20);
    }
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
  const {counts, extra, maxCombo} = last.grading, missed = counts.Miss;
  const total = scoreTotal(last.grading);
  const [, rank] = ranks.find(([minimum]) => total >= minimum*maximumScore);
  el('resultRank').textContent = rank;
  el('resultRank').dataset.tier = rank.startsWith('S') ? 'top' : '';
  el('resultScore').textContent = scoreFormat.format(total);
  el('summary').textContent = `命中 ${target.length-missed} / ${target.length} · 多按 ${extra} · 最高连击 ${maxCombo}`;
  for (const [grade, count] of Object.entries(counts)) el(`count${grade}`).textContent = count;
  const issues = [];
  for (const note of last.notes) {
    if (note.hit < 0) continue;
    const reference = target[note.hit];
    const onset = (note.start-reference.start)*1000/last.speed;
    const offset = (note.end-reference.end)*1000/last.speed;
    if (Math.abs(onset) > headWindows[0]) issues.push([Math.abs(onset), `第 ${note.hit+1} 音起音偏${timingDetail(onset)}。`]);
    if (reference.hold && Math.abs(offset) > tailWindows[0]) {
      issues.push([Math.abs(offset), `第 ${note.hit+1} 音松键偏${timingDetail(offset)}。`]);
    }
  }
  if (missed) suggestions.push(`有 ${missed} 个音未命中，可先听基准，或降速再练。`);
  suggestions.push(...issues.sort((a,b) => b[0]-a[0]).slice(0,4).map(issue => issue[1]));
  if (extra) suggestions.push(`有 ${extra} 次额外按键，留意数字和落块到线的时机。`);
  if (!suggestions.length) suggestions.push(target.some(note => note.hold)
    ? '起音和长音松键都在 PERFECT 范围内。' : '起音都在 PERFECT 范围内。');
  el('suggestions').replaceChildren(...suggestions.map(text => {
    const item = document.createElement('li'); item.textContent = text; return item;
  }));
  drawComparison();
}

for (let key = 1; key <= keyLetters.length; key++) {
  const button = document.createElement('button');
  const letter = keyLetters[key-1], degree = key === 8 ? '1̇' : String(key);
  button.textContent = `${letter} · ${degree}`;
  button.style.setProperty('--key-color', keyColors[key-1]);
  button.setAttribute('aria-label', `${letter} 键，${key === 8 ? '高音 1' : degree}`);
  button.disabled = true;
  button.setAttribute('aria-pressed', 'false');
  button.onpointerdown = event => {
    if (event.button !== 0) return;
    button.setPointerCapture(event.pointerId);
    press(key, event.timeStamp);
  };
  button.onpointerup = button.onpointercancel = button.onlostpointercapture = event => release(key, event.timeStamp);
  el('keys').append(button);
  keys.push(button);
}

function keyboardKey(event) {
  return event.code.startsWith('Key') && event.code.length === 4 ? keyLetters.indexOf(event.code[3])+1 : 0;
}
document.addEventListener('keydown', event => {
  if (game?.mode !== 'practice' || event.ctrlKey || event.metaKey || event.altKey) return;
  const key = keyboardKey(event);
  if (key) { event.preventDefault(); if (!event.repeat) press(key, event.timeStamp); }
});
document.addEventListener('keyup', event => { const key = keyboardKey(event); if (key) release(key, event.timeStamp); });
window.addEventListener('blur', () => { for (const key of game?.held.keys() ?? []) release(key); });
el('phrase').onchange = () => chooseRange(chart?.first === chart?.last ? '' : el('lastPhrase').value);
el('lastPhrase').onchange = () => chooseRange();
el('backing').onchange = controls;
el('backingVolume').oninput = updateBackingVolume;
el('begin').onclick = () => start('practice');
el('reference').onclick = () => start('reference');
el('replay').onclick = () => start('replay');
el('stop').onclick = () => stop();
el('timingRules').textContent = `PERFECT / GOOD / NORMAL 的误差上限，起音为 ${headWindows.join(' / ')} ms，收音为 ${tailWindows.join(' / ')} ms。` +
  `${tapBeats} 拍及以内只判起音，超过 ${tapBeats} 拍时起音占 ${headWeight}%，松键占 ${tailWeight}%。` +
  `漏按和多按会中断连击，每次多按扣一个音满分的 ${extraPenalty}%。`;
new ResizeObserver(() => { draw(); drawComparison(); }).observe(canvas);
loadScore().then(() => status('选好起始乐句、结束乐句和速度，开始练习。')).catch(error => status(error.message));
