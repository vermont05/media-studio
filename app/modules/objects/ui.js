/* The Objects panel — T19 slim. The Mesh tab's stepper (web/mesh.js) starts creations and lists every
   creation in its Collection of Outputs, so this panel keeps what the stepper doesn't offer: One photo
   (engine + texture) or Several views (Front required, Left/Back/Right optional, fast, texture) →
   Make 3D, and Retexture (paint an existing mesh from one picture). The shell mounts the whole form in
   the tab's shared "All options (advanced)" box (see web/MODULE_API.md). The uploaded-model row is gone:
   the stepper's first step has the one "Have a .GLB?" upload. */
(function () {
'use strict';

const ENGINES = [['hunyuan', 'Hunyuan3D 2.1'], ['trellis', 'TRELLIS.2']];
const TEXTURES = [['supratex', 'Faithful to photo (SUPRA-Tex)'], ['default', "Model's own painter"], ['none', 'None (grey shape, faster)']];
const SIDES = ['front', 'left', 'back', 'right'];

let mode = 'photo', picks = {};
let genBtn = null, viewsBtn = null, engineSel = null, textureSel = null, nameIn = null;
let photoBox = null, viewsBox = null, photoControls = null, fastBox = null, textureBox = null;
let runBtn = null, status = null, jobBox = null;

Studio.register('objects', {
  mount(el, api, slots) {
    picks = {};
    genBtn = Shell.el('button', { type: 'button', text: 'One photo', 'aria-pressed': 'true', onclick: () => setMode('photo') });
    viewsBtn = Shell.el('button', { type: 'button', text: 'Several views', 'aria-pressed': 'false', onclick: () => setMode('views') });
    engineSel = Shell.el('select', { title: 'Shape model' }, ...ENGINES.map(([v, t]) => Shell.el('option', { value: v, text: t })));
    textureSel = Shell.el('select', { title: 'Texture' }, ...TEXTURES.map(([v, t]) => Shell.el('option', { value: v, text: t })));
    nameIn = Shell.el('input', { type: 'text', maxlength: '60', placeholder: 'optional: red robot', style: 'width:220px' });
    fastBox = Shell.el('input', { type: 'checkbox' });
    textureBox = Shell.el('input', { type: 'checkbox', checked: true });
    runBtn = Shell.el('button', { class: 'primary', type: 'button', text: 'Make 3D' });
    status = Shell.el('span', { class: 'mono-sm muted' });
    jobBox = Shell.el('div', { class: 'card', hidden: true });   // the running job's step list
    photoBox = Shell.el('div', { class: 'row' });
    viewsBox = Shell.el('div', { class: 'row' });
    photoControls = Shell.el('div', { class: 'row' },
      Shell.el('span', { class: 'label', text: 'Shape model' }), engineSel,
      Shell.el('span', { class: 'label', text: 'Texture' }), textureSel);

    const pickButton = (side, label, hint) => {
      const chip = Shell.el('span', { class: 'chip kind' });
      const button = Shell.el('button', { type: 'button', text: `Pick ${label.toLowerCase()}`, onclick: async () => {
        const id = await api.pick('image');
        if (id) { picks[side] = id; showPick(side, label); }
      } });
      const remove = Shell.el('button', { type: 'button', text: '×', title: 'Remove',
        style: 'border:0;background:none;padding:0 2px;margin-left:4px', hidden: true,
        onclick: () => { delete picks[side]; showPick(side, label); } });
      const row = Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: hint }), chip, button, remove);
      const host = Shell.el('div', { class: 'card' }, row);
      host.dataset.side = side;
      showPick(side, label);
      return host;
    };

    photoBox.append(pickButton('photo', 'Photo', 'Photo of an object'));
    viewsBox.append(
      pickButton('front', 'Front', 'Front (required)'), pickButton('left', 'Left', 'Left side'),
      pickButton('back', 'Back', 'Back'), pickButton('right', 'Right', 'Right side'),
      Shell.el('div', { class: 'card' },
        Shell.el('label', { class: 'row' }, textureBox, Shell.el('span', { text: 'Paint textures from all views (SUPRA-Tex). Off = grey shape only' })),
        Shell.el('label', { class: 'row' }, fastBox, Shell.el('span', { text: 'Fast shape (turbo, 5 steps instead of 50 — rougher)' }))));

    runBtn.addEventListener('click', async () => {
      try {
        runBtn.disabled = true;
        let job;
        if (mode === 'photo') {
          if (!picks.photo) throw new Error('Add a photo of the object first.');
          job = await api.submit('from_image', { engine: engineSel.value, texture: textureSel.value, name: nameIn.value },
                                 [picks.photo]);
        } else {
          if (!picks.front) throw new Error('Add at least the Front view (plus one or more of Left / Back / Right).');
          if (!['left', 'back', 'right'].some((side) => picks[side])) {
            throw new Error('Add at least one more view (Left, Back or Right). With only one picture, use One photo mode.');
          }
          const views = Object.fromEntries(Object.entries(picks).filter(([side]) => side !== 'photo'));
          job = await api.submit('from_views', { views, fast: fastBox.checked, texture: textureBox.checked, name: nameIn.value },
                                 Object.values(views));
        }
        status.textContent = `job ${job.id} queued`;
        api.onJob(job.id, (j) => {
          if (j.steps && j.steps.length && j.status !== 'done' && j.status !== 'failed') Shell.renderJobCard(jobBox, j);
          else jobBox.hidden = true;
          if (j.status === 'done') { status.textContent = 'done'; runBtn.disabled = false; Shell.emit('assets:changed'); }
          else if (j.status === 'failed') { status.textContent = j.error || 'failed'; runBtn.disabled = false; }
          else {
            const pct = j.status === 'running' && j.progress ? ` ${Math.round(j.progress * 100)}%` : '';
            status.textContent = `${j.status}${j.stage ? ` · ${j.stage}` : ''}${pct}`;
          }
        });
      } catch (error) {
        runBtn.disabled = false;
        Shell.toast(error.message, 'error');
      }
    });

    // Retexture: paint an existing mesh from one picture. The mesh's own tile is the stepper's job;
    // this row is the objects way of saying "this one, from that picture".
    const meshChip = Shell.el('span', { class: 'chip kind' }, Shell.el('span', { class: 'muted', text: 'none' }));
    const pictureChip = Shell.el('span', { class: 'chip kind' }, Shell.el('span', { class: 'muted', text: 'none' }));
    let retextureMesh = null, retexturePicture = null;
    const showChip = (chip, slot) => chip.replaceChildren(slot
      ? Shell.el('a', { href: `#asset/${encodeURIComponent(slot)}`, text: slot, style: 'color:inherit;text-decoration:none' })
      : Shell.el('span', { class: 'muted', text: 'none' }));
    const retextureRow = Shell.el('div', { class: 'view' },
      Shell.el('div', { class: 'row' },
        Shell.el('span', { class: 'label', text: 'Retexture' }),
        Shell.el('button', { type: 'button', text: 'Pick mesh', onclick: async () => {
          const id = await api.pick('mesh');
          if (id) { retextureMesh = id; showChip(meshChip, id); }
        } }), meshChip,
        Shell.el('button', { type: 'button', text: 'Pick picture', onclick: async () => {
          const id = await api.pick('image');
          if (id) { retexturePicture = id; showChip(pictureChip, id); }
        } }), pictureChip,
        Shell.el('button', { type: 'button', text: 'Paint', title: 'Paint this mesh from one picture (SUPRA-Tex)',
          onclick: async () => {
            if (!retextureMesh || !retexturePicture) { Shell.toast('Pick the mesh and the picture to paint from first.', 'error'); return; }
            try {
              const job = await api.submit('retexture', { name: nameIn.value }, [retextureMesh, retexturePicture]);
              status.textContent = `job ${job.id} queued`;
              api.onJob(job.id, (j) => {
                if (j.status === 'done') { status.textContent = 'done'; Shell.emit('assets:changed'); }
                else if (j.status === 'failed') status.textContent = j.error || 'failed';
                else status.textContent = `${j.status}${j.stage ? ` · ${j.stage}` : ''}`;
              });
            } catch (error) { Shell.toast(error.message, 'error'); }
          } }),
        Shell.el('span', { class: 'muted mono-sm', text: 'paints a mesh you already have from one picture (SUPRA-Tex)' })));

    const formView = Shell.el('div', { class: 'view' },
      Shell.el('div', { class: 'row' }, genBtn, viewsBtn),
      photoBox, viewsBox, photoControls,
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Name (optional)' }), nameIn),
      Shell.el('div', { class: 'row' }, runBtn, status),
      retextureRow);
    // the box the page wraps the form in; a host tab wraps its own (one "All options (advanced)" for the tab)
    const advanced = Shell.el('details', { class: 'card' },
      Shell.el('summary', { text: 'All options (advanced)' }), formView);

    if (slots && slots.advanced) {
      slots.advanced.append(Shell.el('div', { class: 'row' },
        Shell.el('b', { text: 'Objects — photo → 3D, views → 3D' })), formView, jobBox);
    } else {
      el.replaceChildren(Shell.el('div', { class: 'view' }, advanced, jobBox));
    }
    setMode('photo');
  },

  unmount() {
    picks = {};
    if (jobBox) jobBox.hidden = true;
  },

  fill(params) { fillForm(params); },   // the shell hands us a job's params (the Reuse path)
});

