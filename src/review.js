'use strict';

const el = id => document.getElementById(id);
const canvas = el('timeline');
const paint = canvas.getContext('2d');
const round = t => Math.round(t * 10000) / 10000;
const clamp = (n, a, b) => Math.min(b, Math.max(a, n));
const message = text => { el('status').textContent = text; };
const waveformSize = 172;

let data, token, revision, alignment, origin, buffers, context, grid, savedGrid;
let ranges = [], row = 0, selected = 0, weak, reviewed, baseline, history = [], rowOf = [];
let picked = new Set();
let structureDirty = false;
let clipboard = null;
let marquee = null;
let position = 0, playback = null, session = null, busy = false;
let playRequest = 0;
let midiCache = null;
let structureVersion = 0;
let redoStack = [];
let pendingCalib = null;
let autoSaveTimer = null;
let drag = null;
let zoomX = 1, zoomY = 1;
// 自由视图：平移后固定一个时间窗，不再跟着当前乐句；选句或「回到本句」时清空。
let free = null;
const mixer = {};
// 拖动音符时长度只取这些标准时值（单位：拍），与 MIDI 导出的时值表一致。
const DURATIONS = [0.125, 0.25, 0.375, 0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8];

function setupMixer(levels) {
  const limiter = context.createDynamicsCompressor();
  limiter.threshold.value = -5;
  limiter.knee.value = 8;
  limiter.ratio.value = 8;
  limiter.connect(context.destination);
  for (const name of ['original','backing','midi','click']) {
    const slider = el('volume-'+name);
    const gain = context.createGain();
    gain.connect(limiter);
    mixer[name] = gain;
    if (levels[name] !== undefined) slider.value = levels[name];
    gain.gain.value = Number(slider.value)/100;
    el('level-'+name).textContent = slider.value+'%';
    slider.oninput = () => {
      const level = Number(slider.value)/100;
      const active = playback && (name === el('track').value || (name === 'midi' && playback.events) ||
                                 (name === 'click' && el('click').checked));
      if (active) {
        gain.gain.setTargetAtTime(level,context.currentTime,.012);
      } else {
        gain.gain.cancelScheduledValues(0);
        gain.gain.value = level;
      }
      el('level-'+name).textContent = slider.value+'%';
    };
    slider.onchange = async () => {
      const volumes = Object.fromEntries(Object.keys(mixer).map(track=>[track,Number(el('volume-'+track).value)]));
      try {
        const response = await fetch('/mixer',{method:'POST',keepalive:true,
          headers:{'Content-Type':'application/json','X-Review-Key':token},body:JSON.stringify(volumes)});
        if (!response.ok) throw Error((await response.json()).error);
      } catch (error) { message(error.message); }
    };
  }
}

function midiEvents() {
  const payload = {revision, changes:changes(), grid, v:structureVersion};
  const key = JSON.stringify(payload);
  if (midiCache?.key === key) return midiCache.promise;
  const entry = {key, events:null};
  midiCache = entry;
  entry.promise = fetch('/midi-preview',{method:'POST',
    headers:{'Content-Type':'application/json','X-Review-Key':token},body:key}).then(async response => {
    const result = await response.json();
    if (!response.ok) throw Error(result.error);
    entry.events = result.events;
    return entry.events;
  }).catch(error => {
    if (midiCache === entry) midiCache = null;
    throw error;
  });
  return entry.promise;
}

// 增删音后让 MIDI 预览跟着重算，不用再点一次才刷新。
function refreshMidi() {
  midiEvents().then(() => { showMidiLength(); draw(); }).catch(() => {});
}

// 顶部校准状态：页面里一改就同步，保存后也会按服务端的值刷新。
function updateCalib() {
  const ok = !!data.calibrated;
  el('calibState').textContent = ok ? '状态：已校准' : '状态：未校准';
  el('calibState').style.color = ok ? '#1f7a3f' : '#a15c00';
  el('calibOn').disabled = ok;
  el('calibOff').disabled = !ok;
}

function showMidiLength() {
  const note = data.notes[selected], normalized = midiCache?.events?.[selected];
  el('current').textContent = '第 ' + (selected+1) + ' 音 · ' + note.start.toFixed(3) + '–' +
    note.end.toFixed(3) + ' 秒 · MIDI 时值 ' + (normalized ? normalized.beats + ' 拍' : '…');
}

function bounds(adjustment = grid.adjustment) {
  if (!buffers.original) return [0, Math.min(data.duration, buffers.backing.duration)];
  const referenceZero = origin + adjustment;
  return [Math.max(0, referenceZero),
          Math.min(data.duration, buffers.backing.duration, referenceZero + buffers.original.duration)];
}

function currentTime() {
  return playback ? Math.min(playback.end, playback.start + Math.max(0, context.currentTime - playback.clock) * playback.rate) : position;
}

function snap(time) {
  const div = Number(el('snap').value);
  const step = 60 / grid.bpm / div;
  return round(div ? grid.phase + Math.round((time - grid.phase) / step) * step : time);
}

function nearestGridInside(time, lo, hi) {
  const div = Number(el('snap').value);
  if (!div) return round(clamp(time, lo, hi));
  const step = 60 / grid.bpm / div;
  const nearest = clamp(Math.round((time-grid.phase)/step),
                        Math.ceil((lo-grid.phase)/step), Math.floor((hi-grid.phase)/step));
  const snapped = round(grid.phase + nearest * step);
  if (snapped < lo-.00005 || snapped > hi+.00005) throw Error('此处没有可用拍点，请选更细的拍格。');
  return snapped;
}

// 拖动音符时的吸附：位置按当前拍格，长度按标准时值，并限制在相邻音之间。
function gridTime(time) {
  const div = Number(el('snap').value);
  if (!div) return time;
  const step = 60 / grid.bpm / div;
  return grid.phase + Math.round((time - grid.phase) / step) * step;
}

function fitLength(seconds, space) {
  const beat = 60/grid.bpm;
  const wanted = seconds/beat;
  const max = Math.max(.125, space/beat);
  const fits = DURATIONS.filter(value => value <= max+1e-9);
  const value = fits.length ? fits.reduce((best, v) => Math.abs(v-wanted) < Math.abs(best-wanted) ? v : best)
                            : max;
  return value*beat;
}

function timeToX(time, a, b, width) {
  return (time-a)*width/Math.max(1e-9, b-a);
}

function hitNote(x, width) {
  const [a,b] = viewport();
  let exact = -1, near = -1, best = 6;
  for (const i of visible()) {
    const n = data.notes[i];
    const x0 = timeToX(n.start,a,b,width), x1 = timeToX(n.end,a,b,width);
    if (x >= x0 && x <= x1) {
      // 相邻两音共享边界时取左边那个，这样拖右边缘改的是前一个音的时值。
      if (exact < 0) exact = i;
    } else if (x >= x0-4 && x <= x1+4) {
      const distance = Math.abs(x-(x0+x1)/2);
      if (near < 0 || distance < best) { near = i; best = distance; }
    }
  }
  return exact >= 0 ? exact : near;
}

// 音符条右边缘的拖动感应区：窄音块也留 2 像素，宽音块最多 7 像素。
function edgeZone(n, a, b, width) {
  const span = timeToX(n.end,a,b,width)-timeToX(n.start,a,b,width);
  return Math.min(7, Math.max(2, span*.3));
}

