/* The Voice tab: saved voices on the left (add a clip, cut it, name it, record from the mic), and the
   OmniVoice studio on the right — Clone / Design / Random / Dialogue, sound tags, @voice mentions,
   646 languages, takes, and the tab's own history (player, download, Save as voice, Reuse). */
(function () {
'use strict';

const MODE_LABEL = { clone: 'Clone a voice', design: 'Design a voice', random: 'Random voice',
                     dialogue: 'Dialogue', preset: 'Preset speaker' };
const MODES_BY_MODEL = { omnivoice: ['clone', 'design', 'random', 'dialogue'],
                         qwen3: ['design', 'preset', 'clone'], chatterbox: ['clone'] };
const HINTS = {
  clone: 'Speaks in the selected saved voice — the accent, timbre and delivery come from the reference clip.',
  design: 'Builds a voice from attributes (gender, age, pitch, style). No reference needed. Attributes ' +
          'work best for English and Chinese text; for other languages clone a real clip of someone speaking it.',
  random: 'A random voice each take. Re-roll (or use several takes) until a voice fits, then save it as a voice.',
  dialogue: 'One line per speaker, starting "Speaker 1:" / "Speaker 2:" — each speaker is a saved voice.',
  preset: 'One of Qwen3-TTS built-in speakers.',
};
const QWEN_SPEAKERS = ['serena', 'vivian', 'uncle_fu', 'ryan', 'aiden', 'ono_anna', 'sohee', 'eric', 'dylan'];
const CHATTER_LANGS = [['ar', 'Arabic'], ['da', 'Danish'], ['de', 'German'], ['el', 'Greek'], ['en', 'English'],
                       ['es', 'Spanish'], ['fi', 'Finnish'], ['fr', 'French'], ['he', 'Hebrew'], ['hi', 'Hindi'],
                       ['it', 'Italian'], ['ja', 'Japanese'], ['ko', 'Korean'], ['ms', 'Malay'], ['nl', 'Dutch'],
                       ['no', 'Norwegian'], ['pl', 'Polish'], ['pt', 'Portuguese'], ['ru', 'Russian'],
                       ['sv', 'Swedish'], ['sw', 'Swahili'], ['tr', 'Turkish'], ['zh', 'Chinese']];
const QWEN_LANGS = ['auto', 'english', 'chinese', 'japanese', 'korean', 'german', 'french', 'russian',
                    'portuguese', 'spanish', 'italian'];
const slug = (name) => (String(name || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'voice').slice(0, 40);

const state = { model: 'omnivoice', mode: 'clone', voiceId: null, voices: [], attrs: new Set(),
                picks: [null, null], clips: [], history: [] };

let api = null, opts = { languages: [], instruct: {}, tags: [] };
let ta, count, tagsBox, tagsLabel, attrsBox, attrsLabel, attrsHint, descIn, presetSel, speakersBox, cloneRow,
    voiceSel, refIn, modeTabs, modeHint, modelSel, langInput, langSel, langList, langLabel, stepsIn, stepsV,
    guidIn, guidV, speedIn, speedV, durIn, seedIn, denoiseIn, takesIn, runBtn, status, jobBox, historyBox,
    voicesBox, drop, fileIn, addForm, addStatusLine, wave, preview, nameIn, startIn, endIn, cutNote, textIn,
    transcribeBtn, saveBtn, micRow, micBtn, micMeter, micTime;
let detachIntent = null, detachMention = null, addAsset = null, addPeaks = null, addSeconds = 0;
let mic = null;   // {recorder, stream, context, raf, started}

/* ---------- options, voices, history ---------- */

async function loadOpts() {
  opts = await Shell.json('/modules/voice/voice-options.json');
  langList.replaceChildren(...opts.languages.map((name) => Shell.el('option', { value: name })));
  tagsBox.replaceChildren(...opts.tags.map((tag) => Shell.el('button', {
    type: 'button', class: 'chip', text: `[${tag}]`, title: `Insert [${tag}] at the caret`,
    onclick: () => insertAt(`[${tag}]`),
  })));
  attrsBox.replaceChildren(...Object.entries(opts.instruct).map(([group, values]) => Shell.el('div', {
    class: 'row', style: 'gap:5px;flex:1 1 100%', dataset: { group },
  }, Shell.el('span', { class: 'label', text: group }),
    ...values.map((value) => Shell.el('button', {
      type: 'button', class: `chip${state.attrs.has(value) ? '' : ''}`,
      text: value.replace(/ (accent|pitch)$/, ''), title: value,
      dataset: { group, value }, 'aria-pressed': String(state.attrs.has(value)),
      onclick: () => toggleAttr(group, value),
    })))));
}

function toggleAttr(group, value) {
  if (state.attrs.has(value)) state.attrs.delete(value);
  else { (opts.instruct[group] || []).forEach((each) => state.attrs.delete(each)); state.attrs.add(value); }
  attrsBox.querySelectorAll('button[data-value]').forEach((chip) => {
    chip.setAttribute('aria-pressed', String(state.attrs.has(chip.dataset.value)));
  });
}

function insertAt(text) {
  const from = ta.selectionStart ?? ta.value.length, to = ta.selectionEnd ?? from;
  ta.value = ta.value.slice(0, from) + text + ta.value.slice(to);
  ta.focus();
  ta.selectionStart = ta.selectionEnd = from + text.length;
  ta.dispatchEvent(new Event('input', { bubbles: true }));
}

async function loadVoices() {
  const data = await Shell.json('/api/voices');
  state.voices = data.voices || [];
  if (state.voiceId && !state.voices.some((voice) => voice.id === state.voiceId)) state.voiceId = null;
  if (!state.voiceId && state.voices.length) state.voiceId = state.voices[0].id;
  renderVoices();
}

function voiceOptions(selected, taken = []) {
  // selected/disabled must be booleans: Shell.el skips false, and an attribute set to "false" still counts as present.
  return [Shell.el('option', { value: '', text: '— pick a voice —' }),
    ...state.voices.map((voice) => Shell.el('option', { value: voice.id, text: `@${voice.name}`,
      selected: voice.id === selected, disabled: taken.includes(voice.id) && voice.id !== selected }))];
}

function renderVoices() {
  if (voiceSel) voiceSel.replaceChildren(...voiceOptions(state.voiceId));
  if (!state.voices.length) {
    voicesBox.replaceChildren(Shell.el('p', { class: 'empty', text: 'No saved voices yet. Add a clip above.' }));
    return;
  }
  voicesBox.replaceChildren(...state.voices.map((voice) => Shell.el('div', {
    class: 'card voice-item', dataset: { id: voice.id }, style: voice.id === state.voiceId ? 'border-color:var(--accent)' : '',
  },
    Shell.el('div', { class: 'row' },
      Shell.el('span', { style: 'flex:1;min-width:0;font-weight:600', text: `@${voice.name}`, title: `@${voice.name}` }),
      Shell.el('span', { class: 'mono-sm muted', text: `${Math.round((voice.duration || 0) * 10) / 10}s` }),
      Shell.el('button', { type: 'button', class: 'chip', text: 'edit', onclick: () => editVoice(voice) }),
      Shell.el('button', { type: 'button', class: 'chip', text: 'remove', onclick: () => removeVoice(voice) })),
    Shell.el('p', { class: 'mono-sm muted', style: 'margin:0', title: voice.ref_text,
      text: voice.ref_text || 'no transcript — OmniVoice transcribes the clip itself' }),
    Shell.el('audio', { controls: true, preload: 'none', src: `/files/${encodeURIComponent(voice.id)}`,
      style: 'width:100%;height:32px' }))));
  voicesBox.querySelectorAll('.voice-item').forEach((item) => {
    item.addEventListener('click', (event) => {
      if (event.target.closest('button') || event.target.tagName === 'AUDIO') return;
      state.voiceId = item.dataset.id;
      setMode('clone');
      renderVoices();
    });
  });
}

async function editVoice(voice) {
  const name = Shell.el('input', { type: 'text', value: voice.name, placeholder: 'name (a-z, 0-9, -)' });
  const words = Shell.el('textarea', { rows: 4, placeholder: 'exactly what the clip says (blank = the model transcribes it)' });
  words.value = voice.ref_text || '';
  let close = null;
  const save = Shell.el('button', { type: 'button', class: 'primary', text: 'Save' });
  const form = Shell.el('div', { class: 'view' },
    Shell.el('span', { class: 'label', text: 'Voice name' }), name,
    Shell.el('span', { class: 'label', text: 'Transcript' }), words,
    Shell.el('div', { class: 'row' }, save));
  close = Shell.modal(form);
  save.onclick = async () => {
    save.disabled = true;
    try {
      await Shell.post(`/api/voices/${encodeURIComponent(voice.id)}`, { name: name.value.trim(), ref_text: words.value.trim() });
      close();
      Shell.toast(`@${slug(name.value)} saved`, 'good');
      await loadVoices();
    } catch (error) { Shell.toast(error.message, 'error'); save.disabled = false; }
  };
}

async function removeVoice(voice) {
  try {
    await Shell.post(`/api/voices/${encodeURIComponent(voice.id)}/remove`, {});
    if (state.voiceId === voice.id) state.voiceId = null;
    Shell.toast(`@${voice.name} removed — the clip stays in the Library`, 'good');
    await loadVoices();
  } catch (error) { Shell.toast(error.message, 'error'); }
}

/* ---------- adding a voice: clip, cut, waveform, mic ---------- */

async function pickFile(file) {
  if (!file) return;
  addStatus('uploading the clip…');
  addForm.hidden = false;
  drop.hidden = true;
  try {
    const asset = await api.upload(file);
    await openForm(asset, file.name);
  } catch (error) {
    resetAdd();
    Shell.toast(error.message, 'error');
  }
}

function addStatus(text) { addStatusLine.textContent = text || ''; }

async function openForm(asset, filename) {
  addAsset = asset;
  addPeaks = null;
  addSeconds = 0;
  nameIn.value = slug(filename.replace(/\.[^.]+$/, ''));
  startIn.value = '0';
  endIn.value = '0';
  textIn.value = '';
  preview.src = `/files/${encodeURIComponent(asset.id)}`;
  wave.width = Math.max(320, wave.clientWidth || 320);
  drawWave();
  addStatus('');
  addForm.hidden = false;
  drop.hidden = true;
  const peaks = await peaksOf(asset);
  if (peaks) { addPeaks = peaks.peaks; addSeconds = peaks.seconds; startIn.max = String(Math.floor(peaks.seconds)); drawWave(); }
}

async function peaksOf(asset) {
  /* The waveform is drawn from the decoded audio; a browser can't decode a video's soundtrack, so the
     preview player and the cut fields still work and the canvas keeps its flat guide line. */
  const Context = window.AudioContext || window.webkitAudioContext;
  let context = null;
  try {
    const answer = await fetch(`/files/${encodeURIComponent(asset.id)}`);
    const bytes = await answer.arrayBuffer();
    context = new Context();
    const buffer = await context.decodeAudioData(bytes.slice(0));
    const data = buffer.getChannelData(0);
    const bars = 480;
    const step = Math.max(1, Math.floor(data.length / bars));
    const peaks = [];
    for (let index = 0; index < bars; index += 1) {
      let peak = 0;
      for (let scan = index * step; scan < Math.min(data.length, (index + 1) * step); scan += 1) {
        const value = Math.abs(data[scan]);
        if (value > peak) peak = value;
      }
      peaks.push(peak);
    }
    return { peaks, seconds: buffer.duration };
  } catch (_) {
    return null;
  } finally {
    if (context) context.close();
  }
}

function drawWave() {
  const canvas = wave;
  const width = canvas.width, height = canvas.height;
  const ctx = canvas.getContext('2d');
  const style = getComputedStyle(canvas);
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = style.backgroundColor || '#d6dce3';
  ctx.fillRect(0, 0, width, height);
  const total = addSeconds || 0;
  const start = Math.max(0, Number(startIn.value) || 0);
  let end = Number(endIn.value) || 0;
  if (!end || (total && end > total)) end = total;
  ctx.strokeStyle = '#8a97a5';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, height / 2);
  ctx.lineTo(width, height / 2);
  ctx.stroke();
  const bars = addPeaks && addPeaks.length ? addPeaks : [];
  if (!bars.length) {
    ctx.fillStyle = '#566473';
    ctx.font = '12px monospace';
    ctx.fillText('waveform needs an audio file (a video keeps the player)', 8, height / 2 - 6);
  } else {
    const accent = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || '#2f5597';
    const barWidth = width / bars.length;
    bars.forEach((peak, index) => {
      const at = (index / bars.length) * (total || 1);
      const inside = !total || (at >= start && (!end || at <= end));
      ctx.fillStyle = inside ? accent : '#b6c1cc';
      const tall = Math.max(1, Math.round(peak * (height - 6)));
      ctx.fillRect(index * barWidth, (height - tall) / 2, Math.max(1, barWidth - 1), tall);
    });
    if (total && start > 0) ctx.fillRect(0, 0, (start / total) * width, height * 0.06);
    if (total && end && end < total) ctx.fillRect((end / total) * width, 0, width - (end / total) * width, height * 0.06);
  }
  cutNote.textContent = total
    ? `${(end - start).toFixed(1)} s of ${total.toFixed(1)} s chosen`
    : 'cut from/to in seconds — the length reads once the clip loads';
}

function resetAdd() {
  addAsset = null; addPeaks = null; addSeconds = 0;
  addForm.hidden = true;
  drop.hidden = false;
  fileIn.value = '';
  preview.removeAttribute('src');   // an empty src would make the browser fetch the page and log a media error
  preview.load();
  addStatusLine.textContent = '';
}

async function saveVoice() {
  if (!addAsset) return;
  saveBtn.disabled = true;
  saveBtn.textContent = 'cutting…';
  try {
    const data = await Shell.post('/api/voices', {
      asset: addAsset.id, name: slug(nameIn.value), ref_text: textIn.value.trim(),
      start: Number(startIn.value) || 0, end: Number(endIn.value) || 0, language: languageValue(),
    });
    state.voiceId = data.voice.id;
    resetAdd();
    await loadVoices();
    setMode('clone');
    Shell.toast(`@${data.voice.ingredient_name} saved as a voice`, 'good');
  } catch (error) {
    Shell.toast(error.message, 'error');
  } finally {
    saveBtn.disabled = false;
    saveBtn.textContent = 'Save voice';
  }
}

function transcribeClip() {
  if (!addAsset) return;
  transcribeBtn.disabled = true;
  transcribeBtn.textContent = 'transcribing…';
  api.submit('transcribe', {}, [addAsset.id]).then((job) => {
    api.onJob(job.id, async (watched) => {
      if (watched.status === 'failed') {
        transcribeBtn.disabled = false;
        transcribeBtn.textContent = 'transcribe';
        Shell.toast(watched.error || 'transcription failed', 'error');
        return;
      }
      if (watched.status !== 'done') return;
      const id = (watched.outputs || [])[0];
      let words = '';
      if (id) {
        const answer = await fetch(`/files/${encodeURIComponent(id)}`);
        words = await answer.text();
      }
      textIn.value = words;
      transcribeBtn.disabled = false;
      transcribeBtn.textContent = 'transcribe';
      Shell.toast(words ? 'transcript filled in'
        : 'no transcript came back — leave it blank, OmniVoice transcribes the clip itself', 'good');
    });
  }).catch((error) => {
    transcribeBtn.disabled = false;
    transcribeBtn.textContent = 'transcribe';
    Shell.toast(error.message, 'error');
  });
}

function startMic() {
  if (mic) { mic.recorder.stop(); return; }
  navigator.mediaDevices.getUserMedia({ audio: true }).then((stream) => {
    const Context = window.AudioContext || window.webkitAudioContext;
    const context = new Context();
    const source = context.createMediaStreamSource(stream);
    const analyser = context.createAnalyser();
    analyser.fftSize = 512;
    source.connect(analyser);
    const chunks = [];
    const recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (event) => { if (event.data && event.data.size) chunks.push(event.data); };
    recorder.onstop = () => {
      stream.getTracks().forEach((track) => track.stop());
      context.close();
      cancelAnimationFrame(mic.raf);
      clearInterval(mic.tick);
      const type = (chunks[0] && chunks[0].type) || 'audio/webm';
      const blob = new Blob(chunks, { type });
      mic = null;
      micBtn.textContent = '● Record from mic';
      micMeter.firstChild.style.width = '0';
      pickFile(new File([blob], 'my-voice.webm', { type }));
    };
    mic = { recorder, stream, context, raf: 0, started: Date.now(), tick: 0 };
    const bars = new Uint8Array(analyser.frequencyBinCount);
    const meter = () => {
      if (!mic) return;
      analyser.getByteTimeDomainData(bars);
      let peak = 0;
      bars.forEach((value) => { peak = Math.max(peak, Math.abs(value - 128)); });
      micMeter.firstChild.style.width = `${Math.min(100, Math.round((peak / 128) * 220))}%`;
      mic.raf = requestAnimationFrame(meter);
    };
    meter();
    mic.tick = setInterval(() => { micTime.textContent = `${Math.round((Date.now() - mic.started) / 1000)} s`; }, 500);
    recorder.start();
    micBtn.textContent = '■ Stop recording';
    micTime.textContent = '0 s';
  }).catch((error) => Shell.toast(`Microphone unavailable: ${error.message}`, 'error'));
}

/* ---------- the form: model, mode, languages ---------- */

function modelFor(model, mode) {
  if (model === 'omnivoice') return 'omnivoice';
  if (model === 'chatterbox') return 'chatterbox';
  return { design: 'qwen3_tts_voicedesign', preset: 'qwen3_tts_customvoice', clone: 'qwen3_tts_base' }[mode];
}

function languageValue() {
  if (state.model === 'omnivoice') {
    const typed = (langInput.value || '').trim();
    return typed || 'auto';
  }
  return langSel.value || (state.model === 'qwen3' ? 'auto' : 'en');
}

function renderSpeakers() {
  // Dialogue takes one voice per speaker, so a voice already spoken by another speaker is not offered twice.
  const rows = state.picks.map((picked, index) => Shell.el('div', { class: 'row' },
    Shell.el('span', { class: 'label', text: `Speaker ${index + 1}` }),
    Shell.el('select', { title: `Speaker ${index + 1} voice`, style: 'flex:1;min-width:120px',
      onchange: (event) => { state.picks[index] = event.target.value || null; renderSpeakers(); } },
      ...voiceOptions(picked, state.picks.filter((_, other) => other !== index).filter(Boolean))),
    Shell.el('button', { type: 'button', class: 'chip', text: `Speaker ${index + 1}:`, title: 'Insert this speaker line',
      onclick: () => insertAt(`\nSpeaker ${index + 1}: `) }),
    Shell.el('button', { type: 'button', class: 'chip', text: 'pick audio', onclick: async () => {
      const id = await api.pick('audio');
      if (id) { state.picks[index] = id; renderSpeakers(); }
    } })));
  speakersBox.replaceChildren(...rows, Shell.el('div', { class: 'row' },
    Shell.el('button', { type: 'button', class: 'chip', text: '+ Speaker 3', hidden: state.picks.length > 2,
      onclick: () => { state.picks.push(null); renderSpeakers(); } }),
    Shell.el('span', { class: 'voice-hint', text: 'Dialogue needs one line per speaker in the text.' })));
}

function setMode(mode) {
  state.mode = mode;
  Shell.store.set('voice.mode', mode);
  modeTabs.querySelectorAll('button').forEach((button) => {
    button.setAttribute('aria-pressed', String(button.dataset.mode === mode));
  });
  const picked = state.voices.find((voice) => voice.id === state.voiceId);
  modeHint.textContent = (HINTS[mode] || '') + (mode === 'clone'
    ? (picked ? `  Voice: @${picked.name}` : '  Pick a voice on the left.') : '');
  const attributesHere = state.model === 'omnivoice' && (mode === 'design' || mode === 'clone');
  attrsBox.hidden = !attributesHere;
  attrsHint.hidden = !attributesHere;
  attrsLabel.hidden = !attributesHere;
  presetSel.hidden = !(state.model === 'qwen3' && mode === 'preset');
  attrsHint.textContent = mode === 'clone'
    ? 'Optional: a clone keeps the clip\'s accent, so accents are ignored here. For a different accent, use '
      + 'Design a voice, generate until a take fits, then Save as voice on it.'
    : 'Attributes work for English and Chinese text. For a weak language (e.g. Japanese accents), design a '
      + 'voice speaking that language, save it as a voice, then clone it with the text you want.';
  cloneRow.hidden = mode !== 'clone';
  refIn.hidden = mode !== 'clone';
  speakersBox.hidden = mode !== 'dialogue';
  descIn.hidden = !(state.model === 'qwen3' && mode === 'design');
  if (mode === 'dialogue') {
    if (state.picks.length < 2) state.picks = [null, null];
    renderSpeakers();
    ensureSpeakerLines();
  }
  watchIntent();
}

function ensureSpeakerLines() {
  const wanted = state.picks.length;
  const text = ta.value;
  const missing = [];
  for (let index = 1; index <= wanted; index += 1) {
    if (!new RegExp(`^\\s*Speaker\\s*${index}\\s*:`, 'im').test(text)) missing.push(index);
  }
  if (!missing.length) return;
  ta.value = [text.trim(), ...missing.map((index) => `Speaker ${index}: `)].filter(Boolean).join('\n');
  ta.dispatchEvent(new Event('input', { bubbles: true }));
}

function setModel(model) {
  state.model = model;
  const modes = MODES_BY_MODEL[model];
  if (!modes.includes(state.mode)) state.mode = modes[0];
  const label = (mode) => (state.model === 'qwen3' && mode === 'clone'
    ? 'Clone a reference' : MODE_LABEL[mode]);   // Qwen3 clones a clip, it does not clone a saved voice
  modeTabs.replaceChildren(...modes.map((mode) => Shell.el('button', {
    type: 'button', text: label(mode), dataset: { mode },
    'aria-pressed': String(mode === state.mode), onclick: () => setMode(mode),
  })));
  langInput.hidden = state.model !== 'omnivoice';
  langSel.hidden = state.model === 'omnivoice';
  tagsBox.hidden = state.model !== 'omnivoice';
  tagsLabel.hidden = state.model !== 'omnivoice';
  langLabel.textContent = state.model === 'omnivoice' ? 'Language' : 'Language (this model)';
  langSel.replaceChildren(...(state.model === 'qwen3'
    ? QWEN_LANGS.map((code) => Shell.el('option', { value: code, text: code }))
    : CHATTER_LANGS.map(([code, name]) => Shell.el('option', { value: code, text: `${name} (${code})` }))));
  langSel.value = state.model === 'qwen3' ? 'auto' : 'en';
  descIn.placeholder = 'voice description: a low warm male voice, unhurried';
  setMode(state.mode);
}

function watchIntent() {
  if (detachIntent) detachIntent();
  detachIntent = Studio.watchIntent(ta, 'voice', modelFor(state.model, state.mode));
}

/* ---------- speaking ---------- */

async function speak() {
  const text = ta.value.trim();
  if (!text) { Shell.toast('Type some text first.', 'error'); return; }
  if (state.mode === 'clone' && !state.voiceId) {
    Shell.toast('Pick a voice on the left first (or switch to Design / Random).', 'error');
    return;
  }
  if (state.mode === 'dialogue' && state.picks.filter(Boolean).length < 2) {
    Shell.toast('Dialogue needs at least two speakers picked.', 'error');
    return;
  }
  const body = {
    model: state.model, mode: state.mode, text, language: languageValue(),
    instruct: [...state.attrs],
    voice: state.model === 'qwen3' && state.mode === 'design' ? descIn.value.trim()
      : (state.model === 'qwen3' && state.mode === 'preset' ? presetSel.value : ''),
    voice_ids: state.mode === 'dialogue' ? state.picks.filter(Boolean)
      : (state.mode === 'clone' && state.voiceId ? [state.voiceId] : []),
    reference_text: refIn.value.trim(),
    steps: Number(stepsIn.value), guidance: Number(guidIn.value), speed: Number(speedIn.value),
    duration_seconds: Number(durIn.value) || 0, seed: Number(seedIn.value),
    denoise: denoiseIn.checked, takes: Math.max(1, Math.min(4, Number(takesIn.value) || 1)),
  };
  runBtn.disabled = true;
  status.textContent = 'queued…';
  try {
    const job = await api.submit('speak', body);
    status.textContent = `job ${job.id} ${job.status}`;
    api.onJob(job.id, (watched) => {
      if (watched.steps && watched.steps.length && watched.status !== 'done' && watched.status !== 'failed') {
        Shell.renderJobCard(jobBox, watched);
      } else {
        jobBox.hidden = true;
      }
      if (watched.status === 'done') { status.textContent = 'done'; runBtn.disabled = false; show(); }
      else if (watched.status === 'failed') { status.textContent = watched.error || 'failed'; runBtn.disabled = false; }
      else {
        const pct = watched.status === 'running' && watched.progress ? ` ${Math.round(watched.progress * 100)}%` : '';
        status.textContent = `${watched.status}${watched.stage ? ` · ${watched.stage}` : ''}${pct}`;
      }
    });
  } catch (error) {
    runBtn.disabled = false;
    Shell.toast(error.message, 'error');
  }
}

/* ---------- history ---------- */

async function show() {
  const assets = (await api.assets({ kind: 'audio', limit: 60 })).filter((asset) => (asset.params || {}).action === 'speak');
  state.history = assets;
  if (!assets.length) {
    historyBox.replaceChildren(Shell.el('p', { class: 'empty', text: 'Nothing spoken yet.' }));
    return;
  }
  historyBox.replaceChildren(...assets.map((asset) => {
    const params = asset.params || {};
    const meta = asset.meta || {};
    const length = Shell.el('span', { class: 'mono-sm muted' });
    const player = Shell.el('audio', { controls: true, preload: 'metadata', src: `/files/${encodeURIComponent(asset.id)}`, style: 'width:100%;height:36px' });
    player.addEventListener('loadedmetadata', () => { length.textContent = `${Math.round(player.duration)}s audio`; });
    const voices = (meta.voices || []).filter(Boolean).map((name) => `@${name}`).join(' + ');
    return Shell.el('div', { class: 'card voice-item' },
      Shell.el('div', { class: 'row' },
        Shell.el('span', { class: 'chip', text: String(meta.mode || params.mode || '') }),
        Shell.el('span', { class: 'mono-sm', text: voices || String(meta.model || params.model || '') }),
        Shell.el('span', { class: 'mono-sm muted', text: String(meta.language || params.language || 'auto') }),
        length,
        Shell.el('span', { class: 'mono-sm muted', text: `steps ${meta.steps ?? params.steps ?? ''}` }),
        Shell.el('span', { class: 'mono-sm muted', text: `seed ${meta.seed ?? params.seed ?? ''}` })),
      Shell.el('p', { style: 'margin:0;overflow-wrap:anywhere', text: String(asset.prompt || '') }),
      player,
      Shell.el('div', { class: 'row' },
        Shell.el('button', { type: 'button', class: 'chip', text: 'save as voice', onclick: () => saveAsVoice(asset) }),
        Shell.el('button', { type: 'button', class: 'chip', text: 'reuse', onclick: () => fillForm(params) }),
        Shell.el('a', { href: `/files/${encodeURIComponent(asset.id)}`, download: `${asset.id}.wav` },
          Shell.el('button', { type: 'button', class: 'chip', text: 'download' }))),
      Shell.el('p', { class: 'mono-sm muted', style: 'margin:0', text: Shell.timeAgo(Date.now() / 1000 - asset.created) }));
  }));
}

async function saveAsVoice(asset) {
  const name = Shell.el('input', { type: 'text', value: slug((asset.params && (asset.params.instruct || []).join(' ')) || 'my-voice'),
    placeholder: 'name (a-z, 0-9, -)' });
  let close = null;
  const save = Shell.el('button', { type: 'button', class: 'primary', text: 'Save as voice' });
  const form = Shell.el('div', { class: 'view' },
    Shell.el('span', { class: 'label', text: 'Name this voice' }), name,
    Shell.el('p', { class: 'voice-hint', text: 'The spoken line becomes a saved voice you can clone with.' }),
    Shell.el('div', { class: 'row' }, save));
  close = Shell.modal(form);
  save.onclick = async () => {
    save.disabled = true;
    try {
      const data = await Shell.post(`/api/voices/from_output/${encodeURIComponent(asset.id)}`, { name: slug(name.value) });
      close();
      state.voiceId = data.voice.id;
      await loadVoices();
      setMode('clone');
      Shell.toast(`@${data.voice.ingredient_name} is now a saved voice`, 'good');
    } catch (error) { Shell.toast(error.message, 'error'); save.disabled = false; }
  };
}

/* ---------- reuse ---------- */

function fillForm(params) {
  if (!ta) return;
  state.model = MODES_BY_MODEL[params.model] ? params.model : 'omnivoice';
  modelSel.value = state.model;
  setModel(state.model);
  const modes = MODES_BY_MODEL[state.model];
  state.mode = modes.includes(params.mode) ? params.mode : modes[0];
  ta.value = params.text || '';
  ta.dispatchEvent(new Event('input', { bubbles: true }));
  state.attrs = new Set(params.instruct || []);
  attrsBox.querySelectorAll('button[data-value]').forEach((chip) => {
    chip.setAttribute('aria-pressed', String(state.attrs.has(chip.dataset.value)));
  });
  if (params.voice && state.model === 'qwen3') descIn.value = params.voice;
  if (state.model === 'omnivoice') langInput.value = params.language && params.language !== 'auto' ? params.language : '';
  else langSel.value = params.language || (state.model === 'qwen3' ? 'auto' : 'en');
  if (params.voice_ids && params.voice_ids.length) {
    if (state.mode === 'dialogue') state.picks = [params.voice_ids[0] || null, params.voice_ids[1] || null, params.voice_ids[2] || null].filter((id) => id !== null);
    else if (state.mode === 'clone') state.voiceId = params.voice_ids[0];
  }
  setMode(state.mode);
  refIn.value = params.reference_text || '';
  stepsIn.value = String(params.steps || 32);
  stepsV.textContent = String(params.steps || 32);
  guidIn.value = String(params.guidance ?? 2);
  guidV.textContent = Number(params.guidance ?? 2).toFixed(1);
  speedIn.value = String(params.speed ?? 1);
  speedV.textContent = Number(params.speed ?? 1).toFixed(2);
  durIn.value = String(params.duration_seconds ?? 0);
  seedIn.value = String(params.seed ?? -1);
  denoiseIn.checked = params.denoise !== false;
  takesIn.value = String(params.takes || 1);
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

/* ---------- mount ---------- */

Studio.register('voice', {
  mount(el, moduleApi) {
    api = moduleApi;
    ta = Shell.el('textarea', { rows: 5, placeholder: 'The words to speak. @ for a voice ingredient…' });
    detachMention = Shell.mentionInput(ta);
    ta.addEventListener('input', () => {
      const n = ta.value.length;
      count.textContent = `${n} chars` + (n > 600 ? ' · long text is split into chunks automatically' : '');
    });
    count = Shell.el('span', { class: 'mono-sm muted', text: '0 chars' });
    tagsBox = Shell.el('div', { class: 'row' });
    tagsLabel = Shell.el('span', { class: 'label', text: 'Insert sound' });
    attrsBox = Shell.el('div', { class: 'view' });
    attrsLabel = Shell.el('span', { class: 'label', text: 'Voice attributes' });
    attrsHint = Shell.el('p', { class: 'voice-hint', style: 'margin:0' });
    descIn = Shell.el('input', { type: 'text', placeholder: 'voice description: a low warm male voice, unhurried' });
    presetSel = Shell.el('select', { title: 'Preset speaker' },
      ...QWEN_SPEAKERS.map((name) => Shell.el('option', { value: name, text: name })));
    speakersBox = Shell.el('div', { class: 'view' });
    voiceSel = Shell.el('select', { title: 'Voice to clone', style: 'flex:1;min-width:140px',
      onchange: (event) => { state.voiceId = event.target.value || null; setMode('clone'); renderVoices(); } });
    refIn = Shell.el('input', { type: 'text', placeholder: 'reference transcript override (optional)' });
    modeTabs = Shell.el('div', { class: 'row voice-tabs' });
    modeHint = Shell.el('p', { class: 'voice-hint voice-modehint', style: 'margin:0' });
    modelSel = Shell.el('select', { title: 'Model',
      onchange: () => { setModel(modelSel.value); } },
      Shell.el('option', { value: 'omnivoice', text: 'OmniVoice (default)' }),
      Shell.el('option', { value: 'qwen3', text: 'Qwen3-TTS' }),
      Shell.el('option', { value: 'chatterbox', text: 'Chatterbox multilingual' }));
    langInput = Shell.el('input', { type: 'text', list: 'voice-langs',
      placeholder: 'Language: type to search 646 languages (blank = Auto-detect)' });
    langSel = Shell.el('select', { title: 'Language' });
    langLabel = Shell.el('span', { class: 'label', text: 'Language' });
    langList = Shell.el('datalist', { id: 'voice-langs' });
    stepsIn = Shell.el('input', { type: 'range', min: '8', max: '64', step: '4', value: '32',
      oninput: () => { stepsV.textContent = stepsIn.value; } });
    stepsV = Shell.el('output', { text: '32' });
    guidIn = Shell.el('input', { type: 'range', min: '1', max: '4', step: '0.1', value: '2',
      oninput: () => { guidV.textContent = Number(guidIn.value).toFixed(1); } });
    guidV = Shell.el('output', { text: '2.0' });
    speedIn = Shell.el('input', { type: 'range', min: '0.5', max: '2', step: '0.05', value: '1',
      oninput: () => { speedV.textContent = Number(speedIn.value).toFixed(2); } });
    speedV = Shell.el('output', { text: '1.00' });
    durIn = Shell.el('input', { type: 'number', value: '0', min: '0', max: '600', step: '0.5', style: 'width:110px' });
    seedIn = Shell.el('input', { type: 'number', value: '-1', min: '-1', style: 'width:120px' });
    denoiseIn = Shell.el('input', { type: 'checkbox', checked: true });
    takesIn = Shell.el('input', { type: 'number', value: '1', min: '1', max: '4', style: 'width:70px' });
    runBtn = Shell.el('button', { class: 'primary', type: 'button', text: 'Speak' });
    status = Shell.el('span', { class: 'mono-sm muted' });
    jobBox = Shell.el('div', { class: 'card', hidden: true });
    historyBox = Shell.el('div', { class: 'view voice-history' });
    voicesBox = Shell.el('div', { class: 'view' });
    drop = Shell.el('div', { class: 'voice-drop', text: 'Drop an audio or video clip here, or click to pick one · 3–10 s of clean speech works best' });
    fileIn = Shell.el('input', { type: 'file', accept: 'audio/*,video/*', hidden: true });
    wave = Shell.el('canvas', { class: 'voice-wave' });
    preview = Shell.el('audio', { controls: true, preload: 'metadata', style: 'width:100%;height:34px' });
    nameIn = Shell.el('input', { type: 'text', placeholder: 'name: a-z, 0-9 and - (used as @name)' });
    startIn = Shell.el('input', { type: 'number', value: '0', min: '0', step: '0.1', style: 'width:90px',
      title: 'cut from (s)', oninput: drawWave });
    endIn = Shell.el('input', { type: 'number', value: '0', min: '0', step: '0.1', style: 'width:90px',
      title: 'cut to (s, 0 = end)', oninput: drawWave });
    cutNote = Shell.el('span', { class: 'voice-hint' });
    textIn = Shell.el('textarea', { rows: 3, placeholder: 'exactly what the clip says (optional; blank = the model transcribes it)' });
    transcribeBtn = Shell.el('button', { type: 'button', class: 'chip', text: 'transcribe',
      title: 'Ask the Nemotron transcriber what the clip says', onclick: transcribeClip });
    // not .primary: the shell's module-route check wants one visible primary button in the form (Speak)
    saveBtn = Shell.el('button', { type: 'button', text: 'Save voice', onclick: saveVoice });
    addStatusLine = Shell.el('p', { class: 'voice-hint', style: 'margin:0' });
    micBtn = Shell.el('button', { type: 'button', class: 'chip', text: '● Record from mic', onclick: startMic });
    micMeter = Shell.el('div', { class: 'voice-meter' }, Shell.el('i'));
    micTime = Shell.el('span', { class: 'mono-sm muted', text: '0 s' });

    const addFormInner = Shell.el('div', { class: 'view' },
      wave, preview,
      Shell.el('span', { class: 'label', text: 'Name' }), nameIn,
      Shell.el('div', { class: 'row' },
        Shell.el('span', { class: 'label', text: 'cut from' }), startIn,
        Shell.el('span', { class: 'label', text: 'to (0 = end)' }), endIn, cutNote),
      Shell.el('span', { class: 'label', text: 'Transcript' }),
      Shell.el('div', { class: 'row' }, textIn,
        Shell.el('div', { style: 'display:grid;gap:6px' }, transcribeBtn)),
      addStatusLine,
      Shell.el('div', { class: 'row' },
        Shell.el('button', { type: 'button', class: 'chip', text: 'Cancel', onclick: resetAdd }), saveBtn));
    addForm = addFormInner;
    addForm.hidden = true;

    drop.onclick = () => fileIn.click();
    fileIn.onchange = (event) => pickFile(event.target.files[0]);
    ['dragover', 'dragenter'].forEach((name) => drop.addEventListener(name, (event) => {
      event.preventDefault();
      drop.classList.add('over');
    }));
    ['dragleave', 'drop'].forEach((name) => drop.addEventListener(name, (event) => {
      event.preventDefault();
      drop.classList.remove('over');
    }));
    drop.addEventListener('drop', (event) => pickFile(event.dataTransfer.files[0]));

    micRow = Shell.el('div', { class: 'row' }, micBtn, micMeter, micTime);
    micRow.hidden = !(navigator.mediaDevices && window.MediaRecorder);

    const advanced = Shell.el('details', { class: 'card' },
      Shell.el('summary', { text: 'Advanced' }),
      Shell.el('div', { class: 'voice-sliders' },
        Shell.el('label', {}, 'Quality steps', stepsIn, stepsV),
        Shell.el('span', { class: 'voice-hint', text: '32 is the default; 16 is about twice as fast.' }),
        Shell.el('label', {}, 'Guidance', guidIn, guidV),
        Shell.el('label', {}, 'Speed', speedIn, speedV),
        Shell.el('span', { class: 'voice-hint', text: 'Speed is applied to the finished audio (Chatterbox uses its own pace).' }),
        Shell.el('label', {}, 'Fixed length (s, 0 = auto)', durIn),
        Shell.el('label', {}, 'Seed (-1 = random)', seedIn),
        Shell.el('label', {}, denoiseIn, 'Denoise output')));

    cloneRow = Shell.el('div', { class: 'row' }, voiceSel,
      Shell.el('button', { type: 'button', class: 'chip', text: 'Pick audio', title: 'Use any clip from the Library as the reference',
        onclick: async () => {
          const id = await api.pick('audio');
          if (id) { state.voiceId = id; setMode('clone'); renderVoices(); }
        } }));

    const studio = Shell.el('div', { class: 'voice-col' },
      Shell.el('div', { class: 'row' }, modelSel, langLabel, langInput, langSel),
      modeTabs, modeHint,
      Shell.el('span', { class: 'label', text: 'Text' }), ta, count, langList,
      Shell.el('div', { class: 'row' }, tagsLabel, tagsBox),
      cloneRow, refIn, speakersBox, descIn, presetSel,
      attrsLabel, attrsBox, attrsHint,
      advanced,
      Shell.el('div', { class: 'row' }, runBtn, takesIn,
        Shell.el('span', { class: 'muted mono-sm', text: 'takes' }), status),
      jobBox,
      Shell.el('span', { class: 'label', text: 'History' }), historyBox);

    const left = Shell.el('div', { class: 'voice-col' },
      Shell.el('div', { class: 'card' },
        Shell.el('span', { class: 'label', text: 'Add a voice' }), drop, fileIn, addForm, micRow),
      Shell.el('div', { class: 'card' },
        Shell.el('span', { class: 'label', text: 'Voices' }), voicesBox));

    el.replaceChildren(Shell.el('div', { class: 'voice-studio' }, left, studio));

    state.mode = Shell.store.get('voice.mode', 'clone');
    setModel('omnivoice');
    loadOpts().catch((error) => Shell.toast(`options: ${error.message}`, 'error'));
    loadVoices().then(() => { voiceSel.replaceChildren(...voiceOptions(state.voiceId)); setMode(state.mode); show(); })
      .catch(() => { setMode(state.mode); show(); });
    runBtn.addEventListener('click', speak);
    document.addEventListener('keydown', onHotkey);
  },

  unmount() {
    document.removeEventListener('keydown', onHotkey);
    if (detachIntent) detachIntent();
    if (detachMention) detachMention();
    if (mic) { try { mic.recorder.stop(); } catch (_) { /* already stopped */ } mic = null; }
    detachIntent = null; detachMention = null; api = null; ta = null;
  },

  fill(params) { fillForm(params); },
});

function onHotkey(event) {
  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && runBtn) {
    event.preventDefault();
    runBtn.click();
  }
}

})();
