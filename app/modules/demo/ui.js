/* The demo panel on the Studio API: a prompt (watchIntent), library inputs, Run, and its results. */
(function () {
'use strict';

let ta = null, showInputs = () => {}, currentApi = null;
let inputs = [];

Studio.register('demo', {
  mount(el, api) {
    currentApi = api;
    ta = Shell.el('textarea', { rows: 5, placeholder: 'Type some text — the fake model writes it to a .txt asset.' });

    inputs = [];
    showInputs = () => {
      inputsBox.replaceChildren(
        Shell.el('span', { class: 'label', text: 'Inputs' }),
        ...inputs.map((id) => Shell.el('span', { class: 'chip kind' },
          Shell.el('a', { href: `#asset/${encodeURIComponent(id)}`, text: id, style: 'color:inherit;text-decoration:none' }),
          Shell.el('button', { type: 'button', text: '×', title: 'Remove',
            style: 'border:0;background:none;padding:0 2px;margin-left:4px',
            onclick: () => { inputs = inputs.filter((x) => x !== id); showInputs(); } }))),
        Shell.el('button', { type: 'button', text: 'Pick from library', onclick: async () => {
          const id = await api.pick();
          if (id && !inputs.includes(id)) { inputs.push(id); showInputs(); }
        } }));
    };
    const inputsBox = Shell.el('div', { class: 'row' });
    showInputs();

    const run = Shell.el('button', { class: 'primary', type: 'button', text: 'Run' });
    const status = Shell.el('span', { class: 'mono-sm muted' });
    const jobBox = Shell.el('div', { class: 'card', hidden: true });   // the running job's step list
    const results = Shell.el('div', { class: 'row' });

    run.addEventListener('click', async () => {
      try {
        run.disabled = true;
        const job = await api.submit('make_text', { text: ta.value }, inputs);
        status.textContent = `job ${job.id} queued`;
        api.onJob(job.id, (j) => {
          if (j.steps && j.steps.length && j.status !== 'done' && j.status !== 'failed') Shell.renderJobCard(jobBox, j);
          else jobBox.hidden = true;
          if (j.status === 'done') {
            status.textContent = 'done';
            run.disabled = false;
            show(j.outputs || []);
          } else if (j.status === 'failed') {
            status.textContent = j.error || 'failed';
            run.disabled = false;
          } else {
            const pct = j.status === 'running' && j.progress ? ` ${Math.round(j.progress * 100)}%` : '';
            status.textContent = `${j.status}${j.stage ? ` · ${j.stage}` : ''}${pct}`;
          }
        });
      } catch (error) {
        run.disabled = false;
        Shell.toast(error.message, 'error');
      }
    });

    async function show(ids) {
      results.replaceChildren();
      for (const id of ids) {
        try {
          const asset = (await Shell.json(`/api/assets/${encodeURIComponent(id)}`)).asset;
          results.append(Shell.thumb(asset, (a) => api.select(a.id)));
        } catch (_) { /* asset deleted mid-flight */ }
      }
    }

    el.replaceChildren(Shell.el('div', { class: 'view' },
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Prompt' })),
      ta,
      inputsBox,
      Shell.el('div', { class: 'row' }, run, status),
      jobBox,
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Results' })),
      results));
    Studio.watchIntent(ta, 'demo');   // focus/typing signal; opening the tab sends nothing
  },

  unmount() {
    ta = null;
    inputs = [];
  },

  fill(params) {
    if (!ta) return;
    ta.value = params.prompt || params.text || '';
    inputs = Array.isArray(params.inputs) ? [...params.inputs] : [];
    showInputs();
    if (typeof params.action === 'string') Shell.toast(`Demo only has make_text; got '${params.action}'.`, 'error');
  },
});

})();