// 拖动过程中同步下面的时值输入、当前音信息和选中高亮，不重建整行按钮。
function syncFields() {
  const n = data.notes[selected], beat = 60/grid.bpm;
  if (!n) return;
  el('start').value = n.start;
  el('end').value = n.end;
  el('beatStart').value = round((n.start-grid.phase)/beat);
  el('beatLength').value = round((n.end-n.start)/beat);
  el('current').textContent = '第 ' + (selected+1) + ' 音 · ' + n.start.toFixed(3) + '–' +
    n.end.toFixed(3) + ' 秒 · ' + ((n.end-n.start)/beat).toFixed(3) + ' 拍';
  for (const b of el('notes').children) {
    b.setAttribute('aria-pressed', String(Number(b.dataset.index) === selected));
  }
}

function validateNotes() {
  let last = 0;
  for (const [i,n] of data.notes.entries()) {
    if (!Number.isFinite(n.start) || !Number.isFinite(n.end) || n.start < last ||
        Math.round(n.end*100) <= Math.round(n.start*100) || n.end > data.duration) {
      throw Error('第 ' + (i+1) + ' 音与相邻音重叠或时值太短，请调整起止或细分拍。');
    }
    last = n.end;
  }
}

function capture() {
  return { times: data.notes.map(n => [n.start, n.end]), reviewed: [...reviewed],
           picked: [...picked], notes: JSON.parse(JSON.stringify(data.notes)), changed: structureDirty };
}

function restore(snapshot) {
  if (snapshot.notes) {
    data.notes = JSON.parse(JSON.stringify(snapshot.notes));
    rebuildRanges();
  } else {
    snapshot.times.forEach(([start, end], i) => Object.assign(data.notes[i], {start, end}));
  }
  reviewed = new Set(snapshot.reviewed);
  picked = new Set(snapshot.picked || []);
  structureDirty = !!snapshot.changed;
  row = Math.min(row, Math.max(0, ranges.length-1));
  selected = Math.min(selected, data.notes.length-1);
  renderRow?.();
  draw();
}

// 增删音符后按 phrase 重新分组；乐句下拉和行号一起更新。
function rebuildRanges() {
  ranges = []; rowOf = [];
  data.notes.forEach((n, i) => {
    if (!i || data.notes[i-1].phrase !== n.phrase) ranges.push([]);
    ranges.at(-1).push(i);
    rowOf[i] = ranges.length-1;
  });
  const select = el('phrase');
  const keep = select.value;
  select.replaceChildren();
  for (const [i, items] of ranges.entries()) {
    select.add(new Option('第 '+(i+1)+' 句 · '+data.notes[items[0]].start.toFixed(2)+' 秒', i));
  }
  select.value = String(Math.min(Number(keep)||0, ranges.length-1));
}

function pickedIndices() {
  return picked.size ? [...picked].sort((a,b)=>a-b) : (selected >= 0 ? [selected] : []);
}

// 删除所选（或当前音）；保存时按整表提交，序号会重新排列。
function deletePicked() {
  if (session || busy) return;
  const gone = new Set(pickedIndices());
  if (!gone.size || gone.size >= data.notes.length) return;
  const before = capture();
  const kept = [], map = new Map();
  data.notes.forEach((n, i) => {
    if (!gone.has(i)) { kept.push(n); map.set(i+1, kept.length); }
  });
  data.notes = kept;
  reviewed = new Set([...reviewed].map(i => map.get(i)).filter(Boolean));
  picked.clear();
  structureDirty = true;
  structureVersion += 1;
  redoStack.length = 0;
  rebuildRanges();
  row = Math.min(row, ranges.length-1);
  selected = ranges[row][0];
  history.push(before);
  renderRow(); renderControls(); draw();
  refreshMidi();
  message(`已删除 ${gone.size} 个音，点「保存校时」生效。`);
}

// 复制所选到本句后面：整段平移一个“句长 + 一拍”，后面要有足够空拍。
function duplicatePicked() {
  if (session || busy) return;
  const src = pickedIndices();
  if (!src.length) return;
  const first = src[0], last = src[src.length-1];
  const beat = 60/grid.bpm;
  const span = data.notes[last].end - data.notes[first].start;
  const shift = span + beat;
  const next = last+1 < data.notes.length ? data.notes[last+1].start : data.duration;
  if (data.notes[last].end + shift > next - 1e-6) {
    message('后面没有足够空拍放副本，先删掉多余音符或把后面的音往后移。');
    return;
  }
  const before = capture();
  const phrase = Math.max(...data.notes.map(n => n.phrase)) + 1;
  const copies = src.map(i => ({
    ...JSON.parse(JSON.stringify(data.notes[i])),
    start: round(data.notes[i].start + shift),
    end: round(data.notes[i].end + shift),
    phrase,
  }));
  data.notes.splice(last+1, 0, ...copies);
  const map = new Map();
  for (let i = 0; i <= last; i++) map.set(i+1, i+1);
  for (let i = last+1; i < data.notes.length - copies.length; i++) map.set(i+1, i+1+copies.length);
  reviewed = new Set([...reviewed].map(i => map.get(i)).filter(Boolean));
  picked = new Set(copies.map((_, k) => last+1+k));
  structureDirty = true;
  structureVersion += 1;
  redoStack.length = 0;
  rebuildRanges();
  row = rowOf[last+1];
  selected = last+1;
  history.push(before);
  renderRow(); renderControls(); draw();
  refreshMidi();
  message(`已复制 ${copies.length} 个音到后面，点「保存校时」生效。`);
}

// 把 MIDI 音高写回简谱文本：级数 + 升降号 + 八度括号（成对出现，供解析器配对）。
function relabel(pitch) {
  const names = [0, 2, 4, 5, 7, 9, 11];
  const pc = ((pitch % 12) + 12) % 12;
  let best = {d: 0, acc: 0, cost: 99};
  for (let d = 0; d < 7; d++) for (const acc of (0, -1, 1)) {
    const diff = Math.abs((((names[d] + acc) % 12) + 12) % 12 - pc);
    const cost = Math.min(diff, 12 - diff);
    if (cost < best.cost) best = {d, acc, cost};
  }
  const octave = Math.floor((pitch - 60 - names[best.d] - best.acc) / 12);
  const low = Math.max(0, -octave), high = Math.max(0, octave);
  const accidental = best.acc < 0 ? 'b' : best.acc > 0 ? '#' : '';
  return '('.repeat(low) + '['.repeat(high) + accidental + (best.d + 1) +
         ']'.repeat(high) + ')'.repeat(low);
}

// 升降半音或八度：作用于选中的音（没选就当前音）。
function transpose(semitones) {
  const ids = pickedIndices();
  if (!ids.length) return;
  edit(() => ids.forEach(i => {
    const note = data.notes[i];
    const pitch = clamp(note.pitch + semitones, 0, 127);
    note.pitch = pitch;
    note.label = relabel(pitch);
  }));
  refreshMidi();
}

