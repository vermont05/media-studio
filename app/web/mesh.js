/* The Mesh tab page (T19): the five-step stepper for the open creation, then the Collection of
   Outputs — one card per creation (a T17 lineage group), newest first.
   Step state is derived, not stored: /api/groups/<root> answers it from the group's assets and its
   running jobs (studio/lineage.py step_state), so this page keeps only the answers for the step being
   worked on (analysis, humanoid, the picked offer, the rig points) as session state.
   Jobs run inside their step: pressing Next opens the next step straight into its working state, and
   leaving and coming back shows the job still running. Backends: the characters module's actions
   (analyze / redraw / from_sheet / autorig / rig_markers) and the image module's generate.
   T21: the picture read is one answer ("Autodetect"), not a gate — step 2 is answered, offered and
   pressable while it runs, its result fills only answers nobody gave, a failed job shows its error with
   Retry in its own step, and a redraw / Make 3D started early reads the picture inside its own job.
   T22: clicking a card opens the creation's Preview (its current model — the rigged player, or the big
   viewer) in place of the stepper, at its own hash #m/mesh/preview/<root>; the flow opens only from the
   Preview's Edit. Done / Finish land on this Preview too.
   See Shell.stepper in shell.js + MODULE_API.md for the component this page feeds. */
(function () {
'use strict';

const UPLOAD_TAG = 'character-mesh';     // the tag an uploaded .GLB gets (the same one the old panel used)
const FACINGS = [['0', 'front'], ['90', 'turned 90°'], ['180', 'facing away (180°)'], ['270', 'turned 270°']];
const YAW = 40;                          // the angle the turnaround app draws a ¾ view at (server-owned)
const TITLES = ['Start', 'Picture', 'Model', 'Rig', 'Animate'];
const ONES = ['A picture, a description, or a .GLB.',
              'Read the picture, redraw it if you want.',
              'See the model; rig it or finish.',
              'Automatic rig, or place the points.',
              'Play the clips, export, done.'];
const VIEW_LABELS = [['front', 'Front'], ['left', 'Side (left)'], ['right', 'Side (right)'], ['back', 'Back'], ['skip', 'Not used']];
const START_KINDS = [['front', 'one front picture'], ['threequarter', 'a ¾ view'], ['sheet', 'a turnaround sheet (front, side, back, side)']];
const MARKERS8 = ['chin', 'groin', 'LeftElbow', 'RightElbow', 'LeftWrist', 'RightWrist', 'LeftKnee', 'RightKnee'];
const MARKER_LABELS = { chin: 'Chin', groin: 'Groin', LeftElbow: 'L elbow', RightElbow: 'R elbow',
                        LeftWrist: 'L wrist', RightWrist: 'R wrist', LeftKnee: 'L knee', RightKnee: 'R knee' };
const MARKER_MIRROR = { LeftElbow: 'RightElbow', RightElbow: 'LeftElbow', LeftWrist: 'RightWrist',
                        RightWrist: 'LeftWrist', LeftKnee: 'RightKnee', RightKnee: 'LeftKnee' };
const MARKER_LINES = [['chin', 'groin'], ['LeftElbow', 'LeftWrist'], ['RightElbow', 'RightWrist'],
                      ['groin', 'LeftKnee'], ['groin', 'RightKnee']];
const MARKER_COLORS = { chin: '#e6194b', groin: '#911eb4' };
const MARKER_SIDE = (key) => (key.startsWith('Left') ? '#3cb44b' : '#4363d8');
// Where a running job shows inside the stepper (the same table the server's derivation uses).
const JOB_STEP = { generate: 2, analyze: 2, redraw: 2, from_sheet: 3, after_pose_review: 3,
                   from_image: 3, from_views: 3, retexture: 3, autorig: 5, rig_markers: 5, export_clips: 5 };

// The bare character description inside an idea: a pasted prompt (Copy prompt on an earlier picture, or a prompt
// another tool wrote) can carry our own template and its own view/layout words — "a character turnaround sheet …
// shown four times", "Seen from a three-quarter view", "Plain white background". Left in, they fight the view picked
// here (a 3/4 request came out as a turnaround) and stack up a little more every round. Removed, the picked view wins.
const LAYOUT_WORDS = /(?:,|\.|;|\s--|\s—)?\s*(?:a\s+|the\s+)?(?:character\s+(?:turnaround\s+|reference\s+)?sheet|turnaround\s+sheet|reference\s+sheet)\b|\bshown\s+(?:four|three|two|4|3|2)\s+times\b|\bside\s+by\s+side\b|\bseen\s+(?:straight\s+)?from\s+(?:the\s+front|a\s+three-quarter|the\s+side|the\s+back)|\bfrom\s+the\s+side\s+in\s+strict\s+profile|\bclean,\s+well-lit\s+illustration|\bplain\s+white\s+background/i;
function bareIdea(idea) {
  let text = String(idea || '').trim();
  for (let i = 0; i < 5; i++) {   // our own prefixes, however many times a pasted prompt was wrapped
    const next = text.replace(/^\s*(?:a\s+single\s+full-body\s+character\s+design|a\s+character\s+turnaround\s+sheet:\s+the\s+same\s+single\s+full-body\s+character(?:\s+design)?)\s*[:,]\s*/i, '');
    if (next === text) break;
    text = next;
  }
  const cut = text.search(LAYOUT_WORDS);
  if (cut > 0) text = text.slice(0, cut);
  return text.replace(/[\s,.;:—-]+$/, '').trim() || String(idea || '').trim();
}

// The prompt templates for starting pictures (the image module's generate does the drawing; T16's wizard words).
function starter(kind, rawIdea) {
  const idea = bareIdea(rawIdea);
  const body = {
    front: `A single full-body character design: ${idea}. Seen straight from the front, standing, the whole body from head to feet with nothing cut off.`,
    threequarter: `A single full-body character design: ${idea}. Seen from a three-quarter view — the front of the body and one of its sides at the same time — standing, the whole body from head to feet with nothing cut off.`,
    sheet: `A character turnaround sheet: the same single full-body character design, ${idea}, shown four times in a row side by side — from the front, from the side in strict profile, from the back, and from the other side. All four figures exactly the same height, the soles of their feet on one line, the figures not touching.`,
  }[kind] || '';
  return `${body} Clean, well-lit illustration with clear colours. Plain white background, no shadows, no text.`;
}

Shell.registerTab('mesh', function (view, group) {
  const api = Shell.makeApi('characters', Shell.moduleById('characters'));
  const submit = (action, body, inputs) => api.submit(action, body || {}, inputs || []);

  /* ---------- the page ---------- */

  const statusLine = Shell.el('span', { class: 'mono-sm muted' });
  const newBtn = Shell.el('button', { type: 'button', text: '+ New', title: 'Start an empty creation' });
  const stepperBox = Shell.el('div');
  const grid = Shell.el('div', { class: 'card-grid mesh-grid' });
  /* T22 — the Preview: clicking a card shows the creation's current model here, in place of the stepper
     (same page area, its own hash #m/mesh/preview/<root>). The flow opens only from the header's Edit.
     The 3D body is the shared Shell.preview3d (shell.js / MODULE_API.md), as in the Library's asset view. */
  const previewTitle = Shell.el('b', { class: 'mesh-preview-title', text: 'Preview' });
  const previewBody = Shell.el('div', { class: 'mesh-preview-body' });
  const previewBox = Shell.el('div', { class: 'mesh-preview', hidden: true },
    Shell.el('div', { class: 'row mesh-preview-head' }, previewTitle, Shell.el('span', { style: 'flex:1' })),
    previewBody);
  let previewViewer = null;               // the open Preview's WebGL box (Shell.preview3d's body)
  const node = Shell.el('div', { class: 'view mesh-page' },
    Shell.el('div', { class: 'row' },
      Shell.el('span', { class: 'label', text: 'Make a model' }), statusLine,
      Shell.el('span', { style: 'flex:1' }), newBtn),
    previewBox,
    stepperBox,
    Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Collection of Outputs' }),
      Shell.el('span', { class: 'mono-sm muted', text: 'one card per creation' })),
    grid);
  const stepper = Shell.stepper(stepperBox);

  /* ---------- state: the open creation (session only; the steps themselves come from the server) ---------- */

  let creation = emptyCreation();
  let openStep = 0;                       // 0-based index of the open step
  const liveJobs = {};                    // job id -> its latest row, from the tray's poll
  const watchOffs = new Map();            // job id -> its watchJob unsubscribe
  const inflight = new Set();             // jobs pressed in this page, not landed in the derivation yet
  let markerCache = null;                 // the Place points front view (the editor redraws from it, no refetch)
  let glbFile = null;                     // step 1: a .GLB picked in the file box, not uploaded yet (reveals the facing row)
  const byCreated = (a, b) => (a.created || 0) - (b.created || 0) || String(a.id).localeCompare(String(b.id));
  const isActive = (job) => ['queued', 'running', 'waiting', 'reviewed'].includes(job.status);

  function emptyCreation() {
    return { root: null, assets: [], derived: null,           // derived: the server's step_state answer
             analysis: null, analysisPicture: null, analysisJob: null, analysisError: null, analysisStart: 0,
             kind: null, kindSet: false, startKind: null,    // step 2's "What is this picture?" (T21; null = Autodetect)
             humanoid: null, apose: null, pick: null, pickTarget: null,   // step 2's answers (none pre-selected)
             name: '', keep: '', texture: 'native', hands: null, startDraft: '',
             rigMode: null, face: 0, uploaded: false,        // step 4's tile / the upload's facing
             finished: false, pendingJob: null, markers: null,
             turnStamp: '' };              // cache-buster after this page turns the model's file
  }
  const images = () => creation.assets.filter((a) => a.kind === 'image').sort(byCreated);
  const meshes = () => creation.assets.filter((a) => a.kind === 'mesh').sort(byCreated);
  const rigs = () => meshes().filter((a) => (a.meta || {}).rigged);
  const currentPicture = () => (images()[images().length - 1] || null);
  /* The current model is the newest mesh that is not a draft (studio/lineage.py step_state uses the same rule):
     "Make current" on an unrigged version drafts the rigged one, and the page must then show the unrigged model. */
  const liveMeshes = () => { const all = meshes(); const live = all.filter((a) => !(a.meta || {}).draft); return live.length ? live : all; };
  const currentMesh = () => (liveMeshes()[liveMeshes().length - 1] || null);
  const currentRig = () => (liveMeshes().filter((a) => (a.meta || {}).rigged).pop() || null);
  const meshIds = () => new Set(meshes().map((a) => a.id));
  /* The model a rig job takes: the textured model the current rig was made from (so "Place rig markers" on a
     rigged creation re-rigs that same model), else the newest unrigged textured model — never the bare "Shape". */
  const rigTarget = () => {
    const rig = currentRig();
    const byId = (id) => creation.assets.find((a) => a.id === id);
    if (rig) {
      const parent = (rig.parents || []).map(byId).find((a) => a && a.kind === 'mesh' && !(a.meta || {}).rigged);
      if (parent) return parent;
    }
    const unrigged = meshes().filter((a) => !(a.meta || {}).rigged && String((a.meta || {}).label || '').toLowerCase() !== 'shape');
    const live = unrigged.filter((a) => !(a.meta || {}).draft);
    return (live.length ? live : unrigged).pop() || null;
  };   // the model a rig job takes

  function setTransientFrom(params) {
    if (params.name) creation.name = String(params.name);
    if (params.keep) creation.keep = String(params.keep);
    if (params.texture) creation.texture = params.texture === 'supratex' ? 'supratex' : 'native';
    if (params.humanoid === true || params.humanoid === false) creation.humanoid = params.humanoid;
    if (params.target) creation.pick = params.target;   // a redraw's Reuse lands on its offer
  }

  /* ---------- opening a creation ---------- */

  async function loadGroup(root, opts = {}) {
    let data;
    try { data = await Shell.json(`/api/groups/${encodeURIComponent(root)}`); }
    catch (error) { Shell.toast(error.message, 'error'); return; }
    const keep = opts.keepOpen && creation && creation.root === root ? creation : null;
    const knownKind = (creation && creation.startKind) || null;   // step 1 drew a picture of a known kind (T21)
    const carry = {};
    if (keep) {   // the answers for the step being worked on survive a refresh; the steps come from the server
      for (const key of ['analysis', 'analysisPicture', 'analysisJob', 'analysisError', 'kind', 'kindSet', 'startKind',
                         'humanoid', 'apose', 'pick', 'pickTarget',
                         'name', 'keep', 'texture', 'hands', 'rigMode', 'face', 'uploaded', 'finished', 'markers',
                         'turnStamp']) {
        carry[key] = keep[key];
      }
    }
    creation = Object.assign(emptyCreation(), carry, {
      root, assets: data.assets.map((item) => item.asset), derived: data.steps });
    console.log(`T22: derived ${root}: ${(data.steps.steps || []).map((s) => `${s.i}:${s.state}`).join(' ')} badge=${data.card?.badge}`);
    if (creation.humanoid === null && data.steps.humanoid !== null) creation.humanoid = data.steps.humanoid;
    if (knownKind && !creation.kind) {   // step 1 drew a picture of a known kind: that is its answer (T21)
      creation.kind = knownKind;
      creation.kindSet = true;
    }
    if (!opts.keepOpen) openStep = (data.steps.open || 1) - 1;
    if (data.steps.busy) {
      watchJob(data.steps.busy.job, jobLanded);
      Shell.json(`/api/jobs/${encodeURIComponent(data.steps.busy.job)}`)
        .then((d) => {
          liveJobs[d.job.id] = d.job;
          if (d.job.action === 'analyze' && isActive(d.job)) {   // a read this page did not press (a reload) — keep counting it
            creation.analysisJob = d.job.id;
            creation.analysisStart = Number(d.job.created) || (Date.now() / 1000);
          }
          renderStepper();
        }).catch(() => {});
    }
    renderStepper();
  }

  function newCreation() {
    stopDetect();
    for (const off of watchOffs.values()) { try { off(); } catch (_) {} }
    watchOffs.clear();
    /* + New is an empty creation: the jobs of the creation you left belong to that one, not to this.
       (Their runs keep going in the tray; opening that creation again re-attaches them from the server.) */
    inflight.clear();
    for (const id of Object.keys(liveJobs)) delete liveJobs[id];
    creation = emptyCreation();
    openStep = 0;
    markerCache = null;
    glbFile = null;
    Shell.pendingPreview = null;   // + New is the flow on a fresh creation, not a preview (T22)
    showCollection();
    renderStepper();
  }

  /* ---------- opening a creation's Preview (T22) ----------
     The rule (DESIGN.md): clicking a result opens its preview; the flow opens only from Edit.
     The current model is the newest mesh that is not a draft — the same rule liveMeshes() and the
     server's step_state use — so a creation whose rigged version is a draft previews the unrigged one. */

  const cardTarget = (card) => card.group || (card.asset && card.asset.id) || null;
  const openCard = (card) => {
    const root = cardTarget(card);
    if (!root) return;
    const hash = `#m/mesh/preview/${encodeURIComponent(root)}`;
    if (location.hash === hash) { openPreview(root); return; }   // same creation: redraw the Preview in place
    location.hash = hash;                                         // the hashchange remounts with the Preview
  };

  function destroyPreview() {
    if (previewViewer) {
      const box = previewViewer;
      previewViewer = null;
      try { box.destroy(); } catch (_) { /* already handed back */ }
    }
  }

  function showCollection() {
    destroyPreview();          // the flow/collection is showing: the Preview's renderer goes back
    previewBox.hidden = true;
    stepperBox.hidden = false;
  }

  async function openPreview(root) {
    let data;
    try { data = await Shell.json(`/api/groups/${encodeURIComponent(root)}`); }
    catch (error) { Shell.toast(error.message, 'error'); showCollection(); return; }
    const card = data.card || {};
    const assets = data.assets.map((item) => item.asset);
    const live = assets.filter((a) => a.kind === 'mesh' && !(a.meta || {}).draft).sort(byCreated);
    const current = live[live.length - 1] || null;
    const rigged = !!(current && (current.meta || {}).rigged);
    const humanoid = card.humanoid === true;
    previewTitle.textContent = cardName(card);
    const head = previewBox.firstChild;
    const qaReport = current ? await Shell.qaReport(current) : null;   // no report: the line is simply not there
    /* append()/replaceChildren() stringify a null argument as the text "null" (WebIDL): the optional
       Rig it button goes through the filter, same as the card rows. */
    head.replaceChildren(...[
      previewTitle,
      Shell.el('span', { class: 'chip kind', text: card.badge || (rigged ? 'Rigged character' : 'Static mesh') }),
      Shell.el('span', { class: 'mono-sm muted',
        text: `${Shell.timeAgo((Date.now() / 1000) - (current ? Number(current.created) : 0))} old` }),
      Shell.qaBadge(qaReport),
      Shell.el('span', { style: 'flex:1' }),
      humanoid && current && !rigged
        ? Shell.el('button', { type: 'button', text: 'Rig it',
            title: 'Open the flow at the Rig step',
            onclick: () => { showCollection(); loadGroup(root).then(() => { openStep = 3; renderStepper(); }); } })
        : null,
      Shell.el('button', { type: 'button', class: 'primary', text: 'Edit',
        title: 'Open the flow at this creation’s furthest step',
        onclick: () => { showCollection(); loadGroup(root); } }),
      Shell.el('button', { type: 'button', text: 'Close', title: 'Back to the collection',
        onclick: () => { location.hash = '#m/mesh'; } }),
    ].filter(Boolean));
    destroyPreview();
    previewBody.replaceChildren(Shell.el('p', { class: 'muted', text: 'Loading the preview…' }));
    previewBox.hidden = false;
    stepperBox.hidden = true;            // the Preview takes the stepper's page area
    if (!current) {
      previewBody.replaceChildren(Shell.el('p', { class: 'muted',
        text: 'This creation has no model yet — Edit to keep making it.' }));
      return;
    }
    previewViewer = Shell.preview3d(previewBody, current);   // rigged → the player; else the orbit viewer
  }

  /* ---------- jobs (the tray's 2 s poll drives these) ---------- */

  function watchJob(id, onDone) {
    if (watchOffs.has(id)) return;
    const off = Shell.watchJob(id, (job) => {
      liveJobs[job.id] = job;
      const over = ['done', 'failed', 'cancelled'].includes(job.status);
      renderStepper();
      if (over && onDone) { watchOffs.delete(id); off(); inflight.delete(id); onDone(job); }
    });
    watchOffs.set(id, off);
  }

  function jobLanded(job) {
    if (job.status !== 'done') { statusLine.textContent = (job.error || job.status || ''); return; }
    if (job.action === 'analyze') { recordAnalysis(job); stopDetect(); }   // a read this page re-attached (a reload)
    loadCollection();   // a landing brought assets: the Collection cards redraw with them (badge, age, stop)
    refresh();
  }

  async function refresh() {
    if (creation.root) { await loadGroup(creation.root, { keepOpen: true }); return; }
    const job = liveJobs[creation.pendingJob] || {};
    const first = (job.outputs || [])[0];
    if (!first) return;
    let asset = null;
    try { asset = (await Shell.json(`/api/assets/${encodeURIComponent(first)}`)).asset; } catch (_) { /* gone */ }
    if (!asset) return;
    const knownKind = creation.startKind;   // step 1 drew a picture of a known kind: it crosses the creation's first load
    await loadGroup((asset.meta || {}).group || first, { keepOpen: true });
    if (knownKind && !creation.kind) creation.startKind = knownKind;
  }

  /* ---------- step helpers ---------- */

  function currentJob() {
    const busy = creation.derived && creation.derived.busy;
    if (busy && liveJobs[busy.job]) return liveJobs[busy.job];
    for (const id of inflight) {                     // a job pressed here, whose refresh has not landed yet
      const job = liveJobs[id];
      if (job && isActive(job)) return job;
    }
    const job = liveJobs[creation.pendingJob];
    return job && isActive(job) ? job : null;
  }
  function currentJobIndex() {
    const job = currentJob();
    if (!job) return -1;
    const busy = creation.derived && creation.derived.busy;
    if (busy && busy.job === job.id) return busy.step - 1;
    return (JOB_STEP[job.action] || 3) - 1;
  }
  function openIndex() {
    const busy = currentJobIndex();
    if (busy >= 0) return busy;                      // Next opens the next step in its working state
    if (creation.finished) return -1;
    return Math.max(0, Math.min(4, openStep));
  }
  /* "What is this picture?" (T21): the user's own answer always wins; the background autodetect
     (the analyze job) fills only answers that are still unset, so the step never waits on it. */
  const KIND_TILES = [['one', 'One figure', 'One character, seen once — Pixal3D builds the model from the picture'],
                      ['sheet', 'A sheet of views', 'One character shown several times on one picture — the multi-view renderer joins the views'],
                      ['quarter', 'A ¾ view', 'One picture showing the front and one side at the same time'],
                      ['auto', 'Autodetect', 'Let the app read the picture: it fills only the answers you have not given']];
  const KIND_NAMES = { one: 'one figure', sheet: 'a sheet of views', quarter: 'a ¾ view' };
  const metaQuarter = () => {
    const picture = currentPicture();
    return !!(picture && (picture.meta || {}).view === 'threequarter');
  };
  const autoKind = () => {
    const answer = creation.analysis;
    if (!answer) return null;
    if (metaQuarter()) return 'quarter';
    return answer.count > 1 ? 'sheet' : 'one';
  };
  const kindAnswer = () => creation.kind || autoKind();
  const isSheet = () => kindAnswer() === 'sheet';
  const isQuarter = () => kindAnswer() === 'quarter';
  const engineLine = () => (isSheet() && !isQuarter() ? 'Hunyuan MV' : 'Pixal3D');
  function effectiveHumanoid() { return creation.humanoid; }

  /* A job that ended failed inside a step shows its error and a Retry there (Shell.stepper draws the line),
     so a step never spins on a job that is never coming back. Retry re-presses the step's own job. */
  const JOB_RETRY = {
    analyze: () => { const picture = currentPicture(); creation.analysisError = null; if (picture) startAnalysis(picture); },
    redraw: () => startRedraw(),
    from_sheet: () => startMake3D(),
    generate: () => startDescription(),
    autorig: () => startRig(),
    rig_markers: () => startRig(),
  };
  function failedJob(index) {   // this step's newest job that failed (the read reports itself, in its own line)
    if (index < 0) return null;
    let best = null;
    for (const id of Object.keys(liveJobs)) {
      const job = liveJobs[id];
      if (job.status !== 'failed' || job.action === 'analyze') continue;
      if ((JOB_STEP[job.action] || 3) - 1 !== index) continue;
      if (!best || Number(job.created) >= Number(best.created)) best = job;
    }
    return best;
  }

  /* ---------- the five steps: content builders (the stepper shows one open step) ---------- */

  function tile(label, title, picked, onclick) {
    return Shell.el('button', { type: 'button', class: 'tile', text: label, title,
                                'aria-pressed': String(!!picked), onclick });
  }

  function versionsStrip(list, note) {
    if (list.length < 2) return document.createDocumentFragment();   // replaceChildren stringifies a null as "null"
    const row = Shell.el('div', { class: 'row mesh-versions' },
      Shell.el('span', { class: 'label', text: note }));
    for (const asset of [...list].reverse()) {
      const tile = Shell.thumb(asset, () => Shell.lightbox([asset], 0));
      tile.title = `${Shell.assetName(asset)} · ${Shell.timeAgo((Date.now() / 1000) - (asset.created || 0))} old`;
      row.append(tile);
    }
    return row;
  }

  function buildStart(host) {
    const promptIn = Shell.el('textarea', { rows: '3', maxlength: '400', style: 'flex:1',
      value: creation.startDraft,
      placeholder: 'a young cartographer with a compass tattoo and a paper hat' });
    const kindSel = Shell.el('select', { title: 'The starting picture' },
      ...START_KINDS.map(([value, label]) => Shell.el('option', { value, text: label })));
    const fileIn = Shell.el('input', { type: 'file', accept: 'image/*', class: 'mesh-picture-input', hidden: true,
      onchange: () => { const file = (fileIn.files || [])[0]; if (file) takePicture(file); } });
    const faceSel = Shell.el('select', { title: 'It is facing', onchange: (e) => { creation.face = Number(e.target.value) || 0; } },
      ...FACINGS.map(([value, label]) => Shell.el('option', { value, text: label })));
    const glbIn = Shell.el('input', { type: 'file', accept: '.glb', class: 'mesh-upload', hidden: true,
      onchange: () => {
        /* Picking the file only reveals the facing row — "It is facing" shows once a GLB has been chosen,
           not before. "Use it" uploads with the facing you picked. */
        const file = (glbIn.files || [])[0];
        if (!file) return;
        glbFile = file;
        renderStepper();
      } });
    const drop = Shell.el('div', { class: 'mesh-drop', title: 'Drop a picture here, paste one, or upload it' },
      Shell.el('span', { text: 'Drop a picture here, paste one, or ' }), fileIn,
      Shell.el('button', { type: 'button', text: 'upload it', onclick: () => { fileIn.value = ''; fileIn.click(); } }));
    drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over'); });
    drop.addEventListener('dragleave', () => drop.classList.remove('over'));
    drop.addEventListener('drop', (e) => {
      /* Always claim the drop: a file this row can't use (a .glb) must not bubble to the box-wide drop handler. */
      e.preventDefault(); e.stopPropagation(); drop.classList.remove('over');
      const file = [...(e.dataTransfer.files || [])].find((f) => f.type.startsWith('image/'));
      if (file) takePicture(file);
    });
    host.replaceChildren(
      Shell.el('div', { class: 'row' },
        promptIn,
        Shell.el('button', { type: 'button', text: 'Recent inputs', title: 'A picture you made before',
                             onclick: () => recentInputs() })),
      Shell.el('div', { class: 'row wiz-row' }, Shell.el('span', { class: 'label', text: 'Picture' }), kindSel),
      drop,
      Shell.el('div', { class: 'row' },
        Shell.el('button', { type: 'button', class: 'link', text: 'Have a .GLB?', title: 'Skip to the Model step with your model',
                             onclick: () => { glbIn.value = ''; glbIn.click(); } }),
        glbIn,
        glbFile ? Shell.el('span', { class: 'mono-sm muted', text: glbFile.name }) : null,
        glbFile ? Shell.el('span', { class: 'label', text: 'It is facing' }) : null,
        glbFile ? faceSel : null,
        glbFile ? Shell.el('button', { type: 'button', text: 'Use it', title: 'Upload this .GLB and open the Model step',
                                       onclick: () => takeGlb(glbFile) }) : null,
        glbFile ? Shell.el('span', { class: 'muted mono-sm', text: 'rigging wants the model facing the front' }) : null));
    creation._promptIn = promptIn;
    creation._kindSel = kindSel;
    /* Typing only arms the primary button — repainting here would rebuild this textarea mid-keystroke. */
    promptIn.addEventListener('input', () => {
      creation.startDraft = promptIn.value;
      const btn = host.querySelector('.step-actions button.primary');
      if (btn) btn.disabled = !promptIn.value.trim();
    });
  }

  async function takePicture(file) {
    try {
      const asset = await Shell.upload(file);
      creation = Object.assign(emptyCreation(), {
        root: (asset.meta || {}).group || asset.id, name: '' });
      await loadGroup((asset.meta || {}).group || asset.id);
      openStep = 1;
      renderStepper();
      Shell.toast(`Took the picture: ${asset.id}`, 'good');
    } catch (error) { Shell.toast(error.message, 'error'); }
  }

  async function takeGlb(file) {
    const turn = Number(creation.face) || 0;
    glbFile = null;   // the pick is consumed: step 1's facing row is history once the model is in
    try {
      const asset = await Shell.upload(file, turn ? `${UPLOAD_TAG},turn-${turn}` : UPLOAD_TAG);
      if (turn) {
        try { await Shell.post(`/api/assets/${encodeURIComponent(asset.id)}/turn`, { degrees: turn }); }
        catch (error) { Shell.toast(`${asset.id} uploaded, but this box couldn't turn it: ${error.message}`, 'error'); }
      }
      creation = Object.assign(emptyCreation(), { root: asset.id, uploaded: true });
      await loadGroup(asset.id, { keepOpen: true });
      openStep = 2;
      renderStepper();
      Shell.toast(turn ? `Uploaded ${file.name} — turned ${turn}° to face the front.`
                       : `Uploaded ${file.name} as a model.`, 'good');
    } catch (error) { Shell.toast(error.message, 'error'); }
  }

  function recentInputs() {
    const grid2 = Shell.el('div', { class: 'grid' });
    const search = Shell.el('input', { type: 'text', placeholder: 'Search the library…', style: 'flex:1' });
    const load = async () => {
      const params = new URLSearchParams({ limit: '24', kind: 'image' });
      if (search.value.trim()) params.set('q', search.value.trim());
      grid2.replaceChildren(Shell.el('p', { class: 'empty', text: 'Loading…' }));
      try {
        const assets = await Shell.json(`/api/assets?${params}`).then((data) => data.assets);
        grid2.replaceChildren();
        if (!assets.length) grid2.append(Shell.el('p', { class: 'empty', text: 'Nothing found.' }));
        for (const asset of assets) {
          grid2.append(Shell.namedThumb(asset, (picked) => {
            close();
            creation = Object.assign(emptyCreation(), { root: (picked.meta || {}).group || picked.id });
            loadGroup((picked.meta || {}).group || picked.id).then(() => { openStep = 1; renderStepper(); });
          }));
        }
      } catch (error) { grid2.replaceChildren(Shell.el('p', { class: 'message error', text: error.message })); }
    };
    search.addEventListener('input', load);
    const close = Shell.modal(Shell.el('div', { class: 'view' },
      Shell.el('div', { class: 'row' },
        Shell.el('h3', { text: 'Recent inputs' }), search,
        Shell.el('button', { type: 'button', text: 'Cancel', onclick: () => close() })),
      grid2), () => {});
    load();
  }

  /* Step 2, T21: nothing here waits on the picture read. The picture, the three answers, the redraw
     offers and the primary are all on screen at once; the read runs in the background as the
     "Autodetect" answer, says what it found, and fills only answers the user has not given. */
  function buildPicture(host) {
    const picture = currentPicture();
    if (!picture) { host.replaceChildren(Shell.el('p', { class: 'muted', text: 'No picture yet.' })); return; }
    if (creation.analysisPicture !== picture.id && creation.analysisJob == null) {
      if (creation.startKind && !creation.kind) {   // step 1 drew a picture of a known kind: that answer is already in
        creation.kind = creation.startKind;
        creation.kindSet = true;
        creation.startKind = null;
      }
      startAnalysis(picture);
    }
    const kind = kindAnswer();
    const big = Shell.el('figure', { class: 'wiz-big' },
      Shell.el('img', { src: `/files/${encodeURIComponent(picture.id)}`, alt: picture.id,
                       title: 'Click to see it full size', onclick: () => Shell.lightbox([picture], 0) }),
      Shell.el('figcaption', { class: 'mono-sm muted', text: picture.id }));
    const detect = Shell.el('div', { class: 'row mesh-detect' });
    if (creation.analysisJob) {
      tickDetect();
      const line = Shell.el('span', { class: 'mono-sm muted',
                                      text: `Autodetect: reading the picture… ${detectSeconds()} s` });
      creation._detectLine = line;   // the tick counts on this node: the step is not rebuilt every second
      detect.append(Shell.el('span', { class: 'spin', 'aria-hidden': 'true' }), line,
        Shell.el('span', { class: 'muted mono-sm', text: 'answer the rest meanwhile' }));
    } else if (creation.analysis) {
      const found = creation.analysis.count === 1
        ? 'Autodetect: one figure.' : `Autodetect: a sheet with ${creation.analysis.count} views.`;
      const overridden = creation.kindSet && autoKind() && autoKind() !== creation.kind;
      /* append() stringifies a null as the text "null" (WebIDL): the optional bits go through a filter. */
      detect.append(...[
        Shell.el('span', { class: 'mono-sm muted', text: found }),
        overridden ? Shell.el('span', { class: 'muted mono-sm', text: 'you said otherwise — your answer is used' }) : null,
        metaQuarter() ? Shell.el('span', { class: 'chip done', text: '¾ view' }) : null,
        creation.analysis.hasFront ? null
          : Shell.el('span', { class: 'muted mono-sm', text: 'Mark one figure Front.' }),
      ].filter(Boolean));
      if (creation.analysis.count > 1) {
        for (const figure of creation.analysis.figures) {
          detect.append(Shell.el('div', { class: 'row wiz-picture' },
            Shell.el('span', { class: 'muted', text: 'view' }),
            Shell.el('select', { title: 'This figure is',
              onchange: (e) => { creation.analysis.labels[figure.file] = e.target.value; } },
              ...VIEW_LABELS.map(([value, label]) => Shell.el('option', {
                value, text: label, selected: (creation.analysis.labels[figure.file] || figure.label) === value })))));
        }
      }
    } else if (creation.analysisError) {
      detect.append(Shell.el('span', { class: 'chip failed', text: 'Autodetect' }),
        Shell.el('span', { class: 'mono-sm', style: 'overflow-wrap:anywhere', text: creation.analysisError }),
        Shell.el('span', { style: 'flex:1' }),
        Shell.el('button', { type: 'button', class: 'link', text: 'Retry', title: 'Read the picture again',
                             onclick: () => { const now = currentPicture(); if (now) startAnalysis(now); } }));
    }
    const kinds = Shell.el('div', { class: 'row mesh-kind' },
      Shell.el('span', { class: 'label', text: 'What is this picture?' }),
      /* The Autodetect tile is the answer while you have not given one (its label says what the read found);
         from the moment you answer, your tile is the pressed one and the read's tile is not. */
      ...KIND_TILES.map(([value, label, title]) => tile(
        value === 'auto' && creation.analysis && autoKind() ? `Autodetect: ${KIND_NAMES[autoKind()]}` : label,
        title,
        creation.kind ? kind === value : value === 'auto',
        () => pickKind(value))));
    const answers = Shell.el('div', { class: 'view mesh-answers' },
      Shell.el('div', { class: 'row' },
        Shell.el('span', { class: 'label', text: 'This is' }),
        tile('a character', 'A humanoid character — the rig step will be offered', creation.humanoid === true,
             () => { creation.humanoid = true; renderStepper(); }),
        tile("not a character", 'A prop or object — it finishes as a static mesh', creation.humanoid === false,
             () => { creation.humanoid = false; creation.pick = null; renderStepper(); }),
        Shell.el('span', { class: 'muted mono-sm', text: 'the app can\'t tell; this is your call' })),
      Shell.el('div', { class: 'row' },
        Shell.el('span', { class: 'label', text: 'It stands in' }),
        tile('an A-pose', 'arms held out and down, legs apart', creation.apose === true,
             () => { creation.apose = true; renderStepper(); }),
        tile('no A-pose', 'arms down, mid-action, seated — anything else', creation.apose === false,
             () => { creation.apose = false; renderStepper(); }),
        Shell.el('span', { class: 'muted mono-sm', text: 'A-pose is what the rig and the clips want' })));
    const picks = [];
    if (kind === 'one' && !metaQuarter()) {
      picks.push(['apose_four', 'Make a multi-view sheet', 'A four-view A-pose sheet; the multi-view renderer joins the views']);
    }
    picks.push(['threequarter', 'Make a ¾ view', `One picture showing the front and one side (turned about ${YAW}°); Pixal3D builds the whole body from it`]);
    if (creation.humanoid === true && creation.apose === false) {
      picks.push(['apose', 'Redraw in A-pose', kind === 'sheet'
        ? 'The redraw takes every view of the sheet, so its views agree'
        : kind === 'one' ? 'A redraw that keeps the picture\'s own angle (one picture into Pixal3D)'
                         : 'A redraw that re-poses this picture into the A-pose the rig wants']);
    }
    const offers = Shell.el('div', { class: 'view mesh-offers' },
      Shell.el('div', { class: 'row' },
        ...picks.map(([value, label, title]) => tile(label, title,
          creation.pick === value,
          () => { creation.pick = creation.pick === value ? null : value; renderStepper(); }))));
    if (creation.pick === 'apose' && kind === 'one') {
      offers.append(Shell.el('div', { class: 'row' },
        Shell.el('span', { class: 'label', text: 'The redraw should' }),
        tile('keep its angle', 'One picture, its own perspective, into Pixal3D', creation.pickTarget === 'apose_view',
             () => { creation.pickTarget = 'apose_view'; renderStepper(); }),
        tile('become a four-view sheet', 'A sheet, into the multi-view renderer', creation.pickTarget === 'apose_four',
             () => { creation.pickTarget = 'apose_four'; renderStepper(); })));
    }
    const more = Shell.el('details', { class: 'mesh-more' },
      Shell.el('summary', { text: 'More options' }),
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Name' }),
        nameInput()),
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Details to keep' }), keepInput()),
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Texture' }), textureSelect()),
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Hands' }), handsRow()));
    host.replaceChildren(big, versionsStrip(images(), 'Versions'), detect, kinds, answers, offers, more,
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'mono-sm muted',
        text: kind ? `Next: Make 3D builds with ${engineLine()}${isSheet() ? ' (the sheet has more than one view)' : ''}`
                   : 'Say what this picture is and the 3D method follows' })));
  }

  function pickKind(value) {
    if (value === 'auto') {   // hand it back to the app: answer nothing, read the picture again
      creation.kind = null;
      creation.kindSet = false;
      const picture = currentPicture();
      if (picture && !creation.analysisJob) startAnalysis(picture);
    } else {
      creation.kind = value;
      creation.kindSet = true;
    }
    renderStepper();
  }

  // Shared little controls that read/write the session state (so a rebuild never loses them).
  function nameInput() {
    const input = Shell.el('input', { type: 'text', maxlength: '60', placeholder: 'the character\'s name',
                                      value: creation.name, style: 'flex:1',
                                      oninput: (e) => { creation.name = e.target.value; } });
    return input;
  }
  function keepInput() {
    return Shell.el('input', { type: 'text', maxlength: '500', value: creation.keep, style: 'flex:1',
                               placeholder: 'One black wristband on his left wrist only.',
                               oninput: (e) => { creation.keep = e.target.value; } });
  }
  function textureSelect() {
    return Shell.el('select', { title: 'Pixal3D texture', onchange: (e) => { creation.texture = e.target.value; } },
      Shell.el('option', { value: 'native', text: 'Pixal3D\'s own texture (as on EM680)', selected: creation.texture === 'native' }),
      Shell.el('option', { value: 'supratex', text: 'Repaint with SUPRA-Tex (older; needed to replace the hands)',
                           selected: creation.texture === 'supratex' }));
  }
  function sliderPair(min, max, step, value, on) {
    const input = Shell.el('input', { type: 'range', min, max, step, value: String(value) });
    const out = Shell.el('output', { class: 'mono-sm', text: String(value) });
    input.addEventListener('input', () => { out.textContent = input.value; on(); });
    return [input, out];
  }
  function handsRow() {
    const state = creation.hands || {};
    const on = Shell.el('input', { type: 'checkbox', checked: String(!!creation.hands) });
    const fingers = Shell.el('select', { title: 'Fingers' },
      Shell.el('option', { value: '5', text: '5 fingers' }), Shell.el('option', { value: '4', text: '4 fingers (cartoon)' }));
    const controls = {};
    const read = () => {
      if (!on.checked) { creation.hands = null; return; }
      creation.hands = { fingers: Number(fingers.value),
                         thickness: Number(controls.thickness[0].value),
                         wrist: Number(controls.wrist[0].value),
                         smooth: Number(controls.smooth[0].value) };
    };
    for (const key of ['thickness', 'wrist', 'smooth']) {
      const range = { thickness: [1.0, 2.0, 0.1, 1.6], wrist: [0.8, 1.4, 0.05, 1.0], smooth: [0, 3, 0.25, 1.5] }[key];
      controls[key] = sliderPair(range[0], range[1], range[2],
                                 state[key] != null ? state[key] : range[3], read);
    }
    on.addEventListener('change', read);
    fingers.addEventListener('change', read);
    return Shell.el('span', { class: 'row' }, on, Shell.el('span', { text: 'Replace the hands' }),
                     fingers, ...controls.thickness, ...controls.wrist, ...controls.smooth,
                     Shell.el('span', { class: 'muted mono-sm',
                                        text: 'modelled hands with fingers that bend; adds about 5 minutes' }));
  }

  /* The autodetect (the analyze job) runs in the background: the step is built and usable the moment the
     picture is in. Its answer lands in the answers nobody has given; its failure lands as a line with Retry. */
  let detectTimer = null;
  const detectSeconds = () => Math.max(0, Math.round((Date.now() / 1000) - (creation.analysisStart || (Date.now() / 1000))));
  function tickDetect() {   // the quiet "…4 s" on the running line: one text node, no rebuild per second
    if (detectTimer) return;
    detectTimer = setInterval(() => {
      if (!creation.analysisJob) { stopDetect(); return; }
      if (creation._detectLine) {
        creation._detectLine.textContent = `Autodetect: reading the picture… ${detectSeconds()} s`;
      }
    }, 1000);
  }
  function stopDetect() {
    if (detectTimer) { clearInterval(detectTimer); detectTimer = null; }
  }

  function recordAnalysis(answer, pictureId) {
    const meta = (answer.meta || {}).analysis || {};
    const figures = meta.figures || [];
    const labels = {};
    for (const figure of figures) labels[figure.file] = figure.label;
    if (!meta.has_front && figures.length) labels[figures[0].file] = 'front';   // one picture: it is the front
    const wanted = pictureId || ((answer.params || {}).inputs || [])[0] || null;
    const picture = currentPicture();
    if (wanted && picture && picture.id !== wanted) return;   // an answer about an older picture: not this step's
    creation.analysis = { picture: wanted, count: Number(meta.count) || 0, figures, labels,
                          hasFront: !!meta.has_front || figures.length === 1 };
  }

  function startAnalysis(asset) {
    if (creation.analysisJob) return;      // a read is already in flight: never ask twice
    creation.analysisPicture = asset.id;
    creation.analysis = null;
    creation.analysisError = null;
    creation.analysisStart = Date.now() / 1000;
    tickDetect();
    submit('analyze', {}, [asset.id]).then((job) => {
      creation.analysisJob = job.id;
      watchJob(job.id, (answer) => {
        creation.analysisJob = null;
        stopDetect();
        if (answer.status === 'done') {
          recordAnalysis(answer, asset.id);
        } else if (answer.status === 'failed') {
          creation.analysisError = answer.error || 'the picture could not be read';
        } else if (answer.status === 'cancelled') {
          creation.analysisError = 'the picture read was cancelled';
        }
        renderStepper();
      });
    }).catch((error) => {
      creation.analysisError = error.message;
      stopDetect();
      renderStepper();
    });
  }

  function startRedraw() {
    const picture = currentPicture();
    if (!picture) return;
    let target = creation.pick;
    if (target === 'apose') target = isSheet() ? 'apose_four'
      : (creation.pickTarget === 'apose_four' ? 'apose_four' : 'apose_view');
    const body = { target, keep: creation.keep, name: creation.name };
    /* The view labels the user read are sent when they exist; when the read has not landed the job reads the
       picture itself (the module's own analysis answers the labels: one picture is "front"). */
    if (creation.analysis) body.labels = creation.analysis.labels;
    submit('redraw', body, [picture.id]).then((job) => {
      inflight.add(job.id);
      watchJob(job.id, (answer) => {
        creation.pick = null;
        if (answer.status === 'done') refresh();
      });
      renderStepper();
    }).catch((error) => Shell.toast(error.message, 'error'));
  }

  function startMake3D(opts = {}) {
    const picture = currentPicture();
    if (!picture) return;
    const kind = kindAnswer();
    const body = { engine: 'auto', styles: ['hybrid'], pose: 'drawn', name: creation.name, keep: creation.keep,
                   texture: creation.texture, hands: creation.hands, humanoid: creation.humanoid };
    /* The run reads the picture itself for its labels (one figure is just "front"; a sheet's figures come from
       that read), so it never waits on the page's autodetect. The kind answer is the user's override of the
       picture's own turn, so it rides along. */
    if (kind === 'quarter' && !metaQuarter()) {
      body.view = 'threequarter';
      body.view_yaw = Number((picture.meta || {}).view_yaw) || YAW;
    }
    if (kind === 'one' && metaQuarter()) body.view = '';
    if (opts.allow_duplicate) body.allow_duplicate = true;
    submit('from_sheet', body, [picture.id]).then((job) => {
      inflight.add(job.id);
      watchJob(job.id, jobLanded);
      openStep = 2;   // pressing Next opens the Model step straight into its working state
      renderStepper();
    }).catch((error) => Shell.toast(error.message, 'error'));
  }

  function buildModel(host) {
    const mesh = currentMesh();
    if (!mesh) { host.replaceChildren(Shell.el('p', { class: 'muted', text: 'No model yet.' })); return; }
    // The Model step is the model itself: drag to orbit, the versions strip, the humanoid line.
    // Downloads live in the Animate step's Export; turning is one quiet Turn… secondary.
    const viewer = Shell.viewer3d(mesh, { bare: true, stamp: creation.turnStamp });
    const humanoid = effectiveHumanoid();
    const fromGlb = meshes().some((a) => (a.params || {}).source);   // a model that came in as a .GLB file
    const check = Shell.el('div', { class: 'row mesh-check' },
      Shell.el('span', { class: 'label', text: 'Humanoid' }),
      humanoid === true ? Shell.el('span', { class: 'chip done', text: 'a character (from the picture)' })
        : humanoid === false ? Shell.el('span', { class: 'chip kind', text: 'not a character' })
          : Shell.el('span', { class: 'chip kind', text: 'unknown — the model came from a .GLB' }));
    if (creation.uploaded || fromGlb || humanoid === false) {
      check.append(Shell.el('button', { type: 'button', class: 'link',
        text: humanoid === false ? 'Rig anyway' : 'It is a character',
        title: 'Override the check: the Rig step will be offered',
        onclick: () => { creation.humanoid = true; renderStepper(); } }));
    }
    if (humanoid === true) {
      check.append(Shell.el('button', { type: 'button', class: 'link', text: 'Not a character',
        title: 'Override the check: this finishes as a static mesh',
        onclick: () => { creation.humanoid = false; renderStepper(); } }));
    }
    host.replaceChildren(viewer, versionsStrip(meshes(), 'Model versions'), check);
    // T24: the quality stage's own line, when the app has a report for this model (no report = no line).
    Shell.qaReport(mesh).then((report) => {
      const badge = Shell.qaBadge(report);
      if (badge && host.isConnected) host.append(badge);   // a step redrawn while it loaded keeps its own host
    });
    return () => { try { viewer.destroy(); } catch (_) {} };   // one WebGL renderer per open Model step
  }

  function startRig() {
    const mesh = rigTarget();
    if (!mesh) return;
    const humanoid = effectiveHumanoid();
    const jobCall = creation.rigMode === 'points'
      ? (creation.markers
          ? submit('rig_markers', { markers: creation.markers(), humanoid }, [mesh.id])
          : Promise.reject(new Error('The front view is still loading — try again in a second.')))
      : submit('autorig', { humanoid, prompt: Shell.assetName(mesh) }, [mesh.id]);
    jobCall.then((job) => {
      inflight.add(job.id);
      watchJob(job.id, (answer) => {
        creation.rigMode = null;   // the answer is in: the Rig step starts unpressed again next time
        jobLanded(answer);
      });
      openStep = 4;   // the rig job works inside the Animate step
      renderStepper();
    }).catch((error) => Shell.toast(error.message, 'error'));
  }

  function buildRig(host) {
    const mesh = rigTarget();
    if (!currentMesh()) { host.replaceChildren(Shell.el('p', { class: 'muted', text: 'No model yet.' })); return; }
    const rigged = currentRig();
    const head = Shell.el('div', { class: 'row' },
      Shell.el('span', { class: 'label', text: 'Model' }),
      Shell.el('span', { class: 'mono-sm', style: 'overflow-wrap:anywhere', text: Shell.assetName(mesh || currentMesh()) }),
      rigged ? Shell.el('span', { class: 'chip done', text: 'rigged · starter animations' }) : null);
    if (!mesh) {   // the app rigged the model when it imported it: nothing left to place
      host.replaceChildren(head, Shell.el('p', { class: 'muted',
        text: 'The app rigged this model as it imported it — the rig and its starter animations are ready below.' }));
      return;
    }
    const tiles = Shell.el('div', { class: 'row' },
      tile('Automatic', 'The app predicts the joints and places its own points (about a minute)',
           creation.rigMode === 'auto', () => { creation.rigMode = 'auto'; renderStepper(); }),
      tile('Place points (Mixamo style)', 'Drag the eight points on the model\'s front view: chin, groin, elbows, wrists, knees',
           creation.rigMode === 'points', () => { creation.rigMode = 'points'; renderStepper(); }));
    host.replaceChildren(head, tiles);
    if (creation.rigMode === 'points') return markerEditor(host, mesh);
  }

  /* The marker editor: the app's front render with eight draggable pins. Pins are model x/y
     (the character faces +Z, its own left is +X); dragging mirrors left↔right across the
     chin–groin centre, exactly like the turnaround app's own marker page. */
  function markerEditor(host, meshAsset) {
    const key = `${meshAsset.id}|${Number(creation.face) || 0}`;
    const box = Shell.el('div', { class: 'marker-editor' });
    const canvas = Shell.el('canvas', { class: 'marker-canvas', width: '320', height: '420' });
    const note = Shell.el('span', { class: 'mono-sm muted', text: 'Loading the front view…' });
    const symmetry = Shell.el('input', { type: 'checkbox', checked: true });
    host.append(box, canvas,
      Shell.el('div', { class: 'row' }, symmetry, Shell.el('span', { text: 'Mirror left ↔ right' }), note));
    const off = [];
    let info = null, img = null, fit = 1, points = {}, dragging = null;
    const centerX = () => (Number(points.chin && points.chin[0]) + Number(points.groin && points.groin[0])) / 2;
    const toScreen = ([x, y]) => [(x - info.x0) / info.scale * fit, (info.y1 - y) / info.scale * fit];
    const fromScreen = (px, py) => [info.x0 + (px / fit) * info.scale, info.y1 - (py / fit) * info.scale];
    function layout() {
      /* before the picture decodes naturalWidth is 0 — lay out at the frame size (the canvas attrs) and
         re-layout on decode, so the pins are always on a canvas with real geometry, never a 0×0 speck */
      const nw = img.naturalWidth || 320, nh = img.naturalHeight || 420;
      const w = Math.min(canvas.clientWidth || 320, 320, nw);
      const h = Math.round(nh * (w / nw));
      canvas.width = w; canvas.height = h;
      canvas.style.width = `${w}px`; canvas.style.height = `${h}px`;
      fit = w / nw;
    }
    function draw() {
      const ctx = canvas.getContext('2d');
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      if (img) ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      if (!info) return;
      for (const [a, b] of MARKER_LINES) {
        const pa = toScreen(points[a]), pb = toScreen(points[b]);
        ctx.strokeStyle = 'rgba(120,128,138,0.8)'; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(pa[0], pa[1]); ctx.lineTo(pb[0], pb[1]); ctx.stroke();
      }
      for (const key of MARKERS8) {
        const [sx, sy] = toScreen(points[key]);
        ctx.fillStyle = MARKER_COLORS[key] || MARKER_SIDE(key);
        ctx.beginPath(); ctx.arc(sx, sy, 6, 0, Math.PI * 2); ctx.fill();
        ctx.strokeStyle = 'rgba(255,255,255,0.9)'; ctx.stroke();
        ctx.fillStyle = 'rgba(234,238,243,0.9)'; ctx.font = '11px sans-serif';
        ctx.fillText(MARKER_LABELS[key], sx + 9, sy - 6);
      }
    }
    const localPoint = (event) => {
      const rect = canvas.getBoundingClientRect();
      return [event.clientX - rect.left, event.clientY - rect.top];
    };
    off.push(['pointerdown', (event) => {
      if (!info) return;
      const [px, py] = localPoint(event);
      let best = null, bestDist = 16;
      for (const key of MARKERS8) {
        const [sx, sy] = toScreen(points[key]);
        const dist = Math.hypot(sx - px, sy - py);
        if (dist < bestDist) { best = key; bestDist = dist; }
      }
      dragging = best;
      if (best) canvas.setPointerCapture(event.pointerId);
    }], ['pointermove', (event) => {
      if (!dragging) return;
      const [px, py] = localPoint(event);
      const [mx, my] = fromScreen(px, py);
      points[dragging] = [mx, my];
      const partner = MARKER_MIRROR[dragging];
      if (partner && symmetry.checked) {
        points[partner] = [2 * centerX() - mx, points[partner][1]];
      }
      draw();
    }], ['pointerup', () => { dragging = null; }], ['pointercancel', () => { dragging = null; }]);
    for (const [event, fn] of off) canvas.addEventListener(event, fn);
    /* The front view lives in markerCache, not in this build: when the render that lands the pins rebuilds
       the step (so the primary enables), the editor redraws from the cache — no refetch, and the points the
       user dragged stay exactly where they were dragged to. */
    const use = () => {
      const st = markerCache;
      if (!st || st.key !== key) return false;
      info = st.info; points = st.points; img = st.img;
      note.textContent = 'Drag the eight points onto the model: chin, groin, elbows, wrists, knees. The rig is built from them.';
      if (img.complete) { layout(); draw(); }
      else img.onload = () => { layout(); draw(); };
      return true;
    };
    if (!use()) {
      Shell.frontView(meshAsset.id, creation.face).then((data) => {
        const st = { key, info: data.info, points: JSON.parse(JSON.stringify(data.info.suggest || {})), img: new Image() };
        for (const name of MARKERS8) {
          if (!st.points[name]) st.points[name] = [data.info.x0 + data.info.scale * 40,
            data.info.y1 - data.info.scale * (40 * (MARKERS8.indexOf(name) + 1))];
        }
        st.img.src = data.png;   // feed the image: an Image() with no src is "complete" and 0×0 — the layout drew nothing
        markerCache = st;
        creation.markers = () => {
          const out = {};
          for (const name of MARKERS8) out[name] = [Number(st.points[name][0]), Number(st.points[name][1])];
          return out;
        };
        use();
        renderStepper();   // the pins are in: the primary enables — the rebuild redraws from the cache, pins kept
      }).catch((error) => { note.textContent = error.message; });
    }
    return () => { for (const [event, fn] of off) canvas.removeEventListener(event, fn); };
  }

  function buildAnimate(host) {
    const rig = currentRig();
    if (!rig) { host.replaceChildren(Shell.el('p', { class: 'muted', text: 'Nothing rigged yet.' })); return; }
    const panelHost = Shell.el('div');
    const box = Shell.animatePanel ? Shell.animatePanel(panelHost, rig) : null;
    const links = Shell.el('div', { class: 'row' },
      Shell.el('a', { href: `/files/${encodeURIComponent(rig.id)}`, download: `${rig.id}.glb` }, 'Download the rigged model (.glb)'),
      Shell.el('a', { href: `/files/${encodeURIComponent(rig.id)}?format=obj`, download: `${rig.id}.obj.zip`,
                      title: 'OBJ + MTL + textures in a ZIP (Mixamo, Blender, most 3D tools)' }, 'Download as OBJ (.zip)'),
      Shell.el('a', { class: 'mono-sm', href: `#asset/${encodeURIComponent(rig.id)}` }, 'Open in the library'));
    host.replaceChildren(panelHost, links);
    return () => { if (box && box.destroy) { try { box.destroy(); } catch (_) {} } };
  }

  /* ---------- step definitions for the component ---------- */

  function stepDefs() {
    const jobIndex = currentJobIndex();
    const job = currentJob();
    const defs = TITLES.map((title, index) => {
      const server = creation.derived && creation.derived.steps[index];
      let state = server ? server.state : 'todo';
      if (index === jobIndex && job) state = 'working';
      const def = { title, one: ONES[index], state, summary: server ? server.summary : '' };
      if (state === 'working') def.job = job;
      def.onEdit = () => { openStep = index; renderStepper(); };
      def.build = [buildStart, buildPicture, buildModel, buildRig, buildAnimate][index];
      return def;
    });
    const open = openIndex();
    const humanoid = effectiveHumanoid();
    const hasPicture = !!currentPicture(), hasMesh = !!currentMesh();
    // Start
    defs[0].primary = { label: 'Next: draw the picture', disabled: !(creation._promptIn && creation._promptIn.value.trim()),
      title: 'The image module draws your starting picture', onclick: startDescription };
    if (hasPicture) defs[0].primary.disabled = true;
    /* Picture (T21): the answers, not the analysis, are what the step needs. A redraw or Next started
       before the read lands is fine — the job reads the picture itself inside its own working state. */
    const kind = kindAnswer();
    const answersIn = kind !== null && creation.humanoid !== null && (creation.humanoid === false || creation.apose !== null);
    const needsAngle = creation.pick === 'apose' && kind === 'one' && !creation.pickTarget;
    defs[1].primary = creation.pick
      ? { label: 'Redraw', disabled: needsAngle,
          title: needsAngle ? 'Say what the redraw should do first'
                            : 'This redraw comes back as a new version of this picture',
          onclick: startRedraw }
      : { label: 'Next: Make 3D', disabled: !(hasPicture && answersIn),
          title: answersIn ? `Build the model with ${engineLine()}`
                           : 'Say what this picture is, and how it stands, first',
          onclick: startMake3D };
    // Model
    defs[2].primary = humanoid === false
      ? { label: 'Finish', disabled: !hasMesh, title: 'This creation is a static mesh', onclick: finish }
      : { label: 'Next: Rig', disabled: !(hasMesh && humanoid === true), title: 'Go rig it', onclick: () => { openStep = 3; renderStepper(); } };
    defs[2].secondaries = [];
    if (hasMesh && humanoid === true) {
      defs[2].secondaries = [
        { label: 'Finish without rigging', title: 'Keep the model as it is', onclick: finish },
        { label: 'Try again', title: 'Build the model again from the same picture (a fresh seed)', onclick: tryAgain },
        { label: 'Back to picture', onclick: () => { openStep = 1; renderStepper(); } },
      ];
    } else if (hasMesh && humanoid === false) {
      defs[2].secondaries = [{ label: 'Back to picture', onclick: () => { openStep = 1; renderStepper(); } }];
    }
    if (hasMesh && meshes().some((a) => (a.params || {}).source)) {
      // a model that came in as a .GLB: its facing is yours to fix — one quiet secondary
      defs[2].secondaries.push({ label: 'Turn…', title: 'Rotate the model about its vertical axis (rigging wants the front)',
                                 onclick: () => turnModal() });
    }
    // Rig: when the app rigged the model at import, the step has nothing to start — its primary opens the player
    const rigDone = !!currentRig() && !creation.rigMode;   // rigged, and no new rig asked for: straight to the player
    const pinsWaiting = creation.rigMode === 'points' && !creation.markers;   // the front view brings the pins
    defs[3].primary = rigDone
      ? { label: 'Next: Animate', title: 'The rig is ready — open the player',
          onclick: () => { openStep = 4; renderStepper(); } }
      : { label: 'Next: Rig & animate', disabled: !creation.rigMode || pinsWaiting,
          title: pinsWaiting ? 'The eight pins are landing — a second'
                : creation.rigMode === 'points' ? 'Build the rig from your points, then open the player'
                                                 : 'Build the rig automatically, then open the player',
          onclick: startRig };
    defs[3].secondaries = [{ label: 'Back to model', onclick: () => { openStep = 2; renderStepper(); } }];
    if (creation.root && currentMesh()) {   // leave the Rig step without rigging: back to the creation's Preview
      defs[3].secondaries.push({ label: 'Cancel', onclick: () => {
        creation.rigMode = null;
        const hash = `#m/mesh/preview/${encodeURIComponent(creation.root)}`;
        if (location.hash === hash) openPreview(creation.root); else location.hash = hash;
      } });
    }
    // Animate
    defs[4].primary = { label: 'Done', disabled: !currentRig(), title: 'Back to the collection', onclick: finish };
    // A step whose job failed: its error and a Retry, in the step itself (never an endless spinner).
    const openIndex2 = openIndex();
    const openDef = openIndex2 >= 0 ? defs[openIndex2] : null;
    const failed = openDef ? failedJob(openIndex2) : null;
    if (failed) {
      openDef.error = failed.error || `the ${failed.action} job failed`;
      openDef.retryTitle = `Run the ${failed.action} job again from the start`;
      openDef.onRetry = () => {
        const again = JOB_RETRY[failed.action];
        if (again) again();
        else if (Shell.retryJob) Shell.retryJob(failed);
      };
    }
    for (const def of defs) {
      if (creation.finished) def.state = def.state === 'todo' ? 'todo' : 'done';
    }
    if (creation.finished) defs[openIndex()] && (defs[openIndex()].state = 'done');
    return defs;
  }

  function startDescription() {
    const idea = (creation._promptIn && creation._promptIn.value.trim()) || (creation.startDraft || '').trim();
    if (!idea) return;
    const kind = (creation._kindSel && creation._kindSel.value) || 'front';
    creation.startKind = { front: 'one', threequarter: 'quarter', sheet: 'sheet' }[kind] || null;
    Shell.submitJob({ module: 'image', action: 'generate', model: 'qwen_image_21_turbo_7B',
                      prompt: starter(kind, idea), shape: kind === 'sheet' ? 'Landscape' : 'Portrait', count: 1 })
      .then((job) => {
        creation.pendingJob = job.id;
        liveJobs[job.id] = job;
        watchJob(job.id, jobLanded);
        openStep = 1;   // pressing Next opens the Picture step straight into its working state
        renderStepper();
      })
      .catch((error) => Shell.toast(error.message, 'error'));
  }

  function finish() {
    creation.finished = true;
    renderStepper();
    loadCollection();
    /* T22: Done / Finish lands on the creation's Preview — the result as the thing you keep.
       A flow opened from the Preview (Rig it) rides the preview hash all along: setting the same
       hash fires no hashchange, so redraw the Preview in place, same as a repeat card click. */
    if (creation.root) {
      const hash = `#m/mesh/preview/${encodeURIComponent(creation.root)}`;
      if (location.hash === hash) openPreview(creation.root);
      else location.hash = hash;
    }
  }

  function tryAgain() {
    startMake3D({ allow_duplicate: true });   // the same answers, a fresh seed — always a new run
  }

  function turnModal() {
    // The Model step's one quiet Turn: the box rotates the model's file, the viewer re-reads it (stamp).
    const mesh = currentMesh();
    if (!mesh) return;
    const group = Shell.turnButtons(mesh, {
      onTurned: () => {
        creation.turnStamp = `?turned=${Date.now()}`;
        close();
        renderStepper();
      },
    });
    const close = Shell.modal(Shell.el('div', { class: 'view' },
      Shell.el('div', { class: 'row' },
        Shell.el('h3', { text: 'Turn the model' }),
        Shell.el('span', { style: 'flex:1' }),
        Shell.el('button', { type: 'button', text: 'Close', onclick: () => close() })),
      Shell.el('p', { class: 'muted mono-sm', text: 'Rigging wants the model facing the front. The turn rewrites the model file in place.' }),
      group), () => {});
  }

  /* ---------- render ---------- */

  function renderStepper() {
    const defs = stepDefs();
    stepper.render(defs, openIndex());
    const job = currentJob();
    statusLine.textContent = job ? `job ${job.id} · ${job.status}`
      : creation.finished ? 'done — back to the collection'
        : creation.root ? `${creation.derived ? creation.derived.badge : ''} · ${creation.derived ? creation.derived.stopped : ''}`
          : 'a new creation';
  }

  async function loadCollection() {
    let cards = [];
    try {
      const page = await Shell.json('/api/assets?kind=mesh&grouped=1&limit=40');
      cards = page.groups || [];
    } catch (error) { grid.replaceChildren(Shell.el('p', { class: 'message error', text: error.message })); return; }
    grid.replaceChildren();
    if (!cards.length) {
      grid.replaceChildren(Shell.el('p', { class: 'empty', text: 'Nothing made yet — start a creation above.' }));
      return;
    }
    for (const card of cards) grid.append(collectionCard(card));
  }

  /* The card's name: the creation's name if it has one, else the prompt's first words — never the run id. */
  function cardName(card) {
    const asset = card.asset;
    const name = Shell.assetName(asset);
    if (name !== asset.id) return name;
    const start = card.start_asset || {};
    const prompt = String(start.prompt || asset.prompt || (asset.params || {}).prompt || '').trim();
    if (!prompt) return name;
    const idea = prompt.match(/character design[:,]\s*([^.,]+)/i);
    const line = (idea ? idea[1] : prompt).trim();
    return line.length > 48 ? `${line.slice(0, 46)}…` : (line || name);
  }

  function collectionCard(card) {
    const asset = card.asset;
    const box = Shell.el('div', { class: 'card mesh-card', dataset: { created: String(asset.created || 0) },
                                   title: 'Open this creation’s Preview', onclick: () => openCard(card) });
    const open = () => { openCard(card); };   // T22: a card opens the Preview, not the flow
    /* append() stringifies a null argument as the text "null" (WebIDL): the optional rows go through a filter.
       T20: the whole card opens the creation — no Open link, no ▶ Animate, no repeated stopped/engine lines.
       Thumbnail, name, kind badge, age, +N versions.
       T22: opening a card is the creation's Preview, not the flow — the flow opens only from Edit. */
    box.append(...[
      Shell.namedThumb(asset, open, { onDelete: () => loadCollection() }),
      Shell.el('div', { class: 'mesh-card-name', style: 'overflow-wrap:anywhere', title: asset.id,
                        text: cardName(card) }),
      Shell.el('div', { class: 'row' },
        Shell.el('span', { class: 'chip kind', text: card.badge === 'Rigged character' ? 'Rigged character' : 'Static mesh' }),
        Shell.el('span', { class: 'mono-sm muted', text: `${Shell.timeAgo((Date.now() / 1000) - (asset.created || 0))} old` })),
      card.drafts ? Shell.el('div', { class: 'row' },
        Shell.el('button', { class: 'chip draft-badge', type: 'button',
          text: `+${card.drafts} versions`,
          title: 'The versions this one replaced: keep one, make one current, or delete them',
          onclick: (event) => { event.stopPropagation(); Shell.creationHistory(card, box); } })) : null,
    ].filter(Boolean));
    return box;
  }

  /* ---------- page plumbing ---------- */

  async function fill(params) {
    const inputs = Array.isArray(params.inputs) ? params.inputs : [];
    const id = inputs[0] || null;
    if (params.action === 'autorig' || params.action === 'rig_markers' || params.action === 'export_clips') {
      if (!id) return false;
      const asset = await Shell.json(`/api/assets/${encodeURIComponent(id)}`).then((d) => d.asset).catch(() => null);
      if (!asset) return false;
      await loadGroup((asset.meta || {}).group || id);
      openStep = 3;
      renderStepper();
      return true;
    }
    if (params.action === 'redraw' && id) {
      const asset = await Shell.json(`/api/assets/${encodeURIComponent(id)}`).then((d) => d.asset).catch(() => null);
      if (!asset) return false;
      await loadGroup((asset.meta || {}).group || id);
      setTransientFrom(params);
      openStep = 1;
      renderStepper();
      return true;
    }
    if (params.action === 'from_sheet' && id) {
      const asset = await Shell.json(`/api/assets/${encodeURIComponent(id)}`).then((d) => d.asset).catch(() => null);
      if (!asset) return false;
      await loadGroup((asset.meta || {}).group || id);
      setTransientFrom(params);
      openStep = 1;
      renderStepper();
      return true;
    }
    return false;
  }

  function mount() {
    if (!creation.derived) openStep = 0;
    Shell.jobsInPage = true;   // jobs live inside the steps: the tray stays a collapsed pill (jobs.js)
    renderStepper();
    loadCollection();
    const previewRoot = Shell.pendingPreview;   // a #m/mesh/preview/<root> deep link (a card click, Done, reload)
    if (previewRoot) { Shell.pendingPreview = null; openPreview(previewRoot); }
    const rigRoot = Shell.pendingRig;           // #m/mesh/rig/<root>: "Place rig markers" — the Rig step, points up
    if (rigRoot) {
      Shell.pendingRig = null;
      showCollection();
      loadGroup(rigRoot).then(() => { creation.rigMode = 'points'; openStep = 3; renderStepper(); });
    }
    shellWatchers.push(Shell.on('assets:changed', () => loadCollection()));
    // A pasted picture joins the open creation, the way a dropped file joins the library. stopPropagation
    // keeps the shell's global upload hook from uploading the same picture a second time.
    const onPaste = (event) => {
      const file = [...((event.clipboardData || {}).items || [])]
        .filter((item) => item.kind === 'file' && item.type.startsWith('image/'))
        .map((item) => item.getAsFile()).find(Boolean);
      if (!file) return;
      event.stopPropagation();
      Shell.upload(file).then((asset) => {
        loadGroup((asset.meta || {}).group || asset.id).then(() => { openStep = 1; renderStepper(); });
        Shell.toast(`Took the pasted picture: ${asset.id}`, 'good');
      }).catch((error) => { Shell.toast(error.message, 'error'); });
    };
    document.addEventListener('paste', onPaste);
    shellWatchers.push(() => document.removeEventListener('paste', onPaste));
  }
  const shellWatchers = [];

  newBtn.addEventListener('click', () => newCreation());

  return {
    node,
    mount,
    fill,
    unmount() {
      Shell.jobsInPage = false;
      destroyPreview();        // the Preview's renderer goes with the page (T22)
      stopDetect();
      for (const off of watchOffs.values()) { try { off(); } catch (_) {} }
      watchOffs.clear();
      for (const off of shellWatchers) { try { off(); } catch (_) {} }
      shellWatchers.length = 0;
    },
  };
});

})();
