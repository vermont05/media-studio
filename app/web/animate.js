/* The Animate view: a rigged mesh as the studio shows it — the model's own clips, the Mixamo library
   retargeted onto this character, and an export that bakes the picked clips into a new library asset.

   Ported from the turnaround app's AnimatePanel: its crossfade, scrub, speed, floor grid and
   retargeting code are kept as they are (they work). Three things changed for the studio: it loads the
   model from /files/<asset id>, reads the library from this box's /api/mixamo/* proxy (so the page
   never talks to the turnaround app), the styles are the shell's CSS tokens (shell.css, .animate-*),
   and the export is a studio job — the characters module's export_clips — whose progress the job
   panel follows and whose result opens when it lands.

   Shell.animatePanel(element, asset) → a box with .destroy(); registered with Shell.liveViewer so
   leaving the route hands its WebGL renderer back. Plain JS, all text through textContent. */
(function () {
'use strict';

const FOV = 30;                       // the animation camera: same field of view as the main viewer
const CROSSFADE = 0.2;                // seconds, when switching clips
const ROW_H = 34, ROW_BUFFER = 6;     // the library list is virtualised: 34 px rows (shell.css .animate-lib-row)
const MAX_EXPORT = 50;                // the turnaround app's limit on one export

Shell.animatePanel = function (hostEl, asset) {
  const root = Shell.el('div', { class: 'animate-panel' });
  const box = Shell.el('div', { class: 'animate-box' }, root);
  hostEl.append(box);

  /* ---------- left column: the stage, and the transport right under it ---------- */

  const viewport = Shell.el('div', { class: 'animate-viewport' });
  const status = Shell.el('div', { class: 'animate-status', role: 'status',
    text: 'Loading the rigged model…' });
  viewport.append(status);
  const playButton = Shell.el('button', { type: 'button', class: 'animate-play', text: 'Play',
    disabled: true, 'aria-pressed': 'false' });
  const scrub = Shell.el('input', { type: 'range', class: 'animate-scrub', min: '0', max: '1',
    step: '0.01', value: '0', disabled: true, 'aria-label': 'Scrub the current clip' });
  const timeReadout = Shell.el('span', { class: 'animate-time', text: '– / – s' });
  const speedSelect = Shell.el('select', { class: 'animate-speed', 'aria-label': 'Playback speed' },
    ...['0.25', '0.5', '1', '2'].map((value) => Shell.el('option', { value, text: `${value}x` })));
  speedSelect.value = '1';
  const transport = Shell.el('div', { class: 'animate-transport' }, playButton, scrub, timeReadout, speedSelect);
  // View: light strength and background colour (the grid takes the opposite brightness so it stays visible).
  const VIEW_KEY = 'studio.animate.view';
  const BACKGROUNDS = ['', '#ffffff', '#d9dde2', '#8a929b', '#3a4048', '#111111', '#1f3354', '#2e5e3a', '#00b140'];
  let view = { light: 0.7, background: '' };
  try { Object.assign(view, JSON.parse(localStorage.getItem(VIEW_KEY) || '{}')); } catch (_) { /* private window */ }
  const lightSlider = Shell.el('input', { type: 'range', class: 'animate-light', min: '0.1', max: '1.6', step: '0.05',
    value: String(view.light), 'aria-label': 'Light strength', title: 'Light strength' });
  const swatches = Shell.el('div', { class: 'animate-swatches', role: 'radiogroup', 'aria-label': 'Background colour' },
    ...BACKGROUNDS.map((colour) => Shell.el('button', { type: 'button', class: 'animate-swatch', role: 'radio',
      title: colour || 'Default', 'aria-label': colour || 'Default background', 'data-colour': colour,
      style: colour ? `background:${colour}` : 'background:var(--stage)' })));
  // Show bones: the rig's skeleton over the model (three's SkeletonHelper on the loaded GLB).
  const bonesToggle = Shell.el('input', { type: 'checkbox', class: 'animate-bones',
    onchange: () => { if (bonesHelper) bonesHelper.visible = bonesToggle.checked; } });
  const viewRow = Shell.el('div', { class: 'animate-viewrow' },
    Shell.el('span', { class: 'mono-sm muted', text: 'Light' }), lightSlider,
    Shell.el('span', { class: 'mono-sm muted', text: 'Background' }), swatches,
    bonesToggle, Shell.el('span', { class: 'mono-sm muted', text: 'Show bones' }));
  const leftCol = Shell.el('div', { class: 'animate-left' }, viewport, transport, viewRow);

  /* ---------- Clips: the GLB's own animations ---------- */

  const filter = Shell.el('input', { type: 'text', class: 'animate-filter', placeholder: 'Filter clips…',
    'aria-label': 'Filter clips by name' });
  const clipList = Shell.el('div', { class: 'animate-clip-list', role: 'listbox', 'aria-label': 'Animation clips' });
  const clipsSection = Shell.el('div', { class: 'animate-clips' },
    Shell.el('div', { class: 'animate-clip-head' }, Shell.el('span', { class: 'label', text: 'Clips' }), filter), clipList);

  /* ---------- Mixamo library: /api/mixamo/index, thumbnails, clip data ---------- */

  const libFilter = Shell.el('input', { type: 'text', class: 'animate-filter',
    placeholder: 'Filter the Mixamo library by name or group…',
    'aria-label': 'Filter the Mixamo library by name or group' });
  const libCount = Shell.el('span', { class: 'mono-sm muted', text: '' });
  const libList = Shell.el('div', { class: 'animate-lib-list', role: 'listbox', 'aria-label': 'Mixamo library' });
  const libSpacer = Shell.el('div', { class: 'animate-lib-spacer' });
  const libRows = Shell.el('div', { class: 'animate-lib-rows' });
  libSpacer.append(libRows);
  libList.append(libSpacer);
  const downloadBtn = Shell.el('button', { type: 'button', class: 'animate-download', disabled: true,
    text: 'Export clips' });
  const libStatus = Shell.el('span', { class: 'mono-sm muted animate-lib-status', role: 'status' });
  const libGroupChips = Shell.el('div', { class: 'animate-group-chips',
    'aria-label': 'Filter the Mixamo library by group' });
  const libFoot = Shell.el('div', { class: 'animate-lib-foot' }, downloadBtn, libStatus, libGroupChips);
  const libSection = Shell.el('div', { class: 'animate-lib', hidden: true },
    Shell.el('div', { class: 'animate-lib-head' },
      Shell.el('span', { class: 'label', text: 'Mixamo library' }), libFilter, libCount),
    libList, libFoot);

  /* ---------- right column: one side panel, Clips / Mixamo library ---------- */

  let libLoaded = false;
  const clipsTab = Shell.el('button', { type: 'button', class: 'animate-tab', role: 'tab',
    text: 'Clips', 'aria-selected': 'true' });
  const libTab = Shell.el('button', { type: 'button', class: 'animate-tab', role: 'tab',
    text: 'Mixamo library', hidden: true, 'aria-selected': 'false' });
  const tabs = Shell.el('div', { class: 'animate-tabs', role: 'tablist' }, clipsTab, libTab);
  const sideBody = Shell.el('div', { class: 'animate-side-body' }, clipsSection, libSection);
  const sidePanel = Shell.el('div', { class: 'animate-side' }, tabs, sideBody);
  root.append(leftCol, sidePanel);

  function activateTab(tab) {
    clipsTab.setAttribute('aria-selected', String(tab === clipsTab));
    libTab.setAttribute('aria-selected', String(tab === libTab));
    clipsSection.hidden = tab !== clipsTab;
    libSection.hidden = tab !== libTab || !libLoaded;
    // The list that just appeared has a fresh height: recompute its virtualised rows once it is laid out.
    if (tab === libTab && libLoaded) requestAnimationFrame(() => { if (!destroyed) renderLibRows(); });
  }
  clipsTab.addEventListener('click', () => activateTab(clipsTab));
  libTab.addEventListener('click', () => activateTab(libTab));

  /* ---------- 3D ---------- */

  let renderer = null, scene = null, camera = null, controls = null, pmrem = null, mixer = null;
  let bonesHelper = null;              // the skeleton drawn when "Show bones" is ticked
  let currentAction = null, currentClip = null, paused = false, scrubbing = false, destroyed = false;
  let resizeObserver = null, libResizeObserver = null, exportStop = null, exporting = false;
  let key = null, keyOffset = null, follow = null, characterHeight = 1, followAt = null;
  /* T23 Look: the Preview's Look row drives these through applyLook — the same presets the plain
     viewer uses, on the player's own key/fill (plus a rim and an ambient it adds when a preset needs
     them). The player keeps its own Light/Background row; the queued look lands once the model is in. */
  let fill = null, floor = null, rim = null, ambient = null, envTexture = null;
  let panelLook = null, sceneReady = false, loadedScene = null;
  let keyOffsetBase = null, fillOffset = null, rimOffset = null;
  const clipButtons = [];

  // Library state.
  let libEntries = [], libVisible = [], currentLibId = null, activeGroup = null;
  let pelvisInfo = null;              // { restLocal, parentQuatInv, H } — set once the rigged GLB is loaded
  let groundInfo = null;              // feet bones and their rest height, for groundClip
  let sceneNodeNames = new Set();
  const libClipCache = new Map();
  const selectedLibIds = new Set();   // export selection, keyed by id so it survives scroll and filter

  function setLibStatus(message, isError) {
    libStatus.textContent = message;
    libStatus.classList.toggle('animate-lib-status-error', !!isError);
  }

  function updateDownloadButton() {
    const n = selectedLibIds.size;
    downloadBtn.disabled = n === 0 || exporting;
    downloadBtn.textContent = n === 0 ? 'Export clips' : `Export ${n} clip${n === 1 ? '' : 's'}`;
  }

  /* ---------- the library list (virtualised: only the rows near the viewport exist) ---------- */

  function renderLibRows() {
    const total = libVisible.length;
    libSpacer.style.height = `${total * ROW_H}px`;
    libCount.textContent = total === libEntries.length
      ? `${total} clips` : `${total} of ${libEntries.length} clips`;
    const start = Math.max(0, Math.floor(libList.scrollTop / ROW_H) - ROW_BUFFER);
    const end = Math.min(total, Math.ceil((libList.scrollTop + (libList.clientHeight || 288)) / ROW_H) + ROW_BUFFER);
    libRows.style.transform = `translateY(${start * ROW_H}px)`;
    const rows = [];
    for (let index = start; index < end; index++) {
      const entry = libVisible[index];
      const name = String(entry.name || entry.id);
      rows.push(Shell.el('div', { class: 'animate-lib-row', role: 'button', tabindex: '0',
        dataset: { libid: entry.id }, 'aria-pressed': String(entry.id === currentLibId) },
        Shell.el('input', { type: 'checkbox', class: 'animate-lib-check', dataset: { libid: entry.id },
          checked: selectedLibIds.has(entry.id), 'aria-label': `Select ${name} for export` }),
        Shell.el('img', { class: 'animate-lib-thumb', alt: '', loading: 'lazy',
          src: `/api/mixamo/${encodeURIComponent(entry.id)}.png` }),
        Shell.el('span', { class: 'animate-lib-row-main' },
          Shell.el('span', { class: 'animate-lib-row-name', text: name }),
          Shell.el('span', { class: 'animate-lib-row-meta',
            text: `${(Number(entry.duration) || 0).toFixed(1)}s · ${String(entry.group || '')}` }))));
    }
    libRows.replaceChildren(...rows);
  }

  function applyLibFilter() {
    const query = libFilter.value.trim().toLowerCase();
    libVisible = libEntries.filter((entry) =>
      (activeGroup === null || entry.group === activeGroup)
      && (query === '' || String(entry.name || '').toLowerCase().includes(query)
          || String(entry.group || '').toLowerCase().includes(query)));
    libList.scrollTop = 0;
    renderLibRows();
  }

  function setActiveGroup(group) {
    activeGroup = group;
    buildGroupChips();
    applyLibFilter();
  }

  function buildGroupChips() {
    const order = ['in-place', 'travelling', 'airborne'];
    const rank = (group) => {
      const found = order.findIndex((name) => group && group.startsWith(name));
      return found === -1 ? order.length : found;
    };
    const groups = [...new Set(libEntries.map((entry) => entry.group).filter(Boolean))]
      .sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
    const chips = [Shell.el('button', { type: 'button', class: 'chip',
      'aria-pressed': String(activeGroup === null), text: 'All', onclick: () => setActiveGroup(null) })];
    for (const group of groups) {
      chips.push(Shell.el('button', { type: 'button', class: 'chip',
        'aria-pressed': String(activeGroup === group), text: group, onclick: () => setActiveGroup(group) }));
    }
    libGroupChips.replaceChildren(...chips);
  }

  /* ---------- export: the characters module's export_clips job ---------- */

  async function exportClips() {
    const ids = [...selectedLibIds];
    if (!ids.length || exporting) return;
    exporting = true;
    updateDownloadButton();
    setLibStatus(`Exporting ${ids.length} clip${ids.length === 1 ? '' : 's'}…`);
    try {
      const job = await Shell.submitJob({   // an identical export already running hands back that job
        module: 'characters', action: 'export_clips', clips: ids, inputs: [asset.id],
        prompt: (asset.meta && asset.meta.label) || asset.id,
      });
      location.hash = `#job/${encodeURIComponent(job.id)}`;   // the job panel follows the bake
      exportStop = Shell.watchJob(job.id, (item) => {
        if (destroyed) return;
        if (item.status === 'done') {
          const outputs = item.outputs || [];
          const made = outputs.length ? outputs[outputs.length - 1] : null;
          setLibStatus(`Exported ${ids.length} clip${ids.length === 1 ? '' : 's'}.`);
          if (made) Shell.openAsset(made);                      // the result opens when the job lands
          finish();
        } else if (item.status === 'failed' || item.status === 'cancelled') {
          setLibStatus(`Export ${item.status}: ${item.error || 'the job stopped'}`, true);
          finish();
        } else {
          const step = (item.steps || []).find((each) => each.state === 'running');
          setLibStatus(`Exporting ${ids.length} clip${ids.length === 1 ? '' : 's'}: ${step ? step.name : item.stage || item.status}…`);
        }
      });
    } catch (error) {
      setLibStatus(`Export failed: ${error.message}`, true);
    }
    function finish() {
      exporting = false;
      if (exportStop) { exportStop(); exportStop = null; }
      updateDownloadButton();
    }
  }

  /* ---------- clips (the file's own) and the retargeted library clips ---------- */

  function playClip(clip, button) {
    const THREE = window.THREE;
    const next = mixer.clipAction(clip);
    next.setLoop(THREE.LoopRepeat, Infinity);
    if (currentAction && currentAction !== next) {
      next.reset();
      next.play();
      currentAction.crossFadeTo(next, CROSSFADE, false);
    } else {
      next.reset().play();
    }
    currentAction = next;
    currentClip = clip;
    for (const item of clipButtons) item.setAttribute('aria-pressed', String(item === button));
    scrub.max = String(clip.duration);
    scrub.value = '0';
    scrub.disabled = false;
    paused = false;
    updatePlayButton();
    playButton.disabled = false;
  }

  /* No animation: every clip stops and the skeleton goes back to its bind pose, so the model stands exactly as it was
     built (the base form), not frozen mid-clip. */
  function restPose(button) {
    if (!mixer) return;
    mixer.stopAllAction();
    if (loadedScene) loadedScene.traverse((node) => { if (node.isSkinnedMesh && node.skeleton) node.skeleton.pose(); });
    currentAction = null;
    currentClip = null;
    for (const item of clipButtons) item.setAttribute('aria-pressed', String(item === button));
    scrub.value = '0';
    scrub.disabled = true;
    timeReadout.textContent = 'rest pose';
    paused = false;
    updatePlayButton();
    playButton.disabled = true;   // nothing to pause: pick a clip to play again
  }

  function addClipButtons(clips) {
    // the first row is always "No animation": the model in its rest pose, as built
    const rest = Shell.el('button', { type: 'button', class: 'animate-clip animate-rest', role: 'option',
      dataset: { name: 'No animation' }, 'aria-pressed': 'false', title: 'Stop every clip and show the model in its rest pose, as built',
      onclick: () => restPose(rest) },
      Shell.el('span', { class: 'animate-clip-name', text: 'No animation' }),
      Shell.el('span', { class: 'animate-clip-dur', text: 'rest pose' }));
    clipButtons.push(rest);
    clipList.append(rest);
    if (!clips.length) {
      clipList.append(Shell.el('div', { class: 'animate-empty', text: 'This file has no animations.' }));
      return;
    }
    for (const clip of clips) {
      const name = clip.name || 'Untitled';
      const button = Shell.el('button', { type: 'button', class: 'animate-clip', role: 'option',
        dataset: { name }, 'aria-pressed': 'false', onclick: () => playClip(clip, button) },
        Shell.el('span', { class: 'animate-clip-name', text: name }),
        Shell.el('span', { class: 'animate-clip-dur', text: `${clip.duration.toFixed(1)} s` }));
      clipButtons.push(button);
      clipList.append(button);
    }
  }


  // Feet on the floor, and nothing through it: the library clips put a reference human's proportions on this character,
  // so bent or wide legs reach below the floor (or short ones hover), and in a handstand or a crawl shorter arms put the
  // hands through it. One offset for the whole clip puts the feet's lowest point where they sit at rest (walks and jumps
  // keep their shape); then, frame by frame, if any contact (feet, hands, fingertips, the top of the head) is still
  // below that level the body is lifted just enough, eased in and out over a few frames.
  // (The server does the same to the clips it exports: turnaround/ground_clips.py.)
  function groundClip(clip) {
    const THREE = window.THREE;
    if (!groundInfo || !clip) return clip;
    const track = clip.tracks.find((t) => t.name === 'pelvis.position');
    if (!track) return clip;
    const probe = new THREE.AnimationMixer(groundInfo.model);
    const action = probe.clipAction(clip);
    action.play();
    const point = new THREE.Vector3();
    const keys = track.times.length;
    const feetLow = new Float32Array(keys), anyLow = new Float32Array(keys);
    for (let i = 0; i < keys; i++) {
      probe.setTime(track.times[i]);
      groundInfo.model.updateMatrixWorld(true);
      let feet = Infinity, any = Infinity;
      for (const foot of groundInfo.feet) feet = Math.min(feet, foot.getWorldPosition(point).y);
      for (const part of groundInfo.contacts) any = Math.min(any, part.getWorldPosition(point).y);
      feetLow[i] = feet; anyLow[i] = Math.min(any, feet);
    }
    action.stop();
    probe.uncacheRoot(groundInfo.model);
    let lowest = Infinity;
    for (const y of feetLow) lowest = Math.min(lowest, y);
    const lift = Number.isFinite(lowest) ? groundInfo.restLow - lowest : 0;
    const need = Array.from(anyLow, (y) => Math.max(0, groundInfo.restLow - (y + lift)));
    const reach = Math.max(1, Math.round(0.15 * keys / Math.max(clip.duration, 1e-3)));   // ~0.15 s each side
    const held = need.map((_, i) => Math.max(...need.slice(Math.max(0, i - reach), i + reach + 1)));
    const eased = held.map((_, i) => {
      const part = held.slice(Math.max(0, i - reach), i + reach + 1);
      return part.reduce((a, b) => a + b, 0) / part.length;
    });
    if (Math.abs(lift) < 0.002 && Math.max(...eased) < 0.002) return clip;
    const delta = new THREE.Vector3();
    for (let i = 0; i < keys; i++) {
      delta.set(0, lift + Math.max(eased[i], need[i]), 0).applyQuaternion(groundInfo.parentQuatInv).divide(groundInfo.parentScale);
      track.values[i * 3] += delta.x; track.values[i * 3 + 1] += delta.y; track.values[i * 3 + 2] += delta.z;
    }
    return clip;
  }

  // A fetched clip document as a THREE.AnimationClip bound onto this character (the app's retargeting).
  function buildLibClip(data) {
    const THREE = window.THREE;
    const { restLocal, parentQuatInv, H } = pelvisInfo;
    const frames = Math.floor((data.hips || []).length / 3);
    if (!frames) return null;
    const fps = data.fps || 30;
    const times = new Float32Array(frames);
    for (let index = 0; index < frames; index++) times[index] = index / fps;
    const tracks = [];
    for (const [boneName, values] of Object.entries(data.bones || {})) {
      if (!sceneNodeNames.has(boneName)) continue;   // this character has no such bone: skip the track
      tracks.push(new THREE.QuaternionKeyframeTrack(`${boneName}.quaternion`, times, new Float32Array(values)));
    }
    if (sceneNodeNames.has('pelvis')) {
      const positions = new Float32Array(frames * 3);
      const offset = new THREE.Vector3();
      for (let index = 0; index < frames; index++) {
        offset.set(data.hips[index * 3], data.hips[index * 3 + 1], data.hips[index * 3 + 2])
          .multiplyScalar(H).applyQuaternion(parentQuatInv);
        positions[index * 3] = restLocal.x + offset.x;
        positions[index * 3 + 1] = restLocal.y + offset.y;
        positions[index * 3 + 2] = restLocal.z + offset.z;
      }
      tracks.push(new THREE.VectorKeyframeTrack('pelvis.position', times, positions));
    }
    if (!tracks.length) return null;
    return new THREE.AnimationClip(data.name || data.id, data.duration, tracks);
  }

  async function playLibClip(id) {
    if (destroyed || !mixer || !pelvisInfo) return;   // the rigged model is not ready yet
    let clip = libClipCache.get(id);
    if (!clip) {
      try {
        const response = await fetch(`/api/mixamo/${encodeURIComponent(id)}.json`);
        if (!response.ok) return;
        clip = groundClip(buildLibClip(await response.json()));
        if (!clip) return;
        libClipCache.set(id, clip);
      } catch (_) { return; }
    }
    if (destroyed) return;
    currentLibId = id;
    renderLibRows();
    playClip(clip, null);
  }

  function loadLibrary() {
    Shell.json('/api/mixamo/index').then((entries) => {
      if (destroyed) return;
      if (!Array.isArray(entries) || !entries.length) throw new Error('empty index');
      libEntries = entries;
      libLoaded = true;
      libTab.hidden = false;
      buildGroupChips();
      applyLibFilter();
    }).catch(() => {
      // No library on this box (no clips folder, the app is down): the Clips tab keeps working.
      libSection.hidden = true;
      libTab.hidden = true;
      if (!destroyed && clipsTab.getAttribute('aria-selected') !== 'true') activateTab(clipsTab);
    });
  }

  /* ---------- the character in frame, with its shadow and floor grid ---------- */

  function frameCharacter(THREE, box3) {
    const center = box3.getCenter(new THREE.Vector3());
    const size = box3.getSize(new THREE.Vector3());
    const distance = Math.max(size.y * 1.16, 0.5) / (2 * Math.tan(rad(FOV) / 2));
    controls.target.copy(center);
    camera.position.setFromSpherical(new THREE.Spherical(distance, rad(82), 0)).add(center);
    controls.minDistance = distance * 0.1;
    controls.maxDistance = distance * 3;
    camera.near = Math.max(distance / 100, 0.01);
    camera.far = distance * 10;
    camera.updateProjectionMatrix();
    characterHeight = size.y;
    const reach = size.y * 1.3;   // the shadow camera's half-size: a character with arms and legs flung out
    Object.assign(key.shadow.camera, { left: -reach, right: reach, top: reach, bottom: -reach,
                                       near: 0.01, far: size.y * 8 });
    key.shadow.camera.updateProjectionMatrix();
    key.target.position.copy(center);
    key.position.copy(center).addScaledVector(keyOffset, size.y);
    floor = new THREE.Mesh(new THREE.PlaneGeometry(size.y * 40, size.y * 40),
      new THREE.ShadowMaterial({ opacity: 0.32 }));
    floor.rotation.x = -Math.PI / 2;
    floor.position.set(center.x, box3.min.y + size.y * 0.001, center.z);
    floor.receiveShadow = true;
    scene.add(floor);
    grid = new THREE.GridHelper(Math.max(size.x, size.z) * 2 + size.y * 0.5, 20, 0x9aa5b1, 0x6e7a87);
    grid.material.transparent = true;
    grid.material.opacity = 0.8;
    grid.position.set(center.x, box3.min.y, center.z);
    scene.add(grid);
    applyView();
  }

  const rad = (degrees) => window.THREE.MathUtils.degToRad(degrees);

  let grid = null;
  // The colour the stage shows: the chosen background, else the panel's own stage colour.
  function stageColour() {
    return view.background || getComputedStyle(viewport).getPropertyValue('--stage').trim() || '#d6dce3';
  }
  function luminance(colour) {
    const probe = document.createElement('canvas').getContext('2d');
    probe.fillStyle = colour;
    const hex = probe.fillStyle;                     // the browser normalises any CSS colour to #rrggbb
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  }
  function applyView() {
    viewport.style.background = view.background || '';
    if (renderer) renderer.toneMappingExposure = view.light;
    if (grid) {
      // the grid takes the opposite brightness of the background: dark lines on a light stage, light on a dark one
      const dark = luminance(stageColour()) < 0.45;
      const lines = Array.isArray(grid.material) ? grid.material : [grid.material];
      const colour = new window.THREE.Color(dark ? 0xd8dde3 : 0x4a525c);
      for (const material of lines) { material.vertexColors = false; material.color = colour; material.needsUpdate = true; }
    }
    for (const button of swatches.children) {
      button.setAttribute('aria-checked', String(button.dataset.colour === (view.background || '')));
    }
    lightSlider.value = String(view.light);
  }
  function saveView() {
    try { localStorage.setItem(VIEW_KEY, JSON.stringify(view)); } catch (_) { /* private window */ }
  }
  lightSlider.addEventListener('input', () => { view.light = parseFloat(lightSlider.value); applyView(); saveView(); });
  swatches.addEventListener('click', (event) => {
    const button = event.target.closest('.animate-swatch');
    if (!button) return;
    view.background = button.dataset.colour || '';
    applyView(); saveView();
  });

  /* ---------- the T23 look (the shared Look row calls this) ---------- */

  function applyLook(look) {
    const THREE = window.THREE;
    const preset = Shell.LOOK_LIGHTS[look.preset] || Shell.LOOK_LIGHTS.studio;
    const bg = Shell.LOOK_BACKGROUNDS[look.background] || Shell.LOOK_BACKGROUNDS.grey;
    scene.environment = preset.env ? envTexture : null;
    key.intensity = preset.key; key.color.setHex(preset.keyColour);
    fill.intensity = preset.fill; fill.color.setHex(preset.fillColour);
    if (!rim && preset.rim) { rim = new THREE.DirectionalLight(0xffffff, 0); scene.add(rim); }
    if (rim) rim.intensity = preset.rim;
    if (!ambient && preset.ambient) { ambient = new THREE.AmbientLight(0xffffff, 0); scene.add(ambient); }
    if (ambient) ambient.intensity = preset.ambient;
    renderer.shadowMap.enabled = !!look.shadow;
    renderer.shadowMap.needsUpdate = true;   // toggling it re-compiles the shadow shaders
    key.castShadow = !!look.shadow;
    if (floor) floor.visible = !!look.shadow;
    if (grid) grid.visible = look.grid !== false;
    const axis = new THREE.Vector3(0, 1, 0);
    const a = THREE.MathUtils.degToRad(Number(look.angle) || 0);
    keyOffset = keyOffsetBase.clone().applyAxisAngle(axis, a);
    fillOffset = new THREE.Vector3(-0.9, 1.0, -0.9).applyAxisAngle(axis, a + Math.PI / 2);
    rimOffset = new THREE.Vector3(-1.0, 0.35, -1.5).applyAxisAngle(axis, a);
    if (loadedScene) Shell.lookApplyFilter(loadedScene, look.filter);
    viewport.style.background = bg.css;
  }

  /* ---------- transport wiring ---------- */

  function updatePlayButton() {
    playButton.textContent = paused ? 'Play' : 'Pause';
    playButton.setAttribute('aria-pressed', String(!paused));
  }
  playButton.addEventListener('click', () => {
    if (!currentAction) return;
    paused = !paused;
    updatePlayButton();
  });
  speedSelect.addEventListener('change', () => { if (mixer) mixer.timeScale = parseFloat(speedSelect.value); });
  filter.addEventListener('input', () => {
    const query = filter.value.trim().toLowerCase();
    for (const button of clipButtons) {
      button.hidden = query !== '' && !String(button.dataset.name).toLowerCase().includes(query);
    }
  });
  scrub.addEventListener('pointerdown', () => { scrubbing = true; });
  scrub.addEventListener('pointerup', () => { scrubbing = false; });
  scrub.addEventListener('input', () => {
    if (!currentAction) return;
    currentAction.time = parseFloat(scrub.value);
    currentAction.paused = false;
    mixer.update(0);   // apply the pose at the scrubbed time even while paused
  });
  libFilter.addEventListener('input', applyLibFilter);
  libList.addEventListener('scroll', () => { if (!destroyed) renderLibRows(); }, { passive: true });
  // A row plays its clip; its checkbox only joins the export set.
  libRows.addEventListener('click', (event) => {
    const target = event.target;
    if (!target || !target.closest) return;
    if (target.closest('.animate-lib-check')) return;   // the change handler below does the selection
    const row = target.closest('[data-libid]');
    if (row) playLibClip(row.dataset.libid);
  });
  libRows.addEventListener('change', (event) => {
    const box = event.target;
    if (!box || !box.classList || !box.classList.contains('animate-lib-check')) return;
    const id = box.dataset.libid;
    if (box.checked) {
      if (selectedLibIds.has(id)) return;
      if (selectedLibIds.size >= MAX_EXPORT) {
        box.checked = false;
        setLibStatus(`You can export up to ${MAX_EXPORT} clips.`, true);
        return;
      }
      selectedLibIds.add(id);
    } else {
      selectedLibIds.delete(id);
    }
    setLibStatus('');
    updateDownloadButton();
  });
  libRows.addEventListener('keydown', (event) => {
    const target = event.target;
    if (target.classList && target.classList.contains('animate-lib-check')) return;
    if ((event.key === 'Enter' || event.key === ' ') && target.dataset && target.dataset.libid) {
      event.preventDefault();
      playLibClip(target.dataset.libid);
    }
  });
  downloadBtn.addEventListener('click', exportClips);

  /* ---------- the render loop ---------- */

  let clock = null, loop = null;

  function spin() {
    const THREE = window.THREE;
    const delta = Math.min(clock.getDelta(), 0.1);
    if (mixer && !paused) mixer.update(delta);
    if (follow) {   // keep the key light (and its shadow area) on the character
      follow.getWorldPosition(followAt);
      followAt.y = key.target.position.y;
      key.target.position.copy(followAt);
      key.position.copy(followAt).addScaledVector(keyOffset, characterHeight);
      fill.position.copy(followAt).addScaledVector(fillOffset, characterHeight);
      if (rim) rim.position.copy(followAt).addScaledVector(rimOffset, characterHeight);
    }
    if (currentAction && !scrubbing) {
      scrub.value = String(currentAction.time);
      timeReadout.textContent = `${currentAction.time.toFixed(2)} / ${currentClip.duration.toFixed(2)} s`;
    }
    controls.update();
    renderer.render(scene, camera);
  }

  function resize() {
    if (!renderer) return;
    const width = viewport.clientWidth, height = viewport.clientHeight;
    if (!width || !height) return;
    renderer.setSize(width, height);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  }

  /* ---------- build the scene, then load the model and the library ---------- */

  function build() {
    const THREE = window.THREE;
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.outputEncoding = THREE.sRGBEncoding;
    renderer.toneMapping = THREE.LinearToneMapping;   // so the Light slider (exposure) scales every light at once
    renderer.toneMappingExposure = view.light;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    viewport.append(renderer.domElement);
    scene = new THREE.Scene();
    pmrem = new THREE.PMREMGenerator(renderer);
    scene.environment = pmrem.fromScene(new THREE.RoomEnvironment(), 0.04).texture;
    envTexture = scene.environment;   // T23: presets that keep the room reflections need it back
    camera = new THREE.PerspectiveCamera(FOV, 1, 0.01, 100);
    controls = new THREE.OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.update();
    // A key light from above front-right casting the character's shadow, and a soft fill from behind-left.
    keyOffset = new THREE.Vector3(0.9, 2.2, 1.3);   // in character heights, from the hips
    keyOffsetBase = keyOffset.clone();
    fillOffset = new THREE.Vector3(-0.9, 1.0, -0.9);
    rimOffset = new THREE.Vector3(-1.0, 0.35, -1.5);
    followAt = new THREE.Vector3();
    key = new THREE.DirectionalLight(0xffffff, 1.5);
    key.castShadow = true;
    key.shadow.mapSize.set(2048, 2048);
    key.shadow.bias = -0.0004;
    key.shadow.normalBias = 0.02;
    key.shadow.radius = 3;
    fill = new THREE.DirectionalLight(0xffffff, 0.35);
    fill.position.set(-3, 2, -2.5);
    scene.add(key, key.target, fill);
    resizeObserver = new ResizeObserver(resize);
    resizeObserver.observe(viewport);
    libResizeObserver = new ResizeObserver(() => { if (libLoaded && !destroyed) renderLibRows(); });
    libResizeObserver.observe(libList);
    resize();
    clock = new THREE.Clock();
    renderer.setAnimationLoop(spin);
  }

  Shell.loadThree().then(() => {
    if (destroyed) return;
    try {
      build();
    } catch (error) {
      status.classList.add('animate-status-error');
      status.textContent = `This browser could not start WebGL, which the animation view needs (${error.message || error}).`;
      return;
    }
    loadLibrary();
    const THREE = window.THREE;
    new THREE.GLTFLoader().loadAsync(`/files/${encodeURIComponent(asset.id)}`).then((gltf) => {
      if (destroyed) return;
      // casts its shadow on the floor, takes none itself: self-shadowing on a skinned mesh left black patches
      gltf.scene.traverse((node) => { if (node.isMesh) { node.castShadow = true; node.receiveShadow = false; } });
      scene.add(gltf.scene);
      bonesHelper = new THREE.SkeletonHelper(gltf.scene);   // "Show bones": the skeleton over the model
      bonesHelper.visible = bonesToggle.checked;
      scene.add(bonesHelper);
      frameCharacter(THREE, new THREE.Box3().setFromObject(gltf.scene));
      loadedScene = gltf.scene;
      sceneReady = true;
      if (panelLook) applyLook(panelLook);   // the Preview's look queued at mount lands now
      mixer = new THREE.AnimationMixer(gltf.scene);
      mixer.timeScale = parseFloat(speedSelect.value);
      // The pelvis rest transform + node names, so library clips can drive root motion at this character's scale.
      gltf.scene.updateMatrixWorld(true);
      sceneNodeNames = new Set();
      let pelvisNode = null;
      gltf.scene.traverse((node) => {
        if (!node.name) return;
        sceneNodeNames.add(node.name);
        if (node.name === 'pelvis' && !pelvisNode) pelvisNode = node;
      });
      follow = pelvisNode || gltf.scene;
      if (pelvisNode) {
        const bounds = new THREE.Box3().setFromObject(gltf.scene);
        const pelvisWorldY = pelvisNode.getWorldPosition(new THREE.Vector3()).y;
        const parentQuat = pelvisNode.parent
          ? pelvisNode.parent.getWorldQuaternion(new THREE.Quaternion()) : new THREE.Quaternion(0, 0, 0, 1);
        pelvisInfo = { restLocal: pelvisNode.position.clone(), parentQuatInv: parentQuat.clone().invert(),
                       H: Math.max(0.05, pelvisWorldY - bounds.min.y) };
        // rest height of the feet, for groundClip
        const feet = ['foot_l', 'foot_r', 'ball_l', 'ball_r', 'ball_leaf_l', 'ball_leaf_r'].map((n) => gltf.scene.getObjectByName(n)).filter(Boolean);
        if (feet.length) {
          const p = new THREE.Vector3();
          const contacts = ['hand_l', 'hand_r', 'middle_04_leaf_l', 'middle_04_leaf_r', 'index_04_leaf_l', 'index_04_leaf_r',
                            'head_leaf'].map((n) => gltf.scene.getObjectByName(n)).filter(Boolean);
          groundInfo = { model: gltf.scene, feet, contacts, restLow: Math.min(...feet.map((f) => f.getWorldPosition(p).y)),
                         parentQuatInv: (pelvisNode.parent ? pelvisNode.parent.getWorldQuaternion(new THREE.Quaternion()) : new THREE.Quaternion()).invert(),
                         parentScale: pelvisNode.parent ? pelvisNode.parent.getWorldScale(new THREE.Vector3()) : new THREE.Vector3(1, 1, 1) };
        }
      }
      addClipButtons(gltf.animations);
      if (gltf.animations.length) {
        playClip(gltf.animations[0], clipButtons[1]);   // [0] is "No animation"
        playButton.disabled = false;
        status.hidden = true;
      } else {
        status.textContent = 'The model loaded, but this file has no animations to play.';
      }
    }).catch((error) => {
      if (destroyed) return;
      status.classList.add('animate-status-error');
      status.textContent = `The rigged model could not be loaded: ${error.message || error}`;
    });
  }).catch((error) => {
    if (destroyed) return;
    status.classList.add('animate-status-error');
    status.textContent = `No animation view here: ${error.message}`;
  });

  /* ---------- the T23 look surface (mirrors the plain viewer's, see web/view3d.js) ---------- */

  box.setLook = function (look) {
    panelLook = { ...look };
    if (sceneReady && !destroyed) applyLook(panelLook);
  };
  box.snapshot = function () {
    if (destroyed || !renderer || !scene) return null;
    renderer.render(scene, camera);   // read the canvas in the frame that just rendered
    return renderer.domElement.toDataURL('image/png');
  };
  box.lookProbe = function () {
    return Shell.lookProbe(loadedScene);
  };

  /* ---------- teardown ---------- */

  box.destroy = function () {
    if (destroyed) return;
    destroyed = true;
    if (exportStop) { exportStop(); exportStop = null; }
    if (renderer) renderer.setAnimationLoop(null);
    if (resizeObserver) resizeObserver.disconnect();
    if (libResizeObserver) libResizeObserver.disconnect();
    if (controls) controls.dispose();
    if (mixer) mixer.stopAllAction();
    if (scene) {
      scene.traverse((object) => {
        if (object.geometry) object.geometry.dispose();
        const materials = object.material ? (Array.isArray(object.material) ? object.material : [object.material]) : [];
        for (const material of materials) {
          for (const value of Object.values(material)) if (value && value.isTexture) value.dispose();
          material.dispose();
        }
      });
      scene.clear();
    }
    if (pmrem) pmrem.dispose();
    if (renderer) {
      renderer.dispose();
      renderer.domElement.remove();
    }
    root.remove();
    if (Shell.freeViewer) Shell.freeViewer(box);
  };
  // What the clip is playing right now, in seconds — the tests read the mixer through this.
  box.animateTime = () => (currentAction ? currentAction.time : null);
  Shell.lastAnimate = box;
  if (Shell.liveViewer) Shell.liveViewer(box);
  return box;
};

})();