// 节奏模板：存相对拍位与时值，套用时保留目标句的音高。
const TEMPLATE_KEY = 'harmonicaTemplates';
function loadTemplates() {
  try { return JSON.parse(localStorage.getItem(TEMPLATE_KEY) || '[]'); } catch (e) { return []; }
}
function saveTemplates(list) {
  localStorage.setItem(TEMPLATE_KEY, JSON.stringify(list));
}
function renderTemplates() {
  const select = el('templates'), list = loadTemplates();
  select.innerHTML = '';
  list.forEach((tpl, index) => {
    const option = document.createElement('option');
    option.value = String(index);
    option.textContent = tpl.name;
    select.appendChild(option);
  });
  if (!list.length) {
    const option = document.createElement('option');
    option.textContent = '（还没有模板）';
    select.appendChild(option);
  }
}
function phraseNotes(phrase) {
  return data.notes.filter(n => n.phrase === phrase).sort((a, b) => a.start - b.start);
}
function saveTemplate() {
  if (session || busy || !data.notes.length) return;
  const phrase = data.notes[selected]?.phrase ?? 1;
  const notes = phraseNotes(phrase);
  if (!notes.length) return;
  const beat = 60 / grid.bpm, base = notes[0].start;
  const rhythm = notes.map(n => ({o: round((n.start - base) / beat), b: round((n.end - n.start) / beat)}));
  const list = loadTemplates();
  list.push({name: `第 ${phrase} 句（${notes.length} 音）`, notes: rhythm});
  saveTemplates(list);
  renderTemplates();
  el('templates').value = String(list.length - 1);
  message(`已把第 ${phrase} 句的节奏存为模板。`);
}
function applyTemplate() {
  if (session || busy || !data.notes.length) return;
  const list = loadTemplates(), index = Number(el('templates').value);
  const template = list[index];
  if (!template) { message('先存一个模板。'); return; }
  const phrase = data.notes[selected]?.phrase ?? 1;
  const targets = phraseNotes(phrase);
  if (!targets.length) return;
  const beat = 60 / grid.bpm, base = targets[0].start;
  const before = capture();
  const limit = targets.map(n => n.start).concat(data.duration).filter(v => v > base).sort((a, b) => a - b);
  template.notes.forEach((step, i) => {
    const note = targets[i];
    if (!note) return;
    const start = round(base + step.o * beat);
    const end = round(start + Math.max(beat * .125, step.b * beat));
    note.start = start;
    note.end = Math.min(end, data.duration);
    if (data.rhythm_zero !== undefined) {
      note.beat_start = round((note.start - Number(data.rhythm_zero)) / beat);
      note.beats = round((note.end - note.start) / beat);
    }
  });
  structureDirty = true;
  structureVersion += 1;
  redoStack.length = 0;
  rebuildRanges();
  row = rowOf[selected];
  history.push(before);
  renderRow(); renderControls(); draw();
  refreshMidi();
  message(`已套用「${template.name}」到第 ${phrase} 句（共 ${targets.length} 音）。`);
}

