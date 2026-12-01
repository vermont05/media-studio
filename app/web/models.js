/* Model residency: the nav pill (what's in VRAM, used/total) and the models panel (states + median
   load times, Unload/Evict). Polls /api/models every 10 s for the pill, every 5 s while the panel is open. */
(function () {
'use strict';

const PILL_MS = 10000, PANEL_MS = 5000;
let timer = null;
let panelBody = null;   // set while the panel is open: re-render it on each poll

function pillText(stats) {
  const models = stats.models || {};
  const entries = Object.entries(models);
  const inVram = entries.find(([, m]) => m.state === 'vram');
  const loading = entries.find(([, m]) => m.state === 'loading');
  const unloading = entries.find(([, m]) => m.state === 'unloading');
  const pick = inVram || loading || unloading;
  const busy = stats.exclusive;   // a one-shot job (LTX, swap, 3D) owns the GPU alone right now
  const label = busy ? `${busy.label} · on GPU` : pick ? `${pick[0]} · ${pick[1].state}` : 'idle';
  const total = Number(stats.vram_total_mib) || 0;
  const free = stats.vram_free_mib === undefined || stats.vram_free_mib === null ? null : Number(stats.vram_free_mib);
  const used = total && free !== null ? Math.max(0, total - free)
    : (inVram ? Number(inVram[1].vram_mib) || 0 : 0);
  return [label, total ? `${Shell.mib(used)} / ${Shell.mib(total)}` : 'no GPU'];
}

function renderPill(stats) {
  Shell.lastModels = stats;  // the job panel's live VRAM / RAM line reads this
  const pill = document.getElementById('model-pill');
  const [label, numbers] = pillText(stats);
  pill.replaceChildren(Shell.el('span', { class: 'v', text: label }),
    Shell.el('span', { class: 'n', text: numbers }));
}

function medianLine(entry, key) {
  const t = (entry.transitions || {})[key];
  if (!t) return Shell.el('span', { class: 'mono-sm muted', text: `${key.replace('->', '→')} —` });
  return Shell.el('span', { class: 'mono-sm', title: `p90 ${t.p90_seconds.toFixed(1)} s over ${t.count} loads`,
    text: `${key.replace('->', '→')} ${t.median_seconds.toFixed(1)}s` });
}

function oneShotLine(entry) {
  const t = (entry.transitions || {})['oneshot->done'];
  if (!t) return null;   // a runner model has no one-shot runs: the line is a whole-command time
  return Shell.el('span', { class: 'mono-sm', title: `p90 ${t.p90_seconds.toFixed(1)} s over ${t.count} runs`,
    text: `one shot ${t.median_seconds.toFixed(1)}s` });
}

function renderPanel(stats) {
  const host = panelBody;
  if (!host) return;
  const models = stats.models || {};
  const rows = Object.entries(models).sort((a, b) => a[0].localeCompare(b[0]));
  host.replaceChildren();
  if (!rows.length) {
    host.append(Shell.el('p', { class: 'empty', text: 'No model has been seen on this box yet.' }));
    return;
  }
  for (const [id, entry] of rows) {
    const state = Shell.el('span', { class: `chip ${entry.state === 'vram' ? 'done'
      : entry.state === 'loading' || entry.state === 'unloading' ? 'running' : ''}`, text: entry.state });
    const buttons = Shell.el('div', { class: 'row' },
      Shell.el('button', { type: 'button', text: 'Unload', disabled: entry.state !== 'vram',
        title: 'Free VRAM, keep it in RAM',
        onclick: (e) => { e.target.disabled = true; Shell.post(`/api/models/${encodeURIComponent(id)}/unload`)
          .then(() => tick()).catch((err) => Shell.toast(err.message, 'error')); } }),
      Shell.el('button', { type: 'button', text: 'Evict', disabled: entry.state === 'disk',
        title: 'Free RAM as well: back to disk',
        onclick: (e) => { e.target.disabled = true; Shell.post(`/api/models/${encodeURIComponent(id)}/evict`)
          .then(() => tick()).catch((err) => Shell.toast(err.message, 'error')); } }));
    host.append(Shell.el('div', { class: 'card' },
      Shell.el('div', { class: 'row' },
        Shell.el('span', { class: 'mono', style: 'flex:1', text: id }), state),
      Shell.el('div', { class: 'row' },
        medianLine(entry, 'disk->vram'), medianLine(entry, 'ram->vram'), oneShotLine(entry)),
      entry.vram_mib ? Shell.el('span', { class: 'mono-sm muted', text: `${Shell.mib(entry.vram_mib)} in VRAM` }) : null,
      buttons));
  }
}

async function tick() {
  try {
    const stats = await Shell.json('/api/models');
    renderPill(stats);
    renderPanel(stats);
  } catch (_) { /* a box mid-restart: the next tick will try again */ }
  schedule();
}

function schedule() {
  clearTimeout(timer);
  timer = setTimeout(tick, panelBody ? PANEL_MS : PILL_MS);
}

Shell.kickModels = function () { clearTimeout(timer); tick(); };

Shell.onBoot(() => {
  tick();
  document.getElementById('model-pill').addEventListener('click', () => {
    panelBody = Shell.el('div', { class: 'view' });
    const close = Shell.modal(
      Shell.el('div', { class: 'view' },
        Shell.el('div', { class: 'row' },
          Shell.el('h3', { style: 'flex:1', text: 'Models on this box' }),
          Shell.el('button', { type: 'button', text: 'Close', onclick: () => close() })),
        panelBody),
      () => { panelBody = null; schedule(); });
    tick();
  });
});

})();
