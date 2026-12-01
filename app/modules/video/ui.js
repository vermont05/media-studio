/* The Video panel: prompt + shape/length/quality/seed/enhance, an optional starting picture, Run,
   and the clips it made. A long job shows its stage (including "loading: …") in its own status line. */
(function () {
'use strict';

const SHAPES = ['Landscape 16:9', 'Portrait 9:16', 'Square 1:1'];
const LENGTHS = ['Auto', '3 s', '5 s', '8 s'];
const QUALITIES = ['Standard', 'Fast (half res)'];
const MODEL = 'ltx-2.5-distilled';   // api.py's MODEL: it lands in each clip's meta

let ta = null, shapeSel = null, lengthSel = null, qualitySel = null, seedIn = null, enhanceBox = null;
let runBtn = null, genBtn = null, animBtn = null, status = null, resultsBox = null, jobBox = null, inputsBox = null, detachMention = null;
let action = 'generate', inputs = [], showInputs = () => {};

Studio.register('video', {
  mount(el, api) {
    genBtn = Shell.el('button', { type: 'button', text: 'Generate', 'aria-pressed': 'true',
      onclick: () => setAction('generate') });
    animBtn = Shell.el('button', { type: 'button', text: 'Animate a picture', 'aria-pressed': 'false',
      onclick: () => setAction('animate') });
    ta = Shell.el('textarea', { rows: 4, placeholder: 'A golden retriever bounding through a sunlit meadow… @ for ingredients…' });
    detachMention = Shell.mentionInput(ta);
    shapeSel = Shell.el('select', { title: 'Shape' }, ...SHAPES.map((n) => Shell.el('option', { value: n, text: n })));
    lengthSel = Shell.el('select', { title: 'Length' }, ...LENGTHS.map((n) => Shell.el('option', { value: n, text: n })));
    qualitySel = Shell.el('select', { title: 'Quality' }, ...QUALITIES.map((n) => Shell.el('option', { value: n, text: n })));
    seedIn = Shell.el('input', { type: 'number', value: '-1', min: '-1', style: 'width:110px' });
    enhanceBox = Shell.el('input', { type: 'checkbox', checked: true });
    runBtn = Shell.el('button', { class: 'primary', type: 'button', text: 'Generate' });
    status = Shell.el('span', { class: 'mono-sm muted' });
    resultsBox = Shell.el('div', { class: 'card-grid' });
    jobBox = Shell.el('div', { class: 'card', hidden: true });   // the running job's step list
    inputsBox = Shell.el('div', { class: 'row' });
    inputsBox.hidden = true;

    showInputs = () => {
      inputsBox.replaceChildren(
        Shell.el('span', { class: 'label', text: 'First frame' }),
        ...inputs.map((id) => Shell.el('span', { class: 'chip kind' },
          Shell.el('a', { href: `#asset/${encodeURIComponent(id)}`, text: id, style: 'color:inherit;text-decoration:none' }),
          Shell.el('button', { type: 'button', text: '×', title: 'Remove',
            style: 'border:0;background:none;padding:0 2px;margin-left:4px',
            onclick: () => { inputs = inputs.filter((x) => x !== id); showInputs(); } }))),
        Shell.el('button', { type: 'button', text: 'Pick picture', onclick: async () => {
          const id = await api.pick('image');
          if (id) { inputs = [id]; showInputs(); }
        } }));
    };

    runBtn.addEventListener('click', async () => {
      try {
        runBtn.disabled = true;
        const body = { prompt: ta.value, shape: shapeSel.value, length: lengthSel.value,
                       quality: qualitySel.value, seed: Number(seedIn.value), enhance: enhanceBox.checked, action };
        const job = await api.submit(action, body, action === 'animate' ? inputs : []);
        status.textContent = `job ${job.id} queued`;
        api.onJob(job.id, (j) => {
          if (j.steps && j.steps.length && j.status !== 'done' && j.status !== 'failed') Shell.renderJobCard(jobBox, j);
          else jobBox.hidden = true;
          if (j.status === 'done') { status.textContent = 'done'; runBtn.disabled = false; show(); }
          else if (j.status === 'failed') { status.textContent = j.error || 'failed'; runBtn.disabled = false; }
          else {
            const pct = j.status === 'running' && j.progress ? ` ${Math.round(j.progress * 100)}%` : '';
            status.textContent = `${j.status}${j.stage ? ` · ${j.stage}` : ''}${pct}`;  // "loading: …" shows up here too
          }
        });
      } catch (error) {
        runBtn.disabled = false;
        Shell.toast(error.message, 'error');
      }
    });

    async function show() {
      // api.py records the model in the asset's meta, not in params — filtering on params alone left
      // the Results row empty for every clip the panel itself had made.
      const assets = (await api.assets({ kind: 'video', limit: 30 }))
        .filter((a) => ((a.meta && a.meta.model) || (a.params && a.params.model)) === MODEL);
      if (!assets.length) {
        resultsBox.replaceChildren(Shell.el('p', { class: 'empty', text: 'Nothing generated yet.' }));
        return;
      }
      resultsBox.replaceChildren(...assets.map(tile));
    }

    function tile(asset) {
      const src = `/files/${encodeURIComponent(asset.id)}`;
      const clip = Shell.el('video', { src, controls: true, playsinline: true, preload: 'metadata', muted: true });
      return Shell.el('div', { class: 'card' }, clip,
        Shell.el('p', { class: 'mono-sm muted clamp-3', text: asset.prompt || '', title: asset.prompt }),
        Shell.el('div', { class: 'row' },
          Shell.el('span', { class: 'chip kind', text: (asset.meta && asset.meta.length) || 'video' }),
          Shell.el('button', { type: 'button', text: 'Reuse', onclick: () => fillForm(asset.params) })));
    }

    el.replaceChildren(Shell.el('div', { class: 'view' },
      Shell.el('div', { class: 'row' }, genBtn, animBtn),
      ta,
      Shell.el('div', { class: 'row' },
        shapeSel, lengthSel, qualitySel,
        Shell.el('span', { class: 'label', text: 'Seed' }), seedIn,
        Shell.el('label', { class: 'row' }, enhanceBox, Shell.el('span', { text: 'improve my prompt' }))),
      inputsBox,
      Shell.el('div', { class: 'row' }, runBtn, status),
      jobBox,
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Results' })),
      resultsBox));
    show().catch(() => {});
  },

  unmount() {
    if (detachMention) detachMention();
    detachMention = null; ta = null; inputs = []; showInputs = () => {};
  },

  fill(params) { fillForm(params); },   // the shell hands us a job's params (the Reuse path)
});

function setAction(value) {
  action = value;
  if (!runBtn || !inputsBox || !genBtn || !animBtn) return;
  runBtn.textContent = value === 'animate' ? 'Animate' : 'Generate';
  inputsBox.hidden = value !== 'animate';
  genBtn.setAttribute('aria-pressed', String(value === 'generate'));
  animBtn.setAttribute('aria-pressed', String(value === 'animate'));
  if (value === 'animate') showInputs();
}

/* The form refill at module scope: the Reuse buttons live inside mount's closures, where a method of
   the registered object is not in scope — calling fill() there threw "fill is not defined". */
function fillForm(params) {
  if (!ta || !shapeSel) return;
  ta.value = params.prompt || '';
  if (params.shape) shapeSel.value = params.shape;
  if (params.length) lengthSel.value = params.length;
  if (params.quality) qualitySel.value = params.quality;
  if (params.seed !== undefined && params.seed !== null) seedIn.value = String(params.seed);
  enhanceBox.checked = !!params.enhance;
  inputs = Array.isArray(params.inputs) ? [...params.inputs] : [];
  setAction(params.action === 'animate' ? 'animate' : 'generate');
}

})();