function setMode(value) {
  mode = value;
  if (!photoBox || !viewsBox || !photoControls) return;
  const isViews = value === 'views';
  photoBox.hidden = isViews;
  viewsBox.hidden = !isViews;
  photoControls.hidden = isViews;
  genBtn.setAttribute('aria-pressed', String(!isViews));
  viewsBtn.setAttribute('aria-pressed', String(isViews));
}

/* The pick chip's repaint, at module scope for the same reason as fillForm: mount's closures and the
   refill path both call it, and a function living inside mount is out of scope for the refill. */
function showPick(side, label) {
  const card = [...photoBox.children, ...viewsBox.children].find((node) => node.dataset && node.dataset.side === side);
  if (!card) return;
  const chip = card.querySelector('.chip');
  const [button, remove] = card.querySelectorAll('button');
  const id = picks[side];
  chip.replaceChildren(id
    ? Shell.el('a', { href: `#asset/${encodeURIComponent(id)}`, text: id, style: 'color:inherit;text-decoration:none' })
    : Shell.el('span', { class: 'muted', text: 'none' }));
  remove.hidden = !id;
  button.textContent = id ? `Change ${label.toLowerCase()}` : `Pick ${label.toLowerCase()}`;
}

/* The form refill at module scope: the Reuse buttons live inside mount's closures, where a method of
   the registered object is not in scope — calling fill() there threw "fill is not defined". */
function fillForm(params) {
  if (!nameIn) return;
  nameIn.value = params.name || '';
  picks = {};
  if (params.action === 'views' || params.views) {
    const views = params.views || {};
    for (const side of SIDES) if (views[side]) picks[side] = views[side];
    fastBox.checked = !!params.fast;
    textureBox.checked = params.texture !== false;
    setMode('views');
    for (const side of SIDES) if (views[side]) showPick(side, side);
  } else {
    const inputs = Array.isArray(params.inputs) ? params.inputs : [];
    if (inputs.length) picks.photo = inputs[0];
    if (params.engine) engineSel.value = params.engine;
    if (params.texture) textureSel.value = params.texture;
    setMode('photo');
    showPick('photo', 'Photo');
  }
}

})();