// 在播放头处插入一个指定音高的音；时值取「时值」输入框，找不到就按半拍。
function insertNote() {
  if (session || busy) return;
  const raw = el('newPitch').value.trim();
  if (!/[1-7]/.test(raw)) { message('请输入音高，例如 5、#4、(6 或 [1。'); return; }
  const digit = Number(raw.match(/[1-7]/)[0]);
  let octave = 0;
  for (const c of raw) {
    if ('(（'.includes(c)) octave -= 1;
    else if ('[【'.includes(c)) octave += 1;
  }
  const alter = /[#♯]/.test(raw) ? 1 : /[b♭]/.test(raw) ? -1 : 0;
  const pitch = 60 + (0, 2, 4, 5, 7, 9, 11)[digit - 1] + alter + 12 * octave;
  const beatSeconds = 60 / grid.bpm;
  const start = round(clamp(position, 0, data.duration));
  const beats = Number(el('beatLength').value) || .5;
  const end = round(start + Math.max(beatSeconds * .125, beats * beatSeconds));
  if (end > data.duration) { message('插入位置太靠后，超出了音频长度。'); return; }
  const clash = data.notes.some(n => start < n.end - 1e-6 && end > n.start + 1e-6);
  if (clash) { message('这里已有音符，先把播放头移到空拍处再插入。'); return; }
  const cut = data.notes.findIndex(n => n.start > start);
  const at = cut < 0 ? data.notes.length : cut;
  const phrase = data.notes[at-1]?.phrase ?? data.notes[at]?.phrase ?? 1;
  const before = capture();
  const note = {pitch, label: raw, start, end, phrase,
                source_line: data.notes[at-1]?.source_line ?? data.notes[at]?.source_line ?? 1};
  if (data.rhythm_zero !== undefined) {
    note.beat_start = round((start - Number(data.rhythm_zero)) / beatSeconds);
    note.beats = round((end - start) / beatSeconds);
  }
  data.notes.splice(at, 0, note);
  const map = new Map();
  data.notes.forEach((_, i) => map.set(i < at ? i+1 : i, i+1));
  reviewed = new Set([...reviewed].map(i => map.get(i)).filter(Boolean));
  picked = new Set([at]);
  selected = at;
  structureDirty = true;
  structureVersion += 1;
  redoStack.length = 0;
  rebuildRanges();
  row = rowOf[at];
  history.push(before);
  renderRow(); renderControls(); draw();
  refreshMidi();
  message(`已在 ${start.toFixed(2)} 秒插入 ${noteLabel(note)}，点「保存校时」生效。`);
}

// 剪贴板：保存选中音的相对起音与时长，粘贴时整体平移到播放头。
function copySelection() {
  const ids = pickedIndices();
  if (!ids.length) return;
  const base = data.notes[ids[0]].start;
  clipboard = { notes: ids.map(i => ({
    offset: round(data.notes[i].start - base),
    length: round(data.notes[i].end - data.notes[i].start),
    note: JSON.parse(JSON.stringify(data.notes[i])),
  })) };
  message(`已复制 ${ids.length} 个音，Ctrl+V 粘贴到播放头。`);
}

function pasteClipboard() {
  if (!clipboard || !clipboard.notes.length) { message('剪贴板还是空的。'); return; }
  const at = round(clamp(position, 0, data.duration));
  const index = data.notes.findIndex(n => n.start > at);
  const cut = index < 0 ? data.notes.length : index;
  // 落在某一句内部时沿用这一句的编号；只有两句之间的空档才开新句。
  const phrase = data.notes[cut-1]?.phrase ?? data.notes[cut]?.phrase ?? 1;
  const beatSeconds = 60 / grid.bpm;
  const zero = Number(data.rhythm_zero ?? data.beat_phase ?? 0);
  const items = clipboard.notes.map(c => {
    const start = round(at + c.offset), end = round(start + c.length);
    const note = {...JSON.parse(JSON.stringify(c.note)), start, end, phrase};
    if (data.rhythm_zero !== undefined && beatSeconds > 0) {
      note.beat_start = round((start - zero) / beatSeconds);
      note.beats = round((end - start) / beatSeconds);
    }
    return note;
  });
  if (items.at(-1).end > data.duration) { message('粘贴位置太靠后，超出了音频长度。'); return; }
  const busyAt = data.notes.some(n => items.some(it => it.start < n.end - 1e-6 && it.end > n.start + 1e-6));
  if (busyAt) { message('这里已有音符，先把播放头移到空拍处再粘贴。'); return; }
  const before = capture();
  data.notes.splice(cut, 0, ...items);
  const map = new Map();
  data.notes.forEach((_, i) => {
    map.set(i < cut ? i+1 : i+1-items.length, i+1);
  });
  reviewed = new Set([...reviewed].map(i => map.get(i)).filter(Boolean));
  picked = new Set(items.map((_, k) => cut+k));
  structureDirty = true;
  structureVersion += 1;
  redoStack.length = 0;
  rebuildRanges();
  row = rowOf[cut];
  selected = cut;
  history.push(before);
  renderRow(); renderControls(); draw();
  refreshMidi();
  message(`已粘贴 ${items.length} 个音，点「保存校时」生效。`);
}

function changes() {
  if (structureDirty || baseline.notes.length !== data.notes.length) return [];
  const seen = new Set(baseline.reviewed);
  return data.notes.flatMap((n, i) => {
    const [start, end] = baseline.times[i];
    return start !== n.start || end !== n.end || reviewed.has(i+1) !== seen.has(i+1)
      ? [{note:i+1, start:n.start, end:n.end}] : [];
  });
}

function gridChanged() {
  return Object.keys(grid).some(k => grid[k] !== savedGrid[k]);
}

function dirty() {
  return structureDirty || gridChanged() || changes().length > 0;
}

function noteLabel(n) {
  // 谱面用八度点代替括号：低八度点在下方，高八度点在上方。
  let raw = String(n.label), octave = 0;
  for (const c of raw) {
    if ('(（'.includes(c)) octave -= 1;
    else if ('[【'.includes(c)) octave += 1;
  }
  const text = raw.replace(/[()（）\[\]【】]/g, '').replaceAll('#', '♯').replaceAll('b', '♭');
  return text + '\u0307'.repeat(Math.max(0, octave)) + '\u0323'.repeat(Math.max(0, -octave));
}

// 乐句下拉、音符按钮和时值输入只描述当前乐句；切换乐句时单独刷新，避免整页控件重绘。
function renderRow(updateFields = true) {
  const n = data.notes[selected], indices = ranges[row];
  const beat = 60 / grid.bpm;
  if (updateFields) {
    el('start').value = n.start;
    el('end').value = n.end;
    el('beatStart').value = round((n.start-grid.phase)/beat);
    el('beatLength').value = round((n.end-n.start)/beat);
  }
  el('phrase').value = row;
  const box = el('notes');
  box.replaceChildren(...indices.map(i => {
    const b = document.createElement('button');
    b.textContent = noteLabel(data.notes[i]);
    b.dataset.index = i;
    b.classList.toggle('weak', weak.has(i+1) && !reviewed.has(i+1));
    b.setAttribute('aria-pressed', String(i === selected));
    b.onclick = () => choose(i);
    return b;
  }));
  const remaining = [...weak].filter(i => !reviewed.has(i)).length;
  el('pending').textContent = '待听 ' + remaining + ' 音';
  const pendingMidi = midiEvents();
  showMidiLength();
  pendingMidi.then(() => { showMidiLength(); draw(); }, () => { showMidiLength(); });
}

function renderControls(updateFields = true) {
  renderRow(updateFields);
  el('phase').value = grid.phase.toFixed(3);
  el('bpm').value = Number(grid.bpm.toFixed(5));
  el('adjustment').value = grid.adjustment.toFixed(3);
  const locked = !!session || busy;
  el('nextWeak').disabled = locked || ![...weak].filter(i => !reviewed.has(i)).length;
  el('deleteSel').disabled = locked || !data.notes.length;
  el('duplicateSel').disabled = locked || !data.notes.length;
  for (const id of ['phrase','apply','setStart','setEnd','beatStart','beatLength','applyBeats','shiftLeft','shiftRight','confirm','confirmRow','quantize',
                     'arm','bpm','phase','snap','setPhase','adjustment','earlier','later','resetOffset','midi',
                     'listen','single','speed','track','click','synth','seek']) el(id).disabled = locked;
  for (const id of ['tap','finish','cancel']) el(id).disabled = !session;
  el('synth').disabled = locked || el('track').value === 'off';
  el('save').disabled = locked || !dirty();
  el('undo').disabled = locked || !history.length;
  el('redo').disabled = locked || !redoStack.length;
  el('undo').disabled = locked || !history.length;
  const [start,end] = bounds();
  el('seek').min = start;
  el('seek').max = end;
  const timing = alignment === 'offset' ? '自动偏移 ' + (origin >= 0 ? '+' : '') + origin.toFixed(3) + ' 秒'
    : alignment === 'warp' ? '已按时间映射拉齐原曲' : '单音轨';
  el('alignmentStatus').textContent = timing + ' · 重叠 ' + start.toFixed(2) + '–' + end.toFixed(2) + ' 秒';
  draw();
}

// 播放位置所在（或即将进入）的乐句序号；用于播放时让波形视图跟着走。
function rowAt(time) {
  for (let i = 0; i < data.notes.length; i++) {
    if (data.notes[i].start <= time && time < data.notes[i].end) return rowOf[i];
  }
  for (let i = 0; i < data.notes.length; i++) if (data.notes[i].start > time) return rowOf[i];
  // 最后一个音之后仍停在本句，避免定位到尾部时视图跳回第 1 句。
  return rowOf.length ? rowOf[rowOf.length-1] : -1;
}

function follow(time) {
  // 手动平移查看空拍时先不抢视图，定位或开始播放后会退出自由视图再恢复随动。
  if (!playback || session || busy || free || !el('follow').checked) return;
  showRow(time);
}

// 把视图和选中音换到 time 所在的乐句，不打断播放。
function showRow(time) {
  const next = rowAt(time);
  if (next < 0 || next === row) return;
  free = null;
  row = next;
  const group = ranges[row];
  selected = group.find(i => data.notes[i].start <= time && time < data.notes[i].end) ?? group[0];
  renderRow();
}

function choose(i, seekThere = true) {
  if (session || busy) return;
  free = null;
  selected = i;
  row = ranges.findIndex(items => items.includes(i));
  if (seekThere) seek(data.notes[i].start, false);
  renderControls();
  updateCalib();
}

function stop() {
  playRequest++;
  if (!playback) return;
  position = currentTime();
  cancelAnimationFrame(playback.animation);
  playback.nodes.forEach(node => { try { node.stop(); } catch (_) {} });
  playback = null;
  el('play').textContent = '播放';
}

function seek(time, resume = true) {
  const end = playback?.end;
  const wasPlaying = !!playback;
  stop();
  position = clamp(time, ...bounds());
  // 自由视图里定位到窗口外（比如拖进度条）时回到乐句视图，播放头才看得到。
  const [va,vb] = viewport();
  if (free && (position < va || position > vb)) {
    free = null;
    showRow(position);
  } else if (!wasPlaying && !session && !busy && el('follow').checked) {
    showRow(position);
  }
  if (end && resume) play(position, Math.max(position+.02, end));
  else draw();
}

function connectSoftTone(nodes, frequency, start, duration, volume, type, output) {
  if (duration <= .001) return;
  const osc = context.createOscillator(), gain = context.createGain();
  osc.type = type;
  osc.frequency.value = frequency;
  const attack = Math.min(.012, duration * .35);
  const release = Math.min(.04, duration * .3);
  gain.gain.setValueAtTime(0, start);
  gain.gain.linearRampToValueAtTime(volume, start + attack);
  gain.gain.setValueAtTime(volume, start + duration - release);
  gain.gain.linearRampToValueAtTime(0, start + duration);
  osc.connect(gain).connect(output);
  osc.start(start);
  osc.stop(start + duration);
  nodes.push(osc);
}

async function play(start, end) {
  stop();
  // 自由视图下开始播放或「播放本句」时回到乐句视图，避免播放头跑出当前窗口。
  if (free) { free = null; showRow(start); }
  const request = playRequest;
  try {
    const layer = el('track').value;
    const synth = layer === 'off' || el('synth').checked;
    const [events] = await Promise.all([synth ? midiEvents() : null, context.resume()]);
    if (request !== playRequest) return;
    const [min, max] = bounds();
    start = clamp(start, min, max);
    end = clamp(end ?? max, min, max);
    if (end - start < .01) { message('当前位置已到试听边界。'); return; }
    const rate = Number(el('speed').value);
    const clock = context.currentTime + .045;
    const nodes = [];
    const useOriginal = layer === 'original' && !!buffers.original;
    const buffer = useOriginal ? buffers.original : buffers.backing;
    const zero = useOriginal ? origin + grid.adjustment : 0;
    if (layer !== 'off') {
      const track = context.createBufferSource();
      track.buffer = buffer;
      track.playbackRate.value = rate;
      track.connect(mixer[layer]);
      track.start(clock, Math.max(0, start-zero));
      track.stop(clock+(end-start)/rate);
      nodes.push(track);
    }
    if (events) {
      for (const n of events) {
        if (n.start >= end) break;
        const left = Math.max(start, n.start), right = Math.min(end, n.end);
        if (right <= left) continue;
        const p = useOriginal ? n.pitch - (data.backing_shift || 0) : n.pitch;
        const hz = 440 * 2**((p-69)/12) * rate;
        const at = clock+(left-start)/rate, len = (right-left)/rate;
        connectSoftTone(nodes, hz, at, len, .31, 'triangle',mixer.midi);
        connectSoftTone(nodes, 2*hz, at, len, .075, 'sine',mixer.midi);
      }
    }
    if (el('click').checked) {
      const beat = 60 / grid.bpm;
      for (let k = Math.ceil((start-grid.phase)/beat - 1e-6); ; k++) {
        const t = grid.phase + k * beat;
        if (t >= end) break;
        connectSoftTone(nodes, 1175, clock+Math.max(0,t-start)/rate, .035, .22, 'sine',mixer.click);
      }
    }
    playback = {nodes, start, end, rate, clock, events};
    el('play').textContent = '暂停';
    const animate = () => {
      if (currentTime() >= end) {
        stop();
        draw();
      } else {
        draw();
        playback.animation = requestAnimationFrame(animate);
      }
    };
    animate();
  } catch (error) { message(error.message); }
}

async function listenNotes(first, last, before, after) {
  const synth = el('track').value === 'off' || el('synth').checked;
  const request = ++playRequest;
  try {
    const [events] = await Promise.all([synth ? midiEvents() : data.notes, context.resume()]);
    if (request !== playRequest) return;
    play(Math.min(data.notes[first].start,events[first].start)-before,
         Math.max(data.notes[last].end,events[last].end)+after);
  } catch (error) { message(error.message); }
}

function viewport() {
  const [min,max] = bounds();
  if (free) {
    const span = Math.max(.12, Math.min(free.b-free.a, max-min));
    const a = clamp(free.a, min, max-span);
    return [a, a+span];
  }
  const group = ranges[row];
  const beat = 60/grid.bpm;
  let a = data.notes[group[0]].start - 1.2*beat, b = data.notes[group.at(-1)].end + beat;
  if (b <= min || a >= max) {
    a = position - 3*beat;
    b = position + 5*beat;
  }
  a = clamp(a,min,Math.max(min,max-.25));
  b = clamp(b,a+.001,max);
  // 播放头刚好落在本句窗口外（比如拖到句尾之后几拍）时把窗口扩一点，看得见播放头。
  if (position > b && position - b < 8*beat) {
    b = Math.min(max, position + beat/2);
  } else if (position < a && a - position < 8*beat) {
    a = Math.max(min, position - beat/2);
  }
  if (zoomX > 1) {
    const span = (b-a)/zoomX;
    // 播放时窗口跟着播放头滚动；停下时保持当前中心，播放头移出窗口才跟随。
    let center = playback || position < a || position > b ? position : (a+b)/2;
    center = clamp(center, a+span/2, b-span/2);
    a = center-span/2;
    b = center+span/2;
  }
  return [a,b];
}

// 画布纵向布局；纵向缩放时所有 y 坐标按比例放大，波形幅度也跟着变高。
function layout() {
  const s = zoomY;
  return {height: Math.round(172*s), ruler: 18*s, top: 12*s, headTop: 15*s,
          wave1: 47*s, wave2: 96*s, amp: 28*s, label1: 29*s, label2: 80*s,
          bar: 126*s, barHeight: 31*s, midi: 159*s, font: 12*s};
}

// 横向：时间轴比例（1× 显示整句，越大看得越细）；纵向：波形和音符条高度。
function setZoomX(value) {
  const next = clamp(Math.round(value*20)/20, 1, 8);
  if (free) {
    const [a,b] = viewport(), center = (a+b)/2, span = (b-a)*zoomX/next;
    free = {a: center-span/2, b: center+span/2};
  }
  zoomX = next;
  el('zoomLabel').textContent = zoomX.toFixed(1)+'×';
  draw();
}

// 自由平移：按窗口宽度的比例左右看，能看到乐句之间的空拍。
function pan(fraction) {
  const [a,b] = viewport(), span = b-a, [min,max] = bounds();
  const start = clamp(a + fraction*span, min, max-span);
  free = {a: start, b: start+span};
  draw();
}

// 自由视图下把窗口附近所有乐句的音都画出来，方便对着空拍和下一句校时。
function visible() {
  if (!free) return ranges[row];
  const [a,b] = viewport();
  return data.notes.flatMap((n, i) => n.end > a && n.start < b ? [i] : []);
}

function setZoomY(value) {
  zoomY = clamp(Math.round(value*20)/20, .75, 2.5);
  el('heightLabel').textContent = Math.round(zoomY*100)+'%';
  draw();
}

function drawWave(buffer, zero, a, b, width, y, color, amp = 28) {
  const samples = buffer.getChannelData(0), rate = buffer.sampleRate;
  paint.strokeStyle = color;
  paint.beginPath();
  for (let px = 0; px < width; px++) {
    const start = Math.max(0, Math.floor((a+(b-a)*px/width-zero)*rate));
    const end = Math.min(samples.length, Math.ceil((a+(b-a)*(px+1)/width-zero)*rate));
    if (end <= start) continue;
    let lo = 0, hi = 0, step = Math.max(1, Math.floor((end-start)/16));
    for (let i = start; i < end; i += step) { lo = Math.min(lo,samples[i]); hi = Math.max(hi,samples[i]); }
    paint.moveTo(px+.5,y+lo*amp);
    paint.lineTo(px+.5,y+hi*amp+.3);
  }
  paint.stroke();
}

function draw() {
  if (!buffers || !data) return;
  const t = currentTime();
  follow(t);
  el('seek').value = t;
  el('position').textContent = t.toFixed(3) + ' 秒';
  for (const b of el('notes').children) {
    const i = Number(b.dataset.index);
    const n = playback?.events?.[i] ?? data.notes[i];
    b.classList.toggle('sounding', n.start <= t && t < n.end);
  }
  const L = layout();
  const width = Math.max(1, Math.round(canvas.getBoundingClientRect().width));
  const ratio = window.devicePixelRatio || 1;
  canvas.style.height = L.height+'px';
  if (canvas.width !== Math.round(width*ratio) || canvas.height !== Math.round(L.height*ratio)) {
    canvas.width = Math.round(width*ratio);
    canvas.height = Math.round(L.height*ratio);
  }
  paint.setTransform(ratio,0,0,ratio,0,0);
  paint.clearRect(0,0,width,L.height);
  const [a,b] = viewport(), span = b-a, scale = value => (value-a)*width/span;
  const beat = 60/grid.bpm, div = Number(el('snap').value)||1;
  const step = beat/div;
  for (let k = Math.ceil((a-grid.phase)/step); grid.phase+k*step <= b; k++) {
    const time = grid.phase+k*step, x = scale(time);
    const whole = k%div === 0;
    paint.strokeStyle = whole ? '#92a8b1' : '#dae4e7';
    paint.beginPath(); paint.moveTo(x,L.ruler); paint.lineTo(x,L.height); paint.stroke();
    if (whole && beat*width/span>=30) {
      paint.fillStyle = '#4b6470'; paint.font = Math.round(10*zoomY)+'px sans-serif';
      paint.fillText(time.toFixed(2), x+2, L.top);
    }
  }
  drawWave(buffers.original || buffers.backing, buffers.original ? origin+grid.adjustment : 0,
           a,b,width,L.wave1,'#36637b',L.amp);
  if (buffers.original) drawWave(buffers.backing,0,a,b,width,L.wave2,'#7a8880',L.amp);
  paint.fillStyle = '#334c58'; paint.font = Math.round(12*zoomY)+'px sans-serif';
  paint.fillText('原曲',6,L.label1);
  if (buffers.original) paint.fillText('伴奏',6,L.label2);
  for (const i of visible()) {
    const n = data.notes[i], left = scale(n.start), length = scale(n.end)-left;
    if (left+length<0 || left>width) continue;
    paint.fillStyle = i===selected ? '#244f63' : picked.has(i) ? '#6f9fb2'
      : weak.has(i+1)&&!reviewed.has(i+1) ? '#e7c775' : '#d7e5e9';
    paint.fillRect(left,L.bar,Math.max(2,length-1),L.barHeight);
    // 右边缘画一条浅色把手，提示这里可以拖动改时值。
    if (length > 9) {
      paint.fillStyle = 'rgba(255,255,255,.45)';
      paint.fillRect(left+length-3.5, L.bar+2, 2, Math.max(4, L.barHeight-4));
    }
    paint.fillStyle = i===selected ? '#fff' : '#172e3a';
    paint.font = Math.round(11*zoomY)+'px sans-serif';
    if (length>14) paint.fillText(noteLabel(n),left+4,L.bar+L.barHeight*.65,length-5);
    const standard = midiCache?.events?.[i];
    if (standard && (el('synth').checked || el('track').value === 'off')) {
      paint.fillStyle = '#357d75';
      paint.fillRect(scale(standard.start),L.midi,Math.max(2,scale(standard.end)-scale(standard.start)-1),Math.max(3, 4*zoomY));
    }
  }
  if (marquee) {
    const mx = Math.min(marquee.x0, marquee.x1), mw = Math.abs(marquee.x1-marquee.x0);
    paint.fillStyle = 'rgba(95,147,166,.22)';
    paint.fillRect(mx, marquee.top, mw, marquee.bottom-marquee.top);
    paint.strokeStyle = 'rgba(60,110,130,.7)';
    paint.strokeRect(mx+.5, marquee.top+.5, mw, marquee.bottom-marquee.top);
  }
  if (t>=a && t<=b) {
    paint.strokeStyle = '#b34833';
    paint.beginPath(); paint.moveTo(scale(t),L.headTop); paint.lineTo(scale(t),L.height); paint.stroke();
  }
}

function edit(change) {
  const old = capture();
  try {
    change();
    validateNotes();
    history.push(old);
    redoStack.length = 0;
    message('修改已暂存，可立即叠听 MIDI。');
  } catch (error) { restore(old); message(error.message); }
  renderControls();
}

function changeGrid(next) {
  const nextGrid = {...grid, ...next};
  if (!(nextGrid.bpm >= 20 && nextGrid.bpm <= 400 && nextGrid.phase >= 0 &&
        nextGrid.phase <= data.duration && Number.isFinite(nextGrid.adjustment))) {
    message('请检查 BPM（20–400）、参考拍和原曲微调。');
    renderControls(false);
    return;
  }
  const [a,b] = bounds(nextGrid.adjustment);
  if (b-a < .10) { message('微调后两轨没有可用的重叠段。'); renderControls(false); return; }
  const t = currentTime(), end = playback?.end;
  stop();
  grid = nextGrid;
  position = clamp(t,a,b);
  renderControls();
  if (end) play(position,end);
}

function quantizePhrase() {
  const div = Number(el('snap').value);
  if (!div) { message('先选择需要的拍格。'); return; }
  const step = 60/grid.bpm/div;
  edit(() => {
    const ids = ranges[row];
    const times = ids.map(i => [snap(data.notes[i].start),snap(data.notes[i].end)]);
    for (const [j,i] of ids.entries()) {
      const [start, stop] = times[j];
      const next = times[j+1]?.[0] ?? data.notes[i+1]?.start ?? data.duration;
      Object.assign(data.notes[i], {start,end:Math.min(Math.max(stop,round(start+step)),next)});
      reviewed.add(i+1);
    }
  });
}

function tap() {
  if (!session || !playback) return;
  const t = snap(currentTime());
  const prior = session.times.at(-1);
  if (prior !== undefined && t <= prior+.009) {
    message('两次打点落在同一拍格，请选更细的拍格或改用自由时间。');
    return;
  }
  session.times.push(t);
  if (session.first+session.times.length > ranges[row].at(-1)) {
    finishTaps();
  } else {
    selected = session.first + session.times.length;
    renderControls();
    message('下一个起音：第 ' + (selected+1) + ' 音。');
  }
}

function finishTaps() {
  if (!session) return;
  const {first,times} = session;
  session = null;
  stop();
  if (!times.length) { message('尚未打点。'); renderControls(); return; }
  edit(() => {
    const previous = data.notes[first-1];
    if (previous && previous.end > times[0]) previous.end = times[0];
    times.forEach((start,j) => {
      const i = first+j, n = data.notes[i], next = times[j+1] ?? data.notes[i+1]?.start ?? data.duration;
      const duration = n.end-n.start;
      const div = Number(el('snap').value);
      const requested = div ? Math.max(snap(start+duration),start+60/grid.bpm/div) : start+duration;
      Object.assign(n,{start,end:round(Math.min(next,requested))});
      reviewed.add(i+1);
    });
  });
}

async function saveOrExport(path) {
  busy = true;
  stop();
  renderControls(false);
  const edits = changes();
  const body = {revision, grid};
  if (structureDirty || baseline.notes.length !== data.notes.length) {
    body.notes = data.notes;
    body.reviewed = [...reviewed];
  } else {
    body.changes = edits;
  }
  if (pendingCalib !== null) body.calibrated = pendingCalib;
  body.backupCount = Number(el('backupCount').value) || 20;
  try {
    const response = await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Review-Key':token},
      body:JSON.stringify(body)});
    if (!response.ok) throw Error((await response.json()).error);
    if (path === '/midi') {
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      link.download = 'harmonica.mid';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url),10000);
      message('已下载标准节奏 MIDI，以成片音轨文件零点为基准。');
    } else {
      revision = (await response.json()).revision;
      edits.forEach(c => reviewed.add(c.note));
      structureDirty = false;
      if (pendingCalib !== null) { data.calibrated = pendingCalib; pendingCalib = null; }
      updateCalib();
      baseline = capture();
      savedGrid = {...grid};
      history = [];
      message('校准已保存。重新生成视频即可应用。');
    }
  } catch (error) { message(error.message); } finally { busy = false; renderControls(false); }
}

