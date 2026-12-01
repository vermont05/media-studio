/* The Scenes view (core): a strip of video clips you can reorder, trim, play in sequence,
   check frame-to-frame continuity between, Extend (last frame → Video animate) and Export
   (concatenated into one asset, queued as a job). */
(function () {
'use strict';

const frameCache = new Map();   // "<asset id>|<at>" -> extracted frame asset id (this session only)

async function getFrame(assetId, at) {
  const key = `${assetId}|${at}`;
  if (frameCache.has(key)) return frameCache.get(key);
  const data = await Shell.post('/api/scenes/frame', { asset: assetId, at });
  frameCache.set(key, data.asset);
  return data.asset;
}

async function fetchAsset(id) {
  return (await Shell.json(`/api/assets/${encodeURIComponent(id)}`)).asset;
}

async function renderScenes(host, sceneId) {
  // state a resuming async path (auto-open) touches: declared above its first use, not below
  let video = null, playIdx = -1, playing = false;
  let saveTimer = null, dirty = false, scene = null;
  const status = Shell.el('span', { class: 'muted' });
  const continuityCache = new Map();   // cleared per openScene: same early-use path
  const listBox = Shell.el('div', { class: 'scene-list' });
  const editor = Shell.el('div', { class: 'scene-editor' });
  const wrap = Shell.el('div', { class: 'view' },
    Shell.el('div', { class: 'row' },
      Shell.el('h2', { text: 'Scenes' }),
      Shell.el('button', { type: 'button', class: 'primary', text: '+ New scene', onclick: newScene })),
    listBox, editor);
  host.replaceChildren(wrap);

  async function newScene() {
    const name = await newSceneName();
    if (!name) return;
    const scene = (await Shell.post('/api/scenes', { name, clips: [] })).scene;
    Shell.openScene(scene.id);
  }

  let currentScene = sceneId || '';   // what the list highlights (a single scene auto-opens without a hash)

  async function loadList() {
    listBox.replaceChildren();
    let scenes = [];
    try { scenes = (await Shell.json('/api/scenes')).scenes || []; } catch (_) { /* empty is fine */ }
    if (!scenes.length) {
      listBox.append(Shell.el('p', { class: 'muted',
        text: 'No scenes yet. A scene is an ordered strip of clips: make one, add videos, export the cut.' }));
      return scenes;
    }
    for (const scene of scenes) {
      listBox.append(Shell.el('button', { type: 'button',
        class: `scene-item${scene.id === currentScene ? ' on' : ''}`,
        title: scene.id, text: `${scene.name} · ${(scene.clips || []).length} clip(s)`,
        onclick: () => Shell.openScene(scene.id) }));
    }
    return scenes;
  }

  function newSceneName() {
    return new Promise((resolve) => {
      const input = Shell.el('input', { type: 'text', placeholder: 'Scene name', value: 'New scene' });
      // close() calls the modal's onClose, which calls finish: without the guard, Enter recursed to
      // "Maximum call stack size exceeded" and the scene was never created.
      const finish = (v) => { if (done) return; done = true; resolve(v); close(); };
      let done = false;
      const close = Shell.modal(Shell.el('div', { class: 'view' },
        Shell.el('div', { class: 'row' },
          Shell.el('h3', { text: 'New scene' }),
          Shell.el('button', { type: 'button', text: 'Cancel', onclick: () => finish(null) })),
        input), () => finish(null));
      input.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') finish(input.value.trim() || null); });
      input.focus();
    });
  }

  const sceneList = await loadList();
  if (sceneId) await openScene(sceneId);
  else if (sceneList.length === 1) {   // exactly one scene: open it right away, no click needed
    currentScene = sceneList[0].id;
    loadList();
    await openScene(sceneList[0].id);
  }
  else editor.replaceChildren(Shell.el('p', { class: 'muted', text: 'Pick a scene above, or make a new one.' }));

  Shell.viewCleanup = () => { playerStop(); };

  /* ---------------- the strip editor (state declared at the top of renderScenes) ---------------- */
  function queueSave() {
    dirty = true;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(save, 900);
  }

  async function save() {
    if (!dirty) return;
    dirty = false;
    try {
      await Shell.post(`/api/scenes/${encodeURIComponent(scene.id)}`, { clips: scene.clips });
      status.textContent = 'Saved.';
      loadList();
    } catch (error) { status.textContent = error.message; }
  }

  async function openScene(id) {
    playerStop();
    frameCacheClear();
    currentScene = id;
    const data = await Shell.json(`/api/scenes/${encodeURIComponent(id)}`);
    scene = data.scene;
    if (!scene) { status.textContent = 'No such scene.'; return; }
    status.textContent = '';
    continuityCache.clear();
    renderEditor();
  }

  function frameCacheClear() { /* frames stay cached in frameCache; continuity rows are rebuilt per scene */ }

  function renderEditor() {
    playerStop();
    editor.replaceChildren();
    editor.append(Shell.el('div', { class: 'row' },
      Shell.el('h3', { text: scene.name }),
      Shell.el('button', { type: 'button', text: '+ Add clip', onclick: addClip }),
      Shell.el('button', { type: 'button', text: 'Show continuity', onclick: showContinuity }),
      Shell.el('button', { type: 'button', class: 'primary', text: '▶ Play', onclick: () => playerStart(0) }),
      Shell.el('button', { type: 'button', text: 'Export', onclick: exportScene }),
      status));
    const strip = Shell.el('div', { class: 'strip' });
    scene.clips.forEach((clip, i) => strip.append(clipCard(clip, i)));
    if (!scene.clips.length) strip.append(Shell.el('p', { class: 'muted', text: 'Empty strip — add a video clip.' }));
    editor.append(strip);
    editor.append(Shell.el('div', { class: 'player', hidden: 'true' }));
    editor.append(Shell.el('div', { class: 'continuity' }));
  }

  async function addClip() {
    const id = await Shell.pick('video');
    if (!id) return;
    let asset;
    try { asset = await fetchAsset(id); } catch (_) { return; }
    scene.clips.push({ asset: id, trim_in: 0, trim_out: clipDuration(asset) });
    queueSave();
    renderEditor();
  }

  function clipDuration(asset) {
    const d = Number(((asset.meta || {}).duration) || 0);
    return d > 0 ? Math.round(d * 10) / 10 : 5;
  }

  function clipCard(clip, i) {
    const card = Shell.el('div', { class: 'clip', draggable: 'true' });
    card.addEventListener('dragstart', () => { dragFrom = i; card.classList.add('drag'); });
    card.addEventListener('dragend', () => { dragFrom = -1; card.classList.remove('drag'); });
    card.addEventListener('dragover', (ev) => { ev.preventDefault(); card.classList.add('over'); });
    card.addEventListener('dragleave', () => card.classList.remove('over'));
    card.addEventListener('drop', (ev) => {
      ev.preventDefault();
      card.classList.remove('over');
      if (dragFrom < 0 || dragFrom === i) return;
      const [moved] = scene.clips.splice(dragFrom, 1);
      scene.clips.splice(i, 0, moved);
      dragFrom = -1;
      queueSave();
      renderEditor();
    });
    const thumbs = Shell.el('div', { class: 'clip-thumbs' });
    let trimIn;
    const trimOut = Shell.el('input', { type: 'number', min: '0', step: '0.1', class: 'trim' });
    Shell.json(`/api/assets/${encodeURIComponent(clip.asset)}`).then((data) => {
      thumbs.replaceChildren(Shell.thumb(data.asset, (a) => Shell.openAsset(a.id)));
      const dur = clipDuration(data.asset);
      trimOut.max = String(Math.ceil(dur));
      if (clip.trim_out == null) { clip.trim_out = dur; queueSave(); }
      trimOut.value = String(clip.trim_out);
      trimIn.value = String(clip.trim_in);
    }).catch(() => thumbs.replaceChildren(Shell.el('span', { class: 'muted', text: clip.asset })));
    trimIn = Shell.el('input', { type: 'number', min: '0', step: '0.1', class: 'trim', value: String(clip.trim_in) });
    trimIn.addEventListener('change', () => {
      clip.trim_in = Math.max(0, Number(trimIn.value) || 0);
      queueSave(); playerStop();
    });
    trimOut.addEventListener('change', () => {
      clip.trim_out = Math.max(0, Number(trimOut.value) || 0);
      queueSave(); playerStop();
    });
    card.append(thumbs,
      Shell.el('div', { class: 'clip-row' },
        Shell.el('span', { class: 'clip-n', text: `${i + 1}` }),
        Shell.el('label', { class: 'trim-label', text: 'in' }, trimIn),
        Shell.el('label', { class: 'trim-label', text: 'out' }, trimOut)),
      Shell.el('div', { class: 'clip-row' },
        Shell.el('button', { type: 'button', text: 'Extend', title: 'Take the last frame into Video → Animate',
          onclick: () => extend(clip) }),
        Shell.el('button', { type: 'button', text: 'Remove', onclick: () => {
          scene.clips.splice(i, 1); queueSave(); renderEditor(); } })));
    card.dataset.i = String(i);
    return card;
  }
  let dragFrom = -1;

  async function extend(clip) {
    status.textContent = 'Taking the last frame…';
    try {
      const frameId = await getFrame(clip.asset, 'last');
      status.textContent = 'Opened in Video — Animate.';
      Shell.openModule('video', { action: 'animate', inputs: [frameId] });
    } catch (error) { status.textContent = error.message; }
  }

  async function exportScene() {
    status.textContent = 'Queued…';
    try {
      const job = (await Shell.post(`/api/scenes/${encodeURIComponent(scene.id)}/export`, {})).job;
      Shell.watchJob(job.id, (j) => {
        status.textContent = j.status === 'done' ? `Exported: ${j.outputs.join(', ')}`
          : j.status === 'failed' ? `Export failed: ${j.error}` : `Export ${j.status}…`;
      });
    } catch (error) { status.textContent = error.message; }
  }

  /* ---------------- sequential player (its state is declared with the editor's, above) ---------------- */
  function playerStop() {
    playing = false; playIdx = -1;
    const box = editor.querySelector('.player');
    if (box) { box.hidden = 'true'; box.replaceChildren(); }
    video = null;
  }

  function playerStart(i) {
    const box = editor.querySelector('.player');
    if (!box || !scene.clips.length) return;
    box.hidden = '';
    box.replaceChildren();
    video = Shell.el('video', { playsinline: '', controls: '' });
    box.append(Shell.el('div', { class: 'row' },
      Shell.el('span', { class: 'label', text: `Playing clip ${i + 1} of ${scene.clips.length}` }),
      Shell.el('button', { type: 'button', text: 'Stop', onclick: playerStop })),
      video);
    playing = true;
    video.addEventListener('timeupdate', () => {
      if (!playing || !video) return;
      const clip = scene.clips[playIdx];
      if (clip && video.currentTime >= (clip.trim_out ?? Infinity)) playClip(playIdx + 1);
    });
    video.addEventListener('error', () => playClip(playIdx + 1));
    playClip(i);
  }

  function playClip(i) {
    if (!video) return;
    if (i >= scene.clips.length) { playing = false; video.pause(); status.textContent = 'End of scene.'; return; }
    playIdx = i;
    const clip = scene.clips[i];
    video.src = `/files/${encodeURIComponent(clip.asset)}`;
    video.addEventListener('loadedmetadata', () => {
      video.currentTime = clip.trim_in || 0;
      video.play().catch(() => { /* autoplay blocked: controls are right there */ });
    }, { once: true });
    video.load();
  }

  /* ---------------- last | first continuity (cache declared at the top of renderScenes) ---------------- */
  async function showContinuity() {
    const row = editor.querySelector('.continuity');
    if (!row) return;
    row.replaceChildren(Shell.el('span', { class: 'label', text: 'Last | first' }));
    if (scene.clips.length < 2) {
      row.append(Shell.el('p', { class: 'muted', text: 'Two clips make a cut: add more.' }));
      return;
    }
    for (let i = 0; i + 1 < scene.clips.length; i++) {
      const pair = Shell.el('div', { class: 'cont-pair' },
        Shell.el('span', { class: 'cont-n', text: `${i + 1} → ${i + 2}` }));
      row.append(pair);
      for (const [clipIdx, at] of [[i, 'last'], [i + 1, 'first']]) {
        const slot = Shell.el('div', { class: 'cont-slot' }, Shell.el('span', { class: 'muted', text: at }));
        pair.append(slot);
        try {
          const frameId = continuityCache.get(`${scene.clips[clipIdx].asset}|${at}`)
            || await getFrame(scene.clips[clipIdx].asset, at);
          continuityCache.set(`${scene.clips[clipIdx].asset}|${at}`, frameId);
          const asset = await fetchAsset(frameId);
          slot.replaceChildren(Shell.el('span', { class: 'cont-tag', text: at }),
            Shell.thumb(asset, (a) => Shell.openAsset(a.id)));
        } catch (error) { slot.replaceChildren(Shell.el('span', { class: 'muted', text: error.message })); }
      }
    }
  }
}

Shell.views.scenes = (host, arg) => renderScenes(host, arg || '');
Shell.openScene = function (id) { location.hash = `#scenes/${encodeURIComponent(id)}`; };

})();
