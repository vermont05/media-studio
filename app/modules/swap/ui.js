/* The Swap panel: a source clip + a character picture, who to replace, length, an optional description,
   and the results (the swap, and the side-by-side comparison when it was made). */
(function () {
'use strict';

const LENGTHS = ['2 s', '4 s', '6 s'];

let videoBox = null, imageBox = null, targetIn = null, lengthSel = null, promptIn = null;
let runBtn = null, status = null, resultsBox = null, jobBox = null;
let video = null, image = null;

let showPicks = () => {};

const panel = {
  mount(el, api) {
    videoBox = Shell.el('div', { class: 'row' });
    imageBox = Shell.el('div', { class: 'row' });
    targetIn = Shell.el('input', { type: 'text', value: 'person', maxlength: '100', style: 'width:220px' });
    lengthSel = Shell.el('select', { title: 'Length' }, ...LENGTHS.map((n) => Shell.el('option', { value: n, text: n })));
    lengthSel.value = '4 s';
    promptIn = Shell.el('textarea', { rows: 2, placeholder: 'Leave blank to let the app describe the swap itself' });
    runBtn = Shell.el('button', { class: 'primary', type: 'button', text: 'Swap' });
    status = Shell.el('span', { class: 'mono-sm muted' });
    resultsBox = Shell.el('div', { class: 'card-grid' });
    jobBox = Shell.el('div', { class: 'card', hidden: true });   // the running job's step list

    const chip = (label, id, onRemove) => Shell.el('span', { class: 'chip kind' },
      Shell.el('span', { text: label }),
      id ? Shell.el('a', { href: `#asset/${encodeURIComponent(id)}`, text: id, style: 'color:inherit;text-decoration:none' }) : null,
      Shell.el('button', { type: 'button', text: '×', title: 'Remove',
        style: 'border:0;background:none;padding:0 2px;margin-left:4px', onclick: onRemove }));

    showPicks = () => {
      videoBox.replaceChildren(
        Shell.el('span', { class: 'label', text: '1. Source video' }),
        video ? chip('video', video, () => { video = null; showPicks(); }) : '',
        Shell.el('button', { type: 'button', text: 'Pick video', onclick: async () => {
          const id = await api.pick('video');
          if (id) { video = id; showPicks(); }
        } }));
      imageBox.replaceChildren(
        Shell.el('span', { class: 'label', text: '2. New character' }),
        image ? chip('image', image, () => { image = null; showPicks(); }) : '',
        Shell.el('button', { type: 'button', text: 'Pick picture', onclick: async () => {
          const id = await api.pick('image');
          if (id) { image = id; showPicks(); }
        } }));
    };
    showPicks();

    runBtn.addEventListener('click', async () => {
      if (!video || !image) { Shell.toast('Add the source video and the character picture first.', 'error'); return; }
      try {
        runBtn.disabled = true;
        const job = await api.submit('swap', { target: targetIn.value, length: lengthSel.value,
                                               prompt: promptIn.value }, [video, image]);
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

    async function show() {
      const assets = (await api.assets({ kind: 'video', limit: 30 }))
        .filter((a) => a.params && a.params.action === 'swap');
      if (!assets.length) {
        resultsBox.replaceChildren(Shell.el('p', { class: 'empty', text: 'Nothing swapped yet.' }));
        return;
      }
      resultsBox.replaceChildren(...assets.map(tile));
    }

    function tile(asset) {
      const src = `/files/${encodeURIComponent(asset.id)}`;
      const clip = Shell.el('video', { src, controls: true, playsinline: true, preload: 'metadata', muted: true });
      return Shell.el('div', { class: 'card' }, clip,
        Shell.el('p', { class: 'mono-sm muted clamp-3', text: (asset.meta && asset.meta.label) || 'swap' }),
        Shell.el('div', { class: 'row' },
          Shell.el('span', { class: 'chip kind', text: (asset.meta && asset.meta.target) || 'person' }),
          Shell.el('button', { type: 'button', text: 'Reuse', onclick: () => panel.fill(asset.params) })));
    }

    el.replaceChildren(Shell.el('div', { class: 'view' },
      Shell.el('div', { class: 'row' },
        Shell.el('span', { class: 'label', text: 'Who to replace' }), targetIn,
        Shell.el('span', { class: 'label', text: 'Length' }), lengthSel),
      Shell.el('span', { class: 'label', text: 'Optional description of the result' }), promptIn,
      videoBox, imageBox,
      Shell.el('div', { class: 'row' }, runBtn, status),
      jobBox,
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Results' })),
      resultsBox));
    show().catch(() => {});
  },

  unmount() {
    video = null; image = null;
  },

  fill(params) {
    if (!targetIn) return;
    targetIn.value = params.target || 'person';
    if (params.length) lengthSel.value = params.length;
    promptIn.value = params.prompt || '';
    const inputs = Array.isArray(params.inputs) ? params.inputs : [];
    video = inputs[0] || null;
    image = inputs[1] || null;
    showPicks();
  },
};
Studio.register('swap', panel);

})();