function bind() {
  el('play').onclick = () => {
    if (playback) { stop(); draw(); return; }
    const [a,b] = bounds();
    play(position >= b-.01 ? a : position);
  };
  el('listen').onclick = () => {
    const ids = ranges[row];
    const step = 60/grid.bpm;
    listenNotes(ids[0],ids.at(-1),step,step/2);
  };
  el('single').onclick = () => {
    listenNotes(selected,selected,.25,.2);
  };
  for (const id of ['track','synth','click','speed']) {
    el(id).onchange = () => {
      el('synth').disabled = el('track').value === 'off';
      if (playback) play(currentTime(),playback.end);
    };
  }
  el('seek').oninput = () => seek(Number(el('seek').value));
  // 缩放：横向改时间轴比例，纵向改波形和音符条的高度。
  el('zoomIn').onclick = () => setZoomX(zoomX*1.25);
  el('zoomOut').onclick = () => setZoomX(zoomX/1.25);
  el('heightIn').onclick = () => setZoomY(zoomY+.25);
  el('heightOut').onclick = () => setZoomY(zoomY-.25);
  el('panLeft').onclick = () => pan(-.5);
  el('panRight').onclick = () => pan(.5);
  el('wrapRow').onclick = () => { free = null; draw(); };
  canvas.addEventListener('wheel', event => {
    if (event.ctrlKey || event.metaKey) {
      event.preventDefault();
      setZoomX(zoomX*(event.deltaY < 0 ? 1.25 : .8));
    } else if (event.shiftKey) {
      event.preventDefault();
      setZoomY(zoomY+(event.deltaY < 0 ? .25 : -.25));
    } else if (event.altKey) {
      event.preventDefault();
      pan(event.deltaY < 0 ? -.25 : .25);
    }
  }, {passive:false});
  canvas.addEventListener('dblclick', () => { setZoomX(1); setZoomY(1); });
  // 在音符条上按下：空白处松开是定位，音符上拖动是改位置（拖右侧边缘改时值），松手才落盘。
  canvas.addEventListener('pointerdown', event => {
    if (session || busy) return;
    const rect = canvas.getBoundingClientRect();
    const L = layout();
    const x = event.clientX-rect.left, y = event.clientY-rect.top;
    if (y < L.bar || y > L.bar+L.barHeight+4) return;
    const [a,b] = viewport(), width = rect.width;
    const i = hitNote(x, width);
    if (i < 0) {
      // 按住 Ctrl/Shift 在空白处拉框，按时间范围多选。
      if (event.shiftKey || event.ctrlKey || event.metaKey) {
        marquee = {x0: x, x1: x, top: L.bar, bottom: L.bar+L.barHeight+4};
        draw();
        event.preventDefault();
      }
      return;
    }
    // Shift/Ctrl 点选多个音，便于整段删除或平移。
    if (event.shiftKey || event.ctrlKey || event.metaKey) {
      if (picked.has(i)) picked.delete(i); else picked.add(i);
      selected = i;
      draw(); renderControls();
      event.preventDefault();
      return;
    }
    if (!picked.has(i)) picked.clear();
    stop();
    const n = data.notes[i], x1 = timeToX(n.end,a,b,width);
    drag = {i, mode: Math.abs(x-x1) < edgeZone(n,a,b,width) ? 'length' : 'move', before: capture(),
            x0: event.clientX, a, b, width, start: n.start, end: n.end, moved: false,
            group: picked.size > 1 && picked.has(i) ? [...picked].sort((p,q)=>p-q) : null};
    selected = i;
    canvas.style.cursor = drag.mode === 'length' ? 'col-resize' : 'grabbing';
    syncFields();
    draw();
    try { canvas.setPointerCapture(event.pointerId); } catch (_) {}
    event.preventDefault();
  });
  canvas.addEventListener('pointermove', event => {
    const rect = canvas.getBoundingClientRect();
    if (marquee) {
      marquee.x1 = event.clientX-rect.left;
      draw();
      return;
    }
    if (!drag) {
      // 悬停时用光标区分两种拖动：右边缘是左右箭头，音块中间是抓手。
      const L = layout(), x = event.clientX-rect.left, y = event.clientY-rect.top;
      if (y >= L.bar && y <= L.bar+L.barHeight+4) {
        const i = hitNote(x, rect.width);
        if (i >= 0) {
          const [va,vb] = viewport();
          canvas.style.cursor = Math.abs(x-timeToX(data.notes[i].end,va,vb,rect.width))
            < edgeZone(data.notes[i],va,vb,rect.width) ? 'col-resize' : 'grab';
          return;
        }
      }
      canvas.style.cursor = 'crosshair';
      return;
    }
    if (Math.abs(event.clientX-drag.x0) > 2) drag.moved = true;
    if (!drag.moved) return;
    const n = data.notes[drag.i], beat = 60/grid.bpm;
    const dt = (event.clientX-drag.x0)/Math.max(1, drag.width)*(drag.b-drag.a);
    const lo = drag.i > 0 ? data.notes[drag.i-1].end : 0;
    const hi = drag.i+1 < data.notes.length ? data.notes[drag.i+1].start : data.duration;
    if (drag.group) {
      // 多选整组平移：算出整组能走的范围，再整体移动，内部间距不变。
      const inside = new Set(drag.group);
      let low = -Infinity, high = Infinity;
      for (const k of drag.group) {
        const old = drag.before.times[k];
        if (!inside.has(k-1)) low = Math.max(low, (k > 0 ? data.notes[k-1].end : 0) - old[0]);
        if (!inside.has(k+1)) high = Math.min(high, (k+1 < data.notes.length ? data.notes[k+1].start : data.duration) - old[1]);
      }
      const want = gridTime(drag.start+dt) - drag.start;
      const move = clamp(want, low, Math.max(low, high));
      for (const k of drag.group) {
        const old = drag.before.times[k];
        data.notes[k].start = round(old[0]+move);
        data.notes[k].end = round(old[1]+move);
      }
      syncFields();
      draw();
      return;
    }
    if (drag.mode === 'move') {
      const length = drag.end-drag.start;
      const start = clamp(gridTime(drag.start+dt), lo, Math.max(lo, hi-length));
      n.start = round(start);
      n.end = round(Math.min(hi, start+length));
    } else {
      n.end = round(Math.max(n.start+beat/8, n.start+fitLength(drag.end+dt-n.start, hi-n.start)));
    }
    syncFields();
    draw();
  });
  canvas.addEventListener('pointerup', event => {
    const rect = canvas.getBoundingClientRect();
    const [a,b] = viewport();
    const x = event.clientX-rect.left;
    const t = a+(b-a)*x/rect.width;
    if (marquee) {
      const m = marquee;
      marquee = null;
      const lo = a+(b-a)*Math.min(m.x0, m.x1)/rect.width;
      const hi = a+(b-a)*Math.max(m.x0, m.x1)/rect.width;
      const hit = data.notes.map((n, i) => i).filter(i => data.notes[i].end > lo && data.notes[i].start < hi);
      if (hit.length) {
        hit.forEach(i => picked.add(i));
        selected = hit[0];
      }
      draw(); renderControls();
      message(hit.length ? `框选 ${hit.length} 个音。` : '框选范围内没有音。');
      return;
    }
    if (drag) {
      const d = drag;
      drag = null;
      canvas.style.cursor = 'crosshair';
      if (d.moved) {
        try {
          validateNotes();
          history.push(d.before);
          const ids = d.group ?? [d.i];
          ids.forEach(k => reviewed.add(k+1));
          message(d.group ? `已移动 ${d.group.length} 个音，可立即叠听 MIDI。`
                          : '已拖动第 ' + (d.i+1) + ' 音，可立即叠听 MIDI。');
        } catch (error) { restore(d.before); message(error.message); }
      } else {
        choose(d.i, false);
      }
      renderControls();
      return;
    }
    if (event.clientY-rect.top >= layout().bar) {
      const match = ranges[row].find(i => data.notes[i].start <= t && t < data.notes[i].end);
      if (match !== undefined) choose(match,false);
    }
    seek(t,false);
  });
  el('phrase').onchange = () => choose(ranges[Number(el('phrase').value)][0]);
  el('nextWeak').onclick = () => {
    const pending = [...weak].filter(i=>!reviewed.has(i)).sort((a,b)=>a-b);
    if (pending.length) choose((pending.find(i=>i>selected+1)??pending[0])-1);
  };
  for (const id of ['bpm','phase','adjustment']) el(id).onchange = () => changeGrid({[id]:el(id).valueAsNumber});
  el('setPhase').onclick = () => changeGrid({phase:round(currentTime())});
  el('earlier').onclick = () => changeGrid({adjustment:round(grid.adjustment-.01)});
  el('later').onclick = () => changeGrid({adjustment:round(grid.adjustment+.01)});
  el('resetOffset').onclick = () => changeGrid({adjustment:0});
  el('snap').onchange = () => draw();
  el('quantize').onclick = quantizePhrase;
  el('setStart').onclick = () => { el('start').value = clamp(snap(currentTime()),0,data.duration); };
  el('setEnd').onclick = () => { el('end').value = clamp(snap(currentTime()),0,data.duration); };
  el('apply').onclick = () => edit(() => {
    Object.assign(data.notes[selected],{start:round(el('start').valueAsNumber),end:round(el('end').valueAsNumber)});
    reviewed.add(selected+1);
  });
  el('applyBeats').onclick = () => edit(() => {
    const beat = 60/grid.bpm;
    const start = grid.phase + el('beatStart').valueAsNumber * beat;
    const end = start + el('beatLength').valueAsNumber * beat;
    Object.assign(data.notes[selected],{start:round(start),end:round(end)});
    reviewed.add(selected+1);
  });
  for (const [id,dir] of [['shiftLeft',-1],['shiftRight',1]]) {
    el(id).onclick = () => edit(() => {
      const n = data.notes[selected], div = Number(el('snap').value);
      const delta = dir*(div ? 60/grid.bpm/div : .01), len = n.end-n.start;
      const lo = data.notes[selected-1]?.end ?? 0;
      const hi = (data.notes[selected+1]?.start ?? data.duration) - len;
      const start = nearestGridInside(n.start+delta,lo,hi);
      Object.assign(n,{start,end:round(start+len)});
      reviewed.add(selected+1);
    });
  }
  el('confirm').onclick = () => edit(()=>reviewed.add(selected+1));
  el('confirmRow').onclick = () => edit(()=>ranges[row].forEach(i=>reviewed.add(i+1)));
  el('insertNote').onclick = insertNote;
  el('saveTemplate').onclick = saveTemplate;
  el('applyTemplate').onclick = applyTemplate;
  renderTemplates();
  const scheduleAutoSave = () => {
    if (autoSaveTimer) clearInterval(autoSaveTimer);
    const minutes = Number(el('autoSave').value) || 0;
    if (minutes > 0) autoSaveTimer = setInterval(() => {
      if (!busy && !session && dirty()) saveOrExport('/save');
    }, minutes * 60000);
  };
  el('autoSave').onchange = scheduleAutoSave;
  scheduleAutoSave();
  el('calibOn').onclick = () => {
    data.calibrated = true; updateCalib();
    pendingCalib = true; saveOrExport('/save');
  };
  el('calibOff').onclick = () => {
    data.calibrated = false; updateCalib();
    pendingCalib = false; saveOrExport('/save');
  };
  updateCalib();
  el('deleteSel').onclick = deletePicked;
  el('duplicateSel').onclick = duplicatePicked;
  el('undo').onclick = () => {
    if (!history.length) return;
    redoStack.push(capture());
    stop(); structureVersion += 1;
    restore(history.pop()); renderControls(); refreshMidi(); message('已撤销。');
  };
  el('redo').onclick = () => {
    if (!redoStack.length) return;
    history.push(capture());
    stop(); structureVersion += 1;
    restore(redoStack.pop()); renderControls(); refreshMidi(); message('已重做。');
  };
  el('pitchDown').onclick = () => transpose(-1);
  el('pitchUp').onclick = () => transpose(1);
  el('octDown').onclick = () => transpose(-12);
  el('octUp').onclick = () => transpose(12);
  el('arm').onclick = () => {
    session = {first:selected,times:[]};
    const end = Math.max(currentTime()+1,data.notes[ranges[row].at(-1)].end+2);
    play(currentTime(),end);
    renderControls();
    message('听到第 ' + (selected+1) + ' 音时按 T。');
  };
  el('tap').onclick = tap;
  el('finish').onclick = finishTaps;
  el('cancel').onclick = () => { session=null; stop(); renderControls(); message('已取消打点。'); };
  document.addEventListener('keydown',event=>{
    if (session && event.code==='KeyT' && !event.repeat) { event.preventDefault(); tap(); return; }
    const typing = event.target instanceof Element && event.target.matches('input, select, textarea');
    if (typing) return;
    if (session || busy) return;
    if (event.code === 'Delete' || event.code === 'Backspace') {
      event.preventDefault(); deletePicked();
    } else if ((event.ctrlKey || event.metaKey) && event.code === 'KeyC') {
      event.preventDefault(); copySelection();
    } else if ((event.ctrlKey || event.metaKey) && event.code === 'KeyV') {
      event.preventDefault(); pasteClipboard();
    } else if ((event.ctrlKey || event.metaKey) && event.code === 'KeyA') {
      event.preventDefault(); picked = new Set(ranges[row]); draw(); renderControls();
    } else if (event.code === 'Escape') {
      picked.clear(); draw(); renderControls();
    } else if (event.code === 'Space') {
      event.preventDefault();
      el('play').onclick();
    }
  });
  el('save').onclick = () => saveOrExport('/save');
  el('midi').onclick = () => saveOrExport('/midi');
  new ResizeObserver(draw).observe(canvas);
  addEventListener('beforeunload', event => {
    if (session || dirty()) { event.preventDefault(); event.returnValue = ''; }
  });
}

