/* The jobs tray: running/queued jobs with stage + progress, finished jobs show their outputs as
   thumbnails. Polls /api/jobs?limit=20 every 2 s while anything is queued/running, every 15 s
   otherwise; the same poll drives module onJob() watchers. With nothing queued or running it
   collapses to a small pill so it never covers a module's results.
   The job panel (opened from any tray row) is the close-up of one job: its steps with live
   durations, the running step's progress bar, total Elapsed + "about N min left", a collapsible
   live log, Cancel, its outputs, and the review popup for a waiting job. */
(function () {
'use strict';

const FAST = 2000, SLOW = 15000, KEEP_DONE = 4, LOG_POLL = 2000;
let timer = null;
let expanded = Shell.store.get('tray.expanded', false);   // collapsed by default: a tray is a guest here
let lastActive = 0;                                        // what the pill says when the queue goes quiet
let prevWaiting = new Set();                               // jobs already shown as waiting (toast fires once)
const assetCache = new Map();   // asset id -> asset, for output thumbnails and the review dialog

const panel = { id: null, job: null, log: { offset: 0, text: '', open: false, timer: null, fetching: false },
  tickHandle: null, root: null, lastReviewOpen: false };

async function fetchAsset(id) {
  let asset = assetCache.get(id);
  if (!asset) {
    asset = (await Shell.json(`/api/assets/${encodeURIComponent(id)}`)).asset;
    assetCache.set(id, asset);
  }
  return asset;
}

function stopPanelTimers() {
  clearTimeout(panel.tickHandle);
  clearInterval(panel.log.timer);
  panel.tickHandle = null;
  panel.log.timer = null;
}

function setPanelVisible(on) {
  if (!panel.root) return;
  panel.root.hidden = !on;
  // The panel is a fixed overlay: the page's columns must make room for it while it's open.
  document.body.classList.toggle('panel-open', on);
}

function closePanel() {
  stopPanelTimers();
  panel.id = null;
  panel.job = null;
  if (panel.root) setPanelVisible(false);
  if (Shell.parseHash()[0] === 'job') location.hash = '#library';   // a deep link closes cleanly too
}

function openPanel(job) {
  // Start from a clean sheet: deep-linking to a job that isn't there used to leave the previously
  // opened job painted, so the panel opened and showed someone else's job.
  if (panel.root) { setPanelVisible(false); panel.root.replaceChildren(); }
  panel.id = job.id;
  panel.job = job;
  panel.log = { offset: 0, text: '', open: false, timer: null, fetching: false };
  panel.lastReviewOpen = false;
  renderPanel();   // paintPanel unhides the panel once a real job is in hand (a missing job leaves it closed)
  startPanelTimers();
}

function startPanelTimers() {
  stopPanelTimers();
  panel.tickHandle = setTimeout(function due() {
    if (panel.id) renderPanel();
    panel.tickHandle = setTimeout(due, 1000);
  }, 1000);
}

function currentStep(job) {
  return (job.steps || []).find((s) => s.state === 'running') || null;
}

function stepNumber(job) {
  const steps = job.steps || [];
  const index = steps.findIndex((s) => s.state === 'running');
  return index >= 0 ? index + 1 : 0;
}

function gib(mib) { return mib == null ? '?' : `${(mib / 1024).toFixed(2)} GB`; }

function liveLine() {
  // EM680's "Live" box: VRAM in use and system RAM free, so a long model load visibly does something.
  const s = Shell.lastModels || {};
  const total = s.vram_total_mib, free = s.vram_free_mib;
  const used = total != null && free != null ? total - free : null;
  return Shell.el('div', { class: 'row live-line' },
    Shell.el('span', { class: 'mono-sm', text: 'Live' }),
    Shell.el('span', { class: 'mono-sm', text: `VRAM ${gib(used)} / ${gib(total)}` }),
    Shell.el('span', { class: 'mono-sm', text: `RAM free ${gib(s.ram_available_mib)} / ${gib(s.ram_total_mib)}` }));
}

function totalElapsed(job) {
  const starts = (job.steps || []).filter((s) => s.started).map((s) => Number(s.started));
  const start = starts.length ? Math.min.apply(null, starts) : Number(job.created) || Date.now() / 1000;
  // job rows carry `finished`, never `updated` — reading job.updated made every finished job read "elapsed = right now"
  if (job.status === 'done' || job.status === 'failed') return Math.max(0, (Number(job.finished) || Date.now() / 1000) - start);
  return Math.max(0, Date.now() / 1000 - start);
}

/* ---- the collapsible live log ---- */

async function pullLog() {
  if (!panel.id || panel.log.fetching) return;
  panel.log.fetching = true;
  try {
    const data = await Shell.json(`/api/jobs/${encodeURIComponent(panel.id)}/log?after=${panel.log.offset}`);
    if (data.text) panel.log.text += data.text;
    panel.log.offset = Number(data.offset) || panel.log.offset;
    paintLog();
  } catch (_) { /* a log that isn't there yet: the next poll catches up */ }
  panel.log.fetching = false;
}

function paintLog() {
  const box = panel.root && panel.root.querySelector('.job-log');
  if (!box) return;
  const pre = box.querySelector('pre');
  const nearBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 80;
  const tail = panel.log.text.length > 65536 ? panel.log.text.slice(-65536) : panel.log.text;
  pre.textContent = tail || '(no log lines yet)';
  if (box.open && nearBottom) pre.scrollTop = pre.scrollHeight;   // autoscroll unless the user scrolled up
}

function logDetails(job) {
  const pre = Shell.el('pre', { class: 'job-log-body' });
  const box = Shell.el('details', { class: 'job-log' },
    Shell.el('summary', { text: 'Log' }), pre);
  box.open = panel.log.open;
  box.addEventListener('toggle', () => {
    panel.log.open = box.open;
    clearInterval(panel.log.timer);
    panel.log.timer = null;
    if (box.open) {
      pullLog();
      panel.log.timer = setInterval(pullLog, LOG_POLL);
    }
  });
  if ((job.status === 'queued' || job.status === 'running') && !panel.log.timer) panel.log.timer = setInterval(pullLog, LOG_POLL);
  paintLog();
  return box;
}

/* ---- the panel ---- */

function renderPanel() {
  Shell.json(`/api/jobs/${encodeURIComponent(panel.id)}`)
    .then((data) => { panel.job = data.job; paintPanel(data.job); })
    .catch(() => { /* the job vanished: the tray refresh below closes the panel */ });
  const active = panel.job && (panel.job.status === 'queued' || panel.job.status === 'running' || panel.job.status === 'waiting');
  if (panel.job && !active) {
    const id = panel.id;
    Shell.json('/api/jobs?limit=20').then((data) => {
      // Only paint a job the server actually returned: painting openPanel's bare {id} printed "undefined/undefined".
      const row = (data.jobs || []).find((j) => j.id === id);
      if (row && (!panel.job || row.status === 'done' || row.status === 'failed' || row.status === 'cancelled')) paintPanel(row);
    }).catch(() => {});
  }
}

async function paintPanel(job) {
  // A job with no module/action is openPanel's bare {id} (a deep link to a job that isn't there): painting it printed "undefined/undefined".
  if (!job || panel.id !== job.id || !job.module || !job.action) return;
  panel.job = job;
  const head = Shell.el('div', { class: 'row' },
    Shell.el('span', { class: `chip ${job.status}`, text: job.status, title: job.error || '' }),
    Shell.el('span', { class: 'jname', style: 'flex:1', text: `${job.module}/${job.action}` }),
    Shell.el('button', { type: 'button', text: '×', title: 'Close', onclick: closePanel }));
  const note = Shell.el('p', { class: 'mono-sm muted', style: 'margin:0;overflow-wrap:anywhere', text: job.id });
  const promptText = job.params && (job.params.prompt || job.params.text || job.params.idea);
  const kids = [head, note];
  if (promptText) kids.push(Shell.el('p', { class: 'prompt clamp-3', text: String(promptText) }));
  if (job.status === 'running') {
    const step = currentStep(job);
    const bar = Shell.progress(step && step.fraction != null ? step.fraction : job.progress);
    const meta = Shell.el('div', { class: 'row', style: 'justify-content:space-between' },
      step ? Shell.el('span', { class: 'mono-sm', text: `step ${stepNumber(job)}/${(job.steps || []).length}${step.detail ? ` · ${step.detail}` : ''}` })
           : Shell.el('span', { class: 'mono-sm', text: job.stage || 'working' }),
      Shell.el('span', { class: 'mono-sm elapsed', text: `Elapsed ${Shell.fmtDuration(totalElapsed(job))}` }));
    const eta = job.eta_seconds != null
      ? `about ${Shell.timeAgo(job.eta_seconds)} left`
      : 'first run: no estimate yet';
    kids.push(bar, meta, Shell.el('p', { class: 'muted', style: 'margin:0', text: eta }));
    kids.push(liveLine());
  }
  if ((job.steps || []).length) kids.push(Shell.jobSteps(job));
  if (job.status !== 'queued') kids.push(logDetails(job));
  if (job.status === 'running') {
    const typical = (job.steps || []).reduce((sum, item) => sum + (item.typical_seconds || 0), 0);
    kids.push(Shell.el('p', { class: 'muted', style: 'margin:0', text: typical > 0
      ? `A run usually takes about ${Shell.fmtDuration(typical)}. You can cancel any time.`
      : 'First run of this kind: no typical time yet. You can cancel any time.' }));
  }
  if (job.status === 'running' || job.status === 'queued' || job.status === 'waiting') {
    kids.push(Shell.el('div', { class: 'row' },
      Shell.el('button', { type: 'button', text: 'Cancel', title: 'Stop this job', onclick: () => {
        Shell.post(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, {})
          .then(() => { Shell.toast(`Cancelled ${job.module}/${job.action}.`); renderPanel(); })
          .catch((error) => Shell.toast(error.message, 'error'));
      } })));
  }
  if (job.status === 'waiting' && (job.meta || {}).review) {
    kids.push(Shell.el('div', { class: 'row' },
      Shell.el('button', { type: 'button', class: 'primary', text: 'Review', title: 'Open the review popup',
        onclick: () => Shell.reviewDialog(job) })));
  }
  if ((job.outputs || []).length && (job.status === 'done' || job.status === 'failed')) {
    const outs = Shell.el('div', { class: 'job-outs' });
    kids.push(Shell.el('div', { class: 'card' },
      Shell.el('span', { class: 'label', text: 'Outputs' }), outs));
    (async () => {
      for (const id of job.outputs.slice(0, 8)) {
        try {
          const asset = await fetchAsset(id);
          outs.append(jobOut(asset, job));
        } catch (_) { /* a deleted asset: the row just isn't there */ }
      }
      if (!outs.childNodes.length) outs.replaceChildren(Shell.el('p', { class: 'muted', text: 'The outputs are no longer in the library.' }));
    })();
  }
  if (job.status === 'failed' || job.status === 'cancelled') {
    if (job.error) kids.push(Shell.el('p', { class: 'message error', text: job.error }));
    kids.push(Shell.el('div', { class: 'row' },
      Shell.el('button', { type: 'button', text: 'Retry', title: 'Run this job again from the start',
        onclick: () => retryJob(job) })));
  }
  panel.root.replaceChildren(...kids);
  setPanelVisible(true);   // also marks the page, so its columns and the tray move out from under the panel
  const review = (job.meta || {}).review;
  if (job.status === 'waiting' && review && !panel.lastReviewOpen) {
    panel.lastReviewOpen = true;
    Shell.reviewDialog(job);
  }
}

function jobOut(asset, job) {
  const src = `/files/${encodeURIComponent(asset.id)}`;
  const open = Shell.el('a', { class: 'mono-sm', href: `#asset/${encodeURIComponent(asset.id)}` }, 'Open');
  let media;
  if (asset.kind === 'image') {
    media = Shell.el('img', { src, alt: '', loading: 'lazy', title: 'Click to zoom 1:1' });
    media.addEventListener('click', () => imageOuts(job, asset));
  } else if (asset.kind === 'video') {
    media = Shell.el('video', { src, preload: 'metadata', playsinline: true, controls: true,
      poster: asset.meta && asset.meta.poster ? `${src}?poster=1` : null });
  } else if (asset.kind === 'audio') {
    media = Shell.el('audio', { src, controls: true, preload: 'metadata' });
  } else {
    media = Shell.el('span', { class: 'chip kind', text: asset.kind });
  }
  return Shell.el('div', { class: 'job-out' },
    media,
    Shell.el('span', { class: 'mono-sm muted', style: 'flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap', text: asset.id }),
    open);
}

async function imageOuts(job, asset) {
  const assets = [];
  for (const id of job.outputs || []) {
    try {
      const item = await fetchAsset(id);
      if (item.kind === 'image') assets.push(item);
    } catch (_) { /* skip a deleted output */ }
  }
  const index = Math.max(0, assets.findIndex((a) => a.id === asset.id));
  Shell.lightbox(assets, index);
}

/* ---- the tray ---- */

function statusChip(job) {
  const chip = Shell.el('span', { class: `chip ${job.status}`, text: job.status });
  if (job.status === 'running') chip.textContent = `${job.status} · ${(currentStep(job) || {}).name || job.stage || 'working'}`;
  if (job.error) chip.title = job.error;
  return chip;
}

async function outputRow(job) {
  const row = Shell.el('div', { class: 'outs' });
  for (const id of (job.outputs || []).slice(0, 6)) {
    try {
      const asset = await fetchAsset(id);
      row.append(Shell.thumb(asset, (a) => Shell.openAsset(a.id)));
    } catch (_) { /* a deleted asset: the thumbnail just isn't there */ }
  }
  return row;
}

function reviewCard(job) {
  const review = (job.meta || {}).review || {};
  const box = Shell.el('div', { class: 'review' },
    Shell.el('span', { class: 'label', text: 'Waiting for you' }),
    Shell.el('p', { class: 'review-title', text: review.title || 'Review' }));
  const actions = Shell.el('div', { class: 'review-actions' },
    Shell.el('button', { type: 'button', class: 'primary', text: 'Review', title: 'Open the review popup',
      onclick: (ev) => { ev.stopPropagation(); Shell.reviewDialog(job); } }));
  for (const action of review.actions || []) {
    actions.append(Shell.el('button', { type: 'button', class: action === 'approve' ? 'primary' : '',
      text: action === 'approve' ? '✓ Approve' : `↻ ${action}`,
      onclick: (ev) => { ev.stopPropagation(); answerReview(job, action); } }));
  }
  box.append(actions);
  return box;
}

function answerReview(job, action) {
  Shell.answerReview(job, action)
    .then(() => { Shell.emit('jobs:changed'); tick(); })
    .catch((error) => Shell.toast(error.message, 'error'));
}

function retryJob(job) {   // the Retry buttons (job panel + tray rows + a stepper step) share this
  Shell.post(`/api/jobs/${encodeURIComponent(job.id)}/retry`, {})
    .then(() => { Shell.toast(`Retrying ${job.module}/${job.action}.`); Shell.kickJobs(); tick(); })
    .catch((error) => Shell.toast(error.message, 'error'));
}
Shell.retryJob = retryJob;   // a step whose job failed re-runs it through the same route

function renderPill() {
  const host = document.getElementById('jobs-tray');
  host.className = 'pill';
  document.body.classList.remove('tray-open');
  const running = panel.running;
  if (running) {
    const step = (currentStep(running) || {}).name || running.stage || 'working';
    host.replaceChildren(Shell.el('button', { type: 'button', class: 'pill-btn', title: 'Open the job panel',
      onclick: () => { expanded = true; Shell.store.set('tray.expanded', true); openPanel(running); tick(); } },
      Shell.el('span', { class: 'pill-text', text: `Running: ${running.module} · ${step} · ${Shell.fmtDuration(totalElapsed(running))}` }),
      Shell.el('span', { class: 'pill-bar' }, Shell.el('i', { style: `width:${Math.round(Math.max(0, Math.min(1, running.progress || 0)) * 100)}%` }))));
    return;
  }
  host.replaceChildren(Shell.el('button', { type: 'button', class: 'pill-btn', title: 'Open the jobs tray',
    text: lastActive ? `${lastActive} running` : 'idle',
    onclick: () => { expanded = true; Shell.store.set('tray.expanded', true); tick(); } }));
}

async function render(jobs) {
  const host = document.getElementById('jobs-tray');
  const active = jobs.filter((j) => j.status === 'queued' || j.status === 'running' || j.status === 'waiting');
  const finished = jobs.filter((j) => j.status === 'done' || j.status === 'failed').slice(0, KEEP_DONE);
  const shown = [...active, ...finished];
  lastActive = active.length;
  panel.running = jobs.find((j) => j.status === 'running') || null;
  const waiting = new Set(jobs.filter((j) => j.status === 'waiting').map((j) => j.id));
  for (const id of waiting) {
    if (prevWaiting.has(id)) continue;
    const job = jobs.find((j) => j.id === id);
    Shell.toastAction(`${job.module}/${job.action} needs your review`, 'Review', () => Shell.reviewDialog(job));
  }
  prevWaiting = waiting;
  if (active.length && !expanded && !Shell.jobsInPage) {   // a job started: the tray opens by itself —
    // a tab that shows its jobs inside the steps (Shell.jobsInPage, the Mesh stepper) keeps the tray a
    // collapsed pill so it never covers the step the user is looking at; a click on the pill opens it.
    expanded = true;
    Shell.store.set('tray.expanded', true);
  }
  if (!expanded) { renderPill(); return; }
  host.className = '';
  // A phone docks the open tray to the bottom (shell.css); the page gets padding so it never covers the page.
  document.body.classList.toggle('tray-open', expanded);
  const head = Shell.el('div', { class: 'jhead' },
    Shell.el('span', { class: 'label', text: `Jobs${active.length ? ` · ${active.length} active` : ''}` }),
    Shell.el('button', { type: 'button', text: expanded ? '▾' : '▸', title: 'Collapse the jobs tray',
      onclick: () => { expanded = !expanded; Shell.store.set('tray.expanded', expanded); render(jobs); } }));
  host.replaceChildren(head);
  for (const job of shown) {
    const line = Shell.el('div', { class: 'jline' },
      statusChip(job),
      Shell.el('span', { class: 'jname', text: `${job.module}/${job.action}` }));
    if (job.status === 'running') line.append(Shell.progress(job.progress));
    const box = Shell.el('div', { class: 'job', title: job.id,
      onclick: () => { location.hash = `#job/${encodeURIComponent(job.id)}`; openPanel(job); } }, line);
    host.append(box);
    if (job.status === 'done' && (job.outputs || []).length) {
      outputRow(job).then((row) => { if (box.isConnected) box.append(row); });
    }
    if (job.status === 'waiting' && (job.meta || {}).review) {
      box.classList.add('is-review');
      box.append(reviewCard(job));
    }
    if (job.status === 'failed' || job.status === 'cancelled') {
      box.append(Shell.el('div', { class: 'review-actions' },
        Shell.el('button', { type: 'button', text: 'Retry', title: 'Run this job again from the start',
          onclick: (ev) => { ev.stopPropagation(); retryJob(job); } })));
    }
  }
  if (!shown.length) host.append(Shell.el('p', { class: 'muted', text: 'No jobs yet.' }));
}

function schedule(ms) {
  clearTimeout(timer);
  timer = setTimeout(tick, ms);
}

async function tick() {
  try {
    const jobs = (await Shell.json('/api/jobs?limit=20')).jobs || [];
    Shell.fireJobWatchers(jobs);
    const wasActive = jobs.some((j) => j.status === 'queued' || j.status === 'running' || j.status === 'waiting');
    render(jobs);
    if (wasActive && Shell.kickModels) Shell.kickModels();  // VRAM / loaded model follow the job live
    schedule(wasActive ? FAST : SLOW);
  } catch (_) {
    schedule(SLOW);
  }
}

// After a submit, review or retry: look now, then keep polling fast (the 15 s idle poll left new jobs unseen).
Shell.kickJobs = function () { schedule(250); };

Shell.onBoot(() => {
  panel.root = Shell.el('aside', { id: 'job-panel', hidden: true });
  document.body.append(panel.root);
  window.addEventListener('hashchange', () => {   // #job/<id> deep-links the job panel
    const [name, arg] = Shell.parseHash();
    if (name === 'job' && arg && arg !== panel.id) openPanel({ id: arg });
  });
  const [startName, startArg] = Shell.parseHash();
  if (startName === 'job' && startArg) openPanel({ id: startArg });
  render([]);
  schedule(0);
});

})();
