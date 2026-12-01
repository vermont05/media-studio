/* The Image panel: prompt + model/shape/count/seed/enhance, Run, and its variants (Keep one, × the rest). */
(function () {
'use strict';

const MODELS = [
  { id: 'z_image_twinflow_turbo', title: 'Fast' },
  { id: 'qwen_image_21_turbo_7B', title: 'Quality' },
  { id: 'qwen_image_edit_plus_20B', title: 'Edit' },
];
const SHAPES = ['Square', 'Landscape', 'Portrait'];

let ta = null, modelSel = null, shapeSel = null, countSel = null, seedIn = null, enhanceBox = null;
let runBtn = null, status = null, inputsBox = null, resultsBox = null, detachIntent = null, detachMention = null;
let genBtn = null, editBtn = null, jobBox = null;
let inputs = [], showInputs = () => {}, action = 'generate', currentModel = MODELS[0].id;

const isMine = (asset) => !!(asset.params && asset.params.model);
const modelTitle = (id) => (MODELS.find((m) => m.id === id) || { title: id }).title;

Studio.register('image', {
  mount(el, api) {
    genBtn = Shell.el('button', { type: 'button', text: 'Generate', 'aria-pressed': 'true',
      onclick: () => setAction('generate') });
    editBtn = Shell.el('button', { type: 'button', text: 'Edit', 'aria-pressed': 'false',
      onclick: () => setAction('edit') });
    ta = Shell.el('textarea', { rows: 4, placeholder: 'Describe the picture — subject, light, framing. @ for ingredients…' });
    detachMention = Shell.mentionInput(ta);
    modelSel = Shell.el('select', { title: 'Model' },
      ...MODELS.map((m) => Shell.el('option', { value: m.id, text: m.title, selected: m.id === currentModel })));
    shapeSel = Shell.el('select', {}, ...SHAPES.map((name) => Shell.el('option', { value: name, text: name })));
    countSel = Shell.el('select', {},
      ...[1, 2, 3, 4].map((n) => Shell.el('option', { value: String(n), text: `${n} variant${n > 1 ? 's' : ''}` })));
    seedIn = Shell.el('input', { type: 'number', value: '-1', min: '-1', style: 'width:110px' });
    enhanceBox = Shell.el('input', { type: 'checkbox' });
    runBtn = Shell.el('button', { class: 'primary', type: 'button', text: 'Generate' });
    status = Shell.el('span', { class: 'mono-sm muted' });
    resultsBox = Shell.el('div', { class: 'card-grid' });   // responsive cards: the image fills the card
    jobBox = Shell.el('div', { class: 'card', hidden: true });   // the running job's step list
    inputsBox = Shell.el('div', { class: 'row' });
    inputsBox.hidden = true;

    showInputs = () => {
      inputsBox.replaceChildren(
        Shell.el('span', { class: 'label', text: 'Image to edit' }),
        ...inputs.map((id) => Shell.el('span', { class: 'chip kind' },
          Shell.el('a', { href: `#asset/${encodeURIComponent(id)}`, text: id, style: 'color:inherit;text-decoration:none' }),
          Shell.el('button', { type: 'button', text: '×', title: 'Remove',
            style: 'border:0;background:none;padding:0 2px;margin-left:4px',
            onclick: () => { inputs = inputs.filter((x) => x !== id); showInputs(); } }))),
        Shell.el('button', { type: 'button', text: 'Pick image', onclick: async () => {
          const id = await api.pick('image');
          if (id) { inputs = [id]; showInputs(); }
        } }));
    };

    const watch = () => {   // the intent follows the model selected right now
      if (detachIntent) detachIntent();
      detachIntent = Studio.watchIntent(ta, 'image', currentModel);
    };
    modelSel.addEventListener('change', () => { currentModel = modelSel.value; watch(); });
    watch();

    runBtn.addEventListener('click', async () => {
      try {
        runBtn.disabled = true;
        const body = { prompt: ta.value, model: modelSel.value, shape: shapeSel.value,
                       count: Number(countSel.value), seed: Number(seedIn.value),
                       enhance: enhanceBox.checked, action };
        const job = await api.submit(action, body, action === 'edit' ? inputs : []);
        status.textContent = `job ${job.id} queued`;
        api.onJob(job.id, (j) => {
          if (j.steps && j.steps.length && j.status !== 'done' && j.status !== 'failed') Shell.renderJobCard(jobBox, j);
          else jobBox.hidden = true;
          if (j.status === 'done') { status.textContent = 'done'; runBtn.disabled = false; show(); }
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

    async function show() {   // this module's images only, newest first, dismissed ones hidden
      const assets = (await api.assets({ kind: 'image', limit: 40 }))
        .filter((a) => isMine(a) && !(a.tags || []).includes('dismissed'));
      if (!assets.length) {
        resultsBox.replaceChildren(Shell.el('p', { class: 'empty', text: 'Nothing generated yet.' }));
        return;
      }
      resultsBox.replaceChildren(...assets.map((asset) => tile(asset)));
    }

    function tile(asset) {
      const src = `/files/${encodeURIComponent(asset.id)}`;
      const img = Shell.el('img', { src, alt: '', loading: 'lazy' });   // .card-grid sizes it to the card
      return Shell.el('div', { class: 'card' },
        Shell.el('button', { type: 'button', style: 'border:0;background:none;padding:0;cursor:zoom-in;display:block',
          title: 'Click to zoom 1:1', onclick: () => Shell.lightbox([asset], 0) }, img),
        Shell.el('p', { class: 'mono-sm muted clamp-3', text: asset.prompt || '', title: asset.prompt }),
        Shell.el('div', { class: 'row' },
          Shell.el('span', { class: 'chip kind', text: modelTitle(asset.params.model) }),
          Shell.el('button', { type: 'button', text: 'Keep', title: 'Keep this variant', onclick: () => tag(asset, true) }),
          Shell.el('button', { type: 'button', text: '×', title: 'Dismiss this variant', onclick: () => tag(asset, false) }),
          Shell.el('button', { type: 'button', text: 'Reuse', onclick: () => fillForm(asset.params) })));
    }

    async function tag(asset, keep) {
      const tags = (asset.tags || []).filter((t) => t !== 'dismissed');
      if (!keep) tags.push('dismissed');
      try {
        await Shell.post(`/api/assets/${encodeURIComponent(asset.id)}`, { tags, favorite: keep ? 1 : 0 });
        Shell.emit('assets:changed');
        show();
      } catch (error) { Shell.toast(error.message, 'error'); }
    }

    el.replaceChildren(Shell.el('div', { class: 'view' },
      Shell.el('div', { class: 'row' }, genBtn, editBtn),
      ta,
      Shell.el('div', { class: 'row' },
        modelSel, shapeSel, countSel,
        Shell.el('span', { class: 'label', text: 'Seed' }), seedIn,
        Shell.el('label', { class: 'row' }, enhanceBox, Shell.el('span', { text: 'enhance prompt' }))),
      inputsBox,
      Shell.el('div', { class: 'row' }, runBtn, status),
      jobBox,
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Results' })),
      resultsBox));
    show().catch(() => {});
  },

  unmount() {
    if (detachIntent) detachIntent();
    if (detachMention) detachMention();
    detachIntent = null; detachMention = null; ta = null; inputs = []; showInputs = () => {};
  },

  fill(params) { fillForm(params); },   // the shell hands us a job's params (the Reuse path)
});

/* The form refill, at module scope: the Reuse buttons live inside mount's closures, where a method of
   the registered object is not in scope — calling fill() there threw "fill is not defined". */
function fillForm(params) {
  if (!ta || !modelSel) return;
  ta.value = params.prompt || '';
  if (params.model) { currentModel = params.model; modelSel.value = params.model; }
  if (params.shape) shapeSel.value = params.shape;
  if (params.count) countSel.value = String(params.count);
  if (params.seed !== undefined && params.seed !== null) seedIn.value = String(params.seed);
  enhanceBox.checked = !!params.enhance;
  inputs = Array.isArray(params.inputs) ? [...params.inputs] : [];
  setAction(params.action === 'edit' ? 'edit' : 'generate');
}

function setAction(value) {
  action = value;
  if (!runBtn || !inputsBox || !genBtn || !editBtn) return;
  runBtn.textContent = value === 'edit' ? 'Edit' : 'Generate';
  inputsBox.hidden = value !== 'edit';
  genBtn.setAttribute('aria-pressed', String(value === 'generate'));
  editBtn.setAttribute('aria-pressed', String(value === 'edit'));
  if (value === 'edit') showInputs();
}

})();