async function loadAudio(path) {
  const response = await fetch(path);
  if (!response.ok) throw Error('无法读取试听音频。');
  return context.decodeAudioData(await response.arrayBuffer());
}

async function main() {
  const info = await (await fetch('/project')).json();
  ({project:data,token,revision,alignment,origin} = info);
  grid = info.grid;
  savedGrid = {...grid};
  weak = new Set(data.review_notes || []);
  reviewed = new Set(data.manually_reviewed || []);
  baseline = capture();
  for (const [i,n] of data.notes.entries()) {
    if (!i || data.notes[i-1].phrase !== n.phrase) ranges.push([]);
    ranges.at(-1).push(i);
  }
  for (const [i,items] of ranges.entries()) {
    el('phrase').add(new Option('第 '+(i+1)+' 句 · '+data.notes[items[0]].start.toFixed(2)+' 秒', i));
    for (const index of items) rowOf[index] = i;
  }
  context = new AudioContext();
  setupMixer(info.mixer || {});
  const [backing,original] = await Promise.all([loadAudio('/soundtrack'),
    alignment==='single' ? Promise.resolve(null) : loadAudio('/original')]);
  buffers = {backing,original};
  const [min,max] = bounds();
  if (max-min < .10) {
    grid.adjustment = 0;
    if (bounds()[1] - bounds()[0] < .10) throw Error('自动对齐后没有可试听的重叠段，请核对原曲和伴奏。');
    message('已暂时恢复自动对齐。上次保存的微调超出试听重叠范围。');
  }
  el('track').value = 'original';
  el('track').querySelector('[value="backing"]').disabled = !original;
  el('trackAlignment').hidden = !original;
  el('meta').textContent = (data.original || data.backing).split(/[\\/]/).pop() + ' · 时间显示为成片音轨秒数';
  el('workspace').disabled = false;
  bind();
  choose(0);
}

main().catch(error => message(error.message));

